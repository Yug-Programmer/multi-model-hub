#!/usr/bin/env python3
"""
Multi-model orchestrator for Claude, ChatGPT, and Antigravity.

Features:
- Routes tasks to the best provider & tier based on task requirements and complexity.
- Automatically escalates mid-task (fast -> balanced -> deep, optionally across providers)
  when a model outputs [[ESCALATE: reason]], shows high uncertainty, or fails a verify command.
- Logs every turn, routing decision, and escalation handoff into .ai-memory/ so context is
  shared across all apps and never lost past 1M tokens.
- Supports running multiple independent subtasks in parallel (--parallel).
- Works with CLI adapters (claude, codex, gemini), HTTP API adapters (pure stdlib urllib),
  and --dry-run simulation mode (zero API cost).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from hub.memory import SharedMemory, file_lock, load_config
from hub.planner import build_execution_plan
from hub.router import (
    RouteDecision,
    detect_available_providers,
    next_tier,
    route_task,
    should_escalate,
)

SYSTEM_PROTOCOL = """You are part of a collaborative multi-model engineering team (Claude, ChatGPT, Antigravity).
You share one persistent memory file (.ai-memory/MAIN_CONTEXT.md) and an infinite append-only log (.ai-memory/conversation_log.jsonl).

Escalation rule:
If at any point during this task you realize the complexity exceeds your current tier, hits subtle multi-file/architectural ambiguity, or you cannot confidently finish it, DO NOT guess. Start your reply with:
[[ESCALATE: <short specific reason>]]
followed by what you already discovered or completed so the next stronger model can continue seamlessly.
"""


_QUOTA_ERROR_PATTERNS = (
    "usage limit",
    "rate limit",
    "quota",
    "limit reached",
    "429",
    "too many requests",
    "try again in",
    "resets at",
    "out of credits",
    "exceeded your current quota",
    "capacity",
    "overloaded",
)


def is_quota_error(err: Exception | str) -> bool:
    low = str(err).lower()
    return any(p in low for p in _QUOTA_ERROR_PATTERNS)


def call_cli(
    command: List[str],
    prompt: str,
    cwd: Path,
    timeout_s: int = 180,
    prompt_mode: str = "stdin",
    prompt_flag: str = "-p",
) -> str:
    resolved = shutil.which(command[0]) or command[0]
    if resolved.lower().endswith(".ps1"):
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", resolved] + list(command[1:])
    else:
        cmd = [resolved] + list(command[1:])
    stdin_data: Optional[str] = prompt
    if prompt_mode == "arg":
        safe_prompt = prompt if len(prompt) <= 24000 else prompt[-24000:]
        cmd.append(f"{prompt_flag}={safe_prompt}")
        stdin_data = ""
    # Mark subprocess so Claude Code hooks skip recursive planning/logging
    child_env = os.environ.copy()
    child_env["MMH_SUBTASK"] = "1"
    # Pass prompt via stdin to avoid Windows .cmd arg-length limits and newline mangling
    proc = subprocess.run(
        cmd,
        input=stdin_data,
        cwd=str(cwd),
        env=child_env,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"CLI {' '.join(command)} failed ({proc.returncode}): {err}")
    return proc.stdout.strip()


def call_api(provider: str, pcfg: Dict[str, Any], model: str, system_prompt: str, user_prompt: str) -> str:
    env_key = pcfg["env_key"]
    api_key = os.environ.get(env_key, "")
    if not api_key:
        raise RuntimeError(f"Missing environment variable {env_key} for provider '{provider}'")

    if provider == "chatgpt":
        url = pcfg["api_url"]
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"].strip()

    if provider == "claude":
        url = pcfg["api_url"]
        body = {
            "model": model,
            "max_tokens": 4096,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return "".join(block.get("text", "") for block in data.get("content", [])).strip()

    if provider == "antigravity":
        url = pcfg["api_url"].format(model=model) + f"?key={api_key}"
        body = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        }
        headers = {"Content-Type": "application/json"}
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()

    raise RuntimeError(f"Unsupported API provider: {provider}")


def invoke_model(
    route: RouteDecision,
    system_prompt: str,
    user_prompt: str,
    config: Dict[str, Any],
    available: Dict[str, str],
    cwd: Path,
    dry_run: bool = False,
    simulate_escalate_once: bool = False,
    hop_index: int = 0,
) -> str:
    if dry_run:
        if simulate_escalate_once and hop_index == 0:
            return (
                "[[ESCALATE: Task involves cross-module concurrency and edge-case failure recovery beyond fast tier]]\n"
                f"Initial triage completed by {route.provider}/{route.model} ({route.tier}). "
                "Handing partial findings to next stronger tier."
            )
        return (
            f"[DRY-RUN] Completed by {route.provider}/{route.model} "
            f"(tier={route.tier}, task_type={route.task_type}, complexity={route.score})."
        )

    pcfg = config["providers"][route.provider]
    mode = available.get(route.provider)
    model_flag = pcfg.get("cli_model_flag")
    if mode in ("cli", "fallback_cli"):
        base_cmd = list(pcfg["cli_command"] if mode == "cli" else pcfg["fallback_cli_command"])
        cli_model = pcfg.get("cli_model_map", {}).get(route.model, route.model)
        if model_flag and cli_model:
            base_cmd.extend([model_flag, cli_model])
        effort_flag = pcfg.get("cli_effort_flag")
        effort_map = pcfg.get("model_effort", {})
        effort_level = effort_map.get(route.model)
        if effort_level:
            allowed_map = pcfg.get("allowed_model_effort", {})
            allowed = allowed_map.get(route.model)
            if allowed is None and "opus" in route.model.lower():
                allowed = pcfg.get("allowed_opus_effort")
            if allowed is None and "astra" in route.model.lower():
                allowed = pcfg.get("allowed_astra_effort")
            if allowed and effort_level not in allowed:
                effort_level = allowed[-1]
        if effort_flag and effort_level:
            base_cmd.extend([effort_flag, effort_level])
        full_prompt = f"{system_prompt}\n\n{user_prompt}"
        prompt_mode = pcfg.get("cli_prompt_mode", "stdin") if mode == "cli" else "stdin"
        prompt_flag = pcfg.get("cli_prompt_flag", "-p")
        return call_cli(base_cmd, full_prompt, cwd=cwd, prompt_mode=prompt_mode, prompt_flag=prompt_flag)
    if mode == "api":
        return call_api(route.provider, pcfg, route.model, system_prompt, user_prompt)
    # Queue handoff for app-native execution (e.g. Antigravity IDE or unconfigured Codex)
    handoff_file = cwd / ".ai-memory" / "handoff_queue.json"
    handoff_lock = cwd / ".ai-memory" / ".handoff.lock"
    handoff_file.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(handoff_lock):
        queue: List[Dict[str, Any]] = []
        if handoff_file.exists():
            try:
                queue = json.loads(handoff_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                queue = []
        queue.append({
            "app": pcfg.get("app_name", route.provider),
            "provider": route.provider,
            "model": route.model,
            "tier": route.tier,
            "task_type": route.task_type,
            "prompt_excerpt": user_prompt[-1200:],
            "status": "waiting_for_app",
        })
        handoff_file.write_text(json.dumps(queue, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    raise RuntimeError(
        f"Provider '{pcfg.get('app_name', route.provider)}' CLI is not installed on PATH. "
        f"Task queued in .ai-memory/handoff_queue.json for app-native pickup. "
        "Run with --dry-run to simulate, or install the CLI (e.g. `npm install -g @openai/codex`)."
    )


def run_verify(verify_cmd: Optional[str], cwd: Path) -> Tuple[Optional[bool], str]:
    if not verify_cmd:
        return None, ""
    proc = subprocess.run(
        verify_cmd,
        cwd=str(cwd),
        shell=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    out = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode == 0, out[:1500]


def run_task(
    task: str,
    mem: SharedMemory,
    config: Dict[str, Any],
    available: Dict[str, str],
    cwd: Path,
    forced_provider: Optional[str] = None,
    forced_tier: Optional[str] = None,
    verify_cmd: Optional[str] = None,
    dry_run: bool = False,
    simulate_escalate_once: bool = False,
) -> Dict[str, Any]:
    task_id = f"T-{uuid.uuid4().hex[:6]}"
    max_hops = int(config["routing"]["escalation"].get("max_hops", 3))
    cross_provider = bool(config["routing"]["escalation"].get("cross_provider_on_deep", True))

    route = route_task(
        task=task,
        config=config,
        available=available if not dry_run else None,
        forced_provider=forced_provider,
        forced_tier=forced_tier,
    )

    history: List[Dict[str, Any]] = []
    handoff_notes = ""
    used_providers: List[str] = []

    mem.append_event(
        event_type="task_start",
        provider=route.provider,
        model=route.model,
        tier=route.tier,
        task_id=task_id,
        summary=f"Started ({route.task_type}, score={route.score}): {task[:180]}",
        prompt=task,
        metadata={"reasons": route.reasons, "dry_run": dry_run},
    )

    for hop in range(max_hops):
        used_providers.append(route.provider)
        ctx = mem.build_context_bundle(query=task)
        user_prompt = f"{ctx}\n\n=== CURRENT TASK ({task_id}) ===\n{task}"
        if handoff_notes:
            user_prompt += f"\n\n=== ESCALATION HANDOFF FROM PREVIOUS MODEL ===\n{handoff_notes}"

        response = None
        failover_used = set()
        while response is None:
            try:
                response = invoke_model(
                    route=route,
                    system_prompt=SYSTEM_PROTOCOL,
                    user_prompt=user_prompt,
                    config=config,
                    available=available,
                    cwd=cwd,
                    dry_run=dry_run,
                    simulate_escalate_once=simulate_escalate_once,
                    hop_index=hop,
                )
            except Exception as exc:
                if dry_run or not is_quota_error(exc):
                    raise
                failover_used.add(route.provider)
                prev_desc = f"{route.provider}/{route.model} ({route.tier})"
                alt_route = route_task(
                    task=task,
                    config=config,
                    available=available,
                    forced_tier=route.tier,
                    prior_failures=hop,
                    exclude_providers=list(failover_used),
                )
                if alt_route.provider in failover_used:
                    raise
                # On quota failover (not complexity escalation), match the same tier model
                # so a fast task doesn't jump straight to gpt-6.3-astra / claude-opus-5-6.
                matched_model = config["providers"][alt_route.provider]["models"][route.tier]
                alt_route.model = matched_model
                mem.append_event(
                    event_type="failover",
                    provider=alt_route.provider,
                    model=alt_route.model,
                    tier=alt_route.tier,
                    task_id=task_id,
                    summary=f"Quota/limit failover: {prev_desc} -> {alt_route.provider}/{alt_route.model} ({alt_route.tier}) because: {str(exc)[:140]}",
                )
                route = alt_route

        verify_ok, verify_out = run_verify(verify_cmd, cwd=cwd)
        escalate, reason = should_escalate(response, verify_ok, config)

        hop_record = {
            "hop": hop + 1,
            "provider": route.provider,
            "model": route.model,
            "tier": route.tier,
            "score": route.score,
            "escalated": escalate,
            "escalation_reason": reason if escalate else None,
            "verify_passed": verify_ok,
            "response": response,
        }
        history.append(hop_record)

        mem.append_event(
            event_type="model_turn",
            provider=route.provider,
            model=route.model,
            tier=route.tier,
            task_id=task_id,
            summary=f"Hop {hop + 1} {'ESCALATE' if escalate else 'DONE'}: {reason if escalate else response[:160]}",
            response=response,
            metadata={"verify_passed": verify_ok, "verify_output": verify_out[:400] if verify_out else ""},
        )

        if not escalate:
            break

        upgraded_tier = next_tier(route.tier, config)
        if not upgraded_tier or hop + 1 >= max_hops:
            break

        exclude = used_providers if (cross_provider and upgraded_tier == "deep") else []
        prev_desc = f"{route.provider}/{route.model} ({route.tier})"
        next_route = route_task(
            task=task,
            config=config,
            available=available if not dry_run else None,
            forced_tier=upgraded_tier,
            prior_failures=hop + 1,
            exclude_providers=exclude,
        )
        handoff_notes = (
            f"Previous model {prev_desc} escalated because: {reason}\n"
            f"Previous output:\n{response}\n"
            + (f"Verify output:\n{verify_out}\n" if verify_out else "")
        )
        mem.append_event(
            event_type="escalation",
            provider=next_route.provider,
            model=next_route.model,
            tier=next_route.tier,
            task_id=task_id,
            summary=f"{prev_desc} -> {next_route.provider}/{next_route.model} ({next_route.tier}) because: {reason}",
        )
        route = next_route

    return {
        "task_id": task_id,
        "task": task,
        "final_provider": history[-1]["provider"],
        "final_model": history[-1]["model"],
        "final_tier": history[-1]["tier"],
        "hops": len(history),
        "history": history,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-model orchestrator (Claude, ChatGPT, Antigravity)")
    parser.add_argument("task", nargs="?", help="Task prompt to execute")
    parser.add_argument("--provider", choices=["claude", "chatgpt", "antigravity"], default=None)
    parser.add_argument("--tier", choices=["fast", "balanced", "deep"], default=None)
    parser.add_argument("--verify", dest="verify_cmd", default=None, help="Optional shell command to verify result")
    parser.add_argument("--dry-run", action="store_true", help="Simulate routing & memory updates without API calls")
    parser.add_argument(
        "--simulate-escalate",
        action="store_true",
        help="With --dry-run, simulate mid-task complexity escalation from initial tier to next tier",
    )
    parser.add_argument(
        "--parallel",
        nargs="+",
        help="Run multiple independent subtasks concurrently across models",
    )
    parser.add_argument(
        "--breakdown",
        action="store_true",
        help="Automatically break the prompt into small subtasks and appoint a model to each by complexity",
    )
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help="With --breakdown, print the subtask breakdown and model assignments without executing",
    )
    parser.add_argument(
        "--run-parallel",
        action="store_true",
        help="With --breakdown, execute appointed subtasks concurrently across apps/models",
    )
    parser.add_argument("--status", action="store_true", help="Show detected live providers and memory status")
    parser.add_argument("--project-dir", default=str(ROOT_DIR), help="Target project directory (default: hub root)")

    args = parser.parse_args()
    project_dir = Path(args.project_dir).resolve()
    config = load_config(ROOT_DIR)
    mem = SharedMemory(project_dir)
    available = detect_available_providers(config)

    if args.status:
        print(json.dumps({"available_live_providers": available, "memory": mem.stats()}, indent=2))
        return

    if args.parallel:
        results: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(args.parallel))) as pool:
            futs = [
                pool.submit(
                    run_task,
                    subtask,
                    mem,
                    config,
                    available,
                    project_dir,
                    args.provider,
                    args.tier,
                    None,
                    args.dry_run,
                    args.simulate_escalate,
                )
                for subtask in args.parallel
            ]
            for fut in concurrent.futures.as_completed(futs):
                results.append(fut.result())
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return

    if not args.task:
        parser.error("Provide a task prompt, --parallel subtasks, or --status")

    if args.breakdown:
        plan = build_execution_plan(
            args.task,
            config=config,
            available=available if not args.dry_run else None,
        )
        if args.plan_only:
            print(json.dumps({"original_prompt": args.task, "subtasks_count": len(plan), "plan": plan}, indent=2))
            return

        results = []
        if args.run_parallel:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(plan))) as pool:
                futs = [
                    pool.submit(
                        run_task,
                        item["subtask"],
                        mem,
                        config,
                        available,
                        project_dir,
                        item["provider"],
                        item["tier"],
                        None,
                        args.dry_run,
                        args.simulate_escalate,
                    )
                    for item in plan
                ]
                for fut in concurrent.futures.as_completed(futs):
                    results.append(fut.result())
        else:
            for item in plan:
                results.append(
                    run_task(
                        task=item["subtask"],
                        mem=mem,
                        config=config,
                        available=available,
                        cwd=project_dir,
                        forced_provider=item["provider"],
                        forced_tier=item["tier"],
                        verify_cmd=args.verify_cmd,
                        dry_run=args.dry_run,
                        simulate_escalate_once=args.simulate_escalate,
                    )
                )
        print(
            json.dumps(
                {
                    "original_prompt": args.task,
                    "subtasks_count": len(plan),
                    "plan": plan,
                    "results": results,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    result = run_task(
        task=args.task,
        mem=mem,
        config=config,
        available=available,
        cwd=project_dir,
        forced_provider=args.provider,
        forced_tier=args.tier,
        verify_cmd=args.verify_cmd,
        dry_run=args.dry_run,
        simulate_escalate_once=args.simulate_escalate,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
