# delegate-kit

**A curated bench of 8 specialist subagents for Claude Code — one of which runs the other seven — and the playbook for when to delegate to which.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Claude Code plugin](https://img.shields.io/badge/Claude%20Code-plugin-8A2BE2)
![One-command setup](https://img.shields.io/badge/setup-one%20command-brightgreen)

Most agent collections give you a hundred role-experts (`react-expert`, `sql-expert`, …). **delegate-kit is the opposite: a small orchestration layer.** Eight subagents organized not by domain but by *reasoning depth and context cost*, plus a `/subagents` skill that teaches the main agent **when to hand work off, and to whom** — so your expensive main context stays clean and your hard thinking gets the strongest model. One of the eight, the **director**, is that layer made literal: run your session as it and you get a main agent that *cannot* touch a file, only delegate — so the expensive model spends its tokens deciding and the cheap ones do the work.

---

## Why you want this

Every long Claude Code session drowns in cheap work: fifteen greps to trace a flow, a dozen reads to gather facts, a build, a commit. Doing it inline burns the one thing you can't get back — your main context window. delegate-kit fixes the workflow, not the model:

- **Offload the grind.** Multi-hop, low-judgment work goes to a cheap agent; the tool output lands in *its* context, not yours.
- **Reserve depth for decisions.** Hard trade-offs go to a pure-reasoning agent on the strongest model, with no tool noise.
- **Map before you touch.** Understand a system via a flow report with `path:line` anchors instead of pasting whole files.
- **Or run the whole session on rails.** Start as the `director` and your main agent has *no file tools at all* — it can only delegate, so every read, edit and test run lands in a cheap worker. Measured across 1,233 real sessions: on objectives past ~35 tool calls it runs **6–10× cheaper per unit of work**, because the expensive model never accumulates a context. Below that line it costs *more*. [The full numbers, both directions.](#what-it-saves--measured)

## The roster

| Agent | Model | Best at |
|-------|-------|---------|
| **director** | fable | **The agent you talk to.** Run your session as it — `/delegate-kit:director on` for a project, or `claude --agent director` for one terminal session — and its only tool is the ability to spawn the other seven — it cannot read, grep, edit or run anything. Every file touch happens in a cheaper agent's context; it decides from their reports. Measured at **−75% Fable tokens** on a small task, and **6–10× cheaper per unit of work** on large ones — but *more* expensive below ~35 tool calls. |
| **super-thinker** | fable | Top-tier pure reasoning for the hardest, highest-stakes calls — subtle trade-offs, intricate plans, where depth beats speed. No file access. |
| **thinker** | opus 5.5 (medium effort) | Everyday deep reasoning over context you already have — trade-offs, planning, debugging-by-reasoning. No file access, pure thought. |
| **researcher** | sonnet 5.5 (high effort) | Mapping how a system works end-to-end — **and** external research via `WebSearch`/`WebFetch` (docs, APIs, specs, changelogs). Never dumps whole files or whole pages; returns an anchored, source-cited report. |
| **executer** | sonnet 5.5 (high effort) | The coding workhorse. Implements a settled plan end-to-end — writes/edits code, runs the build & tests, fixes what it broke. Full tools incl. Edit/Write. |
| **partitioner** | sonnet 5.5 (medium effort) | Planning only, before any executer is spawned. Takes a list of work units, runs the partition script, strikes false hits, and returns a schedule: layers, parallel clusters, commit tags, token and cost estimates, and whether one agent is enough. Never edits source. See [Partition before you spawn](#partition-before-you-spawn). |
| **simple-tasks** | haiku | Mechanical chores (commits, builds, file ops; never pushes) **and** cheap multi-hop context-saving work. |
| **bug-hunter** | haiku | Hunting real defects in a listed set of files or a diff. Never edits, never comments on style. Returns findings inline — or writes a JSON shard and returns one status line, so you can fan many out across a whole codebase. |

The **`/subagents`** skill is the playbook: it gives the main agent the roster, briefing rules for each agent, and a decision guide for picking the right one — including the classic chain **researcher maps → thinker decides → executer builds, verifies & commits**. Run your session as the **director** and it applies that playbook itself, on every turn, without you having to.

**Reports carry only what matters.** Every agent reports decisions and conclusions, what changed (commit sha, files), what is still open, risks, and `path:line` anchors. No narration of the steps taken, no restating the brief, no pasted file contents, logs or full test output. The detail still exists: each agent's full transcript stays on disk (`~/.claude/projects/<slug>/<session>/subagents/agent-<id>.jsonl`), and the files and commits speak for themselves, so you consult those when you need them. The ceilings are about 15 lines for executer, simple-tasks, bug-hunter (inline) and partitioner, about 25 for researcher, and about 60 for thinker and super-thinker, whose output is the product. They are ceilings, not targets.

## Install

```
/plugin marketplace add Thyra-AI/delegate-kit
/plugin install delegate-kit
/delegate-kit:setup
```

The third step is required, and takes one prompt. `/delegate-kit:setup` detects which optional
integrations this machine actually has, asks you to confirm, and writes the eight composed agent
definitions to `~/.claude/agents/`. **Start a new session afterwards** — agent definitions load at
session start.

Re-run it whenever you add or remove an MCP server, or upgrade the plugin.

You then have:

- the **`/delegate-kit:subagents`** skill (the playbook),
- **`/delegate-kit:director on`** — make this project's sessions start as the orchestrator,
- **`/delegate-kit:run <objective>`** — hand off a single objective from a normal session, and
- seven spawnable specialists: `thinker`, `super-thinker`, `researcher`, `executer`, `partitioner`, `simple-tasks`, `bug-hunter`, and
- the **`dk`** launcher (partition planner, bench, squash, events) in `~/.claude/delegate-kit/bin/` — setup prints its path, and [the next section](#partition-before-you-spawn) says what it's for.

> **Why a setup step instead of shipping the agents directly?** Agent frontmatter is static — `tools:`
> is read at load time with no conditionals — so a shipped definition would have to either grant tools
> for MCP servers you may not have (dead instructions) or deny tools you do (worse navigation).
> Composing per machine solves both. It also means the plugin ships **no** `agents/` directory: if it
> did, its copies would register alongside the composed ones under the same names, and which one a
> caller spawns would be a coin flip.

### Kimchi

The same fleet runs on [Kimchi](https://github.com/getkimchi/kimchi), on open-weight models. `/delegate-kit:setup` offers it when
`kimchi` is on PATH. Without Claude Code, clone this repo and run:

```
python bin/compose.py --host kimchi --list            # optional integrations and what Kimchi has
python bin/compose.py --host kimchi --enable "" --dry-run
python bin/compose.py --host kimchi --enable ""
```

It installs into `~/.config/kimchi/harness` (or `$KIMCHI_CODING_AGENT_DIR`). Restart Kimchi afterwards.

| Installed | What it is |
|---|---|
| `agents/*.md` | the seven workers; `researcher` replaces Kimchi's built-in Researcher |
| `skills/subagents/` | the playbook, written for Kimchi, with the model to pass for each agent |
| `prompts/delegate-kit-run.md` | `/delegate-kit-run [--plan-only] <objective>` |
| `prompts/delegate-kit-focus.md`, `skills/focus/` | `/delegate-kit-focus <task>`: the [focus tracker](#focus--keep-a-weak-model-on-the-task) |
| `extensions/delegate-kit-guard.js` | the git guard: blocks pushes and destructive git in subagents, never in your session |
| `extensions/delegate-kit-session.js` | the session card, the size meter and focus tracking |
| `delegate-kit/` | the `dk` and `director` launchers, their scripts, `config.json`, `backup/`, and the list of installed files |

Outside the project folder, Kimchi's safety check may stop an agent from running the partition planner. In an interactive
session you are asked. To allow it for good, add this to `"allow"` in `~/.config/kimchi/harness/permissions.json`
(setup prints it with your path and never edits that file):

```
"bash(sh ~/.config/kimchi/harness/delegate-kit/bin/dk partition *)"
```

Anything of yours at those paths is moved to `delegate-kit/backup/` first. To uninstall, delete the files listed in
`delegate-kit/installed.json`, then the `delegate-kit/` folder.

What differs from Claude Code:

- **No `director` agent.** Kimchi never lets a subagent spawn others, so your session is the director. For a session that can
  *only* direct, with no file or shell tools, start Kimchi with `sh ~/.config/kimchi/harness/delegate-kit/bin/director`.
- **The model is passed on every spawn.** Kimchi ignores the model in an agent's file; the skill tells the main session which to pass.
- **MCP.** An agent reaches only the servers an enabled integration grants it. The others are kept out.
- **The size meter fits the model.** It lowers its thresholds for a model with a small context window.
- **`dk bench` has no prices for Kimchi's models.** It shows tokens, and `UNPRICED` until you pass `--price`.
- **Unsaved sessions** (`--no-session`) have no executer meter, because nothing there says which agent is running.

The harness behaviour was tested on Kimchi 1.63.0 with a scripted model (`python bin/check.py --host kimchi --live` repeats
it). The choice of models is a starting point, not benchmarked.

## Usage

Ask the main agent to route work, or invoke the playbook directly:

```
/delegate-kit:subagents
```

Or just delegate in natural language and let Claude pick:

- *"Trace how a request flows from the API route to the DB write."* → **researcher** returns an anchored flow report.
- *"Find out what the Meta Graph API actually requires for this permission, and how our code calls it."* → **researcher** again — it has web access, so external-docs research is its job, not a fallback to a generic agent.
- *"Given that flow, should we cache at the route or the service layer? Reason it through."* → **thinker** weighs the trade-off.
- *"Implement caching at the service layer, run the tests, and commit it."* → **executer** writes the code, verifies it, and commits its own work.
- *"Sweep the four files we just touched for bugs."* → **bug-hunter** returns only demonstrable defects — each with a verbatim snippet, a concrete failure scenario, and a severity. Point several at different batches to review a whole subsystem at once.
- *"Add rate limiting to the public API routes."* → **director** — a multi-stage objective, so it runs the whole chain itself and comes back with one report.

### Running your session as the director

This is the main way to use it. **The director is the agent you talk to** — you start your session
as it, and from then on every read, grep, edit, test run and commit happens in a worker's context
instead of yours. Two ways in, depending on where you work:

**Any surface — a project setting.** In the project you want to direct:

```
/delegate-kit:director on
```

That writes `{ "agent": "director" }` into `.claude/settings.local.json`, and every new session
opened on that folder starts as the director. `/delegate-kit:director off` removes it; with no
argument it just tells you whether it's on — worth knowing, because this is a property of the
folder, and it is easy to forget you left it running. (The key is the whole mechanism; you can edit
the file by hand instead. Put it in `.claude/settings.json` rather than the `.local` one only if you
want everyone who clones the repo to get director mode too.)

**Terminal — a one-session flag.** From the CLI, when you want it for this session only and want no
residue afterwards:

```
claude --agent director
```

There is no per-session equivalent in the **Claude desktop app** — the agent is chosen at launch,
from a flag or from settings, and the app gives you no launch flag to pass. So on the desktop the
question isn't *when do I direct*, it's *which folders are director folders*. Pick the projects with
real multi-step work in them; use `/delegate-kit:run` (below) everywhere else.

**What it leaves in your repo.** A director run writes its working artifacts — subagent reports,
logs, benchmark data, patches — to `.delegate-kit/` in the project root, and passes *paths* between
agents so those payloads never enter its own context. That directory is working state, not something
you commit: the first agent of a run adds it to `.git/info/exclude`, which is local and untracked, so
your `.gitignore` stays yours. `/delegate-kit:director on` checks the same thing and offers to fix it
if a run got there first. It is worth knowing the directory exists, because a long run fills it with
megabytes and a stray `git add -A` would otherwise sweep the lot into your history.

Either way, your session now has exactly one tool — the ability to spawn the rest of the fleet. You
talk to it normally; it decides, delegates, and reports. Because it holds the conversation, the
knowledge of the work accumulates across turns the way it would with any main agent — it just never
spends context on file contents to get there. To confirm it took, ask the new session to read a
file: a director will spawn a worker rather than reading anything itself.

### Handing over one objective instead

When you're already in a normal session and want to give away a single bounded objective without
turning the whole project over:

```
/delegate-kit:run --plan-only "Add rate limiting to the public API routes"
/delegate-kit:run "Add rate limiting to the public API routes"
```

(`--plan-only` fans out researchers and returns the approach and delegation map, changing nothing.)

This stacks a director *underneath* your main agent, so you pay for both — measured at ~63% more
than running as the director directly. Read that premium as **per objective, not per session**: it
is the price of one hand-off, not a running cost. If you direct a handful of times a day, that is
far cheaper than living in a folder where every quick edit has to go through a worker — which makes
this the sensible default in the desktop app, and the reason to reserve `/delegate-kit:director on`
for projects that genuinely earn it.

Either way the nested spawns show up live as child tasks, so it isn't a black box, and you get one
consolidated result. The shape of it (illustrative):

```
Outcome:  rate limiting live on the 6 public routes
Decided:  token bucket in middleware, Redis-backed — rejected per-route (3 duplicate impls)
Changed:  src/middleware/rateLimit.ts (new), src/app.ts:41, config/limits.json — commit a3f8e21
Verified: typecheck ok, 14 tests pass, bug-hunter clean over the 3 touched files
Open:     no limit configured for /webhooks — needs a product call
Ledger:   .delegate-kit/runs/ratelimit-k4b9/
```

The **ledger** is where the full research reports and findings live — the director never loads them
into its own context, it just passes the paths between agents. Add `.delegate-kit/` to your
`.gitignore`.

The mental model: **`super-thinker` is the advisor you brief; `director` is the lead you hand the
objective to.** Below roughly 35 tool calls of work — about three delegation hops — skip the
director and spawn the specialist directly; under that line it's a Fable-priced middleman and
[measurably costs more](#the-crossover-about-35-tool-calls).

### What it saves — measured

The whole premise is that Fable tokens should buy judgment and nothing else. There are two
measurements below, because **the answer flips depending on how big the job is**: a controlled A/B
on a small task, and the production logs on large ones. The small task says directing costs *more*.
The large runs say it costs *6–10× less*. Both are true, and the crossover is the useful number.

*All dollar figures price cache reads separately from writes and output — on Fable 5.1 that's
$0.25 vs $12.50 vs $50.00 per MTok, a 200× spread. Summing "total tokens" across those classes
hides the entire effect.*

#### Small task, matched A/B: directing costs ~25% more

**Setup.** A 5-module Python checkout service with a real cross-module bug (sales tax computed on
the pre-discount base, so members were overcharged) and 2 of 4 tests failing — fixing it needs
`checkout.py` → `tax.py` → `pricing.py` → `config.py` traced. Identical objective, pristine copy of
the repo per run, headless, **two runs per arm**. Both arms are Fable at the top level: arm A is a
normal full-tool Fable session, arm B is `claude --agent director`.

| | Fable, doing it itself | Fable, as director | |
|---|---|---|---|
| **Fable tokens** | 203,876 | **51,189** | **−75%** |
| ...net of the session floor | 156,742 | **37,176** | **−76%** |
| Turns | 4.5 | **3.0** | −33% |
| **Dollar cost, everything** | $0.6625 | $0.7428 | **×1.1** |
| Total tokens, all models | 203,876 | 462,814 | ×2.3 |
| Wall clock | 54.1s | 155.8s | ×2.9 |
| Correct fix, suite green | 2/2 runs | 2/2 runs | — |

**Three quarters of the Fable tokens, for ~12–30% more money** (the range depends on how you price
cache reads). The work didn't disappear — the fleet did 2.3× the raw token volume — it moved onto
models that cost a fraction as much per token.

**This task needed 3 tool calls. The fleet spent 14 doing it.** That 4.7× redundancy is the cost of
delegation at small size: every fresh subagent re-reads from zero what a solo agent already had in
context. With almost no context to amortize, there is nothing for that overhead to buy. This arm is
the director being used wrong, measured honestly.

Two things that make up the 75%:

- **A tool-starved agent starts cheaper.** A cold full-tool session costs **47,134** tokens before
  it does anything; the director's costs **14,013**. Tool schemas dominate a cold system prompt, and
  the director has one tool. That's ~33k tokens saved on turn one of every session, and it's why the
  floor-adjusted figure (−76%) barely differs from the raw one.
- **The ledger keeps payloads out.** Each run left ~170 lines of `diagnosis.md` and `fix.md` on
  disk. None of it entered the director's context — it passed *paths* between agents and decided
  from ≤15-line digests.

**What it costs you: latency, ×2.9 here.** Delegation is round trips, and round trips are wall
clock. If you're watching and waiting, that's the real price — not the money.

**When to skip it.** Below ~35 tool calls of work the fixed per-spawn overhead stops amortizing and
you're paying a middleman for nothing; ask the director for a one-file change and it will spawn an
executer to do what it could have described faster. And the `/delegate-kit:run`
hand-off path stacks a director under your existing main agent, so you pay for both — that measured
**$1.21 vs $0.74**, ~63% more than just running as the director. Fine for a one-off; switch modes
if you're doing it all session.

*Stated plainly: n=2 per arm, one task, one repo. It's the shape of the trade, not a benchmark
suite. Per-spawn overhead is largely fixed, so larger objectives amortize it better than this one
did — and a one-hop task will invert it.*

#### Large runs, from the logs: directing costs 6–10× less

The arm above is a 3-tool-call task. The director is built for objectives two orders of magnitude
bigger, so the small A/B can't answer whether it pays. For that, 1,233 real sessions were parsed out
of `~/.claude/projects` — main chains plus `subagents/*.jsonl` — split into input / cache-write /
cache-read / output and priced per model. 426 are solo sessions (little or no delegation); 10 are
director-shaped, meaning the main agent made **zero** file-tool calls and only spawned.

**A solo agent pays cache-read on its entire accumulated context, every turn.** That is quadratic in
work done, and it is the whole bill: in the largest solo sessions, cache reads are **76–81% of the
dollars**. Median across the 426 solo sessions, bucketed by work volume:

| work (tool calls) | 9 | 31 | 68 | 142 | 282 | 490 | 987 |
|---|---|---|---|---|---|---|---|
| median context carried per turn | 55k | 75k | 119k | 156k | 275k | 438k | 462k |
| **median $ per tool call** | **0.050** | 0.095 | 0.174 | 0.194 | 0.379 | **0.667** | 0.620 |

Context peaks hit **995k** — the 1M ceiling — then compact and climb again. The director never gets
there, because its context accumulates briefs-out and reports-in, never file bodies:

| director session | work (tool calls) | context carried per turn | **$ per tool call** |
|---|---|---|---|
| medium | 122 | 26k | **0.035** |
| large | 1,130 | 60k | **0.058** |
| largest | 1,638 | 138k | **0.063** |

Correlation of $-per-unit-work against run size: **solo +0.62, director −0.52.** Solo gets worse
with scale. Directing doesn't.

**The confound, and why it doesn't rescue solo.** The large solo runs are Opus 5; the large director
runs are Fable. That isn't the matched comparison the small A/B was. But repricing those solo runs'
exact token profiles onto Fable 5.1 makes them *cheaper*, not dearer — **0.71–0.93×**, because
Fable's cache read ($0.25/MTok) is half Opus's ($0.50) and these runs are ~80% cache read.
Normalized that way, solo large runs cost **$0.44–$0.54 per tool call** against the director's
**$0.058–$0.063**. The gap is ~8× with the confound removed.

**On the metric that can't be gamed.** Counting tool calls flatters the director, since fleet
re-reads inflate its denominator. Cost per actual *state change* (Edit/Write) doesn't:

| | $ per file mutation |
|---|---|
| director, 1,638-unit run | **0.81** |
| director, 1,130-unit run | **1.25** |
| solo large runs | 2.12 · 2.46 · 4.45 · 5.96 · **11.88** |

**Where the money goes** in the largest director run — 1,638 units of work, 39 delegations, $102.32:

| | share | detail |
|---|---|---|
| Fable director | **35%** ($35.40) | output 45%, cache-write 41%, cache-read only 14% |
| executer (Sonnet 4.6) | 54% ($55.16) | 1,172 units @ $0.047 |
| researcher (Sonnet 5) | 7% ($7.29) | 229 units @ $0.032 |
| simple-tasks (Haiku 4.5) | 3% ($3.36) | 197 units @ **$0.017** |
| bug-hunter (Haiku 4.5) | 1% ($1.11) | 40 units @ $0.028 |

Writing briefs is the director's real cost — output at $50/MTok, not reading. Solo sessions at *one
third* that work volume ran a median **$338.79**.

**The counterintuitive part:** the director's context grows *faster per turn* than a solo agent's —
2,560–4,100 tokens/turn against ~1,100. Briefs and reports are dense. It wins by needing **144 turns
instead of 3,186**, not by having cheap turns.

#### The crossover: about 35 tool calls

Solo cost-per-unit-work passes the director's flat ~$0.10 at **W ≈ 34 tool calls** — roughly 15–25
assistant turns. Reading off the bucketed medians above, with solo normalized onto Fable pricing so
the two sides use the same top model:

| objective size (tool calls) | solo $/unit | directed $/unit | verdict |
|---|---|---|---|
| under ~35 | ~0.05 | ~0.10 | **skip the director** — it costs ~25% more, and the small A/B above is what that looks like |
| ~100 | ~0.15 | ~0.05 | ~3× cheaper directed |
| ~500 | ~0.53 | ~0.058 | **~9× cheaper** |
| ~1,000+ | ~0.50 | ~0.06 | **~8–10× cheaper** |

The advantage plateaus rather than compounding forever, because compaction caps a solo agent's
context near the 1M ceiling — which is why the 987-unit bucket ($0.620) is fractionally *cheaper*
per unit than the 490-unit one ($0.667). Compaction bounds the damage; it doesn't undo it.

*Stated plainly: the large-run half is observational, not a matched A/B — those solo and director
sessions were different tasks, and only 2 large director runs exist in the logs, so treat the
specific multiple as indicative. The mechanism underneath it is not observational: context growth is
directly measured, mechanical, and model-independent. The direction of the effect is solid; the
exact multiple is not.*

## Partition before you spawn

One executer was handed a whole "Stage 2": build a wrapper, migrate every provider, update the callers, wire the probes, run the suite. It did not loop. It was simply scoped across too many areas, and it finished with **131 tool calls, a 343k-token peak context and $8.07** of spend. The same work split into continuations ran at **47–70k peak and roughly $0.3–0.7 each**. (Measured with `dk bench` on the real transcripts. The prices in it are unverified defaults, so read the dollars as relative, not as a bill.)

The fix is to scope and size the work at planning time. The sizing target is **about 100k tokens of peak context per agent, roughly 30 tool calls**; it is an input to the plan. The executer also has a runtime budget as a backstop (below), so a plan that was cut too big ends in a clean handback rather than a 340k-token run.

**Executer size budget.** The composed `executer` carries a frontmatter hook (rendered by `compose.py` with absolute paths to `~/.claude/delegate-kit/bin/meter.py`) that meters its own context and fires only for its own tool calls:

| Level | Trigger | What happens |
|---|---|---|
| L1 | every 40 tool calls | nudge: commit the parts that are complete and checked |
| L2 | 60 calls or 120k context | nudge: finish the step, run the scoped check, commit, return a `SIZE-HANDBACK` |
| L3 | 150k context | context-growing tools are denied ("Size budget reached"); only edits to files it already touched and single `git status`, `git diff --stat|--name-only|--name-status` (optionally `--cached`), `git log -1` (or `-n` up to 5), `git add <explicit file paths>`, `git commit -m` commands remain (no `&&`, `cd`, heredoc, `$()`, `-a`, globs, directories) |
| backstop | `maxTurns: 150` | native stop; the parent gets no report, so read `git log` |

A `SIZE-HANDBACK` report (done / remaining with `path:line` anchors / commits / unverified) tells the orchestrator to spawn a **fresh** executer with the remaining list under the same `[Wn]` tag, never to resume the old one. Thresholds and the kill switch live in `~/.claude/delegate-kit/config.json`, written once by `/delegate-kit:setup` and never overwritten: `meter.executer.{enabled, commit_every_calls, wrapup_calls, wrapup_tokens, stop_tokens}` (defaults 40, 60, 120000, 150000). Set `"meter": {"executer": {"enabled": false}}` to turn the nudges and the L3 gate off; `maxTurns` stays.

**The procedure, in brief** (the `/subagents` skill has the full version, and the director follows it too):

1. Skip it for small jobs: one executer if it's about 15 files or fewer, 3 areas or fewer, and not shaped like "build X, then apply X everywhere".
2. Otherwise write the work as units (`id, title, kind build|apply|wire|verify|fix|research, seeds, depends_on`) and hand them to the **partitioner**. It runs the script, strikes false hits, clusters with judgment, records `base_sha`, and writes `schedule.json`.
3. Interfaces build first. The builder returns a short contract digest that goes into every downstream brief.
4. Each brief carries its cluster pointer and its commit tag, and the orchestrator starts every spawned agent's `description` with that `[Wn]` tag (for example `[W3] squash + guard`), which is what links a transcript to its piece. Clusters in the same layer run in parallel, because their write-sets don't overlap.
5. Handbacks become new work for fresh agents. Nothing is resumed.
6. One agent runs the full suite at the end. Review findings are re-partitioned into `fix` units instead of being bundled into a few big fix agents (measured: four fix agents at 186-299k peak cost $20 of an $85 session). Then `dk partition check --after` and the squash close the run.
7. After a partitioned run, `dk partition calibrate` refits the estimates from what the run really cost.

**Work kinds.** `build`, `apply`, `wire` and `verify` are the build chain. `fix` is applying review findings. `research` is read-only: it never collides with anything, runs in parallel with anything, and gets no commit tag, so a large audit is split into `research` units rather than handed to one researcher.

**The tools.** `dk` is a launcher that setup installs next to copies of the scripts. Call it as `sh ~/.claude/delegate-kit/bin/dk <command>`:

| Command | What it does |
|---|---|
| `dk partition auto` | Greps each unit's seeds, collects per-file sizes, importers and tests, then layers, clusters and warns. Shows est $ and cumulative input per cluster. Writes `partition.json`. |
| `dk partition show <Cn>` | One cluster, compact: primary files, hit lines, the scoped test command, its siblings. This is what goes in a brief. |
| `dk partition check --after` | Audits the commits after the run against the plan: `COLLISION`, `UNPLANNED` and `UNTAGGED` work. |
| `dk bench` | Reads your Claude Code or Kimchi transcripts (a subagent `.jsonl`, a session, or a session id) and reports, per agent, requests, tool calls, peak context, cumulative input and cost. `--json` for machine output, `--price MODEL=IN,OUT,CW,CR` to override the rates. With `--plan schedule.json` it prints estimated vs actual per piece, matching agents to pieces by the `[Wn]` tag in their description. |
| `dk partition calibrate --bench <bench.json> --plan <schedule.json>` | Refits the estimate constants from real runs (`bench.json` is `dk bench <session> --json`) and writes them to `~/.claude/delegate-kit/calibration.json`, which `plan` loads automatically. Worth running after every partitioned run. |
| `dk squash` | Folds the run's commits into one per tag. See below. |

**`dk events`.** Summarises the context meter's event log: totals, then counts by role, level and UTC day, and the last N events. `dk events [--since YYYY-MM-DD] [--last N] [--json] [--file PATH]`. Without `--file` it reads the log in the kit directory the script is installed in, else `$CLAUDE_CONFIG_DIR/delegate-kit`, else `~/.claude/delegate-kit`. An unpadded `--since` (`2026-7-3`) is accepted and normalised; an unreadable log (or a directory) exits 1 with `dk events: cannot read ...`.

**`dk bench --summary`.** Aggregates a whole period instead of one session: `dk bench --summary --since YYYY-MM-DD [--project SLUG] [--json]` scans `<CLAUDE_CONFIG_DIR or ~/.claude>/projects` (or one project's folder; on Kimchi, its `sessions/` folder) and prints a row per agent type (runs, requests, tool calls, peak context p50/p90, output, cost), then main, workers and TOTAL, plus how many forked transcript copies it removed so they are not double-counted. `--since` is a UTC date applied per response and tool call, and is required; combining `--summary` with a PATH or `--plan` is an error.

**Several runs at once.** `dk partition calibrate` takes `--bench` and `--plan` more than once (or `--bench a.json b.json`), so one refit can pool many runs: pass one plan for all benches, or one plan per bench. It prints `unjoined: Cn [Wn]: <reason>` for plan pieces with no bench row and `unmatched agent in <file>` for agents whose tag is in no plan. Each `calibration.json` entry records its `source`, and `n_rows` is the pooled, de-duplicated count that the n>=10 guard checks.

The partition script is advisory. It exists so the planning agent spends few tokens, and nothing stops an agent from reading or editing anywhere.

**Parallel clusters with worktree isolation.** By default parallel clusters must not share write files. When they overlap only on *additive* files (docs, or a registry such as a test list or script list), plan with `--isolation worktree` instead: `dk partition auto --wu wus.json --out-dir DIR --isolation worktree --run NAME [--additive GLOB]`. `*.md` is always additive; a code file is additive only if a unit declares it in `seeds.additive` or you pass `--additive`. The plan then carries a branch `dk/NAME/<Wn>` per cluster and a join plan onto `dk/NAME/integration`. Per layer:

| Command | What it does |
|---|---|
| `dk partition worktrees --plan P --layer N --root DIR` | Creates one worktree and branch per cluster (layer 0 from `base_sha`, later layers from the integration HEAD). Idempotent; `show <Cn>` prints the cluster's worktree. Each executer works only in its own. |
| `dk partition join --plan P --layer N [--remove-worktrees]` | Cherry-picks each cluster's commits (`-x`) in order into the integration worktree and union-resolves conflicts confined to additive files. A conflict on any exclusive file aborts that cluster and exits 1; hand it back as a new `fix` unit. |

History stays linear, so `check --after` and `squash` work as before. Leave README and skill edits to one docs unit after the join, so build units never fight over them.

**Tag-and-squash commits.** Each agent commits its own work with the tag of its piece: `git add <explicit paths>`, then `git commit -m "[W3] what changed"`. One commit or many is fine, because the tag is what groups them. When the run is over, `dk squash` folds every tag into a single commit, starting from `base_sha`. It refuses on a dirty tree, never touches anything already pushed, and on a conflict it aborts and leaves history exactly as it was. The result is one commit per piece of work, with no coordination between parallel agents.

**The git guard.** The plugin ships a `PreToolUse` hook (`hooks/git_guard.py`) that denies destructive git commands run through a subagent's `Bash` or `PowerShell` tool:

- `stash`, `restore`, `clean`, `rebase`, `filter-branch`, `filter-repo`, `checkout` and `switch`,
- `reset --hard` or `--merge`, `commit --amend`, `branch -D`,
- `add -A`, `add .` and the other add-everything forms,
- every `git push`, plain or forced, however it is chained or wrapped. Pushes run in the main session: a subagent commits its work and reports `ready to push: <branch> @ <sha>`.

`git add <paths>`, `commit`, `log`, `diff`, `status` and `show` pass. When you push from your own session, run it as a background Bash call (`run_in_background: true`), because a pre-push review such as review-gate's can exceed the 10-minute foreground limit; the agent tells you it is running, does not poll, and reports the review verdict when the completion notification arrives. `checkout` and `switch` are blocked outright, since `checkout <file>` and `checkout <branch>` can't be told apart and either one disturbs a tree other agents are working in. The hook covers **subagents only**: your own session is untouched. It is a guardrail against habitual commands, not a sandbox. It unquotes words the way bash does (`git \push`, `git $'push'` are caught) and scans `$(...)`, backticks and the script argument of `sh -c`/`bash -c`/`eval`/`powershell -Command`, but a quoted argument such as `grep "git push" docs/` is data and passes. Known gaps: the body of a heredoc is never scanned (so `bash <<EOF ... git push ... EOF` gets through), nor are script files run by path (`powershell -File x.ps1`, `bash x.sh`), and it doesn't catch aliases, scripts that call git, or `python -c "import subprocess..."`. It fails open, so a bug in the hook never blocks your agents.

## Integrations — the agents are wired for what you actually have

Out of the box the agents navigate with built-in `Grep` / `Glob` / `Read` / `Bash` (plus
`WebSearch` / `WebFetch` for the `researcher`). That works everywhere and is a complete, honest
setup on its own.

`/delegate-kit:setup` can additionally wire them for tools you have installed. Each integration is a
**fragment** — a small file declaring the tool grants it adds and the prose that teaches an agent to
use them. Three ship with the plugin:

- **[Serena](https://github.com/oraios/serena)** — MCP server for symbol-level navigation (read one
  symbol, not a whole file). Applies to `researcher`, `simple-tasks`, `partitioner`.
- **graphify** — flow/structure knowledge graphs (`graphify query/path/explain`). Applies to
  `researcher`; adds prose only, since it runs through Bash.
- **python** — the Python defect taxonomy (asyncio, FastAPI, SQLAlchemy, plus Python-only traps)
  for the `bug-hunter`. Applies to `bug-hunter`; adds prose only. It deliberately declares **no**
  auto-detection: `python` on your `PATH` says nothing about whether the code you review is Python,
  so setup lists it unselected and asks rather than guessing.

Composition is declarative: re-running setup with a smaller selection genuinely *removes* an
integration, tools and prose both.

### Writing your own

Drop a fragment in `~/.claude/delegate-kit/integrations/<name>.md` and setup will offer it alongside
the shipped ones:

```markdown
---
name: mytool
title: MyTool — what it does
detect_mcp: mytool               # or: detect_bin: mytool
agents: executer, researcher
tools: mcp__mytool__thing_one, mcp__mytool__thing_two
tools@researcher: mcp__mytool__thing_one     # narrow the grant for one agent
---

## MyTool

Prose teaching the agent how and when to use it.

## agent:researcher

Optional per-agent override, replacing the shared prose above for this agent.
```

That directory is never touched by a plugin update — which also makes it the right place for
anything you don't want in a public repo.

Two rules worth knowing when you write one. `agents:` is what limits where a fragment applies —
**omit it and the fragment applies to every agent**, the director and the pure reasoners included.
Composition refuses rather than let that through: a global fragment that grants tools is an error
for `thinker`/`super-thinker` (they have no splice marker, so they would hold tools nothing taught
them to use) and an error for the `director` (its whole design is that it has no tools but the
ability to spawn). If it's prose-only, the prose is skipped where there is no marker and you get a
`note:` naming which. Either way, setting `agents:` is the fix. Nothing is written unless every
agent composes — a failed run leaves your installed definitions untouched.

Write list values inline and comma-separated (`tools: Read, Grep`). The frontmatter parser is a
single-line `key: value` reader, not YAML, so a `- Read` list item is rejected with an error rather
than silently dropping your whole grant.

## Customizing

- **Spawn depth.** Run as the session agent, the director sits at depth 0 and its workers at depth 1 —
  well inside Claude Code's default maximum spawn depth of 3, and no different from any normal
  session. The `/delegate-kit:run` hand-off path needs depth 2 (main → director → workers), still
  inside the default. If a director ever reports it has no way to spawn, raise
  `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`. Nothing else in the kit can recurse: the other seven declare
  explicit `tools:` lists with no spawn tool.
- **Models** are pinned per agent in `templates/agents/*.md` frontmatter (`model:`). Change any to a
  model you have access to — e.g. if you don't have `fable`, set `super-thinker` to `opus`. The
  `director` is the exception: its pin is chosen at setup (`fable` or `opus`, via
  `compose.py --director-model`, sticky across re-runs), and `/delegate-kit:run` asks which to use
  per run (or takes `--model fable|opus`); its design rests on its tool starvation, not on the
  specific pin. `thinker`
  is pinned to the explicit id `claude-opus-5-5` at `effort: medium`; `researcher` and `executer`
  to `claude-sonnet-5-5` at `effort: high`. If an id differs in your account, update it to the
  equivalent id rather than letting it fall back to a heavier model. Re-run `/delegate-kit:setup`
  after editing a template.
- **Don't pass `model` when spawning.** An explicit `model` on the Agent call overrides the frontmatter
  pin and only accepts coarse aliases (`sonnet`/`opus`/`haiku`/`fable`), so it can't even express
  `claude-sonnet-5-5` — it silently swaps in a different model. (`/delegate-kit:run` passing
  `fable`/`opus` to the director is the one deliberate exception: those aliases are its pin anyway.)
- **There is no way to give an agent no tools**, and the obvious encodings do the opposite of what
  they look like. Measured on Claude Code 2.1.263:

  | frontmatter | what the agent actually gets |
  |---|---|
  | `tools: []` | **every MCP tool in your environment** |
  | `tools: ""` | the same |
  | *(line omitted)* | every built-in tool (~29k tokens of schema per spawn) |
  | `tools: Read` | exactly `Read` |
  | `tools: none` | refused — *"would be spawned with zero tools"* |

  So an empty list reads as "no restriction", not "nothing", and the harness refuses to start an
  agent that ends up with nothing. The minimum is one real tool: `thinker` and `super-thinker`
  declare `tools: Skill` and are told not to use it. If you write your own reasoning agent, do the
  same — `compose.py` now fails loudly rather than emitting an empty grant, and `bin/check.py`
  catches it before you install.
- **Add your own agents** alongside these and reference them from your own copy of the skill.

## Focus — keep a weak model on the task

**The problem.** Open-weight and other weaker models in Claude Code drift: they chase side work, forget the
request after a compaction, and stop with the job half done. `delegate-kit:focus` is a task tracker the
hooks enforce, so the model does not have to remember anything. It is off until you ask for it (or turn on
`focus.auto`).

**Two files per project**, under `.delegate-kit/`:

- `focus.md` is the model's. A short fixed layout: `Done when` (lines a command or file can prove), `Plan`
  (steps, exactly one marked `[>]`, the last one is always `LAST.`), `Now`, `Parked`, `Failures`, `Ask`. A
  finished step is `[x]` with `evidence:`. The hook validates the layout and keeps the last good copy.
- `focus.request.md` is yours. The hook writes every message you send there word for word and re-renders
  it on every prompt (so tampering heals); the model can read it, not change it. `focus.json` (state and
  counters), `focus.log` (events) and `focus-archive/` (last 10 finished or replaced trackers) sit beside them.

**Commands** (typed by you):

| Command | Does |
|---|---|
| `/delegate-kit:focus <task>` | Archive any old tracker, start a new one; your text is REQUEST 1 |
| `/delegate-kit:focus` | Arm tracking; your next message becomes REQUEST 1 |
| `/delegate-kit:focus resume` | Continue the latest unfinished tracker, even from an earlier session |
| `/delegate-kit:focus off` | Archive and switch tracking off |

(`/focus ...` works too.) Later plain messages are appended as REQUEST 2, 3, ... and shown to the model in
full, newest last. Other slash commands, such as `/compact`, are not recorded.

**What the hooks do.** Nothing here is a new process except the Stop hook; the rest runs inside the card,
meter and git guard hooks you already have:

- *Every prompt* (meter): saves your words, shows the model the request and the tracker, repeats the six
  rules. *After `/compact`* (card): the same, with the whole file, ahead of the card text. A new session on
  a project with an unfinished tracker is paused and you get a one-line notice with the resume command.
- *Every `Bash`/`PowerShell` call and `Agent` launch* counts as a tick. Every 5 ticks the model gets a
  one-line reminder of the request and its current step. After 8 ticks without a change to `focus.md` it is
  told to update the file; after 16 the next command is refused with the reason (at most 3 refusals in a
  row, then it is let through until your next message). A command that mentions `focus.md` is never refused.
- *Stop* (`dk hook focus stop`): while steps are open the stop is refused and the model is told what is
  left. It is let go after 2 refusals without progress (and 10 per user message), or if it wrote a new
  question under `Ask` (that is how it asks you something). You then see a note: say "continue", or turn
  focus off. A tracker the model never filled in (a plain question) is never blocked.
- Only the session that owns the tracker is affected. Subagents and the director are never touched, a second
  live session never takes the tracker over unasked, and every hook fails open.

**`focus.auto`** (set at `/delegate-kit:setup`, or `compose.py --focus-auto off|open|always`): `off` is manual
only; `open` starts a tracker on the first prompt when the session's model is not Claude (judged from the
model id Claude Code reports, then `ANTHROPIC_MODEL`, then a non-Anthropic `ANTHROPIC_BASE_URL` host);
`always` starts one in every session. A tracker for a plain question is cheap: the stop gate and the
refusals only engage once the model has filled in a plan.

**Config** (`focus.*` in `~/.claude/delegate-kit/config.json`; a bad value falls back to its default):

| Key | Default | Meaning |
|---|---|---|
| `focus.enabled` | `true` | master switch |
| `focus.auto` | `"off"` | `off`, `open` or `always` |
| `focus.anchor_every` | `5` | ticks between one-line reminders |
| `focus.stale_warn` | `8` | ticks without a file change before the "update it" note (repeats every 4) |
| `focus.stale_deny` | `16` | ticks before a command is refused (`0` = never refuse) |
| `focus.stop_gate` | `true` | refuse to stop while steps are open |
| `focus.stop_max_blocks` | `2` | refused stops without progress before giving up |
| `focus.max_chars` | `4000` | size limit for `focus.md` |
| `focus.request_chars` | `1500` | how much of REQUEST 1 is injected (the full text stays in `focus.request.md`) |
| `focus.takeover_minutes` | `30` | a tracker whose owner was seen more recently is not taken over |

**Known risks** (documented, not solved):

- Ticks come only from `Bash`/`PowerShell` and `Agent` calls, so a model that only edits files can drift
  without a nudge.
- Evidence can be fake: the hook checks that an `evidence:` line exists, not that it is true.
- A weak model can follow the ceremony without the substance (a tidy file and the wrong work).
- Parallel tool calls race the counters; counts are approximate by design.
- A model too weak to follow the file layout will trip the validator over and over; the give-up limits keep
  that from becoming a loop, at the price of the tracker doing nothing for that run.
- REQUEST 1 stays the anchor until you start a new task; later messages are shown beside it, not in place of it.

**Measuring it.** `.delegate-kit/focus.log` is one JSON object per line. Events: `start`, `prompt`,
`tick_anchor`, `stale`, `deny`, `deny_giveup`, `invalid`, `block`, `gate_giveup`, `complete`, `compact`,
`restore`. Compare `block` and `deny` against `complete` and `gate_giveup` over a few sessions: a model that
finishes with few blocks is being helped; one that mostly ends in `gate_giveup` needs a stronger model, not
a stricter tracker. The log rotates to `focus.log.1` at about 512 KB.

Its tests: `python hooks/focus.py --selftest`.

## What this plugin runs and changes

Nothing here is hidden. This is everything delegate-kit executes or writes on your machine.

**A `PreToolUse` hook (`hooks/git_guard.py`).** It runs before every `Bash` and `PowerShell` tool call, and its
git guard acts only when the call comes from a **subagent** — your own session's commands are never
blocked or altered (the context meter below can add a note to your session's calls, never a decision). If the hook script or its interpreters are missing it passes through (`|| exit 0`) rather than blocking your tools. It
denies destructive git: `stash`, `restore`, `clean`, `rebase`, `checkout`, `switch`,
`filter-branch`/`filter-repo`, `reset --hard`/`--merge`, `commit --amend`, forced branch delete or
move, `add -A`/`-u`/`.` (explicit paths only), and every push (pushes run in the main session). It only ever
**denies**; it never auto-approves anything. A command it does not recognise passes through with no
decision, so Claude Code's normal permission prompts and your own allow/deny rules apply exactly as
before. It is regex lexing in stdlib Python — a guardrail against habitual commands, not a sandbox.
Its tests: `python hooks/git_guard.py --selftest`.

**The card and the main context meter (`hooks/card.py`, `hooks/meter.py`).** Three more hooks run in your
own session (a fourth, the focus `Stop` hook, is described below), all through the `dk hook` launcher that `/delegate-kit:setup` installs (they do nothing until
you have run setup, and they fail open: an error prints nothing and never blocks a tool call). **After
upgrading the plugin, rerun `/delegate-kit:setup`**; until then the new hooks are silent no-ops.

- **The card.** On `SessionStart` (`startup`, `clear`, `compact`; not `resume`, whose transcript already holds the card) the plugin adds
  [`hooks/card.md`](hooks/card.md) to the main agent's context: under 250 tokens (about 190) of delegation rules the agent
  descriptions can't carry (chunks of 5 or fewer calls inline, executer briefs of about 30 calls, fresh
  executer on `SIZE-HANDBACK`, push from the main session in the background and don't poll, meter notes are
  authoritative). It reaches the main agent only, never a subagent.
- **The main meter.** It reads your context size from the session transcript and adds one short note, once per
  crossing: at about **200k** ("delegate any chunk over 5 calls"), at about **300k** (write a state summary under
  `.delegate-kit/` and offer `/compact` or a fresh session), then a short repeat every further 150k. Levels reset
  after a compaction. It fires on `UserPromptSubmit`, after an `Agent`/`Task` launch, and (in-process, no extra
  process) inside the git guard on `Bash` calls, where the guard decision is always computed and written first
  so the meter can never change a deny. Every nudge is appended to `~/.claude/delegate-kit/state/events.jsonl`.
- **Knobs and kill switches** in `~/.claude/delegate-kit/config.json` (written once by setup, never
  overwritten): `card.enabled` (default `true`), `meter.main.enabled` (`true`), `meter.main.delegate_at` (200000),
  `meter.main.compact_at` (300000), `meter.main.repeat_every` (150000). Delete the file's keys to get the
  defaults back, or remove the hook entries from `hooks/hooks.json` in your own fork to drop a hook entirely.
- **Cost.** The in-process meter adds about **7 ms** to the median `Bash` hook (measured: git_guard run as a
  process on a 58 MB real transcript, Windows, 3 x 100 interleaved runs: p50 78-82 ms before, 85-90 ms after;
  the transcript is read from its last 128 KB only). The card and prompt hooks start one `sh` plus one
  `python -S` per event (about 100 ms each on the same machine, once per prompt or session start, not per tool call).
  The meter keeps its compiled bytecode under `~/.claude/delegate-kit/pyc/`.

Their tests: `python hooks/card.py --selftest`, `python hooks/meter.py --selftest`.

**Focus (`hooks/focus.py`, see [Focus](#focus--keep-a-weak-model-on-the-task)).** One new hook entry and three
new in-process duties:

- A `Stop` hook, `dk hook focus stop`, through the same launcher (silent no-op before setup, fails open). With no
  tracker active it prints nothing.
- `card.py` calls focus on `SessionStart` (the compaction re-inject and the paused-task notice, and the
  model id for `focus.auto`), `meter.py` on `UserPromptSubmit` (your words, the tracker, the commands) and after an
  `Agent`/`Task` launch (a tick), and the git guard on `Bash`/`PowerShell` (a tick, which may refuse the command
  with a reason or add a note). The git guard decision is still computed and written first, and
  the guard imports focus only when `<project>/.delegate-kit/focus.json` exists, so without a tracker its
  hot path gains one file-existence check. The meter's 300k note names `.delegate-kit/focus.md` instead of
  `.delegate-kit/` while a tracker is active.
- Files written in your project: `.delegate-kit/focus.md`, `focus.json`, `focus.request.md`, `focus.log`,
  `focus-archive/` (only after you start a tracker, or with `focus.auto` on). Writes are atomic and failures
  are swallowed.
- Cost: the `Stop` hook is one `sh` plus one `python -S` per stop (the same order as the prompt hooks above);
  the prompt hook now also loads `focus.py` (a few ms, not separately measured). No network, no telemetry.

**`/delegate-kit:setup`** runs `bin/compose.py`, which writes the composed agent definitions to
`~/.claude/agents/` (backing up anything it overwrites to `~/.claude/agents/.delegate-kit-backup`)
and copies `partition.py`, `bench.py`, `squash.py`, the hook scripts (`meter.py`, `card.py`, `card.md`, `focus.py`) and a `dk` launcher to
`~/.claude/delegate-kit/bin/`. Both move under `$CLAUDE_CONFIG_DIR` if you set it. It also writes
`~/.claude/delegate-kit/config.json` once if absent, and `--focus-auto` merges only the `focus.auto` key into it.

**`/delegate-kit:director on|off`** edits one key, `agent`, in the project's
`.claude/settings.local.json` (merged, never overwritten; refuses to touch a file it cannot parse
or an `agent` value it did not write). Run with no argument it only reports state.

**Run ledgers.** A director run writes its artifacts — plans, reports, partition maps — under
`.delegate-kit/` in the project root. Add `.delegate-kit/` to `.gitignore` (the commands offer to
do it for you).

**The `bin/` scripts** are plain Python, stdlib only. `partition.py` reads your repo (and runs
read-only `git` queries) to propose work splits; `bench.py` reads your own session transcripts to
report per-agent cost; `squash.py` folds `[Wn]`-tagged commits into one per tag by running
`git rebase` on your **local, unpushed** history, and refuses when the tree is dirty.

**Network.** The plugin's own code makes no network calls and sends no telemetry. The one place
the web enters is the `researcher` subagent, which has `WebSearch` and `WebFetch` and uses them
when you give it an external-research task.

**Cost.** Subagents run in your own Claude Code session and spend your own Claude usage; see
[What it saves — measured](#what-it-saves--measured) for what that looks like. Privacy details:
[PRIVACY.md](PRIVACY.md). Help: [SUPPORT.md](SUPPORT.md).

## How it's structured

```
delegate-kit/
├── .claude-plugin/
│   ├── marketplace.json     # marketplace registry (one plugin, source ./)
│   └── plugin.json          # plugin manifest
├── assets/
│   └── icon.svg             # plugin icon
├── PRIVACY.md               # what it writes, and that it collects nothing
├── SUPPORT.md               # where to ask for help
├── templates/agents/        # base definitions — built-in tools only
│   ├── director.md
│   ├── thinker.md
│   ├── super-thinker.md
│   ├── researcher.md
│   ├── executer.md
│   ├── partitioner.md
│   ├── simple-tasks.md
│   └── bug-hunter.md
├── integrations/            # optional fragments (tool grants + prose)
│   ├── serena.md
│   ├── graphify.md
│   └── python.md
├── bin/
│   ├── compose.py           # templates + fragments -> ~/.claude/agents; installs scripts + dk
│   ├── check.py             # guards: composition is deterministic, no empty tool grants, tooling runs
│   ├── partition.py         # map / plan / check / show / auto — advisory work partitioner
│   ├── bench.py             # per-agent tool calls, peak context, cost from your transcripts
│   └── squash.py            # folds [Wn]-tagged commits into one per tag
├── hooks/
│   ├── hooks.json           # git guard (PreToolUse/Bash|PowerShell), card (SessionStart), main meter (UserPromptSubmit, PostToolUse Agent|Task), focus gate (Stop)
│   ├── git_guard.py         # denies destructive git for subagents; in-process main meter and focus tick (--selftest)
│   ├── git_scan.py          # judges one command line; shared by git_guard.py and the Kimchi guard (--selftest)
│   ├── meter.py             # context meter: main and executer ladders; calls focus on prompts (--selftest)
│   ├── card.py              # SessionStart: emits card.md, resets meter levels on compact, focus re-inject (--selftest)
│   ├── card.md              # the delegation card, at most 250 tokens
│   ├── focus.py             # focus tracker library + Stop gate: `focus.py stop` (--selftest)
│   ├── kimchi_hook.py       # runs the card, meter and focus rules for the Kimchi extension (--selftest)
│   └── kitdir.py            # where the kit keeps its files; shared by the hooks and bin/ scripts
├── hosts/kimchi/            # what only Kimchi gets: extensions, skill, prompts, card, director launcher
├── commands/
│   ├── setup.md             # /delegate-kit:setup
│   ├── run.md               # /delegate-kit:run — hand an objective to the director
│   └── director.md          # /delegate-kit:director — director mode on/off for a project
└── skills/
    ├── subagents/
    │   ├── SKILL.md         # the /subagents delegation playbook
    │   └── partition.md     # reference: partition procedure, pipelining, git guard
    └── focus/
        └── SKILL.md         # /delegate-kit:focus: the tracker rules for the model
```

Note there is no `agents/` directory: composed definitions are installed to `~/.claude/agents/`, so
exactly one definition per agent name exists. See the install section for why.

Setup also installs the partition tooling outside the plugin, so agents can reach it (the plugin
root isn't exported to a subagent's shell):

```
~/.claude/delegate-kit/bin/
├── dk                       # sh launcher with the interpreter baked in
├── partition.py
├── bench.py
├── squash.py
├── kitdir.py                # shared: where the kit keeps its files
├── meter.py, card.py, card.md, focus.py   # hook scripts
└── config.json              # one level up: ~/.claude/delegate-kit/config.json
```

## Contributing

Issues and PRs welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). Good first contributions: a new specialist agent that fills a real gap, or sharper briefing guidance in the skill.

## License

[MIT](LICENSE) © Thyra AI
