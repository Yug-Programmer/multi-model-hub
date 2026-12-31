# Shared Multi-Model Instructions (Antigravity & ChatGPT/Codex)

## Main Context File (Read First)
Always read `.ai-memory/MAIN_CONTEXT.md` at the start of every session before making changes. It is the single shared context across **Claude**, **ChatGPT**, and **Antigravity**.

## Never Lose History Past 1M Tokens
- Full raw conversation history lives in `.ai-memory/conversation_log.jsonl` (append-only, never truncated).
- Older milestones are archived in `.ai-memory/checkpoints/`.
- Permanent decisions live in `.ai-memory/decisions.json`.
- To search older history across the entire log:
  ```powershell
  python hub/memory.py search "<topic>"
  ```
- After completing meaningful work or making an architectural decision, record it:
  ```powershell
  python hub/memory.py log --provider <claude|chatgpt|antigravity> --model <model> --tier <fast|balanced|deep> --summary "<what changed>"
  python hub/memory.py decide --title "<short title>" --decision "<decision>"
  ```

## Auto-Escalation Protocol
If a task turns out to be more complex than your current tier (e.g., cross-module concurrency, architecture redesign, repeated errors), do NOT guess. Output:
```text
[[ESCALATE: <short specific reason>]]
```
followed by what you discovered so the orchestrator hands off cleanly to a stronger model.
