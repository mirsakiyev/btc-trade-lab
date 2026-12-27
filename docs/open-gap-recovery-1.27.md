# Task 1.27 — SuperTrend: recovery from one gap with an open position

Status: accepted by the owner on 2026-12-27, including its three decisions and all documented limitations. Published on `main` as `9a65873` on
the same day with one normal fast-forward push, whose authorization is used and has expired. The first independent review ended with FAIL, the
second one, of the final version, with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and interface

`run_supertrend_trades(..., recovery=...)` of Task 1.26 (`docs/gap-recovery-1.26.md`) no longer refuses a position that is open when the gap starts.
The replay has had the rules for this since Task 1.3 (`docs/research-replay-1.3.md`, "Funding" and "Gap and recovery"), and they now apply. There
is no new function, setting or formula. The replay, its journal and the ledger do not change. Runs without `recovery` and runs that are flat when
the gap starts do not change either. The strategy stays inactive.

## Rules

1. **Input.** Rules 1, 2, 4 and 7 of Task 1.26 also hold with an open position. So an incomplete or conflicting repair, or one that a last trade
   contradicts, refuses the whole call.
2. **Position.** Quantity and stop stay those from before the gap. An entry that would fill in the millisecond of `GapStart` or later is cancelled,
   as before.
3. **Outcome.** The replay compares the stop with the minutes of the `Backfill` and decides when the millisecond `discovered_at` ends (steps 3 to 9 of
   Task 1.3). Either no minute that overlaps the gap shows a touch and the position stays with its stop (`NO_HIT`), or the exit is booked once
   (`RECONSTRUCTED_ESTIMATE`), or the evidence is ambiguous and the account freezes with position and stop (`UNRESOLVED`). A touch in a repaired
   minute beside the gap is judged by step 5 and never books an estimated exit. After `NO_HIT` a last trade that was kept until then can still
   trigger a normal exit with a quote (step 6). The account can also freeze earlier, for example because an exit is already pending when the gap
   starts, or because of a margin breach (Tasks 1.9 and 1.11) at a mark dated after the gap and received before the repair.
4. **Estimated exit.** Reference, allowance, rounding and fee follow step 8 of Task 1.3. The allowance is `Config.gap_allowance`, an explicit
   synthetic assumption and not a calibrated cost. The sizing of each entry already counts it (Task 1.8). The trace names the minute of the touch
   and the time of discovery, never an exact time of the touch.
5. **Missed signals.** Rule 5 of Task 1.26 stays. A missed opposite signal neither closes nor reverses the position, also not later. The position can
   then stand against the trend until its stop or a later opposite signal closes it.
6. **Resuming.** Unless the account is frozen, signals of later candles are treated as usual after the recovery, with new quotes and marks (rule 6 of
   Task 1.26). The next trade is sized from the cash that is left. A frozen account takes no further trade.

## Example

Two separate accounts with 10,000 USDT, a taker fee of 0.05 %, 2.5 % risk, 1× and an allowance of 12.34 USDT per BTC. Times are UTC on 2024-03-01.
All signals are calculated from the minutes of the 5m candles. Prices are open/high/low/close.

| | LONG | SHORT |
|---|---|---|
| Ten quiet candles | 100,000/100,100/99,900/100,000 | 100,300/100,400/100,200/100,300 |
| Next candles until 12:10 | 100,000/100,000/98,900/99,000 and 99,000/100,600/99,000/100,479 | 100,300/100,300/99,400/99,509 |
| Signal at 12:10:00, requested quantity | long at 100,479, 0.0965 BTC | short at 99,509, 0.096 BTC |
| Entry at 12:10:00.210, fee | 100,470, 4.8476775 | 99,515, 4.77672 |
| Fallback stop | 98,000 | 102,000 |
| Minute 12:10 | 100,479/100,500/100,300/100,400 | 99,509/99,600/99,500/99,600 |
| Minute 12:11 | 100,400/100,400/99,600/99,700 | 99,600/100,300/99,600/100,300 |
| Minute 12:12, missing | 99,700/99,700/98,900/99,000 | 100,300/101,100/100,300/101,000 |
| Minute 12:13, missing | three cases, see below | three cases, see below |
| Minute 12:14 | from the close before to 98,510 | from the close before to 101,490 |
| Candle 12:15 to 12:20 | 98,510/101,600/98,510/101,500 | 101,490/101,490/98,800/98,900 |

| UTC | Event |
|---|---|
| 12:11:30 | payment −1.20, posted |
| 12:12:00 | `GapStart` |
| 12:14:00 | `GapEnd` |
| 12:14:10 | payment +0.80, effective 12:12:30: waits for the repair |
| 12:14:20 | payment −0.50, effective now: waits for the repair |
| 12:15:01 | `Backfill` with both minutes. The candle turns the trend against the position. This signal is `MISSED` (`RECOVERING`), although its deadline has not passed and new quotes and marks are there. Then the outcome below |
| 12:20:00 | signal in the original direction: ignored if the position is still open, otherwise a new trade |

| Minute 12:13 | Outcome | Exit price | Exit fee | Net result without payments | Cash at 12:15:01 |
|---|---|---|---|---|---|
| LONG 99,000/99,000/98,500/98,600 | position stays | | | | 9,994.2523225 |
| LONG 99,000/99,000/98,000/98,300 | closed, reference 98,000 | 97,987.6 | 4.7279017 | −249.1271792 | 9,750.4728208 |
| LONG 97,500/98,400/97,400/98,300 | closed, reference 97,500 | 97,487.6 | 4.7037767 | −297.3530542 | 9,702.2469458 |
| SHORT 101,000/101,500/101,000/101,400 | position stays | | | | 9,994.32328 |
| SHORT 101,000/102,000/101,000/101,700 | closed, reference 102,000 | 102,012.4 | 4.8965952 | −249.4237152 | 9,750.1762848 |
| SHORT 102,500/102,600/101,600/101,700 | closed, reference 102,500 | 102,512.4 | 4.9205952 | −297.4477152 | 9,702.1522848 |

The payment of +0.80 is posted in every case, the one of −0.50 only if the position stays, because it takes effect after the minute of the exit. If
the +0.80 takes effect at 12:13:30 instead, its order relative to a touch is unknown: in the four cases with a touch no exit is booked, and the
account is `UNRESOLVED`.

After the exact touch the signal of 12:20:00 opens a new trade from the reduced cash: LONG 0.096 BTC at 101,490 with a risk budget of 243.76182052 and
the stop 99,073.5, SHORT 0.096 BTC at 98,910 with 243.75440712 and 101,326.5. If the position stays, a later opposite signal can reverse it.

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). The first fresh Critical inspect review ended with FAIL on 2026-12-27 with two
  minor findings, both in documents: rule 3 described `NO_HIT` too broadly, and `PROJECT_STATE.md` named the reference of the estimated exit as its
  price. It found no error in the module or the tests and calculated all six cases of the example with the same numbers. The first of the two
  allowed corrections changed only documents. The second fresh review, of the complete result, ended with PASS on the same day without a finding.
- 725 supported tests pass in a clean copy: the 712 earlier ones, of which two have the changed expectations of decision 1, and 13 new. The
  experimental replay (not published, not part of the supported tests) keeps the same 602 failure entries.
- The example was calculated independently with fractions and agrees in every number, for LONG and SHORT.
- A separate simulator agrees in 2,740 random runs. In 1,049 gaps a position was open: 505 times it survived the recovery, 229 times an
  estimated exit was booked, and 315 times the account was frozen. 53 missed signals were opposite to the open position, and none of them traded.
- In 1,500 random calls, every result and every other error of `3a9f207` is unchanged. Only the 351 calls that it refused because of the open position
  differ.
- The engine version is unchanged. Run files of the six example cases, written by `3a9f207` up to the middle of the gap, open and end in the same
  state.
- The tests do not notice at least 25 wrong variants, each in calls with a gap; the exact total is not confirmed. The function is right in these
  cases:
  - refused: a gap of more than an hour, a repair more than ten minutes later, repaired minutes without a volume, an account that is already frozen
    when the gap starts, a gap in the fourth or a later open trade, a requested quantity of 1 BTC or more;
  - settings fixed at the values of the tests: order and processing delay, maintenance rate, quantity step, opening balance;
  - ignored: withdrawn quotes, payments that arrive more than 200 seconds late, marks of 200,000 or more, which can breach the margin of a
    short, an opposite signal in the first millisecond after the recovery;
  - a payment of zero counted as 1 USDT;
  - ten more that the second review named. Refused: a repaired open below the allowance, two repaired minutes with a touch, a touch beside the gap
    that a last trade explains, a reversal of which only the closing part has filled, a position that was reversed one millisecond before the gap.
    Ignored: a last trade that touches the stop exactly at the end of the gap or at the entry, a payment received at the start of the gap or
    effective at the entry, a last trade that contradicts the live minute of a signal first known with the repair.

## Decisions for the owner

1. The existing argument `recovery` covers the open position, without a switch. Two tests of Task 1.26 that required the refusal of an open position
   now expect the new outcome.
2. An incomplete or conflicting repair, or one that a last trade contradicts, refuses the call, also with an open position. A valid repair whose
   evidence is ambiguous gives an `UNRESOLVED` run instead.
3. Only the minutes of the `Backfill` are compared with the stop. For every other minute, also between the end of the gap and the repair, a stop
   needs a `Trade` record, as in a run without a gap.

## Limits

- One gap and one repair, here only for `run_supertrend_trades`; Hull Suite follows in Task 1.28 (`docs/hull-gap-recovery-1.28.md`) and
  a restart of the process in Task 1.29 (`docs/supertrend-restart-1.29.md`). More gaps, partial fills and simulated liquidation are not covered.
  This is not a complete recovery from gaps.
- An estimated exit assumes that the whole position could be closed at the modelled price. The allowance is not calibrated.
- A frozen account cannot be resolved later.
- No parity with TradingView is claimed; the signal comparison (A9) is open. All values are synthetic and say nothing about profitability.
