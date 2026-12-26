# Task 1.15 — Consumed liquidity

Status: accepted by the owner on 2026-12-25, including its decisions, documented limitations and known test gaps. Published
on `main` as `a4395c3`; the authorization for that one push is used and has expired. The independent review ended with PASS
(see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

In a consecutive run (`docs/consecutive-trades-1.13.md`) two ordinary fills on the same quote side could use the same quote,
so more than its size could be traded. Task 1.14 excluded this only where a reversal is involved
(`docs/position-reversals-1.14.md`, Liquidity). The same rule now holds for every fill of every run with
`Config.consecutive`, with `Config.reversals` on or off. There is no new setting.

Runs without `consecutive` do not change: their one entry and one exit use different sides.

Out of scope: partial fills, remaining size, order books, other execution models.

## Rule

- Bid and ask are separate. For each side the run remembers the time of the last fill at a quote, across all trades: entry,
  stop, target, close request, reversal exit, opposite entry and simulated liquidation.
- A quote can serve a fill only if its `event_time` is strictly after that time. Neither a later receipt nor another ID
  makes an older one usable. A newer one is usable, also with the same price and size.
- A fill uses up its quote completely, whatever size is left.
- An exit estimated from a repair uses no quote.

If the only otherwise valid quote is used up:

| Fill | Result |
|---|---|
| Entry | `MISSED` (`OLD_QUOTE`), flat |
| Exit after a stop, target, close request or reversal | stays pending with its protection until a usable quote comes |
| Simulated liquidation | no fill; the run freezes as `UNRESOLVED` with position and protection, as in Task 1.9 |

All other checks of a quote, and the rules for protection, funding and accounting, are unchanged.

**Journal.** The file format is unchanged. The engine version changes, so earlier run files are refused.

## Acceptance

Unless stated: the settings of Task 1.13 (10,000 USDT, request 0.10 BTC, long stop 95,000, zero fee, delays 10 and 200, quote
age 250). Trade 1 is a long of 0.0500 BTC, opened at 100,000 at 220 at an ask dated 215. In A to C it closes at 120,005 at
100,000 at a bid of 0.0600 BTC dated 120,005, after a close request at 119,000.

| Case | Only the used quote | A newer quote |
|---|---|---|
| A. Ordinary short signal at 120,010, due at 120,220 | `MISSED` `OLD_QUOTE` with that quote; flat, cash 10,000 | bid dated 120,006 with the same price and size: short of 0.0500 BTC at 120,220 |
| B. Delays 1 and 1; long 2; its stop, target or close request at 120,050 | pending, long 0.0500 BTC, stop 95,000 | filled at 120,051, or when it is received if that is later |
| C. `liquidation`; long 2 at 120,220; −60 at 120,221; mark 1,000 at 120,222 | `UNRESOLVED` (`MARGIN`), long 0.0500 BTC, stop 95,000, cash 9,940 | bid dated 120,006, received before 120,222: one liquidation fill |
| D. Quote age 200,000; trade 1 closes at 500; short 2 at 60,220 at a new bid; close request at 60,300 | the ask dated 215 is still current: pending | ask dated 220: still pending; ask dated 221: filled |

Also required:
- the same for the other side;
- in A to C a quote dated 120,005 but received later under another ID, with any size, counts as used;
- a long stopped by a repair at 120,002 (quote age 61,000): a bid dated 120,001 and received before the repair can still serve
  a short entry at 180,220;
- redelivery of every record, and reopening after every call, give the uninterrupted result, also after an abrupt exit at
  every storage boundary of the closing call and of the call in which the used quote is refused;
- all 527 existing tests pass. Two of them had pinned the old behaviour, and the owner authorized their correction (see
  Results).

## Results

Python 3.12.10.

- **Tests**: 533 pass in a clean copy: the 527 existing ones and 6 new. 525 existing tests are unchanged. Separately, full
  discovery keeps the same 602 failure entries of the experimental replay.
- **Two corrected tests**, authorized by the owner, both in `tests/research/test_reversal.py`:
  - `test_ordinary_fills_still_share_a_quote` now expects `OLD_QUOTE` and a flat account, with reversals on and off. It keeps
    its name;
  - `test_fill_time_by_side_across_two_reversals` has a new quote for the entry at 240,220. The final exit is unchanged.
- **Change of the engine**: `used_quote()` compares every fill with the last fill on its side. The second record, which was
  only for reversals, is gone.
- **Separate checks by Claude, not part of the repository**:
  - the four cases were reproduced on `810127a`, A also after a stop. None of them shares a quote any more;
  - 536 cases with every pair of an earlier fill (entry, opposite entry, stop, target, close request, reversal exit,
    liquidation) and a later one, on both sides, with only the used quote, one of the same millisecond received later, and one
    dated a millisecond later. All were as expected. On `810127a`, 25 of the 42 pairs were wrong;
  - 1,915 random streams with 5,726 fills. The reference was the engine of `225e44a` with the rule applied from outside.
    Ledger, cash, fees, funding, status, protection, pending exit and trace were equal, also after redelivery, and in 43
    streams after reopening at every call. Without `consecutive` the streams gave the result of `225e44a`.
- **Independent review** (fresh Critical session, read-only): PASS on 2026-12-25, without a correction of the code. It
  checked 7,140 cases of all pairs of fills, 3,820 calls without `consecutive` against `810127a`, and 1,476 calls with replay
  after each one. Its sandbox blocked 85 tests that need real files; they pass in a clean copy outside it.
  - Two minor findings about documents: when the waiting exit of case B fills, and the push authorization that only
    `PROJECT_STATE.md` recorded as expired. Claude corrected both afterwards without another review.
- **Known test gaps**: 30 wrong versions that no test notices, all named by the review and confirmed by Claude. The engine is
  right in all of them. No tests were added, because the owner wants such gaps to be reported separately.
  - Memory: an earlier stop, target or liquidation forgotten; the date of the quote remembered for an exit; a fill at time
    zero or before it ignored.
  - Entries: a quote shared by two ordinary entries, or one millisecond more required between them; only the same millisecond
    refused without reversals; a new quote refused if it comes when the entry is due; sharing after funding.
  - Rule not applied: when frozen, after a gap, at another price, with fees, with an order delay of 0, with funding of the
    trade or while payments wait; the size of an exit judged first.
  - Only the same millisecond refused: for stops, for targets, for liquidations, for opposite entries.
  - Reversals: a stop or target after a close request, or a reversal exit after an ordinary exit, sharing a quote; a new
    quote with the same price refused for a reversal exit.
  - Liquidations: earlier entries ignored; every later one refused, or only reversal exits remembered, with reversals on; the
    rule not applied after a repair.

## Limits

- A quote is used up as a whole, so a large one serves only one fill. This can miss an entry or delay an exit that a real
  market would have filled, and the position stays exposed while an exit waits.
- A quote dated after a fill counts as new liquidity, also if it repeats the old one. The run cannot know whether it is the
  same order.
- Results of consecutive runs change where a quote served two fills, and also where a used quote was too small for the next
  one: an exit now waits, while before the run froze (`SIZE`), and an entry is `MISSED` with `OLD_QUOTE` instead of `SIZE`. In
  a frozen run a used quote no longer counts as a possible exit, so later payments can still post.
- Run files of earlier versions are refused, because the engine version changes.
