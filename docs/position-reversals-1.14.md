# Task 1.14 — Position reversals

Status: accepted by the owner on 2026-12-25, including its decisions and documented limitations. Published on `main` as
`810127a`; the authorization for that one push is used and has expired. The first independent review ended with FAIL, the
second one of the corrected version with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

A strategy that permits it can turn a long into a short, or a short into a long, in the consecutive 1× replay
(`docs/consecutive-trades-1.13.md`). A reversal is two ordinary trades in a row: the existing market exit of the open one,
then a new entry decision for the opposite one.

- Permission: `Config` gets one more field at the end, `reversals=False`. It must be a `bool`, and `True` requires
  `consecutive`.
- Intent: `Signal` gets one more field at the end, `reverse=False`. It must be a `bool` and belongs to the content of the
  signal. Without the permission, a signal with `reverse=True` is refused as invalid input. If its ID is already known
  with other content, that conflict is reported first, as for every record.
- An ordinary signal never reverses anything: while a position is open it is skipped as in Task 1.13, with `POSITION_OPEN`
  if it is otherwise valid. Close requests are unchanged. Without a reversal signal nothing changes, also with the permission.

Out of scope: Pine Script, additional entries, partial fills, leverage, another deadline, more gaps.

## Accepting a reversal

A reversal signal is judged once, when it is received. The rules for signals come first (gap and account status, deadline,
final candle). Then the first rule that applies skips it:

| Record | Condition |
|---|---|
| `IGNORED` `FLAT` | no position is open. A pending entry is not affected, and the signal does not enter by itself |
| `IGNORED` `EXIT_PENDING` | an exit is already pending |
| `IGNORED` `BEFORE_ENTRY` | its candle did not end after the millisecond of the entry fill |
| `IGNORED` `OLD_CANDLE` | an earlier signal already reported this final candle or a later one |
| `NO_TRADE` `FLAT_BAR` | the candle has no direction |
| `IGNORED` `SAME_SIDE` | the candle has the direction of the open position |

A skipped reversal has no other effect and is never tried again. If its candle is final, it is used up, as with every
signal. An accepted one becomes the pending exit of the position,
like a close request (Task 1.12): whole position, `order_delay_ms` after `available_at`, first qualifying quote, with
protection, margin monitoring, gaps and funding as before. Its records name the reason `REVERSAL` and the signal as
`reversal_id`; the `event_time` of the `TRIGGER` is the end of the candle. A later stop, target, close request or signal
neither replaces nor cancels it.

## The opposite entry

It is decided when the millisecond of the closing fill closes, after the result, fee and funding of that millisecond are
booked. Nothing is decided while the position is open.

1. If the account is not `HEALTHY`, or the time is after the end of the original candle plus `signal_deadline_ms`, the
   entry is `MISSED` (`UNRESOLVED`, `LATE`). The deadline never starts again.
2. Otherwise it is an ordinary attempt with the next number: a `DECISION` in the closing millisecond at the closing price
   of the original candle, sized from the new cash and `Config.quantity`, with the configured levels of its side. All
   refusals, delays, the lifetime and the recheck are those of Tasks 1.8 and 1.13, except for the quote (see Liquidity).
   As for every signal, the deadline applies to the decision, not to the fill.

Whatever fails after the close, the account stays flat and the signal is used up.

If the account becomes `UNRESOLVED` before the closing fill, the exit follows the existing rules, and the entry is recorded
once as `MISSED` (`UNRESOLVED`).

## Liquidity

Closing a long and opening a short both sell at the bid, and the reverse both buy at the ask. Two fills never use the same
liquidity if one of them belongs to a reversal, or if a fill of a reversal lies between them. The fills of a reversal are
its closing fill and its opposite entry. In detail, a quote is used up for a fill if it is dated in or before the
millisecond of the last fill on its side (bid or ask) that counts:
- for a fill of a reversal, every earlier fill counts;
- for any other fill, every fill up to the last one of a reversal counts, that one included.

It does not matter how much size was left. A used-up quote that is otherwise usable gives an entry `MISSED`
(`OLD_QUOTE`). A pending exit, of any kind, waits for the next quote. A breach finds no quote for a liquidation and freezes the run.
Fills estimated from a repair use no quote. Between ordinary fills without a reversal the rules of Task 1.13 are unchanged.

Since Task 1.15 every earlier fill counts for every fill, also without a reversal (`docs/consumed-liquidity-1.15.md`). This
document describes the version of Task 1.14.

**Journal.** The file format is unchanged. The engine version changes, so earlier run files are refused.

## Acceptance

Unless stated: 10,000 USDT, Day, 2.5% risk, maintenance 0.5%, request 0.10 BTC, step 0.0001, zero fee and allowance, delays
10 and 200. The long opens at 100,000 at 220 with 0.0500 BTC and stop 95,000. The reversal signal comes at 60,010; its
candle ended at 60,000 with close 101,200. Bid 101,200 at 60,210 and another one at 60,400, fresh mark 101,200, short stop
106,200. In parentheses the short: stop 105,000, reversal at 98,800 with asks, long stop 93,800.

| Case | Expected |
|---|---|
| Base case | exit at 60,210, +60, cash 10,060; decision at 60,210 with budget 251.50; entry of 0.0503 BTC at 101,200 (98,800) at 60,420, stop 106,200 (93,800) |
| Fee 0.0005; −1 at 400; −2 effective at 60,000, received at 60,300 | 0.0490 (0.0489) BTC closed, cash 10,052.8706 (10,052.81934); budget 251.321765 (251.3204835); 0.0492 (0.0493) BTC; cash 10,048.38108 (10,048.38392) after the entry |
| First closing quote at 65,000; at 65,001 | decision at 65,000 and entry; `LATE`, flat, cash 10,060 |
| Signal received at 65,000; at 65,001 | exit due 65,200, then `LATE`; `MISSED` `LATE` at once, the position stays |
| `reverse=False` | `POSITION_OPEN`, the position stays |
| Reversal while flat, while an entry is pending, in the closing millisecond | `FLAT`, `FLAT`, `EXIT_PENDING`; no entry, also not later |
| Same direction; second reversal; reversal after a stop trade or a close request | `SAME_SIDE`; `EXIT_PENDING`; the stop or request closes and nothing opens |
| Stop trade or close request after the reversal, before the fill | the reversal stays: one exit at its time, then the entry |
| Opposite side without levels; no fresh mark; stop on the wrong side; no equity left after a late debit | flat; `REJECTED` `NO_LEVELS`, `STALE_MARK`, `LEVELS`, `SIZING` |
| No quote after the closing one; only a quote dated 60,210 but received later; a new one dated 60,211 | `OLD_QUOTE`; `OLD_QUOTE`; filled |
| Reversal expired at 120,005 against a bid of 0.06 BTC; ordinary signal of the next candle at 120,010, due at 120,220; the same with a new bid at 120,100 | `OLD_QUOTE`, flat; filled at the new bid |
| First reversal expired at 120,005, new long at 120,220 at an ask, second reversal at 180,010 while the bid of 120,005 is still current (quote age limit 61,000); new bids of 99,000 at 180,300, 100,000 at 180,420 and at 180,510 | exit at 180,300 at 99,000; entry at 180,510 |
| Second reversal while the quote that opened the first trade is still current on its side | the exit waits |
| Next trade after a reversal close at 120,005, no new bid: close request or stop; breach with `liquidation` | the exit waits; frozen, position kept |
| Ordinary exit and ordinary entry without a reversal, with the permission | as in Task 1.13, also at the same quote |
| Both delays 0 | the entry is due in the closing millisecond and always `MISSED` |
| Breach before the fill or in its millisecond, with and without `liquidation` | frozen, exit pending, `MISSED` `UNRESOLVED`, no entry |
| Closing quote too small; gap start before the fill; payment of −1 effective in the closing millisecond, received in it | `UNRESOLVED`, no entry. In the last case flat |
| The same payment, received while entry 2 is pending; after it | no entry, `MISSED`; position 2 frozen with its protection |
| Two reversals in a row | three trades, never two positions; each sized from the last cash |

Also required:
- mirrored cases for the other side;
- redelivery of every record, and reopening after every call, give the uninterrupted result, also after an abrupt exit at
  every storage boundary of the closing call, of a call between closing and opening, and of the opening call;
- all 507 existing tests pass unchanged.

## Results

Python 3.12.10.

- **Tests**: 527 pass in a clean copy: the 507 existing ones unchanged and 20 new. Full discovery keeps the same 602
  failure entries of the experimental replay.
- **Separate checks by Claude, not part of the repository**, on 6,140 random streams with 20,620 fills:
  - the reference was the engine of `225e44a`. An accepted reversal was a close request there, and after the closing
    millisecond that engine was asked for an ordinary decision on the same candle; the deadline and the liquidity rule
    were applied from outside. Ledger, cash, fees, funding, status, protection, pending exit and the complete trace were
    equal, apart from the names in the records of a reversal;
  - 5,139 reversals were accepted, and 4,618 of them closed the position. 484 opposite entries filled, 234 long and 250
    short. The others were refused, missed or expired as expected, or the account froze. 3,500 reversal signals were
    skipped, each with the expected reason;
  - no quote served two fills with a fill of a reversal among or between them. After a reversal there were 3,151 ordinary
    entries and 991 ordinary exits and liquidations. Positions never overlapped, and every opposite entry was sized with
    2.5% of the new cash;
  - redelivery of every record, and 176 streams with reopening after every call, gave the uninterrupted result. Without
    the reversal signals the streams gave the result of `225e44a`, also with the option on.
- **Corrections** (both of the two allowed): the specification had stated the liquidity rule too narrowly. First, Claude
  found before the review that an ordinary entry after an expired reversal could fill at the closing quote, also with
  default settings. Then the first independent review found the same for later exits and liquidations.
- **First independent review** (fresh Critical session, read-only): FAIL on 2026-12-25, with two blocking findings about
  that rule. It also found that a missing permission hid the conflict of a known ID, and two imprecise passages in this
  document. Claude reproduced the findings about the engine. All five were corrected.
- **Second independent review** (fresh Critical session, read-only) of the corrected version: PASS on
  2026-12-25. It matched 2,928 orders of simultaneous records, 6,746 timings, 864 sizing cases, 720 payments and all 49
  ordered pairs of fills on one quote side with its own results. Without a reversal signal 8,526 calls matched `225e44a`.
  Its sandbox blocked 84 tests that need real files; they pass in a clean copy outside it.
  - Five minor findings, all about sentences in this document and in `PROJECT_STATE.md`. Claude reproduced them and
    corrected the sentences afterwards without another review. The engine was right and was not changed.
- **Known test gaps**: 47 wrong versions that no test notices: 38 named by the second review, eight by the first one that still
  apply, and one found by Claude. The engine is right in all of them. No tests were added, because the owner wants such
  gaps to be reported separately.
  - Permission and candles: the permission not checked while flat, while an exit is pending or outside consecutive runs, or
    checked before the conflict with a known record of another kind; a candle that ends exactly at the entry fill, compared
    with the decision, or overlapping a gap; a forming candle counted as reported; older candles accepted; the candle of a
    reversal used again; a reversal cancelled by a newer candle or accepted while a target is pending; `BEFORE_ENTRY`
    before `EXIT_PENDING`.
  - Records: changed `reversal_id`, run name in the exit ID, or event time; several or no `MISSED` records at a freeze.
  - Time: the deadline fixed at 5,000 ms at receipt or after the close; the exit delay fixed, or zero turned into one; the
    processing delay fixed; no entry with a deadline of zero, or at the exact end of the lifetime; the entry due at once
    without an order delay; an expired reversal kept.
  - Entry: no refusal with negative cash; the order lost at the full requested size; a derived stop or the target dropped;
    the funding total of the closed trade kept.
  - Liquidity: the date of the quote instead of the time of the fill; a fill at time zero ignored; earlier liquidations,
    targets, requests or stops not remembered, or only the own side; a new reversal exit judged as an ordinary one; nothing
    remembered after a repaired gap; used-up quotes accepted for frozen exits, for targets, or judged by size first; every
    later liquidation blocked; the rule applied to ordinary liquidations without a reversal; a closing quote from before
    the signal dropped.

## Limits

- Between ordinary fills without a reversal the rules of Task 1.13 stay: an ordinary opposite signal can still fill at the
  quote that closed the last position, if it is not older than `quote_age_ms`, so more than its size can be traded. The
  same holds for later ordinary exits and simulated liquidations. Task 1.15 corrects this.
- A quote dated after a fill counts as new liquidity, also if it repeats the price and size of the old one.
- The opposite entry is not checked in advance. If it can never succeed, for example without levels for its side, the
  position is closed all the same.
- The deadline applies to the decision. The opposite fill follows after the delays and can be later than the deadline.
- The closing order of an accepted reversal cannot be cancelled. While it waits for a quote, later signals are skipped. The
  opposite entry follows the usual rules, so a gap before its fill ends it (`GAP`) without freezing the flat account.
- Run files of earlier versions are refused, because the engine version changes.
