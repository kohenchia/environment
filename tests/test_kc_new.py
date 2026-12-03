"""kc-new: validates a request, starts the session, puts a window in the space."""

import json
import sys
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakeworld import World  # noqa: E402

BIN = Path(__file__).resolve().parent.parent / "bin/kc-new"


def until(pred, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    return pred()


class KcNew(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.home = Path(self.t.name)
        (self.home / "bin").mkdir()
        (self.home / "github/proj").mkdir(parents=True)
        (self.home / ".claude/jobs/aaaa1111/tmp").mkdir(parents=True)
        self.log = self.home / "calls.log"
        (self.home / "agents.json").write_text("[]")
        self.tool("claude", f'''case "$1" in
  agents) cat {self.home}/agents.json ;;
  stop) echo "claude $*" >> {self.log}; [ -f {self.home}/stop-fails ] && exit 1 ;;
  --bg) echo "claude $*" >> {self.log}
        n=""; while [ $# -gt 0 ]; do if [ "$1" = -n ]; then n="$2"; fi; shift; done
        echo "[{{\\"kind\\":\\"background\\",\\"id\\":\\"bbbb2222\\",\\"name\\":\\"$n\\"}}]" > {self.home}/agents.json ;;
esac''')
        self.herdr_fail = ""
        self.write_herdr()

    def tearDown(self):
        self.t.cleanup()

    def tool(self, name, body):
        (self.home / "bin" / name).write_text(f"#!/bin/sh\n{body}\n")
        (self.home / "bin" / name).chmod(0o755)

    def write_herdr(self, fail=False):
        body = "echo 'Error: Operation not permitted' >&2; exit 1" if fail else f'''case "$1 $2" in
"workspace list") echo '{{"result":{{"workspaces":[{{"workspace_id":"w9","label":"existing"}}]}}}}' ;;
"workspace create") echo "herdr $*" >> {self.log}; echo '{{"result":{{"workspace":{{"workspace_id":"w10"}},"tab":{{"tab_id":"t10"}},"root_pane":{{"pane_id":"p10"}}}}}}' ;;
"tab create") echo "herdr $*" >> {self.log}; echo '{{"result":{{"tab":{{"tab_id":"t2"}},"root_pane":{{"pane_id":"p2"}}}}}}' ;;
"tab rename"|"pane run") echo "herdr $*" >> {self.log} ;;
esac'''
        self.tool("herdr", body)

    def request(self, **kw):
        req = {"space": "new-work", "dir": str(self.home / "github/proj"), "prompt": "do the thing", **kw}
        (self.home / ".claude/jobs/aaaa1111/tmp/kc-new.json").write_text(json.dumps(req))

    def run_helper(self, *args):
        return subprocess.run(["python3", str(BIN), *args], env={"HOME": str(self.home), "PATH": f"{self.home / 'bin'}:/usr/bin:/bin"},
                              capture_output=True, text=True, timeout=60)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def result(self):
        return json.loads((self.home / ".claude/jobs/aaaa1111/tmp/kc-new.result.json").read_text())

    def test_a_new_space_gets_its_first_window_running_the_attach(self):
        self.request()
        p = self.run_helper()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("started session new-work (bbbb2222) in space new-work", p.stdout)
        self.assertTrue(self.calls()[0].startswith("claude --bg -n new-work --dangerously-skip-permissions -- do the thing"))
        proj = (self.home / "github/proj").resolve()  # the helper resolves symlinks before it checks the path
        self.assertIn(f"herdr workspace create --label new-work --cwd {proj} --no-focus", self.calls())
        self.assertIn("herdr tab rename t10 new-work", self.calls())
        self.assertIn("herdr pane run p10 claude attach bbbb2222", self.calls())
        self.assertEqual(self.result(), {"ok": True, "id": "bbbb2222", "name": "new-work", "space": "new-work"})

    def test_a_model_is_passed_to_the_session(self):
        self.request(model="opus")
        p = self.run_helper()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.calls()[0].startswith("claude --bg -n new-work --model opus --dangerously-skip-permissions -- do the thing"))

    def test_an_effort_is_passed_to_the_session(self):
        self.request(model="opus", effort="high")
        p = self.run_helper()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.calls()[0].startswith("claude --bg -n new-work --model opus --effort high --dangerously-skip-permissions -- do the thing"))

    def test_an_unknown_effort_is_refused(self):
        self.request(effort="ultra")
        self.assertNotEqual(self.run_helper().returncode, 0)

    def test_an_unknown_model_is_refused(self):
        self.request(model="gpt")
        p = self.run_helper()
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_the_machines_after_start_hook_gets_the_new_job_and_the_caller(self):
        hooks = self.home / ".config/kc-new"
        hooks.mkdir(parents=True)
        hook = hooks / "after-start"
        hook.write_text(f'#!/bin/sh\necho "hook $1 $KC_CALLER_JOB" >> {self.log}\n')
        hook.chmod(0o755)
        self.request(name="child")
        p = self.run_helper()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("hook bbbb2222 aaaa1111", self.calls())

    def test_a_failing_after_start_hook_leaves_the_session_and_says_so(self):
        hooks = self.home / ".config/kc-new"
        hooks.mkdir(parents=True)
        hook = hooks / "after-start"
        hook.write_text("#!/bin/sh\necho boom >&2; exit 1\n")
        hook.chmod(0o755)
        self.request(name="child")
        p = self.run_helper()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("started session child", p.stdout)
        self.assertIn("WARNING: the after-start hook failed: boom", p.stdout)
        self.assertTrue(any(c.startswith("herdr") for c in self.calls()))

    def test_an_existing_space_gets_a_window(self):
        self.request(space="existing", name="second-task")
        p = self.run_helper()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(any(c.startswith("herdr tab create --workspace w9 --label second-task") for c in self.calls()))
        self.assertIn("herdr pane run p2 claude attach bbbb2222", self.calls())
        self.assertFalse(any("workspace create" in c for c in self.calls()))

    def test_the_request_is_consumed_even_when_it_is_refused(self):
        self.request(dir="/tmp")
        p = self.run_helper()
        self.assertEqual(p.returncode, 1)
        self.assertIn("dir must be an existing directory under", p.stdout)
        self.assertFalse((self.home / ".claude/jobs/aaaa1111/tmp/kc-new.json").exists())
        self.assertEqual(self.calls(), [])  # nothing was started
        self.assertFalse(self.result()["ok"])

    def test_every_field_is_checked_before_anything_starts(self):
        for bad in ({"space": "x; rm -rf ~"}, {"space": "../x"}, {"name": "Bad Name"}, {"prompt": "  "},
                    {"dir": str(self.home / "github/nope")}, {"dir": str(self.home / "github/../etc")}):
            self.request(**bad)
            p = self.run_helper()
            self.assertEqual(p.returncode, 1, bad)
            self.assertEqual(self.calls(), [], bad)

    def test_extra_roots_come_from_the_machines_file(self):
        (self.home / "notes").mkdir()
        self.request(dir=str(self.home / "notes"))
        self.assertEqual(self.run_helper().returncode, 1)  # not a root yet
        (self.home / ".config/kc-new").mkdir(parents=True)
        (self.home / ".config/kc-new/roots").write_text(f"# extra roots\n{self.home / 'notes'}\n")
        self.request(dir=str(self.home / "notes"))
        p = self.run_helper()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_arguments_are_refused(self):
        self.request()
        p = self.run_helper("--prompt", "x")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_no_request_is_an_error(self):
        p = self.run_helper()
        self.assertEqual(p.returncode, 1)
        self.assertIn("no request found", p.stderr)

    def test_a_session_that_started_but_got_no_window_says_how_to_attach(self):
        self.request()
        self.write_herdr(fail=True)
        p = self.run_helper()
        self.assertEqual(p.returncode, 1)
        self.assertIn("started, but no window", p.stdout)
        self.assertIn("claude attach bbbb2222", p.stdout)
        self.assertEqual(self.result()["id"], "bbbb2222")


class RestartAndDoctor(unittest.TestCase):
    """The restart and doctor requests, against the fake daemon (tests/fakeworld.py)."""

    def request(self, w, caller, **kw):
        d = w.home / ".claude/jobs" / caller / "tmp"
        d.mkdir(parents=True, exist_ok=True)
        (d / "kc-new.json").write_text(json.dumps(kw))
        return d

    def result(self, d):
        return json.loads((d / "kc-new.result.json").read_text())

    def test_restart_continues_a_non_bypass_session_in_bypass_and_moves_its_window(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            old = w.job("slow-one", state="blocked", running=True, flags=["--permission-mode", "auto"])
            w.pane("p1", attach=old, tab_label="slow-one")
            d = self.request(w, caller, restart="slow-one")
            p = w.run("kc-new")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            world = w.load()
            slow = [j for j, v in world["jobs"].items() if v["name"] == "slow-one"]
            self.assertEqual(len(slow), 1)  # the old record is gone
            self.assertNotEqual(slow[0], old)
            self.assertEqual(world["panes"]["p1"]["fg"], f"attach:{slow[0]}")
            self.assertIn("in bypass-permissions mode (was auto)", p.stdout)
            self.assertEqual(self.result(d)["id"], slow[0])

    def test_force_restarts_a_bypass_session_in_place_keeping_its_id_and_window(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            job = w.job("reload-me", state="blocked", running=True)
            w.pane("p1", attach=job)
            d = self.request(w, caller, restart="reload-me")
            self.assertNotEqual(w.run("kc-new").returncode, 0)  # already bypass: refused without force
            self.assertEqual(w.claude_calls(), [])
            self.request(w, caller, restart="reload-me", force=True)
            p = w.run("kc-new")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(w.claude_calls(), [f"respawn {job}"])
            self.assertEqual(w.load()["panes"]["p1"]["fg"], f"attach:{job}")
            self.assertEqual(self.result(d)["id"], job)

    def test_restart_refuses_a_busy_session_stella_and_an_ambiguous_name(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            w.job("busy", state="working", tempo="active", running=True, flags=["--permission-mode", "auto"])
            w.job("stella", state="blocked", running=True, flags=["--permission-mode", "auto"])
            w.job("twin", state="done", running=True, flags=["--permission-mode", "auto"])
            w.job("twin", state="working", running=True, flags=["--permission-mode", "auto"])
            for name in ("busy", "stella", "twin", "nobody"):
                d = self.request(w, caller, restart=name)
                p = w.run("kc-new")
                self.assertNotEqual(p.returncode, 0, name)
                self.assertFalse(self.result(d)["ok"], name)
            self.assertEqual(w.claude_calls(), [])

    def test_a_new_session_may_not_take_a_live_name(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            w.job("taken", state="blocked", running=True)
            (w.home / "github/proj").mkdir()
            d = self.request(w, caller, space="s", dir=str(w.home / "github/proj"), name="taken", prompt="x")
            p = w.run("kc-new")
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("already exists", self.result(d)["error"])
            self.assertEqual(w.claude_calls(), [])

    def test_doctor_report_works_for_any_session_and_repair_only_for_stella_once_in_ten_minutes(self):
        with World() as w:
            caller = w.job("somebody", state="blocked", running=True)
            d = self.request(w, caller, doctor="report")
            p = w.run("kc-new")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("ok: nothing to fix", self.result(d)["report"])
            self.request(w, caller, doctor="repair")
            self.assertNotEqual(w.run("kc-new").returncode, 0)
            self.assertIn("only run for Stella", self.result(d)["error"])
        with World() as w:
            stella = w.job("stella", state="blocked", running=True)
            sj = w.load()["jobs"][stella]
            w.ctl("set", stella, "template", json.dumps("stella"))
            d = self.request(w, stella, doctor="repair")
            self.assertEqual(w.run("kc-new").returncode, 0)
            self.request(w, stella, doctor="repair")
            self.assertNotEqual(w.run("kc-new").returncode, 0)
            self.assertIn("10 minutes", self.result(d)["error"])
            del sj

    def test_doctor_takes_no_other_fields_and_uses_the_machines_hooks(self):
        with World() as w:
            caller = w.job("somebody", state="blocked", running=True)
            d = self.request(w, caller, doctor="report", force=True)
            self.assertNotEqual(w.run("kc-new").returncode, 0)
            hook = w.home / ".config/kc-sessions/doctor"
            hook.parent.mkdir(parents=True)
            hook.write_text('#!/bin/sh\necho "hook ran for $KC_CALLER_JOB"; echo drift: token; exit 1\n')
            hook.chmod(0o755)
            self.request(w, caller, doctor="report")
            p = w.run("kc-new")
            self.assertEqual(p.returncode, 1)
            self.assertEqual(self.result(d)["report"], [f"hook ran for {caller}", "drift: token"])

class MoveAndRename(unittest.TestCase):
    """The move and rename requests, against the fake daemon and the fake herdr (tests/fakeworld.py)."""

    request = RestartAndDoctor.request
    result = RestartAndDoctor.result

    def where(self, w, job):
        """(space label, tab label) of the window that attaches the job."""
        world = w.load()
        pane = next(p for p in world["panes"].values() if p["fg"] == f"attach:{job}")
        tab = world["tabs"][pane["tab"]]
        return world["workspaces"][tab["ws"]]["label"], tab["label"]

    def moves(self, w):
        return [c for c in w.calls() if c.startswith("herdr pane move")]

    def test_move_puts_the_window_in_an_existing_space_without_restarting_the_session(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            job = w.job("reports-docs", state="blocked", running=True)
            w.pane("p1", "w1:t1", attach=job, ws="w1", ws_label="work", tab_label="reports-docs")
            w.pane("p2", "w2:t2", ws="w2", ws_label="reports")
            d = self.request(w, caller, move="reports-docs", space="reports")
            p = w.run("kc-new")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(self.where(w, job), ("reports", "reports-docs"))
            self.assertEqual(w.claude_calls(), [])  # not restarted
            self.assertIn(job, w.load()["workers"])
            r = self.result(d)
            self.assertEqual((r["ok"], r["moved"], r["id"], r["was"], r["created_space"]), (True, "reports-docs", job, "work/reports-docs", False))
            self.assertIn("--new-tab --workspace w2 --label reports-docs --no-focus", self.moves(w)[0])
            self.assertEqual(w.typed(), [])  # nothing typed into any pane

    def test_move_makes_the_space_when_none_has_the_name(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            job = w.job("reports-docs", state="blocked", running=True)
            w.pane("p1", attach=job, tab_label="reports-docs")
            d = self.request(w, caller, move="reports-docs", space="brand new")
            p = w.run("kc-new")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(self.where(w, job), ("brand new", "reports-docs"))
            self.assertTrue(self.result(d)["created_space"])
            self.assertIn("--new-workspace --label brand new --tab-label reports-docs --no-focus", self.moves(w)[0])

    def test_move_to_the_space_it_is_already_in_does_nothing(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            job = w.job("reports-docs", state="blocked", running=True)
            w.pane("p1", attach=job, ws_label="work")
            d = self.request(w, caller, move="reports-docs", space="work")
            self.assertEqual(w.run("kc-new").returncode, 0)
            self.assertTrue(self.result(d)["unchanged"])
            self.assertEqual(self.moves(w), [])

    def test_move_refuses_what_it_cannot_do_and_moves_nothing(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            job = w.job("has-window", state="blocked", running=True)
            w.job("no-window", state="blocked", running=True)
            two = w.job("two-windows", state="blocked", running=True)
            w.job("twin", state="done", running=True)
            w.job("twin", state="working", running=True)
            w.pane("p1", attach=job)
            w.pane("p2", attach=two)
            w.pane("p3", attach=two)
            for req in ({"move": "no-window", "space": "s"}, {"move": "two-windows", "space": "s"}, {"move": "twin", "space": "s"},
                        {"move": "nobody", "space": "s"}, {"move": "has-window", "space": "x; rm -rf ~"}, {"move": "has-window"},
                        {"move": "has-window", "space": "s", "force": True}, {"move": "has-window", "rename": "x", "space": "s"}):
                d = self.request(w, caller, **req)
                p = w.run("kc-new")
                self.assertNotEqual(p.returncode, 0, req)
                self.assertFalse(self.result(d)["ok"], req)
            self.assertEqual(self.moves(w), [])
            self.assertIn("more than one session", self.request_error(w, caller, move="twin", space="s"))

    def request_error(self, w, caller, **req):
        d = self.request(w, caller, **req)
        w.run("kc-new")
        return self.result(d)["error"]

    def test_rename_changes_the_name_and_the_window_title_without_restarting(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            job = w.job("2332-include-consistency", state="blocked", running=True)
            w.pane("p1", attach=job, tab_label="2332-include-consistency")
            w.pane("p2", "w1:t2", tab_label="2332-include-consistency")  # a shell window with the same title: not the session's
            d = self.request(w, caller, rename="2332-include-consistency", to="include-consistency")
            p = w.run("kc-new")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            state = json.loads((w.home / ".claude/jobs" / job / "state.json").read_text())
            self.assertEqual((state["name"], state["nameSource"]), ("include-consistency", "user"))
            self.assertEqual(self.where(w, job), ("work", "include-consistency"))
            self.assertEqual(w.load()["tabs"]["w1:t2"]["label"], "2332-include-consistency")
            self.assertEqual(w.claude_calls(), [])  # not restarted
            self.assertIn(job, w.load()["workers"])
            self.assertEqual(self.result(d), {"ok": True, "renamed": "2332-include-consistency", "to": "include-consistency", "id": job, "windows": ["w1:t1"]})
            # the new name resolves, the old one is gone, and the name survives the daemon's next write
            w.ctl("noop")
            self.request(w, caller, rename="include-consistency", to="again-2")
            self.assertEqual(w.run("kc-new").returncode, 0)

    def test_rename_leaves_a_window_title_that_is_not_the_name(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            job = w.job("old-name", state="blocked", running=True)
            w.pane("p1", attach=job, tab_label="my own title")
            d = self.request(w, caller, rename="old-name", to="new-name")
            self.assertEqual(w.run("kc-new").returncode, 0)
            self.assertEqual(self.where(w, job), ("work", "my own title"))
            self.assertEqual(self.result(d)["windows"], [])

    def test_rename_without_herdr_still_renames_and_says_the_title_is_not(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            job = w.job("old-name", state="blocked", running=True)
            w.pane("p1", attach=job, tab_label="old-name")
            w.opt("herdr_down", True)
            d = self.request(w, caller, rename="old-name", to="new-name")
            p = w.run("kc-new")
            self.assertEqual(p.returncode, 1)
            self.assertIn("WARNING: the session is renamed, but its window title is not", p.stdout)
            self.assertEqual(json.loads((w.home / ".claude/jobs" / job / "state.json").read_text())["name"], "new-name")
            self.assertFalse(self.result(d)["ok"])

    def test_rename_refuses_stella_a_busy_session_a_live_name_and_a_bad_name(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            w.job("stella", state="blocked", running=True)
            busy = w.job("busy", state="working", tempo="active", running=True)
            w.job("taken", state="blocked", running=True)
            ok = w.job("quiet", state="blocked", running=True)
            w.job("twin", state="done", running=True)
            w.job("twin", state="working", running=True)
            cases = [({"rename": "stella", "to": "helper"}, "stella is not renamed"),
                     ({"rename": "quiet", "to": "stella"}, "stella is not renamed"),
                     ({"rename": "busy", "to": "free-name"}, "busy; retry when it is idle"),
                     ({"rename": "quiet", "to": "taken"}, "already exists"),
                     ({"rename": "twin", "to": "free-name"}, "more than one session"),
                     ({"rename": "nobody", "to": "free-name"}, "no session called nobody"),
                     ({"rename": "quiet", "to": "Bad Name"}, "lower-case letters"),
                     ({"rename": "quiet", "to": "-dash"}, "lower-case letters"),
                     ({"rename": "quiet"}, "lower-case letters"),
                     ({"rename": "quiet", "to": "quiet"}, "already called"),
                     ({"rename": "quiet", "to": "free-name", "force": True}, "only"),
                     ({"rename": "quiet", "to": "free-name", "move": "quiet", "space": "s"}, "one of restart")]
            for req, why in cases:
                d = self.request(w, caller, **req)
                p = w.run("kc-new")
                self.assertNotEqual(p.returncode, 0, req)
                self.assertIn(why, self.result(d)["error"], req)
            names = sorted(v["name"] for v in w.load()["jobs"].values())
            self.assertEqual(names, sorted(["caller", "stella", "busy", "taken", "quiet", "twin", "twin"]))
            self.assertEqual(w.claude_calls(), [])
            del busy, ok

    def test_rename_may_take_the_name_of_a_stopped_session(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            w.job("retired", state="stopped")
            job = w.job("quiet", state="blocked", running=True)
            self.request(w, caller, rename="quiet", to="retired")
            self.assertEqual(w.run("kc-new").returncode, 0)
            self.assertEqual(json.loads((w.home / ".claude/jobs" / job / "state.json").read_text())["name"], "retired")


class Retire(unittest.TestCase):
    """The retire request: only the session that started a session through kc-new, or Stella, may stop and remove it."""

    request = RestartAndDoctor.request
    result = RestartAndDoctor.result

    def started(self, w, **who):
        f = w.home / "kcs/started.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(who))
        return f

    def test_the_session_that_started_one_retires_it_and_the_record_of_that_goes(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            other = w.job("other", state="blocked", running=True)
            child = w.job("throwaway", state="done", running=True)
            f = self.started(w, **{child: caller, other: "someone"})
            d = self.request(w, caller, retire="throwaway")
            p = w.run("kc-new")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(w.claude_calls(), [f"stop {child}", f"rm {child}"])
            self.assertNotIn(child, w.load()["jobs"])
            self.assertEqual(json.loads(f.read_text()), {other: "someone"})
            self.assertTrue(self.result(d)["ok"])
            self.assertIn(other, w.load()["jobs"])

    def test_a_session_started_by_kc_new_is_recorded_with_its_starter(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            self.request(w, caller, space="s", dir=str(w.home / "github"), name="kid", prompt="x")
            w.run("kc-new")  # the fake herdr has no `workspace create`: no window, but the session started
            kid = next(j for j, v in w.load()["jobs"].items() if v["name"] == "kid")
            self.assertEqual(json.loads((w.home / "kcs/started.json").read_text()), {kid: caller})

    def test_stella_retires_any_session(self):
        with World() as w:
            stella = w.job("stella", state="blocked", running=True)
            w.ctl("set", stella, "template", json.dumps("stella"))
            child = w.job("somebodys", state="done", running=True)
            self.request(w, stella, retire="somebodys")
            self.assertEqual(w.run("kc-new").returncode, 0)
            self.assertNotIn(child, w.load()["jobs"])

    def test_retire_refuses_a_stranger_stella_itself_a_busy_session_and_a_twin(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            w.job("stranger", state="done", running=True)
            w.job("stella", state="blocked", running=True)
            busy = w.job("busy", state="working", tempo="active", running=True)
            w.job("twin", state="done", running=True)
            twin2 = w.job("twin", state="working", running=True)
            self.started(w, **{busy: caller, twin2: caller})
            cases = [({"retire": "stranger"}, "was not started by this session"), ({"retire": "stella"}, "stella is not retired"),
                     ({"retire": "caller"}, "does not retire itself"), ({"retire": "busy"}, "busy; retry when it is idle"),
                     ({"retire": "twin"}, "more than one session"), ({"retire": "nobody"}, "no session called nobody"),
                     ({"retire": "busy", "force": True}, "only")]
            for req, why in cases:
                d = self.request(w, caller, **req)
                self.assertNotEqual(w.run("kc-new").returncode, 0, req)
                self.assertIn(why, self.result(d)["error"], req)
            self.assertEqual(w.claude_calls(), [])
            self.assertEqual(len(w.load()["jobs"]), 6)


if __name__ == "__main__":
    unittest.main()


class Windows(unittest.TestCase):
    """Requests that go through `cy`: names starting fg-probe before the switch, every name after it."""

    request = RestartAndDoctor.request
    result = RestartAndDoctor.result

    def setUp(self):
        self.locks = []

    def tearDown(self):
        for f in self.locks:
            f.close()

    def cy_lib(self, w):
        import importlib.machinery
        import importlib.util
        import os
        old = os.environ.get("HOME")
        os.environ["HOME"] = str(w.home)
        try:
            loader = importlib.machinery.SourceFileLoader("cy_kcnew_t", str(BIN.with_name("cy")))
            c = importlib.util.module_from_spec(importlib.util.spec_from_loader("cy_kcnew_t", loader))
            loader.exec_module(c)
        finally:
            os.environ["HOME"] = old
        return c

    def window(self, w, name, pane="w1:p1", started_by=None, agent=None):
        """A live `cy` window: its loop file and its lock, held by the test, in a pane the fake herdr knows."""
        import fcntl
        import uuid
        c = self.cy_lib(w)
        sid = str(uuid.uuid4())
        w.pane(pane, ws="w1", ws_label="work", tab_label=name)
        c.write_json(c.loop_file(sid), {"id": sid, "name": name, "status": "live", "conversations": [sid],
                                        "conversation": sid, "cwd": str(w.home / "github"), "pane": pane,
                                        "started_by": started_by, "agent": agent, "started_at": time.time()})
        f = open(c.lock_file(sid), "a")
        fcntl.flock(f, fcntl.LOCK_EX)
        self.locks.append(f)
        return sid

    def fg_request(self, w, sid, **kw):
        d = w.home / ".local/state/kc-new/requests"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.json").write_text(json.dumps(kw))
        return d / f"{sid}.result.json"

    def queued(self, w, sid):
        d = w.home / ".local/state/cy/requests" / sid
        return [json.loads(p.read_text()) for p in sorted(d.glob("*.json")) if not p.name.endswith(".result.json")] \
            if d.exists() else []

    def run_kc_new(self, w):
        return w.run("kc-new", env={"CY_NO_FOLLOWER": "1", "KC_NEW_START_WAIT": "0", "KC_NEW_RESTORE_WAIT": "0"})

    def runs(self, w):
        return [c for c in w.calls() if c.startswith("herdr pane run")]

    def test_a_probe_starts_in_a_cy_window_with_its_prompt_in_a_file(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            w.job("caller", state="blocked", running=True, jid=caller)
            d = self.request(w, caller, space="probes", dir=str(w.home / "github"), name="fg-probe-new",
                             prompt="a long prompt with $DOLLARS and `ticks`", model="haiku")
            p = self.run_kc_new(w)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertNotIn("--bg", " ".join(w.claude_calls()))
            run = self.runs(w)[-1]
            self.assertIn(f"{BIN.with_name('cy')} -n fg-probe-new --prompt-file", run)
            self.assertIn(f"--model haiku --token-of {caller}-0000-4000-8000-000000000000", run)
            self.assertIn(f"CY_STARTED_BY={caller}-0000-4000-8000-000000000000", run)  # the asker's key, not its name
            pf = w.home / ".local/state/kc-new/prompts/fg-probe-new.txt"
            self.assertEqual(pf.read_text(), "a long prompt with $DOLLARS and `ticks`")
            self.assertTrue(self.result(d)["window"])

    def test_other_names_start_as_jobs_until_the_switch_and_in_windows_after_it(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            d = self.request(w, caller, space="work", dir=str(w.home / "github"), name="reports", prompt="go")
            self.run_kc_new(w)
            self.assertTrue(any("--bg" in c for c in w.claude_calls()))
            (w.home / ".local/state/cy").mkdir(parents=True, exist_ok=True)
            (w.home / ".local/state/cy/enabled").touch()
            self.request(w, caller, space="work", dir=str(w.home / "github"), name="reports-two", prompt="go")
            self.run_kc_new(w)
            self.assertIn("-n reports-two --prompt-file", self.runs(w)[-1])

    def test_a_foreground_session_asks_from_its_own_file_and_its_window_is_the_asker(self):
        with World() as w:
            asker = self.window(w, "fg-probe-asker")
            res = self.fg_request(w, asker, space="probes", dir=str(w.home / "github"), name="fg-probe-kid", prompt="go")
            p = self.run_kc_new(w)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn(f"CY_STARTED_BY={asker}", self.runs(w)[-1])
            self.assertIn(f"--token-of {asker}", self.runs(w)[-1])
            self.assertTrue(json.loads(res.read_text())["ok"])

    def test_a_live_name_is_refused(self):
        with World() as w:
            self.window(w, "fg-probe-busy")
            caller = w.job("caller", state="blocked", running=True)
            d = self.request(w, caller, space="probes", dir=str(w.home / "github"), name="fg-probe-busy", prompt="go")
            self.assertEqual(self.run_kc_new(w).returncode, 1)
            self.assertIn("cy: fg-probe-busy is already live in", self.result(d)["error"])

    def test_restart_rename_and_retire_are_queued_for_the_follower(self):
        with World() as w:
            stella = w.job("stella", state="blocked", running=True)
            sid = self.window(w, "fg-probe-q", started_by="fg-probe-asker")
            d = self.request(w, stella, restart="fg-probe-q", prompt="carry on", force=True)
            p = self.run_kc_new(w)
            self.assertIn("kc-new: queued restart of fg-probe-q", p.stdout)
            self.assertEqual(self.queued(w, sid)[-1]["body"], {"prompt": "carry on"})
            self.request(w, stella, rename="fg-probe-q", to="fg-probe-r")
            self.run_kc_new(w)
            self.assertEqual(self.queued(w, sid)[-1]["body"], {"to": "fg-probe-r"})
            self.assertTrue(self.result(d)["queued"].endswith("-rename.json"))

    def test_only_the_starter_or_stella_retires_a_window(self):
        with World() as w:
            starter = self.window(w, "fg-probe-asker", pane="w1:p3")
            sid = self.window(w, "fg-probe-t", started_by=starter)
            stranger = self.window(w, "fg-probe-x", pane="w1:p2")
            res = self.fg_request(w, stranger, retire="fg-probe-t")
            self.run_kc_new(w)
            self.assertEqual(json.loads(res.read_text())["error"],
                             "only the session that started fg-probe-t, or Stella, may retire it")
            self.fg_request(w, starter, retire="fg-probe-t")
            self.run_kc_new(w)
            self.assertEqual((self.queued(w, sid)[-1]["kind"], self.queued(w, sid)[-1]["by"]), ("retire", starter))
            stella = w.job("stella", state="blocked", running=True)
            w.ctl("set", stella, "template", json.dumps("stella"))
            other = self.window(w, "fg-probe-u", pane="w1:p4", started_by=starter)
            self.request(w, stella, retire="fg-probe-u")
            self.run_kc_new(w)
            self.assertEqual(self.queued(w, other)[-1]["by"], "stella")

    def test_a_live_window_wins_a_reused_name_and_an_ended_one_gives_way_to_a_live_job(self):
        import json as _json
        with World() as w:
            c = self.cy_lib(w)
            old = self.window(w, "fg-probe-n", pane="w1:p5")
            c.write_json(c.loop_file(old), dict(c.read_json(c.loop_file(old)), former_names=[], started_at=1))
            renamed = self.window(w, "fg-probe-n2", pane="w1:p6")
            c.write_json(c.loop_file(renamed), dict(c.read_json(c.loop_file(renamed)), former_names=["fg-probe-n"]))
            caller = w.job("caller", state="blocked", running=True)
            self.request(w, caller, restart="fg-probe-n")
            self.run_kc_new(w)
            self.assertEqual(len(self.queued(w, old)), 1)  # the session called fg-probe-n now, not the one called so before
            self.assertEqual(self.queued(w, renamed), [])
            gone = self.window(w, "fg-probe-j", pane="w1:p7")
            self.locks.pop().close()  # its loop ended
            c.write_json(c.loop_file(gone), dict(c.read_json(c.loop_file(gone)), status="ended", end="exit"))
            w.job("fg-probe-j", state="blocked", running=True)
            d = self.request(w, caller, rename="fg-probe-j", to="fg-probe-k")
            self.run_kc_new(w)
            self.assertEqual(self.queued(w, gone), [])  # the live job took it, the old way
            self.assertTrue(self.result(d)["ok"], self.result(d))

    def test_a_foreground_asker_starting_a_job_runs_no_job_hook_and_is_its_own_starter(self):
        with World() as w:
            hook = w.home / ".config/kc-new/after-start"
            hook.parent.mkdir(parents=True)
            hook.write_text("#!/bin/sh\necho no caller >&2\nexit 1\n")
            hook.chmod(0o755)
            res = self.fg_request(w, "plain-sid", space="work", dir=str(w.home / "github"), name="reports", prompt="go")
            p = self.run_kc_new(w)
            self.assertNotIn("WARNING", p.stdout)
            started = json.loads((w.home / "kcs/started.json").read_text())
            self.assertEqual(list(started.values()), ["fg:plain-sid"])

    def test_move_moves_the_windows_pane(self):
        with World() as w:
            self.window(w, "fg-probe-m", pane="w1:p1")
            caller = w.job("caller", state="blocked", running=True)
            self.request(w, caller, move="fg-probe-m", space="elsewhere")
            p = self.run_kc_new(w)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertTrue(any(c.startswith("herdr pane move w1:p1") for c in w.calls()))

    def test_branch_opens_a_copy_in_a_new_window(self):
        with World() as w:
            sid = self.window(w, "fg-probe-b")
            caller = w.job("caller", state="blocked", running=True)
            self.request(w, caller, branch="fg-probe-b", to="fg-probe-b2", space="probes")
            p = self.run_kc_new(w)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn(f"-r {sid} --branch fg-probe-b2", self.runs(w)[-1])

    def ended(self, w, name, space="work", started_at=None, end="exit", **more):
        """A `cy` session whose window has ended: its loop file says so and nothing holds its lock."""
        import uuid
        c = self.cy_lib(w)
        sid = str(uuid.uuid4())
        c.write_json(c.loop_file(sid), {"id": sid, "name": name, "status": "ended", "end": end, "conversations": [sid],
                                        "conversation": sid, "cwd": str(w.home / "github"),
                                        "started_at": started_at or time.time(), **more})
        if space:
            c.write_json(c.launch_file(sid), {"space": space, "window": name})
        return sid

    def test_resume_opens_the_ended_session_in_a_window_with_its_prompt_in_a_file(self):
        with World() as w:
            sid = self.ended(w, "fg-probe-back")
            asker = self.window(w, "fg-probe-asker")
            res = self.fg_request(w, asker, resume="fg-probe-back", space="probes",
                                  prompt="pick it up again with $DOLLARS and `ticks`")
            p = self.run_kc_new(w)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual(len(p.stdout.splitlines()), 1, p.stdout)
            self.assertTrue(p.stdout.startswith("kc-new: resumed fg-probe-back in a window in space probes"), p.stdout)
            run = self.runs(w)[-1]
            pf, = (w.home / ".local/state/kc-new/prompts").glob(f"{sid}-*.txt")  # one file per request
            self.assertIn(f"{BIN.with_name('cy')} -r {sid} --prompt-file {pf} --token-of {asker}", run)
            self.assertEqual(pf.read_text(), "pick it up again with $DOLLARS and `ticks`")
            self.assertTrue(any(c.startswith("herdr workspace create") and "--label probes" in c for c in w.calls()))
            info = json.loads(res.read_text())
            self.assertEqual((info["ok"], info["resumed"], info["id"], info["space"]), (True, "fg-probe-back", sid, "probes"))

    def test_resume_without_a_space_goes_to_the_sessions_own_and_without_a_prompt_takes_no_file(self):
        with World() as w:
            sid = self.ended(w, "fg-probe-home", space="work")
            w.pane("w1:p9", ws="w1", ws_label="work", tab_label="other")
            caller = w.job("caller", state="blocked", running=True)
            d = self.request(w, caller, resume=sid)  # by its id
            p = self.run_kc_new(w)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            run = self.runs(w)[-1]
            self.assertIn(f"-r {sid} --token-of {caller}-0000-4000-8000-000000000000", run)
            self.assertNotIn("--prompt-file", run)
            self.assertTrue(any(c.startswith("herdr tab create --workspace w1") for c in w.calls()), w.calls())
            self.assertEqual(self.result(d)["space"], "work")
            self.ended(w, "fg-probe-nowhere", space=None)
            self.request(w, caller, resume="fg-probe-nowhere")
            self.assertEqual(self.run_kc_new(w).returncode, 1)
            self.assertEqual(self.result(d)["error"], "fg-probe-nowhere has no space of its own: give the request a space")

    def test_resume_by_id_finds_the_session_and_not_a_branch_copy_that_lists_its_conversation(self):
        with World() as w:
            parent = self.ended(w, "fg-probe-par")
            copy = self.ended(w, "fg-probe-copy")
            c = self.cy_lib(w)
            c.write_json(c.loop_file(copy), dict(c.read_json(c.loop_file(copy)), conversations=[parent, copy]))
            caller = w.job("caller", state="blocked", running=True)
            d = self.request(w, caller, resume=parent, space="probes")
            p = self.run_kc_new(w)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertEqual((self.result(d)["id"], self.result(d)["resumed"]), (parent, "fg-probe-par"))

    def test_resume_refuses_a_live_name_a_twin_stella_and_other_fields_and_opens_nothing(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            live = self.window(w, "fg-probe-live")
            self.ended(w, "fg-probe-twin", started_at=1)
            self.ended(w, "fg-probe-twin", started_at=2)
            gone = self.ended(w, "fg-probe-ok")
            self.ended(w, "stella")
            w.job("fg-probe-job", state="working", running=True)
            self.ended(w, "fg-probe-job")
            cases = [
                ({"resume": "fg-probe-live"}, "cy: fg-probe-live is already live in "),
                ({"resume": live}, "cy: fg-probe-live is already live in "),
                ({"resume": "fg-probe-job"}, "a session called fg-probe-job already exists"),
                ({"resume": "fg-probe-twin"}, "2 sessions are called fg-probe-twin; resume one by its id"),
                ({"resume": "stella"}, "stella is not resumed by this helper (run `stella`)"),
                ({"resume": "fg-probe-none"}, "fg-probe-none is not a session cy has started (`cy -r` alone lists them)"),
                ({"resume": "fg-probe-ok", "to": "x"}, 'a resume request has only "resume", "space" and "prompt"'),
                ({"resume": "fg-probe-ok", "space": "no/slash"}, "space must be 1-61 characters"),
                ({"resume": "fg-probe-ok", "prompt": "x" * 20_001}, "prompt must be a string of at most 20000 characters"),
                ({"resume": "Bad Name!"}, "resume must be the name or id of a session"),
            ]
            for req, error in cases:
                d = self.request(w, caller, **req)
                self.assertEqual(self.run_kc_new(w).returncode, 1, req)
                self.assertTrue(self.result(d)["error"].startswith(error), (req, self.result(d)["error"]))
            self.assertEqual(self.runs(w), [])
            self.assertEqual(self.queued(w, live), [])
            self.assertFalse(list((w.home / ".local/state/kc-new/prompts").glob("*")) if (w.home / ".local/state/kc-new/prompts").exists() else [])
            self.assertTrue(self.cy_lib(w).read_json(self.cy_lib(w).loop_file(gone))["status"] == "ended")

    def test_resume_takes_a_former_name_says_how_it_had_ended_and_refuses_a_window_waiting_at_its_return_line(self):
        import fcntl
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            sid = self.ended(w, "fg-probe-new-name", end="crashed", former_names=["fg-probe-old-name"])
            d = self.request(w, caller, resume="fg-probe-old-name", space="probes")
            p = self.run_kc_new(w)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertTrue(p.stdout.startswith("kc-new: resumed fg-probe-new-name (it had crashed) in a window"), p.stdout)
            self.assertIn(f"-r {sid} ", self.runs(w)[-1])
            c = self.cy_lib(w)
            waits = self.ended(w, "fg-probe-waits")
            f = open(c.lock_file(waits), "a")  # its loop waits at "⏎ resumes it here" and holds the lock
            fcntl.flock(f, fcntl.LOCK_EX)
            self.locks.append(f)
            n = len(self.runs(w))
            self.request(w, caller, resume="fg-probe-waits")
            self.assertEqual(self.run_kc_new(w).returncode, 1)
            self.assertTrue(self.result(d)["error"].startswith('fg-probe-waits waits at its "⏎ resumes it here" line in '),
                            self.result(d))
            self.assertEqual(len(self.runs(w)), n)

    def test_resume_of_a_session_a_herdr_restart_ended_gives_herdrs_restore_its_time_first(self):
        import fcntl
        import threading
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            c = self.cy_lib(w)
            sid = self.ended(w, "fg-probe-restored", end="interrupted", ended_at=time.time())
            c.write_json(c.loop_file(sid), dict(c.read_json(c.loop_file(sid)), status="interrupted"))
            f = open(c.lock_file(sid), "a")
            self.locks.append(f)
            threading.Timer(1.0, lambda: fcntl.flock(f, fcntl.LOCK_EX)).start()  # herdr's restore reruns its `cy -r`
            d = self.request(w, caller, resume="fg-probe-restored", space="probes", prompt="carry on")
            p = w.run("kc-new", env={"CY_NO_FOLLOWER": "1", "KC_NEW_START_WAIT": "0", "KC_NEW_RESTORE_WAIT": "10"})
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)  # the session is back, but not with our prompt
            self.assertIn("kc-new: fg-probe-restored is live again in work / fg-probe-restored: herdr's restore brought it back", p.stdout)
            self.assertIn("WARNING: your prompt was not sent", p.stdout)
            self.assertEqual(self.runs(w), [])
            self.assertEqual((self.result(d)["unchanged"], self.result(d)["prompt_sent"]), (True, False))
            old = self.ended(w, "fg-probe-long-ago", end="interrupted", ended_at=time.time() - 86400)
            c.write_json(c.loop_file(old), dict(c.read_json(c.loop_file(old)), status="interrupted"))
            self.request(w, caller, resume="fg-probe-long-ago", space="probes")
            started = time.time()
            p = w.run("kc-new", env={"CY_NO_FOLLOWER": "1", "KC_NEW_START_WAIT": "0", "KC_NEW_RESTORE_WAIT": "10"})
            self.assertLess(time.time() - started, 8)  # a day-old interrupt waits for no restore
            self.assertIn("(a herdr restart had ended it)", p.stdout)

    def test_a_launch_recorded_while_kc_new_opens_its_window_is_still_another_windows(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            sid = self.ended(w, "fg-probe-early")
            self.take_lock_soon(w, sid, pane="w7:p77", on="herdr workspace create")  # before kc-new's window runs cy
            self.request(w, caller, resume="fg-probe-early", space="probes", prompt="carry on")
            p = w.run("kc-new", env={"CY_NO_FOLLOWER": "1", "KC_NEW_START_WAIT": "5"})
            self.assertIn("another window brought it back first", p.stdout)
            self.assertEqual(p.returncode, 1)

    def test_when_another_window_takes_the_session_first_kc_new_closes_its_own_and_says_the_prompt_was_not_sent(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            sid = self.ended(w, "fg-probe-raced", end="interrupted", ended_at=time.time() - 86400)  # a stale end time
            self.take_lock_soon(w, sid, pane="w7:p77")  # herdr's restore, late, in a pane of its own
            d = self.request(w, caller, resume="fg-probe-raced", space="probes", prompt="carry on")
            p = w.run("kc-new", env={"CY_NO_FOLLOWER": "1", "KC_NEW_START_WAIT": "10"})
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            self.assertIn("another window brought it back first (herdr's restore?)", p.stdout)
            self.assertIn("WARNING: your prompt was not sent", p.stdout)
            ours = self.runs(w)[-1].split()[3]
            self.assertIn(f"herdr pane close {ours}", w.calls())
            self.assertEqual((self.result(d)["ok"], self.result(d)["prompt_sent"]), (False, False))
            self.assertEqual(list((w.home / ".local/state/kc-new/prompts").glob(f"{sid}-*")), [])
            self.assertFalse((w.home / f".local/state/kc-new/resuming/{sid}").exists())

    def test_a_restart_of_an_ended_window_is_refused_at_once_with_the_resume_request_to_send(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            sid = self.ended(w, "fg-probe-gone")
            d = self.request(w, caller, restart="fg-probe-gone", prompt="carry on")
            self.assertEqual(self.run_kc_new(w).returncode, 1)
            self.assertEqual(self.result(d)["error"], 'fg-probe-gone has ended: bring it back with '
                                                      '{"resume": "fg-probe-gone", "prompt": "<your prompt>"}')
            self.assertEqual(self.queued(w, sid), [])
            c = self.cy_lib(w)
            orphan = self.ended(w, "fg-probe-orphan", end=None)
            c.write_json(c.launch_file(orphan), {"status": "orphan", "end": "orphan"})  # its claude runs on, unwatched
            self.request(w, caller, restart="fg-probe-orphan")
            self.run_kc_new(w)
            self.assertEqual(self.cy_lib(w).status_of(orphan, c.read_json(c.loop_file(orphan)),
                                                      c.read_json(c.launch_file(orphan)))[0], "orphan")
            self.assertNotIn("bring it back with", json.dumps(self.result(d)))

    def take_lock_soon(self, w, sid, pane=None, on="herdr pane run"):
        """A window's loop starting the session: once kc-new has opened its window, the lock is taken and the launch
        records its pid and pane: the pane kc-new opened, or `pane` for another window (herdr's restore)."""
        import fcntl
        import threading
        c = self.cy_lib(w)
        f = open(c.lock_file(sid), "a")
        self.locks.append(f)

        def start():
            opened = until(lambda: next((x.split()[3] if x.startswith("herdr pane run") else "?" for x in reversed(w.calls())
                                         if x.startswith(on)), None))
            c.write_json(c.loop_file(sid), dict(c.read_json(c.loop_file(sid)), launched_pid=4242,
                                                pane=pane or opened))
            fcntl.flock(f, fcntl.LOCK_EX)
        threading.Thread(target=start, daemon=True).start()

    def registry_row(self, w, conversation):
        """A live claude process running this conversation (Claude's own registry of live sessions)."""
        import os
        reg = w.home / ".claude/sessions"
        reg.mkdir(parents=True, exist_ok=True)
        (reg / f"{conversation[:8]}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": conversation,
                                                                  "name": "someone", "kind": "interactive"}))

    def test_a_resume_that_starts_prints_one_clean_line_and_a_second_one_meanwhile_is_refused(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            sid = self.ended(w, "fg-probe-once")
            c = self.cy_lib(w)  # the old window, as the follower last saw it and as its loop left it
            c.write_json(c.launch_file(sid), {"space": "work", "window": "fg-probe-once", "pane": "w1:p-old",
                                              "launched_pid": 1111})
            c.write_json(c.loop_file(sid), dict(c.read_json(c.loop_file(sid)), pane="w1:p-old", launched_pid=1111))
            d = self.request(w, caller, resume="fg-probe-once", space="probes", prompt="go on")
            self.take_lock_soon(w, sid)
            p = w.run("kc-new", env={"CY_NO_FOLLOWER": "1", "KC_NEW_START_WAIT": "10"})
            self.assertEqual(p.stdout, "kc-new: resumed fg-probe-once in a window in space probes (new)\n", p.stderr)
            self.assertNotIn("warning", self.result(d))
            self.assertFalse(any(x.startswith("herdr pane close") for x in w.calls()))  # its own window, not another
            self.assertFalse((w.home / f".local/state/kc-new/resuming/{sid}").exists())  # the lock guards it now
            slow = self.ended(w, "fg-probe-slow")
            self.request(w, caller, resume="fg-probe-slow", space="probes")
            self.assertIn("WARNING: it has not started yet", self.run_kc_new(w).stdout)
            self.request(w, caller, resume="fg-probe-slow", space="probes")
            self.assertEqual(self.run_kc_new(w).returncode, 1)
            self.assertTrue(self.result(d)["error"].startswith("a resume of this session is under way (it started 0 s ago)"),
                            self.result(d))
            self.assertEqual(sum(f"-r {slow}" in r for r in self.runs(w)), 1)  # one window, not two

    def test_resume_refuses_a_session_whose_folder_is_gone_rather_than_run_it_in_home(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            c = self.cy_lib(w)
            sid = self.ended(w, "fg-probe-wt")
            c.write_json(c.loop_file(sid), dict(c.read_json(c.loop_file(sid)), cwd=str(w.home / "github-wt/gone")))
            d = self.request(w, caller, resume="fg-probe-wt")
            self.assertEqual(self.run_kc_new(w).returncode, 1)
            self.assertEqual(self.result(d)["error"], f"fg-probe-wt's folder {w.home / 'github-wt/gone'} no longer exists "
                                                      "(a removed worktree?): make it again, then resume")
            none = self.ended(w, "fg-probe-nocwd")
            c.write_json(c.loop_file(none), {k: v for k, v in c.read_json(c.loop_file(none)).items() if k != "cwd"})
            self.request(w, caller, resume="fg-probe-nocwd")
            self.run_kc_new(w)
            self.assertTrue(self.result(d)["error"].startswith("fg-probe-nocwd has no folder recorded: resume it by hand"))
            self.assertEqual(self.runs(w), [])

    def test_a_branch_copy_resumes_while_its_parent_runs_and_a_later_conversation_names_the_parent(self):
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            c = self.cy_lib(w)
            parent = self.ended(w, "fg-probe-p")
            later = "11111111-2222-4333-8444-555555555555"  # after a /clear; the copy was made from it
            c.write_json(c.loop_file(parent), dict(c.read_json(c.loop_file(parent)), conversations=[parent, later]))
            copy = self.ended(w, "fg-probe-c")
            c.write_json(c.loop_file(copy), dict(c.read_json(c.loop_file(copy)), conversations=[later, copy]))
            d = self.request(w, caller, resume=later, space="probes")
            self.assertEqual(self.run_kc_new(w).returncode, 0, self.result(d))
            self.assertEqual(self.result(d)["id"], parent)
            self.registry_row(w, later)  # the parent runs again, elsewhere
            self.request(w, caller, resume="fg-probe-c", space="probes")
            self.assertEqual(self.run_kc_new(w).returncode, 0, self.result(d))
            self.assertEqual(self.result(d)["id"], copy)
            self.request(w, caller, resume="fg-probe-p", space="probes")
            self.assertEqual(self.run_kc_new(w).returncode, 1)
            self.assertEqual(self.result(d)["error"], "fg-probe-p's conversation is open in another claude; "
                                                      "it is running, there is nothing to resume")

    def test_an_asker_with_a_branch_copy_is_itself_not_the_copy(self):
        with World() as w:
            asker = self.window(w, "fg-probe-parent")
            c = self.cy_lib(w)
            copy = "00000000-0000-4000-8000-000000000001"  # read before the asker's own launch file
            c.write_json(c.loop_file(copy), {"id": copy, "name": "fg-probe-kid", "status": "ended", "end": "exit",
                                             "conversations": [asker, copy], "cwd": str(w.home / "github")})
            sid = self.ended(w, "fg-probe-other")
            self.fg_request(w, asker, resume="fg-probe-other", space="probes")
            p = self.run_kc_new(w)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn(f"CY_STARTED_BY={asker} ", self.runs(w)[-1])
            self.assertIn(f"-r {sid} --token-of {asker}", self.runs(w)[-1])

    def test_each_resume_refusal_is_its_own(self):
        import os
        import shutil
        with World() as w:
            caller = w.job("caller", state="blocked", running=True)
            self.window(w, "fg-probe-live")
            self.ended(w, "fg-probe-agent", agent="stella")
            held_name = self.ended(w, "fg-probe-held")
            self.registry_row(w, "99999999-0000-4000-8000-000000000000")
            reg = w.home / ".claude/sessions/99999999.json"
            reg.write_text(json.dumps(dict(json.loads(reg.read_text()), name="fg-probe-held")))
            self.ended(w, "plain-name")
            cases = [
                ("fg-probe-live", "cy: fg-probe-live is already live in ? / ?; it is running, there is nothing to resume"),
                ("fg-probe-agent", "stella is not resumed by this helper (run `stella`)"),
                ("fg-probe-held", f"cy: fg-probe-held is already live in pid {os.getpid()}; a live session holds its name now"),
                ("plain-name", "plain-name is not resumed through kc-new before the switch to cy windows"),
            ]
            for target, error in cases:
                d = self.request(w, caller, resume=target, space="probes")
                self.assertEqual(self.run_kc_new(w).returncode, 1, target)
                self.assertTrue(self.result(d)["error"].startswith(error), (target, self.result(d)["error"]))
            gone = self.ended(w, "fg-probe-nowin")
            shutil.copy(w.bin / "herdr", w.bin / "herdr.real")
            (w.bin / "herdr").write_text("#!/bin/sh\necho 'Error: Operation not permitted' >&2\nexit 1\n")
            d = self.request(w, caller, resume="fg-probe-nowin", space="probes", prompt="hello")
            self.assertEqual(self.run_kc_new(w).returncode, 1)
            self.assertIn("herdr workspace list failed", self.result(d)["error"])
            prompts = w.home / ".local/state/kc-new/prompts"
            self.assertEqual(list(prompts.glob(f"{gone}-*")) if prompts.exists() else [], [])  # no window reads it
            self.assertFalse((w.home / f".local/state/kc-new/resuming/{gone}").exists())

    def test_a_plain_claude_is_refused_with_how_to_adopt_it(self):
        import os
        with World() as w:
            reg = w.home / ".claude/sessions"
            reg.mkdir(parents=True)
            (reg / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "s1", "name": "github-a6",
                                                    "status": "idle", "kind": "interactive"}))
            caller = w.job("caller", state="blocked", running=True)
            d = self.request(w, caller, restart="github-a6")
            self.run_kc_new(w)
            self.assertEqual(self.result(d)["error"],
                             f"github-a6 is not started by cy: convert it with {BIN.with_name('cag').resolve()} adopt github-a6")

    def test_a_broken_cy_never_stops_a_jobs_request(self):
        import shutil
        with World() as w:
            bindir = w.home / "copy-bin"
            bindir.mkdir()
            for f in ("kc-new", "kc-sessions"):
                shutil.copy(BIN.with_name(f), bindir / f)
            (bindir / "cy").write_text("def (:\n")
            caller = w.job("caller", state="blocked", running=True)
            d = self.request(w, caller, space="work", dir=str(w.home / "github"), name="reports", prompt="go")
            p = w.run(str(bindir / "kc-new"), env={"CY_NO_FOLLOWER": "1"})
            self.assertTrue(self.result(d)["ok"], p.stdout + p.stderr)
            self.assertTrue(any("--bg" in c for c in w.claude_calls()))
