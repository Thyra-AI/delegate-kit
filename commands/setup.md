---
name: setup
description: Install or reconfigure the delegate-kit subagents, picking which optional integrations (Serena, graphify, or your own) they are wired for. Detects what is actually available in this environment, confirms the picks with you, then writes the composed agent definitions to ~/.claude/agents. Run this after installing the plugin, after adding or removing an MCP server, and after upgrading the plugin.
allowed-tools: Bash(python --version), Bash(python3 --version), Bash(py -3 --version), Bash(python ${CLAUDE_PLUGIN_ROOT}/bin/compose.py:*), Bash(python3 ${CLAUDE_PLUGIN_ROOT}/bin/compose.py:*), Bash(py -3 ${CLAUDE_PLUGIN_ROOT}/bin/compose.py:*), Bash(command -v:*), Read, AskUserQuestion
---

# delegate-kit — setup

Compose the eight subagent definitions from the shipped templates plus whichever
optional integrations this environment actually has, and install them to
`~/.claude/agents`.

**Why this exists.** Agent frontmatter is static — `tools:` is read at load time, with
no conditionals. An agent granted a tool whose MCP server isn't installed carries dead
instructions; an agent denied a tool the user *does* have navigates worse than it could.
So the tool grants and the matching prose are composed per machine instead of shipped
fixed.

**The plugin deliberately ships no `agents/` directory.** If it did, its copies would
register alongside the composed ones under the same names, and which one a caller
spawned would be a coin flip. Composing into `~/.claude/agents` keeps exactly one
definition per agent.

## 1. Discover

First pick the interpreter, once, and use it for every command below. Don't assume
`python` is usable: on Windows it can be the Microsoft Store stub, and on older systems
it can be Python 2. Probe it, and read the version it prints:

```
python --version
```

A line reading `Python 3.8` or newer means use `python`. Anything else (not found, the
Store stub's error, Python 2, too old) means run `python3 --version` and use that one if it
prints 3.8 or newer. Below, `<py>` stands for whichever passed.

```
<py> "${CLAUDE_PLUGIN_ROOT}/bin/compose.py" --list
```

This prints every fragment found, in both the plugin's `integrations/` and the user's
`~/.claude/delegate-kit/integrations/` (same name = the user's wins), each with a
`detect_mcp` (an MCP server name), a `detect_bin` (an executable on PATH), or neither.

If neither passes, try `py -3 --version` (same check). If none work, stop and tell the user
delegate-kit's setup needs Python 3.8+ on PATH — don't try to compose by hand.

## 2. Detect what's actually here

For each fragment, work out whether its dependency is present:

- **`detect_mcp`** — check your own available tools for `mcp__<server>__*`. They may be
  deferred rather than loaded, so search for them before concluding a server is absent.
  Deferred-but-listed counts as present.
- **`detect_bin`** — check PATH, e.g. `command -v <bin>`.
- **Neither** — some fragments declare no detection because presence isn't the question.
  The shipped `python` fragment is one: `python` on PATH says nothing about whether the
  code this user reviews is Python. Treat these as *ask, never assume* — list them
  unselected and let the user say.

Report what you found as a short list: present, absent, and the one case worth calling
out — a fragment whose dependency you could **not** determine either way.

## 3. Confirm with the user

Detection is a starting proposal, not the answer. Ask with `AskUserQuestion`, multi-select,
listing every discovered fragment with its title and whether you detected it. Pre-select the
detected ones. Two reasons the user may override you: they may have a server configured per
project rather than globally, and they may simply not want an agent wired for something they
have.

If nothing is discoverable at all, say so and offer to compose with no integrations — that
is a valid, working setup, just built-ins only.

In the same `AskUserQuestion` call, ask a second, single-select question: **which model the
`director` runs on** — `fable` or `opus`. Both are top-tier; which judges better shifts between
releases, so this is the user's call. If `~/.claude/agents/.delegate-kit-stamp.json` exists, read its
`director_model` and list that one first as the current choice; otherwise list `fable` first.
This pin is also what director mode (`/delegate-kit:director on`) runs the whole session on.

The same call carries a third, single-select question: **do you run open-weight or non-Claude models in
Claude Code?** (for example through a proxy or `ANTHROPIC_BASE_URL`). It sets `focus.auto`, the switch for
`delegate-kit:focus`, a hook-enforced task tracker that keeps weak models on the user's request:

- `open` (recommended if yes): tracking starts by itself, but only when the session's model is not a Claude
  model (or the model is unknown and `ANTHROPIC_BASE_URL` points at a non-Anthropic host);
- `off` (recommended if no): nothing happens until the user types `/delegate-kit:focus <task>`;
- `always`: every session starts a tracker on its first prompt, whatever the model.

If `~/.claude/delegate-kit/config.json` exists, read its `focus.auto` and list that one first as the current
choice; otherwise list `off` first. Whatever they pick, `/delegate-kit:focus` stays available by hand.

**Only if Kimchi is here** (`command -v kimchi` succeeds), add a fourth, single-select question to the same call:
**where to install** — `Claude Code` (first), `Claude Code and Kimchi`, or `Kimchi only`. Never install for
Kimchi without this answer: it writes into the user's Kimchi folder. With `Kimchi only`, skip step 4 and ignore
the director-model and focus answers; they don't apply there.

## 4. Compose

```
<py> "${CLAUDE_PLUGIN_ROOT}/bin/compose.py" --enable <comma,separated,names> --director-model <fable|opus> --focus-auto <off|open|always>
```

Pass `--enable ""` for none. `--director-model` is sticky: left off, the previous compose's
choice is kept (fable on a first install). `--focus-auto` is sticky the same way and touches only the
`focus.auto` key of `~/.claude/delegate-kit/config.json` (created if absent; every other key is left alone). Add `--dry-run` first if the user wants to see what changes
before it lands. Existing files in `~/.claude/agents` are backed up to
`~/.claude/agents/.delegate-kit-backup` before being overwritten.

Composition is **declarative, not incremental**: the output is a function of the templates
plus the enabled set, so re-running with a smaller set genuinely removes an integration —
tools and prose both. That's how you uninstall one.

### Kimchi, if they picked it

```
<py> "${CLAUDE_PLUGIN_ROOT}/bin/compose.py" --host kimchi --list
<py> "${CLAUDE_PLUGIN_ROOT}/bin/compose.py" --host kimchi --enable <names> --dry-run
```

Kimchi has its own MCP servers, so choose the names again: from the fragments the user picked above, leave out any
with a `detect_mcp` whose `mcp_present` is false in this list. Show the user the dry run's `would move` lines, if
there are any: those are files of theirs that make way, kept in `delegate-kit/backup/` under the Kimchi folder.
Then run the second command without `--dry-run`. It prints every path it wrote. `--focus-auto` works as above;
`--director-model` does not apply.

## 5. Report

If you installed for Kimchi, tell the user: restart Kimchi; the fleet is the `subagents` skill plus
`/delegate-kit-run <objective>`, and the main session is the director; `/delegate-kit-focus <task>` tracks a long task;
`sh <kimchi folder>/delegate-kit/bin/director` starts a session that can only direct; `researcher` now replaces Kimchi's built-in
Researcher; one extension blocks pushes and destructive git in subagents, another adds the session card, size meter and focus
tracking; what was moved to the backup
folder; and the permission rule compose printed, which lets agents run `dk partition` without being stopped. Don't edit
Kimchi's `permissions.json` unless the user asks for it.

For Claude Code, tell the user:

- which agents were written, and which integrations each ended up with (the script prints
  this per file — `thinker`, `super-thinker` and `director` take none by design: the first two
  have no file access, and the director's only tool is spawning the others), and which model the
  director is pinned to;
- that the partition tooling was installed too: `partition.py`, `bench.py` and `squash.py`, plus a
  `dk` launcher, in `~/.claude/delegate-kit/bin/` (under `$CLAUDE_CONFIG_DIR` if that is set).
  Compose prints the launcher path; repeat it to the user. Agents call it as
  `sh ~/.claude/delegate-kit/bin/dk partition ...`;
- the focus setting: what `focus.auto` is now (`off`, `open` or `always`), that `/delegate-kit:focus <task>`
  works either way, and that the other `focus.*` keys (stale limits, stop gate, ...) live in
  `~/.claude/delegate-kit/config.json`. A Stop hook was added with the plugin; it does nothing unless a
  tracker is active;
- that **a new session is required** — agent definitions load at session start, so the
  current session still has the old ones;
- **how to use the `director`** — it is not spawned like the others, it's the agent you talk to.
  Its only tool is spawning the other seven, so every read and edit lands in a worker's context
  instead of the expensive one. Give the project route first — it is the only one that
  works everywhere, the desktop app included, where there is no command line to pass a flag to:
  `/delegate-kit:director on`. The `claude --agent director` flag is the terminal-only, one-session
  alternative. (`/delegate-kit:run` hands it a single
  objective from a normal session instead, at a higher cost — mention it as the one-off path, not
  the default.) If a director ever reports it cannot spawn, raise
  `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`;
- if any `~/.claude/agents/*.md` existed before, that the originals are in
  `.delegate-kit-backup`.

Then check for the duplicate-definition trap and warn if it applies: if a **project**
`.claude/agents/` directory defines any of the same eight names, or an older delegate-kit
install is still enabled with its own `agents/`, those register alongside these and the
model may spawn either. Name the conflicting paths; let the user decide what to remove.

## 6. Offer to turn on director mode here

Composing the agents does not make any of them the session agent — `director` included. Since the
settings route is the only one available in the desktop app, offer it rather than leaving the user
to find it:

> Want new sessions in this project to start as the `director`? `/delegate-kit:director on` sets
> that up, and `off` undoes it.

Point them at the command; do not run it for them. It owns details this one has no business
touching — the local settings file rather than the committed one, merging rather than overwriting,
refusing to clobber an `agent` key someone else set, and the `.gitignore`/ledger checks. Setup
composes agent definitions; flipping a project's session agent is a separate, deliberate act.

Be straight about the trade before turning it on, because it is easy to be surprised by:

- every new session on this folder has **no file tools at all** — no reading, editing, or running
  commands directly, only delegation. That is the entire point, but it is a real change to how the
  project feels to work in;
- it takes effect on the **next** session, not this one;
- undoing it is `/delegate-kit:director off`, best run from a normal session — a director has no
  file tools, so switching itself off means delegating the edit.

Suggest it for projects with real multi-step work in them. For a project where the user mostly asks
one-off questions, the director is a top-model-priced middleman — say so instead of pushing it.

Also check `.gitignore` covers `.delegate-kit/` (the run ledger). If it does not, offer to add it.

## Writing a new integration

To wire the agents for an MCP server that has no fragment yet, drop a file in
`~/.claude/delegate-kit/integrations/<name>.md`:

```markdown
---
name: mytool
title: MyTool — what it does
detect_mcp: mytool          # or: detect_bin: mytool
agents: executer, researcher, simple-tasks
tools: mcp__mytool__thing_one, mcp__mytool__thing_two
tools@simple-tasks: mcp__mytool__thing_one
---

## MyTool

Prose teaching the agent how and when to use it. This is spliced in at the
`<!-- delegate-kit:integrations -->` marker in the template.

## agent:researcher

Optional per-agent override — replaces the shared prose above for this one agent.
```

`agents:` limits which agents the fragment applies to. `tools@<agent>` narrows the grant
for one agent (the runner doesn't need the full symbol-navigation set the researcher does).
A fragment with an empty `tools:` adds prose only — right for a CLI tool that runs through Bash.

Fragments in `~/.claude/delegate-kit/integrations/` are never touched by a plugin update,
which also makes that the place for anything you don't want in a public repo.
