from decimal import Decimal as D, localcontext

from btclab.ledger import Fill, Funding, OrderRejection
from btclab.research import Levels, Settlement, Signal
from .fixtures import C, M, ReplayCase, bar, fresh, opened, quote, rows, signal, trade


class Healthy(ReplayCase):
    def test_r1(self):
        for short, stop, amount, exit_price, fees, final in (
            (False, 59500, "-.06", 59450, ".59725", "9993.84275"),
            (True, 60500, ".06", 60550, ".60275", "9993.95725"),
        ):
            with self.subTest(short=short):
                r = opened(short, 60000, quantity=".01", long=Levels(59500), short=Levels(60500))
                self.assertEqual(r.account.events, (
                    Fill("r:entry", "sell" if short else "buy", ".01", 60000, ".0005", "taker", "open"),))
                r.process(Settlement("f", C, 230, 230, amount))
                self.assertEqual(r.cash, D("9999.7"))
                r.process(trade(300, stop))
                self.assertEqual(r.account.events[1], Funding("r:funding:f", amount))
                r.process(quote(500, exit_price, "ask" if short else "bid", name="exit"))
                self.assertIsNotNone(r.pending_exit)
                r.advance(500)
                self.check_exit(r, short, "STOP", exit_price, fees, final, qty=".01",
                                entry_fee=".30", minute=None, at=500)
                self.assertEqual([rows(r, k)[0].time for k in
                                  ("DECISION", "CREATED", "FILL", "FUNDING", "TRIGGER")],
                                 [10, 20, 220, 230, 300])
                self.assertEqual(rows(r, "CREATED")[0].data["signal_id"], "signal")
                self.assertEqual(rows(r, "TRIGGER")[0].data["trade_id"], "trade")
                self.assertEqual([t.data["quote_id"] for t in rows(r, "FILL")], ["q", "exit"])

    def test_signal_boundaries_and_one_attempt(self):
        r = fresh()
        r.process(Signal("forming", C, bar(-M, name="b", final=False), -1))
        r.process(Signal("flat", C, bar(0, (100, 100, 100, 100), "d"), M))
        r.process(signal(at=2*M+5001, start=M, name="late"))
        self.assertFalse(rows(r, "DECISION"))
        self.assertEqual(len(rows(r, "NO_TRADE")), 1)
        self.assertEqual(rows(r, "MISSED")[-1].data["reason"], "LATE")
        r.process(signal(at=3*M+5000, start=2*M))
        r.process(signal(at=3*M+5000, start=2*M, name="again"))
        r.advance(3*M+5210)
        self.assertEqual([t.data["reason"] for t in rows(r, "IGNORED")], ["FORMING", "ATTEMPTED"])
        self.assertEqual(len(rows(r, "DECISION")), 1)
        self.assertEqual(rows(r, "MISSED")[-1].data["reason"], "NO_QUOTE")
        r.process(signal(at=4*M, start=3*M, name="later"))
        r.advance(5*M)
        self.assertEqual(len(rows(r, "CREATED")), 1)
        self.assertEqual(r.account.events, ())

    def test_unsupported_before_order(self):
        for short, changes, reason in (
            (False, dict(long=None), "NO_LEVELS"), (True, dict(short=None), "NO_LEVELS"),
            (False, dict(entry_order="limit"), "UNSUPPORTED"),
            (True, dict(short=Levels(102, 96, "limit")), "UNSUPPORTED"),
            (True, dict(trigger_basis="mark"), "UNSUPPORTED"),
            (False, dict(long=Levels("98.001")), "TICK"),
            (True, dict(short=Levels(102, "96.005")), "TICK"),
            (False, dict(long=Levels(100)), "LEVELS"), (True, dict(short=Levels(99)), "LEVELS"),
            (True, dict(short=Levels(101, 100)), "LEVELS"), (False, dict(long=Levels(98, 99)), "LEVELS"),
            (False, dict(quantity=".101"), "QUANTITY"), (True, dict(minimum_quantity=".2"), "QUANTITY"),
            (False, dict(quantity=0), "QUANTITY"), (True, dict(quantity=-1), "QUANTITY"),
        ):
            with self.subTest(changes=changes):
                r = fresh(**changes)
                r.process(signal(short))
                r.process(signal(short, name="next"))
                r.advance(700)
                rejection, = r.account.events
                self.assertIsInstance(rejection, OrderRejection)
                self.assertEqual(rejection.reason, reason)
                self.assertEqual(rows(r, "REJECTED")[0].data["reason"], reason)
                self.assertEqual((r.position, r.cash, rows(r, "CREATED")), (0, 10000, []))

    def test_age_expiry_and_instant_updates(self):
        for age, delay, reason in ((0, 490, None), (250, 490, None), (251, 490, "STALE"),
                                   (0, 491, "EXPIRED")):
            with self.subTest(age=age, delay=delay):
                r = fresh(order_delay_ms=delay)
                r.process(signal())
                r.process(quote(510, event=510-age))
                self.assertEqual(r.position, 0)
                r.advance(511)
                if reason:
                    self.assertEqual((r.account.events, rows(r, "MISSED")[-1].data["reason"]),
                                     ((), reason))
                else:
                    self.check_open(r)
                    self.assertEqual(rows(r, "FILL")[0].time, 510)

        r = fresh()
        r.process(signal())
        r.process(quote(219, 101))
        r.process(quote(220, 102, name="better"))
        r.process(quote(220, 100, name="last", size=".1"))
        r.process(quote(220, 105, event=219, name="older"))
        r.process(quote(220, 99, "bid", name="other"))
        self.assertEqual(r.account.events, ())
        r.advance(220)
        self.check_open(r)
        self.assertEqual(rows(r, "FILL")[0].data["quote_id"], "last")

    def test_entry_cancellation(self):
        for short, price, size, reason in (
            (False, None, None, "WITHDRAWN"), (True, 100, ".099", "SIZE"),
            (True, 102, 1, "LEVELS"), (False, 98, 1, "LEVELS"),
            (True, 96, 1, "LEVELS"), (False, 104, 1, "LEVELS"),
        ):
            with self.subTest(short=short, reason=reason):
                r = fresh()
                r.process(signal(short))
                side = "bid" if short else "ask"
                r.process(quote(210, side=side))
                r.process(quote(220, price, side, size, name="update"))
                r.process(quote(220, side=side, event=210, name="old"))
                r.process(quote(221, side=side, name="late"))
                r.advance(1000)
                self.assertEqual((r.account.events, rows(r, "MISSED")[-1].data["reason"]),
                                 ((), reason))
        for rate in (0, ".0005"):
            r = fresh(quantity=100, taker_fee_rate=rate)
            r.process(signal())
            r.process(quote(size=100))
            r.advance(220)
            if rate:
                self.assertEqual(rows(r, "MISSED")[-1].data["reason"], "CASH")
                self.assertEqual(r.account.events, ())
            else:
                self.assertEqual((r.position, r.cash), (100, 10000))

    def test_expired_before_creation_when_clock_jumps(self):
        r = fresh(processing_ms=501)
        r.process(signal())
        r.advance(1000)
        missed, = rows(r, "MISSED")
        self.assertEqual((missed.time, missed.data["interval"], missed.data["reason"]),
                         (510, (10, 510), "EXPIRED"))
        self.assertEqual((rows(r, "CREATED"), r.account.events), ([], ()))

    def test_exit_uses_last_update_at_eligibility(self):
        r = opened()
        r.process(trade(300, 98))
        r.process(quote(500, 98, "bid", ".01", name="small"))
        r.process(quote(500, "97.90", "bid", name="full"))
        self.check_open(r)
        r.advance(500)
        self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.780105",
                        minute=None, at=500)
        self.assertEqual(rows(r, "FILL")[-1].data["quote_id"], "full")

    def test_trade_times_target_latch_and_first_qualifying_exit(self):
        for short, target, stop, fees, cash in (
            (False, 104, 98, ".0102", "10000.3898"), (True, 96, 102, ".0098", "10000.3902")
        ):
            with self.subTest(short=short):
                side = "ask" if short else "bid"
                r = opened(short)
                r.process(trade(230, stop, 219, "old"))
                r.process(trade(231, 100, 220, "safe"))
                r.process(trade(400, target, 221))
                r.process(trade(401, stop, name="reverse"))
                r.process(quote(600, 100, side, event=349, name="stale"))
                r.advance(600)
                self.assertIsNotNone(r.pending_exit)
                r.process(quote(601, 103, side, name="short-lived"))
                r.process(quote(601, None, side, None, name="withdraw"))
                r.process(quote(602, 101, side, name="superseded"))
                r.process(quote(602, target, side, ".10", name="good"))
                r.advance(602)
                self.check_exit(r, short, "TARGET", target, fees, cash, minute=None, at=602)
                self.assertEqual(rows(r, "TRIGGER")[0].time, 400)

    def test_exit_size_or_fill_instant_unknown_is_terminal(self):
        for case in ("small", "same", "late"):
            with self.subTest(case=case):
                r = fresh()
                r.process(signal())
                r.process(quote())
                r.process(trade(220 if case == "same" else 300, 98, 300 if case == "small" else 220))
                r.process(quote(500, 98, "bid", ".09", name="small"))
                r.advance(500)
                pending = r.pending_exit
                self.assertEqual(pending is not None, case == "small")
                r.process(quote(501, 100, "bid", name="more"))
                r.process(signal(at=M, start=0, name="blocked"))
                r.advance(2*M)
                self.check_open(r, "UNRESOLVED")
                self.assertEqual(r.pending_exit, pending)
                self.assertTrue(rows(r, "UNRESOLVED")[0].data["reason"])
                self.assertTrue(rows(r, "MISSED"))

    def test_zero_delay_and_hostile_decimal_context(self):
        with localcontext() as ctx:
            ctx.prec = 2
            r = fresh(processing_ms=0, order_delay_ms=0)
            r.process(signal())
            r.process(quote(10))
            r.advance(10)
            r.process(trade(11, 98))
            r.process(quote(11, "97.9", "bid", name="exit"))
            r.advance(11)
        self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.780105", minute=None, at=11)
