#Requires -Version 7.6
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$JsonlPath,

    [string]$OutPath
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $JsonlPath -PathType Leaf)) {
    [Console]::Error.WriteLine("[extract-grok-result] ERROR: JsonlPath 不存在: '$JsonlPath'")
    exit 2
}

if ([string]::IsNullOrWhiteSpace($OutPath)) {
    $OutPath = if ($JsonlPath -match '\.jsonl$') {
        $JsonlPath -replace '\.jsonl$', '.result.md'
    } else {
        "$JsonlPath.result.md"
    }
}

$statusPath = "$JsonlPath.status.json"
$st = $null
if (Test-Path -LiteralPath $statusPath -PathType Leaf) {
    try {
        $st = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
    } catch {}
}

$initModel = $null
$initSessionId = $null
$resultObj = $null
$lastAssistantText = $null

foreach ($line in [System.IO.File]::ReadLines($JsonlPath)) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    # 快速过滤，减少全量 JSON 解析开销
    if ($line -notmatch '"type"\s*:\s*"(system|result|assistant)"') { continue }

    try {
        $obj = $line | ConvertFrom-Json -ErrorAction Stop
    } catch {
        continue
    }

    switch ($obj.type) {
        'system' {
            if ($obj.subtype -eq 'init') {
                if ($obj.model) { $initModel = $obj.model }
                if ($obj.session_id) { $initSessionId = $obj.session_id }
            }
        }
        'assistant' {
            if ($obj.subtype -ne 'delta' -and $obj.message -and $obj.message.content) {
                $parts = @($obj.message.content | Where-Object { $_.type -eq 'text' -and -not [string]::IsNullOrEmpty($_.text) } | ForEach-Object { $_.text })
                if ($parts.Count -gt 0) {
                    $candidate = ($parts -join '')
                    if (-not [string]::IsNullOrWhiteSpace($candidate)) {
                        $lastAssistantText = $candidate
                    }
                }
            }
        }
        'result' {
            $resultObj = $obj
        }
    }
}

$model = if ($initModel) { $initModel } elseif ($st -and $st.model) { $st.model } else { 'unknown' }
$sessionId = if ($resultObj -and $resultObj.session_id) { $resultObj.session_id } elseif ($initSessionId) { $initSessionId } elseif ($st -and $st.session_id) { $st.session_id } else { 'unknown' }

$hasResult = ($null -ne $resultObj)
$isError = $false
$maxTurns = $false

if ($hasResult) {
    $isError = [bool]$resultObj.is_error
    if ($resultObj.subtype -match 'max_turns' -or ($resultObj.is_error -eq $true -and $resultObj.result -and $resultObj.result -match 'max.?turns')) {
        $maxTurns = $true
    }
} elseif ($st) {
    $hasResult = [bool]$st.has_result
    $isError = [bool]$st.is_error
    $maxTurns = [bool]$st.max_turns_reached
}

$state = 'UNKNOWN'
if ($hasResult) {
    if ($maxTurns) {
        $state = 'MAX_TURNS_REACHED'
    } elseif (-not $isError) {
        $state = 'DONE_OK'
    } else {
        $state = 'DONE_ERR'
    }
} elseif ($st -and [bool]$st.exited) {
    $state = 'ABORTED_NO_RESULT'
} elseif ($lastAssistantText) {
    $state = 'INCOMPLETE_ASSISTANT_FALLBACK'
} else {
    $state = 'NO_CONTENT'
}

$durationMs = if ($resultObj -and $null -ne $resultObj.duration_ms) {
    [double]$resultObj.duration_ms
} elseif ($st -and $null -ne $st.duration_ms) {
    [double]$st.duration_ms
} else {
    $null
}
$durationSec = if ($null -ne $durationMs) { "{0}s" -f [math]::Round($durationMs / 1000.0, 1) } else { 'N/A' }

$tokensStr = 'N/A'
if ($resultObj -and $resultObj.usage) {
    $u = $resultObj.usage
    $tokParts = [System.Collections.Generic.List[string]]::new()
    if ($null -ne $u.inputTokens)      { $tokParts.Add("in=$($u.inputTokens)") }
    if ($null -ne $u.outputTokens)     { $tokParts.Add("out=$($u.outputTokens)") }
    if ($null -ne $u.reasoningTokens)  { $tokParts.Add("reason=$($u.reasoningTokens)") }
    if ($null -ne $u.cacheReadTokens)  { $tokParts.Add("cache_read=$($u.cacheReadTokens)") }
    if ($null -ne $u.cacheWriteTokens) { $tokParts.Add("cache_write=$($u.cacheWriteTokens)") }
    if ($tokParts.Count -gt 0) {
        $tokensStr = $tokParts -join ', '
    }
}

$body = $null
$bodySource = 'result'
if ($resultObj -and -not [string]::IsNullOrWhiteSpace([string]$resultObj.result)) {
    $body = [string]$resultObj.result
} elseif (-not [string]::IsNullOrWhiteSpace($lastAssistantText)) {
    $body = $lastAssistantText
    $bodySource = 'assistant_fallback'
} else {
    $body = "_(No result or assistant text found in JSONL.)_"
    $bodySource = 'empty'
}

$headerLines = @(
    "<!-- grok-result-meta source=$bodySource -->",
    "> - **Model**: ``$model``",
    "> - **SessionId**: ``$sessionId``",
    "> - **State**: ``$state``",
    "> - **DurationSec**: ``$durationSec``",
    "> - **Tokens**: ``$tokensStr``",
    "",
    "---",
    ""
)

$content = ($headerLines -join "`n") + $body.TrimEnd() + "`n"

$outDir = Split-Path -Parent $OutPath
if ($outDir -and -not (Test-Path -LiteralPath $outDir)) {
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
}

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($OutPath, $content, $utf8NoBom)
$bytes = (Get-Item -LiteralPath $OutPath).Length

Write-Output ("Extracted: {0} ({1} bytes, state={2}, source={3})" -f $OutPath, $bytes, $state, $bodySource)
