"""Одна виртуальная серия с живым графиком M1 и журналом на Windows."""
import asyncio
import json
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from queue import SimpleQueue

from dotenv import load_dotenv

from paper import DATA, PaperSession, selected_account
from strategy import GRID_CELLS, MAX_ENTRIES, STEP


BG, PANEL, TEXT, MUTED = "#0c1421", "#131f30", "#eff5ff", "#a0b1c7"
GREEN, RED, GOLD = "#40d9af", "#ff7986", "#f4c86d"


def clock(seconds, fmt="%H:%M:%S"):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime(fmt)


class MonitorFeed:
    """Передаёт данные из единственного потока MT5 в интерфейс."""

    def __init__(self):
        self.queue = SimpleQueue()
        self.count = 0
        self.saved_at = 0

    def start(self, feed):
        rates = feed.mt5.copy_rates_from_pos(feed.symbol, feed.mt5.TIMEFRAME_M1, 0, 45)
        feed.check()
        if rates is None or not len(rates):
            raise RuntimeError("Нет истории M1 в MT5")
        bars = {int(r["time"]): [float(r[k]) for k in ("open", "high", "low", "close")]
                for r in rates}
        self.queue.put(("history", (feed.symbol, bars)))

    def update(self, tick, series, event):
        self.count += 1
        net = series.result if series.result is not None else series.terms.net(series.positions, tick)
        self.queue.put(("tick", (tick, series.positions, event, net, self.count)))
        # Небольшой файл позволяет проверить ход теста, не занимая подключение MT5.
        if event or time.monotonic() - self.saved_at >= 2:
            record = dict(time=clock(tick.time_ms / 1000), ticks=self.count,
                          bid=tick.bid, ask=tick.ask, net_usd=net,
                          open_positions=len(series.positions), closed=series.result is not None)
            tmp = DATA / "monitor.tmp"
            try:
                tmp.write_text(json.dumps(record, default=str), encoding="utf-8")
                tmp.replace(DATA / "monitor.json")
            except OSError:
                pass
            self.saved_at = time.monotonic()


class Window:
    def __init__(self, root, session):
        self.root, self.session = root, session
        self.bars = {}
        self.running = True
        self.last = None
        self.symbol = "XAUUSD"
        root.title("XAUUSD  •  M1  |  Виртуальная серия MT5")
        root.configure(bg=BG)
        root.geometry("940x690")
        root.minsize(790, 630)
        header = tk.Frame(root, bg=BG)
        header.pack(fill="x", padx=22, pady=(16, 8))
        self.title = self.label(header, "XAUUSD    M1", 17, GOLD)
        self.title.pack(side="left")
        self.label(header, "ДЕМО     /     ВИРТУАЛЬНЫЕ СДЕЛКИ", 10, MUTED).pack(side="right")
        numbers = tk.Frame(root, bg=BG)
        numbers.pack(fill="x", padx=22)
        self.price = self.label(numbers, "Подключение к MT5…", 15, TEXT)
        self.price.pack(side="left")
        self.pnl = self.label(numbers, "", 15, TEXT)
        self.pnl.pack(side="right")
        self.detail = self.label(root, "Ожидание свежего тика", 10, MUTED)
        self.detail.pack(anchor="w", padx=22, pady=6)
        self.canvas = tk.Canvas(root, bg=PANEL, highlightthickness=0, height=260)
        self.canvas.pack(fill="both", expand=True, padx=22)
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.levels = self.label(root, f"Шаг {GRID_CELLS} клеток ({STEP})    •    Лимит {MAX_ENTRIES} входов", 11, GOLD)
        self.levels.pack(anchor="w", padx=22, pady=8)
        self.log = tk.Listbox(root, height=7, font=("Consolas", 11), bg=PANEL, fg=TEXT,
                              borderwidth=0, highlightthickness=0, activestyle="none")
        self.log.pack(fill="x", padx=22)
        bottom = tk.Frame(root, bg=BG)
        bottom.pack(fill="x", padx=22, pady=12)
        self.button = tk.Button(bottom, text="Пауза входов", command=self.toggle,
                                bg=GOLD, fg=BG, relief="flat", padx=14, pady=5)
        self.button.pack(side="right")
        self.message = self.label(bottom, "Заявки брокеру не отправляются", 10, MUTED)
        self.message.pack(side="left")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.refresh)

    @staticmethod
    def label(parent, text, size, color):
        return tk.Label(parent, text=text, bg=BG, fg=color, font=("Segoe UI", size, "bold"))

    def toggle(self):
        pause = self.session.pause
        if pause.is_set():
            pause.clear()
            self.button.config(text="Пауза входов")
            self.message.config(text="Новые входы разрешены")
        else:
            pause.set()
            self.button.config(text="Возобновить")
            self.message.config(text="Входы на паузе. Проверка выхода продолжается")

    def close(self):
        self.session.stop.set()
        if self.running:
            self.root.after(150, self.close)
        else:
            self.root.destroy()

    def refresh(self):
        queue = self.session.observer.queue
        changed = False
        while not queue.empty():
            kind, data = queue.get()
            changed = True
            if kind == "history":
                self.symbol, self.bars = data
                self.title.config(text=f"{self.symbol}    M1")
            elif kind == "tick":
                self.tick(*data)
            else:
                self.running = False
                self.message.config(text=data, fg=GOLD, wraplength=580, justify="left")
                self.button.config(text="Закрыть", command=self.close)
        if changed:
            self.draw()
        if self.running:
            self.root.after(120, self.refresh)

    def tick(self, tick, positions, event, net, count):
        minute = tick.time_ms // 60000 * 60
        bid = float(tick.bid)
        bar = self.bars.setdefault(minute, [bid] * 4)
        bar[1], bar[2], bar[3] = max(bar[1], bid), min(bar[2], bid), bid
        if len(self.bars) > 45:
            del self.bars[min(self.bars)]
        self.last = positions[-1] if positions else None
        self.price.config(text=f"Bid  {tick.bid:.2f}      Ask  {tick.ask:.2f}")
        self.pnl.config(text=f"Итог   {net:+.2f} USD", fg=GREEN if net >= 0 else RED)
        stamp = clock(tick.time_ms / 1000)
        self.detail.config(text=f"{stamp} MT5     •     Тиков {count}     •     "
                                f"Спред {tick.ask - tick.bid:.2f}     •     Открыто {len(positions)}/{MAX_ENTRIES}")
        if self.last:
            last = self.last
            mult = 1 if last.side == "BUY" else -1
            check = "Bid" if mult == 1 else "Ask"
            reverse = "SELL" if mult == 1 else "BUY"
            action = f"{reverse} при {check} {last.price - mult * STEP:.2f}"
            if len(positions) == MAX_ENTRIES:
                action = "Лимит входов"
            self.levels.config(text=f"{last.side} {last.lots} @ {last.price:.2f}     •     {action}"
                                    f"     •     Проверка выхода при {check} {last.price + mult * STEP:.2f}")
        elif event:
            self.levels.config(text="Все виртуальные позиции серии закрыты")
        if event:
            self.log.insert("end", f" {stamp}   {event}")
            self.log.itemconfig("end", fg=RED if event.action == "SELL" else GREEN)
            self.log.see("end")

    def draw(self):
        if not self.bars:
            return
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width() - 88, c.winfo_height() - 48
        if min(w, h) <= 0:
            return
        bars = sorted(self.bars.items())
        prices = [p for _, bar in bars for p in bar]
        if self.last:
            prices.append(float(self.last.price))
        lo, hi = min(prices) - .2, max(prices) + .2

        def y(price):
            return 16 + (hi - price) * h / (hi - lo)

        for i in range(5):
            value = lo + (hi - lo) * i / 4
            c.create_line(12, y(value), w + 12, y(value), fill="#27374c")
            c.create_text(w + 20, y(value), text=f"{value:.2f}", anchor="w", fill=MUTED)
        step = w / len(bars)
        for i, (minute, (o, high, low, close)) in enumerate(bars):
            x = 12 + (i + .5) * step
            color = GREEN if close >= o else RED
            c.create_line(x, y(high), x, y(low), fill=color)
            c.create_rectangle(x - .31 * step, y(max(o, close)), x + .31 * step,
                               max(y(min(o, close)), y(max(o, close)) + 1), fill=color, outline="")
            if i % 6 == 1:
                c.create_text(x, h + 32, text=clock(minute, "%H:%M"), fill=MUTED)
        if self.last:
            level = y(float(self.last.price))
            c.create_line(12, level, w + 12, level, fill=GOLD, dash=(5, 3))
            c.create_text(16, level - 10, text=f"{self.last.side} {self.last.price:.2f}",
                          anchor="w", fill=GOLD)


def run(session):
    try:
        account = asyncio.run(selected_account())
        session.run(account)
        status = "Серия завершена. Автоперезапуск отключён" if not session.stop.is_set() else "Остановлено"
    except (RuntimeError, ValueError) as exc:
        status = str(exc)
    except Exception as exc:
        status = f"Ошибка {type(exc).__name__}"
    session.observer.queue.put(("end", status))


if __name__ == "__main__":
    load_dotenv()
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    root = tk.Tk()
    session = PaperSession(MonitorFeed())
    Window(root, session)
    threading.Thread(target=run, args=(session,), daemon=True).start()
    root.mainloop()
