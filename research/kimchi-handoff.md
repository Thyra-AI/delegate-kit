# Handoff: build Kimchi support

> **Phases 1 and 2 are built** (2026-12-16). What follows is the brief it was built from. For what changed and what is next, read
> [the plan](kimchi-support-plan.md), "What Phase 1 changed from the plan" and "What Phase 2 found". Ask the user before running real models.

For the Claude session continuing this work on another machine. You have none of the earlier conversation;
this file and [kimchi-support-plan.md](kimchi-support-plan.md) are everything you need.

## Your task

The user wants delegate-kit to work on Kimchi as well as Claude Code. The research, plan and harness test are done.
**Build Phase 1 of the plan (W1 to W5), then stop and report.** Phase 2 is the first release usable on Kimchi;
ask the user before starting it.

## Start here

1. Be on branch `kimchi-host-support`, up to date with origin, with a clean tree.
2. Run `python bin/check.py`. It should print `ok:`. If it doesn't, fix or report that first.
3. Read the plan in full.
4. If Kimchi is installed, run `python research/kimchi_probe.py`. It checks the harness facts the plan depends on,
   using a fake local model for the agents. Any `FAIL` means that Kimchi version behaves differently from v1.43.3:
   update the plan before building on that fact. Phase 1 can be built without Kimchi installed.
5. Before editing anything, save the composed Claude agents as a baseline:
   `python bin/compose.py --out <scratch dir>/before --enable ""`, and again with `--enable python,serena`.

## Order of work

- **W1 first.** The others build on its `HostProfile`.
- **W2 and W3 next.** Both touch `bin/compose.py`, so don't run them in parallel with each other.
- **W4** after those. Use `research/kimchi_probe.py` as the starting point for a live Kimchi check, kept optional
  because Kimchi won't be installed everywhere.
- **W5** is independent. Take it from `origin/kimchi` by hand, only the `delivers`/deliverables code in
  `bin/partition.py` and the `--selftest` in `bin/squash.py`.

If the delegate-kit agents are installed, use the `subagents` skill. This is wide enough that its partition step applies.

## Done when

- Agents composed for Claude are byte-identical to the baseline from step 5, for both `--enable` sets.
- `python bin/check.py` passes for the Claude host with its existing expectations unchanged, and for the Kimchi host.
- `compose.py --host kimchi` into a scratch folder writes seven agents (no `director`) with lowercase tool names,
  Kimchi model ids, `thinking` and `max_turns`.
- The work is committed on `kimchi-host-support`.

## Already decided

- Do not merge `origin/kimchi`. It breaks Claude Code; the plan says which parts to take.
- `--host` defaults to `claude`, and existing Claude behaviour does not change.
- The git guard on Kimchi is an extension, not a hook. That is Phase 2.
- `director` is not installed on Kimchi, because subagents there can't start agents.

## Watch out for

- `python3` can be the Microsoft Store stub on Windows. Use the interpreter that works, as `compose.py` does.
- `compose.py` without `--out` writes to the real `~/.claude`. Use a scratch `--out` while developing.
- In print mode Kimchi sometimes answers and then never exits. Always set a timeout.
- The repo is public: no account details, personal paths or keys in commits.

## Ask the user before

- Pushing, opening a pull request, or touching `main`.
- Installing into the real Kimchi config folder (`~/.config/kimchi/harness`).
- Running real Kimchi models, which uses the user's credit.

## Not verified yet

No real Kimchi model has run these agents, so the model table in the plan is a starting point. Also untested:
installing into the global Kimchi folders, the `powershell` tool, and the Kimchi Studio window.
