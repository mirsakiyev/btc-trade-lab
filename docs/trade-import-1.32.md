# Task 1.32 — Import of historical trades and 1m candles

Status: accepted by the owner on 2026-12-28, including its documented limitations and accepted risks. Published on `main` as
`287e4d6b2aea1bee55bd7e100f8d9d9285a9f1d2` with one normal fast-forward push. The implementation and the required tests passed the fifth independent review; the four before it
ended with FAIL. Project-authored specification; the permanent tests use synthetic values only.

## Purpose

`btclab/trade_import.py` turns trade files that are already on the disk into validated 1m candles, one private CSV file per month. The existing
aggregation (Task 1.19) and signal functions (Tasks 1.21 and 1.22) then work on them unchanged. Offline only: no download, funding, mark price,
order book, fills or backtest. No existing module changes.

Decisions of the owner: the budget for market data is permanently 0 USD. CryptoHFTData is the primary historical source (BTCUSDT USD-M perpetual
of Binance, since 2025-06-28, no account). PyArrow is allowed only for reading its Parquet files, since Task 1.33B also for
removing an outer Zstandard layer.

## Trust in the source

Trust on first use, decided by the owner on 2026-12-27: original files that were obtained directly from CryptoHFTData over its official HTTPS service are
trusted when they are first accepted. The importer records a local SHA-256 of each one and notices a later change as soon as an import into the same folder reads the
file again. This proves neither that the provider's data are right nor that a file is authentic. The provider told the owner that it guarantees no SHA-256 for hourly files, that a header with one is optional and
unreliable, and that corrected files replace the old ones at the same path. It permits automated private collection, storage without a time limit, backtests and
simulated paper trading from Ontario. An earlier rule of the owner, a matching SHA-256 of the provider for every file, was withdrawn for this reason.

**Accepted risk:** a file that the provider published with wrong or internally defective content. PyArrow decodes the files; beyond rule 2 their encoding is not
checked. Decoded trades are always checked by rules 3 to 10.

**Corrections of the provider** are handled by hand: read its page of known gaps and corrections; keep the accepted raw files and month files; put corrected files,
with copies of the unchanged ones that the import also needs, into a separate raw folder; import the affected months from it into a new, empty result folder
and compare. Nothing accepted is overwritten.

## Requirements and exclusions

Fixed by the owner on 2026-12-27, before the last correction. Required:

- right candles, times of availability and signals from original provider files, with unbroken trade numbers across files, days and months (rules 3 to 11);
- refusal of decoded trades, source files and separate imports that contradict each other, before anything is published (rules 2 to 10 and 14);
- month files that are complete, repeatable and protected against accidental change (rules 12 to 16);
- no deleted or overwritten source file or other existing file (rule 15); bounded memory (rule 17); private data outside the repository (rule 18).

Excluded, as accepted limitations:

- a deliberate, coordinated change of a month file together with its hash. Rule 13 finds some of these changes, but gives no guarantee;
- wrong content or internal contradictions of a provider file that PyArrow reads and whose decoded data keep all rules;
- as in the limits of the earlier versions: a false origin of a file, other programs that change files during an import, two imports into one folder at the same
  time, and loss of power beyond what the operating system promises for flushed files.

## Interface

- `import_days(raw, out, first, end)` imports the UTC days from `first` up to, but without, `end`. All lie in one month. It returns a `Summary`: path,
  minutes, market trades, special trades, and whether a file was written.
- `load_minutes(folder, first, end)` returns the `(MinuteBar, available_at)` pairs that the simulations take, contract `BTCUSDT`, basis `last`.
- `load_candles(folder, first, end, timeframe)` returns the candles of `aggregate`, with the minutes of one month at a time in memory.
- `python -m btclab.trade_import RAW OUT FIRST END` runs one import. Exit code 0, or 1 with the reason if it was refused.

Files keep the provider's layout, `RAW/binance_futures/YYYY-MM-DD/HH/BTCUSDT_trades.parquet`. The result is `OUT/BTCUSDT-1m-YYYY-MM.csv`. Both folders
must lie outside the repository.

PyArrow lives in its own environment, which Git ignores. The simulation never imports it; only the functions that read these files do:

```
python -m venv .venv-import
.venv-import\Scripts\python -m pip install --only-binary=:all: pyarrow==27.0.0
```

## Rules

1. **Refusal.** Any violation raises `ResearchError` with its reason, and for a trade with its file and number. No decoded trade is repaired, skipped or
   filled in, and no month file changes.
2. **Files.** An hourly file above 256 MiB is refused unread (the largest one seen has 30 MB). Its bytes are read once; the SHA-256 and PyArrow use the same
   bytes. Since Task 1.33B a file can have an outer Zstandard layer (`docs/zstd-files-1.33b.md`); then the SHA-256 still belongs to the file, and the following statements to its
   decompressed content. It has exactly the nine known columns with their names and types, in their order. These statements of the file about itself are checked, and no
   others: the signature `PAR1` at both ends; the embedded Arrow schema, also whether values may be missing; for each column in each row group the name, the
   physical type, the number of values and of nulls, a place in the file that no other column shares, and the smallest and largest value; the number of rows,
   also when PyArrow counts the content (`scan_contents`). Page checksums, extremes and the embedded schema are checked if the file has them. Refused are all
   key-value metadata except `ARROW:schema`, and a column stored in another file. Names that the writer gives itself or the root of the schema are not read.
   Needed are all hourly files of the range, the hour before it, the hour after it, and further ones until the last minute is proved. Every file has trades.
3. **Contract.** Symbol `BTCUSDT`, prices in steps of 0.1 and quantities in steps of 0.001, with at most 15 digits before the point. Spot files use the
   same symbol but finer steps. Special trades follow the same rules and may be zero.
4. **Trade numbers** are positive and rise by exactly one from row to row, across all files and including special trades. This check comes before anything
   is left out. So a gap, a repeated trade, also an identical one, and a wrong order are refused.
5. **Times** are UTC: the receipt in nanoseconds, event and execution in milliseconds. Execution times never fall and are not before 2019-09-01; the
   contract did not exist earlier. For every trade: execution <= event <= receipt, execution < receipt, and the receipt lies in the hour of its file. The
   provider sets the receipt of trades that it added later to the execution time. Their real availability is unknown, so a trade with equal times is
   refused.
6. **Types.** `MARKET` trades build candles and need a positive price and quantity. `INSURANCE_FUND` and `NA` are special trades: counted, never part of
   a candle, whatever their price. Every other type, for example `ADL`, is refused.
7. **Minutes.** The execution time decides. A trade of 11:59:59.908 that was received at 12:00:00.030 lies in the 12:00 file and belongs to the
   11:59 candle.
8. **Completeness.** A minute is complete only when a trade before its start and a trade at or after its end were read, with unbroken numbers between
   them. The end of a file proves nothing. A minute may be proved in any later hour.
9. **Availability.** `available_at` is the latest receipt up to and including the first trade at or after the end of the minute, rounded up to the
   millisecond. This is the receipt at the provider's recorder, not at the Lab.
10. **No market trade in a minute** of the range: refused, because no candle can be built without inventing one.
11. **Numbers** are read from the text of the source as exact decimals and written exactly, prices with one and volumes with three decimals; the source
    only has zeros beyond that. No float is involved.
12. **CSV.** Columns `start,open,high,low,close,volume,trades,first_id,last_id,available_at`; times in UTC milliseconds, the numbers of the first and last
    trade include special ones. The rows are one unbroken sequence of whole days and of trade numbers. After them, one line
    `source,<start of the hour in ms>,<SHA-256>,<first trade number>,<last trade number>,<first execution>,<last execution>` for every hourly file that was read
    for them, from the hour before the first day to the hour whose file proves the last minute, without a gap in hours or numbers. The last line is `sha256,`
    with the hash of all bytes before it. At most 16 MiB.
13. **Checks of a month file.** Refused are a wrong hash and any byte that differs from what the importer would write for these values. That finds accidental
    changes. In addition, whatever the hash says: prices, volume and number of trades that contradict each other; a first trade of a minute in a file whose hour
    ended before that minute began; a proof (the trade after `last_id`) that is in no source file; a time of availability outside the hour of the file with the
    proof (both ends of the hour are possible) or later than a receipt in nanoseconds can be (9223372036855); source files after the one with the last proof.
14. **One history.** All month files of a folder belong together, in whatever order they were imported and also if days or months are missing between them. The
    same hour must have the same `source` line everywhere, and different hours never have the same SHA-256. From hour to hour trade numbers rise, without a gap
    between consecutive hours, and execution times never fall. So no import can bring a trade into a minute that another one has closed. From month to month
    minutes and trade numbers connect, or rise if days are missing, and times of availability never fall. An import checks this with its own files before it
    writes, and also compares the complete minutes that it read with the stored ones. An accepted checksum is never replaced. Days can be added to a month if its
    sequence stays unbroken. An identical import changes nothing.
15. **Writing.** The complete month goes to a new temporary file with a unique name, is flushed to the disk, read again and compared, and only then replaces the
    old month file. The importer never opens an existing file for writing, and deletes only the temporary file that it has created itself. An interruption
    before the exchange leaves the old month file unchanged, one after it the complete new one. If the process is killed, its temporary file can stay behind; it
    is never read and can be deleted by hand. A month file must be a regular file: if one in the folder is a symbolic link, imports and loading are refused. A hard
    link is accepted and does no harm, because the exchange replaces only the name in the folder.
16. **Loading** needs every minute of the requested days, also across the files of several months, and checks the whole folder as in rule 14. `load_minutes`
    takes at most 100 days, about 125 MB; `load_candles` has only one month of minutes in memory.
17. **Memory.** One process, one thread for Parquet, batches of 65,536 rows. The free memory is checked before every hourly file, after it was read and before its
    rows are counted, before every batch, before every day of a month file that is read or written, and before the exchange of the file. Below 2 GiB, or if the
    amount cannot be read (it uses a Windows call), the call stops and nothing is imported.
18. **Private folders.** Raw data and results must lie outside the repository, under whatever name Windows knows the folder.

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). The first of the two allowed corrections came before the first
  review and closed test gaps. The first fresh Critical inspect review ended with FAIL for the implementation and the required tests (five blocking, four
  important findings) and with three material and three minor findings in the documents. The second correction addressed them. The second fresh review,
  of the complete result, also ended with FAIL (five blocking, one important finding), documents three material and three minor findings.
- The owner then authorized one more correction and one more review, as an exception for this task only. The third correction addressed the findings of the
  second review. The third fresh review, of the complete result, also ended with FAIL (six blocking, four important findings), documents six material and no minor finding.
- The owner then approved a rule with checksums of the provider, which could not be met, and replaced it by trust on first use, with a fourth and final correction
  and a fourth review, as the second exception for this task only. The fourth fresh review, of
  the complete result under the revised criteria, also ended with FAIL (three blocking, five important findings), documents four material and two minor findings.
- The owner then fixed the requirements and exclusions above and authorized a fifth, bounded correction and a fifth review, the third exception for this task
  only. Of the eight findings of the fourth review, the changed month files with a new hash (A2, A3) are an accepted limitation; the others were corrected.
  The fifth fresh review, of the complete result under these requirements, ended on 2026-12-28 with PASS for the implementation and the required tests, with one
  minor finding, and with one material finding in this document: the statement that all wrong versions tried are noticed. The reviewer had found three more. They are
  now listed under Limits. The minor finding, a wrong trade number in a message, is listed there too. The owner accepted this correction of the document without
  another review, as an exception only for documentation, and also the minor finding and the uncovered variants. Code and tests are the reviewed ones.
- The findings on the documents and what became of them are in the table at the end of this section.
- All 841 supported tests pass: the 766 earlier ones, unchanged, and 75 new, 17 of which need PyArrow and run in its environment. The experimental
  replay keeps its 602 failure entries. The engine version is unchanged, and 12 run files written by `3025946` open and complete with the same state.
- Real data, private, one day (2026-12-26 UTC, 26 hourly files that were already there): 3,193,199 trades, 445 of them special, 1,440 minutes. Open, high,
  low, close, volume and number of trades equal the official 1m file of Binance in every minute. The 288 5m and 6 4h candles and the results of both
  indicators equal those from the official minutes; SuperTrend gives five signals. Six 4h candles are too few for Hull Suite, so its signals are
  tested only with synthetic data. A second import changes nothing.
- The minutes of that day were available 120 ms to 3.5 s after their end, half of them within 260 ms.
- A separately written draft gives the same values in all columns. An own model of the rules agrees with the final module on 944 random synthetic
  imports of separate and neighbouring days around the end of a month, in random order, with late proofs, changed files, repeated trade numbers and trades
  executed days earlier; 644 of them had a reason for refusal.
- One day takes 15 s and at most 108 MB of memory, and 139 KB as CSV. Estimated from it, a month takes about 7 minutes and 4 MB; its trade files take
  0.6 to 1.4 GB.

| Review | Findings on the documents | What became of them |
|---|---|---|
| 1 | Material: too absolute guarantee for interruptions; undisclosed limit of one hour for the late proof; overstated memory protection. Minor: every error said to name file and trade; equal times said to prove a later addition; no free live feed said to exist | Wording corrected, the limit removed, the missing memory checks added |
| 2 | Material: overstated guarantees for metadata and schema; "nothing is skipped"; contradictions between imports not mentioned. Minor: removal of temporary files; missing units and limits of digits; delayed replay shown as undecided | The minor ones corrected. The material ones were corrected only for the reported cases and came back in review 3 |
| 3 | Material: metadata and schema; "nothing is skipped"; proof exactly on an hour; contradictions between imports; impossible times across months; links and interruption | Corrected for the reported cases; metadata and schema, contradictions, and impossible times came back in review 4, and the wording about links in part |
| 4 | Material: physical types; stored values and proof times; order of executions between separate imports; memory check before the count of rows. Minor: hard links; missing page checksums claimed for all files of the provider | Corrected with the fifth correction. The fifth review found all findings on the documents of reviews 1 to 4 corrected or, for month files changed on purpose, excluded by the owner |
| 5 | Material: the statement that the tests notice all wrong versions tried | Corrected without another review, as the exception of the owner above |

## Limits

- The exchange and market of a file are known only from its folder, symbol and steps. After a change of a step by Binance, a value off the
  old step is refused until the rule is reviewed; as long as every value fits the old one, the change is not noticed.
- Days with a gap in the provider's files, with later added trades, with an unknown trade type or with a minute without market trade cannot be imported.
- Special trades had the price and quantity zero in all samples. Others are left out too, but no comparison with official candles covers them.
- The 27 sample files have no page checksums. Damage before the first acceptance that breaks none of the rules is not noticed, and neither is a wrong price of
  the source. The local SHA-256 only shows later changes, and only when a file is read again.
- If an hourly file was replaced since, every import that reads it again is refused, even if the change has no effect.
- Every import and every loading reads all month files of the folder, about two seconds for each. A damaged one stops both. Files in different folders are
  not compared.
- The exclusions above.
- Settled funding is missing here. Task 1.34A (`docs/funding-evidence-1.34a.md`) compares rates of the mark price files with documented ones; the marks of the settlements are still missing. There is no confirmed free live feed;
  a delayed replay is an approved future task.
- An extremely long invalid text value that is repeated in many rows of a small file is decoded for a whole batch before it is refused: 16 MB in Arrow for 512 rows of 32,000 characters, about 2 GiB for a full batch. Task 1.34A corrected this only for
  mark files. No real file shows it. Also open, seen only in the code and not tested here: PyArrow commits memory by sizes that a file states about itself, and reading the metadata of its columns could end the whole process if the end of the file is damaged; the SHA-256 is not compared before decoding.
  Since Task 1.34A the shared check of the memory also needs 2 GiB that Windows can still commit.
- A9 stays INCOMPLETE for both strategies. Signals on these candles are no evidence of parity with TradingView.
- If PyArrow finds a missing value in a row group, the message can name the last valid trade before the group instead of the faulty one. The file is refused.
- The tests do not notice at least three wrong versions, found by the fifth review: the symbol checked only for market trades; falling execution times accepted after
  the first trade that proves the end of the range; declared missing values checked only for the first column. The module refuses all three cases. Others may
  exist; the exact total is not known.
