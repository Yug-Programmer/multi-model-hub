Save the latest progress or decision into the shared infinite memory used by Claude Code, ChatGPT Codex, and Antigravity.

Run:
```powershell
python hub/memory.py log --provider claude --model <current-model> --tier <fast|balanced|deep> --summary "$ARGUMENTS"
python hub/memory.py status
```
Confirm that `.ai-memory/MAIN_CONTEXT.md`, `.ai-memory/conversation_log.jsonl`, and `.ai-memory/memory.db` are synced.
