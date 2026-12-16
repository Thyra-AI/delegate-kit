# Plan: delegate-kit on Kimchi

Written 2026-12-16 against the local Kimchi harness v1.43.3 (bundled in Kimchi Studio), its source at
tag `v1.43.3`, the official docs, and this repo at 0.11.0.
Status: Phases 0 to 2 built. Phase 2 ran once with real models; Windows is untested. The harness was tested with a scripted fake model on localhost.
Repeated on macOS with Kimchi 1.63.0: every Phase 0 fact still holds (see "What Phase 1 changed").
Real models ran each agent once, on a tiny task. Model quality on real work is untested.

## Goal

One codebase, two hosts. `compose.py --host claude` keeps today's behaviour exactly.
`compose.py --host kimchi` installs working agents, skill, commands and git guard into Kimchi.

Done means: in a fresh Kimchi session on this Windows machine, all seven workers spawn with the right
tools and model, a subagent's `git push` is blocked, `dk partition` runs, and every Claude check still passes.

## Picking this up on another machine

This branch holds 0.11.0 (focus tracking), this plan and Phases 1 and 2.
Next step: Windows and a larger real task, then Phase 3.
Needs Python 3.8+. `python bin/check.py` should print `ok:`. Testing the Kimchi side also needs Kimchi installed;
check its version, since the results below are for v1.43.3. Rerun `/delegate-kit:setup` there to install the agents.

## Decisions

1. **Don't merge `origin/kimchi`.** It replaces Claude behaviour instead of adding a host. `hooks.json`,
   `meter.py` and `card.py` merge without conflict but break Claude Code, and six files conflict with 0.11.0.
   Take only: deliverables in `partition.py`, the `squash.py` selftest, the git guard's command-line mode, and
   MCP detection from `mcp.json`.
2. **Install by composing files, not as a Kimchi package (for now).** Kimchi auto-loads `hooks/hooks.json` from an
   installed package. Ours is written for `sh` and Claude, and Kimchi runs hooks through `cmd.exe` on Windows.
3. **Guard subagents with a Kimchi extension, not hooks.** Tested: a native `PreToolUse` hook fired for the main
   session only, while an extension's `tool_call` handler blocked `bash` in both. A subagent is recognisable by
   the `kimchi:subagent-session` entry in its session (not by `parentSession`, see Phase 2). An agent with `extensions: false` does not load the guard, so use that
   setting only for agents with no tools.
4. **The main session is the director.** Kimchi never gives subagents the `Agent` tool, so `director` is not
   installed as an agent.

## What Kimchi v1.43.3 does

| Topic | Fact | Consequence |
|---|---|---|
| Agents | `~/.config/kimchi/harness/agents/*.md`, or `.kimchi/agents/` in a trusted project | New install target |
| Tools | Lowercase: `read bash edit write grep find ls`. Tested: `Read, Grep, Glob, Bash` leaves an agent with none of them | Translate names |
| Model pin | The spawn code uses the call's `model`, else the parent's model. Tested: `models:` alone was ignored; `model` on the call worked | Write `models:` and also tell the caller to pass `model` |
| Extra tools | Tested: agents also get `web_fetch`, `web_search` and `mcp`, even with a `tools:` list. On 1.63.0 also one `mcp__<server>` tool per configured MCP server | `disallowed_tools` plus an `extensions:` allowlist |
| Limits | `thinking`, `max_turns`, `token_budget`, `max_duration` are native. Without `max_turns` an agent stops after 30 turns | Every agent sets `max_turns`. Replaces `effort`, `maxTurns` and part of the size meter |
| Nesting | Subagents never get `Agent` | Decision 4 |
| Commands | `harness/prompts/foo.md` becomes `/foo`; `$ARGUMENTS` works | Port `run`; replace `setup` and `director` |
| Skills | `harness/skills/<name>/SKILL.md` | Same format |
| Deny rules | `permissions.json` `deny` covers subagents **and** the main session | Optional only: it would also block your own pushes |
| Hook payload | No agent id, `transcript_path` always null | Meter and focus need an adapter |
| Transcripts | One JSONL per subagent beside the parent's, with usage per message | `bench` needs a second reader |

The branch's notes (tested on v1.27.0) are wrong about "no hook system" and "no slash commands".
They are right that subagents can't nest, and that callers should pass `model`.

## Proposed models

Availability checked locally with `--list-models`. The choices are a starting point, not benchmarked.

| Agent | Model (`kimchi-dev/`) | Thinking |
|---|---|---|
| super-thinker | `kimi-k3.1-pro` | max |
| thinker | `glm-5.3` | high |
| researcher, executer | `glm-5.3` | high |
| partitioner | `glm-5.3-flash` | high (the model has no `medium`; Kimchi would round it up) |
| bug-hunter | `deepseek-v4.1-flash-1214` | high |
| simple-tasks | `deepseek-v4.1-flash-1214` | low |

The branch pins `kimi-k3`. Kimchi's pricing page lists that and `minimax-m3` as retiring on 2026-12-17.

## Work

### Phase 0: harness test (done 2026-12-16)

| Question | Result |
|---|---|
| Tool names | Lowercase works. Capitalised names are dropped with a warning, or fail the spawn if `extensions: false` |
| Model | Only the call's `model` is used. `thinking` in the agent file is respected |
| Guard | An extension blocks `bash` inside subagents and can tell them from the main session |
| Windows shell | `bash` is Git Bash 5.3, and the installed `dk` launcher runs in it |
| No-tool agents | `tools: none`, `extensions: false`, `skills: false` gives zero tools |
| Transcripts | One JSONL per subagent, with `parentSession`, the agent type and usage per message |

Not covered: real models, the global install folders (the test used project folders), the `powershell` tool, and
Kimchi Studio's own window. In print mode (`-p`) Kimchi sometimes printed its answer but did not exit; the cause is
unknown, so automated tests need a timeout. The fake-model method is worth keeping for the Kimchi checks in W4: it's
free and repeatable.

### Phase 1: host support in compose (done 2026-12-16)

| WU | Work | Depends on |
|---|---|---|
| W1 | `HostProfile` in `bin/compose.py`: directories, tool names, blocked tools, frontmatter keys, models, MCP detection, launcher. Add `--host`, default `claude` | none |
| W2 | One shared kit-directory rule, replacing seven copies (`compose`, `meter`, `card`, `focus`, `events`, `bench`, `partition`) | W1 |
| W3 | Render the `dk` path per host in templates and skill text | W1 |
| W4 | `check.py --host`: current Claude expectations unchanged, plus a Kimchi table | W1 |
| W5 | Bring over the deliverables feature and squash selftest | none |

Accept when: composed Claude output is byte-identical to before, and both hosts pass `check.py`.

#### What Phase 1 changed from the plan

- **MCP access.** `disallowed_tools: mcp` does not stop the per-server tools, so any agent could reach every MCP
  server the user has. Each agent now has an `extensions:` allowlist: nothing, the web tools, or the servers a
  fragment grants. Tested on 1.63.0: extensions still load, so a guard extension still blocks `bash`.
  Not tested on 1.43.3.
- **Deliverables are opt-in.** On `origin/kimchi` every plan got an automatic split and new warnings. Here that
  happens only when a work unit declares `delivers`, or with `partition --deliverables`.
- **Kimchi's `dk` had no `bench` and no `hook`.** Both read Claude data. Phase 3 added them.
- **Kit directory.** `hooks/kitdir.py` holds the rule. The Kimchi launcher sets `DELEGATE_KIT_DIR`, so its scripts
  ignore `CLAUDE_CONFIG_DIR`. `git_guard.py` had an eighth copy of the
  rule, removed in W6.
- **`max_turns`** for agents other than the executer are first guesses, like the models.
- **Agent text that was not true on Kimchi:** handled in Phase 2, by the guard and by a short "On Kimchi" section in the
  executer and simple-tasks prompts.
- **Checks.** `check.py` runs both hosts; `--host kimchi --live` spawns the composed agents in the installed Kimchi.

### Phase 2: usable on Kimchi

| WU | Work | Depends on |
|---|---|---|
| W6 | Split `git_guard.py` into scanner and host adapter | W1 |
| W7 | Kimchi extension that sends subagent `bash` and `powershell` calls to the scanner and blocks on deny | W6 |
| W8 | Kimchi version of the `subagents` skill: tool names, models, passing `model` per spawn, no director agent | W3 |
| W9 | `/delegate-kit-run` prompt, with the main session orchestrating | W8 |
| W10 | Setup asks which host(s) to install; plain `compose.py --host kimchi` also works. README section | W1, W7, W8 |

Accept when the "Done means" list above passes in a live session with a real model, which needs Kimchi credit. This is the first release.

#### What Phase 2 found (built 2026-12-16)

- **`parentSession` does not identify a subagent.** `/branch`, `/clone` and `--fork` set it on ordinary sessions too, so
  the planned test would have blocked the user's own pushes after a branch. The guard looks for the
  `kimchi:subagent-session` entry instead (present in 1.27.0, 1.43.3 and 1.63.0). Unsaved sessions have neither, so it
  also recognises our agents by the generated note in their prompt. Gaps: other agents in unsaved sessions are not
  guarded, and a fork of a subagent's session still counts as a subagent.
- **The guard runs `git_scan.py` with Python directly**, not through `dk`, so it needs no `sh`. It fails open with one
  warning.
- **Testing can cost money.** Outside `yolo` mode Kimchi can ask a real model whether a command is safe. The probe now
  runs in `yolo` mode, and the install check runs under an empty `HOME` with no login.
- **Subagent `bash` stops after 120 seconds** without a `timeout`. The executer and simple-tasks prompts say so.
- **`skills: false` on every agent,** as on Claude; otherwise each prompt lists every skill the user has.
- **Own skill file.** `hosts/kimchi/SKILL.md` is written for Kimchi. `partition.md` stays shared, with edits that fail
  the compose if the source is reworded.
- **Backups.** `delegate-kit/installed.json` records what we wrote; anything else is moved to numbered backups.

#### Real-model run (2026-12-16, macOS, Kimchi 1.63.0, `auto` mode, headless)

One session on `glm-5.3` started all seven agents once in a throwaway repo, with no model names in the prompt.

- The main session loaded the skill and passed the right model each time; thinking levels and tools matched the table.
- The executer fixed, tested and committed. Its `git push` was blocked and it did not work around it.
- **`dk partition` was blocked** by Kimchi's permission classifier, as a script outside the project. The partitioner then
  wrote `schedule.json` by hand and said so. Its prompt now tells it to stop instead, and compose prints an allow rule for
  `dk partition`. With the rule
  added, a second real session ran `dk partition auto` and `check` and got a script-written schedule. It took five extra calls
  to find that `schedule.json` starts as a copy of `partition.json`; the prompt now says so (not rerun since).

Still open: Windows (the guard and the `powershell` tool), and Kimchi Studio's window.

### Phase 3: parity

| WU | Work |
|---|---|
| W11 | Focus tracking through the extension. It was built for open-weight models, so it matters most here |
| W12 | Size meter and session card, using usage data from extension events |
| W13 | Kimchi transcript reader for `dk bench` |
| W14 | Director mode: a launcher using `--tools` and `--append-system-prompt` |

#### What Phase 3 settled

- **One extension, rules in Python.** `session.js` forwards Kimchi's events to `hooks/kimchi_hook.py`, which calls the same
  `card.py`, `meter.py` and `focus.py` as on Claude. If it fails, everything is allowed and the user is warned once.
- **Thresholds fit the window.** Most Kimchi models have 1M tokens, some 262k. The meter scales down for small ones.
- **Focus refuses calls only once the tracker has a filled plan,** as on Claude. Before that it only reminds.
- **Focus ignores sessions without file tools** (the director launcher), which could not keep a tracker.
- **`dk bench` detects the format per file.** Kimchi writes one entry per response with final usage, and keeps subagent
  transcripts beside the parent's, named by its `subagents:record` entries. Kimchi's own cost fields are 0, so cost needs `--price`.
- **Director launcher.** `--tools` is an allowlist, and it does not reach the subagents, which keep their own tools.

Tested with the fake model on 1.63.0, and the bench on ten real transcripts. Two real-model runs followed (2026-12-16,
macOS, headless, throwaway repo):

- **Focus,** on `glm-5.3`: the session got the card, filled in the tracker, had an executer fix and commit, checked the
  tests itself and closed every step with evidence.
- **Director launcher,** on `kimi-k3.1-pro`: it only spawned agents, each on the right model. The bug-hunter found defects, a
  second executer fixed them, and a second review was clean. Three of its seven spawns only updated `state.md`; the prompt
  now asks for that only on material changes (not rerun since).

Not tested: the meter and the stop and stale checks with a real model (neither run reached them), the interactive window,
real compaction, Windows, and Kimchi Studio.

## Risks

- **Existing files.** `~/.config/kimchi/harness/skills/subagents` already holds an older Claude-only copy of the skill.
  Setup must back it up before replacing it.
- **Name clash.** Our `researcher` overrides Kimchi's built-in Researcher. Plan: keep the name and say so in setup.
- **Guard failure.** If Python is missing, the guard should allow the call and show a warning, as on Claude.
  It is a guardrail, not a sandbox.
- **Python on Windows.** `python3` is the Store stub here. Use the interpreter path compose already records.
- **Fast releases.** Kimchi is at v1.62.0; this machine has v1.43.3. Record the tested version and repeat Phase 0 on upgrade.

## Alternative: `kimchi claude`

This runs Claude Code itself through Kimchi, so plugins, agents and hooks should work unchanged. Our model pins are the
problem: names like `claude-sonnet-5-5` fail unless the Kimchi account serves Claude models. A compose option that writes
Kimchi model ids would cover it. It's a cheap extra after W1, but it doesn't help inside Kimchi or Kimchi Studio.

## Sources

- https://github.com/getkimchi/kimchi (tag `v1.43.3`: `docs/agents.md`, `docs/hooks.md`, `docs/subagent-permissions.md`,
  `src/extensions/agents/resolution/invocation-config.ts`, `src/extensions/permissions/rules.ts`)
- https://docs.kimchi.dev/docs/coding-skills.md, https://docs.kimchi.dev/docs/claude-code.md,
  https://docs.kimchi.dev/docs/model-apis-pricing.md
- https://github.com/earendil-works/pi (`packages/coding-agent/docs`: packages, prompt templates, session format)
