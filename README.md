# Multi-Model Hub (Claude Code + ChatGPT Codex + Antigravity)

A zero-dependency Python hub that lets **Claude Code**, **ChatGPT Codex**, and **Antigravity (Gemini)** collaborate on the **same project** with:

1. **Zero-Command Automatic Hooks in Claude Code IDE** (`SessionStart`, `UserPromptSubmit`, `Stop`) — just open any project and chat normally.
2. **Task-Specialty + Complexity Routing** — each subtask is automatically assigned to the **best model for that specific job and complexity level** (not a generic tier-only table).
3. **Automatic Prompt Breakdown & Mid-Task Escalation** — every prompt is split into small subtasks, and if complexity spikes mid-task, it escalates automatically with full handoff notes.
4. **Separate Effort Mode Policy** — keeps **`claude-opus-5-6` (Opus 5.6)**, **`gpt-6-astra`**, **`Gemini Neon`**, and **`Gemini Carbon`** on **`low` / `medium`** mode (default `medium`), while **`Gemini Helium`** runs on **`high`** mode.
5. **Infinite Shared Memory (Survives Past 1M Tokens)** — every project gets:
   - `.ai-memory/MAIN_CONTEXT.md` (compact always-loaded summary shared by all 3 apps)
   - `.ai-memory/conversation_log.jsonl` (append-only permanent history, never deleted)
   - `.ai-memory/memory.db` (SQLite FTS5 BM25 instant recall index across unlimited history)
   - `.ai-memory/checkpoints/` (auto-archived snapshots at `180k` / `800k` tokens)
6. **Subscription-Aware One-Click Friend Installer** (`setup_friend.ps1`) — installs globally into **all 3 apps** (`~/.claude/`, `~/.codex/`, `~/.gemini/`) and tunes models to each person's own subscriptions.

---

## Quick Setup (Windows PowerShell)

1. Clone or download this repo anywhere on your PC.
2. Run the one-click installer:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup_friend.ps1
   ```
   The installer will:
   - Ask your subscription tier for **Claude Code** (`free`/`pro`/`max`/`skip`), **ChatGPT Codex** (`free`/`plus`/`pro`/`skip`), and **Antigravity** (`free`/`pro`/`max`/`skip`).
   - Customize your local `config/models.json` and `specialty_matrix` so no task asks for a model your plan doesn't include.
   - Install global rules/hooks into:
     - **Claude Code**: `~/.claude/CLAUDE.md`, `~/.claude/commands/`, and automatic hooks in `~/.claude/settings.json`
     - **ChatGPT Codex**: `~/.codex/AGENTS.md`
     - **Antigravity**: `~/.gemini/GEMINI.md` and `~/.gemini/config/AGENTS.md`
3. Sign in with **your own accounts**:
   ```powershell
   # Claude Code
   claude auth login

   # ChatGPT Codex (optional)
   npm install -g @openai/codex
   codex login

   # Antigravity (optional)
   # Open Antigravity IDE and sign in with your Google account
   ```
4. Restart Claude Code / Codex / Antigravity and open **any** project folder. Everything works automatically with zero commands.

---

## Task-Specialty Routing Matrix (`config/models.json`)

| Task Type | Low Complexity | Medium Complexity | High Complexity | Escalates To |
| :--- | :--- | :--- | :--- | :--- |
| **Quick Q&A / tiny edits** | `haiku` (Claude) | `Gemini Helium` | `sonnet` (Claude) | `sonnet` |
| **UI / Frontend / CSS** | `Gemini Helium` | `Gemini Neon` | `Gemini Carbon` | `claude-opus-5-6` |
| **Backend APIs / Features** | `haiku` (Claude) | `sonnet` (Claude) | `claude-opus-5-6` | `gpt-6-astra` |
| **Refactoring / Cleanup** | `sonnet` (Claude) | `sonnet` (Claude) | `claude-opus-5-6` | `gpt-6-astra` |
| **Debugging / Race Conditions** | `gpt-5-codex-mini` | `gpt-5-codex` | `gpt-6-astra` | `claude-opus-5-6` |
| **Math / Algorithms / SQL** | `gpt-5-codex-mini` | `gpt-5-codex` | `gpt-6-astra` | `Gemini Carbon` |
| **Architecture / Security** | `sonnet` (Claude) | `claude-opus-5-6` | `gpt-6-astra` | `Gemini Carbon` |
| **Long-Context Repo Audits** | `Gemini Helium` | `Gemini Neon` | `Gemini Carbon` | `claude-opus-5-6` |

---

## Effort Mode Policy (Separate From Task Complexity)

| App | Model | Task Complexity | Effort Mode |
| :--- | :--- | :--- | :--- |
| **Antigravity** | `Gemini Helium` | Low | `high` |
| **Antigravity** | `Gemini Neon` | Medium | `low` / `medium` (default `medium`) |
| **Antigravity** | `Gemini Carbon` | High (top) | `low` / `medium` (default `medium`) |
| **Claude Code** | `claude-opus-5-6` (Opus 5.6) | High (top) | `low` / `medium` (default `medium`) |
| **ChatGPT Codex** | `gpt-6-astra` | High (top) | `low` / `medium` (default `medium`) |

> Note: If your `claude` CLI expects the short alias instead of `claude-opus-5-6`, change `"deep"` in `config/models.json` to `"opus"`.

---

## How Automatic Mode Works in Claude Code IDE

You do **not** need to type slash commands:
- **`SessionStart` hook** (`hub/claude_hook.py session_start`): creates `.ai-memory/`, `AGENTS.md`, and `GEMINI.md` in the active project if missing, and loads `MAIN_CONTEXT.md`.
- **`UserPromptSubmit` hook** (`hub/claude_hook.py prompt`): splits your message into subtasks, assigns specialty models, logs your prompt to infinite memory, recalls matching past turns via SQLite FTS5, and injects `[AUTO MULTI-MODEL PLAN]`.
- **`Stop` hook** (`hub/claude_hook.py stop`): syncs `MAIN_CONTEXT.md` so ChatGPT Codex and Antigravity stay up to date.

---

## Optional CLI Commands

```powershell
# Check detected live CLIs & memory status
python hub/orchestrator.py --status

# Preview breakdown + specialty model assignment without running
python hub/orchestrator.py "Explain app.py, build login UI component, and fix race condition crash" --breakdown --plan-only

# Run subtasks in parallel across available CLIs
python hub/orchestrator.py "Your multi-part task" --breakdown --run-parallel

# Search unlimited project history (SQLite FTS5 BM25)
python hub/memory.py search "OAuth middleware"

# Pin a permanent architectural decision
python hub/memory.py decide --title "Database" --decision "Use PostgreSQL"
```

---

## Repository Structure

```text
multi-model-hub/
  config/models.json         # Specialty matrix, model tiers, effort mode policy
  hub/memory.py              # Append-only log + SQLite FTS5 BM25 + checkpointing
  hub/router.py              # Complexity scorer, specialty router, escalation detector
  hub/planner.py             # Automatic prompt-to-subtask breakdown
  hub/orchestrator.py        # CLI/API runner, parallel execution, mid-task escalation
  hub/claude_hook.py         # Automatic Claude Code lifecycle hooks
  .claude/commands/          # Optional slash commands (/multi-task, /memory-search, /memory-save, /attach-hub)
  setup_friend.ps1           # One-click global installer for all 3 apps + subscription picker
  AGENTS.md / CLAUDE.md / GEMINI.md
```

---

## Privacy & Security Note
Each user signs in with **their own** accounts (`claude auth login`, `codex login`, Antigravity Google login). Never commit `.ai-memory/`, `*.db`, `*.jsonl`, `*.bak`, API keys, or personal tokens.
