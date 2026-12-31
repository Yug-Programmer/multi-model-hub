#!/usr/bin/env python3
"""
Import historical Claude Code & ChatGPT Codex session memories for a project
into its isolated .ai-memory/ (conversation_log.jsonl + SQLite FTS5 memory.db + MAIN_CONTEXT.md).

Cleanly skips tool calls/outputs, injected system blocks, and duplicate events.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from hub.memory import SharedMemory


_SKIP_PREFIXES = (
    "<environment_context>",
    "<permissions",
    "<collaboration_mode",
    "<system",
    "# AGENTS.md",
    "You are part of a collaborative multi-model",
    "[AUTO MULTI-MODEL PLAN",
    "Base directory for this skill:",
)


def _clean_text(text: str, max_len: int = 1200) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    if not t or any(t.startswith(p) for p in _SKIP_PREFIXES):
        return ""
    if "=== MAIN_CONTEXT.md ===" in t:
        return ""
    return t[:max_len]


def _extract_claude_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "\n".join(parts)
    return ""


def _claude_project_dir(project_dir: Path) -> Path:
    # Claude Code encodes E:\ElectricDreamsEnv -> E--ElectricDreamsEnv
    encoded = str(project_dir).replace(":\\", "--").replace(":/", "--").replace("\\", "-").replace("/", "-")
    return Path.home() / ".claude" / "projects" / encoded


def collect_claude_events(project_dir: Path) -> List[Dict[str, Any]]:
    c_dir = _claude_project_dir(project_dir)
    if not c_dir.exists():
        return []
    out: List[Dict[str, Any]] = []
    for jf in sorted(c_dir.glob("*.jsonl")):
        try:
            with jf.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    rtype = rec.get("type")
                    ts = rec.get("timestamp") or rec.get("ts") or ""
                    msg = rec.get("message") or {}
                    if rtype == "user" and not rec.get("isMeta"):
                        txt = _clean_text(_extract_claude_text(msg.get("content")), max_len=1500)
                        if len(txt) < 8:
                            continue
                        out.append({
                            "ts": ts,
                            "type": "history_user",
                            "provider": "claude",
                            "model": "claude-history",
                            "tier": "balanced",
                            "summary": txt[:240],
                            "prompt": txt,
                            "metadata": {"source": "claude_session", "file": jf.name},
                        })
                    elif rtype == "assistant":
                        txt = _clean_text(_extract_claude_text(msg.get("content")), max_len=1200)
                        if len(txt) < 20:
                            continue
                        model = msg.get("model") or "claude-history"
                        out.append({
                            "ts": ts,
                            "type": "history_assistant",
                            "provider": "claude",
                            "model": str(model),
                            "tier": "balanced",
                            "summary": txt[:240],
                            "response": txt,
                            "metadata": {"source": "claude_session", "file": jf.name},
                        })
        except OSError:
            continue
    return out


def collect_codex_events(project_dir: Path) -> List[Dict[str, Any]]:
    codex_root = Path.home() / ".codex" / "sessions"
    if not codex_root.exists():
        return []
    target_lower = str(project_dir).lower().rstrip("\\/")
    out: List[Dict[str, Any]] = []
    for jf in sorted(codex_root.rglob("*.jsonl")):
        try:
            with jf.open("r", encoding="utf-8", errors="replace") as f:
                first = f.readline()
                if target_lower not in first.lower().replace("\\\\", "\\"):
                    continue
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    ts = rec.get("timestamp") or ""
                    if rec.get("type") != "response_item":
                        continue
                    payload = rec.get("payload") or {}
                    if payload.get("type") != "message":
                        continue
                    role = payload.get("role")
                    content = payload.get("content") or []
                    text_parts = [
                        str(c.get("text", ""))
                        for c in content
                        if isinstance(c, dict) and c.get("type") in ("input_text", "output_text", "text")
                    ]
                    txt = _clean_text("\n".join(text_parts), max_len=1500 if role == "user" else 1200)
                    if role == "user" and len(txt) >= 8:
                        out.append({
                            "ts": ts,
                            "type": "history_user",
                            "provider": "chatgpt",
                            "model": "codex-history",
                            "tier": "balanced",
                            "summary": txt[:240],
                            "prompt": txt,
                            "metadata": {"source": "codex_session", "file": jf.name},
                        })
                    elif role == "assistant" and len(txt) >= 20:
                        out.append({
                            "ts": ts,
                            "type": "history_assistant",
                            "provider": "chatgpt",
                            "model": "codex-history",
                            "tier": "balanced",
                            "summary": txt[:240],
                            "response": txt,
                            "metadata": {"source": "codex_session", "file": jf.name},
                        })
        except OSError:
            continue
    return out


def _fingerprint(ev: Dict[str, Any]) -> str:
    body = (ev.get("provider", "") + "|" + ev.get("type", "") + "|" + ev.get("summary", "")).lower()
    return hashlib.sha1(body.encode("utf-8", errors="ignore")).hexdigest()[:16]


def import_into_memory(project_dir: Path, max_events: int = 2000) -> Dict[str, Any]:
    mem = SharedMemory(project_dir)
    existing = mem.read_events()
    seen: Set[str] = {_fingerprint(e) for e in existing}

    claude_evs = collect_claude_events(project_dir)
    codex_evs = collect_codex_events(project_dir)
    combined = sorted(claude_evs + codex_evs, key=lambda e: e.get("ts", ""))

    # Keep most recent max_events if massive
    if len(combined) > max_events:
        combined = combined[-max_events:]

    added_claude = 0
    added_codex = 0
    to_append: List[Dict[str, Any]] = []
    for ev in combined:
        fp = _fingerprint(ev)
        if fp in seen:
            continue
        seen.add(fp)
        to_append.append(ev)
        if ev["provider"] == "claude":
            added_claude += 1
        elif ev["provider"] == "chatgpt":
            added_codex += 1

    if to_append:
        with mem.log_path.open("a", encoding="utf-8") as f:
            for ev in to_append:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        mem.rebuild_index()
        mem.sync_main_context()

    return {
        "project_dir": str(project_dir),
        "found_claude": len(claude_evs),
        "found_codex": len(codex_evs),
        "imported_claude": added_claude,
        "imported_codex": added_codex,
        "total_imported": len(to_append),
        "total_events_now": len(existing) + len(to_append),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Import old Claude & Codex memories into .ai-memory/")
    parser.add_argument("--project-dir", required=True, help="Target project directory")
    parser.add_argument("--max-events", type=int, default=2000)
    args = parser.parse_args()
    result = import_into_memory(Path(args.project_dir).resolve(), max_events=args.max_events)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
