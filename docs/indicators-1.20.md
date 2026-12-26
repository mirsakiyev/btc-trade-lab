# Task 1.20 — Offline indicators and warm-up

Status: accepted by the owner on 2026-12-26, including its six decisions and documented limitations. Published on `main` as `1b07689` on the
same day. The first two independent reviews ended with FAIL, the third one, of the final version, with PASS (see Results).
Project-authored specification; all values are synthetic.

## Purpose and scope

Four standalone calculations on the candles of Task 1.19: true range, ATR(10), WMA and HMA(55). The default modes of the
SuperTrend and Hull Suite strategies build on them. The SuperTrend signals of Task
1.21 (`docs/supertrend-1.21.md`) use ATR, and the Hull Suite signals of Task 1.22 (`docs/hull-suite-1.22.md`) use HMA. Aggregation, the
replay, its journal and the ledger are unchanged.

Out of scope: strategy logic and signals, streaming, storage, caching, other lengths of ATR and HMA, other averages.

## Interface

`btclab/indicators.py`, standard library plus `Candle` and the existing helpers and errors.

- `true_range(candles)`, `atr(candles)`, `wma(candles, length)`, `hma(candles)`. WMA and HMA use the closes.
- `candles`: a list or tuple of `Candle` records of one series in chronological order. An empty one gives an empty result.
- Each function returns a tuple with one frozen `Reading` for each candle, in the same order: `end` (the end of that candle), `value`
  and `available_at`. During warm-up `value` and `available_at` are `None`.

## Rules

Bars are counted from 1, the first candle of the batch.

1. **True range (TR).** High minus low on bar 1. After that the largest of high minus low, |high − previous close| and |low − previous
   close|. Ready from bar 1.
2. **ATR(10).** On bar 10 the mean of the first ten true ranges. After that (9 × previous ATR + TR) / 10. Ready from bar 10.
3. **WMA(n).** The last n closes with the weights 1 (oldest) to n (newest), divided by n(n + 1) / 2. Ready from bar n.
4. **HMA(55).** 2 × WMA(27) − WMA(55) of the closes on each bar from bar 55, then a WMA(7) of the seven latest differences. Ready from
   bar 61. The first comparison with the value two bars earlier is possible on bar 63.
5. **Availability.** A ready value is available at the latest `available_at` of all candles that its formula reads:
   - TR: its own candle and, from bar 2, the previous one, whether or not the previous close decides the maximum;
   - ATR: every candle from bar 1 to its own, because its state contains all of them;
   - WMA(n): the last n candles. HMA(55): the last 61 candles.

   So a result that depends on a late candle becomes available with that candle, or later if another candle that it depends on is later
   still. No result is available before the end of its own candle.
6. **No future data.** A result depends only on its own candle and earlier ones. Valid candles appended later never change it.
7. **Precision.** TR is exact. ATR, WMA and HMA are rounded to 50 significant digits, half to even, whatever decimal context the caller
   uses. ATR continues from its rounded value. WMA and HMA are rounded only once, at the end. So equal results compare as equal, and
   rounding never reverses a comparison, but results that differ by less than the rounding can compare as equal. The number of trailing
   zeros is not defined. Prices may be written with trailing zeros, also with millions of them, and ATR may become very small in a long flat
   history; only memory and the number range of Python's `decimal` set a limit.
8. **Refused input** raises `ResearchError` for the whole call, without a partial result:
   - anything but a plain list or tuple of plain `Candle` records;
   - candles of more than one contract, basis or timeframe, or with an empty contract or basis;
   - candles that do not follow each other directly: a duplicate interval, a wrong order or a gap;
   - a candle with an unknown timeframe, a start and end that are not an interval of that timeframe, a time of availability before its
     end, or prices that `MinuteBar` refuses. Every field except the volume must have its plain type. The volume is not used and not checked;
   - a WMA length that is not a positive integer.

**Repair.** The functions keep no candles or results between calls. After a gap is repaired, call them again with the complete history. The
values are those of the same history without a gap; only the times of availability can differ.

## Examples

- True ranges 1 to 11: no ATR up to bar 9, then 5.5 on bar 10 and 6.05 on bar 11.
- Closes 1, 4, 7: WMA(3) is (1 × 1 + 2 × 4 + 3 × 7) / 6 = 5.
- Closes 100, 103, 106 and so on: the first HMA(55) is 276, on bar 61.

## Relation to the Pine sources

No parity with Pine is claimed. There are no reference values yet; the signal comparison with Pine (A9) is open. Checked against the two
private Pine v4 sources, which stay outside this repository:

- The Hull source rounds the square root of the length to the nearest integer. √55 is about 7.42, so the last window is 7. Rounding down
  gives the same.
- **Unverified: the half length.** The Hull source divides 55 by 2 without rounding it. TradingView's
  [migration guide](https://www.tradingview.com/pine-script-docs/migration-guides/to-pine-version-6/) says for Pine v5 that dividing an
  integer input this way keeps the fraction, here 27.5. It does not say how a WMA treats such a length. The window of 27 is the owner's
  setting and assumes that the fraction is dropped.
- **Unverified: the start of ATR.** The SuperTrend source uses the built-in ATR in its default mode. Its first true range, the seed with a
  mean and the smoothing are the owner's rules; the v4 reference manual could not be read as a check.
- **Unverified: rounding.** Pine's own number format and rounding were not compared.

## Results

Python 3.12.10.

- **Tests**: 607 pass in a clean copy: the 590 existing ones unchanged and 17 new. Separately, the experimental replay keeps the same
  602 failure entries.
- **Run files**: the engine version of the run journal is the same, and a sample file written by the engine of `690e4bc` opens and can be
  continued.
- **Separate checks by Claude, not part of the repository**: 6,817 random batches for all six timeframes against an own model with
  fractions, without a difference in values or times. They include jumps, 34-digit prices, trailing zeros, dates before 1970, late and
  equal arrivals, a low decimal precision, shortened batches, a late or changed candle, and about 31,000 batches that must be refused.
  After a year of 5m candles the rounding of ATR had a relative error of about 1e-50.
- **Time**: a year of 5m candles (105,120) takes about 3 to 7 seconds per function.
- **Corrections**: both allowed ones. The first one, in the module, for the size of numbers. The second one, only in this document.
- **Independent reviews** (fresh Critical sessions, read-only). Their verdicts stay as recorded. None found a wrong value or a time that was
  too early. The sandbox blocked 91 existing tests that need temporary files; they pass in a clean copy outside it.
  - The first, FAIL: a price written with 1,000,049 or more trailing zeros and an ATR below 1E-999999, after about 21.85 million flat
    candles, raised decimal errors. The statement about batches with a later start was too absolute. Claude reproduced both errors. The
    module now has its own decimal contexts with a wider exponent range.
  - The second, FAIL, only for two sentences of this document: that a late candle always delays the results that depend on it, and that the
    functions keep no state, although the shared decimal context keeps its diagnostic flags.
  - The third, of the final version, PASS, without findings.
- **External verification** before the push, required by the owner and passed on 2026-12-26 on an export of `1b07689`, on 5m and on 4h
  candles: 65 candles with varying prices, on time except candle 3, which arrived eight seconds after the close of candle 64. HMA(55) of
  candle 63 waited for it, and HMA(55) of candle 64 was on time, because candle 3 had left its window. ATR(10) of both candles waited for it.
  All 65 values equalled those of the history without a delay, and candles appended later changed no earlier result. It is not an automated
  test, so the 59 test gaps stay.
- **Known test gaps**: 59 wrong versions that no test notices, all named by the reviews. The module is right in these cases. They concern:
  - dates and times (12): starts, ends and availability around 1970, only whole seconds, minutes or intervals, equal arrivals, very large
    times, a delay of more than a day;
  - timeframes other than 5m (7): alignment, duration, late or not flat candles, a change into 1h;
  - validation (9): the open and early times only on the first candle, a change of contract from the third candle on, unusual names, spaces and
    case, a high as `int`, a low as `int` or as a subclass of `Decimal`;
  - availability: the first or the previous candle for TR (5); a second late candle, the first candle and bar 131 for ATR (3); lengths 1, 2 and
    3, the first candle and longer windows for WMA (6); the first candle and irregular closes for HMA (2);
  - values: the open instead of the low after a fall for TR (1); an accumulator rounded too early for ATR (1); long and very long lengths, the
    divisor, odd lengths, opens for length 2, half down and 60 digits for WMA (8); half up, half down, sums rounded to 50 or 60 digits and a
    limit at the highest close for HMA (5).

## Limits

- ATR can depend on where the batch begins. A batch that starts later can give other values for the same candles. Once both batches are past
  their warm-up, the difference shrinks by a tenth with each bar, apart from rounding. A comparison with Pine needs the same first candle.
- An unrepaired gap gives no result at all. The caller can repair it or start a new batch after it, with a new warm-up.
- The functions trust the times of availability in the candles, as Task 1.19 does. They only refuse one before the end of its candle. As
  there, a candle manipulated so that merely reading one of its attributes runs foreign code is not caught.
- HMA can lie outside the range of its closes, and after an extreme fall below zero. It is not limited.
