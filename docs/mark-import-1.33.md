# Task 1.33 — Import of historical mark prices

Status: accepted by the owner on 2026-12-28, including its documented limitations and at least 20 uncovered test variants. Published on `main` as
`d2a7c1e94d2a42902756ad4b00c81729c06f0336` with one normal fast-forward push. The implementation and the required tests passed both independent reviews without a finding.
Project-authored specification; the permanent tests use synthetic values only.

## Purpose

`btclab/mark_import.py` reads mark price files of CryptoHFTData that are already on the disk (BTCUSDT USD-M perpetual of Binance) and returns the existing
`Mark` records of the replay. Offline only. No existing module changes. Nothing is stored: the original private Parquet files stay the only data, and they are
read again when marks are needed.

The conventions of Task 1.32 (`docs/trade-import-1.32.md`) are reused: the folder layout, the environment `.venv-import`, the trust on first use with its
accepted risk, the limit of 256 MiB for a file, and the check of free memory.

## Requirements and exclusions

Fixed before coding. Required:

- each accepted update becomes one `Mark` with a repeatable ID, the right contract, its own event time and the exact price of the source;
- no mark is available before its receipt;
- wrong instruments, schemas, prices and times, and contradictory updates are refused;
- missing coverage is reported with every result, also at the borders of files and of the range, and never filled in;
- index prices, estimated settlement prices, funding rates and funding times are neither returned nor used in a calculation;
- bounded memory, one process, one thread; private data outside the repository.

Excluded:

- settled funding (Task 1.34), order book, fills, downloads, live data, repair of gaps, and any change of the engine or its freshness rules;
- wrong content of a provider file that PyArrow reads and whose decoded values keep all rules; a false origin of a file; other programs that change files during
  an import;
- an own check of the internal encoding of Parquet.

## Interface

`load_marks(raw, start, end, known=None)` reads the hours from `start` up to, but without, `end`. Both are UTC milliseconds on a full hour, at most 168 hours
apart and not before 2019-09-01. It returns a `MarkHistory`:

| Field | Content |
|---|---|
| `marks` | tuple of `Mark` in the order of the source |
| `duplicates` | number of repeated updates that were left out |
| `gaps` | tuple of `Gap(start, end, missing)`, see rule 7 |
| `sources` | for every hour, by its start in ms, the SHA-256 of the file that was read |

The files are `RAW/binance_futures/YYYY-MM-DD/HH/BTCUSDT_mark_price.parquet`. The hour is that of the **receipt**, so consecutive ranges share no file.

## Rules

1. **Refusal.** Every violation raises `ResearchError` with its reason, and for a file with its path. There is no partial result.
2. **Files.** Every hourly file of the range must exist and have at least one row. Its bytes are read once; the SHA-256 and PyArrow use the same bytes. Since Task 1.33B a file can have
   an outer Zstandard layer (`docs/zstd-files-1.33b.md`); PyArrow then reads its decompressed content. Every other file must begin with `PAR1`. If
   `known` holds a SHA-256 for the hour, it must be equal. So a caller that keeps `sources` and passes it again notices a later change of a file.
3. **Schema.** Exactly these eight columns with these names and types, in this order: `received_time` int64, `event_time` int64, `symbol` string, `mark_price`
   string, `index_price` string, `estimated_settle_price` string, `funding_rate` string, `next_funding_time` int64. `load_marks` decodes only the first four, and none of
   their values may be missing. Since Task 1.34A a separate module reads the funding columns (`docs/funding-evidence-1.34a.md`).
4. **Values.** The symbol is `BTCUSDT`. A price has at most 15 digits before the point and at most eight after it, no sign and no exponent, and is above zero.
   It is passed on as an exact decimal with the digits of the source.
5. **Times.** The receipt is in nanoseconds, the event in milliseconds. An event before 2019-09-01 is refused, and so is one that is not earlier than its receipt.
   Equal times are refused as a precaution: the provider gives trades that it added later such a receipt (Task 1.32), and the real availability of such a mark
   would be unknown. Nothing is documented about marks added later. The receipt lies in the hour of its file. From row to row, also across
   files, neither the event time nor the receipt falls. `available_at` is the receipt, rounded up to the millisecond. It is the receipt recorded by the
   provider, not one at the Lab.
6. **Repeated updates.** Rows with the same event time and the same price are one update; the first receipt counts. The same event time with another price is
   refused. The ID is `BTCUSDT:mark:<event time>`, so the replay recognizes an update that two loads contain.
7. **Coverage.** One update per second is expected, and the distance of the event times is judged, not each second of the clock. Between two neighbouring
   event times that are `d` ms apart, `(d + 500) // 1000 - 1` updates are missing; if that is above zero, there is a gap from the one to the other. The start of
   the range counts as if an update had come one second earlier, and the end as if one came then. Updates older than that imagined first one are returned but not used for the gaps, and no gap begins before the range.
8. **Meaning of a gap.** A gap is observed, and `missing` is an estimate from the expected rate. The source has no sequence numbers, so it can neither prove that
   a record was lost nor that none was. Empty `gaps` mean only that no gap was observed.
9. **Memory.** Batches of 65,536 rows. Since Task 1.34A the text columns that are read are first looked through, each one on its own and 256 rows at a time, in a way of PyArrow that keeps every different text only once. Rows are decoded one by one
   instead, and not as before, only for three recognized reasons: a text in one of these columns has more than 64 bytes, which no valid value has; a row group has more than 65,536 different texts in a column (with PLAIN encoding PyArrow counts across row groups, so some large valid files take longer; accepted with Task 1.34A); PyArrow does not support this step for the encoding of the text (DELTA). An unrelated exception that the caller is handling at the same time has no influence. Every other error in this step refuses the file, whatever its type or
   text, because it could be a failure of the memory or damage; some artificial forms of errors are an accepted exception (Task 1.34A, second limited review). So a long text that a dictionary holds once is never expanded for many rows. It is refused as an invalid value if a row uses it.
   Free memory is checked before each file, after it was read, during its decompression, after every 4,096 batches of the first step (at most about a million texts), and before each batch: at least 2 GiB of physical memory and, since Task 1.34A, at least 2 GiB of the memory that Windows can still commit. If one of the two is lower or unknown, if the measurement fails, or if Python or PyArrow runs out of memory,
   the call stops.
10. **Private folders.** The raw folder must lie outside the repository.

## Use in the replay

The marks go into the market records of the existing simulations or one by one into `ResearchRun.process`, ordered by `available_at` with the other records.
As before, a run takes marks only with `PreTrade`. An ordinary entry is decided when its signal is processed, so a mark of the same millisecond counts for this decision only if it is
processed before the signal. The opposite entry of a reversal is decided later, after the closing fill (Task 1.14), also with marks that came after the signal. The engine decides about
freshness with `quote_age_ms`, or since Task 1.33A (`docs/mark-freshness-1.33a.md`) with `mark_age_ms` if that is set. A gap is not translated into `GapStart` or `GapEnd`; only `gaps` tells the caller. It means that no event time was observed between
its two ends. An update from before the gap can still be received during it, and the engine treats it by its normal rules.

## Required tests

Synthetic values only: conversion into `Mark`; exact prices; event time and availability; rounding of nanoseconds and exact milliseconds; consecutive files; repeated
and contradictory updates, also across files; wrong instruments, prices, times and schemas; gaps within a file, between files and at both ends of the range; the
same result when repeated; freshness and margin checks of the replay with imported marks, among them a move between two full minutes; no influence of funding and
index columns.

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). The first fresh Critical inspect review ended on 2026-12-28 with PASS for the
  implementation and the required tests, without a finding, and with four material findings and one minor in the documents: the resolutions of the earlier findings in the
  document of Task 1.32 were claimed as a whole and not shown; three statements of this document were wrong or too absolute (no mark during a gap; an update after the
  end always counted as missing; every missing value a reason to split the range); `PreTrade` and the order within a millisecond were not mentioned. The first of
  the two allowed corrections changed only the documents. The second fresh review, of the complete
  result, ended on the same day with PASS, without a finding, and with one minor finding in this document (from where the distance to the end of the range is measured),
  corrected afterwards without another review, as the standing rule allows. Code and tests are the reviewed ones. The first review of Task 1.33A later found that the added
  sentence about the order within a millisecond was too general, because it left out reversals; it was corrected there.
- All 866 supported tests pass: the 841 earlier ones, unchanged, with the 17 that need PyArrow, and 25 new, five of which need it. The experimental replay keeps its 602
  failure entries. The engine version is unchanged, and 12 run files written by `287e4d6` open and complete with the same state.
- An own set-based model of the rules agrees with the module on 9,000 random synthetic imports; 2,155 of the first 6,000 had a reason for refusal.
- Real data, private, 2026-11-18 UTC (24 files): 86,386 updates from 00:00:00 to 23:59:59, no repeated one, times in order. Six gaps, all between 09:30 and 09:59, with
  14 missing seconds, the number found by the feasibility check. With one more hour (2026-12-26 12:00, 3,600 updates, no gap), all 89,986 rows equal a separate
  reading in event time, availability and digits of the price. Every price has eight decimals; 43,800 of that day need more than one.
- 1m candles built from these marks for a comparison equal the official mark candles of Binance, a file that was already there, in all 1,433 minutes with 60 updates. The other
  seven minutes contain the gaps: their ranges lie within the official ones, and open, low and close differ in one minute each.
- The receipt came 183 ms to 1.9 s after the event, half of them within 211 ms; 782 of 86,386 took more than 250 ms.
- The replay ran the hour with the gaps with a synthetic short: 3,586 marks, 3,557 margin checks `SAFE` and 29 `STALE_MARK` at 250 ms, no error.
- One day takes 1.1 s and at most 77 MB of memory for the whole process.

## Limits

- **Freshness.** The source has one update per second, received about 0.2 s after its event, so a mark is at most 250 ms old for only about 4 % of the time.
  With the default `quote_age_ms` of 250 the entry checks of Task 1.8 therefore refuse nearly every entry as `STALE_MARK`: in the one hour that could be
  tested, 0 of 59 candles had a fresh mark both at the decision and 210 ms later; with 1,250 ms 58 had, with 1,500 ms all. Margin checks are less affected,
  because each new mark is checked when it arrives. The setting also applies to quotes. This task changes nothing; for this reason Task 1.33A added `mark_age_ms`, a limit for marks only.
- A gap says nothing about the prices in it. A breach that exists only inside a gap is not seen.
- Coverage looks at event times only, so a late receipt is no gap. The count is right for the observed pattern, events 0 to 19 ms after each full second. With other shifts, for
  example an event just before a full second, a second of the clock can be without an update and without a gap, also at both ends of the range. An update that was received after the
  end of the range is not in the result. There is a gap at the end if the last event time in the result lies 1,500 ms or more before the end; its count is an estimate and
  does not say which update is missing. A load of both ranges can show no gap there, so the gaps of neighbouring loads cannot simply be added.
- Hours without a file or without a row, with a missing value in one of the four columns that are read, or with falling times cannot be loaded. The range has to be
  split around them.
- The module keeps no checksum. A later change of a file is noticed only if the caller keeps `sources` and passes it as `known`.
- Market and exchange of a file are known only from its folder, its symbol and its columns.
- A week of marks takes about 215 MB of memory (355 bytes for each mark), longer periods need several calls.
- Only 25 hours of real files were available. Other periods can have another rate or form.
- The tests do not notice at least 20 wrong versions, found by the two reviews; the module handles all these cases correctly. The exact total is not known. The first 12: `known` must hold every
  hour, or an empty checksum in it is ignored; both ends of the range off the full hour by the same amount; another symbol accepted in the first row; a receipt
  just after a later full millisecond rounded down, in two forms; two different prices for one event compared as floats; trailing zeros removed before digits are counted; a ninth
  digit other than zero accepted; no gap reported if all events are older than the range; events more than an hour late refused; a failed memory check right
  before a batch ignored. The other eight: symbols in lower case accepted; the type of `index_price` not checked; every event before the range ignored for the first gap; no memory
  check after a short last batch; a repeated event older than the hour before not recognized; repeats of different events counted too low; the symbol checked only for
  repeated events; `known` checked only for the first and the last hour.
- Until Task 1.34A a small file with an extremely long invalid text value in many rows could use several GiB of memory before it was refused. Rule 9 prevents this for dictionaries as long as its first step is complete. A page with PLAIN encoding holds the text for every row itself, and PyArrow decompresses it as a whole. PyArrow also commits memory by the sizes that a file states about its pages and dictionaries, damaged or real, before it can refuse the file: up to 2 GiB for one page by calculation, more for a dictionary. In small measurements hardly any of it became physical
  memory. PyArrow offers no limit for it in Python. This was so before Task 1.34A. The owner accepted it on 2026-12-28 under a policy that reduces the risk and guarantees nothing: original files of the provider are trusted when they are first used, their SHA-256 is recorded and passed as `known`, which is
  checked before decoding, and both kinds of memory are checked.
- Decoding row by row, which no known file needs, takes about 0.05 to 0.1 ms for each row. DELTA encodings are recognized by the exact report of PyArrow 27.0.0; if another version reports them differently, such files are refused.
- A9 stays INCOMPLETE for both strategies.
