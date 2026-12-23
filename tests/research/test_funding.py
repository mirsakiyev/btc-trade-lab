from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory

from btclab.ledger import Funding, Journal
from btclab.research import Backfill, GapEnd, GapStart, Settlement
from .fixtures import C, M, STOP, ReplayCase, bar, fresh, gap, opened, quote, repair, rows, signal, trade


def settlement(effective, at, amount="1", name="f"):
    return Settlement(name, C, effective, at, amount)


class FundingTests(ReplayCase):
    def test_short_quote_fill_boundaries(self):
        for effective, status, cash in (
            (219, "HEALTHY", "9999.779895"), (220, "UNRESOLVED", "9999.779895"),
            (221, "HEALTHY", "10000.779895"), (499, "HEALTHY", "10000.779895"),
            (500, "UNRESOLVED", "9999.779895"), (501, "HEALTHY", "9999.779895"),
        ):
            with self.subTest(effective=effective):
                r = opened(True)
                r.process(trade(300, 102))
                r.process(quote(500, "102.10", "ask", name="exit"))
                r.process(settlement(effective, 501))
                r.advance(501)
                self.assertEqual((r.status, r.position, r.cash), (status, 0, D(cash)))
                self.assertEqual(r.account.fees, D(".010105"))
                self.assertEqual(len(rows(r, "FILL")), 2)

    def test_short_settlement_delivered_at_fill(self):
        for when in (220, 500):
            with self.subTest(when=when):
                r = fresh()
                r.process(signal(True))
                r.process(quote(side="bid"))
                if when == 500:
                    r.process(trade(300, 102))
                    r.process(quote(500, "102.10", "ask", name="exit"))
                r.process(settlement(when, when))
                r.advance(when)
                self.assertEqual((r.status, r.account.funding), ("UNRESOLVED", 0))
                self.assertEqual((r.position, r.cash), (D("-.10"), D("9999.995")) if when == 220
                                 else (0, D("9999.779895")))

    def test_short_estimated_exit_minute_boundaries(self):
        for effective in (2*M-1, 2*M, 2*M+1, 3*M-1, 3*M, 3*M+1):
            with self.subTest(effective=effective):
                r = opened(True)
                gap(r, M, 3*M)
                r.process(settlement(effective, 3*M+1))
                repair(r, bar(M, (100, 101, 99, 100)), bar(2*M, (100, 102, 99, 101), "hit"),
                       at=3*M+1)
                if 2*M <= effective < 3*M:
                    self.check_open(r, "UNRESOLVED", short=True)
                    self.assertEqual(rows(r, "UNRESOLVED")[0].data["interval"], (2*M, 3*M))
                else:
                    self.check_exit(r, True, "STOP", "102.10", ".010105",
                                    "10000.779895" if effective == 2*M-1 else "9999.779895",
                                    minute=2*M, at=3*M+1)

    def test_never_held_and_zero(self):
        r = fresh()
        r.process(settlement(0, 0))
        r.advance(0)
        self.assertEqual(r.account.events, ())
        self.assertTrue(rows(r, "EXCLUDED")[0].data["reason"])
        r = opened()
        r.process(settlement(220, 221, 0))
        gap(r)
        r.process(settlement(M, 2*M, 0, "zero"))
        repair(r, bar(prices=STOP))
        self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.780105")

    def test_exact_entry_and_exit_instant(self):
        for when in (220, 500):
            for late in (False, True):
                with self.subTest(when=when, late=late):
                    r = opened() if late or when == 500 else fresh()
                    if when == 220 and not late:
                        r.process(signal())
                        r.process(quote())
                    if when == 500:
                        r.process(trade(300, 98))
                        r.process(quote(500, "97.90", "bid", name="exit"))
                    r.process(settlement(when, 600 if late else when))
                    r.advance(600)
                    self.assertEqual((r.status, r.account.funding), ("UNRESOLVED", 0))
                    self.assertEqual(r.position, 0 if when == 500 else D(".1"))
                    self.assertEqual(r.cash, D("9999.780105" if when == 500 else "9999.995"))

    def test_effective_times_after_quote_exit(self):
        r = opened()
        r.process(trade(300, 98))
        r.process(quote(500, "97.90", "bid", name="exit"))
        for at in (219, 221, 499, 501):
            r.process(settlement(at, 510, ".25", str(at)))
        r.advance(510)
        self.check_exit(r, False, "STOP", "97.90", ".009895", "10000.280105",
                        minute=None, at=500, fill_cash="9999.780105")
        self.assertEqual(r.account.funding, D(".5"))
        self.assertEqual(len(rows(r, "EXCLUDED")), 2)

    def recovered(self):
        r = opened()
        r.process(GapStart("lost", C, M))
        r.process(settlement(M, M, ".25", "z"))
        r.process(settlement(2*M-1, 2*M, "-.03", "b"))
        r.process(settlement(M, 2*M, ".01", "a"))
        r.process(GapEnd("back", C, 3*M))
        r.process(settlement(3*M, 3*M, "7", "end"))
        r.advance(3*M)
        self.check_open(r, "RECOVERING")
        self.assertEqual(len(rows(r, "DEFERRED")), 4)
        repair(r, bar(), bar(2*M, STOP, "hit"), at=3*M+10)
        return r

    def test_deferred_order_late_credit_and_ineligible_end(self):
        r = self.recovered()
        self.check_exit(r, False, "STOP", "97.90", ".009895", "10000.010105",
                        minute=2*M, at=3*M+10)
        self.assertEqual(r.account.events[1:-1], (
            Funding("r:funding:a", ".01"), Funding("r:funding:z", ".25"),
            Funding("r:funding:b", "-.03")))
        self.duplicate(r, settlement(M, 4*M, ".25", "z"))
        r.process(settlement(M, 4*M, ".03", "late"))
        r.process(settlement(3*M+1, 4*M, "2", "after"))
        r.advance(4*M)
        self.assertEqual((r.status, r.cash, r.account.funding), ("HEALTHY", D("10000.040105"), D(".26")))

    def test_unknown_minute_prevents_exit_but_preserves_prior_funding(self):
        for when in (2*M, 2*M+1, 3*M-1):
            with self.subTest(when=when):
                r = opened()
                gap(r, M, 3*M)
                r.process(settlement(when, 3*M, "4"))
                r.process(settlement(2*M-1, 3*M, "-.25", "before"))
                repair(r, bar(), bar(2*M, STOP, "hit"), at=3*M+1)
                self.check_open(r, "UNRESOLVED", cash="9999.745")
                self.assertEqual(rows(r, "UNRESOLVED")[-1].data["interval"], (2*M, 3*M))
                r.process(settlement(M, 4*M, ".1", "late"))
                r.process(settlement(3*M+1, 4*M, "8", "unknown"))
                r.advance(4*M)
                self.check_open(r, "UNRESOLVED", cash="9999.845")
                self.assertEqual(r.account.funding, D("-.15"))

    def test_late_unknown_does_not_reverse_exit(self):
        r = self.recovered()
        events = r.account.events
        r.process(settlement(2*M, 4*M))
        r.advance(4*M)
        self.assertEqual((r.status, r.account.events, r.cash), ("UNRESOLVED", events, D("10000.010105")))

    def test_before_unrepaired_gap_and_no_hit(self):
        r = opened()
        r.process(settlement(M, M))
        r.process(GapStart("lost", C, M))
        r.advance(M)
        self.check_open(r, "RECOVERING")
        r.process(GapEnd("back", C, 2*M))
        repair(r, bar())
        self.check_open(r, cash="10000.995")
        r = opened()
        r.process(GapStart("lost", C, M))
        r.conclude(2*M)
        r.process(settlement(M-1, 3*M, ".25"))
        r.process(settlement(M, 3*M, ".5", "unknown"))
        r.advance(3*M)
        self.check_open(r, "UNRESOLVED", cash="10000.245")

    def test_gap_start_allows_due_pre_gap_posting(self):
        r = opened()
        r.process(settlement(M-1, M, "-.02"))
        r.process(GapStart("lost", C, M))
        r.advance(M)
        self.check_open(r, "RECOVERING", cash="9999.975")
        r.process(GapEnd("back", C, 2*M))
        repair(r, bar(prices=STOP))
        self.check_exit(r, False, "STOP", "97.90", ".009895", "9999.760105")
        self.assertEqual(r.account.events[1], Funding("r:funding:f", "-.02"))

    def test_flat_repair_misses_same_instant_signal_and_excludes_funding(self):
        r = fresh(order_delay_ms=0, processing_ms=0)
        gap(r)
        r.process(settlement(3*M, 3*M))
        r.process(Backfill("batch", C, 3*M, [bar()]))
        r.process(signal(at=3*M, start=2*M))
        r.process(quote(3*M))
        r.advance(3*M)
        self.assertEqual((r.status, r.position, r.cash, r.account.events), ("HEALTHY", 0, 10000, ()))
        self.assertEqual(rows(r, "MISSED")[0].data["reason"], "RECOVERING")
        self.assertEqual(rows(r, "EXCLUDED")[0].data["reason"], "NOT_HELD")

    def test_second_gap_does_not_clear_first_uncertainty(self):
        r = opened()
        gap(r)
        r.process(settlement(M-1, 2*M, "-.02", "prior"))
        r.process(settlement(M, 2*M, "1", "inside"))
        r.process(GapStart("second", C, 3*M))
        r.process(settlement(M+1, 4*M, "2", "later"))
        r.advance(4*M)
        self.check_open(r, "UNRESOLVED", cash="9999.975")
        self.assertEqual(r.account.events[1:], (Funding("r:funding:prior", "-.02"),))

    def test_conclusion_preserves_late_eligible_funding_for_already_closed_position(self):
        r = opened()
        r.process(trade(300, 98))
        r.process(quote(500, "97.90", "bid", name="exit"))
        r.process(GapStart("lost", C, M))
        r.process(settlement(499, M+1, "-.02"))
        r.conclude(2*M)
        self.assertEqual((r.cash, r.position, r.account.funding), (D("9999.760105"), 0, D("-.02")))
        self.assertEqual(r.account.events[-1], Funding("r:funding:f", "-.02"))

    def test_unknown_already_received_at_discovery_blocks_estimate(self):
        r = opened()
        gap(r)
        r.process(settlement(M, 2*M, "1"))
        repair(r, bar(prices=STOP))
        self.check_open(r, "UNRESOLVED")
        self.assertEqual(rows(r, "UNRESOLVED")[0].data["interval"], (M, 2*M))

    def test_repeatability_and_reopened_journal(self):
        for r in (self.recovered(), opened(True)):
            if not r.position:
                self.assertEqual(r.trace, self.recovered().trace)
            a = r.account
            with TemporaryDirectory() as temp:
                path = Path(temp) / "research.sqlite"
                with Journal.create(path, a.opening_cash) as journal:
                    for event in a.events:
                        self.assertEqual(journal.apply(event), "accepted")
                with Journal.open(path) as journal:
                    self.assertEqual(journal.events, a.events)
                    self.assertEqual((journal.opening_cash, journal.average_entry, journal.equity(101)),
                                     (a.opening_cash, a.average_entry, a.equity(101)))
                    cp = journal.checkpoint
                    self.assertEqual((cp.seq, cp.event_id, cp.cash, cp.position, cp.fees,
                                      cp.funding, cp.gross_realized_pnl),
                                     (len(a.events), a.events[-1].event_id, a.cash, a.position,
                                      a.fees, a.funding, a.gross_realized_pnl))
