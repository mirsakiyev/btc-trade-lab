# Task 1.23 — SuperTrend in the offline research replay

Status: accepted by the owner on 2026-12-26, including its seven decisions and all documented limitations. Published on `main` as `664424e` on the
same day with one normal fast-forward push, whose authorization is used and has expired. All three independent reviews ended with FAIL; there is no
independent PASS. The third one confirmed the module and its tests and failed only for two sentences of this document. The owner authorized their
correction and the local commit without another independent review (see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

The first complete simulated trade of a strategy: from one-minute candles through a calculated SuperTrend signal (#02, Day, 5m), sizing, entry,
protection, stop exit and fees to the final account equity. It connects accepted parts and adds no calculation of its own:

| Part | From |
|---|---|
| 5m candles from final minutes | Task 1.19, `aggregate` |
| ATR, bands, trend, date window, signals | Tasks 1.20 and 1.21, `supertrend` |
| direction of a signal | Task 1.17, `Signal.direction` |
| decision, orders, protection, exit | Task 1.3, `ResearchRun` |
| sizing, fallback stop, both entry checks | Tasks 1.5 to 1.8, `PreTrade` |
| margin of the open position | Tasks 1.9 and 1.11 |
| cash, fees, profit and loss | Task 1.1, the ledger |

None of these parts changes, so the engine version stays the same and existing run files can still be opened. The strategy stays inactive: this
is an offline simulation with synthetic data and no permission to trade.

Out of scope: Hull Suite, consecutive trades and reversals, other execution or accounting models, leverage above 1×, gaps and their repair,
live data, a strategy framework. Task 1.24 adds consecutive trades and reversals as a second function (`docs/supertrend-trades-1.24.md`); the
simulation described here stays as it is.

## Interface

`btclab/supertrend_replay.py`, standard library plus the parts above.

- `run_supertrend(run_id, config, opening_cash, minutes, market)` is the simulation. It calculates the signals from the minutes, creates one
  `ResearchRun`, processes signals and market records in the order of their availability, and returns the run. The caller advances it, as
  before, until everything that is due has been executed. Neither a signal nor a run can be passed in. Whatever the caller sends to the
  returned run later follows the rules of the replay alone.
- `strategy_signals(minutes, *, contract)` shows the signals of the same minutes. It returns a tuple with one frozen `StrategySignal` for each
  eligible signal, in the order of the candles: `candle`, the 5m `Candle`; `result`, its `SuperTrend` record; and `signal`, the `Signal` for the
  replay. It is for inspection. Both functions use the same private calculation, and `run_supertrend` does not accept signals from outside.

`minutes` are the same `(MinuteBar, available_at)` tuples as for `aggregate`. `market` is a list or tuple of `Quote`, `Mark`, `Trade` and
`Settlement` records.

## Rules

1. **Minutes.** The basis is `last`. Every final minute from the first to the last one must be there; otherwise the call is refused. Forming
   minutes do not count (Task 1.19). An incomplete 5m interval at the beginning or the end gives no candle.
2. **Signals.** Only a record of `supertrend` with a `signal` gives a `Signal`. Warm-up, a candle without a flip and a flip outside the date
   window give nothing. Every signal names its direction, so the replay never has to choose one by the color of a candle.
3. **Direction.** `"long"` or `"short"` of the record becomes `Signal.direction`, whatever the color of any candle.
4. **Candle of the signal.** The replay works with minutes. The signal carries the genuine last final minute of the 5m candle with its ID, prices
   and times. It ends when the 5m candle ends and has the same close. So the price of the decision is the close of the 5m candle, and the
   deadline counts from its end. If that minute was delivered several times with the same data, the earliest delivery counts, and among
   simultaneous ones the smallest ID.
5. **Identity.** The ID of a signal is `supertrend:<contract>:5m:<start>` with the start of the 5m candle in milliseconds. It appears in the trace
   of the replay and leads back to the candle. All minutes, market records and signals share one set of IDs. IDs that begin with
   `supertrend:` are reserved for the signals, and a minute or market record with such an ID is refused. The same ID with other content, also
   for a minute and a market record, raises `ConflictError`, a `ResearchError`.
6. **Availability.** `available_at` of the signal is that of the SuperTrend record: the latest arrival of all minutes that its history needs. A
   late minute therefore can make a signal too late, and it is never dated back. The replay then records `MISSED` with the reason `LATE`,
   unless the account is already `UNRESOLVED`; in this case that is the reason.
7. **Order of events.** All records are processed by `available_at`. Records with the same time keep the given order, and market records
   come before signals. The replay treats a repeated record as before: the same ID with the same content has no further effect.
8. **Approved limits.** The `Config` must have `PreTrade` with preset `day` and 2.5 % risk, no strategy stop and no target for long and short,
   market orders and triggers on the last price, and none of the options `liquidation`, `consecutive`, `reversals` and `partial_exits`. Its
   `signal_deadline_ms` may be at most 5,000; a smaller one counts. Its other values are the assumptions of the simulation. So each run
   takes at most one trade, always 1×, protected by the fallback stop.
9. **Refused input** raises `ResearchError`: everything that `aggregate`, `supertrend` and the constructor of `ResearchRun` refuse, a missing
   minute, a `Config` outside these limits, and in `market` anything but the four kinds of records for the contract of the `Config`, with trades
   of the basis `last`. The `Config`, every minute and every market record are copied once from their stored fields, which must be there and
   have plain types; candles, signals and the run use only these copies. All of this is checked before the run is created. While the run
   processes the records, extreme amounts can still cause an error of the reused parts. It passes unchanged, for example the `MarginError` of
   Task 1.9 for payments of 10^19 USDT or more in total, and the caller gets no run.
10. **No gaps.** `GapStart`, `GapEnd` and `Backfill` are refused in `market`. The gap check of the replay looks only at the minute that a signal
    carries, not at the other four minutes of its 5m candle or at earlier ones. So it could not notice a gap there. Recovery for signals of
    higher timeframes needs its own task; Tasks 1.26 and 1.27 cover one gap in the simulation with several trades.

## Simulated account in the tests

10,000 USDT, preset Day, 2.5 % planned risk, maintenance rate 0.5 %, always 1×. Requested quantity 0.2 BTC, step and minimum 0.0001 BTC, tick
0.1. Taker fee 0.05 % for both sides, no allowance for gaps, the default delays of the replay: 10 ms processing, 200 ms order delay, 500 ms
lifetime of the entry, 250 ms age of quotes and marks, 5,000 ms deadline. No strategy stop and no target, so the replay derives the fallback
stop from the rest of the risk budget. SuperTrend bands are never used as a stop. These are assumptions, not values of an exchange.

## Example

One price series of thirteen 5m candles, each made of five minutes. Prices in USDT:

| 5m candle | Open | High | Low | Close | Open of its last minute | Flip |
|---|---|---|---|---|---|---|
| 1–10 | 100,000 | 101,000 | 99,000 | 100,000 | 100,000 | |
| 11 | 100,000 | 100,000 | 94,000 | 94,000 | 95,000 | |
| 12 | 94,000 | 95,000 | 92,000 | 93,000 | 92,000 | short |
| 13 | 93,000 | 103,000 | 93,000 | 102,000 | 103,000 | long |

The last minute of candle 12 is green and that of candle 13 is red, so the color would give the opposite side. The two runs are independent. In
the first one candle 13 opens at 2018-09-01 00:00 UTC, so the flip of candle 12 lies before the date window and gives no signal. In the second
one candle 1 opens at 2024-03-01 12:00 UTC, and the later long signal of candle 13 is ignored, because the attempt is used. T is the end of the
candle with the signal. Trades and quotes after it lie inside the next candle; after candle 13 the tests add one with the prices 102,000,
102,000, 99,500 and 100,000.

| | Long | Short |
|---|---|---|
| Signal, available at T | candle 13, long | candle 12, short |
| Mark for the decision, at T − 5 ms | 101,995 | 93,005 |
| Decision at the close | 102,000 | 93,000 |
| Approved quantity, limited by the funds | 0.0979 BTC | 0.1074 BTC |
| Fallback stop | 99,547.2 | 95,233.6 |
| Mark for the second check, at T + 200 ms | 101,985 | 93,015 |
| Entry at T + 210 ms | ask 101,990 | bid 93,010 |
| Entry fee | 4.9924105 | 4.994637 |
| Trade at the stop at T + 30,000 ms | 99,547.2 | 95,233.6 |
| Exit at T + 30,200 ms | bid 99,540 | ask 95,240 |
| Exit fee | 4.872483 | 5.114388 |
| Profit and loss before fees | −239.855 | −239.502 |
| Final equity, flat | 9,750.2801065 | 9,750.388975 |

## Results

Python 3.12.10.

- **Tests**: 661 pass in a clean copy: the 627 existing ones unchanged and 34 new. Separately, the experimental replay keeps the same
  602 failure entries.
- **Run files**: the engine version of the run journal is the same, and a sample file written by the engine of `180e91a` opens and can be
  continued.
- **Separate checks by Claude of the final version, not part of the repository**, all without a difference:
  - 4,209 random runs, 408 of them with entry and exit, against an own simulator of signals, sizing, stop, fills, fees and cash;
  - both examples through a `RunJournal` that was reopened after every call;
  - 3,126 inputs with one field replaced or deleted: a refusal with `ResearchError` or a regular result;
  - all inputs of the earlier findings, and the deadline at its limit and one millisecond later for settings from 0 to 5,000 ms.
- **Time**: the signals of 30 days of minutes (43,200) take about 3 to 4 seconds.
- **Independent reviews** (fresh Critical sessions, read-only). All three verdicts are FAIL and stay as recorded. Each review confirmed every number
  of both examples. The sandbox blocked 91 existing tests that need temporary files; they pass in a clean copy outside it.
  - The first, FAIL, seven findings: the interface of that version accepted ready-made signals and runs, so inconsistent ones could be traded.
  - The second, FAIL, seven findings: minutes were read twice, a longer deadline was accepted, conflicts of IDs were missed or found too late, a
    check for missing fields could be misled, and two statements of this document were wrong. A session before it had been stopped by the
    provider's content filter without a verdict; the review was repeated with the same brief.
  - The third, FAIL, only for two sentences of this document: the reason of a late signal in an unresolved account, and the relation of the two
    public functions. It confirmed that all 14 earlier findings are resolved, and found no wrong signal, direction, time, booking or final
    equity.
- **Corrections**: three, all in the module and its tests. The first came before the first review, the second replaced the interface, and the third
  was an explicit exception of the owner to the limit of two. After the third review the owner authorized, as another explicit exception, the
  correction of the two sentences, only in documents, and one local commit, both without another independent review. The module and the tests stayed
  unchanged after the third review and were published as reviewed.
- **Known test gaps**: at least 33 wrong versions that no test notices, named by the first two reviews and checked one by one. The module is
  right in these cases. The third review named further ones that were not counted, so the exact total is not confirmed. They concern:
  - histories: a signal on bar 10 or of the last eligible candle, more than two signals, unknown or zero volume, a flat 5m candle, a price with
    decimals, the check for missing minutes in short or special histories;
  - other contracts than `BTC`, and the content of the last minute;
  - market records: the order of quotes at the same time, small quotes, a late exit quote, a trade beyond the stop, marks and payments while the
    position is open, records after a refused entry, an empty list, subclasses;
  - settings of the `Config` that reach the run, such as fee, maintenance rate, delays, age of quotes, quantity and opening cash.

## Limits

- **Not the result of the original strategy.** The original leaves a position only through the opposite signal. Here a run takes one
  trade, a later signal is ignored, also an opposite one, and only the fallback stop closes the position. If the stop is not reached, the
  position stays open.
- One attempt per run: the first signal that reaches a decision uses it, also if the entry is then refused or missed. A signal that is
  `MISSED` because it is late does not use it.
- An entry at a price worse than the close of the candle fails the second check, because the fallback stop already uses the budget (Task 1.8).
  Rounding leaves an exception for shorts, always within the budget: with the fee of the example account one tick, in about one of 1,000 cases,
  and with much higher fees more often and by up to two ticks in the cases tried. Market orders in reality often fill at a worse price.
- The stop is a trigger and not a guaranteed price. Worse exit quotes, fees and later funding can bring the loss above the planned 2.5 %.
- Bands and trend can depend on the first candle (Task 1.21). No parity with TradingView is claimed; the signal comparison (A9) is open.
- Records are recognized by their ID (Task 1.3). The same payment under another ID would be booked again, and a repeated quote under another ID
  is processed again. The caller must give each event one ID.
- The prices, quotes, marks, fees and delays are synthetic. They say nothing about the profitability of the strategy.
