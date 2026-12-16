#Requires -Version 7.6
<#
.SYNOPSIS
    Safe headless wrapper for `grok` CLI with preset modes, explicit skill injection, tool whitelists, and stream-json teeing.

.DESCRIPTION
    Supports both legacy pass-through invocation (`-JsonlPath <PATH> ...`) and
    preset mode invocation (`-Mode A1|A2|B1|B2|ResumeA1|ResumeB -Dir <DIR> -Slug <SLUG> ...`).
    Enforces explicit skill declaration (`-Skill <name_or_path,...>` or `-NoSkill`) on every
    invocation, validates SKILL.md structure fail-fast, and merges skills into `<Slug>.merged.prompt.md`.
    Wrapper options are parsed manually from `$args` so PowerShell parameter prefix binding
    never collides with short `grok` flags such as `-m`, `-w`, `-r`, or `-p`.
#>

$ErrorActionPreference = 'Stop'

# ── 手工解析包装参数（避免 PowerShell 将 -m 误绑定到 -Mode） ──────────────
$JsonlPath = $null
$Mode = $null
$Dir = $null
$Slug = $null
$Detailed = $false
$DryRun = $false
$NoSkill = $false
$ListSkills = $false
$SkillSpecs = [System.Collections.Generic.List[string]]::new()
$GrokArgs = [System.Collections.Generic.List[string]]::new()

$rawArgs = @($args)
for ($i = 0; $i -lt $rawArgs.Count; $i++) {
    $token = [string]$rawArgs[$i]
    switch -Regex ($token) {
        '^-JsonlPath$' {
            if ($i + 1 -lt $rawArgs.Count) { $JsonlPath = [string]$rawArgs[++$i] }
            continue
        }
        '^-JsonlPath:(.+)$' {
            $JsonlPath = $Matches[1]
            continue
        }
        '^-Mode$' {
            if ($i + 1 -lt $rawArgs.Count) { $Mode = [string]$rawArgs[++$i] }
            continue
        }
        '^-Mode:(.+)$' {
            $Mode = $Matches[1]
            continue
        }
        '^-Dir$' {
            if ($i + 1 -lt $rawArgs.Count) { $Dir = [string]$rawArgs[++$i] }
            continue
        }
        '^-Dir:(.+)$' {
            $Dir = $Matches[1]
            continue
        }
        '^-Slug$' {
            if ($i + 1 -lt $rawArgs.Count) { $Slug = [string]$rawArgs[++$i] }
            continue
        }
        '^-Slug:(.+)$' {
            $Slug = $Matches[1]
            continue
        }
        '^-Skill$' {
            if ($i + 1 -lt $rawArgs.Count) {
                foreach ($part in ([string]$rawArgs[++$i] -split ',')) {
                    $trimmed = $part.Trim()
                    if ($trimmed -ne '') { $SkillSpecs.Add($trimmed) }
                }
            }
            continue
        }
        '^-Skill:(.+)$' {
            foreach ($part in ($Matches[1] -split ',')) {
                $trimmed = $part.Trim()
                if ($trimmed -ne '') { $SkillSpecs.Add($trimmed) }
            }
            continue
        }
        '^-NoSkill$' {
            $NoSkill = $true
            continue
        }
        '^-NoSkill:(.+)$' {
            $NoSkill = ($Matches[1] -match '^(true|1|\$true)$')
            continue
        }
        '^-ListSkills$' {
            $ListSkills = $true
            continue
        }
        '^-Detailed$' {
            $Detailed = $true
            continue
        }
        '^-Detailed:(.+)$' {
            $Detailed = ($Matches[1] -match '^(true|1|\$true)$')
            continue
        }
        '^-DryRun$' {
            $DryRun = $true
            continue
        }
        '^-DryRun:(.+)$' {
            $DryRun = ($Matches[1] -match '^(true|1|\$true)$')
            continue
        }
        default {
            $GrokArgs.Add($token)
        }
    }
}

# ── 提取目标 CWD（供项目级技能搜索与 -ListSkills 使用） ───────────────────
$targetCwd = (Get-Location).Path
for ($i = 0; $i -lt $GrokArgs.Count; $i++) {
    $a = $GrokArgs[$i]
    if ($a -eq '--cwd' -and $i + 1 -lt $GrokArgs.Count) {
        $targetCwd = $GrokArgs[$i + 1]
        $i++
    } elseif ($a -match '^--cwd=(.+)$') {
        $targetCwd = $Matches[1]
    }
}

# ── 技能池发现与形态强校验函数 ───────────────────────────────────────────
function Get-DefaultSkillCatalog([string]$BaseCwd) {
    $roots = [System.Collections.Generic.List[hashtable]]::new()
    if (-not [string]::IsNullOrWhiteSpace($BaseCwd) -and (Test-Path -LiteralPath $BaseCwd -PathType Container)) {
        $roots.Add(@{ Scope = 'project/.agents'; Path = (Join-Path $BaseCwd '.agents\skills') })
        $roots.Add(@{ Scope = 'project/.grok';   Path = (Join-Path $BaseCwd '.grok\skills') })
    }
    $roots.Add(@{ Scope = 'client/skills'; Path = (Join-Path $HOME '.gemini\config\skills') })
    $pluginsRoot = Join-Path $HOME '.gemini\config\plugins'
    if (Test-Path -LiteralPath $pluginsRoot -PathType Container) {
        foreach ($pDir in (Get-ChildItem -LiteralPath $pluginsRoot -Directory -ErrorAction SilentlyContinue | Sort-Object Name)) {
            $sDir = Join-Path $pDir.FullName 'skills'
            if (Test-Path -LiteralPath $sDir -PathType Container) {
                $roots.Add(@{ Scope = "plugin/$($pDir.Name)"; Path = $sDir })
            }
        }
    }
    $roots.Add(@{ Scope = 'grok/skills';  Path = (Join-Path $HOME '.grok\skills') })
    $roots.Add(@{ Scope = 'grok/bundled'; Path = (Join-Path $HOME '.grok\bundled\skills') })

    $catalog = [System.Collections.Generic.List[PSCustomObject]]::new()
    foreach ($r in $roots) {
        if (-not (Test-Path -LiteralPath $r.Path -PathType Container)) { continue }
        foreach ($d in (Get-ChildItem -LiteralPath $r.Path -Directory -ErrorAction SilentlyContinue | Sort-Object Name)) {
            $md = Join-Path $d.FullName 'SKILL.md'
            if (Test-Path -LiteralPath $md -PathType Leaf) {
                $catalog.Add([PSCustomObject]@{
                    Name      = $d.Name
                    Scope     = $r.Scope
                    SkillFile = (Resolve-Path -LiteralPath $md).Path
                    SkillDir  = (Resolve-Path -LiteralPath $d.FullName).Path
                })
            }
        }
    }
    return $catalog
}

if ($ListSkills) {
    $cat = Get-DefaultSkillCatalog -BaseCwd $targetCwd
    $cat | Format-Table Name, Scope, SkillFile -AutoSize | Out-String -Width 240 | Write-Output
    Write-Output ("Total discoverable skills: " + $cat.Count)
    exit 0
}

# ── 路径派生（同前缀 .jsonl / .debug.log） ───────────────────────────────
$debugPath = $null
if (-not [string]::IsNullOrWhiteSpace($Dir) -and -not [string]::IsNullOrWhiteSpace($Slug)) {
    if ([string]::IsNullOrWhiteSpace($JsonlPath)) {
        $JsonlPath = Join-Path $Dir "$Slug.jsonl"
    }
    $debugPath = Join-Path $Dir "$Slug.debug.log"
} elseif (-not [string]::IsNullOrWhiteSpace($JsonlPath)) {
    $debugPath = if ($JsonlPath -match '\.jsonl$') {
        $JsonlPath -replace '\.jsonl$', '.debug.log'
    } else {
        "$JsonlPath.debug.log"
    }
    if ([string]::IsNullOrWhiteSpace($Slug)) {
        $Slug = [System.IO.Path]::GetFileNameWithoutExtension($JsonlPath)
    }
}

function Exit-PreflightError {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Message,
        [string]$PermMode = $null
    )

    [Console]::Error.WriteLine("[invoke-grok] ERROR: $Message")

    if (-not $DryRun -and -not [string]::IsNullOrWhiteSpace($JsonlPath)) {
        $parentDir = Split-Path -Parent $JsonlPath
        $parentOk = [string]::IsNullOrEmpty($parentDir) -or (Test-Path -LiteralPath $parentDir -PathType Container)
        if ($parentOk) {
            try {
                $nowIso = [DateTime]::UtcNow.ToString('o')
                $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
                $errState = [ordered]@{
                    schema_version         = 1
                    jsonl_path             = $JsonlPath
                    session_id             = $null
                    model                  = $null
                    permission_mode        = $PermMode
                    started_at             = $nowIso
                    last_event_at          = $nowIso
                    exited                 = $true
                    exited_at              = $nowIso
                    event_count            = 0
                    has_result             = $false
                    is_error               = $true
                    result_subtype         = 'preflight_error'
                    num_turns              = $null
                    duration_ms            = 0
                    max_turns_reached      = $false
                    permission_error       = $false
                    last_error             = $Message
                    aborted_without_result = $true
                }
                $statusPath = "$JsonlPath.status.json"
                [System.IO.File]::WriteAllText($statusPath, ($errState | ConvertTo-Json -Depth 4 -Compress), $utf8NoBom)
            } catch {}
        }
    }

    exit 2
}

function Resolve-And-ValidateSkill {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Spec,
        [System.Collections.Generic.List[PSCustomObject]]$Catalog
    )

    $resolvedFile = $null
    $isExplicitPath = ($Spec -match '[\\:]' -or $Spec.StartsWith('.') -or $Spec.StartsWith('~'))
    $isPluginQualified = (-not $isExplicitPath -and $Spec -match '^([^/]+)/([^/]+)$')

    if ($isExplicitPath) {
        $expanded = if ($Spec.StartsWith('~')) { Join-Path $HOME $Spec.Substring(1).TrimStart('\', '/') } else { $Spec }
        if (-not (Test-Path -LiteralPath $expanded)) {
            Exit-PreflightError "指定的 SKILL 路径不存在: '$Spec'"
        }
        $item = Get-Item -LiteralPath $expanded
        if ($item.PSIsContainer) {
            $candidate = Join-Path $item.FullName 'SKILL.md'
            if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
                Exit-PreflightError "指定的 SKILL 目录中缺少 SKILL.md: '$Spec'"
            }
            $resolvedFile = (Resolve-Path -LiteralPath $candidate).Path
        } else {
            if ($item.Name -ine 'SKILL.md') {
                Exit-PreflightError "SKILL 形态强校验失败：显式文件路径必须指向 SKILL.md，禁止传入普通文件: '$Spec'"
            }
            $resolvedFile = (Resolve-Path -LiteralPath $item.FullName).Path
        }
    } elseif ($isPluginQualified) {
        $scopeHint = $Matches[1]
        $skillName = $Matches[2]
        $hits = @($Catalog | Where-Object { $_.Name -ieq $skillName -and ($_.Scope -ieq "plugin/$scopeHint" -or $_.Scope -ieq $scopeHint) })
        if ($hits.Count -eq 0) {
            Exit-PreflightError "未在限定作用域 '$scopeHint' 中找到技能 '$skillName'。请运行 -ListSkills 查看可用技能。"
        }
        $resolvedFile = $hits[0].SkillFile
    } else {
        $hits = @($Catalog | Where-Object { $_.Name -ieq $Spec })
        if ($hits.Count -eq 0) {
            Exit-PreflightError "未在默认技能池中找到技能 '$Spec'（请检查拼写、运行 -ListSkills，或传入跨项目完整 SKILL.md 路径）。"
        }
        # 去重（相同物理路径只算一次）
        $uniqueHits = @($hits | Group-Object { $_.SkillFile.ToLowerInvariant() } | ForEach-Object { $_.Group[0] })
        if ($uniqueHits.Count -gt 1) {
            $desc = ($uniqueHits | ForEach-Object { "$($_.Scope): $($_.SkillFile)" }) -join '; '
            Exit-PreflightError "技能名 '$Spec' 存在重名歧义，请改用 'plugin/name' 或完整路径指定。候选: $desc"
        }
        $resolvedFile = $uniqueHits[0].SkillFile
    }

    # ── 形态强校验：非空 + 合法 YAML frontmatter（含 name: 字段） ─────────
    $content = Get-Content -LiteralPath $resolvedFile -Raw -Encoding UTF8
    if ([string]::IsNullOrWhiteSpace($content)) {
        Exit-PreflightError "SKILL 形态强校验失败：文件为空 '$resolvedFile'"
    }
    if ($content -notmatch '(?ms)\A\s*---\r?\n(?<fm>.*?)\r?\n---(?:\r?\n|\z)') {
        Exit-PreflightError "SKILL 形态强校验失败：缺少合法 YAML frontmatter (--- ... ---): '$resolvedFile'"
    }
    $fm = $Matches['fm']
    if ($fm -notmatch '(?m)^\s*name\s*:\s*\S+') {
        Exit-PreflightError "SKILL 形态强校验失败：frontmatter 缺少非空 name 字段: '$resolvedFile'"
    }
    $skillNameVal = if ($fm -match '(?m)^\s*name\s*:\s*["'']?([^"''\r\n]+?)["'']?\s*$') { $Matches[1].Trim() } else { Split-Path -Leaf (Split-Path -Parent $resolvedFile) }

    $skillDir = Split-Path -Parent $resolvedFile
    return [PSCustomObject]@{
        Name      = $skillNameVal
        SkillFile = $resolvedFile
        SkillDir  = $skillDir
        Content   = $content
    }
}

# ── 基础参数校验 ─────────────────────────────────────────────────────────
if (([string]::IsNullOrWhiteSpace($Dir) -xor [string]::IsNullOrWhiteSpace($Slug)) -and [string]::IsNullOrWhiteSpace($JsonlPath)) {
    Exit-PreflightError "使用派生路径时必须同时指定 -Dir <DIR> 与 -Slug <SLUG>（或直接指定 -JsonlPath <PATH>）。"
}

if ([string]::IsNullOrWhiteSpace($JsonlPath)) {
    Exit-PreflightError "必须指定 -JsonlPath <PATH>，或同时指定 -Dir <DIR> 与 -Slug <SLUG>。"
}

# ── 强制二选一 SKILL 声明门禁（所有调用含 Resume 统一适用） ──────────────
if ($SkillSpecs.Count -gt 0 -and $NoSkill) {
    Exit-PreflightError "-Skill 与 -NoSkill 不能同时指定，请明确二选一。"
}
if ($SkillSpecs.Count -eq 0 -and -not $NoSkill) {
    Exit-PreflightError "未声明技能策略：必须显式指定 -Skill <name_or_path,...> 或 -NoSkill（请先核对客户端 <skills> 列表或运行 -ListSkills）。"
}

$resolvedSkills = [System.Collections.Generic.List[PSCustomObject]]::new()
if ($SkillSpecs.Count -gt 0) {
    $catalog = Get-DefaultSkillCatalog -BaseCwd $targetCwd
    $seenPaths = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($sp in $SkillSpecs) {
        $sk = Resolve-And-ValidateSkill -Spec $sp -Catalog $catalog
        if ($seenPaths.Add($sk.SkillFile)) {
            $resolvedSkills.Add($sk)
        }
    }
}

$validModes = @{
    'a1'       = 'A1'
    'a2'       = 'A2'
    'b1'       = 'B1'
    'b2'       = 'B2'
    'resumea1' = 'ResumeA1'
    'resumeb'  = 'ResumeB'
}
if (-not [string]::IsNullOrWhiteSpace($Mode)) {
    $modeKey = $Mode.ToLowerInvariant()
    if (-not $validModes.ContainsKey($modeKey)) {
        Exit-PreflightError "无效的 -Mode '$Mode'。允许值: A1, A2, B1, B2, ResumeA1, ResumeB。"
    }
    $Mode = $validModes[$modeKey]
}

# ── 检测调用方显式传入的 flag，避免预设模式重复注入 ───────────────────────
function Test-HasFlag([System.Collections.Generic.List[string]]$ArgList, [string[]]$Names) {
    foreach ($a in $ArgList) {
        foreach ($n in $Names) {
            if ($a -eq $n -or $a.StartsWith("$n=")) {
                return $true
            }
        }
    }
    return $false
}

$injectedArgs = [System.Collections.Generic.List[string]]::new()

function Add-DefaultFlag([string[]]$FlagNames, [string[]]$TokensToAdd) {
    if (-not (Test-HasFlag $GrokArgs $FlagNames)) {
        foreach ($t in $TokensToAdd) {
            $injectedArgs.Add($t)
        }
    }
}

# 执行工具白名单同时纳入 Unix 侧 bash 与 Windows 侧 run_command（pwsh）；
# grok 对不存在的工具名仅告警，不影响其余工具，跨平台安全。
$A1Tools = 'read_file,grep,list_dir,lsp,search_tool,use_tool'
$ExecTools = 'read_file,grep,list_dir,lsp,search_replace,write,bash,run_command,get_task_output,kill_task,todo_write,search_tool,use_tool'

if ($Mode) {
    switch ($Mode) {
        'A1' {
            Add-DefaultFlag @('--permission-mode') @('--permission-mode', 'bypassPermissions')
            Add-DefaultFlag @('--tools') @('--tools', $A1Tools)
            Add-DefaultFlag @('--disallowed-tools') @('--disallowed-tools', 'write,edit,search_replace,apply_patch,bash,run_command')
            Add-DefaultFlag @('--disable-web-search') @('--disable-web-search')
            Add-DefaultFlag @('--no-plan') @('--no-plan')
            Add-DefaultFlag @('--no-memory') @('--no-memory')
            Add-DefaultFlag @('--no-subagents') @('--no-subagents')
            Add-DefaultFlag @('--max-turns') @('--max-turns', '30')
            Add-DefaultFlag @('--output-format') @('--output-format', 'stream-json')
            Add-DefaultFlag @('--include-partial-messages') @('--include-partial-messages')
            Add-DefaultFlag @('--debug-file') @('--debug-file', $debugPath)
        }
        'A2' {
            Add-DefaultFlag @('-w', '--worktree') @('-w', "verify-$Slug")
            Add-DefaultFlag @('--always-approve') @('--always-approve')
            Add-DefaultFlag @('--tools') @('--tools', $ExecTools)
            Add-DefaultFlag @('--disable-web-search') @('--disable-web-search')
            Add-DefaultFlag @('--no-plan') @('--no-plan')
            Add-DefaultFlag @('--no-memory') @('--no-memory')
            Add-DefaultFlag @('--no-subagents') @('--no-subagents')
            Add-DefaultFlag @('--max-turns') @('--max-turns', '30')
            Add-DefaultFlag @('--output-format') @('--output-format', 'stream-json')
            Add-DefaultFlag @('--include-partial-messages') @('--include-partial-messages')
            Add-DefaultFlag @('--debug-file') @('--debug-file', $debugPath)
        }
        'B1' {
            Add-DefaultFlag @('--always-approve') @('--always-approve')
            Add-DefaultFlag @('--tools') @('--tools', $ExecTools)
            Add-DefaultFlag @('--disable-web-search') @('--disable-web-search')
            Add-DefaultFlag @('--no-memory') @('--no-memory')
            Add-DefaultFlag @('--max-turns') @('--max-turns', '45')
            Add-DefaultFlag @('--output-format') @('--output-format', 'stream-json')
            Add-DefaultFlag @('--include-partial-messages') @('--include-partial-messages')
            Add-DefaultFlag @('--debug-file') @('--debug-file', $debugPath)
        }
        'B2' {
            Add-DefaultFlag @('-w', '--worktree') @('-w', $Slug)
            Add-DefaultFlag @('--always-approve') @('--always-approve')
            Add-DefaultFlag @('--tools') @('--tools', $ExecTools)
            Add-DefaultFlag @('--disable-web-search') @('--disable-web-search')
            Add-DefaultFlag @('--no-memory') @('--no-memory')
            Add-DefaultFlag @('--max-turns') @('--max-turns', '50')
            Add-DefaultFlag @('--output-format') @('--output-format', 'stream-json')
            Add-DefaultFlag @('--include-partial-messages') @('--include-partial-messages')
            Add-DefaultFlag @('--debug-file') @('--debug-file', $debugPath)
        }
        'ResumeA1' {
            Add-DefaultFlag @('--permission-mode') @('--permission-mode', 'bypassPermissions')
            Add-DefaultFlag @('--tools') @('--tools', $A1Tools)
            Add-DefaultFlag @('--disallowed-tools') @('--disallowed-tools', 'write,edit,search_replace,apply_patch,bash,run_command')
            Add-DefaultFlag @('--disable-web-search') @('--disable-web-search')
            Add-DefaultFlag @('--no-plan') @('--no-plan')
            Add-DefaultFlag @('--no-memory') @('--no-memory')
            Add-DefaultFlag @('--no-subagents') @('--no-subagents')
            Add-DefaultFlag @('--max-turns') @('--max-turns', '5')
            Add-DefaultFlag @('--output-format') @('--output-format', 'stream-json')
            Add-DefaultFlag @('--include-partial-messages') @('--include-partial-messages')
            Add-DefaultFlag @('--debug-file') @('--debug-file', $debugPath)
        }
        'ResumeB' {
            Add-DefaultFlag @('--always-approve') @('--always-approve')
            Add-DefaultFlag @('--tools') @('--tools', $ExecTools)
            Add-DefaultFlag @('--disable-web-search') @('--disable-web-search')
            Add-DefaultFlag @('--no-plan') @('--no-plan')
            Add-DefaultFlag @('--no-memory') @('--no-memory')
            Add-DefaultFlag @('--max-turns') @('--max-turns', '5')
            Add-DefaultFlag @('--output-format') @('--output-format', 'stream-json')
            Add-DefaultFlag @('--include-partial-messages') @('--include-partial-messages')
            Add-DefaultFlag @('--debug-file') @('--debug-file', $debugPath)
        }
    }
}

$FinalGrokArgs = [System.Collections.Generic.List[string]]::new()
foreach ($x in $injectedArgs) { $FinalGrokArgs.Add($x) }
foreach ($x in $GrokArgs) { $FinalGrokArgs.Add($x) }

if ($FinalGrokArgs.Count -eq 0) {
    Exit-PreflightError "未传入任何 grok 参数。"
}

# ── 参数解析与底线防呆检查 ──────────────────────────────────────────────
$hasPromptFile = $false
$promptFilePath = $null
$promptFileArgIdx = -1
$promptFileInline = $false
$hasSinglePrompt = $false
$singlePromptText = $null
$singlePromptArgIdx = -1
$singlePromptInline = $false
$hasPromptJson = $false
$hasAlwaysApprove = $false
$hasAddDir = $false
$permissionMode = $null

for ($i = 0; $i -lt $FinalGrokArgs.Count; $i++) {
    $arg = $FinalGrokArgs[$i]
    switch -Regex ($arg) {
        '^--add-dir(=.*)?$' {
            $hasAddDir = $true
            continue
        }
        '^--prompt-file$' {
            $hasPromptFile = $true
            $promptFileArgIdx = $i
            if ($i + 1 -lt $FinalGrokArgs.Count) {
                $promptFilePath = $FinalGrokArgs[$i + 1]
                $i++
            }
            continue
        }
        '^--prompt-file=(.+)$' {
            $hasPromptFile = $true
            $promptFileArgIdx = $i
            $promptFileInline = $true
            $promptFilePath = $Matches[1]
            continue
        }
        '^(-p|--single)$' {
            $hasSinglePrompt = $true
            $singlePromptArgIdx = $i
            if ($i + 1 -lt $FinalGrokArgs.Count) {
                $singlePromptText = $FinalGrokArgs[$i + 1]
                $i++
            }
            continue
        }
        '^(--single)=(.+)$' {
            $hasSinglePrompt = $true
            $singlePromptArgIdx = $i
            $singlePromptInline = $true
            $singlePromptText = $Matches[2]
            continue
        }
        '^--prompt-json(=.*)?$' {
            $hasPromptJson = $true
            continue
        }
        '^--always-approve$' {
            $hasAlwaysApprove = $true
            continue
        }
        '^--permission-mode$' {
            if ($i + 1 -lt $FinalGrokArgs.Count) {
                $permissionMode = $FinalGrokArgs[$i + 1]
                $i++
            }
            continue
        }
        '^--permission-mode=(.+)$' {
            $permissionMode = $Matches[1]
            continue
        }
    }
}

# 1. 主动拦截不支持的 --add-dir
if ($hasAddDir) {
    Exit-PreflightError "当前无头 grok CLI 不支持 --add-dir 参数，请改用 --cwd <DIR> 指定工作目录。" -PermMode $permissionMode
}

# 2. 冲突与文件存在性检查
if ($hasPromptFile -and ($hasSinglePrompt -or $hasPromptJson)) {
    Exit-PreflightError "--prompt-file 不能与 -p/--single/--prompt-json 混用。" -PermMode $permissionMode
}

if ($hasPromptFile) {
    if ([string]::IsNullOrWhiteSpace($promptFilePath) -or -not (Test-Path -LiteralPath $promptFilePath -PathType Leaf)) {
        if ($DryRun) {
            [Console]::Error.WriteLine("[invoke-grok] WARN (DryRun): --prompt-file 指定的文件暂不存在: '$promptFilePath'")
        } else {
            Exit-PreflightError "--prompt-file 指定的文件不存在: '$promptFilePath'" -PermMode $permissionMode
        }
    }
}

# 3. Headless 审批死锁与 plan 模式拦截
$isHeadless = $hasPromptFile -or $hasSinglePrompt -or $hasPromptJson
if ($isHeadless) {
    if ($permissionMode -eq 'plan') {
        Exit-PreflightError "无头模式下无条件禁止使用 --permission-mode plan（即使附带 --always-approve 仍会在内部计划/审批节点异常）。只读审查请改用 -Mode A1，需小范围自测请改用 -Mode A2 临时 Worktree。" -PermMode $permissionMode
    }
    $interactiveModes = @('default', 'acceptEdits')
    if ($permissionMode -in $interactiveModes -and -not $hasAlwaysApprove) {
        Exit-PreflightError "无头模式下禁止使用 --permission-mode $permissionMode（触发 MCP/Web 等审批会直接中止进程）。请改用 -Mode A1 / --permission-mode bypassPermissions 或添加 --always-approve。" -PermMode $permissionMode
    }
    if (-not $hasAlwaysApprove -and $permissionMode -notin @('bypassPermissions', 'dontAsk')) {
        Exit-PreflightError "无头模式缺少非交互审批参数。请显式使用 -Mode A1/A2/B1/B2，或传入 --permission-mode bypassPermissions / --always-approve。" -PermMode $permissionMode
    }
}

# ── 合并多 SKILL 到 <Slug>.merged.prompt.md ──────────────────────────────
$mergedPromptPath = $null
if ($resolvedSkills.Count -gt 0) {
    if ($hasPromptJson) {
        Exit-PreflightError "-Skill 暂不支持与 --prompt-json 混用，请改用 --prompt-file 或 -p。" -PermMode $permissionMode
    }
    if (-not $hasPromptFile -and -not $hasSinglePrompt) {
        Exit-PreflightError "使用 -Skill 时必须配合 --prompt-file 或 -p 提供任务提示。" -PermMode $permissionMode
    }

    $parentOutDir = Split-Path -Parent $JsonlPath
    if ([string]::IsNullOrEmpty($parentOutDir)) { $parentOutDir = (Get-Location).Path }
    $mergedPromptPath = Join-Path $parentOutDir "$Slug.merged.prompt.md"

    if (-not $DryRun) {
        $basePrompt = if ($hasPromptFile) {
            Get-Content -LiteralPath $promptFilePath -Raw -Encoding UTF8
        } else {
            $singlePromptText
        }

        $sb = [System.Text.StringBuilder]::new()
        [void]$sb.AppendLine("# Applied Skill Specifications (Injected by invoke-grok)")
        [void]$sb.AppendLine("")
        [void]$sb.AppendLine("You MUST strictly follow all injected skill specifications below.")
        [void]$sb.AppendLine("")
        foreach ($sk in $resolvedSkills) {
            [void]$sb.AppendLine("## Skill: $($sk.Name)")
            [void]$sb.AppendLine("- **Source**: ``$($sk.SkillFile)``")
            $refDir = Join-Path $sk.SkillDir 'references'
            $scrDir = Join-Path $sk.SkillDir 'scripts'
            if (Test-Path -LiteralPath $refDir -PathType Container) {
                [void]$sb.AppendLine("- **References Dir**: ``$refDir``")
            }
            if (Test-Path -LiteralPath $scrDir -PathType Container) {
                [void]$sb.AppendLine("- **Scripts Dir**: ``$scrDir``")
            }
            [void]$sb.AppendLine("")
            [void]$sb.AppendLine($sk.Content.Trim())
            [void]$sb.AppendLine("")
            [void]$sb.AppendLine("---")
            [void]$sb.AppendLine("")
        }
        [void]$sb.AppendLine("# Task Prompt")
        [void]$sb.AppendLine("")
        [void]$sb.AppendLine($basePrompt)

        if (-not (Test-Path -LiteralPath $parentOutDir -PathType Container)) {
            New-Item -ItemType Directory -Path $parentOutDir -Force | Out-Null
        }
        [System.IO.File]::WriteAllText($mergedPromptPath, $sb.ToString(), [System.Text.UTF8Encoding]::new($false))
    }

    # 替换参数为 --prompt-file <mergedPromptPath>
    if ($hasPromptFile) {
        if ($promptFileInline) {
            $FinalGrokArgs[$promptFileArgIdx] = "--prompt-file=$mergedPromptPath"
        } else {
            $FinalGrokArgs[$promptFileArgIdx + 1] = $mergedPromptPath
        }
    } elseif ($hasSinglePrompt) {
        if ($singlePromptInline) {
            $FinalGrokArgs[$singlePromptArgIdx] = "--prompt-file=$mergedPromptPath"
        } else {
            $FinalGrokArgs[$singlePromptArgIdx] = '--prompt-file'
            $FinalGrokArgs[$singlePromptArgIdx + 1] = $mergedPromptPath
        }
    }
}

# ── DryRun 输出解析结果并退出 ────────────────────────────────────────────
if ($DryRun) {
    $quotedArgs = $FinalGrokArgs | ForEach-Object {
        if ($_ -match '[\s",;]') { "`"$_`"" } else { $_ }
    }
    Write-Output "[invoke-grok] DRY-RUN"
    Write-Output "Mode         : $(if ($Mode) { $Mode } else { '(pass-through)' })"
    Write-Output "JsonlPath    : $JsonlPath"
    Write-Output "DebugPath    : $debugPath"
    Write-Output "SkillPolicy  : $(if ($NoSkill) { 'NoSkill' } else { ($resolvedSkills | ForEach-Object { $_.Name + ' (' + $_.SkillFile + ')' }) -join '; ' })"
    if ($mergedPromptPath) { Write-Output "MergedPrompt : $mergedPromptPath" }
    Write-Output "Detailed     : $Detailed"
    Write-Output "GrokArgs     : $($quotedArgs -join ' ')"
    exit 0
}

# ── 启动前清理旧 status.json 并预写 STARTING 状态，消除 watcher 启动竞态 ──
$statusPath = "$JsonlPath.status.json"
if (Test-Path -LiteralPath $statusPath) {
    Remove-Item -LiteralPath $statusPath -Force
}
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$preInitNow = [DateTime]::UtcNow.ToString('o')
$preInitStatus = [ordered]@{
    schema_version         = 2
    jsonl_path             = $JsonlPath
    debug_path             = $debugPath
    pid                    = $null
    wrapper_pid            = $PID
    session_id             = $null
    model                  = $null
    permission_mode        = $permissionMode
    started_at             = $preInitNow
    last_event_at          = $preInitNow
    last_progress_at       = $preInitNow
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
try {
    $parentDir = Split-Path -Parent $statusPath
    if ($parentDir -and -not (Test-Path -LiteralPath $parentDir)) {
        New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($statusPath, ($preInitStatus | ConvertTo-Json -Depth 4 -Compress), $utf8NoBom)
} catch {}

# ── 只读诊断：检查 ~/.grok/auth.json 是否存在过期 OIDC 会话 ──────────────
$authJsonPath = Join-Path $HOME '.grok\auth.json'
if (Test-Path -LiteralPath $authJsonPath) {
    try {
        $authData = Get-Content -LiteralPath $authJsonPath -Raw | ConvertFrom-Json -ErrorAction Stop
        $oidc = $authData.oidc_session
        if ($oidc -and $oidc.expires_at) {
            $expDt = [DateTimeOffset]::Parse([string]$oidc.expires_at)
            if ($expDt.UtcDateTime -lt [DateTime]::UtcNow) {
                [Console]::Error.WriteLine("[invoke-grok] WARN: 检测到 ~/.grok/auth.json 中的 OIDC 会话已过期，若 auth.x.ai 不可达可能触发 120s prompt_ack_timeout。")
            }
        }
    } catch {}
}

# ── 执行并透传真实退出码 ────────────────────────────────────────────────
$teeScript = Join-Path $PSScriptRoot 'grok-tee.ps1'
if (-not (Test-Path -LiteralPath $teeScript)) {
    Exit-PreflightError "缺少 grok-tee.ps1: $teeScript" -PermMode $permissionMode
}

$teeArgs = @{ JsonlPath = $JsonlPath }
if ($debugPath) { $teeArgs['DebugPath'] = $debugPath }
if ($Detailed) { $teeArgs['Detailed'] = $true }

# 兼容 Profile 中 `function grok` 读取调用方 $script:GrokRealBin / $script:GrokProxyUrl 的行为
if (-not $script:GrokRealBin -and $env:GROK_REAL_BIN) {
    $script:GrokRealBin = $env:GROK_REAL_BIN
}
if (-not $script:GrokProxyUrl) {
    $script:GrokProxyUrl = if ($env:GROK_PROXY_URL) { $env:GROK_PROXY_URL } else { 'http://127.0.0.1:7890' }
}

$resolvedRealBin = $null
if ($script:GrokRealBin -and (Test-Path -LiteralPath $script:GrokRealBin)) {
    $resolvedRealBin = $script:GrokRealBin
} else {
    $grokApp = Get-Command grok -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($grokApp) { $resolvedRealBin = $grokApp.Source }
}

$global:LASTEXITCODE = 0
$grokArgArray = $FinalGrokArgs.ToArray()
$grokExit = 0

if ($resolvedRealBin) {
    # 独立进程模式：显式关闭 stdin，分离 stderr 避免污染 jsonl，并记录真实子进程 PID
    $bypassProxy = ($env:GROK_PROXY_DISABLED -eq '1')
    $passArgs = [System.Collections.Generic.List[string]]::new()
    foreach ($a in $grokArgArray) {
        if ($a -eq '--no-proxy') { $bypassProxy = $true } else { $passArgs.Add([string]$a) }
    }

    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = $resolvedRealBin
    foreach ($a in $passArgs) { $psi.ArgumentList.Add($a) }
    $psi.WorkingDirectory = (Get-Location).Path
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8

    if (-not $bypassProxy -and $script:GrokProxyUrl) {
        foreach ($pn in @('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY', 'https_proxy', 'http_proxy', 'all_proxy')) {
            $psi.Environment[$pn] = $script:GrokProxyUrl
        }
        $psi.Environment['NO_PROXY'] = '127.0.0.1,localhost,::1'
        $psi.Environment['no_proxy'] = '127.0.0.1,localhost,::1'
    }

    $stderrPath = "$JsonlPath.stderr.log"

    $proc = [System.Diagnostics.Process]::new()
    $proc.StartInfo = $psi
    [void]$proc.Start()
    $proc.StandardInput.Close()

    $teeArgs['ChildPid'] = $proc.Id
    try {
        $preInitStatus.pid = $proc.Id
        [System.IO.File]::WriteAllText($statusPath, ($preInitStatus | ConvertTo-Json -Depth 4 -Compress), $utf8NoBom)
    } catch {}

    # 使用纯 .NET ReadToEndAsync 读取 stderr，避免线程池线程缺少 PowerShell Runspace 报错
    $stderrTask = $proc.StandardError.ReadToEndAsync()

    try {
        & {
            while (-not $proc.StandardOutput.EndOfStream) {
                $outLine = $proc.StandardOutput.ReadLine()
                if ($null -ne $outLine) { $outLine }
            }
        } | & $teeScript @teeArgs
        $proc.WaitForExit()
        $grokExit = $proc.ExitCode
        if ($stderrTask.Wait(3000)) {
            $stderrText = $stderrTask.Result
            if (-not [string]::IsNullOrEmpty($stderrText)) {
                [System.IO.File]::WriteAllText($stderrPath, $stderrText, $utf8NoBom)
                [Console]::Error.Write($stderrText)
            }
        }
    } finally {
        if ($proc) { $proc.Dispose() }
    }
} else {
    & grok @grokArgArray 2>&1 | & $teeScript @teeArgs
    $grokExit = $LASTEXITCODE
}

$st = $null
$finalExit = $grokExit
if (Test-Path -LiteralPath $statusPath) {
    try {
        $st = Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json
        if ($grokExit -eq 0 -and ($st.aborted_without_result -or $st.is_error)) {
            [Console]::Error.WriteLine("[invoke-grok] WARN: grok 退出码为 0，但状态显示 aborted_without_result=$($st.aborted_without_result), is_error=$($st.is_error)。")
            $finalExit = 1
        }
    } catch {}
}

# ── 追加全局调用账本 (~/.grok/dispatch-history.jsonl) ────────────────────
try {
    $argModel = $null
    for ($k = 0; $k -lt $FinalGrokArgs.Count; $k++) {
        if (($FinalGrokArgs[$k] -eq '-m' -or $FinalGrokArgs[$k] -eq '--model') -and $k + 1 -lt $FinalGrokArgs.Count) {
            $argModel = $FinalGrokArgs[$k + 1]; break
        } elseif ($FinalGrokArgs[$k] -match '^--model=(.+)$') {
            $argModel = $Matches[1]; break
        }
    }
    $derivedState = if ($st) {
        if ($st.max_turns_reached) { 'MAX_TURNS_REACHED' }
        elseif ($st.PSObject.Properties['prompt_ack_timeout'] -and $st.prompt_ack_timeout) { 'PROMPT_ACK_TIMEOUT' }
        elseif ($st.has_result) {
            if (-not $st.is_error) { 'DONE_OK' }
            else { 'DONE_ERR' }
        } elseif ($st.exited) { 'ABORTED_NO_RESULT' }
        else { 'UNKNOWN' }
    } else {
        if ($finalExit -eq 0) { 'DONE_OK' } else { 'ABORTED_NO_RESULT' }
    }
    $histEntry = [ordered]@{
        timestamp        = [DateTime]::UtcNow.ToString('o')
        cwd              = $targetCwd
        slug             = $Slug
        mode             = if ($Mode) { $Mode } else { 'pass-through' }
        model            = if ($st -and $st.model) { $st.model } else { $argModel }
        skills           = @($resolvedSkills | ForEach-Object { $_.Name })
        session_id       = if ($st) { $st.session_id } else { $null }
        state            = $derivedState
        exit_code        = $finalExit
        duration_ms      = if ($st) { $st.duration_ms } else { $null }
        wall_duration_ms = if ($st -and $st.PSObject.Properties['wall_duration_ms']) { $st.wall_duration_ms } else { $null }
        jsonl_path       = $JsonlPath
    }
    $histLine = ($histEntry | ConvertTo-Json -Depth 4 -Compress) + "`n"
    $histPath = Join-Path $HOME '.grok\dispatch-history.jsonl'
    $mtx = $null
    $acquired = $false
    try {
        $mtx = [System.Threading.Mutex]::new($false, 'Local\GrokDispatchHistoryMutex')
        try {
            $acquired = $mtx.WaitOne(5000)
        } catch [System.Threading.AbandonedMutexException] {
            $acquired = $true
        }
        [System.IO.File]::AppendAllText($histPath, $histLine, $utf8NoBom)
    } finally {
        if ($acquired -and $mtx) { $mtx.ReleaseMutex() }
        if ($mtx) { $mtx.Dispose() }
    }
} catch {}

exit $finalExit
