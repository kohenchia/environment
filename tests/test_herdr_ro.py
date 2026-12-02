"""herdr-ro: only the read-only herdr commands reach herdr, exactly as given; everything else is refused; with no
arguments it prints every listing as one JSON object."""

import json

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin/herdr-ro"

ALLOWED = [
    ["workspace", "list"],
    ["tab", "list"],
    ["tab", "list", "--workspace", "w_1"],
    ["tab", "list", "--workspace", "2:3"],
    ["pane", "list"],
    ["pane", "list", "--workspace", "w-1"],
    ["agent", "list"],
    ["config", "check"],
    ["--version"],
    ["-V"],
    ["--help"],
    ["-h"],
    ["workspace", "list", "--help"],
    ["tab", "list", "-h"],
    ["agent", "list", "--help"],
    ["config", "check", "--help"],
    ["server", "--help"],
] + [[g, h] for g in ("workspace", "worktree", "tab", "notification", "agent", "pane", "session", "integration",
                      "config", "channel", "machine", "status", "api", "completion") for h in ("--help", "-h", "help")]

# Every command of herdr 0.9.5 that is not a listing (`herdr <group> help`), and the shapes that try to sneak past.
REFUSED = [
    ["help"],
    ["help", "tab"],
    ["unknown"],
    ["workspace"],
    ["workspace", "create"],
    ["workspace", "get", "w1"],
    ["workspace", "focus", "w1"],
    ["workspace", "rename", "w1", "x"],
    ["workspace", "report-metadata", "w1", "--source", "s"],
    ["workspace", "close", "w1"],
    ["tab", "create"],
    ["tab", "focus", "t1"],
    ["tab", "rename", "t1", "x"],
    ["tab", "close", "t1"],
    ["notification", "show", "hi"],
    ["agent", "send-keys", "a", "Enter"],
    ["agent", "prompt", "a", "hello"],
    ["agent", "rename", "a", "b"],
    ["agent", "focus", "a"],
    ["agent", "wait", "a"],
    ["agent", "attach", "a"],
    ["agent", "start", "a", "--kind", "claude", "--pane", "p1"],
    ["agent", "read", "a"],
    ["pane", "close", "p1"],
    ["pane", "send-text", "p1", "rm -rf ~"],
    ["pane", "send-keys", "p1", "Enter"],
    ["pane", "run", "p1", "id"],
    ["pane", "split", "p1", "--direction", "right"],
    ["pane", "rename", "p1", "x"],
    ["pane", "focus", "--direction", "left"],
    ["pane", "zoom", "p1"],
    ["pane", "move", "p1", "--new-tab"],
    ["pane", "report-agent", "p1", "--source", "s", "--agent", "claude", "--state", "idle"],
    ["config", "reset-keys"],
    ["session", "list"],
    ["session", "stop", "default"],
    ["session", "delete", "x"],
    ["session", "attach", "x"],
    ["server"],
    ["server", "stop"],
    ["server", "reload-config"],
    ["server", "-h"],
    ["server", "help"],
    ["api", "snapshot"],
    ["api", "schema", "--output", "/tmp/x"],
    ["worktree", "create"],
    ["integration", "install", "claude"],
    ["channel", "set", "preview"],
    ["machine", "add", "x"],
    ["update"],
    ["status"],
    ["completion", "zsh"],
    ["--session", "x", "workspace", "list"],
    ["--remote", "host"],
    ["--default-config"],
    # A read-only command with anything extra, a destructive command asking for help, chaining as arguments.
    ["workspace", "list", "--json"],
    ["agent", "list", "extra"],
    ["tab", "close", "t1", "--help"],
    ["tab", "close", "--help"],
    ["tab", "list", "--workspace"],
    ["tab", "list", "--workspace", "-x"],
    ["tab", "list", "--workspace", "$(id)"],
    ["tab", "list", "--workspace", "w1;id"],
    ["tab", "list", "--workspace", "w1\nid"],
    ["tab", "list", "--workspace=w1"],
    ["tab", "list", "--workspace", "w1", "--workspace", "w2"],
    ["agent", "list", "--workspace", "w1"],
    ["workspace", "list", ";", "rm", "-rf", "~"],
    ["workspace", "list", "&&", "id"],
    ["workspace list"],
    ["workspace", "list | id"],
    ["WORKSPACE", "list"],
]


class HerdrRo(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        root = Path(self.t.name)
        self.bin = root / "bin"
        self.bin.mkdir()
        shutil.copy(BIN, self.bin / "herdr-ro")
        self.calls = root / "calls"
        self.stub("herdr", self.bin, "real")
        decoy = root / "decoy"
        decoy.mkdir()
        self.stub("herdr", decoy, "decoy")
        self.env = dict(os.environ, PATH=f"{decoy}:/usr/bin:/bin")

    def tearDown(self):
        self.t.cleanup()

    def stub(self, name, where, tag):
        """A herdr that records which one ran and each argument on its own NUL-terminated record."""
        p = where / name
        p.write_text(f'#!/bin/sh\nprintf "%s\\0" {tag} "$@" > "{self.calls}"\necho stub-output\n')
        p.chmod(p.stat().st_mode | stat.S_IXUSR)

    def run_ro(self, args):
        return subprocess.run([str(self.bin / "herdr-ro"), *args], capture_output=True, text=True, env=self.env,
                              timeout=30)

    def recorded(self):
        return self.calls.read_text().split("\0")[:-1] if self.calls.exists() else None

    def test_every_allowed_command_reaches_the_herdr_beside_it_unchanged(self):
        for args in ALLOWED:
            with self.subTest(args=args):
                self.calls.unlink(missing_ok=True)
                p = self.run_ro(args)
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "stub-output\n", ""))
                self.assertEqual(self.recorded(), ["real", *args])

    def test_every_other_command_is_refused_and_herdr_never_runs(self):
        for args in REFUSED:
            with self.subTest(args=args):
                self.calls.unlink(missing_ok=True)
                p = self.run_ro(args)
                self.assertEqual(p.returncode, 2)
                self.assertIn("herdr-ro: refused", p.stderr)
                self.assertEqual(p.stdout, "")
                self.assertIsNone(self.recorded())

    def test_a_herdr_on_path_is_never_the_one_run(self):
        p = self.run_ro(["agent", "list"])
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self.recorded()[0], "real")

    def test_without_a_herdr_beside_it_it_falls_back_to_the_install_locations_not_path(self):
        (self.bin / "herdr").unlink()
        p = self.run_ro(["--version"])
        if self.recorded() is not None:
            self.fail(f"ran {self.recorded()[0]} herdr from PATH")
        installed = any(os.access(os.path.join(d, "herdr"), os.X_OK) for d in ("/opt/homebrew/bin", "/usr/local/bin"))
        if not installed:
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("herdr is not installed", p.stderr)


class Snapshot(unittest.TestCase):
    """The bare command, the only one a single exact allowlist entry covers."""

    WS = {"result": {"workspaces": [{"workspace_id": "w1", "label": "a"}, {"workspace_id": "w2", "label": "b"},
                                    {"workspace_id": "bad;id", "label": "c"}]}}

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        root = Path(self.t.name)
        self.bin = root / "bin"
        self.bin.mkdir()
        shutil.copy(BIN, self.bin / "herdr-ro")
        self.calls = root / "calls"
        self.fail_tabs = root / "fail-tabs"
        (root / "ws.json").write_text(json.dumps(self.WS))
        herdr = self.bin / "herdr"
        herdr.write_text(f'''#!/bin/sh
echo "$*" >> "{self.calls}"
case "$1 $2" in
  "workspace list") cat "{root}/ws.json" ;;
  "agent list") echo '{{"result": {{"agents": [{{"tab_id": "w1:t1", "agent_status": "done"}}]}}}}' ;;
  "tab list") [ -f "{self.fail_tabs}" ] && {{ echo "socket gone" >&2; exit 3; }}; echo "{{\\"tabs\\": \\"$4\\"}}" ;;
  "pane list") echo "plain text for $4" ;;
  *) echo "unexpected: $*" >&2; exit 9 ;;
esac
''')
        herdr.chmod(herdr.stat().st_mode | stat.S_IXUSR)

    def tearDown(self):
        self.t.cleanup()

    def run_ro(self):
        return subprocess.run([str(self.bin / "herdr-ro")], capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, PATH="/usr/bin:/bin"))

    def test_it_lists_everything_per_workspace_and_runs_only_listings(self):
        p = self.run_ro()
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertEqual(json.loads(p.stdout), {
            "workspaces": self.WS,
            "agents": {"result": {"agents": [{"tab_id": "w1:t1", "agent_status": "done"}]}},
            "tabs": {"w1": {"tabs": "w1"}, "w2": {"tabs": "w2"}},
            "panes": {"w1": "plain text for w1\n", "w2": "plain text for w2\n"},
        })
        self.assertEqual(self.calls.read_text().splitlines(), [
            "workspace list", "agent list", "tab list --workspace w1", "tab list --workspace w2",
            "pane list --workspace w1", "pane list --workspace w2"])

    def test_a_failed_listing_is_reported_in_place_and_exits_1(self):
        self.fail_tabs.touch()
        p = self.run_ro()
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)["tabs"]["w1"], {"exit": 3, "stderr": "socket gone"})


if __name__ == "__main__":
    unittest.main()
