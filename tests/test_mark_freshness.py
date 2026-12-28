"""Independent mark and quote ages in research replay and stored strategy runs."""

import json
import sqlite3
import unittest
from contextlib import closing
from dataclasses import fields, replace
from decimal import Decimal as D
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from btclab.hull_replay import run_hull_suite
from btclab.hull_restart import resume_hull_suite, start_hull_suite
from btclab.ledger import JournalError
from btclab.research import Config, ContinuityError, Mark, ResearchError, ResearchRun, RunJournal
from btclab.research.journal import _dump
from btclab.supertrend_replay import run_supertrend, run_supertrend_trades
from btclab.supertrend_restart import resume_supertrend_trades, start_supertrend_trades
from tests import test_hull_restart as hull, test_supertrend_restart as trend, test_supertrend_trades as flips
from tests.research import test_liquidation as liquidation, test_open_margin as margin
from tests.research.fixtures import C, M, bar, gap, quote, repair, rows, signal, trade
from tests.research.pretrade_crash_child import CONFIG
from tests.supertrend_restart_child import interrupt


LIMITS = ((1500, 250), (240, 500))  # Mark, quote. The opening fixture needs a 215 ms mark.
SIDES = (False, True)
OLD_ENGINE = "1878de116d14d5edb08ca3ce406759c0d425691d5723ece1475138c6a74386a1"


class EntryTests(unittest.TestCase):
    def test_setting_and_positional_compatibility(self):
        args = (C, ".10", ".0001", ".0001", ".01", 0, 0)
        for quotes, age in (({}, 250), ({"quote_age_ms": 87}, 87)):
            for options in ({}, {"mark_age_ms": None}):
                config = Config(*args, **quotes, **options)
                self.assertIsNone(config.mark_age_ms)
                self.assertEqual(config.mark_limit_ms, age)
        old = (*args, 10, 200, 500, 250, 5000, CONFIG.long, CONFIG.short, "market", "last",
               CONFIG.pretrade, False, False, False, False)
        self.assertEqual(Config(*old), CONFIG)
        self.assertEqual(fields(Config)[-1].name, "mark_age_ms")
        zero = Config(*old, 0)
        self.assertEqual((zero.mark_age_ms, zero.mark_limit_ms), (0, 0))
        with self.assertRaises(AttributeError):
            zero.mark_limit_ms = 10
        for value in (-1, True, False, 1.0, "1500", D(1500)):
            with self.subTest(value=value), self.assertRaises(ResearchError):
                replace(CONFIG, mark_age_ms=value)

    def decision(self, short, limits, mark, at, expected):
        limit, quotes = limits
        r = ResearchRun("r", replace(CONFIG, mark_age_ms=limit, quote_age_ms=quotes), 10000)
        if mark.available_at <= at:
            r.process(mark)
        r.process(signal(short, at, start=at - at % M - M, price=100000))
        if mark.available_at > at:
            r.process(mark)
        check, = rows(r, "PRETRADE")
        self.assertEqual((check.time, check.data["check"], check.data["result"]), (at, "DECISION", expected))
        if expected != "APPROVED":
            self.assertEqual(rows(r, "REJECTED")[0].data["reason"], expected)
        return r

    def test_availability_at_noon(self):
        noon = 12 * 60 * M
        mark = Mark("m", C, noon, noon + 211, 100000)
        for short, ms in product(SIDES, (0, 210, 211, 212, 1499, 1500, 1501)):
            with self.subTest(short=short, ms=ms):
                result = "NO_MARK" if ms < 211 else "APPROVED" if ms <= 1500 else "STALE_MARK"
                self.decision(short, (1500, 250), mark, noon + ms, result)

    def test_decision_limits(self):
        for short, limits in product(SIDES, (*LIMITS, (0, 250))):
            limit, _ = limits
            for age in range(max(0, limit - 1), limit + 2):
                with self.subTest(short=short, limits=limits, age=age):
                    mark = Mark("m", C, 2000 - age, 2000, 100000)
                    self.decision(short, limits, mark, 2000, "APPROVED" if age <= limit else "STALE_MARK")

    def test_eligibility_limits(self):
        for short, limits in product(SIDES, (*LIMITS, (0, 250))):
            limit, quotes = limits
            for age, q_age in product(range(max(0, limit - 1), limit + 2), range(quotes - 1, quotes + 2)):
                with self.subTest(short=short, limits=limits, mark=age, quote=q_age):
                    event = 2210 - age
                    first = Mark("m", C, min(2000, event), 2000, 100000)
                    r = self.decision(short, limits, first, 2000, "APPROVED")
                    r.process(quote(2210, 100000, "bid" if short else "ask", event=2210 - q_age))
                    if event > 2000:
                        r.process(Mark("update", C, event, 2210, 100000))
                    r.advance(2210)
                    result = "STALE_MARK" if age > limit else "APPROVED"
                    checks = [(t.time, t.data["check"], t.data["result"]) for t in rows(r, "PRETRADE")[1:]]
                    self.assertEqual(checks, [] if q_age > quotes else [(2210, "ELIGIBILITY", result)])
                    reason = "STALE" if q_age > quotes else "STALE_MARK" if age > limit else None
                    self.assertEqual([t.data["reason"] for t in rows(r, "MISSED")], [reason] if reason else [])
                    self.assertEqual(r.position, 0 if reason else D("-.0625" if short else ".0625"))


class MarginTests(unittest.TestCase):
    def check_margin(self, run, at, mark, result, *, liquidated=False):
        check = rows(run, "MARGIN")[-1]
        data = check.data
        self.assertEqual((check.time, data["mark_id"], data["mark_time"], data["result"]),
                         (at, mark.source_id, mark.event_time, result))
        breaches = [t.time for t in rows(run, "UNRESOLVED") if t.data["reason"] == "MARGIN"]
        self.assertEqual(breaches, [at] if result == "BREACH" and not liquidated else [])

    def test_late_mark_and_payment_against_aged_mark(self):
        cases = product(margin.SIDES, LIMITS, (0, 1), (False, True), (False, True))
        for side, (limit, quotes), extra, breach, payment in cases:
            short, _, _, price, debit, _ = side
            with self.subTest(short=short, limit=limit, extra=extra, breach=breach, payment=payment):
                r = margin.opened(short, mark_age_ms=limit, quote_age_ms=quotes)
                event = 3000 - limit - extra
                if payment:
                    m = Mark("current", C, event, event + 1, price)
                    r.process(m)
                    amount = D(debit) + (0 if breach else D(".01"))
                    r.process(margin.payment(3000, amount))
                else:
                    margin.funded_long(r, short)
                    m = Mark("late", C, event, 3000, liquidation.bad_mark(short).price if breach else 100000)
                    r.process(m)
                r.advance(3000)
                result = "STALE_MARK" if extra else "BREACH" if breach else "SAFE"
                self.check_margin(r, 3000, m, result)
                self.assertEqual(r.status, "UNRESOLVED" if result == "BREACH" else "HEALTHY")
                if payment:
                    self.assertEqual(r.account.funding, amount)

    def test_due_exit_and_liquidation(self):
        for short, (limit, quotes), ordinary in product(SIDES, LIMITS, (False, True)):
            for extra, q_extra in product((0, 1), repeat=2):
                with self.subTest(short=short, limit=limit, ordinary=ordinary, mark=extra, quote=q_extra):
                    r = margin.opened(short, liquidation=True, mark_age_ms=limit, quote_age_ms=quotes)
                    margin.funded_long(r, short)
                    if ordinary:
                        r.process(trade(2800, 102000 if short else 98000))
                    q = liquidation.close_quote(short, 2999, event_time=3000 - quotes - q_extra)
                    m = replace(liquidation.bad_mark(short, 3000), event_time=3000 - limit - extra)
                    r.process(q)
                    r.process(m)
                    r.advance(3000)
                    # A fresh adverse mark blocks the stop and enables only an unopposed liquidation.
                    filled = not q_extra and (extra == 1 if ordinary else extra == 0)
                    frozen = not extra and not filled
                    self.check_margin(r, 3000, m, "STALE_MARK" if extra else "BREACH",
                                      liquidated=filled and not ordinary)
                    self.assertEqual(r.status, "UNRESOLVED" if frozen else "HEALTHY")
                    self.assertEqual(r.position, 0 if filled else D("-.1" if short else ".1"))
                    exits = [(t.time, t.data["reason"], t.data["price"]) for t in rows(r, "FILL")[1:]]
                    reason = "STOP" if ordinary else "LIQUIDATION"
                    price = 199500 if short else 98500
                    self.assertEqual(exits, [(3000, reason, price)] if filled else [])

    def test_payment_released_by_repair_or_conclude(self):
        for side, (limit, quotes), extra, conclude in product(margin.SIDES, LIMITS, (0, 1), (False, True)):
            short, stop, _, price, debit, _ = side
            with self.subTest(short=short, limit=limit, extra=extra, conclude=conclude):
                r = margin.opened(short, mark_age_ms=limit, quote_age_ms=quotes)
                if conclude:
                    # The latched exit cannot fill before the payment inside the gap.
                    r.process(trade(119980, stop))
                gap(r, 119990, 120000)
                r.process(margin.payment(120000, debit, effective=119995))
                m = margin.mark(120001, price)
                r.process(m)
                r.advance(120001)
                self.assertEqual((r.account.funding, len(rows(r, "DEFERRED"))), (0, 1))
                at = 120001 + limit + extra
                if conclude:
                    r.conclude(at)
                else:
                    repair(r, bar(prices=margin.QUIET), at=at)
                    self.assertEqual(len(rows(r, "NO_HIT")), 1)
                self.check_margin(r, at, m, "STALE_MARK" if extra else "BREACH")
                self.assertEqual([(t.time, t.data["amount"]) for t in rows(r, "FUNDING")], [(at, D(debit))])
                self.assertEqual(r.account.funding, D(debit))

    def test_last_missing_quote_at_exit_eligibility(self):
        # Eligibility 120180 minus the last missing millisecond 119999 is 181 ms.
        for short, limit, quotes in product(SIDES, (0, 180, 1500), (180, 181)):
            with self.subTest(short=short, limit=limit, quotes=quotes):
                r = ResearchRun("r", replace(margin.OPTIONS, mark_age_ms=limit, quote_age_ms=quotes), 10000)
                r.process(margin.mark(10, 100000))
                r.process(signal(short, price=100000))
                r.process(quote(220, 100000, "bid" if short else "ask"))
                r.process(margin.mark(220, 100000, "fill"))
                r.process(trade(119980, 102000 if short else 98000))
                gap(r, 119990, 120000)
                repair(r, bar(prices=margin.QUIET))
                r.process(margin.payment(120180, 1))
                r.advance(120180)
                self.assertEqual(r.account.funding, 0 if quotes == 181 else 1)
                self.assertEqual([t.data["reason"] for t in rows(r, "EXCLUDED")],
                                 ["UNRESOLVED"] if quotes == 181 else [])


def aged(data):
    market = [replace(r, event_time=r.event_time - 1000) if isinstance(r, Mark) else r
              for r in data["market"]]
    return dict(data, market=market)


def setting(data, age):
    return dict(data, config=replace(data["config"], mark_age_ms=age))


class StrategyTests(unittest.TestCase):
    def check_entry(self, simulate, data, at, price, quantity):
        data = aged(data)
        for limit in (None, 1500):
            with self.subTest(strategy=simulate.__name__, at=at, quantity=quantity, limit=limit):
                r = simulate(**(data if limit is None else setting(data, limit)))
                r.advance(at + 210)
                checks = [(t.time, t.data["result"]) for t in rows(r, "PRETRADE")]
                fills = [(t.time, t.data["price"], t.data["quantity"]) for t in rows(r, "FILL")]
                if limit is None:
                    self.assertEqual(checks, [(at, "STALE_MARK")])
                    self.assertEqual(rows(r, "REJECTED")[0].data["reason"], "STALE_MARK")
                    self.assertEqual(fills, [])
                else:
                    self.assertEqual(checks, [(at, "APPROVED"), (at + 210, "APPROVED")])
                    self.assertEqual(fills, [(at + 210, price, abs(D(quantity)))])
                    self.assertEqual(r.position, D(quantity))

    def test_supertrend(self):
        for side, price, qty in (("short", 99000, "-.1009"), ("long", 101000, ".0989")):
            data = dict(run_id="r", opening_cash=10000, minutes=flips.flips(side, count=1),
                        market=flips.entry(1, flips.T, side, price))
            self.check_entry(run_supertrend, dict(data, config=flips.SINGLE), flips.T, price, qty)
            self.check_entry(run_supertrend_trades, dict(data, config=flips.CONFIG), flips.T, price, qty)

    def test_hull(self):
        data = hull.example()
        first = dict(data, minutes=[pair for pair in data["minutes"] if pair[1] <= hull.T8],
                     market=data["market"][:3], recovery=())
        self.check_entry(run_hull_suite, first, hull.T8, 100470, ".0965")

    def compare(self, simulate, config):
        default = simulate(config)
        explicit = simulate(replace(config, mark_age_ms=config.quote_age_ms))
        self.assertIsNone(default._state.cfg.mark_age_ms)
        self.assertEqual(explicit._state.cfg.mark_age_ms, config.quote_age_ms)
        normalized = dict(vars(explicit._state), cfg=replace(explicit._state.cfg, mark_age_ms=None))
        self.assertEqual(_dump(vars(default._state)), _dump(normalized))

    def test_omitted_and_explicit_quote_limit(self):
        for short, scenario in product(SIDES, ("entry", "breach", "liquidation", "repair")):
            with self.subTest(short=short, scenario=scenario):
                def simulate(config):
                    r = margin.opened(short, config=config)
                    if scenario == "repair":
                        gap(r)
                        repair(r, bar(prices=margin.QUIET))
                    elif scenario != "entry":
                        margin.funded_long(r, short)
                        r.process(liquidation.close_quote(short))
                        r.process(liquidation.bad_mark(short))
                        r.advance(300)
                    return r

                self.compare(simulate, replace(margin.OPTIONS, quote_age_ms=240,
                                               liquidation=scenario == "liquidation"))
        for simulate, fixture in ((run_supertrend_trades, trend.trades), (run_hull_suite, hull.example)):
            with self.subTest(strategy=simulate.__name__):
                data = fixture()
                self.compare(lambda config: simulate(**dict(data, config=config)), data["config"])


RESTARTS = (
    (start_supertrend_trades, resume_supertrend_trades, run_supertrend_trades, trend.gap, trend.trades),
    (start_hull_suite, resume_hull_suite, run_hull_suite, hull.example, hull.small),
)


class StorageTests(unittest.TestCase):
    def interrupt(self, path, data, number, start, resume):
        with self.assertRaises(trend.Interrupted):
            interrupt(path, data, number, "after_commit", trend.stop, (start, resume))
        with closing(sqlite3.connect(path)) as db:
            raw, = db.execute("SELECT config FROM metadata").fetchone()
            stored = json.loads(raw)["mark_age_ms"]
            self.assertIs(type(stored), type(data["config"].mark_age_ms))
            self.assertEqual(stored, data["config"].mark_age_ms)

    def test_resume_in_the_middle(self):
        for start, resume, simulate, fixture, _ in RESTARTS:
            with self.subTest(strategy=simulate.__name__), TemporaryDirectory() as folder:
                path = Path(folder) / "run.sqlite"
                data = setting(aged(fixture()), 1500)
                self.interrupt(path, data, 9, start, resume)
                with RunJournal.open(path) as j:
                    self.assertEqual((j.paused, j.sequence, j.config.mark_age_ms), (True, 9, 1500))
                    self.assertEqual(j.position, D(".0965"))
                with resume(path, **data) as j:
                    self.assertFalse(j.paused)
                    self.assertGreater(j.sequence, 9)
                    run = simulate(**dict(data, run_id=j.run_id))
                    self.assertEqual(_dump(vars(j._run._state)), _dump(vars(run._state)))
                    j.advance(j.sequence + 1, j.clock)
                    run.advance(run.clock)
                    self.assertEqual(_dump(vars(j._run._state)), _dump(vars(run._state)))

    def test_different_settings_refused_unchanged(self):
        for start, resume, _, _, fixture in RESTARTS:
            for value, changes in ((1500, (1499, None)), (None, (1500, 250)), (250, (None,)), (0, (None,))):
                with self.subTest(strategy=start.__name__, value=value), TemporaryDirectory() as folder:
                    path = Path(folder) / "run.sqlite"
                    data = setting(fixture(), value)
                    self.interrupt(path, data, 3, start, resume)
                    before = path.read_bytes()
                    for other in changes:
                        with self.assertRaises(ContinuityError), resume(path, **setting(data, other)):
                            self.fail("accepted a different mark age")
                        self.assertEqual(path.read_bytes(), before)

    def test_previous_engine_refused_unchanged(self):
        for start, resume, _, _, fixture in RESTARTS:
            with self.subTest(strategy=start.__name__), TemporaryDirectory() as folder:
                path = Path(folder) / "run.sqlite"
                data = fixture()
                with start(path, **data) as j:
                    self.assertNotEqual(j.engine_version, OLD_ENGINE)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("UPDATE metadata SET engine_version = ?", (OLD_ENGINE,))
                before = path.read_bytes()
                for reopen, kwargs in ((RunJournal.open, {}), (resume, data)):
                    with self.assertRaisesRegex(JournalError, "different engine version"), reopen(path, **kwargs):
                        self.fail("accepted the previous engine")
                    self.assertEqual(path.read_bytes(), before)
