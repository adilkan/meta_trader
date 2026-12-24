"""Один локальный обработчик виртуальной серии для CLI и Telegram."""
import asyncio
import json
import os
import threading
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from uuid import uuid4

from database import Account, AccountStore
from mt5_runner.core import connect
from mt5_runner.quotes import DemoFeed
from strategy import MAX_ENTRIES, STEP, Series


DATA = Path(__file__).resolve().parent / "paper_data"


async def selected_account(store=None, login=None):
    configured = os.getenv("MT5_LOGIN")
    server, password = os.getenv("MT5_SERVER"), os.getenv("MT5_PASSWORD")
    attach = os.getenv("MT5_ATTACH_ONLY") == "1"
    if attach or server or password:
        if not (configured and server and (attach or password)):
            raise ValueError("Укажите MT5_LOGIN, MT5_SERVER и MT5_PASSWORD вместе")
        if login is not None and login != int(configured):
            raise ValueError("Логин отличается от MT5_LOGIN в .env")
        account = Account(int(configured), server, None if attach else password)
    else:
        own_store = store is None
        if own_store:
            store = AccountStore()
        try:
            if login is not None or configured:
                account = await store.get(login if login is not None else int(configured))
            else:
                accounts = await store.all()
                if len(accounts) != 1:
                    raise ValueError("Добавьте один счёт или задайте MT5_LOGIN")
                account = next(iter(accounts.values()))
        finally:
            if own_store:
                await store.close()
    if account.login <= 0:
        raise ValueError("Нужен положительный номер счёта")
    override = os.getenv("MT5_TERMINAL_PATH")
    if override:
        account = replace(account, terminal_path=None if override == "-" else override)
    if account.terminal_path and not Path(account.terminal_path).is_file():
        raise ValueError("Проверьте путь к terminal64.exe или задайте MT5_TERMINAL_PATH в .env")
    return account


@contextmanager
def exclusive_runner():
    DATA.mkdir(exist_ok=True)
    with (DATA / "runner.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Обработчик серии уже запущен") from exc
        yield


class PaperSession:
    def __init__(self, observer=None):
        self.observer = observer
        self.pause = threading.Event()
        self.stop = threading.Event()
        self.status = "Ожидание первой свежей котировки"

    def run(self, account, *, quote_only=False):
        symbol = os.getenv("MT5_SYMBOL", "XAUUSD")
        with exclusive_runner(), connect(account) as mt5:
            feed = DemoFeed(mt5, account, symbol)
            print(f"Демо {symbol} | {feed.terms}", flush=True)
            if quote_only:
                while not self.stop.is_set():
                    ticks = feed.poll()
                    if ticks:
                        print(ticks[-1], flush=True)
                        return
                    self.stop.wait(0.2)
                return
            if self.observer:
                self.observer.start(feed)
            self.process(feed, DATA / f"{uuid4().hex}.jsonl")

    def process(self, feed, path):
        with path.open("x", encoding="utf-8") as journal:
            def save(record):
                journal.write(json.dumps(record, default=str, ensure_ascii=False) + "\n")
                journal.flush()
                os.fsync(journal.fileno())

            def confirm(execution):
                save(asdict(execution))
                return True

            save(dict(symbol=feed.symbol, terms=asdict(feed.terms), action="START", step=STEP))
            series = Series(feed.terms, confirm)
            while not self.stop.is_set():
                for tick in feed.poll():
                    if self.stop.is_set():
                        return
                    series.paused = self.pause.is_set()
                    event = series.on_tick(tick)
                    if event:
                        print(event, flush=True)
                    if self.observer:
                        self.observer.update(tick, series, event)
                    if series.result is not None:
                        self.status = str(event)
                        return
                    positions = series.positions
                    if positions:
                        last = positions[-1]
                        self.status = (
                            f"Виртуально {feed.symbol} | Bid {tick.bid} Ask {tick.ask}\n"
                            f"Входов {len(positions)}/{MAX_ENTRIES}, "
                            f"последний {last.side} {last.lots} @ {last.price}\n"
                            f"При закрытии {feed.terms.net(positions, tick):f} USD"
                        )
                self.stop.wait(0.2)


class PaperController:
    """Telegram управляет одним потоком MT5. Повторный /run не сбрасывает серию."""

    def __init__(self):
        self.session = None
        self.task = None
        self.lock = asyncio.Lock()

    async def _worker(self, session, account):
        try:
            await asyncio.to_thread(session.run, account)
        except (ValueError, RuntimeError) as exc:
            session.status = f"Серия остановлена. {exc}"
        except Exception as exc:
            session.status = f"Серия остановлена. Ошибка {type(exc).__name__}"
        print(session.status, flush=True)

    async def command(self, name, store):
        async with self.lock:
            running = self.task is not None and not self.task.done()
            if name == "run":
                if running:
                    return "Виртуальная серия уже запущена. См. /status"
                try:
                    account = await selected_account(store)
                except ValueError as exc:
                    return str(exc)
                self.session = PaperSession()
                self.task = asyncio.create_task(self._worker(self.session, account))
                return "Запускаю виртуальную серию. Проверить подключение и результат — /status"
            if not self.session:
                return "Нет серии. Для виртуального запуска используйте /run"
            if running and name == "pause":
                self.session.pause.set()
            if running and name == "resume":
                self.session.pause.clear()
            prefix = "Новые входы на паузе. Выход проверяется.\n" if running and self.session.pause.is_set() else ""
            return prefix + self.session.status

    async def shutdown(self):
        if self.task:
            self.session.stop.set()
            await self.task
