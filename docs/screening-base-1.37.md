# Task 1.37 — Reusable screening base and strategy #04, UT Bot

Status: specification fixed on 2027-01-01 before coding, within the scope that the owner approved on the same day; implemented with synthetic data. **The synthetic stage was accepted by the owner by exception on 2027-01-02. All five independent reviews ended with FAIL; there is no independent PASS.** Both permitted corrections and both exceptional ones are used. A7 stays unresolved, as an accepted limitation outside the supported operation (see Operating rules, History and Limits). Committed locally on 2027-01-02, not published. The verification with real data, authorized separately, was run once on the same day and **passed** (see Real-data verification). The owner accepted it on 2027-01-02 within its research-only scope; this is no independent PASS of the implementation either. Every further build needs a new authorization. Project-authored specification; the permanent tests use synthetic values only.

## Purpose

The report of Task 1.36A decodes 228 million trades every time. This task decodes the trade files once, keeps what the screening needs in one private file with one row per minute, and builds every later report from that file. Strategy #04, UT Bot, is the first one added on this base.
It stays a screening of signals: no order, fill, stop, account, funding or profit.

Three new modules, without a framework for strategies: `btclab/minute_store.py` (build, read, candles), `btclab/ut_bot.py` (signals of #04) and `btclab/store_screening.py` (report).

## Terms

Discontinuity, absent numbers, affected interval, confirmed close, confirming trade and calculated availability mean the same as in Task 1.36A (`docs/gap-screening-1.36a.md`). In addition, each minute of a store has exactly one state:

| State | A market trade was observed in it | It is affected |
|---|---|---|
| `observed` | yes | no |
| `incomplete` | yes | yes |
| `empty` | no | no |
| `unverified` | no | yes |

`empty` says that the trade numbers are unbroken and none of them is a market trade of this minute. `unverified` says that no market trade was observed in it, and that it cannot be called empty, because a discontinuity or the approved timestamp exception touches it. A **missing** minute has no row at all, and a store with one is refused. Unbroken numbers are no independent proof that the source is complete.

## Requirements and exclusions

Fixed before coding. Required:

**Store**

1. **Reuse.** Trades come from `read_trades` (Task 1.32). The rules for period, RECORD, hour files, digests and trades are those of Task 1.36A, requirements 2, 3 and 4, with both approved exceptions exactly as they are there and no other one. What Task 1.36A refuses, the build refuses, and what it accepts, the build accepts. No accepted module changes, no file of the
   Tasks 1.36 and 1.36A, and not the engine version. Standard library only, apart from what these modules need.
2. **One pass.** Every hour file is decoded once, in order, one at a time, and its digest is compared before decoding and again after the last hour. Only then is the store written. The cost for each trade stays close to that of Task 1.36A, and the memory does not grow with the number of trades, apart from one decoded hour file.
3. **Content.** One store covers one period of whole UTC days, at most 100. It has one row for each minute with the exact open, high, low and close of its observed market trades, their summed volume, its state, and the evidence at its end; the discontinuities whose affected interval touches the period; and, for the whole run, the use of both exceptions and the hour files with their digests. Nothing is filled in, carried over,
   interpolated or estimated. The store alone is enough for everything that the report of Task 1.36A prints for its period.
4. **Exact values.** Prices and volumes are those of the observed trades, without rounding, cutting or floating point. A price on the step of 0.1 is written with one decimal, every other one with its two decimals, a volume with three.
5. **Form.** The file has exactly the form under Format. Before the build reads a trade file, it refuses if it was not started in the root of the repository (8), if something exists under the name of the target, if that cannot be determined, or if the folder does not exist. After the pass it creates the target as a new file, which fails if the name is in use by then. Through this one open file it checks the location (8), writes, reads back and compares, checks working directory and location again, then prints the digest and closes the file. There is
   no temporary file, and the build never renames, replaces or deletes a file. If a step after the creation fails, the build empties its own file through the open file, if that is possible, and leaves it under the name. Such a file is no store: a digest is valid only if the build ended with exit code 0. The build does not prevent another program from using the name meanwhile; it touches nothing of it, and reading refuses such a
   change like every later one (6).
6. **Identity.** The build prints the SHA-256 of the complete file. Reading needs this digest as an argument and compares it with the very bytes that are then used, before anything is taken from them. So every later change of the file is refused, also a shortened or extended file.
7. **Refused when reading:** another digest; a first line that is not exactly that of this format, its version and its contract; anything that does not have the form under Format, among it a missing, repeated or misplaced minute, a value in another spelling, and a state that disagrees with the discontinuities and the timestamp exception. A store that has the right digest and the right form is trusted:
   other contradictions inside a file whose digest the operator has confirmed are not covered.
8. **Private.** RAW, RECORD and STORE must lie outside the repository, which is the folder that contains the running package `btclab`. Two protections keep the content of a store out of it if ordinary programs rename, move, delete or replace folders during the build. They are not unconditional (see Limits, also A7), and for real data the operating rules below are needed besides:
    - **The repository stays where it is.** The build takes the path of the repository that the modules calculated while Python imported them. It does not check this calculation (A7). It runs only if its working directory is this folder. Every other one, also a folder inside it, and one that cannot be determined are refused before any path is examined and before anything is read or created. Then the build sets its working directory once more, by the real path of this root, and refuses if this path is not free of links or no longer leads to the root. From then on Windows refuses to rename, move or delete this folder and
      every folder above it until the process ends, so every later check judges by this same folder. Just before it creates the file and again before it prints the digest, the build checks that its working directory is still this one.
    - **The store is where it was checked.** The build checks the folder of STORE before the pass and again just before it creates the file; then, before it writes the first byte, it asks Windows for the real location of the opened file itself, not of its path, and fails if this lies inside the repository or cannot be determined. It repeats this check before it prints the digest. While the file is open, Windows refuses to rename, replace or delete it and to move a folder above it.

   If another program exchanges the folder of STORE exactly between the second check and the creation, an empty file can remain in the repository. Reading a store needs neither the trade files nor RECORD nor PyArrow, and no certain working directory.

**Candles**

9. **Five timeframes:** 5m, 15m, 1h, 4h and 1d, in intervals aligned to midnight UTC, by the rules of Task 1.36A, requirements 5 to 7 and 9, which hold for every timeframe here. For each interval there is the candle or none, its state, whether its close is confirmed, the receipt of its confirming trade, the calculated availability, and whether the next minute's open can be compared. A candle has the state
   `incomplete` or `unverified` if it is affected, otherwise `observed` or `empty`. A candle without an observed market trade is not built.
10. **Volume.** Each candle with observed trades has its observed volume and the statement whether it is complete. It is called complete only in the state `observed`. In the accepted type `Candle` the volume stays `None` for every other state, so that no function can take an incomplete volume for a complete one. The share of absent trade numbers is never presented as a share of missing volume, and no volume
    is estimated. Whether a strategy may use an incomplete volume is a separate decision of the owner.
11. **Equality.** For the same trade files 5m and 4h are equal to those of Task 1.36A in every field of their candles and marks. For data that the importer of Task 1.32 accepts, all five timeframes are equal to those of `load_candles` in every field.

**UT Bot**

12. **Rules** of the original Pine v4 source with its default settings: candles of 5m with the basis `last`, sensitivity 1, ATR(10), closes of ordinary candles, long and short. C is the close, A the ATR(10) of Task 1.20, S the line, and P the line of the candle before, or 0 if there is none. Candles 1 to 9 have no ATR, no line and no signal. From candle 10 on the first rule that applies counts:

    | Condition | S |
    |---|---|
    | C > P, and the close before > P | the larger of P and C - A |
    | C < P, and the close before < P | the smaller of P and C + A |
    | C > P | C - A |
    | every other case, also C = P | C + A |

    - **Long:** C > S, and on the candle before the close was not above its line.
    - **Short:** C < S, and on the candle before the close was not below its line.

    A signal needs a line on the candle before, so the first possible one is on candle 11. The source has no date window. Its option for Heikin Ashi candles and every other setting are left out.
13. **Result.** One record for each candle: its end, ATR, line, signal (`long`, `short` or none) and the latest availability of all candles that they depend on. The line is part of a signal and never a protective stop. Input is checked as in Task 1.20; as accepted there, the volume of a candle is neither used nor checked. Refused input raises an error for the whole call.

**Report**

14. **Content.** One report for the whole period of a store: fixed statements, the data quality block, and the sections of SuperTrend, UT Bot and Hull Suite, in this order. For the same trade files the data quality block and the sections of SuperTrend and Hull Suite are the same text as in the report of Task 1.36A, line by line.
15. **UT Bot** is reported as SuperTrend is there: the same classes of signals with the inclusive deadline of 5,000 ms, the same pairs, statistics, next minute, break-even fee beside the modeled 0.05 %, and months; one continuous run, labelled approximate and exploratory; the restarted runs over unaffected stretches with the same results of the comparison, here with a warm-up of 10 candles. Its section is refused if
    a 5m candle was not built.
16. **Statements.** Those of Task 1.36A, requirement 14; that the report was built from a store and the trade files were not read again; that absent highs, lows and closes can change the ATR, the line and the signals of UT Bot for an unknown time; that the line is no protective stop; and that an incomplete volume is marked and was used by no strategy.
17. **No look-ahead.** More data at the end never changes the row of an earlier minute, a completed pair, the class of an earlier signal or the result of a comparison.
18. **Output.** As in Task 1.36A, requirement 16, for both commands: aggregates only, printed when complete, exit code 0; every `Exception` ends with exit code 1 and one reason from the module's own fixed texts, without a path, a file name, a trade number, a price or text of another message. Supported is only the command as a process of its own with its ordinary standard output; C1 of Task 1.36 is the
    same known limitation here. The digest of the store is the only identity that the build prints, and the only output that can precede a failure (5).
19. **Safety.** One process, one thread, foreground, no network. Below 2 GiB of free physical memory or of memory that Windows can still commit, or if one of them is unknown, the call stops; this is checked before every trade file, before the store is written or read, and before the signals of each strategy are calculated. A store above 64 MiB is refused unread. The build refuses to
    write one too, which is the only case in which it refuses trade files that Task 1.36A accepts (clarified after the implementation, before the first review).

**Supported environment** of a build: Windows; a process of its own, started by `python -m btclab.minute_store` in the root of the repository whose files it runs, by the real path of this root and not through a junction or a symbolic link; this repository and the folder of STORE on local NTFS drives; STORE an absolute path and the name of an ordinary new file. Another system is refused, and a working directory other than the root that the modules calculated. The rest is a condition for the operator that the build does not check: it accepts a start through a junction and a relative STORE. For real data the operating rules hold too.

Excluded: real data in this stage; further history, downloads and other sources; joining several stores; a part of the period of a store; other strategies, settings, parameters or optimization; charts, rankings and export; strategies that use volume; stops, fills, sizing, funding, fees as a booking and account results; new exceptions or a general tolerance; changes of accepted modules; interruptions; two builds
at the same time; a changed trade file after its second check; another program that itself copies or links a store into the repository, or moves it there after the build; a program that changes drives, volumes or mount points, or that intervenes in the process of the build or its open handles; since the acceptance also a start through a junction or a symbolic link, and a program that deliberately interferes with the build or the file system, also while Python starts (A7); another copy of the repository than the one that runs the build, which is not recognized as the repository; builds outside the supported environment; programs that replace the standard output; records or candles that a caller altered by going around the ordinary use of their class.

**Required tests**, synthetic, with values calculated by hand where a number is stated:

- all four states, an empty minute beside an unverified one, a minute that is unverified only because of the timestamp exception, special trades alone in a minute; one and several discontinuities inside a minute, and discontinuities across the boundaries of a minute, of each timeframe, of a day and of a month; several empty minutes in a row across such a boundary;
- two-decimal prices kept exactly as open, high, low and close of a minute and of all five timeframes, through the file and back; volumes of incomplete and complete candles;
- equality with Task 1.36A: both series in every field and the blocks of the report named in 14, for histories with and without discontinuities and with both exceptions; equality with `load_candles` for all five timeframes;
- the same refusals as Task 1.36A for every rule of 1, with nothing under the name of the target; an existing target, one whose lookup fails and a missing folder, each before any trade file is read; another file that takes the name during the pass and stays as it is; a failure while creating, writing, reading back, printing the digest and emptying, with what remains; no file renamed or deleted in any of these cases; the limit of
  64 MiB for building and reading;
- the working directory of a build, with real folders and junctions and a temporary folder in the role of the repository: a start outside the repository, in the folder above it, in a folder inside it, and with a working directory that cannot be determined, each refused before a path is examined, a trade file is read or anything is created; a start through a junction to the repository, which works also if the junction leads elsewhere after the check; a start through a junction whose target is exchanged for the repository after the start,
  with the repository held all the same; a path of the repository that has a link in it, refused; the exchange of the repository, and of a folder above it, with the folder of STORE or another one, tried during the pass, just before the creation and while the file is open, each refused by Windows, with the store outside at the end; another working directory after the pass and before the digest, each refused; reading from any working directory;
- the location of the store, with real folders and junctions and a temporary folder in the role of the repository: the folder exchanged for a junction into it during the pass, with nothing created there, and just before the creation, with not one byte written there; a location that cannot be determined, and one that differs before the digest, each refused; an open store that Windows refuses to rename, replace or delete, and whose folders it refuses to move; an
  ordinary build through a junction that leads to a folder outside;
- a changed byte, a shortened and an extended file, another digest, an older and a newer version, another contract, and with a matching digest: a missing, repeated and misplaced minute, another spelling of a value, a wrong state;
- a report from a store while every access to trade files, RECORD and PyArrow fails;
- a shorter period against a longer one (17), for the rows, the candles and all three strategies;
- UT Bot: candles 1 to 11, each rule of the table, long and short, reversals, C = P from above and from below, a history that begins flat, availability, every prefix of a history; its pairs with late, unknown and repeated directions, 5,000 and 5,001 ms, both kinds of pairs that are not comparable, reproduced and not reproduced ones; signals on the last candle of a month and on the first one of the next, each counted for its own month only;
- refusals with fixed reasons at every stage of both commands, and memory below the limit and unknown.

All 1,109 tests that exist before this task stay unchanged and pass.

The tests of a start through a junction show what the build does. They do not make such a start a supported one, and they do not cover a junction that is redirected while Python imports the modules (A7).

## Format

ASCII text. Every line ends with LF, also the last one. Times are UTC in milliseconds, apart from the receipt in nanoseconds. Whole numbers have no sign and no leading zeros. In this order:

1. `btclab-minutes,1,BTCUSDT,last,FIRST,END`, with the dates as `YYYY-MM-DD` and END not included.
2. One line for each minute of the period, in order: `start,state,open,high,low,close,volume,first,last,boundary,receipt,available_at,exceptions`.
   - `open` to `last` are empty for the states `empty` and `unverified`. `first` and `last` are the numbers of the first and last market trade of the minute.
   - `boundary` is the number of the first trade of any type executed at or after the end of the minute, and `receipt` its receipt.
   - `available_at` is the latest receipt of all trades from the beginning of the reading through that trade, rounded up to a millisecond.
   - `exceptions` counts the trades of the approved price exception that were executed in this minute, 0 included.
3. `gap,before,after,left,right` for each discontinuity whose interval touches the period, in order: the numbers and the execution times of the two trades.
4. `time,hour,event,execution` if the approved timestamp exception was used in the run.
5. `price,hour,count` for each hour file with trades of the approved price exception, in order, also if they were executed outside the period.
6. `source,hour,sha256` for each hour file that was read, in order.

The numbers of the trades allow a later task to join neighbouring stores without decoding the trades again. This task does not join them.

## Interface

`python -m btclab.minute_store RAW RECORD FIRST END STORE` builds one store; RAW and RECORD are those of Task 1.36A, and it needs PyArrow. `python -m btclab.store_screening STORE SHA256` prints one report. Discard every output of a process that did not end with exit code 0, or that was interrupted.

Start the build in the root of the repository, by its real path, and give STORE as an absolute path. The build would also accept a relative path and count it from its working directory; do not use one for STORE. From another folder it ends with `not started in the repository root`. The folder of STORE must exist before the build. A digest is valid only if the build ended with exit code 0. After a failed build, choose another name for the next one. A file under the name of STORE can be an unfinished one of the failed build, normally empty, but also a file of another program: the name and the place do not show whose it is, and after the reason `store already exists` it is not from this build. Never delete it only because it is there. Delete it only if you know from something else that it is
yours and not needed.

`ut_bot(candles)` returns the records of 13. Everything else is internal.

## Operating rules

Mandatory for every build of a store from real data, set by the owner on 2027-01-02. They are duties of the operator, not protections of the implementation. Verify all of them before each build, and do not start it if one of them cannot be established.

| Rule for the operator | What the build itself enforces |
|---|---|
| Build on Windows only. | It refuses every other system. |
| Start in the actual, verified root of the repository, by its real path in the file system. | It refuses a working directory other than the root that the modules calculated at their import. It does not verify this calculation (A7). |
| Never start through a junction or a symbolic link. | Nothing. It accepts such a start, and may then take the wrong folder for the repository (A7). |
| Give STORE as an absolute path inside the approved private data directory. | Only that STORE lies outside the folder that it takes for the repository. It does not know the approved directory. |
| Never give a relative STORE. | Nothing. It accepts one. |

These rules do not give unconditional protection against another program that deliberately interferes with the build or the file system. They authorize no build: each one with real data needs the explicit authorization of the owner.

## Chosen in this specification

- The digest is an argument, because a digest inside the file cannot show a change that was made together with it.
- Pine's crossing is read as: now beyond the line, and on the candle before not beyond it. Whether equality on the candle before counts is not verified with TradingView. It matters only if that close was equal to its line. By the rules of 12 this needs an ATR of zero, so only a history whose candles up to there have one single price can show it.
- Before candle 10 Pine's line is either absent or 0. Both give the same first line and no signal on candle 10, because prices are positive.
- The start of the ATR and its rounding are the unverified assumptions of Task 1.20. No parity with TradingView is claimed; A9 is open for #04 too.

## Results

All with synthetic data only.

- Codex implemented the six files at Critical (gpt-6.3-astra/xhigh, confirmed) on 2027-01-01 in one run, and corrected them four times (see History). Of 65 wrong versions that the orchestrator tried on the final state, the permanent tests notice 64, among them ten of the location check and twelve of the working directory. The other one accepts another system than Windows, which cannot show on Windows (see Limits).
- All 1,185 supported tests pass in a clean copy of the committed files with only the six new ones, none skipped: the 1,109 earlier ones, unchanged, and 76 new ones (52 for the store, 6 for UT Bot, 18 for the report). No accepted module and no accepted test changed, so the engine version is the same. The suite ran in several processes, one after the other.
- Separate from this task, a dependency between accepted tests that existed before: in one single process seven checks of the error channel in the tests of the Tasks 1.36 and 1.36A fail if the journal tests of Task 1.4 ran before them, because an exception of those tests is still in place. This happens with the committed files alone too. By decision of the owner it is only recorded, not corrected here.
- Checks of the orchestrator, not part of the repository: a separately written model, which keeps all trades and searches them and follows Pine's rules for absent values in UT Bot, agreed for 332 random histories of 1 to 13 days in every row of the store, in every interval of all five timeframes with state, volume and evidence, and, as far as the sections were not refused, in 10,447 pairs of UT Bot. For these and
  302 more histories the blocks named in 14 were the same text as in the report of Task 1.36A. 1,055 histories were refused by both builds with the same reason and left nothing behind. Of these, 46, 58 and 208 histories and 1,617 pairs belong to the final code, the others to the four versions before, which differ from it only in how the build checks its working directory, the target and its folder and writes its file. Six of seven wrong versions were noticed; the seventh, an availability of UT Bot without the earlier candles, changes nothing in a report, because each candle of a store already waits for all earlier receipts.
  Only six pairs of Hull Suite occurred.
- Location of the store, also a check of the orchestrator outside the repository, with real folders and junctions and a copy of the repository: the folder of STORE, or the one above it, was exchanged for a way into the copy, during the pass and just before the creation, directly, through a second junction, with a short spelling of the name, and with the root itself as the target. In all eight cases the version of the third review wrote the whole store into the copy with exit code 0. The final one refused each with exit code 1, created nothing in the three cases during the pass, and left an empty file without any write in the five others. Windows refused all five attempts to move, rename or delete the open file or its folders. Three ordinary builds gave the same digest as before.
- Working directory, a check of the same kind with a temporary folder in the role of the repository: 16 cases, in which the folder of the repository, or the one above it, was exchanged with that of STORE, or not, during the pass or just before the creation, after a start in the root, elsewhere, above it, inside it, in the folder of STORE, or through a junction that was redirected. The version of the fourth review wrote the whole store into the repository in six of them, three after a start elsewhere and three after a start through a junction that first led elsewhere. The final one refused all seven starts elsewhere before it read or created anything; in the other nine the store was outside and complete, and Windows refused each of the eight exchanges that were tried.
- Measured by Codex for 60 days with 1.3 million trades: the store has 10.4 MB; reading it takes 1.4 s, the complete report 4.2 s and 139 MB of memory. The build needs 5.0 µs for each trade, that of Task 1.36A 4.7 µs in the same measurement, without decoding Parquet.

## History

- **First independent review**, Critical inspect, of the complete result on 2027-01-01: implementation and required tests **FAIL** (two blocking findings), documents **FAIL** (two material, three minor), external evidence PASS, because none is claimed. It found no error in candles, volume, signals, pairs, timing or comparisons, with calculations of its own, among others for 27,360 minutes, 7,885 intervals, 830 candles of the
  importer, 486 histories of UT Bot, 336 pairs and 110 refusals. The orchestrator reproduced both blocking findings on real temporary files:
  - A1: the digest was printed after the store had its name, and if that failed, the build deleted the file under this name. Another file that had taken the name meanwhile was deleted instead.
  - A2: if this deletion failed, the store of a failed build remained, with the same reason as after a successful deletion.
  - Documents, material: the promised deletion (A1, A2); `unverified` was explained by absent trade numbers only, although the approved timestamp exception alone can cause it. Minor: files are decoded once but read twice, and only the discontinuities that touch the period are stored; the store is enough for the report of Task 1.36A, but not for one internal value about prices outside the period;
    a sentence in the accepted document of Task 1.36 says that the provider's files lack trades, where only absent trade numbers are established. That document was not part of this task and keeps its wording.
  - Two wrong versions passed the tests: late and ignored signals of UT Bot left out of the report; a limit of 128 MiB for building. The module is right in these cases.
- **Correction 1** of at most two, on 2027-01-01: the digest is printed before the file gets its name, which is now the last step, and nothing under the name of the target is ever replaced, changed or deleted. A missing folder is refused before any trade file is read. The requirements 3, 5 and 18, the meaning of `unverified`, the required tests and the interface were made more precise in this text. Seven tests are new, one follows the new order of the steps, and both wrong
  versions are noticed.
- **Second independent review**, Critical inspect in a new session, of the complete result after correction 1 on 2027-01-01: implementation and required tests **FAIL** (two blocking findings), documents **FAIL** (two material, two minor), external evidence PASS, because none is claimed. A1 and A2 are resolved. It again found no error in rows, candles, volume, signals, pairs, timing or comparisons, with calculations of its own, among others for 41,760 minutes, 12,035 intervals, 415 candles of the
  importer, 1,437 pairs of UT Bot and 93 refusals. The orchestrator reproduced both blocking findings on real temporary files:
  - A3: the temporary file was identified only by its random name after it had been closed. Another file that took this name before the readback was deleted, and one that took it after the readback was published, with exit code 0 and a digest that did not fit.
  - A4: an error while looking for an existing target counted as absence, so such a target was refused only after the complete pass.
  - Documents, material: the promises of requirement 5 (A3, A4); a digest printed before a failure could fit a complete temporary file that remained. Minor: requirement 3 still spoke of all discontinuities; the sentence in the document of Task 1.36 named by the first review.
  - Two wrong versions passed the tests: a reader that accepts format version 0; zero printed for both kinds of UT Bot pairs that are not comparable. The module is right in these cases.
- **Correction 2**, the last one permitted, on 2027-01-01: there is no temporary file any more. After the pass the build creates the target as a new file and does everything through this one open file; it never renames or deletes a file. Only a target that certainly does not exist permits the pass. The requirements 3 and 5, the required tests and the interface were changed accordingly in this text. Codex stopped this run before its last checks, because a wrong version that it tried had kept a file open and a
  temporary folder could not be removed. The orchestrator ran the test files and the remaining wrong versions instead.
- **Third and final independent review**, Critical inspect in a new session, of the complete result after correction 2 on 2027-01-01: implementation and required tests **FAIL** (one blocking finding), documents **FAIL** (one material, two minor), external evidence PASS, because none is claimed. A1, A3 and A4 are resolved; A2 is addressed by the changed requirement 5, which the reviewer calls weaker than the earlier promise to remove a failed file, but not a blocker. It again found no error in any
  calculation, with calculations of its own, among others for 15,840 minutes, 4,565 intervals, 2,905 candles of the importer, 1,932 pairs of UT Bot, 185 refusals of builds and 338 of stores. Its sandbox permitted no temporary files, so it ran only the six tests of UT Bot. The task stopped here. Open:
  - A5, blocking: the build checks once, before the pass, that the folder of STORE lies outside the repository. If another program moves this folder away during the pass and puts a junction into the repository in its place, the build writes the private store there and ends with exit code 0. Requirement 8 forbids that. The orchestrator reproduced it with a real junction. Reading refuses such a store.
  - Documents, material (B1): the instruction to delete the file that a failed build left does not say that a file under this name can belong to another program. Until this is decided: if the reason was `store already exists`, or it is not certain whose file it is, keep the file and choose another name.
  - Minor: "No accepted file changed" under Results holds for the accepted modules and tests, not for the publication status in two accepted documents (B2); the sentence in the document of Task 1.36 named by the first review (B3).
  - Gaps of the tests, recorded apart: a changed folder during the pass and the first candle of a month, both covered since the exceptional correction; a module that imports PyArrow at once; exactly 100 days; the end of the range of receipts; a last line of RECORD that lacks only its line end, which the tests already covered: one test of the store takes the line end of the last, unused entry away, and the accepted tests of the shared rule do so for used and unused entries (B5).
- **Exceptional correction**, on 2027-01-02, authorized once by the owner for A5, B1 and the missing test at the border of a month; it does not reset the two permitted corrections, and no further one is authorized. The build checks the folder again just before it creates the file, and judges the real location of the opened file before the first byte and before the digest (requirement 8). Requirements 5 and 8, the exclusions, the required tests, the interface (B1), the limits and the sentence of B2 were changed in this text before the run. The notice in the module of UT Bot names all three authors. Six tests are new; the 61 earlier ones are unchanged. B3 and the other gaps of the tests were not part of it.
- **Fourth independent review**, Critical inspect in a new session, of the complete result after the exceptional correction on 2027-01-02: implementation and required tests **FAIL** (one blocking finding), documents **FAIL** (one material, two minor), external evidence PASS, because none is claimed. The demonstrated sequence of A5 is resolved, also A1, A3, A4, B1 and B2; A2 is addressed by the limitation that the owner accepted. It again found no error in any calculation, with calculations of its own, among others for 15,840 minutes, 4,565 intervals, 1,245 candles of the importer, 729 histories and 307 pairs of UT Bot, exactly 100 days, and 516 inputs. Its sandbox permitted no temporary files, so it ran only the six tests of UT Bot. The task stopped here. Open:
  - A6, blocking: the build compares the location of the opened file with the folder that has the path of the repository at that moment, and does not keep the identity that the repository had at the start. If another program exchanges the folder of the repository with the folder of STORE during the pass, the build writes the store into the original repository and ends with exit code 0. The reviewer showed it with a model and read-only handles. The orchestrator reproduced it with real folders, if the command was started elsewhere. If it was started in the repository or in a folder of it, Windows refused the exchange; nothing requires or checks that yet.
  - Documents, material (B4): requirement 8, Limits and `PROJECT_STATE.md` promise more than the build ensures (A6). Minor: the gap of the tests about the last line of RECORD, named by the third review, is covered more widely than stated there, and its reference to Limits for the first candle of a month is outdated (B5); the sentence in the document of Task 1.36 (B3).
  - Gaps of the tests, recorded apart: an exchanged folder of the repository; a module that imports PyArrow at once; exactly 100 days; the end of the range of receipts; a rule of the store for the last line of RECORD that differs between used and unused hours.
- **Final exceptional correction**, on 2027-01-02, authorized once by the owner for A6, B4 and the remaining findings on this document (B5); the budget is not reset, and no further correction is authorized. The owner did not accept A6 as a mere limitation. A build runs only in the root of the repository, takes hold of it by its real path, and checks it again just before the creation and before the digest (requirement 8). Requirements 5 and 8, the supported environment, the exclusions, the required tests, the interface and the limits were changed in this text before the run. Nine tests are new; of the 67 earlier ones, all in place, the common preparation of the five location tests and one of them changed, because their temporary repository must now be the working directory. B3 concerns an accepted document of Task 1.36, which stays as it is by decision of the owner.
- **Fifth independent review**, Critical inspect in a new session, of the complete result after the final exceptional correction on 2027-01-02: implementation and required tests **FAIL** (one blocking finding), documents **FAIL** (one material, one inherited minor), external evidence PASS, because none is claimed. The demonstrated sequences of A5 and A6 are resolved, also A1, A3, A4, B1, B2 and B5; A2 is addressed by the limitation that the owner accepted. It again found no error in any calculation, with calculations of its own, among others for 17,280 minutes, 4,980 intervals, 830 candles of the importer, 2,187 histories and 611 pairs of UT Bot, exactly 100 days, 406 variations of trades and RECORD, and 692 refusals of stores. Its sandbox permitted no temporary files, so it ran only the six tests of UT Bot. The task stopped here. Open:
  - A7, blocking: the path of the repository is calculated while the modules are imported (`btclab/trade_import.py`, line 24). If the build is started through a junction to the repository, and another program leads this junction to a folder inside the repository at the moment of this calculation, back for the other imports, and there again before the check of the working directory, the build takes this inner folder for the repository and holds it. A STORE beside the inner folder, given by a relative path, then lies in the real repository, and the store is written there with exit code 0. The reviewer showed it with a model. The orchestrator reproduced it with real junctions, with the moments of the redirections set by the script. With only one of the two redirections the build refused, and after a start by the real path of the repository they had no effect. That a start through a junction works was chosen by the orchestrator in this specification, not required by the owner.
  - Documents, material (B6): requirement 8, Limits and `PROJECT_STATE.md` promise more than the build ensures (A7). Minor: the sentence in the document of Task 1.36 (B3), which stays by decision of the owner.
  - Gaps of the tests, recorded apart: the calculation of the path of the repository during the import; a module that imports PyArrow at once; exactly 100 days and the end of the range of receipts; the refusal on another system than Windows; a rule of the store for the last line of RECORD that differs between used and unused hours.
- **Acceptance by exception**, by the owner on 2027-01-02, for the synthetic stage only. This is a decision of the owner, not an independent PASS, and all five FAIL verdicts stand as given. A7 is accepted as an unresolved limitation of the implementation outside the supported operation, on the condition of the operating rules above. B6 was corrected only in this text and in `PROJECT_STATE.md`, without another review, by decision of the owner. Until then requirement 8 promised that no content of a store enters the repository, whatever other programs rename, move, delete or replace. Code and tests are byte-identical to the version of the fifth review.

State of the findings at the acceptance:

| Finding | Named by review | State |
|---|---|---|
| A1 | 1 | Resolved by correction 1. |
| A2 | 1 | Not removed: a failed build can still leave its file outside the repository. Requirement 5 was changed, and the owner accepted this limitation. |
| A3, A4 | 2 | Resolved by correction 2, A4 for the demonstrated errors of the lookup. |
| A5 | 3 | The demonstrated sequence is resolved by the exceptional correction, if the build knows the right repository (A7). That an empty file can remain in the repository is a limitation accepted by the owner. |
| A6 | 4 | The demonstrated sequence is resolved by the final exceptional correction. |
| A7 | 5 | **Unresolved.** Accepted by the owner as a limitation. |
| Documents, without a number | 1, 2 | Corrected by correction 2 at the latest, apart from B3. |
| B1, B2 | 3 | Resolved by the exceptional correction. |
| B3 | 1, 2, 3, 4, 5 | Not corrected. The accepted document of Task 1.36 stays as it is, by decision of the owner. |
| B4 | 4 | Corrected for A6 by the final exceptional correction. The promise was still too strong, which is B6. |
| B5 | 4 | Resolved by the final exceptional correction. |
| B6 | 5 | Corrected with the acceptance, not reviewed independently. |

Process deviations of the orchestrator, counted afterwards in the log of the session. The rule of the owner is one tool call for each message and one command for each call:

- Six messages of this task held two calls each: two light reads at its start; two edits of a local check script; a check of digests and the reading of a brief; two comparisons with the independent model, which may have overlapped; and twice during the acceptance, after the owner had repeated the rule, two reads of text files, and a summary of the changes with a text search. None of them held a Codex run or a part of the test suite. Only the third and the fourth had been reported to the owner before the acceptance.
- By a rough automatic count, 74 of 198 shell calls before the acceptance chained several commands.
- After the acceptance by exception, which the two points above do not count: one memory reading before the commit that passed its result through a pipe to a formatting command, so two commands in one call; and one message with two light reads at the start of the verification with real data, the seventh of its kind.
- Not a deviation from the rule, but recorded with it: the first run of the script that compares the report from the store with the accepted one stopped without comparing anything. It looked for blank lines with LF only, and the saved reference has CR LF. The orchestrator corrected the reading of the line ends, no rule of the comparison, and repeated only the comparison. The build and the report each ran once.

## Limits

- The limits of the report of Task 1.36A hold for every result from a store. SuperTrend and UT Bot are approximate wherever a discontinuity can have touched their history, and nothing bounds the error.
- The digest shows that a store is the one that the build wrote. It does not show that the trade files were right or complete, and it is only as trustworthy as the place where the operator keeps it.
- A build that fails after it has created the target leaves its file where it is: an empty one, or, if emptying fails too, a partial or complete one outside the repository. It has no valid digest. Accepted by the owner on 2027-01-01. "Interface" says how to treat it.
- An empty file can remain in the repository if another program exchanges the folder of STORE exactly at the creation (requirement 8). The build writes nothing to it. Accepted by the owner on 2027-01-02.
- **A7, unresolved.** The path of the repository is calculated while Python imports the modules, and nothing verifies it. If the build is started through a junction that another program redirects at exact moments of this start, the build can take a folder inside the repository for the repository, and write a store that was given by a relative path into the real one, with exit code 0. After a start by the real path the same redirections had no effect. Accepted by the owner on 2027-01-02 as a limitation outside the supported operation. The operating rules exclude such a start and a relative STORE; the build enforces neither.
- The protections of requirement 8 are meant for ordinary programs that rename, move or replace folders during a build. They rest on Windows: it holds the working directory of a process, an open file and the folders above both in place, and it reports the real location of an open file. The permanent tests show this for the drive they run on, with real folders and junctions. There is no unconditional protection against a program that deliberately interferes with the build or the file system, for example one that redirects a junction at chosen moments, that copies or links a store into the repository, or that has the rights to change drives or the process of the build.
- The build recognizes only the repository that it runs from. Keep stores out of other copies of it, too.
- No permanent test shows that a build on another system than Windows is refused. This is the one of 65 wrong versions that the tests do not notice. The other gaps named by the fifth review are open too: the calculation of the path of the repository during the import, through which A7 stays unnoticed; a module that imports PyArrow at once; exactly 100 days; the end of the range of receipts; a rule of the store for the last line of RECORD that differs between used and unused hours.
- The order dependency between accepted tests, described under Results, remains.
- A store covers one period. Joining stores is not implemented.
- The states and the observed volume rest on the trade numbers that the provider published. How much volume is missing in an `incomplete` interval is unknown.
- No signal of UT Bot was compared with TradingView.
- The source of UT Bot names no licence. The module carries the notice of the Mozilla Public License 2.0, which TradingView's terms make the default for open-source scripts without another licence. The owner confirmed this on 2027-01-01, with these names: QuantNomad for the strategy, Yo_adriiiiaan for the original UT Bot indicator, HPotter for the original idea. The source itself names only HPotter.

## Real-data verification

Authorized separately by the owner and run once on 2027-01-02, with the unchanged code of `dbdbdd5`: one store for [2026-10-01, 2026-12-01) and one report from it. It had to reproduce the data quality block and the sections of SuperTrend and Hull Suite of the accepted report of Task 1.36A exactly. **Passed.**

- **Operating rules:** all established before the build and again immediately before its start.
- **Input:** the 1,466 hour files that RECORD of Task 1.36A names, equal to their digests before and after the build. The store names the same digests in the same order.
- **Build:** once, exit code 0, 1,004.7 s. The store has 11.7 MB. The process used at most 143 MiB. Sampled every half second, at least 3,920 MiB of physical memory and 4,198 MiB that Windows could still commit were free.
- **Content:** 87,840 minutes: 87,754 `observed`, 79 `incomplete`, none `empty`, 7 `unverified`. 70 discontinuities with 383,557 absent numbers, the timestamp exception once, and the price exception with 44 trades in three hour files and 10 minutes; none of these prices is the open, high, low or close of a minute.
- **Reproduction:** all 89 lines of the three blocks are equal to the accepted report, for the whole period and for both months.
- **Candles:** on [2026-10-28, 2026-11-03) all 8,640 minutes and all candles of the five timeframes are equal to those of the strict importer in every field. This period has no discontinuity. Outside it single candles were not compared, because that needs another pass over the trade files; there the equality rests on the equal report.
- **Speed:** the report from the store took 4.3 s, that of Task 1.36A from the trade files 17 min 19 s. It ran in a Python without PyArrow and read 13.6 MB in all, hardly more than the store.
- **Method:** a local tool of the orchestrator, not part of the repository and tried with synthetic data before, started each unchanged command once as a process of its own and measured it from outside. The command prints all strategies in one report; the section of UT Bot was opened only after the comparison of the other blocks had passed.
- **Acceptance:** by the owner on 2027-01-02, within the research-only scope. The five FAIL verdicts, A7, the gaps of the tests and all limits stay as they are.

UT Bot, before fees, continuous run, approximate and exploratory:

| Period | Pairs | Mean | Median | Above zero |
|---|---|---|---|---|
| October and November | 2,449 | -0.0145% | -0.0658% | 33.85% |
| October (from 2026-10-01 00:50) | 1,279 | -0.0099% | -0.0530% | 33.93% |
| November | 1,170 | -0.0196% | -0.0944% | 33.76% |
| Reproduced pairs only | 2,318 | -0.0155% | -0.0656% | 33.56% |

There were 1,227 long and 1,227 short signals; one short was late and one unknown, both in November, and two longs were ignored because of them. One long pair is unfinished. Of 2,343 comparable pairs 2,318 were reproduced and 25 not; 50 were not comparable because of an affected candle and 56 because of the warm-up. No row has a break-even fee, because every mean is negative before fees; the modeled fee of 0.05 % per side would take about another 0.10 % from each pair. No independent reference exists for these figures of UT Bot. This is a screening of signals over two months, not a backtest, and no statement about profitability or about other periods.
