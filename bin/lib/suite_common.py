#!/usr/bin/env python3
"""suite_common.py — shared, dependency-free helpers for the tool dashboards.

Single source of truth for the bits both dashboards need:
  * bin/dashboard.py        (legacy stdlib fallback, no proxy)
  * bin/ood_dashboard/app.py (Starlette reverse-proxy — used for OOD *and* local)

Everything here is stdlib-only (subprocess/threading), so it imports cleanly
under any python3 — the fallback dashboard's system python as well as the
proxy dashboard's conda-env python.
"""
import json
import os
import re
import socket
import subprocess
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(os.path.dirname(_HERE))
BDTOOLS = os.path.join(REPO_DIR, "bin", "bdtools")

# Pretty display names + one-line blurbs. Fall back to a derived label.
#
# On the dashboard the BLURB is the card's HEADLINE — what the tool does for the
# diagnostician ("Antimicrobial resistance genes") — and the PRETTY name sits
# beneath it. A blurb that ends in a parenthetical is split by the page: one that
# only repeats the tool ("(AMRFinderPlus)", "(kSNP4)") is dropped, one that
# contains the label ("(CDC IRMA)") becomes the tool line, anything else stays as
# a qualifier after the name ("vSNP3 · High resolution genotyping"). Write a new
# blurb as the function itself, not as "Tool — what it does".
PRETTY = {
    "vsnp_gui": "vSNP3",
    "amr_plus_gui": "AMRFinderPlus",
    "irma_gui": "IRMA",
    "genoflu_gui": "GenoFLU",
    "mlst_gui": "MLST",
    "kraken_id_parse_gui": "Kraken ID / Parse",
    "ksnp_gui": "kSNP",
    "ncbi_submit_gui": "NCBI Submit",
    "mhc_gui": "Bovine MHC Typer",
}
BLURB = {
    "vsnp_gui": "SNP analysis & phylogeny (High resolution genotyping)",
    "amr_plus_gui": "Antimicrobial resistance genes (AMRFinderPlus)",
    "irma_gui": "Influenza / SARS-CoV-2 assembly (CDC IRMA)",
    "genoflu_gui": "H5 2.3.4.4b influenza genotyping",
    "mlst_gui": "Multi-locus sequence typing",
    "kraken_id_parse_gui": "Taxonomic identification (Kraken2)",
    "ksnp_gui": "Reference-free SNP phylogeny (kSNP4)",
    "ncbi_submit_gui": "Prepare SRA / GenBank submissions",
    "mhc_gui": "Bovine MHC (BoLA) typing from Nanopore amplicons",
}
# Static per-tool development notices — an amber notice on a tool's card for a
# tool whose results are not yet validated for diagnostic use (independent of
# the runtime readiness check). Empty since 2026-09-02: the notices that stood
# on ncbi_submit_gui and mhc_gui were retired from the dashboard at the lab's
# request; the validation status of those tools is recorded in tools.yml and
# docs/INSTALL_HPC_OOD.md instead. To put one back:
#     "mhc_gui": "One or two sentences, stated plainly.",
CAVEAT = {}


def pretty(name):
    return PRETTY.get(name, name.replace("_gui", "").replace("_", " ").upper())


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def port_open(host, port, timeout=0.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# A line a dying Python process prints as its verdict: "ModuleNotFoundError: No
# module named 'uvicorn'", "PermissionError: [Errno 13] ...". Case-sensitive on
# purpose: uvicorn's own "ERROR:    Application startup failed. Exiting." is the
# line AFTER the one that says why.
_EXCEPTION_LINE = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception|Exit)\b")


def early_exit_message(name, log_path, offset=0):
    """Why a tool backend died while starting, in one line, and where the rest is.

    This used to be only "the tool exited early — see <log>". On an OOD session
    that log sits in the launching user's home on the cluster, and the session's
    output.log recorded nothing but "POST /api/launch 500" (2026-11-04, Ames:
    vSNP "clicks and nothing happens" for a second user). A dying Python backend
    ends with its exception, so lead with that, and fall back to its last line.

    Reads only what THIS launch wrote, from `offset` on: the log is appended to
    by every launch, and the previous run's last line would be a confident wrong
    answer."""
    text = ""
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(offset, f.tell() - 16384))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        pass
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("#")]
    reason = next((ln for ln in reversed(lines) if _EXCEPTION_LINE.match(ln)),
                  lines[-1] if lines else "")
    if len(reason) > 300:
        reason = reason[:297] + "..."
    if not reason:
        return "%s stopped while starting and printed nothing (log: %s)" % (name, log_path)
    return "%s stopped while starting: %s (full log: %s)" % (name, reason, log_path)


def write_dashboard_state(path, port, control_token, session_token=""):
    """Atomically write the private local-dashboard control record.

    `session_token` is recorded so a second launch can rebuild the ?t=… URL and
    just open the dashboard that is already running. Only the process that printed
    that URL used to know it, so double-clicking the launcher again on a host with
    session auth had nothing to open — it reported "already running" to a terminal
    the desktop launcher does not show. The file is 0600, and it already carries
    the strictly more powerful control token.
    """
    if not path:
        return
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    payload = {
        "pid": os.getpid(),
        "port": int(port),
        "control_token": control_token,
        "session_token": session_token,
        "started_at": int(time.time()),
    }
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
            handle.write("\n")
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def remove_dashboard_state(path):
    """Remove our state record, but never delete a newer process's record."""
    if not path:
        return
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        if int(payload.get("pid", -1)) != os.getpid():
            return
        os.unlink(path)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass


def list_tools():
    """Tool names from `bdtools list` (first column, skipping header/footer)."""
    try:
        out = subprocess.run([BDTOOLS, "list"], cwd=REPO_DIR,
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    names = []
    for line in out.splitlines():
        line = line.rstrip()
        if not line or line.startswith("TOOL") or line.startswith("suite_version"):
            continue
        tok = line.split()[0]
        if tok and not tok.endswith(":"):
            names.append(tok)
    return names


def tool_python(name):
    """Return the tool's env python path if built, else None (no build/launch)."""
    try:
        r = subprocess.run([BDTOOLS, "local", name, "--print-python"],
                           cwd=REPO_DIR, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def readiness_map():
    """Run `bdtools doctor --json` -> {name: {"ok","issues","notes",...}}.

    Best-effort: on any failure return {} and callers simply show no badge."""
    try:
        r = subprocess.run([BDTOOLS, "doctor", "--json"], cwd=REPO_DIR,
                           capture_output=True, text=True, timeout=180)
        return {t["tool"]: t for t in json.loads(r.stdout or "[]")}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def tool_is_updatable(name):
    """May bdtools change this tool? tools.yml `updates:`, default no.

    One reader for the dashboard, so the buttons on screen and the gate in
    common.sh:require_updatable cannot disagree about what is allowed. Defaults to
    False on any error: the safe answer to "may I rebuild this?" is no.
    """
    try:
        import manifest
        _, tools = manifest.parse(
            os.environ.get("BDTOOLS_MANIFEST", os.path.join(REPO_DIR, "tools.yml")))
    except Exception:
        return False
    for rec in tools:
        if rec.get("name") == name:
            return rec.get("updates") == "install"
    return False


def _parse_update_line(line):
    """Parse one `check-updates` report line into an update record, or None.

    Line shape (from check-updates.sh report_one):
      <name> pinned=<v> installed=<v> latest=<v> <status text>
    """
    line = line.rstrip()
    if not line or "pinned=" not in line or "installed=" not in line:
        return None
    name = line.split()[0]

    def field(key):
        for tok in line.split():
            if tok.startswith(key + "="):
                return tok[len(key) + 1:]
        return ""
    installed = field("installed")
    latest = field("latest")
    # "?" = check-updates could not reach this tool's repo at all (no outbound
    # network on this host — common on HPC compute nodes). That is "version
    # unknown", never "up to date": the banner must say the check ran blind
    # instead of quietly claiming everything is current.
    check_failed = latest == "?"
    # An update is available when what's INSTALLED here is behind the newest
    # released tag — not when the manifest pin matches the tag. `git describe`
    # may add "-N-g<hash>" past a tag; strip it so a checkout on/ahead of the
    # tag isn't flagged.
    inst_tag = installed.split("-")[0] if installed and installed != "—" else ""
    available = bool(
        not check_failed and latest and latest != "—" and inst_tag and inst_tag != latest
    )
    # tools.yml decides whether bdtools may CHANGE this tool. A report-only tool
    # keeps `latest` — seeing that a release exists is the point — but is never
    # offered, because the CLI would refuse it anyway and a button that leads to a
    # refusal is worse than no button. It is also the only reliable guard: the
    # dashboard's "Install tool updates" targets `all`, so without this one click
    # reaches every tool in the manifest.
    report_only = not tool_is_updatable(name)
    rec = {
        "name": name,
        "label": pretty(name),
        "installed": installed or "—",
        "latest": latest or "—",
        "update_available": available and not report_only,
        "newer_exists": available,
        "report_only": report_only,
        "check_failed": check_failed,
        # "tool" = this GUI's own release (a git tag + an env rebuild), as opposed
        # to "package" (conda software inside its env) or "suite" (bdtools itself).
        # The banner groups by this and orders the buttons by it.
        "kind": "tool",
    }
    # Everything above is what `bdtools update` delivers: the newest tag. A SITE
    # checkout is moved by `bdtools sync` instead, and sync moves it to the
    # tools.yml pin, never to a tag the pin does not name. Judging a site tool by
    # the newest tag offered an update the button could not deliver: on the Ames
    # HPC (2026-12-01) the banner said "vSNP3 v0.4.167 → v0.4.167.2", Deploy ran
    # `bdtools sync all`, sync said "already at the pin (v0.4.167)", and the same
    # offer came straight back — forever, because the pin bump had never been
    # committed. So a site tool is judged by what sync will do to it.
    if tool_source_kind(name) == "site":
        rec.update(_site_update_fields(name, field("pinned"), latest, check_failed))
    return rec


# A release tag as check-updates.sh:latest_tag admits one: v<N>(.<N>)* and an
# optional suffix. Compared as numbers, the way `sort -V` picked `latest`: as
# strings "v0.4.167.10" < "v0.4.167.9", and four-part tags (v0.4.167.2) are real.
_RELEASE_TAG = re.compile(r"^v(\d+(?:\.\d+)*)(.*)$")


def version_key(tag):
    """'v0.4.167.2' -> ((0, 4, 167, 2), ''), or None for a non-release ref."""
    m = _RELEASE_TAG.match(tag or "")
    if not m:
        return None
    return tuple(int(p) for p in m.group(1).split(".")), m.group(2)


def _dubious(stderr):
    return "dubious ownership" in (stderr or "")


def git_read(directory, *args, timeout=15):
    """Run one READ-ONLY git command in a checkout of this deployment, for any
    account; a CompletedProcess, or None if git could not be run at all.

    A site's checkouts belong to the account that installed them, and since
    git 2.35.2 git refuses to read a repository someone else owns ("detected
    dubious ownership"). Every other account's dashboard then could not say
    which release it was running: the cards lost their version line, and the
    update check could not place a single tool (Ames HPC, 2026-12-11, for
    every user but the owners, who had set safe.directory by hand).

    These are the trees the account is already running code from, so their
    git metadata is trusted for READING them: safe.directory is set for this
    one command (command scope, honoured from git 2.38), and an older git that
    ignores it is given the repository explicitly, which it does not check.
    Commands that write (fetch, checkout, pull) do not come through here:
    `bdtools sync` trusts a checkout only when the account can write it
    (common.sh:may_deploy_to), and everything else keeps git's refusal, so a
    shared tree is only ever changed by an account it was shared with for
    that. Never prompts: a credential prompt in a
    background check would hang it until the timeout.
    """
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    n = int(env.get("GIT_CONFIG_COUNT") or 0)
    for value in dict.fromkeys((os.path.abspath(directory), os.path.realpath(directory))):
        env["GIT_CONFIG_KEY_%d" % n] = "safe.directory"
        env["GIT_CONFIG_VALUE_%d" % n] = value
        n += 1
    env["GIT_CONFIG_COUNT"] = str(n)
    try:
        r = subprocess.run(["git", "-C", directory] + list(args), env=env,
                           capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0 and _dubious(r.stderr):
            r = subprocess.run(["git", "--git-dir", os.path.join(directory, ".git"),
                                "--work-tree", directory] + list(args), env=env,
                               capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r


def _git(directory, *args, timeout=15):
    """(returncode, stdout) of one read-only git command in `directory`;
    (None, '') if git could not be run at all (see git_read)."""
    r = git_read(directory, *args, timeout=timeout)
    if r is None:
        return None, ""
    return r.returncode, r.stdout.strip()


def site_sync_plan(name, pin):
    """What `bdtools sync <name>` would do to this site checkout, decided the way
    sync.sh:sync_one decides it.

    {"deploy": "pin" | "branch" | "none", "branch": str,
     "moves": True | False | None, "back": bool}

    deploy "pin": a detached checkout; sync checks out the tools.yml pin. It moves
      when the checkout's commit is not the pin's commit. Commits, not names:
      `git describe` names one tag when two share a commit, and a name-based test
      would then offer a move that changes nothing, every time.
    deploy "branch": a checkout on a branch; sync fast-forwards it to origin's
      tip of that branch and ignores the pin. It moves when origin's tip is a
      commit the checkout does not already contain. None = origin could not be
      read, so whether it would move is unknown.
    deploy "none": no checkout git can open; sync skips it.
    back: the move goes to an older commit (the checkout is ahead of its pin).
    """
    plan = {"deploy": "none", "branch": "", "moves": False, "back": False}
    try:
        import tool_launch
        directory = tool_launch.tool_dir(name)
    except Exception:
        return plan
    if not os.path.isdir(os.path.join(directory, ".git")):
        return plan
    rc, head = _git(directory, "rev-parse", "--verify", "-q", "HEAD")
    if rc != 0 or not head:
        return plan
    rc, branch = _git(directory, "symbolic-ref", "--short", "-q", "HEAD")
    if rc == 0 and branch:
        plan.update(deploy="branch", branch=branch)
        rc, out = _git(directory, "ls-remote", "origin", "refs/heads/" + branch,
                       timeout=60)
        if rc != 0:
            plan["moves"] = None
            return plan
        tip = out.split()[0] if out else ""
        # No such branch on origin: sync refuses ("nothing to sync to").
        if not tip or tip == head:
            return plan
        # Origin's tip already inside HEAD: the checkout is AHEAD, and sync
        # refuses to touch a branch with local commits. Anything else (a tip this
        # checkout has never fetched, or one it lacks) is a move sync can make.
        rc, _ = _git(directory, "merge-base", "--is-ancestor", tip, "HEAD")
        plan["moves"] = rc != 0
        return plan
    plan["deploy"] = "pin"
    if not pin:
        return plan            # sync: "no version pin in manifest — skipped"
    rc, pin_commit = _git(directory, "rev-parse", "--verify", "-q", pin + "^{commit}")
    if rc != 0 or not pin_commit:
        plan["moves"] = True   # the pin's tag is not fetched here yet; sync fetches it
        return plan
    if pin_commit == head:
        return plan
    plan["moves"] = True
    rc, _ = _git(directory, "merge-base", "--is-ancestor", pin_commit, "HEAD")
    plan["back"] = rc == 0
    return plan


def _site_update_fields(name, pinned, latest, check_failed):
    """The update-record fields for a site checkout: what `bdtools sync` delivers.

    update_available — sync would move this checkout. The only thing the Deploy
      button can do, so the only thing it may be offered for.
    target — where it moves to: the pin, or the branch tip for a branch deploy.
    unpinned — a release tag newer than the pin (compared as versions). Reported,
      never offered: sync cannot reach it until tools.yml pins it, which arrives
      with a bdtools update. Only for pin deploys; a branch deploy ignores the pin.
    report_only — always False here. tools.yml `updates:` governs `bdtools update`;
      sync moves every site checkout to its pin regardless (sync.sh header), so
      naming a site tool "report-only" with an `update --allow-report-only`
      remedy would send the user to a command that refuses site trees.
    """
    plan = site_sync_plan(name, pinned)
    blind = bool(check_failed) or plan["moves"] is None
    # Offline, sync's own fetch fails before it moves anything.
    moves = bool(plan["moves"]) and not blind
    if plan["deploy"] == "branch":
        target = "newest on " + plan["branch"]
    else:
        target = pinned or "—"
    newest, pin_v = version_key(latest), version_key(pinned)
    unpinned = (latest if plan["deploy"] == "pin" and not blind
                and newest and pin_v and newest > pin_v else "")
    return {
        "source": "site",
        "deploy": plan["deploy"],
        "pinned": pinned or "—",
        "target": target,
        "update_available": moves,
        "newer_exists": moves,
        "report_only": False,
        "check_failed": blind,
        "back_to_pin": moves and plan["back"],
        "unpinned": unpinned,
    }


def tool_checkout_version(name):
    """`git describe` of a tool's checkout, or '' — the GUI version in use."""
    try:
        import tool_launch
        directory = tool_launch.tool_dir(name)
    except Exception:
        return ""
    if not os.path.isdir(os.path.join(directory, ".git")):
        return ""
    out = git_read(directory, "describe", "--tags", "--always", timeout=10)
    return out.stdout.strip() if out is not None and out.returncode == 0 else ""


def _managed_checkout_dir(name):
    """<BDTOOLS_HOME>/checkouts/<tool> — the ONE tree `bdtools update` may move.

    Mirrors common.sh's bdtools-home resolution (and tool_launch._bdtools_home)
    so this cannot disagree with the shell about which path that is.
    """
    home = os.environ.get("BDTOOLS_HOME", "").strip()
    if not home:
        base = (os.environ.get("XDG_DATA_HOME", "").strip()
                or os.path.expanduser("~/.local/share"))
        home = os.path.join(base, "bdtools")
    return os.path.join(home, "checkouts", name)


def tool_source_kind(name):
    """'managed' or 'site' — which command is allowed to move this tool's code.

    `bdtools update` ends in a force checkout, so it owns exactly one kind of tree:
    the per-user managed clone at <BDTOOLS_HOME>/checkouts/<tool>. Anything else —
    an umbrella with its tools as siblings, or BDTOOLS_TOOLSDIR pointing at one —
    is a SITE deployment, which check-updates.sh refuses on purpose (such a tree can
    carry reviewed site/licensing commits). Its deploy step is `bdtools sync`.

    This exists because the two halves of the update banner disagreed. The CHECK
    side resolves tool_dir(), so on a site install it correctly reported the site
    tree's version ("vsnp_gui v0.4.79 → v0.4.80 available"); the APPLY side
    hardcoded `bdtools update`, which then refused that very directory. The button
    could not succeed for ANY tool there — nine tools, nine refusals, and a log that
    named the guardrail rather than the mismatch that reached it.

    A tool that is not checked out anywhere resolves to the managed path and so
    stays with `update` — which is what prints the "not installed, run bdtools
    install <tool>" note.
    """
    try:
        import tool_launch
        directory = tool_launch.tool_dir(name)
    except Exception:
        return "managed"   # unknown -> the conservative, env-rebuilding path
    return ("managed"
            if os.path.normpath(directory) == os.path.normpath(_managed_checkout_dir(name))
            else "site")


def tool_update_mode(names=None):
    """'sync' if any tool here lives in a site tree, else 'update'.

    Drives the banner's wording, so it errs toward 'sync' the moment one tool is a
    site checkout: the text must not promise an environment rebuild that the
    command it runs will not perform.
    """
    names = list(names) if names else list_tools()
    if not names:
        return "update"
    return "sync" if any(tool_source_kind(n) == "site" for n in names) else "update"


def tool_update_commands(target, log=None):
    """The command(s) that move tool CODE for `target` — one per source kind.

    Managed personal checkouts get `bdtools update` (new tag + environment rebuild).
    A site deployment gets `bdtools sync` (code only — envs and OOD cards stay a
    deliberate `bdtools install --server`, which is why sync is the documented
    deploy step after a push).

    A set that is entirely one kind keeps its single 'all' form on purpose: that
    preserves `update all`'s per-tool leniency, where a report-only tool is skipped
    with a note instead of failing the run. Only a genuinely mixed tree — a tool
    absent from the site tools dir but present as a personal clone — explodes into
    per-tool commands, and there the frozen tools are dropped here rather than
    turned into spurious failures.
    """
    log = log or (lambda _msg: None)
    names = list_tools() if target == "all" else [target]
    site = [n for n in names if tool_source_kind(n) == "site"]
    managed = [n for n in names if n not in site]
    if target == "all" and not managed and site:
        log("$ bdtools sync all")
        log("Site deployment: moving the shared checkouts' code to the manifest "
            "pin / branch tip. No environment rebuild — a release that changes "
            "envs or OOD cards needs `bdtools install --server`.")
        return [[BDTOOLS, "sync", "all"]]
    if target == "all" and not site and managed:
        log("$ bdtools update all")
        log("Rebuilding environments — this can take several minutes per tool…")
        return [[BDTOOLS, "update", "all"]]
    cmds = []
    if site:
        log("Site deployment: moving code only (no environment rebuild).")
        for name in site:
            log(f"$ bdtools sync {name}")
            cmds.append([BDTOOLS, "sync", name])
    if managed:
        # tool_is_updatable is the same tools.yml `updates:` reader the buttons use,
        # so this cannot disagree with common.sh:require_updatable about what may move.
        movable = [n for n in managed
                   if target != "all" or tool_is_updatable(n)]
        for name in managed:
            if name not in movable:
                log(f"{name}: left unchanged — it is report-only in tools.yml.")
        if movable:
            log("Rebuilding environments — this can take several minutes per tool…")
        for name in movable:
            log(f"$ bdtools update {name}")
            cmds.append([BDTOOLS, "update", name])
    return cmds


def package_report(use_network=True, tools=None):
    """Analysis-package versions per tool ([] if anything goes wrong).

    Imported lazily and defensively: the version panel is nice to have, and a
    dashboard that will not render because a version lookup raised would be a
    strictly worse dashboard.
    """
    try:
        import packages
        return packages.report(tools=tools, use_network=use_network)
    except Exception:
        return []


def package_map(use_network=True):
    """{tool: [package record, ...]} for the card display."""
    out = {}
    for rec in package_report(use_network=use_network):
        out.setdefault(rec["tool"], []).append(rec)
    return out


def package_update_records():
    """Package updates in the same shape as the tool-update records.

    The banner already knows how to render {name,label,installed,latest,
    update_available}; giving package updates the same shape means one list, one
    renderer, and no second notification mechanism to keep in step. `kind` and
    `tool` let the apply path tell them apart.
    """
    recs = []
    for rec in package_report():
        # Same gate as the tool records: `update-packages all` reaches every tool,
        # and conda installing into a live env is still a change to the software
        # that produces results.
        report_only = not tool_is_updatable(rec["tool"])
        recs.append({
            "name": f"{rec['tool']}:{rec['package']}",
            # Tool first, then the package inside it: "vSNP3 — vsnp3". The old
            # "vsnp3 (in vSNP3)" stuttered for tools named after their own package.
            # The kind ("conda package") is a separate tag in the UI, so it is not
            # repeated here.
            "label": f"{pretty(rec['tool'])} — {rec['package']}",
            "tool_label": pretty(rec["tool"]),
            "installed": rec["installed"] or "—",
            # A package the env lacks, or one behind its pin, goes to the pin,
            # not to the newest release, so the pin is what the banner names.
            "latest": (rec.get("missing_target") or rec.get("pin_target")
                       or rec["latest"] or "—"),
            "update_available": rec["update_available"] and not report_only,
            "newer_exists": rec["update_available"],
            "report_only": report_only,
            # Carried even though the banner never offers a held package: the
            # "up to date" line counts them, so a run that could correctly install
            # nothing still leaves visible evidence of why. Without it the banner
            # can only choose between nagging forever and saying nothing.
            "held": rec.get("held", False),
            "held_reason": rec.get("held_reason", ""),
            "held_fix": rec.get("held_fix", ""),
            "kind": "package",
            "tool": rec["tool"],
            "package": rec["package"],
        })
    return recs


# ----- a tool's environment against its own spec ----------------------------
# `bdtools sync` moves a site's code and nothing else, and `bdtools update` only
# rebuilds the managed checkouts it owns, so a release that adds a package to a
# tool's conda_setup/environment.yml reaches the CODE on every deployment and the
# ENVIRONMENT on none of them until someone runs `install --rebuild` by hand.
# The live case (2026-10-02, Ames HPC): kraken_id_parse_gui's spec gained
# `plotly <6` in September; the env predated it; a Full identification ran its
# hour of Kraken2, SPAdes, BLAST and alignment and died at the report with
# "No module named 'plotly'". The dashboard said "✓ Up to date" throughout,
# because every check it made compared versions, and the versions were right.
#
# These read the spec the tool ships against the env the tool actually launches
# from (packages.env_dir_for asks tool_launch.resolve, so a sandbox override, a
# shared sibling env or a symlinked site env each count as what they are) and
# offer the difference as a fourth kind of update. The remedy is the installer's
# own additive `--rebuild` (`conda env update` from the spec: nothing removed,
# the env snapshotted first), in the form that owns the tree — `install <tool>`
# for a managed checkout, `install --server <tool>` for a site deployment.

def env_spec_declared(spec_path):
    """Conda package names a tool's environment.yml declares (lib/env_spec.py)."""
    import env_spec
    return [name for name, _spec in env_spec.read_spec(spec_path)["declared"]]


def env_spec_drift(name, spec_path=None, env_dir=None):
    """What `name`'s spec declares that its env lacks, by package name — or None
    when the question does not apply (no spec, no env, no conda-meta). The
    reader and the resolution are lib/env_spec.py's, shared with
    `bdtools complete-env`, so the banner and the command agree."""
    import env_spec
    d = env_spec.drift(name, spec_path=spec_path, env_dir=env_dir)
    if d is None:
        return None
    return {"spec": d["spec"], "env_dir": d["env_dir"], "channels": d["channels"],
            "declared": [x["name"] for x in d["declared"]],
            "missing": [x["name"] for x in d["missing"]],
            "missing_specs": [x["spec"] for x in d["missing"]]}


def env_update_records(names=None):
    """Environment-behind-its-spec items in the banner's record shape.

    One record per tool whose environment lacks a package its spec declares; a
    complete environment contributes nothing, so a quiet banner stays quiet.
    `kind: "env"` groups them under their own numbered button (target `env:all`),
    after the code steps — a release is what adds a package to a spec, and the
    site form of the remedy refuses a checkout that is not yet at its pin.
    """
    recs = []
    for name in (list(names) if names is not None else list_tools()):
        # One tool's trouble must never blank the banner for the rest: an
        # exception here would otherwise propagate into the whole update check
        # and report every repo as unreachable.
        try:
            drift = env_spec_drift(name)
            if not drift or not drift["missing"]:
                continue
            missing = drift["missing"]
            report_only = not tool_is_updatable(name)
            # What this machine has already shown it cannot add without moving
            # installed packages is named, not offered again (env_spec.blocked).
            try:
                import env_spec
                held = env_spec.blocked(name, missing, env_dir=drift["env_dir"])
            except Exception:
                held = None
        except Exception:
            continue
        n = len(missing)
        recs.append({
            "name": f"{name}:env",
            "label": f"{pretty(name)} — environment",
            "tool_label": pretty(name),
            "installed": f"{n} declared package{'s' if n != 1 else ''} missing",
            "latest": ", ".join(missing),
            "missing": missing,
            "env_dir": drift["env_dir"],
            "update_available": not report_only and held is None,
            "newer_exists": True,
            "report_only": report_only,
            "held": held is not None,
            "held_reason": (held or {}).get("reason", ""),
            "held_fix": f"bin/bdtools install {name} --rebuild" if held else "",
            "kind": "env",
            "tool": name,
        })
    return recs


def env_update_commands(target, log=None):
    """The command(s) that bring tool environments up to their specs.

    `bdtools complete-env <tool>` (bin/complete-env.sh): the missing declared
    packages, and only those, installed with every package already present
    frozen — the env either gains exactly them (plus dependencies it did not
    have) or is left exactly as it was, with the solver's reason. Snapshotted
    first, self-checked after. The same command for a managed checkout and a
    site deployment: it resolves the env the way a launch does and never moves
    a checkout, so neither installer's force-checkout nor a full re-solve of the
    spec is involved — those stay deliberate terminal acts (install --rebuild,
    install --fresh). `all` covers the tools whose environments are actually
    behind, report-only tools noted and skipped as `update all` skips them; a
    named tool is completed whether or not the check found a gap.
    """
    log = log or (lambda _msg: None)
    todo = []
    if target == "all":
        for name in list_tools():
            drift = env_spec_drift(name)
            if not drift or not drift["missing"]:
                continue
            if tool_is_updatable(name):
                todo.append((name, drift["missing"]))
            else:
                log(f"{name}: environment left as it is — the tool is report-only in tools.yml.")
    else:
        drift = env_spec_drift(target)
        todo.append((target, (drift or {}).get("missing", [])))
    cmds = []
    for name, missing in todo:
        cmd = [BDTOOLS, "complete-env", name]
        log("$ " + " ".join(["bdtools"] + cmd[1:]))
        what = ", ".join(missing) if missing else "whatever the spec declares and the env lacks"
        log(f"{pretty(name)}: adding what conda_setup/environment.yml declares and the "
            f"environment lacks ({what}), with every package already installed left "
            f"exactly as it is — or nothing at all, with the reason. The environment is "
            f"snapshotted first (bdtools restore-env {name} puts it back) and "
            f"self-checked after. The solve can take a few minutes…")
        cmds.append(cmd)
    if not cmds:
        log("Nothing to run: every environment here has what its spec declares.")
    return cmds


def update_scope(target, running):
    """Which tool names an update target touches, and the label for the cards.

    "packages:<tool>" and "env:<tool>" change the conda env a running tool
    server is executing from, so that server must be stopped exactly like a tool
    update stops it — treating the target as an unknown tool name (which is what
    a naive `{target}` does) would leave it running against a half-swapped env.
    """
    if target.startswith("packages:") or target.startswith("env:"):
        scope = target.split(":", 1)[1]
    else:
        scope = target
    if scope == "all":
        return set(running), {"*"}
    return {scope}, {scope}


def _checkout_head():
    """The bdtools checkout's HEAD commit, or '' when git cannot say."""
    r = git_read(REPO_DIR, "rev-parse", "HEAD")
    return r.stdout.strip() if r is not None and r.returncode == 0 else ""


def check_tool_updates():
    """Run `bdtools check-updates all`; return per-tool update records ([] on error)."""
    try:
        out = subprocess.run([BDTOOLS, "check-updates", "all"], cwd=REPO_DIR,
                             capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    recs = []
    for line in out.splitlines():
        rec = _parse_update_line(line)
        if rec:
            recs.append(rec)
    return recs


def check_bdtools_update():
    """Is the umbrella (bdtools) checkout behind upstream? Record or None."""
    upstream = git_read(REPO_DIR, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if upstream is None or upstream.returncode != 0:
        return None  # no upstream tracking branch
    try:
        # A failed fetch (no outbound network on this host) used to be ignored,
        # so rev-list compared HEAD against the STALE remote ref and reported
        # "0 new commits" — i.e. blindness rendered as up-to-date. Report it as
        # a failed check instead; the banner tells the user the check ran blind.
        # The fetch WRITES into the shared checkout, so it is not a git_read: an
        # account git refuses (it does not own the tree and its owner did not
        # set safe.directory for it) does not run the suite's own check at all,
        # rather than reporting the network as down.
        fetch = subprocess.run(["git", "-C", REPO_DIR, "fetch", "--quiet"],
                               env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
                               capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if fetch.returncode != 0 and _dubious(fetch.stderr):
        return None
    fetch_ok = fetch.returncode == 0
    behind = git_read(REPO_DIR, "rev-list", "--count", "HEAD..@{u}")
    described = git_read(REPO_DIR, "describe", "--tags", "--always")
    try:
        n = int((behind.stdout.strip() if behind is not None else "") or "0")
    except ValueError:
        return None
    current = described.stdout.strip() if described is not None else ""
    return {
        "name": "bdtools",
        "label": "bdtools (suite + dashboard)",
        "installed": current or "—",
        "latest": (f"{n} new commit(s)" if n else current or "—") if fetch_ok else "?",
        # A stale ref can still legitimately be ahead (fetched earlier); only
        # trust "no updates" when the fetch that says so actually ran.
        "update_available": n > 0,
        "check_failed": not fetch_ok,
        "kind": "suite",
    }


# What bdtools itself writes into tools.yml after moving something: a tool's
# `version:` pin (check-updates.sh apply_one -> manifest_set), the suite's own
# version, and a tool's analysis-package pins (`packages:`, update-packages.sh
# _bump_pin). Any other changed line in a tools.yml diff is an edit of the user's.
_MANIFEST_BOOKKEEPING = re.compile(
    r"^[+-]\s*(?:(?:version|suite_version):\s*\S+|packages:\s*\[[^\]]*\])\s*$"
)


def _manifest_drift():
    """What separates tools.yml from HEAD: (kind, lines).

    kind is "bookkeeping" when every changed line is one bdtools writes itself
    (_MANIFEST_BOOKKEEPING), "mode" when the diff is only a file-mode change
    (a chmod, nothing in the text), "edit" for anything else, and "unreadable"
    when the diff could not be taken. lines are the real +/- lines of
    `git diff -- tools.yml`, without the furniture, for the log.
    """
    try:
        diff = subprocess.run(
            ["git", "-C", REPO_DIR, "diff", "--unified=0", "--", "tools.yml"],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return "unreadable", []
    raw = diff.splitlines()
    changed = [
        ln for ln in raw
        # Skip diff furniture; keep only real +/- content lines.
        if ln[:1] in "+-" and not ln.startswith(("+++", "---"))
    ]
    if changed:
        return ("bookkeeping" if all(_MANIFEST_BOOKKEEPING.match(ln) for ln in changed)
                else "edit"), changed
    if any(re.match(r"^(old|new) mode \d+$", ln) for ln in raw):
        return "mode", []
    return "edit", []


def _pin_only_manifest_drift():
    """True when tools.yml differs from HEAD ONLY in what bdtools writes there.

    `bdtools update <tool>` records the version it moved to by rewriting
    `version:` in tools.yml (check-updates.sh apply_one -> manifest_set), and
    `bdtools update-packages <tool>` records the package versions it installed
    by rewriting that tool's `packages:` line (update-packages.sh _bump_pin).
    tools.yml is git-tracked, so either dirties the umbrella checkout — and the
    umbrella's own self-update is `git pull --ff-only`, which refuses a dirty
    tree. The result was a standing deadlock: update your tools and you can no
    longer update bdtools until you manually `git restore tools.yml`. It
    recurred on every release, on every platform — and once more on the Ames
    HPC (2026-09-25) after a kraken2 package update, because this check then
    knew only the `version:` lines.

    Those pin lines are *derived* state — bdtools wrote them and can write them
    again, restoring the file changes nothing that is installed, and the
    manifest coming from origin is the release of record. So pin-only drift is
    safe to drop for the pull. Anything else (a comment, a repo URL, a new
    tool, an `updates:` flip, an edit to another file) still refuses, which is
    the point of the original check.
    """
    return _manifest_drift()[0] == "bookkeeping"


def _dirty_paths(porcelain):
    """Paths in a `git status --porcelain` block.

    Parsed rather than sliced at a fixed offset: the caller strips the whole
    block for display, which eats the leading space of the first line (" M f"
    becomes "M f") and silently shifts every column. Slicing [3:] then yielded
    "ools.yml" and the pin-drift check never matched.
    """
    paths = set()
    for line in porcelain.splitlines():
        line = line.rstrip()
        if not line:
            continue
        rest = line[2:].strip() if len(line) > 2 else ""
        if not rest:
            continue
        # "R  old -> new" reports both sides; either one makes the tree dirty.
        for part in rest.split(" -> "):
            paths.add(part.strip().strip('"'))
    return paths


# First line of the block bin/lib/storage.py prints when an install stops for
# lack of room (its STORAGE_MARKER). Kept as a literal so the dashboards need
# nothing from bin/lib/storage.py at import time.
STORAGE_MARKER = "NOT ENOUGH STORAGE"


def storage_block(lines):
    """The not-enough-storage block a command printed, as lines, or [].

    The update panel shows the whole log, where the block is one stanza among
    hundreds of solver lines — and the run then ended on the same generic
    "finished with errors" as any other failure. The dashboards lift it out so
    the panel can lead with how much is needed, where, and how much is there.
    The block is its marker line plus the indented lines under it."""
    for i, line in enumerate(lines):
        if line.startswith(STORAGE_MARKER):
            block = [line]
            for nxt in lines[i + 1:]:
                if nxt and not nxt[:1].isspace():
                    break
                block.append(nxt)
            while block and not block[-1].strip():
                block.pop()
            return block
    return []


def finish_line(ok, storage):
    """The last line of an update's log."""
    if storage:
        return "⛔ Not enough storage — nothing was installed or changed. See the block above."
    return "✅ Done." if ok else "⚠ Update finished with errors — see the log above."


def clean_log_line(line):
    """One captured subprocess-output line, made fit for the job log — or None.

    conda/mamba draw a solver spinner with carriage-return frames; captured
    through a pipe those frames pile up into huge lines of "| / - \\" that
    flood the update panel and bury the one line that matters (a real HPC
    update log was pages of spinner with a single 'Killed' at the end). Keep
    only the text after the last \r and drop content that is nothing but
    spinner frames."""
    line = line.rstrip("\n").split("\r")[-1].rstrip()
    if line and set(line) <= set("|/-\\ ."):
        return None
    return line


def _repo_git(*args, timeout=60):
    return subprocess.run(["git", "-C", REPO_DIR, *args],
                          capture_output=True, text=True, timeout=timeout)


# A lock git left behind. git takes <ref>.lock for the instant it rewrites a
# ref, and index.lock for as long as one command rewrites the index; a process
# that is killed in that instant (a session that ends, a node that drops an
# NFS mount) leaves the file, and from then on EVERY git command that needs it
# fails: "Unable to create '.../refs/heads/main.lock': File exists". On the
# Ames HPC (2026-11-20) one such file stopped every pull after the files had
# been written and before the branch moved, which is how that checkout came to
# look "locally modified" and could not be updated from the dashboard at all.
#
# Older than this, no git command is still holding it: the longest thing this
# repository asks of git is a fetch of a few megabytes. The margin is wide
# because the file's time is the file server's clock, not this machine's.
GIT_LOCK_STALE_SECONDS = 600


def _git_lock_files():
    git_dir = os.path.join(REPO_DIR, ".git")
    if not os.path.isdir(git_dir):
        return []
    found = [os.path.join(git_dir, n) for n in sorted(os.listdir(git_dir)) if n.endswith(".lock")]
    for base, _dirs, names in os.walk(os.path.join(git_dir, "refs")):
        found += [os.path.join(base, n) for n in sorted(names) if n.endswith(".lock")]
    return found


def _owner_name(st):
    try:
        import pwd
        return pwd.getpwuid(st.st_uid).pw_name
    except (ImportError, KeyError):
        return str(st.st_uid)


def clear_stale_git_locks(log, dry_run=False, now=None):
    """Remove locks a dead git process left in this checkout. False = do not pull.

    A lock older than GIT_LOCK_STALE_SECONDS is removed and the run says so:
    which file, whose, how old. A younger one means another update may be
    running right now, so nothing is touched and the caller stops with that
    said. One that cannot be removed (another account's, in a folder this one
    cannot write) is named with the one command that clears it. True when
    nothing stands in the way.
    """
    now = time.time() if now is None else now
    clear = True
    for path in _git_lock_files():
        try:
            st = os.stat(path)
        except OSError:
            continue                      # released while we looked
        rel = os.path.relpath(path, REPO_DIR)
        age = max(0, int(now - st.st_mtime))
        who = _owner_name(st)
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
        if age < GIT_LOCK_STALE_SECONDS:
            log(f"Another update may be running in this checkout right now: {rel} was made "
                f"{age} second(s) ago by {who}.")
            log("  Nothing was changed. Wait a minute and run this again. If nobody is updating, "
                f"it clears itself once the file is {GIT_LOCK_STALE_SECONDS // 60} minutes old.")
            clear = False
            continue
        mins = age // 60
        old = f"{mins // 60} h {mins % 60} min" if mins >= 60 else f"{mins} min"
        if dry_run:
            log(f"[dry-run] would remove {rel}: a lock a git process left behind ({who}, {when}, {old} old)")
            continue
        try:
            os.unlink(path)
        except OSError as exc:
            log(f"ERROR: {rel} is a lock a git process left behind ({who}, {when}, {old} old),")
            log(f"and it cannot be removed here: {exc.strerror or exc}.")
            log("Until it is gone no update of this checkout can finish. The account that owns")
            log("the checkout removes it with:")
            log(f"    rm {path}")
            clear = False
            continue
        log(f"Removed a lock a git process left behind and never released: {rel}")
        log(f"  made by {who} at {when}, {old} ago. git holds that file for an instant; nothing")
        log("  was using it, and while it was there no update of this checkout could finish.")
    return clear


def interrupted_pull_target():
    """The commit a cut-off fast-forward was moving this checkout to, or None.

    A fast-forward writes the new files and the index first and moves the
    branch last. Stopped in between (a killed job, a ref that could not be
    locked or written on a shared tree), the checkout is left holding the new
    release's files, STAGED, under a branch that still names the old commit.
    `git status` then lists every file of that release as modified, and both
    update paths read that as somebody's local edits and refused to pull --
    for good, since nothing a user is offered clears it (Ames HPC, 2026-11-20:
    'M  docs/fmdv_test_data.html / M  docs/vsnp3_gui_fmdv_training.html /
    M  tools.yml', exactly the three files of the commit it was moving to).

    That state is recognised by what it is, not by which files: the index is
    byte for byte the tree of a commit this checkout already fetched (its
    upstream branch, or FETCH_HEAD) that the current commit is an ancestor of.
    Nothing staged can then be a local edit, because all of it is that commit.
    """
    try:
        if _repo_git("diff", "--cached", "--quiet", "HEAD").returncode != 1:
            return None                      # nothing staged (or no HEAD to compare)
        if _repo_git("rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
            return None                      # a real merge in progress is not this
        head = _repo_git("rev-parse", "-q", "--verify", "HEAD^{commit}").stdout.strip()
        if not head:
            return None
        for cand in ("@{upstream}", "FETCH_HEAD"):
            target = _repo_git("rev-parse", "-q", "--verify", cand + "^{commit}").stdout.strip()
            if not target or target == head:
                continue
            if _repo_git("merge-base", "--is-ancestor", head, target).returncode != 0:
                continue
            if _repo_git("diff", "--cached", "--quiet", target).returncode == 0:
                return target
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def finish_interrupted_pull(log, dry_run=False):
    """Complete a fast-forward that was cut off (interrupted_pull_target).

    True when the checkout was in that state and the branch now names the
    commit its files already are (or, in a dry run, would). The move is
    `git merge --ff-only`, which changes no file here and refuses by itself
    if anything is not as expected. False, with nothing changed, otherwise.
    """
    target = interrupted_pull_target()
    if not target:
        return False
    try:
        short = _repo_git("log", "-1", "--format=%h %s", target).stdout.strip() or target[:9]
        was = _repo_git("rev-parse", "--short", "HEAD").stdout.strip()
        files = [f for f in _repo_git("diff", "--cached", "--name-only", "HEAD").stdout.splitlines() if f]
    except (OSError, subprocess.SubprocessError):
        return False
    log("This checkout holds a pull that never finished: the files below are already")
    log(f"those of {short}")
    log(f"but the branch still points at {was}. They are not local edits; what is")
    log("staged is exactly that commit.")
    for f in files[:20]:
        log(f"  {f}")
    if len(files) > 20:
        log(f"  ... and {len(files) - 20} more")
    if dry_run:
        log(f"[dry-run] git merge --ff-only {target[:9]}   (moves the branch; changes no file)")
        return True
    try:
        done = _repo_git("merge", "--ff-only", target)
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"ERROR: could not finish it: {exc}")
        return False
    if done.returncode != 0:
        why = (done.stderr or done.stdout or "").strip().splitlines()
        log("ERROR: could not finish it: " + (why[-1] if why else f"git merge exited {done.returncode}"))
        log("  If the branch cannot be written here, the account that owns this checkout can run:")
        log(f"      git -C {REPO_DIR} merge --ff-only {target[:9]}")
        return False
    log(f"Finished it: the branch is now at {target[:9]}. No file was changed.")
    return True


def suite_update_command(log):
    """The `bdtools` self-update command, or None when it must be refused.

    Never merge an update into a locally edited suite checkout. A clean tree makes
    the exact scope of `pull --ff-only` reviewable and reproducible.

    The one exception is tools.yml pin drift that `bdtools update` or
    `bdtools update-packages` wrote itself — see _pin_only_manifest_drift.
    Refusing on that turned "update your tools" into "you can no longer update
    bdtools", which is not a safety property, just a deadlock.

    Shared by BOTH dashboards. It lived only in UpdateManager, so the legacy
    stdlib dashboard would happily `git pull --ff-only` over a dirty checkout —
    the two update paths must not disagree about a safety rule. `log` is the
    caller's line-logger.
    """
    def _porcelain():
        return subprocess.run(
            ["git", "-C", REPO_DIR, "status", "--porcelain"],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout

    # A lock a dead git process left behind fails every git command below, and
    # the pull itself half way through (clear_stale_git_locks). First of all.
    if not clear_stale_git_locks(log):
        return None

    try:
        raw = _porcelain()
        # Staged changes that are a pull cut off half way (interrupted_pull_target)
        # are finished, not refused. Asked only when something IS staged: the
        # first column of a porcelain line is the index.
        if any(ln[:1] not in (" ", "?") for ln in raw.splitlines() if ln.strip()) \
                and finish_interrupted_pull(log):
            raw = _porcelain()
        dirty = raw.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        dirty = f"(could not inspect checkout: {exc})"
        log("ERROR: bdtools checkout has local changes; refusing to pull.")
        log(f"  {dirty}")
        return None

    # Not every porcelain line is "a local edit of yours". Sort them:
    #   ??         untracked — git pull never touches these; a stray file or a
    #              clone parked inside the checkout must not block updating.
    #   ood/apps/* site-localized OOD card config (cluster/account values a
    #              deployment writes into form.yml/submit.yml.erb) — the install
    #              working as designed. Carried ACROSS the pull, same policy as
    #              the tool updater (common.sh: tool_blocking_edits).
    #   the rest   a real local edit -> refuse, exactly as before.
    blocking_lines, site_edit_paths, unmerged_paths = [], [], []
    for line in dirty.splitlines():
        if not line.strip():
            continue
        status = line[:2]
        paths = sorted(_dirty_paths(line))
        # An UNMERGED path (a merge / stash pop someone left half-finished) is
        # not an edit of any kind — it is a conflict git has not been told is
        # over. Classify it first: under ood/apps/ it used to read as
        # "site-localized config", and the carry-across then ran `git checkout --`
        # and `git pull` against a conflicted index. Both refuse, so the user got
        # two raw git errors ("path ... is unmerged", "Pulling is not possible")
        # under a generic "Something went wrong", with nothing saying which file
        # or what closes it.
        if "U" in status or status in ("AA", "DD"):
            unmerged_paths.extend(paths)
            continue
        if status == "??":
            continue
        if paths and all(p.startswith("ood/apps/") for p in paths):
            site_edit_paths.extend(paths)
            continue
        blocking_lines.append(line)

    if unmerged_paths:
        log("ERROR: this checkout has an unresolved merge conflict; refusing to pull.")
        log("No update can run until it is closed — git blocks every pull while an")
        log("index entry is still marked conflicted, even if the FILE now looks fine")
        log("(a conflict resolved by editing but never `git add`ed stays 'unmerged').")
        for p in sorted(set(unmerged_paths)):
            log(f"  unmerged: {p}")
        log("Close it from a terminal — check the file keeps the version you want and")
        log("has no <<<<<<< markers left, then mark it resolved:")
        log(f"    grep -n '<<<<<<<' {' '.join(sorted(set(unmerged_paths)))}")
        log(f"    git -C {REPO_DIR} add {' '.join(sorted(set(unmerged_paths)))}")
        log("    git stash list      # if a stash pop left this, drop it once resolved")
        return None

    # Only tools.yml is dirty, and only in pin values -> restore it and carry on.
    blocking_paths = _dirty_paths("\n".join(blocking_lines))
    if blocking_lines and blocking_paths == {"tools.yml"}:
        kind, changed = _manifest_drift()
        if kind == "bookkeeping":
            log("tools.yml differs from HEAD only in version pins — that is "
                "`bdtools update` / `update-packages`' own bookkeeping, not an "
                "edit of yours:")
            for ln in changed[:20]:
                log(f"  {ln}")
            log("Restoring it so the pull can proceed; the manifest from origin "
                "is authoritative, nothing installed changes, and re-running a "
                "tool or package update re-applies any newer version.")
        elif kind == "mode":
            log("tools.yml's text matches HEAD; only its file mode differs (a "
                "chmod). Restoring the mode so the pull can proceed.")
        else:
            # Say what is different. The log used to stop at "M tools.yml", and
            # finding out took a terminal — which on a shared site checkout git
            # refused as well ("dubious ownership"), so the user could not even
            # see what was blocking them.
            log("ERROR: bdtools checkout has local changes; refusing to pull.")
            if changed:
                log("tools.yml differs from the committed copy in more than "
                    "version pins:")
                for ln in changed[:20]:
                    log(f"  {ln}")
            else:
                log("tools.yml is reported modified, but `git diff` shows no "
                    "text change (line endings, a filter, or a stale index?).")
            log("Keep the change by committing it (or ask for it on main), or "
                "set it aside and run this update again:")
            log(f"    git -C {REPO_DIR} stash push -m 'tools.yml local edit' -- tools.yml")
            return None
        try:
            subprocess.run(
                ["git", "-C", REPO_DIR, "checkout", "--", "tools.yml"],
                capture_output=True, text=True, check=True, timeout=30,
            )
            blocking_lines = []
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"ERROR: could not restore tools.yml: {exc}")
            return None

    if blocking_lines:
        log("ERROR: bdtools checkout has local changes; refusing to pull.")
        log("Commit/stash them, or update from a separate clean checkout.")
        for line in blocking_lines[:20]:
            log(f"  {line}")
        return None

    if site_edit_paths:
        # Snapshot the site config, clean it so --ff-only cannot collide with an
        # upstream change to the same file, pull, then put the site's values
        # back — the same carry-across the tool updater does in bash.
        import shlex
        quoted = " ".join(shlex.quote(p) for p in sorted(set(site_edit_paths)))
        log("preserving site-localized OOD card config across the pull:")
        for p in sorted(set(site_edit_paths)):
            log(f"  {p}")
        log("$ git pull --ff-only  (updating bdtools)")
        script = (
            'set -u; '
            'tmp="$(mktemp -d)"; '
            f'for p in {quoted}; do mkdir -p "$tmp/$(dirname "$p")"; cp -p "$p" "$tmp/$p"; done; '
            f'git checkout -- {quoted}; '
            'git pull --ff-only; rc=$?; '
            f'for p in {quoted}; do mkdir -p "$(dirname "$p")"; cp -p "$tmp/$p" "$p"; done; '
            'rm -rf "$tmp"; exit $rc'
        )
        return ["bash", "-c", script]

    log("$ git pull --ff-only  (updating bdtools)")
    return ["git", "-C", REPO_DIR, "pull", "--ff-only"]


class UpdateManager:
    """Background update checking + a single background apply job.

    Thread-based and stdlib-only, so it is safe to drive from either the
    stdlib HTTP dashboard or the asyncio (Starlette) dashboard — the async
    handlers just read the snapshot methods, which take the lock briefly.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.updates_cache = None   # {"checked","items","any"}
        self.updates_checking = False
        # The bdtools commit this dashboard process loaded its code from. A
        # pull or sync moves the checkout under a running dashboard: the files
        # it reads each time (tools.yml) are the new ones, the Python it
        # imported is not. That mix kept offering IRMA 1.5.1 on SciComp
        # (2026-12-11) after the update that records it as impossible had run
        # with the new code, which records it where only the new code looks.
        self.loaded_head = _checkout_head()
        self.job = {"running": False, "done": False, "ok": None, "target": None, "log": []}

    # --- checking ----------------------------------------------------------
    def _check(self):
        cache = None
        try:
            items = []
            bd = check_bdtools_update()
            if bd:
                items.append(bd)
            items.extend(check_tool_updates())
            # Analysis packages (vsnp3, AMRFinderPlus, kraken2, …) are checked in
            # the same pass and reported in the same list. A new bioconda release
            # used to be invisible here: the tool checks compare git tags, and a
            # tool tag does not move when the science underneath it does.
            items.extend(package_update_records())
            # Environments behind their own spec: a release that declares a new
            # package moves no tag and no pin, so neither check above can see
            # it — the dashboard said "up to date" over an env that could not
            # import what the new code imports.
            items.extend(env_update_records())
            head = _checkout_head()
            cache = {"checked": True, "items": items,
                     "any": any(i["update_available"] for i in items),
                     # This process runs older code than the checkout holds:
                     # the page says to restart rather than trust its own list.
                     "code_moved": bool(self.loaded_head and head
                                        and head != self.loaded_head),
                     # Which verb the tool button will actually run here, so the
                     # banner's wording matches the command instead of always
                     # promising an environment rebuild (see tool_update_mode).
                     "update_mode": tool_update_mode(),
                     # Names whose remote couldn't be reached: the check ran
                     # blind for these, and the banner must say so instead of
                     # implying "up to date".
                     "check_failed": [i["name"] for i in items if i.get("check_failed")]}
        except Exception as exc:
            cache = {"checked": True, "items": [], "any": False,
                     "check_failed": ["all"], "error": str(exc)}
        finally:
            with self.lock:
                self.updates_checking = False
        with self.lock:
            self.updates_cache = cache

    def check_async(self, force=False):
        with self.lock:
            if self.updates_checking:
                return
            if self.updates_cache and self.updates_cache.get("checked") and not force:
                return
            self.updates_checking = True
        threading.Thread(target=self._check, daemon=True).start()

    def state(self):
        with self.lock:
            cache = self.updates_cache or {"checked": False, "items": [], "any": False}
            return dict(cache, checking=self.updates_checking)

    # --- applying ----------------------------------------------------------
    def apply(self, target, valid_targets):
        """Start a background update of `target` ('all', 'bdtools', a tool, or
        'packages:<tool|all>')."""
        if target not in valid_targets:
            return False, f"unknown update target: {target}"
        with self.lock:
            if self.job["running"]:
                return False, "an update is already running"
            self.job = {"running": True, "done": False, "ok": None, "target": target, "log": [],
                        "started": time.monotonic()}
        # Non-daemon by design: if the user presses Ctrl-C during an update,
        # Python waits for the checkout/environment operation instead of
        # orphaning it halfway through.
        threading.Thread(target=self._run, args=(target,), daemon=False).start()
        return True, None

    def _log(self, msg):
        with self.lock:
            self.job["log"].append(msg)
            if len(self.job["log"]) > 2000:
                self.job["log"] = self.job["log"][-2000:]

    def _run(self, target):
        # A LIST of commands, not one: moving tool code takes a different verb per
        # source kind (`update` for a managed checkout, `sync` for a site tree), and
        # a mixed deployment needs both. See tool_update_commands — hardcoding
        # `bdtools update` here is what made the button unusable on a site install.
        cmds = []
        if target == "bdtools":
            cmd = suite_update_command(self._log)   # logs its own $ line, or refuses
            cmds = [cmd] if cmd is not None else []
        elif target.startswith("packages:"):
            # "packages:<tool>" or "packages:all" — update the analysis packages in
            # a tool's env to the newest on their channel. A separate command, not
            # `update <tool>`: that one moves the GUI checkout to a new tag and
            # rebuilds, which is a different act with different risks.
            scope = target.split(":", 1)[1]
            cmds = [[BDTOOLS, "update-packages", scope]]
            self._log(f"$ bdtools update-packages {scope}")
            self._log("Installing into the tool's conda env — the solve can take "
                      "several minutes…")
        elif target.startswith("env:"):
            # "env:<tool>" or "env:all" — add what a tool's environment.yml
            # declares that its environment lacks (the installer's additive
            # --rebuild). Its own act: sync never touches an env, and update
            # touches only the managed checkouts it owns.
            cmds = env_update_commands(target.split(":", 1)[1], self._log)
        else:
            cmds = tool_update_commands(target, self._log)
            if not cmds:
                self._log("Nothing to run: no tool here may be moved by the "
                          "dashboard (see the notes above).")
        # Every command must succeed. One failure does NOT abort the rest: each
        # remaining tool is independent, and stopping early would leave the run
        # half-applied for reasons unrelated to those tools.
        ok = bool(cmds)
        with self.lock:
            self.job.setdefault("started", time.monotonic())
        for cmd in cmds:
            try:
                proc = subprocess.Popen(cmd, cwd=REPO_DIR, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, bufsize=1)
                for line in proc.stdout:
                    line = clean_log_line(line)
                    if line is not None:
                        self._log(line)
                if proc.wait() != 0:
                    ok = False
            except (OSError, subprocess.SubprocessError) as exc:
                self._log(f"ERROR: {exc}")
                ok = False
        with self.lock:
            storage = storage_block(self.job["log"])
        self._log("")
        self._log(finish_line(ok, storage))
        with self.lock:
            self.job["running"] = False
            self.job["done"] = True
            self.job["ok"] = ok
            self.job["storage"] = storage
            self.job["took"] = time.monotonic() - self.job["started"]
        self.check_async(force=True)  # refresh the banner after applying

    def job_status(self):
        with self.lock:
            j = self.job
            return {"running": j["running"], "done": j["done"], "ok": j["ok"],
                    "target": j["target"], "log": j["log"][-400:],
                    "storage": j.get("storage") or [],
                    # Seconds so far, or in all once done: the page counts from it.
                    "elapsed": int(j["took"] if "took" in j else
                                   time.monotonic() - j["started"] if "started" in j else 0)}
