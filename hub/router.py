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
        # System & cloud architecture
        "architecture", "system design", "distributed", "microservice", "microservices",
        "scalable", "scalability", "high availability", "load balancer", "event-driven",
        "consensus", "cqrs", "ddd", "domain driven", "monorepo", "multi-tenant",
        "database schema", "migration plan", "api design", "rfc", "technical spec",
        # Security & auth architecture
        "security", "threat model", "zero trust", "oauth", "oidc", "sso", "saml", "rbac",
        "abac", "encryption", "cryptography", "compliance", "audit", "pentest",
        # DevOps & infrastructure design
        "kubernetes", "k8s", "terraform", "iac", "ci/cd", "cicd", "cloud", "aws", "gcp",
        "azure", "infrastructure", "deployment strategy", "blue-green", "canary",
        # Game architecture
        "multiplayer", "replication", "netcode", "dedicated server", "save system",
        "ecs", "gameplay ability system",
        # AI/ML system design
        "rag pipeline", "agent architecture", "evaluation framework", "mlops",
    ],
    "debugging": [
        # Core bugs & errors
        "bug", "debug", "crash", "error", "exception", "traceback", "stack trace",
        "race condition", "deadlock", "memory leak", "segfault", "null pointer",
        "undefined", "timeout", "hang", "freeze", "broken", "not working", "fix",
        "failing test", "flaky test", "regression", "hotfix", "incident", "outage",
        "500 error", "404", "401", "403", "cors", "ssl error", "build failed",
        "compile error", "syntax error", "type error", "dependency conflict",
        # Game & graphics bugs
        "desync", "clipping", "glitch", "hitreg", "fps drop", "stutter", "frame drop",
        "z-fighting", "artifact", "softlock",
        # Video & audio bugs
        "audio sync", "dropped frames", "render fail", "render crash", "export failed",
        "black screen", "corrupt video", "choppy audio", "muffled audio", "underwater voice",
        # Performance / runtime troubleshooting
        "slow query", "bottleneck", "high cpu", "oom", "out of memory", "latency spike",
    ],
    "refactor": [
        "refactor", "restructure", "clean up", "cleanup", "decouple", "modularize",
        "rewrite", "migrate", "migration", "upgrade", "modernize", "deprecate",
        "extract", "consolidate", "deduplicate", "simplify", "convert", "port",
        "rename across", "technical debt", "tech debt", "code review", "best practices",
        "lint", "formatting rules", "type safety", "strict mode", "design pattern",
    ],
    "ui_frontend": [
        # Web & mobile UI
        "ui", "ux", "css", "scss", "html", "react", "next.js", "nextjs", "vue", "svelte",
        "angular", "tailwind", "component", "components", "layout", "responsive",
        "mobile app", "flutter", "react native", "swiftui", "jetpack compose", "android ui",
        "ios ui", "modal", "navbar", "sidebar", "form", "button", "table", "chart",
        "dashboard", "landing page", "theme", "dark mode", "accessibility", "a11y",
        "design system", "figma", "wireframe", "frontend", "front-end", "svg", "canvas",
        "webgl", "three.js", "framer motion", "gsap",
        # Game visual, 3D & animation
        "animation", "animations", "rig", "rigging", "skeleton", "skeletal", "mesh",
        "material", "materials", "shader", "shaders", "vfx", "particle", "particles",
        "lighting", "hud", "widget", "umg", "cinematic", "cutscene", "sequencer",
        "montage", "blendspace", "3d model", "blender", "fbx", "texture", "textures",
        "sound design", "sfx", "audio cue",
        # Video editing, motion graphics & creative production
        "video editing", "video edit", "b-roll", "broll", "color grading", "color grade",
        "lut", "keyframe", "motion graphics", "lower third", "title card", "thumbnail",
        "storyboard", "shot list", "transition", "transitions", "speed ramp", "timeline",
        "captions", "subtitles", "kinetic typography", "audiogram", "intro", "outro",
        "overlay", "overlays", "green screen", "chroma key", "masking", "roto",
        "rotoscoping", "compositing", "aspect ratio", "reels", "shorts", "tiktok",
        "youtube", "davinci", "davinci resolve", "premiere", "after effects", "capcut",
        "final cut", "remotion", "hyperframes",
    ],
    "backend_code": [
        # Backend, APIs & services
        "api", "rest api", "graphql", "grpc", "endpoint", "route", "server", "backend",
        "back-end", "database", "sql", "postgres", "postgresql", "mysql", "sqlite",
        "mongodb", "redis", "elasticsearch", "orm", "prisma", "sqlalchemy", "auth",
        "jwt", "session", "cookie", "middleware", "webhook", "websocket", "cron",
        "queue", "kafka", "rabbitmq", "celery", "worker", "cache", "caching",
        "rate limit", "pagination", "upload", "storage", "s3", "email", "stripe",
        "payment", "checkout", "notification", "logging", "telemetry", "docker",
        "dockerfile", "compose", "cli", "script", "automation", "scraper", "sdk",
        # Languages & frameworks
        "python", "node", "nodejs", "typescript", "javascript", "fastapi", "django",
        "flask", "express", "nestjs", "go", "golang", "rust", "java", "spring",
        "kotlin", "swift", "c#", "csharp", "cpp", "c++", "php", "laravel", "ruby",
        # Testing
        "unit test", "integration test", "e2e test", "pytest", "jest", "vitest",
        "playwright", "cypress", "mock", "fixture", "test suite",
        # AI / ML implementation
        "llm", "embedding", "embeddings", "vector db", "prompt engineering", "fine-tune",
        "langchain", "mcp", "tool call", "agent",
        # Game logic & engine
        "gameplay", "behavior tree", "blackboard", "state machine", "combat", "inventory",
        "crafting", "weapon", "weapons", "npc", "spawner", "blueprint", "unreal", "ue5",
        "unity", "godot", "gdscript", "collision", "physics", "navmesh",
        "controller", "character", "quest", "dialogue", "loot",
        # Video/audio automation, recording & encoding
        "ffmpeg", "transcribe", "transcription", "whisper", "voiceover", "voice-over",
        "dubbing", "screen recording", "screen record", "obs", "obs studio", "recording",
        "webcam", "microphone", "audio normalize", "loudness", "noise reduction",
        "voice isolation", "podcast", "rough cut", "edl", "render script", "export settings",
        "bitrate", "codec", "h264", "h265", "prores", "youtube upload", "chapters",
        "video script", "video making",
    ],
    "data_math": [
        # Math, algorithms & data science
        "algorithm", "algorithms", "data structure", "optimize", "optimization", "math",
        "equation", "formula", "proof", "statistics", "statistical", "probability",
        "regression", "classification", "clustering", "neural network", "pytorch",
        "tensorflow", "scikit", "pandas", "numpy", "dataframe", "etl", "data pipeline",
        "analytics", "forecast", "simulation", "dataset", "sql query", "query plan",
        "index optimization", "benchmark", "big-o", "time complexity", "space complexity",
        "a/b test", "metric", "kpi", "csv", "excel", "parquet",
        # Game & 3D math
        "inverse kinematics", "raycast", "quaternion", "matrix", "vector math",
        "procedural", "noise", "perlin", "pathfinding", "frame budget", "balancing",
    ],
    "long_context": [
        "entire repo", "whole repo", "all logs", "analyze codebase", "across all files",
        "large document", "summarize history", "cross-file", "roadmap", "full audit",
        "codebase overview", "onboarding", "transcript", "pdf", "full report",
        "compare versions", "release notes", "all sessions", "project history",
        "gap analysis", "documentation audit", "monorepo scan",
        # Video/content planning & audits
        "video transcript", "full transcript", "channel audit", "retention analysis",
        "content calendar", "repurpose video",
    ],
    "quick_qa": [
        "explain", "what is", "what does", "how do i", "how does", "why does",
        "summarize", "summary", "rename", "typo", "comment", "docstring", "format",
        "list", "quick", "translate", "define", "difference between", "example of",
        "regex for", "one-liner", "cheat sheet", "readme", "changelog", "help me understand",
    ],
}

COMPLEXITY_SIGNALS: List[Tuple[str, int]] = [
    (r"\b(architecture|distributed|microservices?|concurrency|deadlock|race condition|security|cryptograph|zero-downtime|zero trust)\b", 28),
    (r"\b(multiplayer|replication|netcode|gameplay ability system|inverse kinematics|procedural generation|kubernetes|terraform)\b", 28),
    (r"\b(refactor|rewrite|migrate|migration|multi-file|entire repo|whole repo|codebase|across all|monorepo)\b", 22),
    (r"\b(production|outage|corrupt|memory leak|performance bottleneck|profiling|high availability|incident|oom)\b", 20),
    (r"\b(animation|animations|rigging|skeletal|behavior tree|combat|crafting|pathfinding|physics|collision|shader|shaders|vfx)\b", 20),
    (r"\b(color grading|compositing|rotoscoping|motion graphics|after effects|davinci resolve|remotion|ffmpeg|whisper)\b", 20),
    (r"\b(rag|fine-tune|neural network|pytorch|tensorflow|etl|data pipeline|vector db|llm|agent)\b", 18),
    (r"\b(auth|oauth|oidc|sso|rbac|abac|encryption|vulnerability|injection|xss|csrf|stripe|payment|webhook|kafka|redis)\b", 18),
    (r"\b(integration|end-to-end|e2e|pipeline|orchestrat|state machine|compiler|docker|ci/cd|aws|gcp|azure|graphql|grpc)\b", 15),
    (r"\b(blueprint|unreal|ue5|unity|godot|weapon|weapons|npc|montage|blendspace|sequencer|cutscene|navmesh|inventory|material)\b", 15),
    (r"\b(video editing|b-roll|rough cut|storyboard|obs|screen recording|transcribe|voiceover|captions|subtitles|thumbnail|prores|codec|bitrate)\b", 15),
    (r"\b(bug|debug|fix|error|crash|exception|test failure|flaky|desync|clipping|glitch|stutter|latency|timeout|500)\b", 12),
    (r"\b(implement|build|create|add feature|endpoint|component|design|dashboard|api|database|unit test|playwright)\b", 10),
    (r"\b(explain|typo|docstring|comment|rename|format|quick|summary|one-liner|what is|define)\b", -12),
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
