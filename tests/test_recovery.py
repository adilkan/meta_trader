import json
import multiprocessing
import os
import sqlite3
import tempfile
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

from demo_five import (ConnectionLost, D, DemoTest, Halt, SERVER, SYMBOL, active_state,
                       supervise, worker)
from mt5_runner.recovery import Journal, legacy_state
from test_demo import DemoFixture, tick


def crash_on_send(path):
    fixture = DemoFixture()
    fixture.setUp()
    fixture.test.journal = Journal(path, fixture.test.account, SYMBOL)
    fixture.mt.order_send.side_effect = lambda req: os._exit(77)
    fixture.test.open("BUY", D(".01"), fixture.quote)


class RecoveryTests(DemoFixture):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.account = self.test.account
        self.test.journal = self.journal()

    def journal(self):
        return Journal(self.path, self.account, SYMBOL)

    def restart(self):
        journal = self.journal()
        state = active_state(journal)
        with patch("demo_five.DemoFeed", return_value=self.test.feed):
            self.test = DemoTest(self.mt, self.account, self.log, grid=self.grid,
                                 journal=journal, state=state)
        self.test.fresh_tick = lambda: self.quote
        return self.test

    def buy(self):
        self.test.open("BUY", D(".01"), self.quote)

    def reverse(self):
        self.quote = tick(2997, ms=101)
        self.test.open("SELL", D(".03"), self.quote)

    def lost_reply(self, req):
        self.fill(req)
        return None

    def test_resume_dynamic_grid_and_next_order(self):
        self.test.cycle = 4
        self.test.total = D("16.37")
        self.grid.read.return_value = D("1.18")
        self.buy()
        magic = self.test.magic
        self.grid.read.return_value = D(".2")
        bot = self.restart()
        self.assertEqual((bot.cycle, bot.total, bot.magic), (4, D("16.37"), magic))
        self.assertEqual((bot.step, bot.fees), (D("5.90"), D("-.1")))
        self.reverse()
        self.assertEqual(len(self.calls), 1)
        self.quote = tick(2994, ms=102)
        bot.open("SELL", D(".03"), self.quote)
        self.assertEqual([r["volume"] for r in self.calls], [.01, .03])
        self.assertEqual(self.restart().step, D("1.0"))

    def test_execution_before_reply(self):
        self.mt.order_send.side_effect = self.lost_reply
        with self.assertRaises(ConnectionLost):
            self.buy()
        self.grid.read.return_value = None
        self.assertEqual(list(self.restart().tickets), [1])
        self.assertIsNone(self.journal().load()["pending"])
        self.assertEqual(self.restart().step, D("1.95"))
        self.assertEqual(len(self.calls), 1)

    def test_known_order_before_confirmation(self):
        self.mt.history_deals_get.side_effect = ConnectionLost()
        with self.assertRaises(ConnectionLost):
            self.buy()
        self.assertEqual(self.journal().load()["pending"]["order"], 1)
        self.history[1][0].comment = "server"
        self.mt.history_deals_get.side_effect = lambda position: self.history[position]
        self.assertEqual(list(self.restart().tickets), [1])
        self.assertEqual(len(self.calls), 1)

    def test_close_in_progress_after_missing_reply(self):
        self.buy()
        self.reverse()
        self.mt.order_send.side_effect = self.lost_reply
        with self.assertRaises(ConnectionLost):
            self.test.close("STOP")
        self.mt.order_send.side_effect = self.fill
        bot = self.restart()
        self.assertEqual((bot.closing, list(bot.tickets)), ("STOP", [1]))
        bot.run()
        self.assertEqual([r.get("position") for r in self.calls], [None, None, 2, 1])
        self.assertEqual(bot.total, D("9.6"))
        self.assertTrue(self.journal().load()["finished"])
        with self.assertRaises(Halt):
            self.restart()

    def test_crash_before_series_total(self):
        self.buy()
        original = self.test.deals
        def lookup(identifier, closing=False):
            if not self.test.tickets:
                raise ConnectionLost()
            return original(identifier, closing)
        self.test.deals = lookup
        with self.assertRaises(ConnectionLost):
            self.test.close("CLOSE")
        bot = self.restart()
        self.assertFalse(bot.tickets)
        bot.close(bot.closing)
        bot = self.restart()
        self.assertEqual((bot.cycle, bot.total, len(self.calls)), (2, D("4.8"), 2))

    def test_completed_run_never_restarts(self):
        self.play([3000, 3005] * 5)
        with self.assertRaises(Halt):
            self.restart()
        self.assertEqual(len(self.calls), 10)

    def test_unresolved_does_not_repeat_even_after_multiple_restarts(self):
        self.mt.order_send.side_effect = lambda req: None
        with self.assertRaises(ConnectionLost):
            self.buy()
        for _ in range(2):
            with self.assertRaises(ConnectionLost):
                self.restart()
        self.mt.order_send.assert_called_once()

    def test_wrong_tag_cannot_adopt_position(self):
        self.mt.order_send.side_effect = self.lost_reply
        with self.assertRaises(ConnectionLost):
            self.buy()
        self.history[1][0].comment = "someone else"
        with self.assertRaises(Halt):
            self.restart()
        self.assertEqual(len(self.calls), 1)

    def test_external_changes_stop(self):
        self.buy()
        self.book[1].price_open += 1
        with self.assertRaises(Halt):
            self.restart()
        self.book.clear()
        with self.assertRaises(Halt):
            self.restart()
        self.assertEqual(len(self.calls), 1)

    def test_legacy_preview_and_external_exit(self):
        self.buy()
        magic = self.test.magic
        rows = [
            dict(action="START", magic=magic, grid_mode="XauGrid M1", cells=5,
                 max_loss="100", max_spread="0.50", cycles=5),
            dict(action="CLOSE", cycle=1, magic=magic, realized="4.8", total="4.8"),
            dict(action="REQUEST", cycle=2, magic=magic, request=dict(
                magic=magic, symbol=SYMBOL, volume=.01, type=0)),
            dict(action="REPLY", cycle=2, magic=magic, order=1, retcode=10009, volume=.01),
            dict(action="BUY", cycle=2, magic=magic, ticket=1, grid_cell="1.18", step="5.90",
                 price=self.book[1].price_open, lots=.01),
            dict(action="HALT", reason="MT5 не подтвердил выбранный демосчёт"),
        ]
        path = self.path.parent / "old.jsonl"
        def preview():
            path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
            state = legacy_state(path.parent, "old", SYMBOL)
            with patch("demo_five.DemoFeed", return_value=self.test.feed):
                return DemoTest(self.mt, self.account, self.log, grid=self.grid, state=state)
        bot = preview()
        self.assertEqual((bot.cycle, bot.step), (2, D("5.90")))
        self.book.clear()
        self.history[1].append(Obj(entry=1, magic=0))
        with self.assertRaisesRegex(Halt, "выход вне бота"):
            preview()
        rows.insert(-1, rows[2])
        with self.assertRaisesRegex(Halt, "неподтверждённые"):
            preview()
        self.assertEqual(len(self.calls), 1)

    def test_lost_account_then_restore_or_wrong_account(self):
        self.buy()
        info = self.mt.account_info.return_value
        self.mt.account_info.return_value = None
        with self.assertRaises(ConnectionLost):
            self.test.guard()
        self.mt.account_info.return_value = info
        self.assertEqual(list(self.restart().tickets), [1])
        info.login += 1
        with self.assertRaises(RuntimeError):
            self.restart()
        self.assertEqual(len(self.calls), 1)

    def test_connection_retcode_with_late_execution(self):
        self.mt.TRADE_RETCODE_CONNECTION = 10031
        self.mt.order_send.side_effect = lambda req: Obj(retcode=10031)
        with self.assertRaises(ConnectionLost):
            self.buy()
        with self.assertRaises(ConnectionLost):
            self.restart()
        self.fill(self.mt.order_send.call_args.args[0])
        self.assertEqual(list(self.restart().tickets), [1])
        self.mt.order_send.assert_called_once()

    def test_disconnect_at_last_guard_before_submission(self):
        original = self.test.guard
        def guard():
            if self.test.pending:
                raise ConnectionLost()
            original()
        self.test.guard = guard
        with self.assertRaises(ConnectionLost):
            self.buy()
        self.mt.order_send.assert_not_called()
        self.assertIsNone(self.journal().load()["pending"])
        self.restart()
        self.buy()
        self.mt.order_send.assert_called_once()

    def test_worker_reconnects_and_finishes_fifth_cycle_once(self):
        self.test.cycle = 5
        self.buy()
        self.quote = tick(3005, ms=102)
        self.test.feed.poll.return_value = [self.quote]
        self.mt.symbol_info_tick.return_value = Obj(time_msc=102, bid=3005, ask=3005.15)
        self.mt.terminal_info.return_value.data_path = str(self.path.parent)
        self.mt.symbol_info.return_value.point = .01
        with (patch("demo_five.exclusive_runner", side_effect=nullcontext),
              patch("demo_five.connect", side_effect=lambda account: nullcontext(self.mt)),
              patch("demo_five.demo_journal", side_effect=lambda account: self.journal()),
              patch("demo_five.DemoFeed", return_value=self.test.feed),
              patch("demo_five.log")):
            self.mt.terminal_info.return_value.connected = False
            with self.assertRaises(SystemExit) as lost:
                worker(self.account, self.test.magic)
            self.assertEqual(lost.exception.code, 75)
            self.mt.terminal_info.return_value.connected = True
            worker(self.account, self.test.magic)
            with self.assertRaises(SystemExit) as done:
                worker(self.account, self.test.magic)
            self.assertEqual(done.exception.code, 2)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(self.journal().load()["finished"])

    def test_margin_block_survives_process_exit(self):
        self.buy()
        self.mt.order_check.return_value = Obj(retcode=10019)
        self.reverse()
        self.assertTrue(self.restart().margin_blocked)
        self.assertEqual(len(self.calls), 1)

    def test_missing_or_wrong_run_account_and_active_orders(self):
        with self.assertRaises(Halt):
            self.restart()
        self.buy()
        with self.assertRaises(Halt):
            active_state(self.journal(), 99)
        with self.assertRaises(Halt):
            Journal(self.path, Obj(login=77, server=SERVER), SYMBOL).load()
        self.mt.orders_total.return_value = 1
        with self.assertRaises(Halt):
            self.restart()
        self.assertEqual(len(self.calls), 1)

    def test_stale_writer_and_corruption_block_trading(self):
        self.test.checkpoint()
        stale = self.journal()
        state = stale.load()
        self.test.checkpoint()
        with self.assertRaises(Halt):
            stale.save(state)
        db = sqlite3.connect(self.path)
        with db:
            db.execute("UPDATE checkpoints SET body='{}'")
        db.close()
        with self.assertRaises(Halt):
            self.restart()
        self.mt.order_send.assert_not_called()

    def test_cannot_send_if_disk_write_failed(self):
        self.test.journal.save = Mock(side_effect=OSError("disk full"))
        with self.assertRaises(OSError):
            self.buy()
        self.mt.order_send.assert_not_called()

    def test_real_process_death_leaves_intent(self):
        child = multiprocessing.get_context("spawn").Process(target=crash_on_send, args=(self.path,))
        child.start()
        child.join(20)
        if child.is_alive():
            child.terminate()
            child.join()
            self.fail("Тестовый процесс завис")
        self.assertEqual(child.exitcode, 77)
        child.close()
        with self.assertRaises(ConnectionLost):
            self.restart()
        self.mt.order_send.assert_not_called()

    @patch("demo_five.log")
    @patch("demo_five.time.sleep")
    @patch("demo_five.multiprocessing.get_context")
    def test_supervisor_only_restarts_bound_worker(self, context, sleep, log):
        process = context.return_value.Process
        process.side_effect = [Mock(exitcode=n) for n in (75, 1, 0)]
        supervise(self.account, 123)
        self.assertEqual(process.call_count, 3)
        for call in process.call_args_list:
            self.assertEqual(call.kwargs, dict(target=worker, args=(self.account, 123)))
        process.side_effect = [Mock(exitcode=2)]
        with self.assertRaises(SystemExit):
            supervise(self.account, 123)
        self.assertEqual(process.call_count, 4)
