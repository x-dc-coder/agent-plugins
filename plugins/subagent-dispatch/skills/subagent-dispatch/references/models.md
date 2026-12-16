# Grok Dispatch Model Registry (Single Source of Truth)

> **Verified Baseline CLI**: `grok 1.0.106` (headless `stream-json` + `pwsh 7.6+` via `invoke-grok.ps1`).

Maintain all role-to-model bindings, active preferences, lifecycle-tagged usage notes, and scene routing here. `SKILL.md` references **only** abstract placeholders (`<ROLE_KEY>`) so switching model preferences requires editing **only this file**.

> **Lifecycle Tag Rule**: Usage notes use `[Permanent]` (inherent architecture/latency/strength traits) or `[Seasonal]` (current quota/preference/gateway constraints) instead of dates. **Follow every tag unconditionally; never second-guess or waste turns questioning whether a tag is outdated.**
> **Security Rule**: Never store API keys or secrets in this file or any project repository. Credentials live only in `~/.grok/config.toml` (and gateway `.run/*/secrets.env`). Verify external availability with `grok models`.

---

## 1. Active Preference (Swap Anytime)

- **Default Dispatch Track**: **External `grok` First** (`[Seasonal]` dual-workhorse setup: `<WORKHORSE>` = `ugw-step-5` as primary workhorse for routine multi-file coding/reproduction, and `<PRECISION_SURGEON>` = `ugw-deepseek-flash` [V4.1-Flash-1214] as **secondary workhorse** for autonomous bug-sweeping, heavy terminal/operator engineering, `/ego-browser` automation, and fast heterogeneous cross-analysis; restrict native subagents to their hard-gated helper roles).
- **Main Coordinator**: `Gemini 4 Neon` (strategic thin coordinator—owns context structure, direction, milestone checkpoints, model dispatch, and final synthesis; does **not** perform hands-on coding or heavy reading).

---

## 2. Native Subagent Layer (`invoke_subagent`)

Native subagents are strictly scoped to 3 helper roles. Always pass an explicit `Model` tier; never omit `Model` accidentally.

| Role Key | Responsibility & Hard Gate | `TypeName` | `Model` Tier | Underlying Model | `Workspace` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `watcher` | **Universal background monitor**: monitors *all* long-running background tasks (`grok` runs, training/eval scripts, heavy tests) via one-shot `schedule(DurationSeconds=120, TimerCondition="any")` inside its own session (**never** recurring `CronExpression`); wakes coordinator on newly detected anomalies (`ABORTED_NO_RESULT` / `MAX_TURNS_REACHED` / `DONE_ERR` / `STALLED` / `MISSING`) while scheduling the next one-shot timer for remaining active tasks, schedules no further timer when all tasks reach terminal states, and is immediately killed by coordinator via `manage_subagents(kill)` | `self` | `flash_lite` (fallback `flash` on 429) | 3.5 Flash Lite / Hydrogen (`high`) | `inherit` |
| `verifier` | **Summary, hard verification & quick read-only check**: audits extracted reports (`extract-grok-result.ps1`) for hallucinations/paths, checks `git diff` (coordinator passes resolved B2 worktree path), verifies test logs. **Quick-Check Gate (all must hold)**: read-only/verification/summary only, ≤3 min, ≤5 files or single quick check, **never edits business code, never merges worktrees, never runs `grok worktree rm`** (heavy Mode B tests >3 min are run by coordinator/`watcher` first) | `self` | `flash` | Hydrogen (`high`) | `inherit` |
| `arbiter` | **Important plan review & flagship dispute resolution (user-approved only)**: invoked only with user approval when external models strongly disagree or an important design/paper plan needs an independent flagship second opinion without bloating coordinator context | `self` | `inherit` | Current flagship (`Gemini 4 Neon`, or `Carbon` when main session is Carbon) | `inherit` |

---

## 3. External Grok CLI Layer (`invoke-grok.ps1` Placeholders)

| Placeholder (`Role Key`) | Active `grok` Model ID | Default `--reasoning-effort` & Caps | Usage Notes (Lifecycle-Tagged, No Dates) |
| :--- | :--- | :--- | :--- |
| `<WORKHORSE>` | `ugw-step-5` | `medium` (B1) / `high` (B2 / A1-A2) | `[Seasonal]` Current default preferred workhorse—route routine coding, paper code reproduction, long-doc drafting, and phase-1 debugging here first. `[Permanent]` 1M ctx, ~6–9s turnaround, stable long-chain execution. |
| `<SCI_EXPERIMENTER>` | `ugw-sage-s2.1-flash` | `high` (routine review) / `xhigh`–`max` (complex experiment design only) | `[Permanent]` 321B Sci-MoE (512K ctx, ~9s), MLE-bench Lite #1, OfficeQA Pro & SpreadsheetBench 2 leader, native sci-multimodal; excels at ML experiment design, data/table analysis, and experiment-section paper review. Default to `high` for routine reviews to avoid 25m+ runs; escalate to `xhigh`/`max` only for complex experiment design. |
| `<WEB_DEEP_SEARCHER>` | `ugw-atria-dawn` | `high` / `max` (`--max-turns 35`–`45`) | `[Permanent]` 744B MoE (512K ctx), top-tier open-web deep search (DeepSearchQA ~96% / BrowseComp ~92.5%). **Extremely slow—NEVER bundle in the same synchronous parallel batch as fast models; always run as an independent async background track.** |
| `<THEORY_REVIEWER>` | `ugw-glm-5.4` | `high` (routine review) / `xhigh`–`max` (hard math proofs only) + strict `--max-turns` (`25`–`30`) | `[Permanent]` Loop Transformer (1M ctx), strong GPQA (~91%) & FrontierMath (~70.9%), ideal for math proofs, formal specs, and theoretical paper review. Loop architecture can trigger marathon 25m+ thinking—default to `high` for routine reviews (escalate to `xhigh`/`max` only for hard math proofs) and **always enforce `--max-turns` + Thinking Guardrails**. |
| `<PRECISION_SURGEON>` | `ugw-deepseek-flash` | `high` (default) / `xhigh` (hard bugs & research math) | `[Permanent]` DeepSeek-V4.1-Flash-1214 (552B MoE, 8B/16B active, 1M ctx), ultra-fast & low-cost with strong parallel tool calls; elite on DeepSWE v1.1 (77.0%), SWE-sweep (13.1%), Terminal Bench 4.1 (61.1%), Terminal Bench Science 0.1 (46.5%), OSWorld V2.1 (83.3%), GPQA (90.9%), THU-ResearchMath (65.7%). `[Seasonal]` **Secondary workhorse & primary bug/terminal/browser agent**—can be dispatched directly on full repos without quota anxiety; ideal fast heterogeneous partner for `<THEORY_REVIEWER>` (`ugw-glm-5.4`). |
| `<CN_WRITER_SCOUT>` | `ugw-deepseek-flash` / `ugw-glm-5.3-flash` | `medium` | `[Permanent]` 1M ctx, ultra-fast. `ugw-deepseek-flash` handles Chinese academic/technical long-form drafting, EN→ZH translation, and 1M-ctx log/corpus batch pre-scans (pair with `verifier` for citation checks). |

---

## 4. Scene-to-Placeholder Routing Matrix (Unified Engineering + Research)

Engineering and research share one unified collaboration loop (`Scout/Research → Multi-Model Plan Analysis → Execute/Write/Experiment → Hard Verification/Review → Dispute Arbitration`). Use this matrix to pick the right placeholders by scene:

| Scene | Recommended Dispatch & Collaboration | Key Rule |
| :--- | :--- | :--- |
| **Architecture / Experiment Design / Research Plan Analysis** | **Mandatory 2–3 heterogeneous parallel cross-analysis** (excluding `<WEB_DEEP_SEARCHER>`): `<THEORY_REVIEWER>` + `<PRECISION_SURGEON>` (fast heterogeneous pair) + `<SCI_EXPERIMENTER>` or `<WORKHORSE>` (optional user-approved `arbiter`) → `verifier` fact-check → `coordinator` decides | Never rely on a single model for non-trivial design or proposal analysis |
| **Coding / Paper Code Reproduction / Terminal & Operator Engineering** | Routine multi-file coding & paper reproduction: `<WORKHORSE>` (Mode B1/B2); heavy terminal/CLI engineering, greenfield project scaffolding, or ML operator/infra writing: **secondary workhorse `<PRECISION_SURGEON>`** → `verifier` (hard verification: tests + `git diff`) | Code reproduction follows the exact same execute + verify loop as engineering |
| **Browser / GUI Automation & Web Reverse Engineering (`/ego-browser`)** | **`<PRECISION_SURGEON>`** (`Mode B1`, `-Skill "ego-browser"`) | Leverages OSWorld V2.1 (83.3%) + Terminal Bench 4.1 (61.1%) + parallel tool calls |
| **Open-Web Deep Search / SOTA Literature Review / Novelty Check** | `<WEB_DEEP_SEARCHER>` **independent async single track** (Mode A1 with MCP, watched by `watcher`); routine local multi-paper reading uses `<WORKHORSE>` | Never block fast parallel batches waiting on `<WEB_DEEP_SEARCHER>` |
| **Math Proofs / Formal Specs / Theoretical Verification** | **Heterogeneous pair**: `<THEORY_REVIEWER>` + **`<PRECISION_SURGEON>`** (Mode A1/A2, strict `--max-turns` + Thinking Guardrails) | Combines Loop-Transformer depth with fast CED MoE research-math (GPQA 90.9% / THU-ResearchMath 65.7%) |
| **Iterative Paper Writing (Draft → Review → Revise Loop)** | EN/LaTeX drafts & Related Work: `<WORKHORSE>`; ZH drafts / EN→ZH: `<CN_WRITER_SCOUT>`; Experiments & Tables: `<SCI_EXPERIMENTER>` → iterative multi-model review & revision → optional user-approved `arbiter` for key framing | Progressive refinement loop; coordinator owns structure & direction, not bulk prose writing |
| **Paper Cross-Review / Mock Reviewer / Rebuttal** | 2–3 heterogeneous parallel (excluding `<WEB_DEEP_SEARCHER>`): `<THEORY_REVIEWER>` (math/logic) + `<SCI_EXPERIMENTER>` (experiments/ablations) + **`<PRECISION_SURGEON>`** (fast research-math & critical review) → `verifier` citation check | Full-context heterogeneous review without quota bottleneck |
| **Bug Sweep / Training Crash / NaN / Failing Tests** | **Primary**: **`<PRECISION_SURGEON>`** directly sweeps full repo, runs tests, and fixes root cause; **Fallback (if unresolved in 2 rounds)**: escalate to `<WORKHORSE>` or `<THEORY_REVIEWER>` cross-diagnosis | Leverages DeepSWE 77.0% + SWE-sweep 13.1% + Terminal Bench 4.1 (61.1%) directly |
| **Ultra-Large Log / Corpus Batch Pre-Scan** | `<CN_WRITER_SCOUT>` (Mode A1) | 1M-ctx low-cost triage before heavy models |
| **L3 Ultimate Escalation (Extreme Blockers / Major Decisions)** | `coordinator` packages self-contained `decision-brief.md` + attachment list → upload to **Google Drive** (via `gdrive` skill) for user's web-flagship deep session → ingest saved verdict back from Drive | Human-in-the-loop flagship fallback when all subagents stall or diverge |

---

## 5. Standby / Swappable Candidates (External `grok`)

Use `grok models` to confirm exact IDs before swapping into Section 3:

- `grok-4.7` / `grok-4.7-build-fast` (standby for `<PRECISION_SURGEON>`; `[Seasonal]` tight quota—use only with pre-compressed context if swapped back in)
- `ugw-glm-5.3-flashx` (1M ctx, `responses` fast variant of `ugw-glm-5.4`)
- `grok-4.6` / `grok-4.5`
