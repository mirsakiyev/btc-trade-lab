# Task 1.9 — Margin monitoring of the open position

Status: implemented and verified for the scope below; waits for the owner's acceptance. The first two
independent reviews ended with FAIL. Their findings were corrected, and the final review ended with
PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

With the `PreTrade` option (`docs/replay-pre-trade-1.8.md`), a run also follows the isolated margin of
its open position, from the entry fill until it is flat. It reuses `margin_state`
(`docs/isolated-margin-1.6.md`) and adds no formula. If the buffer is zero or negative, the run freezes.

- The rules of Tasks 1.3, 1.4 and 1.8 stay in force. Without the option nothing changes.
- Still synthetic, always 1×, one entry, one position and one gap.

Out of scope: a liquidation fill, fee or price, leverage, maintenance tiers, margin-based exits, data
feeds.

## Values

| Argument of `margin_state` | Value |
|---|---|
| `side`, `quantity`, `entry` | the open position in the ledger, with its actual fill price |
| `mark` | the current mark |
| `leverage`, `maintenance_rate` | 1, and the rate of `PreTrade` |
| `settled_funding` | the signed funding that the ledger has posted for this position, each payment once |

Unused cash, fees and allowances are not counted. An error of `margin_state` is raised unchanged, and
the failed call changes nothing.

## Checks

1. A millisecond is checked when it closes, if a mark became current in it or a payment posts in it
   while the position is open. The check comes after a repair outcome and an entry fill, and before an
   exit can fill. Payments that `conclude` releases get a check of their own, so its millisecond can
   have two records.
2. Marks keep the rules of Task 1.8: the newest event time counts, and a gap clears them. A mark dated
   at or after the gap end is checked at once, also before the repair.
3. A check uses the last mark that was current in the millisecond, also if a gap start in the same
   millisecond has just cleared it. Its age must be 0 to `quote_age_ms`. Otherwise the check is
   recorded as `NO_MARK` or `STALE_MARK` and the run goes on. The next eligible mark covers all
   funding posted so far. A trade, quote or candle never replaces a mark, and a mark never triggers a
   stop or target.
4. A payment that a repair posts before its estimated exit is recorded as `NO_MARK`: there was no mark
   inside the gap.
5. An account that is already `UNRESOLVED` for another reason is still checked while its position is
   open. Nothing is checked after the position is flat.

**Unknown order.** Within one millisecond the order of marks, payments and an exit is unknown. The run
freezes if any possible order would bring the buffer to zero or below. The check therefore compares:
- every mark that was current during the millisecond, including the one that was current when it
  began, if its age is within the limit. An `advance` to the same time does not change this. In the
  millisecond of the entry only the newest mark counts, because the entry check already used it in
  place of the others;
- the lowest funding total that a possible order gives. Payments held for a repair or for `conclude`,
  also those received in that millisecond, count by effective time, debits first if these are equal.
  All others received in the millisecond can post in any order, whatever their effective times, so
  their credits count last. This also holds for the second check of `conclude`, although the ledger
  has posted these others before the held ones. Only the check assumes this order. The ledger posts
  as before, held payments by effective time and then by source ID.

If an exit can fill, a payment effective in this same millisecond posts only if the run freezes. It
counts for the breach. A passed check does not show it and is not made for it alone, and the exit
excludes it as before.

If a due exit cannot fill anyway (blocked, quote too small, or uncertain after a gap), that outcome is
decided first, as before. A payment that it makes uncertain is not posted and not counted. In the
trace, the `MARGIN` record still stands before payments that a repair has posted in this millisecond,
and so before the record of that outcome.

## Breach

1. The payments of that millisecond are posted as usual. Then the account becomes `UNRESOLVED`
   (`MARGIN`). A payment that still waits for a repair is not posted and can become uncertain (see 5).
2. Position, protection, a pending exit and all ledger postings stay as they are. No exit fills in that
   millisecond or later. There is no liquidation fill, fee or cash movement.
3. The breach is recorded once, and the position is not checked again.
4. From that millisecond on, a liquidation could have closed the position. It is therefore a first
   possible exit under the funding rules of Task 1.3, also with an exit pending: a payment effective
   earlier still posts once, a payment effective at or after it is `UNCERTAIN` unless it was already
   posted.
5. Before a repair, the position may already have been closed inside the gap. A breach freezes the run
   anyway. If the repair then shows an exit, it is not booked but recorded as `EXIT_BLOCKED`, and
   payments from its minute on are uncertain, as in any frozen account. There is no such record if an
   exit was already possible by then, for example after a breach before the gap or an unrepaired
   `conclude`. After a quiet repair, which then adds no `REPAIRED` record, the waiting payments
   effective before the breach post.

## Trace

Each check adds one `MARGIN` record. It stands before an exit fill and before the payments that post
with it. For the second check of `conclude` these are the released payments.

| Field | Meaning |
|---|---|
| `result` | `SAFE`, `BREACH`, `NO_MARK` or `STALE_MARK` |
| `side`, `quantity`, `entry` | the position; the quantity is positive |
| `mark`, `mark_id`, `mark_time` | price, ID and event time of the mark; `None` without one |
| `funding` | the funding total |
| `equity`, `maintenance`, `buffer` | from `margin_state`; `None` if the check was unavailable |

`SAFE` shows the last mark and the total after all payments that post. `BREACH` shows the combination
with the lowest buffer as reported by `margin_state` (50 significant digits), and of equal ones the
first mark. The `UNRESOLVED` record follows after the postings and names the `mark_id`.

## Journal

The monitoring state is rebuilt by replay and covered by the digest. The file format is unchanged. The
engine version changes, so earlier run files are refused.

## Acceptance

Unless stated: 10,000 USDT, Day, 2.5% risk, maintenance 0.5%, zero fees and allowances, mark 100,000 at
5, signal at 10, short 0.10 BTC filled at 100,000 at 220, stop 102,000, no last trade. Times are both
event and receipt.

| Case | Expected |
|---|---|
| Mark 199,000 at 300 | `SAFE`: equity 100, maintenance 99.50, buffer 0.50 |
| Then −0.50 at 310 | posted once, cash 9,999.50; `BREACH` with funding −0.50 and buffer 0; frozen with −0.10 BTC and the stop |
| Same with −0.49 | `SAFE`, buffer 0.01 |
| Only mark 200,000 at 300 | `BREACH`: equity 0, maintenance 100, buffer −100; cash 10,000 |
| Mark 199,000 at 300, +1 at 310, mark 199,010 at 320 | `SAFE` with 1.50 and 0.495; without the credit the last one is a `BREACH` with −0.505 |
| Long 0.10 BTC, stop 98,000, mark 100,000 at 300, −9,950 at 310 | `BREACH`, buffer 0, cash 50; with −9,949.99 `SAFE`, 0.01 |
| Request 0.05, short filled at 100,500, mark 200,000 | `BREACH`, buffer 0: the actual fill price counts. 199,999.99 is `SAFE` with 0.0005025 |
| Mark 199,000 at 300, −0.50 at 550 | age 250: `BREACH` |
| Same, −0.50 at 551, mark 199,000 at 552 | `STALE_MARK`, still healthy with 9,999.50; then `BREACH` |
| Trade 102,000 at 250, mark 200,000 at 300, ask 102,000 at 450 | `BREACH`; the pending exit stays and never fills |
| Exit due at 450 with an ask, and mark 200,000 at 450, in either stream order | no exit fill, `BREACH` |
| Exit due at 450 with an ask, mark 199,000 at 440, −0.50 effective 445 received at 450 | posted, no exit fill, `BREACH` |
| Mark 199,000 at 300; −0.50 and mark 150,000 at 310, in either order | `BREACH` with mark 199,000 |
| +1 and mark 199,010 at 300, in either order | posted, `BREACH` with −0.505 |
| Mark 199,000 at 300; −0.50 and +1 received at 310, in either order, the credit effective at 310 or 305 | both posted, cash 10,000.50, `BREACH` with funding −0.50 |
| Mark 199,000 after a gap; +1 effective 80,000 and −0.50 effective 90,000, both released by a quiet repair | `SAFE`, buffer 1.00. With the two effective times exchanged `BREACH` with −0.50 |
| Mark 200,000 at 218; mark 100,000 dated 219 received at 220; trade 102,000 at 250, ask 102,000 at 450 | `SAFE` at 220 with mark 100,000, buffer 9,950; exit at 102,000, cash 9,800 |
| Exit due at 450 with an ask, mark 199,000 at 440, −0.49 effective and received at 450 | no check at 450, exit at 102,000, the payment is `EXCLUDED` as before, cash 9,800. With −0.50 no exit fill, posted, `BREACH` |
| Same, but −0.25 posted at 445, then −0.24 and a new mark 199,000 at 450 | `SAFE` at 450 with funding −0.25 and buffer 0.25; exit at 102,000 |
| Mark 199,000 at 300; gap start at 310, and −0.50 effective 309 received at 310, in either order | posted, `BREACH` with mark 199,000 |
| Exit due at 450 with an ask for only 0.09 BTC, mark 199,000 at 440, −0.50 effective and received at 450 | `UNRESOLVED` (`SIZE`) as before; the payment is `UNCERTAIN` and causes no check; cash 10,000 |
| `conclude` posts −0.50 in a millisecond in which a better mark replaced 199,000 | first `SAFE` with the better mark, then `BREACH` with mark 199,000, also after an `advance` to the same time |
| Exit triggered at 119,980; gap [119,990, 120,000) with −0.50 held; mark 199,000 at 120,001; +1 effective 119,989 received at 120,100, then `conclude` at 120,100; +2 effective 120,100 received at 120,101 | `SAFE` with funding 1, then `BREACH` with −0.50, also after an `advance` to the same time; the +2 is `UNCERTAIN`; cash 10,000.50 |
| After a breach at 310: −1 effective 309, −1 effective 310, received at 320 | the first posts once, the second is `UNCERTAIN`; no further `MARGIN` record |
| Exit filled at 450; mark 200,000 at 451; −0.50 effective 440 received at 460 | flat; the payment posts; no `MARGIN` record after the exit |
| Gap [60,000, 120,000), −0.50 effective 90,000, mark 199,000 at 120,001, quiet repair at 120,002 | `SAFE` at 120,001; the payment posts at the repair, `BREACH`. Without that mark `NO_MARK`, healthy |
| Same gap and payment, mark 200,000 at 120,001 | `BREACH`. A repair that touches the stop books no exit: `EXIT_BLOCKED`, the payment is uncertain. After a quiet repair it posts |
| Gap [60,000, 180,000), −0.50 effective 90,000, repair that touches the stop in the second minute | posted, `NO_MARK`, exit booked at 102,000 |

**Stops and marks (closes Task 1.8).** 0.0625 BTC filled at 100,000 with stop 96,000 (short: 104,000).
Marks beyond the stop, before and after a quietly repaired gap, cause no trigger, no pending exit and
no exit fill. A last trade at the stop then triggers it, and the next eligible bid (ask) at the stop
closes the position once: flat at 9,750.

Also required:
- mirrored long cases, with debits large enough to reach the maintenance margin;
- reopening and redelivery after every call, and an abrupt exit at every storage boundary of the
  breaching call, give the uninterrupted result; another engine version is refused;
- `margin_state` is never called without `PreTrade`;
- all 357 existing tests pass unchanged.

## Results

Python 3.12.10.

- **Tests**: 53 new tests pass. The 357 earlier tests pass unchanged, and full discovery keeps the
  same 602 failure entries of the experimental replay.
- **Separate checks of the final engine, not part of the repository**:
  - 13,300 random and directed streams matched a reference: exact fractions over every possible order
    of a millisecond for the margin, and the engine of `bdad340` for everything else. In 5,000 more
    streams around one repair, the outcome was the one that a brute-force order of the postings gives;
  - without the option, 4,400 random streams gave the same results, errors, trace and state as the
    engine of `bdad340` after every call. With it, 4,400 streams differed only by the added `MARGIN`
    records until a breach;
  - in 12,613 streams with a gap and a breach after it, the payments effective before the breach
    posted exactly when they post in the engine of `bdad340`, and no later one posted;
  - 1,096 reopenings with redelivery and 270 abrupt process exits led to the uninterrupted result.
- **Corrections**: three runs.
  - The first, before any review, fixed three deviations that Claude had found: a due exit that cannot
    fill (its uncertain payment was counted), a gap start in the millisecond of a payment (the mark
    current until then was ignored), and `advance(t)` before `conclude(t)` (a replaced mark was
    forgotten).
  - The second and third followed the first two reviews. The third exceeds the usual limit of two and
    was authorized by the owner on 2026-12-24.
- **Independent reviews** (fresh Critical sessions, read-only). The first two verdicts were FAIL and
  stay as recorded:
  - The first found that payments received in one millisecond were compared by effective time, although
    the ledger posts them as received; that a mark which the entry check had already replaced could
    freeze the new position; that a passed check could show a payment that the exit then excludes; and
    that the second record of `conclude` stood after the postings. Two sentences under Limits were
    wrong.
  - The second found that an ordinary credit received in the millisecond of `conclude` hid the breach
    of a held debit, so that a later payment was booked (cash 10,002.50 instead of 10,000.50). The
    tests also missed five wrong variants, and two sentences under Limits were inaccurate. The engine
    was corrected, tests for the five variants were added, and both sentences were reworded.
  - The final review, of the version after the third correction, ended with PASS. It found no violated
    requirement, wrong booking or wrong freeze, in 5,742 cases with 1,755,000 possible orders and in
    13,224 stream permutations of its own. It named one important gap in the tests (see below) and four
    minor points where this document did not match the engine in detail. The document was adapted to
    the engine afterwards, without another review. Code and tests are the reviewed ones.
  - Its sandbox could not run the 76 tests that need real files. All 410 tests passed in a clean copy
    outside the sandbox.
- **Open: eight wrong variants that the tests do not notice.** The final review named them, and Claude
  confirmed each one. The engine gives the expected result in all eight cases, long and short, and the
  separate checks notice every variant. No further correction was authorized, so tests are missing for:
  1. a breach that replaces an earlier first possible exit;
  2. a crossing after a breach, if the gap start counts instead of the crossing minute;
  3. a crossing after a breach that replaces an exit pending since before the gap;
  4. a `conclude` after a breach that ignores the missing repair;
  5. an ordinary debit that is ignored because a repair posts another debit in the same millisecond;
  6. a debit effective at the exit time that is not added to another debit of the same millisecond;
  7. payments released by `conclude` with the same effective time, if they count by source ID;
  8. a payment in the crossing minute that prevents the estimated exit, if this drops the current mark.

  The first seven would change a booking or whether an exit fills, the last one only the check.

## Limits

- A breach is a synthetic flag, not a liquidation. Real rules, tiers, prices and fees differ, and the
  true outcome of the position stays unknown.
- Only received marks are checked. A breach between two marks, inside a gap or while the mark is
  missing or too old goes unnoticed until the next eligible mark.
- A mark received after the position is flat is not checked, even if it is dated before the exit.
- A payment counts from the millisecond in which it posts, not from its effective time. Earlier checks
  are not repeated.
- The result can depend on when evidence arrives. A repair that shows an exit books it if it arrives
  before an adverse mark or in the same millisecond, but not after it.
- Without funding, a 1× long never reaches the maintenance margin. A 1× short reaches it when the mark
  is at or above 2 × entry / (1 + maintenance rate). For an entry at 100,000 that is about 199,005 with
  a rate of 0.5%, but about 105,263 with 90%. Funding debits can bring both to it at other marks.
- `margin_state` accepts only funding totals below 10^19 USDT in size. With a fresh mark, a check calls
  it with the lowest total and, if there is no breach, with the recorded total. If one of them is out of
  range, its error is raised and the call changes nothing. A larger total that is only reached in
  between causes no error. It is above the lowest total, so it cannot hide a breach. Without a fresh
  mark nothing is calculated: such payments post, the check is recorded as `STALE_MARK` or `NO_MARK`,
  and the next check with a fresh mark raises the error if the total is still out of range.
- A run frozen by a breach stays frozen. There is no manual resolution, so payments effective from the
  breach on stay uncertain unless they were already posted.
