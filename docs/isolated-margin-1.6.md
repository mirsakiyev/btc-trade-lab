# Task 1.6 — Offline isolated margin and liquidation check

Status: accepted by the owner on 2026-12-23 as a standalone synthetic margin check. Published on
`main` as `11ebdad`. Project-authored specification; all values are synthetic.

## Purpose and scope

One standalone calculation for one linear BTC/USDT position, long or short, with isolated
margin. It answers two questions:
- At a given mark price, is the position's own collateral at or below its maintenance margin?
- Does a proposed entry keep a positive buffer at the current mark and at its stop?

It uses one configurable, synthetic maintenance rate. It reads no files, clock, network or
stored state. It is not connected to sizing, the ledger, the journals, the research engine or
the experimental replay, and changes none of them. Leveraged trading stays disabled: passing
this check is not a permission to trade.

Deferred: venue rules, maintenance tiers, liquidation fees, real execution, data feeds, UI.

## Interface

`btclab/margin.py`, Python standard library plus the existing helpers in
`btclab/ledger/money.py`. Two functions with keyword arguments only and frozen results:

- `margin_state(side, quantity, entry, mark, leverage, maintenance_rate, settled_funding)`
  returns a `MarginState`;
- `screen_entry(side, quantity, entry, mark, stop, tick, leverage, maintenance_rate,
  entry_fee_rate, available)` returns an `EntryScreen`.

| Argument | Meaning |
|---|---|
| `side` | `"long"` or `"short"` |
| `quantity` | BTC, positive for both sides |
| `entry`, `mark` | entry price and current mark price |
| `leverage` | configured leverage |
| `maintenance_rate` | synthetic fraction of the marked value, from 0 to below 1 |
| `settled_funding` | total USDT settled so far: positive is a credit, negative a debit |
| `stop`, `tick` | protective stop and price tick |
| `entry_fee_rate` | fraction of the entry notional, from 0 to below 1 |
| `available` | USDT available for this entry, zero or more |

- Every argument is required, so a debit or a fee cannot be left out by accident; a missing one
  is Python's `TypeError`. All other numbers are positive.
- Numbers are `Decimal`, text or integers within the bounds of `money.number`; floats and
  booleans are refused.
- Malformed input raises `MarginError`, a `ValueError` with a readable message and a `reason`:
  `invalid_stop` for the stop, otherwise `invalid_input`.

## Rules

Let q = quantity, E = entry, M = mark, L = leverage, r = maintenance rate, F = settled funding.

    initial margin     = q × E / L
    unrealized P&L     = q × (M − E) for a long, q × (E − M) for a short
    isolated equity    = initial margin + F + unrealized P&L
    maintenance margin = q × M × r
    buffer             = isolated equity − maintenance margin

1. **Verdict.** Liquidation is flagged if the buffer is zero or negative.
2. **Isolated equity** has only these three terms. It leaves out the entry fee, unused cash, an
   exit fee, and the slippage and funding allowances of Task 1.5.
3. **Threshold.** The mark at which the buffer is exactly zero, calculated directly:

       long:  (q × E − initial margin − F) / (q × (1 − r))
       short: (q × E + initial margin + F) / (q × (1 + r))

   A long is flagged at or below it, a short at or above it. If the result is not positive, there
   is no threshold (`None`): a long is then safe at every mark, a short flagged at every mark.
4. **Exactness.** Verdicts compare exact values. They never use the threshold or any other
   rounded number. Only reported quotients are rounded, to 50 significant digits.
5. **Screening an entry.** Settled funding is zero. The entry is accepted only if all of these
   hold; quantity, leverage and stop are never changed:
   - the entry lies on a tick;
   - the stop is valid: on a tick, positive, and below both the entry and the current mark for a
     long, above both for a short;
   - funds: initial margin + q × E × entry fee rate ≤ available. The fee is counted only here;
   - the buffer is positive at the current mark;
   - the buffer is positive at the stop. This assumes that the mark equals the stop when it
     triggers, for this synthetic check only.

## Result

| `MarginState` | Meaning |
|---|---|
| `initial_margin`, `maintenance_margin`, `isolated_equity`, `buffer` | as above |
| `liquidation_threshold` | rule 3, or `None` |
| `liquidation` | verdict: true if flagged |
| `reason` | `above_maintenance`, `at_maintenance` or `below_maintenance` |

| `EntryScreen` | Meaning |
|---|---|
| `accepted` | verdict: true or false |
| `reasons` | every failed condition, in the order `insufficient_funds`, `liquidation_at_mark`, `liquidation_at_stop`; empty if accepted |
| `entry_fee`, `required_funds` | q × E × entry fee rate; initial margin + entry fee |
| `at_mark`, `at_stop` | the `MarginState` at both prices |

An entry off the tick or an invalid stop is malformed input and raises `MarginError`. The buffer
at a valid stop is always smaller than at the mark, so `liquidation_at_mark` never appears alone.

## Acceptance

Unless stated: 0.10 BTC, entry and mark 100,000, leverage 5, maintenance 0.5%, entry fee 0.05%,
tick 0.01, zero funding.

| Case | Expected |
|---|---|
| Long, stop 98,000 | margin 2,000, fee 5; accepted with 2,005, `insufficient_funds` with 2,004.99 |
| Long at mark 80,402.01 | flagged: equity 40.201, maintenance 40.201005 |
| Long at mark 80,402.02 | safe: equity 40.202, maintenance 40.20101 |
| Short at mark 119,402.99 | flagged: equity 59.701, maintenance 59.701495 |
| Short at mark 119,402.98 | safe: equity 59.702, maintenance 59.70149 |
| Long at mark 81,000 | equity 100, maintenance 40.50, buffer 59.50 |
| Same, funding −59.50 or −59.49 | flagged, `at_maintenance`; safe with buffer 0.01 |
| Long at mark 80,402.01, funding +0.01 | safe with buffer 0.009995 |
| Short 0.002 BTC, stop 225,000, available 1,000,000 | margin 40; at the stop equity −210, maintenance 2.25; `liquidation_at_stop` |
| Long, leverage 4, maintenance 6.25% | stop 80,000 is exactly at liquidation: rejected; 80,000.01 accepted |
| Short, leverage 2, maintenance 25% | stop 120,000 is exactly at liquidation: rejected; 119,999.99 accepted |
| Only the mark moves | initial margin and threshold stay the same |
| Long, leverage 1 | no threshold; safe at every mark, also at 0.01 |
| Same, funding −1 | flagged at mark 10.05, safe at 10.06 |
| Short, funding −12,000 | no threshold; flagged at every mark |
| Long, leverage 3 | margin 3,333.33…; accepted with 3,338.34, rejected with 3,338.33 |
| Stop off the tick, zero, negative, at or beyond the entry or the current mark | `invalid_stop` |

Also required:
- verdict and threshold agree over many varied inputs, checked with exact fractions;
- the verdict stays right where the threshold, rounded to 50 digits, equals the mark;
- unused cash changes no margin value, and results do not depend on the caller's decimal context;
- all 283 existing tests pass unchanged.

Command: `python -B -m unittest tests.test_margin -v`

## Results

Python 3.12.10.

- **Tests**: 15 new tests pass, including 3,200 seeded cases with exact fractions. The 283
  earlier tests pass unchanged.
- **Separate checks, not part of the repository**:
  - 217,432 random positions and as many proposed entries, many of them at or next to the
    threshold, matched a reference with exact fractions written before the code;
  - the tests noticed all 35 deliberately wrong variants of the rules;
  - 514,859 entries sized by Task 1.5 had the same margin here and never failed the funds check.
- **Independent review** (fresh session, read-only): PASS, no findings. It compared 26,166 cases
  with its own formulas. No correction was needed.
- **Acceptance**: the owner accepted the task with the limits below and three choices of this
  specification: a stop that the mark has already reached is invalid; an unsafe entry is returned
  as not accepted, while malformed input raises an error; `margin_state` always requires
  `settled_funding`.

## Limits

- The maintenance rate is synthetic. Venue rules, tiers and liquidation fees are not modelled, so
  a real threshold will differ.
- The screen assumes that the mark equals the stop when it triggers. It does not prove that a
  real stop would trigger and fill before liquidation: the stop may follow another price, and the
  mark may jump past both.
- An entry is screened at two prices with zero funding. Later debits move the threshold towards
  the mark; only `margin_state` with the settled total shows that.
- Exit fee and slippage at the stop are not part of the buffer (rule 2).
- The stop that Task 1.5 derives for a small entry without a strategy stop can lie beyond
  liquidation. With 10,000 equity, 2.5% risk, entry 100,000, quantity step 0.0001, leverage 5,
  maintenance 0.5% and no fees, requests below 0.0128 BTC long or 0.0129 BTC short do not pass
  both calculations. Sizing alone does not notice this. Task 1.7 runs both
  (`docs/pre-trade-validation-1.7.md`).
- The caller supplies position, prices, rates and funding. Nothing checks them against a venue.
