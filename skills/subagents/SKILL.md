---
name: subagents
description: "Routing guide for the delegate-kit subagent fleet (director, thinker, super-thinker, researcher, executer, simple-tasks, bug-hunter, partitioner). Use when deciding how to delegate work: which agent to pick, how to brief it, what comes back, and how to run several at once (fresh vs resume, parallelism, partitioning wide work, verification, pushes)."
---

# /subagents

Which subagent to spawn, how to brief it, and what comes back. Each agent below is a real `subagent_type`, composed into `~/.claude/agents/` by `/delegate-kit:setup`, with its tools and model already pinned.

- Set `subagent_type` and a good prompt. Don't pass an explicit `model` when spawning — it overrides the pin.
- If a subagent_type doesn't exist, /delegate-kit:setup hasn't been run — say so rather than falling back to a generic agent.
- Each agent carries its own rules in its own prompt. This guide covers only the caller's side.

## Pick the agent

| You need to | Use |
|---|---|
| Think about facts you already hold: trade-offs, a plan, a bug reasoned from evidence | **thinker**; **super-thinker** when the reasoning is hardest or a wrong call is expensive |
| Understand how something works: the flow end to end, where it lives, what touches it | **researcher** |
| Get facts from outside the repo: docs, APIs, specs, changelogs, the web | **researcher** (the only fleet agent with web access) |
| Build: write or change code and verify it, once the approach is settled | **executer** |
| Run a known mechanical route (commands, builds, file ops, standalone git chores), or grind through many low-judgment hops | **simple-tasks** |
| Find real defects in a known set of files or a diff | **bug-hunter**, several at once for a subsystem |
| Split wide work: more than ~15 files, more than 3 areas, or "build X, then apply X everywhere" | **partitioner** first, then one executer per cluster |
| Have a whole multi-hop objective run for you | **director**: see [Director](#director) |

Offload by default. If a task would cost you a long string of reads, greps or commands, or an edit–run–fix loop, hand it off with a clear goal and stopping condition, even if you can't pre-write every step. Keep your own context for the decisions only you can make.

Close calls:

- **executer or simple-tasks.** A change description that needs ordinary engineering judgment goes to executer, which also commits what it implements. A command list or mechanical route with no design calls goes to simple-tasks, which never edits code.
- **researcher or simple-tasks for multi-hop work.** Researcher when the output is understanding (a flow map). simple-tasks when the output is a concrete result or collected facts and the path is mechanical.
- **researcher or bug-hunter.** Researcher explains how the code works; bug-hunter says where it is wrong. If you don't yet know which files matter, send a researcher first.
- **thinker or researcher.** Thinkers cannot gather anything. If facts are missing, get them first, then hand them over.
- **Who fixes.** bug-hunter reports; executer repairs.

## Roster

| Agent | Model | Tools |
|---|---|---|
| director | fable or opus (picked at setup) | spawning agents only |
| thinker | opus 5.5, medium effort | none |
| super-thinker | fable | none |
| researcher | sonnet 5.5, high effort | Read/Grep/Glob/Bash, WebSearch/WebFetch |
| executer | sonnet 5.5, high effort | full: Edit/Write, Bash, Read/Grep/Glob |
| simple-tasks | haiku | Read/Grep/Glob/Bash |
| bug-hunter | haiku | Read/Grep/Write (Write for its findings shard only) |
| partitioner | sonnet 5.5, medium effort | Read/Grep/Glob/Bash/Write (Write for ledger/scratch only) |

Researcher, simple-tasks and partitioner use Serena (researcher and partitioner also graphify) automatically when the project has them, and the built-in tools otherwise. Nothing to configure.

## Brief each agent

Give every tool-having agent the absolute project root (e.g. `cwd: /path/to/project`).

**thinker / super-thinker**
- Brief: pack the context. Every relevant fact, constraint, snippet and option goes in the prompt; they know nothing else. Ask for a conclusion and the reasoning path.
- Returns: conclusion first, then reasoning (about 60 lines at most).
- No access to Fable: change the super-thinker agent's `model:` field to a model you have.

**researcher**
- Brief: the exact target and question, and what to return. For external research, name the source you trust (official docs, a repo, a version). A brief may be entirely web research, or mix docs with what the repo actually does.
- Returns: a flow report with the ordered path, key nodes, connections, and `path:line` anchors, enough to act on without re-reading. It never dumps whole files or pages.
- executer and simple-tasks have no web access. Get outside facts from a researcher first and hand them down.

**executer**
- Brief: what to build and why, the decisions already settled, entry anchors (`path:line`, symbols), the verification bar, and the commit message. Size the brief to the change: a three-line fix gets a few lines (what, where, done-when).
- Don't hand it open design questions. Settle them with a thinker first; otherwise it stops and returns the question with a recommendation.
- Returns: what changed, the commit sha, verification results with verbatim output for failures, and `ready to push: <branch> @ <sha>`.

**simple-tasks**
- Brief for chores: the complete ordered route with exact paths and commands. For multi-hop work: the goal, the starting point, and the stopping condition (what done looks like, what to bring back). For commits: the exact message verbatim, including any trailer, and what to stage.
- It finds and does; it does not decide. Tell it to stop and report at any real decision point.
- Returns: exit status, commit sha, files changed, and for gather tasks the findings with `path:line` anchors; for failures, the exit code and the error lines that matter.

**bug-hunter**
- Brief: every file by name, or a diff. When slicing a large file, add `range: [start, end]`, and `also: [[1, K]]` for the header. Keep a batch to ~15 files or ~25k tokens of source. It reads only what you list, so you choose the slice.
- Output: with no output path it returns findings inline (classified, with severity, confidence and a verbatim snippet). With a batch id and an output path it writes a JSON shard there and returns one status line, e.g. `B012 ok findings=3 high=1`.
- Not a general reviewer: no design, architecture, style or test-coverage comments, and it never edits.
- `/delegate-kit:setup` can add a language section (a `python` one ships); it works without one.

**partitioner**
- Brief: the work-unit list inline, plus the ledger directory to write `wus.json` and `schedule.json` into. Schema and procedure are in [partition.md](partition.md).
- Returns: about 15 lines with layers, cluster ids, titles and `[Wn]` tags, WU ids, file counts, per-cluster cost estimates, `SINGLE_AGENT_OK` if one agent is enough, and warnings. It never edits source.
- Skip it for small work; one executer is cheaper.

## Running the fleet

**Brief for the agent's tools.** Tool-less agents (thinker, super-thinker) get packed context. Tool-having agents get pointers: the goal, the settled decisions, and anchors to start from. Don't transcribe code they can open. Scale brief length to the job, not to the agent.

**Reports are short.** A report holds decisions, what changed (sha, files), what is open, risks, and `path:line` anchors. No narration, no restated brief, no pasted files or logs. Ceilings: ~15 lines for executer, simple-tasks, bug-hunter (inline) and partitioner; ~25 for researcher; ~60 for thinker and super-thinker. On director runs the ledger digest cap (15 lines plus the artifact path) overrides these, and bug-hunter shard mode is always one status line. For more detail, read the files, the commits, or the transcript at `~/.claude/projects/<slug>/<session>/subagents/agent-<id>.jsonl` instead of asking for a longer report.

**Watch your own context.** A plugin hook measures it and tells you; its notes begin "delegate-kit context meter" and arrive once per crossing. Treat them as authoritative.
- About 200k: your calls now cost 2-3x a worker's. Delegate any chunk of more than 5 tool calls; a single read, edit or test run stays inline.
- About 300k: write a short state summary under `.delegate-kit/` (decisions, open work, schedule path, `base_sha`) and offer the user `/compact`, a fresh session, or handing the rest to the director. Offer; don't do it unilaterally. A short repeat arrives every further 150k.
- Thresholds and the switch `meter.main.enabled` live in `~/.claude/delegate-kit/config.json`. After a plugin upgrade, rerun `/delegate-kit:setup`, or the hooks are silent. If no note ever arrives, fall back to the user's `/context` showing over 200k, or about 15 agent hand-backs in one session.

**Spawn fresh; resume rarely.** A resumed agent (`SendMessage`) re-reads its whole transcript on every call it then makes. Resume only when all three hold: it finished moments ago, it made only a handful of tool calls, and the follow-up needs the same tools. Re-apply the test before each resume; past the second exchange, distill what it knows and respawn. If the next task fits in a paragraph or two, spawn fresh with that brief. Don't keep one agent as the channel for a stream of loosely related tasks.

**Parallelize independent work.** Agents launched in one message run concurrently. Send independent units together: several researchers, one executer per independent fix, research for the next piece while the current one is built. Serialize only along real data dependencies (researcher → thinker → executer within one topic). A bug-hunter sweep is one message with many spawns, each with its own output path; a batch is done once its shard exists, so an interrupted sweep re-spawns only the batches with no shard.

**Never point two executers at the same files.** Split by disjoint areas or serialize. Executers in one checkout share one git index: tell each to stage explicit paths only and commit as `git commit -m "[Wn] <what>" -- <paths>`. One piece may span several commits and agents under the same tag; a simple-tasks agent runs `dk squash` at the very end to fold each tag into one commit.

**Partition wide work before spawning.** One executer with no schedule is fine for at most ~15 files, at most 3 areas, and no "build X, then apply X everywhere" shape. Past any of those, or before spawning more than one executer for an objective, get a schedule first: spawn the partitioner or run `dk partition auto`. On a scheduled run, every spawned agent's `description` starts with its `[Wn]` tag, e.g. `[W3] squash + guard`. Read [partition.md](partition.md) before doing this.

**Executer budget.** Aim for ~100k peak context per executer, about 30 tool calls. A hook backs this up: it nudges a commit at ~40 calls (L1), a wrap-up at 60 calls or 120k (L2), denies context-growing tools at 150k (L3), and `maxTurns: 150` ends the agent. When an executer returns `SIZE-HANDBACK`, spawn a fresh executer with its `remaining` list and the same `[Wn]` tag; never resume it. An agent stopped at `maxTurns` returns no report: read `git log` and the tree for what landed, then do the same.

**Scale verification to blast radius.** A comment or docstring fix needs at most a typecheck or build. A localized change needs the nearest tests plus typecheck. Only a cross-cutting change (shared helper, public interface, config) earns the wide suite. The bar in your brief governs; when the brief is silent the executer runs typecheck/build plus the nearest tests.

**Pushes run in the main session.** Subagents never push; a git guard denies it and they report `ready to push: <branch> @ <sha>`. Run the push yourself as a Bash call with `run_in_background: true` (a pre-push review can exceed the 10-minute foreground limit), tell the user it is running, don't poll, and report the review verdict when the completion notice arrives.

## Director

The director is the agent you talk to rather than one you normally spawn: `claude --agent director` (or `/delegate-kit:director on`) makes it the session. It has no file access; it delegates every read, edit, command and commit and decides from the reports. If you are the director, this guide is your routing guide; your own definition carries the ledger protocol and spend limits.

- **Worth it** past ~35 tool calls of work, or 3+ delegation hops: ~6–10× cheaper per unit of work on large objectives. Below that it costs more, and it takes ~2.9× wall clock either way.
- **From a normal session**, `/delegate-kit:run <objective>` (`--plan-only` for a read-only pass) hands it one bounded objective. That costs ~63% more than starting as the director, so if it keeps coming up, tell the user to start with `claude --agent director`. Run the chain yourself when the user is steering, you already hold the context, or it is one or two hops.
- **Briefing a spawned director** (`/delegate-kit:run` composes this): the objective; the absolute project root; decisions made, constraints, and approaches already tried (it cannot see this conversation); whether it may change code and commit or is plan-only; and an explicit stop-and-return before anything irreversible or outward-facing (push, deploy, migration, delete).
- **Relay by reference.** It keeps a ledger at `.delegate-kit/runs/<slug>/`. Agents write full artifacts there and return a digest of at most 15 lines plus the path; the next agent reads the path itself. `.delegate-kit/` belongs in `.gitignore`.
- **Reading its report.** Don't re-open the files it touched. Check a specific claim if one looks wrong, and read the ledger for detail.

## Reference

Read [partition.md](partition.md) when work fails the skip gate, when you run more than one executer on an objective, when you use worktrees or pipelining, or when a subagent reports a blocked git command. It holds the partition procedure and `dk` commands, the WU schema, pipelining rules, the git guard's blocked list and gaps, and the measurements behind the numbers above.

## Weak or open-weight sessions

If the main session runs a weak or open-weight model and it drifts, forgets after compaction or stops early, use `delegate-kit:focus` (`/delegate-kit:focus <task>`): a tracker file the hooks re-inject on every prompt.
