# Task 1.5 — Offline position sizing for one entry

Status: accepted by the owner on 2026-12-23 for the sizing portion of acceptance tests A8 and
A11. Published on `main` as `70d94e2` (implementation) and `2825f23` (correction).
Project-authored specification; all values are synthetic. The rest of A8 and A11 is not covered.

## Purpose and scope

One deterministic calculation answers: how large may this proposed BTC long or short be, and
where is its stop? It reads no files, clock, network or stored state. It is not connected to
the ledger, the research engine, the journals or the experimental replay, and changes none of
them.

Out of scope: order execution, liquidation, several orders or positions, partial fills, ATR,
data feeds, UI. No target is ever returned.

## Interface

`btclab/sizing.py`, Python standard library plus the existing helpers in
`btclab/ledger/money.py`: `size_entry(...)` with keyword arguments only, returning a frozen
`Sizing`, or raising `SizingError`.

| Argument | Meaning | Default |
|---|---|---|
| `side` | `"long"` or `"short"` | required |
| `preset` | `"day"` (5×) or `"swing"` (3×) | required |
| `equity` | current equity before this entry, USDT | required |
| `entry` | planned entry price | required |
| `tick`, `quantity_step`, `minimum_quantity` | contract rules | required |
| `entry_fee_rate`, `exit_fee_rate` | fractions of notional, 0.0005 = 0.05% | required |
| `minimum_notional` | USDT, at the entry price | 0 |
| `stop` | the strategy's stop | absent |
| `quantity` | requested BTC | absent |
| `available` | eligible balance, at most `equity` | `equity` |
| `allocation` | collateral for this entry, at most `available` | `available` |
| `leverage` | replaces the preset's leverage | preset |
| `risk_percent` | percent of equity, above 0 and at most 100 | 2.5 |
| `slippage`, `funding` | cost allowances, USDT per BTC, each counted once | 0 |

- Fee rates have no default, so costs cannot be left out by accident.
- Numbers are `Decimal`, text or integers within the bounds of `money.number`; floats and
  booleans are refused. Only `None` means absent; zero does not.
- Amounts, prices and rules are positive. Fee rates are from 0 to below 1. Allowances and
  `minimum_notional` may be zero, not negative. `entry` lies on a tick.

## Rules

Let E = entry, S = stop, q = quantity, L = leverage, and `fi`, `fo` the fee rates.

    risk budget = equity × risk_percent / 100          (leverage never changes it)
    loss before costs = q × |E − S|
    loss after costs  = loss before costs + q × (fi × E + fo × S + slippage + funding)

1. **Requested size.** The given `quantity`. If absent, the full `allocation × L / E`, rounded
   down to the step.
2. **Limits.** The size is the largest multiple of the step that is not above any of these:
   - `step`: the requested size;
   - `leverage`: notional ≤ allocation × L;
   - `funds`: notional / L + entry fee ≤ available;
   - `risk`: loss after costs ≤ risk budget. It is measured at the strategy stop or, if `stop`
     is absent, one tick from the entry on the losing side, the nearest place for a stop. The
     loss grows with the distance, so a size leaves room for a stop within the budget exactly if
     it fits there. Whether the derived price is positive is decided by rule 4.
3. **Strategy stop.** Used exactly as given. It must lie on a tick, be positive, and be below
   the entry for a long or above it for a short. Otherwise refuse; never move or replace it.
4. **Derived stop.** Only when `stop` is absent, and only after the final size is known. It is
   the price farthest from the entry at which loss after costs still fits the budget, rounded
   toward the entry to a tick. The `risk` limit guarantees at least one tick on the losing side.
   If the price is not positive, refuse with `no_valid_stop`: a smaller size would only move it
   further away. The stop is never moved to the lowest tick and the quantity never increased.
5. **Minimums.** Refuse a final size of zero, below `minimum_quantity`, or with a notional below
   `minimum_notional`. Never round up. This is also the result if costs leave room only for a
   smaller size than the minimum.
6. **Recheck.** Before returning, check the final values again with the formulas above: step,
   leverage, funds, risk budget, minimums and stop side.

All decisions are exact, without rounding. Only the reported ratios (effective leverage,
collateral used and unused) are rounded, to 50 significant digits, and never used in a decision.

## Result

| Field | Meaning |
|---|---|
| `requested_quantity`, `quantity` | rule 1; final size |
| `stop`, `stop_source` | price; `"strategy"` or `"derived"` |
| `notional` | q × E |
| `effective_leverage` | notional / equity |
| `collateral_used` | notional / L, without the entry fee |
| `collateral_unused` | allocation − collateral used |
| `risk_budget`, `loss_before_costs`, `loss_after_costs` | as above, exact |
| `adjustments` | why the final size is below the requested one |

`adjustments` is empty if the size is unchanged. Otherwise it names, in the order `step`,
`leverage`, `funds`, `risk`, every limit whose largest whole-step size equals the final size.

`SizingError` is a `ValueError` with a readable message and a `reason`: `invalid_input`,
`invalid_stop`, `no_valid_stop` (rule 4), `minimum_quantity`, `minimum_notional`, or `recheck`
(rule 6, not expected). For a size below a minimum the message names the limits that reduced it.

## Acceptance

Unless stated: 10,000 USDT equity, entry 100,000, tick 0.01, step 0.0001, minimum quantity
0.0001, zero costs, Day, long.

| Case | Expected |
|---|---|
| No stop, Day | 0.5 BTC; stop 99,500 long, 100,500 short; loss 250 |
| No stop, Swing | 0.3 BTC; stop 99,166.67 long, 100,833.33 short; loss 249.999 |
| Stop 98,000 or, short, 102,000 | 0.125 BTC, 1.25×, `risk` |
| Same, request 0.100 | 0.100 BTC, no adjustment |
| Stop 98,000, fees 0.05% each way, step 0.001 | 0.119 BTC, loss 249.781; 0.120 would lose 251.88 |
| Short, stop 102,000, same fees and step | 0.118 BTC, loss 247.918; 0.119 would lose 250.019 |
| Stop 96,000, leverage 1 | 0.0625 BTC, notional 6,250, unused 3,750 |
| Equity 12,000 and 8,000, stop 98,000 | budgets 300 and 200; 0.15 and 0.1 BTC |
| Stop 98,000, slippage 40, funding 10 | 0.1219 BTC, loss 249.895 |
| No stop, fees 0.05% each way | 0.4987 BTC (`funds`); stop 99,598.50 long, 100,401.10 short |
| No stop, allocation 2,000 | 0.1 BTC, stop 97,500, used 2,000, unused 0 |
| Leverage 1, 5, 20 or 100, stop 98,000 | budget always 250, never more than 0.125 BTC |
| No stop, risk 0.4%, fees 0.05% each way, step and minimum 0.01 | 0.39 BTC (`risk`); long: stop 99,997.44, loss 39.9979008; short: stop 100,002.56, loss 39.9988992; 0.40 would lose more than 40 even one tick from the entry |
| Same, minimum 0.40 | refused, `minimum_quantity`; the message names `risk` |
| Same, step and minimum 0.0001 | 0.3999 BTC; stop 99,999.98 long, 100,000.02 short |
| No stop, request 0.002 long | refused, `no_valid_stop` (the price would be negative) |
| Stop equal to the entry, on the wrong side, off the tick, zero or negative | refused, `invalid_stop` |
| Largest valid size below a minimum | refused, `minimum_quantity` or `minimum_notional` |

Also required:
- the next larger step always breaks a limit, and for a derived stop the next tick away from the
  entry always exceeds the budget, checked over many varied inputs with exact fractions;
- the size is computed directly, not by trying one quantity after another;
- the result does not depend on the caller's decimal context;
- all 253 existing tests pass unchanged.

Command: `python -B -m unittest tests.test_sizing -v`

## Results

Python 3.12.10.

- **Tests**: 30 tests pass, including 4,000 seeded cases with exact fractions. The 253 earlier
  tests pass unchanged.
- **Correction**: the first version (`70d94e2`) refused an entry without a stop when costs at
  the full size used up the risk budget. The owner found that this conflicts with taking the
  largest eligible size. The size is now reduced instead (rule 2). Everything that was sized
  before keeps its values; only `adjustments` can gain `risk` when that limit is equal to the
  final size. Some entries that stay refused now give `minimum_quantity` or `minimum_notional`
  as the reason, because the size is reduced first.
- **Separate checks, not part of the repository**:
  - 276,050 random proposals gave the same results and refusals as a reference written from this
    document, and were compared with the first version;
  - 4,455 proposals on small grids matched a search over every quantity step and stop tick;
  - the tests noticed all 27 deliberately wrong variants of the formulas and rules.
- **Independent reviews** (fresh sessions, read-only):
  - First version: PASS, no findings. It did not object to the refusal that was corrected later.
  - Correction: PASS. It matched 23,040 small-grid proposals against every quantity step and
    stop tick, and compared 112,000 proposals with the first version. Its two minor findings
    concerned this document and are fixed.
- **Acceptance**: the owner accepted the task, including the refusal in rule 4 when no positive
  stop can be derived.

## Limits

- The loss is a plan, not a guarantee. A price gap or slippage above the allowance can lose more.
- Liquidation is not considered. For a small request a derived stop can lie far from the entry
  and beyond the liquidation price: a short of 0.002 BTC gets 225,000. Task 1.6 checks this
  separately (`docs/isolated-margin-1.6.md`).
- No minimum stop distance is set. The largest size is taken even if only a stop very close to
  the entry fits: with 0.4% risk, 0.05% fees each way and step 0.0001, 0.3999 BTC gets a stop
  0.02 USDT from the entry, and nearly all of the planned loss is fees.
- A long without a stop is refused if even a price of zero stays within the budget (rule 4), for
  example 0.002 BTC at 100,000 with a budget of 250 and zero costs. A positive stop would fit the
  budget, but the derived price is not positive. The owner decided to keep this refusal. With a
  valid strategy stop such an entry is sized normally.
- The caller supplies current equity, contract rules, fees and allowances. Nothing checks them
  against an exchange.
- The plan is exact, while the ledger rounds each fee to 8 decimals, so a booked loss can differ
  by that rounding.
- Only the sizing portion of A8 and A11 is covered. The rest of both tests remains open.
