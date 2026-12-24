import json
import os
import tempfile
from contextlib import redirect_stdout
from decimal import Decimal as D
from io import StringIO
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from database import Account
from mt5_runner.core import connect
from mt5_runner.quotes import DemoFeed
from paper import PaperController, PaperSession, exclusive_runner, selected_account


ACCOUNT = Account(42, "Broker-Demo", "dummy")


def demo_terminal():
    mt5 = Mock(ACCOUNT_TRADE_MODE_DEMO=0, SYMBOL_SWAP_MODE_POINTS=1, SYMBOL_SWAP_MODE_DISABLED=0)
    mt5.account_info.return_value = Obj(login=42, trade_mode=0, server="Broker-Demo", currency="USD")
    mt5.terminal_info.return_value = Obj(connected=True)
    mt5.symbol_info.return_value = Obj(
        visible=True, currency_base="XAU", currency_profit="USD",
        trade_contract_size=100.0, volume_min=0.01, volume_max=100, volume_step=0.01,
        swap_mode=1, point=0.01, swap_long=-20.0, swap_short=6.0, swap_rollover3days=3,
    )
    mt5.symbol_info_tick.return_value = Obj(time_msc=9999)
    return mt5


@patch.dict(os.environ, {}, clear=True)
@patch.object(DemoFeed, "now_ms", return_value=10000)
class TestFeed(TestCase):
    def test_fresh_ticks_including_same_millisecond(self, clock):
        mt5 = demo_terminal()
        feed = DemoFeed(mt5, ACCOUNT, "XAUUSD")
        self.assertEqual(feed.terms.swap_buy, -20)
        self.assertEqual(feed.terms.swap_sell, 6)
        self.assertEqual(feed.poll(), [])
        mt5.symbol_info_tick.return_value.time_msc = 10002
        rows = [dict(time_msc=t, bid=p, ask=p + 1)
                for t, p in [(9999, 100), (10000, 200), (10001, 2999), (10002, 2995)]]
        mt5.copy_ticks_range.return_value = rows
        self.assertEqual([t.bid for t in feed.poll()], [2999, 2995])
        self.assertEqual(feed.poll(), [])
        rows.append(dict(time_msc=10002, bid=3001, ask=3002))
        self.assertEqual([t.ask for t in feed.poll()], [3002])
        self.assertEqual(feed.poll(), [])

    def test_real_account_refused(self, clock):
        mt5 = demo_terminal()
        mt5.account_info.return_value.trade_mode = 2
        with self.assertRaises(RuntimeError), connect(ACCOUNT, mt5):
            self.fail("Реальный счёт не должен быть принят")
        mt5.shutdown.assert_called_once()

    def test_market_break_preserves_series(self, clock):
        mt5 = demo_terminal()
        feed = DemoFeed(mt5, ACCOUNT, "XAUUSD")
        mt5.symbol_info_tick.return_value.time_msc = 10001
        rows = [dict(time_msc=10001, bid=3000, ask=3001)]
        mt5.copy_ticks_range.return_value = rows
        self.assertEqual(len(feed.poll()), 1)
        clock.return_value = 90000
        self.assertEqual(feed.poll(), [])
        rows.append(dict(time_msc=90001, bid=2990, ask=2991))
        mt5.symbol_info_tick.return_value.time_msc = 90001
        self.assertEqual([tick.bid for tick in feed.poll()], [2990])

    def test_account_switch_during_read(self, clock):
        mt5 = demo_terminal()
        feed = DemoFeed(mt5, ACCOUNT, "XAUUSD")
        mt5.symbol_info_tick.return_value.time_msc = 10001

        def switch(*args):
            mt5.account_info.return_value.login = 12
            return [dict(time_msc=10001, bid=3000, ask=3001)]

        mt5.copy_ticks_range.side_effect = switch
        with self.assertRaises(RuntimeError):
            feed.poll()

    def test_bad_contract_and_unavailable_quote(self, clock):
        mt5 = demo_terminal()
        mt5.symbol_info.return_value.volume_min = 0.1
        with self.assertRaises(ValueError):
            DemoFeed(mt5, ACCOUNT, "XAUUSD")
        feed = DemoFeed(demo_terminal(), ACCOUNT, "XAUUSD")
        clock.return_value = 80000
        with self.assertRaises(RuntimeError):
            feed.poll()

    def test_paper_session_end_to_end(self, clock):
        mt5 = demo_terminal()
        mt5.symbol_info_tick.side_effect = [Obj(time_msc=9999), Obj(time_msc=10004)]
        mt5.copy_ticks_range.return_value = [
            dict(time_msc=10001 + i, bid=p, ask=p) for i, p in enumerate([3000, 2995, 2990, 3000])
        ]
        with tempfile.TemporaryDirectory() as tmp, patch("paper.DATA", Path(tmp)), \
                patch.dict("sys.modules", MetaTrader5=mt5), redirect_stdout(StringIO()):
            session = PaperSession()
            session.run(ACCOUNT)
            journal, = Path(tmp).glob("*.jsonl")
            rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["action"] for r in rows], ["START", "BUY", "SELL", "CLOSE"])
            self.assertEqual(D(rows[-1]["net_usd"]), 5)
            self.assertIn("CLOSE", session.status)
        mt5.shutdown.assert_called_once()
        mt5.order_send.assert_not_called()

    def test_second_runner_blocked(self, clock):
        with tempfile.TemporaryDirectory() as tmp, patch("paper.DATA", Path(tmp)):
            with exclusive_runner():
                with self.assertRaises(RuntimeError), exclusive_runner():
                    self.fail("Повторная блокировка")
            with exclusive_runner():
                pass


class TestControl(IsolatedAsyncioTestCase):
    @patch.dict(os.environ, {"MT5_LOGIN": "42", "MT5_SERVER": ACCOUNT.server,
                             "MT5_ATTACH_ONLY": "1", "MT5_PASSWORD": "unused"}, clear=True)
    async def test_attach_without_credentials(self):
        account = await selected_account()
        self.assertIsNone(account.password)
        mt5 = demo_terminal()
        with connect(account, mt5):
            mt5.initialize.assert_called_once_with(timeout=10000)
        mt5.account_info.return_value.server = "Other-Demo"
        with self.assertRaises(RuntimeError), connect(account, mt5):
            self.fail("Неправильный сервер")

    @patch.dict(os.environ, {"MT5_LOGIN": "42", "MT5_SERVER": ACCOUNT.server, "MT5_PASSWORD": "dummy"},
                clear=True)
    async def test_env_account(self):
        self.assertEqual(await selected_account(), ACCOUNT)
        with self.assertRaises(ValueError):
            await selected_account(login=1234)

    async def test_bot_commands(self):
        controller = PaperController()
        with patch("paper.selected_account", return_value=ACCOUNT), \
                patch.object(PaperSession, "run", autospec=True,
                             side_effect=lambda session, account: session.stop.wait(2)):
            await controller.command("run", None)
            try:
                self.assertIn("уже", await controller.command("run", None))
                self.assertIn("паузе", await controller.command("pause", None))
                self.assertIn("паузе", await controller.command("status", None))
                self.assertNotIn("паузе", await controller.command("resume", None))
            finally:
                await controller.shutdown()
