"""cy, cy-follow, cag and the cy-crons hook, on a fake claude and a fake herdr in a throwaway home folder."""

import fcntl
import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CY = ROOT / "bin" / "cy"
FOLLOW = ROOT / "bin" / "cy-follow"
CAG = ROOT / "bin" / "cag"
HOOK = ROOT / "claude" / "bin" / "cy-crons"

FAKE_CLAUDE = r'''#!/usr/bin/env python3
"""A fake claude: registers like the real one, writes a turn to its transcript, waits for SIGTERM or exits."""
import json, os, signal, sys, time
from pathlib import Path
home = Path(os.environ["HOME"])
argv = sys.argv[1:]
with open(home / "argv.log", "a") as f:
    f.write(json.dumps(argv) + "\n")
def opt(name):
    return argv[argv.index(name) + 1] if name in argv else None
sid = opt("--session-id") if ("--session-id" in argv and ("--fork-session" in argv or "--resume" not in argv)) else opt("--resume")
name = opt("-n")
reg = home / ".claude" / "sessions" / f"{os.getpid()}.json"
reg.parent.mkdir(parents=True, exist_ok=True)
start = time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(time.time()))
reg.write_text(json.dumps({"pid": os.getpid(), "sessionId": sid, "name": name, "status": "idle", "kind": "interactive",
                           "procStart": start, "cwd": os.getcwd(), "nameSource": "user"}))
tr = home / ".claude" / "projects" / "-fake" / f"{sid}.jsonl"
tr.parent.mkdir(parents=True, exist_ok=True)
prompt = argv[-1] if argv and not argv[-1].startswith("-") and argv[-2:-1] != ["--settings"] else ""
with open(tr, "a") as f:
    f.write(json.dumps({"type": "user", "message": {"content": prompt or "(none)"}, "timestamp": "2026-11-01T10:00:00Z",
                        "permissionMode": opt("--permission-mode")}) + "\n")
    f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": os.environ.get("FAKE_REPLY", "ok")}],
                        "model": "claude-haiku-5-5"}, "timestamp": "2026-11-01T10:00:01Z"}) + "\n")
def bye(*_):
    reg.unlink(missing_ok=True)
    sys.exit(0)
signal.signal(signal.SIGTERM, bye)
code = os.environ.get("FAKE_CLAUDE_EXIT")
if code is not None:
    time.sleep(0.5)
    reg.unlink(missing_ok=True)
    sys.exit(int(code))
while True:
    time.sleep(1)
'''

FAKE_HERDR = r'''#!/bin/bash
echo "$*" >> "$HOME/herdr.log"
case "$1 $2" in
  "workspace list") echo '{"result":{"workspaces":[{"workspace_id":"w1","label":"projects"}]}}' ;;
  "pane get") if [ "$3" = "w1:p9" ]; then echo '{"error":{"code":"pane_not_found"}}'; exit 1; fi
              echo '{"result":{"pane":{"pane_id":"'"$3"'","tab_id":"w1:t1","workspace_id":"w1"}}}' ;;
  "tab get") echo '{"result":{"tab":{"tab_id":"'"$3"'","label":"probe-window"}}}' ;;
  "workspace get") echo '{"result":{"workspace":{"workspace_id":"'"$3"'","label":"projects"}}}' ;;
  "tab create") echo '{"result":{"tab":{"tab_id":"w1:t5"},"root_pane":{"pane_id":"w1:p5"}}}' ;;
  *) echo '{"result":{"type":"ok"}}' ;;
esac
'''


OLD_GET = 'echo \'{"result":{"pane":{"pane_id":"\'"$3"\'","tab_id":"w1:t1","workspace_id":"w1"}}}\' ;;'
NEW_GET = 'echo \'{"result":{"pane":{"pane_id":"w9:p1","tab_id":"w9:t1","workspace_id":"w9"}}}\' ;;'


class World:
    """A throwaway HOME with a fake claude and herdr first on PATH."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        bindir = self.home / "bin"
        bindir.mkdir()
        for name, body in (("claude", FAKE_CLAUDE), ("herdr", FAKE_HERDR)):
            (bindir / name).write_text(body)
            (bindir / name).chmod(0o755)
        # a test run from inside a cy window must not carry that window's identity into the throwaway world
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("CLAUDECODE", "HERDR_SOCKET_PATH", "CY_SESSION", "CY_STARTED_BY")}
        self.env.update(HOME=str(self.home), PATH=f"{bindir}:{os.environ['PATH']}", HERDR_PANE_ID="w1:p1",
                        HERDR_TAB_ID="w1:t1", HERDR_WORKSPACE_ID="w1", CY_NO_FOLLOWER="1")
        self.state = self.home / ".local" / "state" / "cy"
        return self

    def __exit__(self, *exc):
        for p in self.state.glob("*.loop.json") if self.state.exists() else []:
            pid = json.loads(p.read_text()).get("launched_pid")
            if pid:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.tmp.cleanup()

    def module(self, path: Path, name: str):
        old = os.environ.get("HOME")
        os.environ["HOME"] = str(self.home)
        try:
            loader = importlib.machinery.SourceFileLoader(name, str(path))
            mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
            loader.exec_module(mod)
        finally:
            os.environ["HOME"] = old
        return mod

    def loops(self) -> list[dict]:
        return [json.loads(p.read_text()) for p in sorted(self.state.glob("*.loop.json"))]

    def argv(self) -> list[list[str]]:
        log = self.home / "argv.log"
        return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []

    def cy(self, *args, env=None, wait=True, stdin=subprocess.DEVNULL):
        e = dict(self.env, **(env or {}))
        p = subprocess.Popen([sys.executable, str(CY), *args], env=e, cwd=self.home, stdin=stdin,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if wait:
            out, err = p.communicate(timeout=60)
            return p.returncode, out, err
        return p


def until(pred, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.2)
    return pred()


class Loop(unittest.TestCase):
    def hook(self, w, body):
        hook = w.home / ".config" / "cy" / "launch-env"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/sh\n" + body)
        hook.chmod(0o755)

    def test_the_hook_gets_the_key_once_a_named_token_and_its_pin_is_recorded(self):
        with World() as w:
            self.hook(w, 'echo "$@" >> "$HOME/hook.log"\necho pin=project\n')
            p = w.cy("-n", "probe-pin", "--token", "project", wait=False)
            loop = until(lambda: (w.loops() or [{}])[0].get("launched_pid") and w.loops()[0])
            until(lambda: list((w.home / ".claude" / "sessions").glob("*.json")))
            (w.state / "next").mkdir(exist_ok=True)
            (w.state / "next" / f"{loop['id']}.json").write_text(json.dumps({"for_pid": loop["launched_pid"],
                                                                              "conversation": loop["id"]}))
            os.kill(loop["launched_pid"], signal.SIGTERM)
            until(lambda: len(w.argv()) >= 2)
            os.kill(until(lambda: w.loops()[0]["launched_pid"] != loop["launched_pid"] and w.loops()[0]["launched_pid"]),
                    signal.SIGTERM)
            p.communicate(timeout=30)
            calls = (w.home / "hook.log").read_text().splitlines()
            self.assertEqual(calls, [f"project {loop['id']}", f"default {loop['id']}"])
            self.assertEqual((w.loops()[0]["token"], w.loops()[0]["pinned"]), ("project", True))

    def test_token_of_gives_the_hook_the_askers_key_once(self):
        with World() as w:
            self.hook(w, 'echo "$@" >> "$HOME/hook.log"\necho token=personal\n')
            w.cy("-n", "probe-kid2", "--token-of", "asker-key", env={"FAKE_CLAUDE_EXIT": "0"})
            kid = w.loops()[0]["id"]
            self.assertEqual((w.home / "hook.log").read_text().splitlines(), [f"default {kid} asker-key"])

    def test_a_resume_with_token_of_gives_the_hook_the_askers_key_once(self):
        with World() as w:
            self.hook(w, 'echo "$@" >> "$HOME/hook.log"\necho token=personal\n')
            w.cy("-n", "probe-back", env={"FAKE_CLAUDE_EXIT": "0"})
            sid = w.loops()[0]["id"]
            w.cy("-r", "probe-back", "--token-of", "asker-key", env={"FAKE_CLAUDE_EXIT": "0"})
            self.assertEqual((w.home / "hook.log").read_text().splitlines(), [f"default {sid}", f"default {sid} asker-key"])

    def test_a_branch_gives_the_hook_its_parent_once(self):
        with World() as w:
            self.hook(w, 'echo "$@" >> "$HOME/hook.log"\necho token=personal\n')
            w.cy("-n", "probe-par", env={"FAKE_CLAUDE_EXIT": "0"})
            parent = w.loops()[0]["id"]
            w.cy("-r", "probe-par", "--branch", "probe-kid", env={"FAKE_CLAUDE_EXIT": "0"})
            kid = next(l["id"] for l in w.loops() if l["name"] == "probe-kid")
            self.assertIn(f"default {kid} {parent}", (w.home / "hook.log").read_text().splitlines())

    def test_a_new_session_gets_its_own_id_bypass_and_the_agent_view_off(self):
        with World() as w:
            code, out, err = w.cy("-n", "probe-one", "hello", env={"FAKE_CLAUDE_EXIT": "0"})
            self.assertEqual(code, 0, err)
            loop = w.loops()[0]
            argv = w.argv()[0]
            self.assertEqual(argv[argv.index("--session-id") + 1], loop["id"])
            self.assertEqual(argv[argv.index("--permission-mode") + 1], "bypassPermissions")
            settings = json.loads(argv[argv.index("--settings") + 1])
            self.assertTrue(settings["disableAgentView"])
            self.assertEqual(settings["hooks"]["Stop"][0]["hooks"][0]["command"], str(HOOK))  # cy-crons saves the crons
            self.assertEqual(argv[-1], "hello")
            self.assertEqual((loop["status"], loop["end"]), ("ended", "exit"))
            self.assertIn("ended. ⏎ resumes it here", out)

    def test_a_restart_order_relaunches_the_same_conversation_in_the_same_loop(self):
        with World() as w:
            p = w.cy("-n", "probe-two", env={}, wait=False)
            loop = until(lambda: (w.loops() or [{}])[0].get("launched_pid") and w.loops()[0])
            sid, pid = loop["id"], loop["launched_pid"]
            until(lambda: list((w.home / ".claude" / "sessions").glob("*.json")))
            (w.state / "next").mkdir(exist_ok=True)
            (w.state / "next" / f"{sid}.json").write_text(json.dumps(
                {"for_pid": pid, "conversation": sid, "name": "probe-two", "prompt": "[cy restart] carry on"}))
            os.kill(pid, signal.SIGTERM)
            until(lambda: len(w.argv()) >= 2)
            second = w.argv()[1]
            self.assertEqual(second[second.index("--resume") + 1], sid)
            self.assertEqual(second[-1], "[cy restart] carry on")
            self.assertFalse((w.state / "next" / f"{sid}.json").exists())
            os.kill(until(lambda: w.loops()[0]["launched_pid"] != pid and w.loops()[0]["launched_pid"]), signal.SIGTERM)
            p.communicate(timeout=30)
            self.assertEqual(w.loops()[0]["restarts"], 1)

    def test_a_retire_order_ends_the_session_as_retired(self):
        with World() as w:
            p = w.cy("-n", "probe-three", wait=False)
            loop = until(lambda: (w.loops() or [{}])[0].get("launched_pid") and w.loops()[0])
            until(lambda: list((w.home / ".claude" / "sessions").glob("*.json")))
            (w.state / "next").mkdir(exist_ok=True)
            (w.state / "next" / f"{loop['id']}.json").write_text(json.dumps({"for_pid": loop["launched_pid"],
                                                                              "end": "retired"}))
            os.kill(loop["launched_pid"], signal.SIGTERM)
            p.communicate(timeout=30)
            self.assertEqual(w.loops()[0]["status"], "retired")
            self.assertEqual(len(w.argv()), 1)

    def test_a_stale_order_for_another_process_never_relaunches(self):
        with World() as w:
            p = w.cy("-n", "probe-four", wait=False)
            loop = until(lambda: (w.loops() or [{}])[0].get("launched_pid") and w.loops()[0])
            until(lambda: list((w.home / ".claude" / "sessions").glob("*.json")))
            (w.state / "next").mkdir(exist_ok=True)
            (w.state / "next" / f"{loop['id']}.json").write_text(json.dumps({"for_pid": 1, "conversation": loop["id"]}))
            os.kill(loop["launched_pid"], signal.SIGTERM)
            p.communicate(timeout=30)
            self.assertEqual(len(w.argv()), 1)
            self.assertEqual(w.loops()[0]["end"], "exit")

    def test_a_crash_says_how_to_resume(self):
        with World() as w:
            code, out, err = w.cy("-n", "probe-five", env={"FAKE_CLAUDE_EXIT": "3"})
            self.assertEqual(code, 3)
            self.assertEqual(w.loops()[0]["status"], "crashed")
            self.assertIn("cy -r probe-five", err)

    def test_resume_refuses_a_session_live_in_another_window(self):
        with World() as w:
            p = w.cy("-n", "probe-six", wait=False)
            until(lambda: (w.loops() or [{}])[0].get("launched_pid"))
            code, out, err = w.cy("-r", "probe-six")
            self.assertEqual(code, 1)
            self.assertIn("is live in", err)
            code, out, err = w.cy("-n", "probe-six")
            self.assertEqual(code, 1)
            self.assertIn("already live", err)
            os.kill(w.loops()[0]["launched_pid"], signal.SIGTERM)
            p.communicate(timeout=30)

    def test_resume_by_name_after_exit_keeps_the_key_and_conversation(self):
        with World() as w:
            w.cy("-n", "probe-seven", env={"FAKE_CLAUDE_EXIT": "0"})
            sid = w.loops()[0]["id"]
            code, out, err = w.cy("-r", "probe-seven", env={"FAKE_CLAUDE_EXIT": "0"})
            self.assertEqual(code, 0, err)
            second = w.argv()[1]
            self.assertEqual(second[second.index("--resume") + 1], sid)
            self.assertEqual(len(w.loops()), 1)

    def test_branch_opens_a_copy_under_a_new_key(self):
        with World() as w:
            w.cy("-n", "probe-eight", env={"FAKE_CLAUDE_EXIT": "0"})
            sid = w.loops()[0]["id"]
            code, out, err = w.cy("-r", "probe-eight", "--branch", "probe-eight-alt", env={"FAKE_CLAUDE_EXIT": "0"})
            self.assertEqual(code, 0, err)
            kid = next(l for l in w.loops() if l["name"] == "probe-eight-alt")
            self.assertEqual(kid["conversation"], kid["id"])  # its own conversation, not the one it was copied from
            argv = w.argv()[1]
            self.assertIn("--fork-session", argv)
            self.assertEqual(argv[argv.index("--resume") + 1], sid)
            self.assertNotEqual(argv[argv.index("--session-id") + 1], sid)
            self.assertEqual(len(w.loops()), 2)

    def test_resume_by_id_finds_that_session_not_a_newer_branch_copy_that_lists_its_conversation(self):
        with World() as w:
            w.cy("-n", "probe-orig", env={"FAKE_CLAUDE_EXIT": "0"})
            sid = w.loops()[0]["id"]
            w.cy("-r", "probe-orig", "--branch", "probe-orig-copy", env={"FAKE_CLAUDE_EXIT": "0"})
            kid = next(l for l in w.loops() if l["name"] == "probe-orig-copy")
            self.assertIn(sid, kid["conversations"])  # a copy lists the conversation it was copied from
            code, out, err = w.cy("-r", sid, env={"FAKE_CLAUDE_EXIT": "0"})
            self.assertEqual(code, 0, err)
            argv = w.argv()[-1]
            self.assertEqual(argv[argv.index("-n") + 1], "probe-orig")
            self.assertNotIn("--fork-session", argv)

    def test_unknown_name_and_bad_name_are_refused(self):
        with World() as w:
            self.assertEqual(w.cy("-r", "nobody")[0], 1)
            self.assertEqual(w.cy("-n", "Bad Name")[0], 1)

    def test_refuses_inside_a_claude_session(self):
        with World() as w:
            self.assertEqual(w.cy("-n", "x", env={"CLAUDECODE": "1"})[0], 2)

    def test_the_prompt_file_is_read_and_removed(self):
        with World() as w:
            pf = w.home / "prompt.txt"
            pf.write_text("a long prompt with `backticks` and $DOLLARS")
            w.cy("-n", "probe-nine", "--prompt-file", str(pf), env={"FAKE_CLAUDE_EXIT": "0"})
            self.assertEqual(w.argv()[0][-1], "a long prompt with `backticks` and $DOLLARS")
            self.assertFalse(pf.exists())

    def test_resume_in_another_window_records_that_window(self):
        with World() as w:
            w.cy("-n", "probe-ten", env={"FAKE_CLAUDE_EXIT": "0"})
            w.cy("-r", "probe-ten", env={"FAKE_CLAUDE_EXIT": "0", "HERDR_PANE_ID": "w4:p2", "HERDR_TAB_ID": "w4:t2"})
            self.assertEqual((w.loops()[0]["pane"], w.loops()[0]["tab"]), ("w4:p2", "w4:t2"))

    def test_a_failing_launch_hook_never_launches(self):
        with World() as w:
            hook = w.home / ".config" / "cy" / "launch-env"
            hook.parent.mkdir(parents=True)
            hook.write_text("#!/bin/sh\necho no token >&2\nexit 1\n")
            hook.chmod(0o755)
            code, out, err = w.cy("-n", "probe-eleven")
            self.assertEqual(code, 1)
            self.assertIn("launch hook", err)
            self.assertEqual(w.argv(), [])
            self.assertEqual(w.loops()[0]["status"], "crashed")

    def test_a_prompt_file_on_a_resume_keeps_the_re_arm_notice(self):
        with World() as w:
            w.cy("-n", "probe-pf", env={"FAKE_CLAUDE_EXIT": "0"})
            sid = w.loops()[0]["id"]
            (w.state / "crons").mkdir()
            (w.state / "crons" / f"{sid}.json").write_text(json.dumps({"session_crons": [{"schedule": "*/5 * * * *",
                                                                                          "prompt": "tick"}]}))
            pf = w.home / "p.txt"
            pf.write_text("Session start: do your steps.")
            w.cy("-r", "probe-pf", "--prompt-file", str(pf), env={"FAKE_CLAUDE_EXIT": "0"})
            prompt = w.argv()[1][-1]
            self.assertTrue(prompt.startswith("Session start: do your steps."), prompt)
            self.assertIn("tick", prompt)

    def test_a_loop_stopped_with_esc_after_the_crons_were_saved_is_not_re_armed(self):
        with World() as w:
            w.cy("-n", "probe-esc", env={"FAKE_CLAUDE_EXIT": "0"})
            sid = w.loops()[0]["id"]
            crons = w.state / "crons"
            crons.mkdir()
            (crons / f"{sid}.json").write_text(json.dumps({"session_crons": [{"schedule": "*/2 * * * *",
                                                                              "prompt": "tick"}], "at": time.time() - 60}))
            tr = next((w.home / ".claude" / "projects").glob(f"*/{sid}.jsonl"))
            with open(tr, "a") as f:
                f.write(json.dumps({"type": "user", "message": {"content": [{"type": "text",
                                    "text": "[Request interrupted by user]"}]},
                                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n")
            w.cy("-r", "probe-esc", env={"FAKE_CLAUDE_EXIT": "0"})
            self.assertNotIn("tick", " ".join(w.argv()[1]))

    def test_a_resume_re_arms_the_session_crons_it_lost(self):
        with World() as w:
            w.cy("-n", "probe-twelve", env={"FAKE_CLAUDE_EXIT": "0"})
            sid = w.loops()[0]["id"]
            crons = w.state / "crons"
            crons.mkdir()
            (crons / f"{sid}.json").write_text(json.dumps({"session_crons": [
                {"schedule": "*/5 * * * *", "prompt": "check the PR"}, {"schedule": "0 9 * * *", "prompt": "durable",
                                                                         "durable": True}]}))
            w.cy("-r", "probe-twelve", env={"FAKE_CLAUDE_EXIT": "0"})
            prompt = w.argv()[1][-1]
            self.assertTrue(prompt.startswith("[cy restart]"), prompt)
            self.assertIn("check the PR", prompt)
            self.assertNotIn("durable", prompt)


class StateRule(unittest.TestCase):
    def setUp(self):
        loader = importlib.machinery.SourceFileLoader("cy_rule", str(CY))
        self.cy = importlib.util.module_from_spec(importlib.util.spec_from_loader("cy_rule", loader))
        loader.exec_module(self.cy)

    def turn(self, prompt, reply, **extra):
        return [{"type": "user", "message": {"content": prompt}},
                dict({"type": "assistant", "message": {"content": [{"type": "text", "text": reply}]}}, **extra)]

    def test_the_rows_in_order(self):
        st = self.cy.state_of
        table = "| Needs you | PRs awaiting a review |\n|---|---|\n| 1. Decide the retry window | |\n"
        self.assertEqual(st({"status": "busy"}, [])["state"], "working")
        self.assertEqual(st({"status": "shell"}, [])["state"], "working (background command)")
        self.assertEqual(st({"status": "waiting", "waitingFor": "permission prompt"}, [])["needs"], "permission prompt")
        self.assertEqual(st({"status": "idle"}, self.turn("go", "API Error: 429", isApiErrorMessage=True))["state"],
                         "stopped: API error")
        self.assertEqual(st({"status": "idle"}, self.turn("go", "✅ Nothing left for you: safe to close."))["state"], "done")
        got = st({"status": "idle"}, self.turn("go", table))
        self.assertEqual((got["state"], got["needs"]), ("waiting on you", "Decide the retry window"))
        nothing = "| Needs you | PRs |\n|---|---|\n| Nothing needed from you | |\n"
        self.assertEqual(st({"status": "idle"}, self.turn("go", nothing))["state"], "idle")
        self.assertEqual(st({"status": "idle"}, self.turn("go", "Which one?"))["waiting_kind"], "question")

    def test_a_restart_prompt_never_hides_the_ask(self):
        table = "| Needs you | PRs |\n|---|---|\n| 1. Send the two DRI messages | |\n"
        recs = self.turn("go", table) + self.turn("[cy restart] Restarted at 00:12.", "Re-armed the loop.")
        self.assertEqual(self.cy.state_of({"status": "idle"}, recs)["needs"], "Send the two DRI messages")

    def test_a_request_prompt_is_never_marked_as_a_restart(self):
        self.assertEqual(self.cy.rearm_text("none", "Check the PR again"), "Check the PR again")
        recs = self.turn("go", "done.") + self.turn("Check the PR again", "Which reviewer should I ask?")
        self.assertEqual(self.cy.state_of({"status": "idle"}, recs)["waiting_kind"], "question")

    def test_the_followers_version_covers_cy_too(self):
        self.assertIn(self.cy.file_version(self.cy.ME), self.cy.follower_version())


def Follower_module():
    loader = importlib.machinery.SourceFileLoader("cy_follow_states", str(FOLLOW))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("cy_follow_states", loader))
    loader.exec_module(mod)
    return mod


class Follower(unittest.TestCase):
    def setup_session(self, w, status="idle"):
        """A live cy session: its loop file, its lock held by the test, a launched process and its registry row."""
        cy = w.module(CY, "cy_t")
        sid = "11111111-2222-3333-4444-555555555555"
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        cy.write_json(cy.loop_file(sid), {"id": sid, "name": "probe-f", "conversations": [sid], "conversation": sid,
                                          "status": "live", "launched_pid": child.pid,
                                          "launched_start": cy.started_at(child.pid), "pane": "w1:p1", "tab": "w1:t1"})
        lock = open(cy.lock_file(sid), "a")
        fcntl.flock(lock, fcntl.LOCK_EX)
        reg = w.home / ".claude" / "sessions"
        reg.mkdir(parents=True, exist_ok=True)
        began = time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(cy.started_at(child.pid)))
        (reg / f"{child.pid}.json").write_text(json.dumps({"pid": child.pid, "sessionId": sid, "name": "probe-f",
                                                            "status": status, "kind": "interactive", "procStart": began}))
        return cy, sid, child, lock

    def follower(self, w):
        old = os.environ.copy()
        os.environ.update(HOME=str(w.home), PATH=w.env["PATH"], CY_NO_FOLLOWER="1")
        try:
            return w.module(FOLLOW, "cy_follow_t"), old
        except Exception:
            os.environ.clear()
            os.environ.update(old)
            raise

    def test_a_restart_waits_for_three_idle_seconds_then_orders_and_signals(self):
        with World() as w:
            cy, sid, child, lock = self.setup_session(w)
            fm, old = self.follower(w)
            try:
                f = fm.Follower()
                (fm.cy.STATE / "enabled").touch()
                req = fm.cy.submit(sid, "restart", {"token": "project"})
                f.tick()
                self.assertIsNone(fm.cy.result_of(req))  # not idle for 3 s yet
                self.assertTrue((req.parent / "doing" / req.name).exists())  # claimed
                f.idle_since[sid] = time.time() - 5
                f.tick()
                order = json.loads(fm.cy.next_file(sid).read_text())
                self.assertEqual((order["for_pid"], order["token"], order["conversation"]), (child.pid, "project", sid))
                self.assertEqual(child.wait(timeout=10), -signal.SIGTERM)
                self.assertEqual(fm.cy.result_of(req)["result"], "done")
                self.assertIn("report-agent --source kc-cy --agent claude --state idle w1:p1 -- cy -r probe-f",
                              (w.home / "herdr.log").read_text())
            finally:
                os.environ.clear()
                os.environ.update(old)
                child.kill()
                child.wait()
                lock.close()

    def test_a_busy_session_is_never_interrupted(self):
        with World() as w:
            cy, sid, child, lock = self.setup_session(w, status="busy")
            fm, old = self.follower(w)
            try:
                f = fm.Follower()
                req = fm.cy.submit(sid, "restart", {})
                f.idle_since[sid] = time.time() - 60
                f.tick()
                self.assertIsNone(fm.cy.result_of(req))
                self.assertIsNone(child.poll())
            finally:
                os.environ.clear()
                os.environ.update(old)
                child.kill()
                child.wait()
                lock.close()

    def test_a_rename_to_a_live_name_is_refused(self):
        with World() as w:
            cy, sid, child, lock = self.setup_session(w)
            fm, old = self.follower(w)
            try:
                f = fm.Follower()
                req = fm.cy.submit(sid, "rename", {"to": "probe-f"})
                f.tick()
                self.assertEqual(fm.cy.result_of(req)["result"], "refused")
                self.assertIsNone(child.poll())
            finally:
                os.environ.clear()
                os.environ.update(old)
                child.kill()
                child.wait()
                lock.close()

    def test_an_expired_request_is_dropped(self):
        with World() as w:
            cy, sid, child, lock = self.setup_session(w)
            fm, old = self.follower(w)
            try:
                req = fm.cy.submit(sid, "retire", {}, not_after=-1)
                fm.Follower().tick()
                self.assertEqual(fm.cy.result_of(req)["result"], "dropped")
            finally:
                os.environ.clear()
                os.environ.update(old)
                child.kill()
                child.wait()
                lock.close()

    def test_moves_and_closes_from_herdr_events(self):
        with World() as w:
            cy, sid, child, lock = self.setup_session(w)
            fm, old = self.follower(w)
            try:
                f = fm.Follower()
                f.tick()
                f.on_event({"event": "pane_moved", "data": {"type": "pane_moved", "previous_pane_id": "w1:p1",
                                                            "pane_id": "w2:p1", "workspace_id": "w2"}})
                self.assertEqual(f.view(sid)["pane"], "w2:p1")
                f.on_event({"event": "pane_closed", "data": {"pane_id": "w2:p1", "type": "pane_closed", "workspace_id": "w2"}})
                self.assertEqual(f.view(sid)["end"], "closed")
            finally:
                os.environ.clear()
                os.environ.update(old)
                child.kill()
                child.wait()
                lock.close()

    def test_after_a_herdr_restart_a_kept_pane_is_interrupted(self):
        with World() as w:
            cy = w.module(CY, "cy_t2")
            for sid, pane in (("aaaaaaaa-0000-0000-0000-000000000001", "w1:p2"),
                              ("aaaaaaaa-0000-0000-0000-000000000002", "w1:p9")):
                cy.write_json(cy.loop_file(sid), {"id": sid, "name": sid[-4:], "status": "live", "pane": pane,
                                                  "launched_pid": 999999, "conversations": [sid]})
            fm, old = self.follower(w)
            try:
                f = fm.Follower()
                f.first_pass()
                self.assertEqual(f.view("aaaaaaaa-0000-0000-0000-000000000001")["status"], "interrupted")
                self.assertEqual(f.view("aaaaaaaa-0000-0000-0000-000000000002")["status"], "ended")
            finally:
                os.environ.clear()
                os.environ.update(old)

    def run_follower(self, w, body, status="idle"):
        """Set up a live session, hand the follower and the pieces to `body`, and clean up after."""
        cy, sid, child, lock = self.setup_session(w, status=status)
        fm, old = self.follower(w)
        try:
            body(fm, sid, child, lock)
        finally:
            os.environ.clear()
            os.environ.update(old)
            child.kill()
            child.wait()
            lock.close()

    def herdr_log(self, w):
        log = w.home / "herdr.log"
        return log.read_text() if log.exists() else ""

    def test_a_dead_loops_stale_pid_is_never_trusted(self):
        with World() as w:
            def body(fm, sid, child, lock):
                lock.close()  # the loop died (Cmd+W, kill -9); its pid now belongs to someone else's claude
                loop = fm.cy.read_json(fm.cy.loop_file(sid))
                fm.cy.write_json(fm.cy.loop_file(sid), dict(loop, launched_start=1000.0))
                f = fm.Follower()
                for _ in range(3):
                    f.tick()
                time.sleep(0.5)
                self.assertIsNone(child.poll())  # the other process is never killed
                self.assertEqual(f.view(sid).get("status"), "crashed")  # its loop died without an end: crashed, not orphan
            self.run_follower(w, body)

    def test_a_loop_killed_with_its_claude_reads_crashed(self):
        with World() as w:
            def body(fm, sid, child, lock):
                lock.close()  # kill -9 of the loop: no end record
                child.kill()  # and its claude went with it
                child.wait()
                f = fm.Follower()
                f.tick()
                got = next(l for l in fm.cy.launches() if l["id"] == sid)
                self.assertEqual((got["status"], got["end"]), ("crashed", "crashed"))
            self.run_follower(w, body)

    def test_an_orphan_is_ended_once_it_is_idle(self):
        with World() as w:
            def body(fm, sid, child, lock):
                lock.close()  # the loop died; its claude did not
                f = fm.Follower()
                f.tick()
                self.assertEqual(child.wait(timeout=10), -signal.SIGTERM)
                self.assertEqual((f.view(sid)["status"], f.view(sid)["end"]), ("crashed", "crashed"))
            self.run_follower(w, body)

    def test_a_window_waiting_at_its_resume_line_reads_ended(self):
        with World() as w:
            def body(fm, sid, child, lock):
                loop = fm.cy.read_json(fm.cy.loop_file(sid))
                fm.cy.write_json(fm.cy.loop_file(sid), dict(loop, status="ended", end="exit"))  # the lock stays held
                got = next(l for l in fm.cy.launches() if l["id"] == sid)
                self.assertEqual((got["status"], got["end"]), ("ended", "exit"))
            self.run_follower(w, body)

    def test_a_retired_window_stays_retired_when_its_pane_closes(self):
        with World() as w:
            def body(fm, sid, child, lock):
                f = fm.Follower()
                f.tick()
                lock.close()
                loop = fm.cy.read_json(fm.cy.loop_file(sid))
                fm.cy.write_json(fm.cy.loop_file(sid), dict(loop, status="retired", end="retired"))
                f.on_event({"event": "pane_closed", "data": {"pane_id": "w1:p1", "type": "pane_closed"}})
                got = next(l for l in fm.cy.launches() if l["id"] == sid)
                self.assertEqual((got["status"], got["end"]), ("retired", "retired"))
            self.run_follower(w, body)

    def test_how_a_session_ended_survives_the_next_pass(self):
        with World() as w:
            def body(fm, sid, child, lock):
                f = fm.Follower()
                f.tick()
                f.on_event({"event": "pane_closed", "data": {"pane_id": "w1:p1", "type": "pane_closed", "workspace_id": "w1"}})
                lock.close()
                child.kill()
                child.wait()
                f.tick()
                f.tick()
                got = next(l for l in fm.cy.launches() if l["id"] == sid)
                self.assertEqual((got["status"], got["end"]), ("ended", "closed"))
            self.run_follower(w, body)

    def test_a_new_launch_in_another_window_moves_the_report_there(self):
        with World() as w:
            def body(fm, sid, child, lock):
                f = fm.Follower()
                f.tick()
                other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                try:
                    loop = fm.cy.read_json(fm.cy.loop_file(sid))
                    fm.cy.write_json(fm.cy.loop_file(sid), dict(loop, launched_pid=other.pid, pane="w3:p1",
                                                                 launched_start=fm.cy.started_at(other.pid)))
                    f.tick()
                    self.assertEqual(f.view(sid)["pane"], "w3:p1")
                    self.assertIn("--state idle w3:p1", self.herdr_log(w))
                finally:
                    other.kill()
                    other.wait()
            self.run_follower(w, body)

    def test_a_move_whose_event_was_missed_is_followed_from_what_herdr_says(self):
        with World() as w:
            hd = w.home / "bin" / "herdr"
            hd.write_text(hd.read_text().replace(OLD_GET, NEW_GET))
            def body(fm, sid, child, lock):
                f = fm.Follower()
                f.tick()
                self.assertEqual((f.view(sid)["pane"], f.view(sid)["tab"], f.view(sid)["workspace"]),
                                 ("w9:p1", "w9:t1", "w9"))
            self.run_follower(w, body)

    def test_labels_come_from_the_tab_and_the_space(self):
        with World() as w:
            def body(fm, sid, child, lock):
                f = fm.Follower()
                f.tick()
                self.assertEqual((f.view(sid)["space"], f.view(sid)["window"]), ("projects", "probe-window"))
            self.run_follower(w, body)

    def test_red_only_for_a_prompt_waiting_for_input(self):
        fm = Follower_module()
        self.assertEqual(fm.herdr_state({"status": "waiting"}), "blocked")
        self.assertEqual(fm.herdr_state({"status": "busy"}), "working")
        self.assertEqual(fm.herdr_state({"status": "shell"}), "working")
        self.assertEqual(fm.herdr_state({"status": "idle"}), "idle")  # a reply with a Needs-you table: green, not red
        self.assertEqual(fm.herdr_state(None), "idle")

    def test_an_alert_is_red_only_while_the_session_is_live(self):
        fm = Follower_module()
        alert = [{"kind": "slack", "note": "Slack is signed out: run /mcp"}]
        self.assertEqual(fm.herdr_state({"status": "idle"}, alert), "blocked")
        self.assertEqual(fm.herdr_state({"status": "busy"}, alert), "blocked")  # still working, but needs Kohen
        self.assertEqual(fm.herdr_state(None, alert), "idle")  # its claude has ended: nothing to fix until it is back

    def test_an_alert_turns_the_dot_red_until_its_fix_appears_in_the_transcript(self):
        with World() as w:
            def body(fm, sid, child, lock):
                tr = w.home / ".claude" / "projects" / "-fake" / f"{sid}.jsonl"
                tr.parent.mkdir(parents=True, exist_ok=True)
                said = "<local-command-stdout>Reconnected to the-server.</local-command-stdout>"
                old_fix = {"type": "system", "subtype": "local_command", "content": said, "timestamp": "2020-01-01T00:00:00.000Z"}
                tr.write_text(json.dumps(old_fix) + "\n")  # a reconnect before the alert does not clear it
                alert = fm.cy.ALERTS / f"{sid}.slack.json"
                fm.cy.write_json(alert, {"kind": "slack", "note": "Slack is signed out: run /mcp", "at": time.time(),
                                         "cleared_by": "<local-command-stdout>Reconnected to the-server."})
                f = fm.Follower()
                f.tick()
                states = lambda: [l.split("--state ")[1].split()[0] for l in self.herdr_log(w).splitlines()
                                  if l.startswith("pane report-agent")]
                self.assertEqual(states(), ["blocked"])
                quoted = {"type": "assistant", "message": {"content": [{"type": "text", "text": "it said " + said}]},
                          "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())}
                with open(tr, "a") as fh:
                    fh.write(json.dumps(quoted) + "\n")  # a reply that only quotes the line is no reconnect
                f.tick()
                self.assertEqual(states(), ["blocked"])
                fix = dict(old_fix, timestamp=time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 1)))
                with open(tr, "a") as fh:
                    fh.write(json.dumps(fix) + "\n")
                f.tick()
                self.assertEqual(states(), ["blocked", "idle"])
                self.assertFalse(alert.exists())  # the follower removes an alert its fix answered
            self.run_follower(w, body)

    def test_an_alert_its_hook_removes_goes_back_to_normal(self):
        with World() as w:
            def body(fm, sid, child, lock):
                alert = fm.cy.ALERTS / f"{sid}.slack.json"
                fm.cy.write_json(alert, {"kind": "slack", "note": "Slack is signed out: run /mcp", "at": time.time()})
                f = fm.Follower()
                f.tick()
                alert.unlink()  # a Slack call that worked: the hook removed it
                f.tick()
                reports = [l for l in self.herdr_log(w).splitlines() if l.startswith("pane report-agent")]
                self.assertEqual([l.split("--state ")[1].split()[0] for l in reports], ["blocked", "idle"])
            self.run_follower(w, body)

    def test_an_earlier_reconnect_in_the_same_second_does_not_clear_an_alert(self):
        with World() as w:
            cy = w.module(CY, "cy_t_alert_s")
            sid = "11111111-2222-3333-4444-555555555556"
            tr = w.home / ".claude" / "projects" / "-fake" / f"{sid}.jsonl"
            tr.parent.mkdir(parents=True, exist_ok=True)
            whole = float(int(time.time()))
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(whole))
            tr.write_text(json.dumps({"type": "system", "subtype": "local_command", "timestamp": stamp + ".100Z",
                                      "content": "<local-command-stdout>Reconnected to s.</local-command-stdout>"}) + "\n")
            cy.write_json(cy.ALERTS / f"{sid}.slack.json", {"note": "n", "at": whole + 0.8,
                                                             "cleared_by": "<local-command-stdout>Reconnected to s."})
            self.assertEqual([a["kind"] for a in cy.alerts(sid)], ["slack"])  # 0.1 s is before 0.8 s

    def test_an_alert_rewritten_while_its_fix_is_checked_is_kept(self):
        with World() as w:
            cy = w.module(CY, "cy_t_alert_r")
            sid = "11111111-2222-3333-4444-555555555557"
            alert = cy.ALERTS / f"{sid}.slack.json"
            cy.write_json(alert, {"note": "n", "at": 1.0, "cleared_by": "x"})
            def fixed_but_rewritten(*_):  # the hook writes a newer failure between the check and the delete
                cy.write_json(alert, {"note": "n", "at": 2.0, "cleared_by": "x"})
                return True
            cy.fixed_since = fixed_but_rewritten
            cy.alerts(sid, drop=True)
            self.assertEqual(json.loads(alert.read_text())["at"], 2.0)

    def test_an_alert_without_a_fix_text_counts_and_an_undeletable_one_does_not_crash(self):
        with World() as w:
            cy = w.module(CY, "cy_t_alert_n")
            sid = "11111111-2222-3333-4444-555555555558"
            tr = w.home / ".claude" / "projects" / "-fake" / f"{sid}.jsonl"
            tr.parent.mkdir(parents=True, exist_ok=True)
            cy.write_json(cy.ALERTS / f"{sid}.a.json", {"note": "n", "at": 1.0, "cleared_by": None})
            self.assertEqual([a["kind"] for a in cy.alerts(sid)], ["a"])
            cy.write_json(cy.ALERTS / f"{sid}.b.json", {"note": "n", "at": 1.0, "cleared_by": "<x>done"})
            tr.write_text(json.dumps({"type": "system", "content": "<x>done", "timestamp": "2030-01-01T00:00:00Z"}) + "\n")
            cy.ALERTS.chmod(0o500)
            try:
                self.assertEqual([a["kind"] for a in cy.alerts(sid, drop=True)], ["a"])  # b is answered, its file stays
            finally:
                cy.ALERTS.chmod(0o700)

    def test_no_resume_command_is_given_to_herdr_before_the_switch(self):
        with World() as w:
            def body(fm, sid, child, lock):
                fm.Follower().tick()
                reports = [l for l in self.herdr_log(w).splitlines() if l.startswith("pane report-agent")]
                self.assertEqual(reports, ["pane report-agent --source kc-cy --agent claude --state idle w1:p1"])
            self.run_follower(w, body)

    def test_a_restart_keeps_mode_and_model_and_never_resends_the_first_prompt(self):
        with World() as w:
            def body(fm, sid, child, lock):
                tr = w.home / ".claude" / "projects" / "-fake" / f"{sid}.jsonl"
                tr.parent.mkdir(parents=True, exist_ok=True)
                tr.write_text("\n".join(json.dumps(r) for r in (
                    {"type": "user", "message": {"content": "the first prompt"}, "permissionMode": "bypassPermissions"},
                    {"type": "permission-mode", "permissionMode": "plan"},
                    {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}],
                                                      "model": "claude-sonnet-5-5"}})) + "\n")
                f = fm.Follower()
                fm.cy.submit(sid, "restart", {"prompt": "carry on"})
                f.idle_since[sid] = time.time() - 5
                f.tick()
                order = json.loads(fm.cy.next_file(sid).read_text())
                self.assertEqual((order["mode"], order["model"], order["prompt"]), ("plan", "claude-sonnet-5-5", "carry on"))
            self.run_follower(w, body)

    def test_only_the_starter_stella_or_kohen_may_retire(self):
        with World() as w:
            def body(fm, sid, child, lock):
                f = fm.Follower()
                f.idle_since[sid] = time.time() - 5
                stranger = fm.cy.submit(sid, "retire", {}, by="some-other-session")
                f.tick()
                self.assertEqual(fm.cy.result_of(stranger)["result"], "refused")
                self.assertIsNone(child.poll())
                ok = fm.cy.submit(sid, "retire", {}, by="stella")
                f.idle_since[sid] = time.time() - 5
                f.tick()
                self.assertEqual(json.loads(fm.cy.next_file(sid).read_text())["end"], "retired")
                self.assertEqual(fm.cy.result_of(ok)["result"], "done")
            self.run_follower(w, body)

    def test_a_restart_carries_only_the_token_it_was_asked_for(self):
        with World() as w:
            def body(fm, sid, child, lock):
                f = fm.Follower()
                fm.cy.submit(sid, "restart", {"token": "project"})
                f.idle_since[sid] = time.time() - 5
                f.tick()
                self.assertEqual(json.loads(fm.cy.next_file(sid).read_text())["token"], "project")
            self.run_follower(w, body)
        with World() as w:
            def body(fm, sid, child, lock):
                f = fm.Follower()
                fm.cy.submit(sid, "restart", {})
                f.idle_since[sid] = time.time() - 5
                f.tick()
                self.assertIsNone(json.loads(fm.cy.next_file(sid).read_text())["token"])  # the hook reads the pin
            self.run_follower(w, body)

    def test_a_restart_asked_before_the_current_launch_is_already_done(self):
        with World() as w:
            def body(fm, sid, child, lock):
                req = fm.cy.submit(sid, "restart", {})
                d = json.loads(req.read_text())
                req.write_text(json.dumps(dict(d, at=fm.cy.started_at(child.pid) - 60)))
                fm.Follower().tick()
                res = fm.cy.result_of(req)
                self.assertEqual((res["result"], res["note"]), ("done", "restarted since it was asked"))
                self.assertIsNone(child.poll())
            self.run_follower(w, body)

    def test_a_later_now_restart_overtakes_a_waiting_one(self):
        with World() as w:
            def body(fm, sid, child, lock):
                f = fm.Follower()
                first = fm.cy.submit(sid, "restart", {})
                f.tick()  # claimed; waits for idle
                self.assertIsNone(fm.cy.result_of(first))
                fm.cy.submit(sid, "restart", {"now": True})
                f.tick()
                self.assertEqual(child.wait(timeout=10), -signal.SIGTERM)
                self.assertEqual(fm.cy.result_of(first)["result"], "done")
            self.run_follower(w, body, status="busy")

    def test_a_claimed_request_is_carried_out_once_by_the_next_follower(self):
        with World() as w:
            def body(fm, sid, child, lock):
                req = fm.cy.submit(sid, "restart", {})
                fm.Follower().tick()  # claimed, not idle long enough; then this follower dies
                self.assertEqual(list((req.parent / "doing").glob("*.json")), [req.parent / "doing" / req.name])
                f = fm.Follower()
                f.idle_since[sid] = time.time() - 5
                f.tick()
                self.assertEqual(child.wait(timeout=10), -signal.SIGTERM)
                self.assertEqual(fm.cy.result_of(req)["result"], "done")
                self.assertEqual(list((req.parent / "doing").glob("*.json")), [])
            self.run_follower(w, body)


class Cag(unittest.TestCase):
    def test_json_rows_cover_cy_sessions_plain_claude_and_dormant_jobs(self):
        with World() as w:
            cy = w.module(CY, "cy_t3")
            sid = "bbbbbbbb-0000-0000-0000-000000000001"
            cy.write_json(cy.loop_file(sid), {"id": sid, "name": "probe-g", "status": "ended", "end": "closed",
                                              "conversations": [sid], "ended_at": time.time(), "pane": "w1:p3"})
            reg = w.home / ".claude" / "sessions"
            reg.mkdir(parents=True)
            (reg / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "plain-1",
                                                                  "name": "tracker", "status": "idle",
                                                                  "kind": "interactive"}))
            job = w.home / ".claude" / "jobs" / "cafe0001"
            job.mkdir(parents=True)
            (job / "state.json").write_text(json.dumps({"name": "support-nelson", "state": "blocked",
                                                         "sessionId": "dorm-1", "cwd": "/x"}))
            p = subprocess.run([sys.executable, str(CAG), "--json"], env=w.env, capture_output=True, text=True)
            rows = {r["name"]: r for r in json.loads(p.stdout)}
            self.assertEqual(rows["probe-g"]["state"], "ended: window closed")
            self.assertEqual(rows["probe-g"]["needs"], "cy -r probe-g")
            self.assertIn("not started by cy", rows["tracker"]["flags"])
            self.assertEqual(rows["support-nelson"]["kind"], "dormant")
            for field in ("waiting_kind", "pinned", "prs", "intent", "last_reply_at", "conversation_ids",
                          "first_conversation_id", "transcript", "pending_requests"):
                self.assertIn(field, rows["probe-g"])

    def test_an_alert_shows_a_red_marker_its_note_and_a_footer_line(self):
        with World() as w:
            reg = w.home / ".claude" / "sessions"
            reg.mkdir(parents=True)
            (reg / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "plain-2",
                                                                  "name": "tracker", "status": "idle",
                                                                  "kind": "interactive"}))
            alerts = w.state / "alerts"
            alerts.mkdir(parents=True)
            (alerts / "plain-2.slack.json").write_text(json.dumps({"kind": "slack", "at": time.time(),
                                                                    "note": "Slack is signed out: run /mcp"}))
            (alerts / "someone-else.slack.json").write_text(json.dumps({"kind": "slack", "note": "x", "at": 1}))
            p = subprocess.run([sys.executable, str(CAG), "--json"], env=w.env, capture_output=True, text=True)
            r = next(x for x in json.loads(p.stdout) if x["name"] == "tracker")
            self.assertEqual([(a["kind"], a["note"]) for a in r["alerts"]], [("slack", "Slack is signed out: run /mcp")])
            p = subprocess.run([sys.executable, str(CAG)], env=w.env, capture_output=True, text=True)
            self.assertIn("tracker 🔴 slack", p.stdout)
            self.assertIn("🔴 tracker: Slack is signed out: run /mcp", p.stdout)

    def test_a_malformed_alert_is_skipped_and_the_sessions_own_ask_is_kept(self):
        with World() as w:
            reg = w.home / ".claude" / "sessions"
            reg.mkdir(parents=True)
            (reg / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "plain-3",
                                                                  "name": "asker", "status": "waiting",
                                                                  "waitingFor": "approve the push", "kind": "interactive"}))
            alerts = w.state / "alerts"
            alerts.mkdir(parents=True)
            (alerts / "plain-3.slack.json").write_text(json.dumps({"note": "Slack MCP is signed out", "at": time.time()}))
            (alerts / "plain-3.bad.json").write_text(json.dumps({"note": "x", "at": "soon"}))
            (alerts / "plain-3.worse.json").write_text(json.dumps({"note": ["x"], "at": 1}))
            p = subprocess.run([sys.executable, str(CAG)], env=w.env, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            line = next(l for l in p.stdout.splitlines() if l.startswith("asker"))
            self.assertIn("asker 🔴 slack", line)
            self.assertNotIn("bad", line)
            self.assertIn("approve the push", line)  # its own ask, not the note
            self.assertIn("🔴 asker: Slack MCP is signed out", p.stdout)

    def test_a_plain_session_that_was_a_job_keeps_the_jobs_prs(self):
        with World() as w:
            jobdir = w.home / ".claude" / "jobs" / "aaaa0001"
            jobdir.mkdir(parents=True)
            (jobdir / "state.json").write_text(json.dumps({"name": "tracker", "state": "done", "sessionId": "first-1",
                                                           "resumeSessionId": "now-1", "children": [
                                                               {"kind": "pr", "href": "https://git.example.com/o/r/pull/9"}]}))
            proj = w.home / ".claude" / "projects" / "-x"
            proj.mkdir(parents=True)
            (proj / "first-1.jsonl").write_text(json.dumps({"type": "pr-link", "prUrl": "https://git.example.com/o/r/pull/3"}) + "\n")
            (proj / "now-1.jsonl").write_text(json.dumps({"type": "user", "message": {"content": "go"}}) + "\n")
            reg = w.home / ".claude" / "sessions"
            reg.mkdir(parents=True)
            (reg / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "now-1", "name": "tracker",
                                                    "status": "idle", "kind": "interactive"}))
            p = subprocess.run([sys.executable, str(CAG), "--json"], env=w.env, capture_output=True, text=True)
            r = next(x for x in json.loads(p.stdout) if x["name"] == "tracker")
            self.assertEqual((r["prs"], r["first_conversation_id"], r["job_id"]),
                             (["https://git.example.com/o/r/pull/9"], "now-1", "aaaa0001"))  # the job's record, not its old links

    def test_restart_queues_a_request_for_the_follower(self):
        with World() as w:
            cy = w.module(CY, "cy_t4")
            sid = "cccccccc-0000-0000-0000-000000000001"
            cy.write_json(cy.loop_file(sid), {"id": sid, "name": "probe-h", "status": "live", "conversations": [sid]})
            env = dict(w.env, CLAUDECODE="1")  # inside a session: queue, but start no follower
            p = subprocess.run([sys.executable, str(CAG), "restart", "probe-h", "--now", "--token", "project"],
                               env=env, capture_output=True, text=True, timeout=30)
            self.assertIn("queued restart of probe-h", p.stdout)
            req = next((w.state / "requests" / sid).glob("*-restart.json"))
            self.assertEqual(json.loads(req.read_text())["body"], {"now": True, "token": "project"})

    def test_a_refused_request_exits_1(self):
        with World() as w:
            cy = w.module(CY, "cy_t5")
            sid = "dddddddd-0000-0000-0000-000000000001"
            cy.write_json(cy.loop_file(sid), {"id": sid, "name": "probe-i", "status": "live", "conversations": [sid]})
            p = subprocess.Popen([sys.executable, str(CAG), "retire", "probe-i"], env=dict(w.env, CLAUDECODE="1"),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            req = until(lambda: next((w.state / "requests" / sid).glob("*-retire.json"), None)
                        if (w.state / "requests" / sid).exists() else None)
            self.assertEqual(json.loads(req.read_text())["by"], "kohen")
            req.with_name(req.name[:-5] + ".result.json").write_text(json.dumps({"result": "refused", "note": "no"}))
            out, err = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 1)
            self.assertIn("refused", err)

    def job(self, w, jid, **fields):
        d = w.home / ".claude" / "jobs" / jid
        d.mkdir(parents=True)
        (d / "state.json").write_text(json.dumps(fields))

    def test_close_stops_the_dormant_one_of_two_jobs_with_one_name(self):
        with World() as w:
            self.job(w, "live0001", name="dup", state="running", sessionId="s-live", updatedAt="2026-11-01T10:00:00Z")
            self.job(w, "dorm0001", name="dup", state="blocked", sessionId="s-dorm", updatedAt="2026-10-01T10:00:00Z")
            reg = w.home / ".claude" / "sessions"
            reg.mkdir(parents=True)
            (reg / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "s-live",
                                                                  "jobId": "live0001", "kind": "bg", "status": "idle"}))
            p = subprocess.run([sys.executable, str(CAG), "close", "dup"], env=dict(w.env, FAKE_CLAUDE_EXIT="0"),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn(["stop", "dorm0001"], w.argv())

    def test_a_job_row_has_its_prs_first_id_and_last_reply(self):
        with World() as w:
            self.job(w, "job00001", name="tracker", state="running", sessionId="s-first", resumeSessionId="s-now",
                     children=[{"kind": "pr", "href": "https://git.example.com/o/r/pull/7"}])
            reg = w.home / ".claude" / "sessions"
            reg.mkdir(parents=True)
            (reg / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "s-now", "name": "tracker",
                                                                  "jobId": "job00001", "kind": "bg", "status": "idle"}))
            tr = w.home / ".claude" / "projects" / "-x" / "s-now.jsonl"
            tr.parent.mkdir(parents=True)
            tr.write_text(json.dumps({"type": "user", "message": {"content": "go"}, "timestamp": "2026-11-01T10:00:00Z"})
                          + "\n" + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]},
                                               "timestamp": "2026-11-01T10:00:05Z"}) + "\n")
            p = subprocess.run([sys.executable, str(CAG), "--json"], env=w.env, capture_output=True, text=True)
            r = next(x for x in json.loads(p.stdout) if x["name"] == "tracker")
            self.assertEqual(r["prs"], ["https://git.example.com/o/r/pull/7"])
            self.assertEqual(r["first_conversation_id"], "s-first")
            self.assertIsNotNone(r["last_reply_at"])

    def test_adopt_takes_a_blocked_job_and_types_cys_full_path(self):
        with World() as w:
            self.job(w, "blk00001", name="waiting-one", state="blocked", tempo="blocked", sessionId="s-blk",
                     cwd=str(w.home / "projects"))
            reg = w.home / ".claude" / "sessions"
            reg.mkdir(parents=True)
            (reg / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "s-blk",
                                                                  "jobId": "blk00001", "kind": "bg", "status": "idle"}))
            p = subprocess.run([sys.executable, str(CAG), "adopt", "waiting-one"], env=dict(w.env, FAKE_CLAUDE_EXIT="0"),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn(["stop", "blk00001"], w.argv())
            self.assertIn(f"pane run w1:p5 {os.path.realpath(CY)} -r s-blk", (w.home / "herdr.log").read_text())
            self.assertNotIn("--prompt-file", (w.home / "herdr.log").read_text())  # it set no wakeup

    def test_adopt_takes_the_running_plain_session_over_its_old_job_record(self):
        with World() as w:
            self.job(w, "aaaa0552", name="tracker", state="done", sessionId="first-1", resumeSessionId="now-1")
            reg = w.home / ".claude/sessions"
            reg.mkdir(parents=True)
            (reg / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "now-1", "name": "tracker",
                                                    "status": "idle", "kind": "interactive",
                                                    "cwd": str(w.home / "projects")}))  # no procStart: never signalled
            subprocess.run([sys.executable, str(CAG), "adopt", "tracker"], env=dict(w.env, FAKE_CLAUDE_EXIT="0"),
                           capture_output=True, text=True, timeout=60)
            self.assertIn("-r now-1", (w.home / "herdr.log").read_text())  # the conversation that runs, not first-1
            p = subprocess.run([sys.executable, str(CAG), "--json", "--all"], env=w.env, capture_output=True, text=True)
            r = next(x for x in json.loads(p.stdout) if x["name"] == "tracker" and x["kind"] == "cy")
            self.assertEqual(r["job_id"], "aaaa0552")  # Stella's ledger still finds what it told the job

    def test_a_cron_waiting_to_fire_does_not_make_a_job_busy(self):
        with World() as w:
            self.job(w, "cr000001", name="steady", state="working", tempo="idle", sessionId="s-cr",
                     cwd=str(w.home / "projects"),
                     inFlight={"tasks": 1, "queued": 0, "kinds": ["session_cron"], "wake": {"at": 1}})
            reg = w.home / ".claude/sessions"
            reg.mkdir(parents=True)
            (reg / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "s-cr", "jobId": "cr000001",
                                                    "kind": "bg", "status": "idle"}))
            p = subprocess.run([sys.executable, str(CAG), "adopt", "steady", "--skip-busy"],
                               env=dict(w.env, FAKE_CLAUDE_EXIT="0"), capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn(["stop", "cr000001"], w.argv())

    def test_adopt_now_moves_a_job_whose_helper_is_still_registered(self):
        with World() as w:
            self.job(w, "tm000001", name="reviewer", state="done", tempo="idle", sessionId="s-tm",
                     cwd=str(w.home / "projects"),
                     inFlight={"tasks": 1, "queued": 0, "kinds": ["in_process_teammate"]})
            reg = w.home / ".claude/sessions"
            reg.mkdir(parents=True)
            (reg / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "s-tm", "jobId": "tm000001",
                                                    "kind": "bg", "status": "idle"}))
            busy = subprocess.run([sys.executable, str(CAG), "adopt", "reviewer", "--skip-busy"], env=w.env,
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(busy.returncode, 3)
            p = subprocess.run([sys.executable, str(CAG), "adopt", "reviewer", "--now"],
                               env=dict(w.env, FAKE_CLAUDE_EXIT="0"), capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn(["stop", "tm000001"], w.argv())

    def test_adopt_skip_busy_leaves_a_working_job_alone(self):
        with World() as w:
            self.job(w, "bz000001", name="working-one", state="working", tempo="active", sessionId="s-bz",
                     cwd=str(w.home / "projects"))
            reg = w.home / ".claude/sessions"
            reg.mkdir(parents=True)
            (reg / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "s-bz", "jobId": "bz000001",
                                                    "kind": "bg", "status": "busy"}))
            p = subprocess.run([sys.executable, str(CAG), "adopt", "working-one", "--skip-busy"], env=w.env,
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 3)
            self.assertIn("busy (active); skipped", p.stdout)
            self.assertFalse((w.home / "argv.log").exists())  # nothing was stopped

    def test_adopt_refuses_a_name_a_window_runs(self):
        import fcntl
        with World() as w:
            cyl = w.module(CY, "cy_t_adopt")
            sid = "eeeeeeee-0000-4000-8000-000000000001"
            cyl.write_json(cyl.loop_file(sid), {"id": sid, "name": "busy-one", "status": "live", "conversations": [sid]})
            with open(cyl.lock_file(sid), "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                p = subprocess.run([sys.executable, str(CAG), "adopt", "busy-one"], env=w.env, capture_output=True,
                                   text=True, timeout=60)
            self.assertEqual(p.returncode, 1)
            self.assertIn("already runs under cy", p.stderr)

    def test_adopt_tells_a_session_that_set_a_wakeup_that_it_was_lost(self):
        with World() as w:
            self.job(w, "wk000001", name="looping", state="blocked", tempo="blocked", sessionId="s-wk",
                     cwd=str(w.home / "projects"))
            tr = w.home / ".claude/projects/-x/s-wk.jsonl"
            tr.parent.mkdir(parents=True)
            tr.write_text(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "ScheduleWakeup", "input": {"delaySeconds": 600}}]}}) + "\n")
            p = subprocess.run([sys.executable, str(CAG), "adopt", "looping"], env=dict(w.env, FAKE_CLAUDE_EXIT="0"),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("-r s-wk --prompt-file", (w.home / "herdr.log").read_text())
            moved = (w.home / ".local/state/kc-new/prompts/looping-moved.txt").read_text()
            self.assertTrue(moved.startswith("[cy restart]"))


class Hook(unittest.TestCase):
    def run_hook(self, home, data):
        env = dict(os.environ, HOME=str(home))
        subprocess.run([sys.executable, str(HOOK)], input=json.dumps(data), text=True, env=env, check=True)
        return home / ".local" / "state" / "cy" / "crons"

    def test_stop_saves_the_crons_and_a_failure_leaves_them(self):
        with tempfile.TemporaryDirectory() as t:
            crons = [{"id": "d1e4", "schedule": "*/2 * * * *", "prompt": "tick"}]
            out = self.run_hook(Path(t), {"hook_event_name": "Stop", "session_id": "s1", "session_crons": crons})
            self.assertEqual(json.loads((out / "s1.json").read_text())["session_crons"], crons)
            self.run_hook(Path(t), {"hook_event_name": "StopFailure", "session_id": "s1"})
            self.assertEqual(json.loads((out / "s1.json").read_text())["session_crons"], crons)


if __name__ == "__main__":
    unittest.main()
