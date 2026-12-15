#!/usr/bin/env python3
"""packages.py — which analysis package version each tool is actually running,
and whether the channel has a newer one.

The suite already tracks its GUI repos: `bdtools check-updates` compares each
checkout against the newest release tag, and the dashboard offers a button. The
science underneath was invisible. vsnp3, AMRFinderPlus, kraken2, mlst, IRMA and
GenoFLU are conda packages inside each tool's env, and nothing recorded, showed or
checked their versions — so "which vsnp3 produced this report?" had no answer
short of listing conda-meta by hand, and a new bioconda release could sit there
unnoticed indefinitely.

Two halves, both cheap:

  installed — read from <env>/conda-meta/<name>-<version>-<build>.json filenames.
              No conda invocation, so no solve: it is a directory listing.
  latest    — one GET to api.anaconda.org per package (public, unauthenticated),
              cached on disk. Also no solve, and it degrades to "unknown" offline
              rather than failing the caller.

The manifest pins each package exactly (`packages: [bioconda::vsnp3=3.35]`), which
is what makes two machines built a month apart agree. Before that, every tool
floor-pinned or left the version open (`mlst>=2.23`, plain `vsnp3`), so the version
you got depended on the day you built — visible right now as mlst 2.33.1 on one
install and 2.35.0 on another.

CLI:
  packages.py                 human-readable report for every tool
  packages.py --json          machine-readable records
  packages.py --no-network    installed versions only (skip the channel check)
  packages.py <tool> [...]    limit to these tools
"""
import json
import os
import platform
import subprocess
import re
import sys
import time
import urllib.error
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import env_records  # noqa: E402
import manifest  # noqa: E402
import tool_launch  # noqa: E402

REPO_DIR = os.path.dirname(os.path.dirname(_HERE))
MANIFEST = os.environ.get("BDTOOLS_MANIFEST", os.path.join(REPO_DIR, "tools.yml"))
API = "https://api.anaconda.org/package/{channel}/{name}"
CACHE_TTL = 6 * 3600        # a bioconda release is not an hourly event
NET_TIMEOUT = 6.0


def _bdtools_home():
    return os.environ.get("BDTOOLS_HOME") or os.path.join(
        os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
        "bdtools")


def _cache_path():
    return os.path.join(_bdtools_home(), "cache", "package-versions.json")


def _unsat_path():
    return os.path.join(_bdtools_home(), "cache", "unsatisfiable.json")


def _hardware_machine():
    """The MACHINE's architecture, not the interpreter's.

    platform.machine() reports the architecture of the RUNNING PROCESS, and on
    Apple Silicon a Rosetta-translated python says "x86_64" — the same lie that
    broke the arch-pin host guards (commit b89e5d1). It broke this module too,
    invisibly: the unsatisfiable record was WRITTEN by the CLI's python (arm64,
    key darwin-arm64) and READ by the dashboard's python — which bdtools picks
    from a tool-checkout env, deliberately built osx-64 on Apple Silicon, so it
    runs translated and reads key darwin-x86_64. Writer and reader never met,
    the suppression never fired, and the dashboard re-offered an update the
    machine had already proven it cannot apply, forever — "it updates but then
    goes back to this update as being available" (2026-08-22). One machine must
    be one key, whatever interpreter asks.
    """
    m = platform.machine()
    if platform.system() == "Darwin" and m == "x86_64":
        try:
            out = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"],
                                 capture_output=True, text=True, timeout=10)
            if out.stdout.strip() == "1":
                return "arm64"
        except Exception:
            pass
    return m


def _platform_key():
    """This machine's identity for the unsatisfiable record.

    Keyed per platform because BDTOOLS_HOME can be shared (a group install on a
    cluster), and "this cannot be installed" is very often a platform fact rather
    than a universal one: mlst 2.34+ is noarch but depends on libxcrypt1, which has
    no macOS build, so it installs on Linux and can never install on a Mac.
    Derived from the hardware, never the interpreter — see _hardware_machine.
    """
    return f"{platform.system()}-{_hardware_machine()}".lower()


def pins_for(tool, specs=None):
    """The tool's declared pin set as a stable, comparable list.

    This is the CONTEXT an unsatisfiable record was true in: a solve fails (or
    succeeds) for the whole set, not for one package in isolation. amr_plus_gui
    is the worked example — ncbi-amrfinderplus=4.2.7 was unsatisfiable while
    kraken2 was co-pinned in the same env, and became installable the day the
    kraken2 pin moved out to kraken_id_parse_gui."""
    if specs is None:
        specs = declared()
    return sorted(f"{name}={pinned}" for _channel, name, pinned in specs.get(tool, []))


# Bumped whenever update-packages.sh's cross-platform gate changes what it would
# answer. Gate records ("not installable on <platforms>") from an older gate are
# not evidence and are dropped, so the version is tried again. Gate 1 solved with
# python=3.10 for any tool without a conda_setup/environment.yml, and on a Mac with
# no __glibc for linux-64 — together that held vsnp3 3.37 on every platform while it
# installs on all of them (2026-10-29). A record from an in-env solve is a different
# question, answered by this env, and is not affected.
GATE_VERSION = 2

# Reasons that are not evidence about an env. Before 2026-12-08 update-packages
# recorded ANY failed dry run as "cannot be installed here" — including solves
# conda never ran: a pin in someone's conda settings (SciComp: pinned_packages
# sra-tools=3.0.10 in ~/.condarc held sra-tools, mafft and blast), or package
# lists it could not download. Such a record is dropped, so the next run tries
# again. update-packages no longer writes them (conda_failure_kind, common.sh).
_NOT_EVIDENCE = re.compile(
    r"Collecting package metadata|repodata\.json|SpecsConfigurationConflict|"
    r"configured specs|CondaHTTPError|CondaSSLError|SSLError|ProxyError|HTTP 000|"
    r"CONNECTION FAILED|ConnectionError|Max retries exceeded|Could not resolve host|"
    r"UnavailableInvalidChannel|CondaToS|Terms of Service|NotWritableError")


_ENV_UNSAT = "unsatisfiable.json"   # <env>/.bdtools/<this> (env_records)


def record_unsatisfiable(tool, package, version, reason="", env_dir=None):
    """Remember that <package>=<version> could not be installed for <tool> here.

    Written after a solve says no, so the dashboard stops offering an update that
    cannot succeed on this machine. Keyed by the exact version: when a newer one is
    released the key no longer matches and it is tried again — the record suppresses
    a known-bad answer, it does not give up on the package. The tool's pin set is
    stored alongside for the same reason: the answer was about installing this
    version WITH those pins, so when the manifest's pin set changes the record no
    longer applies and the version is tried again (see the check in report()).

    Stored INSIDE the env the tool launches from (env_records), so every account
    that runs the env reads the same answer. Only when there is no such env, or
    this account cannot write it, does it fall back to the per-user file it
    always used.
    """
    try:
        pins = pins_for(tool)
    except Exception:
        pins = []   # unreadable manifest -> a pins mismatch later, i.e. a re-try
    rec = {"version": version, "reason": reason, "at": int(time.time()),
           "pins": pins, "gate": GATE_VERSION}
    key = f"{tool}/{package}"
    env = env_dir if env_dir is not None else env_dir_for(tool)
    if env and env_records.writable(env):
        shared = env_records.read(env, _ENV_UNSAT)
        shared[key] = rec
        if env_records.write(env, _ENV_UNSAT, shared):
            return
    path = _unsat_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    data.setdefault(_platform_key(), {})[key] = rec
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


def _unsatisfiable_per_user():
    """{"tool/package": record} from this account's own file, this platform.

    On Darwin, records written before _hardware_machine existed may sit under
    either darwin-arm64 or darwin-x86_64 (whichever interpreter happened to
    write them). Merge both: they were written by THIS machine either way, and
    honoring them is the whole point — a record nobody can read is how the
    dashboard looped on an update it had already proven impossible.
    """
    try:
        with open(_unsat_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(data, dict):
        return {}
    merged = {}
    if platform.system() == "Darwin":
        for key in ("darwin-x86_64", "darwin-arm64"):
            if key != _platform_key():
                merged.update(data.get(key, {}))
    merged.update(data.get(_platform_key(), {}))
    return merged


def unsatisfiable_here(env_dir=None):
    """{"tool/package": {"version","reason","at",...}} known for this env.

    With an env: the records stored in it, which every account reads alike,
    plus this account's own per-user records for tools that launch from this
    env. An account that can write the env moves those into it, so everyone
    sees them from then on. One that cannot still counts them for itself:
    record_unsatisfiable writes to the home folder exactly when the env is not
    writable, after a solve this account ran, so ignoring it there meant the
    answer was saved and never read, and the same offer came back after every
    try (Ames HPC, 2026-12-15).

    Without an env (nothing installed, or a caller that does not know): the
    per-user records, as before.
    """
    if not env_dir:
        return _unsatisfiable_per_user()
    shared = env_records.read(env_dir, _ENV_UNSAT)
    waiting = {k: v for k, v in _unsatisfiable_per_user().items() if k not in shared}
    if not waiting:
        return shared
    # A per-user record is keyed by tool, not by env, so it moves only into the
    # env that tool launches from now: a record about irma_gui never lands in
    # the vSNP env. Only the tools named in waiting records are resolved, so
    # the dashboard's discovery pass stays as cheap as it was.
    here = os.path.realpath(env_dir)
    runs_here = {}
    moved = {}
    for key, rec in waiting.items():
        tool = key.split("/", 1)[0]
        if tool not in runs_here:
            env = env_dir_for(tool)
            runs_here[tool] = bool(env) and os.path.realpath(env) == here
        if runs_here[tool]:
            moved[key] = rec
    if (moved and env_records.writable(env_dir)
            and env_records.write(env_dir, _ENV_UNSAT, dict(shared, **moved))):
        _forget_per_user(moved)
    return dict(shared, **moved)


def _forget_per_user(keys):
    """Drop records from this account's file once they live in the env."""
    path = _unsat_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    changed = False
    for plat in data.values():
        if isinstance(plat, dict):
            for key in keys:
                if plat.pop(key, None) is not None:
                    changed = True
    if not changed:
        return
    try:
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


# ----- the manifest side ---------------------------------------------------
def parse_spec(spec):
    """'bioconda::vsnp3=3.35' -> ('bioconda', 'vsnp3', '3.35').

    Channel and version are both optional: 'vsnp3' and 'vsnp3=3.35' and
    'bioconda::vsnp3' all parse, so a half-written manifest entry degrades to
    less information rather than an exception.
    """
    spec = spec.strip()
    channel, _, rest = spec.rpartition("::")
    name, _, version = rest.partition("=")
    return channel or "bioconda", name.strip(), version.strip()


def declared(tool_records=None):
    """{tool: [(channel, name, pinned_version), ...]} from the manifest."""
    if tool_records is None:
        _, tool_records = manifest.parse(MANIFEST)
    out = {}
    for rec in tool_records:
        name = rec.get("name", "")
        specs = rec.get("packages") or []
        if isinstance(specs, str):
            specs = [specs] if specs else []
        out[name] = [parse_spec(s) for s in specs if s]
    return out


def held(tool_records=None):
    """{tool: {package, ...}} that must NOT be offered as updates.

    A package is held when a newer release exists but THIS env cannot take it —
    typically because another package in the same env pins an older
    perl/zlib/libcurl. amr_plus is the live example: `mlst` transitively holds
    perl and zlib down, which caps ncbi-amrfinderplus at 3.12.8 and kraken2 at
    2.1.3 in that env. Offering those upgrades produced a banner that could never
    be satisfied and an update that always failed, which trains people to ignore
    both. The version is still read and displayed — being held is not being hidden.
    """
    if tool_records is None:
        _, tool_records = manifest.parse(MANIFEST)
    out = {}
    for rec in tool_records:
        names = rec.get("packages_held") or []
        if isinstance(names, str):
            names = [names] if names else []
        out[rec.get("name", "")] = {n.strip() for n in names if n.strip()}
    return out


# ----- the installed side -------------------------------------------------
def env_dir_for(tool):
    """The env whose packages would ACTUALLY run this tool, or ''.

    Deliberately asks tool_launch.resolve rather than assuming <checkout>/env: a
    sandbox override, a shared sibling env or a personal conda env can each win,
    and reporting a version from an env the tool does not use would be worse than
    reporting nothing.
    """
    try:
        plan = tool_launch.resolve(tool, 0)
    except (RuntimeError, OSError):
        return ""
    env = plan.get("env_dir") or ""
    return "" if env in ("", "(base)") else env


def installed_versions(env_dir):
    """{package: version} from conda-meta filenames. {} if there is no env."""
    meta = os.path.join(env_dir or "", "conda-meta")
    try:
        entries = os.listdir(meta)
    except OSError:
        return {}
    out = {}
    for entry in entries:
        if not entry.endswith(".json"):
            continue
        stem = entry[:-5]
        parts = stem.rsplit("-", 2)      # name may contain '-' (snp-dists)
        if len(parts) != 3:
            continue
        name, version, _build = parts
        out[name] = version
    return out


# ----- the channel side ---------------------------------------------------
def _load_cache():
    try:
        with open(_cache_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save_cache(cache):
    path = _cache_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cache, fh)
        os.replace(tmp, path)
    except OSError:
        pass                              # a cache we cannot write is not an error


def latest_version(channel, name, cache=None, use_network=True, now=None):
    """Newest version on the channel, or '' when unknown.

    '' means "could not find out" — offline, a typo'd package name, a channel
    outage. Callers must render that as unknown, never as "up to date": claiming a
    package is current because a network call failed is the failure mode worth
    avoiding here.
    """
    now = now if now is not None else time.time()
    key = f"{channel}/{name}"
    cache = cache if cache is not None else _load_cache()
    hit = cache.get(key)
    if hit and now - hit.get("at", 0) < CACHE_TTL:
        return hit.get("latest", "")
    if not use_network:
        return hit.get("latest", "") if hit else ""
    try:
        req = urllib.request.Request(
            API.format(channel=channel, name=name),
            headers={"Accept": "application/json",
                     "User-Agent": "bdtools-check-updates"},
        )
        with urllib.request.urlopen(req, timeout=NET_TIMEOUT) as resp:
            payload = json.load(resp)
        latest = str(payload.get("latest_version") or "")
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        # Keep serving a stale answer if we have one; it beats blanking the
        # version column every time the network hiccups.
        return hit.get("latest", "") if hit else ""
    cache[key] = {"latest": latest, "at": now}
    return latest


# ----- comparison ---------------------------------------------------------
def version_key(version):
    """Sortable key for a conda version string.

    Numeric runs compare numerically, so 3.35 < 3.36 and 2.9 < 2.10. Non-numeric
    runs compare as text, which is enough to keep 1.0rc1 below 1.0.
    """
    parts = []
    for chunk in re.findall(r"\d+|[A-Za-z]+", version or ""):
        parts.append((1, int(chunk), "") if chunk.isdigit() else (0, 0, chunk))
    return parts


def is_newer(candidate, current):
    """True only when `candidate` sorts strictly above `current`.

    A version that merely DIFFERS is not an update. Channels renumber (GenoFLU's
    1.03/1.07 line), and a locally patched or pre-release build can sit ahead of
    the channel; flagging those as "update available" would train people to ignore
    the badge.
    """
    if not candidate or not current:
        return False
    return version_key(candidate) > version_key(current)


def pin_relation(installed, pinned):
    """'ahead' / 'behind' the pin, 'differs' when the two do not order, '' on it."""
    if not installed or not pinned or installed == pinned:
        return ""
    if is_newer(installed, pinned):
        return "ahead"
    if is_newer(pinned, installed):
        return "behind"
    return "differs"


# ----- the report ---------------------------------------------------------
def report(tools=None, use_network=True):
    """One record per declared package.

    Fields: tool, package, channel, pinned, installed, latest, update_available,
    status. `status` is the one-phrase summary the dashboards and the CLI share,
    so both cannot disagree about what a given combination means.
    """
    _, tool_records = manifest.parse(MANIFEST)
    wanted = set(tools) if tools else None
    specs = declared(tool_records)
    holds = held(tool_records)
    # What an update already tried is recorded per env (env_records), so it
    # is read per env: the one each tool actually launches from.
    unsat_by_env = {}
    cache = _load_cache()
    out = []
    for rec in tool_records:
        tool = rec.get("name", "")
        if wanted and tool not in wanted:
            continue
        if not specs.get(tool):
            continue
        env = env_dir_for(tool)
        have = installed_versions(env)
        for channel, name, pinned in specs[tool]:
            inst = have.get(name, "")
            latest = latest_version(channel, name, cache=cache,
                                    use_network=use_network)
            is_held = name in holds.get(tool, set())
            # A version this machine has already PROVEN it cannot install counts as
            # held too, without needing a manifest edit — that record is per
            # platform, which a shared manifest cannot be.
            if env not in unsat_by_env:
                unsat_by_env[env] = unsatisfiable_here(env)
            tried = unsat_by_env[env].get(f"{tool}/{name}") or {}
            # ...but only while the tool's pin set is the one the solve failed
            # under. A record written against a different set (or before pin
            # tracking existed) answers a question that is no longer being
            # asked — drop it and let the next run re-try, instead of staying
            # "held" forever on a conflict that may have moved out of the env.
            if tried and tried.get("pins") != pins_for(tool, specs):
                tried = {}
            # ...and a cross-platform gate answer only while it came from the gate
            # that runs now (see GATE_VERSION).
            if (tried and (tried.get("reason") or "").startswith("not installable on")
                    and tried.get("gate", 1) < GATE_VERSION):
                tried = {}
            # ...and never from a solve that did not run (see _NOT_EVIDENCE).
            if tried and _NOT_EVIDENCE.search(tried.get("reason") or ""):
                tried = {}
            blocked_version = tried.get("version", "")
            missing_target = ""
            pin_target = ""
            newer = is_newer(latest, inst) if inst else False
            # Why it is held, and what (if anything) would change that. Carried on
            # the record rather than left in the CLI's log, because the dashboard
            # goes quiet about a held package — and a badge that says "held" with
            # no reachable reason is how a deliberate decision turns into a mystery.
            held_reason = ""
            held_fix = ""
            if not env:
                status = "not installed"
            elif not inst:
                # The env exists and lacks a package tools.yml declares: a pin
                # added after the env was built (blast and mafft for vsnp_gui
                # v0.4.154). `update-packages` adds it at the pin, and the
                # dashboard has to OFFER that: reported as a status only, with
                # nothing to click, it left FMDV mode half-working on a site
                # whose code was current (Ames HPC, 2026-11-19). Not offered
                # again once this machine has shown it cannot take it.
                missing_target = pinned or latest
                if missing_target and missing_target == blocked_version:
                    why = (tried.get("reason") or "").strip()
                    status = (f"missing from the env ({missing_target} was tried here "
                              f"and cannot be installed)")
                    held_reason = (f"{missing_target} was tried on this machine and could "
                                   f"not be installed" + (f": {why}" if why else "."))
                    missing_target = ""
                else:
                    status = (f"missing from the env: add {missing_target}"
                              if missing_target else "declared but missing from the env")
            elif (pin_relation(inst, pinned) == "behind" and pinned != blocked_version
                  and not is_held):
                # Behind its pin: the env was built before the pin moved. The
                # way back into step with the rest of the lab is the pin, not the
                # newest release: it is the version every other install runs, it
                # was checked on every platform when it was pinned (so the
                # update skips the cross-platform solves), and the newest may be
                # one another site has already shown this env cannot take. Ames
                # HPC, 2026-12-15: IRMA 1.3.5 under a 1.4.0 pin was offered
                # 1.5.1, the version SciComp's identical env had refused, and
                # the offer came back after every try. The newest is offered
                # once the env is on the pin.
                pin_target = pinned
                status = f"behind the pin: {pinned} available"
            elif newer and latest and latest == blocked_version:
                status = (f"held at {inst} (newer: {latest} was tried here and "
                          f"cannot be installed)")
                newer = False
                is_held = True
                why = (tried.get("reason") or "").strip()
                held_reason = (f"{latest} was tried on this machine and could not be "
                               f"installed" + (f": {why}" if why else "."))
                # An env conflict is fixable by REBUILDING FROM NOTHING — and only
                # that. --rebuild is `conda env update`, additive by design: it
                # cannot remove the stale sibling packages (mlst, kraken2) whose
                # dependency closure causes the conflict, and on a named-env
                # install generic_build skips it entirely — the two "appears to
                # finish but nothing moves" paths a lab Mac actually hit. A
                # version that does not exist for a platform is not fixable at
                # all, so do not send anyone on a long rebuild that cannot help.
                if pinned == blocked_version and not why.startswith("not installable on"):
                    held_fix = f"bdtools install {tool} --fresh"
            elif newer and is_held:
                status = f"held at {inst} (newer: {latest}; this env cannot take it)"
                newer = False
                held_reason = (f"{latest} exists, but this environment cannot take it. "
                               f"Held deliberately in tools.yml.")
            elif newer:
                status = f"↑ {latest} available"
            elif not latest:
                status = "up to date (channel not checked)"
            else:
                status = "up to date"
            # `held` reports that something is being held BACK, so it cannot outlive
            # the newer version it refers to. A manifest hold is by name and forever;
            # this env may already have caught up (or overshot — an install built
            # before the pin), and reporting "held" there put a badge on a card and a
            # line in the "up to date" summary with no newer version behind either.
            is_held = bool(is_held and inst and is_newer(latest, inst))
            out.append({
                "tool": tool,
                "package": name,
                "channel": channel,
                "pinned": pinned,
                "installed": inst,
                "latest": latest,
                # A missing package is an update too: the same button adds it.
                "update_available": bool(newer or missing_target or pin_target),
                # What that button would install when the package is absent
                # (the pin), "" when it is present or cannot be added here.
                "missing_target": missing_target,
                # What it would install when the env is behind its pin: the pin.
                "pin_target": pin_target,
                "held": is_held,
                "held_reason": held_reason,
                "held_fix": held_fix,
                "env": env,
                "status": status,
                # A pin that does not match what is installed means this env was
                # built before the pin, or by something that ignored it. Worth
                # surfacing: it is the difference between a reproducible install
                # and a coincidence.
                "pin_drift": bool(pinned and inst and pinned != inst),
                # Which way it is off, because the two have opposite remedies.
                # BEHIND (built before the pin moved): rebuild to reach the pin.
                # AHEAD (a package update on this machine moved the env, and the
                # pin it wrote into this checkout's tools.yml was put back by the
                # next pull — Ames, vsnp3 3.37 over a 3.36 pin, 2026-11): the
                # rebuild advice would quietly downgrade it, so the way out is to
                # move the shared pin, or to go back on purpose.
                "pin_relation": pin_relation(inst, pinned),
            })
    _save_cache(cache)
    return out


def by_tool(records):
    out = {}
    for rec in records:
        out.setdefault(rec["tool"], []).append(rec)
    return out


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    as_json = "--json" in argv
    use_network = "--no-network" not in argv
    records = report(args or None, use_network=use_network)
    if as_json:
        json.dump(records, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    if not records:
        print("no analysis packages are declared in tools.yml "
              "(add e.g. `packages: [bioconda::vsnp3=3.35]` to a tool)")
        return 0
    for tool, recs in by_tool(records).items():
        print(tool)
        for rec in recs:
            rel = rec.get("pin_relation", "")
            drift = ("  (%s pin %s)" % (rel, rec["pinned"]) if rel in ("ahead", "behind")
                     else "  (pinned %s)" % rec["pinned"] if rec["pin_drift"] else "")
            print("    %-22s installed=%-12s latest=%-12s %s%s" % (
                "%s (%s)" % (rec["package"], rec["channel"]),
                rec["installed"] or "—", rec["latest"] or "?",
                rec["status"], drift))
            # A held package is not offered anywhere, so this is the only place the
            # way out of it is written down.
            if rec.get("held_fix"):
                print("        to take it: %s" % rec["held_fix"])
            if rel == "ahead":
                print("        to keep %s: pin it in the shared tools.yml, push, then "
                      "`bin/bdtools pull` here" % rec["installed"])
                print("        to go back: bin/bdtools update-packages %s --to %s=%s"
                      % (tool, rec["package"], rec["pinned"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
