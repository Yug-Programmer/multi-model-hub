#!/usr/bin/env python3
"""
Shared persistent memory manager for Claude, ChatGPT, and Antigravity.

Design guarantees:
- .ai-memory/conversation_log.jsonl is append-only and NEVER truncated.
- .ai-memory/MAIN_CONTEXT.md stays compact and always fits inside every app's context window.
- When the raw log grows past configured thresholds (e.g. 180k compact, 800k archive),
  rolling checkpoints are saved to .ai-memory/checkpoints/ so nothing is lost past 1M tokens.
- Cross-process lock file prevents concurrent parallel agents from corrupting the log.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config" / "models.json"

SYNC_START = "<!-- AUTO-SYNC:START -->"
SYNC_END = "<!-- AUTO-SYNC:END -->"
LOCAL_TZ = timezone(timedelta(hours=5, minutes=30))


def now_iso() -> str:
    return datetime.now(LOCAL_TZ).isoformat(timespec="seconds")


def load_config(root: Path = ROOT_DIR) -> Dict[str, Any]:
    cfg_path = root / "config" / "models.json"
    if not cfg_path.exists():
        cfg_path = ROOT_DIR / "config" / "models.json"
    with cfg_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def estimate_tokens(text: str) -> int:
    """Fast dependency-free estimate (~4 chars per token)."""
    return max(1, len(text) // 4) if text else 0


@contextlib.contextmanager
def file_lock(lock_path: Path, timeout_s: float = 10.0) -> Iterable[None]:
    """Atomic cross-process lock file safe for parallel threads/processes on Windows & POSIX."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + timeout_s
    fd = None
    while fd is None:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()}:{time.time()}".encode("utf-8"))
        except FileExistsError:
            # Recover stale lock older than 30 seconds
            try:
                if time.time() - lock_path.stat().st_mtime > 30.0:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                raise TimeoutError(f"Could not acquire lock {lock_path} within {timeout_s}s")
            time.sleep(0.05)
    try:
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


class SharedMemory:
    def __init__(self, root: Path = ROOT_DIR) -> None:
        self.root = Path(root).resolve()
        self.config = load_config(self.root)
        mem = self.config["memory"]
        self.mem_dir = self.root / mem["dir"]
        self.main_context_path = self.root / mem["main_context_file"]
        self.log_path = self.root / mem["log_file"]
        self.decisions_path = self.root / mem["decisions_file"]
        self.checkpoints_dir = self.root / mem["checkpoints_dir"]
        self.db_path = self.mem_dir / "memory.db"
        self.lock_path = self.mem_dir / ".memory.lock"
        self.compact_after_tokens = int(mem.get("compact_after_tokens", 180_000))
        self.archive_after_tokens = int(mem.get("archive_after_tokens", 800_000))
        self.max_recent_turns = int(mem.get("max_recent_turns_in_context", 25))
        self._ensure_dirs()
        self._init_fts()

    def _ensure_dirs(self) -> None:
        self.mem_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoints_dir.mkdir(parents=True, exist_ok=True)
        if not self.log_path.exists():
            self.log_path.write_text("", encoding="utf-8")
        if not self.decisions_path.exists():
            self.decisions_path.write_text("[]\n", encoding="utf-8")

    def _connect_db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_fts(self) -> None:
        """Create SQLite FTS5 index for instant BM25 search across unlimited history."""
        with self._connect_db() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT,
                    type TEXT,
                    provider TEXT,
                    model TEXT,
                    tier TEXT,
                    task_id TEXT,
                    summary TEXT,
                    prompt TEXT,
                    response TEXT,
                    raw_json TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
                    summary, prompt, response, provider, model, type, task_id,
                    content='events', content_rowid='id'
                )
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
                    INSERT INTO events_fts(rowid, summary, prompt, response, provider, model, type, task_id)
                    VALUES (new.id, new.summary, new.prompt, new.response, new.provider, new.model, new.type, new.task_id);
                END
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS events_ad AFTER DELETE ON events BEGIN
                    INSERT INTO events_fts(events_fts, rowid, summary, prompt, response, provider, model, type, task_id)
                    VALUES ('delete', old.id, old.summary, old.prompt, old.response, old.provider, old.model, old.type, old.task_id);
                END
                """
            )
            db_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        # Backfill from append-only JSONL if DB is empty or behind (e.g. unindexed decisions or copied logs)
        if self.log_path.exists():
            jsonl_count = len(self.read_events())
            if db_count != jsonl_count:
                self.rebuild_index()

    def _index_event(self, entry: Dict[str, Any]) -> None:
        try:
            with self._connect_db() as conn:
                conn.execute(
                    """
                    INSERT INTO events (ts, type, provider, model, tier, task_id, summary, prompt, response, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry.get("ts", ""),
                        entry.get("type", ""),
                        entry.get("provider", ""),
                        entry.get("model", ""),
                        entry.get("tier", ""),
                        entry.get("task_id", "") or "",
                        entry.get("summary", ""),
                        entry.get("prompt", "") or "",
                        entry.get("response", "") or "",
                        json.dumps(entry, ensure_ascii=False),
                    ),
                )
        except sqlite3.Error:
            pass

    def rebuild_index(self) -> int:
        """Rebuild the SQLite FTS5 index from the permanent JSONL source of truth."""
        events = self.read_events()
        with self._connect_db() as conn:
            conn.execute("DELETE FROM events")
            conn.execute("INSERT INTO events_fts(events_fts) VALUES('rebuild')")
            for entry in events:
                conn.execute(
                    """
                    INSERT INTO events (ts, type, provider, model, tier, task_id, summary, prompt, response, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry.get("ts", ""),
                        entry.get("type", ""),
                        entry.get("provider", ""),
                        entry.get("model", ""),
                        entry.get("tier", ""),
                        entry.get("task_id", "") or "",
                        entry.get("summary", ""),
                        entry.get("prompt", "") or "",
                        entry.get("response", "") or "",
                        json.dumps(entry, ensure_ascii=False),
                    ),
                )
        return len(events)

    def read_events(self) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        if not self.log_path.exists():
            return events
        with self.log_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return events

    def read_decisions(self) -> List[Dict[str, Any]]:
        if not self.decisions_path.exists():
            return []
        try:
            return json.loads(self.decisions_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []

    def stats(self) -> Dict[str, Any]:
        raw = self.log_path.read_text(encoding="utf-8") if self.log_path.exists() else ""
        events = self.read_events()
        checkpoints = sorted(self.checkpoints_dir.glob("checkpoint_*.md"))
        tokens = estimate_tokens(raw)
        return {
            "total_events": len(events),
            "log_bytes": len(raw.encode("utf-8")),
            "estimated_tokens": tokens,
            "compact_threshold": self.compact_after_tokens,
            "archive_threshold": self.archive_after_tokens,
            "needs_archive": tokens >= self.archive_after_tokens,
            "checkpoints_count": len(checkpoints),
            "latest_checkpoint": checkpoints[-1].name if checkpoints else None,
            "main_context_tokens": estimate_tokens(
                self.main_context_path.read_text(encoding="utf-8")
                if self.main_context_path.exists()
                else ""
            ),
        }

    def append_event(
        self,
        event_type: str,
        provider: str,
        model: str,
        tier: str,
        summary: str,
        prompt: Optional[str] = None,
        response: Optional[str] = None,
        task_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        auto_sync: bool = True,
    ) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "ts": now_iso(),
            "type": event_type,
            "provider": provider,
            "model": model,
            "tier": tier,
            "summary": summary.strip(),
        }
        if task_id:
            entry["task_id"] = task_id
        if prompt is not None:
            entry["prompt"] = prompt
        if response is not None:
            entry["response"] = response
        if metadata:
            entry["metadata"] = metadata

        with file_lock(self.lock_path):
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._index_event(entry)

            if auto_sync:
                self._maybe_checkpoint_locked()
                self._rebuild_main_context_locked()

        return entry

    def add_decision(self, title: str, decision: str) -> Dict[str, Any]:
        with file_lock(self.lock_path):
            decisions = self.read_decisions()
            next_num = len(decisions) + 1
            item = {
                "id": f"D-{next_num:03d}",
                "date": datetime.now(LOCAL_TZ).strftime("%Y-%m-%d"),
                "title": title.strip(),
                "decision": decision.strip(),
            }
            decisions.append(item)
            self.decisions_path.write_text(
                json.dumps(decisions, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            decision_entry = {
                "ts": now_iso(),
                "type": "decision",
                "provider": "hub",
                "model": "system",
                "tier": "fast",
                "summary": f"[{item['id']}] {item['title']}: {item['decision']}",
            }
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(decision_entry, ensure_ascii=False) + "\n")
            self._index_event(decision_entry)
            self._rebuild_main_context_locked()
        return item

    def search(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Instant BM25 search via SQLite FTS5 across unlimited history (with linear fallback)."""
        tokens = [t for t in re.findall(r"[A-Za-z0-9_]+", query.lower()) if len(t) >= 2]
        if not tokens:
            return []
        fts_query = " OR ".join(f'"{t}"*' for t in tokens[:12])
        try:
            with self._connect_db() as conn:
                rows = conn.execute(
                    """
                    SELECT e.raw_json
                    FROM events_fts f
                    JOIN events e ON e.id = f.rowid
                    WHERE events_fts MATCH ?
                    ORDER BY bm25(events_fts), e.ts DESC
                    LIMIT ?
                    """,
                    (fts_query, limit),
                ).fetchall()
                if rows:
                    return [json.loads(r["raw_json"]) for r in rows]
        except sqlite3.Error:
            pass

        # Fallback keyword scan if FTS5 query misses or is unavailable
        terms = [t for t in re.split(r"\s+", query.strip().lower()) if t]
        matches: List[tuple[int, Dict[str, Any]]] = []
        for ev in self.read_events():
            hay = " ".join(
                str(ev.get(k, ""))
                for k in ("summary", "prompt", "response", "provider", "model", "type", "task_id")
            ).lower()
            score = sum(hay.count(t) for t in terms)
            if score > 0:
                matches.append((score, ev))
        matches.sort(key=lambda pair: (pair[0], pair[1].get("ts", "")), reverse=True)
        return [ev for _, ev in matches[:limit]]

    def create_checkpoint(self, reason: str = "manual") -> Path:
        with file_lock(self.lock_path):
            return self._create_checkpoint_locked(reason=reason)

    def _maybe_checkpoint_locked(self) -> Optional[Path]:
        if not self.log_path.exists():
            return None
        tokens = max(1, self.log_path.stat().st_size // 4)
        if tokens < self.compact_after_tokens:
            return None
        existing = sorted(self.checkpoints_dir.glob("checkpoint_*.md"))
        if existing:
            # Avoid creating duplicate checkpoints within 100k tokens of the last one
            meta_match = re.search(r"log_tokens:\s*(\d+)", existing[-1].read_text(encoding="utf-8"))
            if meta_match and tokens - int(meta_match.group(1)) < 100_000:
                return None
        reason = "archive_threshold" if tokens >= self.archive_after_tokens else "compact_threshold"
        return self._create_checkpoint_locked(reason=reason)

    def _create_checkpoint_locked(self, reason: str) -> Path:
        events = self.read_events()
        raw = self.log_path.read_text(encoding="utf-8") if self.log_path.exists() else ""
        tokens = estimate_tokens(raw)
        stamp = datetime.now(LOCAL_TZ).strftime("%Y%m%d_%H%M%S")
        cp_path = self.checkpoints_dir / f"checkpoint_{stamp}.md"

        decisions = self.read_decisions()
        escalations = [e for e in events if e.get("type") == "escalation"]
        recent = events[-40:]

        lines = [
            f"# Memory Checkpoint — {stamp}",
            "",
            f"- created_at: {now_iso()}",
            f"- reason: {reason}",
            f"- total_events: {len(events)}",
            f"- log_tokens: {tokens}",
            f"- escalations_count: {len(escalations)}",
            "",
            "## Pinned Decisions",
        ]
        for d in decisions:
            lines.append(f"- **{d['id']} — {d['title']}**: {d['decision']}")
        lines.extend(["", "## Escalation History (last 15)"])
        if escalations:
            for e in escalations[-15:]:
                lines.append(f"- `{e['ts']}` [{e['provider']}/{e['model']}] {e['summary']}")
        else:
            lines.append("- None")
        lines.extend(["", "## Events Snapshot (last 40)"])
        for e in recent:
            lines.append(
                f"- `{e.get('ts', '')}` **{e.get('type', '')}** "
                f"({e.get('provider', '')}/{e.get('model', '')}, tier={e.get('tier', '')}): "
                f"{e.get('summary', '')}"
            )
        cp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return cp_path

    def sync_main_context(self) -> None:
        with file_lock(self.lock_path):
            self._rebuild_main_context_locked()

    def _rebuild_main_context_locked(self) -> None:
        events = self.read_events()
        raw = self.log_path.read_text(encoding="utf-8") if self.log_path.exists() else ""
        tokens = estimate_tokens(raw)
        checkpoints = sorted(self.checkpoints_dir.glob("checkpoint_*.md"))
        recent = events[-self.max_recent_turns :]

        block_lines = [
            SYNC_START,
            f"_Last synced: `{now_iso()}` | Total events: `{len(events)}` | "
            f"Full log: `~{tokens:,} tokens` (never deleted) | Checkpoints: `{len(checkpoints)}`_",
            "",
        ]
        if checkpoints:
            block_lines.append(
                f"- **Latest Checkpoint:** `.ai-memory/checkpoints/{checkpoints[-1].name}`"
            )
            block_lines.append("")
        if recent:
            for ev in recent:
                ts = ev.get("ts", "")
                etype = ev.get("type", "event")
                prov = ev.get("provider", "?")
                model = ev.get("model", "?")
                tier = ev.get("tier", "?")
                summary = ev.get("summary", "").replace("\n", " ")
                if len(summary) > 260:
                    summary = summary[:257] + "..."
                block_lines.append(f"- `{ts}` **[{etype}]** `{prov}/{model}` (`{tier}`): {summary}")
        else:
            block_lines.append("_No events logged yet._")
        block_lines.append(SYNC_END)
        new_block = "\n".join(block_lines)

        if self.main_context_path.exists():
            content = self.main_context_path.read_text(encoding="utf-8")
            if SYNC_START in content and SYNC_END in content:
                pattern = re.escape(SYNC_START) + r".*?" + re.escape(SYNC_END)
                updated = re.sub(pattern, lambda _: new_block, content, flags=re.DOTALL)
            else:
                updated = content.rstrip() + "\n\n## Recent Session History\n" + new_block + "\n"
        else:
            updated = "# MAIN_CONTEXT.md\n\n## Recent Session History\n" + new_block + "\n"

        self.main_context_path.write_text(updated, encoding="utf-8")

    def build_context_bundle(self, query: str = "", max_search_hits: int = 8) -> str:
        """Build the prompt context injected into every model call.
        Combines compact live state (MAIN_CONTEXT.md + pinned decisions) with
        automatic recall from the unlimited append-only log and archived checkpoints.
        """
        parts: List[str] = []
        if self.main_context_path.exists():
            parts.append("=== MAIN_CONTEXT.md ===\n" + self.main_context_path.read_text(encoding="utf-8"))
        decisions = self.read_decisions()
        if decisions:
            d_lines = ["=== PINNED DECISIONS ==="]
            for d in decisions:
                d_lines.append(f"- {d['id']} ({d['title']}): {d['decision']}")
            parts.append("\n".join(d_lines))
        if query:
            hits = self.search(query, limit=max_search_hits)
            if hits:
                h_lines = ["=== RECALLED FROM INFINITE LOG (ALL HISTORY, BEYOND 1M TOKENS) ==="]
                for h in hits:
                    snippet = str(h.get("summary", ""))
                    resp = str(h.get("response", "")).replace("\n", " ").strip()
                    if resp and resp[:180] not in snippet:
                        snippet += f" | excerpt: {resp[:240]}"
                    h_lines.append(
                        f"- [{h.get('ts')}] {h.get('provider')}/{h.get('model')} ({h.get('type')}): {snippet}"
                    )
                parts.append("\n".join(h_lines))

            # Also recall matching lines from archived checkpoints
            terms = [t for t in re.split(r"\s+", query.strip().lower()) if len(t) >= 3]
            if terms:
                cp_hits: List[str] = []
                for cp in sorted(self.checkpoints_dir.glob("checkpoint_*.md"), reverse=True):
                    for line in cp.read_text(encoding="utf-8", errors="replace").splitlines():
                        low = line.lower()
                        if line.startswith("- ") and any(t in low for t in terms):
                            cp_hits.append(f"- [{cp.name}] {line[2:].strip()[:220]}")
                            if len(cp_hits) >= 4:
                                break
                    if len(cp_hits) >= 4:
                        break
                if cp_hits:
                    parts.append("=== RECALLED FROM ARCHIVED CHECKPOINTS ===\n" + "\n".join(cp_hits))
        return "\n\n".join(parts)


def main() -> None:
    parser = argparse.ArgumentParser(description="Shared persistent memory manager")
    parser.add_argument("--project-dir", default=str(ROOT_DIR), help="Target project directory (default: hub root)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show memory log size, token estimate, and checkpoints")
    sub.add_parser("sync", help="Rebuild MAIN_CONTEXT.md auto-sync section")

    cp_p = sub.add_parser("checkpoint", help="Create an immutable memory checkpoint")
    cp_p.add_argument("--reason", default="manual")

    log_p = sub.add_parser("log", help="Append an event to the shared conversation log")
    log_p.add_argument("--type", dest="event_type", default="note")
    log_p.add_argument("--provider", default="manual")
    log_p.add_argument("--model", default="human")
    log_p.add_argument("--tier", default="fast")
    log_p.add_argument("--summary", required=True)
    log_p.add_argument("--task-id", default=None)

    search_p = sub.add_parser("search", help="Search the full infinite conversation log")
    search_p.add_argument("query")
    search_p.add_argument("--limit", type=int, default=10)

    dec_p = sub.add_parser("decide", help="Pin a permanent project decision")
    dec_p.add_argument("--title", required=True)
    dec_p.add_argument("--decision", required=True)

    args = parser.parse_args()
    mem = SharedMemory(Path(args.project_dir).resolve())

    if args.cmd == "status":
        print(json.dumps(mem.stats(), indent=2))
    elif args.cmd == "sync":
        mem.sync_main_context()
        print("Synced MAIN_CONTEXT.md")
    elif args.cmd == "checkpoint":
        path = mem.create_checkpoint(reason=args.reason)
        print(f"Created checkpoint: {path}")
    elif args.cmd == "log":
        entry = mem.append_event(
            event_type=args.event_type,
            provider=args.provider,
            model=args.model,
            tier=args.tier,
            summary=args.summary,
            task_id=args.task_id,
        )
        print(json.dumps(entry, indent=2, ensure_ascii=False))
    elif args.cmd == "search":
        hits = mem.search(args.query, limit=args.limit)
        print(json.dumps(hits, indent=2, ensure_ascii=False))
    elif args.cmd == "decide":
        item = mem.add_decision(title=args.title, decision=args.decision)
        print(json.dumps(item, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
