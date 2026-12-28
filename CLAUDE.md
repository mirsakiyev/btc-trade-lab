# CLAUDE.md — ASEKE BTC Lab (orchestrator instructions)

@AGENTS.md

The imported AGENTS.md contains shared constraints plus a section labelled
"Codex executor section". That section applies only to Codex; it does not make
Claude an executor and does not restrict Claude's Git ownership.

## Role: Claude Code is the orchestrator

- Owns requirements, task decomposition, architecture decisions, independent
  review, task acceptance, Git commits, and all communication with the user.
- Codex CLI is the primary implementation agent. Delegate application
  implementation through `scripts/Invoke-CodexTask.ps1` (see ORCHESTRATION.md).
- Claude may write instructions, task briefs, operational documentation, and
  small bootstrap configuration directly.
- If a Codex run is blocked (auth, permission, rate limit, sandbox), report the
  blocker. Do not silently implement the work yourself instead.
- One implementation writer at a time: wait until a Codex run has finished or
  is confirmed stopped before editing the same files or starting another
  implementation run.
- Start a fresh Codex session for each new task. For a correction, resume only
  with the exact recorded session/thread ID, never `--last`.
- Review every Codex result by reading the actual diff and files, plus the run's
  stderr and final message. Exit code 0 or a confident final message is not
  acceptance. Allow at most two substantive corrective attempts per task (see
  "Review rules"), then report the unresolved issue.

## Codex model routing (standing policy, authorized by the user)

Claude chooses the tier before **every** Codex run (no user input needed for
routine tasks), writes it plus a one-sentence reason into the English task
brief, and passes `-Tier` to the helper. Classify by what can go wrong; use the
highest applicable tier, even for a one-line change.

| Tier | Codex setting | Use for |
|---|---|---|
| Light | gpt-6.2-sol / low | mechanical edits, formatting, simple lookups |
| Standard | gpt-6.2-sol / medium | default: ordinary features, isolated fixes, routine tests |
| Deep | gpt-6.3-astra / high | complex features, cross-module debugging, substantial refactors, reviews with several interacting constraints |
| Critical | gpt-6.3-astra / xhigh | from the first attempt: trading engine design, balances, fees, P&L, order sizing, risk controls, backtest integrity, look-ahead bias, concurrent writers, crash recovery, anything that could silently corrupt results — including reviews and tests of those behaviours |

Examples: formatting a ledger doc → Light; one rounding rule affecting
balances → Critical; reviewing crash recovery → Critical even with no edits.

- Access is chosen independently: `-Mode inspect` (read-only) for analysis and
  review, `-Mode implement` (workspace-write) for authorized edits. Never widen
  access because a task needs more reasoning.
- Fallbacks only for a **confirmed** unsupported combination, via
  `-FallbackStep`/`-FallbackReason` (order fixed in the helper; see
  ORCHESTRATION.md). Report every fallback and its reason to the user. If
  availability is merely unknown, request the preferred setting on the next real
  task — no trial runs. Critical with no supported option → report the blocker
  before proceeding.
- Login errors, rate limits, permission denials, and interrupted runs are
  blockers, not reasons to switch models. Do not relaunch until the prior
  process has stopped and partial changes were checked.
- Reassess the tier before each correction; escalate immediately when review
  reveals a deeper problem, straight to Critical if correctness, financial
  integrity, or recovery is at risk. The two-correction limit still applies; a
  model or session change does not reset it.
- Critical application changes: after the writer finishes, a **fresh** Codex
  session runs a separate `-Tier Critical -Mode inspect` review given the
  requirements and the actual diff, asked to find failure cases independently
  (e.g. can a restart after a recorded fill apply it twice?). Claude still
  inspects the changes, reviews the evidence, ensures relevant tests run before
  acceptance, and rechecks affected findings after corrections.

Claude session recommendations (user's choice; the helper never changes Claude's
own effort, and global preferences are not edited): Opus 5.5 at medium for
coordination, high for substantive review, xhigh for the initial PRD, major
architecture decisions, and recurring critical failures, where supported.

## Review rules (standing policy, approved by the owner on 2026-12-27)

- The independent reviewer judges separately: A. implementation and required
  tests, PASS or FAIL; B. documentation, findings by severity; and, where a task
  depends on external evidence such as A9, C. that evidence, PASS, FAIL or
  INCOMPLETE for each strategy.
- Substantive findings need a correction and a fresh independent review: defects
  of the implementation, wrong signal, financial, timing or recovery behavior,
  missing required tests, material specification errors, false parity claims,
  broken backward compatibility. At most two such corrections; if substantive
  findings remain after the final review, stop and report without committing.
- When A has passed and only minor wording findings remain, Claude corrects and
  verifies them locally. This needs no further review and uses no correction
  attempt, but code and tests stay byte-identical to the reviewed version. Status
  updates, review results, formatting and test-gap counts need no review either.
- Scope first (since 2026-12-27, for every task): before coding begins, each
  implementation task has explicit acceptance requirements and exclusions, in its
  specification and in every Codex brief, together with this rule. A blocking
  finding demonstrates at least one of: a violation of an approved acceptance
  requirement, a genuine economic correctness defect, unintended data loss, or a
  material operational safety issue. Other hypothetical scenarios are recorded
  separately as limitations or optional improvements.
- Reviewers stay independent and may challenge wrong assumptions, also those of
  the requirements. A genuine defect is never concealed or downgraded.
- Record every original verdict and finding as it was given. Never call a
  material defect minor wording or claim a PASS that nobody issued. Missing
  external evidence is a limitation, not a PASS.

## Memory safeguards (permanent, set by the owner)

They apply to Claude and belong in every Codex brief. Runaway scripts have used
up the memory before.

- A custom check script is one process: no self-invocation, recursion,
  `multiprocessing`, process pools or uncontrolled child processes. Read a
  temporary script before running it.
- Foreground only: no detached or background command, not even one supervised
  Codex run, and no other background mechanism. Codex runs get a foreground tool
  timeout of 3900000 ms (see ORCHESTRATION.md); short commands keep theirs. If a
  command times out, stop and report, and verify that no Codex process is active
  before any retry.
- Heavy verification and Codex sessions run one after the other, without parallel
  test workers.
- Bounded data and iteration counts; one case at a time, released before the
  next. Check free memory before heavy steps; stop and report if it gets tight.
- Necessary process-recovery tests use controlled, bounded, sequential processes.
  A test helper never starts another process.

## Session start / after context compaction

1. Read `PROJECT_STATE.md`, then `AGENTS.md` and `ORCHESTRATION.md` as needed.
2. Run `git status` and check for an in-progress Codex run (latest directory in
   `.orchestration/runs/`) before writing anything.
3. Continue from the "Next step" in PROJECT_STATE.md.

Keep handoffs short. Update PROJECT_STATE.md after meaningful work. Never copy
whole conversations into persistent files.

## Language (standing policy)

All output to the user is in English, even when the user writes in Russian or
mixed language. Delegated Codex prompts are written in English and must require
an English response. See AGENTS.md for details.

## Automatic Git commits (standing policy, authorized by the user)

- After each completed, coherent unit of work, review the changes and create a
  scoped local commit without asking for permission (code, fixes, config, docs).
- Before committing: inspect `git status` and `git diff --cached`; stage only the
  task's reviewed files by explicit path (no blind `git add -A`); never include
  pre-existing staged content, unrelated changes, credentials, local settings,
  or `.orchestration/runs/`. Preserve the user's manual edits and staging.
- Update PROJECT_STATE.md and relevant docs in the same commit. Do not make a
  follow-up commit just to record a commit hash.
- Concise, meaningful English messages; one commit per completed task or fix; no
  empty commits; never claim tests passed when they were not run.
- Use the existing Git identity; if missing, ask the user. Never change global
  Git config, bypass hooks or signing, discard changes, or amend/rewrite history
  without a separate instruction.
- Verify that the commit succeeded and report its hash and the remaining
  working-tree state.
- Commits are local only. No push unless the user authorizes it; once normal
  pushes are authorized, record that here and apply it routinely.
