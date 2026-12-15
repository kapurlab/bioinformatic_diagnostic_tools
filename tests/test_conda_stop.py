#!/usr/bin/env python3
"""A failed solve is a conflict only when conda actually solved.

On SciComp (2026-12-08) `bdtools update-packages vsnp_gui` said sra-tools 3.4.1,
mafft and blast "cannot coexist in the existing env … a property of the env, not
a failed download", sent the user to rebuild the env, and recorded all three so
they were never offered again. Conda had solved nothing: a line in the user's own
~/.condarc, `pinned_packages: [sra-tools=3.0.10]`, stopped it first. What is
pinned here:

  * conda's log is read for what actually stopped it: a settings pin, package
    lists it could not download, a real conflict, a build that does not exist;
  * a settings pin is named with the file it is set in and the command that
    removes it, and nothing is recorded;
  * only a conflict or a missing build is recorded as "cannot be installed here";
  * records written by the old behaviour no longer hold a package;
  * complete-env, which reads the same kind of log, behaves the same.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
SCRIPT = (ROOT / "bin/update-packages.sh").read_text(encoding="utf-8")
sys.path.insert(0, str(ROOT / "bin" / "lib"))
import packages as PKG  # noqa: E402

# The SciComp solve log, as conda 25.7.0 (libmamba) wrote it.
PIN_LOG = """\
2 channel Terms of Service accepted
Retrieving notices: done
Channels:
 - conda-forge
 - bioconda
 - defaults
Platform: linux-64
Collecting package metadata (repodata.json): failed

SpecsConfigurationConflictError: Requested specs conflict with configured specs.
  requested specs:
    - blast=2.17.0
    - mafft=7.526
    - sra-tools=3.4.1
  pinned specs:
    - sra-tools=3.0.10
Use 'conda config --show-sources' to look for 'pinned_specs' and 'track_features'
configuration parameters.  Pinned specs may also be defined in the file
/software/public/apps/bdtools/scicomp/tools/vsnp_gui/env/conda-meta/pinned.
"""

FETCH_LOG = """\
Channels:
 - conda-forge
 - bioconda
Platform: linux-64
Collecting package metadata (repodata.json): failed

CondaHTTPError: HTTP 000 CONNECTION FAILED for url <https://conda.anaconda.org/conda-forge/linux-64/repodata.json>
Elapsed: -

An HTTP error occurred when trying to retrieve this URL.
"""

TOS_LOG = """\
Collecting package metadata (repodata.json): failed

CondaToSNonInteractiveError: Terms of Service have not been accepted for the following channels. Please accept or remove them before proceeding:
    - https://repo.anaconda.com/pkgs/main
"""

CONFLICT_LOG = """\
Collecting package metadata (repodata.json): done
Solving environment: failed

LibMambaUnsatisfiableError: Encountered problems while solving:
  - package blast-2.17.0-h66d330f_0 requires libcurl >=8.10.1, but none of the providers can be installed

Could not solve for environment specs
"""

CLASSIC_CONFLICT_LOG = """\
Solving environment: failed

UnsatisfiableError: The following specifications were found
to be incompatible with each other:
"""

UNAVAILABLE_LOG = """\
Collecting package metadata (repodata.json): done

PackagesNotFoundError: The following packages are not available from current channels:

  - mlst=9.9
"""


def sh(body, **env):
    e = {**os.environ, "DRY_RUN": "0", **env}
    return subprocess.run(
        [BASH, "-c", f'set -euo pipefail\nsource "{ROOT}/bin/lib/common.sh"\n{body}'],
        capture_output=True, text=True, env=e)


def _fn(name, text=SCRIPT):
    start = text.index(f"\n{name}() {{") + 1
    return text[start:text.index("\n}\n", start) + 3]


@unittest.skipUnless(BASH, "bash is required")
class ReadingTheLog(unittest.TestCase):
    def logfile(self, tmp, text, name="solve.log"):
        p = Path(tmp) / name
        p.write_text(text)
        return p

    def test_each_kind_of_stop_is_told_apart(self):
        cases = {"pin": PIN_LOG, "fetch": FETCH_LOG, "fetch ": TOS_LOG,
                 "conflict": CONFLICT_LOG, "conflict ": CLASSIC_CONFLICT_LOG,
                 "unavailable": UNAVAILABLE_LOG, "other": ""}
        with tempfile.TemporaryDirectory() as tmp:
            for want, text in cases.items():
                f = self.logfile(tmp, text)
                out = sh(f'conda_failure_kind "{f}"')
                self.assertEqual(out.stdout.strip(), want.strip(), (want, out.stderr))

    def test_the_headline_is_condas_error_not_its_progress_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = self.logfile(tmp, FETCH_LOG)
            out = sh(f'_solve_headline "{f}"')
            self.assertTrue(out.stdout.startswith("CondaHTTPError: HTTP 000"), out.stdout)
            f = self.logfile(tmp, CONFLICT_LOG)
            out = sh(f'_solve_headline "{f}"')
            self.assertIn("requires libcurl >=8.10.1", out.stdout)

    def test_an_unnamed_stop_still_quotes_what_conda_said(self):
        # Ames, 2026-12-11: "conda stopped before solving" with nothing after
        # it, run after run. mamba's own lines carry no "Error:".
        mamba = ("Collecting package metadata: ...working... done\n"
                 "critical libmamba   Could not open lockfile '/shared/pkgs/cache/cache.lock'\n")
        odd = "Collecting package metadata: done\nKilled\n\n"
        with tempfile.TemporaryDirectory() as tmp:
            for text, want in ((mamba, "critical libmamba Could not open lockfile"),
                               (odd, "Killed"),
                               (FETCH_LOG, "CondaHTTPError: HTTP 000")):
                f = self.logfile(tmp, text)
                out = sh(f'conda_stop_line "{f}"')
                self.assertTrue(out.stdout.startswith(want), (want, out.stdout, out.stderr))
            f = self.logfile(tmp, mamba)
            out = sh(f'explain_conda_stop irma_gui other "{f}" conda /env; '
                     'printf "\nSUMMARY=%s" "$CONDA_STOP_SUMMARY"')
            self.assertIn("SUMMARY=irma_gui: conda stopped before solving — critical libmamba Could not open lockfile",
                          out.stdout + out.stderr)

    def test_a_conda_that_dies_without_a_word_still_leaves_a_reason(self):
        # Ames, 2026-12-15: the summary still read "conda stopped before
        # solving" with nothing after it, so the log itself was empty. A
        # process the kernel kills for memory prints nothing; its exit status
        # is the only witness, and the log now keeps it.
        with tempfile.TemporaryDirectory() as tmp:
            killed = Path(tmp) / "conda-killed"
            killed.write_text("#!/bin/sh\nkill -9 $$\n")
            silent = Path(tmp) / "conda-silent"
            silent.write_text("#!/bin/sh\nexit 3\n")
            talker = Path(tmp) / "conda-ok"
            talker.write_text("#!/bin/sh\necho solved\n")
            for f in (killed, silent, talker):
                f.chmod(0o755)
            log = Path(tmp) / "solve.log"

            out = sh(f'rc=0; conda_logged "{log}" "{killed}" install || rc=$?; '
                     f'echo "RC=$rc"; conda_failure_kind "{log}"; conda_stop_line "{log}"',
                     SLURM_MEM_PER_NODE="8192")
            self.assertIn("RC=137", out.stdout, out.stderr)
            lines = out.stdout.splitlines()
            self.assertEqual(lines[1], "other", "a kill proves nothing about the env")
            self.assertIn("killed (signal 9)", lines[2])
            self.assertIn("ran out of memory; this session may use 8 GB", lines[2])

            out = sh(f'explain_conda_stop irma_gui other "{log}" conda /env; '
                     'printf "\\nSUMMARY=%s" "$CONDA_STOP_SUMMARY"')
            self.assertIn("SUMMARY=irma_gui: conda stopped before solving — bdtools: conda was killed",
                          out.stdout + out.stderr)

            out = sh(f'rc=0; conda_logged "{log}" "{silent}" install || rc=$?; '
                     f'echo "RC=$rc"; conda_stop_line "{log}"')
            self.assertIn("RC=3", out.stdout)
            self.assertIn("conda ended with exit code 3", out.stdout)

            out = sh(f'conda_logged "{log}" "{talker}" install && cat "{log}"')
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.strip(), "solved", "a success is left as conda wrote it")

    def test_a_conda_this_account_may_not_run_says_so_and_how_to_repair_it(self):
        # Ames HPC, 2026-12-15: "conda ended with exit code 126", run after run.
        with tempfile.TemporaryDirectory() as tmp:
            conda = Path(tmp) / "conda"
            conda.write_text("#!/bin/sh\necho hi\n")
            conda.chmod(0o644)
            log = Path(tmp) / "solve.log"
            out = sh(f'rc=0; conda_logged "{log}" "{conda}" install || rc=$?; '
                     f'echo "RC=$rc"; conda_failure_kind "{log}"; conda_stop_line "{log}"')
            lines = out.stdout.splitlines()
            self.assertNotEqual(lines[0], "RC=0", out.stderr)
            self.assertEqual(lines[1], "other", "a refused conda proves nothing about the env")
            self.assertIn("this account may not run conda", lines[2])
            self.assertIn("bin/bdtools access conda --fix", lines[2])
            self.assertIn("Permission denied", lines[2], "the shell's own words are kept")

    def test_update_packages_runs_its_solves_through_conda_logged(self):
        for fn in ("_solve_once", "_unavailable_platforms", "check_pins"):
            body = _fn(fn)
            self.assertIn("conda_logged", body, fn)
            self.assertNotIn('> "${solvelog}" 2>&1', body, fn)

    def test_the_blocking_pin_is_read_from_the_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = self.logfile(tmp, PIN_LOG)
            out = sh(f'conda_conflicting_pins "{f}"')
            self.assertEqual(out.stdout.splitlines(), ["sra-tools=3.0.10"], out.stderr)

    def test_the_pin_is_traced_to_the_file_that_sets_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            conda = Path(tmp) / "conda"
            sources = Path(tmp) / "sources"
            conda.write_text(f'#!/bin/sh\n[ "$1" = config ] && cat "{sources}"\nexit 0\n')
            conda.chmod(0o755)
            env = Path(tmp) / "env"
            (env / "conda-meta").mkdir(parents=True)
            sources.write_text(
                "==> /cm/shared/apps/anaconda3/.condarc <==\nchannels:\n  - defaults\n\n"
                "==> /home/u/.condarc <==\nchangeps1: False\npinned_packages:\n"
                "  - sra-tools=3.0.10\nchannels:\n  - conda-forge\n\n"
                "==> envvars <==\nallow_softlinks: False\n")
            src = lambda: sh(f'conda_pin_source "{conda}" "{env}" sra-tools=3.0.10').stdout
            self.assertEqual(src(), "/home/u/.condarc")
            # A list item of another key is not a pin.
            sources.write_text("==> /home/u/.condarc <==\nchannels:\n  - sra-tools\n")
            self.assertEqual(src(), "")
            sources.write_text("==> envvars <==\npinned_packages:\n  - sra-tools=3.0.10\n")
            self.assertEqual(src(), "envvars")
            # The env's own pin file is checked first.
            (env / "conda-meta" / "pinned").write_text("sra-tools 3.0.10\n")
            self.assertEqual(src(), f"{env}/conda-meta/pinned")


@unittest.skipUnless(BASH, "bash is required")
class UpdateOneTool(unittest.TestCase):
    """update_one_tool against a conda that refuses its dry run with a given log."""

    def run_update(self, solve_log):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "env"
            (env / "conda-meta").mkdir(parents=True)
            condarc = Path(tmp) / ".condarc"
            condarc.write_text("pinned_packages:\n  - sra-tools=3.0.10\n")
            (Path(tmp) / "sources").write_text(
                f"==> {condarc} <==\nchangeps1: False\npinned_packages:\n"
                "  - sra-tools=3.0.10\nchannels:\n  - conda-forge\n")
            (Path(tmp) / "solve").write_text(solve_log)
            conda = Path(tmp) / "conda"
            conda.write_text('#!/bin/sh\nd="$(dirname "$0")"\n'
                             'case "$1" in\n'
                             '  config) cat "$d/sources";;\n'
                             '  install) cat "$d/solve"; exit 1;;\n'
                             'esac\nexit 0\n')
            conda.chmod(0o755)
            body = ("REC_SEP=$'\\037'\n" + _fn("_pin_env_subdir") + _fn("_want_version")
                    + _fn("_solve_once") + _fn("_solve_in_env") + _fn("update_one_tool") + f'''
records_for() {{ for p in sra-tools mafft blast; do printf '%s\\037bioconda\\037\\0379.9\\0379.9\\037{env}\\037\\037\\n' "$p"; done; }}
require_updatable() {{ return 0; }}
tool_dir() {{ echo "{tmp}"; }}
detect_conda() {{ echo "{conda}"; }}
say_conda() {{ :; }}
storage_preflight_env() {{ :; }}
PYBIN="{sys.executable}"; PKG_PY="{ROOT}/bin/lib/packages.py"
TO=""; LOCAL_ONLY=0; PLATFORMS=linux-64; TARGET=vsnp_gui
FAILED=(); BLOCKED=(); REPORT_ONLY=(); CHANGED=0; ALLOW_REPORT_ONLY=0
update_one_tool vsnp_gui
echo "FAILED=${{#FAILED[@]}} BLOCKED=${{#BLOCKED[@]}}"
for f in ${{FAILED[@]+"${{FAILED[@]}}"}}; do echo "F: $f"; done
''')
            out = sh(body, DRY_RUN="1", BDTOOLS_HOME=tmp)
            unsat = Path(tmp) / "cache" / "unsatisfiable.json"
            recorded = json.loads(unsat.read_text()) if unsat.exists() else {}
            return out, recorded, str(condarc)

    def test_a_settings_pin_is_named_with_its_file_and_nothing_is_recorded(self):
        out, recorded, condarc = self.run_update(PIN_LOG)
        text = out.stdout + out.stderr
        self.assertEqual(out.returncode, 0, text)
        self.assertNotIn("cannot coexist", text)
        self.assertNotIn("--fresh", text, "a rebuild cannot remove a setting")
        self.assertIn("sra-tools=3.0.10", text)
        self.assertIn(f"set in {condarc}", text)
        self.assertIn(f"config --file {condarc} --remove pinned_packages sra-tools=3.0.10", text)
        self.assertIn("FAILED=1 BLOCKED=0", out.stdout)
        self.assertEqual(recorded, {}, "a solve that never ran proves nothing about the env")

    def test_a_download_failure_is_said_and_not_recorded(self):
        out, recorded, _ = self.run_update(FETCH_LOG)
        text = out.stdout + out.stderr
        self.assertIn("could not download the package lists", text)
        self.assertIn("CondaHTTPError: HTTP 000", text)
        self.assertNotIn("cannot coexist", text)
        self.assertIn("FAILED=1 BLOCKED=0", out.stdout)
        self.assertEqual(recorded, {})

    def test_a_real_conflict_is_still_blocked_and_remembered(self):
        out, recorded, _ = self.run_update(CONFLICT_LOG)
        text = out.stdout + out.stderr
        self.assertEqual(out.returncode, 0, text)
        self.assertIn("cannot coexist", text)
        self.assertIn("requires libcurl >=8.10.1", text)
        self.assertIn("FAILED=0 BLOCKED=3", out.stdout)
        held = next(iter(recorded.values()))
        self.assertEqual(sorted(held), ["vsnp_gui/blast", "vsnp_gui/mafft", "vsnp_gui/sra-tools"])


class OldRecordsNoLongerHold(unittest.TestCase):
    """A record the old behaviour wrote from a solve that never ran is dropped."""

    def rec_for(self, reason):
        with tempfile.TemporaryDirectory() as tmp:
            meta = Path(tmp) / "conda-meta"
            meta.mkdir()
            (meta / "vsnp3-3.36-hdfd78af_0.json").touch()
            with mock.patch.object(PKG, "env_dir_for", return_value=tmp), \
                 mock.patch.object(PKG, "latest_version", return_value="3.37"), \
                 mock.patch.object(PKG, "_save_cache", lambda cache: None), \
                 mock.patch.object(PKG, "unsatisfiable_here", return_value={
                     "vsnp_gui/vsnp3": {"version": "3.37", "reason": reason,
                                        "pins": PKG.pins_for("vsnp_gui"),
                                        "gate": PKG.GATE_VERSION}}):
                return next(r for r in PKG.report(["vsnp_gui"], use_network=True)
                            if r["package"] == "vsnp3")

    def test_records_from_a_pin_or_a_failed_download_are_dropped(self):
        for reason in ("Collecting package metadata (repodata.json): failed",
                       "CondaHTTPError: HTTP 000 CONNECTION FAILED for url <x>",
                       "SpecsConfigurationConflictError: Requested specs conflict with configured specs."):
            rec = self.rec_for(reason)
            self.assertFalse(rec["held"], reason)
            self.assertTrue(rec["update_available"], reason)

    def test_a_conflict_record_still_holds(self):
        rec = self.rec_for("requires python >=3.12, but none of the providers can be installed")
        self.assertTrue(rec["held"])


@unittest.skipUnless(BASH, "bash is required")
class CompleteEnvReadsTheSameLog(unittest.TestCase):
    def test_both_scripts_classify_before_recording(self):
        for script, record in (("bin/update-packages.sh", "record_unsatisfiable"),
                               ("bin/complete-env.sh", "--record-blocked")):
            text = (ROOT / script).read_text(encoding="utf-8")
            self.assertLess(text.index("conda_failure_kind"), text.index(record), script)
            self.assertIn("explain_conda_stop", text, script)


if __name__ == "__main__":
    unittest.main()
