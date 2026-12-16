---
name: focus
description: Keep the session on the user's request with a tracker file (.delegate-kit/focus.md) that hooks re-inject on every prompt and after compaction. Use when the user types /delegate-kit:focus (args - a task, "resume", "off", or nothing), when a [FOCUS] message appears, or when a weak or open-weight model drifts into side work, forgets after compaction, or stops early.
---

# Focus

The hooks do the bookkeeping. You do four things: plan, work one step, record proof, park side work.

## Start

1. Look for a `[FOCUS]` message in this turn.
   - Present: do exactly what it says. If it says "Reply only", do that and stop.
   - Absent: tracking is not active. Tell the user once: "Focus is not active. Type /delegate-kit:focus followed by the task. If you already did, run /delegate-kit:setup." Then do the user's task normally.
2. Read `.delegate-kit/focus.md`.
3. Fill `Done when`: 1 to 5 lines. Each line is something a command or a file can prove.
4. Fill `Plan`: 1 to 12 steps above the `LAST.` step. Mark the first step `[>]`.
5. Write `Now`: one line, the exact next action.
6. Start the `[>]` step.

## Rules

1. Work only on the `[>]` step. Exactly one step is `[>]`.
2. Before each action ask: "Does this serve the `[>]` step?" If no: add one line to `Parked` and do not do it.
3. Step finished: mark it `[x]` and add ` — evidence: ` plus the command and its result, or file:line. Mark the next step `[>]`. Rewrite `Now`.
4. Something failed: add one line to `Failures`. Same failure 3 times: write the problem in `Ask` and stop.
5. Need the user: write the question in `Ask`, then stop. Otherwise do not stop until every step is `[x]`.
6. Never change `Done when` unless the user asks. Never edit `focus.request.md`.

## File

Marks: `[ ]` todo, `[>]` doing now, `[x]` done. Example:

```
# FOCUS
## Done when
- `pytest tests/test_export.py` passes
- `export --csv` writes a header row
## Plan
- [x] 1. Find where rows are written — evidence: src/export.py:41 write_rows()
- [>] 2. Add header row in write_rows()
- [ ] 3. Add a test for the header row
- [ ] LAST. Check every "Done when" line; evidence = proof for each
## Now
Edit src/export.py write_rows(): write the header before the loop.
## Parked
- export.py uses a deprecated csv dialect (not asked; not doing)
## Failures
- pytest could not import export; fixed by running from the repo root
## Ask
```

Keep the file under 60 lines: merge finished steps into one line (`- [x] 1-4. ... — evidence: ...`) and delete old `Failures` lines.

## What the hooks do

- Every user message is saved word for word. The request and this file are shown to you on every user message and after compaction. After compaction, trust the file, not your memory.
- If you run many commands without updating the file, the next command is refused. Update the file, then run the command again.
- If you stop while steps are open, the stop is refused. To stop for a question, write it in `Ask` first.

## User commands

- `/delegate-kit:focus <task>`: start tracking a new task.
- `/delegate-kit:focus`: turn on; the next message becomes the task.
- `/delegate-kit:focus resume`: continue the last unfinished task.
- `/delegate-kit:focus off`: turn off and archive.
