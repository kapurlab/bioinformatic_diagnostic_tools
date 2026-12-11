"""What bdtools has learned about one conda environment, kept INSIDE that env.

A site's environments are shared: every account launches the same
<TOOLS_ROOT>/<tool>/env. What an update attempt learns about such an env
("irma 1.5.1 cannot be installed here", "fastp, flye and minimap2 cannot be
added without moving packages already installed") is a fact about the env, so
it is stored with the env, where every account reads it.

It used to be stored in the home folder of whoever ran the update
(<BDTOOLS_HOME>/cache/unsatisfiable.json, <BDTOOLS_HOME>/state/). On the Ames
HPC (2026-12-11) a second user's dashboard kept offering the IRMA and Kraken
environment updates that Tod's had stopped offering him: the record that they
had been tried, and why they could not be applied, was in Tod's home and
nobody else's. One shared install showed two different states.

The records sit in <env>/.bdtools/. conda reads only conda-meta/ and never
touches files it did not install, and an env rebuilt from nothing (install
--fresh) starts without them, which is right: a fresh solve deserves a fresh
try. They are written by whoever can write the env, which is whoever just ran
the update, and made as readable as the env's own package records.
"""

import json
import os
import stat

DIRNAME = ".bdtools"


def path(env_dir, name):
    """<env>/.bdtools/<name>, or "" when there is no env."""
    return os.path.join(env_dir, DIRNAME, name) if env_dir else ""


def writable(env_dir):
    """Can this account write records for `env_dir`?

    The same account could have run the update the records describe, so only
    its records about this env are evidence (see the legacy readers)."""
    if not env_dir or not os.path.isdir(env_dir):
        return False
    d = os.path.join(env_dir, DIRNAME)
    if os.path.isdir(d):
        return os.access(d, os.W_OK | os.X_OK)
    return os.access(env_dir, os.W_OK | os.X_OK)


def read(env_dir, name):
    """The record as a dict, or {} (no env, no file, unreadable or corrupt)."""
    p = path(env_dir, name)
    if not p:
        return {}
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _mode_like(env_dir):
    """Permission bits of the env's own conda-meta/: the people who can read
    which packages the env holds can read what bdtools learned about it."""
    try:
        return stat.S_IMODE(os.stat(os.path.join(env_dir, "conda-meta")).st_mode)
    except OSError:
        try:
            return stat.S_IMODE(os.stat(env_dir).st_mode)
        except OSError:
            return 0o755


def write(env_dir, name, data):
    """Write the record atomically; True when it landed. Never raises."""
    if not env_dir or not os.path.isdir(env_dir):
        return False
    d = os.path.join(env_dir, DIRNAME)
    mode = _mode_like(env_dir)
    tmp = ""
    try:
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
            try:
                os.chmod(d, mode)
            except OSError:
                pass
        target = os.path.join(d, name)
        tmp = "%s.%d.tmp" % (target, os.getpid())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
        # mkstemp-style 0600 would leave every other account reading nothing
        # and seeing the old, unrecorded state: the bug this module exists for.
        os.chmod(tmp, mode & 0o666)
        os.replace(tmp, target)
        return True
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def remove(env_dir, name):
    p = path(env_dir, name)
    if p:
        try:
            os.unlink(p)
        except OSError:
            pass
