#!/usr/bin/env python3
"""
Antigravity global lifecycle hook wrapper for the Multi-Model Hub.

Reads Antigravity's JSON event payload on stdin, delegates to hub/claude_hook.py
handlers (auto-import history on SessionStart, AI classifier + context-aware
routing + infinite FTS5 recall on UserPromptSubmit, and Stop sync/delegation check),
and ALWAYS outputs valid JSON on stdout so Antigravity never errors.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HUB_ROOT = Path(__file__).resolve().parent.parent
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from hub.claude_hook import handle_session_start, handle_stop, handle_user_prompt


def main() -> int:
    try:
        if os.environ.get("MMH_SUBTASK") == "1":
            print("{}")
            return 0
        mode = sys.argv[1] if len(sys.argv) > 1 else "prompt"
        raw = sys.stdin.read().strip()
        payload = json.loads(raw) if raw else {}
        cwd = payload.get("cwd") or payload.get("workspace") or "."
        project_dir = Path(cwd).resolve()

        if mode == "session_start":
            text = handle_session_start(project_dir)
            print(json.dumps({"additionalContext": text} if text else {}))
        elif mode == "stop":
            out = handle_stop(project_dir, stop_hook_active=bool(payload.get("stop_hook_active", False)))
            if out:
                # handle_stop already returns JSON {"decision": "block", "reason": "..."}
                print(out)
            else:
                print("{}")
        else:
            prompt = payload.get("prompt") or payload.get("userPrompt") or ""
            text = handle_user_prompt(project_dir, prompt)
            print(json.dumps({"additionalContext": text} if text else {}))
    except Exception:
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
