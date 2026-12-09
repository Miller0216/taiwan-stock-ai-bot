"""
圖表模組：只負責畫圖（matplotlib），不含視窗與網路程式，方便單獨測試。
資料格式來自 stock_bot.py 的 get_price_series / get_institutional_summary / get_market_report。
"""

import matplotlib
from matplotlib import font_manager
from matplotlib.patches import Patch

# 依序挑第一個電腦上有安裝的繁體中文字型（Windows → Mac → Linux）
FONT_CANDIDATES = [
    "Microsoft JhengHei",   # 微軟正黑體（Windows）
    "PingFang TC",          # 蘋方（Mac）
    "Noto Sans CJK TC",     # 思源黑體（Linux 或另外安裝）
    "Heiti TC",
    "Arial Unicode MS",
]


def pick_font():
    installed = {f.name for f in font_manager.fontManager.ttflist}
    for name in FONT_CANDIDATES:
        if name in installed:
            return name
    return "sans-serif"


matplotlib.rcParams.update({
    "font.sans-serif": [pick_font()] + FONT_CANDIDATES + ["sans-serif"],
    "axes.unicode_minus": False,        # 讓負號正常顯示
    "font.size": 10,
    "axes.titlesize": 12,
    "axes.titleweight": "bold",
    "axes.titlelocation": "left",       # 標題靠左，看起來比較俐落
    "axes.titlepad": 10,
    "axes.titlecolor": "#222222",
    "axes.edgecolor": "#cccccc",
    "axes.spines.top": False,           # 拿掉上、右邊框
    "axes.spines.right": False,
    "axes.labelcolor": "#555555",
    "xtick.color": "#555555",
    "ytick.color": "#555555",
    "xtick.labelsize": 9,
    "ytick.labelsize": 9,
    "grid.color": "#e6e6e6",
    "grid.linewidth": 0.8,
    "legend.frameon": False,
    "figure.facecolor": "white",
})

UP, DOWN = "#d94a3d", "#2e9d5b"  # 台股習慣：紅色代表漲／買超，綠色代表跌／賣超
SHOW_DAYS = 60  # 圖上最多顯示幾個交易日


def show_message(fig, text):
    """整張圖只顯示一段文字（提示或錯誤訊息）。"""
    fig.clear()
    fig.text(0.5, 0.5, text, ha="center", va="center", fontsize=13, color="#777777")


def _set_date_ticks(ax, labels, max_ticks=8):
    """x 軸用索引畫，再手動挑幾個日期當刻度（避免日期擠在一起）。"""
    step = max(1, -(-len(labels) // max_ticks))  # 無條件進位，確保刻度不超過 max_ticks 個
    ticks = list(range(0, len(labels), step))
    ax.set_xticks(ticks)
    ax.set_xticklabels([labels[i][5:] for i in ticks], fontsize=9)  # 只顯示 月-日


def draw_stock(fig, series, inst):
    """上圖：收盤價 + 均線。中圖：外資近 10 日逐日買賣超。下圖：各法人佔成交量比重（近 10 日 vs 近 30 日）。"""
    if "error" in series:
        show_message(fig, series["error"])
        return

    fig.clear()
    grid = fig.add_gridspec(3, 1, height_ratios=[3, 2, 1.8])
    ax1 = fig.add_subplot(grid[0])
    ax2 = fig.add_subplot(grid[1])
    ax3 = fig.add_subplot(grid[2])

    # --- 上圖：股價與均線 ---
    dates = series["日期"][-SHOW_DAYS:]
    closes = series["收盤"][-SHOW_DAYS:]
    nan = float("nan")
    ma5 = [v if v is not None else nan for v in series["MA5"][-SHOW_DAYS:]]
    ma20 = [v if v is not None else nan for v in series["MA20"][-SHOW_DAYS:]]
    x = list(range(len(dates)))
    ax1.plot(x, closes, color="#1f4e79", linewidth=2.0, label="收盤價")
    ax1.plot(x, ma5, color="#f0a30a", linewidth=1.2, label="5日均線")
    ax1.plot(x, ma20, color="#7a4fb5", linewidth=1.2, label="20日均線")
    ax1.set_title(f"{series['名稱']}　收盤價與均線")
    ax1.grid(alpha=0.25)
    ax1.legend(loc="best", fontsize=9)
    _set_date_ticks(ax1, dates)

    # --- 下圖：外資買賣超 ---
    if "error" in inst:
        for ax in (ax2, ax3):
            ax.text(0.5, 0.5, inst["error"], ha="center", va="center", transform=ax.transAxes)
            ax.set_axis_off()
    else:
        w10, w30 = inst["近10日"], inst["近30日"]

        # --- 中圖：外資近 10 日逐日買賣超（標題附近 30 日累計）---
        table = w10["每日買賣超"]
        labels = [row["日期"] for row in table]
        values = [row["外資"] for row in table]
        ax2.bar(range(len(values)), values, color=[UP if v >= 0 else DOWN for v in values])
        ax2.axhline(0, color="#888888", linewidth=0.8)
        total30 = w30["累計買賣超(張)"]["外資"]
        ax2.set_title(f"外資買賣超（張）　近10日逐日｜近30日累計 {total30:+,} 張")
        ax2.grid(alpha=0.25, axis="y")
        _set_date_ticks(ax2, labels)

        # --- 下圖：各法人買賣超佔成交量（%），近 10 日 vs 近 30 日 ---
        r10, r30 = w10["佔成交量(%)"], w30["佔成交量(%)"]
        holding = (inst.get("外資持股") or {}).get("外資持股比率(%)")
        suffix = f"｜外資持股比率 {holding}%" if holding is not None else ""
        if r10 and r30:
            names = list(r10.keys())  # 外資、投信、自營商、三大法人合計
            xs = range(len(names))
            width = 0.38
            for offset, ratios, alpha in ((-width / 2, r10, 1.0), (width / 2, r30, 0.45)):
                vals = [ratios[n] for n in names]
                bars = ax3.bar([x + offset for x in xs], vals, width,
                               color=[UP if v >= 0 else DOWN for v in vals], alpha=alpha)
                for bar, v in zip(bars, vals):
                    ax3.text(bar.get_x() + bar.get_width() / 2, v, f"{v:+.2f}",
                             ha="center", va="bottom" if v >= 0 else "top", fontsize=9)
            ax3.set_xticks(list(xs))
            ax3.set_xticklabels(names, fontsize=9)
            ax3.axhline(0, color="#888888", linewidth=0.8)
            ax3.margins(y=0.25)
            ax3.grid(alpha=0.25, axis="y")
            ax3.set_title(f"買賣超佔成交量（%）{suffix}")
            ax3.legend(
                handles=[Patch(color="#888888", label="近10日"),
                         Patch(color="#888888", alpha=0.45, label="近30日")],
                loc="upper right", bbox_to_anchor=(1.0, 1.22), ncol=2, fontsize=9,
            )  # 圖例放在標題同一列的右側，避免蓋到長條上的數字
        else:
            ax3.text(0.5, 0.5, "算不出佔成交量比重（成交量資料抓取失敗）",
                     ha="center", va="center", transform=ax3.transAxes)
            ax3.set_axis_off()

    fig.tight_layout()


def draw_market(fig, report):
    """上圖：漲幅榜。下圖：跌幅榜。"""
    if "error" in report:
        show_message(fig, report["error"])
        return

    fig.clear()
    data_date = str(report.get("資料日期", ""))
    data_date = data_date if len(data_date) <= 12 else "日期未確認"
    fig.suptitle(f"盤後市場概況（資料日期 {data_date}）", fontsize=14, fontweight="bold")

    for i, (key, color) in enumerate((("漲幅榜", UP), ("跌幅榜", DOWN)), start=1):
        ax = fig.add_subplot(2, 1, i)
        items = report[key][::-1]  # 反轉，讓第一名畫在最上面
        names = [f"{s['代號']} {s['名稱']}" for s in items]
        pcts = [s["漲跌幅(%)"] for s in items]
        bars = ax.barh(names, pcts, color=color)
        for bar, pct in zip(bars, pcts):
            ax.text(
                bar.get_width(), bar.get_y() + bar.get_height() / 2,
                f" {pct:+.2f}%", va="center",
                ha="left" if pct >= 0 else "right", fontsize=9,
            )
        ax.set_title(f"{key}（%，成交量 1000 張以上）")
        ax.grid(alpha=0.25, axis="x")
        ax.margins(x=0.2)

    fig.tight_layout(rect=(0, 0, 1, 0.95))