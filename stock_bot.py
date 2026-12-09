"""
台股 AI 機器人 骨架
流程：使用者提問 -> LLM 決定呼叫哪個函式 (function calling) -> 程式抓資料並計算 -> LLM 用白話文說明

使用前：
    pip install openai requests
    設定環境變數 OPENAI_API_KEY（不要把金鑰寫進程式或簡報）
        Windows PowerShell:  $env:OPENAI_API_KEY="你的金鑰"
        Mac / Linux:         export OPENAI_API_KEY="你的金鑰"
    （選用）FinMind 的 token 設在 FINMIND_TOKEN，可放寬免費版的每小時查詢次數
"""

import json
import os
import time
from datetime import date, timedelta

import requests
from openai import OpenAI

# ========== 設定 ==========
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
MODEL = "gpt-4o-mini"  # 可改成其他模型
DISCLAIMER = "\n※ 以上僅為資料整理與說明，非投資建議。"

SYSTEM_PROMPT = (
    "你是台股資料說明助理。規則：\n"
    "1. 數字一律以工具回傳的資料為準，不可憑記憶回答股價。\n"
    "2. 只描述資料，不預測漲跌，不給買賣建議。\n"
    "3. 用繁體中文、簡單白話，讓投資新手看得懂。\n"
    "4. 使用者給公司名稱時，一律先呼叫 find_stock_code 查出股票代號，不可憑記憶猜代號；"
    "若查到多檔或找不到，請反問使用者。\n"
    "5. 回答盤後或市場報告時，第一句先寫出『今天日期』與『資料日期』；"
    "若兩者不同，請提醒使用者資料可能尚未更新、或是前一個交易日的資料。\n"
    "6. 回答用純文字，不要使用 Markdown 符號（# * ** - ` 等）；"
    "分段用空行，小標題用【】包起來，列點用「・」開頭。"
)


# ========== 小工具 ==========
def to_float(text):
    """把 '1,234.50' 轉成 float，失敗回傳 None（例如停牌時的 '--'）"""
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None


def month_start(offset=0):
    """回傳 offset 個月前的月初字串，格式 YYYYMMDD（證交所以月份為單位查詢）"""
    y, m = date.today().year, date.today().month - offset
    while m <= 0:
        m += 12
        y -= 1
    return f"{y}{m:02d}01"


def moving_average(values, n):
    return round(sum(values[-n:]) / n, 2) if len(values) >= n else None


def today_text():
    """今天的日期與星期，例如 2026-12-08（星期二）"""
    weekdays = "一二三四五六日"
    today = date.today()
    return f"{today.isoformat()}（星期{weekdays[today.weekday()]}）"


def get_latest_trading_date():
    """
    從證交所『每日市場成交資訊』取最新一筆的日期，代表資料實際是哪一天的。
    收盤後資料還沒更新、或遇到假日時，這個日期會和『今天』不同。
    抓不到就回傳 None。
    """
    try:
        r = requests.get(
            "https://openapi.twse.com.tw/v1/exchangeReport/FMTQIK", timeout=10
        )
        r.raise_for_status()
        raw = str(r.json()[-1].get("Date", ""))
        if len(raw) == 7:  # 民國年，例如 1151208
            return f"{int(raw[:3]) + 1911}-{raw[3:5]}-{raw[5:]}"
        if len(raw) == 8:  # 西元年，例如 20261208
            return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    except (requests.RequestException, ValueError, IndexError, AttributeError):
        pass
    return None


# ========== 共用：抓個股日成交資料（含 5 分鐘快取）==========
_ROWS_CACHE = {}


def roc_to_iso(roc_date):
    """民國日期轉西元，例如 '115/12/05' -> '2026-12-05'"""
    y, m, d = roc_date.split("/")
    return f"{int(y) + 1911}-{m}-{d}"


def fetch_stock_rows(stock_no, months=2):
    """
    抓證交所 STOCK_DAY 近 months 個月的日成交資料，回傳 (名稱, rows)。
    欄位順序：日期, 成交股數, 成交金額, 開盤, 最高, 最低, 收盤, 漲跌價差, 成交筆數
    網路錯誤會丟出例外，由呼叫端處理。同一檔股票 5 分鐘內不重複抓。
    """
    key = (stock_no, months, int(time.time() // 300))
    if key in _ROWS_CACHE:
        return _ROWS_CACHE[key]

    url = "https://www.twse.com.tw/exchangeReport/STOCK_DAY"
    rows, name = [], stock_no
    for offset in range(months - 1, -1, -1):  # 從最舊的月份往最新抓
        r = requests.get(
            url,
            params={"response": "json", "date": month_start(offset), "stockNo": stock_no},
            timeout=10,
        )
        r.raise_for_status()
        data = r.json()
        if data.get("stat") == "OK":
            title = data.get("title", "")  # 例如 "115年12月 2330 台積電 各日成交資訊"
            name = " ".join(title.split()[1:-1]) or title or name
            rows += data["data"]
        time.sleep(1)  # 避免請求太頻繁被擋

    if not rows:  # 證交所查不到：可能是上櫃股票，改用 FinMind（上市櫃都有）
        name, rows = _fetch_rows_finmind(stock_no, months)

    _ROWS_CACHE[key] = (name, rows)
    return name, rows


def _fetch_rows_finmind(stock_no, months):
    """
    用 FinMind TaiwanStockPrice 取得股價日資料（涵蓋上市、上櫃）。
    轉成和證交所 STOCK_DAY 相同的欄位格式，後面的程式就不用分兩套處理。
    Trading_Volume 單位是股。
    """
    r = requests.get(
        "https://api.finmindtrade.com/api/v4/data",
        params={
            "dataset": "TaiwanStockPrice",
            "data_id": stock_no,
            "start_date": f"{month_start(months - 1)[:4]}-{month_start(months - 1)[4:6]}-01",
        },
        headers=_finmind_headers(),
        timeout=15,
    )
    r.raise_for_status()
    rows = []
    for d in r.json().get("data", []):
        y, m, day = d["date"].split("-")
        rows.append([
            f"{int(y) - 1911}/{m}/{day}",  # 轉回民國日期格式
            str(d.get("Trading_Volume", 0)),
            str(d.get("Trading_money", 0)),
            str(d.get("open", "")),
            str(d.get("max", "")),
            str(d.get("min", "")),
            str(d.get("close", "")),
            str(d.get("spread", "")),
            str(d.get("Trading_turnover", 0)),
        ])

    name = stock_no
    try:
        _load_name_table()
        if stock_no in _NAME_TABLE:
            name = f"{stock_no} {_NAME_TABLE[stock_no]}"
    except (requests.RequestException, ValueError):
        pass
    return name, rows


# ========== 共用：公司名稱 -> 股票代號 ==========
_NAME_TABLE = {}  # {"2330": "台積電", ...}


def _load_name_table():
    """用證交所『全部個股日成交』建立 代號->名稱 對照表（只抓一次）。"""
    if _NAME_TABLE:
        return
    r = requests.get(
        "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=15
    )
    r.raise_for_status()
    for d in r.json():
        code, name = d.get("Code"), d.get("Name")
        if code and name:
            _NAME_TABLE[code] = name

    # 補上上櫃股票（證交所清單沒有）。失敗也沒關係，只是查不到上櫃公司名稱。
    try:
        r = requests.get(
            "https://api.finmindtrade.com/api/v4/data",
            params={"dataset": "TaiwanStockInfo"},
            headers=_finmind_headers(),
            timeout=20,
        )
        r.raise_for_status()
        for d in r.json().get("data", []):
            if d.get("type") in ("twse", "tpex") and d.get("stock_id") and d.get("stock_name"):
                _NAME_TABLE.setdefault(d["stock_id"], d["stock_name"])
    except (requests.RequestException, ValueError):
        pass


def _normalize(text):
    return text.replace("臺", "台").replace(" ", "").upper()


def find_stock_code(keyword: str):
    """用公司名稱（或名稱的一部分）查股票代號，最多回傳 5 筆。"""
    keyword = keyword.strip()
    try:
        _load_name_table()
    except (requests.RequestException, json.JSONDecodeError) as e:
        return {"error": f"公司清單抓取失敗：{e}"}

    if keyword in _NAME_TABLE:  # 直接輸入代號
        return {"結果": [{"代號": keyword, "名稱": _NAME_TABLE[keyword]}]}

    k = _normalize(keyword)
    exact = [(c, n) for c, n in _NAME_TABLE.items() if _normalize(n) == k]
    partial = [(c, n) for c, n in _NAME_TABLE.items() if k and k in _normalize(n)]
    matches = exact or partial
    if not matches:
        return {"error": f"找不到名稱含「{keyword}」的上市櫃證券"}
    return {"結果": [{"代號": c, "名稱": n} for c, n in matches[:5]]}


# ========== 資料函式 1：個股摘要 ==========
def get_stock_summary(stock_no: str):
    """
    抓個股近兩個月的日成交資料，並由程式計算漲跌幅、均線、區間高低。
    資料來源：證交所 STOCK_DAY（上市）；查不到時改用 FinMind TaiwanStockPrice（上櫃）。
    """
    try:
        name, rows = fetch_stock_rows(stock_no, months=2)
    except (requests.RequestException, json.JSONDecodeError) as e:
        return {"error": f"資料抓取失敗：{e}"}

    closes = [c for c in (to_float(r[6]) for r in rows) if c is not None]
    if len(closes) < 2:
        return {"error": f"查無 {stock_no} 的資料（可能是代號錯誤，或剛上市櫃尚無資料）"}

    last, prev = closes[-1], closes[-2]
    return {
        "股票": name,
        "最新交易日": rows[-1][0],  # 民國年格式，例如 115/12/05
        "收盤價": last,
        "較前一日漲跌幅(%)": round((last - prev) / prev * 100, 2),
        "最新成交量(張)": round((to_float(rows[-1][1]) or 0) / 1000),
        "5日均線": moving_average(closes, 5),
        "20日均線": moving_average(closes, 20),
        "近期最高收盤": max(closes),
        "近期最低收盤": min(closes),
    }


def get_price_series(stock_no: str, months: int = 3):
    """回傳近 months 個月的收盤價序列與 5 日、20 日均線，給圖表使用（不經過 LLM）。"""
    try:
        name, rows = fetch_stock_rows(stock_no, months=months)
    except (requests.RequestException, json.JSONDecodeError) as e:
        return {"error": f"資料抓取失敗：{e}"}

    dates, closes = [], []
    for r in rows:
        c = to_float(r[6])
        if c is not None:
            dates.append(roc_to_iso(r[0]))
            closes.append(c)
    if len(closes) < 2:
        return {"error": f"查無 {stock_no} 的股價資料（可能是代號錯誤，或剛上市櫃尚無資料）"}

    return {
        "名稱": name,
        "日期": dates,
        "收盤": closes,
        "MA5": [moving_average(closes[: i + 1], 5) for i in range(len(closes))],
        "MA20": [moving_average(closes[: i + 1], 20) for i in range(len(closes))],
    }


# ========== 資料函式 2：盤後市場報告 ==========
def get_market_report(top_n: int = 5):
    """用證交所 OpenAPI 的全部個股日成交資料，整理漲幅榜、跌幅榜、成交金額榜。"""
    url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    try:
        r = requests.get(url, timeout=15)
        r.raise_for_status()
        data = r.json()
    except (requests.RequestException, json.JSONDecodeError) as e:
        return {"error": f"資料抓取失敗：{e}"}

    stocks = []
    for d in data:
        code = d.get("Code", "")
        # 只留一般 4 碼股票，排除 ETF(00 開頭)與權證等
        if not (len(code) == 4 and code.isdigit() and not code.startswith("00")):
            continue
        close, change = to_float(d.get("ClosingPrice")), to_float(d.get("Change"))
        volume, value = to_float(d.get("TradeVolume")), to_float(d.get("TradeValue"))
        if None in (close, change, volume, value) or close - change == 0:
            continue
        if volume < 1_000_000:  # 成交量太小的不列入，避免榜單被冷門股佔滿
            continue
        stocks.append({
            "代號": code,
            "名稱": d.get("Name"),
            "收盤價": close,
            "漲跌幅(%)": round(change / (close - change) * 100, 2),
            "成交金額(億)": round(value / 1e8, 1),
        })

    if not stocks:
        return {"error": "今天沒有可用資料（可能尚未收盤或休市）"}

    return {
        "今天日期": today_text(),
        "資料日期": get_latest_trading_date() or "無法確認（請提醒使用者資料可能不是今天的）",
        "漲幅榜": sorted(stocks, key=lambda s: s["漲跌幅(%)"], reverse=True)[:top_n],
        "跌幅榜": sorted(stocks, key=lambda s: s["漲跌幅(%)"])[:top_n],
        "成交金額榜": sorted(stocks, key=lambda s: s["成交金額(億)"], reverse=True)[:top_n],
    }

    # TODO 延伸：
    #  - 三大法人買賣超（FinMind: TaiwanStockInstitutionalInvestorsBuySell）
    #  - 重大訊息（證交所 OpenAPI t187ap04_L）
    #  - 用 matplotlib 畫收盤價與均線圖


# ========== 資料函式 3：三大法人買賣超 ==========
# FinMind 的 name 欄位對應到我們要顯示的法人類別
INVESTOR_GROUPS = {
    "Foreign_Investor": "外資",
    "Foreign_Dealer_Self": "外資",
    "Investment_Trust": "投信",
    "Dealer_self": "自營商",
    "Dealer_Hedging": "自營商",
    # 若實際資料出現其他 name（例如舊資料的 "Dealer"），先印出 rows 檢查再決定要不要加進來
}


def _finmind_headers():
    token = os.getenv("FINMIND_TOKEN")  # 選用
    return {"Authorization": f"Bearer {token}"} if token else {}


def _fetch_foreign_holding(stock_no):
    """
    外資持股比率（%）。資料來源：FinMind TaiwanStockShareholding。
    只有外資有公開的持股比率，投信與自營商沒有。抓不到就回傳 None。
    """
    try:
        r = requests.get(
            "https://api.finmindtrade.com/api/v4/data",
            params={
                "dataset": "TaiwanStockShareholding",
                "data_id": stock_no,
                "start_date": (date.today() - timedelta(days=14)).isoformat(),
            },
            headers=_finmind_headers(),
            timeout=15,
        )
        r.raise_for_status()
        rows = r.json().get("data", [])
        if rows:
            last = max(rows, key=lambda x: x.get("date", ""))
            return {
                "資料日期": last.get("date"),
                "外資持股比率(%)": last.get("ForeignInvestmentSharesRatio"),
                "外資持股上限(%)": last.get("ForeignInvestmentUpperLimitRatio"),
            }
    except (requests.RequestException, json.JSONDecodeError):
        pass
    return None


def _window_stats(daily, dates, volume_by_date, groups):
    """統計一段期間：各法人累計買賣超（張）與佔成交量比重（%）。不含逐日明細。"""
    cumulative = {g: round(sum(daily[d][g] for d in dates)) for g in groups}
    cumulative["三大法人合計"] = round(sum(daily[d][g] for d in dates for g in groups))

    vol_dates = [d for d in dates if d in volume_by_date]
    ratios = None
    if vol_dates:
        total_vol = sum(volume_by_date[d] for d in vol_dates)
        ratios = {
            g: round(sum(daily[d][g] for d in vol_dates) * 1000 / total_vol * 100, 2)
            for g in groups
        }
        ratios["三大法人合計"] = round(
            sum(daily[d][g] for d in vol_dates for g in groups) * 1000 / total_vol * 100, 2
        )
    return {
        "統計區間": f"{dates[0]} ~ {dates[-1]}（共 {len(dates)} 個交易日）",
        "累計買賣超(張)": cumulative,
        "佔成交量(%)": ratios,  # None 代表算不出來
    }


def get_institutional_summary(stock_no: str):
    """
    查詢個股三大法人買賣超，分兩個期間：
      - 近 10 個交易日：有逐日明細，加上累計與佔成交量比重
      - 近 30 個交易日：只有累計與佔成交量比重，不列逐日明細
    資料來源：FinMind TaiwanStockInstitutionalInvestorsBuySell（買賣超 = 買 - 賣，股數換成張）。
    『佔成交量』= 買賣超股數 ÷ 同期成交股數（成交量來自證交所）。
    """
    url = "https://api.finmindtrade.com/api/v4/data"
    params = {
        "dataset": "TaiwanStockInstitutionalInvestorsBuySell",
        "data_id": stock_no,
        # 30 個交易日約 6 週，多抓一些天數以涵蓋連假
        "start_date": (date.today() - timedelta(days=75)).isoformat(),
    }
    try:
        r = requests.get(url, params=params, headers=_finmind_headers(), timeout=15)
        r.raise_for_status()
        rows = r.json().get("data", [])
    except (requests.RequestException, json.JSONDecodeError) as e:
        return {"error": f"資料抓取失敗：{e}"}

    if not rows:
        return {"error": f"查無 {stock_no} 的法人資料（代號錯誤，或今天尚未更新）"}

    # 依日期彙整：{日期: {"外資": 張數, "投信": 張數, "自營商": 張數}}
    daily = {}
    for row in rows:
        group = INVESTOR_GROUPS.get(row.get("name"))
        if group is None:
            continue
        net_lots = (row.get("buy", 0) - row.get("sell", 0)) / 1000
        day = daily.setdefault(row["date"], {"外資": 0, "投信": 0, "自營商": 0})
        day[group] += net_lots

    dates30 = sorted(daily)[-30:]
    if not dates30:
        return {"error": "沒有可用的法人資料"}
    dates10 = dates30[-10:]
    groups = ("外資", "投信", "自營商")

    # 成交量（股）：用來算佔成交量比重，來自證交所 STOCK_DAY
    volume_by_date = {}
    try:
        _, price_rows = fetch_stock_rows(stock_no, months=3)
        for pr in price_rows:
            v = to_float(pr[1])
            if v:
                volume_by_date[roc_to_iso(pr[0])] = v
    except (requests.RequestException, json.JSONDecodeError, ValueError):
        pass  # 抓不到成交量就不算佔比，不影響買賣超資料

    # 近 10 日：逐日明細（含每日佔成交量比重）
    table = []
    for d in dates10:
        entry = {"日期": d, **{g: round(daily[d][g]) for g in groups}}
        vol = volume_by_date.get(d)
        if vol:
            for g in groups:
                entry[f"{g}佔成交量(%)"] = round(daily[d][g] * 1000 / vol * 100, 2)
            entry["三大法人合計佔成交量(%)"] = round(
                sum(daily[d][g] for g in groups) * 1000 / vol * 100, 2
            )
        table.append(entry)

    stats10 = _window_stats(daily, dates10, volume_by_date, groups)
    stats10["每日買賣超"] = table
    stats30 = _window_stats(daily, dates30, volume_by_date, groups)  # 不放逐日明細

    # 外資連續買超 / 賣超天數（從最新一天往回數，正負號相同才算，最多看 30 日）
    streak, direction = 0, 0
    for d in reversed(dates30):
        v = daily[d]["外資"]
        sign = 1 if v > 0 else -1 if v < 0 else 0
        if sign == 0 or (direction and sign != direction):
            break
        direction = sign
        streak += 1
    streak_text = "無明顯連續" if streak == 0 else f"連續{'買超' if direction > 0 else '賣超'}{streak}天"

    return {
        "股票代號": stock_no,
        "單位": "張",
        "近10日": stats10,
        "近30日": stats30,
        "外資連續狀況": streak_text,
        "外資持股": _fetch_foreign_holding(stock_no),  # None 代表抓不到
        "說明": (
            "『佔成交量』= 法人買賣超股數 ÷ 同期成交股數，正數是買超、負數是賣超，"
            "不是持股比例。持股比率只有外資有公開資料，投信與自營商沒有。"
            "近30日只提供累計數字，沒有逐日明細。"
        ),
    }


def format_institutional_text(inst):
    """
    把 get_institutional_summary 的結果排成純文字表，直接顯示在視窗裡（不經過 AI）。
    近 10 日列出每天的買賣超，近 30 日只列累計。
    """
    if "error" in inst:
        return inst["error"]
    w10, w30 = inst["近10日"], inst["近30日"]

    def sgn(v):
        return f"{v:+,}"

    lines = ["【近10日每日買賣超（張）】"]
    for row in w10["每日買賣超"]:
        ratio = row.get("外資佔成交量(%)")
        ratio_text = f"（佔成交量 {ratio:+.2f}%）" if ratio is not None else ""
        lines.append(
            f"{row['日期']}：外資 {sgn(row['外資'])} 張{ratio_text}"
            f"｜投信 {sgn(row['投信'])} 張｜自營商 {sgn(row['自營商'])} 張"
        )

    def total_line(name, window):
        c, r = window["累計買賣超(張)"], window["佔成交量(%)"]
        text = (
            f"{name}累計：外資 {sgn(c['外資'])}、投信 {sgn(c['投信'])}、"
            f"自營商 {sgn(c['自營商'])}、合計 {sgn(c['三大法人合計'])} 張"
        )
        if r:
            text += (
                f"\n佔成交量：外資 {r['外資']:+.2f}%、投信 {r['投信']:+.2f}%、"
                f"自營商 {r['自營商']:+.2f}%、合計 {r['三大法人合計']:+.2f}%"
            )
        return text

    lines += ["", "【區間累計】", total_line("近10日", w10), total_line("近30日（不列逐日）", w30)]
    return "\n".join(lines)


# ========== Function calling 設定 ==========
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "find_stock_code",
            "description": "用公司名稱（例如 台積電、鴻海）查詢股票代號；使用者沒給代號時必須先呼叫",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "公司名稱或名稱的一部分"}
                },
                "required": ["keyword"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_stock_summary",
            "description": "查詢單一股票（上市或上櫃）近期的收盤價、漲跌幅、成交量與均線",
            "parameters": {
                "type": "object",
                "properties": {
                    "stock_no": {"type": "string", "description": "股票代號，例如 2330"}
                },
                "required": ["stock_no"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_market_report",
            "description": "取得最新交易日的市場報告：漲幅榜、跌幅榜、成交金額榜",
            "parameters": {
                "type": "object",
                "properties": {
                    "top_n": {"type": "integer", "description": "每個榜單列出幾檔，預設 5"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_institutional_summary",
            "description": "查詢個股三大法人（外資、投信、自營商）買賣超：近10日有逐日明細，近30日只有累計；都含佔成交量比重，另有外資連買連賣天數與外資持股比率",
            "parameters": {
                "type": "object",
                "properties": {
                    "stock_no": {"type": "string", "description": "股票代號，例如 2330"},
                },
                "required": ["stock_no"],
            },
        },
    },
]
FUNCTIONS = {
    "find_stock_code": find_stock_code,
    "get_stock_summary": get_stock_summary,
    "get_market_report": get_market_report,
    "get_institutional_summary": get_institutional_summary,
}


# ========== 對話核心 ==========
def ask_bot(messages):
    """送出對話；若 LLM 要求呼叫工具，就執行後把結果回傳，直到得到最終文字回答。"""
    try:
        resp = client.chat.completions.create(
            model=MODEL, messages=messages, tools=TOOLS, temperature=0.3
        )
        msg = resp.choices[0].message
        while msg.tool_calls:
            messages.append(msg)
            for call in msg.tool_calls:
                func = FUNCTIONS.get(call.function.name)
                args = json.loads(call.function.arguments or "{}")
                result = func(**args) if func else {"error": "未知的工具"}
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(result, ensure_ascii=False),
                })
            resp = client.chat.completions.create(
                model=MODEL, messages=messages, tools=TOOLS, temperature=0.3
            )
            msg = resp.choices[0].message
        messages.append({"role": "assistant", "content": msg.content})
        return (msg.content or "（沒有回應）") + DISCLAIMER
    except Exception as e:  # 簡化處理；正式版可分開處理 OpenAI 與網路錯誤
        return f"發生錯誤：{e}"


# ========== 主程式 ==========
if __name__ == "__main__":
    if not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("請先設定環境變數 OPENAI_API_KEY")

    print("台股 AI 小助理（輸入 q 結束）")
    print("範例：「幫我看 2330 最近的狀況」「今天盤後有什麼重點？」「外資最近有在買 2317 嗎？」")
    history = [{"role": "system", "content": SYSTEM_PROMPT}]
    while True:
        question = input("\n你：").strip()
        if question.lower() == "q":
            break
        if not question:
            continue
        history.append({"role": "user", "content": question})
        print("\n機器人：" + ask_bot(history))
        print("-" * 20)