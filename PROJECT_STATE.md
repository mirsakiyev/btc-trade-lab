# PROJECT_STATE.md — handoff

_Last updated: 2026-12-20_

## Completed

- Orchestration setup (commit `6d6e809`): CLAUDE.md, AGENTS.md,
  ORCHESTRATION.md, this file, `.gitignore`, and `scripts/Invoke-CodexTask.ps1`
  (implemented by Codex, reviewed by Claude).
- Per-run Codex model routing (commit `3868dbd`): `-Tier
  Light|Standard|Deep|Critical` plus explicit `-FallbackStep`/`-FallbackReason`.
- The owner supplied PRD v0.2 privately (it is kept outside this public
  repository). Claude's read-only design review was completed on 2026-12-20.
- Task 0.1: project scope recorded; task 1.1 specification added at
  `docs/ledger-a1.md`.

## Current task

1.1 — in-memory ledger kernel for synthetic events (`docs/ledger-a1.md`),
delegated to Codex at `-Tier Critical -Mode implement`. It is the only approved
implementation task.

## Decisions

- Claude orchestrates and owns commits; Codex implements and leaves changes
  uncommitted. One writer at a time.
- All output to the user and all project artifacts in English (input may be
  Russian/English/mixed).
- Automatic local commits after each reviewed unit of work. Push authorization
  was granted for the task 0.1 and 1.1 commits only (fast-forward to
  `origin/main`); future pushes still need separate authorization.
- Claude picks a Codex tier before every run (tier + reason in the brief);
  access mode (`inspect`/`implement`) is chosen independently. Critical
  application changes also get a fresh Critical inspect review.
- Codex runs with an explicit sandbox and `approval_policy="never"`; the project
  is not auto-trusted in Codex.
- The repository is public. The PRD, review material, Pine sources and
  dependencies, vendor data, exports, machine details, and local paths stay
  outside Git. Each approved task gets a short project-authored specification
  under `docs/`.
- Not approved by the 0.1/1.1 authorization: changes to the PRD's funding
  budget, source priority, re-entry policy, unresolved-trade handling, or any
  later milestone.

## Blockers

None known. Only gpt-6.3-astra/xhigh is confirmed on this account; the other
tier settings are catalog-listed but unconfirmed until first use.

## Next step

Complete and deliver 1.1. After that, the next step is owner review; 1.2
(SQLite persistence and recovery) is pending owner approval.
