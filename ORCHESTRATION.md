# ORCHESTRATION.md — Claude Code → Codex workflow

## Roles

- **Claude Code (orchestrator):** talks to the user, owns requirements,
  decomposition, architecture decisions, review, acceptance, and Git commits.
- **Codex CLI (executor):** implements task briefs via `codex exec`; leaves
  changes uncommitted; never delegates further. See AGENTS.md.

## Language policy (standing)

User input may be English, Russian, or mixed. All output to the user, task
briefs, Codex final messages, docs, code comments, and commit messages are in
English. Exact quoted text, logs, identifiers, and paths stay in their original
form. Every task brief states: "Respond in English."

## Per-task loop

1. Check `git status` and that no Codex run is still active.
2. Choose the tier (see "Model routing") and the access mode independently.
3. Write a focused English task brief (objective, relevant files/context,
   bounded scope, deliverable, constraints, the memory safeguards of CLAUDE.md,
   the tier with a one-sentence reason, "Respond in English"), with explicit
   acceptance requirements and exclusions that are fixed before coding begins,
   and the scope rule of the "Review rules" in CLAUDE.md, to the ignored
   `.orchestration/runs/briefs/<task>.md`. The helper copies it into the run
   directory, so the tier and reason stay with the saved brief.
4. Run the helper (below) with `-Tier` and wait for it to finish. One
   implementation writer at a time.
5. Review: `run.json` (status, exit code, `applied` vs `effective` settings),
   `stderr.log`, `last-message.md`, and — most importantly — the actual
   `git diff` / new files against the brief.
6. Critical application changes: a fresh `-Tier Critical -Mode inspect` review
   session gets the requirements and the actual diff and hunts for failure cases
   independently. It judges implementation and tests, documentation and, where
   needed, external evidence separately, and lists accepted limitations and
   optional improvements apart. What may block is defined in the "Review rules"
   in CLAUDE.md. Claude
   still inspects the changes and ensures relevant tests run before acceptance.
7. If corrections are needed, reassess (and if warranted raise) the tier, send
   concrete findings and acceptance criteria, and resume the exact recorded
   session (`-ResumeSessionId`) or start fresh. At most two substantive
   corrective attempts after the first implementation, each followed by a fresh
   review; a model or session change does not reset the count. Minor wording
   follows the "Review rules" in CLAUDE.md. Recheck affected review findings
   after corrections.
8. Accept → update PROJECT_STATE.md → automatic scoped commit (below).

## Model routing (standing policy)

Claude picks the tier before every run; the full criteria live in CLAUDE.md.

| Tier | Preferred (step 0) | Approved fallbacks, in order (`-FallbackStep` 1, 2, …) |
|---|---|---|
| Light | gpt-6.2-sol / low | gpt-6.2-sol / medium; configured default |
| Standard | gpt-6.2-sol / medium | gpt-6.2-sol / high; gpt-6.2-sol / low; configured default |
| Deep | gpt-6.3-astra / high | gpt-6.2-sol / high; gpt-6.3-astra / medium |
| Critical | gpt-6.3-astra / xhigh | gpt-6.3-astra / high; gpt-6.2-sol / xhigh; gpt-6.2-sol / high |

The table is defined once, in `$tiers` near the top of
`scripts/Invoke-CodexTask.ps1`.

- Use a fallback only for a **confirmed** unsupported combination (e.g. the CLI
  rejects the model/effort, or it is absent from `codex debug models`), skipping
  options that are also unsupported. Pass `-FallbackStep <n> -FallbackReason
  "<why>"` and report the fallback and reason to the user. Never silently
  reduce effort. Critical keeps its review requirements on any fallback; if no
  Critical option is supported, report the blocker before proceeding.
- Unknown availability → request the preferred setting on the next real task.
  No trial runs or model probes.
- Login errors, rate limits, permission denials, and interrupted runs are
  blockers, not model problems: do not cycle models, and do not relaunch until
  the prior process has stopped and partial changes have been checked.
- Omitting `-Tier` keeps the configured Codex default (`~/.codex/config.toml`,
  currently gpt-6.3-astra / xhigh). Reserve it for exceptional bootstrap cases.

Availability as of 2026-12-14 (codex-cli 0.177.3):

- gpt-6.3-astra / xhigh — **executed** on this account (bootstrap sessions,
  effort confirmed from Codex session logs).
- gpt-6.3-astra / high, medium; gpt-6.2-sol / low, medium, high, xhigh — listed
  with those efforts in the local catalog (`codex debug models`); account
  access **unconfirmed** until a real task uses them.

Claude session recommendations (not set by the helper; global preferences are
not edited): Opus 5.5 at medium for coordination, high for substantive review,
xhigh for the initial PRD, major architecture decisions, and recurring critical
failures, where supported.

## Supported invocation

Run from the repository root with PowerShell 7 (`pwsh`), one run at a time and
always in the foreground. No detached or background command is allowed, not even
one supervised run, and no other background mechanism. Meanwhile start no other
Codex run, test run or heavy check, and leave no process behind.

- Request a foreground tool timeout of 3900000 ms for every Codex implementation
  and review run. The launcher keeps its own limit of 60 minutes
  (`-TimeoutMinutes`, do not raise it). Ordinary short commands keep their normal
  timeout.
- This needs the Git-ignored `.claude/settings.local.json` with
  `BASH_MAX_TIMEOUT_MS` = `"3900000"` and `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS` =
  `"1"` under `env`. If the tool does not allow this timeout, do not start the
  run; report it.
- If a command times out, stop and report. Verify that no Codex process is still
  active before any retry.

Standard implementation:

```powershell
pwsh -NoProfile -File scripts/Invoke-CodexTask.ps1 `
    -PromptFile .orchestration/runs/briefs/csv-export.md `
    -Mode implement -Tier Standard -Label csv-export
```

Critical inspection (read-only review of a finished Critical change):

```powershell
pwsh -NoProfile -File scripts/Invoke-CodexTask.ps1 `
    -PromptFile .orchestration/runs/briefs/fill-recovery-review.md `
    -Mode inspect -Tier Critical -Label fill-recovery-review
```

- `-Mode implement` → `codex exec -C <root> --sandbox workspace-write`;
  `-Mode inspect` → `--sandbox read-only`. Both add
  `-c approval_policy="never"`, `--json`, `--output-last-message`, and read the
  brief from stdin (`-`).
- `-Tier Light|Standard|Deep|Critical` adds `--model <model>` and
  `-c model_reasoning_effort="<effort>"` from the tier table (fresh and resumed
  runs). `-FallbackStep <n>` (with mandatory `-FallbackReason`) selects an
  approved fallback; both are rejected without `-Tier`. There is no free-form
  model, effort, or extra-flag parameter.
- `-ResumeSessionId <uuid>` → `codex exec resume -c sandbox_mode="<sandbox>" …
  <uuid> -` (this CLI version's `resume` has no `-C`/`--sandbox`; the process
  working directory is the repo root). Use the exact `session_id` from a
  previous `run.json`; `--last` is not supported by design.
- `-TimeoutMinutes` (default 60), `-Label` (directory-name tag).
- Output: `.orchestration/runs/<yyyyMMdd-HHmmss>-<mode>[-label]/` containing
  `prompt.md`, `events.jsonl`, `stderr.log`, `last-message.md`, `run.json`
  (status `completed|failed|timed_out|cancelled|launch_failed`, exit code,
  session id, arguments, timing, `tier`, `requested`, `fallback_step`,
  `fallback_reason`, `applied`, and `effective` = model/effort read after the
  run from Codex's session log `<CODEX_HOME>/sessions/**/rollout-*-<id>.jsonl`;
  `confirmed=false` means the effective settings are unconfirmed). The script's exit code is Codex's exit code,
  124 for timeout, 130 for cancel, 1 for launch failure.
- `completed` only means the process exited 0. Acceptance always requires
  Claude's review of the actual diff.

## Automatic Git commits (standing policy)

Claude commits each completed, reviewed unit of work locally without asking:
inspect `git status` and the index first, stage only the task's files by path,
include the PROJECT_STATE.md/doc updates in the same commit, write a concise
English message, verify the commit and the remaining working tree, and report
the hash. Never commit `.orchestration/runs/`, credentials, or local settings;
never bypass hooks/signing, amend, or rewrite history without instruction;
never claim tests passed that were not run. Codex commits only when Claude
explicitly delegates one specific reviewed commit. No push without user
authorization.

## Known limitations

- The helper's default path (no tier, `implement`) has run once for real
  (2026-12-14, the tier-routing task: status `completed`, `run.json` written,
  session id captured). The `-Tier`, fallback, resume, `inspect`, and
  effective-settings lookup paths were added afterwards and are reviewed and
  statically parsed only, not yet exercised.
- Effective model/effort come from Codex's internal session-log format, which
  may change between CLI versions; the lookup then silently yields
  `confirmed=false`. Treat that as "unconfirmed", not as a failure.
- Cancellation and timeout paths are unexercised. If the launcher itself is
  killed abruptly (not Ctrl+C), its `finally` block may not run and the Codex
  child may keep running: check for a live `node …codex.js` process and a
  missing `run.json` before starting another writer; treat such a run as
  incomplete.
- Exit code 0 is not success: the first bootstrap run exited 0 after stopping
  on a sandbox denial without changing any file. Always read `last-message.md`.
- The project is not in Codex's trusted-project list (deliberately not
  auto-trusted). Sandboxed runs can be denied reads outside the repo (observed:
  `WindowsApps`). Briefs should keep Codex inside the repository.
- `-c` is labelled deprecated in codex-cli 0.177.3 but is the only supported
  way to set `approval_policy` for `exec` and the sandbox for `exec resume`.
- Codex loads the user-level plugins/skills from `~/.codex/config.toml`; it
  reports "Exceeded skills context budget" at startup (harmless so far).
