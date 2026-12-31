<#
.SYNOPSIS
  One-click installer for the Multi-Model Hub on a friend's Windows PC.
  Sets up Claude Code, ChatGPT Codex, AND Antigravity globally,
  and configures models automatically based on each friend's subscriptions.
  Does NOT copy any logins, API keys, or personal chat history.
#>

$ErrorActionPreference = "Stop"
$HubRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$ClaudeDir = Join-Path $env:USERPROFILE ".claude"
$CommandsDir = Join-Path $ClaudeDir "commands"
$SettingsPath = Join-Path $ClaudeDir "settings.json"
$CodexDir = Join-Path $env:USERPROFILE ".codex"
$GeminiDir = Join-Path $env:USERPROFILE ".gemini"
$GeminiConfigDir = Join-Path $GeminiDir "config"
$HookScript = Join-Path $HubRoot "hub\claude_hook.py"
$ModelsJson = Join-Path $HubRoot "config\models.json"

Write-Host "=== Multi-Model Hub Setup (Claude Code + ChatGPT Codex + Antigravity) ===" -ForegroundColor Cyan
Write-Host "Hub folder: $HubRoot"
Write-Host ""

# 1. Check prerequisites
foreach ($tool in @("python", "claude", "codex")) {
    if (Get-Command $tool -ErrorAction SilentlyContinue) {
        Write-Host "[OK] Found $tool" -ForegroundColor Green
    } else {
        Write-Host "[INFO] $tool not found on PATH" -ForegroundColor Yellow
    }
}
Write-Host ""

# 2. Ask subscription tiers so models match what each friend can access
Write-Host "Choose your subscription tier for each app (press Enter for default):" -ForegroundColor Cyan
$ClaudeTier = (Read-Host "  Claude Code tier [free/pro/max/skip] (default: pro)").Trim().ToLower()
if (-not $ClaudeTier) { $ClaudeTier = "pro" }
$CodexTier = (Read-Host "  ChatGPT Codex tier [free/plus/pro/skip] (default: plus)").Trim().ToLower()
if (-not $CodexTier) { $CodexTier = "plus" }
$AgyTier = (Read-Host "  Antigravity tier [free/pro/max/skip] (default: pro)").Trim().ToLower()
if (-not $AgyTier) { $AgyTier = "pro" }

# 3. Update THIS friend's local config/models.json based on their subscriptions
$PyUpdateModels = @"
import json, pathlib

p = pathlib.Path(r'$ModelsJson')
cfg = json.loads(p.read_text(encoding='utf-8'))

claude_tier = '$ClaudeTier'
codex_tier = '$CodexTier'
agy_tier = '$AgyTier'

# Claude Code
c = cfg['providers']['claude']
if claude_tier in ('free', 'skip'):
    c['enabled'] = False
elif claude_tier == 'pro':
    c['enabled'] = True
    c['models'] = {'fast': 'haiku', 'balanced': 'sonnet', 'deep': 'sonnet'}
else:  # max
    c['enabled'] = True
    c['models'] = {'fast': 'haiku', 'balanced': 'sonnet', 'deep': 'claude-opus-5-6'}

# ChatGPT Codex
g = cfg['providers']['chatgpt']
if codex_tier in ('free', 'skip'):
    g['enabled'] = False
elif codex_tier == 'plus':
    g['enabled'] = True
    g['models'] = {'fast': 'gpt-5-codex-mini', 'balanced': 'gpt-5-codex', 'deep': 'gpt-5-codex'}
else:  # pro
    g['enabled'] = True
    g['models'] = {'fast': 'gpt-5-codex-mini', 'balanced': 'gpt-5-codex', 'deep': 'gpt-6-astra'}

# Antigravity
a = cfg['providers']['antigravity']
if agy_tier in ('free', 'skip'):
    a['enabled'] = False
elif agy_tier == 'pro':
    a['enabled'] = True
    a['models'] = {'fast': 'Gemini Helium', 'balanced': 'Gemini Neon', 'deep': 'Gemini Neon'}
else:  # max
    a['enabled'] = True
    a['models'] = {'fast': 'Gemini Helium', 'balanced': 'Gemini Neon', 'deep': 'Gemini Carbon'}

# Sync specialty_matrix models so no task asks for a model above the friend's plan
level_to_tier = {'low': 'fast', 'medium': 'balanced', 'high': 'deep'}
for task_name, spec in cfg['routing']['specialty_matrix'].items():
    for lvl, tier_key in level_to_tier.items():
        if lvl in spec:
            prov = spec[lvl]['provider']
            if not cfg['providers'][prov]['enabled']:
                # Pick first enabled provider fallback
                for alt in ('claude', 'chatgpt', 'antigravity'):
                    if cfg['providers'][alt]['enabled']:
                        prov = alt
                        break
            spec[lvl]['provider'] = prov
            spec[lvl]['model'] = cfg['providers'][prov]['models'][tier_key]
    if 'escalate_to' in spec:
        ep = spec['escalate_to']['provider']
        if not cfg['providers'][ep]['enabled']:
            for alt in ('claude', 'chatgpt', 'antigravity'):
                if cfg['providers'][alt]['enabled']:
                    ep = alt
                    break
        spec['escalate_to']['provider'] = ep
        spec['escalate_to']['model'] = cfg['providers'][ep]['models']['deep']

p.write_text(json.dumps(cfg, indent=2) + '\n', encoding='utf-8')
print('[OK] Updated config/models.json for subscriptions:',
      f'claude={claude_tier}, codex={codex_tier}, antigravity={agy_tier}')
"@
$PyUpdateModels | python -

# 4. Shared global rules text (used by Claude Code, ChatGPT Codex, AND Antigravity)
$SharedRules = @"
# Global Multi-Model Rules (Claude Code + ChatGPT Codex + Antigravity)

Central Hub: ``$HubRoot``

## 1. Shared Infinite Memory (Read First in Every Project)
- Always read ``.ai-memory/MAIN_CONTEXT.md`` at the start of every task in the active project folder.
- Full history is stored permanently in ``.ai-memory/conversation_log.jsonl`` and indexed with SQLite FTS5 in ``.ai-memory/memory.db`` (never deleted past 1M tokens).
- To search history: ``python -c "import sys; sys.path.insert(0, r'$HubRoot'); from hub.memory import SharedMemory; print(SharedMemory('.').search('<topic>'))"``

## 2. Automatic Prompt Breakdown & Specialty Routing
- Follow ``$HubRoot\config\models.json`` -> ``routing.specialty_matrix`` (customized to your subscription tiers).
- Effort Mode Policy:
  - ``claude-opus-5-6`` (Opus 5.6), ``gpt-6-astra``, ``Gemini Neon``, ``Gemini Carbon``: **low** or **medium** mode only (default **medium**).
  - ``Gemini Helium``: **high** mode.
- Delegate subtasks via:
  ``python "$HubRoot\hub\orchestrator.py" "<subtask>" --provider <claude|chatgpt|antigravity> --tier <fast|balanced|deep> --project-dir .``

## 3. Automatic Mid-Task Escalation
If complexity spikes mid-task, do NOT guess. Emit ``[[ESCALATE: <short reason>]]`` and hand off to the matrix's ``escalate_to`` model (or strongest model available on your subscription).
"@

# 5. Install globally for Claude Code (~/.claude/)
New-Item -ItemType Directory -Force -Path $CommandsDir | Out-Null
Set-Content -Path (Join-Path $ClaudeDir "CLAUDE.md") -Value $SharedRules -Encoding UTF8
$LocalCmds = Join-Path $HubRoot ".claude\commands"
if (Test-Path $LocalCmds) {
    Copy-Item -Path (Join-Path $LocalCmds "*.md") -Destination $CommandsDir -Force
}

$PyMergeHooks = @"
import json, pathlib
p = pathlib.Path(r'$SettingsPath')
hook = r'$HookScript'
d = json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}
d['hooks'] = {
    'SessionStart': [{'hooks': [{'type': 'command', 'command': f'python "{hook}" session_start', 'timeout': 10}]}],
    'UserPromptSubmit': [{'hooks': [{'type': 'command', 'command': f'python "{hook}" prompt', 'timeout': 10}]}],
    'Stop': [{'hooks': [{'type': 'command', 'command': f'python "{hook}" stop', 'timeout': 10}]}],
}
p.write_text(json.dumps(d, indent=2) + '\n', encoding='utf-8')
print('[OK] Claude Code global hooks installed in', p)
"@
$PyMergeHooks | python -

# 6. Install globally for ChatGPT Codex (~/.codex/AGENTS.md)
New-Item -ItemType Directory -Force -Path $CodexDir | Out-Null
Set-Content -Path (Join-Path $CodexDir "AGENTS.md") -Value $SharedRules -Encoding UTF8
Write-Host "[OK] ChatGPT Codex global rules installed in $CodexDir\AGENTS.md" -ForegroundColor Green

# 7. Install globally for Antigravity (~/.gemini/GEMINI.md and ~/.gemini/config/AGENTS.md)
New-Item -ItemType Directory -Force -Path $GeminiConfigDir | Out-Null
Set-Content -Path (Join-Path $GeminiDir "GEMINI.md") -Value $SharedRules -Encoding UTF8
Set-Content -Path (Join-Path $GeminiConfigDir "AGENTS.md") -Value $SharedRules -Encoding UTF8
Write-Host "[OK] Antigravity global rules installed in $GeminiDir\GEMINI.md and $GeminiConfigDir\AGENTS.md" -ForegroundColor Green

Write-Host ""
Write-Host "=== Final Step: Sign In With YOUR OWN Accounts ===" -ForegroundColor Cyan
if ($ClaudeTier -notin @("free", "skip")) {
    Write-Host "  1. Claude Code:    claude auth login"
}
if ($CodexTier -notin @("free", "skip")) {
    Write-Host "  2. ChatGPT Codex:  npm install -g @openai/codex; codex login"
}
if ($AgyTier -notin @("free", "skip")) {
    Write-Host "  3. Antigravity:    Open Antigravity IDE and sign in with your Google account"
}
Write-Host ""
Write-Host "Restart Claude Code / Codex / Antigravity and open any project folder. Done!" -ForegroundColor Green
