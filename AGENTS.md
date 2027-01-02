# AGENTS.md — ASEKE BTC Lab (shared instructions)

This file is read by both Claude Code (orchestrator) and Codex CLI (executor).
Sections are labelled by role. An instruction labelled for one role does not
apply to the other.

## Shared project constraints (all agents)

- Repository: https://github.com/mirsakiyev/btc-trade-lab (branch `main`).
- The owner supplied the PRD privately; it is not in this public repository. The
  current version is v0.3, which replaces v0.2. The design review is complete. Implement only tasks the owner has explicitly
  approved; the approved task's specification lives in `docs/` (currently
  `docs/ledger-a1.md`). Do not invent product architecture, trading
  strategies, trading logic, databases, deployment services, or placeholder
  specifications beyond an approved task.
- The repository is public. Never commit the PRD, review prompts, Pine
  sources or dependencies, vendor or exchange data, exports, machine details,
  or local paths outside the repository.
- Stay inside this repository. Do not touch other ASEKE projects, exchange
  accounts, credentials, scheduled tasks, Windows services, or production
  controls.
- Never print, copy, or commit credentials, auth files, tokens, or private
  local settings. `.orchestration/runs/` is local run data and is never
  committed.
- Do not push, force-push, deploy, or change GitHub settings unless the user
  has explicitly authorized it.
- Current state and next step live in `PROJECT_STATE.md`. Workflow details live
  in `ORCHESTRATION.md`.

### Communication language (standing policy)

- The user may write in English, Russian, or a mix. Understand all of it; never
  ask the user to translate.
- Every response, report, question, summary, review finding, and handoff is
  written in **English**, regardless of the input language. Switch language only
  when the user explicitly requests it for a specific response or deliverable.
- Code comments, documentation, task briefs, and commit messages are in English.
- Preserve exact user text, quoted source material, raw logs, identifiers, and
  file paths in their original form when fidelity matters; explain them in
  English instead of translating literal data.

### Git commits (standing policy)

- Claude (the orchestrator) owns Git staging and commits. Normal commits are
  made automatically by Claude after it reviews a completed, coherent unit of
  work. The user only rarely commits manually.
- Only one agent stages or commits at a time. Never stage or commit while
  another agent's run may be writing to the repository.
- Commits are local. Pushing requires separate user authorization.

## Codex executor section

**Applies only when you are Codex running as the implementation executor
(launched via `codex exec`). Claude Code ignores this section and remains the
orchestrator.**

- Implement exactly the task brief you were given. Keep scope bounded; do not
  add speculative infrastructure or unrelated refactors.
- Do **not** run `git add`, `git commit`, `git stash`, `git reset`, `git
  checkout -- <path>`, or any history-rewriting command. Leave your changes
  uncommitted in the working tree for Claude's review. The only exception is a
  task brief in which Claude explicitly delegates one specific, already-reviewed
  commit.
- Do not launch other Codex or Claude processes. No recursive delegation.
- Do not widen your own permissions, change sandbox or approval settings, trust
  projects, or enable MCP servers/plugins to get past a failure. If an action is
  denied or blocked, stop and report the blocker in your final message.
- Model and reasoning effort are chosen by Claude per run (tier stated in the
  brief) and set by the launcher. Do not change them yourself or try other
  models; if the selected model or effort is unavailable, stop and report it.
- In a Critical inspect review, work read-only, derive failure cases
  independently from the requirements and the actual diff, and report concrete
  findings with evidence rather than restating the implementer's claims.
- Only create or run tests when the task brief asks for them.
- Your final message must be in English and state: files changed, what was
  done, anything not done or uncertain, and any blocker. Do not claim
  verification you did not perform.
