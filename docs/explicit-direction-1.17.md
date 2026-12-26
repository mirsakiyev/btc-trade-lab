# Task 1.17 — Explicit strategy direction

Status: accepted by the owner on 2026-12-26, including its decisions and documented limitations. Published on `main` as
`34373db`; the authorization for that one push is used and has expired. The independent review ended with PASS (see Results).
Project-authored specification; all values are synthetic.

## Purpose and scope

Until now the color of the signal candle decided the side of a trade: green means long, red means short, a flat candle no
trade. A strategy can now name the side itself.

- `Signal` gets one more field at the end, `direction=None`. It must be exactly `"long"`, `"short"` or `None`; anything else is
  refused as invalid input. There is no new `Config` setting.
- With `None` nothing changes.
- An explicit direction replaces the color of the candle, also of a flat one, and nothing else.

Out of scope: strategy calculations, candle aggregation, new order types.

## Rules

The direction of a signal is its `direction` if it has one, otherwise the color of its candle. A signal without either is
`NO_TRADE` (`FLAT_BAR`), as before. This one direction decides
- the side of an entry, and with it the levels, the quote side, sizing and both pre-trade checks;
- whether a reversal signal is opposite to the open position (Task 1.14). If not, it is `SAME_SIDE`;
- the side of the new entry after the close of a reversal.

Everything else stays as it is:
- The candle keeps its prices and times. Its close is still the price of the decision, and its end the start of the deadline.
  A forming candle never decides. With `consecutive`, a final candle that an earlier signal reported gives no second chance
  (Task 1.13), whatever direction either signal names. Without it, a flat candle still leaves the only attempt free (Task 1.3), so
  a later signal can use the same candle with a direction.
- A reversal still needs `Config.reversals` and `reverse=True`. A direction opposite to the open position is no such intent: the
  signal is skipped as before. A `CloseRequest` has no direction and only closes.
- The direction belongs to the content of the signal. The same ID with the same content has no further effect. The same ID with
  another direction is a conflict, also if one of them is `None` and the candle has the color of the other.
- The trace has no new field. The `side` of the `DECISION` record is the direction that was used.

**Journal.** The direction is stored with the signal and read back exactly. The file format is unchanged. The engine version
changes, so earlier run files are refused.

## Acceptance

Entries: 10,000 USDT, 0.05 BTC, zero fee and allowance, long stop 98,000, short stop 102,000, signal at 10, and with
`PreTrade` a mark of 100,000 at 5. The candle closes at 100,000. At 215 come an ask of 100,010 and a bid of 99,990, and the entry
fills at 220. The result is the same with and without `PreTrade`.

| Candle opens at | No direction | `"long"` | `"short"` |
|---|---|---|---|
| 100,200 (red) | short at 99,990 | long at 100,010 | short at 99,990 |
| 99,800 (green) | long at 100,010 | long at 100,010 | short at 99,990 |
| 100,000 (flat) | `NO_TRADE` `FLAT_BAR` | long at 100,010 | short at 99,990 |

Reversals: the setting of Task 1.14 with `partial_exits`. The long of 0.0500 BTC opens at 100,000 at 220. At 60,010 comes a signal with
`reverse=True` and `"short"`; its candle is green, from 101,000 to 101,200, and ended at 60,000. In parentheses the mirrored
short, with a red candle from 99,000 to 98,800, `"long"` and asks.

| Case | Expected |
|---|---|
| Bid 101,200 (ask 98,800) for 0.02 at 60,210 | +24, cash 10,024; long (short) 0.03 with its stop; no decision |
| Restart, then the same signal again | no effect |
| Bid for 1 at 60,300 | +36, cash 10,060, flat; decision at 60,300 |
| A new bid at 60,510 | short (long) 0.0503 at 101,200 (98,800), stop 106,200 (93,800) |
| No new bid | `MISSED` `OLD_QUOTE`, flat |
| Last part at 65,000; at 65,001 | decision, entry at 65,210; `LATE`, flat |
| The same signal without a direction | `SAME_SIDE`, the position stays |
| The same candle with `"long"` (`"short"`) and `reverse=True` | `SAME_SIDE` |
| A flat candle with `"short"` (`"long"`) and `reverse=True`; without a direction | reversal; `FLAT_BAR` |
| `"short"` (`"long"`) without `reverse` | `POSITION_OPEN`, the position stays |
| `reverse=True` with a direction, without `Config.reversals` | refused as invalid input, the ID stays free |
| The same ID with another direction, before and after the fill | conflict, nothing changes |
| Direction `"LONG"`, `""`, `"flat"`, `True`, `1`, `["long"]` | refused as invalid input |

Also required:
- redelivery of every record, and reopening after every call, give the uninterrupted result, also after an abrupt exit at
  every storage boundary of a partial close and of the call that decides the opposite entry;
- all 559 existing tests pass unchanged.

## Results

Python 3.12.10.

- **Tests**: 568 pass in a clean copy: the 559 existing ones unchanged and 9 new. Separately, full discovery keeps the same 602
  failure entries of the experimental replay.
- **Separate checks by Claude, not part of the repository**:
  - 6,834 random streams with 213,213 calls and 12,757 fills, 3,408 of them closing fills of reversals, against the engine of
    `2004310`. There a signal with a direction was the same candle with its open moved, so that the color fits. After every call
    ledger, cash, status, protection, pending exit and complete trace were equal. Redelivery had no effect, and every signal with
    another direction under a known ID was refused without a change;
  - the acceptance cases above as literal values, the reversals with every call on a newly opened run file;
  - 54 different wrong versions of the engine, each noticed by at least one of these checks.
- **External acceptance check**, required by the owner before the push and made by Claude on 2026-12-26 on an export of `34373db`.
  It is not an automated test, and the known test gaps below are the original ones, unchanged by it. With `PreTrade` and
  `consecutive`, without `reversals`, after a closed long or short trade: an explicit long on a red candle bought at the ask of
  100,010, an explicit short on a green one sold at the bid of 99,990, and without a direction the color decided. Without costs and
  with a fee of 0.05%, with every record repeated, and with the run opened again before every call, the results were identical, with
  three fills. The check failed on a wrong engine that ignores the direction there. Task 1.18 adds permanent tests of these cases
  with the fee (`docs/compounding-recovery-1.18.md`).
- **Corrections**: none.
- **Independent review** (fresh Critical session, read-only): PASS on 2026-12-25, without a finding about the engine. It compared
  736 streams without a direction and 736 with one with `2004310`, and tried 216 combinations of position, colors, direction,
  intent and permission. Its sandbox blocked 88 tests that need real files; they pass in a clean copy outside it.
  - Two minor findings, both sentences in this document, one of them also in `PROJECT_STATE.md`: the rule about a second chance
    holds only for final candles in consecutive runs, and the mark of the entry example needs `PreTrade`. Claude reproduced and
    corrected them afterwards without another review.
- **Known test gaps**: 22 wrong versions that no test notices, 21 named by the review and one by Claude. The engine is right in all of
  them. No tests were added, because the owner wants such gaps to be reported separately.
  - Validation: surrounding spaces, `"buy"` and `"sell"`, or a text subclass of `"short"` accepted; no validation for reversal
    signals.
  - Ordinary entries: the direction ignored in consecutive runs, there only without `reversals`, or after a completed trade.
  - Reversals: the direction ignored, or lost after the close, without `partial_exits`; kept after the close only if there was
    exactly one part before the last; `FLAT_BAR` instead of `SAME_SIDE` on a flat candle; `SAME_SIDE` before `FORMING`.
  - The direction ignored from the third attempt on, with fees, without an order delay, with `liquidation`, with a gap allowance,
    after a repair, on a candle with volume, with a derived stop, with a target, or for a signal received exactly at the end of
    its candle.

## Limits

- The engine does not judge whether a direction is sensible. It only records which side was used, not whether a candle or the
  strategy chose it; the stored signal shows that.
- An opposite entry is not checked in advance (Task 1.14), also if its direction is explicit.
- Run files of earlier versions are refused, because the engine version changes.
