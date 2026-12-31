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
import re
import sys
from pathlib import Path

HUB_ROOT = Path(__file__).resolve().parent.parent
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from hub.ai_classifier import build_ai_execution_plan
from hub.import_history import import_into_memory
from hub.memory import SharedMemory, load_config, now_iso as now_iso_str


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

    # Auto-import existing Claude Code & Codex history once per project folder
    marker = mem.mem_dir / ".history_imported"
    import_note = ""
    if not marker.exists():
        try:
            res = import_into_memory(project_dir, max_events=15000)
            marker.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
            if res.get("total_imported", 0) > 0:
                import_note = (
                    f"Auto-imported {res['total_imported']} existing history events "
                    f"(Claude={res['imported_claude']}, Codex={res['imported_codex']}) "
                    f"into this project's isolated .ai-memory/."
                )
        except Exception:
            pass

    mem.sync_main_context()
    stats = mem.stats()
    parts = [
        "[AUTO MULTI-MODEL HUB ACTIVE]",
        f"Project memory initialized at {mem.main_context_path} "
        f"(events={stats['total_events']}, log=~{stats['estimated_tokens']:,} tokens, FTS5 indexed).",
        "Follow the auto-generated [AUTO PLAN] injected on every prompt. "
        "Keep opus & gpt-6.3-astra on low/medium effort only.",
    ]
    if import_note:
        parts.insert(1, import_note)
    if mem.main_context_path.exists():
        ctx = mem.main_context_path.read_text(encoding="utf-8", errors="replace")
        parts.append(ctx[:3500])
    return "\n\n".join(parts)


_CONTINUATION_RE = re.compile(
    r"^(?:continue|go on|keep going|next|proceed|carry on|resume|finish(?:\s+it|\s+that)?|do\s+it|yes|yeah|yep|ok|okay|sure|please continue|now continue)\b",
    re.IGNORECASE,
)


def _get_prev_context(clean: str, mem: SharedMemory) -> tuple[str, bool]:
    """If the user sends a short follow-up like 'continue', return the last substantive prompt."""
    words = clean.split()
    is_followup = bool(_CONTINUATION_RE.match(clean)) or (len(words) <= 5 and not any(ch in clean for ch in "?!"))
    if not is_followup:
        return "", False
    for ev in reversed(mem.read_events()):
        if ev.get("type") == "user_prompt":
            prev = (ev.get("prompt") or ev.get("summary") or "").strip()
            if len(prev.split()) >= 6 and prev.lower() != clean.lower():
                return prev, True
    return "", False


def handle_user_prompt(project_dir: Path, prompt: str) -> str:
    if not prompt or prompt.strip().startswith("/"):
        return ""
    clean = prompt.strip()
    config = load_config(HUB_ROOT)
    mem = SharedMemory(project_dir)
    _ensure_project_files(project_dir)

    prev_context, used_context = _get_prev_context(clean, mem)
    plan, classifier_label = build_ai_execution_plan(
        clean,
        config=config,
        prev_context=prev_context,
        timeout_s=20,
    )

    # Log the prompt automatically to infinite memory (JSONL + SQLite FTS5)
    mem.append_event(
        event_type="user_prompt",
        provider="claude",
        model="ide-session",
        tier=plan[0]["tier"] if plan else "fast",
        summary=clean[:240],
        prompt=clean,
        metadata={
            "subtasks_count": len(plan),
            "used_past_context": used_context,
            "classifier": classifier_label,
        },
        auto_sync=True,
    )

    lines = [
        "[AUTO MULTI-MODEL PLAN — follow automatically without asking the user to run commands]",
        (
            f"Prompt broken into {len(plan)} subtask(s) via {classifier_label} "
            f"({'context-aware from previous task; ' if used_context else ''}"
            "opus & gpt-6.3-astra capped to low/medium effort):"
        ),
    ]
    for item in plan:
        lines.append(
            f"  {item['step']}. [{item['task_type']} | score={item['complexity_score']}] "
            f"-> {item['app']} / {item['model']} ({item['tier']}): {item['subtask']}"
        )

    enabled_providers = [
        name for name, pcfg in config.get("providers", {}).items() if pcfg.get("enabled", True)
    ]
    pending_path = mem.mem_dir / ".pending_delegation.json"
    required_items = [
        item for item in plan
        if item.get("provider") in ("chatgpt", "antigravity") and len(enabled_providers) > 1
    ]
    orch_path = f'"{HUB_ROOT / "hub" / "orchestrator.py"}"'
    if len(enabled_providers) == 1:
        lines.append(
            f"Execution rule (single-company mode: {enabled_providers[0]} only): "
            "run every subtask using only that company's configured models."
        )
        pending_path.unlink(missing_ok=True)
    else:
        lines.append(
            "COMPULSORY EXECUTION RULE (enforced by Stop hook — you MUST execute the delegated command(s) below before finishing):"
        )
        claude_models = config.get("providers", {}).get("claude", {}).get("models", {})
        claude_fast = claude_models.get("fast", "haiku")
        claude_deep = claude_models.get("deep", "claude-opus-5-6")
        lines.append(
            f"  - Claude Code subtasks: run on Claude Code (if {claude_fast}/{claude_deep} differs from current chat model, run "
            f"`python {orch_path} \"<subtask>\" --provider claude --tier <tier> --project-dir .`)."
        )
        pending_entries = []
        for item in required_items:
            safe_sub = item["subtask"].replace('"', "'")[:320]
            cmd = (
                f'python {orch_path} "{safe_sub}" '
                f'--provider {item["provider"]} --tier {item["tier"]} --project-dir .'
            )
            lines.append(f"  - REQUIRED Step {item['step']} ({item['app']} / {item['model']}): `{cmd}`")
            pending_entries.append({
                "step": item["step"],
                "provider": item["provider"],
                "model": item["model"],
                "tier": item["tier"],
                "command": cmd,
            })
        if pending_entries:
            pending_path.write_text(
                json.dumps(
                    {
                        "ts": now_iso_str(),
                        "required": pending_entries,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
        else:
            pending_path.unlink(missing_ok=True)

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


def handle_stop(project_dir: Path, stop_hook_active: bool = False) -> str:
    mem = SharedMemory(project_dir)
    mem.sync_main_context()
    pending_path = mem.mem_dir / ".pending_delegation.json"
    if not pending_path.exists():
        return ""
    if stop_hook_active:
        # Never loop infinitely if Claude already retried once after blocking
        pending_path.unlink(missing_ok=True)
        return ""
    try:
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
        since_ts = pending.get("ts", "")
        required = pending.get("required", [])
    except Exception:
        pending_path.unlink(missing_ok=True)
        return ""
    if not required:
        pending_path.unlink(missing_ok=True)
        return ""

    # Check which required providers were actually invoked via orchestrator.py since this prompt
    invoked_providers = set()
    for ev in mem.read_events():
        if ev.get("ts", "") >= since_ts and ev.get("type") in ("task_start", "model_turn"):
            prov = ev.get("provider", "")
            if prov:
                invoked_providers.add(prov)

    missing = [r for r in required if r.get("provider") not in invoked_providers]
    if not missing:
        pending_path.unlink(missing_ok=True)
        return ""

    cmds = "\n".join(f"- {m['command']}" for m in missing)
    reason = (
        "COMPULSORY MULTI-MODEL SYSTEM: You did not delegate the required subtask(s) to "
        + ", ".join(sorted({m['provider'] for m in missing}))
        + ". Run these command(s) now via Bash, incorporate their results, then finish:\n"
        + cmds
    )
    return json.dumps({"decision": "block", "reason": reason})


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
            out = handle_stop(project_dir, stop_hook_active=bool(payload.get("stop_hook_active", False)))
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
