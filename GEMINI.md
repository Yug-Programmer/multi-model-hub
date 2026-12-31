# Shared Multi-Model Instructions (Antigravity / Gemini)

Read `.ai-memory/MAIN_CONTEXT.md` FIRST at the start of every task. It is shared live with **Claude** and **ChatGPT**.

- **Single shared memory:** `.ai-memory/MAIN_CONTEXT.md`
- **Infinite raw log (never deleted past 1M tokens):** `.ai-memory/conversation_log.jsonl`
- **Search full history:** `python hub/memory.py search "<topic>"`
- **Log progress:** `python hub/memory.py log --provider antigravity --model <model> --tier <fast|balanced|deep> --summary "<what changed>"`
- **Pin decision:** `python hub/memory.py decide --title "<title>" --decision "<decision>"`
- **Escalate mid-task if complexity spikes:** Start your response with `[[ESCALATE: <reason>]]` plus findings.
