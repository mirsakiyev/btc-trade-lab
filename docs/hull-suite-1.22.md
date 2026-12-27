# Task 1.22 — Hull Suite signals (#03, Swing, 4h)

Status: accepted by the owner on 2026-12-26, including its six decisions and all documented limitations. Published on `main` as `180e91a` on
the same day with one normal fast-forward push, whose authorization is used and has expired. The first independent review ended with FAIL, the
second one, of the final version, with PASS (see Results). Project-authored specification; all values are synthetic.

## Purpose and scope

One standalone function that calculates the signals of strategy #03 from finished candles: the default settings of "Hull Suite Strategy" by
DashTrader, [published on TradingView](https://www.tradingview.com/script/Q9OQye4C/) as Pine v4. DashTrader converted an indicator by
InSilico. The original source stays outside this repository; the rules below describe it in own words. Checked version: SHA-256
`6debed0d170689f7c2ad77b449413c6a4877271d117546776d307b644a51be0e`.

**Licence.** The source names no licence. TradingView
[announced on 2019-07-26](https://www.tradingview.com/blog/en/changes-to-script-publishing-on-tradingview-13462/) that from then on an
open-source script is published under the Mozilla Public License 2.0 if its author selects no licence. The page of this script shows
2020-05-25 and that of InSilico's indicator 2019-10-18, both later than the announcement. The current
[publishing documentation](https://www.tradingview.com/pine-script-docs/writing/publishing/) states the same default. `btclab/hull.py` is a
translation and therefore carries the notice of that licence and credits both authors. The owner confirmed this on 2026-12-26. It says
nothing about the licence of the other files.

A signal is a calculated fact about a candle. It is not an order or a permission to trade, and the strategy stays inactive. The
offline simulation of Task 1.25 (`docs/hull-replay-1.25.md`) uses the function. Aggregation, the indicators, the SuperTrend signals, the
replay, its journal and the ledger are unchanged.

Out of scope: orders, fills, positions, sizing and protection; replay integration; other modes, lengths, sources or directions; streaming and
storage; a strategy framework.

## Interface

`btclab/hull.py`, standard library plus `Candle`, `hma` of Task 1.20 and the existing helpers and errors.

`hull_suite(candles)` takes a list or tuple of 4h candles with the basis `last`, of one contract, in chronological order and without a gap.
It returns a tuple with one frozen `HullSuite` record for each candle, in the same order. An empty batch gives an empty result.

| Field | Meaning |
|---|---|
| `end` | end of the candle |
| `available_at` | when all values of this record were available |
| `hma` | HMA(55) of this candle |
| `earlier` | HMA(55) of the candle two before it |
| `comparison` | `"above"`, `"equal"` or `"below"`: `hma` compared with `earlier`, whatever the date |
| `signal` | `"buy"` for above and `"sell"` for below if the candle opened inside the date window |

The cases differ as follows:

| Case | `hma` | `earlier` | `comparison` | `signal` |
|---|---|---|---|---|
| warm-up, bars 1 to 60 | `None` | `None` | `None` | `None` |
| no comparison yet, bars 61 and 62 | set | `None` | `None` | `None` |
| equal | set | set | `"equal"` | `None` |
| raw comparison outside the date window | set | set | `"above"` or `"below"` | `None` |
| eligible signal | set | set | `"above"` or `"below"` | `"buy"` or `"sell"` |

## Rules

Bars are counted from 1, the first candle of the batch.

1. **HMA.** The closes and HMA(55) of Task 1.20, ready from bar 61. It is not calculated again here.
2. **Comparison.** From bar 63 the HMA of a bar is compared with the HMA two bars earlier.
3. **Signals.** Above gives `"buy"`, below gives `"sell"`, equal gives no signal. Every candle is judged for itself, so inside the date window
   the same signal repeats as long as the comparison stays the same.
4. **Long only.** The original restricts its entries to long by default. `"sell"` means: close an existing long. It never permits a short. The
   function knows no position. Whether there is a long to close, or a repeated buy is ignored, is decided outside it.
5. **Date window.** A comparison becomes a signal if its candle opened from 2016-01-01 00:00 to 2030-12-30 00:00 UTC, both included. HMA and
   comparison are calculated in the same way outside the window. A comparison outside it gives no signal, also not later.
6. **Availability.** A record is available when all its HMA values are: on bars 61 and 62 when that of the bar is, from bar 63 at the later of
   both. The HMA of a bar reads the last 61 candles, so a comparison reads the last 63. The current HMA can be on time while the earlier one
   still waits; the signal then waits too. During bars 1 to 60 `available_at` is `None`. No signal is available before the end of its candle.
7. **No future data.** A record depends only on its own candle and earlier ones. Valid candles appended later never change it.
8. **Precision.** The comparison uses the values of Task 1.20, which are rounded once to 50 significant digits. Rounding never reverses a
   comparison. It could only make two values equal that differ by less, which is impossible for prices in steps of 0.1: there two different HMA
   values are at least 0.00000008 apart.
9. **Refused input** raises `ResearchError` for the whole call: everything that `hma` of Task 1.20 refuses, such as a gap, a duplicate, a wrong
   order or a mixed series, and another timeframe or basis. After a gap is repaired, call the function again with the complete history. As
   accepted for Tasks 1.20 and 1.21, the volume of a candle is neither used nor checked, so a malformed volume is not refused.

## Examples

With these HMA values:

| Bar | 61 | 62 | 63 | 64 | 65 | 66 | 67 |
|---|---|---|---|---|---|---|---|
| HMA | 100 | 99 | 101 | 100 | 101 | 99 | 100 |
| Comparison | | | above | above | equal | below | below |
| Signal | | | buy | buy | | sell | sell |

Closes that keep rising in this way, 100, 103, 106 and so on, give HMA values of 276, 279 and 282 on bars 61 to 63 and, inside the date
window, a buy on bar 63 and on every later bar.

If candle 2 arrives eight seconds after the end of bar 64 and all other candles are on time, the HMA values of bars 61 and 62 wait for it, and
those of bars 63 and 64 do not need it. The signals of bars 63 and 64 still wait, because they compare with bars 61 and 62: that of bar 64 is
available eight seconds after its candle. The signal of bar 65 does not depend on candle 2 and is on time.

## Relation to the Pine source

No parity with TradingView is claimed. The signal comparison (A9) is open and needs independent reference values. Taken from the source: the
settings, the HMA on closes with a rounded square root, the comparison over two bars, the repeated instructions, the restriction to long and
the inclusive window on the opening time. Not verified:

- **Half length.** The source halves the length of 55 without rounding. As in Task 1.20, 27 is used, the owner's setting. How Pine's WMA treats
  27.5 is unknown. With another window every HMA could differ.
- **Rounding.** Pine's number format was not compared. Where the values here are equal or extremely near to each other, for example
  after 63 equal closes, Pine could see a difference or another sign, and so give a signal where there is none here.
- **Time zone.** The source gives its dates without a time zone. TradingView's
  [Pine v4 documentation](https://www.tradingview.com/pine-script-docs/v4/essential/sessions-and-time-functions/) says that its time functions
  work in the time zone of the exchange unless another one is given. UTC is assumed. Another time zone could move one or both limits. The
  comparison must record it, together with the opening times of the 4h candles.
- **Orders.** The source sends a market entry for each instruction, with at most one entry at a time. When and at which price orders fill is
  not part of this task.

## Results

Python 3.12.10.

- **Tests**: 627 pass in a clean copy: the 617 existing ones unchanged and 10 new. Separately, the experimental replay keeps the same
  602 failure entries.
- **Run files**: the engine version of the run journal is the same, and a sample file written by the engine of `526066e` opens and can be
  continued.
- **Separate checks by Claude, not part of the repository**, all without a difference:
  - 6,866 random batches with 473,131 candles and 45,007 signals against an emulation that follows the statements of the source one by one,
    including 21,816 equal comparisons, 34-digit prices, both ends of the date window and batches with a later start;
  - every candle of a 70-bar history late by every delay, 2,695 histories: each record waits for both HMA values and for nothing else;
  - the HMA sequence of the example calculated from 67 real candles that were built from 16,080 minutes.
- **Rounding**: 64-bit floating point gave the same comparisons in 119,814 cases with ordinary random prices. After closes that do not change
  it depends on the method: with running sums, most of the equal values became a buy or a sell. How Pine calculates is unknown.
- **Time**: ten years of 4h candles (21,900) take about one second.
- **Corrections**: one of the two allowed ones, only in the documents.
- **Independent reviews** (fresh Critical sessions, read-only). Their verdicts stay as recorded. None found a wrong HMA, comparison, signal or
  time. The sandbox blocked 91 existing tests that need temporary files; they pass in a clean copy outside it.
  - The first, FAIL, for three points in documents: the example with a late candle did not say when it arrives, the effect of another time
    zone was stated too absolutely, and the document of Task 1.21 did not mention the kind of push and its expired authorization.
  - The second, of the final version, PASS, without findings.
- **Known test gaps**: 64 wrong versions that no test notices, all named by the reviews. The module is right in these cases. They concern:
  - availability (12): the earlier value or a delay ignored only for a sell, for equal values, near the window or after bar 65, a limited
    delay, both values late with the current one later;
  - dates (8): a very late arrival, the date of another candle, a comparison carried into the window, dates before 1970, very large times;
  - comparisons (13): HMA values of zero, below zero, very small or very large, tolerances, binary floating point, equal values with
    different closes;
  - result types (4) and long batches or a sell without an earlier buy if it is late (3);
  - series (9): some other timeframes, another basis than `mark`, case and spaces, contract names;
  - other input (15): the written form or size of prices, volumes, starts, equal arrivals, an empty text, an `int` close, a wrong start.

## Limits

- An unrepaired gap gives no result. A new batch after the gap starts again with a warm-up of 62 candles before the first comparison.
- The function trusts the times of availability in the candles, except that it refuses one before the end of its candle. It cannot notice
  that a candle was built from wrong or unfinished minutes.
- A record does not say whether its signal can still be used when it becomes available late.
