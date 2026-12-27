# Task 1.26 — SuperTrend: recovery from one gap while flat

Status: accepted by the owner on 2026-12-27, including its three decisions and all documented limitations. Published on `main` as `3a9f207` on
the same day with one normal fast-forward push, whose authorization is used and has expired. The first independent review ended with FAIL, the
second one, of the final version, with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and interface

The offline SuperTrend simulation with several trades (`docs/supertrend-trades-1.24.md`) can now recover from one declared gap in the market
data while the account is flat. The replay already has the parts for this (Task 1.3, "Gap and recovery"); its code, its journal and the ledger
do not change. The strategy stays inactive.

`run_supertrend_trades(run_id, config, opening_cash, minutes, market, *, recovery=())`

`recovery` is a list or tuple with one `GapStart`, one `GapEnd` and one `Backfill` with the missing minutes. Without it nothing changes. In
`market` these records are refused as before.

## Rules

1. **Declared gap.** Only `recovery` declares a gap. A minute that is merely late is treated as in Task 1.23: its signal can still trade within the
   deadline. A missing minute that is in neither `minutes` nor the `Backfill` is refused.
2. **History.** The bars of the `Backfill` count as minutes that arrived at its `discovered_at`. Candles, ATR and SuperTrend are calculated from all
   minutes together, with the earlier history, and keep the real times of arrival. Nothing is filled in or started again.
3. **Flat account.** If a position is open when the gap starts, the call is refused; since Task 1.27 it is recovered instead
   (`docs/open-gap-recovery-1.27.md`). An entry that is still pending then is cancelled by the replay (`MISSED`, `GAP`).
4. **Complete history.** At `discovered_at` every final minute that has ended by then must have arrived, from the first supplied minute through the
   latest completed one. Otherwise the call is refused. The recovery ends with the millisecond of `discovered_at`.
5. **Missed signals.** A signal that arrives from the start of the gap to the end of the recovery is recorded as `MISSED` and never trades, also
   within its deadline. Because of rule 4, no signal of a candle that has ended by then can arrive later, wherever its missing minute was.
6. **Resuming.** Signals of later candles are treated as usual. This includes a candle that contains the gap, if the recovery ended before the end
   of that candle. Quotes and marks from before the gap or dated inside it do not count, so an entry needs new ones.
7. **Repeated and wrong records.** The same record with the same ID again, also with a later `discovered_at` or its bars in another order, has no
   further effect. A copy under another ID, a second gap or repair, an incomplete repair and conflicting minutes raise `ResearchError`. So does a
   last trade outside the prices of its repaired minute, also if it lies outside the gap itself. The replay makes its own checks of the repair (Task
   1.3) while the run processes the records; if it refuses the repair, the caller gets no run either.

## Example

The account and candles 1 to 21 of Task 1.24, but candle 1 opens at 11:10 UTC on 2024-03-01, so candle 11 covers 12:00 to 12:05. In each candle
the first two minutes stay at the open and the last two at the close; the third one runs from the open through the high and the low to the close.
Each entry has marks and a quote at the times and prices of Task 1.24. The same is there for a short entry at 99,000 from 12:05:01 on, so only
the recovery prevents it.

| UTC | Event |
|---|---|
| 12:02:00 | `GapStart`; the minute 12:02 is missing |
| 12:03:00 | `GapEnd` |
| 12:05:00 | the last minute of candle 11 arrives on time; the candle is still incomplete |
| 12:05:01 | `Backfill` with the minute 12:02. Candle 11 turns the trend: short at 99,000, available now, `MISSED` (`RECOVERING`) |
| 12:25:00 | long signal of candle 15 at 98,200, account flat, risk budget 250 |
| 12:25:00.210 | entry of 0.1017 BTC at 98,190, fee 4.9929615, fallback stop 95,838.9 |
| 12:55:00 | short signal of candle 21 at 98,600: reversal |
| 12:55:00.200 | exit at 98,590, fee 5.0133015. Net result +30.673737, cash 10,030.673737, new risk budget 250.766843425 |
| 12:55:00.410 | short entry of 0.1016 BTC at 98,600, fee 5.00888, fallback stop 100,968.3. It stays open; cash 10,025.664857 |

ATR, bands, trend and flips of all candles are those of the uninterrupted history. Only the time of availability of candle 11 differs. If the
minute 12:02 arrives at 12:05:01 without a declared gap, the short signal is decided at once and fills at 12:05:01.210.

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). The first fresh Critical inspect review ended with FAIL on 2026-12-26 with six
  findings. One was blocking: a last trade beside the gap could contradict its repaired minute unnoticed, and a trade could follow from wrong
  indicators. One was important: the recovery waited for late minutes and changed the `discovered_at` that the replay received. Four were minor,
  in documents. It calculated the example independently with the same numbers. The first of the two allowed corrections added the check of the
  trades, replaced the waiting by rule 4 and corrected the documents.
  The second fresh review, of the complete result, ended with PASS on 2026-12-27 without a finding.
- 712 supported tests pass in a clean copy: the 690 earlier ones, unchanged, and 22 new. The experimental replay (not published, not part of the
  supported tests) keeps the same 602 failure entries.
- The engine version is unchanged. A run file written with `a8a8c00` opens and continues. The example through a run file that is opened again
  after every call ends in the same state.
- The example was calculated independently with fractions and agrees in every number.
- A separate simulator agrees in 3,352 random runs with a gap. 779 signals were missed and none of them traded. Calls were refused as expected:
  653 for an open position, 583 for a trade outside its repaired minute and 401 for an incomplete history.
- Without `recovery`, `run_supertrend` and `run_supertrend_trades` give the same results and errors as in `a8a8c00` in 1,710 and 1,584 random calls.
- The new tests do not notice at least 28 wrong variants, each in calls with a gap; the exact total is not confirmed. The function is right in
  these cases:
  - refused gaps and repairs: a gap shorter than a second or, with edges inside a minute, over several minutes; a repair more than ten minutes
    later or for the whole history; repaired minutes without a volume or delivered live in the same millisecond; an account that is already
    frozen; a pending opposite entry of a reversal;
  - an identical record under another ID accepted;
  - other data: payments during the recovery, withdrawn quotes, trades and marks that arrive late ignored; simultaneous quotes in another order;
    asks that are too small accepted;
  - settings fixed at the values of the tests: order and processing delay, lifetime of the entry, fee, opening balance, quantity, minimum quantity,
    tick, maintenance rate, gap allowance; delays or a deadline of zero refused; an age of quotes below 250 ms raised to 250 ms.

## Limits

- One gap and one repair, only for `run_supertrend_trades`; an open position only since Task 1.27. `run_supertrend` and
  `strategy_signals` take no `recovery`, the Hull Suite simulation does since Task 1.28. A restart of the process follows in Task 1.29, for
  Hull Suite in Task 1.30. This is not a complete recovery from gaps.
- The repair must be known when the simulation starts. An unrepaired gap is refused.
- The recovery does not wait. If a minute that has already ended arrives only after the repair, the call is refused.
- No parity with TradingView is claimed; the signal comparison (A9) is open. All values are synthetic and say nothing about profitability.
