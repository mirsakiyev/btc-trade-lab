# Task 1.36 — Historical signal screening

Status: step 1 **accepted by the owner by exception on 2027-01-01**, with finding C1 as a documented limitation, the remaining test gaps and two corrected statements in this document. **All three independent reviews ended with FAIL; there is no independent PASS.** Code and tests are those of the third
review. Step 2 (real data) was authorized under the conditions of the owner and stopped on 2027-01-01: the importer of Task 1.32 refuses October and November 2026, because the provider's files lack trades in 40 of 1,466 hours. There is no report for this period from this task, and its strict screening remains blocked. What is known is that trade numbers are absent between observed trades, which is no independent proof of missing trades; Task 1.36A handles this in a separate, research-only report. Published on `main` together with Task 1.36A as `b5d3a7d13aa20d67187b860a67c64484d078821f` on 2027-01-01 with one normal fast-forward push. Project-authored specification; the permanent tests use synthetic values only.

## Purpose

`btclab/signal_report.py` answers one question for the strategies #02 SuperTrend (5m) and #03 Hull Suite (4h): how far did the price move between their signals, compared with unavoidable fees? It reads the
private 1m candles of Task 1.32, uses the accepted signal functions and prints aggregates. It is a screening of signals, not a backtest: no order, fill, stop, account, funding or profit.

## Requirements and exclusions

Fixed before coding; 15 was made more precise after the first and the second review (see History). Required:

1. **Reuse.** Candles come from `load_candles` (Task 1.32), signals from `supertrend` (Task 1.21) and `hull_suite` (Task 1.22). No accepted module, default or engine version changes, and no signal, indicator or aggregation is
   calculated a second time. Standard library only, apart from what these modules need.
2. **Period.** Whole UTC days from `first` up to, but without, `end`, at most 366. Each strategy runs once over the whole period, so its history and its open pair continue across months. A missing minute refuses the
   report; nothing is bridged or filled in.
3. **Late signals.** A signal is late if it became available more than 5,000 ms after the end of its candle: 5,000 ms is on time, 5,001 ms is late. A late candle stays in the history of the indicators, but a late signal never
   opens or completes a pair, also not afterwards.
4. **Pairs of SuperTrend.** Without an open pair, an on-time signal opens one, long or short. An on-time opposite signal completes the open pair and opens the next one at the same close.
5. **Pairs of Hull Suite.** Long only. Without an open pair, an on-time buy opens one. An on-time sell completes the open pair. A sell without an open pair is ignored and never opens a short.
6. **Same direction.** An on-time signal in the direction of the open pair is ignored. It neither resets the entry nor adds a pair. This holds for repeated buys of Hull Suite and for a SuperTrend signal that follows a late opposite one.
7. **Price.** Entry E and exit X are the closes of the candles of the two signals. The gross movement is X / E - 1 for a long pair and 1 - X / E for a short one.
8. **End of the data.** A pair that is still open is reported as unfinished with its direction and the month in which it was opened. It has no movement and is in no other statistic.
9. **No look-ahead.** More data at the end never changes a completed pair or the class of an earlier signal.
10. **Statistics**, for the whole period and for each UTC month:
    - signals by direction, and how many of them opened or completed a pair, were late, or were ignored. Each signal has exactly one of these three classes;
    - completed pairs, for SuperTrend also by direction; how many of them contain a late signal, that is a late one after the opening and before the completing signal;
    - mean and median gross movement, and the share of pairs with a movement above zero. A movement of zero is not positive;
    - the break-even fee (11);
    - the diagnostic of the next minute (12);
    - candles, and how many of them belong to the warm-up (13).

    A signal belongs to the month in which its candle opens, a completed pair to the month of its completing signal. The figures for the whole period are calculated from all pairs, never from the monthly ones.
    Without a completed pair, every statistic of movements and the fee is `N/A`; without an opening signal, the shares of the diagnostic are.
11. **Break-even fee per side:** the sum of the movements divided by the sum of (1 + X / E). Assumptions: every pair has the same entry value, and the same rate is paid on the entry value and on the exit value. If the sum of the movements is
    not positive, there is no positive break-even fee, and the report says `none`. The modeled taker fee of 0.05 % per side is not used in this calculation. The report only names it beside the result, as a modeled assumption.
12. **Diagnostic of the next minute.** For each signal that opened a pair: whether the next minute opened worse than the close of its candle (higher for a long, lower for a short), equal or better. It is a diagnostic and not an executable price, and the
    report says so. A signal on the last candle is counted as not available.
13. **Warm-up.** A candle belongs to the warm-up as long as the strategy cannot give a signal: 9 candles for SuperTrend, 62 for Hull Suite, so its first possible signal is on candle 63. Every month that contains some of them is marked
    as partly covered, with the opening time of the first candle after the warm-up, or as not covered at all.
14. **Numbers.** Exact arithmetic without `float`. Values are rounded only for the output, to four decimals of a percent; signs and comparisons use the exact values.
15. **Output.** Aggregates only: no price, no identity and no time of a single signal or pair, apart from the month in 8 and the calendar time in 13. The report states every time: signal-only; no fills, no protective stop, no account result, no funding; not
    an approval of a strategy; no parity with TradingView (A9 is INCOMPLETE). It is printed only when it is complete. A refusal gives its reason and exit code 1, without a partial report. That holds for every ordinary error, also one of the file system or a lack of memory, until the standard output has taken the complete report out of its buffer,
   and also while the reason is being chosen. A report that was refused is not delivered later. The reason names the kind of the problem and never contains a path, a file name, a trade number, a price or any text of a file, because messages of the importer and of the system can contain them.
   If the reason itself cannot be written, no private detail appears either. Not covered: an interruption by the user, and text that the destination has already taken.
16. **Safety.** One process and one thread, nothing written to the disk, no network. The candles must lie outside the repository. Below 2 GiB of free physical memory or of memory that Windows can still commit, or if
    one of them is unknown, the call stops; this is checked while loading and before the signals are calculated.

Excluded: fills, sizing, stops, fees as a booking, funding, compounding and account results; intraday risk or excursions; parameter changes and optimization; gaps and segments of a period; storage or export of results, charts; downloads; order books;
KuCoin; changes of the importer; the comparison with TradingView; wrong content of month files that the importer accepts; candles or records that the caller altered by going around the ordinary use of their class.

**Required tests**, synthetic, each with values calculated by hand where a number is stated:

- both strategies through the real signal functions, from candles to statistics, for long and short pairs of SuperTrend;
- 5,000 and 5,001 ms, for opening and for completing signals;
- a late opposite signal followed by one in the direction of the open pair, for both strategies: the original entry stays, and the next on-time opposite signal completes the pair;
- a late opening signal; repeated buys; sells without an open pair; a pair across a month; an unfinished pair;
- no completed pair; mean, median with an odd and an even number of pairs, a movement of zero, a loss in total without a break-even fee; the fee checked by paying it on both sides;
- the next minute worse, equal, better and not available, for long and short;
- the warm-up in full and partly covered months, and no signal of Hull Suite before candle 63;
- every prefix of a history gives the same completed pairs and classes as the whole;
- month files through the command, a missing minute, memory below the limit and unknown, and the fixed statements of the report;
- refusals at every stage, also with damaged values in a file, with errors of the file system and of the memory, while the reason is chosen, and with a buffered output that fails: exit code 1, no report, a reason without private details.

## Interface

`python -m btclab.signal_report FOLDER FIRST END` prints one report with both strategies, for example for `2026-10-01 2026-12-01`; the end day is not included. `FOLDER` is the private folder with the month files of Task 1.32. The exit code is 0, or 1 with
the kind of the problem if the report was refused (15). To see the importer's own message, call `load_candles` locally; it can contain private paths and values.

`report(folder, first, end)` returns the same text. Everything else in the module is private. For the whole period and for each month the report has one block:

| Line | Content |
|---|---|
| heading | candles, warm-up, and `partly covered from` or `not covered` if the block contains warm-up |
| signals, one line for each direction | all, `used` (opened or completed a pair), `late`, `ignored` |
| completed pairs | number, for SuperTrend by direction, and how many contain a late signal |
| gross movement | mean, median, share above zero |
| break-even fee | 11 above, beside the modeled fee |
| next minute | openings, and how many opened worse, equal, better or are not available. The shares refer to all openings, also those without a next minute |

Chosen in this task: percentages are rounded half to even; a value that is negative but rounds to zero keeps its sign; the next minute is read from the open of the next candle, which is the open of its first minute; for a
text stream over a `BufferedWriter` or an unbuffered file, which Python gives to a process of its own, the report goes past the buffer straight to the destination, so that no refused text stays behind for a later flush. For other kinds of output see C1 under Limits.

**Supported use** is only the command as a process of its own with its ordinary standard output. Discard every report of a process that did not end with exit code 0, or that was interrupted.

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed) on 2026-12-31 in one run, and corrected it twice (see History). It tried 54 wrong versions in memory; those that were not noticed at first led to stronger tests.
- All 1,039 supported tests pass in a clean copy of the committed files with only the three new files: the 1,005 earlier ones, unchanged, and 34 new. No file of a paused or rejected task was there. The engine version is unchanged.
- Checks of the orchestrator, not part of the repository, synthetic only: a separately written model gave the same complete text for 3,964 random histories of both strategies and for a random beginning of each, with late candles, borders of months and 11,326 pairs; paying the calculated fee on the entry and exit values left exactly nothing.
  Month files for October and November 2026 with random prices, beside a file with a single day in December, gave the report of the model in 12.7 s with at most 151 MB of memory and stayed unchanged.
- Refused calls, also synthetic: damaged values in nine columns of a month file, and each of the first eight calls of seven functions of the file system failing on its own. Every one gave exit code 1, no report and a reason without the private marks, or the right report where Python itself tolerates the error. The same holds for a buffered output that fails once or always, also after a later flush, and for errors while the reason is chosen or written. The command as an own process gave the same bytes into a file and a pipe, and exit code 1 with the fixed reason if the pipe was closed.
- No real data was used.

## History

- **First independent review**, Critical inspect, of the complete result on 2026-12-31: implementation and required tests **FAIL** (two blocking findings), documents **FAIL** (four material, one minor), no external evidence claimed. It found no error in classes, pairs, movements,
  months, the warm-up or the fee, with its own derivation and calculations. The orchestrator reproduced both findings:
  - A1: an error of the file system in the importer's check of the folder leaves the command without a refusal. The orchestrator found the same for a lack of memory.
  - A2: the reason of a refusal was cut out of the importer's message. For some damaged values and nested errors the rest was the private value or path itself, without an explanation.
  - Documents, material: the promise about refusals (A1, A2); the exception of the accepted simulations for shorts was missing; the length of the warm-up of Hull Suite was wrong by the length of one candle; a sentence said that funding is not zero, although it is unknown. Minor: two months do not necessarily give few pairs.
  - Four wrong versions passed the tests: a reset entry of a long pair of SuperTrend after a late short; a buy of Hull Suite ignored after a late first one; the middle movement without sorting; no check of the memory while loading. The module is right in these cases.

- **Correction 1** of at most two, on 2026-12-31: A1 and A2: every ordinary error ends as a refusal, and the reason is always one of the module's own fixed texts, never a part of another message. The calculation and the text of a successful report are unchanged. The four wrong versions named
  above are now noticed. The findings on the documents are corrected in this text.

- **Second independent review**, Critical inspect, of the complete result after correction 1 on 2026-12-31: implementation and required tests **FAIL** (two blocking findings), documents **FAIL** (one material, one minor), external evidence PASS, because none is claimed. It again found no error in classes, pairs,
  movements, months, the warm-up or the fee, among others for 19,531 sequences of signals for each strategy. A1 and A2 of the first review are resolved for the cases named there. The orchestrator reproduced both new findings:
  - B1: if the standard output is buffered and its destination fails only when the buffer is emptied, the command had already ended with exit code 0.
  - B2: an error, for example a lack of memory, while the reason of a refusal was chosen left the command, and its chain of errors contained a private value and a file name.
  - Documents, material: the promise about refusals (B1, B2). Minor: an entry need not be at another price, and a protective stop does not guarantee its price.
  - Four more wrong versions passed the tests: a late sell of Hull Suite without an open pair counted as ignored; every buy after the first completed pair of Hull Suite ignored; the next candle's close used for the diagnostic of Hull Suite; a pair left out of the fee with an odd number of pairs. The module is right in these cases.

- **Correction 2**, the last one permitted, on 2026-12-31: B1: the report is written past the buffer of the ordinary standard output of a process, and every part must be taken; other kinds of buffered output are not covered (C1). B2: the reason is chosen and written only after the first error is gone, with fixed texts also if that fails. The calculation and the text of a successful report are unchanged. The
  four wrong versions named above are now noticed. Requirement 15 now names its exact boundary. The findings on the documents are corrected in this text.

- **Third and final independent review**, Critical inspect, of the complete result after correction 2 on 2026-12-31: implementation and required tests **FAIL** (one blocking finding), documents **FAIL** (one material, one minor), external evidence PASS, because none is claimed. The findings A1, A2 and B2 are resolved, B1 in part. It found
  no error in classes, pairs, movements, months, the warm-up, the fee or the protection against look-ahead, among others for 15,625 sequences of signals for each strategy. All eight wrong versions named before are noticed. The task stopped here; code, tests and text are those of the review, apart from the status and this entry. Open:
  - C1, blocking: if the standard output is a text stream over Python's `BufferedRWPair`, or a wrapper that forwards to a buffered stream, and its destination fails at the first write, the call is refused with exit code 1 and the right reason, but the refused report stays in that buffer, and a later flush delivers it. Requirement 15 forbids that.
    The orchestrator reproduced it. It also looked at the standard output that Python gives to a process of its own, for a file and a pipe, with and without Python's buffer: a `BufferedWriter` or an unbuffered file, and for both the refusal holds. So the finding concerns a program that replaces `sys.stdout` before it calls `main`; nothing in the repository does that.
  - Documents, material: the sentences about writing past the buffer (Interface, correction 2) promise more than C1 allows. Minor: "mostly at another price" under Limits names a frequency without evidence.
  - Four more wrong versions pass all 34 tests: exactly 5,000 ms counted as late if an older candle causes them; the mark for a late signal lost after an even number of them; only 62 candles passed to Hull Suite by the command; only the first two months printed. The module is right in these cases.

- **Decision of the owner** on 2027-01-01: step 1 is accepted by exception. C1 is accepted as a limitation restricted to unsupported replacement output channels; the four test gaps of the third review stay. No third correction was authorized, and code and tests stay byte-identical. The two statements named by the third review are
  corrected in this text without another review. The three FAIL verdicts stand as recorded; this is no independent PASS.

## Limits

- **C1**, accepted by exception: a program that replaces `sys.stdout` by a text stream over `BufferedRWPair`, or by a wrapper that forwards to a buffered stream, can receive a refused report at a later flush if its destination failed at first. This use is not supported.
- The tests do not notice at least four wrong versions, named by the third review (see History). The exact total is not known.
- Close to close is not a result that could have been traded. A signal is known only after its candle; an entry could follow only later, at the same or another price, or not at all. The accepted simulations also refuse an entry at a price worse than the close, apart from rounding for shorts, and a
  protective stop can close a position, at a price that it does not guarantee; neither happens here. So the pairs are not the trades of the Lab.
- The signals depend on where the history begins (Tasks 1.20 and 1.21). SuperTrend starts with an assumed trend, and its first signals can differ from those of a longer history.
- For a period that begins on 2026-10-01 the warm-up of Hull Suite takes ten days and eight hours. The first candle that can give a signal opens on 2026-10-11 at 08:00 UTC and ends at 12:00. What remains of two months is too short to judge the
  strategy, however many pairs it gives.
- The trades behind the candles are those that the provider published. Unbroken trade numbers and local checksums show consistency, not an independent proof that the source is complete.
- The fee of 0.05 % is a modeled assumption and not the fee of an account. Funding is unknown, is part of no number here and is never assumed to be zero.
- A9 stays INCOMPLETE for both strategies.
