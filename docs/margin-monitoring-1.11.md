# Task 1.11 — Margin monitoring correctness

Status: accepted by the owner on 2026-12-25, including its documented limitations and the remaining test gaps. Published
on `main` as `ec408f2`. The independent review ended with PASS (see Results). Project-authored specification; all values
are synthetic.

## Purpose and scope

Task 1.9 (`docs/open-position-margin-1.9.md`) had two known defects: the order of the stream within a millisecond
could decide when a run froze, and marks received inside a second gap still counted. Task 1.10
(`docs/simulated-liquidation-1.10.md`) fixed both, but only with `liquidation`. These accepted rules now apply to
every run with `PreTrade`.

| Run | Effect |
|---|---|
| without `PreTrade` | unchanged |
| `PreTrade`, liquidation off | corrected monitoring and funding. A breach still freezes the run and never liquidates |
| `PreTrade`, liquidation on | unchanged from Task 1.10 |

No new setting and no new rule. The rules of Task 1.3 for exits, simultaneous quotes and payments stay as they are.

## Rules

The order of records within one millisecond is unknown.

**Marks.** A check covers every mark that some order of its millisecond would have made current:
- Marks with the same event time and the same receipt time all stay possible, also in later checks, until a newer
  mark replaces them.
- A mark received together with a newer one, or in the millisecond of a gap start, counts for that millisecond,
  unless it is older than the mark that was current when the millisecond began.
- When the entry fills, marks at or beyond the stop are dropped: they would have prevented the entry. Marks that
  allow it stay possible.
- In the millisecond of the entry only the newest mark counts, as in Task 1.9.

**Second gap.** A mark received in the millisecond of its start can count in that millisecond only. Afterwards no
mark is current, and marks received later are ignored.

**Payments.** Their effective time decides, as in Task 1.9. A breach is still the first possible exit if there is no
earlier one. The corrected set of marks can move, add or remove a breach, and the payments follow from that.

## Acceptance

Base case of Task 1.9, liquidation off: 10,000 USDT, maintenance 0.5%, zero fees, short 0.10 BTC filled at 100,000 at
220, stop 102,000. Records of the same millisecond give the same result in every order unless one is given. A mark
time is both event and receipt unless stated.

| Case | Expected |
|---|---|
| Marks 199,000 and 100,000 at 280; −0.50 at 290; mark 200,000 at 300; +1 effective 291, received at 310 | frozen at 290; the −0.50 posts, the +1 is uncertain; cash 9,999.50 |
| Marks 200,000 dated 299 and 100,000 dated 300, and −1, all received at 300; mark 200,000 at 301 | frozen at 300; the −1 is uncertain; cash 10,000 |
| Gap start at 60,000 and mark 200,000 dated 59,999 received at 60,000; quiet repair; mark 200,000 at 120,003 | frozen at 60,000; cash 10,000 |
| Marks 200,000 and then 100,000, both at 217 or both at 220; mark 100,000 and −1 at 240; mark 200,000 at 300 | the first mark would have prevented the entry: `SAFE` at 240, the −1 posts, frozen at 300; cash 9,999 |
| Marks 101,000 and 100,000 at 217; −9,900 at 230 | both allow the entry: frozen at 230, the −9,900 posts; cash 100 |

Second gap: quiet repair at 120,002, trade 102,000 at 120,003, mark 100,000 at 120,004, second gap start at 120,010.
The account is `UNRESOLVED` in every case.

| Case | Expected |
|---|---|
| Marks 100,000 dated 120,020 and 200,000 dated 120,019, both received at 120,020, or only the second one; −1 at 120,021 | no breach; the −1 posts once; cash 9,999 |
| Mark 200,000 dated 120,005 received at 120,010; −1 effective 120,009 and −2 effective 120,010, received at 120,011 | breach at 120,010; the −1 posts, the −2 is uncertain; cash 9,999 |
| Same, mark dated 120,003 | older than the current mark: no breach, both post; cash 9,997 |
| Instead: trade 102,000 at 119,980, gap [119,990, 120,000); second gap start and mark 199,000 at 120,000 as well; −0.60 at 120,001, −1 at 120,010 | the mark counts only at 120,000: no breach, both post; cash 9,998.40 |

Also required:
- mirrored long cases;
- every record delivered twice, and reopening and redelivery after every call, give the uninterrupted result, also
  after an abrupt exit at every storage boundary of the breaching call;
- until a run with the option liquidates, it is the same as without the option; without a liquidation both are
  the same throughout;
- of the 466 existing tests, only the expectations without the option in four tests of
  `tests/research/test_liquidation.py` change, as the owner authorized. They had pinned the old defects.

## Results

Python 3.12.10.

- **Change**: six conditions on the option `liquidation` were removed from the mark handling in
  `btclab/research/run.py`. There is no new logic.
- **Tests**: 477 pass in a clean copy: 462 existing ones unchanged, the four with corrected expectations, and 11 new.
  Nine of the new tests fail with the engine of `c17650a`. The other two guard what must not change. Full discovery
  keeps the same 602 failure entries of the experimental replay.
- **Separate checks by Claude, not part of the repository**, on 6,441 random streams, short and long, with gaps,
  second gaps, pending exits, and marks of unknown order, also around the entry:
  - 1,533 streams were refused as invalid, with the same error with and without the option. In 141 more, another
    order was refused, so they were not judged. For the other 4,767, the engine of `2f61634` judged every order of the
    marks that opens the position, without the marks inside a second gap. The new engine froze at the earliest
    breach of any of them (2,263 streams) and posted only the payments that post in all. 829 results differ from
    `c17650a`;
  - with the option, every stream gave the same result as in `c17650a`, and so did the 4,908 valid ones without
    `PreTrade`. Without a liquidation, runs with and without the option were identical. In 77 streams the option
    liquidated, and the run without it froze at the same check;
  - 47,000 changed orders within a millisecond after the entry gave the same freeze, payments, cash and status. Two
    more did not, by the rule of Task 1.3 for simultaneous quotes, also without `PreTrade`;
  - redelivery of every record, and 183 streams with reopening after every call, gave the uninterrupted result.
- **Independent review** (fresh Critical session, read-only): PASS on 2026-12-25, without findings and without a
  correction. It matched 27,660 orders of marks, payments and exits, 10,656 gap cases, 896 entries and 216 cases at the
  exact margin limit with its own fractions, and 608 reopenings. Its sandbox blocked 81 tests that need real files;
  they pass in a clean copy outside it. Afterwards only this section, the status and `PROJECT_STATE.md` were completed.
- **Known test gaps**: the review named ten wrong versions that no test notices, and Claude reproduced them. The engine
  is right in all of them. No tests were added, because the owner wants such gaps to be reported separately.
  - Already listed for Task 1.10: only the last two of several simultaneous marks kept; a mark kept although it shares
    only the receipt time, or only the event time; no marks excluded at the entry if the sizing derived the stop.
  - New: marks inside a second gap ignored only with a pending exit; at the first gap start only delayed marks counted;
    an older mark that arrives with a newer one ignored while an exit is pending; the mark not cleared after a second
    gap start if `advance` had already closed that millisecond; only the last of several permitted marks kept after the
    millisecond of the entry; mark prices rounded to 2 decimals before the entry excludes marks.
  - One gap listed for Task 1.10, a mark dropped after a second gap start without the option, is now the required
    behaviour and has a test.

## Limits

The limits of Tasks 1.9 and 1.10 stay, except the two defects corrected here. In particular, simultaneous quotes, and a
stop trade in the millisecond of a second gap start, still follow the order of the stream (Task 1.3, also without
`PreTrade`). Run files of earlier versions are refused, because the engine version changes.
