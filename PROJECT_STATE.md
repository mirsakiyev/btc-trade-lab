# PROJECT_STATE.md — handoff

_Last updated: 2026-12-23 (task 1.7)_

## Completed

- Orchestration setup (commit `6d6e809`): CLAUDE.md, AGENTS.md,
  ORCHESTRATION.md, this file, `.gitignore`, and `scripts/Invoke-CodexTask.ps1`
  (implemented by Codex, reviewed by Claude).
- Per-run Codex model routing (commit `3868dbd`): `-Tier
  Light|Standard|Deep|Critical` plus explicit `-FallbackStep`/`-FallbackReason`.
- The owner supplied PRD v0.2 privately (it is kept outside this public
  repository). Claude's read-only design review was completed on 2026-12-20.
- Task 0.1 (commit `a43c2df`): project scope recorded; task 1.1 specification
  added at `docs/ledger-a1.md`.
- Task 1.1 (commit `32ef0b3`): in-memory ledger kernel (`btclab/ledger/`, tests in
  `tests/ledger/`). Codex implemented it at Critical (gpt-6.3-astra/xhigh,
  confirmed). A fresh Critical inspect review found three Major and two Minor
  issues: mutable event content, decimal context inherited from
  `DefaultContext`, unbounded exponents, equity rounding, and memory growth.
  All five were fixed in one correction (one of the two allowed) and
  rechecked by Claude. 34 tests pass:
  `python -B -m unittest discover -s tests -t . -v`.
  Scope: booking of supplied synthetic fills only. Order matching, end-to-end
  stop execution, persistence and crash recovery are not implemented, and
  milestone 1 is not complete.
- Task 1.2: SQLite ledger journal and recovery (`btclab/ledger/journal.py`).
  The spec, results and limitations are in `docs/ledger-a4.md`.
  - First fixed the `__setstate__` history-mutation defect.
  - Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed).
  - The first fresh review attempt was blocked by the provider's content
    filter, which flagged its adversarial wording. A neutrally worded fresh
    review then ran: one Critical, three Major and three Minor findings.
  - All were fixed in one correction (one of the two allowed) and verified by
    Claude.
  - 76 tests pass, including abrupt-exit crash tests at three boundaries plus a
    hot-journal case.
  - Only the ledger portion of A4 passes. Protective-order recovery, the full
    A4 test and milestone 1 remain open.
- Task 1.3: offline research replay with candle recovery and funding checks
  (`btclab/research/`, tests in `tests/research/`). The spec, acceptance tables
  and limitations are in `docs/research-replay-1.3.md`.
  - Accepted scope: synthetic data, one instrument, one entry and position, one
    explicit gap and one repair batch.
  - Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). It needed
    more than the usual two corrections; the owner authorized each further round.
    The last fresh review found no blocking or important issue.
  - The owner accepted it on 2026-12-23 with three trace-only limitations (see
    "Known residuals").
  - 227 tests pass in a clean copy of the committed files: 76 ledger and 151
    research.
- Task 1.4: offline restart recovery of a research run (`btclab/research/journal.py`,
  a staging seam in `run.py`, tests in `tests/research/test_run_*.py`). The spec,
  results and limits are in `docs/run-recovery-1.4.md`.
  - Method: one SQLite file per run stores the numbered `process`, `advance` and
    `conclude` calls with their ledger events and a checkpoint in one transaction.
    Opening replays them and needs exactly the same engine version. Orders and
    protection are never restored from a stored copy.
  - After opening, reading works at once; new calls wait for `resume(seq)`.
  - Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). Both allowed
    correction runs are used: the first stopped on a sandbox denial after writing
    tests, the second completed the correction.
  - The first fresh review was stopped by the provider's content filter. The second,
    neutrally worded, ended with FAIL and four findings beyond three points that Claude
    had reported. All were corrected except type-only digest differences.
  - A further fresh Critical review of commit `7acd328`, authorized by the owner, also
    ended with FAIL. It confirmed those corrections and found two interrupt issues, both
    rated important: a call guard that can stay locked, and a connection that can stay
    open when cleanup is interrupted. It observed no wrong cash, exposure or protection
    and no repeated effect. Claude reproduced both on real files.
  - The owner chose a documentation-only resolution. The code is unchanged since `7acd328`.
  - The owner accepted the task on 2026-12-23 for offline process-exit recovery within the
    synthetic scope, including the interrupt, interrupted-creation and digest limitations.
    Both FAIL verdicts stand as recorded.
  - Published on `main` as `7acd328` (implementation) and `478d787` (documentation).
  - 253 tests pass in a clean copy: 76 ledger and 177 research. Full discovery keeps
    the same 602 experimental failure entries.
- Task 1.5: offline position sizing for one entry (`btclab/sizing.py`, tests in
  `tests/test_sizing.py`). The spec, results and limits are in
  `docs/position-sizing-1.5.md`.
  - One standalone calculation: the largest whole-step size within risk budget, leverage
    and funds; a strategy stop is kept, a missing one is derived. It is not connected to
    the ledger, the research engine or the journals, and existing run files stay readable.
  - Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). A fresh Critical
    inspect review of the first version (`70d94e2`) ended with PASS.
  - The owner then found a wrong rule in the spec: without a strategy stop, an entry was
    refused when costs at the full size used up the risk budget. The size is now reduced to
    the largest one that leaves room for a stop. One of the two allowed correction runs was
    used. A second fresh Critical review ended with PASS and two minor documentation
    findings, both fixed.
  - 283 tests pass in a clean copy: 76 ledger, 177 research and 30 sizing. Full discovery
    keeps the same 602 experimental failure entries.
  - The owner accepted it on 2026-12-23 as the sizing portion of A8 and A11. The rest of
    both tests is not covered.
  - Published on `main` as `70d94e2` (implementation) and `2825f23` (correction).
- Task 1.6: offline isolated margin and liquidation check (`btclab/margin.py`, tests in
  `tests/test_margin.py`). The spec, results and limits are in
  `docs/isolated-margin-1.6.md`.
  - One standalone calculation with one synthetic maintenance rate: margins, isolated
    equity, buffer, liquidation threshold and verdict at a mark price, and a screen of a
    proposed entry at the current mark and at its stop. It is not connected to sizing, the
    ledger, the research engine or the journals, and existing run files stay readable.
  - Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). A fresh Critical
    inspect review ended with PASS and no findings. No correction run was used.
  - 298 tests pass in a clean copy: 76 ledger, 177 research, 30 sizing and 15 margin. Full
    discovery keeps the same 602 experimental failure entries.
  - The owner accepted it on 2026-12-23 as a standalone synthetic margin check, including the
    documented assumptions and limitations.
  - Published on `main` as `11ebdad`.
- Task 1.7: offline pre-trade validation of one entry (`btclab/pretrade.py`, tests in
  `tests/test_pretrade.py`). The spec, results and limits are in
  `docs/pre-trade-validation-1.7.md`.
  - One function sizes a proposed entry (1.5), screens exactly that size and stop (1.6) and
    returns one decision with the failed check and its original reasons. It adds no formulas,
    and both modules are unchanged. It is not connected to the ledger, the research engine or
    the journals, and existing run files stay readable.
  - Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). A fresh Critical
    inspect review ended with PASS and two minor findings about the wording of the 1.6
    document, both fixed. No correction run was used.
  - 308 tests pass in a clean copy: 76 ledger, 177 research, 30 sizing, 15 margin and 10
    pre-trade. Full discovery keeps the same 602 experimental failure entries.
- An earlier experimental replay (`btclab/replay/`) exists only as unpublished
  local work with known failing tests. It is on hold and nothing depends on it.

## Current task

None. Task 1.7 is committed locally and waits for the owner's acceptance.

## Decisions

- Claude orchestrates and owns commits; Codex implements and leaves changes
  uncommitted. One writer at a time.
- All output to the user and all project artifacts in English (input may be
  Russian/English/mixed).
- Automatic local commits after each reviewed unit of work. Push authorization
  has been granted per task only (0.1, 1.1, 1.2, 1.3, 1.4, 1.5, then 1.6; not 1.7) as a
  fast-forward to `origin/main`. The 1.6 authorization was used on 2026-12-23 for `11ebdad`
  and has expired, like the earlier ones; every future push needs new authorization.
- Claude picks a Codex tier before every run (tier + reason in the brief);
  access mode (`inspect`/`implement`) is chosen independently. Critical
  application changes also get a fresh Critical inspect review.
- Codex runs with an explicit sandbox and `approval_policy="never"`; the project
  is not auto-trusted in Codex.
- The repository is public. The PRD, review material, Pine sources and
  dependencies, vendor data, exports, machine details, and local paths stay
  outside Git. Each approved task gets a short project-authored specification
  under `docs/`.
- After a second gap, waiting payments may be released early only if no first
  repair that could still be accepted can change their eligibility. The spec
  states the exact rule.
- Restart recovery (1.4) covers the current synthetic run with one position, one gap
  and one repair. The caller establishes continuity; there is no automatic gap or
  outage detection. All 1.3 freeze and funding rules hold across a restart. Recovery
  never relies on `REPAIRED` or `NO_HIT`.
- Task 1.4 guarantees recovery after the process has ended. After an asynchronous
  interrupt such as Ctrl+C during a journal operation or its cleanup, terminate the
  process and reopen the run in a fresh one before continuing. The guarantees for atomic
  storage, ordinary errors, retries, money, protection and restart are unchanged.
- Position sizing (1.5), accepted by the owner: slippage and funding allowances are USDT per
  BTC, like the 1.3 gap allowance; fee rates must always be given; an allocation above the
  available balance is refused.
- Position sizing (1.5), required by the owner: without a strategy stop, take the largest
  eligible size that leaves room for a stop within the budget after costs. No minimum stop
  distance.
- Position sizing (1.5), decided by the owner: `no_valid_stop` stays when a missing strategy
  stop leads to a nonpositive derived price, for example a long of 0.002 BTC at 100,000 with
  a budget of 250 and zero costs. The stop is never moved to the lowest tick and the quantity
  never increased. A valid strategy stop follows normal sizing.
- Leveraged trading stays disabled. The margin check (1.6) is synthetic: one configurable
  maintenance rate, and the mark is assumed to equal the stop when it triggers. The actual
  trigger order is unproven. Venue rules, tiers, execution, feeds and UI are deferred.
- Margin check (1.6), accepted by the owner: a stop that the mark has already reached is
  invalid; an unsafe entry is returned as not accepted, while malformed input raises an
  error; `margin_state` always needs the settled funding.
- Pre-trade validation (1.7), required by the owner: approve only if sizing and screening both
  pass, always screen with the configured leverage, and never try again with another leverage,
  size or stop. An approval is not an order or a permission to trade.
- Not approved by the 0.1 or 1.1 to 1.7 authorizations: changes to the PRD's funding
  budget, source priority, re-entry policy, unresolved-trade handling, or any
  later milestone.

## Blockers

None known. Only gpt-6.3-astra/xhigh is confirmed on this account (now also
via the `-Tier Critical` path, including resume and inspect); the other tier
settings are catalog-listed but unconfirmed until first use.

## Known residuals

- Research trace, record only (details in `docs/research-replay-1.3.md`):
  - A quiet repair after an already triggered exit can omit `REPAIRED` and
    `NO_HIT`. Fix this before any report or recovery workflow relies on them. The
    pending exit and `UNRESOLVED` must stay intact.
  - A flat repair in the same instant as a second gap can lack a repair record.
    Track for multi-gap support.
  - Equivalent minutes under different IDs in simultaneous batches can give a
    different evidence ID in a different batch order. Track for multi-batch
    support.
- A plain `ResearchRun` keeps its state in memory. Only a run opened through
  `RunJournal` survives a restart.
- Any source change in `btclab/ledger` or `btclab/research` makes earlier run files
  unreadable (exact engine version, no migrations). The cost per call grows with the
  length of a run.
- `resume(seq)` is the caller's statement. A wrong statement after lost data is not
  detected.
- Run journal, details in `docs/run-recovery-1.4.md` under Limits:
  - An interrupt at the call guard (`run.py:63`, `run.py:67`) can leave a live handle
    that refuses every call and `close()`. An interrupt while cleanup closes the
    connection (`journal.py:254`, `journal.py:419`) can keep the file locked. The
    committed file stays correct; ending the process clears both.
  - The checkpoint digest does not see type-only differences or dictionary order. Valid
    calls with the same engine cannot produce them, and the order of the ledger history
    is compared separately.
- Position sizing, details in `docs/position-sizing-1.5.md` under Limits: liquidation is not
  considered, and a derived stop has no minimum or maximum distance from the entry.
- Isolated margin, details in `docs/isolated-margin-1.6.md` under Limits: the stop that sizing
  derives for a small entry can lie beyond liquidation. Only the pre-trade validation (1.7)
  rejects such an entry; sizing alone does not notice it.
- Pre-trade validation, details in `docs/pre-trade-validation-1.7.md` under Limits: it judges
  one entry with the given values. Other positions, a later mark and later funding are not
  considered.
- Cost-basis precision grows by about 2 digits per partial exit. The journal
  rebuilds it by replay and never stores it. Replaying 401 events took about
  0.03 s; there is no snapshotting yet.
- Opening a journal verifies only internal consistency. A consistent rewrite
  of the history would need a trusted integrity reference, such as a hash
  chain, to detect.
- A residual position below the input bound (for example 1e-19 BTC) cannot be
  closed until quantity rules exist. It is an open issue for future quantity
  rules.
- Crash tests prove process-exit recovery only, not safety against power loss.
- Provider content filter: Codex review briefs should use neutral correctness
  wording, not adversarial vocabulary such as "attack" or "break".

## Next step

Owner: accept task 1.7 or give corrections, and decide on a push. Then choose the next
task. Open candidates: the rest of A8 and A11, quantity and lot rules for sub-minimum
residuals, and the accepted trace limitations of 1.3.

Leveraged trading stays disabled. Exchange reconciliation, outage detection, milestone 1,
production and live trading are open. Nothing further is approved.
