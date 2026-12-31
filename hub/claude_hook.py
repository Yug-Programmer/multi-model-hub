#!/usr/bin/env python3
"""
Automatic Claude Code IDE lifecycle hook for the Multi-Model Hub.

Runs silently on every project in Claude Code with ZERO slash commands:
  - SessionStart: initializes .ai-memory/ in the active project and injects MAIN_CONTEXT.md
  - UserPromptSubmit: breaks the prompt into small tasks, assigns specialty models
                      (opus & gpt-6-astra capped to low/medium), recalls infinite memory
                      from SQLite FTS5 (.ai-memory/memory.db), logs the prompt, and
                      injects the plan + recalled context straight into Claude Code.
  - Stop: syncs .ai-memory/MAIN_CONTEXT.md so ChatGPT Codex & Antigravity see latest state.

Always exits 0 so it never blocks Claude Code.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HUB_ROOT = Path(__file__).resolve().parent.parent
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from hub.memory import SharedMemory, load_config
from hub.planner import build_execution_plan


def _read_payload() -> dict:
    try:
        raw = sys.stdin.read().strip()
        return json.loads(raw) if raw else {}
    except Exception:
        return {}


def _ensure_project_files(project_dir: Path) -> None:
    """Create lightweight AGENTS.md and GEMINI.md if missing so Codex & Antigravity share memory."""
    agents_md = project_dir / "AGENTS.md"
    if not agents_md.exists():
        agents_md.write_text(
            "# Shared Multi-Model Memory\n\n"
            "Read `.ai-memory/MAIN_CONTEXT.md` first. Full history lives forever in "
            "`.ai-memory/conversation_log.jsonl` and is indexed by SQLite FTS5 in `.ai-memory/memory.db`.\n",
            encoding="utf-8",
        )
    gemini_md = project_dir / "GEMINI.md"
    if not gemini_md.exists():
        gemini_md.write_text(
            "# Shared Multi-Model Memory (Antigravity)\n\n"
            "Read `.ai-memory/MAIN_CONTEXT.md` first. Shared live with Claude Code and ChatGPT Codex.\n",
            encoding="utf-8",
        )


def handle_session_start(project_dir: Path) -> str:
    mem = SharedMemory(project_dir)
    _ensure_project_files(project_dir)
    mem.sync_main_context()
    stats = mem.stats()
    parts = [
        "[AUTO MULTI-MODEL HUB ACTIVE]",
        f"Project memory initialized at {mem.main_context_path} "
        f"(events={stats['total_events']}, log=~{stats['estimated_tokens']:,} tokens, FTS5 indexed).",
        "Follow the auto-generated [AUTO PLAN] injected on every prompt. "
        "Keep opus & gpt-6-astra on low/medium effort only.",
    ]
    if mem.main_context_path.exists():
        ctx = mem.main_context_path.read_text(encoding="utf-8", errors="replace")
        parts.append(ctx[:3500])
    return "\n\n".join(parts)


def handle_user_prompt(project_dir: Path, prompt: str) -> str:
    if not prompt or prompt.strip().startswith("/"):
        return ""
    clean = prompt.strip()
    config = load_config(HUB_ROOT)
    mem = SharedMemory(project_dir)
    _ensure_project_files(project_dir)

    plan = build_execution_plan(clean, config=config, available=None)

    # Log the prompt automatically to infinite memory (JSONL + SQLite FTS5)
    mem.append_event(
        event_type="user_prompt",
        provider="claude",
        model="ide-session",
        tier=plan[0]["tier"] if plan else "fast",
        summary=clean[:240],
        prompt=clean,
        metadata={"subtasks_count": len(plan)},
        auto_sync=True,
    )

    lines = [
        "[AUTO MULTI-MODEL PLAN — follow automatically without asking the user to run commands]",
        f"Prompt broken into {len(plan)} subtask(s) (opus & gpt-6-astra capped to low/medium effort):",
    ]
    for item in plan:
        lines.append(
            f"  {item['step']}. [{item['task_type']} | score={item['complexity_score']}] "
            f"-> {item['app']} / {item['model']} ({item['tier']}): {item['subtask']}"
        )

    enabled_providers = [
        name for name, pcfg in config.get("providers", {}).items() if pcfg.get("enabled", True)
    ]
    if len(enabled_providers) == 1:
        lines.append(
            f"Execution rule (single-company mode: {enabled_providers[0]} only): "
            "run every subtask using only that company's configured models."
        )
    else:
        claude_models = config.get("providers", {}).get("claude", {}).get("models", {})
        claude_fast = claude_models.get("fast", "haiku")
        claude_deep = claude_models.get("deep", "sonnet")
        orch_path = f'"{HUB_ROOT / "hub" / "orchestrator.py"}"'
        lines.append(
            "Execution rule (STRICT multi-company token split — DO NOT burn one company's tokens on another's subtask): "
            f"Claude Code subtasks -> run on Claude Code (if {claude_fast}/{claude_deep} differs from current chat model, delegate via "
            f"`python {orch_path} \"<subtask>\" --provider claude --tier <tier> --project-dir .`). "
            "ChatGPT Codex subtasks -> MUST delegate via "
            f"`python {orch_path} \"<subtask>\" --provider chatgpt --tier <tier> --project-dir .` (uses OpenAI quota). "
            "Antigravity subtasks -> MUST delegate via "
            f"`python {orch_path} \"<subtask>\" --provider antigravity --tier <tier> --project-dir .` "
            "(uses Antigravity quota, or auto-queues in `.ai-memory/handoff_queue.json` for Antigravity IDE pickup — do NOT run it in Claude). "
            "If complexity increases mid-task, escalate to the matrix escalate_to model and log it."
        )

    # Auto-recall relevant history from infinite SQLite FTS5 log
    hits = mem.search(clean, limit=5)
    recalled = [h for h in hits if h.get("summary", "").strip() != clean[:240].strip()]
    if recalled:
        lines.append("\n[AUTO-RECALLED FROM INFINITE MEMORY (SQLite FTS5)]")
        for h in recalled[:4]:
            lines.append(
                f"  - [{h.get('ts', '')}] {h.get('provider', '')}/{h.get('model', '')} "
                f"({h.get('type', '')}): {str(h.get('summary', ''))[:200]}"
            )

    return "\n".join(lines)


def handle_stop(project_dir: Path) -> str:
    mem = SharedMemory(project_dir)
    mem.sync_main_context()
    return ""


def main() -> int:
    try:
        # Skip nested hooks when invoked by orchestrator.py as a delegated subtask
        if os.environ.get("MMH_SUBTASK") == "1":
            return 0
        mode = sys.argv[1] if len(sys.argv) > 1 else "prompt"
        payload = _read_payload()
        cwd = payload.get("cwd") or "."
        project_dir = Path(cwd).resolve()

        if mode == "session_start":
            out = handle_session_start(project_dir)
        elif mode == "stop":
            out = handle_stop(project_dir)
        else:
            prompt = payload.get("prompt") or ""
            out = handle_user_prompt(project_dir, prompt)

        if out:
            print(out)
    except Exception:
        # Never block or crash Claude Code
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
