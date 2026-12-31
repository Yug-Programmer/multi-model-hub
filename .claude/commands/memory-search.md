Search the unlimited shared memory (SQLite FTS5 + BM25 index across all past conversations beyond 1M tokens).

Run:
```powershell
python hub/memory.py search "$ARGUMENTS" --limit 10
```
Summarize the most relevant recalled decisions, past tasks, and handoffs concisely for the user.
