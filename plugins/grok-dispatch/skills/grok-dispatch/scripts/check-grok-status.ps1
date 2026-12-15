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
    $permError = if ($st) { [bool]$st.permission_error } else { $false }
    $numTurns = if ($st) { $st.num_turns } else { $null }
    $lastError = if ($st) { $st.last_error } else { $null }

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
    if ($hasResult) {
        if ($maxTurns) {
            $state = 'MAX_TURNS_REACHED'
        } elseif (-not $isError) {
            $state = 'DONE_OK'
        } else {
            $state = 'DONE_ERR'
        }
    } elseif ($exited) {
        $state = 'ABORTED_NO_RESULT'
    } elseif ($idleSec -eq -1) {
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
    Total    = $rows.Count
    Running  = @($rows | Where-Object { $_.State -in @('RUNNING', 'STARTING') }).Count
    DoneOK   = @($rows | Where-Object { $_.State -eq 'DONE_OK' }).Count
    DoneERR  = @($rows | Where-Object { $_.State -eq 'DONE_ERR' }).Count
    MaxTurns = @($rows | Where-Object { $_.State -eq 'MAX_TURNS_REACHED' }).Count
    Aborted  = @($rows | Where-Object { $_.State -eq 'ABORTED_NO_RESULT' }).Count
    Stalled  = @($rows | Where-Object { $_.State -eq 'STALLED' }).Count
    Missing  = @($rows | Where-Object { $_.State -eq 'MISSING' }).Count
}
Write-Output ("Summary: Total={0} Running={1} DoneOK={2} DoneERR={3} MaxTurns={4} Aborted={5} Stalled={6} Missing={7}" -f `
    $counts.Total, $counts.Running, $counts.DoneOK, $counts.DoneERR, $counts.MaxTurns, $counts.Aborted, $counts.Stalled, $counts.Missing)
