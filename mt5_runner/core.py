import time
from abc import ABC, abstractmethod
from contextlib import contextmanager


class ConnectionLost(RuntimeError):
    """Повторное подключение допустимо только со сверкой состояния счёта."""


def demo_info(mt5, account):
    info = mt5.account_info()
    if info is None:
        raise ConnectionLost("MT5 не вернул данные счёта")
    if (info.login != account.login
            or info.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO):
        raise RuntimeError("MT5 не подтвердил выбранный демосчёт")
    return info


@contextmanager
def connect(account, mt5=None):
    if mt5 is None:
        try:
            import MetaTrader5 as mt5
        except ModuleNotFoundError as exc:
            if exc.name != "MetaTrader5":
                raise
            raise RuntimeError(
                "Нет модуля MetaTrader5. Для подключения к терминалу нужен Windows Python "
                "в той же среде, что и MT5. См. UBUNTU.md."
            ) from exc
    path = (account.terminal_path,) if account.terminal_path else ()
    # Для уже открытой сессии не передаём логин, сервер или пароль в initialize.
    credentials = {} if account.password is None else dict(
        login=account.login, password=account.password, server=account.server
    )
    if not mt5.initialize(*path, **credentials, timeout=10000):
        raise ConnectionLost(f"Ошибка подключения MT5 ({mt5.last_error()[0]}). Проверьте путь и реквизиты.")
    try:
        if demo_info(mt5, account).server != account.server:
            raise RuntimeError("Сервер открытого счёта не совпадает с выбранным")
        yield mt5
    finally:
        mt5.shutdown()

class Strategy(ABC):
    @abstractmethod
    def on_snapshot(self, account_info):
        """Process a read-only account snapshot."""

class HeartbeatStrategy(Strategy):
    def on_snapshot(self, account_info):
        print(f"Demo account {account_info.login}: connected")

class StrategyRunner:
    def __init__(self, account, strategy, interval=5):
        if interval <= 0:
            raise ValueError("interval must be positive")
        self.account, self.strategy, self.interval = account, strategy, interval

    def run(self, once=False):
        with connect(self.account) as mt5:
            while True:
                self.strategy.on_snapshot(demo_info(mt5, self.account))
                if once:
                    return
                time.sleep(self.interval)
