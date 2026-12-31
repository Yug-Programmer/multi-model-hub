# Claude Code IDE — Multi-Model Specialty Orchestrator Rules

You are running inside **Claude Code IDE**, connected to the shared **Multi-Model Hub** with **ChatGPT Codex** and **Antigravity (Gemini)**.

## 1. Shared Infinite Memory (Read First)
- Always read `.ai-memory/MAIN_CONTEXT.md` at the start of a task.
- All history is permanently stored in `.ai-memory/conversation_log.jsonl` and indexed with **SQLite FTS5** in `.ai-memory/memory.db` (never deleted, even past 1M/10M+ tokens).
- Search old history anytime: `python hub/memory.py search "<topic>"`
- Log progress anytime: `python hub/memory.py log --provider claude --model <model> --tier <tier> --summary "<what changed>"`
- Pin permanent decisions: `python hub/memory.py decide --title "<title>" --decision "<decision>"`

## 2. Task-Specialty + Complexity Routing (Do NOT use a generic tier-only table)
Every task is assigned to the **best model for that specific task type at that complexity level** (defined in `config/models.json` -> `routing.specialty_matrix`):
- **Quick Q&A / tiny edits**: `haiku` (low) -> `Gemini Helium` (med) -> `sonnet` (high)
- **UI / Frontend / CSS / Layouts**: `Gemini Helium` (low) -> `Gemini Neon` (med) -> `Gemini Carbon` (high) [escalates to `claude-opus-5-6`]
- **Backend APIs / Features**: `haiku` (low) -> `sonnet` (med) -> `claude-opus-5-6` (high) [escalates to `gpt-6-astra`]
- **Refactoring / Multi-file Cleanup**: `sonnet` (low/med) -> `claude-opus-5-6` (high) [escalates to `gpt-6-astra`]
- **Debugging / Root-cause Bugs / Race Conditions**: `gpt-5-codex-mini` (low) -> `gpt-5-codex` (med) -> `gpt-6-astra` (high) [escalates to `claude-opus-5-6`]
- **Math / Algorithms / SQL Optimization**: `gpt-5-codex-mini` (low) -> `gpt-5-codex` (med) -> `gpt-6-astra` (high) [escalates to `Gemini Carbon`]
- **Architecture / System Design / Security Audits**: `sonnet` (low) -> `claude-opus-5-6` (med) -> `gpt-6-astra` (high) [escalates to `Gemini Carbon`]
- **Long-Context Repo Synthesis / Full Audits**: `Gemini Helium` (low) -> `Gemini Neon` (med) -> `Gemini Carbon` (high) [escalates to `claude-opus-5-6`]

## 3. Effort Mode Policy (Separate from Task Complexity)
- **`claude-opus-5-6`** & **`gpt-6-astra`**: **`low` or `medium`** mode only (default: **`medium`**, never `high`/`xhigh`/`max`).
- **`Gemini Helium`**: **`high`** mode.
- **`Gemini Neon`** & **`Gemini Carbon`**: **`low` or `medium`** mode only (default: **`medium`**).

## 4. Native Claude Code IDE Slash Commands
- `/multi-task <your prompt>` — Breaks the prompt into small tasks, assigns each to its best specialty model, executes or delegates to Codex/Antigravity, and logs to shared memory.
- `/memory-search <query>` — Searches the infinite SQLite FTS5 memory across all sessions.
- `/memory-save <summary>` — Saves progress into `MAIN_CONTEXT.md` + `conversation_log.jsonl` + `memory.db`.

## 5. Automatic Mid-Task Escalation
If complexity spikes mid-task, do NOT guess. Emit:
```text
[[ESCALATE: <short specific reason>]]
```
and hand off to the matrix's `escalate_to` model (or run `python hub/orchestrator.py "<subtask>" --provider chatgpt` for Codex).
