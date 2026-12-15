#!/usr/bin/env python3
"""A shared conda that was copied to a new folder still starts.

Ames HPC, 2026-12-15: the shared miniforge3 was copied from /local/bdtools, a
disk only the login node has, to /project/shared/bdtools. The first line of its
bin/conda still named /local/bdtools/tools/miniforge3/bin/python, so on the
compute node the dashboard runs on every update ended

    .../miniforge3/bin/conda: /local/.../bin/python: bad interpreter

and IRMA and AMRFinderPlus were offered again after every try. From the login
node the same command worked. What is pinned:

  * the python a conda script names is read from both forms conda writes;
  * a conda whose python is on this machine is used as it is;
  * one whose python is not, but whose own folder has a python, is started
    through that one, under the name `conda`, and the log names the real one;
  * the folder's own location, not the wrapper's, is what path code reads.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")


def sh(body, **env):
    return subprocess.run(
        [BASH, "-c", f'set -euo pipefail\nsource "{ROOT}/bin/lib/common.sh"\n{body}'],
        capture_output=True, text=True, env={**os.environ, **env})


@unittest.skipUnless(BASH, "bash is required")
class MovedConda(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "home")
        self.base = os.path.join(self.tmp.name, "shared", "miniforge3")
        os.makedirs(os.path.join(self.base, "bin"))
        self.py = self.script("bin/python", '#!/bin/sh\nexec /bin/sh "$@"\n')
        self.env = {"BDTOOLS_HOME": self.home, "BDTOOLS_SITE_CONDA_BASE": self.base}

    def script(self, rel, text):
        p = os.path.join(self.base, rel)
        Path(p).write_text(text)
        os.chmod(p, 0o755)
        return p

    def conda(self, first):
        return self.script("bin/conda", first + '\ncase "$1" in --version) echo "conda 26.3.2";;\n'
                           'config) echo "solver: libmamba";; *) echo "ran: $*";; esac\n')

    def test_both_forms_of_first_line_are_read(self):
        cases = {
            "#!/local/x/bin/python": "/local/x/bin/python",
            "#! /local/x/bin/python -s": "/local/x/bin/python",
            "#!/usr/bin/env python": "",
            "#!/bin/sh\n'''exec' \"/a/very/long/prefix/bin/python\" \"$0\" \"$@\"\n' '''":
                "/a/very/long/prefix/bin/python",
            "\x7fELF\x02\x01": "",
        }
        for first, want in cases.items():
            p = self.script("bin/probe", first + "\n")
            out = sh(f'_script_python "{p}"', **self.env)
            self.assertEqual((out.stdout, out.returncode), (want, 0), (first, out.stderr))

    def test_a_conda_whose_python_is_here_is_used_as_it_is(self):
        c = self.conda(f"#!{self.py}")
        out = sh(f'conda_runnable "{c}"', **self.env)
        self.assertEqual(out.stdout.strip(), c)
        self.assertFalse(os.path.exists(os.path.join(self.home, "cache", "conda-moved")))

    def test_a_moved_conda_is_started_through_its_own_python(self):
        c = self.conda("#!/local/gone/miniforge3/bin/python")
        out = sh('c="$(conda_for_env /no/env)"; echo "$c"; "$c" install -y irma=1.4.0; '
                 'say_conda "$c"; conda_base_dir', **self.env)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.splitlines()
        self.assertNotEqual(lines[0], c)
        self.assertEqual(os.path.basename(lines[0]), "conda", "still a conda to every caller")
        self.assertEqual(lines[1], "ran: install -y irma=1.4.0")
        said = "\n".join(lines[2:])
        self.assertIn(f"conda: {c} (conda 26.3.2, libmamba solver)", said)
        self.assertIn("names /local/gone/miniforge3/bin/python, which is not on this machine", said)
        self.assertNotIn("did not run", said)
        self.assertEqual(lines[-1], self.base, "path code reads the real folder")

    def test_detect_conda_starts_it_too(self):
        c = self.conda("#!/local/gone/miniforge3/bin/python")
        out = sh('"$(detect_conda)" --version', **self.env)
        self.assertEqual(out.stdout.strip(), "conda 26.3.2", out.stderr)

    def test_with_no_python_of_its_own_it_is_left_to_say_why(self):
        c = self.conda("#!/local/gone/miniforge3/bin/python")
        os.unlink(self.py)
        out = sh(f'conda_runnable "{c}"', **self.env)
        self.assertEqual(out.stdout.strip(), c)


if __name__ == "__main__":
    unittest.main()
