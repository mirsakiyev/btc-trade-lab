# Task 1.12 — Strategy-driven market exits

Status: accepted by the owner on 2026-12-25, including its decisions and documented limitations. Published on `main` as
`7b2565d`. The independent review ended with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

A strategy can ask to close the whole open position at market in the offline 1× replay
(`docs/research-replay-1.3.md`). An accepted request uses the exit that a stop or target trade uses: from its receipt
on it is the pending exit of the run, and nothing else about exits changes.

- It works with and without `PreTrade` and `liquidation`. There is no new setting.
- Entry signals are unchanged. A run without a request is the same as before.

Out of scope: Pine Script, reversals, several trades, partial fills, additional entries, leverage.

## Request

`CloseRequest(source_id, contract, decided_at, available_at)`: a frozen record like the others, with
`decided_at` ≤ `available_at`. Its stream time is `available_at`. Identity follows the stream rules of Task 1.3: the
same ID with the same contract and `decided_at` is a duplicate, also with another receipt time; other content is a
conflict. It names no side, quantity or price, because it always closes the one open position completely.

The request is judged when it is received, in stream order. The first rule that applies skips it:

| Reason | Condition |
|---|---|
| `FLAT` | no position is open. A pending entry is not affected |
| `RECOVERING`, `UNRESOLVED` | the account is not `HEALTHY` |
| `BEFORE_ENTRY` | `decided_at` is not after the millisecond of the entry fill |
| `LATE` | `available_at` is after `decided_at` + `signal_deadline_ms`, the deadline that entry signals have |
| `EXIT_PENDING` | an exit is already pending |

A skipped request is recorded as `SKIPPED` with `request_id`, `reason` and `decided_at`. It has no other effect and is
never tried again. Otherwise the request becomes the pending exit. As with a trigger, evidence that makes the account
`UNRESOLVED` only when that millisecond closes does not undo this. An exit that has not filled by then stays pending and
never fills. With an order delay of zero it can fill in that same millisecond, before its payments are judged.

## Exit

All rules are those of an exit triggered by a trade (Tasks 1.3, 1.9, 1.10 and 1.11):
- It is eligible `order_delay_ms` after `available_at`. From then on it fills once, completely, at the first qualifying
  quote: a long at the bid, a short at the ask. Without one it stays pending. A qualifying quote that is too small
  makes the account `UNRESOLVED` (`SIZE`).
- The first accepted exit stays with its time and reason. A later stop, target or request does not replace it.
- Until the position is flat, protection stays in place and the margin is monitored. A breach before the fill or in its
  millisecond freezes the run with the exit pending, also with `liquidation`, because an exit is pending. This
  includes a request received in the millisecond of the breach.
- A gap that starts before the fill makes the account `UNRESOLVED` (`PENDING_EXIT`), and the exit never fills. A
  request received during a gap or its recovery is skipped. After a quiet repair a new request works, also if it was
  decided during the gap.
- Funding follows the rules for the fill millisecond and for a pending exit in a frozen account.

Booked: one ledger `Fill` with ID `<run>:exit`, `reduce`, the full quantity, the price of the quote, and the taker fee
once.

Trace: the `TRIGGER`, the exit `FILL`, `EXIT_BLOCKED` and `CROSSING_OBSERVED` records are those of an ordinary exit,
with `reason` `STRATEGY` where they give the reason of the exit, and `request_id` in place of `trade_id`. The
`event_time` of the `TRIGGER` is `decided_at`. Records of exits triggered by a trade do not change.

**Journal.** Requests are stored and replayed like other records. The file format is unchanged. The engine version
changes, so earlier run files are refused.

## Acceptance

Unless stated: 10,000 USDT, long 0.05 BTC filled at 100,000 at 220, stop 98,000, no target, zero fees, order delay 200,
request decided and received at 300, bid 101,000 for 1 BTC at 500.

| Case | Expected |
|---|---|
| Base case | one exit at 101,000 at 500; gross 50; cash 10,050; flat, `HEALTHY` |
| Short, stop 102,000, ask 99,000 at 500 | one exit at 99,000; gross 50; cash 10,050 |
| Fee 0.05%, −1 effective and received at 400 | long: fees 5.025, cash 10,043.975. Short: fees 4.975, cash 10,044.025 |
| −1 effective 499, received at 600 | posts once: cash 10,049 |
| −1 effective 500; effective 501, received at 600 | uncertain, flat and `UNRESOLVED`; `AFTER_EXIT`. Cash 10,050 |
| Bid 101,000 at 400 only | fills at 500, not before |
| Bid 101,000 dated and received at 250; at 249 | age 250: fill at 500. Age 251: stays pending; the next bid, 100,500 at 700, fills: cash 10,025 |
| No bid until 700; only an ask at 500; bid withdrawn at 500, then a bid at 700 | pending until 700, one fill then |
| Bid for 0.0499 BTC at 500 | `UNRESOLVED` (`SIZE`), exit pending, no fill, cash 10,000 |
| Trade 98,000 at 350, or a second request at 350 | the exit stays: eligible 500, `STRATEGY`, first request. The second request is `EXIT_PENDING` |
| Trade 98,000 at 290, request at 300 | exit of the stop, eligible 490; the request is `EXIT_PENDING` |
| After the fill: trades at 98,000, bids, another request | no further fill or trigger; the request is `FLAT` |
| Request at 100, before the entry | `FLAT`; the entry fills at 220 and the position stays open |
| Decided at 220 or 219, received at 300; decided at 221 | `BEFORE_ENTRY`; accepted |
| Decided at 300, received at 5,300; at 5,301 | accepted; `LATE` |
| Request at 59,900, gap start at 60,000 | `UNRESOLVED` (`PENDING_EXIT`), no fill later |
| Request during a gap or in the millisecond of its repair; new request after a quiet repair | `RECOVERING`; one fill after the usual delay |

With `PreTrade`, base case of Task 1.9 (short 0.10 BTC at 100,000, stop 102,000), request at 300:

| Case | Expected |
|---|---|
| Mark 100,000 at 400, ask 99,000 at 500 | `SAFE`; one exit; cash 10,100 |
| Mark 200,000 at 400 or at 500, ask 99,000 at 500; with and without `liquidation` | `BREACH`, frozen, exit pending, no fill, cash 10,000 |
| `liquidation`, ask 199,500 at 299, mark 200,000 at 300, in either order with the request | frozen, exit pending, no liquidation |
| Same, request at 301 | liquidated at 300; the request is `FLAT` |

Also required:
- mirrored cases for the other side;
- redelivery of every record, and reopening after every call, give the uninterrupted result, also after an abrupt exit
  at every storage boundary of the filling call;
- all 477 existing tests pass unchanged.

## Results

Python 3.12.10.

- **Tests**: 491 pass in a clean copy: the 477 existing ones unchanged and 14 new. Full discovery keeps the same 602
  failure entries of the experimental replay.
- **Separate checks by Claude, not part of the repository**, on 13,930 random streams, short and long, without
  `PreTrade` and with it, with and without `liquidation`, with gaps, second gaps, repairs, breaches, payments, other
  exits, delays of 0, 5 and 200 ms, and requests anywhere, also inside a shared millisecond:
  - the reference was the engine of `ec408f2`. A target trade stood for each request that the rules above accept, and a
    trade that touches nothing for each other one. 3,938 streams were refused as invalid with the same error. In the
    other 9,992, ledger, cash, fees, funding, status, protection, pending exit and trace were equal, apart from the
    names in the records of the request. No repaired minute touched the target in these streams;
  - 2,988 requests were accepted: 938 exits filled once, 1,809 runs froze before a fill, and 241 exits were still
    pending at the end. 14,292 requests were skipped, each with the expected reason;
  - the same streams without their requests gave the same result as in `ec408f2`. Redelivery of every record, and 260
    streams with reopening after every call, gave the uninterrupted result.
- **External check with an order delay of 350 ms**, required by the owner before the push and made by Claude on
  2026-12-25 on the engine of `7b2565d`. It is not an automated test and not part of the repository. A bid of 101,000
  arrived 200 ms after the request and was replaced by one of 101,200 at 349 ms. The one exit filled at 350 ms at 101,200:
  cash 10,060, flat. The known test gaps below are unchanged by it.
- **Independent review** (fresh Critical session, read-only): PASS on 2026-12-25, without a correction of the code. It
  matched 1,140 cases of timing and eligibility, 6,240 orders of simultaneous records, 2,592 quote cases, 1,044 orders
  of competing exits, 7,488 margin cases and 704 repair orders with its own results. Without a request, 11,828 calls
  matched `ec408f2`. Its sandbox blocked 82 tests that need real files; they pass in a clean copy outside it.
  - One minor finding: this document said that an exit always stays pending if its millisecond makes the account
    `UNRESOLVED`. With an order delay of zero it can fill first. Claude reproduced it and corrected the sentence under
    Request afterwards without another review. The engine was right and was not changed.
- **Known test gaps**: 14 wrong versions that no test notices, named by the review and reproduced by Claude. The engine
  is right in all of them. No tests were added, because the owner wants such gaps to be reported separately.
  - Time: the deadline fixed at 5,000 ms; the delay of a strategy exit fixed at 200 ms; the entry time inferred from the
    decision; a request refused because its decision is older than the order delay.
  - Reason: `BEFORE_ENTRY` instead of `FLAT` in the millisecond in which the entry is due; `UNRESOLVED` before `FLAT`.
  - Account: a frozen position without a pending exit accepted; a waiting payment, a configured target or a quantity
    reduced by the sizing taken as a reason to skip.
  - Trace: no `SKIPPED` record for a second request in the millisecond of the first, for a request decided before the
    trigger of the pending exit, or for one while a target exit is pending; `trade_id` instead of `request_id` in the
    record of an observed target crossing.

## Limits

- The rules for exits of Task 1.3 stay, including the order of the stream. In particular, a request before a
  `GapStart` of the same millisecond is pending when the gap starts, and one after it is skipped.
- A request names no position. With one position per run this is unambiguous.
- A request is not evidence of a price. If a repaired minute before the request touches a level that no received trade
  touched, that touch stays unexplained (`OVERLAP`, Task 1.3), although a trade at that level would have explained it.
- Run files of earlier versions are refused, because the engine version changes.
