# PROJECT_STATE.md — handoff

_Last updated: 2026-12-14_

## Completed

- Orchestration setup (commit `6d6e809`): CLAUDE.md, AGENTS.md,
  ORCHESTRATION.md, this file, `.gitignore`, and `scripts/Invoke-CodexTask.ps1`
  (implemented by Codex, reviewed by Claude).
- Per-run Codex model routing: `-Tier Light|Standard|Deep|Critical` plus
  explicit `-FallbackStep`/`-FallbackReason` in the helper, routing policy in
  CLAUDE.md/ORCHESTRATION.md, executor rules in AGENTS.md. Implemented by Codex
  through the helper itself (its first real run: completed, session
  `01a276f4-107d-78a3-8c60-dd3b2b23f440`, gpt-6.3-astra/xhigh confirmed from
  the session log), then reviewed and statically parsed by Claude.
- No tests were created or run during orchestration setup.

## Current task

None. Waiting for the user's product vision and PRD.

## Decisions

- Claude orchestrates and owns commits; Codex implements and leaves changes
  uncommitted. One writer at a time.
- All output to the user and all project artifacts in English (input may be
  Russian/English/mixed).
- Automatic local commits after each reviewed unit of work. No push without user
  authorization (not granted as of this update).
- Claude picks a Codex tier before every run (tier + reason in the brief);
  access mode (`inspect`/`implement`) is chosen independently. Critical
  application changes also get a fresh Critical inspect review.
- Codex runs with an explicit sandbox and `approval_policy="never"`; the project
  is not auto-trusted in Codex.

## Blockers

None known. Only gpt-6.3-astra/xhigh is confirmed on this account; the other
tier settings are catalog-listed but unconfirmed until first use.

## Next step

Receive the product vision and PRD (Claude session at xhigh recommended), then
decompose the first implementation task and delegate it with an explicit
`-Tier`. Check `run.json` `effective` settings on the first run of each tier.
