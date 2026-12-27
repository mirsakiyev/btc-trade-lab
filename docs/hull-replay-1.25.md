# Task 1.25 — Hull Suite in the offline research replay

Status: accepted by the owner on 2026-12-26, including its two decisions and all documented limitations. Published on `main` as `a8a8c00` on the
same day with one normal fast-forward push, whose authorization is used and has expired. The first independent review ended with FAIL, the second
one, of the final version, with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and interface

Strategy #03 (Hull Suite, Swing, 4h, long only) runs in the offline replay: from one-minute candles to the equity of several long trades. The
replay, its journal, the ledger and the behavior of the SuperTrend simulations do not change. The strategy stays inactive.

`btclab/hull_replay.py`:

- `run_hull_suite(run_id, config, opening_cash, minutes, market)` takes the same kinds of arguments as `run_supertrend_trades` (Task 1.24) and
  returns the run; the caller advances it. Task 1.28 adds the optional argument `recovery` for one gap (`docs/hull-gap-recovery-1.28.md`).
  Task 1.30 adds separate functions that store such a run and resume it after a restart (`docs/hull-restart-1.30.md`).
- `hull_instructions(minutes, *, contract)` shows the instructions of the same minutes for inspection: a tuple of frozen `HullInstruction` records
  with `candle`, `result` (the `HullSuite` record) and `record` (the record for the replay).

The simulations of SuperTrend and Hull Suite share the private input checks in `btclab/supertrend_replay.py`.

## Integration rules

1. **Input.** Rules 1, 4, 5, 7, 9 and 10 of Task 1.23 (minutes, minute of a signal, identity, order of events, refused input, gaps) apply with 4h
   candles, `hull_suite`, the IDs of rule 3 and the limits of rule 4.
2. **Instructions.** Each `HullSuite` record (Task 1.22) gives at most one record for the replay, with its `available_at`:

   | `signal` | Record |
   |---|---|
   | `"buy"` | `Signal` with direction `long` and the last final minute of the 4h candle |
   | `"sell"` | `CloseRequest` with `decided_at` at the end of the 4h candle |
   | `None` | none |

   Repeated instructions are all passed on, without a filter or a pause. The module does not look at the position. What an instruction does is
   decided by the replay: for a buy by Task 1.13, for a sell by Task 1.12.
3. **Identity.** The ID is `hull:<contract>:4h:<start of the candle in ms>`. IDs that begin with `hull:` are reserved for instructions, in
   place of `supertrend:`.
4. **Approved limits.** The `Config` needs `PreTrade` with preset `swing` and 2.5 % risk, `long=Levels(None)`, `short=None`, market orders,
   triggers on the last price, `consecutive` on, and `reversals`, `liquidation` and `partial_exits` off. `signal_deadline_ms` may be at most
   5,000 and holds for buys and sells.

## Example

10,000 USDT, request 0.2 BTC, step and minimum 0.0001 BTC, tick 0.1, taker fee 0.05 %, maintenance rate 0.5 %, no gap allowance, default delays.
Candle 1 opens at 2024-03-01 00:00 UTC. Closes of the 4h candles in USDT:

| Candles | Closes | Instruction |
|---|---|---|
| 1–62 | 100,000 each | none |
| 63–69 | 101,000, 105,500, 108,000, 111,500, 115,500, 120,000, 115,500 | buy |
| 70–75 | 111,500, 107,500, 102,500, 101,000, 101,000, 103,000 | buy |
| 76, 77 | 105,500, 108,500 | sell |
| 78–80 | 112,500, 114,500, 115,500 | buy |

The first minute of a candle moves from the previous close to the new one; in candles 64, 77 and 79 its low is the price of the fill in that minute:
100,990, 105,480 and 112,490. One later minute of candle 79 has a low of 109,790.

| | Trade 1 | Trade 2 | Trade 3 |
|---|---|---|---|
| Opened by | buy of candle 63 | buy of candle 78 | buy of candle 79, after the stop |
| Risk budget | 250 | 260.8162764625 | 254.2853489375 |
| Entry | 100,990 | 112,490 | 114,500 |
| Quantity in BTC | 0.0989 | 0.0926 | 0.0887 |
| Fallback stop | 98,572 | 109,794.6 | 111,746.4 |
| Closed by | sell of candle 76 | stop inside candle 79 | open at the end |
| Exit | 105,480 | 109,780 | |
| Fees, entry and exit | 4.9939555 + 5.215986 | 5.208287 + 5.082814 | 5.078075 |
| Payment | −1.20 | 0 | +0.75 |
| Net result | +432.6510585 | −261.237101 | |
| Cash afterwards | 10,432.6510585 | 10,171.4139575 | 10,167.0858825 |

Entries fill 210 ms after the end of the candle, the exit of trade 1 fills 200 ms after the end of candle 76. Each entry has a mark at the close in
the millisecond of the decision and one at the entry price 200 ms later. Each fill has a quote for 1 BTC in its millisecond. The payments take
effect and arrive at the ends of candles 64 and 80. The stop of trade 2 is touched one hour and 30 seconds after the start of candle 79 and filled
200 ms later. The buys of candles 64 to 75 and 80 are ignored because a position is open; the sell of candle 77 is skipped because the account is
flat.

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). The first fresh Critical inspect review ended with FAIL on 2026-12-26 with
  one finding: this document adopted all limits of Task 1.23, also those of a single trade. It found no error in the modules or tests and
  calculated the example independently with the same numbers. The first of the two allowed corrections changed only documents.
  The second fresh review, of the complete result, ended with PASS on 2026-12-26 without a finding.
- 690 supported tests pass in a clean copy: the 676 earlier ones, unchanged, and 14 new. The experimental replay (not published, not part of the
  supported tests) keeps the same 602 failure entries.
- The engine version is unchanged. A run file written with `5972330` opens and continues. The example through a run file that is opened again
  after every call ends in the same state.
- The example was calculated independently with fractions and agrees in every number.
- A separate simulator with its own HMA agrees in 3,360 random runs on 56 histories, with more than 2,600 entries, 413 exits by a sell and 899 by
  a stop. Both SuperTrend simulations give the same results and errors as in `5972330` in 2,730 and 2,682 random calls.
- The new tests do not notice at least 28 wrong variants; the exact total is not confirmed. The module is right in these cases:
  - instructions: outside the date window; two of the same millisecond in reverse order; a buy whose last minute has an unknown volume; a wrong HMA
    in the record for inspection;
  - ignored instructions: sells below 7,000 USDT; buys after two stops, after three attempts, after a late buy, after a rejected one, while an
    entry or an exit is pending; sells while an entry is pending; all of them in a frozen account;
  - settings fixed at the values of the tests: quantity, fee, maintenance rate, processing delay, age of quotes, lifetime of the entry, tick
    and quantity step; a refused deadline of zero, and one below 320 ms raised to 320 ms;
  - market data ignored: quotes for less than 1 BTC, withdrawn quotes, entry quotes above the close, trades and marks that arrive late.

## Limits

- An instruction that is late or skipped is not repeated by the module. The next candle can give its own.
- After a stop the next buy can enter again at once, so several losses in a row are possible.
- The minutes only give the instructions. A stop needs a `Trade` record in `market`, except for an estimated exit after a gap (Task 1.28).
- The first possible instruction needs 63 complete 4h candles, that is ten and a half days of minutes without an unrepaired gap.
- An entry at a price worse than the close of its candle is refused (Task 1.23). A nonzero payment that takes effect in the millisecond of a fill
  freezes the run (Task 1.13).
- No parity with TradingView is claimed; the signal comparison (A9) is open. All values are synthetic and say nothing about profitability.
