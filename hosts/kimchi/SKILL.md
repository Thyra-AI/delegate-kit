---
name: subagents
description: "Routing guide for the delegate-kit subagent fleet (thinker, super-thinker, researcher, executer, simple-tasks, bug-hunter, partitioner). Use when deciding how to delegate work: which agent to pick, which model to pass, how to brief it, what comes back, and how to run several at once (fresh vs resume, parallelism, partitioning wide work, verification, pushes)."
---

# Subagents

Which subagent to spawn, how to brief it, and what comes back. You, the main session, are the only one who can spawn: subagents never get the `Agent` tool. So you are the director. Keep your own context for decisions and hand out the rest.

## Spawning

Every `Agent` call passes three things:

- `subagent_type`: a name from the table.
- `model`: **always, exactly as in the table.** Kimchi ignores the model in the agent's file; leave it out and the agent runs on your own session's model.
- `description`: a few words. On partitioned work it starts with the piece's tag, e.g. `[W3] squash + guard`.

Thinking level, tools and turn limit come from the agent's file; don't pass them.

<!-- delegate-kit:roster -->

If a name is refused as an unknown agent type, the kit isn't installed here. Say so; don't fall back to a generic agent. `researcher` replaces Kimchi's built-in Researcher.

## Pick the agent

| You need to | Use |
|---|---|
| Think about facts you already hold: trade-offs, a plan, a bug reasoned from evidence | **thinker**; **super-thinker** when the reasoning is hardest or a wrong call is expensive |
| Understand how something works: the flow end to end, where it lives, what touches it | **researcher** |
| Get facts from outside the repo: docs, APIs, specs, changelogs, the web | **researcher** (the only fleet agent with web access) |
| Build: write or change code and verify it, once the approach is settled | **executer** |
| Run a known mechanical route (commands, builds, file ops, standalone git chores), or many low-judgment hops | **simple-tasks** |
| Find real defects in a known set of files or a diff | **bug-hunter**, several at once for a subsystem |
| Split wide work: more than ~15 files, more than 3 areas, or "build X, then apply X everywhere" | **partitioner** first, then one executer per cluster |

Do chunks of 5 or fewer tool calls yourself. Offload anything that would cost a long string of reads, greps or commands, or an edit-run-fix loop.

Close calls:

- **executer or simple-tasks.** A change that needs ordinary engineering judgment goes to executer, which also commits it. A command list with no design calls goes to simple-tasks, which never edits code.
- **researcher or bug-hunter.** Researcher explains how code works; bug-hunter says where it is wrong. If you don't know which files matter, send a researcher first.
- **thinker or researcher.** Thinkers cannot gather anything. Get missing facts first, then hand them over.
- **Who fixes.** bug-hunter reports; executer repairs.

## Brief each agent

Give every agent that has tools the absolute project root, the goal, the settled decisions, anchors to start from (`path:line`, symbols), and what done looks like. Give pointers, not pasted code. Size the brief to the job: a three-line fix gets a few lines.

- **thinker, super-thinker:** they know only what you type. Pack in every relevant fact, constraint, snippet and option. Returns a conclusion, then the reasoning.
- **researcher:** the exact question and what to return. For outside research, name the source and version you trust. Returns an ordered flow with `path:line` anchors.
- **executer:** what to build and why, the verification bar, the commit message. Settle open design questions first, or it stops and hands the question back. Returns the commit sha, check results, and `ready to push: <branch> @ <sha>`.
- **simple-tasks:** the complete route with exact paths and commands, or a goal with a stopping condition. Tell it to stop at any real decision.
- **bug-hunter:** every file by name, or a diff; at most ~15 files. It reads only what you list. With a batch id and an output path it writes a JSON shard there and returns one status line.
- **partitioner:** the work-unit list, plus the directory for `wus.json` and `schedule.json`. Schema and procedure are in [partition.md](partition.md).

Reports are short: ~15 lines, ~25 for researcher, ~60 for the thinkers. For more detail read the files, the commits or the ledger, not a longer report.

## Running the fleet

**Spawn fresh; resume rarely.** A resumed agent (`resume_subagent`) re-reads its whole transcript on every call. Resume only when it finished moments ago, made only a handful of tool calls, and the follow-up needs the same tools. Otherwise spawn fresh with a short brief.

**Parallelize independent work.** Put independent `Agent` calls in one message. Serialize only along real dependencies (researcher, then thinker, then executer within one topic). In the interactive UI agents run in the background and their results arrive by themselves; don't poll.

**Never point two executers at the same files.** Executers in one checkout share one git index: tell each to stage explicit paths only and commit as `git commit -m "[Wn] <what>" -- <paths>`.

**Partition wide work before spawning.** One executer with no schedule is fine for at most ~15 files, at most 3 areas, and no "build X, then apply X everywhere" shape. Past any of those, or before spawning more than one executer for an objective, get a schedule: spawn the partitioner or run `sh ~/.claude/delegate-kit/bin/dk partition auto`. Read [partition.md](partition.md) first.

**Executer budget.** Aim for about 30 tool calls per executer. A size meter warns an executer whose context grows too large, then refuses everything but git so it can commit and hand back. When one returns `SIZE-HANDBACK`, spawn a fresh executer with its `remaining` list and the same tag; never resume it. An agent that hit its turn limit may return no report: read `git log` and the tree for what landed, then do the same.

**Watch your own context.** The meter also tells you when this session is getting large. On long work, keep a short state summary under `.delegate-kit/` (decisions, open work, schedule path, `base_sha`), and offer the user `/compact` or a fresh session before your context gets large.

**Scale verification to blast radius.** A comment fix needs at most a typecheck or build. A localized change needs the nearest tests plus typecheck. Only a cross-cutting change earns the wide suite.

**Pushes run in this session.** A guard blocks pushes and destructive git in subagents; they report `ready to push: <branch> @ <sha>`. Push only when the user has asked for it. If an agent reports a block, don't help it work around it.

**Permissions.** A subagent's calls follow this session's permission mode, and any question comes to the user here. Kimchi may stop a subagent from running the kit's `dk` script, because it lives outside the project. If one reports that, ask the user to approve the command, then run it yourself or spawn the agent again. Never accept a schedule that `dk` did not write.

## Whole objectives

For an objective with several hops (investigate, decide, build, verify), the user can type `/delegate-kit-run <objective>`. It runs the same fleet with a ledger on disk.

Two more things the user can start; suggest them, don't run them yourself:

- `/delegate-kit-focus <task>` keeps a small tracker in `.delegate-kit/focus.md` for a long task, so the goal survives a long context.
- `sh ~/.claude/delegate-kit/bin/director` in a terminal starts Kimchi as a director only: a session that can run agents and ask questions, and has no file or shell tools.

After a run, `sh ~/.claude/delegate-kit/bin/dk bench <session id>` shows requests, tool calls, peak context and tokens per agent.
