# Task 1.34A — Evidence for historical settled funding

Status: accepted by the owner by exception on 2026-12-29, including the four findings of the last review, the documented limitations and the uncovered test variants. All seven independent reviews ended with FAIL, five of the complete result and two limited ones; there is no independent PASS. Published
on `main` as `0a5cff07eba5a73bc26d15d19bc2559c158f19a8` on the same day with one normal fast-forward push, whose authorization has expired. The exception does not waive genuine corruption of data, wrong financial results or the safeguards of the memory. The external evidence stays INCOMPLETE.
Project-authored specification; the permanent tests use synthetic values only.

## Purpose

`btclab/funding_evidence.py` finds funding rates in mark price files of CryptoHFTData that are already on the disk (BTCUSDT USD-M perpetual of Binance) and compares them with documented settled
funding. Offline only, evidence only: nothing is paid, stored or passed to the replay. The payments of the account are Task 1.34B, which is not started.

The provider streams a funding rate and the time of the next settlement about once per second. When that time moves on, the settlement it named has passed. The first rate after this roll is a
**candidate** for the settled rate, nothing more.

## Requirements and exclusions

Fixed before the redesign and each of its corrections were coded, from the decisions of the owner on 2026-12-28. Required:

- one run and one comparison: all given hours are read one after the other in one call, without keeping the history in memory; contradictory updates are refused across files; no way to combine separate results;
- a settlement that the stream has named stays in the result, also if updates or hours are missing; nothing is concluded about a gap, and every hour that is left out is one;
- a rate that both updates of its roll prove is never dropped because of an earlier gap, so that a difference from the reference cannot be hidden; the interval is judged on its own;
- a candidate is never called settled; time, rate, interval and mark of a settlement are judged separately; confirmed values, candidates, missing evidence and conflicts are named;
- the preserved reference of November 2026 is accepted only by its checksum, which was verified independently and does not come from the caller or the file;
- exact decimals, units of time, origin, SHA-256 and receipts are kept; no look-ahead; no assumed interval of eight hours; missing evidence never becomes zero; a mark near the settlement is never taken for its mark;
- the shared mark reader never expands a long invalid text of a dictionary for many rows; the limits of size and the results for valid files stay as they are, also if a file stores a long text that no row uses;
- the policy for trust and memory of rule 11, also during the comparison and the report; a failure of the memory always ends the call and never starts another way of decoding.

Excluded: funding payments and `Settlement` records; changes of ledger, engine, simulations, restart, strategies or eligibility; additional delays; live data, downloads, accounts and new dependencies; a stored dataset or
a framework for providers; other reference files than the preserved one, and an own check of its ZIP structure; an own check of the internal encoding of Parquet; memory that PyArrow commits for sizes in a file, damaged or real, a limitation accepted by the
owner under rule 11; the trade import (Task 1.32), except for the shared check of the free memory. As before: wrong content of a provider file that PyArrow reads and whose decoded values keep all rules; a false origin of a file or of a record that the caller
builds; other programs that change files during a call; records that were altered after their creation, and arguments of other types than described.

## Interface

- `evaluate(raw, hours, settled=(), known=None)` returns a `Report`: `evidence` (one `Evidence` for each settlement, in the order of time), `counts` (rule 9), `duplicates` (repeated updates left out) and `sources` (SHA-256 for every hour). `raw` is the
  private folder of Task 1.33, `hours` the start of each hour in ms (UTC), `settled` the documented records, `known` recorded SHA-256 values by hour. There is no function for parts of a run or for adding results.
- `Observation`: one settlement named by the stream, with `settlement` (ms), `rate` or `None`, `interval` (ms) or `None`, and `event_time` (ms), `received_time` (ns, as recorded), `available_at` (ms, the receipt rounded up), `source` (path below `RAW`)
  and `sha256` of one update: the first one after the roll if there is a rate, otherwise the last one that named the settlement.
- `SettledFunding`: one documented record with `source`, `sha256`, `contract`, `time` (ms, as recorded), and `rate`, `interval` (ms) and `mark`, each `None` if the record does not name it.
- `read_reference(path)` returns the records of the preserved reference file.
- `Evidence`: the findings `time`, `rate`, `interval` and `mark`, the `observation` or `None`, the different documented records `settled`, and `sufficient` (rule 8).

## Rules

1. **Run.** 1 to 744 full UTC hours, not before 2019-09-01, in rising order without repetition; hours may be missing between them. Every file is read once, checked and dropped before the next one. A violation of rules 1 to 4, 6, 7 or 11 raises `ResearchError`,
   for a file with its path, and there is no partial result.
2. **Files.** Folder, one read, schema, outer layer, limits of size, one thread, batches, the handling of long texts and the checks of memory are those of Task 1.33. If `known` holds a SHA-256 for an hour, it must be equal; that is checked before the file is decoded. The columns decoded here are `received_time`, `event_time`, `symbol`, `funding_rate` and
   `next_funding_time`, never a price.
3. **Values.** Symbol, event time and receipt are checked as in Task 1.33. A rate has an optional minus, one digit, and at most 18 digits after a point; no plus and no exponent. The next funding time is a whole second in ms, not before 2019-09-01, and its
   value in ns fits into 64 bits. A missing value is refused, never read as zero.
4. **Order.** From update to update, also across files and missing hours, neither event time, receipt nor next funding time falls, and the next funding time moves on only in an update whose event time has reached the old one. Rows with the same event time are one
   update if rate and next funding time are equal, and the first receipt counts; otherwise they are refused.
5. **Settlements of the stream.** Every settlement that an update names gives exactly one `Observation`. Its rate is the one of the first update that names a later settlement, if the run holds this update and the last one that named the settlement, and no other update after the settlement can lie between
   them. Otherwise the first rate may be lost, and there is none.
   - An update is missing, by the estimate of Task 1.33, if two event times are 1,500 ms or more apart.
   - An hour that is not in the run, the one before the first hour included, can also hold an unseen update. Its event time lies before the start of the next given hour. So it can hide the first rate only if both the settlement and the update that named it last lie before that start, also if repeated or late updates
     come first. Such a settlement is not covered and gets no rate, even if the times leave no room for another update (decision of the owner: never confirm a settlement across missing coverage). A settlement at or after that start keeps its rate, but its time alone proves nothing without both updates.
   - The settlement named last has no rate, even if it lies after the last hour. If other settlements lie in a gap, the stream does not name them, and they are not added.

   The interval is the distance from the settlement before, if both have a rate and no update can be missing anywhere between the two rolls; otherwise it is `None`. So a rate can be confirmed while its interval is unknown.
6. **Documented records.** The contract is `BTCUSDT`. Numbers are exact decimals within the limits of `btclab/ledger/money.py`; a mark and an interval are above zero, a rate may be negative or zero. `time` has the limits of rule 3 but need not be a whole second.
   At least one of `rate`, `interval` and `mark` is given. `mark` is only for a mark that the source records for this settlement; a price from a stream near that time does not belong there, and the module cannot notice such a mistake.
7. **Reference.** `read_reference` accepts only the preserved monthly file of Binance's public archive for November 2026. The module holds a fingerprint, the SHA-256 of the checksum that is recorded in the private notes and was equal to the one published by Binance.
   It was calculated from that record, not from the file. The checksum and the notes are not part of this repository. The caller cannot name another one. The file is read once, and exactly the bytes that fit the fingerprint are parsed, with the standard library. Times are in ms, intervals in whole hours. The file names
   neither a mark nor a time of availability.
8. **Judgement.** Records belong to the same settlement if their times fall into the same full second, because the archive records times a few milliseconds late. For each settlement, `time`, `rate`, `interval` and `mark` are each a `Finding` with `status`, `value`,
   all different `documented` values and the `observed` one or `None`:

   | Status | Meaning | `value` |
   |---|---|---|
   | `confirmed` | documented and observed, all equal | that value |
   | `documented` | only in documented records, all equal | that value |
   | `candidate` | only in the stream | that value |
   | `missing` | no evidence | `None` |
   | `conflict` | at least two different values | `None` |

   Values are compared exactly; the number of written zeros does not matter. The value of `time` is the full second, and `documented` holds the times as recorded; `confirmed` means there only that the stream named this settlement too, not that its roll was seen. An interval is also in `conflict` if another settlement of the result lies inside it. The stream never gives a
   mark, so a mark is at most `documented`. `sufficient` is true if the rate is `confirmed`, the mark `documented` and the interval no `conflict`.
9. **Counts.** For `time`, `rate`, `interval` and `mark` the number of settlements with each status, and the number of `sufficient` ones. Every settlement counts once, however many records name it.
10. **Availability.** In a simulation, a rate was available as a candidate at `available_at` at the earliest, never at the settlement, and the observation does not tell that it was confirmed later. Documented records have no time of availability here, so for a rate that only they contain
    nothing shows when a simulation could have known it.
11. **Trust and memory.** A policy that reduces the risk, no guarantee. Original files of CryptoHFTData are trusted when they are first used; the caller keeps their SHA-256 (`sources`) and passes it as `known`, so that a changed file is refused before it is decoded. At least 2 GiB of physical memory and
    2 GiB of the memory that Windows can still commit must be free, before each file, after it was read, during decompression and decoding, and before, during and after the comparison and the report. If one of the two is lower or unknown, if the measurement fails in any way, or if Python or PyArrow runs out of memory, the call
    stops. Decoding row by row is allowed only for the three reasons in rule 9 of Task 1.33; every other error, also an unknown or ambiguous one, stops the call. PyArrow commits memory by sizes that a file states about
    itself, up to 2 GiB for one page by calculation, before it can refuse the file. No check prevents this within a single step.

## Required tests

Synthetic values only: positive, negative and genuine zero rates; the forecast before and the rates after the roll; a roll across batches, files and days; missing updates and missing hours before, at and after a roll, with every named settlement kept; no interval across a gap;
early, falling and contradictory next funding times, also across files; repeated updates and records; changing intervals; wrong units of time; receipts long after the event; records that contradict each other or the stream; missing marks, and a stream mark that never becomes
evidence; ordinary and wrapped files; the reference refused after any change of a byte and never accepted by a checksum of the caller; for both functions of the mark reader, a long text that is never repeated for many rows, also with a damaged footer, and equal results for valid files of
every text encoding, also with long texts that no row uses; left-out hours with repeated and late updates after them, with rates that are proven or not, equal to the reference or different, at the border by one millisecond; a changed file refused before it is decompressed or decoded, in both functions, ordinary and wrapped; both kinds of memory below the limit or unknown, a
failing measurement, and simulated failures of Python and PyArrow to get memory, in every phase and in unusual forms; unknown and ambiguous errors that never lead to decoding row by row, and the three reasons that do. The 895 earlier tests stay unchanged.

## Results

- **Change:** the module, its tests, in the private reader of `btclab/mark_import.py` an optional parameter for the columns and the look-through of long texts, and in `btclab/trade_import.py` the shared check of the memory, which also covers the memory that can still be committed and refuses any failure of the measurement. The
  ordinary decoding is as published, and `load_marks` gives the same results; if memory runs out while it reads a file or builds its result, it now raises `ResearchError` too.
- **Tests:** all 961 supported tests pass, the 895 earlier ones, unchanged, and 66 new, 25 of which need PyArrow. The engine version is unchanged, `58d99464954b660c1889b1e7e04f62c3a6031732ffd43b24377e9c6e511a2131`. The experimental replay, with its known failures, is classified separately and was not run.
- **Superseded tests** of the first design, never published: separate loads and their combination, the ZIP structure, receipts of documented records, and limits by declared sizes. What they protected is now impossible by design or covered by the tests of the run, of the fingerprint and of damaged sizes.
- **Memory:** a text of 32,000 bytes that a dictionary holds once and 512 rows use is refused with at most 0.1 MB in Arrow. With PLAIN encoding the page itself holds the text for every row, and PyArrow needs 16 MB for it. 3,164 single changed bits in headers and footers of three small files raised the physical memory of the process by at most about 27 MiB, no more than a page of them really contains, and its committed
  memory by at most about 54 MiB. The process never aborted; the first design could be aborted by one damaged byte, because it asked PyArrow for the sizes of the columns.
- **Valid files:** 500 synthetic files of all text encodings, six forms of compression and different row groups give the rows of the published reader, and so do all 233,383 updates of 65 real files. These take 2.9 s instead of 2.6 s.
- **Rows:** all 233,383 rows of the 65 real files are decoded, equal in number and content to a separate reading of the whole tables and to the row counts in the files; none needed decoding row by row, and no row is repeated. 59 hours have 3,600 rows. In the other six, 617 seconds have no row in the source, the same number that
  `load_marks` estimates as missing. The provider gives no row counts apart from the files, so a loss before the download cannot be checked.
- A separate model of the rules agrees with the module on 81,079 random synthetic runs, many with left-out hours and late updates; 31,833 had to be refused.
- **Real data**, private: 65 hourly files of CryptoHFTData (23 of them wrapped) in one run of 1.2 s, and the preserved reference for November 2026, whose checksum is the recorded one. All 65 files have their recorded SHA-256. Every observation equals a separate reading of the same files; the receipt of a candidate came 1.2 to 2.5 s after the
  settlement. 40 of the files had been only in a temporary folder and were copied to the private one, with equal sizes and SHA-256. One more hour there is refused because its receipts fall, by `load_marks` too, and was not copied.

  | November 2026 | Settlements |
  |---|---|
  | in the reference | 90 |
  | rolls visible in the local files | 16 |
  | rate equal to the reference, as exact decimals | 16 (9 positive, 7 negative) |
  | rate different | 0 |
  | rate not confirmed, because no local file shows the roll | 74 |
  | interval observed, both equal to the recorded 8 hours | 2 |
  | mark of the settlement documented | 0 |
  | mark missing | 90 |
  | sufficient for a payment | 0 |

  In all 65 files the next funding time changes 76 times from one update to the next. 43 of these changes are observed rolls with both updates: the 16 of November and 27 of other months. The other 33 lie across hours that are not in the run and prove no rate.

  All numbers are those of the first design except the intervals, three before. One of them is no longer observed, because 14 updates are missing between its two rolls and nothing is concluded across a gap. The other 27 candidates, from July 2025 to December 2026, have no
  approved reference and stay unconfirmed.

## History

- **First design** (separate loads, `compare`, `coverage`, an own ZIP check). Codex implemented it at Critical (gpt-6.3-astra/xhigh). A first correction, before any review, repaired the loss of settlements that had passed a few milliseconds before the first update of a file.
- **First review: FAIL** for implementation and required tests (one blocking, three important, one minor finding), documents two material and two minor, evidence INCOMPLETE for rates, intervals and marks. Blocking: a malformed reference row used a multiple of its size in memory.
  Second correction, and a separate run that completed three test cases only.
- **Second review: FAIL** (one blocking, two important, one minor), documents one material and one minor, evidence INCOMPLETE as before. Blocking: a long invalid text, repeated in many rows of a small file, was decoded for a whole batch, about 4 GiB, before it was refused, also in `load_marks`.
  Both regular corrections were used. The owner authorized a third correction and a third review as an exception.
- **Third review: FAIL** (four blocking, three important), documents four material and two minor, corrected; evidence INCOMPLETE as before. Blocking: contradictory results of separate comparisons could be added; a contradictory repetition was not noticed if hours were loaded separately; a second member
  name inside the reference ZIP was ignored; the limit for text followed the declared size, so that one damaged byte switched it off. Important: a named settlement could disappear between separate loads; a limit of 256 MiB for a row group refused very large valid files; contradictory details of the ZIP directory were accepted.
- **Redesign**, authorized by the owner together with one more review as a final exception: this document. One run replaces separate loads and comparisons; the fingerprint replaces the caller's checksum and the ZIP check; the length check of Task 1.33, rule 9, replaces both limits that used declared sizes. Codex implemented it in a new session at Critical (gpt-6.3-astra/xhigh, confirmed). A second run
  of this session moved the length check to another reader of PyArrow, because an earlier test counts the calls of the decoding, a third one changed only tests, after eight
  of 82 deliberately wrong versions had not been noticed, and a fourth one added the limit of 65,536 different texts, because the check needed ever more time and memory for very large files.
- **Fourth review, of the redesign: FAIL** (two blocking, two important findings), documents four material and one minor, corrected; evidence INCOMPLETE for rates, intervals and marks. A first attempt was stopped by an automatic filter of the provider of the reviewer before it gave a verdict, and was repeated with the
  unchanged brief. Blocking: PyArrow commits memory by damaged sizes; a late update after a left-out hour could become a confirmed candidate. Important: a valid file with a long text that no row uses was refused; the memory was not checked while the report was built.
- **Correction**, authorized by the owner together with a fifth review as one more exception. The owner accepted the first finding as a limitation under the policy of rule 11. Codex corrected the other three in the session of the redesign, in one run.
- **Fifth review: FAIL** (one blocking, two important findings), documents one material and one minor, corrected in the text; evidence INCOMPLETE as before. Blocking: at the beginning of a run and after a left-out hour, a rate that was proven was dropped, so that a different documented rate could stay hidden. Important: a memory
  failure during the look-through of long texts started decoding row by row; no test noticed if `load_marks` compared a recorded SHA-256 only after decoding.
- **Targeted correction** of these three findings, authorized by the owner together with one limited review as one more exception. Codex designed and implemented it in one new session at Critical (gpt-6.3-astra/xhigh, confirmed). The sentence of rule 5 about settlements that are not covered was made explicit afterwards; the
  behaviour is the one that was tested.
- **Limited review** of the targeted correction, its effects and its documents, not of the complete task: **FAIL** (one blocking, one minor finding), documents three material and one minor, corrected in the text; evidence INCOMPLETE as before. The handling of gaps and the order of the checksum passed. Reproduced by the
  orchestrator with simulated failures: the reader stopped only for the memory errors that it knew by type or number. For one in another form, for example only as a text, it still went on row by row and returned a result, against rule 11, although the rows themselves were decoded in the ordinary way. Minor: a comment in a test explains the border of one millisecond wrongly; the expected value is right.
- **Fail-closed correction** of this finding and the comment, authorized by the owner together with one more limited review. Codex designed and implemented it in one new session at Critical (gpt-6.3-astra/xhigh, confirmed): decoding row by row only for the three reasons in rule 9 of Task 1.33, every other error refuses the file. All failures that the orchestrator simulated stop now.
  Before the review the orchestrator found that a valid file with DELTA text was refused if the caller was handling another exception. The owner authorized one more implementation run, in which Codex corrected this in a new session with the same settings; an exception that arises within the reading and is linked to the report still refuses the file.
- **Second limited review**, of the fail-closed fallback and what it affects directly, not of the complete task: **FAIL** (three blocking, one important finding), documents two material and one minor, corrected in the text; evidence INCOMPLETE as before. All reproduced by the orchestrator and **accepted by the owner by exception**:
  1. blocking, only with an artificial error: if the end of an iteration (`StopIteration`) carries a memory failure as its cause, it counts as a normal end. Rows can then be missing without any message, and with them marks, candidates or settlements, so that a difference from a documented rate would look like a
     missing observation; or a long text is expanded for many rows. No natural case is known, and the reviewer found no sign that PyArrow reports this;
  2. blocking, with a valid file: with PLAIN encoding PyArrow collects the different texts across row groups. So a file with more than 65,536 of them altogether is decoded row by row, although no row group has that many. The rows are right, but take longer;
  3. blocking, only with an artificial error: a report about DELTA text with an additional attribute set by hand is still recognized;
  4. important, only with an artificial error: an error that does not belong to Python's class `Exception` ends the call without `ResearchError` and path. Nothing is returned.

  None of them concerns the real files, which have one row group and at most 3,600 rows each.

## Limits

- The real evidence is INCOMPLETE. No approved source gives the marks of the settlements, so no payment of November can be calculated.
- That the first rate after the roll is the settled one is an observation (see Results). No document of the provider or of Binance that could be read states it.
- After a gap over several settlements the stream names only the first of them. The others appear only if a documented record names them.
- A run is refused as a whole if one hour is missing on the disk, or if its damage or a contradiction is noticed; that hour has to be left out. Damage in a column that is not decoded, such as the prices, is noticed with `known`, otherwise only if the outer layer of a wrapped file shows it. If the exchange moved the next settlement to an earlier time, all later hours need a run of their own, whose counts cannot be added.
- If the provider repeated an old next funding time for hours, the first rate after the roll would still be the candidate. `event_time` shows how long after the settlement it came.
- The recorded interval is taken as the one that ended with the settlement. The archive does not explain it, so a change of the interval could show a conflict that is none.
- Records 1 ms before a full second or later than 999 ms after it count as another settlement. Both then appear, each without the evidence of the other.
- When a documented mark would have been available in a simulation is unknown. Task 1.34B needs a decision about it.
- An update that is received only after the last given hour, or a contradiction in an hour that was left out, is unknown to the run.
- Rule 11 reduces a risk and guarantees nothing. The checks run between the steps of PyArrow, not within them, and a file that was already damaged or wrong when it was first used is not noticed by its SHA-256.
- The tests cannot notice a wrong fingerprint in the module; the private run did check it. By the fifth review, they also do not notice next funding times on 100 ms. By the limited review: an interval
  across a left-out hour that is bridged by about an hour of late updates, and a checksum that `load_marks` compares late from the second hour on. By the second
  one: several single checks in the recognition of the DELTA report. The exact total is not known.
- The four findings of the second limited review, accepted by exception (see History). A comparison of the decoded rows with the row count in the file, as done for the 65 real files, would show the first one; the module does not do it.
- After a gap of 1,500 ms or more there is no rate, even if the next update lies exactly at the settlement and so must be the first one after it. No real file has such a case.
- A9 stays INCOMPLETE for both strategies.
