# Task 1.8 — Pre-trade validation in the offline research replay

Status: accepted by the owner on 2026-12-24 within the offline, fully collateralized 1× scope,
including all documented limitations. Published on `main` as `bdad340`. The first two independent
reviews ended with FAIL. Their findings were corrected or documented, and the final review of
`bdad340` ended with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

One optional path of `ResearchRun` in which the only entry must pass the pre-trade validation of
Task 1.7 (`docs/pre-trade-validation-1.7.md`) twice: when it is decided, and again at the price at
which it would fill. It reuses `validate_entry` and adds no sizing or margin formula.

- The replay rules (`docs/research-replay-1.3.md`, the "1.3 rules") and the recovery rules
  (`docs/run-recovery-1.4.md`) stay in force. Without the option a run behaves as before: same
  results, refusals and trace.
- Leverage is always 1×, for Day and for Swing. There is no setting for it.
- Still one entry attempt, one position and one gap per run.
- An approval is a synthetic calculation, not an order and not a permission to trade.

Out of scope: leveraged execution, partial fills, margin or liquidation of the open position, data
feeds, migrations, the experimental replay.

## Interface

`btclab.research` also exports `PreTrade` and `Mark`.

`Config` gets one more optional field at the end, `pretrade=None`. A `PreTrade` turns the path on.
It has no defaults:

| `PreTrade` | Meaning |
|---|---|
| `preset` | `"day"` or `"swing"` |
| `risk_percent` | percent of equity, above 0 and at most 100 |
| `maintenance_rate` | synthetic maintenance rate, from 0 to below 1 |

`Mark` is a new input record: contract, `event_time` ≤ `available_at`, positive price. Like every
input it has a `source_id`, and its receipt time is not content.

With `PreTrade`:
- `Config.quantity` is the requested quantity. Sizing may reduce it.
- The stop of a `Levels` may be `None`: it is then derived. `None` must be given explicitly.
  Without levels for a side, that side is still refused (`NO_LEVELS`).

Without `PreTrade`:
- Every `Mark` is refused.
- A `Config` with a missing stop is refused with the same message as before (`invalid stop`), also if
  its other values are invalid.
- One difference remains: a `Levels` without a stop can now be built on its own. If a `Levels` also
  has another invalid value, the message names that value instead of the missing stop.

## Marks

1. A mark follows the rules of a quote. The current mark is the latest in the stream, ignoring one
   with an older event time than the current. A gap clears it, and only a mark with an event time at
   or after the gap end counts again.
2. A check needs a current mark whose age from its event time is 0 to `quote_age_ms`, inclusive. One
   mark may serve both checks if it is still fresh. Since Task 1.33A (`docs/mark-freshness-1.33a.md`) the limit is `mark_age_ms`
   if that is set.
3. No mark, or one that is too old, blocks the entry. A candle, trade or quote never replaces it.

## Values of both checks

| Argument of `validate_entry` | At the decision | At eligibility |
|---|---|---|
| `side` | direction of the candle | the same |
| `entry` | close of the finalized candle | ask for a long, bid for a short |
| `quantity` | requested | approved |
| `stop` | the configured one, or `None` | the frozen one |
| `equity`, `available` | current cash of the flat account | the same, read again |
| `mark` | current mark | current mark |
| `leverage` | 1 | 1 |
| `entry_fee_rate`, `exit_fee_rate` | `taker_fee_rate`, as charged by the ledger | the same |
| `slippage` | the cost of the allowance, see below | the same |
| `preset`, `risk_percent`, `maintenance_rate` | from `PreTrade` | the same |
| `tick`, `quantity_step`, `minimum_quantity` | from `Config` | the same |

**Cost of the allowance.** After a gap, a stop exit is estimated at the stop, moved against the
position by `gap_allowance` and rounded the same way to a tick. The ledger charges the exit fee at
that price, while `validate_entry` counts it at the stop. Let `a` be `gap_allowance` rounded up to a
whole tick and `f` the fee rate. Then:

    slippage = a × (1 − f) for a long, a × (1 + f) for a short

The loss counted at eligibility is therefore exactly the loss that the ledger books if a repair closes
the position at its stop and the candle does not open beyond it, apart from the rounding of ledger
postings to 8 places. The decision counts the same costs from the candle close. A fee rate of 1 or
more, or a `slippage` outside the number range of the ledger (34 digits, exponent -18 to 18), is
refused (`SIZING`, `invalid_input`).

The checks have no other cost assumptions. `minimum_notional`, `allocation` and `funding` keep the
defaults of `validate_entry`: 0, all available funds and 0.

## Decision

1. The 1.3 rules decide whether the signal requests an order. The existing refusals `NO_LEVELS`,
   `UNSUPPORTED`, `TICK` and `LEVELS` come first, unchanged. `TICK` and `LEVELS` judge only the levels
   that are given. `QUANTITY` does not apply; sizing decides about the quantity.
2. Then the mark, then `validate_entry`. The decision is made when the signal is processed, so its
   mark must stand earlier in the stream, also within one millisecond.
3. A refusal is an `OrderRejection` in the ledger and uses up the only attempt, like the existing ones.
4. An approval is frozen: quantity, risk budget, stop price and source, target and the 1.3 times of
   the order. A missing stop is derived here, once. A missing target stays missing.

## Eligibility

1. Expiry, quote rules, the single attempt and the order of work within a millisecond stay as in 1.3.
   All records of that millisecond count, marks included.
2. In this order: a usable quote; its size covers the approved quantity; its price lies strictly
   between the levels; the mark; `validate_entry`; the existing `CASH` check, which also covers the
   rounding of the posted fee.
3. The recheck passes only if `validate_entry` approves and returns exactly the approved quantity and
   the frozen stop, with a loss after costs within the frozen risk budget. An approval for a smaller
   size fails.
4. After a failure the entry is `MISSED`, without a ledger event. Nothing is resized, no stop is
   moved and no later quote is tried.
5. After a success the ledger books one fill of the approved quantity. The frozen stop and target
   protect it from the fill, as in 1.3.

The filled quantity is then used everywhere: for the exit, the size that an exit quote must cover, and
the estimate after a gap. Fees and funding are posted only by the ledger; the allowances never are.

An error raised by `validate_entry` is raised unchanged. As with every failed call, nothing changes.

## Trace

Each check adds one `PRETRADE` record as soon as it looks at the mark, before the record of its
consequence (`REJECTED`, `CREATED`, `MISSED` or `FILL`). If an earlier rule already refused the entry,
the check is not reached and only that refusal is recorded, as in 1.3.

| Field | Meaning |
|---|---|
| `check` | `DECISION` or `ELIGIBILITY` |
| `result` | `APPROVED`, `NO_MARK`, `STALE_MARK`, `SIZING`, `SCREENING` or `CHANGED` |
| `signal_id`, `order_id`, `side` | as in the other records |
| `price`, `basis`, `price_id` | the entry price; `close`, `ask` or `bid`; ID of the bar or quote |
| `mark`, `mark_id`, `mark_time` | price, ID and event time of the current mark, also of a stale one; `None` without a mark |
| `funds` | the USDT passed as `equity` and `available` |
| `requested`, `quantity` | passed and returned; `quantity` is `None` without a sizing result |
| `stop`, `stop_source`, `target` | returned stop and its source; without a sizing result the passed stop and `None`; at eligibility always the frozen stop and its original source |
| `risk_budget`, `loss`, `adjustments` | from the sizing result, `None` and `()` without one; at eligibility always the frozen budget |
| `stage`, `reasons`, `message` | from `EntryDecision`, unchanged; `None`, `()` and `None` if it was not called |

`SIZING` and `SCREENING` are the failed stage. `CHANGED` is an approval that does not match the
frozen one: `quantity`, `loss` and `adjustments` then show what `validate_entry` offered instead and
which limit reduced the size. A result other than `APPROVED` is also the `reason` of the `REJECTED` or
`MISSED` record and of the `OrderRejection`.

## Journal

- `Mark` and `PreTrade` are stored like the other inputs. The approval is not stored as an input or
  a column: a reopened run rebuilds it by replaying the calls, and the digest covers it.
- The engine fingerprint also covers `btclab/pretrade.py`, `btclab/sizing.py` and
  `btclab/margin.py`. A file still opens only with exactly the same engine.
- The file format is unchanged. There is no migration, so run files written before this task cannot be
  opened any more.

## Acceptance

Unless stated: 10,000 USDT, Day, 2.5% risk, maintenance 0.5%, tick 0.01, step and minimum 0.0001 BTC,
zero fee and allowance, request 0.10 BTC, long stop 96,000, short stop 104,000, no target. Mark
100,000 at 5, signal with close 100,000 at 10, quote at 215, eligible at 220. Swing gives the same
results. Values in parentheses are for the short.

| Case | Expected |
|---|---|
| Decision | approved: 0.0625 BTC, risk budget 250 |
| Ask (bid) 100,000 | one fill of 0.0625 BTC. A trade at the stop at 300 triggers; the exit quote at the stop at 500 closes it. Flat at 9,750 |
| Ask 100,500 (bid 99,500) | `CHANGED`: the original size would risk 281.25 against 250; `validate_entry` offers 0.0555. No fill, no ledger event, cash 10,000 |
| Ask 99,500 (bid 100,500) | 0.0625 BTC filled, stop still 96,000 (104,000) |
| No stop, request 0.05, ask 99,500 (bid 100,500) | the decision derives 95,000 (105,000); filled with exactly that stop and without a target |
| Same, ask 100,000.01 (bid 99,999.99) | `CHANGED`: a derived stop uses the whole budget |
| No stop, request 0.20 | approved 0.1000 (`leverage`, `funds`), stop 97,500 (102,500). At 99,500 the long is filled with exactly that. At 100,500 the short is worth 10,050, more than the funds: `CHANGED`, 0.0995 offered |
| No stop, request 0.002 | refused at the decision: `SIZING` `no_valid_stop` (`SCREENING` `liquidation_at_stop`) |
| Same, short, mark 200,000 | `SCREENING` with both reasons in their order: `liquidation_at_mark`, `liquidation_at_stop` |
| Fee 0.0005, exit at the stop | 0.0610 (0.0609) BTC, final cash 9,750.022 (9,750.1882) |
| Fee 0.0005, ask 99,500 (bid 100,500) | booked at that price, fee 3.03475 (3.060225) |
| Fee 0.0005, stop 99,000 (101,000), ask (bid) 100,100 | approved 0.0999 (`funds`); then `CHANGED`, 0.0998 offered (`funds`) |
| Allowance 10, gap, repair touches the stop | 0.0623 BTC, estimate at 95,990 (104,010), final cash 9,750.177 |
| Same with allowance 1 and tick 10 | the same: the estimate moves by a whole tick, so 10 is counted |
| Allowance 10 and fee 0.0005, same repair | 0.0608 (0.0607) BTC; counted and booked loss 249.766096 (249.5987035); final cash 9,750.233904 (9,750.4012965) |
| Same fee and allowance, no stop, request 0.04 | derived stop 93,856.93 (106,136.92); final cash 9,750.0002614 (9,750.0002616) |
| No stop, request 0.05, target 106,000 (94,000), repair reaches the target | closed there, final cash 10,300 |
| Long, no stop, request 0.0025, allowance 1, repair touches the stop | derived stop 1, so the estimate would be 0: `UNRESOLVED` (`PRICE`) with the position kept, as in 1.3 |
| No mark, or age 251 ms, at the decision | `NO_MARK`, `STALE_MARK`: `OrderRejection`, no order |
| Mark age 250 ms at either check | accepted |
| Mark age 251 ms at eligibility | `STALE_MARK`: `MISSED`, no ledger event |
| The same with a quote age limit of 100 ms | 100 accepted, 101 `STALE_MARK` |
| Another signal and a usable quote after a failed recheck | `IGNORED` (`ATTEMPTED`), no second check, no fill |
| Mark at the stop at eligibility | `SCREENING` `invalid_stop` |
| Both delays 0, quote at 9 | both checks at 10: ask 100,500 (bid 99,500) `CHANGED`, ask 99,500 (bid 100,500) filled |
| Usable quote at 215, withdrawn at 220 | `MISSED` `WITHDRAWN`, no second check |
| Entry and exit quotes of size 0.0625 | enough for both fills. 0.0624 gives `MISSED` `SIZE` at the entry and `UNRESOLVED` `SIZE` at the exit, as in 1.3 |
| Restart between approval and fill | same state, one fill, same result as without a restart |

Also required:
- an abrupt process exit at every storage boundary between approval and fill, and reopening and
  redelivery after every call, give the uninterrupted result;
- `validate_entry` runs once per check with exactly the values above, for Day and Swing, and never
  without `PreTrade`. A refused call publishes nothing, so its check runs again when it is corrected;
- a smaller or larger quantity, a nearer or farther stop, or a loss above the frozen budget in the
  second result prevents the fill;
- the counted loss equals the booked one after a repair at the stop, over many varied inputs;
- the 1.3 rules also hold with the option on: the newest event time counts for marks, also before the
  decision; of two quotes or marks with the same event time the later in the stream counts; an order
  that becomes eligible exactly at its expiry still executes; a trade at a level in the millisecond
  of the fill gives `UNRESOLVED` (`ENTRY_TIE`);
- each of the three newly covered files changes the engine version;
- all 308 existing tests pass unchanged.

## Results

Python 3.12.10.

- **Tests**: 49 new tests pass. The 308 earlier tests pass unchanged, and full discovery keeps the
  same 602 failure entries of the experimental replay.
- **Separate checks, not part of the repository**:
  - without the option, 3,000 random streams gave the same results, errors and state as the engine
    of `b230e3a` after every call;
  - with the option, 10,200 random streams matched a reference: exact fractions for both checks,
    and the engine of `b230e3a` with the approved size and stop for everything else;
  - in 11,926 random repairs at the stop, the booked loss equalled the counted one within the
    rounding of three postings;
  - 3,844 reopenings with redelivery and 372 abrupt process exits led to the uninterrupted result.
    A run file of the previous engine was refused and stayed unchanged;
  - 60,000 random `Config` values without the option were accepted or refused as in `b230e3a`, with
    the same message except for the difference named under Interface;
  - the tests noticed 120 of 121 deliberately wrong variants. In the missed one, a mark at a level of
    an open position acts like a trade. The engine ignores such a mark, and the random streams
    confirm it, but no test of this task covers it. Task 1.9 added that test
    (`tests/research/test_open_margin.py`).
- **Independent reviews before acceptance** (fresh sessions, read-only). Both verdicts were FAIL and
  stay as recorded:
  - The first found that both checks counted the allowance as given, so an exit estimated at the stop
    could book more than the approved budget (250.224 against 250 with allowance 1 and tick 10). The
    tests also missed five wrong variants, and the message for a missing stop had changed in the
    default path.
  - The second, after the first correction, found no wrong, repeated or unprotected booking and
    confirmed the cost rule with 7,387 repairs of its own. Without the option, however, another
    invalid value could still be reported before a missing stop, and ten more wrong variants passed
    the tests. It also named limits that were not documented.
  - Both allowed correction runs are used. The second changed only the order of that check in
    `Config` and the tests. Claude rechecked every finding.
- **Final independent review** (2026-12-24, a further fresh Critical read-only session authorized by the
  owner, commit `bdad340` against `b230e3a`): PASS, without a blocking or important finding.
  - It confirmed the corrections of both earlier reviews. All 15 wrong variants they had named are now
    noticed by the tests. In 19,231 repairs of its own the booked loss equalled the counted one apart
    from the rounding of postings.
  - It named one minor limit that was not documented: a positive estimate with more than 34 digits
    (see Limits).
  - Its sandbox could not run the 72 tests that need real files. All 357 tests passed in a clean copy
    outside the sandbox.
- **Acceptance**: the owner accepted the task and the five choices of this specification listed in
  `PROJECT_STATE.md`. One condition was that a newer eligible mark replaces an earlier one; the final
  review and a separate check with 6,340 random runs confirmed it.
  The owner's push authorization for `bdad340` was used on 2026-12-24 and has expired.

## Limits

- An entry whose size was cut by the risk budget, or whose stop was derived, has almost no room left:
  apart from rounding to whole steps and ticks, any price worse than the candle close fails the
  recheck. This follows from the rule that nothing is resized.
- For the same reason a short that uses all available funds fails even at a better, higher bid: its
  value is then larger than the funds.
- The rounding of the three ledger postings alone can bring the booked loss above the planned budget by
  up to 0.000000015 USDT. Actual losses can exceed it further: the stop is not a guaranteed price, and
  a gap through the stop or a worse exit quote can lose more than the budget.
- In this task marks are used only by the two checks. Task 1.9 also follows the margin of the open
  position (`docs/open-position-margin-1.9.md`).
- The entry price must lie on a tick. A candle close or an entry quote off the tick is refused
  (`SIZING`), although the default path accepts such a quote. Exit quotes follow the 1.3 rules.
- An approved stop can lie so close to zero that its estimate after a gap would not be positive. A
  repair that reaches it stays `UNRESOLVED` (`PRICE`), as in 1.3.
- With an extremely fine tick, such as 2⁻³⁰, a positive estimate can need more than the 34 digits that
  the ledger accepts. The repair then also stays `UNRESOLVED` (`PRICE`), with position and protection
  intact.
- There is no setting for a minimum notional, an allocation or a funding allowance. Later funding
  payments are therefore outside the planned budget.
- Cash cannot change before the entry, so the budget at eligibility always equals the frozen one. The
  comparison is a safeguard.
- The limits of Tasks 1.3 to 1.7 remain.
