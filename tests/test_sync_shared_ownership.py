#!/usr/bin/env python3
"""`bdtools sync` on a site with more than one deployer.

A shared site's checkouts each belong to whichever account installed them, and
git refuses to open a repository another account owns. So the second deployer to
press "Deploy tool updates" got a refusal per tool and an instruction to edit
their own git config in a terminal, although the checkouts were group-writable
to them all along (live 2026-12-24: four of nine tools).

Pinned here: an account that can write a checkout can sync it with no git
configuration; one that cannot is told that, not told to mark it safe; the
trust is never written to anyone's git config; and somebody's work in progress
in a tool that has nothing to move does not fail the run.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYNC = ROOT / "bin/sync.sh"
FOREIGN = "GIT_TEST_ASSUME_DIFFERENT_OWNER"

MANIFEST = """\
suite_version: "0.0.0"
tools:
  - name: irma_gui
    repo: {repo}
    version: v2
    updates: install
"""


@unittest.skipIf(os.geteuid() == 0, "root is deliberately left with git's refusal")
class SyncSharedOwnership(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        # An empty global config of our own: a runner that trusts every
        # directory must not decide the outcome, and a write to it must show.
        self.gitconfig = base / "gitconfig"
        self.gitconfig.write_text("", encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("BDTOOLS_", "GIT_"))}
        self.env.update({
            "GIT_CONFIG_GLOBAL": str(self.gitconfig), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})

        self.origin = base / "origin"
        self.origin.mkdir()
        self.git("init", "-q", "-b", "main", cwd=self.origin)
        for v in ("v1", "v2"):
            (self.origin / "app.py").write_text(v + "\n", encoding="utf-8")
            self.git("add", "-A", cwd=self.origin)
            self.git("commit", "-q", "-m", v, cwd=self.origin)
            self.git("tag", v, cwd=self.origin)

        self.tools = base / "tools"
        self.tools.mkdir()
        self.repo = self.tools / "irma_gui"
        self.git("clone", "-q", str(self.origin), str(self.repo), cwd=base)
        # Only the deployed checkout is foreign; a site's origin is a server.
        self.git("config", "remote.origin.uploadpack",
                 f"env -u {FOREIGN} git-upload-pack", cwd=self.repo)
        self.git("checkout", "-q", "v1", cwd=self.repo)
        self.manifest = base / "tools.yml"
        self.manifest.write_text(MANIFEST.format(repo=self.origin), encoding="utf-8")

        probe = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"],
                               env={**self.env, FOREIGN: "1"},
                               capture_output=True, text=True)
        if probe.returncode == 0:
            self.skipTest(f"this git cannot simulate another account's checkout ({FOREIGN})")
        self.assertIn("dubious ownership", probe.stderr)

    def git(self, *args, cwd):
        return subprocess.run(["git", *args], cwd=str(cwd), check=True, env=self.env,
                              capture_output=True, text=True).stdout.strip()

    def at(self):
        return self.git("describe", "--tags", "--always", cwd=self.repo)

    def sync(self, *extra):
        env = {**self.env, FOREIGN: "1",
               "BDTOOLS_HOME": str(Path(self.tmp.name) / "bdhome"),
               "BDTOOLS_MANIFEST": str(self.manifest)}
        r = subprocess.run(["bash", str(SYNC), "irma_gui", "--toolsdir",
                            str(self.tools), *extra],
                           capture_output=True, text=True, env=env, cwd=str(ROOT))
        return r.returncode, r.stdout + r.stderr

    def test_a_pinned_checkout_another_account_owns_moves(self):
        rc, out = self.sync()
        self.assertEqual("v2", self.at(), out)
        self.assertEqual(0, rc, out)
        self.assertNotIn("safe.directory", out)

    def test_a_branch_checkout_another_account_owns_moves(self):
        self.git("checkout", "-q", "main", cwd=self.repo)
        self.git("reset", "-q", "--hard", "v1", cwd=self.repo)
        rc, out = self.sync()
        self.assertEqual("v2", self.at(), out)
        self.assertEqual(0, rc, out)

    def test_nobodys_git_config_is_written(self):
        self.sync()
        self.assertEqual("", self.gitconfig.read_text(encoding="utf-8"))
        self.assertNotIn("safe", (self.repo / ".git/config").read_text(encoding="utf-8"))

    def test_an_account_that_cannot_write_it_is_told_that(self):
        objects = self.repo / ".git/objects"
        mode = objects.stat().st_mode & 0o7777
        objects.chmod(0o555)
        self.addCleanup(objects.chmod, mode)
        rc, out = self.sync()
        self.assertEqual("v1", self.at())
        self.assertNotEqual(0, rc, out)
        self.assertIn("cannot write", out)
        self.assertNotIn("safe.directory", out,
                         "marking it safe would only move the failure to the fetch")

    def test_edits_in_a_checkout_with_nothing_to_move_do_not_fail_the_run(self):
        for branch in ("v2", "main"):
            with self.subTest(deployed_on=branch):
                self.git("checkout", "-q", "-f", branch, cwd=self.repo)
                (self.repo / "app.py").write_text("work in progress\n", encoding="utf-8")
                rc, out = self.sync()
                self.assertEqual(0, rc, out)
                self.assertIn("1 locally edited file(s) left alone", out)
                self.assertEqual("work in progress\n",
                                 (self.repo / "app.py").read_text(encoding="utf-8"))

    def test_edits_in_the_way_of_a_move_still_fail_the_run(self):
        (self.repo / "app.py").write_text("work in progress\n", encoding="utf-8")
        rc, out = self.sync()
        self.assertNotEqual(0, rc, out)
        self.assertIn("(dirty)", out)
        self.assertIn("app.py", out)
        self.assertEqual("v1", self.at().replace("-dirty", ""))
        self.assertEqual("work in progress\n",
                         (self.repo / "app.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
