"""Validate a complete repair before interpreting any crossing minute."""

from btclab.ledger.money import number

from .records import MINUTE, Trade, require


def check_range(s, trade, *, validating=False):
    b = s.bars.get(trade.event_time - trade.event_time % MINUTE)
    if b is None or b.low <= trade.price <= b.high:
        return False
    require(not validating, "trade outside bar")
    cutoff = s.start if s.pending_repair else max(b.start, s.start)
    s.unresolved("TRADE_OUTSIDE_BAR", (b.start, b.end), cutoff=cutoff,
                 bar_id=b.source_id, trade_id=trade.source_id)
    return True


def validate(s, batch):
    require(s.end is not None and batch.bars, "expected bars after gap end")
    minutes = {}
    for b in sorted(batch.bars, key=lambda b: (b.start, b.source_id)):
        s.remember_bar(b)
        require(b.final and b.end <= batch.discovered_at, "unfinished bar")
        minutes.setdefault(b.start, b)
    bars = tuple(minutes.values())
    require(bars[-1].end - bars[0].start == len(bars) * MINUTE, "noncontiguous bars")
    start, end = s.coverage or (s.start, s.end)
    if s.coverage:
        require(bars[0].start < end and bars[-1].end > start, "no overlap")
    else:
        require(bars[0].start <= start and bars[-1].end >= end, "incomplete gap")
    for t in s.kept:
        if not s.coverage or not start <= t.event_time < end:
            check_range(s, t, validating=True)
    if s.coverage:
        # Only an extension of the still-open discovery instant can add evidence.
        if not s.pending_repair or batch.discovered_at != s.clock:
            return ()
        if start <= bars[0].start and bars[-1].end <= end:
            return ()
        require(bars[0].start <= s.start and bars[-1].end >= s.end, "incomplete gap")
        # The validated ranges are contiguous and overlap, so their union has no hole.
        for b in s.pending_repair[1]:
            minutes.setdefault(b.start, b)
        bars = tuple(minutes[t] for t in sorted(minutes))
    return bars


def recover(s, batch, bars):
    """Resolve the first gap and return any crossing cutoff for a simultaneous second gap."""
    # A contradicted batch proves neither a quiet gap nor an earlier crossing.
    contradicted = False
    for t in s.kept:
        if check_range(s, t):
            contradicted = True
    touches = [t for t in s.kept if s.account.position and t.event_time > s.entry and s.touch(t.price)]
    hit = first_hit(s, bars, touches, contradicted) if s.account.position else None
    if s.pending_at_gap:
        if hit and not contradicted:
            bar, reason = hit
            level = s.levels.stop if reason == "STOP" else s.levels.target
            s.log("CROSSING_OBSERVED", reason=reason, level=level, bar_id=bar.source_id,
                  interval=(bar.start, bar.end), trade_id=s.pending_at_gap.trade_id,
                  order_id=s.pending_at_gap.order_id)
        return
    if contradicted or (s.second_start is not None and not s.account.position):
        return
    if s.possible_exit is not None and not (s.breached and hit and hit[0].start < s.possible_exit):
        return
    if hit and s.status == "UNRESOLVED":
        bar, reason = hit
        s.blocked_exit((bar.start, bar.end), reason=reason, bar_id=bar.source_id, minute=bar.start)
        return bar.start
    if s.pending_gap and hit:
        return hit[0].start
    s.log("REPAIRED", source_id=batch.source_id, interval=(s.start, s.end),
          bar_ids=tuple(b.source_id for b in bars))
    if not s.pending_gap and s.status != "UNRESOLVED":
        s.status = "HEALTHY"
    if not s.account.position:
        return

    if hit:
        estimate(s, *hit)
    else:
        s.log("NO_HIT", interval=(s.start, s.end))
        if touches:
            s.latch(touches[0], s.touch(touches[0].price))


def first_hit(s, bars, touches, contradicted):
    # A later record may already have reserved its ID while closing this instant.
    received = {(t.event_time // MINUTE, s.touch(t.price)) for t in s.seen.values()
                if type(t) is Trade and t.available_at <= s.clock}
    earlier = any(t.event_time < s.start for t in touches)
    for b in bars:
        hits = {s.touch(b.low), s.touch(b.high)} - {None}
        if not hits:
            continue
        interval = (b.start, b.end)
        if b.end <= s.start or b.start >= s.end:
            if b.start >= s.entry and (not s.pending or b.start < s.pending.time):
                if any((b.start // MINUTE, level) not in received for level in hits):
                    s.unresolved("OVERLAP", interval, cutoff=s.start if contradicted else None,
                                 bar_id=b.source_id)
            continue
        evidence = dict(interval=interval, cutoff=max(s.start, b.start), bar_id=b.source_id)
        partial = b.start < s.start or b.end > s.end or b.start < s.entry
        if partial:
            s.unresolved("PARTIAL", **evidence)
        if earlier:
            s.unresolved("EARLIER_TRADE", **evidence)
            earlier = False
        reason = hits.pop() if len(hits) == 1 else s.touch(b.open)
        if reason is None:
            s.unresolved("BOTH", **evidence)
        elif not partial:
            return b, reason


def estimate(s, bar, reason):
    interval = (bar.start, bar.end)
    s.log("TRIGGER", reason=reason, interval=interval, bar_id=bar.source_id,
          order_id=s.run_id + ":exit")
    reference = s.levels.target
    if reason == "STOP":
        reference = (min if s.long else max)(s.levels.stop, bar.open)
    adjustment = -s.cfg.gap_allowance if s.long else s.cfg.gap_allowance
    raw, tick = reference + adjustment, s.cfg.tick
    # Decimal remainder is exact, including for ticks such as 0.25.
    price = raw - raw % tick
    if not s.long and price != raw:
        price += tick
    try:
        require(number(price) > 0, "nonpositive price")
    except ValueError:
        s.vetoed_window = interval
        s.unresolved("PRICE", interval, bar_id=bar.source_id)
    s.release(interval)
    if s.status == "HEALTHY":
        s.fill(False, price, reference, adjustment, basis="last", bar_id=bar.source_id, reason=reason,
               minute=bar.start, discovered_at=s.clock, interval=interval)
