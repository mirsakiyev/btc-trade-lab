# PROJECT_STATE.md — handoff

_Last updated: 2026-12-14_

## Completed

- Orchestration setup (initial commit): CLAUDE.md, AGENTS.md, ORCHESTRATION.md,
  this file, `.gitignore`, and `scripts/Invoke-CodexTask.ps1`.
- The helper was implemented by Codex (bootstrap `codex exec`, session
  `01a276e6-85de-7f53-b988-7b889a8d3d75`, resumed once after Codex stopped on an
  unneeded sandbox denial), then reviewed and statically parsed by Claude.
  It had **not been executed** as of the initial commit. No tests were created or
  run during setup.

## Current task

None. Waiting for the user's product vision and PRD.

## Decisions

- Claude orchestrates and owns commits; Codex implements and leaves changes
  uncommitted. One writer at a time.
- All output to the user and all project artifacts in English (input may be
  Russian/English/mixed).
- Automatic local commits after each reviewed unit of work. No push without user
  authorization (not granted as of this update).
- Codex runs with an explicit sandbox (`workspace-write` / `read-only`) and
  `approval_policy="never"`; the project is not auto-trusted in Codex.

## Blockers

None known.

## Next step

Receive the product vision and PRD from the user, then decompose the first
implementation task and delegate it through `scripts/Invoke-CodexTask.ps1`
(first real use of the helper — review its `run.json` and logs closely).
