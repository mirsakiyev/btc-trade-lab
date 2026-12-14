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
2. Write a focused English task brief (objective, relevant files/context,
   bounded scope, deliverable, acceptance criteria, constraints, "Respond in
   English") to the ignored `.orchestration/runs/briefs/<task>.md`.
   The helper copies it into the run directory.
3. Run the helper (below) and wait for it to finish. One implementation writer
   at a time.
4. Review: `run.json` status/exit code, `stderr.log`, `last-message.md`, and —
   most importantly — the actual `git diff` / new files against the brief.
5. If corrections are needed, write a findings brief and resume the same
   session by its exact recorded id (`-ResumeSessionId`), or start fresh. At
   most two corrective attempts, then report to the user.
6. Accept → update PROJECT_STATE.md → automatic scoped commit (below).

## Supported invocation

Run from the repository root with PowerShell 7 (`pwsh`). Long runs: start
the command in the background and wait for completion; do not start a second
implementation run meanwhile.

```powershell
pwsh -NoProfile -File scripts/Invoke-CodexTask.ps1 `
    -PromptFile .orchestration/runs/briefs/<task>.md -Mode implement -Label <task>
```

- `-Mode implement` → `codex exec -C <root> --sandbox workspace-write`;
  `-Mode inspect` → `--sandbox read-only`. Both add
  `-c approval_policy="never"`, `--json`, `--output-last-message`, and read the
  brief from stdin (`-`).
- `-ResumeSessionId <uuid>` → `codex exec resume -c sandbox_mode="<sandbox>" …
  <uuid> -` (this CLI version's `resume` has no `-C`/`--sandbox`; the process
  working directory is the repo root). Use the exact `session_id` from a
  previous `run.json`; `--last` is not supported by design.
- `-TimeoutMinutes` (default 60), `-Label` (directory-name tag).
- Output: `.orchestration/runs/<yyyyMMdd-HHmmss>-<mode>[-label]/` containing
  `prompt.md`, `events.jsonl`, `stderr.log`, `last-message.md`, `run.json`
  (status `completed|failed|timed_out|cancelled|launch_failed`, exit code,
  session id, arguments, timing). The script's exit code is Codex's exit code,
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

- `scripts/Invoke-CodexTask.ps1` was written by Codex and reviewed and
  statically parsed by Claude; it had not been executed as of the initial
  commit. Its first real use is its first exercise — inspect `run.json` and logs
  closely then.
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
