# Task 1.16 — Partial market exit fills

Status: accepted by the owner on 2026-12-25, including its decisions and documented limitations. Published on `main` as
`2004310`; the authorization for that one push is used and has expired. All three independent reviews ended with FAIL, and
these verdicts stand. The findings of the first two are corrected. For the one of the third the owner decided on 2026-12-25, after
the funding boundary had been verified, to keep the engine and to state the limit of the funding totals precisely (see Results). The
57 known test gaps stay documented, and closing them is deferred. Project-authored specification; all values are synthetic.

## Purpose and scope

In the offline 1× replay (`docs/research-replay-1.3.md`) an exit fills completely or not at all, and a quote that is too small
freezes the account (`SIZE`). With this option a market exit can fill in parts, each at its own quote, until the position is
flat.

- Opt-in: `Config` gets one more field at the end, `partial_exits=False`. It must be a `bool` and needs no other option.
  Without it nothing changes.
- With the option, `quantity` must be below 10^34 units of the last decimal place of `quantity_step`, for example below 10^26 BTC
  with a step of 0.00000001. Otherwise `Config` is refused. Then every multiple of the step up to the position fits the 34
  digits of the ledger (Task A1), so no part and no rest can be refused by it.
- It covers every exit that fills at a quote: stop, target, close request (Task 1.12) and the closing leg of a reversal
  (Task 1.14).
- Entries, simulated liquidations and exits estimated from a repair stay as they are: complete or not at all, with the same
  IDs.

Out of scope: partial entries or liquidations, additional entries, several targets, order books, leverage, more gaps.

## Execution

A triggered exit is one order, as before: `<run>:exit`, or `<run>:<n>:exit` in a consecutive run. It stays pending, with its
time, reason and `eligible_at`, until the position is flat. The delay counts once, from the trigger. After a partial fill the
next usable quote fills at once.

From its eligibility on, an exit is judged when a millisecond closes, as before. If the current quote of the exit side is
usable (not withdrawn, not too old, not used up under Task 1.15), the fill is the largest quantity that
- is not above the size of the quote or the open quantity;
- is the whole open quantity, or a multiple of `quantity_step` and at least `minimum_quantity`;
- leaves nothing, or at least `minimum_quantity`.

If there is none, nothing fills and the exit waits. The quote is then not used up. With the option an exit never causes `SIZE`.

A fill uses up its quote completely, whatever size is left. The next one needs a quote of that side dated after the
millisecond of the last fill. This now also matters in runs without `consecutive`.

Each fill is one ledger `Fill` with ID `<order>:<k>`, *k* = 1, 2, … in the order of the fills, also if the first one closes the
position. It is `reduce`, at the price of the quote, with one taker fee. The ledger posts its result (Task A1). In its `FILL`
record, `event_id` is this ID, `order_id` is the order, and `quantity` is the part that filled.

While a part is open:
- the levels stay in place, and `position` is the open quantity;
- no other stop, target, close request or signal replaces the pending exit or adds a second one;
- a reversal waits. Its opposite entry is decided in the millisecond of the last fill, with the rules of Task 1.14: sized from
  the cash after all fills, and only within the original deadline;
- a gap start makes the account `UNRESOLVED` (`PENDING_EXIT`), and a breach freezes it, also with `liquidation`, because an
  exit is pending. The open part and its protection stay, and nothing fills any more.

## Funding

**Cash.** Every payment that Task 1.3 allows posts in full and once, whatever part of the position is open by then.

**The millisecond of a fill.** Each partial fill is a fill time like that of the entry and of the last exit fill: whether a
payment effective in it belongs to the larger or the smaller position is unknown. It does not post (`FILL_TIME`, uncertain).
If it is not zero, the account becomes `UNRESOLVED` (`FUNDING`), also if it arrives later. In a consecutive run this holds for
earlier trades too.

**Isolated margin** (with `PreTrade`). A payment counts towards the margin of the open part with

payment × open quantity / quantity held at its effective time.

This holds for every payment of a check (Task 1.9), posted or assumed, also if it arrives after a reduction. The share is
always taken from the full payment, never from an earlier share. The collateral of the closed part is free: the check uses the
open quantity and the entry price.

- In the millisecond of a possible partial fill there is one check, before the fill. A reduction changes the collateral, the
  result, the maintenance margin and the shares of all earlier payments in the same proportion. A debit effective in this
  millisecond is different: if it follows the fill, the rest bears it in full. So the check covers both orders, the whole
  position before the fill and the rest after it. A breach in either one prevents the fill and freezes the run, as in Task 1.9.
  If only the rest would be in breach, the record shows the quantity of the rest.
- A debit effective in the millisecond of a partial fill never posts, but the position bore it. Each later check assumes it, in
  full for what that fill left, starting with the millisecond of a late receipt. Like every assumed debit, a passed check does
  not show it. A credit of such a millisecond never helps, because it is not posted.
- Whether a check is a breach, and which payments it needs, is decided with exact fractions. The `MARGIN` record shows the two
  funding totals as shares, each total cut off after eight decimals, and `equity` and `buffer` computed with that total. So a
  record can differ from the exact buffer by less than 0.00000001 and show the other side of zero.
- `margin_state` accepts only funding totals below 10^19 USDT in size (Task 1.9, Limits). Only a total that the check needs can
  raise its error, and then the call changes nothing. With a fresh mark the whole position comes first and needs its lowest
  total. If that is a breach, the check is decided, and neither the total of the rest nor the confirmed total is needed, whatever their size.
  Otherwise it needs the lowest total of the rest, if a rest would stay, and the confirmed total, if a check is recorded.

**A frozen account.** Its pending exit never fills. The first possible fill, which makes later payments uncertain (Task 1.3), is
the first instant at which a healthy account would have filled any part. A quote that allows no valid part is none.

**Journal.** The file format is unchanged. The engine version changes, so earlier run files are refused.

## Acceptance

Unless stated: option on, 10,000 USDT, zero fee and allowance, maintenance 0.5%, step and minimum 0.0001, mark 100,000 at 5,
long 0.10 BTC filled at 100,000 at 220, stop 98,000, trade 98,000 at 300, so the exit `r:exit` is due at 500. A bid is dated
and received at the given time. The short is mirrored: stop 102,000, asks at 102,000 and 102,100.

| Case | Expected |
|---|---|
| Bid 98,000 for 0.04 at 500 | `r:exit:1` of 0.04, −80, cash 9,920; long 0.06, stop 98,000, exit pending with eligible 500 |
| The same bid again, also under another ID, or received later but dated 500 | no fill |
| Bid 97,900 for 0.08 at 700 | `r:exit:2` of 0.06 at 700, −126; cash 9,794; flat, `HEALTHY` |
| Bids for 0.03 at 500, 0.03 dated 501, then 1 | 0.03, 0.03 and 0.04: IDs 1, 2, 3 |
| Option off, bid for 0.04 at 500 | `UNRESOLVED` (`SIZE`) as before |
| Bid 98,000 for 1 at 500 | one fill `r:exit:1`, otherwise as without the option |
| Target, close request | the same fills with their reason |
| 0.05 BTC, fee 0.05%, 0.02 at 98,000 and 0.03 at 97,900 | fees 0.98 and 1.4685 (short 1.02 and 1.5315), cash 9,892.0515 (9,891.9485) |
| Second stop trade, close request or target between the fills | the exit stays; `EXIT_PENDING` for the request; 0.10 closed in all |

Step 0.01 and minimum 0.02:

| Open | Bid for | Expected |
|---|---|---|
| 0.10 | 0.09 | 0.08; 0.02 stays |
| 0.10 | 0.0599 | 0.05 |
| 0.10 | 0.0199 | nothing, the exit waits |
| 0.03 | 0.02; 0.03 | nothing; 0.03 |
| 0.02 | 0.0199; 0.02 | nothing; 0.02 |
| 0.10, minimum 0.015 | 0.09 | 0.08 |
| 0.10 | 0.02 | 0.02 |
| 0.10 | 0.0199 at 500; 0.05 dated 500, received at 510 | nothing; 0.05: the first one is not used up |

Also: with quantity 0.018 and minimum 0.007, a step of 0.0018 is accepted. A step of 0.001800000000000000000000000000000001 (34
digits) is refused with the option and accepted without it.

Funding, with 0.04 filled at 500 and a mark of 100,000 at 600 unless stated:

| Case | Expected |
|---|---|
| −10 at 400 | cash 9,910; the check at 600 has quantity 0.06 and funding −6, buffer 5,964 |
| Another −10 at 610 | cash 9,900; funding −16, buffer 5,954 |
| Another −10 effective 450, received at 620 | cash 9,890; funding −22 |
| 0.03 filled at 500, 0.01 at 510; −10 effective 450 and +5 effective 505, received at 520 | cash 9,915; funding −6 + 30/7, shown as −1.71428571 |
| −10 effective 500, received at 500 or at 620 | not posted, `UNRESOLVED` (`FUNDING`), long 0.06 with stop and pending exit, cash 9,920 |
| 0.03 filled at 500, −10 at 550, 0.01 filled at 580 | funding −8.57142857 at 600, exactly −60/7 |
| The same as a short, mark 198,862.82871358 at 600 | `BREACH`: the exact buffer is below zero, the one with −8.57142857 is not |
| Mark of 100,000 and −5,970 at 500, with the bid for 0.04 | no fill, `BREACH` with 0.06, −5,970 assumed, 0 confirmed, buffer 0; the debit is uncertain; cash 10,000; +1 at 501 uncertain |
| The same with a bid for 1 | complete fill, cash 9,800, the debit uncertain: nothing is left to bear it |
| Short, mark 199,000, −0.30 and an ask for 0.04 at 500, in any order, with and without `liquidation` | the same with −0.30. With −0.29 the part fills, the debit is uncertain, and +1 at 501 posts: cash 9,921 |
| −5,970 effective 500, received at 620 | `BREACH` at 620 with −5,970 assumed, 0 confirmed. With −5,969.99 no breach, and a later payment posts |
| −5,969.99 at 500, long, mark 99,999 at 600 (short 100,001) | the part fills at 500; `BREACH` at 600 with −5,969.99 assumed, 0 confirmed |
| +0.00000001 at 400, 0.06 filled at 500, −0.00000001 at 550, −9,999,999,999,999,999,999.99999999 at 599; mark and a bid for 0.04 at 600. The same with all signs reversed | `BREACH`; the rest fills. The total stays in the range of Task 1.9 |
| Flat at 700, then −10 effective 450; effective 600; effective 500 | posts; posts; uncertain, `UNRESOLVED` |

Risk and stream, with 0.04 filled at 500:

| Case | Expected |
|---|---|
| Short, mark 200,000 at 600, with and without `liquidation`; ask for 1 at 700 | `BREACH` with 0.06, buffer −60; frozen, exit pending, no fill, cash 9,920 |
| Gap start at 600; bid after it; −10 effective 599; effective 600 | `UNRESOLVED` (`PENDING_EXIT`), no fill; posts; waits for a repair or `conclude`, then uncertain |
| Frozen by a payment effective 500; step 0.01, minimum 0.02; bid for 0.01 at 700 with −1 at 701; bid for 0.05 at 710 with −1 at 711 | the first −1 posts; `EXIT_BLOCKED` at 710, the second is uncertain |
| Reversal of Task 1.14 (long 0.0500, due 60,210), bids 101,200 for 0.02 at 60,210 and for 1 at 60,300 | +24, nothing opens; +36, cash 10,060, decision at 60,300, short 0.0503 at 60,510 with a new bid |
| The last part of it at 65,000; at 65,001 | decision; `LATE`, flat |
| Consecutive run, second trade closed in two parts | IDs `r:2:exit:1` and `r:2:exit:2` |
| Entry quote for less than the approved quantity | `MISSED` (`SIZE`), no part |

Also required:
- mirrored cases for the other side;
- redelivery of every record, and reopening after every call, give the uninterrupted result, also after an abrupt exit at
  every storage boundary of a partial fill, of a call between two fills, and of the last fill;
- all 533 existing tests pass unchanged.

## Results

Python 3.12.10.

- **Tests**: 559 pass in a clean copy: the 533 existing ones unchanged and 26 new. Separately, full discovery keeps the same 602
  failure entries of the experimental replay.
- **Separate checks by Claude of the final engine, not part of the repository**:
  - 4,744 random streams with 11,905 exit fills against an own model of this document in
    fractions: fills, ledger, cash, funding, freezes, payments and `MARGIN` records were equal, also after redelivery, and in 71
    streams after reopening at every call;
  - in 10,166 milliseconds every order of fill, payments and marks was tried. The run froze exactly if one of them reached zero;
  - 17,237 configurations with steps of up to 34 digits closed completely in valid parts;
  - without the option, 513 streams in four kinds of runs were equal to `a4395c3` in every value. With it and large quotes only
    the fill IDs differed.
- **Corrections**: two runs, the usual limit.
  - The first followed the first review: the limit for `quantity`.
  - The second followed the second review: debits in the millisecond of a partial fill, and the cut-off totals. This document had
    wrongly said that one check with the larger quantity is enough, and Claude's model had repeated that. Claude found that such
    a debit was also ignored when received later and forgotten in later checks.
- **Independent reviews** (fresh Critical sessions, read-only). Their verdicts stay as recorded. The sandbox blocked 86 tests that
  need real files; they pass in a clean copy outside it.
  - The first, FAIL: with an extremely fine step a part could leave a rest with more than 34 digits, which the ledger refuses
    (blocking), or raise an error although a smaller part was valid (important). Three sentences were inexact (minor).
  - The second, FAIL: a debit in the millisecond of a partial fill could hide a breach, so that a later payment was booked
    (blocking). Rounding a total to 10^19 stopped the check and the exit (important).
  - The third, FAIL, with one finding, which it calls blocking. It confirmed all earlier corrections. If the whole position is
    already in breach, the check stops there and does not compute the rest. Example: +10 at 400; at 500 a bid for 0.04, a mark of
    100,000, −7 and −9,999,999,999,999,999,999. The whole has a total of −9,999,999,999,999,999,996 and is recorded as `BREACH`;
    the run freezes, and nothing is booked wrongly. For the rest alone the total would be −10^19, and the review expects the
    error of `margin_state`.
- **Decision of the owner on the third finding** (2026-12-25): the engine stays as it is, and only this document is changed. No review
  was repeated, and all three verdicts stay FAIL. Before that Claude checked the finding against Task 1.9 and its tests
  `test_extreme_funding_at_a_due_exit_still_freezes`, `test_extreme_funding_with_a_needed_debit_still_freezes` and
  `test_out_of_range_confirmed_funding_rejects_both_attempts`:
  - the breach of the example follows from the exact total of the whole, which is in range and the only one that `margin_state`
    gets. With −10.99999999 instead of −7 the whole has −9,999,999,999,999,999,999.99999999: still a breach. With −11 it has
    −10^19: the error, also at a second attempt, and nothing changes. All orders of the four records, both sides, a bid for a
    part or for everything, and the option off give the same, and so does `a4395c3` for a complete fill;
  - an unused total out of range does not hide a breach, also after an earlier part: of the rest, or a confirmed total of 10^19
    or more, which only the record shows;
  - a needed total out of range raises the error twice without a change: the confirmed one before and after a part, the lowest
    one after a part, and that of the rest if the whole is safe.

  One difference to Task 1.9: there an unused total is always above the lowest one of the check. That of the rest can be below
  the one of the whole. It cannot hide a breach either, because it is skipped only after a breach is found. No permanent test
  covers this limit for a rest.
- **Known test gaps**: 57 wrong versions that no test notices, almost all named by the reviews. Claude confirmed that the engine
  is right in all of them. No tests were added, because the owner wants such gaps to be reported separately.
  - Quantity: size or rest rounded to eight decimals; decimal places instead of multiples of the step; step, minimum or
    reserved rest wrong from the second part on; the requested instead of the approved quantity; for a frozen exit the rest
    below the minimum, or a first part, ignored.
  - No parts at time zero, with no delay, with another quote age, at the full quote age, for quotes from before the due time,
    after a repaired gap, or with reversals and fees or liquidation.
  - Booking: price rounded; fees missing from the third fill, after funding or with reversals, or fixed at 0.05%; numbers
    capped at three or restarted from the third trade; reason `STRATEGY` or no pending exit late in a reversal.
  - Payments at a part: only the first part, the first trade or the last closed trade known; forgotten after a gap; zero
    amounts treated wrongly after the close; a payment of the entry assumed.
  - Shares: raw amounts; limited denominators; only two parts searched; receipt instead of effective time in two rare cases;
    timely credits in full; funding lost after a repair or kept for the next trade; each share cut off on its own.
  - Margin after a part: fixed maintenance rate or entry price; only the last mark; only the first debit, disputed debit or
    payment; credits set against debits; a buffer of exactly zero; a breach only by rounding; several needed debits; no check
    beside a small quote; the rest checked only at the first part or with the last mark.

## Limits

- One quote gives one fill. While parts wait for new quotes, the rest stays exposed and can lose more than the planned risk.
- A remainder that no quote can close stays pending for good. The run does not freeze for this.
- Each fill rounds its fee to eight decimals, so the fees of several fills can differ from the fee of one by a few 0.00000001
  USDT. The results of the parts are rounded too, but the last fill settles the rounded result of the whole trade (Task A1).
- A nonzero payment in the millisecond of any partial fill freezes the run. More fills mean more such milliseconds.
- A breach during a partly filled exit never liquidates, as for every pending exit since Task 1.10.
- Run files of earlier versions are refused, because the engine version changes.
