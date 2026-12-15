#Requires -Version 7.6
param(
    [Parameter(Mandatory = $true)]
    [string]$JsonlPath,

    [string]$DebugPath = '',

    [int]$ChildPid = 0,

    [switch]$Detailed,

    [Parameter(ValueFromPipeline = $true)]
    [AllowEmptyString()]
    [string]$Line
)

begin {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $dir = Split-Path -Parent $JsonlPath
    if ($dir -and -not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $writer = New-Object System.IO.StreamWriter($JsonlPath, $false, $utf8NoBom)
    $writer.AutoFlush = $true

    $statusPath = "$JsonlPath.status.json"
    $existingStartedAt = $null
    if (Test-Path -LiteralPath $statusPath) {
        try {
            $prev = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
            if ($prev -and $prev.started_at) {
                if ($prev.started_at -is [DateTime]) {
                    $existingStartedAt = ([DateTime]$prev.started_at).ToUniversalTime().ToString('o')
                } elseif ($prev.started_at -is [DateTimeOffset]) {
                    $existingStartedAt = ([DateTimeOffset]$prev.started_at).UtcDateTime.ToString('o')
                } else {
                    $existingStartedAt = ([DateTimeOffset]::Parse([string]$prev.started_at)).UtcDateTime.ToString('o')
                }
            }
            if ($ChildPid -le 0 -and $prev -and $prev.pid) { $ChildPid = [int]$prev.pid }
        } catch {}
    }

    $nowIso = [DateTime]::UtcNow.ToString('o')
    $statusState = [ordered]@{
        schema_version         = 2
        jsonl_path             = $JsonlPath
        debug_path             = if ($DebugPath) { $DebugPath } else { $null }
        pid                    = if ($ChildPid -gt 0) { $ChildPid } else { $null }
        wrapper_pid            = $PID
        session_id             = $null
        model                  = $null
        permission_mode        = $null
        started_at             = if ($existingStartedAt) { $existingStartedAt } else { $nowIso }
        last_event_at          = $nowIso
        last_progress_at       = $nowIso
        exited                 = $false
        exited_at              = $null
        event_count            = 0
        has_result             = $false
        is_error               = $false
        result_subtype         = $null
        num_turns              = $null
        duration_ms            = $null
        wall_duration_ms       = $null
        max_turns_reached      = $false
        prompt_ack_timeout     = $false
        cancellation_category  = $null
        permission_error       = $false
        active_tool_call       = $null
        last_tool_name         = $null
        last_error             = $null
        aborted_without_result = $false
    }

    function Save-Status([switch]$Force) {
        try {
            $json = $statusState | ConvertTo-Json -Depth 4 -Compress
            $tmp = "$statusPath.tmp.$PID"
            [System.IO.File]::WriteAllText($tmp, $json, $utf8NoBom)
            [System.IO.File]::Move($tmp, $statusPath, $true)
        } catch {
            if ($Force) {
                try {
                    [System.IO.File]::WriteAllText($statusPath, ($statusState | ConvertTo-Json -Depth 4 -Compress), $utf8NoBom)
                } catch {}
            }
        }
    }

    Save-Status
    $lastStatusFlush = [DateTime]::UtcNow

    $thinkingChunks = 0
    $thinkStart = $null
    $lastThinkLog = [DateTime]::UtcNow

    $toolCount = 0
    $toolLabels = @{}
    $stats = @{ explore = 0; edit = 0; shell = 0; other = 0; fail = 0 }

    # Aggregation buffer for consecutive read-only exploration tools
    $exploreCounts = [ordered]@{}
    $exploreDurMs = 0.0
    $exploreErrs = 0
    $lastExploreFlush = [DateTime]::UtcNow

    function Format-Truncate([string]$Text, [int]$MaxLen = 120) {
        if ([string]::IsNullOrEmpty($Text)) { return '' }
        $single = ($Text -replace "[\r\n]+", ' ').Trim()
        if ($single.Length -le $MaxLen) { return $single }
        return $single.Substring(0, $MaxLen) + '...'
    }

    function Protect-SensitiveText([string]$Text) {
        if ([string]::IsNullOrEmpty($Text)) { return '' }
        $masked = $Text -replace '(?i)([?&](?:api[_-]?key|token|key|secret|password|auth|signature)=)[^&\s"'']+', '$1***'
        $masked = $masked -replace '(?i)(Bearer\s+)[A-Za-z0-9._\-]+', '$1***'
        $masked = $masked -replace '(?i)(x-api-key["'':=\s]+)[A-Za-z0-9._\-]+', '$1***'
        return $masked
    }

    function Get-ToolMeta($ToolCallObj) {
        if ($ToolCallObj.readToolCall) {
            return @{ Kind = 'explore'; Sub = 'read'; Label = "read: $($ToolCallObj.readToolCall.args.path)" }
        }
        if ($ToolCallObj.editToolCall) {
            return @{ Kind = 'edit'; Sub = 'edit'; Label = "edit: $($ToolCallObj.editToolCall.args.path)" }
        }
        if ($ToolCallObj.writeToolCall) {
            return @{ Kind = 'edit'; Sub = 'write'; Label = "write: $($ToolCallObj.writeToolCall.args.path)" }
        }
        if ($ToolCallObj.shellToolCall) {
            return @{ Kind = 'shell'; Sub = 'shell'; Label = "shell: $(Format-Truncate $ToolCallObj.shellToolCall.args.command 110)" }
        }
        if ($ToolCallObj.function) {
            $fn = $ToolCallObj.function.name
            if ($fn -in @('exit_plan_mode', 'enter_plan_mode', 'todo_write')) {
                return @{ Kind = 'internal'; Sub = $fn; Label = $fn }
            }
            if ($fn -eq 'search_replace' -and $ToolCallObj.function.arguments -match '\.grok[/\\\\]+sessions[/\\\\]+') {
                return @{ Kind = 'internal'; Sub = $fn; Label = "$fn (session plan)" }
            }
            $kind = if ($fn -in @('list_dir', 'grep', 'glob', 'read_file', 'grep_search', 'find_by_name')) { 'explore' } else { 'other' }
            return @{ Kind = $kind; Sub = $fn; Label = "${fn}: $(Format-Truncate $ToolCallObj.function.arguments 90)" }
        }
        $prop = $ToolCallObj.PSObject.Properties.Name | Where-Object { $_ -notin @('startedAtMs', 'completedAtMs') } | Select-Object -First 1
        if ($prop) { return @{ Kind = 'other'; Sub = $prop; Label = $prop } }
        return @{ Kind = 'other'; Sub = 'unknown'; Label = 'unknown' }
    }

    function Flush-Explore([string]$Ts) {
        if ($exploreCounts.Count -eq 0) { return }
        $parts = foreach ($k in $exploreCounts.Keys) { "${k}×$($exploreCounts[$k])" }
        $dur = [math]::Round($exploreDurMs / 1000.0, 1)
        $errNote = if ($exploreErrs -gt 0) { ", err=$exploreErrs" } else { '' }
        Write-Output ("[{0}] [explore] {1} ({2}s{3})" -f $Ts, ($parts -join ', '), $dur, $errNote)
        $script:exploreCounts.Clear()
        $script:exploreDurMs = 0.0
        $script:exploreErrs = 0
        $script:lastExploreFlush = [DateTime]::UtcNow
    }
}

process {
    if ($null -eq $Line) { return }
    $lineStr = $Line.ToString()
    $writer.WriteLine($lineStr)
    if ([string]::IsNullOrWhiteSpace($lineStr)) { return }

    $statusState.event_count++
    $statusState.last_event_at = [DateTime]::UtcNow.ToString('o')

    try {
        $obj = $lineStr | ConvertFrom-Json -ErrorAction Stop
    } catch {
        if ($lineStr -match 'permission required|headless run cannot ask for approval|User cancelled') {
            $statusState.permission_error = $true
            $statusState.last_error = Format-Truncate (Protect-SensitiveText $lineStr) 200
            Save-Status
        } elseif ($lineStr -match 'prompt_ack_timeout') {
            $statusState.prompt_ack_timeout = $true
            $statusState.cancellation_category = 'prompt_ack_timeout'
            $statusState.last_error = Format-Truncate (Protect-SensitiveText $lineStr) 200
            Save-Status
        }
        Write-Output $lineStr
        return
    }

    $ts = Get-Date -Format 'HH:mm:ss'
    $type = $obj.type
    $sub = $obj.subtype

    switch ($type) {
        'system' {
            if ($sub -eq 'init') {
                $statusState.last_progress_at = [DateTime]::UtcNow.ToString('o')
                $statusState.session_id = $obj.session_id
                $statusState.model = $obj.model
                $statusState.permission_mode = $obj.permissionMode
                Save-Status
                Write-Output ("[{0}] [init] model={1} mode={2} session={3}" -f $ts, $obj.model, $obj.permissionMode, $obj.session_id)
            }
        }
        'thinking' {
            if ($sub -eq 'delta') {
                $now = [DateTime]::UtcNow
                $statusState.last_progress_at = $now.ToString('o')
                if ($thinkingChunks -eq 0) {
                    $thinkStart = $now
                    $lastThinkLog = $now
                }
                $thinkingChunks++
                $thinkInterval = if ($Detailed) { 20 } else { 60 }
                if (($now - $lastThinkLog).TotalSeconds -ge $thinkInterval) {
                    Flush-Explore $ts
                    $elapsed = [int]($now - $thinkStart).TotalSeconds
                    Write-Output ("[{0}] [thinking] {1}s ({2} chunks)..." -f $ts, $elapsed, $thinkingChunks)
                    $lastThinkLog = $now
                }
                if (($now - $lastStatusFlush).TotalSeconds -ge 15) {
                    Save-Status
                    $lastStatusFlush = $now
                }
            } elseif ($sub -eq 'completed') {
                $statusState.last_progress_at = [DateTime]::UtcNow.ToString('o')
                $elapsed = if ($thinkStart) { [math]::Round(([DateTime]::UtcNow - $thinkStart).TotalSeconds, 1) } else { 0 }
                if ($Detailed -and ($thinkingChunks -ge 8 -or $elapsed -ge 2.0)) {
                    Write-Output ("[{0}] [thinking] done ({1}s, {2} chunks)" -f $ts, $elapsed, $thinkingChunks)
                } elseif (-not $Detailed -and $elapsed -ge 10.0) {
                    Write-Output ("[{0}] [thinking] done ({1}s)" -f $ts, $elapsed)
                }
                $thinkingChunks = 0
                $thinkStart = $null
            }
        }
        'tool_call' {
            $callId = $obj.call_id
            if ($sub -eq 'started') {
                $statusState.last_progress_at = [DateTime]::UtcNow.ToString('o')
                $toolCount++
                $meta = Get-ToolMeta $obj.tool_call
                $statusState.active_tool_call = $meta.Sub
                $statusState.last_tool_name = $meta.Sub
                if ($callId) {
                    $toolLabels[$callId] = @{ Num = $toolCount; Kind = $meta.Kind; Sub = $meta.Sub; Label = $meta.Label }
                }
                if ($Detailed) {
                    Write-Output ("[{0}] [tool #{1} ->] {2}" -f $ts, $toolCount, $meta.Label)
                } elseif ($meta.Kind -eq 'shell') {
                    Flush-Explore $ts
                    Write-Output ("[{0}] [shell ->] {1}" -f $ts, ($meta.Label -replace '^shell:\s*', ''))
                }
            } elseif ($sub -eq 'completed') {
                $statusState.last_progress_at = [DateTime]::UtcNow.ToString('o')
                $statusState.active_tool_call = $null
                $meta = Get-ToolMeta $obj.tool_call
                $statusState.last_tool_name = $meta.Sub
                $info = if ($callId -and $toolLabels.ContainsKey($callId)) { $toolLabels[$callId] } else { @{ Num = $toolCount; Kind = $meta.Kind; Sub = $meta.Sub; Label = $meta.Label } }

                $durMs = 0.0
                $durStr = ''
                if ($obj.tool_call.startedAtMs -and $obj.tool_call.completedAtMs) {
                    $durMs = [double]$obj.tool_call.completedAtMs - [double]$obj.tool_call.startedAtMs
                    $durStr = " $([math]::Round($durMs / 1000.0, 2))s"
                }

                $prop = $obj.tool_call.PSObject.Properties.Name | Where-Object { $_ -notin @('startedAtMs', 'completedAtMs') } | Select-Object -First 1
                $res = if ($prop) { $obj.tool_call.$prop.result } else { $null }
                $status = if ($res -and $res.error) { 'ERR' } else { 'OK' }
                if ($res -and $res.error) {
                    $errJson = ($res.error | ConvertTo-Json -Compress -Depth 4)
                    if ($errJson -match 'User cancelled|permission required|headless run cannot ask for approval') {
                        $statusState.permission_error = $true
                    }
                    $statusState.last_error = Format-Truncate (Protect-SensitiveText $errJson) 200
                    Save-Status
                }
                $extra = ''
                if ($res -and $res.success -and $null -ne $res.success.exitCode -and $res.success.exitCode -ne 0) {
                    $status = 'FAIL'
                    $extra = " (exit=$($res.success.exitCode))"
                }

                if ($stats.ContainsKey($info.Kind)) { $stats[$info.Kind]++ } else { $stats['other']++ }
                if ($status -ne 'OK') { $stats['fail']++ }

                if ($Detailed) {
                    Write-Output ("[{0}] [tool #{1} {2}{3}] {4}{5}" -f $ts, $info.Num, $status, $durStr, $info.Label, $extra)
                } elseif ($info.Kind -eq 'internal') {
                    # Suppress Grok internal plan-mode / session-scratch tool noise in compact view
                    if ($status -ne 'OK') {
                        Write-Output ("[{0}] [internal {1}{2}] {3}{4}" -f $ts, $status, $durStr, $info.Label, $extra)
                    }
                } elseif ($info.Kind -eq 'explore') {
                    $subName = $info.Sub
                    if (-not $exploreCounts.Contains($subName)) { $exploreCounts[$subName] = 0 }
                    $exploreCounts[$subName]++
                    $exploreDurMs += $durMs
                    if ($status -ne 'OK') {
                        $exploreErrs++
                        Write-Output ("[{0}] [{1} {2}{3}] {4}" -f $ts, $subName, $status, $durStr, $info.Label)
                    } elseif (([DateTime]::UtcNow - $lastExploreFlush).TotalSeconds -ge 45) {
                        Flush-Explore $ts
                    }
                } else {
                    Flush-Explore $ts
                    Write-Output ("[{0}] [{1} {2}{3}] {4}{5}" -f $ts, $info.Kind, $status, $durStr, ($info.Label -replace "^$($info.Kind):\s*", ''), $extra)
                }
            }
        }
        'assistant' {
            if ($sub -ne 'delta' -and -not $obj.PSObject.Properties['timestamp_ms'] -and $obj.message -and $obj.message.content) {
                $statusState.last_progress_at = [DateTime]::UtcNow.ToString('o')
                Flush-Explore $ts
                $text = ($obj.message.content | Where-Object { $_.type -eq 'text' } | ForEach-Object { $_.text }) -join ''
                if ($text) {
                    $limit = if ($Detailed) { 300 } else { 180 }
                    Write-Output ("[{0}] [assistant] {1}" -f $ts, (Format-Truncate $text $limit))
                }
            }
        }
        'result' {
            Flush-Explore $ts
            $statusState.last_progress_at = [DateTime]::UtcNow.ToString('o')
            $statusState.active_tool_call = $null
            $statusState.has_result = $true
            $statusState.is_error = [bool]$obj.is_error
            $statusState.result_subtype = $obj.subtype
            $statusState.num_turns = $obj.num_turns
            $statusState.duration_ms = $obj.duration_ms
            if ($obj.subtype -match 'max_turns' -or ($obj.is_error -eq $true -and $obj.result -and $obj.result -match 'max.?turns')) {
                $statusState.max_turns_reached = $true
                $statusState.cancellation_category = 'max_turns_reached'
            }
            Save-Status -Force

            $dur = if ($obj.duration_ms) { "$([math]::Round($obj.duration_ms / 1000.0, 1))s" } else { '?' }
            $status = if ($obj.is_error) { 'ERROR' } else { 'OK' }
            $usageStr = ''
            if ($obj.usage) {
                $usageStr = " | tokens(in=$($obj.usage.inputTokens), out=$($obj.usage.outputTokens), reason=$($obj.usage.reasoningTokens))"
            }
            $breakdown = "explore=$($stats.explore), edit=$($stats.edit), shell=$($stats.shell), fail=$($stats.fail)"
            Write-Output ("[{0}] [result] {1} | {2} | {3}{4}" -f $ts, $status, $dur, $breakdown, $usageStr)
        }
    }
}

end {
    $nowEnd = [DateTime]::UtcNow
    $statusState.exited = $true
    $statusState.exited_at = $nowEnd.ToString('o')
    $statusState.active_tool_call = $null
    try {
        $startDt = [DateTimeOffset]::Parse($statusState.started_at)
        $statusState.wall_duration_ms = [int][math]::Max(0, [math]::Round(($nowEnd - $startDt.UtcDateTime).TotalMilliseconds))
    } catch {}

    # 无 result 事件时，回扫 debug 日志尾部识别取消终态（max_turns_reached / prompt_ack_timeout）
    if (-not [bool]$statusState.has_result) {
        $resolvedDebug = if ($DebugPath) { $DebugPath } elseif ($JsonlPath -match '\.jsonl$') { $JsonlPath -replace '\.jsonl$', '.debug.log' } else { '' }
        if ($resolvedDebug -and (Test-Path -LiteralPath $resolvedDebug)) {
            try {
                $debugTail = (Get-Content -LiteralPath $resolvedDebug -Tail 120 -ErrorAction SilentlyContinue) -join "`n"
                if ($debugTail -match 'cancellationCategory\s*=\s*max_turns_reached' -or $debugTail -match 'max_turns_reached') {
                    $statusState.max_turns_reached = $true
                    $statusState.cancellation_category = 'max_turns_reached'
                } elseif ($debugTail -match 'prompt_ack_timeout') {
                    $statusState.prompt_ack_timeout = $true
                    $statusState.cancellation_category = 'prompt_ack_timeout'
                    if (-not $statusState.last_error) {
                        $statusState.last_error = 'prompt_ack_timeout: the agent did not acknowledge the prompt within 120s'
                    }
                }
            } catch {}
        }
    }

    $statusState.aborted_without_result = (-not [bool]$statusState.has_result -and -not [bool]$statusState.max_turns_reached -and -not [bool]$statusState.prompt_ack_timeout)
    Save-Status -Force

    if ($writer) {
        $writer.Dispose()
    }
}
