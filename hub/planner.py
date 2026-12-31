#!/usr/bin/env python3
"""
Automatic prompt breakdown and per-subtask model assignment.

Splits any user prompt into small, actionable subtasks and appoints the best
provider & model tier (fast / balanced / deep) to each subtask individually
based on task type and complexity score.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from hub.memory import load_config
from hub.router import detect_available_providers, route_task


_LIST_PREFIX = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_CLAUSE_SPLIT = re.compile(
    r"(?:\s*;\s*|\s+then\s+|\s+after that\s+|\s+and then\s+|\s+also\s+|,\s+and\s+|,\s+(?=(?:build|create|write|add|implement|fix|debug|refactor|design|update|test|deploy|optimize|explain|summarize|document|migrate|review|secure)\b)|\s+and\s+(?=(?:build|create|write|add|implement|fix|debug|refactor|design|update|test|deploy|optimize|explain|summarize|document|migrate|review|secure)\b))",
    re.IGNORECASE,
)


def split_prompt_into_subtasks(prompt: str, max_subtasks: int = 8) -> List[str]:
    """
    Breaks a prompt into clean small tasks:
    1. Respects explicit bullet / numbered lists first.
    2. Splits multi-sentence / multi-clause prompts on action verbs and connectors.
    3. Keeps single focused prompts as 1 subtask.
    """
    text = prompt.strip()
    if not text:
        return []

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    list_items = [_LIST_PREFIX.sub("", ln).strip() for ln in lines if _LIST_PREFIX.match(ln)]
    if len(list_items) >= 2:
        return [item.rstrip(".,;") for item in list_items if len(item) >= 4][:max_subtasks]

    # Try sentence splitting first
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]
    raw_parts: List[str] = []
    for sent in sentences:
        clauses = [c.strip(" ,.;") for c in _CLAUSE_SPLIT.split(sent) if c.strip(" ,.;")]
        if len(clauses) >= 2:
            raw_parts.extend(clauses)
        else:
            raw_parts.append(sent.rstrip("."))

    # Filter tiny fragments and deduplicate while preserving order
    seen = set()
    subtasks: List[str] = []
    for part in raw_parts:
        clean = _LIST_PREFIX.sub("", part).strip()
        if len(clean) < 5:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            subtasks.append(clean)

    if not subtasks:
        return [text]
    return subtasks[:max_subtasks]


def build_execution_plan(
    prompt: str,
    config: Dict[str, Any],
    available: Optional[Dict[str, str]] = None,
    max_subtasks: int = 8,
) -> List[Dict[str, Any]]:
    """
    Breaks `prompt` into subtasks and appoints a provider/model/tier to each.
    """
    subtasks = split_prompt_into_subtasks(prompt, max_subtasks=max_subtasks)
    plan: List[Dict[str, Any]] = []
    for idx, subtask in enumerate(subtasks, start=1):
        route = route_task(task=subtask, config=config, available=available)
        plan.append(
            {
                "step": idx,
                "subtask": subtask,
                "task_type": route.task_type,
                "complexity_score": route.score,
                "tier": route.tier,
                "provider": route.provider,
                "app": config["providers"][route.provider].get("app_name", route.provider),
                "model": route.model,
                "reasons": route.reasons,
            }
        )
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description="Break any prompt into small tasks and appoint models")
    parser.add_argument("prompt", help="Prompt to decompose")
    parser.add_argument("--max-subtasks", type=int, default=8)
    parser.add_argument("--live-only", action="store_true", help="Restrict assignment to live detected CLIs/APIs")
    args = parser.parse_args()

    config = load_config(ROOT_DIR)
    available = detect_available_providers(config) if args.live_only else None
    plan = build_execution_plan(args.prompt, config=config, available=available, max_subtasks=args.max_subtasks)
    print(json.dumps({"original_prompt": args.prompt, "subtasks_count": len(plan), "plan": plan}, indent=2))


if __name__ == "__main__":
    main()
