#!/usr/bin/env python3
"""
Fast AI prompt classifier & subtask planner (Option A).

Uses a lightweight, low-cost model (claude haiku, fallback codex gpt-6-luna)
to semantically break down every user prompt into subtasks, pick the true
task_type specialty, and assign an accurate 0-100 complexity_score based on
meaning and prior conversation context (no keyword blind spots).

Always sets MMH_SUBTASK=1 so hooks never recurse, and falls back cleanly
to the local keyword planner on any timeout or error so IDE hooks never fail.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from hub.planner import build_execution_plan
from hub.router import pick_tier

VALID_TYPES = {
    "quick_qa",
    "ui_frontend",
    "backend_code",
    "refactor",
    "debugging",
    "data_math",
    "architecture",
    "long_context",
    "general",
}

CLASSIFIER_PROMPT = """You are a strict JSON task router for a multi-model engineering team.
Break the USER PROMPT into 1 to 5 small, concrete subtasks.
For each subtask, judge its TRUE engineering/creative meaning and difficulty (do NOT rely on keywords):
- task_type must be one of: quick_qa, ui_frontend, backend_code, refactor, debugging, data_math, architecture, long_context, general
  * ui_frontend: UI/UX, web/mobile layouts, CSS, 3D/animation/rigging/shaders/VFX, video editing/trailers/cutscenes/color grading/motion graphics/captions/thumbnails
  * backend_code: APIs, gameplay logic, weapons/crafting/AI behavior trees, engine scripting (UE5/Unity/Godot), ffmpeg/Whisper/OBS/recording scripts, tests, AI/RAG code
  * refactor: code cleanup, migrations, multi-file restructuring, tech debt
  * debugging: bugs, crashes, errors, audio/video sync issues, race conditions, flaky tests, performance bottlenecks
  * data_math: algorithms, math, IK, pathfinding, raycasting, ML training, SQL/query optimization, analytics
  * architecture: system/cloud/security design, multiplayer/replication/netcode, large multi-system specs
  * long_context: whole-repo audits, transcripts, roadmaps, summarizing large history/docs
  * quick_qa: simple questions, explanations, typos, short text/lyrics/one-liners
  * general: anything else
- complexity_score: integer 0-100
  * 0-29 (fast): simple/short/text-only/tiny tweak
  * 30-64 (balanced): real feature, animation/trailer design, script, moderate debugging
  * 65-100 (deep): hard architecture, complex multi-system production work (e.g. full 3-min GTA-6-style trailer across an entire island, multiplayer netcode, major refactor, hard root-cause bug)

Reply with ONLY raw valid JSON (no markdown fences, no commentary):
{"subtasks":[{"subtask":"...","task_type":"...","complexity_score":45,"reason":"..."}]}
"""


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and isinstance(data.get("subtasks"), list):
            return data
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict) and isinstance(data.get("subtasks"), list):
                return data
        except json.JSONDecodeError:
            pass
    return None


def _run_classifier_cli(full_prompt: str, config: Dict[str, Any], timeout_s: int = 20) -> tuple[Optional[str], str]:
    child_env = os.environ.copy()
    child_env["MMH_SUBTASK"] = "1"

    # Prefer fast Claude haiku CLI
    claude_cfg = config.get("providers", {}).get("claude", {})
    claude_bin = shutil.which("claude")
    if claude_cfg.get("enabled", True) and claude_bin:
        model = claude_cfg.get("models", {}).get("fast", "haiku")
        cmd = [claude_bin, "-p", "--model", model]
        try:
            proc = subprocess.run(
                cmd,
                input=full_prompt,
                env=child_env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip(), f"ai:claude/{model}"
        except Exception:
            pass

    # Fallback to fast ChatGPT Codex CLI (gpt-6-luna)
    codex_cfg = config.get("providers", {}).get("chatgpt", {})
    codex_bin = shutil.which("codex")
    if codex_cfg.get("enabled", True) and codex_bin:
        model = codex_cfg.get("models", {}).get("fast", "gpt-6-luna")
        cmd = [codex_bin, "exec", "--skip-git-repo-check", "--model", model]
        try:
            proc = subprocess.run(
                cmd,
                input=full_prompt,
                env=child_env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip(), f"ai:chatgpt/{model}"
        except Exception:
            pass

    return None, "keyword_fallback"


def _map_ai_subtask(
    idx: int,
    item: Dict[str, Any],
    config: Dict[str, Any],
    classifier_label: str,
) -> Dict[str, Any]:
    task_type = str(item.get("task_type", "general")).strip().lower()
    if task_type not in VALID_TYPES:
        task_type = "general"
    try:
        score = max(0, min(100, int(round(float(item.get("complexity_score", 25))))))
    except (TypeError, ValueError):
        score = 25

    tier = pick_tier(score, config)
    level = {"fast": "low", "balanced": "medium", "deep": "high"}.get(tier, "medium")

    matrix = config.get("routing", {}).get("specialty_matrix", {})
    spec = matrix.get(task_type) or matrix.get("general") or {}
    choice = spec.get(level) or spec.get("medium") or {}

    providers = config.get("providers", {})
    provider = choice.get("provider", "claude")
    if not providers.get(provider, {}).get("enabled", True):
        for alt in ("claude", "chatgpt", "antigravity"):
            if providers.get(alt, {}).get("enabled", True):
                provider = alt
                break
        model = providers[provider]["models"][tier]
    else:
        model = choice.get("model") or providers[provider]["models"][tier]

    reason = str(item.get("reason", "")).strip()
    return {
        "step": idx,
        "subtask": str(item.get("subtask", "")).strip()[:400],
        "task_type": task_type,
        "complexity_score": score,
        "tier": tier,
        "provider": provider,
        "app": providers[provider].get("app_name", provider),
        "model": model,
        "reasons": [f"{classifier_label}: {reason}" if reason else classifier_label],
    }


def build_ai_execution_plan(
    prompt: str,
    config: Dict[str, Any],
    prev_context: str = "",
    timeout_s: int = 20,
    max_subtasks: int = 5,
) -> tuple[List[Dict[str, Any]], str]:
    """
    Semantically decomposes and scores `prompt` with a fast AI model.
    Returns (plan, classifier_label). Falls back to keyword planner on failure.
    """
    parts = [CLASSIFIER_PROMPT]
    if prev_context:
        parts.append(f"PREVIOUS TASK CONTEXT:\n{prev_context[:1000]}")
    parts.append(f"USER PROMPT:\n{prompt[:2000]}")
    full_prompt = "\n\n".join(parts)

    raw_out, label = _run_classifier_cli(full_prompt, config=config, timeout_s=timeout_s)
    if raw_out:
        parsed = _extract_json(raw_out)
        if parsed and parsed.get("subtasks"):
            plan: List[Dict[str, Any]] = []
            for idx, item in enumerate(parsed["subtasks"][:max_subtasks], start=1):
                if isinstance(item, dict) and str(item.get("subtask", "")).strip():
                    plan.append(_map_ai_subtask(idx, item, config=config, classifier_label=label))
            if plan:
                return plan, label

    # Guaranteed safe fallback to instant local keyword planner
    fallback_text = f"{prev_context} (Follow-up: {prompt})" if prev_context else prompt
    return build_execution_plan(fallback_text, config=config, available=None), "keyword_fallback"


if __name__ == "__main__":
    test_prompt = " ".join(sys.argv[1:]).strip()
    if not test_prompt:
        print("Usage: python hub/ai_classifier.py <prompt>")
        raise SystemExit(1)
    from hub.memory import load_config
    cfg = load_config(ROOT_DIR)
    plan, label = build_ai_execution_plan(test_prompt, config=cfg)
    print(json.dumps({"classifier": label, "subtasks_count": len(plan), "plan": plan}, indent=2))
