import unittest
from decimal import Decimal as D
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

from demo_five import DemoTest, Halt, decision, entry_volume, SERVER
from strategy import Tick, Position


def tick(bid, spread="0.15", ms=100):
    return Tick(ms, D(bid), D(bid) + D(spread))


class LimitTests(unittest.TestCase):
    def test_limits(self):
        self.assertEqual(decision((), tick(3000, "0.50"), 0), "BUY")
        self.assertIsNone(decision((), tick(3000, "0.51"), 0))
        rows = []
        for lots in ["0.01", "0.03", "0.09", "0.27", "0.81", "2.43"]:
            self.assertEqual(entry_volume(rows), D(lots))
            rows.append(Position("BUY", D(3000), D(lots), 0))
        with self.assertRaises(Halt):
            entry_volume(rows)
        self.assertEqual(decision(rows, tick(3005, "2"), 1), "CLOSE")
        self.assertEqual(decision(rows, tick(2995, "2"), -100), "STOP")
        self.assertIsNone(decision(rows, tick(2995), -99))


class DemoFixture(unittest.TestCase):
    def setUp(self):
        self.mt = Mock(ACCOUNT_TRADE_MODE_DEMO=0, ACCOUNT_MARGIN_MODE_RETAIL_HEDGING=2,
                       SYMBOL_TRADE_MODE_FULL=4, ORDER_TYPE_BUY=0, ORDER_TYPE_SELL=1,
                       POSITION_TYPE_BUY=0, POSITION_TYPE_SELL=1, TRADE_RETCODE_DONE=10009,
                       DEAL_ENTRY_IN=0, DEAL_ENTRY_OUT=1, TRADE_RETCODE_NO_MONEY=10019)
        mt = self.mt
        mt.account_info.return_value = Obj(server=SERVER, login=42, trade_mode=0, currency="USD",
                                           margin_mode=2, fifo_close=False, trade_allowed=True, trade_expert=True)
        mt.terminal_info.return_value = Obj(connected=True, trade_allowed=True, tradeapi_disabled=False)
        mt.symbol_info.return_value = Obj(filling_mode=3, trade_mode=4, order_mode=127)
        mt.positions_total.return_value = mt.orders_total.return_value = 0
        mt.order_check.return_value = Obj(retcode=0)
        self.log = Mock()
        self.book = {}
        self.calls = []
        self.quote = tick(3000)
        self.history = {}
        self.grid = Mock()
        self.grid.read.return_value = D("0.39")
        mt.positions_get.side_effect = lambda **kw: tuple(
            p for p in self.book.values() if p.ticket == kw.get("ticket", p.ticket))
        mt.order_send.side_effect = self.fill
        mt.history_deals_get.side_effect = lambda position: self.history[position]
        with patch("demo_five.DemoFeed") as feed:
            feed.return_value.terms.contract = D(100)
            feed.return_value.terms.exit_fee = D(0)
            feed.return_value.symbol = "XAUUSD"
            feed.return_value.after = 0
            self.test = DemoTest(mt, Obj(login=42, server=SERVER), self.log, grid=self.grid)
        self.test.fresh_tick = lambda: self.quote
        self.test.feed.now_ms.side_effect = lambda: self.quote.time_ms

    def fill(self, req):
        self.calls.append(req)
        ticket = len(self.calls)
        if "position" in req:
            p = self.book.pop(req["position"])
            self.assertEqual(p.magic, req["magic"])
        else:
            self.book[ticket] = Obj(ticket=ticket, identifier=ticket, price_open=req["price"],
                                    symbol="XAUUSD", magic=req["magic"], volume=req["volume"],
                                    type=req["type"], swap=0, time_msc=self.quote.time_ms)
            self.history[ticket] = []
        identifier = req.get("position", ticket)
        closing = "position" in req
        self.history[identifier].append(Obj(
            entry=int(closing), profit=5 if closing else 0, swap=0, commission=-.1, fee=0,
            position_id=identifier, order=ticket, ticket=ticket, magic=req["magic"], symbol=req["symbol"],
            comment=req["comment"], type=req["type"], volume=req["volume"]))
        return Obj(retcode=10009, price=req["price"], deal=ticket, order=ticket, volume=req["volume"])

    def play(self, prices):
        it = iter(enumerate(prices, 1))
        def poll():
            n, price = next(it)
            self.quote = tick(price, "0", n)
            return [self.quote]
        self.test.feed.poll.side_effect = poll
        with patch("demo_five.time.sleep"):
            self.test.run()


class DemoTests(DemoFixture):
    def test_five_and_no_sixth(self):
        self.play(["3583.32", "3585.26", "3585.27"] * 5)
        self.assertEqual(self.test.cycle, 5)
        self.assertEqual(len(self.calls), 10)
        self.assertEqual(self.test.total, D("24"))
        self.assertFalse(self.book)
        self.assertEqual([x.get("position") for x in self.calls[1::2]], [1, 3, 5, 7, 9])

    def test_five_grid_cells_buy_and_sell(self):
        buy = [Position("BUY", D("3583.32"), D("0.01"), 0)]
        self.assertIsNone(decision(buy, tick("3585.26"), 1))
        self.assertEqual(decision(buy, tick("3585.27"), 1), "CLOSE")
        self.assertIsNone(decision(buy, tick("3581.38"), -1))
        self.assertEqual(decision(buy, tick("3581.37"), -1), "SELL")
        sell = buy + [Position("SELL", D("3581.37"), D("0.03"), 1)]
        self.assertIsNone(decision(sell, tick("3579.28"), 1))
        self.assertEqual(decision(sell, tick("3579.27"), 1), "CLOSE")
        self.assertIsNone(decision(sell, tick("3579.27"), 0))
        self.assertIsNone(decision(sell, tick("3583.16"), -1))
        self.assertEqual(decision(sell, tick("3583.17"), -1), "BUY")

    def test_drawdown_closes_all_and_halts(self):
        self.play([3000, 2995, 3000, 2995, 3000])
        self.assertEqual([r["volume"] for r in self.calls[:4]], [.01, .03, .09, .27])
        self.assertEqual([r["position"] for r in self.calls[4:]], [4, 3, 2, 1])
        self.assertEqual(self.test.cycle, 1)
        self.assertFalse(self.book)

    def test_dynamic_step_latched_until_fill(self):
        self.grid.read.return_value = D("0.94")
        self.test.cycle = 5
        def grid_after_entry(req):
            result = self.fill(req)
            self.grid.read.return_value = D("0.58") if len(self.calls)==1 else None
            return result
        self.mt.order_send.side_effect = grid_after_entry
        self.play(["3590.07", "3588.12", "3585.38", "3585.37", "3582.48", "3582.47"])
        self.assertEqual([r["price"] for r in self.calls], [3590.07, 3585.37, 3582.47, 3582.47])
        self.assertFalse(self.book)

    def test_grid_must_be_present_and_stable(self):
        self.grid.read.side_effect = [None, D("0.94"), D("0.58")]
        self.test.open("BUY", D("0.01"), self.quote)
        self.test.open("BUY", D("0.01"), self.quote)
        self.mt.order_send.assert_not_called()
        self.assertIsNone(self.test.step)

    def test_server_switch_after_check(self):
        def change(req):
            self.mt.account_info.return_value.server = "Other"
            return Obj(retcode=0)
        self.mt.order_check.side_effect = change
        with self.assertRaises(Halt):
            self.play([3000])
        self.mt.order_send.assert_not_called()

    def test_real_account(self):
        self.mt.account_info.return_value.trade_mode = 2
        with self.assertRaises(RuntimeError):
            self.play([3000])
        self.mt.order_send.assert_not_called()

    def test_margin_rejection_keeps_exit_and_next_cycle(self):
        self.mt.TRADE_RETCODE_NO_MONEY = 10019
        self.mt.order_check.side_effect = lambda req: Obj(retcode=10019 if req["volume"] == .03 else 0)
        self.play([3000, 2995, 2994, 3005] + [3000, 3005] * 4)
        self.assertEqual(len(self.calls), 10)
        self.assertEqual(self.test.cycle, 5)
        self.assertFalse(self.book)

    def test_resume_checks_existing_tickets(self):
        self.test.open("BUY", D("0.01"), self.quote)
        rows = [dict(action="START", magic=self.test.magic),
                dict(action="BUY", magic=self.test.magic, cycle=1, ticket=1,
                     price=float(self.quote.ask), lots=.01, step="4.70"),
                dict(action="HALT", reason="Проверка заявки отклонена: 10019")]
        with patch("demo_five.DemoFeed") as feed:
            feed.return_value.terms.contract = D(100)
            recovered = DemoTest(self.mt, self.test.account, self.log, rows, grid=self.grid)
            self.assertEqual(recovered.step, D("4.70"))
            self.assertTrue(recovered.margin_blocked)
            self.assertEqual(list(recovered.tickets), [1])
            self.book[1].magic = 0
            with self.assertRaises(Halt):
                DemoTest(self.mt, self.test.account, self.log, rows, grid=self.grid)
        self.assertEqual(len(self.calls), 1)

    def test_unknown_outcome_never_resend(self):
        self.mt.order_send.side_effect = lambda req: None
        with self.assertRaises(Halt):
            self.play([3000, 3000])
        self.mt.order_send.assert_called_once()

    def test_foreign_position_untouched(self):
        self.book[123] = Obj(ticket=123, magic=0)
        self.play([3000, 3005] * 5)
        self.assertEqual(list(self.book), [123])
