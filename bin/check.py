#!/usr/bin/env python3
"""Regression checks for the composed agent definitions (Kimchi port).

Run after editing a template or compose.py:  python bin/check.py

What is guarded here (the port's version of the original Claude-plugin checks):

1. **Composition is deterministic.** Anthropic's prompt cache is content-keyed on
   a prefix, so a definition that differs between two composes turns a cheap cache
   read into a full cache write on every spawn. Nothing in a template may vary per
   run — no timestamps, no uuids, no template placeholders.

2. **The director stays tool-starved.** A fragment that omits `agents:` applies to
   every agent, so an ordinary user-authored integration can hand the director a
   file tool and silently void the one guarantee the feature is sold on. Composed
   with every integration enabled, `director` must still be exactly `Task, Agent`.

3. **No agent is left tool-less.** Measured on Claude Code 2.1.263: `tools: []`
   and `tools: ""` do NOT mean "no tools" — they resolve to every MCP tool in the
   environment, and an absent `tools:` line grants every built-in. A genuinely
   tool-less agent cannot be expressed; the harness refuses to spawn one. So an
   empty or missing grant is always a bug, never a way to say "none".

4. **The roster ships whole.** Eight agents from templates/agents, including a
   `partitioner` with a real tools grant. Every script answers `--help`.

5. **The executer backstop is up.** The composed executer has `maxTurns: 150`.

6. **The self-tests pass.** `bin/partition.py --selftest`, `bin/bench.py --selftest`,
   `bin/events.py --selftest` and `hooks/meter.py --selftest` pass.

7. **The git guard is a working standalone scanner.** `hooks/git_guard.py --selftest`
   passes, and the CLI entry denies blocked words passed as argv (`git stash`, a
   `sh -c 'git push'` wrapped in words) while passing allowed ones. `hooks/hooks.json`
   parses, and does NOT wire the guard as a Claude hook — the port is tool-agnostic
   (see KIMCHI-PORT.md); the Claude-marketplace hook wiring lives on the Claude line.

8. **Events read/write locations agree.** `bin/events.py` reads
   $KIMCHI_DK_DIR/state/events.jsonl and `hooks/meter.py` writes to the same
   $KIMCHI_DK_DIR root when it is set.

9. **The director model is the user's pick, and it sticks.** A plain compose pins the
   director to `fable`; `--director-model opus` pins it to `opus`; a later compose with
   no flag keeps `opus` (re-running setup to change integrations must not reset it).

`bench` transcript summarising is unported (needs a Kimchi transcript adapter), so the
bench checks stay aimed at the Claude-format transcripts the repo still ships.
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates" / "agents"
EXPECTED_AGENTS = 8
SCRIPTS = ("partition", "bench", "squash", "events")
# things whose value would differ between two composes
VOLATILE = re.compile(r"\{\{|\$\{|%\(|\buuid\b|\bdatetime\b|\btime\.time\b|<timestamp>", re.I)

failures = []
skipped = []  # checks that could not run here; a skip is never a pass (see --allow-skip)


def all_integrations():
    """Every fragment on disk, so the splice path is actually exercised."""
    d = ROOT / "integrations"
    return ",".join(sorted(p.stem for p in d.glob("*.md"))) if d.is_dir() else ""


def compose_into(outdir, enable=None):
    """Compose with the ported CLI: --agents-dir selects the target, --integrations points
    at the repo's fragments (compose's default is $KIMCHI_DK_DIR/integrations, user-level)."""
    cmd = [sys.executable, str(ROOT / "bin" / "compose.py"), "--agents-dir", str(outdir),
           "--integrations", str(ROOT / "integrations")]
    if enable:
        cmd += ["--enable", enable]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        failures.append("compose.py exited %d:\n%s" % (r.returncode, r.stderr.strip()))
    return sorted(Path(outdir).glob("*.md"))


def director_model(outdir):
    text = (Path(outdir) / "director.md").read_text(encoding="utf-8")
    m = re.search(r"^model:\s*(\S+)\s*$", text.split("---", 2)[1], re.M)
    return m.group(1) if m else None


def check_director_model():
    compose = [sys.executable, str(ROOT / "bin" / "compose.py"), "--agents-dir"]
    with tempfile.TemporaryDirectory() as d:
        steps = [([], "fable"), (["--director-model", "opus"], "opus"), ([], "opus"),
                 (["--director-model", "fable"], "fable")]
        for extra, want in steps:
            r = subprocess.run(compose + [d] + extra, capture_output=True, text=True)
            if r.returncode != 0:
                failures.append("compose.py %s exited %d: %s" % (extra, r.returncode, r.stderr.strip()))
                return
            got = director_model(d)
            if got != want:
                failures.append("compose %s pinned the director to %r, expected %r" % (extra or "(no flag)", got, want))
                return
        r = subprocess.run(compose + [d, "--director-model", "haiku"], capture_output=True, text=True)
        if r.returncode == 0:
            failures.append("compose accepted --director-model haiku; only fable/opus are allowed")


def check_executer_backstop(composed):
    """The composed executer keeps its `maxTurns: 150` native backstop."""
    exe = [p for p in composed if p.stem == "executer"]
    if not exe:
        failures.append("executer was not composed")
        return
    head = exe[0].read_text(encoding="utf-8").split("---", 2)
    fm = head[1] if len(head) > 2 else ""
    if not re.search(r"^maxTurns:\s*150\s*$", fm, re.M):
        failures.append("composed executer lacks `maxTurns: 150`")


def run_py(*args):
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True)


def check_roster(composed):
    names = sorted(p.stem for p in composed)
    if len(names) != EXPECTED_AGENTS:
        failures.append("roster has %d agents (%s), expected %d"
                        % (len(names), ", ".join(names), EXPECTED_AGENTS))
    part = [p for p in composed if p.stem == "partitioner"]
    if not part:
        failures.append("partitioner was not composed")
        return
    head = part[0].read_text(encoding="utf-8").split("---", 2)
    m = re.search(r"^tools:(.*)$", head[1] if len(head) > 2 else "", re.M)
    if not m or not [t for t in m.group(1).split(",") if t.strip()]:
        failures.append("partitioner has an empty or missing tools list")


CARD_MAX_TOKENS = 250
CHARS_PER_TOKEN = 3.5


def card_tokens(text):
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def check_card():
    """The card stays within its 250-token budget (estimated as ceil(chars / 3.5),
    deliberately pessimistic: English prose runs 3.5-4 characters per token)."""
    card = ROOT / "hooks" / "card.md"
    if not card.is_file():
        failures.append("hooks/card.md is missing")
    else:
        n = card_tokens(card.read_text(encoding="utf-8").strip())
        if n > CARD_MAX_TOKENS:
            failures.append("hooks/card.md is ~%d tokens (ceil(chars/%s)), limit %d" % (n, CHARS_PER_TOKEN, CARD_MAX_TOKENS))


def check_scripts_and_guard():
    for name in SCRIPTS:
        r = run_py(ROOT / "bin" / (name + ".py"), "--help")
        if r.returncode != 0:
            failures.append("bin/%s.py --help exited %d:\n%s"
                            % (name, r.returncode, r.stderr.strip()))
    for sub in ("worktrees", "join"):  # parallel-isolation subcommands (selftests run via partition --selftest)
        r = run_py(ROOT / "bin" / "partition.py", sub, "--help")
        if r.returncode != 0:
            failures.append("partition.py %s --help exited %d:\n%s" % (sub, r.returncode, r.stderr.strip()))
    guard = ROOT / "hooks" / "git_guard.py"
    if not guard.is_file():
        failures.append("hooks/git_guard.py is missing")
    else:
        r = run_py(guard, "--selftest")
        if r.returncode != 0:
            failures.append("git_guard.py --selftest failed:\n%s"
                            % (r.stdout + r.stderr).strip())
    for name in ("partition", "bench"):
        r = run_py(ROOT / "bin" / ("%s.py" % name), "--selftest")
        if r.returncode != 0:
            failures.append("%s.py --selftest failed:\n%s"
                            % (name, (r.stdout + r.stderr).strip()))
    meter = ROOT / "hooks" / "meter.py"
    if not meter.is_file():
        failures.append("hooks/meter.py is missing")
    else:
        r = run_py(meter, "--selftest")
        if r.returncode != 0:
            failures.append("meter.py --selftest failed:\n%s" % (r.stdout + r.stderr).strip())
    card = ROOT / "hooks" / "card.py"
    if not card.is_file():
        failures.append("hooks/card.py is missing")
    else:
        r = run_py(card, "--selftest")
        if r.returncode != 0:
            failures.append("card.py --selftest failed:" + chr(10) + "%s" % (r.stdout + r.stderr).strip())
    manifest = ROOT / "hooks" / "hooks.json"
    try:
        text = manifest.read_text(encoding="utf-8")
        json.loads(text)
    except (OSError, ValueError) as exc:
        failures.append("hooks/hooks.json does not parse: %s" % exc)
        return
    if "hooks/git_guard.py" in text:
        failures.append("hooks/hooks.json still wires git_guard.py as a Claude hook, but the ported "
                        "guard is a standalone argv scanner: fed a Claude hook payload it exits 2 and "
                        "denies nothing. Wire it via `dk git-guard -- '<command>'` instead.")
    # CLI entry: blocked commands as argv words (quoting boundaries preserved), allowed ones pass.
    for words, want in ((["git", "stash"], 1), (["sh", "-c", "git push"], 1),
                        (["sh", "-c", "echo hi; git push"], 1), (["git status"], 0),
                        (["grep", "git push", "docs/"], 0)):
        r = subprocess.run([sys.executable, str(guard), "--"] + words, capture_output=True, text=True)
        if (r.returncode == 1) != (want == 1):
            failures.append("git_guard CLI %r: rc %d, expected %d (%s%s)"
                            % (words, r.returncode, want, r.stdout.strip(), r.stderr.strip()))


def check_bench_summary():
    """`bench --summary` on synthetic transcripts holding a forked copy (a second session file that
    re-writes the parent's lines, plus its own new response) and a compaction boundary: the copy must
    not double-count requests, tool calls or cost, and --since / --project must narrow the result."""
    def asst(mid, ts, tokens_in, out, tools=(), side=False):
        rec = {"type": "assistant", "timestamp": ts, "isSidechain": side,
               "message": {"id": mid, "model": "claude-sonnet-x", "stop_reason": "end_turn",
                           "usage": {"input_tokens": tokens_in, "output_tokens": out},
                           "content": [{"type": "tool_use", "id": t, "name": n, "input": {"k": t}}
                                       for t, n in tools]}}
        return rec
    boundary = {"type": "system", "subtype": "compact_boundary", "timestamp": "2026-03-02T10:01:30Z",
                "compactMetadata": {"trigger": "auto", "preTokens": 9, "postTokens": 1}}
    m1 = asst("m1", "2026-03-02T10:01:00Z", 1000, 50, [("t1", "Agent"), ("t2", "Bash")])
    parent = [m1, m1, boundary,  # a response written twice (split line)
              asst("m3", "2026-03-02T10:02:00Z", 3000, 20, [("t3", "Read")]),
              asst("s9", "2026-03-02T10:02:30Z", 9999, 9, [("t9", "Bash")], side=True)]
    child = [asst("a1", "2026-03-02T10:01:10Z", 500, 10, [("b1", "Bash")], side=True),
             asst("a2", "2026-03-02T10:01:20Z", 700, 10, side=True)]
    fork = parent + [asst("m4", "2026-03-02T10:03:00Z", 4000, 5, [("t4", "Bash")])]

    def put(path, recs):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        pa, pb = home / "projects" / "proj-a", home / "projects" / "proj-b"
        for sid in ("S1", "S2"):  # S2 is the fork: same history, same subagent run, one new response
            put(pa / (sid + ".jsonl"), parent if sid == "S1" else fork)
            put(pa / sid / "subagents" / "agent-a1.jsonl", child)
            (pa / sid / "subagents" / "agent-a1.meta.json").write_text(
                json.dumps({"agentType": "executer", "description": "[W1] x", "toolUseId": "t1"}), encoding="utf-8")
        put(pb / "B1.jsonl", [asst("ob", "2026-01-01T00:00:00Z", 100, 1, [("o1", "Bash")]),
                              asst("nb", "2026-03-05T00:00:00Z", 100, 1, [("n1", "Bash")])])
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(home))

        def summary(*extra):
            r = subprocess.run([sys.executable, str(ROOT / "bin" / "bench.py"), "--summary", "--json", *extra],
                               capture_output=True, text=True, env=env, timeout=60)
            if r.returncode != 0:
                failures.append("bench --summary %s exited %d:\n%s" % (" ".join(extra), r.returncode, r.stderr.strip()))
                return None
            return json.loads(r.stdout)
        a = summary("--since", "2026-03-01", "--project", "proj-a")
        if a:
            main, ex = a["main"], a["by_type"].get("executer", {})
            want = [("main requests", main["requests"], 3), ("main tool calls", main["tool_calls"], 4),
                    ("executer requests", ex.get("requests"), 2), ("executer tool calls", ex.get("tool_calls"), 1),
                    ("executer runs", ex.get("runs"), 1), ("main peak p50", main["peak_p50"], 3000),
                    ("main peak p90", main["peak_p90"], 3800), ("executer peak", ex.get("peak_p50"), 700),
                    ("total requests", a["total"]["requests"], 5), ("duplicate requests", a["duplicates_removed"]["requests"], 4),
                    ("duplicate tool calls", a["duplicates_removed"]["tool_calls"], 4)]
            for name, got, exp in want:
                if got != exp:
                    failures.append("bench --summary forked-duplicate case: %s = %r, expected %r" % (name, got, exp))
            if abs(a["total"]["cost"] - 0.01935) > 1e-9:
                failures.append("bench --summary cost %r, expected 0.01935 (a forked copy was double-counted)"
                                % a["total"]["cost"])
        both = summary("--since", "2026-03-01")
        if both and both["main"]["requests"] != 4:
            failures.append("bench --summary over all projects: %r main requests, expected 4" % both["main"]["requests"])
        late = summary("--since", "2026-03-04")
        if late and (late["main"]["requests"], late["workers"]["requests"]) != (1, 0):
            failures.append("bench --summary --since 2026-03-04 kept older requests: %r" % (late["main"],))
        r = subprocess.run([sys.executable, str(ROOT / "bin" / "bench.py"), "--summary", "--since", "2026-03-01"],
                           capture_output=True, text=True, env=env, timeout=60)
        if r.returncode != 0 or "TOTAL" not in r.stdout:
            failures.append("bench --summary text output failed (%d):\n%s" % (r.returncode, (r.stdout + r.stderr).strip()))
    # unfinalized-output estimate flag, mixed aware/naive timestamps, and a malformed transcript file
    def unfin(mid, ts, chars):
        return {"type": "assistant", "timestamp": ts,
                "message": {"id": mid, "model": "claude-sonnet-x", "usage": {"input_tokens": 10, "output_tokens": 2},
                            "content": [{"type": "text", "text": "x" * chars}]}}
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        pc = home / "projects" / "proj-c"
        pc.mkdir(parents=True)
        recs = [unfin("u1", "2026-03-02T10:00:00Z", 1000), unfin("u2", "2026-03-02T10:00:05", 500)]
        (pc / "C1.jsonl").write_text("\n".join(json.dumps(x) for x in recs) + "\n", encoding="utf-8")
        bad = unfin("bad", "2026-03-02T10:00:09Z", 10)
        bad["message"]["usage"]["input_tokens"] = "not-a-number"
        (pc / "C2.jsonl").write_text(json.dumps(bad) + "\n", encoding="utf-8")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(home))
        cmd = [sys.executable, str(ROOT / "bin" / "bench.py"), "--summary", "--since", "2026-03-01"]
        r = subprocess.run(cmd + ["--json"], capture_output=True, text=True, env=env, timeout=60)
        if r.returncode != 0:
            failures.append("bench --summary with mixed naive/aware timestamps or a bad file exited %d:\n%s"
                            % (r.returncode, r.stderr.strip()))
        else:
            t = json.loads(r.stdout)
            got = (t["total"]["requests"], t["total"]["unfinalized_requests"], t["total"]["output_estimated"],
                   t["total"]["output"], t["files_skipped"])
            if got != (2, 2, 600, 600, 1):
                failures.append("bench --summary estimate/skip case: (requests, unfinalized, estimated, output, "
                                "skipped) = %r, expected (2, 2, 600, 600, 1)" % (got,))
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
        if r.returncode != 0 or "~600" not in r.stdout or "unfinalized responses: 2" not in r.stdout \
                or "1 transcript file(s) skipped" not in r.stdout:
            failures.append("bench --summary text lacks the ~ estimate flag / unfinalized total / skipped notice (%d):\n%s"
                            % (r.returncode, (r.stdout + r.stderr).strip()))



def check_serena_fragment():
    """The Serena fragment must carry the exact 1.5.3 parameter names that agents
    habitually get wrong, the activation step, and must not send agents to
    initial_instructions (the fragment carries the essentials)."""
    path = ROOT / "integrations" / "serena.md"
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    for needle in ("name_path_pattern", "recursive", "activate_project"):
        if needle not in text:
            failures.append("integrations/serena.md lacks `%s`" % needle)
    head, _, body = text.partition("\n---\n")
    for line in body.splitlines():
        low = line.lower()
        if "initial_instructions" in low and not re.search("never|don't|do not", low):
            failures.append("integrations/serena.md tells agents to use initial_instructions: %r"
                            % line.strip()[:80])
    if "initial_instructions" in head:
        failures.append("integrations/serena.md grants the initial_instructions tool")


def check_events():
    """`events.py` summarises a synthetic events.jsonl, and its default location agrees
    with the writer: with $KIMCHI_DK_DIR set, events.py reads <kit>/state/events.jsonl and
    hooks/meter.py resolves <kit>/state under the same root."""
    import importlib.util
    rows = [{"ts": "2026-10-01T10:00:00Z", "role": "main", "level": "delegate", "context": 210000, "calls": 3},
            {"ts": "2026-10-02T10:00:00Z", "role": "executer", "level": "L1", "context": 1, "calls": 40},
            {"ts": "2026-10-02T11:00:00Z", "role": "executer", "level": "L2", "context": 2, "calls": 60}]

    def verify(r, label):
        try:
            out = json.loads(r.stdout)
        except ValueError:
            failures.append("%s did not print JSON (rc %d): %s" % (label, r.returncode, (r.stdout + r.stderr).strip()[:300]))
            return
        if (r.returncode != 0 or out.get("total") != 3 or len(out.get("last", [])) != 2
                or out.get("by_role") != {"executer": 2, "main": 1}
                or out.get("by_day", {}).get("2026-10-02") != 2 or out.get("skipped") != 1):
            failures.append("%s summarised the synthetic log wrongly: %s" % (label, r.stdout.strip()[:300]))

    events_py = ROOT / "bin" / "events.py"
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "events.jsonl"
        log.write_text("\n".join(json.dumps(x) for x in rows) + "\ngarbage\n", encoding="utf-8")
        verify(run_py(events_py, "--file", log, "--json", "--last", "2"), "events.py --json")
        r = run_py(events_py, "--file", log, "--json", "--since", "2026-10-02")
        try:
            since_total = json.loads(r.stdout).get("total")
        except ValueError:
            since_total = None
        if r.returncode != 0 or since_total != 2:
            failures.append("events.py --since did not filter by day: %s" % (r.stdout + r.stderr).strip()[:300])
        if run_py(events_py, "--since", "yesterday").returncode != 2:
            failures.append("events.py accepted a malformed --since")
        r = run_py(events_py, "--file", log, "--json", "--since", "2026-10-2")
        try:
            unpadded = (json.loads(r.stdout).get("total"), json.loads(r.stdout).get("since"))
        except ValueError:
            unpadded = None
        if r.returncode != 0 or unpadded != (2, "2026-10-02"):
            failures.append("events.py --since 2026-10-2 was not normalised/compared as a date: %s"
                            % (r.stdout + r.stderr).strip()[:300])
        r = run_py(events_py, "--file", d)
        if r.returncode == 0 or "cannot read" not in r.stderr:
            failures.append("events.py reported a directory --file as a clean read (rc %d): %s"
                            % (r.returncode, (r.stdout + r.stderr).strip()[:200]))
        with tempfile.TemporaryDirectory() as kit:
            state = Path(kit) / "state"
            state.mkdir()
            (state / "events.jsonl").write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
            env = dict(os.environ, KIMCHI_DK_DIR=kit)
            r = subprocess.run([sys.executable, str(events_py), "--json"],
                               capture_output=True, text=True, env=env)
            try:
                from_kit = json.loads(r.stdout).get("total")
            except ValueError:
                from_kit = None
            if r.returncode != 0 or from_kit != 3:
                failures.append("events.py ignored $KIMCHI_DK_DIR/state: %s"
                                % (r.stdout + r.stderr).strip()[:300])
            spec = importlib.util.spec_from_file_location("dk_meter", ROOT / "hooks" / "meter.py")
            meter = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(meter)
            os.environ["KIMCHI_DK_DIR"] = kit
            try:
                got = (meter.kit_dir(), meter.state_dir())
            finally:
                os.environ.pop("KIMCHI_DK_DIR", None)
            if got != (kit, os.path.join(kit, "state")):
                failures.append("meter.py does not honour $KIMCHI_DK_DIR: kit_dir()/state_dir()=%r" % (got,))
        if run_py(events_py, "--selftest").returncode != 0:
            failures.append("events.py --selftest failed")


def main():
    enable = all_integrations()
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        first = compose_into(a, enable)
        second = compose_into(b, enable)

        if [p.name for p in first] != [p.name for p in second]:
            failures.append("compose produced a different set of files on two runs")
        else:
            for pa, pb in zip(first, second):
                if pa.read_bytes() != pb.read_bytes():
                    failures.append(
                        "%s is not byte-identical across two composes — the cache "
                        "prefix would change on every spawn" % pa.name
                    )

        check_roster(first)
        check_executer_backstop(first)

        for path in first:
            head = path.read_text(encoding="utf-8").split("---", 2)
            fm = head[1] if len(head) > 2 else ""
            m = re.search(r"^tools:(.*)$", fm, re.M)
            if not m:
                failures.append(
                    "%s has no `tools:` line, so it inherits every built-in tool "
                    "(~29k tokens of schema per spawn)" % path.name
                )
                continue
            value = m.group(1).strip()
            if value in ("", "[]", '""', "''", "none", "None"):
                failures.append(
                    "%s declares `tools: %s`, which grants every MCP tool in the "
                    "environment rather than none" % (path.name, value or "<empty>")
                )

        starved = {"director": ["Agent", "Task"], "thinker": ["Skill"],
                   "super-thinker": ["Skill"]}
        for path in first:
            if path.stem not in starved:
                continue
            head = path.read_text(encoding="utf-8").split("---", 2)
            if len(head) <= 2:
                failures.append("%s has no parseable frontmatter" % path.name)
                continue
            m = re.search(r"^tools:(.*)$", head[1], re.M)
            got = [t.strip() for t in (m.group(1) if m else "").split(",") if t.strip()]
            if sorted(got) != sorted(starved[path.stem]):
                failures.append(
                    "%s composed with tools %r, expected %r -- a fragment has "
                    "widened an agent whose value is what it cannot do"
                    % (path.stem, got, starved[path.stem])
                )

    for tpl in sorted(TEMPLATES.glob("*.md")):
        hit = VOLATILE.search(tpl.read_text(encoding="utf-8"))
        if hit:
            failures.append(
                "%s contains %r, which would vary between composes and break the "
                "cache prefix" % (tpl.name, hit.group(0))
            )

    check_serena_fragment()
    check_director_model()
    check_scripts_and_guard()
    check_bench_summary()
    check_card()
    check_events()

    if failures:
        print("FAIL (%d)" % len(failures))
        for f in failures:
            print("  - " + f)
        return 1
    if skipped:
        for note in skipped:
            print("SKIPPED: " + note)
        if "--allow-skip" not in sys.argv[1:]:
            print("FAIL: %d check(s) could not run; pass --allow-skip" % len(skipped))
            return 1
        print("WARNING: passing with skipped checks (--allow-skip); this is NOT a full pass")
    print("ok: composition is deterministic; every agent has a real tools: grant; the roster ships; "
          "the executer backstop is up; the git guard scans argv with quoting intact; events/meter "
          "locations agree; the director model is selectable and sticky")
    return 0


if __name__ == "__main__":
    sys.exit(main())
