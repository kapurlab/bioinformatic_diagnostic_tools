#!/usr/bin/env python3
"""On a site deployment the update banner offers only what `bdtools sync` delivers.

The Ames HPC, 2026-12-01. vsnp_gui v0.4.167.1 and v0.4.167.2 were tagged and
pushed; the umbrella's tools.yml still pinned v0.4.167. The banner compared the
INSTALLED checkout with the NEWEST TAG and said "vSNP3 v0.4.167 → v0.4.167.2".
On a site the Deploy button runs `bdtools sync all`, and sync moves a checkout to
its tools.yml pin — never past it. So sync said "already at the pin (v0.4.167)",
the check ran again, and the same offer came straight back. Forever.

The rule now, for a site checkout: offer it only when sync would move it
(checkout off its pin, or a branch deploy behind origin). A tag past the pin is
reported as information — no button, no count. `bdtools update` (a managed
personal checkout) does move to the newest tag, so that side is unchanged.

The round-trip tests run the real bin/sync.sh between two checks: whatever the
banner offers, one Deploy must make it go away.
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SYNC = ROOT / "bin/sync.sh"
sys.path.insert(0, str(ROOT / "bin/lib"))
NODE = shutil.which("node")

GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

MANIFEST = """\
suite_version: "0.0.0"
tools:
  - name: vsnp_gui
    repo: {repo}
    version: {pin}
    updates: install
"""


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True,
                          capture_output=True, text=True, env=GIT_ENV)


class SiteRepo(unittest.TestCase):
    """An origin with the Ames tags, and a site tools dir holding its clone."""

    TAGS = ("v0.4.166", "v0.4.167", "v0.4.167.1", "v0.4.167.2")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.origin = base / "origin"
        self.origin.mkdir()
        git("init", "-q", "-b", "main", cwd=self.origin)
        for tag in self.TAGS:
            self.commit_on_origin(tag)
            git("tag", "-a", tag, "-m", tag, cwd=self.origin)
        self.tools = base / "tools"
        self.tools.mkdir()
        self.repo = self.tools / "vsnp_gui"
        git("clone", "-q", str(self.origin), str(self.repo), cwd=base)
        self.home = base / "bdhome"   # the managed path, which this tools dir is not
        self.manifest = base / "tools.yml"
        env = {k: v for k, v in os.environ.items() if not k.startswith("BDTOOLS_")}
        env.update(BDTOOLS_TOOLSDIR=str(self.tools), BDTOOLS_HOME=str(self.home))
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sc = _load("bdtools_suite_common_syncpin", ROOT / "bin/lib/suite_common.py")

    def commit_on_origin(self, subject):
        (self.origin / "app.py").write_text(subject + "\n", encoding="utf-8")
        git("add", "-A", cwd=self.origin)
        git("commit", "-q", "-m", subject, cwd=self.origin)

    def detach_at(self, ref):
        git("checkout", "-q", "--detach", ref, cwd=self.repo)

    def describe(self):
        return git("describe", "--tags", "--always", cwd=self.repo).stdout.strip()

    def newest_tag(self):
        """check-updates.sh:latest_tag — `sort -V | tail -1` over the remote's tags."""
        out = git("ls-remote", "--tags", "--refs", str(self.origin), cwd=self.repo).stdout
        tags = [l.rsplit("/", 1)[-1] for l in out.splitlines()]
        return max(tags, key=self.sc.version_key)

    def check(self, pin, latest=None):
        """One check-updates line for vsnp_gui, parsed the way the dashboard parses it."""
        latest = latest or self.newest_tag()
        line = (f"vsnp_gui               pinned={pin:<14} installed={self.describe():<16} "
                f"latest={latest:<12} ↑ {latest} available")
        return self.sc._parse_update_line(line)

    def sync(self, pin):
        self.manifest.write_text(MANIFEST.format(repo=self.origin, pin=pin), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("BDTOOLS_")}
        env.update(GIT_ENV)
        env["BDTOOLS_HOME"] = str(self.home)
        env["BDTOOLS_MANIFEST"] = str(self.manifest)
        r = subprocess.run(["bash", str(SYNC), "vsnp_gui", "--toolsdir", str(self.tools)],
                           capture_output=True, text=True, env=env, cwd=str(ROOT))
        return r.returncode, r.stdout + r.stderr


class SitePinDeploy(SiteRepo):
    """A detached site checkout: sync moves it to the tools.yml pin."""

    def test_it_is_a_site_checkout(self):
        self.assertEqual("site", self.sc.tool_source_kind("vsnp_gui"))

    def test_at_the_pin_with_a_newer_tag_is_information_not_an_update(self):
        """The Ames state exactly: installed == pin < newest tag."""
        self.detach_at("v0.4.167")
        rec = self.check(pin="v0.4.167")
        self.assertEqual("v0.4.167.2", rec["latest"], "the newest tag is still known")
        self.assertFalse(rec["update_available"],
                         "offered an update that `bdtools sync` cannot deliver")
        self.assertFalse(rec["newer_exists"])
        self.assertEqual("v0.4.167.2", rec["unpinned"],
                         "the release past the pin must still be reported")
        self.assertFalse(rec["report_only"],
                         "report-only sends the user to `bdtools update`, which refuses site trees")

    def test_behind_the_pin_is_offered_and_targets_the_pin(self):
        self.detach_at("v0.4.166")
        rec = self.check(pin="v0.4.167")
        self.assertTrue(rec["update_available"])
        self.assertEqual("v0.4.167", rec["target"], "the move goes to the pin, not the newest tag")
        self.assertFalse(rec["back_to_pin"])
        self.assertEqual("v0.4.167.2", rec["unpinned"])

    def test_on_the_newest_pin_there_is_nothing_to_say(self):
        self.detach_at("v0.4.167.2")
        rec = self.check(pin="v0.4.167.2")
        self.assertFalse(rec["update_available"])
        self.assertEqual("", rec["unpinned"])

    def test_four_part_tags_compare_as_versions(self):
        """v0.4.167.10 is newer than v0.4.167.9; as strings it is older."""
        key = self.sc.version_key
        self.assertGreater(key("v0.4.167.10"), key("v0.4.167.9"))
        self.assertGreater(key("v0.4.167.2"), key("v0.4.167"))
        self.assertGreater(key("v0.4.168"), key("v0.4.167.2"))
        self.assertIsNone(key("main"))
        self.detach_at("v0.4.167.2")
        rec = self.check(pin="v0.4.167.2", latest="v0.4.167.10")
        self.assertEqual("v0.4.167.10", rec["unpinned"])
        rec = self.check(pin="v0.4.167.10", latest="v0.4.167.9")
        self.assertEqual("", rec["unpinned"], "a string compare would call .9 newer than .10")

    def test_ahead_of_the_pin_says_the_move_goes_back(self):
        """sync would move it back to the pin; the banner must not call that an upgrade."""
        self.detach_at("v0.4.167.2")
        rec = self.check(pin="v0.4.167")
        self.assertTrue(rec["update_available"])
        self.assertTrue(rec["back_to_pin"])
        self.assertEqual("v0.4.167", rec["target"])

    def test_a_pin_whose_tag_is_not_fetched_yet_is_offered(self):
        """A bdtools pull moved the pin to a tag this checkout has never fetched."""
        self.detach_at("v0.4.167.2")
        self.commit_on_origin("v0.4.168")
        git("tag", "-a", "v0.4.168", "-m", "v0.4.168", cwd=self.origin)
        rec = self.check(pin="v0.4.168")
        self.assertTrue(rec["update_available"])
        self.assertFalse(rec["back_to_pin"])

    def test_two_tags_on_one_commit_do_not_loop(self):
        """describe names one tag; the pin may name the other. Same commit, no move."""
        self.detach_at("v0.4.167.2")
        git("tag", "v0.4.167.3", "v0.4.167.2^{commit}", cwd=self.origin)
        git("fetch", "-q", "--tags", "origin", cwd=self.repo)
        rec = self.check(pin="v0.4.167.3", latest="v0.4.167.3")
        self.assertFalse(rec["update_available"])

    def test_a_blind_check_offers_nothing(self):
        """latest=? — no network. sync's own fetch would fail before it moved anything."""
        self.detach_at("v0.4.166")
        rec = self.check(pin="v0.4.167", latest="?")
        self.assertFalse(rec["update_available"])
        self.assertTrue(rec["check_failed"])
        self.assertEqual("", rec["unpinned"])

    # --- the loop itself: whatever is offered, one Deploy clears it -------
    def test_the_ames_state_deploys_nothing_and_is_not_offered_again(self):
        self.detach_at("v0.4.167")
        rc, out = self.sync(pin="v0.4.167")
        self.assertEqual(0, rc, out)
        self.assertIn("already at the pin", out)
        self.assertFalse(self.check(pin="v0.4.167")["update_available"],
                         "sync just said there is nothing to do; the banner must agree")

    def test_one_deploy_clears_what_was_offered(self):
        for start, pin in (("v0.4.166", "v0.4.167"), ("v0.4.167.2", "v0.4.167"),
                           ("v0.4.167", "v0.4.167.1")):
            with self.subTest(start=start, pin=pin):
                self.detach_at(start)
                self.assertTrue(self.check(pin=pin)["update_available"])
                rc, out = self.sync(pin=pin)
                self.assertEqual(0, rc, out)
                self.assertFalse(self.check(pin=pin)["update_available"],
                                 f"still offered after a successful sync:\n{out}")


class SiteBranchDeploy(SiteRepo):
    """A site checkout on a branch: sync fast-forwards it and ignores the pin."""

    def test_at_origins_tip_is_not_offered_whatever_the_pin_says(self):
        rec = self.check(pin="v0.4.166")
        self.assertFalse(rec["update_available"],
                         "sync would say 'already current on main'")
        self.assertEqual("", rec["unpinned"], "a branch deploy does not wait on the pin")

    def test_behind_origin_is_offered_and_one_deploy_clears_it(self):
        self.commit_on_origin("after v0.4.167.2")
        rec = self.check(pin="v0.4.167")
        self.assertTrue(rec["update_available"])
        self.assertEqual("newest on main", rec["target"])
        rc, out = self.sync(pin="v0.4.167")
        self.assertEqual(0, rc, out)
        self.assertFalse(self.check(pin="v0.4.167")["update_available"], out)

    def test_ahead_of_origin_is_not_offered(self):
        """sync refuses a branch with local commits; offering it would loop."""
        (self.repo / "app.py").write_text("local\n", encoding="utf-8")
        git("commit", "-q", "-am", "local", cwd=self.repo)
        self.assertFalse(self.check(pin="v0.4.167")["update_available"])


class ManagedModeUnchanged(unittest.TestCase):
    """`bdtools update` moves a managed checkout to the newest tag, so there the
    newest tag IS what the button delivers."""

    def setUp(self):
        self.sc = _load("bdtools_suite_common_managed", ROOT / "bin/lib/suite_common.py")
        self.sc.tool_source_kind = lambda name: "managed"
        self.sc.site_sync_plan = lambda *a: self.fail("managed mode must not consult sync")

    def test_installed_behind_the_newest_tag_is_offered(self):
        rec = self.sc._parse_update_line(
            "vsnp_gui pinned=v0.4.167 installed=v0.4.167 latest=v0.4.167.2 ↑ v0.4.167.2 available")
        self.assertTrue(rec["update_available"])
        self.assertEqual("v0.4.167.2", rec["latest"])
        self.assertNotIn("unpinned", rec)
        self.assertNotIn("target", rec)

    def test_installed_at_the_newest_tag_is_not(self):
        rec = self.sc._parse_update_line(
            "vsnp_gui pinned=v0.4.167 installed=v0.4.167.2 latest=v0.4.167.2 up to date")
        self.assertFalse(rec["update_available"])


@unittest.skipUnless(NODE, "node is required to render the update banner")
class BannerRendersTheUnpinnedRelease(unittest.TestCase):
    """The page side: information has no button and no count."""

    def render(self, payload):
        page = _load("bdtools_dashboard_syncpin", ROOT / "bin/dashboard.py").PAGE
        main = re.findall(r"<script>(.*?)</script>", page, re.S)[-1]
        body = main[main.index("function renderUpdates"):
                    main.index("// Poll the cached result")]
        harness = (
            "function esc(s){return String(s).replace(/[&<>]/g,"
            "c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}\n"
            "const _els={};\n"
            "const _get=id=>(_els[id]=_els[id]||"
            "{className:'',innerHTML:'',textContent:'',style:{}});\n"
            "document={getElementById:_get};\n"
            "const _el=_get('updates');\n"
            "function setKeptPanel(h){_get('keptPanelHost').innerHTML=h||'';}\n"
            "const releaseInfo={};\n"
            "let canUpdate=true;\nlet canControlG=false;\nlet updateModeG='update';\n"
            "let suiteDir='/srv/tools/bioinformatic_diagnostic_tools';\n"
            + body + f"\nrenderUpdates({payload});\n"
            "console.log(_el.innerHTML||_el.textContent);\n"
            "console.log('@@REL@@'+JSON.stringify(releaseInfo));\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(harness)
            path = fh.name
        proc = subprocess.run([NODE, path], capture_output=True, text=True, timeout=60)
        Path(path).unlink(missing_ok=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    AT_PIN = ("{name:'vsnp_gui',label:'vSNP3',kind:'tool',installed:'v0.4.167',"
              "latest:'v0.4.167.2',target:'v0.4.167',update_available:false,"
              "newer_exists:false,report_only:false,unpinned:'v0.4.167.2'}")
    BEHIND = ("{name:'irma_gui',label:'IRMA',kind:'tool',installed:'v0.3.16',"
              "latest:'v0.3.18',target:'v0.3.17',update_available:true,"
              "newer_exists:true,report_only:false,unpinned:'v0.3.18'}")

    def test_installed_equals_pin_below_newest_tag_has_no_button(self):
        out = self.render(f"{{checked:true,update_mode:'sync',items:[{self.AT_PIN}]}}")
        self.assertIn("Up to date", out)
        self.assertNotIn("Deploy tool updates", out)
        self.assertNotIn("<button", out)
        self.assertIn("vSNP3 v0.4.167.2 is released but not pinned yet. "
                      "It arrives when bdtools is updated.", out)
        self.assertNotIn("not offered", out, "this is not the report-only panel")

    def test_installed_below_pin_has_the_button_and_counts_only_it(self):
        out = self.render(
            f"{{checked:true,update_mode:'sync',items:[{self.BEHIND},{self.AT_PIN}]}}")
        self.assertIn("Deploy tool updates (1)", out, "the unpinned release must not be counted")
        self.assertIn("Updates available (1)", out)
        self.assertIn("v0.3.16 → <b>v0.3.17</b>", out, "the arrow names where sync moves it")
        self.assertNotIn("→ <b>v0.4.167.2</b>", out)
        self.assertIn("vSNP3 v0.4.167.2 is released but not pinned yet.", out)
        self.assertIn("IRMA v0.3.18 is released but not pinned yet.", out)

    def test_a_move_back_to_the_pin_says_so(self):
        back = ("{name:'vsnp_gui',label:'vSNP3',kind:'tool',installed:'v0.4.167.2',"
                "latest:'v0.4.167.2',target:'v0.4.167',update_available:true,"
                "back_to_pin:true,report_only:false,unpinned:''}")
        out = self.render(f"{{checked:true,update_mode:'sync',items:[{back}]}}")
        self.assertIn("v0.4.167.2 → <b>v0.4.167</b> (back to the tools.yml pin)", out)

    def test_the_card_names_the_unpinned_release_without_report_only_advice(self):
        out = self.render(f"{{checked:true,update_mode:'sync',items:[{self.AT_PIN}]}}")
        rel = out.split("@@REL@@", 1)[1].strip()
        page = _load("bdtools_dashboard_syncpin_card", ROOT / "bin/dashboard.py").PAGE
        main = re.findall(r"<script>(.*?)</script>", page, re.S)[-1]
        body = main[main.index("const releaseInfo"):
                    main.index("// tool -> launch-time warning")]
        harness = (
            "function esc(s){return String(s).replace(/[&<>\"]/g,"
            "c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c]));}\n"
            + body + f"\nObject.assign(releaseInfo, {rel});\n"
            "console.log(versionBlock({name:'vsnp_gui',installed:true,"
            "version:'v0.4.167',packages:[]}));\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(harness)
            path = fh.name
        proc = subprocess.run([NODE, path], capture_output=True, text=True, timeout=60)
        Path(path).unlink(missing_ok=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        card = proc.stdout
        self.assertIn("v0.4.167.2 not pinned yet", card)
        self.assertIn("It arrives when bdtools is updated.", card)
        self.assertNotIn("allow-report-only", card)
        self.assertNotIn("available", card)

    def test_managed_mode_renders_as_before(self):
        tool = ("{name:'vsnp_gui',label:'vSNP3',kind:'tool',installed:'v0.4.167',"
                "latest:'v0.4.167.2',update_available:true,newer_exists:true,report_only:false}")
        out = self.render(f"{{checked:true,update_mode:'update',items:[{tool}]}}")
        self.assertIn("Install tool updates (1)", out)
        self.assertIn("v0.4.167 → <b>v0.4.167.2</b>", out)
        self.assertNotIn("not pinned yet", out)


if __name__ == "__main__":
    unittest.main()
