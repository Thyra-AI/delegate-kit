#!/usr/bin/env python3
"""Check how the installed Kimchi harness treats agents, without using a real model for them.

    python research/kimchi_probe.py [path/to/kimchi]

Builds a throwaway project in a temp dir, serves a scripted fake model on localhost, runs Kimchi
against it once, and prints one PASS/FAIL line per fact that research/kimchi-support-plan.md relies on.
Exit 0 = all facts hold, 1 = some changed, 2 = the probe could not run.

Kimchi itself may still contact its own service (session title, model list), and it refreshes its own
files in ~/.config/kimchi/harness when it starts.

`python bin/check.py --host kimchi --live` reuses run_kimchi() here on the agents compose writes.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TIMEOUT = 90  # Kimchi sometimes prints its answer in -p mode and never exits


def agent(kind, script, **extra):
    return ("Agent", {"subagent_type": kind, "description": "[W1] " + script,
                      "prompt": "SCRIPT:" + script, "run_in_background": False, **extra})


def bash(command):
    return ("bash", {"command": command})


SCRIPTS = {
    "MAIN": [bash("echo MAIN-DKBLOCKME"), agent("probe-lower", "LOWER"), agent("probe-caps", "CAPS"),
             agent("probe-none", "NONE"), agent("probe-lower", "CALL", model="mock/call")],
    "LOWER": [bash("echo SUB-DKBLOCKME"), bash("echo SHELL=$BASH_VERSION")],
    "CAPS": [], "NONE": [], "CALL": [],
}

AGENTS = {
    "probe-lower": 'tools: read, grep, find, bash\nmodels: ["mock/pin"]\nthinking: low',
    "probe-caps": 'tools: Read, Grep, Glob, Bash\nmodels: ["mock/pin"]',
    "probe-none": 'tools: none\nextensions: false\nskills: false\nmodels: ["mock/pin"]',
}

EXTENSION = """
import { appendFileSync } from "node:fs";
const model = (id) => ({ id, name: id, reasoning: true, input: ["text"],
  thinkingLevelMap: { xhigh: "xhigh", max: "max" },
  cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 200000, maxTokens: 8000 });
export default function (pi) {
  pi.registerProvider("mock", { baseUrl: "http://127.0.0.1:__PORT__/v1", apiKey: "dummy",
    api: "openai-completions", models: ["main", "pin", "call"].map(model) });
  pi.on("tool_call", async (event, ctx) => {
    if (event.toolName !== "bash") return;
    const sub = Boolean(ctx.sessionManager.getHeader()?.parentSession);
    appendFileSync(__LOG__, JSON.stringify({ command: event.input.command, sub }) + "\\n");
    if (String(event.input.command).includes("DKBLOCKME")) return { block: true, reason: "dk-probe-blocked" };
  });
}
"""


def text(content):
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content or [] if isinstance(p, dict))


def make_handler(seen, scripts, tokens):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            msgs = req["messages"]
            found = re.findall(r"SCRIPT:(\w+)", " ".join(text(m["content"]) for m in msgs if m["role"] == "user"))
            name = found[-1] if found else None  # the last one: a forked session still holds its parent's
            step = sum(len(m.get("tool_calls") or []) for m in msgs if m["role"] == "assistant")
            seen.append({"script": name,
                         "system": " ".join(text(m["content"]) for m in msgs if m["role"] in ("system", "developer")),
                         "user": " ".join(text(m["content"]) for m in msgs if m["role"] == "user"),
                         "model": req["model"],
                         "tools": [t["function"]["name"] for t in req.get("tools") or []],
                         "effort": req.get("reasoning_effort"),
                         "results": [text(m["content"]) for m in msgs if m["role"] == "tool"]})
            script = scripts.get(name, [])
            if step < len(script):
                tool, args = script[step]
                delta = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": "c%s%d" % (name, step), "type": "function",
                    "function": {"name": tool, "arguments": json.dumps(args)}}]}
                finish = "tool_calls"
            else:
                delta, finish = {"role": "assistant", "content": "done %s" % name}, "stop"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            used = tokens.get(name, 100)
            usage = {"prompt_tokens": used, "completion_tokens": 10, "total_tokens": used + 10}
            for part in ({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                         {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage}):
                chunk = {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": req["model"], **part}
                self.wfile.write(("data: %s\n\n" % json.dumps(chunk)).encode())
            self.wfile.write(b"data: [DONE]\n\n")

    return Handler


def find_kimchi():
    found = shutil.which("kimchi")
    if found:
        return found
    local = Path.home() / "AppData" / "Local"
    for path in (local / "Kimchi/bin/kimchi.exe",
                 local / "Programs/kimchi-studio/resources/kimchi-harness/win32-x64/bin/kimchi.exe"):
        if path.is_file():
            return str(path)
    return None


def run_kimchi(kimchi, scripts, write_agents, timeout=TIMEOUT, prompt="SCRIPT:MAIN", args=(), env=None,
               tokens=None, inspect=None):
    """Run `kimchi -p <prompt>` once in a throwaway project against the fake model.

    Runs in yolo mode on purpose: in the other modes Kimchi asks a real model (on the user's account)
    whether a command is safe. So scripts may only hold commands that are harmless in an empty folder.

    `kimchi` is the program, or a list that starts it. `write_agents(dir)` fills the project's agents folder.
    `tokens` maps a script to the context size its replies report. `inspect(project_dir)` runs before the
    project is deleted. Returns (requests the model saw, bash calls
    the extension saw, stderr, whether Kimchi had to be stopped at the timeout)."""
    seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(seen, scripts, tokens or {}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    timed_out = False

    with tempfile.TemporaryDirectory(prefix="dk-kimchi-", ignore_cleanup_errors=True) \
            if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory(prefix="dk-kimchi-") as tmp:
        root = Path(tmp) / "project"
        agents, exts = root / ".kimchi/agents", root / ".config/kimchi/harness/extensions"
        agents.mkdir(parents=True)
        exts.mkdir(parents=True)
        write_agents(agents)
        log = Path(tmp) / "ext.log"
        (exts / "dkprobe.js").write_text(
            EXTENSION.replace("__PORT__", str(server.server_port)).replace("__LOG__", json.dumps(log.as_posix())),
            encoding="utf-8")
        try:
            run = subprocess.run(
                [*([kimchi] if isinstance(kimchi, str) else kimchi), "-p", "--approve", "--no-auto-update", "--model", "mock/main",
                 *(args or ("--session-dir", str(Path(tmp) / "sessions"))), "--allow-tool", "bash(echo *)", prompt],
                cwd=root, env={**os.environ, "KIMCHI_PERMISSIONS": "yolo", **(env or {})}, capture_output=True, text=True, encoding="utf-8", errors="replace",
                stdin=subprocess.DEVNULL, timeout=timeout)
            stderr = run.stderr
        except subprocess.TimeoutExpired:
            timed_out = True
            stderr = ""
        if inspect:
            inspect(root)
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    server.shutdown()
    return seen, calls, stderr, timed_out


def kimchi_version(kimchi):
    return subprocess.run([kimchi, "--version"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60).stdout.strip()


def write_probe_agents(folder):
    for name, front in AGENTS.items():
        (folder / (name + ".md")).write_text(
            "---\ndescription: probe\n%s\n---\nYou are a test probe.\n" % front, encoding="utf-8")


def main():
    kimchi = sys.argv[1] if len(sys.argv) > 1 else find_kimchi()
    if not kimchi:
        print("kimchi not found; pass its path as the first argument", file=sys.stderr)
        return 2
    print("kimchi", kimchi_version(kimchi))
    seen, calls, stderr, timed_out = run_kimchi(kimchi, SCRIPTS, write_probe_agents)
    if timed_out:
        print("note: kimchi did not exit within %ds; judging what it did before that" % TIMEOUT)

    by = {}
    for item in seen:
        by.setdefault(item["script"], []).append(item)
    if "MAIN" not in by:
        print("the fake model was never called\n" + stderr[-1500:], file=sys.stderr)
        return 2

    def first(name, key):
        return by[name][0][key] if name in by else None

    def results(name):
        return " ".join(by[name][-1]["results"]) if name in by else ""

    caps = first("CAPS", "tools")
    subs = {c["command"]: c["sub"] for c in calls}
    checks = [
        ("lowercase tool names are granted", {"read", "grep", "find", "bash"} <= set(first("LOWER", "tools") or [])),
        ("capitalised tool names are not", caps is not None and not {"read", "grep", "find", "bash"} & set(caps)),
        ("web tools are added despite a tools: list", "web_fetch" in (first("LOWER", "tools") or [])),
        ("no-tool agent has no tools", first("NONE", "tools") == []),
        ("models: in the file is ignored (parent's model runs)", first("LOWER", "model") == "main"),
        ("model on the Agent call is used", first("CALL", "model") == "call"),
        ("thinking in the file is used", first("LOWER", "effort") == "low"),
        ("extension blocks bash in the main session", "dk-probe-blocked" in results("MAIN")),
        ("extension blocks bash in a subagent", "dk-probe-blocked" in results("LOWER")),
        ("parentSession tells subagent from main",
         subs.get("echo MAIN-DKBLOCKME") is False and subs.get("echo SUB-DKBLOCKME") is True),
        ("bash tool is a real bash", re.search(r"SHELL=\d", results("LOWER")) is not None),
    ]
    for label, ok in checks:
        print("PASS" if ok else "FAIL", label)
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
