# Task 1.33A — Own freshness limit for mark prices

Status: accepted by the owner on 2026-12-28, including its documented limitations and at least eleven uncovered test variants. Published on `main` as
`34f2bf14629952edeeed2058b6d6eb2f3c2b5398` with one normal fast-forward push. The implementation and the required tests passed both independent reviews without a finding. Project-authored specification; the permanent tests use synthetic values only.

## Purpose

Until now `quote_age_ms` limited the age of quotes and of marks. The historical source has one mark per second (`docs/mark-import-1.33.md`). With the default of
250 ms none of the 59 candles tested in Task 1.33 had a fresh mark at both checks of an entry. One optional setting separates the two limits. Offline research replay only.

## Requirements and exclusions

Fixed before coding. Required:

- `Config` gets one last field, `mark_age_ms: int | None = None`. `None` means the value of `quote_age_ms`. A given value is an integer of zero or more
  milliseconds; other types, also `bool`, and negative values are refused.
- Without the field every simulation gives the same result as before, and no default changes.
- The limit for marks applies to every decision about the freshness of a mark, the limit for quotes to every one about a quote (table below).
- The setting is stored in the run file. A restart with another setting is refused.
- Run files of earlier engine versions are refused and stay untouched. New ones open, replay and resume.

Excluded: new rules for margin, liquidation, gaps or recovery; other times of availability; interpolation; other defaults; a selection of the research settings by the
program; migration of old run files; changes of the strategies, the importers or the risk settings; funding, order book, live data.

## Rules

1. **Uses.** `mark_limit_ms` is the limit in force: `mark_age_ms`, or `quote_age_ms` if that is `None`.

   | Decision | Limit |
   |---|---|
   | Mark at the decision and at the eligibility of an entry (Task 1.8) | mark |
   | Marks of every margin check: monitoring, before an exit fills, liquidation, payments after a repair and at `conclude` (Tasks 1.9 to 1.11) | mark |
   | Quote that fills an entry or an exit (Task 1.3) | quote |
   | Quote that fills a liquidation (Task 1.10) | quote |
   | Quote that could have been lost at the end of a gap (Task 1.3) | quote |

2. **Age.** As before, the age counts from `event_time`, and the limit itself is still fresh. A mark counts only from its `available_at`. With 1,500 ms, a mark of
   12:00:00.000 that is available at 12:00:00.211 does not exist for the run at .210, is fresh from .211 to 12:00:01.500 and stale at 12:00:01.501. The rules for
   records of the same millisecond stay.
3. **Zero** is valid: a mark is then fresh only in the millisecond of its event.
4. **`None` and the same number.** `None` and an explicit value equal to `quote_age_ms` give the same simulation, but they are different settings: a restart
   that exchanges one for the other is refused. The owner confirmed this strict matching with the acceptance.
5. **Engine version.** The change of `btclab/research` changes the engine version. By the rule of Task 1.4, earlier run files are refused without a change of the file.

## Research settings

Approved by the owner as the first settings for historical research: `quote_age_ms=250`, `mark_age_ms=1500`, `signal_deadline_ms=5000`, `processing_ms=10`,
`order_delay_ms=200`. All but `mark_age_ms` are the defaults. The 1,500 ms are a provisional assumption that can be changed, and a caller has to select them.

## Required tests

Inheritance from the default and from another `quote_age_ms`; two different limits in both directions; zero; invalid values; the exact limits; availability against event
time; both checks of an entry; a fresh mark with a stale quote and the reverse; margin monitoring; liquidation with its unchanged demand on the quote; a payment
after a repair; both strategies; storage, restart, a restart with another setting, and the refusal of another engine version. All existing tests stay unchanged.

## Results

- **Change:** the field, a property and its validation in `btclab/research/records.py`, and the two decisions about marks in `btclab/research/run.py`; eight added or changed
  lines. Strategies, journal and restart needed no change. All existing tests are unchanged.
- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). A first run had stopped before any work, because its sandbox denied the command chosen for reading the
  free memory; the brief then named the function of Task 1.32. The first fresh
  Critical inspect review ended on 2026-12-28 with PASS for the implementation and the required tests, without a finding, and with two material findings and one minor in the
  documents: the document of Task 1.33 stated the order of a mark and a signal within one millisecond too generally (reversals); `PROJECT_STATE.md` named the missing
  setting, not the inherited 250 ms, as the reason for refused entries; a column of the table below was named unclearly. The first of the two allowed corrections changed
  only the documents. The second fresh review, of the complete result, ended on the same day with PASS and without any finding, also in the documents.
  Afterwards only the status, the review results and the number of test gaps were completed.
- **Engine version:** before `1878de116d14d5edb08ca3ce406759c0d425691d5723ece1475138c6a74386a1`, now
  `58d99464954b660c1889b1e7e04f62c3a6031732ffd43b24377e9c6e511a2131`. 21 run files of the old engine version, written by `287e4d6`, are refused by `RunJournal.open` and by the
  resume functions of both strategies, with the files and their times unchanged.
- All 880 supported tests pass: the 866 earlier ones, unchanged, and 14 new. The experimental replay keeps its 602 failure entries. 12 run files of the new version,
  nine of them interrupted, open, resume and end in the same state as without an interruption.
- **Comparison with the old engine** (not part of the repository): the engine of `d2a7c1e`, with a setting that answers with the mark limit only inside the two functions that
  judge marks, and the new engine gave the same complete state in 9,000 random streams and in 5,040 runs with an exit that becomes due up to 1.5 s after a gap. 940 of the streams
  left the setting out. Six wrong versions of the engine, one for each decision and one that lets zero inherit, were noticed.
- **Real data**, private, 2026-12-26 12:00 to 13:00 UTC: the 59 candles and 3,600 marks of Task 1.33 through the engine, `quote_age_ms` fixed at 250, with a synthetic signal and a
  synthetic quote for each candle:

  | `mark_age_ms` | Fresh at the decision | Fresh at the eligibility, 210 ms later | Fresh at both |
  |---|---|---|---|
  | not set, or 250 | 2 | 0 | 0 |
  | 1,250 | 58 | 59 | 58 |
  | 1,500 | 59 | 59 | 59 |

  The engine never reaches the eligibility if it refuses at the decision; for these candles, 57 at 250 ms and one at 1,250 ms, the freshness at the eligibility is calculated
  apart from it. These are observations about marks, not executed trades and no evidence about a strategy. They equal the numbers of Task 1.33.
- In the hour with six gaps (2026-11-18 09:00), a synthetic short had 3,557 margin checks `SAFE` and 29 `STALE_MARK` with the inherited 250 ms, and all 3,586 `SAFE` with 1,500 ms.
- The experiment takes 1.8 s and at most 49 MB of memory for the whole process.

## Limits

- With a longer limit a check can use a price that is up to that much older than the market. An entry can be approved, and a payment can find or miss a breach, with a
  mark that a newer one would have contradicted. The run knows only the marks it has received.
- The 1,500 ms fit the one tested hour, with a mark every second received about 0.2 s after its event. In a longer gap of the source the last mark still becomes stale, and
  entries are refused.
- With the research settings quotes keep their 250 ms. No historical quotes are imported yet, so nothing is shown about real fills.
- Runs of the engine before this change have to be simulated again; there is no migration.
- The tests do not notice at least eleven wrong versions, found by the two reviews; the engine handles all these cases correctly. The exact total is not known. The first seven: zero
  inherits the limit of quotes only in margin checks; several possible marks of one check, where only the newest gets the limit for marks; a partial exit judged with the limit
  for quotes; an explicit limit capped at 1,500 ms for entries; the limit for quotes in margin checks after a gap when no payment is released; `quote_age_ms=0` replaced by the
  limit for marks when a quote fills an entry or an exit, or when it fills a liquidation. The other four: the age at the eligibility counted from the receipt if a newer mark came
  after the decision; the limit for quotes at the opposite entry of a reversal; the limit for quotes in a margin check with liquidation while a credit of the same millisecond
  waits; the limit for quotes at entries after a quiet repair.
- A9 stays INCOMPLETE for both strategies.
