# Task 1.13 — Consecutive trades and compounding

Status: accepted by the owner on 2026-12-25, including its decisions and documented limitations. Published on `main` as
`225e44a`. The independent review ended with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

With this option, one run of the offline 1× replay (`docs/research-replay-1.3.md`) can take one trade after another on
one account and one ledger. Each new trade is sized from the settled equity that the earlier ones left.

- Opt-in: `Config` gets one more field at the end, `consecutive=False`. It must be a `bool`, and `True` requires
  `pretrade`, because only that path sizes from equity. Without it nothing changes, including IDs and trace.
- At most one open position. Still 1×, and still one gap and one repair per run.
- Every rule of Tasks 1.3 to 1.12 applies to each trade as it did to the only one. No sizing, margin or funding formula
  is added.

Out of scope: reversals, additional entries, partial fills, leverage, more gaps, Pine Script.

## Entry signals

A signal starts an attempt only if the account is `HEALTHY` and flat, no entry order is pending, and its candle is new.
The existing rules (gap, account status, deadline, final candle, flat candle) stay. In addition a signal is `IGNORED` with
reason

| Reason | Condition |
|---|---|
| `POSITION_OPEN` | a position is open |
| `ORDER_PENDING` | an earlier attempt has not ended |
| `OLD_CANDLE` | an earlier signal already reported this final candle or a later one, whatever became of that signal |

A skipped signal is never tried again, also not under another ID (`OLD_CANDLE`). A signal in the millisecond in which a
position closes or a pending entry ends is skipped, because that millisecond is not over.

An attempt ends when it is refused, missed or filled, and the trade when it is flat. After that the next new candle can
start another one, also after a simulated liquidation. An account that is `UNRESOLVED` never trades again.

## Sizing

Every attempt goes through the checks of Task 1.8: one at the decision and, if it gets that far, one at eligibility.
The decision starts from `Config.quantity` and the configured levels, never from an earlier reduced quantity or derived
stop. Equity is the cash of the flat account: opening cash plus realized results, fees and funding posted so far. The
recheck at eligibility reads the cash again. If a late debit has made the approved size too large by then, the entry is
`MISSED`, as in Task 1.8: `CHANGED` if a smaller size would fit, `SIZING` if none does.

## Identity

Attempts are numbered from 1 in the order of their `DECISION` records. Attempt *n* is `<run>:<n>`, and a trade has the
number of its attempt. Order and ledger IDs are `<run>:<n>:entry`, `<run>:<n>:exit` and `<run>:<n>:liquidation`. Funding
stays `<run>:funding:<source>`. `DECISION`, `FUNDING` and `EXCLUDED` records also name the `attempt_id`; it is `None` for a
payment from before the first trade.

## Closed trades

A new trade starts without the levels, approval, quantity, pending exit, entry and exit times, breach and funding total of
the last one. Clock, market data, record IDs, gap and ledger belong to the run and stay.

**Funding.** A payment belongs to the last trade whose entry is not after its effective time, whenever it arrives. The
rules of Task 1.3 then use the times of that trade: it posts once if the trade was held, and it is excluded after its exit.
A nonzero payment in its entry millisecond or exit window makes the account `UNRESOLVED`, which freezes a newer trade.
- The margin check of a trade counts only the funding of that trade. A payment for an earlier one changes cash, but not
  the margin, size or stop of the open position.
- Payments for earlier trades are settled first in the millisecond of their receipt. So they count for an entry recheck in
  that millisecond, and an uncertain one stops an entry, an exit or a liquidation due in it. A repair in it is still
  recorded, but closes nothing and does not end the freeze. A decision counts what was posted before its millisecond.

**Trades and requests.** A market trade can trigger an exit only for the open position and only if it is dated after its
entry; a `CloseRequest` must be decided after it. Two kinds of late evidence still make the account `UNRESOLVED`, as they
do for a single trade: a market trade at a level in the entry millisecond of an earlier trade (`ENTRY_TIE`), and one that
contradicts a repaired minute (`TRADE_OUTSIDE_BAR`). Neither puts the exit of a newer trade in doubt.

If the account becomes `UNRESOLVED` while an entry order is pending, the entry is `MISSED` with reason `UNRESOLVED`.

**Journal.** The file format is unchanged. The engine version changes, so earlier run files are refused.

## Acceptance

Unless stated: 10,000 USDT, Day, 2.5% risk, maintenance 0.5%, request 0.10 BTC, step 0.0001, long stop 95,000 (short
105,000), no target, zero fee and allowance. Candle *k* ends at (*k* − 1) × 60,000 with close 100,000. Its signal comes 10
ms later, a fresh mark of 100,000 before it, and the entry quote of 100,000 fills 220 ms after the candle.

Base case: trade 1 closes on a request at 300 against 101,200 (98,800) at 500. Trade 2 reaches its stop at 60,300 and
fills there at 60,500.

| Trade | Equity | Risk budget | Quantity | Result | Cash after |
|---|---|---|---|---|---|
| 1 | 10,000 | 250 | 0.0500 | +60 | 10,060 |
| 2 | 10,060 | 251.50 | 0.0503 | −251.50 | 9,808.50 |
| 3 | 9,808.50 | 245.2125 | 0.0490 | open | 9,808.50 |

The same with fee 0.0005, −1 effective and received at 400, and −2 effective at 450 but received at 60,300:

| Side | Quantities | Cash after trade 1, after trade 2 | Third risk budget |
|---|---|---|---|
| Long | 0.0490, 0.0493, 0.0480 | 10,052.8706; 9,799.56385 | 244.98909625 |
| Short | 0.0489, 0.0492, 0.0480 | 10,052.81934; 9,799.77634 | 244.9944085 |

| Case | Expected |
|---|---|
| Long trade 1, short trade 2, and the reverse | same quantities and cash |
| Signal while a position is open, in the closing millisecond, or while an entry is pending | `IGNORED`; no order, also not later; the next new candle trades |
| The same candle again under another ID after the trade | `OLD_CANDLE` |
| Attempt 1 refused (`NO_MARK`), or missed (no quote, `CHANGED`) | attempt 2 fills as `r:2:entry` with the full request sized again |
| Entry lifetime 100 ms, so that every order expires | attempts 1 and 2 are each `MISSED` (`EXPIRED`) under their own ID |
| Stop derived for trade 1 | trade 2 derives its own |
| Payment for trade 1 received between decision and recheck of trade 2: −0.01; +1 | `CHANGED`, no fill; filled with 0.0503 |
| The same, received in the millisecond of the recheck | the same |
| Payment for trade 1 at its entry or exit millisecond, received while entry 2 is pending; while trade 2 is open | `UNRESOLVED`: no entry, `MISSED`; position 2 frozen with its protection |
| −4,000 for trade 1, received while trade 2 is open, then a mark | cash 6,060; `SAFE` with funding 0; quantity and stop unchanged |
| +5,000 posted in trade 1, then a mark of 200,000 for a short trade 2 | `BREACH` with funding 0 |
| Liquidation of trade 1, then a breach of trade 2 | both are found; each has its own closing ID |
| Payment effective between the trades | `AFTER_EXIT`, no cash |
| Market trade at the stop, dated in trade 1 and received in trade 2; request decided in trade 1 | no trigger; `BEFORE_ENTRY` |

Also required:
- mirrored cases for the other side;
- redelivery of every record, and reopening after every call, give the uninterrupted result, also after an abrupt exit at
  every storage boundary of a call during trade 2 and of one between the trades;
- all 491 existing tests pass unchanged.

## Results

Python 3.12.10.

- **Tests**: 507 pass in a clean copy: the 491 existing ones unchanged and 16 new. Full discovery keeps the same 602
  failure entries of the experimental replay.
- **Separate checks by Claude, not part of the repository**, on 6,644 random streams with 14,947 attempts and 10,756
  trades; 3,126 streams had at least two trades:
  - the reference was the engine of `7b2565d`. It ran once per attempt over the whole stream, and the runs were linked
    only by cash. Ledger, cash, fees, funding, status, protection, pending exit and trace were equal, apart from the IDs
    and the order of trace records within a millisecond (payments for earlier trades come first). `uncertain_from` was not
    compared. The streams had long and short trades, stops, targets, requests, 125 liquidations, 930 exits estimated from
    a repair, gaps in any trade, and records in shared milliseconds;
  - 7,280 payments were booked for a trade after a later attempt had started, 2,920 more were uncertain, and evidence
    about an earlier trade froze the account in 2,384 streams;
  - every signal was accepted or skipped as expected, and every decision used the requested quantity and 2.5% of the cash;
  - redelivery of every record, and 129 streams with reopening after every call, gave the uninterrupted result. With the
    option off, the same streams gave the result of `7b2565d`, including the order of the trace fields.
- **Two external accounting checks**, required by the owner before the push and made by Claude on 2026-12-25 on the engine
  of `225e44a`. They are not automated tests and not part of the repository. Both passed for long and short, with every
  record sent twice and with reopening after every call. The known test gaps below are unchanged by them.
  - Late funding: a debit of 10 for trade 1, received while trade 2 was open, brought the cash to 10,050. Trade 2 kept
    0.0503 BTC and a buffer of 5,004.85 at 100,000, without that payment. After its stop the cash was 9,798.50, and
    trade 3 was approved with 0.0489 BTC on a budget of 244.9625.
  - Uncertain funding: a payment effective at the exit of trade 1 came in the millisecond in which the exit of trade 2
    could fill, before and after the quote. The account became `UNRESOLVED`, nothing was posted or closed, and trade 2
    kept its position and its stop.
- **Independent review** (fresh Critical session, read-only): PASS on 2026-12-25, without a correction of the code. It
  matched 864 sizing decisions, 1,248 orders of signals, 560 payments around a decision or recheck, 2,076 funding cases,
  1,920 margin cases and 720 late trades and requests with its own results. With the option off, 12,492 calls matched
  `7b2565d`. Its sandbox blocked 92 tests that need real files; they pass in a clean copy outside it.
  - Three minor findings, all about this document: when the recheck runs and that it can also end with `SIZING`; what an
    uncertain payment does to a repair in its millisecond; and the order of trace records mentioned above. Claude
    reproduced all three and corrected the sentences afterwards without another review. The engine was right and was not
    changed.
- **Known test gaps**: 27 wrong versions that no test notices. The review named 25, five of which Claude had also found,
  and Claude found two more. The engine is right in all of them. No tests were added, because the owner wants such gaps to
  be reported separately.
  - Signals: a forming candle, or none after a refusal or a recovery, counted as reported; a second entry between approval
    and order creation; a pending entry kept when the account freezes before its creation; an approval reused after a gap
    cancelled its entry; IDs with a fixed run name.
  - Late trades: an entry tie of an earlier trade ignored while flat, during a gap while flat, at a target, or for all but
    the last trade; judged with the direction of the open trade at the target, or with the configured instead of the
    derived stop; a late touch of an opposite trade that closes the open one.
  - Funding: only the last two trades searched; a contradicted repair that marks the wrong trade, or whose cutoff is not
    moved back, or is moved forward; every earlier payment uncertain after a liquidation; only the last millisecond of an
    estimated exit uncertain; a vetoed estimate that loses its window after an earlier trade; a payment tied with the new
    entry judged before it when both delays are zero; payments for earlier trades dropped when the open one breaches.
  - Margin: a breach kept after a liquidation without funding; the funding of the account instead of the trade in the
    credits of a liquidation or at a repair; unrounded payments in the total of a later trade.

## Limits

- In the version of this task two fills on the same quote side could use the same quote. Task 1.15 corrects this
  (`docs/consumed-liquidity-1.15.md`).
- Equity is what has been posted. A payment that arrives after an entry changes cash, but never the size of that trade. A
  late debit can bring the cash below the value of the open position; only the isolated margin is checked.
- Uncertain evidence about any earlier trade, however old, freezes the run for good.
- A candle gives one chance: if its signal is skipped or refused, only a later candle can trade.
- One gap and one repair per run. A second gap ends trading, as before.
- A nonzero payment for an earlier trade that is uncertain stops an exit due in the same millisecond. One for the entry
  millisecond of the open trade itself still comes after an ordinary exit, but before a repair, as in Task 1.3.
- Run files of earlier versions are refused, because the engine version changes.
