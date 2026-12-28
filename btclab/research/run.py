"""One ordered stream. Only a successful call publishes its staged state."""

from bisect import insort_right
from contextlib import contextmanager
from copy import copy
from dataclasses import replace
from decimal import Decimal, localcontext
from fractions import Fraction
from threading import Lock
from types import MappingProxyType
from typing import NamedTuple

from btclab.ledger import Account, Fill, Funding, OrderRejection
from btclab.ledger.money import ARITHMETIC, USDT_QUANTUM, ZERO, positive, posting
from btclab.margin import margin_state
from btclab.pretrade import validate_entry

from .records import (
    MINUTE, Backfill, CloseRequest, Config, ConflictError, GapEnd, GapStart, Levels, Mark, Quote,
    ResearchError, Settlement, Signal, Trace, Trade, millis, require, text,
)
from .recovery import check_range, recover, validate


class _Closed(NamedTuple):
    attempt_id: str
    entry: int
    exit_window: tuple[int, int]
    long: bool
    levels: Levels
    possible_exit: int | None
    reductions: dict[int, Decimal]


class _PendingExit(NamedTuple):
    time: int
    reason: str
    source_id: str
    order_id: str
    event_time: int
    eligible_at: int

    def source(self):
        if self.reason == "REVERSAL":
            return {"reversal_id": self.source_id}
        key = "request_id" if self.reason == "STRATEGY" else "trade_id"
        return {key: self.source_id}

    def trace(self):
        data = dict(reason=self.reason, **self.source(), order_id=self.order_id,
                    event_time=self.event_time, eligible_at=self.eligible_at)
        return Trace(self.time, "TRIGGER", MappingProxyType(data))


class ResearchRun:
    def __init__(self, run_id, config, opening_cash):
        text(run_id)
        require(type(config) is Config, "expected Config")
        try:
            cash = positive(opening_cash)
        except (ValueError, TypeError) as exc:
            raise ResearchError("invalid opening cash") from exc
        self._active = Lock()
        self._state = _State(run_id, replace(config), Account(cash))

    status = property(lambda self: self._state.status)
    clock = property(lambda self: self._state.clock)
    account = property(lambda self: copy(self._state.account))
    cash = property(lambda self: self._state.account.cash)
    position = property(lambda self: self._state.account.position)
    pending_exit = property(lambda self: self._state.pending and self._state.pending.trace())
    protection = property(lambda self: replace(self._state.levels) if self.position else None)

    @property
    def trace(self):
        # A mapping proxy can leak its backing dict through reflected operators.
        # Copy each mapping. Its values are scalars or tuples of scalars.
        return tuple(Trace(t.time, t.kind, MappingProxyType(dict(t.data))) for t in self._state.trace)

    @contextmanager
    def _call(self):
        require(self._active.acquire(blocking=False), "nested call on this run")
        try:
            with localcontext(ARITHMETIC):
                yield
        finally:
            self._active.release()

    def process(self, record):
        with self._call():
            self._state, result = self._stage("process", record)
            return result

    def advance(self, at):
        with self._call():
            self._state, _ = self._stage("advance", at)

    def conclude(self, at):
        with self._call():
            self._state, _ = self._stage("conclude", at)

    def _stage(self, call, value):
        """Under _call, build the whole next state without publishing it."""
        if call == "process":
            record = _record(value)
            state = self._state.stage()
            if not state.receive(record):
                # Reserve only the report ID, never the extra bars of a late repeat.
                reserved = self._state.stage()
                reserved.seen.setdefault(record.source_id, state.seen[record.source_id])
                return reserved, "duplicate"
            return state, "accepted"

        millis(value)
        s = self._state.stage()
        s.move(value, True)
        if call == "conclude" and s.account.position:
            s.conclude()
        return s, "accepted"


def _record(record):
    kinds = (Signal, CloseRequest, Quote, Mark, Trade, Settlement, GapStart, GapEnd, Backfill)
    require(any(type(record) is kind for kind in kinds), "unsupported record")
    return replace(record)


class _State:
    def __init__(self, run_id, config, account):
        self.run_id, self.cfg, self.account = run_id, config, account
        self.status, self.clock, self.sealed = "HEALTHY", None, False
        self.seen, self.bars, self.quotes = {}, {}, {}
        self.end_quotes = []
        self.marks, self.posted, self.breached = [None], [], False
        self.credits = []  # Posted in this millisecond. They can also post after what conclude releases.
        self.trace, self.settlements, self.deferred, self.kept, self.tied = [], [], [], [], []
        self.start = self.end = self.uncertain = None
        self.possible_exit = self.vetoed_window = None
        self.exposed_in_gap = self.waiting_for_repair = False
        self.coverage = self.pending_repair = self.pending_at_gap = None
        self.second_start = self.pending_gap = None
        self.signal = self.levels = self.approval = self.pending = None
        self.reversal = None
        self.last_fills = {}
        self.create = self.attempt = self.entry = self.exit_window = None
        self.closed, self.number, self.funding, self.reductions = [], 0, [], {}
        self.attempt_id = run_id

    def stage(self):
        # Container contents are private frozen records. Account copies its own history.
        staged = copy(self)
        for name, value in vars(self).items():
            if isinstance(value, (dict, list, Account)):
                setattr(staged, name, copy(value))
        return staged

    def log(self, kind, **data):
        self.trace.append(Trace(self.clock, kind, data))

    def order_id(self, kind):
        return self.attempt_id + ":" + kind

    def trade_at(self, at):
        if self.entry is not None and self.entry <= at:
            return self
        return next((t for t in reversed(self.closed) if t.entry <= at), None)

    def doubt(self, at):
        """Earliest possible exit for funding, independent of the trace cutoff."""
        trade = self.trade_at(at)
        if trade and (trade.possible_exit is None or at < trade.possible_exit):
            if trade is self:
                self.possible_exit = at
            else:
                self.closed[self.closed.index(trade)] = trade._replace(possible_exit=at)

    def blocked_exit(self, interval, **evidence):
        self.doubt(interval[0])
        self.log("EXIT_BLOCKED", interval=interval, order_id=self.order_id("exit"), **evidence)

    def unresolved(self, reason, interval=None, *, cutoff=None, **data):
        if interval is None:
            interval = (self.clock, self.clock + 1)
        if cutoff is None:
            cutoff = interval[0]
        exposed = self.exposed_in_gap if reason == "TRADE_OUTSIDE_BAR" else self.account.position
        if reason == "ENTRY_TIE" and cutoff != self.entry:
            exposed = False
        # OVERLAP is earlier evidence even when a contradiction moves its cutoff.
        latched = self.pending and cutoff >= self.pending.time
        if exposed and reason != "FUNDING" and (not latched or reason in ("SIZE", "OVERLAP", "MARGIN")):
            self.doubt(cutoff)
        self.uncertain = cutoff if self.uncertain is None else min(self.uncertain, cutoff)
        self.status = "UNRESOLVED"
        self.log("UNRESOLVED", reason=reason, interval=interval, uncertain_from=self.uncertain, **data)
        if self.reversal:
            r, self.reversal = self.reversal, None
            self.log("MISSED", reason="UNRESOLVED", signal_id=r.source_id, bar_id=r.bar.source_id,
                     interval=(r.bar.start, r.bar.end))
        if self.cfg.consecutive and self.attempt is not None:
            self.miss("UNRESOLVED")
            self.create = self.attempt = None

    def remember(self, record):
        key = record.source_id
        content = (record.contract, frozenset(record.bars)) if type(record) is Backfill else record
        if key in self.seen:
            if self.seen[key] != content:
                raise ConflictError("source ID has different content")
            return False
        require(record.contract == self.cfg.contract, "wrong contract")
        repeated = (type(record) is GapStart or type(record) is GapEnd) and any(
            type(g) is type(record) and g.at == record.at for g in self.seen.values())
        self.seen[key] = content
        return not repeated

    def remember_bar(self, bar):
        self.remember(bar)
        require(bar.basis == "last", "wrong bar basis")
        if not bar.final:
            return
        known = self.bars.setdefault(bar.start, bar)
        if replace(bar, source_id=known.source_id) != known:
            raise ConflictError("competing minute bars")

    def receive(self, r):
        if type(r) is Mark:
            require(self.cfg.pretrade is not None, "mark requires PreTrade")
        if type(r) is Signal and r.reverse and r.source_id not in self.seen:
            require(self.cfg.reversals, "reverse requires reversals")
        if not self.remember(r):
            return False
        if type(r) is Backfill:
            bars = validate(self, r)
            if not bars:
                return False
            self.move(r.discovered_at)
            require(self.second_start in (None, self.clock) or self.status == "UNRESOLVED",
                    "second gap is unsupported")
            self.coverage = (bars[0].start, bars[-1].end)
            self.pending_repair = (r, bars)
            return True
        self.move(r.at if type(r) is GapStart or type(r) is GapEnd else r.available_at)
        if type(r) is Signal:
            self.remember_bar(r.bar)
            self.decide(r)
        elif type(r) is CloseRequest:
            if not self.account.position:
                reason = "FLAT"
            elif self.status != "HEALTHY":
                reason = self.status
            elif r.decided_at <= self.entry:
                reason = "BEFORE_ENTRY"
            elif self.clock > r.decided_at + self.cfg.signal_deadline_ms:
                reason = "LATE"
            elif self.pending:
                reason = "EXIT_PENDING"
            else:
                self.latch(r, "STRATEGY")
                return True
            self.log("SKIPPED", request_id=r.source_id, reason=reason, decided_at=r.decided_at)
        elif type(r) is Quote or type(r) is Mark:
            second_gap_mark = type(r) is Mark and self.second_start is not None
            if second_gap_mark and self.clock > self.second_start:
                return True
            if self.start is None or (self.end is not None and r.event_time >= self.end):
                if second_gap_mark:
                    self.possible_mark(r)
                else:
                    self.update_quote(r)
            elif type(r) is Mark and self.start == self.clock:
                self.possible_mark(r)
            elif self.end is None and r.event_time == self.clock:
                self.end_quotes.append(r)
        elif type(r) is Trade:
            require(r.basis == "last", "wrong trade basis")
            if self.start is not None and (not self.coverage or self.pending_repair):
                self.kept.append(r)
                if self.entry is None or r.event_time <= self.entry:
                    self.trade(r)
            elif self.coverage and self.start <= r.event_time < self.end:
                check_range(self, r)
            elif self.entry is None and r.event_time == self.clock:
                self.tied.append(r)
            else:
                self.trade(r)
        elif type(r) is Settlement:
            self.settlements.append(r)
        elif type(r) is GapStart:
            self.gap(r)
        else:
            require(self.start is not None and self.end is None and self.start < r.at, "unexpected gap end")
            self.end = r.at
            for q in self.end_quotes:
                self.update_quote(q)
            self.log("GAP_END", source_id=r.source_id, interval=(self.start, self.end))
        return True

    def update_quote(self, q):
        key = "mark" if type(q) is Mark else q.side
        old = self.quotes.get(key)
        if old is None or old.event_time <= q.event_time:
            if key == "mark":
                self.marks.append(q)
            self.quotes[key] = q
        elif key == "mark":
            self.possible_mark(q)

    def possible_mark(self, m):
        # It could have preceded a newer mark or GapStart, but not the opening mark.
        opening = self.marks[0]
        if opening is None or opening.event_time <= m.event_time:
            insort_right(self.marks, m, lo=1, key=lambda other: other.event_time)

    def move(self, at, seal=False):
        if self.clock is not None:
            require(at > self.clock or at == self.clock and (seal or not self.sealed), "past time")
            if at == self.clock and self.sealed:
                return
            if at > self.clock:
                if not self.sealed:
                    self.finish()
                # A simultaneous GapEnd can restore a waiting mark after the second GapStart.
                if self.second_start is not None:
                    self.quotes.pop("mark", None)
                # Keep possible opening marks through GapStart and a same-time conclusion.
                current = self.quotes.get("mark")
                if current:
                    self.marks = [m for m in self.marks if m and m.event_time == current.event_time
                                  and m.available_at == current.available_at]
                else:
                    self.marks = [current]
                self.credits.clear()
            # Eligibility also matters for a frozen position with a usable quote.
            while self.status == "HEALTHY" or (self.pending and self.possible_exit is None):
                due = self.create if self.create is not None else self.attempt
                if self.pending:
                    due = self.pending.eligible_at
                if due is None or not self.clock < due < at:
                    break
                self.clock = due
                self.finish()
        self.clock, self.sealed = at, seal
        if seal:
            self.finish()

    def finish(self):
        if self.closed and self.settlements:
            self.settle_earlier()
        # A quiet repair can restore HEALTHY during this millisecond.
        liquidate = self.cfg.liquidation and self.status == "HEALTHY"
        self.end_quotes.clear()  # Only a GapEnd in this instant can accept them.
        # Entry ties are known before the repair. Only gap payments wait for it.
        if self.waiting_for_repair or self.pending_repair:
            due, self.settlements = self.settlements, []
            for f in due:
                if f.effective_at == self.entry:
                    self.settle(f)
                elif self.waiting_for_repair and f.effective_at >= self.start:
                    self.deferred.append(f)
                    self.log("DEFERRED", reason="GAP", interval=(self.start, self.end),
                             source_id=f.source_id, effective_at=f.effective_at, amount=f.amount)
                else:
                    self.settlements.append(f)
        if self.pending_repair or self.pending_gap:
            cutoff = recover(self, *self.pending_repair) if self.pending_repair else None
            if self.pending_gap:
                self.second_gap(self.pending_gap, cutoff)
                self.pending_gap = None
            if self.pending_repair or self.can_release_without_repair():
                self.waiting_for_repair = False
                self.release()
            self.pending_repair = None
        if self.status == "HEALTHY":
            self.attempt_entry()
        breach = None
        if self.pending and self.possible_exit is None and self.clock >= self.pending.eligible_at:
            breach = self.execute(False)
        if self.account.position and not breach and self.clock not in self.reductions:
            breach = self.margin(liquidate=liquidate)
        for t in self.tied:
            self.trade(t)
        self.tied.clear()
        if self.settlements or breach:
            self.post_due(breach)
        self.credits = [f for _, _, f in self.posted if f.amount > 0]
        self.posted.clear()
        if (self.cfg.consecutive and self.status == "HEALTHY"
                and not self.account.position and self.entry is not None):
            self.closed.append(_Closed(self.attempt_id, self.entry, self.exit_window,
                                       self.long, self.levels, self.possible_exit, self.reductions))
            self.signal = self.levels = self.approval = None
            self.entry = self.exit_window = self.pending = self.possible_exit = None
            self.breached, self.funding, self.reductions = False, [], {}
            if self.reversal:
                r, self.reversal = self.reversal, None
                self.decide(r, after_close=True)
                self.attempt_entry()  # Zero delays can make the order due in this millisecond.

    def attempt_entry(self):
        if self.create == self.clock:
            self.create = None
            self.log("CREATED", signal_id=self.signal, order_id=self.order_id("entry"),
                     eligible_at=self.eligible, expires_at=self.expiry)
        if self.attempt == self.clock:
            self.attempt = None
            if self.eligible > self.expiry:
                self.create = None
                self.miss("EXPIRED")
            else:
                self.execute(True)

    def conclude(self):
        if self.start is not None and not self.coverage:
            self.unresolved("UNREPAIRED", (self.start, self.clock if self.end is None else self.end))
        if self.second_start is not None:
            self.unresolved("UNREPAIRED", (self.second_start, self.clock))
        self.waiting_for_repair = False
        self.release()
        if self.posted or self.settlements:
            self.post_due(self.margin())
        self.posted.clear()

    def margin(self, *, estimate=False, remaining=None, liquidate=False):
        a, option = self.account, self.cfg.pretrade
        if not option or not a.position or self.breached:
            return
        # A reconstructed close precedes all post-gap marks and outstanding payments.
        marks = [None] if estimate else self.marks
        waiting = [] if estimate else [
            f for f in self.settlements if self.entry < f.effective_at and f.effective_at not in self.reductions
            and (self.possible_exit is None or f.effective_at < self.possible_exit)]
        # Waiting credits can post last. A debit at the exit time can prevent the fill.
        payments = [f for _, _, f in self.posted]
        payments.extend(f for f in waiting if f.amount < 0)
        now = [f for f in waiting if f.effective_at == self.clock]
        if remaining is not None:
            waiting = [f for f in waiting if f.effective_at != self.clock]
        disputed = []
        if self.reductions:
            # A later receipt can already have reserved its ID while closing this millisecond.
            disputed = [f for f in self.seen.values() if type(f) is Settlement and f.amount < 0
                        and f.available_at <= self.clock and f.effective_at in self.reductions]
        report = bool(self.posted or waiting) or any(m and m.available_at == self.clock for m in marks)
        if not payments and not report and not any(f.available_at == self.clock for f in disputed):
            return
        whole, entry, rate = abs(a.position), a.average_entry, option.maintenance_rate
        side = "long" if a.position > 0 else "short"

        def share(f, size):
            amount = posting(f.amount)
            if not self.reductions and size == whole:
                return amount
            # A debit effective now can follow the proposed fill and burden the rest in full.
            if f.effective_at == self.clock:
                return Fraction(amount)
            held = next((q for at, q in self.reductions.items() if at > f.effective_at), whole)
            return Fraction(amount * size) / Fraction(held)

        def reported(total):
            if isinstance(total, Decimal):
                return total
            # Truncate fractional ticks towards zero so an in-range value stays in range.
            return USDT_QUANTUM * int(total / Fraction(USDT_QUANTUM))

        def unfunded(m, size):
            signed = size if a.position > 0 else -size
            return size*entry + signed*(m.price - entry) - size*m.price*rate

        # A repair may already have posted funding. Start before its first posting.
        index, count = len(self.trace), len(self.funding)
        if self.posted:
            index, count, _ = self.posted[0]
        payments.sort(key=lambda f: (f.effective_at, f.amount))

        def assess(m, funding, size):
            return margin_state(side=side, quantity=size, entry=entry, mark=m.price, leverage=1,
                                maintenance_rate=option.maintenance_rate, settled_funding=funding)

        if self.clock == self.entry:
            marks = marks[-1:]
        mark = marks[-1]
        result = "STALE_MARK" if mark else "NO_MARK"
        fresh = [m for m in marks if m and self.clock - m.event_time <= self.cfg.mark_limit_ms]
        state = worst = None
        sizes = (whole, remaining) if remaining else (whole,)
        for size in sizes:
            zero = Fraction() if self.reductions or size != whole else ZERO
            total = sum((share(f, size) for f in self.funding[:count]), zero)
            funding = sum((share(f, size) for _, _, f in self.posted), total)
            total -= sum((share(f, size) for f in self.credits), zero)
            total += sum((share(f, size) for f in disputed), zero)
            earlier_low = low = total
            for f in payments:
                total += share(f, size)
                low = min(low, total)
                if f.effective_at < self.clock:
                    earlier_low = low

            assumed = reported(low)
            for m in fresh:
                state = assess(m, assumed, size)
                # The reported funding can put the buffer on the other side of zero.
                if unfunded(m, size) <= -low and (not worst or state.buffer < worst.buffer):
                    worst, mark = state, m
            if worst:
                break
            if size == whole:
                passed = state, funding, low
        else:
            if not report:
                return
            # Only a breach of the remainder changes the record of the whole position.
            size = whole
            state, funding, low = passed
        uncertain = {}
        if worst:
            self.breached = True
            result, state = "BREACH", worst
            lowest = min(unfunded(m, size) for m in fresh)
            for f in now:
                without = min(earlier_low, total - min(zero, share(f, size)))
                if remaining is not None or lowest <= -without:
                    uncertain[f.source_id] = f
        settled = sum((share(f, size) for f in waiting if f.source_id not in uncertain), funding)
        confirmed = reported(settled)
        if state and not worst:
            result = "SAFE"
            if settled != low:
                state = assess(mark, confirmed, size)
        data = dict(result=result, side=side, quantity=size, entry=entry,
                    mark=mark and mark.price, mark_id=mark and mark.source_id,
                    mark_time=mark and mark.event_time, assumed_funding=assumed if worst else confirmed,
                    confirmed_funding=confirmed,
                    equity=state and state.isolated_equity, maintenance=state and state.maintenance_margin,
                    buffer=state and state.buffer)
        self.trace.insert(index, Trace(self.clock, "MARGIN", data))
        if worst:
            if liquidate and (q := self.liquidation_quote()):
                high = sum((share(f, size) for f in waiting if f.amount > 0), funding)
                newest = marks[-1].event_time
                loss = max(ZERO, a.position * (entry - q.price))
                fee = size * q.price * self.cfg.taker_fee_rate
                if (loss + fee - size * entry <= low
                        and all(unfunded(m, size) <= -high for m in fresh if m.event_time == newest)):
                    self.fill(False, q.price, q.price, ZERO, basis=q.side, quote_id=q.source_id,
                              reason="LIQUIDATION", mark_id=mark.source_id)
                    return
            return mark.source_id, uncertain

    def liquidation_quote(self):
        if self.status != "HEALTHY" or self.pending or self.possible_exit is not None:
            return
        if any(f.effective_at == self.entry and f.amount for f in self.settlements):
            return
        q = self.quotes.get("bid" if self.long else "ask")
        if (q is None or q.price is None or q.available_at >= self.clock
                or self.clock - q.event_time > self.cfg.quote_age_ms or self.used_quote(q)):
            return
        tied = (r for r in self.seen.values() if type(r) is Quote and r.side == q.side
                and r.event_time == q.event_time and r.available_at == q.available_at)
        if all(r.price == q.price and r.size >= self.quantity for r in tied):
            return q

    def decide(self, r, *, after_close=False):
        b, c = r.bar, self.cfg
        direction = r.direction
        if direction is None and b.close != b.open:
            direction = "long" if b.close > b.open else "short"
        reversing = r.reverse and not after_close
        info = dict(signal_id=r.source_id, bar_id=b.source_id, interval=(b.start, b.end))
        overlap = self.start is not None and self.start < b.end and (self.end is None or b.start < self.end)
        if self.status != "HEALTHY" or overlap:
            self.log("MISSED", reason="GAP" if overlap else self.status, **info)
        elif self.clock > b.end + c.signal_deadline_ms:
            self.log("MISSED", reason="LATE", **info)
        elif not c.consecutive and self.signal is not None:
            self.log("IGNORED", reason="ATTEMPTED", **info)
        elif not b.final:
            self.log("IGNORED", reason="FORMING", **info)
        elif reversing and not self.account.position:
            self.log("IGNORED", reason="FLAT", **info)
        elif reversing and self.pending:
            self.log("IGNORED", reason="EXIT_PENDING", **info)
        elif reversing and b.end <= self.entry:
            self.log("IGNORED", reason="BEFORE_ENTRY", **info)
        elif c.consecutive and self.account.position and not reversing:
            self.log("IGNORED", reason="POSITION_OPEN", **info)
        elif c.consecutive and self.attempt is not None:
            self.log("IGNORED", reason="ORDER_PENDING", **info)
        elif c.consecutive and not after_close and any(
                type(s) is Signal and s is not r and s.bar.final and s.bar.end >= b.end
                for s in self.seen.values()):
            self.log("IGNORED", reason="OLD_CANDLE", **info)
        elif direction is None:
            self.log("NO_TRADE", reason="FLAT_BAR", **info)
        elif reversing:
            if (direction == "long") == self.long:
                self.log("IGNORED", reason="SAME_SIDE", **info)
            else:
                self.reversal = r
                self.latch(r, "REVERSAL")
        else:
            identity = {}
            if c.consecutive:
                self.number += 1
                self.attempt_id = f"{self.run_id}:{self.number}"
                identity["attempt_id"] = self.attempt_id
                self.approval = None
            self.signal, self.long = r.source_id, direction == "long"
            self.levels = c.long if self.long else c.short
            self.log("DECISION", side=direction,
                     stop=self.levels and self.levels.stop, target=self.levels and self.levels.target,
                     **info, **identity)
            reason = self.reject(b.close)
            if not reason and c.pretrade:
                reason = self.pretrade(b.close, "close", b.source_id)
            if reason:
                event = OrderRejection(self.order_id("entry"), reason)
                self.account.apply(event)
                self.log("REJECTED", event_id=event.event_id, reason=reason, **info)
                return
            self.decision = self.clock
            self.expiry = self.clock + c.entry_lifetime_ms
            creation = self.clock + c.processing_ms
            self.create = creation if creation <= self.expiry else None
            self.eligible = creation + c.order_delay_ms
            self.attempt = min(self.expiry, self.eligible)

    def reject(self, price):
        c, levels = self.cfg, self.levels
        if levels is None:
            return "NO_LEVELS"
        if c.entry_order != "market" or levels.target_order != "market" or c.trigger_basis != "last":
            return "UNSUPPORTED"
        if not c.pretrade and (c.quantity < c.minimum_quantity or c.quantity % c.quantity_step):
            return "QUANTITY"
        if any(p % c.tick for p in (levels.stop, levels.target) if p is not None):
            return "TICK"
        if self.touch(price):
            return "LEVELS"

    def touch(self, price, trade=None):
        trade = trade or self
        stop, target = trade.levels.stop, trade.levels.target
        if stop is not None and (price <= stop if trade.long else price >= stop):
            return "STOP"
        if target is not None and (price >= target if trade.long else price <= target):
            return "TARGET"

    @property
    def quantity(self):
        return self.approval.quantity if self.approval else self.cfg.quantity

    def pretrade(self, price, basis, price_id):
        c, option, frozen = self.cfg, self.cfg.pretrade, self.approval
        side = "long" if self.long else "short"
        funds, requested = self.account.cash, self.quantity
        mark = self.quotes.get("mark")
        decision = sizing = None
        if mark is None:
            result = "NO_MARK"
        elif self.clock - mark.event_time > c.mark_limit_ms:
            result = "STALE_MARK"
        else:
            # Sizing counts the exit fee at the stop. A repair charges it at the rounded estimate.
            allowance, fee = c.gap_allowance, c.taker_fee_rate
            remainder = allowance % c.tick
            if remainder:
                allowance += c.tick - remainder
            slippage = allowance * (1 - fee if self.long else 1 + fee)
            decision = validate_entry(
                side=side, entry=price, quantity=requested, stop=self.levels.stop,
                equity=funds, available=funds, mark=mark.price, leverage=1,
                entry_fee_rate=fee, exit_fee_rate=fee, slippage=slippage,
                preset=option.preset, risk_percent=option.risk_percent,
                maintenance_rate=option.maintenance_rate, tick=c.tick,
                quantity_step=c.quantity_step, minimum_quantity=c.minimum_quantity,
            )
            sizing = decision.sizing
            if not decision.approved:
                result = decision.stage.upper()
            elif frozen and (sizing.quantity != frozen.quantity or sizing.stop != frozen.stop
                             or sizing.loss_after_costs > frozen.risk_budget):
                result = "CHANGED"
            else:
                result = "APPROVED"

        terms = frozen or sizing
        self.log("PRETRADE", check="ELIGIBILITY" if frozen else "DECISION", result=result,
                 signal_id=self.signal, order_id=self.order_id("entry"), side=side,
                 price=price, basis=basis, price_id=price_id, mark=mark and mark.price,
                 mark_id=mark and mark.source_id, mark_time=mark and mark.event_time,
                 funds=funds, requested=requested, quantity=sizing and sizing.quantity,
                 stop=terms.stop if terms else self.levels.stop, stop_source=terms and terms.stop_source,
                 target=self.levels.target, risk_budget=terms and terms.risk_budget,
                 loss=sizing and sizing.loss_after_costs, adjustments=sizing.adjustments if sizing else (),
                 stage=decision and decision.stage, reasons=decision.reasons if decision else (),
                 message=decision and decision.message)
        if result != "APPROVED":
            return result
        if not frozen:
            self.approval = sizing
            self.levels = replace(self.levels, stop=sizing.stop)

    def miss(self, reason, q=None):
        self.log("MISSED", signal_id=self.signal, order_id=self.order_id("entry"),
                 reason=reason, quote_id=q.source_id if q else None, interval=(self.decision, self.expiry))

    def used_quote(self, q):
        return q.side in self.last_fills and q.event_time <= self.last_fills[q.side]

    def execute(self, opening):
        c = self.cfg
        q = self.quotes.get("ask" if self.long == opening else "bid")
        if not opening and self.start is not None:
            # GapStart clears quotes. Even a withdrawal after GapEnd supersedes
            # any quote that could have arrived in the last missing millisecond.
            missing = self.end is None or self.second_start is not None
            if missing or (self.clock == self.pending.eligible_at and self.pending_at_gap
                           and q is None and self.clock - (self.end - 1) <= c.quote_age_ms):
                self.doubt(self.clock)
                return
        if q is None or q.price is None or self.clock - q.event_time > c.quote_age_ms:
            if opening:
                self.miss("NO_QUOTE" if q is None else "WITHDRAWN" if q.price is None else "STALE", q)
            return
        if self.used_quote(q):
            if opening:
                self.miss("OLD_QUOTE", q)
            return
        quantity = abs(self.account.position) if self.reductions else self.quantity
        if not opening and c.partial_exits and q.size < quantity:
            quantity = min(q.size, quantity - c.minimum_quantity)
            quantity -= quantity % c.quantity_step
            if quantity < c.minimum_quantity:
                return
        if not opening and self.status == "UNRESOLVED":
            self.blocked_exit((self.clock, self.clock + 1), reason=self.pending.reason,
                              **self.pending.source(), quote_id=q.source_id)
            return
        if q.size < quantity:
            if opening:
                self.miss("SIZE", q)
            else:
                self.unresolved("SIZE", quote_id=q.source_id)
            return
        if opening:
            if self.touch(q.price):
                return self.miss("LEVELS", q)
            if c.pretrade:
                reason = self.pretrade(q.price, q.side, q.source_id)
                if reason:
                    return self.miss(reason, q)
            cost = q.price * self.quantity
            if cost + posting(cost * c.taker_fee_rate) > self.account.cash:
                return self.miss("CASH", q)
        elif breach := self.margin(remaining=abs(self.account.position) - quantity):
            return breach
        trigger = {} if opening else dict(**self.pending.source(),
                                          reason=self.pending.reason, triggered_at=self.pending.time)
        self.fill(opening, q.price, q.price, ZERO, quantity, basis=q.side, quote_id=q.source_id, **trigger)

    def fill(self, opening, price, reference, adjustment, quantity=None, **source):
        c, a = self.cfg, self.account
        estimate = "bar_id" in source
        if estimate:
            self.margin(estimate=True)
        if quantity is None:
            quantity = self.quantity
        event_id = order_id = self.order_id("entry" if opening else "exit")
        if source.get("reason") == "LIQUIDATION":
            event_id = order_id = self.order_id("liquidation")
        elif not opening and not estimate and c.partial_exits:
            event_id += f":{len(self.reductions) + 1}"
        side = "buy" if self.long == opening else "sell"
        before, held = a.fees, abs(a.position)
        a.apply(Fill(event_id, side, quantity, price, c.taker_fee_rate, "taker",
                     "open" if opening else "reduce"))
        if not estimate:
            self.last_fills[source["basis"]] = self.clock
        if opening:
            self.entry = self.clock
            # A mark at or beyond the stop would have prevented this entry.
            stop = self.levels.stop
            self.marks = [m for m in self.marks
                          if m is None or (m.price > stop if self.long else m.price < stop)]
        elif a.position:
            self.reductions[self.clock] = held
        else:
            self.exit_window = source.get("interval", (self.clock, self.clock + 1))
            self.pending = None
        self.log("FILL", signal_id=self.signal, order_id=order_id, event_id=event_id,
                 evidence="RECONSTRUCTED_ESTIMATE" if estimate else "QUOTE_BASED",
                 model="candle" if estimate else "quote", side=side, quantity=quantity,
                 reference=reference, adjustment=adjustment, price=price,
                 rounding=price - (reference + adjustment), fee_rate=c.taker_fee_rate,
                 fee=a.fees - before, cash=a.cash, posted_at=self.clock, **source)

    def trade(self, t):
        trade = self.trade_at(t.event_time)
        if trade is None:
            return
        reason = self.touch(t.price, trade)
        if not reason:
            return
        if t.event_time == trade.entry:
            self.unresolved("ENTRY_TIE", (trade.entry, trade.entry + 1), trade_id=t.source_id)
        elif trade is self and self.account.position and self.possible_exit is None:
            self.latch(t, reason)

    def latch(self, r, reason):
        if not self.pending:
            if type(r) is Signal:
                event_time = r.bar.end
            else:
                event_time = r.decided_at if type(r) is CloseRequest else r.event_time
            self.pending = _PendingExit(self.clock, reason, r.source_id, self.order_id("exit"),
                                        event_time, self.clock + self.cfg.order_delay_ms)
            self.trace.append(self.pending.trace())

    def gap(self, r):
        self.quotes.clear()
        if self.attempt is not None:
            self.miss("GAP")
            self.create = self.attempt = None
        if self.start is None:
            self.start = r.at
            self.pending_at_gap = self.pending
            self.exposed_in_gap = self.waiting_for_repair = bool(self.account.position)
            self.log("GAP_START", source_id=r.source_id)
            if self.status != "UNRESOLVED":
                self.status = "RECOVERING"
            if self.pending:
                self.unresolved("PENDING_EXIT", source_id=r.source_id)
            return
        if self.second_start is None:
            self.second_start = r.at
        if not self.account.position and self.status != "UNRESOLVED":
            self.status = "RECOVERING"
            self.log("BLOCKED", reason="SECOND_GAP", source_id=r.source_id)
        elif self.coverage and not self.pending_repair:
            self.second_gap(r)
        else:
            # This instant can still establish how much of the first gap was quiet.
            self.pending_gap = r

    def second_gap(self, r, cutoff=None):
        interval = None if self.coverage else (self.start, self.end)
        self.unresolved("SECOND_GAP", interval, cutoff=cutoff, source_id=r.source_id)
        if self.pending:
            self.unresolved("PENDING_EXIT", source_id=r.source_id)

    def can_release_without_repair(self):
        if not self.pending_at_gap:
            return False
        # Only a whole minute before the gap and starting before the trigger can add doubt.
        first = (self.entry + MINUTE - 1) // MINUTE * MINUTE
        return first >= self.pending_at_gap.time or first + MINUTE > self.start

    def settle_earlier(self):
        # Leave a possible entry tie for the actual outcome of the order.
        entry = self.clock if self.attempt == self.clock else self.entry
        due, self.settlements = self.settlements, []
        for f in due:
            if entry is None or f.effective_at < entry:
                self.settle(f)
            else:
                self.settlements.append(f)

    def settle(self, f, candidate=None):
        t = f.effective_at
        trade = self.trade_at(t)
        info = dict(source_id=f.source_id, effective_at=t, amount=f.amount)
        if self.cfg.consecutive:
            info["attempt_id"] = trade and trade.attempt_id
        if trade is None:
            return self.log("EXCLUDED", reason="NOT_HELD", exposure="FLAT", **info)
        window = trade.exit_window or self.vetoed_window or candidate
        tie = t == trade.entry or t in trade.reductions
        if trade.exit_window and t >= trade.exit_window[1]:
            self.log("EXCLUDED", reason="AFTER_EXIT", exposure="FLAT", **info)
        elif tie or (window and window[0] <= t < window[1]):
            interval = (t, t + 1) if tie else window
            self.log("EXCLUDED", reason="FILL_TIME", exposure="UNCERTAIN", interval=interval, **info)
            if f.amount:
                self.unresolved("FUNDING", interval, source_id=f.source_id)
                if candidate and trade is self:
                    self.vetoed_window = candidate
                    self.doubt(candidate[0])
        elif trade.possible_exit is not None and t >= trade.possible_exit:
            end = trade.exit_window[0] if trade.exit_window else None
            self.log("EXCLUDED", reason="UNRESOLVED", exposure="UNCERTAIN",
                     interval=(trade.possible_exit, end), **info)
        else:
            event = Funding(self.run_id + ":funding:" + f.source_id, f.amount)
            if self.cfg.pretrade and trade is self:
                self.posted.append((len(self.trace), len(self.funding), f))
                self.funding.append(f)
            self.account.apply(event)
            self.log("FUNDING", event_id=event.event_id, cash=self.account.cash, **info)

    def post_due(self, breach):
        mark_id, uncertain = breach or (None, {})
        # Preserve the trace order for simultaneous fill-time disputes.
        for f in sorted(self.settlements, key=lambda f: f.effective_at != self.entry):
            if f.source_id not in uncertain:
                self.settle(f)
        self.settlements.clear()
        if breach:
            self.unresolved("MARGIN", mark_id=mark_id)
            for f in uncertain.values():
                self.settle(f)

    def release(self, candidate=None):
        # Payments at or beyond a possible close need its actual ledger outcome.
        boundary = candidate[1] if candidate else self.clock
        for f in sorted(self.deferred, key=lambda x: (x.effective_at, x.source_id)):
            if self.possible_exit is None and f.effective_at >= boundary:
                self.settlements.append(f)
            else:
                self.settle(f, candidate)
        self.deferred.clear()
