from datetime import datetime, timezone
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import Mock

from strategy import Series, Terms, Tick


def quote(bid, ask=None, ms=0):
    return Tick(ms, D(bid), D(bid if ask is None else ask))


class TestSeries(TestCase):
    def setUp(self):
        self.confirm = Mock(return_value=True)
        self.s = Series(Terms(D(100)), self.confirm)

    def test_control_and_no_restart(self):
        self.s.on_tick(quote(3000))
        self.s.on_tick(quote(2995))
        close = self.s.on_tick(quote(2990))
        self.assertEqual(close.action, "CLOSE")
        self.assertEqual(close.net_usd, D(5))
        self.assertEqual(self.s.positions, ())
        self.assertIsNone(self.s.on_tick(quote(3000)))
        self.assertEqual(self.confirm.call_count, 3)

    def test_exact_zero_then_retry(self):
        # 0.04 лота * (50 + 75) = 5 USD
        s = Series(Terms(D(100), D(50), D(75)), self.confirm)
        for price in (3000, 2995, 2990):
            s.on_tick(quote(price))
        self.assertIsNone(s.result)
        self.assertEqual(len(s.positions), 2)
        self.assertEqual(s.on_tick(quote(2989)).net_usd, D(2))

    def test_loss_then_reverse(self):
        s = Series(Terms(D(100), D(200)), self.confirm)
        for price in (3000, 2995, 2990, 3000):
            s.on_tick(quote(price))
        self.assertEqual(s.positions[-1].lots, D("0.09"))

    def test_spread_thresholds_and_gap(self):
        event = self.s.on_tick(quote(2999, 3000))
        self.assertEqual(event.net_usd, D(-1))
        self.assertIsNone(self.s.on_tick(quote("3001.94", "3002.09")))
        self.assertIsNone(self.s.on_tick(quote("2998.06", "2998.21")))
        event = self.s.on_tick(quote(2980, 2981))
        self.assertEqual(len(event.positions), 2)
        self.assertEqual(event.positions[-1].price, 2980)
        self.assertEqual(event.net_usd, -23)
        self.assertIsNone(self.s.on_tick(quote(2975, 2976)))
        event = self.s.on_tick(quote(2984, 2985))
        self.assertEqual(event.positions[-1].price, 2985)
        self.assertEqual(event.action, "BUY")

    def test_sell_exit_uses_ask(self):
        self.s.on_tick(quote(3000))
        self.s.on_tick(quote(2995))
        self.assertIsNone(self.s.on_tick(quote("2992.91", "2993.06")))
        self.assertEqual(self.s.on_tick(quote(2989, 2990)).net_usd, 4)

    def test_pause_does_not_block_exit(self):
        self.s.on_tick(quote(3000))
        self.s.paused = True
        self.assertIsNone(self.s.on_tick(quote(2995)))
        self.assertEqual(self.s.on_tick(quote(3005)).net_usd, 5)

    def test_six_entries_then_exit(self):
        for price in [3000, 2995] * 3 + [3000]:
            self.s.on_tick(quote(price))
        self.assertEqual([p.lots for p in self.s.positions],
                         list(map(D, ["0.01", "0.03", "0.09", "0.27", "0.81", "2.43"])))
        self.assertEqual(self.s.on_tick(quote(2990)).net_usd, 455)

    def test_rejected_entry_and_close(self):
        self.confirm.side_effect = [False, True, False, True]
        self.s.on_tick(quote(3000))
        self.assertFalse(self.s.positions)
        self.s.on_tick(quote(3001))
        self.s.on_tick(quote(3006))
        self.assertEqual(len(self.s.positions), 1)
        self.assertIsNone(self.s.result)
        self.assertEqual(self.s.on_tick(quote(3007)).net_usd, 6)

    def test_signed_swaps_and_weekend(self):
        def ms(day):
            return int(datetime(2026, 12, day, tzinfo=timezone.utc).timestamp()) * 1000

        terms = Terms(D(100), swap_buy=D("-10"), swap_sell=D("5"))
        self.assertEqual(terms.swap_days(ms(23), ms(28)), 5)
        evening = Terms(D(100), rollover_hour=22)
        self.assertEqual(evening.swap_days(ms(23), ms(23) + 22 * 3600000), 3)
        s = Series(terms, self.confirm)
        s.on_tick(quote(3000, ms=ms(23)))
        s.on_tick(quote(2995, ms=ms(24)))
        self.assertEqual(s.on_tick(quote(2990, ms=ms(25))).net_usd, D("4.75"))

    def test_bad_quote(self):
        for bid, ask in [("NaN", 4), (0, 5), (3, 2)]:
            with self.assertRaises(ValueError):
                quote(bid, ask)
