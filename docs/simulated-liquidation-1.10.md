# Task 1.10 — Immediate simulated liquidation

Status: accepted by the owner on 2026-12-25 within its documented offline 1× scope, including the implementation
decisions and the remaining limitations. Published on `main` as `c17650a`. The first four independent reviews ended
with FAIL, the fifth with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

With this option, a run that finds a definite margin breach (`docs/open-position-margin-1.9.md`) closes the
position at once against a quote that was already there. In every other breach the run freezes as in Task 1.9.

- Opt-in: `Config` gets one more field at the end, `liquidation=False`. It must be a `bool`, and `True`
  requires `pretrade`. Without it nothing changes.
- Still synthetic, always 1×, one entry, one position and one gap.

Out of scope: leverage, partial fills, liquidation penalties, maintenance tiers, exchange rules.

## When a breach liquidates

T is the millisecond in which the run finds the breach. It is judged when T closes. All of these must hold.
Otherwise Task 1.9 applies unchanged: same freeze, records and funding rules.

1. **Healthy account.** The run is `HEALTHY` before anything of T is judged, and still is at the check. A gap
   that is open, or repaired only in T, does not qualify. No payment received in T is nonzero and effective in
   the millisecond of the entry, because it makes the account unresolved.
2. **No ordinary exit.** No exit is pending, also none triggered in T, and none was possible earlier.
3. **Definite breach.** The exact buffer is zero or below with the current mark, which must be fresh, the
   position in the ledger, and the funding posted before T. It must stay so if every credit received in T that
   counts for the check is added. A breach that needs a payment received in T does not qualify. If several
   marks that became current share the newest event time, each of them must give the breach. A worse mark that
   a newer one has already replaced does not count.
4. **Executable quote.** The current quote of the closing side (bid for a long, ask for a short) was received
   before T, is not withdrawn, is at most `quote_age_ms` old at T, and has at least the full size. A quote
   received in T does not qualify, even if it only repeats the price of the one it replaces. If several quotes
   of that side share its event time and its receipt time, their order is unknown. Then each of them must have
   the same price and at least the full size.
5. **Covered loss.** The gross loss at the quote plus the closing fee is not larger than the isolated
   collateral: the entry notional plus the lowest funding total of the check. Equal is allowed. A quote in
   profit counts as no loss, and the collateral must still cover the fee.

All these decisions use exact, unrounded values.

**Marks whose order is unknown.** A missed possible breach would later become a wrong fill. With the option, the
check of Task 1.9 therefore covers every mark that some order of its millisecond would have made current, not
only those that the order of the stream made current:
- Marks with the same event time and the same receipt time all stay possible, also in later checks, until a
  newer mark replaces them. The entry excludes those at or beyond the stop: the entry check would have refused
  the entry with such a mark, so it was not the current one. If a mark allows the entry, it still counts.
- A mark received together with a newer one counts for that millisecond, unless it is older than the mark that
  was current when the millisecond began.
- A mark received in the millisecond of a gap start counts, before or after it in the stream, unless it is older
  than the mark that was current when the millisecond began.

**Second gap.** It stays unresolved for good (Task 1.3). With the option, a mark received after the millisecond of
its start is ignored, and no earlier mark stays current. Only the funding rules of Task 1.3 decide then.

A `SAFE` record names the last of several simultaneous marks. In the millisecond of the entry only the newest
mark counts, as in Task 1.9. In this version, these cases still depended on the order of the stream without the
option. Since Task 1.11 the rules for marks and for a second gap apply to every run with `PreTrade` (see Limits).

## What is booked

- One ledger `Fill` in T with ID `<run>:liquidation`: `reduce`, the full quantity, the price of the quote, the
  configured taker fee once. No delay, no slippage, no penalty.
- Trace: first the `MARGIN` record with `BREACH`, unchanged from Task 1.9, then a `FILL` record like that of an
  ordinary quoted exit (`QUOTE_BASED`, model `quote`), with `reason` `LIQUIDATION` and the `mark_id` of the
  breach record in place of a trigger. There is no `TRIGGER` and no `UNRESOLVED` record for the margin.
- The position is flat, protection and pending exit are gone, and the run stays `HEALTHY` at first. No later
  trade, quote or mark can trigger, fill or check anything. Later evidence can still make the flat account
  `UNRESOLVED` under Task 1.3, for example a trade at the stop dated in the millisecond of the entry, a trade
  that contradicts a repair, or an uncertain payment.

**Funding.** The fill window is T, as for an ordinary exit, and the rules of Task 1.3 decide, also for late
receipts. A payment effective after the entry and before T posts once, unless later evidence has made the
position at that time uncertain, such as a trade that contradicts a repair. One effective in T is `EXCLUDED`
(`FILL_TIME`, uncertain) and, if nonzero, leaves the flat account `UNRESOLVED` (`FUNDING`). One effective later
is `AFTER_EXIT`. The breach makes no payment eligible.

**Journal.** Everything is rebuilt by replay. The file format is unchanged. The engine version changes, so
earlier run files are refused.

## Acceptance

Unless stated: option on, 10,000 USDT, Day, 2.5% risk, maintenance 0.5%, zero fees, short 0.10 BTC filled at
100,000 at 220, stop 102,000, ask 199,500 for 1 BTC at 299, mark 200,000 at 300, no last trade.

| Case | Expected |
|---|---|
| Short 0.05 BTC, fee 0.05%, funding −0.25 posted at 230, ask 199,200 at 299, mark 199,000 at 300 | `BREACH` with buffer 0; one fill at 199,200; gross −4,960, fees 7.48, cash 5,032.27, flat |
| Base case | buffer −100; fill at 199,500; cash 50, flat, `HEALTHY`. Option off: frozen, cash 10,000 |
| Long 0.10 BTC, stop 98,000, −9,750.50 posted at 230, bid 98,500 at 299, mark 97,000 at 300 | fill at the bid, cash 99.50, flat |
| −0.50 posted at 230, mark 199,000; same with −0.49 | buffer 0: fill, cash 49.50; buffer 0.01: `SAFE`, no fill |
| −0.50 posted at 230, mark one unit in the 34th digit above or below 199,000 | fill; `SAFE` |
| Ask received only at 300; ask replaced or withdrawn at 300; only a bid | frozen, and a quote at 301 never fills |
| A second ask, also dated and received at 299, in either order: withdrawn, for 0.0999 BTC, or at 199,510 | frozen. At 199,500 for 0.10 BTC or more: fill |
| Ask dated and received at 50; at 49 | age 250: fill; age 251: frozen |
| Ask for 0.10 BTC; for 0.0999 BTC | fill; frozen |
| Mark 199,000 at 300 with −0.50 effective 299 or 300, received at 300 | frozen as in Task 1.9: the breach needs the payment |
| Mark 199,010 at 300 with +1 effective 299 or 300, received at 300 | frozen as in Task 1.9: the credit may come first |
| +1 or −1 effective 299, received at 300 or 310 | fill; the payment posts once, cash 51 or 49, `HEALTHY` |
| Same, effective 300 | fill; cash 50; the payment is uncertain, flat and `UNRESOLVED` (`FUNDING`) |
| Same, effective 301, received at 310 | fill; cash 50; `AFTER_EXIT`, `HEALTHY` |
| −1 effective 220, received at 300 | frozen |
| Trade 102,000 at 250 or at 300 | frozen with the exit pending; it never fills |
| Trade 102,000 dated 299, received at 301 | fill at 300; no trigger |
| Marks 200,000 and 100,000, both dated 300, in either order | frozen |
| Mark 100,000 dated 299, then 200,000 dated 300, both received at 300 | fill. With the two prices exchanged frozen |
| Ask 199,100 at 270; marks 199,000 and 100,000, both dated and received at 280, in either order; −0.50 at 290; +1 effective 291, received at 310 | frozen at 290: the −0.50 posts, the +1 is uncertain, cash 9,999.50; the mark at 300 liquidates nothing |
| Marks 200,000 dated 299 and 100,000 dated 300, and −1, all received at 300, in every order; mark 200,000 at 301 | frozen at 300, the payment is uncertain, cash 10,000 |
| Marks 200,000 and then 100,000, both dated and received at 217, or both at 220; mark 100,000 and −1 at 230; then the base case | the 200,000 no longer counts after the entry: `SAFE` at 230, the −1 posts once, one fill at 300, cash 49, flat |
| Marks 101,000 and 100,000, both dated and received at 217, in either order; −9,900 at 230 | both allow the entry: frozen at 230, the −9,900 posts |
| Gap start at 60,000 and mark 200,000 dated 59,999 received at 60,000, in either order; quiet repair; later a breach with a usable ask | frozen at 60,000, no fill |
| Quiet repair at 120,002, trade 102,000 at 120,003, second gap start at 120,010; at 120,020 marks 100,000 dated 120,020 and 200,000 dated 120,019, in either order, or only the second one; −1 at 120,021 | both marks are ignored: no breach, the −1 posts once, cash 9,999, `UNRESOLVED`, no exit or liquidation |
| Same, mark 100,000 at 120,004; second gap start and mark 200,000 dated 120,003 at 120,010, in either order; −1 at 120,011 | the mark is older than the current one: no breach, cash 9,999. Dated 120,005 it may have come first: `BREACH` at 120,010, the −1 is uncertain, cash 10,000 |
| Trade 102,000 at 119,980, gap [119,990, 120,000); second gap start and mark 199,000 at 120,000 as well, in every order with the gap end; −0.60 at 120,001, −1 at 120,010 | the mark counts only at 120,000: both payments post, cash 9,998.40 |
| Ask 200,000; ask 200,000.01 | loss 10,000: fill, cash 0; frozen |
| Short 0.05 BTC, fee 0.05%, ask 199,900.04; ask 199,900.05 | loss with fee just below 5,000: fill; just above: frozen |
| Breach during a gap, before a quiet repair or in its millisecond; after the account became unresolved | frozen |
| Breach later than a quiet repair, with a quote from after the gap | fill |

Also required:
- mirrored long cases;
- every record delivered twice, also after the fill: one liquidation, one fee, each payment once;
- reopening and redelivery after every call, and an abrupt exit at every storage boundary of the liquidating
  call, give the uninterrupted result; another engine version is refused;
- without the option a run is the same as before; with it and without a possible breach, ledger, balances and
  status are;
- all 441 existing tests pass unchanged.

## Results

Python 3.12.10.

- **Tests**: 466 pass in a clean copy: the 441 existing ones unchanged and 25 new. Full discovery keeps the same
  602 failure entries of the experimental replay.
- **Separate checks by Claude of the final engine, not part of the repository**:
  - 10,500 random streams, short and long, with gaps, repairs, fees and simultaneous events. A decision made
    from the raw records in fractions expected 546 liquidations. The engine booked exactly these, each with the
    expected cash, fee, payments and records. Every other run, and every run without the option, was identical
    to the engine of `2f61634`;
  - 4,400 streams with marks whose order is unknown, also around the entry, and 1,042 of them with a second gap.
    The engine of `2f61634` judged every possible order that opens the position, without the marks inside a second
    gap. The new engine froze at the earliest breach of any of them and posted only the payments that post in all;
  - 4,200 streams with 63,062 changed orders within a millisecond. No liquidation, freeze or payment depended on
    the order, except after three ordinary exits, by the accepted rule of Task 1.3 for simultaneous quotes;
  - 330 streams gave the same result with records delivered twice, and 240 of them with reopening after every call.
    With funding totals near 10^19 and extreme marks, errors and freezes are those of `2f61634`.
- **Independent reviews** (fresh Critical sessions, read-only). Their verdicts stay as recorded. The sandbox
  blocked 79 tests that need real files; they pass in a clean copy outside it.
  - The first, FAIL, found one blocking defect. Two quotes with the same event time and the same receipt time
    have no known order, but the engine took the last one of the stream. With a withdrawal and a full ask, both
    at 299, it liquidated or froze depending on that order. It also found that the text on late payments did not
    name the exceptions of Task 1.3.
  - The second, FAIL, confirmed the correction and found three blocking cases in which the order of marks in the
    stream hid an earlier possible breach, so that the run liquidated later: marks with the same times, an older
    mark after a newer one, and a mark after a gap start. The cause was already in `2f61634`, where it only moves
    a freeze or a payment.
  - The third, FAIL, confirmed both corrections otherwise and found no wrong fill, but one blocking defect. Of two
    simultaneous marks before or at the entry, one can lie beyond the stop. It would have refused the entry, but
    it still counted afterwards. With marks 200,000 and 100,000 at 217 and −1 at 230, the run froze at 230 with
    cash 10,000 instead of liquidating at 300 with cash 49. Two minor findings on the wording of this document
    and of `PROJECT_STATE.md` were corrected.
  - The fourth, FAIL, confirmed the first three corrections and found no wrong fill, but one blocking defect. A mark
    received inside a second gap counted, although that gap stays unresolved. With a pending exit, its breach
    became the first possible exit, and a later payment was wrongly left out: cash 10,000 instead of 9,999. The
    engine of `2f61634` has this defect in most orders, and the second correction had extended it to one more. A
    minor finding on the text under "What is booked" was corrected.
  - The fifth, PASS, covered the final version. It found no unjustified liquidation, no wrong payment and no missing
    liquidation, in 918 quote cases, 2,160 orders of marks and payments, 792 cases with exits, gaps and disputes,
    and 1,440 comparisons with extreme values. Without the option, 7,859 calls matched `2f61634`. One minor
    finding on the description of the mark order in `docs/open-position-margin-1.9.md` was corrected afterwards
    without another review. The code was not changed. It named nine more wrong versions that no test notices.

  Claude reproduced every finding. This document had covered none of these cases, and the separate checks had
  followed the order of the stream or left out such marks before the entry and inside a second gap. They cover them
  now.
- **Corrections**: four. The usual limit is two; the owner authorized the third and the fourth one by one. The first
  made simultaneous quotes agree (rule 4). The second added the marks whose order is unknown, only with the
  option. The third excludes marks that would have refused the entry. The fourth ignores marks inside a second gap,
  only with the option. The new tests of each correction fail with the version before it.
- **Known test gaps**: 43 wrong versions that no test notices. The engine is right in all of them. No tests were
  added, because the owner wants such gaps to be reported separately.
  - Quote: its size compared with the requested instead of the approved quantity, or rounded to 8 decimals; its
    maximum age fixed at 250 ms; only the last two of several simultaneous quotes compared; a simultaneous quote
    of the other side, or an already replaced quote of the closing side received in the breaching millisecond,
    prevents the liquidation; a quote in profit refused; the price of the fill rounded to 2 decimals; no liquidation
    with an order delay of zero, or if `conclude` closes the millisecond.
  - Breach: maintenance rate fixed at 0.5%, buffer rounded, or exactly zero refused when the possible credits are
    added; a credit from before the entry counted; an earlier posted credit left out; a disputed payment at the
    entry that rounds to zero ignored; a pending target overlooked.
  - Loss: the closing fee rounded, or fixed at 0.05%; the entry price without its decimals; only the largest of
    several debits counted; the loss measured from the close of the signal; a loss with a fee that equals the
    collateral refused; the closing fee measured with the requested quantity.
  - Marks: only the last two of several simultaneous marks compared; the mark from before the breaching
    millisecond ignored although a new one has the same event time; a mark kept although it shares only the event
    time or only the receipt time; simultaneous marks forgotten after an idle call; a mark inside a gap counted;
    a mark at the gap start ignored if it has the event time of the opening mark; a stop derived by the sizing not
    used when the entry excludes marks; without the option, a mark dropped after the start of a second gap.
  - Other: the exposure in a repaired gap forgotten at the liquidation.
  - Named by the fifth review: only a debit at the entry prevents the liquidation, not a credit; simultaneous
    quotes compared only if they arrive without delay, or also if their event times differ; a mark at the target
    removed at the entry; a debit from before the entry counted in the collateral; no liquidation after an earlier
    credit that arrived late, or if the possible credits reach 10^19; a possible credit counted before rounding; no
    liquidation with a maintenance rate of zero.

## Limits

- The option simulates one simple closing rule. It says nothing about a real exchange, its prices, tiers, fees
  or insurance fund.
- Only received marks and quotes count. The breach is dated by the millisecond in which the run finds it.
- The quote may lie on either side of the mark. Its price is used as it is.
- A payment received after the liquidation still posts if it was effective before it and Task 1.3 allows it. A
  late debit can push the total loss above the isolated collateral, and a late credit does not undo the
  liquidation.
- A frozen run stays frozen, as in Task 1.9.
- Without the option, this version kept the behaviour published with Task 1.9, including two defects: the order of
  marks in the stream, and marks inside a second gap, could decide when a run froze and whether a payment posted.
  Task 1.11 corrects both (`docs/margin-monitoring-1.11.md`).
