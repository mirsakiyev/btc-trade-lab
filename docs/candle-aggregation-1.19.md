# Task 1.19 — Offline candle aggregation

Status: accepted by the owner on 2026-12-26, including its decisions and documented limitations. Published on `main` as `690e4bc`. The
first two independent reviews ended with FAIL, the third one, of the final version, with PASS (see Results). Project-authored
specification; all values are synthetic.

## Purpose and scope

One standalone batch function that builds complete 5m, 15m, 30m, 1h, 4h and 1d candles from finalized minutes. It reads no files,
clock, network or stored state. `MinuteBar`, the replay, its journal and the ledger are unchanged. The standalone indicators
(`docs/indicators-1.20.md`) and strategy signals (`docs/supertrend-1.21.md`, `docs/hull-suite-1.22.md`) take its candles as input, and
`docs/supertrend-replay-1.23.md` calls it.

Out of scope: streaming, storage, indicators, strategy logic, exchange access, replay integration.

## Interface

`btclab/candles.py`, standard library plus `MinuteBar` and the existing helpers and errors of `btclab/research/records.py` and
`btclab/ledger/money.py`.

`aggregate(minutes, *, contract, basis, timeframe)` returns a tuple of frozen `Candle` records in chronological order.

- `minutes`: a list or tuple of `(MinuteBar, available_at)` tuples in any order. `available_at` is the time in UTC milliseconds at which
  that delivery was available. An empty one gives an empty result.
- `contract`, `basis`: the one series of this call. `timeframe`: `"5m"`, `"15m"`, `"30m"`, `"1h"`, `"4h"` or `"1d"`.
- `Candle`: `contract`, `basis`, `timeframe`, `start`, `end`, `available_at`, `open`, `high`, `low`, `close`, `volume`.

## Rules

1. **Intervals.** [start, end) in UTC, aligned to midnight. A minute belongs to the interval that contains its start. All timeframes
   use the same calculation; only the length differs.
2. **Completeness.** A candle needs every distinct final minute of its interval. An interval with a missing minute gives no candle, and
   nothing is filled in.
3. **Values.** First open, highest high, lowest low and last close in minute order. Volume is the sum if every minute has one,
   otherwise `None`. A volume of zero is a volume. Results are exact, whatever decimal context the caller uses. Numbers count by value:
   2 and 2.0 are the same, and the number of trailing zeros in a result is not defined.
4. **Forming bars** never count and never compete with a final minute. Their contract, basis and ID are still checked (rules 6 and 7).
5. **Duplicates.** Final bars with the same data for a minute count once, also under different IDs. The minute is available at the
   earliest of their times. The candle is available when its last required minute is, wherever that minute lies in the interval.
6. **Refused input** raises `ResearchError` for the whole call, without a partial result:
   - an unknown timeframe, an empty contract or basis, anything but a list or tuple of such tuples, a time that is not an integer.
     Subclasses are refused too;
   - a bar with content that `MinuteBar` refuses or never stores, for example one that was altered after its creation. The function
     reads every field once, accepts only the plain types that `MinuteBar` stores, and works with a new bar built from these values;
   - a bar of another contract or basis, also a forming one;
   - a final minute available before its end, also if another delivery of it is in time.
7. **Conflicts** raise `ConflictError`, a `ResearchError`, also in an interval that is incomplete:
   - the same ID with different content. The time of availability is not content. As in the replay (Task 1.3, rule 3), a forming bar
     reserves its ID, so its final version needs another one;
   - final bars with different data for the same minute. A missing volume differs from any volume, also from zero.

   Rule 6 is checked first for the whole batch. So a call that breaks both rules raises a plain `ResearchError`, in every order.

Because a final minute is never available before its end, a candle is never available before its own end.

## Example

Contract `BTC`, basis `last`, 5m, interval 12:10–12:15. The minutes 12:10, 12:11, 12:13 and 12:14 are available at their end, the
minute 12:12 only at 12:15:08. The candle ends at 12:15:00 and is available at 12:15:08. The same minute delivered again at
12:16:00 changes nothing.

A 4h interval with 239 distinct final minutes and one duplicate gives no candle.

## Results

Python 3.12.10.

- **Tests**: 590 pass in a clean copy: the 571 existing ones unchanged and 19 new. Separately, the experimental replay keeps the same
  602 failure entries.
- **Run files**: a sample file written by the engine of `3fbb3aa`, with a closed trade, an open one and a pending exit, opens with the new
  files, equals its saved state and can be continued. The engine version is the same.
- **Separate checks by Claude, not part of the repository**: 13,948 random batches for all six timeframes against an own model with
  calendar dates and fractions, without a difference. They include dates around 1970, 34-digit values, a low decimal precision, one
  receipt time for a whole batch, duplicates, forming bars, conflicts and early minutes.
- **Corrections**: both allowed runs, for the validation of the input. The calculation for ordinary bars was right from the start.
- **Independent reviews** (fresh Critical sessions, read-only). Their verdicts stay as recorded. Claude reproduced all findings about the
  module. The sandbox blocked 91 existing tests that need temporary files; they pass in a clean copy outside it.
  - The first, FAIL: tuple subclasses, custom sequences and bars altered after their creation got past the validation and could give a
    wrong or too early candle; some malformed containers raised other errors; `PROJECT_STATE.md` still called Task 1.18 pending.
  - The second, FAIL: the copy of a bar trusted the bar. A field object that runs code could change another bar, and altered metadata
    could hide a volume or the final flag. Some altered fields raised other errors, and the order of rules 6 and 7 was not written down.
  - The third, of the final version, PASS, without findings.
- **Before the push** the owner asked for a check of two choices: the plain `ResearchError` for a call that breaks rules 6 and 7, and
  numbers that count by value. Neither restricts valid data or changes a candle. In 20,000 random batches extra trailing zeros never
  changed a value.
- **Known test gaps**: 34 wrong versions that no test notices, 23 named by the third review and 11 found before. The module is right in
  these cases. They concern:
  - intervals: dates before 1970, negative times of availability, and in three ways complete candles after a gap;
  - prices: the lowest open, the highest close, a high in some middle minutes, an open returned as `int`;
  - volume: a sum limited to 40 or 50 digits, equal volumes assumed after the third minute, whole numbers except for 5m;
  - duplicates: other trailing zeros, a third delivery, a missing volume, the same time of availability;
  - availability: distinct times required, and the interval end if a volume is missing;
  - conflicts: values compared only at equal times; IDs compared only with the previous bar, only within an interval, not if both are late,
    not between a forming and a final bar of other minutes, or without the volume of forming bars; the order of rules 6 and 7;
  - forming bars: several updates of a minute, an unchecked volume, a delivery exactly at the start or the end of the minute;
  - validation: another series except for 5m, deleted optional fields, a blank ID, a `Decimal` start, an `int` price.

## Limits

- One batch in memory. A year of minutes (525,600) takes about 16 to 21 seconds, mostly for the validated copies.
- The function trusts the given times of availability. It cannot notice that a time is wrong, only that it is too early.
- The written form of a number is not defined. If the same minute arrives twice at the same time, once as 2 and once as 2.0, the order of
  the input decides which form the candle shows. A later task that stores or hashes candles as text must first bring numbers into one form.
- A bar can be manipulated so that merely reading one of its attributes runs foreign code, for example with a prepared key in its instance
  dictionary. Such code could change other bars. This is not prevented; the callers are our own programs. The third review reproduced it
  and considers the limit reasonable.
