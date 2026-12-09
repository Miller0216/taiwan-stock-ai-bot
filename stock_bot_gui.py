"""
台股 AI 小助理：桌面視窗版（Tkinter）
左邊是圖表，右邊是 AI 的白話說明，下方可以直接用聊天方式提問。

使用方式：
    1. stock_bot.py、stock_charts.py、stock_bot_gui.py 放在同一個資料夾
    2. pip install openai requests matplotlib
    3. 設定環境變數 OPENAI_API_KEY（說明見 stock_bot.py）
    4. python stock_bot_gui.py
"""

import os
import queue
import re
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox, scrolledtext, ttk

# stock_bot 一匯入就會建立 OpenAI 連線，沒有金鑰會直接報錯，所以先檢查
if not os.getenv("OPENAI_API_KEY"):
    _root = tk.Tk()
    _root.withdraw()
    messagebox.showerror("缺少金鑰", "請先設定環境變數 OPENAI_API_KEY 之後再執行。")
    raise SystemExit

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

import stock_bot as sb
import stock_charts as charts


APP_VERSION = "2026-12-09-d"  # 用來確認執行的是不是最新檔案


class StockApp:
    def __init__(self, root):
        self.root = root
        root.title(f"台股 AI 小助理（版本 {APP_VERSION}）")
        root.geometry("1180x720")
        self._setup_fonts()

        self.history = [{"role": "system", "content": sb.SYSTEM_PROMPT}]
        self.events = queue.Queue()  # 背景執行緒把結果放進來，主執行緒再更新畫面
        self.busy = False

        self._build_ui()
        self.root.after(100, self._poll)

    # ---------- 畫面 ----------
    def _setup_fonts(self):
        """挑一個電腦上有的繁體中文字型，統一套用到按鈕、標籤與文字區。"""
        installed = set(tkfont.families())
        candidates = ["Microsoft JhengHei UI", "Microsoft JhengHei", "PingFang TC", "Noto Sans CJK TC"]
        family = next((f for f in candidates if f in installed), "TkDefaultFont")
        for name in ("TkDefaultFont", "TkTextFont"):
            tkfont.nametofont(name).configure(family=family, size=11)
        self.text_font = (family, 12)

    def _build_ui(self):
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="股票代號或名稱：").pack(side="left")
        self.entry = ttk.Entry(top, width=16)
        self.entry.pack(side="left", padx=4)
        self.entry.bind("<Return>", lambda e: self.on_query())
        self.entry.focus()
        self.btn_query = ttk.Button(top, text="查詢個股", command=self.on_query)
        self.btn_query.pack(side="left", padx=2)
        self.btn_market = ttk.Button(top, text="盤後報告", command=self.on_market)
        self.btn_market.pack(side="left", padx=2)
        self.status = ttk.Label(top, text="就緒")
        self.status.pack(side="right")

        body = ttk.PanedWindow(self.root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=8)
        left, right = ttk.Frame(body), ttk.Frame(body)
        body.add(left, weight=3)
        body.add(right, weight=2)

        self.fig = Figure(figsize=(6.6, 6.2), dpi=100)
        self.canvas = FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        charts.show_message(self.fig, "輸入股票代號或名稱後按「查詢個股」\n或直接按「盤後報告」")
        self.canvas.draw()

        self.text = scrolledtext.ScrolledText(right, wrap="word", font=self.text_font, spacing1=2, spacing3=4, padx=8, pady=6, state="disabled")
        self.text.pack(fill="both", expand=True)
        family = self.text_font[0]
        self.text.tag_configure("bold", font=(family, 12, "bold"))
        self.text.tag_configure("h1", font=(family, 14, "bold"), spacing1=10, spacing3=4)
        self.text.tag_configure("h2", font=(family, 13, "bold"), spacing1=8, spacing3=2)

        bottom = ttk.Frame(self.root, padding=8)
        bottom.pack(fill="x")
        ttk.Label(bottom, text="直接問：").pack(side="left")
        self.chat_entry = ttk.Entry(bottom)
        self.chat_entry.pack(side="left", fill="x", expand=True, padx=4)
        self.chat_entry.bind("<Return>", lambda e: self.on_chat())
        self.btn_chat = ttk.Button(bottom, text="送出", command=self.on_chat)
        self.btn_chat.pack(side="left")

        self.buttons = [self.btn_query, self.btn_market, self.btn_chat]

    def _append(self, text):
        """
        顯示文字。AI 偶爾還是會輸出 Markdown 符號（# ** - 等），
        這裡把它們轉成視窗裡的粗體與項目符號，畫面上就不會看到這些符號。
        """
        self.text.configure(state="normal")
        for line in text.split("\n"):
            line = line.replace("`", "")
            tag = None
            heading = re.match(r"^\s*(#{1,6})\s+(.*)$", line)
            if re.match(r"^【.*】$", line):  # 【小標題】整行用粗體
                tag = "h2"
            elif heading:
                tag = "h1" if len(heading.group(1)) <= 2 else "h2"
                line = heading.group(2)
            else:
                line = re.sub(r"^\s*[-*\u2013\u2022]\s+", "\u2022 ", line)  # - * – • 開頭 -> •
            for part in re.split(r"(\*\*[^*]+\*\*)", line):  # **粗體**
                if len(part) > 4 and part.startswith("**") and part.endswith("**"):
                    self.text.insert("end", part[2:-2], (tag, "bold") if tag else ("bold",))
                else:
                    self.text.insert("end", part, (tag,) if tag else ())
            self.text.insert("end", "\n")
        self.text.see("end")
        self.text.configure(state="disabled")

    def _set_busy(self, busy, message="就緒"):
        self.busy = busy
        self.status.configure(text=message)
        for b in self.buttons:
            b.configure(state="disabled" if busy else "normal")

    # ---------- 按鈕事件（都在主執行緒，實際工作丟給背景執行緒）----------
    def _start(self, message, target, *args):
        if self.busy:
            return
        self._set_busy(True, message)
        threading.Thread(target=self._safe_run, args=(target, *args), daemon=True).start()

    def _safe_run(self, target, *args):
        try:
            target(*args)
        except Exception as e:  # 背景發生任何錯誤都顯示出來，不讓視窗卡住
            self.events.put(("text", f"發生錯誤：{e}"))
        finally:
            self.events.put(("done",))

    def on_query(self):
        self._start("查詢中…", self._work_query, self.entry.get().strip())

    def on_market(self):
        self._start("產生盤後報告中…", self._work_market)

    def on_chat(self):
        question = self.chat_entry.get().strip()
        if not question or self.busy:
            return
        self.chat_entry.delete(0, "end")
        self._append(f"你：{question}\n")
        self._start("思考中…", self._work_chat, question)

    # ---------- 背景工作（不可直接碰畫面，只能 put 到 events）----------
    def _ask(self, prompt):
        self.history.append({"role": "user", "content": prompt})
        return sb.ask_bot(self.history)

    def _resolve(self, text):
        """把使用者輸入的代號或名稱變成股票代號。回傳 (代號, 錯誤訊息)。"""
        if not text:
            return None, "請先輸入股票代號或公司名稱。"
        if text.isdigit():
            return text, None
        result = sb.find_stock_code(text)
        if "error" in result:
            return None, result["error"]
        items = result["結果"]
        if len(items) == 1:
            return items[0]["代號"], None
        listing = "、".join(f"{i['代號']} {i['名稱']}" for i in items)
        return None, f"找到多檔符合的證券：{listing}\n請改輸入股票代號。"

    def _work_query(self, text):
        code, error = self._resolve(text)
        if code is None:
            self.events.put(("text", error))
            return
        series = sb.get_price_series(code)
        inst = sb.get_institutional_summary(code)
        self.events.put(("stock_chart", series, inst))
        self.events.put(("text", f"【{code} 三大法人買賣超】\n{sb.format_institutional_text(inst)}\n"))
        answer = self._ask(f"請用白話說明股票代號 {code} 近期的股價走勢，以及三大法人在近10日與近30日的買賣超與佔成交量比重（可比較兩個期間的差異），並提到外資持股比率。")
        self.events.put(("text", f"【查詢 {code}】\n{answer}\n" + "-" * 30))

    def _work_market(self):
        report = sb.get_market_report()
        self.events.put(("market_chart", report))
        answer = self._ask("今天盤後有什麼重點？")
        self.events.put(("text", f"【盤後報告】\n{answer}\n" + "-" * 30))

    def _work_chat(self, question):
        answer = self._ask(question)
        self.events.put(("text", f"機器人：{answer}\n" + "-" * 30))

    # ---------- 主執行緒：定時檢查背景傳來的結果 ----------
    def _poll(self):
        while not self.events.empty():
            kind, *payload = self.events.get_nowait()
            if kind == "text":
                self._append(payload[0])
            elif kind == "stock_chart":
                charts.draw_stock(self.fig, *payload)
                self.canvas.draw()
            elif kind == "market_chart":
                charts.draw_market(self.fig, *payload)
                self.canvas.draw()
            elif kind == "done":
                self._set_busy(False)
        self.root.after(100, self._poll)


if __name__ == "__main__":
    window = tk.Tk()
    # 三個檔案要是同一版；有舊檔就直接說明是哪一個，不要等到查詢時才出現難懂的錯誤
    stale = []
    if not hasattr(sb, "format_institutional_text"):
        stale.append("stock_bot.py")
    if not hasattr(charts, "pick_font"):
        stale.append("stock_charts.py")
    if stale:
        window.withdraw()
        messagebox.showerror(
            "檔案版本不一致",
            "下列檔案不是最新版，請重新覆蓋：\n" + "\n".join(stale)
            + f"\n\n目前載入的 stock_bot.py 位置：\n{sb.__file__}",
        )
        raise SystemExit
    StockApp(window)
    window.mainloop()