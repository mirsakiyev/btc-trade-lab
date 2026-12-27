# Task 1.21 — SuperTrend signals (#02, Day, 5m)

Status: accepted by the owner on 2026-12-26, including its seven decisions, both later corrections (licence notice, explanation of UTC) and all
documented limitations. Published on `main` on the same day with two commits: `265a124`, the implementation, and `526066e`, the final
corrections. Both were pushed together as one normal fast-forward, and the authorization for this push has expired. The first independent
review ended with FAIL, the second one with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

One standalone function that calculates the signals of strategy #02 from finished candles: the default settings of "SuperTrend STRATEGY" by
KivancOzbilgic, [published on TradingView](https://www.tradingview.com/script/P5Gu6F8k/) as Pine v4 under the Mozilla Public License 2.0.
The original source stays outside this repository; the rules below describe it in own words. Checked version: SHA-256
`add736ca47d26f72c947c10994d2271640d139b82a62052ef46277b8aff85356`.

**Licence.** `btclab/supertrend.py` is a translation of that source. It therefore carries the notice of the Mozilla Public License 2.0 and the
copyright of the original author. This says nothing about the licence of the other files.

A signal is a calculated fact about a candle. It is not an order or a permission to trade, and the strategy stays inactive. The offline
simulations of Tasks 1.23 and 1.24 (`docs/supertrend-replay-1.23.md`, `docs/supertrend-trades-1.24.md`) use the function. Aggregation, the
indicators, the replay, its journal and the ledger are unchanged.

Out of scope: orders, fills, sizing, stops and account changes; replay integration; other settings, sources or ATR methods; streaming and
storage; a strategy framework.

## Interface

`btclab/supertrend.py`, standard library plus `Candle`, `atr` of Task 1.20 and the existing helpers and errors.

`supertrend(candles)` takes a list or tuple of 5m candles with the basis `last`, of one contract, in chronological order and without a
gap. It returns a tuple with one frozen `SuperTrend` record for each candle, in the same order. An empty batch gives an empty result.

| Field | Meaning |
|---|---|
| `end` | end of the candle |
| `available_at` | when this result was available |
| `atr` | ATR(10) |
| `lower`, `upper` | final bands of this candle |
| `trend` | `1` or `-1` after this candle |
| `flip` | `"long"` or `"short"` if the trend changed on this candle, whatever its date |
| `signal` | the same as `flip` if the candle opened inside the date window |

The four cases differ as follows:

| Case | `trend` | `flip` | `signal` |
|---|---|---|---|
| warm-up | `None` | `None` | `None` |
| no flip | set | `None` | `None` |
| raw flip outside the date window | set | set | `None` |
| eligible signal | set | set | set |

During warm-up every field except `end` is `None`.

## Rules

Bars are counted from 1, the first candle of the batch.

1. **Warm-up.** ATR(10) of Task 1.20 is ready from bar 10, and so is every result. Before bar 10 the trend counts as +1; it is not reported.
2. **Raw bands.** (high + low) / 2 − 3 × ATR and (high + low) / 2 + 3 × ATR.
3. **Previous bands.** The final bands of the bar before. Bar 10 has none and uses its own raw bands instead.
4. **Final bands.** If the previous close is above the previous lower band, the lower band is the higher one of the raw and the previous
   lower band; otherwise it is the raw one. If the previous close is below the previous upper band, the upper band is the lower one of the raw
   and the previous upper band; otherwise it is the raw one.
5. **Trend.** From −1 to +1 if the close is above the previous upper band. From +1 to −1 if the close is below the previous lower band.
   Otherwise unchanged. With a trend of +1 only the lower band is compared, with −1 only the upper one. The comparisons are strict: a close
   equal to the compared band is no change.
6. **Flips.** A change to +1 is `"long"`, a change to −1 is `"short"`. The initial +1 is not a change, so bar 10 cannot give a long. It can
   give a short, if its close is below its own raw lower band.
7. **Date window.** A flip is a signal if its candle opened from 2018-09-01 00:00 to 9999-01-01 23:59 UTC, both included. Bands and trend are
   calculated in the same way outside the window. A flip outside it gives no signal, also not later.
8. **Availability.** Bands and trend contain the whole history of the batch, as ATR does. So a ready result is available when the latest of
   all candles from bar 1 to its own is, and never before the end of its candle. Several signals can become available at the same time. The end
   of the candle and the time of availability are both kept; whether a late signal can still be used is not decided here.
9. **No future data.** A result depends only on its own candle and earlier ones. Valid candles appended later never change it.
10. **Precision.** Bands and comparisons are exact for the ATR of Task 1.20, which is rounded to 50 significant digits.
11. **Refused input** raises `ResearchError` for the whole call: everything that `atr` of Task 1.20 refuses, such as a gap, a duplicate, a
    wrong order or a mixed series, and another timeframe or basis. After a gap is repaired, call the function again with the complete history.
    As accepted for Task 1.20, the volume of a candle is neither used nor checked, so a malformed volume is not refused.

## Example

| Bar | Open | High | Low | Close | ATR | Lower | Upper | Trend | Signal |
|---|---|---|---|---|---|---|---|---|---|
| 1–9 | 100 | 101 | 99 | 100 | | | | | |
| 10 | 100 | 101 | 99 | 100 | 2 | 94 | 106 | +1 | |
| 11 | 100 | 100 | 94 | 94 | 2.4 | 94 | 104.2 | +1 | |
| 12 | 94 | 95 | 93 | 93 | 2.36 | 86.92 | 101.08 | −1 | short |
| 13 | 93 | 103 | 93 | 102 | 3.124 | 88.628 | 101.08 | +1 | long |
| 14 | 102 | 103 | 101 | 102 | 3.0116 | 92.9652 | 111.0348 | +1 | |

Bar 11 closes exactly on the previous lower band. Bar 12 closes below the previous lower band of 94, but above its own of 86.92.

## Relation to the Pine source

No parity with TradingView is claimed. The signal comparison (A9) is open and needs independent reference values. Taken from the source: the
settings, the band and trend rules, the fallback on the first bar with bands, the strict comparisons and the inclusive window on the opening
time. Not verified:

- **ATR.** The source uses Pine's built-in ATR. Its start and smoothing are the owner's rules from Task 1.20.
- **First candle.** Pine starts with the first bar of the chart. Another first candle can give another ATR and other bands, trends and
  signals. A comparison needs the same first candle.
- **Time zone.** The source gives its dates without a time zone. TradingView's
  [Pine v4 documentation](https://www.tradingview.com/pine-script-docs/v4/essential/sessions-and-time-functions/) says that its time
  functions work in the time zone of the exchange unless another one is given. So the UTC limits are right only if the time zone
  of the exchange has no offset from UTC at these two times. This is assumed, not verified. Another time zone could move one or both limits
  by its offset. That could change which flips close to a limit are signals, but no band, trend or raw flip. The comparison (A9) must
  record the time zone of the chart's exchange.
- **Rounding.** Pine's number format was not compared. A close equal or extremely near to the compared band can give another result there.
- **Orders.** The source sends market entries for its signals. When and at which price they fill is not part of this task.

## Results

Python 3.12.10.

- **Tests**: 617 pass in a clean copy: the 607 existing ones unchanged and 10 new. Separately, the experimental replay keeps the same
  602 failure entries.
- **Run files**: the engine version of the run journal is the same, and a sample file written by the engine of `1b07689` opens and can be
  continued.
- **Separate checks by Claude, not part of the repository**: 21,541 random batches with 688,465 candles and 61,695 flips against an emulation
  that follows the statements of the source one by one, without a difference. They include 45,097 closes exactly on a band, 1,013 shorts on
  bar 10, candles that open away from the previous close, both ends of the date window, late candles and shortened batches.
- **Rounding**: the same rules in 64-bit floating point gave the same flips in 360,000 random candles with 16,675 flips. This says nothing
  about TradingView itself.
- **Time**: a year of 5m candles (105,120) takes about 3 to 4 seconds.
- **Corrections**: one of the two allowed ones, only in the documents.
- **Independent reviews** (fresh Critical sessions, read-only). Their verdicts stay as recorded. None found a wrong band, trend, flip, signal
  or time. The sandbox blocked 91 existing tests that need temporary files; they pass in a clean copy outside it.
  - The first, FAIL: a candle with a malformed volume is accepted, and this document did not say so; it also said that a close on any band
    changes nothing, which is wrong if the bands cross. The first point follows a decision that the owner had accepted for Task 1.20; it is now
    stated in rule 11, and the owner accepted it here too. The code was not changed.
  - The second, PASS, without findings.
- **After the reviews**, at the owner's request, the module got the licence notice and a comment about UTC, and this document the paragraphs
  about both. Only comments and the docstring of the module changed; its executable code is the reviewed one. All 617 tests passed again.
- **Known test gaps**: 47 wrong versions that no test notices, all named by the reviews. The module is right in these cases. They concern:
  - results (4): an ATR of zero, and other number types for the trend or ATR;
  - bands (5): the own open instead of the previous close, a lower band kept only in an uptrend, a previous lower band of zero;
  - crossed bands and precision (7): sorted bands, equality with the band that is not compared, two flips on one candle, 60 digits;
  - date window (3): a late arrival counted as a late opening, an arrival after the window, bar 10 exactly at its start;
  - availability (9): bar 1 or bar 10 ignored, only the first late candle, only the last 12 candles, a delay of more than a day, times before
    1970, delays from before a limit of the window;
  - series (8): some other timeframes, another basis than `mark`, case and spaces in the basis;
  - other input (11): contract names, given, large or malformed volumes, an `int` price, a wrong start or end, equal arrivals, dates before
    1970, very large times.

## Limits

- Bands and trend can depend on where the batch begins, and unlike for ATR the effect does not have to fade: a different trend can last until
  a later flip.
- An unrepaired gap gives no result. A new batch after the gap starts again with a warm-up and a trend of +1.
- The function trusts the times of availability in the candles, except that it refuses one before the end of its candle. It cannot notice
  that a candle was built from wrong or unfinished minutes.
- The bands are not limited. The lower band can be negative, and after a wide candle it can lie above the upper one. Each band keeps its role
  then.
