"""A Kraken2 database that is present but cut short is caught, not used.

NCAH, 2026-12-10: hash.k2d was 0.7 GB of the ~7 GB that build carries. Every
file kraken2 looks for was there, so setup-databases said "present" and did
nothing when re-run, doctor passed, and kraken2 loaded it, ran, and classified
0.1% of a TB sample. To the person reading the report that is an empty sample,
not a broken database -- and it was broken for every user of the shared copy,
not just the one who reported it.

Run directly:  python3 tests/test_kraken_db_truncated.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin" / "lib"))

GB = 1024 ** 3
FAILED = []


def check(label, ok):
    print(("  OK  " if ok else "  FAIL") + "  " + label)
    if not ok:
        FAILED.append(label)


def _db(dirpath: Path, hash_bytes: int, *, every_file=True) -> Path:
    """A database directory: sparse files, so a 7 GB one costs nothing."""
    dirpath.mkdir(parents=True, exist_ok=True)
    names = ["taxo.k2d", "opts.k2d", "hash.k2d"] if every_file else ["opts.k2d", "hash.k2d"]
    for n in names:
        with open(dirpath / n, "wb") as f:
            f.truncate(hash_bytes if n == "hash.k2d" else 4096)
    return dirpath


def _shell_fn(text: str, name: str) -> str:
    start = text.index("%s() {" % name)
    end = text.index("\n}", start)
    return text[start:end + 2]


def test_setup_databases_sees_it():
    print("setup-databases: a truncated database is not 'present'")
    src = (ROOT / "bin" / "setup-databases.sh").read_text()
    fns = "\n".join([
        re.search(r"^KRAKEN_FILES=.*$", src, re.M).group(0),
        re.search(r"^KRAKEN_MIN_HASH=.*$", src, re.M).group(0),
        _shell_fn(src, "file_bytes"),
        _shell_fn(src, "kraken_db_complete"),
        _shell_fn(src, "kraken_db_missing"),
    ])

    def run(script):
        return subprocess.run(["bash", "-c", fns + "\n" + script],
                              capture_output=True, text=True)

    with tempfile.TemporaryDirectory() as tmp:
        good = _db(Path(tmp) / "good", 7 * GB)
        thin = _db(Path(tmp) / "thin", 700 * 1024 * 1024)
        gone = _db(Path(tmp) / "gone", 7 * GB, every_file=False)

        check("a whole database passes",
              run("kraken_db_complete %s" % good).returncode == 0)
        check("one with a 0.7 GB hash.k2d does NOT",
              run("kraken_db_complete %s" % thin).returncode != 0)
        check("and a missing file still does not",
              run("kraken_db_complete %s" % gone).returncode != 0)

        why = run("kraken_db_missing %s" % thin).stdout
        check("it says the size, so the log is not just 'incomplete'",
              "hash.k2d" in why and "GB" in why)
        check("a missing file is still named", "taxo.k2d" in run("kraken_db_missing %s" % gone).stdout)

        # The point of the floor: re-running must REPLACE it, not skip it.
        check("so a re-run re-downloads instead of reporting it present",
              run("kraken_db_complete %s && echo skip || echo fetch" % thin).stdout.strip() == "fetch")


def test_doctor_sees_it():
    print("doctor: the same database is a finding, with what is wrong in the line")
    import check as C
    import requirements as R

    db = None
    for entry in R.REQUIREMENTS["kraken_id_parse_gui"]["databases"]:
        if entry.get("config_key") == "kraken_db":
            db = entry
    check("the requirement carries a floor", bool(db and db.get("min_bytes")))
    if not db:
        return

    with tempfile.TemporaryDirectory() as tmp:
        thin = _db(Path(tmp) / "k2_standard_08gb", 700 * 1024 * 1024)
        good = _db(Path(tmp) / "good" / "k2_standard_08gb", 7 * GB)
        other = _db(Path(tmp) / "my_own_small_db", 700 * 1024 * 1024)

        def judge(path):
            saved = C.config_value
            C.config_value = lambda tool, key: str(path)
            try:
                return C._check_db_inner("kraken_id_parse_gui", db)
            finally:
                C.config_value = saved

        ok, detail = judge(thin)
        check("a truncated DB fails", not ok)
        check("and the line gives both sizes", "0.7 GB" in detail and "4 GB" in detail)
        check("and says why it looks like an empty sample", "empty sample" in detail)

        ok, _ = judge(good)
        check("a whole one passes, silently", ok)

        # Cry-wolf guard: a site's own database is its own business.
        ok, _ = judge(other)
        check("a DB the site points elsewhere is never measured against ours", ok)


if __name__ == "__main__":
    test_setup_databases_sees_it()
    test_doctor_sees_it()
    print(("\nFAILED: " + ", ".join(FAILED)) if FAILED else "\nAll kraken-DB checks passed.")
    sys.exit(1 if FAILED else 0)
