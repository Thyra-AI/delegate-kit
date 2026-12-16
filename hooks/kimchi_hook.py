#!/usr/bin/env python3
"""Session hooks for Kimchi: what card.py, meter.py and focus.py do on Claude Code. Stdlib only.

hosts/kimchi/session.js runs this as `<python> -I -S kimchi_hook.py` for each event it forwards. One JSON
object on stdin:

    event           start | prompt | pre | post | gate | executer-post | cleanup | stop
    session_id, cwd, source, model, prompt, tool, input, failed, can_write, context_tokens,
    context_window, stop_active

and one on stdout, or nothing: {"context": text for the model, "block": reason, "notice": text for the user}.
FAIL-OPEN like the hooks it calls: any internal error exits 0 with no output.

    kimchi_hook.py --selftest
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)  # -I leaves the script's own folder out

import card  # noqa: E402
import focus  # noqa: E402
import meter  # noqa: E402

COMMAND = "/delegate-kit-focus"  # the prompt file compose installs
TOOLS = {"bash": "Bash", "powershell": "PowerShell", "edit": "Edit", "write": "Write", "Agent": "Agent"}


def use_this_install():
    """Files live beside this script, and nothing set for Claude Code on the same machine applies here."""
    if not os.environ.get("DELEGATE_KIT_DIR", "").strip():
        os.environ["DELEGATE_KIT_DIR"] = os.path.dirname(HERE)
    for name in ("CLAUDE_PROJECT_DIR", "ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL"):
        os.environ.pop(name, None)
    focus.COMMAND = COMMAND


def payload_of(req, event_name):
    """The Claude Code hook payload the shared code expects."""
    tool_input = dict(req["input"]) if isinstance(req.get("input"), dict) else {}
    if "path" in tool_input:
        tool_input["file_path"] = tool_input["path"]
    if req.get("failed"):
        tool_input = {}  # a failed edit changed nothing; the call still counts
    out = {"hook_event_name": event_name, "session_id": req.get("session_id"), "cwd": req.get("cwd"),
           "tool_name": TOOLS.get(req.get("tool"), req.get("tool")), "tool_input": tool_input}
    for key in ("source", "model", "context_tokens", "context_window"):
        if req.get(key) is not None:
            out[key] = req[key]
    if req.get("can_write") is False:
        out["agent_type"] = "director"  # focus.py leaves a session alone that cannot keep the tracker
    return out


def join(*parts):
    return "\n\n".join(p for p in parts if p)


def handle(req):
    """-> {"context", "block", "notice"} with the empty ones left out."""
    event, out = req.get("event"), {}
    if event == "start":
        got = card.handle(payload_of(req, "SessionStart")) or {}
        out = {"context": got.get("hookSpecificOutput", {}).get("additionalContext"), "notice": got.get("systemMessage")}
    elif event == "prompt":
        payload = payload_of(req, "UserPromptSubmit")
        text = req.get("prompt") or ""
        word, _, rest = text.strip().partition(" ")
        payload["prompt"] = ("/focus " + rest).strip() if word == COMMAND else text
        out = {"context": join(focus.on_prompt(payload), meter.main_nudge(payload))}
    elif event in ("pre", "post"):
        payload = payload_of(req, "PreToolUse" if event == "pre" else "PostToolUse")
        tick = focus.on_tick(payload, event) or {}
        if tick.get("deny"):
            out = {"block": tick["deny"]}
        else:
            out = {"context": join(tick.get("context"), meter.main_nudge(payload))}
    elif event in ("gate", "executer-post", "cleanup"):
        payload = payload_of(req, "PreToolUse" if event == "gate" else "PostToolUse")
        payload["agent_id"] = req.get("session_id")  # every Kimchi subagent has a session of its own
        if event == "gate":
            out = {"block": meter.executer_gate(payload)}
        elif event == "executer-post":
            out = {"context": meter.executer_post(payload)}
        else:
            meter.cleanup(payload)
    elif event == "stop":
        payload = payload_of(req, "Stop")
        payload["stop_hook_active"] = bool(req.get("stop_active"))
        got = focus.on_stop(payload) or {}
        out = {"block": got.get("reason"), "notice": got.get("systemMessage")}
    return {key: value for key, value in out.items() if value}


def selftest():
    import subprocess
    import tempfile

    bad = []

    def check(ok, what):
        if not ok:
            bad.append(what)

    with tempfile.TemporaryDirectory() as tmp:
        kit, proj = os.path.join(tmp, "kit"), os.path.join(tmp, "proj")
        os.makedirs(proj)
        # A Claude project dir and model in the environment must not be picked up.
        env = dict(os.environ, DELEGATE_KIT_DIR=kit, CLAUDE_PROJECT_DIR=tmp, ANTHROPIC_MODEL="claude-x")

        def run(event, raw=None, **req):
            req = dict({"event": event, "session_id": "s1", "cwd": proj}, **req)
            r = subprocess.run([sys.executable, "-I", "-S", os.path.abspath(__file__)], env=env, capture_output=True,
                               input=(json.dumps(req) if raw is None else raw).encode())
            check(r.returncode == 0 and not r.stderr, "%s: exit %d %s" % (event, r.returncode, r.stderr.decode()[-300:]))
            return json.loads(r.stdout.decode() or "{}")

        check("context" in run("start", source="startup"), "start: the card")
        check(run("prompt", prompt="hello") == {}, "prompt: nothing while focus is off")
        check(run("prompt", prompt=COMMAND + " x", can_write=False) == {}, "prompt: no tracker without file tools")
        got = run("prompt", prompt=COMMAND + " add a header row").get("context", "")
        check("[FOCUS] Task tracking is ON" in got and "add a header row" in got, "prompt: the focus command starts a task")
        check(os.path.isfile(os.path.join(proj, ".delegate-kit", "focus.md")), "prompt: the tracker is in cwd")
        tracker = os.path.join(proj, ".delegate-kit", "focus.md")
        with open(tracker, encoding="utf-8") as fh:
            text = fh.read()
        text = text.replace("## Done when\n", "## Done when\n- x\n").replace("## Plan\n", "## Plan\n- [>] 1. Do x\n")
        with open(tracker, "w", encoding="utf-8") as fh:
            fh.write(text.replace("## Now\n", "## Now\nDo x\n"))
        got = run("stop").get("block", "")
        check("not finished" in got, "stop: refused while steps are open")
        check("block" in run("stop", stop_active=True) or "notice" in run("stop", stop_active=True), "stop: answers again")
        seen = [run("pre", tool="bash", input={"command": "ls"}) for _ in range(17)]
        check(any("block" in r for r in seen), "pre: a stale tracker refuses the command")
        check(run("pre", tool="bash", input={"command": "cat .delegate-kit/focus.md"}) == {}, "pre: the tracker itself is exempt")
        got = run("start", source="compact").get("context", "")
        check("Context was compacted" in got, "start: the tracker returns after compaction")
        check("Reply only" in run("prompt", prompt=COMMAND + " off").get("context", ""), "prompt: off")

        check("200k" in run("pre", session_id="big", tool="bash", context_tokens=200000, context_window=1000000).get("context", ""),
              "meter: nudge at 200k")
        check(run("pre", session_id="big", tool="bash", context_tokens=200001, context_window=1000000) == {}, "meter: once")
        check("context" in run("pre", session_id="small", tool="bash", context_tokens=135000, context_window=262144),
              "meter: a small window is nudged at half of it")

        path = os.path.join(proj, "a.py")
        run("executer-post", session_id="e1", tool="edit", input={"path": path}, context_tokens=1000)
        run("executer-post", session_id="e1", tool="edit", input={"path": "b.py"}, failed=True, context_tokens=1000)
        got = run("executer-post", session_id="e1", tool="read", input={"path": path}, context_tokens=125000)
        check("SIZE-HANDBACK" in got.get("context", ""), "executer: told to wrap up")
        big = dict(session_id="e1", context_tokens=151000)
        check("block" in run("gate", tool="bash", input={"command": "ls"}, **big), "gate: other commands refused")
        check(run("gate", tool="bash", input={"command": "git status"}, **big) == {}, "gate: git status allowed")
        check(run("gate", tool="edit", input={"path": path}, **big) == {}, "gate: a file it changed is allowed")
        check("block" in run("gate", tool="edit", input={"path": "b.py"}, **big), "gate: a failed edit does not count")
        check(run("gate", tool="read", input={"path": "b.py"}, session_id="e1", context_tokens=1000) == {}, "gate: small is open")
        state = os.path.join(kit, "state", "e1.json")
        check(os.path.isfile(state), "executer: state saved")
        run("cleanup", session_id="e1")
        check(not os.path.exists(state), "cleanup: state removed")
        check(run("x", raw="not json") == {} and run("x", raw="") == {} and run("nonsense") == {}, "bad input: fail-open")

    print("kimchi_hook selftest: %d failed" % len(bad))
    for b in bad:
        print("FAIL: " + b)
    return 1 if bad else 0


def main(argv):
    if "--selftest" in argv:
        return selftest()
    try:
        use_this_install()
        out = handle(json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace")))
        if out:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
