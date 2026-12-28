# Task 1.9 — Margin monitoring of the open position

Status: accepted by the owner on 2026-12-24, including the corrected decisions and all documented
limitations. Published on `main` as `09639d0` and `2f61634`. The first two independent reviews ended with
FAIL and the third with PASS. A check that the owner requested afterwards found a wrong funding rule. The
reviews of the next two corrections, the fourth and the fifth, ended with FAIL, and the sixth with PASS (see
Results). Project-authored specification; all values are synthetic.

## Purpose and scope

With the `PreTrade` option (`docs/replay-pre-trade-1.8.md`), a run also follows the isolated margin of
its open position, from the entry fill until it is flat. It reuses `margin_state`
(`docs/isolated-margin-1.6.md`). If the buffer is zero or negative, the run freezes. The run repeats the
formula of the buffer in one place, without rounding, to decide which payments a breach needs (see
Breach 1).

- The rules of Tasks 1.3, 1.4 and 1.8 stay in force. Without the option nothing changes.
- Still synthetic, always 1×, one entry, one position and one gap.
- Task 1.10 (`docs/simulated-liquidation-1.10.md`) adds a separate option that closes the position after a
  definite breach.
- Task 1.11 (`docs/margin-monitoring-1.11.md`) corrects which marks a check covers. Where this document differs,
  Task 1.11 applies.

Out of scope: a liquidation fill, fee or price, leverage, maintenance tiers, margin-based exits, data
feeds.

## Values

| Argument of `margin_state` | Value |
|---|---|
| `side`, `quantity`, `entry` | the open position in the ledger, with its actual fill price |
| `mark` | the current mark |
| `leverage`, `maintenance_rate` | 1, and the rate of `PreTrade` |
| `settled_funding` | the signed funding that the ledger has posted for this position, each payment once. To find a possible breach, a check also assumes payments of its millisecond (see Unknown order). Assuming a payment does not post it: that is decided separately (see Breach 1) |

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
   millisecond has just cleared it. Its age must be 0 to `quote_age_ms`, or since Task 1.33A
   (`docs/mark-freshness-1.33a.md`) to `mark_age_ms` if that is set. Otherwise the check is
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

These orders are assumed only to find a possible breach. Whether a payment posts is decided separately
(see Breach 1).

If an exit can fill, a payment effective in this same millisecond is uncertain under the rules of Task
1.3 and never posts. A debit is still assumed for the check, because it could come before the exit. A
passed check does not show it and is not recorded for it alone, and the exit excludes it as before.

If a due exit cannot fill anyway (blocked, quote too small, or uncertain after a gap), that outcome is
decided first, as before. A payment that it makes uncertain is not posted and not counted. In the
trace, the `MARGIN` record still stands before payments that a repair has posted in this millisecond,
and so before the record of that outcome.

## Breach

1. The freeze does not make a payment eligible. A payment of the breaching millisecond is judged by
   what is known about the position at its own effective time:
   - Effective before this millisecond: the rules of Task 1.3 decide as usual. It posts once, unless an
     exit was already possible by then or it still waits for a repair (see 5). A payment effective
     before the entry (`NOT_HELD`) or in its millisecond (`FILL_TIME`) never posts.
   - Effective in this millisecond: it posts only if the position was held in every possible order. So
     no exit could fill in this millisecond, and no possible order reaches zero without this payment.
     Otherwise the payment could come after an exit or after the breach. It is `UNCERTAIN` and stays
     unposted, also if the breach was found only by assuming it. This is decided with exact values for
     every mark of the check, not with the reported buffer.

   A credit effective in this millisecond therefore never posts. Of two debits effective in it that are
   each large enough alone, neither posts: the later one came after the breach, but it is unknown which
   one that is. Then the account becomes `UNRESOLVED` (`MARGIN`).
2. Position, protection, a pending exit and all ledger postings stay as they are. No exit fills in that
   millisecond or later. There is no liquidation fill, fee or cash movement.
3. The breach is recorded once, and the position is not checked again.
4. From that millisecond on, a liquidation could have closed the position. It therefore counts as a
   possible exit under the funding rules of Task 1.3, also with an exit pending. An earlier possible
   exit stays the first one. A payment received later still posts once if it was effective after the
   millisecond of the entry and before the first possible exit. It is `UNCERTAIN` if it was effective at
   that exit or after it.
5. Before a repair, the position may already have been closed inside the gap. A breach freezes the run
   anyway. If the repair then shows an exit, it is not booked but recorded as `EXIT_BLOCKED`, and
   payments from its minute on are uncertain, as in any frozen account. There is no such record if an
   exit was already possible by then, for example after a breach before the gap or an unrepaired
   `conclude`. After a quiet repair, which then adds no `REPAIRED` record, the waiting payments
   effective before the breach post.

## Trace

Each check adds one `MARGIN` record. The only exception is a passed check in a millisecond in which an
exit can fill, if only debits effective in it caused the check. The record stands before an exit fill and
before the payments that post with it. For the second check of `conclude` these are the released
payments.

| Field | Meaning |
|---|---|
| `result` | `SAFE`, `BREACH`, `NO_MARK` or `STALE_MARK` |
| `side`, `quantity`, `entry` | the position; the quantity is positive |
| `mark`, `mark_id`, `mark_time` | price, ID and event time of the mark; `None` without one |
| `assumed_funding` | the funding total that the check used, and that `equity` and `buffer` include |
| `confirmed_funding` | the funding total that the ledger has posted for the position after the payments of this check |
| `equity`, `maintenance`, `buffer` | from `margin_state`; `None` if the check was unavailable |

`SAFE` shows the last mark and the total after all payments that post. `BREACH` shows the combination
with the lowest buffer as reported by `margin_state` (50 significant digits), and of equal ones the
first mark. Its `assumed_funding` can be below `confirmed_funding`: it can include a debit that is not
posted, and leave out a posted payment that comes later in the assumed order. `equity` and `buffer` then
describe this order, not the ledger. That alone does not mean that the breach needs the assumption. The
buffer can also be at or below zero without it, but the record shows only the lowest one. All other
results show the same value in both fields.

The reported values choose only the mark that a `BREACH` record names. Whether the run freezes and which
payments post is decided with exact values.

The `UNRESOLVED` record follows after the postings and names the `mark_id`. The payments that the breach
leaves uncertain come after it, each as `EXCLUDED` with the breaching millisecond as the first possible
exit.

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
| Then −0.50 at 310 | posted once, cash 9,999.50; `BREACH` with −0.50 assumed and confirmed, buffer 0; frozen with −0.10 BTC and the stop |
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
| +1 and mark 199,010 at 300, in either order | `BREACH` with −0.505. The credit is `UNCERTAIN`, cash 10,000, also if received at 301. Effective at 299 it posts |
| Mark 199,000 at 300; −0.50 and +1 received at 310, in either order, the credit effective at 305 | both posted, cash 10,000.50; `BREACH` with −0.50 assumed and +0.50 confirmed. Effective at 310 the credit is `UNCERTAIN`, cash 9,999.50 |
| Mark 199,000 after a gap; +1 effective 80,000 and −0.50 effective 90,000, both released by a quiet repair | `SAFE`, buffer 1.00. With the two effective times exchanged `BREACH` with −0.50 |
| Mark 200,000 at 218; mark 100,000 dated 219 received at 220; trade 102,000 at 250, ask 102,000 at 450 | `SAFE` at 220 with mark 100,000, buffer 9,950; exit at 102,000, cash 9,800 |
| Exit due at 450 with an ask, mark 199,000 at 440, −0.49 effective and received at 450 | the check at 450 passes and is not recorded; exit at 102,000, the payment is `EXCLUDED` as before, cash 9,800. With −0.50 `BREACH` with −0.50 assumed and 0 confirmed: no exit fill, the exit stays pending, the payment is `UNCERTAIN`, cash 10,000 |
| Same with −0.50, but no usable ask at 450 (none, withdrawn or stale) | posted, `BREACH`, cash 9,999.50: no exit could fill |
| Same with an ask, −0.25 effective 449 and −0.25 effective 450, both received at 450 | `BREACH` with −0.50 assumed and −0.25 confirmed; no exit fill; cash 9,999.75 |
| Trade 102,000 at 300, mark 199,000 at 490, ask 102,000 at 500; −0.50 effective and received at 499, or at 500, or −0.49 at 500 | 9,999.50, posted and frozen; 10,000, `UNCERTAIN` and frozen, exit pending; 9,800, `UNCERTAIN`, exit filled once |
| Mark 200,000 at 500; −0.10 or +0.10 effective 500, received at 500 or 501, with or without an exit due at 500 | `BREACH`; `UNCERTAIN`, cash 10,000. Effective 499 it posts |
| Mark 199,000 at 490, no exit due; −0.30 and −0.30 at 500 | both posted, cash 9,999.40: the breach needs both |
| Same with −0.50 and −0.10 | only the −0.50 posts, cash 9,999.50 |
| Same with −0.50 and −0.50 | neither posts, cash 10,000; −1.00 assumed, 0 confirmed |
| Exit due at 450 with an ask, mark 199,000 at 440, −0.25 posted at 445; then −0.24 and a new mark 199,000 at 450 | `SAFE` at 450 with funding −0.25 and buffer 0.25; exit at 102,000; the −0.24 is `UNCERTAIN`; cash 9,799.75 |
| Credits of 6 × 10^18 at 400 and 4 × 10^18 at 401; mark 200,000 and a debit of 9,999,999,999,999,999,999 at 500, without or with an exit that can fill at 500 | `BREACH` with 1 assumed, buffer −99. Without the exit the debit posts, cash 10,001. With it the debit is `UNCERTAIN` and the exit stays pending |
| Long 0.050000000000000001 BTC, mark 99,999.99999999999800000000000000004 at 490, −4,975 at 499, −2,000 at 500, no exit due | `SAFE` at 499 with buffer 3.98 × 10^-47. Then `BREACH` with buffer −2,000; both debits post, cash 3,025 |
| Two marks and a debit in one millisecond, no exit due. Both marks report the same buffer, but without the debit the exact buffer is above zero for one of them and not for the other | `BREACH`; the debit is `UNCERTAIN`, in either order of the marks |
| Mark 199,000 at 300; gap start at 310, and −0.50 effective 309 received at 310, in either order | posted, `BREACH` with mark 199,000 |
| Exit due at 450 with an ask for only 0.09 BTC, mark 199,000 at 440, −0.50 effective and received at 450 | `UNRESOLVED` (`SIZE`) as before; the payment is `UNCERTAIN` and causes no check; cash 10,000 |
| `conclude` posts −0.50 in a millisecond in which a better mark replaced 199,000 | first `SAFE` with the better mark, then `BREACH` with mark 199,000, also after an `advance` to the same time |
| Exit triggered at 119,980; gap [119,990, 120,000) with −0.50 held; mark 199,000 at 120,001; +1 effective 119,989 received at 120,100, then `conclude` at 120,100; +2 effective 120,100 received at 120,101 | `SAFE` with funding 1, then `BREACH` with −0.50 assumed and +0.50 confirmed, also after an `advance` to the same time; the +2 is `UNCERTAIN`; cash 10,000.50 |
| Same gap with −0.50 held; mark 199,000 at 120,001; −0.10 effective and received at 120,100, then `conclude` at 120,100 | `BREACH` with −0.60 assumed and −0.50 confirmed; the −0.10 is `UNCERTAIN`; cash 9,999.50 |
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

- **Tests**: 84 new tests pass. The 357 earlier tests pass unchanged, and full discovery keeps the
  same 602 failure entries of the experimental replay.
- **Separate checks of the corrected engine, not part of the repository**:
  - 15,700 random and directed streams matched a reference that goes through every possible order of a
    millisecond, in exact fractions. 2,700 of them have funding totals around 10^19, and 4,000 have
    exact buffers next to zero. From the orders it decides whether the run freezes and which payments
    effective in the breaching millisecond are uncertain. For everything else it uses the engine of
    `bdad340`. In 2,000 more streams around one repair, the outcome was the one that a brute-force order
    of the postings gives;
  - in 15,226 cases, one or two marks put the exact buffer without a debit exactly at zero, or one unit
    in the last of the 34 digits of the mark price above or below it. The debit posted exactly when
    fractions say that the breach needs it. In 6,257 cases, 50 digits do not show the sign. 27 more
    cases with other maintenance rates, reduced quantities and a rest of 10^-62 were also right;
  - in 12,100 streams, all checks, freezes, exits and errors were those of `09639d0`, the version before
    the last three corrections. The only difference: 5,407 payments effective in the breaching
    millisecond, which that version posted, are now uncertain;
  - without the option, 2,000 random streams gave the same results, errors, trace and state as the
    engine of `bdad340` after every call. With it, 2,000 streams differed only by the added `MARGIN`
    records until a breach;
  - in 3,000 streams with a gap and a breach after it, the payments effective before the breach
    posted exactly when they post in the engine of `bdad340`, and no later one posted;
  - 9,567 reopenings with redelivery and 414 abrupt process exits led to the uninterrupted result;
  - of 168 wrong versions of the changed code, the tests notice 160. Four of the others behave the same.
    One suppresses the range error of `margin_state` and books wrongly only if the mark price is extreme
    as well. The last three change the new expression: a maintenance rate fixed at 0.5%, the requested
    instead of the filled quantity, and 60 digits instead of exact values. No test covers them, but the
    engine is right in these cases (see the sixth review).
- **Corrections**: six runs. The usual limit is two. The owner authorized the last four on 2026-12-24.
  - The first, before any review, fixed three deviations that Claude had found: a due exit that cannot
    fill (its uncertain payment was counted), a gap start in the millisecond of a payment (the mark
    current until then was ignored), and `advance(t)` before `conclude(t)` (a replaced mark was
    forgotten).
  - The second and third followed the first two reviews.
  - The fourth followed the defect described next.
  - The fifth followed the fourth review. To judge a payment of the breaching millisecond, the engine
    added the difference in funding to the lowest reported buffer and no longer called `margin_state`
    again.
  - The sixth followed the fifth review. The engine now uses the exact lowest buffer for this.
- **Defect found after the third review**, in the version committed as `09639d0`. The owner had asked
  for a check of three rules of this document. A payment effective at the exact time of a due exit was
  posted only because its own assumed breach had prevented that exit. In the same way, payments
  effective in the breaching millisecond were posted if a mark alone caused the breach. For example, a
  debit of 0.50 at the time of a due exit left 9,999.50 instead of 10,000. The freeze itself was right.
  - The mistake was in this document: three acceptance rows and five tests required the wrong posting.
    The reference of the separate checks followed the same rule, so these checks could not show it.
    None of the three reviews reported it.
  - The rule, the three rows, the five tests and the reference were corrected. The record shows
    `assumed_funding` and `confirmed_funding` instead of one funding total.
- **Independent reviews** (fresh Critical sessions, read-only). Their verdicts stay as recorded.
  - The first, FAIL, found that payments received in one millisecond were compared by effective time,
    although the ledger posts them as received; that a mark which the entry check had already replaced
    could freeze the new position; that a passed check could show a payment that the exit then
    excludes; and that the second record of `conclude` stood after the postings. Two sentences under
    Limits were wrong.
  - The second, FAIL, found that an ordinary credit received in the millisecond of `conclude` hid the
    breach of a held debit, so that a later payment was booked (cash 10,002.50 instead of 10,000.50).
    The tests also missed five wrong variants, and two sentences under Limits were inaccurate. The
    engine was corrected, tests for the five variants were added, and both sentences were reworded.
  - The third, PASS, covered the version after the third correction. It found no violated requirement,
    wrong booking or wrong freeze, in 5,742 cases with 1,755,000 possible orders and in 13,224 stream
    permutations of its own. It did not report the defect above. It named four minor points where this
    document did not match the engine in detail, which were adapted without another review, and eight
    wrong variants that the tests did not notice (see below). Its sandbox could not run the 76 tests
    that need real files; they passed in a clean copy outside it.
  - The fourth, FAIL, covered the version after the fourth correction. It confirmed the new funding rule
    in 3,376 streams with 1,143,302 possible orders of its own and found no wrong booking. Its findings
    were corrected afterwards with the owner's authorization:
    - Blocking: a check could fail where `09639d0` recorded the breach. To judge a payment of the
      breaching millisecond, the engine called `margin_state` with the total without that payment. If
      this total was 10^19 USDT or more in size, an error was raised, no breach was recorded, and every
      later call failed too. Nothing was booked. Example: credits of 6 × 10^18 and 4 × 10^18, then mark
      200,000 and a debit of 9,999,999,999,999,999,999 in one millisecond. Two tests, with and without
      an exit that can fill, fail with that version and pass now.
    - Important: seven more wrong variants passed all tests. Three would have changed a booking or an
      exit. The engine already gave the expected result in these cases, and tests were added (numbers 3
      to 9 below).
    - Minor: the text on hypothetical breaches under Trace was too strong. The acceptance row that
      started with "Same, but" followed the wrong row. Some sentences on earlier payments and on a debit
      at the time of a due exit needed a more exact wording. All were reworded.

    Claude reproduced the first two findings. Its sandbox blocked 77 tests that need real files; they
    pass in a clean copy outside it.
  - The fifth, FAIL, covered the version after the fifth correction. It confirmed both extreme cases. In
    912 boundary cases, freezes, exits and errors were those of `09639d0`. In 3,900 streams with 371,492
    possible orders of its own, the bookings were as expected. Its findings were corrected afterwards with
    the owner's authorization:
    - Blocking: a necessary debit could stay unposted although no exit was possible. The engine added
      the difference in funding to the reported buffer, which is rounded to 50 significant digits. A
      tiny positive rest was lost, and the debit counted as unnecessary. Example: long
      0.050000000000000001 BTC at 100,000, mark 99,999.99999999999800000000000000004, −4,975 at 499 and
      −2,000 at 500. Cash was 5,025 instead of 3,025. `09639d0` and the fourth correction book this case
      correctly. It needs more than 30 decimals in quantity, mark and maintenance rate together. This
      document had described the effect as a limit, but it conflicts with the owner's requirements. A
      test of this example fails with that version and passes now.
    - Minor: the acceptance row with −0.49 at a due exit said "no check", but the check runs and is only
      not recorded. The sentence on the funding range in `PROJECT_STATE.md` was too broad. The text on
      payments effective before a breach did not name the exceptions for payments effective before or
      at the entry. Of two debits that are each large enough alone, the one received first is not yet
      confirmed if an exit can fill in that millisecond. All were reworded.
    - Separately, four wrong variants that no test noticed: the last of two equally bad marks is named;
      the buffer is rounded to 8 decimals before a payment is judged; the range error of a passed check
      is skipped; marks of 10^18 or more are ignored. The engine was right in these cases, and each now
      has a test.

    Claude reproduced the findings. It had seen the rounding effect in a constructed case before this
    review and had documented it as a limit instead of treating it as a defect. The sandbox blocked 77
    tests that need real files; they pass in a clean copy outside it.
  - The sixth, PASS, covered the version after the sixth correction. It found no wrong booking, freeze or
    exit. 1,820 comparisons with its own fractions showed no difference, also with buffers as small as
    5 × 10^-65. In 3,600 streams with 391,000 possible orders, all 6,891 payments effective in the
    deciding millisecond were judged as expected. 1,008 streams with extreme totals and marks and 960
    with a repair froze, closed and failed as in `09639d0`. It judged the limit of 10^19 below compatible
    with the requirements.
    - Minor: the rule for two large debits did not say that both must be effective in the breaching
      millisecond. The text under Trace did not name the passed check that is not recorded. The sentence
      on a repair and an adverse mark did not mention that Task 1.3 can refuse the exit. All were
      reworded afterwards without another review. The engine was not changed.
    - Separately, seven wrong variants that no test notices. Five change the new expression: the price of
      the signal instead of the fill price, the fill price without its decimals, the requested instead of
      the filled quantity, a maintenance rate fixed at 0.5%, and 60 digits instead of exact values. In
      the sixth, a debit counts as needed whenever the total without it is 10^19 or more. In the seventh,
      a total below the accepted range is raised to its end instead of causing the error. The engine is
      right in all seven cases. No tests were added, because the owner wanted such gaps to be reported
      separately.

    Claude reproduced the three points and the seven cases, and ran all 441 tests against the variants.
    The sandbox blocked 77 tests that need real files; they pass in a clean copy outside it.
- **The eight variants named by the third review** now have tests:
  1. a breach that replaces an earlier first possible exit;
  2. a crossing after a breach, if the gap start counts instead of the crossing minute;
  3. a crossing after a breach that replaces an exit pending since before the gap;
  4. a `conclude` after a breach that ignores the missing repair;
  5. an ordinary debit that is ignored because a repair posts another debit in the same millisecond;
  6. a debit effective at the exit time that is not added to another debit of the same millisecond;
  7. payments released by `conclude` with the same effective time, if they count by source ID;
  8. a payment in the crossing minute that prevents the estimated exit, if this drops the current mark.

  An earlier version of this section said that `09639d0` gave the right result in all eight cases. For
  number 6 that was wrong: it left 9,999.50 instead of 9,999.75, through the defect above.
- **Nine more wrong variants** now have tests as well. The engine already gave the expected result in all
  nine cases. Claude found the first two by checking 125 wrong versions of the fourth correction, and
  the fourth review named the others:
  1. a payment effective in the millisecond in which a debit reaching the limit and a later credit are
     released, if only the total of both counts;
  2. a mark that is already too old when it arrives together with a fresh one, if it still decides
     whether a payment of that millisecond is uncertain;
  3. three or more payments effective in the breaching millisecond, if none of them posts then;
  4. several debits at a due exit that can fill, if only the first one is assumed;
  5. a payment effective at `conclude`, if it is uncertain whenever another held payment posts;
  6. a payment that rounds to zero, if it posts;
  7. such a payment, if its `EXCLUDED` record is missing;
  8. a passed check with several payments at an exit that can fill, if it is not recorded;
  9. `confirmed_funding`, if its decimal scale differs from that of the ledger.

## Limits

- A breach is a synthetic flag, not a liquidation. Real rules, tiers, prices and fees differ, and the
  true outcome of the position stays unknown.
- Only received marks are checked. A breach between two marks, inside a gap or while the mark is
  missing or too old goes unnoticed until the next eligible mark.
- A mark received after the position is flat is not checked, even if it is dated before the exit.
- **Two defects found in the reviews of Task 1.10, after the acceptance of this task, and corrected in Task 1.11.**
  In the versions up to `c17650a`, a possible breach could be missed, found later or found wrongly, and a payment
  could then post or stay unposted wrongly. The option of Task 1.10 avoided both.
  1. Order of marks: the order within a millisecond is unknown, but the order of the stream decided in three cases.
     Of marks with the same event and receipt times, only the last one counted in later milliseconds. A mark that
     arrived after a newer one in the same millisecond was ignored. A mark that arrived after a gap start in the
     same millisecond was ignored at the first gap, but counted at a second one, even if it was older than the
     current mark.
  2. Second gap: a second gap stays unresolved for good, but marks received inside it still counted. Example: stop
     triggered at 120,003, second gap from 120,010, mark 200,000 at 120,020, −1 at 120,021. The breach at 120,020
     became the first possible exit, so the payment was left out: cash 10,000 instead of 9,999.
- A payment counts from the millisecond in which it is received or released, not from its effective
  time. Earlier checks are not repeated, and a breach is dated by the millisecond in which the run finds
  it. If a late payment causes it, other payments effective before that millisecond are still judged by
  the rules of Task 1.3, so they usually post.
- The result can depend on when evidence arrives. A repair that shows an exit books it if it arrives
  before an adverse mark or in the same millisecond, but not after it, and only if Task 1.3 allows this
  exit (for example, a nonzero payment in its minute prevents it). If a due exit can fill, a debit
  effective in that millisecond prevents it only if it is also received in it, and stays unposted either
  way. If no exit can fill, the debit can post (see Breach 1). Two debits that are effective in the
  breaching millisecond and each large enough alone both stay uncertain if they are received together. If
  the second one is received later, the first one has already posted, unless an exit could fill or the
  breach did not need it.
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
