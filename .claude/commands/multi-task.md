Break down the user's request into small subtasks, assign each subtask to the best specialty model based on task type and complexity (using `config/models.json` `specialty_matrix`), execute them, and record results in shared infinite memory.

Steps:
1. Read `.ai-memory/MAIN_CONTEXT.md` first for shared project state.
2. Run the planner to preview the specialty breakdown:
   ```powershell
   python hub/orchestrator.py "$ARGUMENTS" --breakdown --plan-only
   ```
3. Show the user the subtask list, assigned specialty model, and reason (`why`).
4. Execute each subtask with the appointed app/model:
   - Subtasks assigned to **Claude Code** (`haiku`, `sonnet`, `opus`): handle directly here (or delegate to the matching model tier via `claude -p --model <model>`; for `opus` ALWAYS pass `--effort low` or `--effort medium`, never `high`/`xhigh`/`max`).
   - Subtasks assigned to **ChatGPT Codex** (`gpt-5-codex-mini`, `gpt-5-codex`, `gpt-6-astra`): run via `python hub/orchestrator.py "<subtask>" --provider chatgpt --tier <tier>` (keep `gpt-6-astra` on `low` or `medium` reasoning effort).
   - Subtasks assigned to **Antigravity** (`Gemini Hydrogen (Low)`, `Gemini Helium (Medium)`, `Gemini Neon (High)`): queue in `.ai-memory/handoff_queue.json` (automatically done if `agy`/`gemini` CLI is not installed) or run directly if available.
5. If a subtask's complexity rises mid-task, escalate immediately to the matrix's `escalate_to` model and log the handoff.
6. Log the outcome to shared infinite memory:
   ```powershell
   python hub/memory.py log --provider claude --model <model> --tier <tier> --summary "<concise summary>"
   ```
