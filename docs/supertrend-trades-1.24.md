# Task 1.24 — Consecutive SuperTrend trades and reversals

Status: accepted by the owner on 2026-12-26, including its three decisions and all documented limitations. Published on `main` as `5972330` on
the same day with one normal fast-forward push, whose authorization is used and has expired. All three independent reviews ended with FAIL, only
for documents; there is no independent PASS. The last wrong sentence was corrected afterwards without another review, as the owner authorized
(see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

A second function next to the offline SuperTrend simulation of Task 1.23 (`docs/supertrend-replay-1.23.md`) takes one trade after another on
one account and turns a long into a short and a short into a long. It adds one decision, the intent of each signal, and reuses everything else:

| Part | From |
|---|---|
| input checks, signals, order of events, approved limits | Task 1.23 |
| one trade after another, sized from the settled cash | Task 1.13, `Config.consecutive` |
| reversal: market exit, then the opposite entry within the original deadline | Task 1.14, `Config.reversals`, `Signal.reverse` |
| a quote serves only one fill | Task 1.15 |
| explicit direction | Task 1.17 |

The replay engine, its journal and the ledger do not change, so the engine version stays the same. The simulation with a single trade stays as
it was. The strategy stays inactive.

Out of scope: Hull Suite, partial exits, simulated liquidation, gaps, leverage above 1×, other execution or accounting models, live data, a
strategy framework.

## Interface

`btclab/supertrend_replay.py` gets one more function: `run_supertrend_trades(run_id, config, opening_cash, minutes, market)`. Arguments, checks
and result are those of `run_supertrend`, with one difference: its `Config` must have `consecutive` and `reversals` switched on.
`run_supertrend` still refuses both options. The caller advances the returned run, as before. Task 1.26 adds the optional argument `recovery`
for one gap while the account is flat (`docs/gap-recovery-1.26.md`), and Task 1.27 allows an open position (`docs/open-gap-recovery-1.27.md`).
Task 1.29 adds separate functions that store such a run and resume it after a restart (`docs/supertrend-restart-1.29.md`).

## Rules

Only rule 3 is new. The other rules name what comes from the accepted tasks; where this text is shorter than their documents, those documents
count.

1. **Input.** Rules 1 to 10 of Task 1.23 apply, except for the two options and the limit of one trade.
2. **State before a signal.** Everything that is due before the millisecond of the signal is processed first, also without any new record. Then the
   market records of that millisecond are received. Orders that are due in this millisecond are executed after all its records, so they come
   after the signal.
3. **Intent.** A signal is *opposite* if the account has a position in the other direction at this point. Only the real position counts, never an
   earlier signal, because its entry may have failed or a stop may have closed the trade. An opposite signal is given to the replay as a
   reversal, every other one as an ordinary signal.
4. **Checks.** The replay then checks each signal in this order, and the first line that applies decides. After lines 1 to 6 or a failed entry
   attempt the same signal is not tried again.

   | | Condition | Result |
   |---|---|---|
   | 1 | the account is frozen | `MISSED`, `UNRESOLVED` |
   | 2 | the deadline of the signal has passed | `MISSED`, `LATE` |
   | 3 | opposite, and an exit is pending | `IGNORED`, `EXIT_PENDING` |
   | 4 | opposite, and the open trade was entered in the millisecond in which the signal's candle ended, or later | `IGNORED`, `BEFORE_ENTRY` |
   | 5 | a position in the same direction is open | `IGNORED`, `POSITION_OPEN` |
   | 6 | an entry is pending | `IGNORED`, `ORDER_PENDING` |
   | 7 | opposite | the closing order of a reversal is accepted |
   | 8 | the account is flat | entry attempt |

5. **Entry attempt.** It follows Tasks 1.8, 1.13 and 1.15 and can fail: both checks need a fresh mark, and the fill needs a fresh quote that is large
   enough and dated after the last fill on its side. Its size starts from the requested quantity of the `Config`, and its risk budget is 2.5 % of
   the cash of the flat account at the decision. An attempt that fails leaves the account flat.
6. **Reversal.** It follows Task 1.14. The closing order is for the whole position. When the millisecond of its fill is over, the result and the
   fee are booked, and Task 1.13 has decided for each payment received by then whether it counts. Then lines 1 and 2 are checked again for the
   same signal. If neither applies, the opposite entry attempt follows, with its first check at the close of the signal's candle.
7. **Deadline.** It counts from the end of the 5m candle of the signal and never starts again. Neither the deadline nor an opposite entry that
   became impossible nor a later signal cancels an accepted closing order.
8. **Position.** There is never more than one position, no target and no exit at the end of the data: an open position stays open with its fallback
   stop. A later payment does not change the size or the stop of a trade that is already open.

Two cases of a stop close to a signal against the open trade: if the stop exit has filled one millisecond before the signal, the account is flat,
and the signal can reach line 8. If the stop has been triggered before the signal is checked, but its exit is due in the millisecond of the
signal or later or still waits for a quote, the signal gets no further than line 3 and is lost.

## Example

The simulated account of Task 1.23: 10,000 USDT, request 0.2 BTC, taker fee 0.05 %, 1×. Candle 1 opens at 2024-03-01 12:00 UTC. Prices of the 5m
candles in USDT:

| 5m candle | Open | High | Low | Close | Flip |
|---|---|---|---|---|---|
| 1–10 | 100,000 | 100,100 | 99,900 | 100,000 | |
| 11 | 100,000 | 100,000 | 98,900 | 99,000 | short |
| 12 | 99,000 | 99,100 | 97,900 | 98,000 | |
| 13 | 98,000 | 98,100 | 96,900 | 97,000 | |
| 14 | 97,000 | 97,100 | 95,900 | 96,000 | |
| 15 | 96,000 | 98,300 | 96,000 | 98,200 | long |
| 16 | 98,200 | 99,300 | 98,100 | 99,200 | |
| 17 | 99,200 | 100,300 | 99,100 | 100,200 | |
| 18 | 100,200 | 101,300 | 100,100 | 101,200 | |
| 19, 20 | 101,200 | 101,400 | 101,000 | 101,200 | |
| 21 | 101,200 | 101,200 | 98,500 | 98,600 | short |
| 22, 23 | 98,600 | 98,700 | 98,400 | 98,600 | |
| 24 | 98,600 | 102,400 | 98,600 | 102,300 | long |
| 25 | 102,300 | 102,600 | 102,200 | 102,500 | |

| | Trade 1 | Trade 2 | Trade 3 | Trade 4 |
|---|---|---|---|---|
| Direction | short | long | short | long |
| Opened by | signal of candle 11 | reversal, candle 15 | reversal, candle 21 | signal of candle 24, flat after the stop |
| Risk budget | 250 | 251.7140438875 | 252.5049154875 | 246.1116769875 |
| Entry | 99,000 | 98,190 | 98,600 | 102,290 |
| Quantity in BTC | 0.1009 | 0.1024 | 0.1023 | 0.0961 |
| Fallback stop | 101,377.5 | 95,838.9 | 100,968.4 | 99,840.1 |
| Closed by | reversal | reversal | stop, inside candle 24 | open at the end |
| Exit | 98,210 | 98,590 | 101,000 | |
| Fees, entry and exit | 4.99455 + 4.9546945 | 5.027328 + 5.047808 | 5.04339 + 5.16615 | 4.9150345 |
| Payment during the trade | −1.20 | +0.75 | 0 | |
| Net result | +68.5617555 | +31.634864 | −255.72954 | |
| Cash afterwards | 10,068.5617555 | 10,100.1966195 | 9,844.4670795 | 9,839.552045 |

T is the end of the candle of a signal; each signal is available at T. An entry from a flat account fills at T + 210 ms. A reversal closes at
T + 200 ms, decides the opposite entry in the same millisecond at the close of the candle, and fills it at T + 410 ms. Each entry has a mark equal
to the close in the millisecond of its decision, a mark equal to the entry price 200 ms later, and its quote in the millisecond of the fill. The
payments arrive at T + 1,000 ms, the first one while trade 1 is open, the second one while trade 2 is open. The stop of trade 3 is triggered by a
trade at 100,968.4 30 seconds after the start of candle 24 and filled 200 ms later. Every quote has enough size.

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). The first fresh Critical inspect review ended with FAIL on 2026-12-26 with five
  findings, all in documents: four sentences of this specification that were wrong or left out a condition, and one missing authorization in the
  records of Task 1.23. It found no error in the module or the tests and calculated the example independently with the same numbers. The first of
  the two allowed corrections changed only documents. The second fresh review also ended with FAIL on 2026-12-26, with three findings, all in this
  specification: rules of the replay repeated without their conditions or their order. It also found no error in the module or the tests. The second
  correction changed only documents; the rules now follow the order in which the replay checks a signal.
- The third fresh review ended with FAIL on 2026-12-26 for one sentence of rule 8: "Later payments change the cash" is too general, because a
  payment that applies to no trade is excluded and one that rounds to zero changes nothing. It confirmed that the eight earlier findings are
  resolved, and found no error in the module or the tests and no missing required test.
- All nine findings of the three reviews concerned documentation. All three FAIL verdicts stand as recorded; no independent PASS is claimed. Both
  allowed corrections were used. The owner then authorized, as an explicit exception only for documentation, the correction of the last sentence
  and one local commit without another independent review. The module and the tests stayed unchanged; they are the ones that all three
  reviews examined.
- 676 supported tests pass in a clean copy: 76 ledger, 440 research, 30 sizing, 15 margin, 10 pre-trade, 19 candles, 17 indicators, 10 SuperTrend,
  10 Hull Suite, 34 for the simulation with a single trade and 15 for this task. The 661 earlier ones are unchanged.
- The experimental replay (`tests/replay/`, not published) keeps the same 602 failure entries. It is not part of the supported tests.
- The engine version is unchanged. A run file written with `664424e` opens and continues. The example through a run file that is closed and
  opened again after every call ends in the same state.
- The example was calculated independently with fractions and agrees in every number.
- A separate simulator, written from the specifications, agrees with the function in 11,570 random runs with more than 13,000 entries, 6,900 closing
  fills of reversals and 4,200 stop exits: fills, reasons, cash, position and stop; in runs that froze, fills and status. The runs include late
  minutes, last minutes of the opposite color, missing, old, small and worse quotes, payments, and exits and entries that are due just before, at
  and just after a signal.
- `run_supertrend` gives the same result or error as in `664424e` in 1,806 random calls, 267 of them with an error.
- The new tests do not notice at least 14 wrong variants; the reviews found 11 of them. The exact total is not confirmed. The function is right in
  these cases:
  - the direction taken from the color of the last minute; no reversal one millisecond after the entry; the state not brought up to date if a
    record arrived one millisecond before the signal; no signal after four decisions; no reversal below 9,000 USDT;
  - a reversal only with the default order delay; no signal if the processing and order delays are zero;
  - signals or marks of the same millisecond in reverse order, and a refused deadline of zero. The tests of Task 1.23 notice these three if the
    mistake is in the part that both functions share;
  - a missing reversal flag for a signal of a frozen account, which is missed either way; no signal for a contract other than the one in the
    tests; a fixed processing delay of 10 ms; a valid opening balance of 9,500 USDT replaced by 10,000.

## Limits

- A signal that meets a pending exit or arrives too late is lost. The trend of SuperTrend and the position of the account can then differ. The
  directions of the signals alternate, so the signal after a lost opposite one has the direction of a position that is still open and does not close
  it. The original strategy has no protective stop and turns its position at each flip in its date window, so its results can differ.
- The opposite entry is not checked in advance. Even if it cannot succeed, the closing order stays.
- The deadline applies to the decision. The opposite fill follows after the order delays and can be later than the deadline.
- An entry at a price worse than the close of the candle fails the second check, apart from rounding for shorts (Task 1.23). For a reversal the
  price also has the time until the closing fill to move away.
- The stop is a trigger and not a guaranteed price, so a trade can lose more than its budget. Several losses in a row add up.
- The limits of Tasks 1.13 to 1.15 and 1.23 remain, among them: a nonzero payment that takes effect in the millisecond of a fill freezes the run,
  and records are recognized by their ID.
- No parity with TradingView is claimed; the signal comparison (A9) is open. The prices, quotes, marks, payments, fees and delays are synthetic and
  say nothing about the profitability of the strategy.
