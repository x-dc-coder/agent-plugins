#Requires -Version 7.6
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Dir,

    [Parameter(Mandatory = $true)]
    [string[]]$Names,

    [int]$StallSeconds = 180,

    [switch]$Json
)

$ErrorActionPreference = 'Stop'

# 兼容逗号分隔或数组传参
$nameList = @(
    foreach ($n in $Names) {
        $n -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne '' }
    }
)

$nowUtc = [DateTime]::UtcNow
$rows = @()

foreach ($name in $nameList) {
    $jsonlPath = Join-Path $Dir "$name.jsonl"
    $debugPath = Join-Path $Dir "$name.debug.log"
    $statusPath = "$jsonlPath.status.json"

    $jsonlItem = if (Test-Path -LiteralPath $jsonlPath) { Get-Item -LiteralPath $jsonlPath } else { $null }
    $debugItem = if (Test-Path -LiteralPath $debugPath) { Get-Item -LiteralPath $debugPath } else { $null }

    $jsonlBytes = if ($jsonlItem) { $jsonlItem.Length } else { 0 }
    $debugBytes = if ($debugItem) { $debugItem.Length } else { 0 }

    $latestWriteUtc = $null
    if ($jsonlItem -and $debugItem) {
        $latestWriteUtc = if ($jsonlItem.LastWriteTimeUtc -gt $debugItem.LastWriteTimeUtc) { $jsonlItem.LastWriteTimeUtc } else { $debugItem.LastWriteTimeUtc }
    } elseif ($jsonlItem) {
        $latestWriteUtc = $jsonlItem.LastWriteTimeUtc
    } elseif ($debugItem) {
        $latestWriteUtc = $debugItem.LastWriteTimeUtc
    }

    $idleSec = if ($latestWriteUtc) { [int][math]::Floor(($nowUtc - $latestWriteUtc).TotalSeconds) } else { -1 }

    $st = $null
    if (Test-Path -LiteralPath $statusPath) {
        try {
            $st = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
        } catch {}
    }

    $sessionId = if ($st) { $st.session_id } else { $null }
    $exited = if ($st) { [bool]$st.exited } else { $false }
    $hasResult = if ($st) { [bool]$st.has_result } else { $false }
    $isError = if ($st) { [bool]$st.is_error } else { $false }
    $maxTurns = if ($st) { [bool]$st.max_turns_reached } else { $false }
    $ackTimeout = if ($st -and $st.PSObject.Properties['prompt_ack_timeout']) { [bool]$st.prompt_ack_timeout } else { $false }
    $permError = if ($st) { [bool]$st.permission_error } else { $false }
    $numTurns = if ($st) { $st.num_turns } else { $null }
    $lastError = if ($st) { $st.last_error } else { $null }
    $childPid = if ($st -and $st.PSObject.Properties['pid'] -and $st.pid) { [int]$st.pid } else { 0 }
    $wrapperPid = if ($st -and $st.PSObject.Properties['wrapper_pid'] -and $st.wrapper_pid) { [int]$st.wrapper_pid } else { 0 }

    # 进程级存活校验（优先 child pid，其次 wrapper pid）
    $pidAlive = $null
    $probePid = if ($childPid -gt 0) { $childPid } elseif ($wrapperPid -gt 0) { $wrapperPid } else { 0 }
    if ($probePid -gt 0) {
        $procObj = Get-Process -Id $probePid -ErrorAction SilentlyContinue
        $pidAlive = ($null -ne $procObj)
    }

    # 有效进展时间：优先使用 last_progress_at，避免 debug 背景重试日志掩盖停滞
    $progressUtc = $null
    if ($st -and $st.PSObject.Properties['last_progress_at'] -and $st.last_progress_at) {
        try {
            $rawProg = $st.last_progress_at
            if ($rawProg -is [DateTime]) {
                $progressUtc = ([DateTime]$rawProg).ToUniversalTime()
            } elseif ($rawProg -is [DateTimeOffset]) {
                $progressUtc = ([DateTimeOffset]$rawProg).UtcDateTime
            } else {
                $progressUtc = [DateTimeOffset]::Parse([string]$rawProg).UtcDateTime
            }
        } catch {}
    }
    if ($progressUtc) {
        $idleSec = [int][math]::Max(0, [math]::Floor(($nowUtc - $progressUtc).TotalSeconds))
    }

    # 若记录了进程 PID 且进程已退出但 status 尚未标记 exited（如 tee 异常中断），视为已退出
    if (-not $exited -and $pidAlive -eq $false) {
        $exited = $true
    }

    # 无 result 事件或尚未标记取消终态时，回扫 debug 日志尾部兜底识别
    if (-not $hasResult -and -not $maxTurns -and -not $ackTimeout -and $debugItem -and $debugBytes -gt 0) {
        try {
            $debugTail = (Get-Content -LiteralPath $debugPath -Tail 120 -ErrorAction SilentlyContinue) -join "`n"
            if ($debugTail -match 'cancellationCategory\s*=\s*max_turns_reached' -or $debugTail -match 'max_turns_reached') {
                $maxTurns = $true
            } elseif ($debugTail -match 'prompt_ack_timeout') {
                $ackTimeout = $true
                if (-not $lastError) {
                    $lastError = 'prompt_ack_timeout: the agent did not acknowledge the prompt within 120s'
                }
            }
        } catch {}
    }

    # 兜底：若无 status.json 但有 jsonl（兼容旧任务）
    if (-not $st -and $jsonlItem -and $jsonlBytes -gt 0) {
        $resMatch = Select-String -LiteralPath $jsonlPath -Pattern '"type":"result"' | Select-Object -Last 1
        if ($resMatch) {
            try {
                $resObj = $resMatch.Line | ConvertFrom-Json
                $hasResult = $true
                $isError = [bool]$resObj.is_error
                $sessionId = $resObj.session_id
                $numTurns = $resObj.num_turns
                if ($resObj.subtype -match 'max_turns' -or ($resObj.is_error -eq $true -and $resObj.result -and $resObj.result -match 'max.?turns')) {
                    $maxTurns = $true
                }
            } catch {}
        } else {
            $tail = (Get-Content -LiteralPath $jsonlPath -Tail 5) -join "`n"
            if ($tail -match 'User cancelled|permission required|headless run cannot ask for approval') {
                $permError = $true
            }
        }
    }

    $state = 'RUNNING'
    if ($maxTurns) {
        $state = 'MAX_TURNS_REACHED'
    } elseif ($ackTimeout) {
        $state = 'PROMPT_ACK_TIMEOUT'
    } elseif ($hasResult -and ($exited -or $pidAlive -ne $true)) {
        if (-not $isError) {
            $state = 'DONE_OK'
        } else {
            $state = 'DONE_ERR'
        }
    } elseif ($exited) {
        $state = 'ABORTED_NO_RESULT'
    } elseif ($idleSec -eq -1 -and -not $st) {
        $state = 'MISSING'
    } elseif ($jsonlBytes -eq 0 -and $debugBytes -eq 0) {
        if ($idleSec -ge $StallSeconds) {
            $state = 'STALLED'
        } else {
            $state = 'STARTING'
        }
    } elseif ($idleSec -ge $StallSeconds) {
        $state = 'STALLED'
    }

    $rows += [PSCustomObject]@{
        Name       = $name
        State      = $state
        IdleSec    = $idleSec
        PermErr    = $permError
        NumTurns   = $numTurns
        SessionId  = $sessionId
        JsonlKB    = [math]::Round($jsonlBytes / 1KB, 1)
        DebugKB    = [math]::Round($debugBytes / 1KB, 1)
        LastError  = $lastError
    }
}

if ($Json) {
    $rows | ConvertTo-Json -Depth 4
    exit 0
}

$rows | Format-Table Name, State, IdleSec, PermErr, NumTurns, JsonlKB, DebugKB, SessionId -AutoSize | Out-String -Width 240 | Write-Output

$counts = @{
    Total      = $rows.Count
    Running    = @($rows | Where-Object { $_.State -in @('RUNNING', 'STARTING') }).Count
    DoneOK     = @($rows | Where-Object { $_.State -eq 'DONE_OK' }).Count
    DoneERR    = @($rows | Where-Object { $_.State -eq 'DONE_ERR' }).Count
    MaxTurns   = @($rows | Where-Object { $_.State -eq 'MAX_TURNS_REACHED' }).Count
    AckTimeout = @($rows | Where-Object { $_.State -eq 'PROMPT_ACK_TIMEOUT' }).Count
    Aborted    = @($rows | Where-Object { $_.State -eq 'ABORTED_NO_RESULT' }).Count
    Stalled    = @($rows | Where-Object { $_.State -eq 'STALLED' }).Count
    Missing    = @($rows | Where-Object { $_.State -eq 'MISSING' }).Count
}
Write-Output ("Summary: Total={0} Running={1} DoneOK={2} DoneERR={3} MaxTurns={4} AckTimeout={5} Aborted={6} Stalled={7} Missing={8}" -f `
    $counts.Total, $counts.Running, $counts.DoneOK, $counts.DoneERR, $counts.MaxTurns, $counts.AckTimeout, $counts.Aborted, $counts.Stalled, $counts.Missing)
