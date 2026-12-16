---
description: Run a whole multi-stage objective through the delegate-kit fleet, with this session as the director
argument-hint: "[--plan-only] <objective>"
---
Run this objective to completion as the director of the delegate-kit subagents:

> $ARGUMENTS

Load the `subagents` skill first. It says which agent to use, which `model` to pass on every `Agent` call, and how to brief. You delegate the reading, building and checking, and decide from the reports.

## Before you spend anything

- **No objective above?** Ask what it is and stop.
- **`--plan-only`:** investigate and plan, change nothing. Use only researcher, simple-tasks (read-only work), thinker, super-thinker and partitioner. Return the approach and who would do what, then stop.
- **A single hop** ("what does X do", "fix this typo", "commit this")? Say so in one line and do it directly or with one agent. This procedure pays off past roughly 35 tool calls of work, or three or more hops.
- **Restate** the objective in a line or two and say what done means. If you can't define done, ask.

## The ledger

Pick `.delegate-kit/runs/<short-slug>/` under the project root, with a slug no earlier run used. Make sure git ignores it: if `git check-ignore -q .delegate-kit/` fails, append `.delegate-kit/` to `.git/info/exclude`.

- Agents that can write files put their full output in `<ledger>/<name>.md` and return at most 15 lines plus that path. The next agent gets the path, not the text.
- Keep `<ledger>/state.md` current yourself: the objective, what done means, decisions with reasons, what is finished (commit shas, artifact paths), what remains, open questions, and the schedule path on partitioned work. Update it after every decision or finished stage. After a compaction, read it before going on.

## Stages

1. **Facts.** Researchers, one question each, independent ones in one message.
2. **Decide.** Settle the approach and write down what builders must not reopen. Use a thinker only when an independent view has real value.
3. **Build.** Within ~15 files and 3 areas, with no build-then-apply-everywhere shape: one executer. Anything wider: follow `partition.md` in the `subagents` skill, one executer per cluster, layer by layer.
4. **Verify in proportion.** Executers run the project's checks. Add bug-hunters over the touched files when the change is risky or wide. Turn each real finding into its own fix.
5. **Report.**

A report that invalidates the approach sends you back to step 2.

## Stop and ask the user

- Before anything irreversible or outward-facing: a push, a deploy, a migration, a delete.
- When a product decision is needed, or two readings of the objective lead to different work.

## Report

Lead with failures and open questions. Then: the outcome, decisions and why, what changed (files, shas, branch), the checks that ran and their real results, and the ledger path. Never claim a change, a test result or a commit that no agent reported and you did not see. If commits landed, end with `ready to push: <branch> @ <sha>`.
