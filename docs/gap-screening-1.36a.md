# Task 1.36A — Gap-aware signal screening

Status: specification approved by the owner on 2027-01-01 with clarifications, which are part of the requirements below; implemented with synthetic data; the third and final independent review of 2027-01-01 ended with **PASS** for implementation and tests, documents and external evidence. The owner then accepted the synthetic stage and authorized the real-data stage of 2027-01-01: the comparison with the importer **passed**; the screening of October and November 2026 was **refused, so there is no report** (see Real-data stage). A diagnostic count then found the cause: 44 market prices of 2026-11-21 with two decimals. The owner authorized one exceptional correction for them, the **price amendment** of 2027-01-01 (4, 5, 13, 14), with synthetic data and one fresh independent review, which ended with **PASS** for implementation and tests, documents and external evidence. It does not reset the count of corrections, and no further one is authorized. With a further approval the comparison with the importer was repeated and **passed**, and the screening of October and November 2026 ran once and is **complete** (see Real-data stage). The owner accepted the task on 2027-01-01 within its research-only scope, and it was published on `main` together with Task 1.36 as `b5d3a7d13aa20d67187b860a67c64484d078821f` on the same day with one normal fast-forward push. It claims neither profitability of an execution nor parity with TradingView. Project-authored specification; the permanent tests use synthetic values only.

## Purpose

The importer of Task 1.32 refuses October and November 2026, because trade numbers are absent between observed trades. That refusal stays: the strict screening of Task 1.36 remains blocked for this period. `btclab/gap_screening.py` is a separate, research-only
report. It reads the same trade files, marks what the discontinuities can have touched, and says for each strategy what the observed data supports. It is a screening of signals, not a backtest.

## Terms

- **Discontinuity**: two neighbouring observed trades whose numbers differ by more than one. The numbers between them are **absent**. Nothing independent confirms that they were trades, and unbroken numbers do not prove that the source is complete.
- **Affected interval** of a discontinuity: from the execution time of the trade before it to that of the trade after it, both included. This is a conservative convention of the screening, not a proof of where anything is missing.
- **Affected** minute, hour or candle: one that contains at least one millisecond of an affected interval.
- FIRST and END: the whole UTC days of the call, END not included.

## Requirements and exclusions

Fixed before coding. Required:

1. **Reuse.** Signals come from the accepted `supertrend` (Task 1.21) and `hull_suite` (Task 1.22), trades from `read_trades` (Task 1.32); pairs and statistics follow Task 1.36 and reuse its functions where they fit. No accepted module, no file of Task 1.36 and not the engine version change.
   Standard library only, apart from what these modules need; importing the module does not import PyArrow.
2. **Period.** FIRST and END follow the rules of the importer, at most 100 days. The hour files are decoded once, in order, one at a time, as the importer does: from the hour before FIRST through the file that contains the first trade executed at or after END. That file is checked to its end.
3. **Integrity of the files.** RECORD is a private text file in the format of `sha256sum`: 64 lowercase hexadecimal digits, a space, a space or `*`, and the path of an hour file relative to RAW in exactly one spelling, `binance_futures/YYYY-MM-DD/HH/BTCUSDT_trades.parquet`. Every line, also the last one, ends with LF or CRLF. Any other line, also another spelling of the same path, and a path that occurs twice refuse the run. Every hour file that is read needs its entry; entries of other hours are not
   used. The digest of the very bytes that are decoded must
   equal the entry before they are decoded. After the last hour, and before anything is printed, every file that was used is read again and its digest compared again. Any difference refuses the run. The digests show agreement with RECORD and nothing else: that RECORD describes the approved files is the responsibility of the operator.
4. **Rules for trades.** Every rule of the importer for trades stays, apart from the three named here: type and symbol, positive number, receipt inside the hour of its file, execution not before the earliest date, not after the event and not before the previous execution, event and execution against the receipt, formats of price and quantity, no zero in a market trade, known trade types, no empty or
   absent hour file. A repeated or falling number refuses the run.
   - Numbers may rise by more than one: that is a discontinuity.
   - **One approved timestamp exception**: in the hour file `2026-10-08/01`, that is among the trades received during this UTC hour, one single trade may have an execution time exactly 1 ms after its event time, if both times lie on 2026-10-08 (UTC). The known anomaly was identified by its hour file; it is the only such trade in the approved files. Its times stay as they are and are used as they are. The interval from its event to its execution time is affected like that of a discontinuity. A second such trade in this file, such a trade in any other file, or
     any larger deviation refuses the run. There is no general tolerance.
   - **One approved price exception** (price amendment): a `MARKET` trade in an hour file of 2026-11-21, that is received during this UTC day, and executed at or after its beginning, may have a price with exactly two significant decimals. Its text has one to 15 digits, a decimal point, any digit, a digit from 1 to 9, and after that only zeros, which the importer permits after its one decimal too.
     One run accepts at most 44 such trades from at most three hour files, because that is the known anomaly. One more trade or file, such a price in any other file, with an earlier execution or in a trade of another type, more significant decimals, and every other form of a price or a quantity refuse the run with the reason for an invalid price or quantity. All other rules hold for these trades too.
     Why these prices have a second decimal is unknown. The exception is no general acceptance of two decimals, and it does not change the tick size of the instrument.
5. **Candles.** 5m and 4h candles are built only from observed market trades: open, high, low and close in the order of the trade numbers. Nothing is filled in, carried over or interpolated. The volume of an affected candle is unknown (`None`). A candle without an observed market trade is not built, and the section of its strategy is refused (10, 11).
   For data that the importer accepts, both series are equal to those of `load_candles` in every field.
   Every price stays exactly the observed one from the text of the trade through the candles to the accepted strategy functions, the movements of pairs and the next minute: no rounding, cutting, floating point, skipping or replacement. A candle price that is a multiple of 0.1 keeps the one decimal of the importer, every other one has its two decimals.
6. **Close.** The close of a candle is **confirmed** if the trade numbers are unbroken from its last market trade through the first trade of any type executed at or after its end, the confirming trade. Otherwise it is not confirmed.
7. **Availability.**
   - The calculated availability of a candle is that of the importer: the latest receipt of all trades from the beginning of the reading through the first trade at or after the end of the candle, rounded up to a millisecond. It can be later than the receipt of the confirming trade, because of an earlier trade. The report counts both separately, and no text infers one from the other.
   - The availability of a signal is the one that the accepted strategy function calculates from all candles it depends on.
   - The deadline is that of Task 1.36: 5,000 ms after the end of the candle is on time, 5,001 ms is late.
   - If the close of its candle is not confirmed, the availability of a signal is **unknown**. An unknown signal is its own class, before late and before ignored. It never opens or completes a pair, also not afterwards, and it is never counted as on time.
   - For the signals of later candles, such a candle counts with the receipts that were observed. Receipts of absent trades are unknown, so every calculated availability rests on observed receipts only. The report says so.
8. **Pairs and statistics** are those of Task 1.36 (requirements 4 to 14 there), with these differences: each signal has exactly one of the four classes used, late, unknown and ignored; an unknown signal is treated like a late one in every rule about pairs; the count of pairs that contain a late signal also includes an unknown one, and its label says so.
9. **Next minute.** The diagnostic is established only if the numbers are unbroken from the last market trade of the candle of the signal through the first market trade at or after its end, and that trade is executed within the first minute after the end. Otherwise, and for the last candle of the period, its outcome is not available (N/A) and has its own count, printed with the wording of Task 1.36, `not available`.
10. **Hull Suite.** Its section is printed only if every 4h candle of the period has a confirmed close; an internal discontinuity alone does not matter, because the accepted calculation reads only closes. Otherwise the section is refused. Long only, first possible signal on candle 63. Its label: supported by consecutive trade
    numbers in the provider's files, not independently confirmed.
11. **SuperTrend.** Its section is printed only if every 5m candle of the period was built. Its main result is the **continuous run**: one calculation over all observed candles, affected ones included. It is labelled approximate and exploratory, because absent highs, lows and closes change ATR, bands and trend for an unknown time.
12. **Restarted runs.** A stretch is a longest possible series of consecutive unaffected 5m candles. For each stretch the accepted function and the pairing start anew with its first candle, with their own warm-up. Every completed pair of the continuous run has exactly one of these results, decided in this order:
    - not comparable, affected candle: one of its candles, from the opening through the completing one, is affected;
    - not comparable, warm-up: its opening candle is one of the first 9 of its stretch;
    - reproduced: the restarted run of its stretch has a completed pair with the same opening candle, completing candle and direction;
    - not reproduced: every other one.

    The report prints the number of all completed pairs, of comparable, reproduced and not reproduced ones, and of both kinds of not comparable ones; how many of the reproduced pairs belong to a stretch that begins with the first candle of the period, because there both runs are the same calculation and the agreement says nothing; and
    the movements and the break-even fee of the reproduced pairs beside those of all pairs.
13. **Data quality**, for the whole period and for each month: discontinuities and absent numbers; affected minutes and hours; minutes without an observed market trade; for 5m and 4h each the candles, the affected ones, those without a market trade, those with a confirmed and a not confirmed close (a candle without a market trade has no close and is in neither count), and, among the confirmed ones, those
    whose confirming trade was received after the deadline and those whose calculated availability is after the deadline. Whether the approved timestamp exception was used is printed once. A discontinuity counts if its interval touches the period, in the month of the later one of FIRST and the beginning of its interval. This block is always part of a report.
    For the price exception, and apart from the discontinuities: once, the number of accepted trades and of their hour files in the whole run; for the whole period and for each month, and for 5m and 4h each, the candles that contain such a trade, and the candles whose open, high, low and close is such a price, each with its own count. The one for the closes of 4h is named in words of its own.
    A candle with such a trade is not affected in the sense of Terms for that reason: it keeps its volume and its place in a stretch.
14. **Statements.** The report always says: signal-only, no fills, no protective stop, no account result, funding unknown; not an approval of a strategy; no parity with TradingView (A9 is INCOMPLETE); this report does not replace the strict screening of Task 1.36; the meaning of discontinuities and affected intervals as under Terms; the limit of the
    calculated availability (7); for SuperTrend, that pairs across an affected candle can never be compared, which favours short pairs, and that reproduction is no proof of accuracy and no bound of the error; for the price exception, that these prices are used exactly as observed, that the reason for their second decimal is unknown, and that this is no statement about the tick size.
15. **No look-ahead.** More data at the end never changes a completed pair, the class of an earlier signal or the result of a comparison.
16. **Output.** Aggregates only, as in Task 1.36. The report is printed only when it is complete, with exit code 0; a refused section (10, 11) is named with its reason in a complete report. Every `Exception` while the report is built or written, also `OSError` and `MemoryError`, and also while the reason is chosen, ends with exit code 1, without a report
    and with one reason from the module's own fixed texts, which names the kind of the problem. Neither a reason nor a report contains a path, a file name, a trade number, a price or text of another error message.
    Supported is only the command as a process of its own with its ordinary standard output. Not covered: interruptions; programs that replace `sys.stdout` or `sys.stderr` (C1 of Task 1.36 is the same known limitation here); text that the destination has already taken; a reason that cannot be written; the start and end of the interpreter.
17. **Safety.** One process, one thread, foreground; nothing is written to the disk, no network. RAW and RECORD must lie outside the repository. Decoding stays bounded and sequential with the accepted reader and its limits. Below 2 GiB of free physical memory or of memory that Windows can still commit, or if one of them is unknown, the run stops; this is checked before every
    file and before the signals are calculated. The memory does not grow with the number of trades, apart from one decoded hour file.

Excluded: fills, sizing, stops, funding, fees as a booking and account results; estimates of absent trades or of the error of SuperTrend; other data sources, symbols, timeframes or strategies; parameters, configuration, export, charts, storage of candles; progress messages; changes of accepted modules; the comparison with the importer on real data
and the run for October and November 2026, which are later steps; wrong content that agrees with RECORD and the rules above; changes of a file after its second check.

**Required tests**, synthetic, with values calculated by hand where a number is stated:

- discontinuities inside a candle, across a boundary, with a neighbour exactly on a boundary or on its last millisecond, between two hour files, at the beginning and at the end of the period, and of more than one candle; each with the affected minutes, hours and candles of both timeframes;
- an absent high or low; minutes without a trade inside and outside a discontinuity; a 5m candle without a market trade; special trades just before and at a boundary, with and without a discontinuity around them;
- 5,000 and 5,001 ms; a confirming trade in the next hour file; an earlier trade with a later receipt than the confirming one, so that both counts differ;
- unknown signals as opening and completing ones, for the same rules as late ones; the next minute worse, equal, better and each case of `N/A`;
- SuperTrend: damage that changes a later signal (not reproduced), damage that fades (reproduced), both kinds of not comparable pairs, the first stretch, a period without any affected candle;
- Hull Suite: internal discontinuities give the same section as the undamaged data; one not confirmed 4h close refuses the section and leaves the rest;
- the exception: accepted once in its file, with its marks; refused twice, in another file, with 2 ms, with an event before 2026-10-08;
- the price exception: two decimals kept exactly as open, high, low and close of 5m and 4h candles, in readings of both strategy functions and in the movement of a pair, with values that one decimal would change upwards, downwards and at a tie, with further zeros and with 15 digits before the point; every count of 13 for it, apart from the discontinuities; 44 trades in three files accepted; refused: the 45th trade, a fourth file, the hour files
  directly before and after the day, an execution before the day, special trades, three significant decimals, every other form of a price, an invalid quantity; ordinary prices of that day as before; the importer still refuses the same trades;
- every rule of 4 refuses; an absent file, a wrong, absent or repeated entry of RECORD, another spelling of a path, a file that changes between the two checks;
- equality with `import_days` and `load_candles` in every field, and with the SuperTrend and Hull Suite statistics of Task 1.36, for data without discontinuities;
- a shorter period against a longer one (15); the monthly figures of more than two months; the fixed statements; refusals with fixed reasons at every stage; the command from files to the report.

## Interface

`python -m btclab.gap_screening RAW RECORD FIRST END` prints one report. RAW is the private folder with the trade files of Task 1.32. Discard every report of a process that did not end with exit code 0, or that was interrupted.

## Results

All with synthetic data, on the code after correction 2 unless stated otherwise:

- All 1,039 supported tests of the accepted tasks and of Task 1.36 pass unchanged in a clean copy of the committed files with only the three files of Task 1.36 and the three of this task, and 54 new ones, one of which needs PyArrow. The engine version is unchanged.
- Checks of the orchestrator, not part of the repository: a separately written model, which keeps all trades and searches them, gave the same data quality block and the same sections of both strategies for 116 random histories, and for 298 with the two earlier versions. They contain discontinuities, special trades, late and unknown signals, uses of the exception and every result of
  a comparison, but only 11 pairs of Hull Suite. 453 calls with an injected failure, and 569 with one odd value in one trade, judged by the importer too, gave no unexpected result.
- Real Parquet files with 1.44 million synthetic trades of two days: all 576 candles of 5m and 12 of 4h equal those of the importer in every field, and every line of both strategy sections of the report of Task 1.36 appears here too, apart from the added class of unknown signals. 5.0 µs for each trade, the importer 4.8. For 228 million trades that would be about 19 minutes; this is an extrapolation.
- No real data was used for these results.

After the price amendment, again with synthetic data only:

- In a new clean copy with the same six files all 1,093 tests that existed before pass unchanged, and 16 new ones, none skipped. The engine version, the importer, the strategy functions and the files of Task 1.36 are unchanged.
- The model of the orchestrator, extended by the price exception and by a rule of its own for what must be refused, gave the same report for 122 random histories and the same refusal for 50. Only four closes of 4h in them are such a price, and only four pairs of Hull Suite occur.
- Real Parquet files of one synthetic day with 44 such prices in three files, in two separate checks. The candles that the module builds from them, read directly and not from a report: all 288 of 5m and 6 of 4h equal the texts of the trades, and with ordinary prices those of the importer. The command as a process of its own: it prints 44 trades and three files, and it refuses a 45th such price. The importer refuses the 44 too.

## Real-data stage

Authorized by the owner and run once on 2027-01-01, in order, with the reviewed code unchanged:

1. Integrity: all 1,562 local files equal the SHA-256 digests recorded in Task 1.36, before and after the stage. RECORD names the 1,466 needed hours. For 1,465 of them the provider's MD5 had been compared at the download; for one older file (2026-10-01, hour 12) only a local digest of 2027-01-01 exists.
  No digest proves that the provider's files are complete.
2. Comparison with the importer on [2026-10-28, 2026-11-03), **passed**: all 1,728 candles of 5m and all 36 of 4h are equal in all 11 fields, including availability; so are all readings of both indicators, the 42 signals and 41 pairs of SuperTrend, and every line of both sections. No signal was late.
  The period has no discontinuity, so this says nothing about candles that one touches. Hull Suite had only 36 of the 63 candles it needs, so none of its signals was compared.
3. Screening of [2026-10-01, 2026-12-01), **refused** after 13.3 minutes with `invalid price or quantity` and exit code 1. At least one trade has a price or quantity outside the accepted form of Task 1.32. Nothing was inspected or repeated in this stage, and there is no report.

**Diagnostic count**, authorized separately and run once on 2027-01-01: one read-only pass over all 228,103,171 trades of the same 1,466 files, whose digests agreed before and after, with a program of the orchestrator that is not part of the repository. The only new violations of the rules for trades and files are 44 prices of `MARKET` trades with two significant decimals, the first in the hour file `2026-11-21/03`. They lie in three hour files of this day,
in 10 minutes, 6 candles of 5m and 2 of 4h; 42 are within 0.001 % and two within 0.01 % of the previous accepted price. No quantity is invalid. It found the 70 known discontinuities with 383,557 absent numbers, the one known timestamp anomaly, and a market trade in every interval of 5m and 4h. A later real run must find exactly these 44 trades in three files; otherwise its report is not valid.

**Second real-data stage**, authorized separately and run once on 2027-01-01 with the reviewed code of the price amendment. All 1,562 local files and RECORD agreed with their digests before and after.

- Comparison with the importer on [2026-10-28, 2026-11-03), **passed** again: 1,728 candles of 5m and 36 of 4h equal in all 11 fields, the same 42 signals and 41 pairs of SuperTrend, no use of the price exception.
- Screening of [2026-10-01, 2026-12-01), **complete** with exit code 0. The price exception agrees with the diagnostic count: 44 trades, three hour files, 6 candles of 5m and 2 of 4h. None of these prices is the open, high, low or close of a candle, so they changed no signal.
- Data: 70 discontinuities with 383,557 absent numbers; 86 affected minutes in 41 hours, 55 candles of 5m and 35 of 4h. An earlier count of Task 1.36 gave 85, 40, 54 and 34: it looked only for jumps of the trade numbers, by the same rule, and did not read event times. The report also marks the interval of the approved timestamp exception (4), which adds one minute, hour and candle of each kind; 5 closes of 5m not confirmed, all 366 of 4h confirmed; 4 candles of 5m available late, none of 4h. No signal was late or unknown.

| Before fees | Pairs | Mean | Median | Above zero |
|---|---|---|---|---|
| SuperTrend 5m, continuous, approximate | 499 | -0.0251% | -0.1517% | 33.07% |
| October | 270 | -0.0185% | -0.1167% | 32.96% |
| November | 229 | -0.0328% | -0.2317% | 33.19% |
| SuperTrend, reproduced pairs only | 436 | -0.0523% | -0.1636% | 30.28% |
| Hull Suite 4h, long only | 8 | -2.2638% | -1.8089% | 0% |
| October (from 2026-10-11 08:00) | 3 | -2.0574% | -1.6021% | 0% |
| November | 5 | -2.3876% | -2.0157% | 0% |

No row has a break-even fee, because every mean is negative before fees. Of 499 pairs of SuperTrend 450 were comparable: 436 reproduced, 14 not; 40 were not comparable because of an affected candle and 9 because of the warm-up. This is a screening of signals over two months, not a backtest, and no statement about profitability or about other periods.

## Limits

- The strict screening of October and November 2026 stays blocked. Results of this report are not a substitute and not comparable with a strict one.
- True highs and lows inside discontinuities are unknown. The error of SuperTrend has no proven bound, and restarted runs cannot supply one: a restarted run also differs because of its own start, with an assumed trend and a short history.
- Pairs across an affected candle can never be reproduced. The reproduced ones are a selection in favour of short pairs and no better estimate.
- A confirmed close rests on the trade numbers and receipts that the provider published, not on an independent source.
- October and November 2026 leave at most 304 candles of Hull Suite after its warm-up, too few to judge the strategy.
- The other limits of Task 1.36 hold here too, also C1.
- RECORD is as trustworthy as its origin, and every entry of it is kept in memory. The accepted reader checks each hour file internally with a scan of its own before it gives out the trades.
- Why the 44 prices of the price exception have a second decimal is unknown. The limits of 44 trades and three files describe the known anomaly, they do not explain it. The report prints both numbers, and the operator must compare them: fewer trades than 44 are not refused.
- The price exception is bound to the day and to the numbers, not to single trades: 44 other such prices of this day would pass too. That the approved ones are read rests on the original RECORD and on the comparison of the printed numbers.
- The tests do not notice at least five wrong versions, three named by the third review and two by that of the price amendment (see History). The exact total is not known.

## History

- Codex implemented module and tests at Critical (gpt-6.3-astra/xhigh, confirmed) on 2027-01-01 in one run. It reported one conflict between the requirements 2, 4 and 12 on one side and 15 on the other, with a synthetic example: an exception trade executed at the midnight that ends the shorter period. Before the first review the orchestrator named this case in 15 as excluded, without
  a change of the code, and clarified how the exception is identified (4), which words the report uses for N/A (9) and that close counts cover built candles (13).
- **First independent review**, Critical inspect, of the complete result on 2027-01-01: implementation and required tests **FAIL** (two blocking findings), documents **FAIL** (one material, two minor), external evidence PASS, because none is claimed. Its own calculations agreed with the module for candles, counts, 16,384 sequences of signals, 1,289 compared pairs and the importer.
  - A1, blocking: a second entry of RECORD for the same hour file in another spelling, for example with `./`, was ignored instead of refused.
  - A2, blocking, a conflict in the specification: the case excluded from 15 did not include a receipt at exactly 01:00:00.
  - Documents, material: the guarantee in 15 (A2). Minor: 304 candles hold for October and November, not for any two months; the trust in RECORD was not explicit.
  - Three wrong versions passed the tests: receipts of confirming trades cut to milliseconds before the comparison with the deadline; the mark of a pair lost if both a late and an unknown signal lie in it; `True` accepted as the first trade number. The module is right in these cases.
- **Correction 1** of at most two, on 2027-01-01: A1: RECORD has one exact form of a path, and other spellings and repetitions refuse. A2: both times of the exception trade must lie on 2026-10-08, so its interval cannot touch an earlier day, and 15 holds again without an excluded case. The three wrong versions named above are now noticed. The findings on the documents are corrected in this text.
- **Second independent review**, Critical inspect, of the complete result after correction 1 on 2027-01-01: implementation and required tests **FAIL** (one blocking finding), documents **FAIL** (one material), external evidence PASS, because none is claimed. A1, A2 and the three wrong versions are resolved. Again its own calculations agreed with the module, among others for
  4,096 sequences of signals and 1,024 compared pairs.
  - A3, blocking: a last line of RECORD without a line end was accepted, against requirement 3. The cause was the orchestrator's brief for correction 1, which permitted it by mistake. No wrong digest could pass because of it.
  - Documents, material: the entry about correction 1 said that every other form of RECORD refuses (A3).
  - Two more wrong versions passed the tests: a discontinuity that ends 1 ms after END not counted; the exception accepted with an execution equal to the receipt. The module is right in these cases.
- **Correction 2**, the last one permitted, on 2027-01-01: A3: every line of RECORD needs its line end. The two wrong versions named above are now noticed. The findings on the documents are corrected in this text.
- **Third and final independent review**, Critical inspect, of the complete result after correction 2 on 2027-01-01: implementation and required tests **PASS**, documents **PASS**, external evidence **PASS**, without findings. A1, A2, A3 and the five wrong versions named before are resolved. The reviewer named a limit of its own work: a restriction of the shell in its sandbox
  ended its checks early, so the verdict rests on reading the complete code, tests, specification and interfaces and on 52 passing tests, without own calculations like those of the first two reviews; since the second one only the line end in the form of RECORD changed in the module. Recorded apart, not as findings:
  - possible wrong versions that the tests may not notice: in the monthly block only, the count of late confirming trades printed as the count of late availability; the mark of a pair lost after several late signals in a row without an unknown one; explanatory sentences about the deadline or the interval of the exception left out of the report;
  - optional: state the expected size of RECORD, and that the accepted reader scans each file internally.
- **Price amendment**, one exceptional correction authorized by the owner on 2027-01-01 after the refusal in the real-data stage and the diagnostic count (see Real-data stage). It does not reset the count of corrections. Codex implemented it in one run at Critical (gpt-6.3-astra/xhigh, confirmed), in the session that wrote the code. Before it, the present code would have rounded candle prices to one decimal even if the text had been accepted.
  The three verdicts above concern the version before the amendment. The amendment has one fresh independent review of its own.
- **Independent review of the price amendment**, Critical inspect in a new session, of the complete result on 2027-01-01: implementation and required tests **PASS** without findings, documents **PASS** with one minor finding, external evidence **PASS**. Its own calculations agreed with the module, among others for 41 synthetic histories with 582 candles that contain such a price, 14,046 combinations of price, quantity and type, 2,601 cases of times, and 11 days against the importer.
  PyArrow was not available to it, and it did not repeat the complete test run or any real figure.
  - Minor, corrected in this text without a change of code or tests: the result about Parquet files did not separate the check of the candles from that of the command.
  - Two more wrong versions pass the tests: these prices rounded only in the restarted runs after damage; candles without a confirmed close left out of the counts for these prices. The module is right in both cases.
