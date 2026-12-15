#!/usr/bin/env python3
"""A package solve ends: on the fast solver, inside a time limit, or says it did not.

Ames HPC, 2026-12-15: the dashboard's two-package update sat on its first solve
for two hours. A .condarc asked for conda's classic solver; the script saw that,
printed how an admin could change it, and went on with the classic solver. And
the fast one is not enough by itself: ncbi-amrfinderplus 4.2.22 into
amr_plus_gui's env ran past two minutes for four of six PYTHONHASHSEED values,
while the same request with the env's other packages named took ~10 s for all
six. What is pinned here:

  * libmamba is used when the settings say classic and it loads, for this run
    only, and the log says which file asked for classic;
  * a conda without libmamba, or BDTOOLS_CONDA_SOLVER=classic, is left alone;
  * a solve past its limit is stopped with everything it started, is called a
    timeout and not a conflict, and nothing is recorded about the env;
  * the second request names what the env was built from, keeps what tools.yml
    pins, and the install repeats the request that was answered, in its order;
  * the dashboard shows how long a running update has been at it.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
SCRIPT = (ROOT / "bin/update-packages.sh").read_text(encoding="utf-8")
sys.path.insert(0, str(ROOT / "bin" / "lib"))
import env_spec  # noqa: E402
import suite_common  # noqa: E402


def _fn(name, text=SCRIPT):
    start = text.index(f"\n{name}() {{") + 1
    return text[start:text.index("\n}\n", start) + 3]


def sh(body, **env):
    e = {k: v for k, v in os.environ.items()
         if k not in ("CONDA_SOLVER", "PYTHONHASHSEED", "BDTOOLS_CONDA_SOLVER")}
    e.update({"DRY_RUN": "0", **env})
    return subprocess.run([BASH, "-c", f'set -euo pipefail\nsource "{ROOT}/bin/lib/common.sh"\n{body}'],
                          capture_output=True, text=True, env=e, timeout=60)


def script(path, text):
    Path(path).write_text(text)
    os.chmod(path, 0o755)
    return str(path)


@unittest.skipUnless(BASH, "bash is required")
class TheSolver(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def conda(self, loads=True, setting="classic"):
        agent = ("solver/$S conda-libmamba-solver/26.4.2 libmambapy/2.10.0" if loads else "solver/$S")
        return script(Path(self.tmp.name) / "conda", f'''#!/bin/sh
S="${{CONDA_SOLVER:-{setting}}}"
case "$*" in
  --version) echo "conda 26.3.2";;
  "config --show solver") echo "solver: $S";;
  "config --show-sources") printf '==> /shared/.condarc <==\\nchannels:\\n  - conda-forge\\n\\n==> /home/u/.condarc <==\\nsolver: classic\\n\\n';;
  info) echo "             user-agent : conda/26.3.2 {agent}";;
esac
''')

    def ask(self, conda, **env):
        return sh(f'conda_use_libmamba "{conda}"; say_conda "{conda}"; echo "SOLVER=${{CONDA_SOLVER:-}}"', **env)

    def test_classic_in_the_settings_is_not_used_when_libmamba_loads(self):
        out = self.ask(self.conda())
        self.assertIn("SOLVER=libmamba", out.stdout, out.stderr)
        self.assertIn("(conda 26.3.2, libmamba solver)", out.stdout)
        self.assertIn("/home/u/.condarc asks for the slow classic solver", out.stdout)
        self.assertNotIn("An admin can switch", out.stdout)

    def test_a_conda_without_libmamba_keeps_what_it_has_and_the_advice(self):
        out = self.ask(self.conda(loads=False))
        self.assertTrue(out.stdout.endswith("SOLVER=\n"), out.stdout + out.stderr)
        self.assertIn("uses the classic solver", out.stderr)

    def test_the_way_to_keep_classic(self):
        out = self.ask(self.conda(), BDTOOLS_CONDA_SOLVER="classic")
        self.assertTrue(out.stdout.endswith("SOLVER=\n"), out.stdout + out.stderr)

    def test_a_conda_on_libmamba_is_left_alone(self):
        out = self.ask(self.conda(setting="libmamba"))
        self.assertTrue(out.stdout.endswith("SOLVER=\n"), out.stdout + out.stderr)
        self.assertNotIn("classic", out.stdout + out.stderr)

    def test_every_solve_asks_first(self):
        self.assertEqual(SCRIPT.count('conda_use_libmamba "${conda}"'), 2, "update and --check-pins")
        self.assertIn('conda_use_libmamba "${conda}"', (ROOT / "bin/complete-env.sh").read_text())
        build = _fn("build", (ROOT / "bin/install-local.sh").read_text(encoding="utf-8"))
        self.assertLess(build.index("conda_use_libmamba"), build.index('-x "${DIR}/deploy/install.sh"'))


@unittest.skipUnless(BASH, "bash is required")
class TheLimit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = os.path.join(self.tmp.name, "solve.log")

    def test_a_solve_past_its_limit_is_stopped_with_its_children(self):
        pidfile = os.path.join(self.tmp.name, "child")
        spin = script(Path(self.tmp.name) / "conda",
                      f'#!/bin/sh\necho "Found conflicts! Looking for incompatible packages."\n'
                      f'sleep 300 &\necho $! > "{pidfile}"\nwait\n')
        t0 = time.time()
        out = sh(f'rc=0; SOLVE_LIMIT=1 conda_logged "{self.log}" "{spin}" install || rc=$?; '
                 f'echo "RC=$rc"; conda_failure_kind "{self.log}"; '
                 f'explain_conda_stop amr_plus_gui timeout "{self.log}" conda /env; echo "SUM=$CONDA_STOP_SUMMARY"')
        self.assertLess(time.time() - t0, 20)
        lines = out.stdout.splitlines()
        self.assertEqual(lines[:2], ["RC=124", "timeout"], out.stderr)
        self.assertRegex(lines[-1], r"^SUM=amr_plus_gui: conda was still solving after \d+s and was stopped$")
        child = int(Path(pidfile).read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    def test_a_quick_command_is_not_held_up_and_its_status_is_kept(self):
        quick = script(Path(self.tmp.name) / "conda", "#!/bin/sh\necho \"seed=$PYTHONHASHSEED\"\nexit 7\n")
        t0 = time.time()
        out = sh(f'rc=0; conda_logged "{self.log}" "{quick}" || rc=$?; echo "RC=$rc"')
        self.assertLess(time.time() - t0, 5)
        self.assertEqual(out.stdout, "RC=7\n", out.stderr)
        self.assertIn("seed=0", Path(self.log).read_text())

    def test_progress_goes_to_stderr(self):
        # _unavailable_platforms returns its answer on stdout, through conda_logged.
        body = _fn("conda_logged", (ROOT / "bin/lib/common.sh").read_text(encoding="utf-8"))
        self.assertRegex(body, r'still solving \(.*\)" >&2')


@unittest.skipUnless(BASH, "bash is required")
class TheSecondRequest(unittest.TestCase):
    """update_one_tool against a conda that only answers when `pandas` is named."""

    def run_update(self, answers=True, crashes="none", first="1", **env):
        with tempfile.TemporaryDirectory() as tmp:
            meta = Path(tmp) / "env" / "conda-meta"
            meta.mkdir(parents=True)
            for n in ("python", "pandas", "krakentools", "kraken2"):
                (meta / f"{n}-1-0.json").write_text(json.dumps({"name": n, "version": "1", "requested_spec": n}))
            (Path(tmp) / "conda_setup").mkdir()
            (Path(tmp) / "conda_setup" / "environment.yml").write_text(
                "dependencies:\n  - python=3.10\n  - pandas\n  - kraken2\n  - krakentools\n  - notinstalled\n")
            calls = Path(tmp) / "calls"
            conda = script(Path(tmp) / "conda", f'''#!/bin/sh
echo "$PYTHONHASHSEED $*" >> "{calls}"
case "$PYTHONHASHSEED" in {crashes}) kill -SEGV $$;; esac
case "$*" in *pandas*) [ {int(answers)} = 1 ] && exit 0;; esac
sleep 300
''')
            body = ("REC_SEP=$'\\037'\n" + "".join(_fn(f) for f in (
                        "_pin_env_subdir", "_want_version", "_solve_once", "_solve_in_env", "_conda_install_set", "update_one_tool"))
                    + f'''
KEEP=(); SOLVE_SPECS=(); SOLVE_SEED=0; PKG_PY=/nonexistent
records_for() {{
  printf 'kraken2\\037bioconda\\0372.17.1\\0372.17.2\\0372.17.2\\037{tmp}/env\\037\\037\\n'
  printf 'krakentools\\037bioconda\\0371.2.1\\0371.2.1\\0371.2.1\\037{tmp}/env\\037\\037\\n'; }}
require_updatable() {{ return 0; }}
tool_dir() {{ echo "{tmp}"; }}
conda_for_env() {{ echo "{conda}"; }}
conda_use_libmamba() {{ :; }}; say_conda() {{ :; }}
storage_preflight_env() {{ :; }}; env_config_save() {{ :; }}; env_config_restore() {{ :; }}
_bump_pin() {{ :; }}; ENV_ACCESS_PROBLEM=""; KT_BIN_DIR="{tmp}/bin"
TO=""; LOCAL_ONLY=0; PLATFORMS=linux-64; TARGET=kraken_id_parse_gui
FAILED=(); BLOCKED=(); REPORT_ONLY=(); CHANGED=0; ALLOW_REPORT_ONLY=0
update_one_tool kraken_id_parse_gui
echo "FAILED=${{FAILED[*]:-}} BLOCKED=${{BLOCKED[*]:-}} CHANGED=$CHANGED"
''')
            lib = Path(tmp) / "bin" / "lib"
            lib.mkdir(parents=True)
            script(Path(tmp) / "bin" / "bdtools", "#!/bin/sh\nexit 0\n")
            # The real reader, told where this tool's spec is.
            (lib / "env_spec.py").write_text(
                f"import sys\nsys.path.insert(0, {str(ROOT / 'bin' / 'lib')!r})\nimport env_spec\n"
                f"env_spec.spec_path_for = lambda t: {str(Path(tmp) / 'conda_setup' / 'environment.yml')!r}\n"
                "sys.exit(env_spec.main(sys.argv[1:]))\n")
            out = sh(body, BDTOOLS_HOME=tmp, BDTOOLS_SOLVE_FIRST_SECS=first, **env)
            return out, calls.read_text().splitlines()

    def test_it_names_the_envs_packages_and_the_install_repeats_it(self):
        out, calls = self.run_update()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("asking again with the rest of kraken_id_parse_gui's packages named", out.stdout)
        self.assertEqual(len(calls), 3, calls)
        tail = [c.split("-c bioconda ", 1)[1] for c in calls]
        self.assertEqual(tail[0], "kraken2=2.17.2", "the short request first")
        self.assertEqual(tail[1], "kraken2=2.17.2 krakentools=1.2.1 python=3.10 pandas",
                         "pinned packages stay put; nothing the env lacks is added")
        self.assertIn("--dry-run", calls[1])
        self.assertNotIn("--dry-run", calls[2])
        self.assertEqual(tail[2], tail[1], "the install repeats the answered request")
        self.assertEqual({c.split()[0] for c in calls}, {"0"}, "and its order")
        self.assertIn("CHANGED=1", out.stdout)

    def test_a_conda_that_crashes_is_asked_in_another_order(self):
        out, calls = self.run_update(crashes="0", first="8")   # time to crash in, on a slow runner
        self.assertIn("CHANGED=1", out.stdout, out.stderr)
        self.assertEqual([c.split()[0] for c in calls], ["0", "1", "0", "1", "1"],
                         "each request again after its crash; the install in the order that worked")

    def test_a_conda_that_always_crashes_is_called_that(self):
        out, calls = self.run_update(crashes="*", first="30")
        self.assertEqual(len(calls), 3, calls)
        self.assertIn("conda crashed (signal 11)", out.stdout)
        self.assertIn("BLOCKED= CHANGED=0", out.stdout, "a crash proves nothing about the env")

    def test_no_answer_to_either_is_a_stop_and_nothing_is_recorded(self):
        out, calls = self.run_update(answers=False, BDTOOLS_SOLVE_MAX_SECS="1")
        self.assertEqual(len(calls), 2, calls)
        self.assertRegex(out.stdout, r"FAILED=kraken_id_parse_gui: conda was still solving after \d+s "
                                     r"and was stopped BLOCKED= CHANGED=0")
        self.assertNotIn("cannot coexist", out.stdout + out.stderr)


class WhatTheEnvWasAskedFor(unittest.TestCase):
    def env(self, recs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        meta = Path(tmp.name) / "conda-meta"
        meta.mkdir()
        for name, rec in recs.items():
            (meta / f"{name}-1-0.json").write_text(json.dumps({"name": name, **rec}))
        return tmp.name

    def test_without_a_spec_file_conda_meta_answers(self):
        env = self.env({"vsnp3": {"requested_spec": "vsnp3=3.37"}, "blast": {"requested_spec": "blast=2.17.0"},
                        "zlib": {"requested_spec": ""}, "xz": {"requested_spec": "None"}, "tk": {},
                        "mafft": {"requested_specs": ["mafft", "mafft=7.526"]}})
        got = env_spec.asked_for("vsnp_gui", env, ["vsnp3=3.38"], spec_path="")
        self.assertEqual(sorted(got), ["blast=2.17.0", "mafft=7.526"])

    def test_an_analysis_package_is_never_asked_to_go_back(self):
        # samtools 1.24 -> 1.8 was the solver's answer on Apple silicon.
        bio = "https://conda.anaconda.org/bioconda/osx-arm64"
        env = self.env({"samtools": {"version": "1.24", "channel": bio},
                        "spades": {"version": "4.3.0", "channel": "bioconda"},
                        "blast": {"version": "2.17.0", "channel": bio},
                        "mafft": {"version": "7.526", "channel": bio},
                        "fastapi": {"version": "0.141.1", "channel": "https://conda.anaconda.org/conda-forge/noarch"}})
        spec = os.path.join(env, "environment.yml")
        Path(spec).write_text("dependencies:\n  - samtools\n  - bioconda::spades>=3.15\n  - blast >=2.12,<3\n"
                              "  - mafft=7\n  - fastapi>=0.115.0\n")
        self.assertEqual(env_spec.asked_for("x", env, spec_path=spec),
                         ["samtools>=1.24", "bioconda::spades>=4.3.0", "blast >=2.12,<3", "mafft=7",
                          "fastapi>=0.115.0"])

    def test_a_lock_files_inventory_is_not_a_request(self):
        env = self.env({"zlib": {"requested_spec": "conda-forge/linux-64::zlib==1.3.1=hb9d3cd8_2"},
                        "xz": {"requested_spec": "https://conda.anaconda.org/conda-forge/linux-64/xz-5.conda"}})
        self.assertEqual(env_spec.asked_for("x", env, spec_path=""), [])


class TheDashboardCounts(unittest.TestCase):
    def test_the_status_says_how_long(self):
        job = suite_common.UpdateManager.job_status
        m = type("M", (), {})()
        import threading
        m.lock = threading.Lock()
        base = {"running": True, "done": False, "ok": None, "target": "x", "log": []}
        m.job = dict(base)
        self.assertEqual(job(m)["elapsed"], 0, "nothing has run")
        m.job = dict(base, started=time.monotonic() - 7200)
        self.assertEqual(job(m)["elapsed"], 7200)
        m.job = dict(base, started=time.monotonic() - 9999, took=61.5)
        self.assertEqual(job(m)["elapsed"], 61, "stops when the run does")

    def test_the_panel_shows_it(self):
        page = (ROOT / "bin/dashboard.py").read_text(encoding="utf-8")
        self.assertIn('id="uclock"', page)
        self.assertIn("setInterval(runTick,1000)", page)


if __name__ == "__main__":
    unittest.main()
