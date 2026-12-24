# Task 1.7 — Offline pre-trade validation of one entry

Status: accepted by the owner on 2026-12-23 for the scope below. Published on `main` as
`b230e3a`. Project-authored specification; all values are synthetic. Task 1.8
(`docs/replay-pre-trade-1.8.md`) uses this function in an optional path of the research replay.

## Purpose and scope

One function gives a single decision for one proposed BTC/USDT entry. It sizes the entry
(`docs/position-sizing-1.5.md`), then screens exactly that size and stop for funds and liquidation
(`docs/isolated-margin-1.6.md`). It adds no formulas, and both modules stay unchanged. It reads no
files, clock, network or stored state and writes nothing.

An approval is the result of a synthetic calculation, not an order and not a permission to trade.
Leveraged trading stays disabled.

Out of scope: order execution, the ledger, the journals, the research engine, the experimental
replay, persistence, data feeds, UI, venue rules.

## Interface

`btclab/pretrade.py`: `validate_entry(...)` with keyword arguments only, returning a frozen
`EntryDecision`. It takes every argument of `size_entry` with the same name, meaning and default,
plus two required ones:

| Argument | Meaning |
|---|---|
| `mark` | current mark price; it may differ from the entry and need not lie on a tick |
| `maintenance_rate` | synthetic maintenance rate, from 0 to below 1 |

| `EntryDecision` | Meaning |
|---|---|
| `approved` | true only if both checks pass |
| `stage` | the check that failed, `"sizing"` or `"screening"`; `None` if approved |
| `reasons` | its original reasons, unchanged and in their order; empty if approved |
| `message` | the original error text if the check raised an error, otherwise `None` |
| `sizing` | the `Sizing`, or `None` if sizing failed |
| `screen` | the `EntryScreen`, or `None` if screening was not reached or raised an error |

## Rules

1. **Shared values** are resolved once, before the first check, and both checks get the same ones.
   - `leverage`: the given value, otherwise 5 for Day and 3 for Swing.
   - `available`: the given value, otherwise `equity`.
   - Only `None` means absent. A zero is passed on, and sizing refuses it.
2. **Sizing** runs first, with all sizing inputs. `allocation` goes only here. After a
   `SizingError` the entry is rejected and screening does not run.
3. **Screening** gets the final quantity and the stop from the sizing result, both unchanged, with
   the same side, entry, tick, leverage, available funds and entry fee rate, plus `mark` and
   `maintenance_rate`.
   - It uses the configured leverage. The effective leverage is only reported.
   - It gets the available funds before fees, because each check adds the entry fee itself.
   - Slippage, the exit fee and the funding allowance count only in sizing. Settled funding is
     zero.
4. **Decision.** The entry is approved only if the screen accepts it. A `MarginError`, or a screen
   that does not accept, rejects it.
5. **One attempt.** Each check runs at most once. A rejected entry is never tried again with
   another leverage, size or stop.
6. **Errors.** Only a `SizingError` from sizing and a `MarginError` from screening become
   rejections. Everything else is raised. So is a `SizingError` with the reason `recheck`: Task 1.5
   does not expect it, so it would mean a defect in sizing, not a bad proposal.

## Acceptance

Unless stated: 10,000 USDT equity, Day, 2.5% risk, entry and mark 100,000, maintenance 0.5%, tick
0.01, step and minimum quantity 0.0001, zero costs, no other limits. "Fees" are 0.05% each way.

| Case | Expected |
|---|---|
| Long, stop 98,000 | approved: 0.125 BTC, effective 1.25×, initial margin 2,500 at the configured 5× |
| Same, request 0.10, fees, available 2,005 | approved: 0.10 BTC, needs 2,005 |
| Same, available 2,004.99 | approved: sizing reduces to 0.0999 BTC (`funds`), needs 2,002.995 |
| No stop, request 0.002, long | rejected at `sizing`: `no_valid_stop`, no screen |
| No stop, request 0.002, short | rejected at `screening`: stop 225,000, `liquidation_at_stop` |
| No stop, request 0.0128, long | approved, stop 80,468.75 |
| No stop, request 0.0128, short | rejected at `screening`: `liquidation_at_stop` |
| No stop, request 0.0129, short | approved, stop 119,379.84 |
| Mark already at the stop: long 98,000, short 102,000 | rejected at `screening`: `invalid_stop`; the sizing result is kept, no screen |
| No stop, request 0.0127, long, mark 80,350 | rejected at `screening`: `liquidation_at_mark`, `liquidation_at_stop` |
| No stop, Swing, long | approved: 0.3 BTC, stop 99,166.67, initial margin 10,000 |
| Stop 98,000, leverage 10 | approved: 0.125 BTC, initial margin 1,250 |
| Stop 99,000, leverage 100 | 0.25 BTC, rejected at `screening`: `liquidation_at_stop` |
| No stop, allocation 2,000, fees | approved: 0.1 BTC, needs 2,005, more than the allocation but not more than the available 10,000 |
| Stop 98,000, slippage 40, funding 10 | approved: 0.1219 BTC, initial margin 2,438 |
| `leverage` 0 or `available` 0 | rejected at `sizing`: `invalid_input` |
| `mark` or `maintenance_rate` malformed | rejected at `screening`: `invalid_input`; the message names the argument |
| `size_entry` raises `recheck`, or a check raises any other error | raised unchanged |

Also required:
- over many varied inputs the result equals direct calls of `size_entry` and `screen_entry`, with
  the defaults resolved by the test itself;
- every argument reaches the right parameter, and each check runs at most once;
- parameters and defaults equal those of `size_entry`, apart from `mark` and `maintenance_rate`;
- all 298 existing tests pass unchanged.

Command: `python -B -m unittest tests.test_pretrade -v`

## Results

Python 3.12.10.

- **Tests**: 10 new tests pass, including 3,078 proposals compared with direct calls. The 298
  earlier tests pass unchanged.
- **Separate checks, not part of the repository**:
  - 218,672 random proposals gave the same decision as direct calls, in every field, with each
    check called at most once. 192,492 of them also matched a calculation with exact fractions
    that uses neither module. The other 26,180 each had one deliberately malformed value; they
    were compared only with the direct calls, and none was approved;
  - the tests noticed all 50 deliberately wrong variants of the function.
- **Independent review** (fresh session, read-only): PASS, no findings in the function or its
  tests. It compared 65,371 proposals with direct calls. Its two minor findings concerned the
  wording of `docs/isolated-margin-1.6.md` and are fixed. No correction of the code was needed.

## Limits

- The limits of Tasks 1.5 and 1.6 remain. In particular, the maintenance rate is synthetic, the
  mark is assumed to equal the stop when it triggers, and the actual trigger order is unproven.
- A decision holds only for the given values. A later mark, settled funding or a different fill
  price needs a new check. Nothing checks how far the mark is from the planned entry.
- It sees one entry by itself. Other positions and orders are unknown to it, so the caller must
  leave their collateral out of `available`.
- Only the first failed stage is reported. A sizing failure skips screening, so a malformed mark
  or maintenance rate shows up only after sizing has passed.
- A rejected screen keeps every reason it returned, in the original order. Malformed input is
  different: each check stops at the first invalid value it finds, so further ones may stay
  unreported.
- The preset leverages 5 and 3 stand in both `sizing.py` and `pretrade.py`; the tests of each
  module fix them.
- The caller supplies all values. Nothing checks them against a venue.
