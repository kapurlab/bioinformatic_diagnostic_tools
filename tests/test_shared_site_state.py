#!/usr/bin/env python3
"""Every account on a shared install sees the same state.

2026-12-11, Ames HPC: a second user's dashboard offered him "IRMA 1.3.5 ->
1.5.1" and "Kraken ID / Parse is missing fastp, flye, minimap2", which Tod's
dashboard had stopped offering after Tod tried both, and his cards showed no
GUI release at all ("v0.4.170" was missing). Two causes, both per account:

  * what an update attempt learned about a shared env (a version it cannot
    take, packages it cannot add) was recorded in the home folder of whoever
    ran it, so only that account's dashboard knew;
  * git refuses to read a repository another account owns, so `git describe`
    failed for everyone but the checkouts' owners.

Here a second account is simulated with a second BDTOOLS_HOME (and, for the
read side, an env it cannot write), and a foreign-owned checkout with git's own
test switch GIT_TEST_ASSUME_DIFFERENT_OWNER.
"""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin/lib"))

import env_records  # noqa: E402
import env_spec  # noqa: E402
import packages as PKG  # noqa: E402


def load_suite_common():
    spec = importlib.util.spec_from_file_location(
        "sc_shared_state", ROOT / "bin/lib/suite_common.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_env(root, pkgs):
    env = Path(root) / "env"
    meta = env / "conda-meta"
    meta.mkdir(parents=True)
    for name, version in pkgs:
        (meta / f"{name}-{version}-h0_0.json").write_text("{}")
    os.chmod(meta, 0o755)
    return str(env)


class HeldPackagesAreSharedThroughTheEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = make_env(self.tmp.name, [("irma", "1.4.0")])
        self.tod = os.path.join(self.tmp.name, "tod")
        self.garrett = os.path.join(self.tmp.name, "garrett")

    def report_as(self, home, can_write):
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": home}), \
             mock.patch.object(PKG, "env_dir_for", return_value=self.env), \
             mock.patch.object(PKG, "latest_version", return_value="1.5.1"), \
             mock.patch.object(PKG, "_save_cache", lambda cache: None), \
             mock.patch.object(PKG.env_records, "writable", return_value=can_write):
            return next(r for r in PKG.report(["irma_gui"], use_network=True)
                        if r["package"] == "irma")

    def test_a_version_tried_by_one_account_is_held_for_every_account(self):
        # Before: Tod's record went to <tod>/cache, and Garrett was offered 1.5.1.
        before = self.report_as(self.garrett, can_write=False)
        self.assertTrue(before["update_available"])
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.tod}), \
             mock.patch.object(PKG, "env_dir_for", return_value=self.env):
            PKG.record_unsatisfiable("irma_gui", "irma", "1.5.1", "nothing provides perl 5.32")
        self.assertFalse(os.path.exists(os.path.join(self.tod, "cache", "unsatisfiable.json")),
                         "a record about a shared env must not land in one account's home")
        tod = self.report_as(self.tod, can_write=True)
        garrett = self.report_as(self.garrett, can_write=False)
        for who, rec in (("tod", tod), ("garrett", garrett)):
            self.assertTrue(rec["held"], who)
            self.assertFalse(rec["update_available"], who)
            self.assertIn("perl 5.32", rec["held_reason"], who)

    def test_the_record_is_as_readable_as_the_env_itself(self):
        old = os.umask(0o077)   # a strict umask must not hide it from others
        try:
            with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.tod}), \
                 mock.patch.object(PKG, "env_dir_for", return_value=self.env):
                PKG.record_unsatisfiable("irma_gui", "irma", "1.5.1", "x")
        finally:
            os.umask(old)
        f = Path(self.env) / ".bdtools" / "unsatisfiable.json"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(f.parent.stat().st_mode), 0o755)

    def test_an_older_per_user_record_moves_into_the_env_for_its_writer(self):
        # Tod's existing record, written before this change, in his own home.
        cache = Path(self.tod) / "cache"
        cache.mkdir(parents=True)
        (cache / "unsatisfiable.json").write_text(json.dumps({PKG._platform_key(): {
            "irma_gui/irma": {"version": "1.5.1", "reason": "legacy",
                              "pins": PKG.pins_for("irma_gui")}}}))
        tod = self.report_as(self.tod, can_write=True)
        self.assertTrue(tod["held"])
        shared = json.loads((Path(self.env) / ".bdtools" / "unsatisfiable.json").read_text())
        self.assertEqual(shared["irma_gui/irma"]["reason"], "legacy")
        # Moved, not copied: the next pass has nothing left to look up.
        left = json.loads((cache / "unsatisfiable.json").read_text())
        self.assertEqual(left[PKG._platform_key()], {})
        self.assertTrue(self.report_as(self.garrett, can_write=False)["held"])

    def test_an_account_that_cannot_write_the_env_still_reads_its_own_answer(self):
        # Ames HPC, 2026-12-15: an account that cannot write the env has its
        # answer saved in its home folder. Ignoring it there meant it was never
        # read, and the same offer came back after every try.
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.garrett}), \
             mock.patch.object(PKG, "env_dir_for", return_value=self.env), \
             mock.patch.object(PKG.env_records, "writable", return_value=False):
            PKG.record_unsatisfiable("irma_gui", "irma", "1.5.1", "his own solve")
        self.assertTrue(os.path.exists(os.path.join(self.garrett, "cache", "unsatisfiable.json")))
        garrett = self.report_as(self.garrett, can_write=False)
        self.assertTrue(garrett["held"])
        self.assertFalse(garrett["update_available"])
        self.assertIn("his own solve", garrett["held_reason"])
        # It stays his: nothing is written into an env he cannot write.
        self.assertFalse((Path(self.env) / ".bdtools").exists())

    def test_a_legacy_record_only_moves_into_the_env_its_tool_runs_from(self):
        cache = Path(self.tod) / "cache"
        cache.mkdir(parents=True)
        (cache / "unsatisfiable.json").write_text(json.dumps({PKG._platform_key(): {
            "vsnp_gui/vsnp3": {"version": "3.40", "reason": "other env"}}}))
        other_env = make_env(os.path.join(self.tmp.name, "vsnp"), [("vsnp3", "3.37")])
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.tod}), \
             mock.patch.object(PKG, "env_dir_for",
                               lambda tool: other_env if tool == "vsnp_gui" else self.env):
            self.assertEqual(PKG.unsatisfiable_here(self.env), {})
            self.assertIn("vsnp_gui/vsnp3", PKG.unsatisfiable_here(other_env))
        self.assertFalse((Path(self.env) / ".bdtools").exists())


class EnvCompletionRefusalsAreSharedThroughTheEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = make_env(self.tmp.name, [("kraken2", "2.17.2")])
        self.tod = os.path.join(self.tmp.name, "tod")
        self.garrett = os.path.join(self.tmp.name, "garrett")
        self.missing = ["fastp", "flye", "minimap2"]

    def test_a_refusal_recorded_by_one_account_holds_for_every_account(self):
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.tod}):
            env_spec.record_blocked("kraken_id_parse_gui", self.missing, "cannot be added",
                                    env_dir=self.env)
        self.assertFalse(os.path.exists(env_spec._blocked_path("kraken_id_parse_gui")))
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.garrett}), \
             mock.patch.object(env_records, "writable", return_value=False):
            rec = env_spec.blocked("kraken_id_parse_gui", self.missing, env_dir=self.env)
        self.assertEqual(rec["reason"], "cannot be added")
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.tod}):
            env_spec.clear_blocked("kraken_id_parse_gui", env_dir=self.env)
            self.assertIsNone(env_spec.blocked("kraken_id_parse_gui", self.missing,
                                               env_dir=self.env))
        self.assertFalse((Path(self.env) / ".bdtools" / "env-complete-blocked.json").exists())

    def test_an_older_per_user_refusal_moves_into_the_env_for_its_writer(self):
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.tod}):
            legacy = Path(env_spec._blocked_path("kraken_id_parse_gui"))
            legacy.parent.mkdir(parents=True)
            legacy.write_text(json.dumps({"missing": sorted(self.missing), "reason": "old"}))
            self.assertEqual(env_spec.blocked("kraken_id_parse_gui", self.missing,
                                              env_dir=self.env)["reason"], "old")
            self.assertFalse(legacy.exists())   # moved, not copied
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.garrett}), \
             mock.patch.object(env_records, "writable", return_value=False):
            self.assertEqual(env_spec.blocked("kraken_id_parse_gui", self.missing,
                                              env_dir=self.env)["reason"], "old")

    def test_the_banner_reads_the_refusal_from_the_env_the_tool_runs_from(self):
        sc = load_suite_common()
        drift = {"tool": "kraken_id_parse_gui", "env_dir": self.env,
                 "missing": self.missing}
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.tod}):
            env_spec.record_blocked("kraken_id_parse_gui", self.missing, "cannot be added",
                                    env_dir=self.env)
        with mock.patch.dict(os.environ, {"BDTOOLS_HOME": self.garrett}), \
             mock.patch.object(sc, "env_spec_drift", return_value=drift), \
             mock.patch.object(sc, "tool_is_updatable", return_value=True), \
             mock.patch.object(env_records, "writable", return_value=False):
            recs = sc.env_update_records(["kraken_id_parse_gui"])
        self.assertEqual(len(recs), 1)
        self.assertTrue(recs[0]["held"])
        self.assertFalse(recs[0]["update_available"])


class SharedCheckoutsAreReadableByEveryAccount(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "vsnp_gui")
        # This machine's own git config must not decide the outcome: a CI
        # runner trusts every directory (safe.directory=*, so nothing is ever
        # refused) and has no identity (so a tag cannot be made). An empty
        # global config, no system config, and an identity of our own.
        empty = os.path.join(self.tmp.name, "gitconfig")
        open(empty, "w").close()
        clean = {"GIT_CONFIG_GLOBAL": empty, "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        patcher = mock.patch.dict(os.environ, clean)
        patcher.start()
        self.addCleanup(patcher.stop)
        git = lambda *a: subprocess.run(["git", "-C", self.repo, *a], check=True,
                                        capture_output=True)
        os.makedirs(self.repo)
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "release")
        git("tag", "-a", "v0.4.170", "-m", "v0.4.170")
        self.foreign = {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}
        probe = subprocess.run(["git", "-C", self.repo, "describe", "--tags"],
                               env=dict(os.environ, **self.foreign),
                               capture_output=True, text=True)
        if probe.returncode == 0:
            self.skipTest("this git cannot simulate another account's checkout "
                          "(GIT_TEST_ASSUME_DIFFERENT_OWNER is new in 2.35.2)")

    def test_git_itself_refuses_the_foreign_checkout(self):
        # The failure this guards against, so the test below proves something.
        r = subprocess.run(["git", "-C", self.repo, "describe", "--tags"],
                           env=dict(os.environ, **self.foreign),
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("dubious ownership", r.stderr)

    def test_the_card_names_the_release_for_an_account_that_does_not_own_it(self):
        sc = load_suite_common()
        with mock.patch.dict(os.environ, self.foreign), \
             mock.patch("tool_launch.tool_dir", return_value=self.repo):
            self.assertEqual(sc.tool_checkout_version("vsnp_gui"), "v0.4.170")

    def test_an_older_git_that_ignores_command_scope_is_given_the_repository(self):
        sc = load_suite_common()
        real = subprocess.run
        calls = []

        def old_git(argv, **kw):
            calls.append(argv)
            if argv[:2] == ["git", "-C"]:   # pre-2.38: safe.directory via -c ignored
                return subprocess.CompletedProcess(
                    argv, 128, "", "fatal: detected dubious ownership in repository")
            return real(argv, **kw)

        with mock.patch.dict(os.environ, self.foreign), \
             mock.patch.object(sc.subprocess, "run", side_effect=old_git):
            r = sc.git_read(self.repo, "describe", "--tags")
        self.assertEqual(r.stdout.strip(), "v0.4.170")
        self.assertEqual(calls[1][1], "--git-dir")

    def test_the_trust_lasts_for_that_one_command_only(self):
        sc = load_suite_common()
        with mock.patch.dict(os.environ, self.foreign):
            sc.git_read(self.repo, "describe", "--tags")
            self.assertNotIn("GIT_CONFIG_COUNT", os.environ)

    def test_the_suite_check_does_not_fetch_into_a_tree_git_refuses(self):
        # The fetch writes; an account git refuses skips the suite's own check
        # instead of reporting the network as down.
        sc = load_suite_common()
        real = subprocess.run

        def refuse_fetch(argv, **kw):
            if "fetch" in argv:
                return subprocess.CompletedProcess(
                    argv, 128, "", "fatal: detected dubious ownership in repository")
            if "@{u}" in argv:
                return subprocess.CompletedProcess(argv, 0, "origin/main\n", "")
            return real(argv, **kw)

        with mock.patch.object(sc.subprocess, "run", side_effect=refuse_fetch):
            self.assertIsNone(sc.check_bdtools_update())

    def test_the_shell_side_reads_it_too(self):
        script = (f'source "{ROOT}/bin/lib/common.sh" >/dev/null 2>&1; '
                  f'git_read "{self.repo}" describe --tags')
        for shell in ("bash", "/bin/bash"):
            if not os.path.exists(shell) and shell.startswith("/"):
                continue
            r = subprocess.run([shell, "-c", script], env=dict(os.environ, **self.foreign),
                               capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), "v0.4.170", f"{shell}: {r.stderr}")



class OlderCodeIsNamed(unittest.TestCase):
    def test_the_check_reports_a_checkout_that_moved_after_the_dashboard_started(self):
        sc = load_suite_common()
        heads = iter(["aaa", "bbb"])
        with mock.patch.object(sc, "_checkout_head", lambda: next(heads)), \
             mock.patch.object(sc, "check_bdtools_update", return_value=None), \
             mock.patch.object(sc, "check_tool_updates", return_value=[]), \
             mock.patch.object(sc, "package_update_records", return_value=[]), \
             mock.patch.object(sc, "env_update_records", return_value=[]), \
             mock.patch.object(sc, "tool_update_mode", return_value="sync"):
            um = sc.UpdateManager()
            um._check()
        self.assertTrue(um.state()["code_moved"])

    def test_the_same_commit_is_not_reported(self):
        sc = load_suite_common()
        with mock.patch.object(sc, "_checkout_head", return_value="aaa"), \
             mock.patch.object(sc, "check_bdtools_update", return_value=None), \
             mock.patch.object(sc, "check_tool_updates", return_value=[]), \
             mock.patch.object(sc, "package_update_records", return_value=[]), \
             mock.patch.object(sc, "env_update_records", return_value=[]), \
             mock.patch.object(sc, "tool_update_mode", return_value="sync"):
            um = sc.UpdateManager()
            um._check()
        self.assertFalse(um.state()["code_moved"])


if __name__ == "__main__":
    unittest.main()
