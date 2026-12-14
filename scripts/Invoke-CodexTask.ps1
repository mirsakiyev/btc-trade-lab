#Requires -Version 7

<#
.SYNOPSIS
Runs one Codex task and records its output under .orchestration/runs for review.
.PARAMETER PromptFile
Path to the UTF-8 task brief. Relative paths use the caller's current directory.
.PARAMETER Mode
Use implement for workspace writes or inspect for read-only access.
.PARAMETER Tier
Select Light, Standard, Deep, or Critical for this run. Omit to use the
configured model and reasoning effort. Only Mode controls sandbox access.
.PARAMETER FallbackStep
Zero-based choice within the selected tier. Defaults to the preferred setting
(0). Higher indices select approved fallbacks explicitly. No automatic retries.
.PARAMETER FallbackReason
Explain why a fallback is needed. Required only for a positive FallbackStep
and rejected otherwise.
.PARAMETER ResumeSessionId
Exact UUID of a previous Codex session to resume.
.PARAMETER TimeoutMinutes
Maximum run time in minutes. Defaults to 60.
.PARAMETER Label
Optional short description to include in the run directory name.
.EXAMPLE
./scripts/Invoke-CodexTask.ps1 -PromptFile './briefs/Review changes.md' -Mode inspect -Tier Critical -Label review
.EXAMPLE
./scripts/Invoke-CodexTask.ps1 -PromptFile './briefs/Implement changes.md' -Mode implement -Tier Standard
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Mandatory)][ValidateNotNullOrEmpty()][string]$PromptFile,
    [Parameter(Mandatory)][ValidateSet('implement', 'inspect')][string]$Mode,
    [ValidateSet('Light','Standard','Deep','Critical')][string]$Tier,
    [int]$FallbackStep = 0,
    [string]$FallbackReason,
    [ValidatePattern('\A[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\z')]
    [string]$ResumeSessionId,
    [ValidateRange(1, 2147483647)][int]$TimeoutMinutes = 60,
    [string]$Label
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$start = [DateTimeOffset]::Now
$clock = [Diagnostics.Stopwatch]::StartNew()
$timeout = [TimeSpan]::FromMinutes($TimeoutMinutes)
$Mode = $Mode.ToLowerInvariant()
$sandbox = if ($Mode -eq 'implement') { 'workspace-write' } else { 'read-only' }

# Index 0 is preferred. Later entries are approved fallbacks in order.
# A null setting leaves the corresponding Codex default in effect.
$configuredDefault = [ordered]@{ model = $null; effort = $null }
$tiers = [ordered]@{
    Light = @(
        [ordered]@{ model = 'gpt-6.2-sol'; effort = 'low' }
        [ordered]@{ model = 'gpt-6.2-sol'; effort = 'medium' }
        $configuredDefault
    )
    Standard = @(
        [ordered]@{ model = 'gpt-6.2-sol'; effort = 'medium' }
        [ordered]@{ model = 'gpt-6.2-sol'; effort = 'high' }
        [ordered]@{ model = 'gpt-6.2-sol'; effort = 'low' }
        $configuredDefault
    )
    Deep = @(
        [ordered]@{ model = 'gpt-6.3-astra'; effort = 'high' }
        [ordered]@{ model = 'gpt-6.2-sol'; effort = 'high' }
        [ordered]@{ model = 'gpt-6.3-astra'; effort = 'medium' }
    )
    Critical = @(
        [ordered]@{ model = 'gpt-6.3-astra'; effort = 'xhigh' }
        [ordered]@{ model = 'gpt-6.3-astra'; effort = 'high' }
        [ordered]@{ model = 'gpt-6.2-sol'; effort = 'xhigh' }
        [ordered]@{ model = 'gpt-6.2-sol'; effort = 'high' }
    )
}

$requested = $null
$applied = $configuredDefault
if ($Tier) {
    $options = $tiers[$Tier]
    if ($FallbackStep -lt 0 -or $FallbackStep -ge $options.Count) {
        throw "For tier $Tier, -FallbackStep must be between 0 and $($options.Count - 1)."
    }
    $requested = $options[0]
    $applied = $options[$FallbackStep]
} elseif ($PSBoundParameters.ContainsKey('FallbackStep') -or $PSBoundParameters.ContainsKey('FallbackReason')) {
    throw '-FallbackStep and -FallbackReason require -Tier.'
}
if ($FallbackStep -gt 0) {
    if ([string]::IsNullOrWhiteSpace($FallbackReason)) {
        throw 'A non-empty -FallbackReason is required when -FallbackStep is greater than 0.'
    }
} elseif ($PSBoundParameters.ContainsKey('FallbackReason')) {
    throw '-FallbackReason is only valid when -FallbackStep is greater than 0.'
}

$name = $start.ToString('yyyyMMdd-HHmmss') + "-$Mode"
$tag = ($Label -replace '[^\p{L}\p{Nd}_-]+', '-').Trim([char[]]'-_')
if ($tag) { $name += '-' + $tag.Substring(0, [Math]::Min(48, $tag.Length)) }
$base = Join-Path $root ".orchestration/runs/$name"
for ($n = 0; ; $n++) {
    $dir = if ($n) { "$base-$n" } else { $base }
    if (Test-Path -LiteralPath $dir) { continue }
    [void][IO.Directory]::CreateDirectory($dir)
    $eventsPath = Join-Path $dir 'events.jsonl'
    try {
        # CreateNew also handles two callers choosing the same name concurrently.
        $stdout = [IO.FileStream]::new($eventsPath, 'CreateNew', 'Write', 'Read', 1, $true)
        break
    } catch [IO.IOException] {
        if (![IO.File]::Exists($eventsPath)) { throw }
    }
}

$lastMessage = Join-Path $dir 'last-message.md'
$run = [ordered]@{
    mode = $Mode
    sandbox = $sandbox
    tier = $PSBoundParameters['Tier']
    requested = $requested
    fallback_step = $FallbackStep
    fallback_reason = $PSBoundParameters['FallbackReason']
    applied = $applied
    effective = [ordered]@{ model = $null; effort = $null; source = $null; confirmed = $false }
    resume_session_id = $ResumeSessionId
    prompt_file = $PromptFile
    started_at = $start.ToString('o')
    ended_at = $null
    duration_seconds = $null
    executable = $null
    arguments = @()
    codex_version = $null
    exit_code = $null
    status = 'cancelled'  # Pipeline stops can jump directly to finally.
    session_id = $null
    error = $null
}

# Both pipes drain independently to disk. Tail the log for progress so a slow
# console or malformed event cannot hold up the child or alter the raw logs.
$tail = @{ pending = '' }
function Show-CodexEvents([switch]$Final) {
    $chunk = $reader.ReadToEnd()
    if (!$chunk -and !$Final) { return }
    $lines = ($tail.pending + $chunk) -split "`n"
    $count = $lines.Length
    if (!$Final) {
        $count--
        $tail.pending = $lines[$count]
    }
    for ($i = 0; $i -lt $count; $i++) {
        if (!$lines[$i].Trim()) { continue }
        try { $eventData = ConvertFrom-Json -InputObject $lines[$i] -AsHashtable }
        catch { continue }
        if ($eventData -isnot [Collections.IDictionary] -or !$eventData['type']) { continue }

        $type = $eventData.type
        if (!$run.session_id) {
            $id = $eventData['thread_id']
            if (!$id) { $id = $eventData['session_id'] }
            if (!$id -and $type -in 'thread.started', 'session.started') { $id = $eventData['id'] }
            if ($id -is [string] -and $id) { $run.session_id = $id }
        }
        $item = $eventData['item']
        $summary = "$type"
        if ($item -is [Collections.IDictionary] -and $item['type']) {
            $summary += " $($item.type)"
            if ($item.type -eq 'agent_message') { $summary += " $($item['text'])" }
            if ($item.type -eq 'command_execution') { $summary += " $($item['command'])" }
        }
        $summary = $summary -replace '[\s\p{Cc}]+', ' '
        if ($summary.Length -gt 200) { $summary = $summary.Substring(0, 197) + '...' }
        Write-Host $summary
    }
}

# Use .NET directly so a stopped pipeline need not run any lookup or JSON cmdlets.
function Set-EffectiveSettings {
    $sessionId = $run.session_id
    if (!$sessionId) { $sessionId = $run.resume_session_id }
    if (!$sessionId) { return }

    # Only a UUID may enter the file pattern. A resumed session can be years old.
    $id = [guid]::ParseExact($sessionId, 'D')
    $codexHome = $env:CODEX_HOME
    if (!$codexHome) { $codexHome = [IO.Path]::Combine($HOME, '.codex') }
    $sessions = [IO.Path]::Combine($codexHome, 'sessions')
    $search = [IO.EnumerationOptions]::new()
    $search.RecurseSubdirectories = $true
    $search.AttributesToSkip = [IO.FileAttributes]::ReparsePoint
    $lastContext = $null
    foreach ($path in [IO.Directory]::EnumerateFiles($sessions, "rollout-*-$id.jsonl", $search)) {
        # Filter while streaming and deserialize only the last turn context.
        foreach ($line in [IO.File]::ReadLines($path)) {
            if ($line -cmatch '"type"\s*:\s*"turn_context"') { $lastContext = $line }
        }
        break
    }
    if (!$lastContext) { return }

    $document = [Text.Json.JsonDocument]::Parse($lastContext)
    try {
        if ($document.RootElement.GetProperty('type').GetString() -cne 'turn_context') { return }
        $payload = $document.RootElement.GetProperty('payload')
        $model = $payload.GetProperty('model').GetString()
        $effort = $payload.GetProperty('effort').GetString()
        if ($model -and $effort) {
            $run.effective = [ordered]@{
                model = $model
                effort = $effort
                source = 'codex-session-log'
                confirmed = $true
            }
        }
    } finally { $document.Dispose() }
}

$process = [Diagnostics.Process]::new()
$launched = $false
$reader = $stderr = $null
[Threading.Tasks.Task[]]$drains = @()
try {
    $stderr = [IO.FileStream]::new((Join-Path $dir 'stderr.log'), 'CreateNew', 'Write', 'Read', 1, $true)
    $stream = [IO.File]::Open($eventsPath, 'Open', 'Read', 'ReadWrite')
    $reader = [IO.StreamReader]::new($stream, [Text.Encoding]::UTF8)
    $run.prompt_file = Convert-Path -LiteralPath $PromptFile
    $promptText = [IO.File]::ReadAllText($run.prompt_file, $utf8)
    [IO.File]::WriteAllText((Join-Path $dir 'prompt.md'), $promptText, $utf8)

    $codex = Get-Command -Name codex -CommandType Application, ExternalScript | Select-Object -First 1
    $run.executable = $codex.Path
    if ([IO.Path]::GetExtension($codex.Path) -ne '.exe') {
        $shim = Split-Path -Parent $codex.Path
        $package = Join-Path $shim 'node_modules/@openai/codex'
        $cli = Join-Path $package 'bin/codex.js'
        if (![IO.File]::Exists($cli)) { throw "Codex entry point missing at $cli" }
        $run.executable = Join-Path $shim 'node.exe'
        if (![IO.File]::Exists($run.executable)) {
            $run.executable = (Get-Command -Name node.exe -CommandType Application | Select-Object -First 1).Path
        }
        $run.arguments += $cli
        try {
            $manifest = [IO.File]::ReadAllText((Join-Path $package 'package.json'))
            $run.codex_version = (ConvertFrom-Json -InputObject $manifest).version
        } catch { } # Version information is optional.
    }

    $run.arguments += 'exec'
    if ($ResumeSessionId) {
        $run.arguments += 'resume', '-c', ('sandbox_mode="' + $sandbox + '"')
    } else {
        $run.arguments += '-C', $root, '--sandbox', $sandbox, '--color', 'never'
    }
    if ($applied.model) { $run.arguments += '--model', $applied.model }
    if ($applied.effort) { $run.arguments += '-c', ('model_reasoning_effort="' + $applied.effort + '"') }
    $run.arguments += '-c', 'approval_policy="never"', '--json', '--output-last-message', $lastMessage
    if ($ResumeSessionId) { $run.arguments += $ResumeSessionId }
    $run.arguments += '-'

    $info = $process.StartInfo
    $info.FileName = $run.executable
    $info.WorkingDirectory = $root
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $info.RedirectStandardOutput = $info.RedirectStandardError = $true
    $info.StandardInputEncoding = $info.StandardOutputEncoding = $info.StandardErrorEncoding = $utf8
    foreach ($argument in $run.arguments) { [void]$info.ArgumentList.Add($argument) }

    $tierLabel = if ($Tier) { $Tier } else { 'none' }
    $selection = if ($applied.model) { "$($applied.model)/$($applied.effort)" } else { 'configured default' }
    [Console]::Error.WriteLine("Tier=$tierLabel FallbackStep=$FallbackStep Model/Effort=$selection Mode=$Mode Sandbox=$sandbox")
    $launched = $process.Start()
    if (!$launched) { throw 'Codex did not start.' }
    $drains += $process.StandardOutput.BaseStream.CopyToAsync($stdout)
    $drains += $process.StandardError.BaseStream.CopyToAsync($stderr)
    $writing = $process.StandardInput.WriteAsync($promptText)
    while ($true) {
        if ($writing -and $writing.IsCompleted) {
            try { [void]$writing.GetAwaiter().GetResult() }
            finally { $process.StandardInput.Close() }
            $writing = $null
        }
        foreach ($task in $drains) {
            if ($task.IsFaulted) { throw $task.Exception }
        }
        if (!$writing -and $process.HasExited -and $drains[0].IsCompleted -and $drains[1].IsCompleted) {
            $run.status = if ($process.ExitCode -eq 0) { 'completed' } else { 'failed' }
            break
        }
        if ($clock.Elapsed -ge $timeout) {
            $run.status = 'timed_out'
            break
        }
        Show-CodexEvents
        Start-Sleep -Milliseconds 100
    }
} catch [System.Management.Automation.PipelineStoppedException] {
    $run.status = 'cancelled'
} catch {
    $run.status = if ($launched) { 'failed' } else { 'launch_failed' }
    $run.error = $_.Exception.Message
} finally {
    try {
        if ($launched -and !$process.HasExited) {
            $process.Kill($true)
            if (!$process.WaitForExit(5000)) { throw 'Process did not exit after termination.' }
        }
    } catch {
        $run.error = "$($run.error) $($_.Exception.Message)".Trim()
    }
    try {
        if ($drains.Count -and ![Threading.Tasks.Task]::WaitAll($drains, 5000)) {
            throw 'Output streams did not close after termination.'
        }
    } catch {
        $run.error = "$($run.error) $($_.Exception.Message)".Trim()
    }
    try {
        if ($launched -and $process.HasExited) { $run.exit_code = $process.ExitCode }
        if ($reader) { Show-CodexEvents -Final }
    } catch {
        $run.error = "$($run.error) $($_.Exception.Message)".Trim()
    } finally {
        $run.ended_at = [DateTimeOffset]::Now.ToString('o')
        $run.duration_seconds = [Math]::Round($clock.Elapsed.TotalSeconds, 3)
        $run.launcher_exit_code = switch ($run.status) {
            'timed_out' { 124 }
            'cancelled' { 130 }
            'completed' { 0 }
            default { if ($run.exit_code) { $run.exit_code } else { 1 } }
        }
        try {
            if ($launched -and $process.HasExited) { Set-EffectiveSettings }
        } catch { } # Missing or unreadable session metadata must never change the run outcome.
        $json = ConvertTo-Json -InputObject $run -Depth 4
        [IO.File]::WriteAllText((Join-Path $dir 'run.json'), $json, $utf8)
        if ($reader) { $reader.Dispose() }
        $stdout.Dispose()
        if ($stderr) { $stderr.Dispose() }
        $process.Dispose()
    }

    $result = [pscustomobject]@{
        Status = $run.status
        ExitCode = $run.exit_code
        LauncherExitCode = $run.launcher_exit_code
        SessionId = $run.session_id
        EffectiveModel = $run.effective.model
        EffectiveEffort = $run.effective.effort
        EffectiveConfirmed = $run.effective.confirmed
        RunDirectory = $dir
        LastMessagePath = $lastMessage
    }
    $notice = if ($run.status -eq 'completed') { 'Run finished. Review the result.' } else { 'Run incomplete. Review the logs.' }
    [Console]::Error.WriteLine("$notice Status=$($run.status) ExitCode=$($run.exit_code) LauncherExitCode=$($run.launcher_exit_code) SessionId=$($run.session_id)")
    [Console]::Error.WriteLine("EffectiveModel=$($result.EffectiveModel) EffectiveEffort=$($result.EffectiveEffort) EffectiveConfirmed=$($result.EffectiveConfirmed)")
    [Console]::Error.WriteLine("RunDirectory=$dir`nLastMessagePath=$lastMessage")
    if ($run.error) { [Console]::Error.WriteLine($run.error) }
    # A stopped pipeline may never reach statements following the finally block.
    $result
    exit $run.launcher_exit_code
}
