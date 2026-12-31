#!/usr/bin/env python3
"""
Complexity-aware task router and mid-task escalation detector.

Assigns each task to:
  - task_type (quick_qa, ui_frontend, backend_code, refactor, debugging, architecture, data_math, general)
  - tier (fast -> balanced -> deep)
  - provider (claude, chatgpt, antigravity) based on task preference and availability

Detects when a model should automatically escalate mid-task to a stronger tier/model.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


TASK_KEYWORDS: Dict[str, List[str]] = {
    "architecture": [
        "architecture", "system design", "distributed", "microservice", "scalable",
        "database schema", "migration plan", "multi-tenant", "event-driven", "consensus",
        "multiplayer", "replication", "netcode", "dedicated server", "save system",
        "ecs", "gameplay ability system",
    ],
    "debugging": [
        "bug", "debug", "crash", "error", "exception", "stack trace", "race condition",
        "deadlock", "memory leak", "segfault", "broken", "not working", "fix",
        "desync", "clipping", "glitch", "hitreg", "fps drop", "stutter", "freeze",
    ],
    "refactor": [
        "refactor", "restructure", "clean up", "decouple", "modularize", "rewrite",
        "migrate", "convert", "rename across",
    ],
    "ui_frontend": [
        "ui", "ux", "css", "html", "react", "next.js", "tailwind", "component",
        "layout", "responsive", "animation", "animations", "modal", "dashboard", "frontend",
        "rig", "rigging", "skeleton", "skeletal", "mesh", "material", "shader", "shaders",
        "vfx", "particle", "particles", "lighting", "hud", "widget", "umg", "cinematic",
        "cutscene", "sequencer", "montage", "blendspace", "3d model", "blender", "fbx", "texture",
    ],
    "backend_code": [
        "api", "endpoint", "server", "backend", "database", "sql", "auth", "jwt",
        "middleware", "webhook", "python", "node", "fastapi", "express",
        "gameplay", "behavior tree", "blackboard", "state machine", "combat", "inventory",
        "crafting", "weapon", "weapons", "npc", "spawner", "blueprint", "unreal", "ue5",
        "unity", "godot", "gdscript", "csharp", "collision", "physics", "navmesh",
        "controller", "character",
    ],
    "data_math": [
        "algorithm", "optimize", "math", "proof", "statistics", "probability",
        "regression", "dataset", "sql query", "benchmark", "complexity",
        "inverse kinematics", "raycast", "quaternion", "procedural", "pathfinding",
        "frame budget",
    ],
    "long_context": [
        "entire repo", "whole repo", "all logs", "analyze codebase", "across all files",
        "large document", "summarize history", "cross-file", "roadmap", "full audit",
    ],
    "quick_qa": [
        "explain", "what is", "how do i", "summarize", "rename", "typo",
        "comment", "docstring", "format", "list", "quick",
    ],
}

COMPLEXITY_SIGNALS: List[Tuple[str, int]] = [
    (r"\b(architecture|distributed|concurrency|deadlock|race condition|security|cryptograph|zero-downtime)\b", 28),
    (r"\b(multiplayer|replication|netcode|gameplay ability system|inverse kinematics|procedural generation)\b", 28),
    (r"\b(refactor|rewrite|migrate|multi-file|entire repo|codebase|across all)\b", 22),
    (r"\b(production|outage|corrupt|memory leak|performance bottleneck|profiling)\b", 20),
    (r"\b(animation|animations|rigging|skeletal|behavior tree|combat|crafting|pathfinding|physics|collision|shader|shaders|vfx)\b", 20),
    (r"\b(auth|oauth|rbac|encryption|vulnerability|injection|xss|csrf)\b", 18),
    (r"\b(integration|end-to-end|pipeline|orchestrat|state machine|compiler)\b", 15),
    (r"\b(blueprint|unreal|ue5|unity|godot|weapon|weapons|npc|montage|blendspace|sequencer|cutscene|navmesh|inventory|material)\b", 15),
    (r"\b(bug|debug|fix|error|crash|exception|test failure|desync|clipping|glitch|stutter)\b", 12),
    (r"\b(implement|build|create|add feature|endpoint|component|design)\b", 10),
    (r"\b(explain|typo|docstring|comment|rename|format|quick)\b", -12),
]


@dataclass
class RouteDecision:
    task_type: str
    score: int
    tier: str
    provider: str
    model: str
    reasons: List[str] = field(default_factory=list)


def detect_available_providers(config: Dict[str, Any]) -> Dict[str, str]:
    """
    Returns {provider_name: mode} for providers ready to run live ('cli', 'fallback_cli', or 'api').
    CLI/app mode is checked first so subscriptions (Claude Code, ChatGPT Codex, Antigravity)
    work without API keys.
    """
    available: Dict[str, str] = {}
    for name, pcfg in config.get("providers", {}).items():
        if not pcfg.get("enabled", True):
            continue
        pref = pcfg.get("preferred_mode", "cli")
        cli_cmd = pcfg.get("cli_command", [])
        cli_ok = bool(cli_cmd) and shutil.which(cli_cmd[0]) is not None
        fb_cli_cmd = pcfg.get("fallback_cli_command", [])
        fb_cli_ok = bool(fb_cli_cmd) and shutil.which(fb_cli_cmd[0]) is not None
        env_key = pcfg.get("env_key", "")
        api_ok = bool(env_key and os.environ.get(env_key))

        if pref == "cli":
            if cli_ok:
                available[name] = "cli"
            elif fb_cli_ok:
                available[name] = "fallback_cli"
            elif api_ok:
                available[name] = "api"
        elif api_ok:
            available[name] = "api"
        elif cli_ok:
            available[name] = "cli"
        elif fb_cli_ok:
            available[name] = "fallback_cli"
    return available


def classify_task(task: str) -> str:
    text = task.lower()
    scores: Dict[str, int] = {}
    for ttype, keywords in TASK_KEYWORDS.items():
        score = 0
        for kw in keywords:
            pattern = r"\b" + re.escape(kw) + r"\b"
            if re.search(pattern, text):
                score += 1
        if score > 0:
            scores[ttype] = score
    if not scores:
        return "general"
    return max(scores.items(), key=lambda kv: kv[1])[0]


def score_complexity(
    task: str,
    prior_failures: int = 0,
    files_mentioned: int = 0,
) -> Tuple[int, List[str]]:
    text = task.lower()
    score = 15  # base score
    reasons: List[str] = []

    for pattern, delta in COMPLEXITY_SIGNALS:
        if re.search(pattern, text):
            score += delta
            if delta > 0:
                reasons.append(f"+{delta} signal({pattern})")
            else:
                reasons.append(f"{delta} signal(simple)")

    # Estimate file references (e.g. foo.py, src/bar.ts)
    detected_files = len(re.findall(r"[\w./\\-]+\.(?:py|ts|tsx|js|jsx|json|yaml|yml|md|sql|go|rs)", task))
    total_files = max(files_mentioned, detected_files)
    if total_files >= 4:
        score += 22
        reasons.append(f"+22 multi-file({total_files})")
    elif total_files >= 2:
        score += 10
        reasons.append(f"+10 few-files({total_files})")

    # Long/detailed prompts tend to carry more constraints
    words = len(task.split())
    if words > 180:
        score += 15
        reasons.append(f"+15 long-prompt({words}w)")
    elif words > 80:
        score += 8
        reasons.append(f"+8 detailed-prompt({words}w)")

    if prior_failures > 0:
        bump = min(40, prior_failures * 20)
        score += bump
        reasons.append(f"+{bump} prior-failures({prior_failures})")

    score = max(0, min(100, score))
    return score, reasons


def pick_tier(score: int, config: Dict[str, Any]) -> str:
    thresholds = config["routing"]["tier_thresholds"]
    if score >= thresholds["deep_min_score"]:
        return "deep"
    if score >= thresholds["balanced_min_score"]:
        return "balanced"
    return "fast"


def next_tier(current_tier: str, config: Dict[str, Any]) -> Optional[str]:
    tiers = config["tiers"]
    if current_tier not in tiers:
        return None
    idx = tiers.index(current_tier)
    if idx + 1 < len(tiers):
        return tiers[idx + 1]
    return None


def route_task(
    task: str,
    config: Dict[str, Any],
    available: Optional[Dict[str, str]] = None,
    forced_provider: Optional[str] = None,
    forced_tier: Optional[str] = None,
    prior_failures: int = 0,
    files_mentioned: int = 0,
    exclude_providers: Optional[List[str]] = None,
) -> RouteDecision:
    task_type = classify_task(task)
    score, reasons = score_complexity(task, prior_failures=prior_failures, files_mentioned=files_mentioned)
    tier = forced_tier or pick_tier(score, config)
    tier_to_level = {"fast": "low", "balanced": "medium", "deep": "high"}
    level = tier_to_level.get(tier, "medium")

    matrix = config.get("routing", {}).get("specialty_matrix", {})
    spec = matrix.get(task_type) or matrix.get("general") or {}
    choice = spec.get(level) or spec.get("medium") or {}
    exclude = set(exclude_providers or [])

    provider: Optional[str] = None
    model: Optional[str] = None

    if forced_provider and forced_provider in config["providers"]:
        provider = forced_provider
        model = config["providers"][provider]["models"][tier]
        reasons.append(f"forced_provider={provider}")
    elif choice:
        cand_provider = choice.get("provider")
        cand_model = choice.get("model")
        why = choice.get("why", "")

        # Escalation or excluded primary -> use explicit specialty escalate_to target first
        esc_target = spec.get("escalate_to", {})
        if (cand_provider in exclude or (available is not None and cand_provider not in available)) and esc_target:
            esc_p = esc_target.get("provider")
            if esc_p and esc_p not in exclude and (available is None or esc_p in available):
                provider = esc_p
                model = esc_target.get("model") or config["providers"][esc_p]["models"][tier]
                reasons.append(f"specialty_escalate={provider}/{model} ({task_type})")

        if provider is None and cand_provider and (available is None or cand_provider in available) and cand_provider not in exclude:
            provider = cand_provider
            model = cand_model or config["providers"][cand_provider]["models"][tier]
            reasons.append(f"specialty_best={provider}/{model} ({task_type}/{level}): {why}")

        # Fallback if primary specialty app isn't live on this machine
        if provider is None and available is not None:
            for alt in ("claude", "chatgpt", "antigravity"):
                if alt in available and alt not in exclude:
                    provider = alt
                    model = config["providers"][alt]["models"][tier]
                    reasons.append(f"live_fallback={alt}/{model} (preferred {cand_provider} unavailable)")
                    break

    if provider is None:
        provider = "claude"
        model = config["providers"][provider]["models"][tier]
        reasons.append(f"default={provider}/{model}")

    return RouteDecision(
        task_type=task_type,
        score=score,
        tier=tier,
        provider=provider,
        model=model or config["providers"][provider]["models"][tier],
        reasons=reasons,
    )


def should_escalate(
    response_text: str,
    verify_passed: Optional[bool],
    config: Dict[str, Any],
) -> Tuple[bool, str]:
    """
    Determines whether the orchestrator should automatically upgrade to a stronger model.
    """
    esc = config["routing"]["escalation"]

    if verify_passed is False:
        return True, "verification command failed"

    for marker in esc.get("escalate_markers", []):
        if marker.lower() in response_text.lower():
            m = re.search(r"\[\[ESCALATE:\s*([^\]]+)\]\]", response_text, re.IGNORECASE)
            detail = m.group(1).strip() if m else f"marker {marker} detected"
            return True, detail

    lower = response_text.lower()
    hits = [u for u in esc.get("uncertainty_markers", []) if u in lower]
    if len(hits) >= 2:
        return True, f"high uncertainty markers detected ({', '.join(hits[:2])})"

    return False, ""
