# Task 1.3 — Offline research replay with candle recovery

Status: implemented, and accepted by the owner on 2026-12-23 for offline research
with one explicit gap and one repair batch. The accepted limitations are listed
under [Limits](#limits). Project-authored specification; all values are synthetic.
This is a new, small path on the accepted ledger (`docs/ledger-a1.md`,
`docs/ledger-a4.md`). It does not use, change or validate the earlier experimental
replay (`btclab/replay/`), which is unpublished and on hold.

## Purpose and scope

Show that a paper account can recover missing one-minute candles, check exits
that were already active, and book the result exactly once, or keep it
unresolved. A simulated fill is always labelled with its evidence.

- Code: `btclab/research/`. Tests: `tests/research/`. Python 3.12 standard
  library only.
- Import only `btclab.ledger` public names plus `btclab.ledger.money` helpers. Task 1.8
  adds `btclab.pretrade` for its optional entry check (`docs/replay-pre-trade-1.8.md`), and
  Task 1.9 adds `btclab.margin` to monitor the position opened with it
  (`docs/open-position-margin-1.9.md`). Without that option the rules below apply unchanged.
  Task 1.12 adds a record with which a strategy requests a market exit
  (`docs/strategy-exits-1.12.md`), Task 1.13 an option for one trade after another
  (`docs/consecutive-trades-1.13.md`), Task 1.14 one for explicit reversals between them
  (`docs/position-reversals-1.14.md`), Task 1.16 one for market exits in several fills
  (`docs/partial-exits-1.16.md`), and Task 1.17 a signal that names its side itself instead of
  leaving it to the candle color (`docs/explicit-direction-1.17.md`).
  Never import `btclab.replay` or `tests.replay`. The `Account` is the only
  place where cash, fees, funding and position change.
- One run = one instrument, one fully collateralized 10,000 USDT account, at
  most one entry attempt, at most one position, at most one gap.
- Exact `Decimal` prices, amounts and quantities (reject `float`, `bool`, NaN,
  infinities). Integer milliseconds (reject `bool`).
- Out of scope: durable recovery of pending orders, live data, gap detection,
  leverage, liquidation, limit or partial fills, trailing levels, several
  positions, strategies, UI.

## Inputs

Frozen records, validated on construction. Every input has a `source_id`; IDs
share one namespace per run.

| Record | Fields and rules |
|---|---|
| `MinuteBar` | contract, basis, `start`, open, high, low, close, optional volume, `final`. `start` is a multiple of 60,000; the bar covers [start, start+60000). Positive prices, low ≤ open, close ≤ high, volume ≥ 0 |
| `Signal` | a `MinuteBar` and `available_at` ≥ bar end when the bar is final |
| `Quote` | contract, side `bid`/`ask`, `event_time` ≤ `available_at`, price and size. Price and size both `None` = withdrawal |
| `Trade` | contract, basis, `event_time` ≤ `available_at`, price |
| `Settlement` | contract, `effective_at` ≤ `available_at`, signed amount |
| `GapStart`, `GapEnd` | contract, `at`. Coverage is missing over [start, end) |
| `Backfill` | contract, `discovered_at`, a sequence of `MinuteBar` (stored as a tuple) |

`Config` has no silent defaults for money: contract, quantity, quantity step,
minimum quantity, tick, taker fee rate and gap allowance (USDT per BTC, zero
only if given explicitly) are required. Fixture defaults: processing 10 ms,
order delay 200 ms, entry lifetime 500 ms, quote age 250 ms, signal deadline
5,000 ms. Separate optional `long` and `short` `Levels(stop, target=None,
target_order="market")`; `entry_order="market"`; `trigger_basis="last"`.

## Stream rules

1. `process(record)` takes one ordered stream. Its time is `available_at`, `at`
   or `discovered_at`. A record earlier than the clock is refused. Position in
   the stream is the order; nothing else is inferred.
2. Work due at time t (order creation, entry attempt, pending exit, the outcome
   of an accepted repair, settlement posting) runs after every record at t, that is, when a later record arrives
   or `advance(t)` is called. Its order is: repair outcome, creation, entry, exit,
   then settlements. Only a settlement effective at the entry millisecond is
   judged before a repair outcome of the same instant. After `advance(t)`, a
   record at ≤ t is refused.
3. Identity is checked first. The same ID with the same content returns
   `"duplicate"` and changes nothing, not even the clock or trace. Receipt time
   is not content. The same ID with other content raises a conflict error. A
   repeat under a new ID (a `GapStart` or `GapEnd` with an already known time, or
   a backfill that is a duplicate under recovery rule 10) also returns
   `"duplicate"` and has no effect except that its ID is reserved: reusing it
   for other content raises a conflict error before any change.
4. Every call is atomic, and a nested call on the same run is refused. After any exception the account, state, clock, known
   IDs and trace are unchanged and a corrected record may be sent.
5. Wrong contract, a trade or bar basis other than `last`, or malformed data
   raises. Only the exact record types are accepted.

## Healthy path

1. **Decision** at `Signal.available_at`: close > open requests a long, close <
   open a short, equal is a recorded no-trade. A bar that is not final never
   decides. A signal received later than bar end + deadline, during a gap or its
   recovery, in an unresolved account, or whose minute overlaps the gap is
   `MISSED`. A decision that requests an order consumes the only attempt; a
   missed signal does not. Later signals are recorded and ignored.
2. **Refusal before exposure**: no levels for that side, an order type other
   than market, a target order other than market, a basis other than last, an
   off-tick or wrong-side level, or an invalid quantity produces a ledger
   `OrderRejection` and no order. A limit is never reinterpreted.
3. **Entry**: create at decision + 10, eligible at create + 200, expires at
   decision + 500. If eligibility is after expiry, expire. Otherwise one attempt
   at eligibility (exactly at expiry is allowed). Buy at the ask, sell at the
   bid. The current quote is the latest in the stream for its side, ignoring one
   with an older event time than the current. It qualifies if not withdrawn, its
   age from event time is 0 to 250 ms inclusive, and its size covers the full
   quantity. Otherwise cancel as `MISSED` with the reason. Also cancel if the
   price is not strictly between the applicable levels, or notional plus entry
   fee exceeds cash.
4. **Protection** is active from the fill. A last trade with event time after
   the fill triggers inclusively: long stop ≤ S, short stop ≥ S, long target ≥
   T, short target ≤ T. A trade older than the fill is ignored. A touching trade
   at exactly the fill's millisecond has unknown order: `UNRESOLVED`.
5. **Exit**: the trigger time is the trade's `available_at`; eligible 200 ms
   later. The first trigger is latched and survives price reversals. From
   eligibility on, fill the whole quantity at the first qualifying quote (sell
   at bid, buy at ask), checked after each instant. No quote: keep pending. A
   qualifying quote with too little size: `UNRESOLVED`, no fill.
6. Quote fills are `QUOTE_BASED`, use the quote price with zero extra impact,
   and are charged the taker fee once by the ledger.

## Funding

Each settlement is judged by the position at its own `effective_at`. Delivery
time, the current account status and a dispute about another time do not matter.
`UNRESOLVED` blocks new risk; it does not decide funding. Credits and debits
follow the same rule.

| Position at `effective_at` | Result |
|---|---|
| Definitely held | posted exactly once, also when the account is now frozen or flat |
| Definitely flat: before entry, after a confirmed exit, or never held | not posted: `NOT_HELD` or `AFTER_EXIT` |
| Uncertain | deferred: not posted, kept in the trace with its reason, interval and amount |

A position is uncertain at a time in two cases only.

1. **At a fill** (`FILL_TIME`): the entry millisecond, the exit millisecond, or
   anywhere in [start, end) of the minute of a reconstructed exit, booked or
   vetoed. A nonzero settlement there makes the account `UNRESOLVED`. It says
   nothing about any other time.
2. **From the first possible exit** (`UNRESOLVED`): from the first time at which
   an exit was possible but is not proven, until a confirmed exit. An open
   position on the ledger does not prove that it was held after that time. The
   first possible exit is:
   - the entry, if a trade touching a level at the entry millisecond is received
     while the position is open. Received after a confirmed exit, it still
     freezes the account but does not affect funding: it could not have caused an
     exit before it was received;
   - with no exit triggered before it, the start of a gap that is not repaired,
     and for good if the run is concluded without a repair or a second gap
     arrives first;
   - after a repair, the first unsupported, partial, ambiguous or crossing minute
     that did not lead to a booked exit, no earlier than the gap start unless the
     minute lies before the gap. A quiet repair leaves no doubt;
   - the minute (the gap start if in the discovery instant) in which a trade
     contradicts the repair, if the position was open in the gap. This also holds
     when the position was closed later, because an exit in that minute was
     possible: settlements not yet posted are uncertain from there up to the
     confirmed close, the close itself is case 1, and later ones are
     `AFTER_EXIT`. Contradicting a gap that was flat freezes the account but does
     not affect funding;
   - in a frozen account with a triggered exit, the first possible fill of that
     exit, as follows.

**A triggered exit in a frozen account.** A trigger is an order, not a fill, and
its eligibility alone is not a chance to fill. The order is latched for the whole
position, so from its receipt on no other touch can close the position. An
unrepaired gap or a partial, ambiguous, crossing or contradicted minute whose
uncertain time starts at or after that receipt is still recorded with its reason,
but it is not a second possible exit. Doubt from an earlier time stays. This
includes an `OVERLAP` minute that starts before that receipt: in a contradicted
repair it counts from the gap start, as it does without a triggered exit. Only a
quote on the exit side can fill the order. Its first possible fill is the first
instant at or after its eligibility, judged when that instant closes, at which
one of these holds:

- **Missing coverage.** The gap has started and not ended, or a second gap has
  started. An exit already eligible when a gap starts is in doubt from that start.
- **A quote lost in the gap.** Only at the eligibility, only for an exit
  triggered before the gap, and only if the gap ended by then: no quote for the
  exit side with an event time at or after the gap end has been received, and a
  quote from the last missing millisecond would still be fresh, that is,
  eligibility − (gap end − 1) ≤ quote age. This only bounds the uncertainty. No
  quote or fill is ever made up. "Triggered before the gap" follows the stream
  order: the exit was already pending when `GapStart` was processed, also when
  both have the same millisecond. A trade received after `GapStart` is a kept
  trade, whatever its time.
- **A received quote.** The current quote for the exit side is one that a healthy
  account would have used, whatever its size (`EXIT_BLOCKED`).

A quote for the exit side with an event time at or after the gap end, received by
the eligibility, replaces every quote lost in the gap. If it is a withdrawal or
is stale at the eligibility, no lost quote could have filled the exit. A quote
for the other side, or one received after the eligibility, proves nothing about
the eligibility. Until the first possible fill the position is definitely held
and its settlements post, although the account stays `UNRESOLVED`.

**During a repair.** A settlement effective before the gap start, including one at
the entry millisecond, is judged when the instant of its receipt closes. It does
not wait for the repair, and the repair stays pending. While the position is open,
one effective at or after the gap start waits (`DEFERRED`) for the repair or for
`conclude`, also in an account already frozen for another reason. It is then
judged by its effective time like any other. Waiting is never a reason not to
post. The repair does not unfreeze the account, existing postings are never
reversed, and booking a payment never resumes trading.

A second gap does not end this wait, also for settlements received after it,
because the first repair can still show an earlier possible exit. A refused batch
does not end it either. The one exception is an exit triggered before the gap when
no supplied minute could show such an exit: no whole minute starts at or after
the entry and before the trigger's receipt and ends by the gap start. The repair
then cannot change the result, and the second gap releases the waiting
settlements.

## Gap and recovery

1. `GapStart` clears the quotes and starts `RECOVERING`. Work due at the gap's
   start or later is not executed. An entry not yet filled is cancelled as
   `MISSED`. An exit already triggered makes the account `UNRESOLVED`
   (`PENDING_EXIT`): the candle model covers only standing levels. This blocks
   fills and new risk; funding follows the rules for a triggered exit.
2. The gap is [start, end). During the gap, quotes are ignored. After `GapEnd`,
   quotes with an event time at or after the gap end update the current quote, but
   nothing executes before repair. The end millisecond itself is covered, so a
   quote or withdrawal for either side with both event time and receipt at the gap
   end counts wherever `GapEnd` stands among the records of that millisecond. One
   received before `GapEnd` is held for that instant only and takes effect with
   `GapEnd`, in stream order with the other quotes. Without a `GapEnd` in that
   instant it is dropped. Last trades received before the repair is complete are kept for
   validation and step 6, also in an `UNRESOLVED` account. One that touches a
   level at exactly the entry millisecond makes the account `UNRESOLVED` at once,
   whether or not a repair follows.
3. `Backfill` is accepted only after `GapEnd`. Validate everything before any
   change: contract, `last` basis, final bars, each bar ended by
   `discovered_at`, every minute overlapping the gap present, supplied minutes
   contiguous, no competing values for a minute in the batch or against any
   known bar (including signal bars), and kept trades inside the range of their
   minute's bar. Exact duplicates collapse. Input order is irrelevant. A refused
   batch leaves the account in recovery. A bar that is not final is never a known
   bar, so it cannot conflict with the later final bar of its minute.
   A valid batch is accepted at once, but its outcome is decided when the
   instant `discovered_at` closes, so every trade and settlement received in that
   millisecond counts regardless of position. Until then the account is still
   recovering and signals are `MISSED`. A trade received after the batch in that
   instant and outside its minute's bar makes the account `UNRESOLVED`. Such a
   batch proves nothing: no exit is booked and the whole gap stays uncertain, as
   if the batch had been refused. Its other problems are still recorded.
   Another valid batch received before the instant closes adds its minutes to the
   same repair, so batch order cannot matter.
4. If flat, record the repair and resume; never enter retroactively.
5. If exposed, examine the minutes overlapping the gap from the earliest.
   - A bar is fully eligible if it lies inside the gap and the position was open
     from its start.
   - No level touched: continue.
   - A touch in a bar that is not fully eligible: `UNRESOLVED`. The uncertain
     time starts no earlier than the gap, so earlier funding still posts.
   - One level touched: that exit.
   - Both touched: if the open already reaches one level, that exit. Otherwise
     `UNRESOLVED`.
   - A supplied overlap minute outside the gap, wholly within the open
     position, that touches a level no received trade touched in that minute is
     contradictory evidence: `UNRESOLVED`, unless a supported exit came earlier.
     Any last trade received so far counts. Minutes that start at or after the
     receipt of an exit trigger do not matter: the exit is already latched, so a
     later touch cannot replace it, and a candle never supplies the exit quote it
     still needs. No reason is recorded for them and funding is unaffected. A
     minute that starts before that receipt is examined as usual.
   - After a problem, continue with the later minutes and record every further
     reason until a minute that by itself supports an exit. That exit is not
     booked.
   - If an exit was triggered before the gap, that first supporting minute is
     recorded once at discovery as `CROSSING_OBSERVED`. This is information only:
     no trigger, no `EXIT_BLOCKED`, no doubt, no fill, no fee and no effect on
     funding. A contradicted repair proves no crossing and records none.
6. Kept trades: a touch dated before the gap, together with a hit inside it, is
   `UNRESOLVED`. With no hit inside the gap, the first touching kept trade
   triggers a normal exit at `discovered_at` (eligible 200 ms later on a live
   quote). It is never filled in the past.
7. Post deferred eligible settlements before the exit, by effective time then
   ID. If a nonzero settlement is unknown relative to the exit minute, do not
   post the exit: `UNRESOLVED`. Settlements clearly before the uncertain minute
   still post.
8. **Estimate** (`RECONSTRUCTED_ESTIMATE`), reference price: long stop
   min(S, open); short stop max(S, open); target T with no improvement. Subtract
   the allowance for a sale and add it for a purchase, once; round a sale down
   and a purchase up to the tick. A nonpositive price is `UNRESOLVED` (`PRICE`):
   the exit is vetoed, and its minute stays the minute of a vetoed exit for every
   settlement, whether received by then or later. The fee
   is charged on the modelled notional by the ledger. The extreme of a bar is
   never a price.
9. No hit: `NO_HIT`, position and protection continue.
10. A repeated or overlapping compatible backfill after a completed repair
    returns `"duplicate"` with no effect; a conflicting one raises. Extra minutes
    first supplied after completion are not examined.
11. A last trade received after a repair, dated inside the repaired gap and
    outside the range of its minute's bar, contradicts the repair: `UNRESOLVED`,
    with existing postings kept, also when flat. One inside that range is consistent and has no
    effect.
12. A second gap is unsupported. It is a `GapStart` with a new ID and a new time.
    If flat, entries stay blocked. If exposed: `UNRESOLVED`. When the first repair
    is not complete, the second gap is decided as its instant closes, after a
    repair in that instant: a quiet repair keeps the first gap proven and doubt
    starts at the second gap; a crossing is not booked and doubt starts at its
    minute; without a repair doubt starts at the first gap, and a later batch
    does not remove it. For an exit triggered before the gap, the rules for a
    triggered exit decide instead. A first repair received after the second gap
    can add earlier doubt, but never lifts what the second gap has caused.
    Waiting settlements follow "During a repair".
13. `conclude(at)` advances the clock; a gap still unrepaired while exposed
    becomes `UNRESOLVED` with its interval. Every waiting settlement is then
    judged, including one effective at `at`.

`UNRESOLVED` is terminal for the run: confirmed cash, quantity, levels and any
pending exit are kept and shown, nothing further fills, and new risk is blocked.
Funding continues under the rules above. While a frozen position is still
certain, the first touching trade is recorded as a `TRIGGER`, but never filled.
When a frozen account could first have exited (a usable quote for a triggered
exit, or a supported crossing in the repair) that is recorded once as
`EXIT_BLOCKED`. For a quote that is too small, this record is enough: no `SIZE`
reason is added and no partial fill is modelled. Every further reason for
uncertainty is recorded, including an unrepaired gap or a second gap while an exit
is pending.

## Trace

`trace` is an append-only tuple of immutable records in processing order, equal
for equal inputs. It links signal, decision, order, trigger, quote or bar IDs
and ledger event IDs. A decision records the levels. A fill records evidence label, side, quantity,
price basis (`bid` or `ask` for a quote, `last` for an estimate), reference, adjustment, rounding, price, model, fee rate, fee and resulting cash.
A reconstructed fill also records its minute, discovery time and posting time
separately. `CROSSING_OBSERVED` records the bar and its interval, the crossed
level (`STOP` or `TARGET`, and its price) and the trade and order of the original
trigger. Missed, cancelled, rejected, deferred, excluded and unresolved
outcomes record a reason and interval where applicable. A settlement that is not
posted is an `EXCLUDED` record; its `exposure` is `FLAT` when it does not apply
and `UNCERTAIN` when it is deferred for the rest of the run. The `uncertain_from`
of an `UNRESOLVED` record is the earliest disputed time so far; it does not decide
funding. Event IDs derive from
the run ID and the role (`entry`, `exit`, `funding` + source ID). Earlier
records never change, whatever a caller does with a returned record, and no
trading decision reads the trace.

## Acceptance

R1, fee rate 0.0005, 0.01 BTC. Decision 10, create 20, entry 220, funding 230,
trigger 300, exit 500 ms:

| Side | Entry | Funding | Stop trade | Exit quote | Final cash |
|---|---|---|---|---|---|
| Long | 60,000 | −0.06 | 59,500 | 59,450 | 9,993.84275 |
| Short | 60,000 | +0.06 | 60,500 | 60,550 | 9,993.95725 |

R2, each from its own quoted entry of 0.10 BTC at 100, fee 0.0005, tick 0.01,
allowance 0.10. Long levels 98/104, short levels 102/96:

| Case | O / H / L / C | Exit | Total fees | Final cash |
|---|---|---|---|---|
| Long stop | 100/101/98/99 | 97.90 | 0.009895 | 9,999.780105 |
| Long opens through stop | 97/99/96/98 | 96.90 | 0.009845 | 9,999.680155 |
| Long target | 100/104/99/103 | 103.90 | 0.010195 | 10,000.379805 |
| Short stop | 100/102/99/101 | 102.10 | 0.010105 | 9,999.779895 |
| Short opens through stop | 103/104/101/102 | 103.10 | 0.010155 | 9,999.679845 |
| Short target | 100/101/96/97 | 96.10 | 0.009805 | 10,000.380195 |
| Long, no hit | 100/103/99/101 | none | 0.005 | 9,999.995, 0.10 open |
| Long, both levels | 100/105/97/101 | none | 0.005 | 9,999.995, 0.10 open, unresolved |

R3: two levels in different minutes; ambiguous minute; decisive opening gap for
stop and target, long and short; exact touches; no target when absent.
R4: missing, conflicting, forming, wrong-basis, wrong-contract and invalid bars;
partial edges with and without a possible touch; stale, superseded and
withdrawn quotes; unsupported orders; an exit already pending; a signal missed
while flat.
R5: identical retry, overlap, repeated recovery, duplicate funding, conflict
without mutation, reserved IDs of repeated reports, funding before, inside and
after the exit minute and while the account is unresolved, equal traces, and emitted events replayed through a temporary `Journal` that is
reopened and compared.
R6: the 76 ledger tests pass; earlier experimental failures stay visible and
unchanged.
R7, frozen accounts, long and short, credits and debits. Entry of 0.10 BTC at 220,
cash 9,999.995, defaults as above, the account stays `UNRESOLVED` with one fill:

| Case | Result |
|---|---|
| Stop trade of 59,999 received at 119,980, eligible 120,180. Gap [119,990, 120,000), exit side withdrawn at 120,001, quiet repair at 120,002, first exit quote at 120,300 | `EXIT_BLOCKED` at 120,300 with that quote. A payment effective 120,180 and received at 120,301 posts once: 10,000.995 for +1, 9,999.975 for −0.02. Effective 120,299 posts, 120,300 is uncertain |
| The same without the withdrawal, or with it received at 120,181 or for the other side | uncertain from 120,180 (181 ms ≤ 250 ms). With a quote age of 180 ms every lost quote is stale and the first case applies |
| Payment at the entry freezes the account. Stop received at 300. Gap [120,000, 180,000), repair with a target touch in the minute from 60,000 | no `OVERLAP`. +1 effective 90,000 posts, unless a first exit quote came at or before 90,000 |
| Payment at the entry received at 60,001 during a gap from 60,000 | `FILL_TIME` [220, 221) and `FUNDING` when 60,001 closes. A stop in the repair is then not booked, also when payment and repair arrive in one instant in either order |
| Estimate refused for its price in minute [60,000, 120,000) | a payment effective 60,000 is `FILL_TIME` with that minute and adds `FUNDING`, received at the discovery or later |

R8, gap boundaries, long and short, credits and debits, same entry and defaults:

| Case | Result |
|---|---|
| Stop trade of 59,999 received at 119,990 just before `GapStart` 119,990, eligible 120,190. Gap [119,990, 120,000), quiet repair, no newer exit quote | effective 120,190 is uncertain with a quote age limit of 250 or 191 ms (9,999.995) and posts with 190 ms (10,000.995 for +1). Effective 120,189 posts |
| Exit-side withdrawal at 120,000, just before or just after `GapEnd` 120,000 | same result: no lost quote counts, and the payment at the eligibility posts |
| Usable exit quote at 120,000, just before or just after `GapEnd`, still fresh at the eligibility | same result: `EXIT_BLOCKED` at the eligibility with that quote, and the payment there is uncertain |
| Eligibility 119,999, inside the gap | uncertain from 119,999, also with a withdrawal at 120,000 |
| Stop received at 179,900, eligible 180,100. Gap [180,000, 240,000), second gap 240,002, first repair 300,000. +1 effective 180,050 and −0.02 effective 180,051 | both wait. An unsupported touch in the minute from 60,000 leaves both uncertain (9,999.995). A quiet repair or `conclude` posts both once (10,000.975). Effective 180,100 is uncertain |
| Stop received at 59,999, gap [60,000, 120,000), repair with a full stop crossing | one `CROSSING_OBSERVED` for that bar at 120,000. The pending exit is unchanged. Effective 60,001 posts, 60,199 is uncertain |

Varying scale, quantity, allowance, fee and side must change results by these
rules.

## Limits

The opening balance is an explicit positive input; 10,000 USDT is the value for
these fixtures.

The estimate assumes the whole small position could execute in the crossing
minute at the stated allowance. It is not evidence of depth, time or a real
fill. The journal check proves ledger integration only: pending orders, levels
and the gap are not durable. The run cannot detect a settlement or gap it was
not given. This task does not complete milestone 1 and is not production ready.
Only the ledger part of A4 is complete. End-to-end restart recovery, milestone 1,
production use and live trading remain open.

### Accepted trace limitations

The requirements above remain the intended behaviour. The current code falls short
of them in three cases that affect only the trace. Cash, position, the pending exit,
the account status and the ability to trade are not affected.

1. **Quiet repair after a triggered exit.** If an exit was triggered before the
   gap, a quiet repair can omit `REPAIRED` and `NO_HIT`. This must be fixed before
   any report or recovery workflow relies on these records. A future `NO_HIT`
   applies only to that candle interval: the pending exit and `UNRESOLVED` must
   stay intact.
2. **Flat repair together with a second gap.** A repair of a flat account in the
   same instant as a second gap can lack its repair record. Entries stay blocked.
   To be handled with support for several gaps.
3. **Equivalent minutes under different IDs.** If batches in one instant supply the
   same minute under different bar IDs, the ID recorded as evidence can depend on
   the batch order. Identical ordered inputs must still give identical traces. To
   be handled with support for several batches.

### Accepted early release after a second gap

A second gap may release waiting payments before the first repair only when no
repair that could still be accepted can change their eligibility. This is the
exception under "During a repair": an exit was triggered before the gap, and no whole
minute starts at or after the entry and before the trigger's receipt and ends by
the gap start.

The minute that contains the trigger counts as such a minute if it was held in full
and ends by the gap start. A touch of the opposite level in it can be unexplained
even though the stop trade was recorded, so the payments then wait.
`test_second_gap_before_and_after_eligibility` requires the early release and
`test_whole_minute_exception_boundaries` fixes its limits.

The policy for a contradicted repair is unchanged. It proves nothing, books no exit
and records no crossing. An unsupported touch before the trigger in such a repair
still withholds payments from the gap start.
