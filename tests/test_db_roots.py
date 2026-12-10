"""A database is looked for in every root, and a broken copy never hides a good one.

db_root() answers "where does a download go" and must be one place. Reading is a
different question: the site keeps the shared copies and a user may hold one of
their own, and whichever answered db_root() used to be the only one anybody
could see -- so a user who had once run `setup-databases` was pinned to their
own root for good.

The part that matters is the second half. "Mine first" cannot mean "mine, broken
or not": the wrong Kraken database at NCAH (2026-12-10) classified 0.1% of a TB
sample and read as an empty one, and a bad copy in a home folder shadowing a
good shared copy would do the same, with two copies around to confuse it.

Run directly:  python3 tests/test_db_roots.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin" / "lib"))

import site_paths as SP  # noqa: E402

FAILED = []


def check(label, ok):
    print(("  OK  " if ok else "  FAIL") + "  " + label)
    if not ok:
        FAILED.append(label)


class Env:
    """Set env vars for one block, restoring whatever was there."""

    def __init__(self, **kw):
        self.kw = kw
        self.saved = {}

    def __enter__(self):
        for k, v in self.kw.items():
            self.saved[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        return self

    def __exit__(self, *a):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_order_and_dedup():
    print("db_roots: nearest first, each root once")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        (home / ".local/share/bdtools").mkdir(parents=True)
        (home / ".local/share/bdtools/db-root").write_text(str(Path(tmp) / "mine") + "\n")
        site = Path(tmp) / "site"
        (site / "databases").mkdir(parents=True)

        with Env(HOME=home, BDTOOLS_HOME=home / ".local/share/bdtools",
                 BDTOOLS_DB_ROOT=None, BDTOOLS_DB_ROOTS=None):
            saved = SP.site_config
            SP.site_config = lambda repo=None: {"SITE_ROOT": str(site)}
            try:
                roots = [str(r) for r in SP.db_roots()]
            finally:
                SP.site_config = saved
        check("the recorded root comes first", roots[0] == str(Path(tmp) / "mine"))
        check("the site's databases folder is still offered",
              str(site / "databases") in roots)
        check("and the home fallback is last", roots[-1].endswith("databases"))
        check("no root appears twice", len(roots) == len(set(roots)))


def test_a_broken_copy_does_not_hide_a_good_one():
    print("find_db: the first USABLE copy answers, not the first copy")
    with tempfile.TemporaryDirectory() as tmp:
        mine = Path(tmp) / "mine" / "kraken2" / "k2_standard_08gb"
        theirs = Path(tmp) / "site" / "kraken2" / "k2_standard_08gb"
        for d, size in ((mine, 700), (theirs, 7000)):
            d.mkdir(parents=True)
            with open(d / "hash.k2d", "wb") as f:
                f.truncate(size * 1024 * 1024)

        roots = os.pathsep.join([str(Path(tmp) / "mine"), str(Path(tmp) / "site")])
        rel = "kraken2/k2_standard_08gb"
        with Env(BDTOOLS_DB_ROOTS=roots):
            got, root = SP.find_db(rel)
            check("with no opinion on fitness, mine answers", got == mine)

            big = lambda p: (p / "hash.k2d").stat().st_size >= 4 * 1024 ** 3
            got, root = SP.find_db(rel, usable=big)
            check("my broken copy is passed over for the site's good one", got == theirs)
            check("and the root is reported with it", root == Path(tmp) / "site")

            # Nothing fit anywhere is not the same as nothing there.
            none = lambda p: False
            got, root = SP.find_db(rel, usable=none)
            check("no usable copy anywhere answers with nothing",
                  got is None and root is None)
            got, _ = SP.find_db("kraken2/not_installed")
            check("a database nobody has answers with nothing", got is None)


def test_says_whose_copy_it_is():
    print("which_db_root: a resolved path says whose copy answered")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        site = Path(tmp) / "site"
        (home / "databases").mkdir(parents=True)
        (site / "databases").mkdir(parents=True)
        with Env(HOME=home):
            saved = SP.site_root
            SP.site_root = lambda repo=None: site
            try:
                check("one under the site root reads as the site's",
                      SP.which_db_root(site / "databases" / "kraken2") == "site")
                check("one under this account's home reads as theirs",
                      SP.which_db_root(home / "databases" / "kraken2") == "yours")
                check("anywhere else is left unlabelled, not guessed",
                      SP.which_db_root(Path(tmp) / "elsewhere" / "kraken2") == "")
            finally:
                SP.site_root = saved


def test_launch_env_carries_both():
    print("as_env: one place to write, every place to look")
    with tempfile.TemporaryDirectory() as tmp:
        with Env(HOME=tmp, BDTOOLS_HOME=Path(tmp) / "bd", BDTOOLS_DB_ROOTS=None):
            env = SP.as_env()
        check("the write root is still exported", SP.ENV_DB_ROOT in env)
        check("and the search path beside it", SP.ENV_DB_ROOTS in env)
        check("the write root is one of the roots searched",
              env[SP.ENV_DB_ROOT] in env[SP.ENV_DB_ROOTS].split(os.pathsep))


if __name__ == "__main__":
    test_order_and_dedup()
    test_a_broken_copy_does_not_hide_a_good_one()
    test_says_whose_copy_it_is()
    test_launch_env_carries_both()
    print(("\nFAILED: " + ", ".join(FAILED)) if FAILED else "\nAll db-root checks passed.")
    sys.exit(1 if FAILED else 0)
