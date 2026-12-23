from decimal import Decimal as D, localcontext

from btclab.research import Backfill, GapEnd, GapStart, Levels
from .fixtures import (
    C, M, STOP, ReplayCase, bar, fresh, gap, opened, quote, repair, rows, signal, trade,
)

TARGET = (100, 104, 99, 103)


class Recovery(ReplayCase):
    def test_r2_and_decisive_opens(self):
        for short, prices, reason, ref, price, fees, cash in (
            (False, STOP, "STOP", 98, "97.90", ".009895", "9999.780105"),
            (False, (97, 99, 96, 98), "STOP", 97, "96.90", ".009845", "9999.680155"),
            (False, TARGET, "TARGET", 104, "103.90", ".010195", "10000.379805"),
            (True, (100, 102, 99, 101), "STOP", 102, "102.10", ".010105", "9999.779895"),
            (True, (103, 104, 101, 102), "STOP", 103, "103.10", ".010155", "9999.679845"),
            (True, (100, 101, 96, 97), "TARGET", 96, "96.10", ".009805", "10000.380195"),
            (False, (97, 106, 95, 100), "STOP", 97, "96.90", ".009845", "9999.680155"),
            (False, (105, 106, 95, 100), "TARGET", 104, "103.90", ".010195", "10000.379805"),
            (True, (103, 106, 95, 100), "STOP", 103, "103.10", ".010155", "9999.679845"),
            (True, (96, 106, 95, 100), "TARGET", 96, "96.10", ".009805", "10000.380195"),
        ):
            with self.subTest(short=short, prices=prices):
                r = opened(short)
                gap(r)
                repair(r, bar(prices=prices), at=2*M+12)
                self.check_exit(r, short, reason, price, fees, cash, at=2*M+12)
                data = rows(r, "FILL")[-1].data
                self.assertEqual((data["bar_id"], data["reference"], data["adjustment"],
                                  data["rounding"]), ("bar", ref, D(".10" if short else "-.10"), 0))
                r.advance(4*M)
                self.assertEqual(len(r.account.events), 2)

    def test_tick_rounding_and_scale(self):
        # 0.25 * 19.75 = 4.9375 gross, entry fee 0.60. Exit fee is price * .0003.
        for short, price, fees, cash, rounding in (
            (False, "2019.75", "1.205925", "10003.731575", "-.19"),
            (True, "1980.25", "1.194075", "10003.743425", ".19"),
        ):
            with self.subTest(short=short):
                with localcontext() as ctx:
                    ctx.prec = 3
                    r = opened(short, 2000, quantity=".25", gap_allowance=".31", tick=".25",
                               taker_fee_rate=".0012", long=Levels(1950, "2020.25"),
                               short=Levels(2050, "1979.75"))
                    gap(r)
                    repair(r, bar(prices=(2000, 2030, 1970, 2001)))
                self.check_exit(r, short, "TARGET", price, fees, cash, qty=".25", rate=".0012",
                                entry_fee=".6")
                self.assertEqual(rows(r, "FILL")[-1].data["rounding"], D(rounding))

    def test_explicit_zero_allowance_and_half_even_fee(self):
        # Exit notional 4.5, fee 0.000000045 rounds to 0.00000004.
        r = opened(quantity=".05", gap_allowance=0, taker_fee_rate=".00000001", long=Levels(90))
        gap(r)
        repair(r, bar(prices=(100, 103, 80, 99)))
        self.check_exit(r, False, "STOP", 90, ".00000009", "9999.49999991",
                        qty=".05", rate=".00000001", entry_fee=".00000005")

    def test_no_hit_ambiguous_and_absent_target(self):
        for short in (False, True):
            r = opened(short)
            gap(r)
            repair(r, bar(prices=(100, 105, 95, 101)))
            self.check_open(r, "UNRESOLVED", short)
            self.assertEqual(rows(r, "UNRESOLVED")[0].data["interval"], (M, 2*M))
        r = opened()
        gap(r)
        r.process(Backfill("batch", C, 2*M, [bar()]))
        r.process(trade(2*M, 98))
        r.advance(2*M)
        self.check_open(r)
        self.assertEqual(rows(r, "NO_HIT")[0].data["interval"], (M, 2*M))
        r.process(quote(2*M+200, "97.90", "bid", name="exit"))
        r.advance(2*M+200)
        self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.780105",
                        minute=None, at=2*M+200)
        r = opened(long=Levels(98))
        gap(r)
        repair(r, bar(prices=TARGET))
        r.process(trade(2*M+1, 150))
        self.assertEqual((r.status, r.protection, r.pending_exit), ("HEALTHY", Levels(98), None))

    def test_first_touch_wins_across_minutes_and_extra_overlap(self):
        r = opened()
        gap(r, M, 3*M)
        first = bar(prices=TARGET)
        repair(r, bar(3*M, STOP, "after"), bar(2*M, STOP, "second"), first, first, at=4*M)
        self.check_exit(r, False, "TARGET", "103.90", ".010195", "10000.379805", at=4*M)

    def test_partial_edges_and_nonpositive_estimate(self):
        for start, end in ((M+1, 2*M), (M, 2*M-1), (M+1, 2*M-1), (300, 400)):
            with self.subTest(start=start, end=end):
                minute = M if start >= M else 0
                for hit in (True, False):
                    r = opened()
                    gap(r, start, end)
                    repair(r, bar(minute, STOP) if hit else bar(minute))
                    self.check_open(r, "UNRESOLVED" if hit else "HEALTHY")
                    if hit:
                        self.assertEqual(rows(r, "UNRESOLVED")[0].data["interval"],
                                         (minute, minute+M))
        r = opened(gap_allowance="97.999")
        gap(r)
        repair(r, bar(prices=STOP))
        self.check_open(r, "UNRESOLVED")

    def test_one_full_minute_between_partial_edges(self):
        r = opened()
        gap(r, 2*M-1, 3*M+1)
        first, hit, last = bar(), bar(2*M, STOP, "hit"), bar(3*M, TARGET, "last")
        self.refuse(r, lambda: repair(r, first, hit, at=4*M),
                    lambda: repair(r, last, hit, first, at=4*M))
        self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.780105",
                        minute=2*M, at=4*M)

    def test_outside_overlap_contradiction_and_kept_trade(self):
        for short, stop in ((False, STOP), (True, (100, 102, 99, 101))):
            for outside in (M, 3*M):
                with self.subTest(short=short, outside=outside):
                    r = opened(short)
                    gap(r, 2*M, 3*M)
                    repair(r, bar(2*M, (100, 101, 99, 100)), bar(outside, stop, "extra"), at=4*M)
                    self.check_open(r, "UNRESOLVED", short)
                    reason, = rows(r, "UNRESOLVED")
                    self.assertEqual((reason.data["reason"], reason.data["interval"]),
                                     ("OVERLAP", (outside, outside+M)))

        r = opened()
        gap(r, 2*M, 3*M)
        r.process(trade(3*M+1, 98, M+1))
        repair(r, bar(M, STOP, "before"), bar(2*M, TARGET), at=3*M+2)
        self.check_open(r, "UNRESOLVED")

    def test_kept_trade_triggers_on_discovery_only(self):
        for event in (M-1, 2*M):
            with self.subTest(event=event):
                r = opened()
                r.process(GapStart("lost", C, M))
                r.process(quote(2*M-1, 101, "bid", name="gap"))
                r.process(GapEnd("back", C, 2*M))
                r.process(quote(2*M, 102, "bid", event=2*M-1, name="pre"))
                r.process(trade(2*M, 98, event))
                r.process(trade(2*M+1, 104, 2*M+1, "later"))
                self.check_open(r, "RECOVERING")
                repair(r, bar(), at=2*M+2)
                self.assertEqual(rows(r, "TRIGGER")[0].time, 2*M+2)
                r.advance(2*M+202)
                self.assertIsNotNone(r.pending_exit)
                r.process(quote(2*M+203, "97.9", "bid", name="live"))
                r.advance(2*M+203)
                self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.780105",
                                minute=None, at=2*M+203)

    def test_kept_post_gap_quote_inclusive_and_supported_extra_minute(self):
        r = opened()
        gap(r, 2*M, 3*M)
        r.process(trade(3*M, 98, M))
        r.process(quote(3*M, "97.9", "bid", name="ok"))
        repair(r, bar(M, STOP, "before"), bar(2*M), at=3*M+50)
        r.advance(3*M+250)
        self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.780105",
                        minute=None, at=3*M+250)

    def test_gap_beats_creation_attempt_and_pending_exit(self):
        for at, short in ((20, False), (220, False), (20, True), (220, True)):
            r = fresh()
            side = "bid" if short else "ask"
            r.process(signal(short))
            r.process(quote(at, side=side))
            r.process(GapStart("lost", C, at))
            r.advance(500)
            self.assertEqual((r.status, r.account.events, len(rows(r, "CREATED"))),
                             ("RECOVERING", (), int(at == 220)))
            self.assertEqual(rows(r, "MISSED")[-1].data["reason"], "GAP")
            r.process(GapEnd("back", C, M))
            repair(r, bar(0), at=M)
            r.process(signal(short, at=2*M, start=M, name="second"))
            r.process(quote(2*M+210, side=side, name="second-quote"))
            r.advance(3*M)
            self.assertEqual(r.account.events, ())
            self.assertEqual(len(rows(r, "DECISION")), 1)

        r = opened()
        r.process(trade(300, 98))
        pending = r.pending_exit
        r.process(quote(500, 98, "bid", name="exit"))
        r.process(GapStart("lost", C, 500))
        r.advance(501)
        self.check_open(r, "UNRESOLVED")
        self.assertIsNotNone(pending)
        self.assertEqual(r.pending_exit, pending)

    def test_flat_missed_signals_dont_consume_attempt(self):
        r = fresh()
        r.process(GapStart("lost", C, M))
        r.process(signal(at=M, start=0, name="during"))
        r.process(GapEnd("back", C, 2*M))
        r.process(signal(at=2*M, start=M, name="recovering"))
        repair(r, signal(at=2*M, start=M, name="match").bar)
        r.process(signal(at=2*M+1, start=M, name="overlaps"))
        self.assertEqual(len(rows(r, "MISSED")), 3)
        self.assertEqual(r.account.events, ())
        r.process(signal(at=3*M, start=2*M))
        r.process(quote(3*M+210))
        r.advance(3*M+210)
        self.check_open(r)

    def test_late_touch_second_gap_and_conclusion(self):
        for prices in (None, STOP):
            r = opened()
            gap(r)
            repair(r, bar(prices=prices) if prices else bar())
            before = r.account.events
            r.process(trade(2*M+1, 100, M, "ok"))
            self.assertEqual(r.status, "HEALTHY")
            r.process(trade(2*M+2, 98, 2*M-1))
            expected = "HEALTHY" if prices == STOP else "UNRESOLVED"
            self.assertEqual((r.status, r.account.events), (expected, before))
        for exposed in (True, False):
            r = opened() if exposed else fresh()
            gap(r)
            repair(r, bar())
            r.process(GapStart("second", C, 3*M))
            r.process(signal(at=4*M, start=3*M, name="later"))
            r.process(quote(4*M+210, name="later-quote"))
            r.advance(5*M)
            if exposed:
                self.check_open(r, "UNRESOLVED")
            else:
                self.assertEqual(r.account.events, ())
                self.assertEqual(r.status, "RECOVERING")
        for ended in (False, True):
            r = opened()
            r.process(GapStart("lost", C, M))
            if ended:
                r.process(GapEnd("back", C, 2*M))
            r.conclude(3*M)
            self.check_open(r, "UNRESOLVED")
            self.assertEqual(r.clock, 3*M)
            self.assertEqual(rows(r, "UNRESOLVED")[-1].data["interval"], (M, 2*M if ended else 3*M))
