#!/usr/bin/env python3
"""dashboard.py — a local landing page for the bioinformatic diagnostic tool suite.

Run via `bdtools dashboard [--port N] [--no-browser]`. There is no Open OnDemand
in local mode, so this is the equivalent home page: it lists the GUIs that are
installed on this machine and, when you pick one, starts that tool's own server
(`bdtools local <tool> --run-only --no-browser --port <free>`) and opens it.

Each tool runs as its own FastAPI/uvicorn app on its own localhost port (exactly
as `bdtools local` runs it); the dashboard is only a launcher + directory, so
there is no proxying and the tools behave identically to launching them by hand.

Dependency-free: standard library only (so it runs under any python3).
"""
import argparse
import html
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from urllib.request import urlopen

BIN_DIR = Path(__file__).resolve().parent
REPO_DIR = BIN_DIR.parent
BDTOOLS = str(BIN_DIR / "bdtools")
CONTROL_TOKEN = os.environ.get("BDTOOLS_CONTROL_TOKEN", "").strip() or secrets.token_urlsafe(32)
STATE_FILE = os.environ.get("BDTOOLS_DASHBOARD_STATE_FILE", "").strip()
ACTIVE_JOB_STATES = {"queued", "running", "stopping", "cancelling"}

# Host names this dashboard will answer to — the DNS-rebinding guard. The
# browser's same-origin policy keys on the NAME, so a page on evil.com whose DNS
# is re-pointed at 127.0.0.1 counts as same-origin here: no CORS preflight fires,
# GET /api/info hands over the control token, and POST /api/apply-updates then
# runs `bdtools update`. A rebound request still carries `Host: evil.com`, so
# checking it closes the hole. BOUND_HOST is added at startup so an operator who
# deliberately binds elsewhere is not locked out; BDTOOLS_ALLOWED_HOSTS adds more.
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
BOUND_HOST = ""


def _allowed_hosts():
    extra = os.environ.get("BDTOOLS_ALLOWED_HOSTS", "")
    allowed = set(_LOOPBACK_HOSTS)
    allowed |= {h.strip().lower() for h in extra.split(",") if h.strip()}
    if BOUND_HOST:
        allowed.add(BOUND_HOST.strip().lower())
    return allowed


def _host_allowed(header):
    """True when the request's Host names an address we expect to serve.

    An absent Host is allowed: HTTP/1.0 clients omit it, and a rebinding attack
    always sends one.
    """
    if not header:
        return True
    host = header.strip().lower()
    if host.startswith("["):                      # [::1]:8080
        host = host.partition("]")[0].lstrip("[")
    else:
        host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return host in _allowed_hosts()

# Display tables + subprocess/update helpers are shared with the proxy dashboard
# (bin/ood_dashboard/app.py) so the two can never drift apart.
sys.path.insert(0, str(BIN_DIR / "lib"))
from suite_common import (  # noqa: E402
    BLURB, CAVEAT, pretty, free_port, port_open, early_exit_message, list_tools, update_scope,
    tool_python, readiness_map, check_tool_updates, check_bdtools_update,
    write_dashboard_state, remove_dashboard_state, suite_update_command,
    clean_log_line,
    finish_line,
    storage_block,
    tool_checkout_version, package_map, package_update_records,
    tool_update_commands, tool_update_mode,
)


class Suite:
    """Tracks installed tools and any tool servers this dashboard has launched."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running = {}  # name -> {"port": int, "proc": Popen, "url": str}
        self.starting = {}  # name -> {"event": Event, "result": (url, error)}
        self.quiescing = False
        self.updating = set()
        self.tools = []    # [{"name","label","blurb","installed"}]
        # Update state: cached check + a single background apply job.
        self.updates_cache = None   # {"checked": bool, "items": [...], "any": bool}
        self.updates_checking = False
        self.update_job = {"running": False, "done": False, "ok": None,
                           "target": None, "log": []}
        self.refresh()

    def refresh(self):
        ready = readiness_map()
        pkgs = package_map(use_network=False)
        tools = []
        for name in list_tools():
            installed = tool_python(name) is not None
            r = ready.get(name)
            tools.append({
                "name": name,
                "label": pretty(name),
                "blurb": BLURB.get(name, ""),
                "caveat": CAVEAT.get(name, ""),
                "installed": installed,
                # The versions actually in use: GUI release + analysis packages.
                # Filesystem-only (git describe + conda-meta), no network.
                "version": tool_checkout_version(name) if installed else "",
                "packages": [
                    {"name": p["package"], "installed": p["installed"],
                     "latest": p["latest"], "update_available": p["update_available"],
                     "pin_target": p.get("pin_target", ""),
                     "held": p.get("held", False),
                     "held_reason": p.get("held_reason", ""),
                     "held_fix": p.get("held_fix", ""),
                     # See the OOD dashboard's copy of this list: the site's
                     # validated pin, and whether this env is on it.
                     "pinned": p.get("pinned", ""),
                     "pin_drift": p.get("pin_drift", False),
                     "pin_relation": p.get("pin_relation", "")}
                    for p in (pkgs.get(name, []) if installed else [])
                ],
                # ready is None when readiness is unknown (doctor unavailable or
                # tool has no spec); the UI only badges an explicit False.
                "ready": (r["ok"] if r else None) if installed else None,
                "issues": (r["issues"] if r else []) if installed else [],
                "notes": (r.get("notes", []) if r else []) if installed else [],
            })
        with self.lock:
            self.tools = tools

    def state(self):
        with self.lock:
            alive = {n: v for n, v in self.running.items() if v["proc"].poll() is None}
            running = {n: v["url"] for n, v in alive.items()
                       if port_open("127.0.0.1", v["port"])}
            # Drop only exited processes. A live process with a closed port is
            # still in startup and must remain tracked.
            for n, v in self.running.items():
                if n not in alive and v.get("log"):
                    v["log"].close()
            self.running = alive
            return [dict(
                        t,
                        running=running.get(t["name"]),
                        url=running.get(t["name"]),
                        starting=t["name"] in self.starting,
                        updating=(t["name"] in self.updating or "*" in self.updating),
                    )
                    for t in self.tools]

    def launch(self, name):
        with self.lock:
            if self.quiescing:
                return None, "the dashboard is shutting down or restarting"
            if name in self.updating or "*" in self.updating:
                return None, f"{name} is being updated; wait for the update to finish"
            cur = self.running.get(name)
            if cur and cur["proc"].poll() is None and port_open("127.0.0.1", cur["port"]):
                return cur["url"], None
            pending = self.starting.get(name)
            creator = pending is None
            if creator:
                pending = {"event": threading.Event(), "result": (None, "startup interrupted")}
                self.starting[name] = pending
        if not creator:
            if not pending["event"].wait(65):
                return None, "timed out waiting for the existing startup request"
            return pending["result"]

        result = (None, "startup interrupted")
        logf = None
        try:
            port = free_port()
            url = f"http://127.0.0.1:{port}/"
            logdir = Path(os.environ.get("BDTOOLS_HOME",
                          Path.home() / ".local/share/bdtools")) / "dashboard-logs"
            logdir.mkdir(parents=True, exist_ok=True)
            logf = open(logdir / f"{name}.log", "ab")
            out_from = logf.tell()  # where this launch's own output begins
            try:
                proc = subprocess.Popen(
                    [BDTOOLS, "local", name, "--run-only", "--no-browser", "--port", str(port)],
                    cwd=str(REPO_DIR), stdout=logf, stderr=logf,
                    start_new_session=True, env=os.environ.copy())
            except OSError as exc:
                result = (None, str(exc))
                return result
            with self.lock:
                self.running[name] = {
                    "port": port, "proc": proc, "url": url, "log": logf,
                }
            for _ in range(120):  # up to ~60s
                if proc.poll() is not None:
                    result = (None, early_exit_message(name, logf.name, out_from))
                    return result
                if port_open("127.0.0.1", port):
                    result = (url, None)
                    return result
                time.sleep(0.5)
            result = (None, "timed out waiting for the tool to start (first launch may still be building)")
            return result
        finally:
            with self.lock:
                pending["result"] = result
                pending["event"].set()
                self.starting.pop(name, None)
                failed = self.running.get(name) if result[0] is None else None
                if failed and failed.get("log") is logf:
                    self.running.pop(name, None)
            if failed:
                proc = failed["proc"]
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
            if result[0] is None and logf is not None:
                logf.close()

    def activity(self, names=None):
        active, errors = [], []
        with self.lock:
            entries = list(self.running.items())
        selected = set(names or dict(entries))
        for name, v in entries:
            if name not in selected:
                continue
            if v["proc"].poll() is not None:
                continue
            try:
                with urlopen(f"http://127.0.0.1:{v['port']}/api/jobs", timeout=5) as response:
                    jobs = json.loads(response.read().decode("utf-8"))
                if not isinstance(jobs, list):
                    raise ValueError("expected a JSON list")
                for job in jobs:
                    if str(job.get("status", "")).lower() in ACTIVE_JOB_STATES:
                        active.append({
                            "tool": name,
                            "id": str(job.get("id", "")),
                            "name": str(job.get("name", "")),
                            "status": str(job.get("status", "")),
                        })
            except Exception as exc:
                errors.append({"tool": name, "error": str(exc)})
        return {"safe": not active and not errors, "active": active, "errors": errors}

    def begin_quiesce(self, names=None):
        with self.lock:
            self.quiescing = True
            starting = list(self.starting.items())
        selected = set(names) if names is not None else None
        deadline = time.monotonic() + 65
        startup_errors = []
        for name, pending in starting:
            if selected is not None and name not in selected:
                continue
            remaining = max(0, deadline - time.monotonic())
            if not pending["event"].wait(remaining):
                startup_errors.append({
                    "tool": name, "error": "tool startup is still in progress",
                })
        if startup_errors:
            with self.lock:
                self.quiescing = False
            return {"safe": False, "active": [], "errors": startup_errors}
        snapshot = self.activity(names)
        if not snapshot["safe"]:
            with self.lock:
                self.quiescing = False
        return snapshot

    def stop_backends(self, names=None, grace=10):
        """Stop selected idle backends. `grace` is the SIGTERM budget for the whole
        set; the exit path passes a shorter one, because there a user is watching a
        "restarting…" spinner that cannot finish until this returns."""
        with self.lock:
            selected = set(names or self.running)
            entries = [(n, v) for n, v in self.running.items() if n in selected]
        for _, v in entries:
            if v["proc"].poll() is None:
                v["proc"].terminate()
        deadline = time.monotonic() + grace
        for _, v in entries:
            remaining = max(0, deadline - time.monotonic())
            try:
                v["proc"].wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                v["proc"].kill()
                try:
                    v["proc"].wait(timeout=3)
                except subprocess.TimeoutExpired:
                    # SIGKILLed but unreaped (uninterruptible I/O — a network
                    # volume is the usual cause). Do not block the caller on it.
                    pass
        with self.lock:
            for name, v in entries:
                self.running.pop(name, None)
                if v.get("log"):
                    v["log"].close()

    def prepare_update(self, target):
        if target == "bdtools":
            return {"safe": True, "active": [], "errors": []}
        names, marks = update_scope(target, self.running)
        snapshot = self.begin_quiesce(names)
        if not snapshot["safe"]:
            return snapshot
        self.stop_backends(names)
        with self.lock:
            self.updating = marks
            self.quiescing = False
        return snapshot

    def finish_update(self):
        with self.lock:
            self.updating.clear()
        self.refresh()

    # --- Updates -----------------------------------------------------------
    def check_updates(self):
        """Check bdtools + every tool for newer versions; cache and return it.
        Network-heavy (git ls-remote per tool) — always run in the background
        via check_updates_async so it never blocks the dashboard or launches."""
        try:
            items = []
            bd = check_bdtools_update()
            if bd:
                items.append(bd)
            items.extend(check_tool_updates())
            # Analysis packages too (see suite_common.package_update_records): a
            # new bioconda release does not move any git tag, so the tool checks
            # above cannot see it.
            items.extend(package_update_records())
            cache = {
                "checked": True,
                "items": items,
                "any": any(i["update_available"] for i in items),
                # Which verb the tool button runs here — `update` (managed
                # checkouts) or `sync` (a site deployment). Same key the proxy
                # dashboard's UpdateManager publishes; the shared page JS reads it.
                "update_mode": tool_update_mode(),
                # Names whose remote couldn't be reached — the check ran blind
                # for these; renderUpdates turns this into a visible warning.
                "check_failed": [i["name"] for i in items if i.get("check_failed")],
            }
        except Exception as exc:
            cache = {"checked": True, "items": [], "any": False,
                     "check_failed": ["all"], "error": str(exc)}
        finally:
            with self.lock:
                self.updates_checking = False
        with self.lock:
            self.updates_cache = cache
        return cache

    def check_updates_async(self, force=False):
        """Start the update check on a background thread (no-op if one is already
        running, or if we already have a result and force is False)."""
        with self.lock:
            if self.updates_checking:
                return
            if self.updates_cache and self.updates_cache.get("checked") and not force:
                return
            self.updates_checking = True
        threading.Thread(target=self.check_updates, daemon=True).start()

    def updates_state(self):
        with self.lock:
            cache = self.updates_cache or {"checked": False, "items": [], "any": False}
            return dict(cache, checking=self.updates_checking)

    def apply_updates(self, target):
        """Start a background update of `target` ('all', a tool name, or
        'bdtools'). Returns (started: bool, error: str|None)."""
        with self.lock:
            if self.update_job["running"]:
                return False, "an update is already running"
            self.update_job = {"running": True, "done": False, "ok": None,
                               "target": target, "log": []}
        # Keep the interpreter alive through Ctrl-C until the update finishes;
        # abandoning a checkout/environment rebuild mid-flight is unsafe.
        threading.Thread(target=self._run_update, args=(target,), daemon=False).start()
        return True, None

    def _log(self, msg):
        with self.lock:
            self.update_job["log"].append(msg)
            # keep the tail bounded
            if len(self.update_job["log"]) > 2000:
                self.update_job["log"] = self.update_job["log"][-2000:]

    def _run_update(self, target):
        # Command LIST, and the tool verb comes from suite_common — the same
        # resolution the proxy dashboard uses, so the two update paths cannot
        # disagree about refusing a dirty checkout OR about which of
        # `update`/`sync` may move a given tool's code.
        cmds = []
        if target == "bdtools":
            cmd = suite_update_command(self._log)
            cmds = [cmd] if cmd is not None else []
        elif target.startswith("packages:"):
            # The analysis packages inside an env, not the GUI checkout. See
            # bin/update-packages.sh: it re-applies local patches afterwards, which
            # a plain conda install would silently drop.
            scope = target.split(":", 1)[1]
            cmds = [[BDTOOLS, "update-packages", scope]]
            self._log(f"$ bdtools update-packages {scope}")
            self._log("Installing into the tool's conda env — the solve can take "
                      "several minutes…")
        else:
            cmds = tool_update_commands(target, self._log)
            if not cmds:
                self._log("Nothing to run: no tool here may be moved by the "
                          "dashboard (see the notes above).")
        ok = bool(cmds)
        for cmd in cmds:
            try:
                proc = subprocess.Popen(cmd, cwd=str(REPO_DIR), stdout=subprocess.PIPE,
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
            storage = storage_block(self.update_job["log"])
        self._log("")
        self._log(finish_line(ok, storage))
        with self.lock:
            self.update_job["running"] = False
            self.update_job["done"] = True
            self.update_job["ok"] = ok
            self.update_job["storage"] = storage
        # Refresh the update cache so the banner reflects the new state.
        self.check_updates_async(force=True)

    def update_status(self):
        with self.lock:
            j = self.update_job
            status = {"running": j["running"], "done": j["done"], "ok": j["ok"],
                      "target": j["target"], "log": j["log"][-400:],
                      "storage": j.get("storage") or []}
        if status["done"] and self.updating:
            self.finish_update()
        return status


SUITE = None


# Identity of THIS process, and whether it has agreed to exit. A restart hands one
# port from an outgoing process to an incoming one, and the page has to be able to
# tell which one answered it — polling for "any 200" made it reconnect to the
# process that was still on its way out. Kept in lock-step with the proxy
# dashboard's BOOT_ID/EXITING, since both serve the same PAGE.
BOOT_ID = f"{os.getpid()}-{int(time.time() * 1000)}"
EXITING = False
EXIT_STOP_GRACE = 3


def _stop_tools(grace=10):
    """Terminate every tool server this dashboard launched (best effort)."""
    if SUITE is None:
        return
    SUITE.stop_backends(grace=grace)


def _schedule_exit(code):
    """Stop the tools, then exit the process with `code` after the HTTP response
    has flushed. The `bdtools dashboard` supervisor loop reads the code: 42 =>
    relaunch (Restart), anything else => stop for good (Shut down)."""
    global EXITING
    EXITING = True

    def run():
        time.sleep(0.4)
        try:
            _stop_tools(grace=EXIT_STOP_GRACE)
        except Exception:
            pass          # never let a stubborn backend strand the restart
        remove_dashboard_state(STATE_FILE)
        os._exit(code)
    threading.Thread(target=run, daemon=True).start()


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="bdtools-dashboard" content="1">
<title>Bioinformatic Diagnostic Tools (bdtools)</title>
<script>
const THEME_KEY='bdtools-theme';
function preferredTheme(){
  try{const v=localStorage.getItem(THEME_KEY);if(['light','dark','system'].includes(v))return v;}catch(e){}
  return 'system';
}
function resolvedTheme(mode){
  return mode==='system'?(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'):mode;
}
function applyTheme(mode,persist=true){
  document.documentElement.dataset.theme=resolvedTheme(mode);
  document.documentElement.dataset.themeMode=mode;
  document.documentElement.style.colorScheme=resolvedTheme(mode);
  if(persist){try{localStorage.setItem(THEME_KEY,mode);}catch(e){}}
  document.querySelectorAll('[data-theme-choice]').forEach(b=>{
    const on=b.dataset.themeChoice===mode;b.setAttribute('aria-pressed',String(on));
  });
}
applyTheme(preferredTheme(),false);
matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change',()=>{
  if(document.documentElement.dataset.themeMode==='system')applyTheme('system',false);
});
addEventListener('storage',e=>{if(e.key===THEME_KEY)applyTheme(preferredTheme(),false);});
</script>
<style>
 /* ---- Tokens: graphite ink on warm-grey paper, one plum accent for Launch and a
    gentle green for Open/running. The dark set is declared twice on purpose:
    once for the theme the head script stamps on <html>, once for an un-stamped
    document following the OS (no JS yet, or the page saved to disk). Every
    colour on the page comes from these tokens; nothing is hard-coded for one
    theme, so a rule that looks right in light cannot go unreadable in dark. ---- */
 :root{
   --bg:#ece8e1;--card:#fffdfa;--soft:#e4dfd7;--hair:#dcd6cd;--line:#cfc8be;
   --ink:#26242a;--ink2:#4a474f;--muted:#64606a;
   --accent:#6d3a5a;--accent-hover:#5c2f4c;--accent-text:#6d3a5a;
   --accent2:#3f6b48;--accent2-hover:#355c3e;--button-ink:#fff;
   --disabled-bg:#dcd6ce;--disabled-ink:#5f5a55;
   --success-bg:#dfeadf;--success-ink:#2f5c3a;
   --warn-bg:#f5e6c4;--warn-ink:#6e4a10;--warn-line:#d7c39c;
   --drift-bg:#f8e4dc;--drift-line:#ebc4b6;--drift-ink:#8a3f2a;
   --danger-bg:#f9e7e4;--danger-line:#ecc9c4;--danger-ink:#8a3324;--err-ink:#a13c2e;
   --dev-bg:#f6eedf;--dev-ink:#6b4a1a;
   --setup-bg:#f7f1e6;--setup-line:#eadfca;--setup-ink:#6b4a1a;
   --code:#ece5d8;--log-bg:#26242a;--log-ink:#ece7e1;
   --shadow:0 1px 2px rgba(38,36,42,.08),0 14px 34px -14px rgba(38,36,42,.38);
   --pop-shadow:0 1px 2px rgba(38,36,42,.08),0 22px 60px -20px rgba(38,36,42,.45);
   --overlay:rgba(38,36,42,.7);
   /* Title and card headlines: ink shaded a touch lighter at the top of each
      letter, and one soft drop. No stroke and no highlight line — both soften
      the glyph edges, and crisp letters matter more than depth. The drop is a
      filter rather than text-shadow, because a gradient fill leaves text-shadow
      with nothing to shadow. */
   --title-grad:linear-gradient(180deg,#3b3841 0%,#1e1c21 100%);
   --title-depth:drop-shadow(0 2px 3px rgba(38,36,42,.22));
   --head-grad:linear-gradient(180deg,#34313a 0%,#232127 100%);
   --head-depth:drop-shadow(0 1px 2px rgba(38,36,42,.16));
 }
 html[data-theme="dark"]{
   --bg:#161412;--card:#2a2725;--soft:#363230;--hair:#3a3633;--line:#4a4541;
   --ink:#ece7e1;--ink2:#cbc4bc;--muted:#a59d94;
   --accent:#8b4f78;--accent-hover:#9c5c88;--accent-text:#d6a5c6;
   --accent2:#3f7a4b;--accent2-hover:#386b42;--button-ink:#fff;
   --disabled-bg:#3b3633;--disabled-ink:#aaa299;
   --success-bg:#233327;--success-ink:#a7d3ae;
   --warn-bg:#3d3218;--warn-ink:#ecc985;--warn-line:#635330;
   --drift-bg:#45281d;--drift-line:#66382a;--drift-ink:#f0b299;
   --danger-bg:#3a2626;--danger-line:#5a3a3a;--danger-ink:#efa9a2;--err-ink:#f0a09b;
   --dev-bg:#332c22;--dev-ink:#e3c68e;
   --setup-bg:#312a1f;--setup-line:#4a3f2c;--setup-ink:#e3c68e;
   --code:#38332f;--log-bg:#121110;--log-ink:#e4ddd5;
   --shadow:0 1px 2px rgba(0,0,0,.4),0 16px 40px -16px rgba(0,0,0,.75);
   --pop-shadow:0 1px 2px rgba(0,0,0,.3),0 22px 60px -18px rgba(0,0,0,.75);
   --overlay:rgba(18,17,16,.78);
   --title-grad:linear-gradient(180deg,#f8f4ee 0%,#d6cec3 100%);
   --title-depth:drop-shadow(0 2px 5px rgba(0,0,0,.55));
   --head-grad:linear-gradient(180deg,#f2ede6 0%,#d8d0c6 100%);
   --head-depth:drop-shadow(0 1px 3px rgba(0,0,0,.5));
 }
 @media (prefers-color-scheme: dark){
  html:not([data-theme="light"]){
   --bg:#161412;--card:#2a2725;--soft:#363230;--hair:#3a3633;--line:#4a4541;
   --ink:#ece7e1;--ink2:#cbc4bc;--muted:#a59d94;
   --accent:#8b4f78;--accent-hover:#9c5c88;--accent-text:#d6a5c6;
   --accent2:#3f7a4b;--accent2-hover:#386b42;--button-ink:#fff;
   --disabled-bg:#3b3633;--disabled-ink:#aaa299;
   --success-bg:#233327;--success-ink:#a7d3ae;
   --warn-bg:#3d3218;--warn-ink:#ecc985;--warn-line:#635330;
   --drift-bg:#45281d;--drift-line:#66382a;--drift-ink:#f0b299;
   --danger-bg:#3a2626;--danger-line:#5a3a3a;--danger-ink:#efa9a2;--err-ink:#f0a09b;
   --dev-bg:#332c22;--dev-ink:#e3c68e;
   --setup-bg:#312a1f;--setup-line:#4a3f2c;--setup-ink:#e3c68e;
   --code:#38332f;--log-bg:#121110;--log-ink:#e4ddd5;
   --shadow:0 1px 2px rgba(0,0,0,.4),0 16px 40px -16px rgba(0,0,0,.75);
   --pop-shadow:0 1px 2px rgba(0,0,0,.3),0 22px 60px -18px rgba(0,0,0,.75);
   --overlay:rgba(18,17,16,.78);
   --title-grad:linear-gradient(180deg,#f8f4ee 0%,#d6cec3 100%);
   --title-depth:drop-shadow(0 2px 5px rgba(0,0,0,.55));
   --head-grad:linear-gradient(180deg,#f2ede6 0%,#d8d0c6 100%);
   --head-depth:drop-shadow(0 1px 3px rgba(0,0,0,.5));
  }
 }

 /* ---- Base. System faces only: this page is served from compute nodes with no
    outbound network, so nothing here may be fetched. ---- */
 *{box-sizing:border-box}
 html{background:var(--bg)}
 body{margin:0;background:var(--bg);color:var(--ink);
   font:14.5px/1.5 -apple-system,"SF Pro Text","Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
   -webkit-font-smoothing:antialiased;transition:background .2s,color .2s}
 code,.vers,.ulog,.kpanel pre,.kpanel code{font-family:ui-monospace,"SF Mono",Menlo,Consolas,monospace}
 a{color:var(--accent-text)}
 a.foot{color:var(--accent-text)}
 :focus-visible{outline:2px solid var(--accent);outline-offset:2px}
 .wrap{max-width:1180px;margin:0 auto;padding:0 28px}
 @media (prefers-reduced-motion:reduce){*,*::before,*::after{transition:none!important;animation:none!important}}

 /* ---- Header: the page title and nothing else. The cards are the page; every
    control that is about the dashboard itself (appearance, this machine, the
    update state) lives in the page foot. ---- */
 header{padding:34px 0 2px}
 h1{margin:0;font-size:36px;font-weight:700;letter-spacing:-.022em;line-height:1.12;
   display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}
 /* The title text alone carries the shading and depth; the tag beside it stays plain. */
 h1 .ttl{background:var(--title-grad);-webkit-background-clip:text;background-clip:text;color:transparent;filter:var(--title-depth)}
 h1 .tag{font:600 12px/1 ui-monospace,"SF Mono",Menlo,Consolas,monospace;letter-spacing:.02em;
   color:var(--muted);background:var(--soft);border:1px solid var(--hair);border-radius:999px;padding:5px 9px;
   position:relative;top:-3px}
 header::after{content:"";display:block;width:56px;height:3px;border-radius:2px;background:var(--accent);margin-top:14px}
 .theme-switch{display:inline-flex;gap:1px;padding:2px;background:var(--soft);border:1px solid var(--hair);border-radius:8px}
 .theme-switch button{min-width:26px;padding:2px 6px;background:transparent;color:var(--muted);
   border-radius:6px;font-size:12px;line-height:1.1;box-shadow:none}
 .theme-switch button:hover{color:var(--ink);background:transparent}
 .theme-switch button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
 .theme-switch button[aria-pressed="true"]{background:var(--card);color:var(--ink);box-shadow:0 1px 3px rgba(0,0,0,.14)}
 .ctl{text-align:right}
 .host{color:var(--muted);font-size:12.5px;margin:0}
 .host b{color:var(--ink);font-weight:600}
 .ctlbtns{display:flex;gap:8px;justify-content:flex-end}
 /* Ghost buttons: the only filled accents on the page are Launch and Open. */
 .ctlbtns button{padding:5px 11px;font-size:12.5px;font-weight:550;background:transparent;
   border:1px solid var(--line);color:var(--ink2);border-radius:8px}
 .ctlbtns button:hover{background:var(--soft);color:var(--ink)}
 button.restart{color:var(--ink2)}
 button.shutdown{color:var(--danger-ink);border-color:var(--danger-line)}
 button.shutdown:hover{background:var(--danger-bg);color:var(--danger-ink)}

 /* ---- Buttons ---- */
 button{font:inherit;border:0;border-radius:8px;padding:7px 14px;cursor:pointer;
   background:var(--accent);color:var(--button-ink);font-weight:600;font-size:13.5px;line-height:1.3;
   transition:background .15s,color .15s}
 button:hover{background:var(--accent-hover)}
 button.open{background:var(--accent2)}
 button.open:hover{background:var(--accent2-hover)}

 /* ---- Status line under the header. Subtle by default (checking / up-to-date
    are one quiet line, so the dashboard is usable immediately); only
    'updates available' and 'could not reach the repositories' are banners. ---- */
 .updates{margin:14px 0 0;font-size:13px;color:var(--muted)}
 .updates:empty{display:none}
 .updates.checking{color:var(--muted)}
 .updates.current{color:var(--success-ink)}
 .updates.current a{color:inherit;text-decoration:underline;text-underline-offset:3px}
 .updates.blind{background:var(--drift-bg);border:1px solid var(--drift-line);color:var(--drift-ink);
   border-radius:12px;padding:12px 16px;font-size:13.5px;margin-top:14px}
 .updates.blind a{color:inherit;font-weight:600}
 .updates.avail{background:var(--warn-bg);border:1px solid var(--warn-line);color:var(--warn-ink);
   border-radius:12px;padding:12px 16px;font-size:13.5px;margin-top:14px}
 .updates.avail a{color:inherit}
 .updates .uhead{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
 .updates .utitle{font-weight:650}
 .updates ul{margin:8px 0 0;padding-left:18px}
 .updates .ustep{display:inline-flex;align-items:center;justify-content:center;
   min-width:16px;height:16px;margin-right:6px;padding:0 4px;border-radius:999px;
   background:rgba(128,128,128,.25);background:color-mix(in srgb,currentColor 18%,transparent);
   font-size:11px;font-weight:700;line-height:1}
 .updates .uarrow{margin:0 6px;opacity:.55;font-weight:700}
 .updates .ukind{font-size:11px;opacity:.75;border:1px solid currentColor;border-radius:999px;padding:0 5px;margin-left:4px;white-space:nowrap}
 .updates ul.usteps{list-style:none;padding-left:0}
 .updates li.ugroup{margin-top:6px;font-weight:650}
 .updates li.ugroup ul{font-weight:400;margin-top:2px}
 .updates li{margin:2px 0}
 .updates .uheldnote{border-bottom:1px dotted currentColor;cursor:help}
 .updates .upending{margin-top:6px;color:var(--muted)}
 .updates .umoved{margin:0 0 8px;padding:6px 10px;border-radius:8px;background:var(--drift-bg);
   border:1px solid var(--drift-line);color:var(--drift-ink)}
 .updates a.uheldnote{color:inherit;text-decoration:none;cursor:pointer}
 .updates .uactions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
 .updates button.u{background:var(--accent);color:var(--button-ink)}
 .updates button.u:hover{background:var(--accent-hover)}
 .updates button.link{background:transparent;color:inherit;padding:4px 6px;font-weight:600;text-decoration:underline;text-underline-offset:3px}
 .updates button.link:hover{background:transparent}
 .updates code,.urun code,.policy code,.setup code,.sessexp code,.obox code{background:var(--code);border-radius:5px;padding:1px 5px;font-size:12px}

 .urun{margin:14px 0 0;font-size:13px;color:var(--ink);background:var(--soft);border:1px solid var(--hair);border-radius:12px;padding:10px 14px}
 .urun .uclose{background:transparent;color:var(--accent-text);padding:2px 6px;font-weight:600}
 .urun .uclose:hover{background:transparent;text-decoration:underline}
 .urun .uhead{display:flex;align-items:center;justify-content:space-between;gap:12px}
 .urun .uclock{color:var(--muted);font-variant-numeric:tabular-nums;margin-left:6px}
 .ulog{margin-top:10px;background:var(--log-bg);color:var(--log-ink);border-radius:8px;padding:8px 10px;
   font-size:12px;line-height:1.45;max-height:220px;overflow:auto;white-space:pre-wrap}
 .udone{margin-top:8px;font-weight:600}
 /* An update that stopped for lack of room leads with how much, where and how
    much is there (bin/lib/storage.py's block), not with the log. */
 .ustorage{margin-top:4px;background:var(--danger-bg);border:1px solid var(--danger-line);color:var(--danger-ink);
   border-radius:10px;padding:10px 14px}
 .ustorage pre{margin:8px 0 0;font-weight:400;font-size:12px;line-height:1.45;white-space:pre-wrap;overflow-wrap:anywhere}
 /* Portal sign-in expired while the page sat open (OOD). Danger tokens, so no
    per-theme override is needed. */
 .sessexp{margin:14px 0 0;background:var(--danger-bg);border:1px solid var(--danger-line);color:var(--danger-ink);
   border-radius:12px;padding:12px 16px;font-size:13.5px}
 .sessexp button{margin-left:10px;background:var(--accent);color:var(--button-ink);padding:5px 12px;font-size:13px}

 /* ---- The grid: two wide columns, a menu of functions. Each card is itself a
    grid — text column left, a fixed action column right — so the Launch
    buttons form one spine down the page. Cards in a row share a height
    (align-items:stretch) so a short card beside one carrying a notice leaves
    no hole; align-content:start keeps the text at the top. ---- */
 .grid{display:grid;gap:14px;grid-template-columns:repeat(2,minmax(0,1fr));padding:22px 0 8px;align-items:stretch}
 .card{background:var(--card);border:1px solid var(--hair);border-radius:14px;
   padding:18px 20px 18px 22px;box-shadow:var(--shadow);
   display:grid;grid-template-columns:minmax(0,1fr) 160px;column-gap:20px;row-gap:0;
   align-content:start;transition:border-color .15s}
 .card:hover{border-color:var(--line)}
 /* The FUNCTION is the headline; the tool name and the version stamp sit
    beneath it. order: values make placement independent of the template's
    element order, so the card reads the same whichever way load() emits it. */
 .card .blurb{order:1}.card .name{order:2}.card .vers{order:3}.card .row{order:4}
 .card .dev{order:5}.card .setup{order:6}.card .plat{order:7}.card .err{order:8}
 .blurb .nowrap{white-space:nowrap}  /* SARS-CoV-2 never breaks at its hyphen */
 .card .blurb{grid-column:1;font-size:19px;line-height:1.28;font-weight:600;letter-spacing:-.012em;text-wrap:balance;
   color:transparent;background:var(--head-grad);-webkit-background-clip:text;background-clip:text;filter:var(--head-depth)}
 .card .name{grid-column:1;margin-top:5px;font-size:13.5px;font-weight:500;color:var(--ink2)}
 .card .name .qual{color:var(--muted);font-weight:400}
 .card .name .qual::before{content:"·";margin:0 6px;opacity:.6}
 /* The version stamp: small, monospace, tabular — provenance, not clutter. */
 .vers{grid-column:1;margin-top:9px;font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums;
   display:flex;flex-wrap:wrap;align-items:center;gap:4px 5px;line-height:1.5}
 .vers .vtool{font-weight:650;color:var(--ink2)}
 .vers .vsep{opacity:.5}
 .vers .vpkg{display:inline-flex;align-items:center;gap:5px;white-space:nowrap} /* a package and its badges wrap as one unit */
 .vers .vnew{color:var(--warn-ink);background:var(--warn-bg);border-radius:999px;padding:0 7px;font-weight:650}
 .vers .vheld{color:var(--ink2);background:var(--soft);border-radius:999px;padding:0 7px;border:1px solid var(--hair)}
 /* Off the validated pin — a correctness statement, not an update offer, so it
    reads as a warning rather than as the muted "held" note beside it. */
 .vers .vdrift{color:var(--drift-ink);background:var(--drift-bg);border:1px solid var(--drift-line);border-radius:999px;padding:0 7px;font-weight:650}
 /* Action column: fixed width, top-right, pill then button. */
 .card .row{grid-column:2;grid-row:1/span 3;align-self:start;justify-self:end;
   display:flex;flex-wrap:wrap;align-items:center;align-content:flex-start;justify-content:flex-end;gap:6px 10px;margin-top:1px}
 .pill{font-size:11.5px;font-weight:550;letter-spacing:.01em;padding:3px 9px;border-radius:999px;
   background:var(--soft);color:var(--ink2);white-space:nowrap}
 .pill.on{background:var(--success-bg);color:var(--success-ink)}
 .pill.warn{background:var(--warn-bg);color:var(--warn-ink)}
 /* Full-width strips beneath the headline row; they never break the two-column rhythm. */
 .card .dev,.card .setup,.card .plat,.card .err{grid-column:1/-1}
 /* Development notice: honest caution, not an error, so it is amber rather than red. */
 .dev{margin-top:14px;background:var(--dev-bg);color:var(--dev-ink);border-radius:9px;padding:9px 12px;font-size:12.5px;line-height:1.5}
 .dev b{color:inherit;font-weight:650}
 .setup{margin-top:14px;background:var(--setup-bg);border:1px solid var(--setup-line);border-radius:9px;padding:9px 12px;font-size:12.5px;color:var(--setup-ink);line-height:1.5}
 .setup b{color:inherit;font-weight:650}
 .setup code{font-size:11.5px;user-select:all;word-break:break-all}
 .plat{margin-top:12px;font-size:12.5px;color:var(--muted);font-style:italic}
 .err{margin-top:10px;color:var(--err-ink);font-size:12.5px}
 .err:empty{display:none}
 /* Nine is odd. The last card of an odd count takes the whole row ONLY when it
    carries a development notice, which then moves into the space the tenth
    card would have held; a notice-less odd card keeps its width. */
 @media (min-width:760px){
   .grid>.card:last-child:nth-child(odd):has(.dev){grid-column:1/-1;grid-template-columns:minmax(0,1fr) minmax(0,1fr) 160px;column-gap:24px}
   .grid>.card:last-child:nth-child(odd):has(.dev) .row{grid-column:3}
   .grid>.card:last-child:nth-child(odd):has(.dev) .dev{grid-column:2;grid-row:1/span 3;margin-top:0;align-self:start}
 }
 /* Below 1100 the action block stacks (pill over button) in a narrow column so
    the headline keeps its width. */
 @media (max-width:1100px){
   .card{grid-template-columns:minmax(0,1fr) 110px;column-gap:16px}
   .card .row{flex-direction:column;align-items:flex-end;gap:6px}
   .grid>.card:last-child:nth-child(odd):has(.dev){grid-template-columns:minmax(0,1fr) minmax(0,1fr) 110px}
 }
 @media (max-width:759px){
   .grid{grid-template-columns:1fr}
   .card{grid-template-columns:minmax(0,1fr) auto;column-gap:14px;padding:16px 16px 16px 18px}
   .card .row{gap:8px}
   .card .blurb{font-size:18px}
   .wrap{padding:0 18px}
 }

 .recheck{margin:6px 0 0;font-size:13px}
 .recheck button{background:transparent;color:var(--accent-text);padding:4px 0;font-weight:600}
 .recheck button:hover{background:transparent;text-decoration:underline}
 .note{margin:8px 0 0;color:var(--muted);font-size:13px}
 .note:empty{display:none}

 /* ---- Software version policy: one quiet line at the foot of the page. The
    full text and the badge legend open ABOVE it while the pointer or keyboard
    focus is on the line, and a click pins them (Escape, another click, or a
    click elsewhere unpins) — so what a mouse hovers, a keyboard and a touch
    screen can reach too. Visibility is driven by ONE attribute, data-open,
    which the script sets from hover, focus and click alike (see setPolicy):
    a CSS :hover path of its own would let the panel stand open while
    aria-expanded said otherwise. The panel abuts the line (bottom:100%, no
    gap) so the pointer can travel from the line into the text; its height is
    capped to the room above the line (--pol-room, measured at each opening),
    or it opens below when there is almost none, because a box pushed above
    the top of the document cannot be scrolled to. ---- */
 /* ---- Page foot: the update state, the run log and the kept-updates panel,
    then one bar with the version-policy line on the left and the appearance
    switch and machine controls on the right — everything about the dashboard
    itself, below the tools it is about. ---- */
 footer.foot{margin:28px 0 44px}
 .foot .updates{margin-top:0}
 /* Row 1: the update state, with this machine's Restart / Shut down beside it
    (the banner itself says "use Restart dashboard after each one"). Row 2, under
    a hairline: the version-policy line and the machine's name. Row 3: the
    appearance switch alone, bottom right. */
 .footrow{display:flex;align-items:flex-start;justify-content:space-between;gap:20px;flex-wrap:wrap}
 .footrow .updates{flex:1 1 320px;min-width:0}
 .footbar{display:flex;align-items:baseline;justify-content:space-between;gap:20px;flex-wrap:wrap;
   margin-top:22px;padding-top:16px;border-top:1px solid var(--hair)}
 .themerow{display:flex;justify-content:flex-end;margin-top:14px}
 .polfoot{margin:0}
 .pol{position:relative;display:inline-block}
 .poltrig{background:transparent;color:var(--muted);font-weight:500;font-size:12.5px;padding:10px 0 2px;
   border-radius:4px;text-decoration:underline dotted;text-decoration-color:var(--line);text-underline-offset:4px}
 .poltrig:hover,.pol[data-open="true"] .poltrig{background:transparent;color:var(--ink);text-decoration-color:var(--muted)}
 .pol .policy{display:none;position:absolute;left:0;bottom:100%;margin:0;z-index:30;
   width:min(900px,calc(100vw - 56px));max-height:min(78vh,760px,var(--pol-room,760px));overflow:auto;
   background:var(--card);border:1px solid var(--hair);border-radius:14px;padding:22px 26px 20px;
   box-shadow:var(--pop-shadow);text-align:left}
 .pol[data-open="true"] .policy{display:block}
 .pol[data-flip="true"] .policy{bottom:auto;top:100%}
 .policy h2{margin:0 0 8px;font-size:15px;font-weight:650;letter-spacing:-.005em}
 .policy p{margin:6px 0;color:var(--ink2);font-size:13.5px;line-height:1.6;max-width:92ch}
 .policy .plegend{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:0;margin:14px 0 6px;font-size:13.5px;align-items:baseline}
 .policy .plegend>*{padding:8px 0;border-top:1px solid var(--hair)} /* gap:0 so each row rule runs unbroken */
 .policy .plegend .vers{font-size:12px;white-space:nowrap;margin:0;grid-column:1;color:var(--ink2);padding-right:18px}
 .policy .plegend div{color:var(--ink2);line-height:1.55}
 .policy .pfoot{margin-top:10px;font-size:12.5px;color:var(--ink2)}
 .policy code{font-size:12px}
 /* Wide: prose on the left, legend on the right, so the panel is filled by design. */
 @media (min-width:900px){
   .pol[data-open="true"] .policy{display:grid;
     grid-template-columns:minmax(0,1fr) minmax(0,1.25fr);grid-template-rows:auto auto 1fr;column-gap:44px;align-items:start}
   .policy h2{grid-column:1/-1}
   .policy p{grid-column:1}
   .policy .plegend{grid-column:2;grid-row:2/span 2;margin:6px 0 0}
   .policy .pfoot{grid-column:1;align-self:start}
 }

 /* ---- Kept-updates panel (a report-only tool has a newer release). It renders
    at the foot of the page in #keptPanelHost, NOT inside .updates, so these
    rules are deliberately not descendant-scoped — it would lose every one of
    them the moment it moved out of the banner. ---- */
 .kpanel{margin:18px 0 2px;padding:14px 18px;border:1px solid var(--hair);border-radius:12px;
   background:var(--soft);color:var(--ink);font-size:13px;line-height:1.55}
 .kpanel table{border-collapse:collapse;margin:6px 0}
 .kpanel td{padding:3px 18px 3px 0;white-space:nowrap}
 .kpanel code{background:var(--code);border-radius:5px;padding:1px 5px;font-size:12px;user-select:all}
 .kpanel pre{background:var(--card);border:1px solid var(--hair);border-radius:8px;
   padding:8px 10px;margin:6px 0;overflow-x:auto;font-size:12.5px;user-select:all}
 .kpanel p{margin:8px 0;color:var(--ink2)}
 .kpanel .ktitle{display:flex;align-items:baseline;gap:10px;font-weight:650;font-size:14px;margin-bottom:4px;color:var(--ink)}
 .kpanel .ktitle a{margin-left:auto;font-weight:400;font-size:13px}
 .kmuted{color:var(--muted)}

 /* ---- Overlay (restart / shutdown) ---- */
 .overlay{position:fixed;inset:0;background:var(--overlay);display:flex;align-items:center;justify-content:center;z-index:999}
 .obox{background:var(--card);border-radius:16px;padding:28px 32px;max-width:460px;text-align:center;box-shadow:0 8px 40px rgba(0,0,0,.3)}
 .obox h2{margin:14px 0 8px;font-size:19px}
 .obox p{margin:0;color:var(--muted);font-size:14px;line-height:1.5}
 .obox code{user-select:all}
 .ospin{width:34px;height:34px;border:3px solid var(--hair);border-top-color:var(--accent);border-radius:50%;margin:0 auto;animation:spin 1s linear infinite}
 .ospin.done{animation:none;border:0;font-size:34px;line-height:34px;width:auto;height:auto}
 @keyframes spin{to{transform:rotate(360deg)}}

 /* ---- Disabled outranks every button variant above (Open, the banner's step
    buttons, Reload), by specificity and by coming last: a button reading
    Starting… or Updating… must never keep its accent ground under the muted
    disabled ink, which is what made an Open button being clicked unreadable. ---- */
 button:disabled,button:disabled:hover,button.open:disabled,button.open:disabled:hover,
 .updates button.u:disabled,.updates button.u:disabled:hover,.sessexp button:disabled{
   background:var(--disabled-bg);color:var(--disabled-ink);cursor:not-allowed}
 /* Questions the page draws itself (askOnPage), in place of confirm()/alert(). */
 .askback{position:fixed;inset:0;background:var(--overlay);display:flex;align-items:center;justify-content:center;z-index:1000;padding:16px}
 .askbox{background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:14px;padding:20px 24px;width:100%;max-width:520px;max-height:calc(100vh - 32px);overflow:auto;box-shadow:0 8px 40px rgba(0,0,0,.3)}
 .askbox h2{margin:0 0 8px;font-size:17px}
 .askbox p{margin:0 0 16px;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.5;font-size:14px}
 .askrow{display:flex;gap:8px;justify-content:flex-end}
</style></head><body>
<div class="wrap">
<header><h1><span class="ttl">Bioinformatic Diagnostic Tools</span> <span class="tag">bdtools</span></h1></header>
<div id="overlay" class="overlay" style="display:none"><div class="obox">
  <div class="ospin" id="ospin"></div>
  <h2 id="otitle"></h2><p id="omsg"></p>
</div></div>
<!-- The expired-sign-in notice stays ABOVE the cards: it is the one thing on
     this page that has to interrupt, because until the reader acts on it
     nothing below is live any more. -->
<div id="sessexp" class="sessexp" style="display:none"></div>
<div id="grid" class="grid"></div>
<p class="recheck" id="recheck" style="display:none"><button onclick="recheck(this)">↻ Re-check readiness</button></p>
<p class="note" id="note"></p>

<!-- Everything that is about the dashboard itself rather than about a tool
     lives below the tools: the update state, the update log, the kept-updates
     directions, the version policy, the appearance switch and this machine's
     controls. The cards are what the page is for; the rest waits underneath. -->
<footer class="foot">
<div class="footrow">
<div id="updates" class="updates"></div>
<div class="ctl" id="ctl" style="display:none"><div class="ctlbtns">
  <button class="restart" onclick="restartDash()">↻ Restart dashboard</button>
  <button class="shutdown" onclick="shutdownDash()">⏻ Shut down</button>
</div></div>
</div>
<!-- The run panel lives OUTSIDE #updates on purpose. An update run ends by
     re-checking, which repaints #updates — and when the log lived in there, the
     repaint would have thrown away the record of what just happened. Separating
     them is what lets the banner go quiet the moment a run finishes while the
     log stays on screen until it is dismissed. -->
<div id="urun" class="urun" style="display:none"></div>
<!-- The "how to take an update" panel renders HERE rather than inside
     #updates. It is a page of prose about a decision that is made rarely; the
     banner keeps the one-line notice and a link down to this panel. -->
<div id="keptPanelHost"></div>
<div class="footbar">
<!-- Software version policy — the formal statement of what the badges above
     mean and why versions here move deliberately. One line; the text opens
     above it on hover, focus or click (see .pol in the stylesheet and
     setPolicy() below). A reference that is read once a month should not
     compete with the tools that are used every day. -->
<div class="polfoot"><div class="pol" id="pol" data-open="false">
  <button class="poltrig" id="poltrig" type="button" aria-expanded="false" aria-controls="policy"
          onclick="togglePolicy()">Software version policy</button>
  <section class="policy" id="policy" aria-labelledby="policy-title">
  <h2 id="policy-title">Software version policy</h2>
  <p>Every analysis package in this suite runs at a <b>version pin</b> — the exact release this
  laboratory has validated, recorded in the suite manifest. Nothing updates itself: the versions
  that produced your previous results stay in place until an administrator deliberately moves
  them, validates the change, and records the new pin in the shared manifest. A pin changed on
  one machine only is undone by that machine's next pull. Each tool card above states the
  versions in use, so what produced a result is always in view.</p>
  <div class="plegend">
    <span class="vers"><span class="vnew">↑ 1.3.5</span></span>
    <div>A newer release has been published upstream. Informational only — it is adopted when the
    laboratory chooses to validate it, not before.</div>
    <span class="vers"><span class="vheld">held (2.17.1)</span></span>
    <div>A newer release exists that this environment cannot take in place (a dependency conflict,
    or no build for this platform). The installed version is the correct, supported one here; the
    hold is deliberate and recorded, and is revisited when upstream resolves the conflict.</div>
    <span class="vers"><span class="vdrift">ahead of pin 3.36</span></span>
    <div>This environment runs a newer release than the validated pin, usually from a package
    update made on this machine whose pin never reached the shared manifest. The tool still runs.
    Either record the newer release as the pin in the shared manifest, or return to the pin; the
    badge's tooltip gives both commands.</div>
    <span class="vers"><span class="vdrift">behind pin 2.17.1</span></span>
    <div>This environment runs an older release than the validated pin, usually because it was
    built before the pin moved. The tool still runs; rebuilding it reaches the pin, and the
    badge's tooltip gives the command.</div>
    <span class="vers">no badge</span>
    <div>The installed version matches the validated pin — current, as this laboratory defines it.</div>
  </div>
  <p class="pfoot">A pin is a quality control, not a limitation: every machine in the laboratory
  producing the same result from the same versions outranks running the newest release. Routine
  health checks: <code>bin/bdtools doctor</code> · safe automated repairs: <code>bin/bdtools fix</code>
  (it never changes a version).</p>
  </section>
</div></div>
<div class="host" id="host" style="display:none"></div>
</div>
<div class="themerow">
  <div class="theme-switch" role="group" aria-label="Appearance">
    <button data-theme-choice="light" aria-label="Use light theme" title="Light" onclick="applyTheme('light')">☀</button>
    <button data-theme-choice="system" aria-label="Use system theme" title="System" onclick="applyTheme('system')">◐</button>
    <button data-theme-choice="dark" aria-label="Use dark theme" title="Dark" onclick="applyTheme('dark')">☾</button>
  </div>
</div>
</footer>
</div>
<script>
applyTheme(document.documentElement.dataset.themeMode||'system',false);
function esc(s){return String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
// The panel lives at the foot of the page and the notice that mentions it is at
// the top, so the top link is a JUMP, not a toggle: hiding something the reader
// cannot see reads as a dead link (which is how this line's directions went
// unnoticed twice before). Hiding is offered on the panel itself, where the
// thing being hidden is on screen.
function jumpToKeptPanel(ev){
  if(ev) ev.preventDefault();
  const p=document.getElementById('keptPanel');
  if(!p) return;
  p.style.display='block';
  if(p.scrollIntoView) p.scrollIntoView({behavior:'smooth', block:'start'});
}
function toggleKeptPanel(ev){
  if(ev) ev.preventDefault();
  const p=document.getElementById('keptPanel');
  const t=document.getElementById('keptToggle');
  if(!p) return;
  const showing = p.style.display !== 'none';
  p.style.display = showing ? 'none' : 'block';
  if(t) t.textContent = showing ? 'Show me how' : 'Hide';
}
// Never leave a stale panel at the foot of the page: renderUpdates repaints on
// every poll, and a tool that has just been updated (or a check that came back
// blind) must not leave its instructions standing.
function setKeptPanel(html){
  const host=document.getElementById('keptPanelHost');
  if(host) host.innerHTML = html || '';
}
let controlToken='';
let bootId='';          // identity of the dashboard process we are talking to
async function ensureControl(){
  if(controlToken) return controlToken;
  const r=await fetch('./api/info',{cache:'no-store'});
  if(!r.ok) throw new Error('could not obtain dashboard control token');
  const d=await r.json(); controlToken=d.control_token||''; bootId=d.boot_id||'';
  return controlToken;
}
// Questions the page draws itself, in place of confirm() / alert(). A browser
// may decline to show those and then answers "cancelled" without showing
// anything, so Update, Restart and Shut down quietly did nothing and their
// errors said nothing (2026-11-18). Questions queue and show one at a time.
// askOnPage({message, okLabel}) -> true/false; {notice:true} -> OK only.
const askQueue=[];
function askOnPage({title='',message='',okLabel='OK',cancelLabel='Cancel',notice=false}={}){
  return new Promise(resolve=>{
    askQueue.push({title,message:String(message),okLabel,cancelLabel,notice,resolve});
    if(askQueue.length===1) showAsk();
  });
}
function showAsk(){
  const a=askQueue[0]; if(!a) return;
  const back=document.createElement('div'); back.className='askback';
  const box=document.createElement('div'); box.className='askbox';
  box.setAttribute('role',a.notice?'alertdialog':'dialog'); box.setAttribute('aria-modal','true');
  if(a.title){ const h=document.createElement('h2'); h.textContent=a.title; box.appendChild(h); }
  const p=document.createElement('p'); p.textContent=a.message; box.appendChild(p);
  const row=document.createElement('div'); row.className='askrow';
  const ok=document.createElement('button'); ok.textContent=a.okLabel; row.appendChild(ok);
  let cancel=null;
  if(!a.notice){ cancel=document.createElement('button'); cancel.textContent=a.cancelLabel; row.appendChild(cancel); }
  box.appendChild(row); back.appendChild(box); document.body.appendChild(back);
  function onKey(e){ if(e.key==='Escape'){ e.preventDefault(); done(false); } }
  function done(v){
    document.removeEventListener('keydown',onKey,true);
    back.remove(); askQueue.shift();
    a.resolve(a.notice?true:!!v);
    showAsk();
  }
  document.addEventListener('keydown',onKey,true);
  ok.onclick=()=>done(true);
  if(cancel) cancel.onclick=()=>done(false);
  back.addEventListener('mousedown',e=>{ if(e.target===back && !a.notice) done(false); });
  ok.focus();
}
async function controlFetch(url,options={}){
  const token=await ensureControl();
  const headers=new Headers(options.headers||{});
  if(token) headers.set('X-Bdtools-Control',token);
  return fetch(url,{...options,headers});
}
function setupBlock(t){
  // Installed but not runnable yet: list what's missing + the fix commands.
  if(!t.installed || t.ready!==false || !(t.issues&&t.issues.length)) return '';
  // Not every finding has a command. An installed-but-broken import whose
  // traceback names no package to move is diagnosed by its label alone (the
  // error text IS the answer), and rendering an empty <code> for it looked like
  // a fix that had gone missing.
  const items = t.issues.map(i=>{
    const label = `• ${esc(i.label)}`;
    return `<div>${i.fix ? `${label} — <code>${esc(i.fix)}</code>` : label}</div>`;
  }).join('');
  return `<div class="setup"><b>Needs setup before it can run:</b>${items}</div>`;
}
function noteBlock(t){
  // Platform limitations (e.g. a step unavailable on macOS) — informational.
  if(!t.installed || !(t.notes&&t.notes.length)) return '';
  return `<div class="plat">${t.notes.map(n=>'⚠ '+esc(n)).join('<br>')}</div>`;
}
function devBlock(t){
  // Static development notice — the tool is not yet validated for diagnostic use.
  if(!t.caveat) return '';
  return `<div class="dev"><b>⚠ Development status:</b> ${esc(t.caveat)}</div>`;
}
// name -> {latest, newer, offered}, filled from the update check. Kept here rather
// than served with /api/tools because working it out needs a `git ls-remote` per
// tool: the card grid must stay instant, so it picks this up on its next redraw.
const releaseInfo = {};
function heldTitle(p){
  // Reason first, remedy second, and never a remedy that cannot help: a package
  // held because no build exists for this OS is not fixed by rebuilding anything.
  const why = p.held_reason
    || (p.latest + " exists, but this environment cannot take it.");
  return p.held_fix ? why + "\\nTo take it, rebuild the environment: " + p.held_fix : why;
}
function versionBlock(t){
  // What is actually running: the GUI release, then the analysis packages that
  // produce the results. Shown on every installed card, always — not only when an
  // update exists. "Which vsnp3 wrote this report?" is a question a diagnostic user
  // has to be able to answer from the tool itself, and it used to require listing
  // conda-meta by hand.
  if(!t.installed) return '';
  const bits = [];
  if(t.version){
    // The GUI release, and — when one exists that we are deliberately not
    // installing — the newer tag, stated plainly. "I want to see when there is a
    // newer version available" is a separate need from being offered a button,
    // and the card is where it belongs.
    const rel = releaseInfo[t.name];
    const newer = (rel && rel.newer && rel.latest)
      ? `<span class="vheld" title="${esc(rel.offered
          ? "A newer release is available; the update banner offers it."
          : "tools.yml keeps this tool at the version you validated (updates: report). "
            + "To move it deliberately:\\n    bin/bdtools update " + t.name
            + " --allow-report-only")}">${esc(rel.latest)} available</span>`
      // Site deployment: a release past the tools.yml pin. Nothing here can
      // install it — sync stops at the pin — so it is named, not offered.
      : (rel && rel.unpinned)
        ? `<span class="vheld" title="${esc(rel.unpinned + " is released but not pinned yet. "
            + "It arrives when bdtools is updated.")}">${esc(rel.unpinned)} not pinned yet</span>`
        : '';
    bits.push(`<span class="vtool" title="GUI release">${esc(t.version)}</span>${newer}`);
  }
  for(const p of (t.packages||[])){
    if(!p.installed) continue;
    // Held: a newer release exists but this env cannot take it. Shown as held
    // rather than as an available update — a badge offering an upgrade that always
    // fails is worse than no badge. This badge is where the reason lands once the
    // banner goes quiet, so it names the newer version and carries the recorded
    // reason (and the remedy, when there is one) rather than pointing vaguely at
    // tools.yml — which was the wrong answer whenever the hold came from a solve
    // that was tried on this machine.
    // Behind its pin, the update goes to the pin (packages.py pin_target), so
    // the arrow names the pin, as the banner does.
    const up = p.update_available
      ? (p.pin_target
          ? `<span class="vnew" title="the version tools.yml pins; the newest on the channel is ${esc(p.latest)}">↑${esc(p.pin_target)}</span>`
          : `<span class="vnew" title="newest on the channel: ${esc(p.latest)}">↑${esc(p.latest)}</span>`)
      : (p.held && p.latest && p.latest !== p.installed
          ? `<span class="vheld" title="${esc(heldTitle(p))}">held (${esc(p.latest)})</span>`
          : '');
    // OFF THE VALIDATED PIN. Not the same statement as "an update exists": this
    // env is not running the version tools.yml records, so results here are not
    // the version the lab validated. It stayed invisible while an env built at
    // vsnp3 3.16 sat behind a pin of 3.35 — the card showed "3.16" and nothing
    // said what it should have been. Shown even when the package is also held,
    // because "held" explains the newest release, not the missing pin.
    // AHEAD and BEHIND have opposite remedies, so they get different words and
    // different advice. An env ahead of its pin is usually a package update made
    // on this machine whose pin never reached the shared tools.yml (a pull puts
    // the shared pins back) — Ames ran vsnp3 3.37 under "≠ pinned 3.36", and the
    // rebuild advice would have quietly downgraded it. A backend that predates
    // pin_relation gets the old, undirected badge.
    const rel = p.pin_drift && p.pinned ? (p.pin_relation || 'differs') : '';
    const drift = rel === 'ahead'
      ? `<span class="vdrift" title="tools.yml pins ${esc(p.pinned)}; this environment has the newer ${esc(p.installed)}, usually from a package update made on this machine whose pin never reached the shared tools.yml. To keep ${esc(p.installed)}: change the pin in the shared tools.yml, push, then run bin/bdtools pull here. To go back to ${esc(p.pinned)}: bin/bdtools update-packages ${esc(t.name)} --to ${esc(p.name)}=${esc(p.pinned)}">ahead of pin ${esc(p.pinned)}</span>`
      : rel
        ? `<span class="vdrift" title="tools.yml pins ${esc(p.pinned)}; this environment has ${esc(p.installed)}. Results here are not from the version this site validated. ${p.pin_target ? `Update conda packages moves it to ${esc(p.pin_target)}.` : `Rebuild the env to get the pin: bin/bdtools install ${esc(t.name)} --fresh`}">${rel === 'behind' ? 'behind pin' : '≠ pinned'} ${esc(p.pinned)}</span>`
        : '';
    bits.push(`${esc(p.name)} ${esc(p.installed)}${up}${drift}`);
  }
  if(!bits.length) return '';
  // Each entry — the release, or a package with its badges — is one non-wrapping
  // unit (.vpkg) that carries the separator INTRODUCING it, so when the stamp
  // wraps, the dot moves to the next line with the package rather than hanging
  // at the end of the one before.
  return `<div class="vers">${bits.map((b, i) =>
    `<span class="vpkg">${i ? '<span class="vsep">·</span>' : ''}${b}</span>`).join('')}</div>`;
}
// tool -> launch-time warning, or why the launch failed. Kept OUTSIDE load() so
// it survives the 5s re-render: a missing vendored dependency only bites once an
// analysis runs, so a message that flashes and vanishes is worse than none.
// A FAILED launch flashed and vanished for exactly that reason: act() wrote the
// error into the card and then called load(), which redrew the card empty in the
// same click. On Ames that read as "vSNP clicks and nothing happens" (2026-11-04).
// Plain text; esc() at render.
const launchWarn = {};
// The portal's SSO session has its own lifetime, independent of both the Slurm
// allocation and this dashboard's token, and it can lapse while this page sits
// open. When it does, every poll below comes back as the identity provider's
// HTML login page instead of JSON. Before this, that surfaced as an unhandled
// rejection inside load(): the 5s interval kept firing and kept failing, so the
// grid froze with stale cards and said nothing — indistinguishable from a hung
// dashboard. Name it instead, and offer the one thing that fixes it: a real
// navigation, which can carry the SSO round trip that a fetch() cannot.
//
// Two consecutive failures, not one, so a transient blip stays silent. A 5xx is
// reported as a server problem rather than a sign-in one, because telling
// someone to log in again when the backend threw would send them the wrong way.
let apiFailStreak = 0;
function lapseKind(r){
  if(r.status === 401 || r.status === 403) return 'auth';
  if(r.status >= 500) return 'net';
  if(!(r.headers.get('content-type')||'').includes('json')) return 'auth';
  return '';
}
function showSessionNotice(kind){
  apiFailStreak++;
  if(apiFailStreak < 2) return;          // one miss is noise, not news
  const el = document.getElementById('sessexp');
  if(!el) return;
  // Only the auth case gets a Reload button. Offering one for a network fault
  // was a mistake with teeth: when the portal hostname stops RESOLVING (a
  // cached negative DNS answer holds for the zone's SOA minimum, routinely 15
  // minutes), reloading navigates a still-usable page into an unreachable one
  // and there is no way back until the cache ages out. Retrying in place costs
  // nothing and cannot strand anyone, so that is what a network fault offers.
  el.innerHTML = (kind === 'auth')
    ? `<b>Your portal sign-in looks like it expired.</b> Anything already running is
       unaffected — it keeps going on the compute node. Reload to sign back in and
       resume live updates.<button onclick="location.reload()">Reload</button>`
    : `<b>Lost contact with the dashboard.</b> Anything already running is unaffected,
       and the tool tabs you already have open are not affected either. Still retrying
       every 5 seconds. <b>Avoid reloading</b> — if the network or name lookup is the
       problem, a reload can fail and leave you waiting for it to recover.
       <button onclick="load()">Retry now</button>`;
  el.style.display = '';
}
function clearSessionNotice(){
  apiFailStreak = 0;
  const el = document.getElementById('sessexp');
  if(el && el.style.display !== 'none'){ el.style.display = 'none'; el.innerHTML = ''; }
}
// The card's headline is the FUNCTION ("Antimicrobial resistance genes") and
// the tool's name sits beneath it. The blurbs in suite_common.BLURB were
// written for the old order, where the name came first and the blurb often
// ended by repeating it in parentheses. Rather than rewrite the data, a
// trailing parenthetical is split off here and placed by what it says:
//   "(AMRFinderPlus)" / "(kSNP4)" / "(Kraken2)"  — repeats the tool: dropped
//   "(CDC IRMA)"          — contains the label: becomes the tool line
//   "(High resolution genotyping)" — says something new: a qualifier after the name
// A parenthetical mid-sentence ("Bovine MHC (BoLA) typing …") is left alone.
function splitBlurb(t){
  const blurb = t.blurb || '', label = t.label || '';
  const m = blurb.match(/^(.*?)\\s*\\(([^()]+)\\)\\s*$/);
  if(!m) return {head: blurb, tool: label, qual: ''};
  const head = m[1], q = m[2].trim();
  const norm = s => s.toLowerCase().replace(/[^a-z0-9]+/g, '');
  const first = norm(label.split(/[\\s/]+/)[0] || '');
  if(norm(q) === norm(label) || (first && norm(q).startsWith(first))) return {head, tool: label, qual: ''};
  if(label && q.includes(label)) return {head, tool: q, qual: ''};
  return {head, tool: label, qual: q};
}
// "SARS-CoV-2" must not break at a hyphen: any word with a hyphen before a
// digit is kept on one line.
function headlineHtml(head){
  return String(head).split(' ')
    .map(w => /-\\d/.test(w) ? `<span class="nowrap">${esc(w)}</span>` : esc(w)).join(' ');
}
async function load(){
  let tools;
  try{
    const r = await fetch('./api/tools', {cache:'no-store'});
    const bad = lapseKind(r);
    if(bad){ showSessionNotice(bad); return; }
    tools = await r.json();
  }catch(e){
    showSessionNotice('net'); return;    // network/parse failure: keep the last grid
  }
  clearSessionNotice();
  const g = document.getElementById('grid'); g.innerHTML='';
  let anyInstalled=false, anyIssues=false;
  for(const t of tools){
    if(t.installed) anyInstalled=true;
    const needs = t.installed && t.ready===false;
    if(needs) anyIssues=true;
    const c=document.createElement('div'); c.className='card';
    const pill = t.updating ? `<span class="pill warn">updating</span>`
      : t.starting ? `<span class="pill">starting</span>`
      : t.running ? `<span class="pill on">running</span>`
      : needs ? `<span class="pill warn">needs setup</span>`
      // A plain installed tool gets no pill: the version stamp already says it
      // is here. A pill is for a state the reader has to know about.
      : t.installed ? '' : `<span class="pill">not installed</span>`;
    // Function first, tool second, versions third, then the action column; the
    // notices follow as full-width strips. (The stylesheet also fixes the
    // order with order: values, so the card would read the same either way.)
    const h = splitBlurb(t);
    c.innerHTML = `<div class="blurb">${headlineHtml(h.head)}</div>
      <div class="name">${esc(h.tool)}${h.qual ? `<span class="qual">${esc(h.qual)}</span>` : ''}</div>
      ${versionBlock(t)}
      <div class="row">
        ${pill}
        <button ${(t.installed&&!t.updating)?'':'disabled'} data-tool="${t.name}" class="${t.running?'open':''}">
          ${t.updating?'Updating…':t.starting?'Starting…':t.running?'Open':'Launch'}</button>
      </div>
      ${devBlock(t)}
      ${setupBlock(t)}
      ${noteBlock(t)}
      <div class="err" id="err-${t.name}">${esc(launchWarn[t.name]||'')}</div>`;
    const b=c.querySelector('button');
    b.onclick=()=>act(t.name,b);
    g.appendChild(c);
  }
  document.getElementById('recheck').style.display = anyIssues ? '' : 'none';
  document.getElementById('note').innerHTML = anyInstalled ? '' :
    'No tools are built yet. Install one first, e.g. <code>bin/bdtools install mlst_gui</code>.';
}
async function recheck(btn){
  btn.disabled=true; const was=btn.textContent; btn.textContent='Checking…';
  try{ await controlFetch('./api/recheck',{method:'POST'}); }catch(e){}
  await load(); btn.disabled=false; btn.textContent=was;
}
async function act(name,btn){
  const err=document.getElementById('err-'+name); err.textContent=''; delete launchWarn[name];
  btn.disabled=true; const was=btn.textContent; btn.textContent='Starting…';
  try{
    const r=await controlFetch('./api/launch?tool='+encodeURIComponent(name),{method:'POST'});
    const j=await r.json();
    if(j.url){
      // The tool started, but it may lack a vendored dependency it only needs
      // once an analysis runs. Say so now rather than leaving a 127 in a run log.
      if(j.warnings && j.warnings.length){ launchWarn[name] = '⚠ ' + j.warnings.join(' '); }
      else { delete launchWarn[name]; }
      err.textContent = launchWarn[name] || '';
      window.open(j.url,'_blank');
    }
    else { err.textContent = launchWarn[name] = j.error || 'failed to launch'; }
  }catch(e){ err.textContent = launchWarn[name] = String(e); }
  btn.disabled=false; btn.textContent=was; load();
}
// ---- Updates: checked in the BACKGROUND so the dashboard is usable at once.
//      Subtle while checking / up-to-date; a prominent banner only if updates exist.
let updatePolling = false;
let updatesPoll = null;
function renderUpdates(d){
  renderUpdateList(d);
  // Code older than the checkout (a pull or sync ran after this dashboard
  // started): its list can offer what the new code has already done or
  // recorded as impossible — the SciComp IRMA loop, 2026-12-11. Said first,
  // above whatever the list says, because the list itself is the suspect.
  if(d && d.checked && !d.checking && d.code_moved){
    document.getElementById('updates').insertAdjacentHTML('afterbegin',
      `<div class="umoved">⚠ <b>bdtools was updated after this dashboard started.</b> `
      + `This page still runs the code it started with, so it can keep offering an update `
      + `that has already run or cannot be installed. `
      + (canControlG ? `Use <b>Restart dashboard</b> to load the new code.`
                     : `Restart this dashboard session (end it and launch it again) to load the new code.`)
      + `</div>`);
  }
}
function renderUpdateList(d){
  const box = document.getElementById('updates');
  // Cleared up front, re-filled below only by the state that has something to
  // say. Every early return below therefore leaves the foot of the page empty
  // rather than showing the last poll's instructions.
  setKeptPanel('');
  // `checked` stays true across a re-check, because the cache still holds the
  // PREVIOUS answer while the new one is computed. Rendering that during a
  // re-check redisplays the list the user has just acted on, which is exactly the
  // "the update did nothing" impression this is meant to end. While a check is in
  // flight the honest thing to show is that a check is in flight.
  if(!d || !d.checked || d.checking){
    // Non-blocking: a tiny muted note (or nothing) — never a gate.
    box.className='updates checking';
    box.textContent = d && d.checking ? '↻ checking for updates in the background…' : '';
    return;
  }
  const items = d.items || [];
  for(const i of items){
    // `target` is where the button moves this tool when that is not the newest
    // tag: on a site deployment, sync moves a checkout to its tools.yml pin.
    if(i.kind === 'tool') releaseInfo[i.name] = {
      latest: i.target || i.latest, newer: !!i.newer_exists, offered: !!i.update_available,
      unpinned: i.unpinned || '' };
  }
  const avail = items.filter(i=>i.update_available);
  // Repos the check could NOT reach (no outbound network on this host — typical
  // for HPC compute nodes). "Couldn't look" must never render as "up to date":
  // that exact silence hid a real release behind a green check mark.
  const failed = (d.check_failed && d.check_failed.length)
    ? d.check_failed
    : items.filter(i=>i.check_failed).map(i=>i.name);
  const blindNote = failed.length
    ? `⚠ <b>The update check could not reach ${failed.includes('all')
          ? 'any repository' : 'the repositories for: ' + esc(failed.join(', '))}</b>`
      + ` — ${failed.includes('all') ? 'all' : 'those'} versions are <b>unknown</b>, not current.`
      + ` This host likely has no outbound network (common on HPC compute nodes).`
      + ` From a machine that does (e.g. a login node): <code>bin/bdtools check-updates all</code>,`
      + ` then <code>git pull</code> + <code>bin/bdtools update &lt;tool&gt;</code>.`
    : '';
  // Held: a newer release exists that this machine has established it cannot
  // install (tools.yml, or a solve that was tried here and refused). Never a
  // banner — it cannot be acted on — but counted here, because "✓ Up to date"
  // on its own would be claiming the newest version is installed when it is not.
  // This one line is what makes a quiet dashboard honest rather than forgetful.
  const held = items.filter(i=>i.held && !i.update_available);
  // Report-only: a newer version exists and tools.yml does not let bdtools install
  // it. Same treatment as held — named, never offered — because the CLI would
  // refuse it too, and a button that leads to a refusal is worse than no button.
  const kept = items.filter(i=>i.report_only && i.newer_exists);
  // Released but not pinned: on a site deployment the Deploy button runs
  // `bdtools sync`, which moves a checkout to its tools.yml pin and never past
  // it. A tag newer than the pin is therefore news, not an update — no button,
  // no count. Offering it was a loop: Deploy said "already at the pin" and the
  // same offer came straight back (Ames, 2026-12-01).
  const unpinned = items.filter(i=>i.kind==='tool' && i.unpinned);
  const pendingNote = unpinned.length
    ? `<div class="upending">` + unpinned.map(i =>
        `${esc(i.label)} ${esc(i.unpinned)} is released but not pinned yet. `
        + `It arrives when bdtools is updated.`).join('<br>') + `</div>`
    : '';
  if(!avail.length){
    if(failed.length){
      // Nothing offerable AND the check ran blind: a warning banner, never the
      // green "Up to date" line.
      box.className='updates blind';
      box.innerHTML = blindNote
        + ` <a href="#" onclick="checkUpdates(true);return false">Re-check</a>`
        + pendingNote;
      return;
    }
    box.className='updates current';
    const note = held.length
      ? ` <span class="uheldnote" title="${esc(held.map(i=>i.label+": staying on "+i.installed+" (newer: "+i.latest+")").join("\\n"))}">`
        + `${held.length} analysis package${held.length>1?"s are":" is"} held</span>`
        + ` at the installed version — a newer release exists that ${held.length>1?"these environments":"this environment"} `
        + `cannot take. The tool card says which, and why.`
      : '';
    // A visible link to visible directions: the old title= tooltip was invisible
    // in practice (all anyone saw was the help cursor), so the line read as an
    // unexplained warning. The panel says what "not offered" means, names each
    // tool and version, and gives the exact command — there is deliberately no
    // button (a rebuild is a per-tool decision). It sits at the FOOT of the
    // page now, so this line says where it is and jumps to it.
    const keptNote = kept.length
      ? ` <b>${kept.length} newer version${kept.length>1?"s are":" is"} available and not offered</b>`
        + ` — updating is opt-in per tool, so nothing is rebuilt behind your back.`
        + ` <a href="#keptPanel" id="keptToggle" onclick="jumpToKeptPanel(event)">How to update ↓</a>`
      : '';
    const keptRows = kept.map(i =>
      `<tr><td><b>${esc(i.label)}</b></td>`
      + `<td>${esc(i.installed)} → ${esc(i.latest)}</td>`
      + `<td><code>bin/bdtools update ${esc(i.name)} --allow-report-only</code></td></tr>`
    ).join('');
    const cd = esc(suiteDir || "<suite directory>");
    const keptPanel = kept.length
      ? `<div id="keptPanel" class="kpanel">`
        // A title, because down here the panel is on its own — the banner line
        // that explains why it exists is a screen or two above it.
        + `<div class="ktitle"><span>Newer versions that are not offered</span>`
        + `<a href="#" onclick="toggleKeptPanel(event)">Hide</a></div>`
        // The instruction first. Everything else on this panel is context for a
        // decision the user has usually already made by the time they read it.
        + `<b>To update one of these, run this on this machine:</b>`
        + `<pre>cd ${cd}\ngit pull\nbin/bdtools update <b>&lt;tool&gt;</b> --allow-report-only</pre>`
        + `<p>Replace <code>&lt;tool&gt;</code> with a name from the last column below. `
        + `<code>git pull</code> comes first because it carries the new version pins and install `
        + `scripts the update runs under. <code>--allow-report-only</code> is you saying "yes, `
        + `I mean this one" — without it the command refuses, exactly as this dashboard does. `
        + `Afterwards, reopen the tool (an already-running session keeps the old code).</p>`
        + `<table>${keptRows}</table>`
        + `<p><b>Why isn't there a button?</b> tools.yml marks these <i>report-only</i>: the `
        + `dashboard names the release but never installs it. A rebuild re-solves every dependency, `
        + `and one that fails part-way leaves an environment that may no longer run the tool — `
        + `which has happened here. So moving a tool forward is deliberate, one tool at a time.</p>`
        + `<p><b>Do you need to?</b> Staying behind is safe by design. These releases move the GUI `
        + `layer only; the pinned analysis software (vsnp3, AMRFinderPlus, kraken2 …) is unchanged. `
        + `Update a tool when its release fixes something you have hit.</p>`
        + `<p><b>To stop being asked</b> and have a tool offered as a button here from now on, edit `
        + `<code>tools.yml</code> in the suite directory and change that tool's <code>updates:</code> `
        + `line, then commit it so every machine in the lab agrees:</p>`
        + `<pre>  - name: &lt;tool&gt;\n    updates: report      <span class="kmuted"># named here, never installed</span>\n`
        + `    updates: install     <span class="kmuted"># offered as a button, rebuilt on request</span></pre>`
        + `<p class="kmuted">Only vsnp_gui is opted in today — the intended state for a diagnostic `
        + `lab: the version you validated keeps running until you decide otherwise.</p>`
        + `</div>`
      : '';
    box.innerHTML = `✓ Up to date.${note}${keptNote} `
      + `<a href="#" onclick="checkUpdates(true);return false" style="color:inherit">Re-check</a>`
      + pendingNote;
    setKeptPanel(keptPanel);
    return;
  }
  box.className='updates avail';
  // FOUR kinds of update, and the order they are run in matters — so they are laid
  // out left to right in that order and numbered.
  //
  //   1 bdtools  — this checkout: the CLI, the manifest, the install scripts, this
  //                dashboard. `git pull --ff-only`. First, because `bdtools update`
  //                rewrites the pins in tools.yml and a later bdtools pull discards
  //                that drift to get a clean tree, and because a tool rebuild should
  //                run under the new install scripts, not the old ones.
  //   2 tools    — each GUI's own release: move the checkout to its newest tag and
  //                rebuild its environment.
  //   3 packages — the conda analysis software INSIDE a tool's environment (vsnp3,
  //                AMRFinderPlus, kraken2 …). After the code, because a bdtools
  //                pull can change the pins these work from.
  //   4 envs     — packages a tool's own environment.yml declares that its
  //                environment lacks: a release added them, and neither sync
  //                (code only) nor the pinned packages above installs them.
  //                The installer's additive --rebuild, after the code has moved:
  //                the site form refuses a checkout that is off its pin.
  // Which verb the tool button will actually run here (api/updates update_mode).
  // A SITE deployment (an umbrella with its tool checkouts as siblings) is moved by
  // `bdtools sync` — code only. `bdtools update` force-refreshes and rebuilds, and
  // it refuses a site tree outright, so labelling that button "install + rebuild"
  // there described a command the dashboard could not run: the banner offered nine
  // tools and the run failed nine times on the guardrail.
  const syncMode = d.update_mode === 'sync';
  updateModeG = syncMode ? 'sync' : 'update';
  const groups = [
    { key: 'suite',   items: avail.filter(i=>i.kind==='suite' || i.name==='bdtools'),
      label: 'Update bdtools', target: 'bdtools', count: false,
      what: 'the suite, manifest, install scripts and this dashboard (git pull)' },
    { key: 'tool',    items: avail.filter(i=>i.kind!=='suite' && i.kind!=='package' && i.kind!=='env' && i.name!=='bdtools'),
      label: syncMode ? 'Deploy tool updates' : 'Install tool updates', target: 'all', count: true,
      what: syncMode
        ? "each of this site's shared checkouts moved to its tools.yml pin (one deployed on a branch: to that branch's newest commit) — code only (bdtools sync)"
        : "each GUI's own release — new tag + environment rebuild" },
    { key: 'package', items: avail.filter(i=>i.kind==='package'),
      label: 'Update conda packages', target: 'packages:all', count: true,
      what: "the conda analysis software inside a tool's environment (vsnp3, AMRFinderPlus, kraken2 …)" },
    { key: 'env',     items: avail.filter(i=>i.kind==='env'),
      label: 'Update tool environments', target: 'env:all', count: true,
      what: "packages a tool's own environment.yml declares that its environment lacks — added with everything already installed left as it is (bdtools complete-env)" },
  ].filter(g=>g.items.length);
  // Numbered 1..N over the groups PRESENT, so left-to-right always reads as the
  // run order with no gaps when only some kinds have updates.
  const actions = canUpdate
    ? groups.map((g,idx)=>{
        const n = idx + 1;
        const label = g.count ? `${g.label} (${g.items.length})` : g.label;
        const title = `Step ${n} of ${groups.length}: ${g.what}`;
        return `<button class="u" title="${esc(title)}" onclick="applyUpdates('${g.target}',this)">`
          + `<span class="ustep">${n}</span>${esc(label)}</button>`;
      }).join('<span class="uarrow">→</span>')
        + `<button class="link" onclick="checkUpdates(true)">Re-check</button>`
    : `<button class="link" onclick="checkUpdates(true)">Re-check</button>`;
  // Items listed in the same order, grouped under their step, each naming the tool
  // it belongs to and WHAT is moving (app release vs conda package).
  const li = groups.map((g,idx)=>{
    const rows = g.items.map(i=>{
      if(g.key==='env'){
        // Not a version moving but a gap: what the spec declares and the env lacks.
        return `<li><b>${esc(i.label)}</b> <span class="ukind">environment</span>: missing <b>${esc(i.latest)}</b>`
          + ` — declared in its conda_setup/environment.yml, not installed</li>`;
      }
      const kind = g.key==='package' ? ' <span class="ukind">conda package</span>'
                 : g.key==='tool'    ? ' <span class="ukind">app release</span>' : '';
      // A site checkout AHEAD of its pin is still moved by sync — back to the
      // pin. Say so, rather than let an older version read as an upgrade.
      const back = i.back_to_pin ? ` (back to the tools.yml pin)` : '';
      return `<li><b>${esc(i.label)}</b>${kind}: ${esc(i.installed)} → <b>${esc(i.target || i.latest)}</b>${back}</li>`;
    }).join('');
    return `<li class="ugroup"><span class="ustep">${idx+1}</span> ${esc(g.label)}<ul>${rows}</ul></li>`;
  }).join('');
  box.innerHTML = `<div class="uhead"><span class="utitle">↑ Updates available (${avail.length})</span>`
    + `<span class="uactions">${actions}</span></div>`
    + (blindNote ? `<div style="margin-top:6px">${blindNote}</div>` : '')
    + `<ul class="usteps">${li}</ul>`
    + pendingNote
    + `<div class="udesc" style="margin-top:6px">`
    // Explain only the kinds actually on screen. Naming all three when one is
    // offered is noise, and the "left to right" instruction is meaningless then.
    + (groups.length > 1 && canUpdate
        ? `<b>Run these left to right</b> — the numbered order matters. ` : '')
    + groups.map(g=>`<b>${esc(g.label)}</b>: ${esc(g.what)}`).join('<br>')
    + (canUpdate
        ? (syncMode
            ? `<br>This is a <b>site deployment</b>, so tool updates move the shared `
              + `checkouts' code only (<code>bdtools sync</code>) — no environment `
              + `rebuild. When a release adds packages to a tool's environment.yml, `
              + `<b>Update tool environments</b> appears here and adds just those, `
              + `moving nothing already installed (<code>bdtools complete-env &lt;tool&gt;</code>). `
              + `A release that changes OOD cards still needs `
              + `<code>bdtools install --server &lt;tool&gt; --with-card</code> in a terminal. `
              + `Idle tool servers are stopped first. `
            : `<br>Installing rebuilds environments and can take a few minutes; idle tool `
              + `servers are stopped first. `)
          + (canControlG
              ? `Use <b>Restart dashboard</b> after each one to load the new code.`
              : `Restart this dashboard session after each one to load the new code.`)
        : `<br><b>This install is not writable by your account</b>, so updating from `
          + `here is disabled. Update it from a terminal on the host as the install `
          + `owner: <code>git pull</code> in the bdtools checkout, then `
          + `<code>bin/bdtools update</code>.`)
    + `</div>`;
}
// The run panel: the log and the outcome of an update, kept outside the banner so
// re-checking (which repaints the banner) cannot erase it. Dismissed by the user,
// never by a refresh.
function runPanel(){
  // Rebuilt on every run: it is only ever opened when one starts, and carrying the
  // previous run's outcome line into the next one would be worse than empty.
  const p = document.getElementById('urun');
  p.style.display='';
  p.innerHTML = `<div class="uhead"><span><b id="utitle2">Update running…</b> `
    + `<span id="uclock" class="uclock"></span></span>`
    + `<button class="uclose" onclick="closeRun()">Hide</button></div>`
    + `<div id="ulog" class="ulog"></div><div id="udone" class="udone"></div>`;
  runSince=Date.now(); clearInterval(runClock); runClock=setInterval(runTick,1000); runTick();
  return p;
}
// A running update shows how long it has been at it, from the click until it
// ends. Two hours on one solve and two minutes looked the same (Ames, 2026-12-15).
let runSince=0, runClock=0;
function runTick(){
  const c=document.getElementById('uclock'); if(!c){ clearInterval(runClock); return; }
  const s=Math.max(0,Math.round((Date.now()-runSince)/1000)), p=n=>String(n).padStart(2,'0');
  c.textContent = s<60 ? s+'s' : s<3600 ? Math.floor(s/60)+'m '+p(s%60)+'s'
                : Math.floor(s/3600)+'h '+p(Math.floor(s/60)%60)+'m';
}
function runStop(seconds){
  clearInterval(runClock);
  if(seconds==null){ const c=document.getElementById('uclock'); if(c) c.textContent=''; return; }
  runSince=Date.now()-seconds*1000; runTick();
}
function runTitle(text){
  const t=document.getElementById('utitle2'); if(t) t.textContent=text;
}
function closeRun(){
  const p=document.getElementById('urun'); p.style.display='none'; p.innerHTML='';
}
// Poll the cached result without blocking; keep polling only until it's ready.
async function pollUpdates(){
  try{
    const r = await fetch('./api/updates');
    const d = await r.json();
    renderUpdates(d);
    // Keep polling while a check is in flight, including a re-check over an
    // existing answer (checked stays true then, so `!d.checked` alone would stop
    // polling and freeze the page on "↻ checking…").
    if(!d.checked || d.checking){
      clearTimeout(updatesPoll);
      updatesPoll = setTimeout(pollUpdates, 2500);
    }
  }catch(e){ /* leave the dashboard alone; try again on the next tick */ }
}
async function checkUpdates(force){
  const box=document.getElementById('updates');
  box.className='updates checking'; box.textContent='↻ checking for updates in the background…';
  try{ await controlFetch('./api/check-updates',{method:'POST'}); }catch(e){}
  pollUpdates();
}
async function applyUpdates(target,btn){
  const ask = target==='bdtools'
      ? 'Update bdtools (the suite + this dashboard) now?'
      : target.startsWith('env:')
        ? "Update tool environments now? This adds the packages each tool's environment.yml declares but its environment lacks, with everything already installed left exactly as it is — or nothing at all, with the reason. Each environment is snapshotted first. The solve may take a few minutes."
        : target.startsWith('packages:')
          ? 'Update conda packages now? This installs the newest release of the pinned analysis software into the tool environments; it may take several minutes.'
          : updateModeG==='sync'
            ? "Deploy tool updates now? This moves each of this site's shared checkouts to its tools.yml pin (one deployed on a branch: to that branch's newest commit). No environment rebuild."
            : 'Install tool updates now? This rebuilds environments and may take several minutes.';
  if(!(await askOnPage({message:ask,okLabel:'Update'}))) return;
  document.querySelectorAll('.updates button').forEach(b=>b.disabled=true);
  runPanel();
  const log=document.getElementById('ulog'); if(log){ log.textContent='Starting…\\n'; }
  try{
    const r=await controlFetch('./api/apply-updates?target='+encodeURIComponent(target),{method:'POST'});
    const raw=await r.text();
    let j; try{ j=JSON.parse(raw); }
    catch(e){ j={started:false, error:'HTTP '+r.status+' — '+raw.slice(0,300)}; }
    if(!j.started){
      // Replace "Starting…", do not append to it: a panel that still opens with
      // "Starting…" ten minutes after a refusal reads as a hang (Ames, 2026-10-02).
      runStop(); runTitle('Update not started — nothing is running and nothing was changed');
      if(log) log.textContent = describeBlock(j)+'\\n';
      document.querySelectorAll('.updates button').forEach(b=>b.disabled=false);
      return;
    }
    pollUpdate();
  }catch(e){ runStop(); if(log) log.textContent += String(e)+'\\n'; }
}
async function pollUpdate(){
  if(updatePolling) return; updatePolling=true;
  const log=document.getElementById('ulog'); const done=document.getElementById('udone');
  const tick=async()=>{
    try{
      const r=await fetch('./api/update-status'); const s=await r.json();
      if(s.elapsed!=null) runSince=Date.now()-s.elapsed*1000;   // the server's count, not this page's
      if(log){ log.textContent=(s.log||[]).join('\\n'); log.scrollTop=log.scrollHeight; }
      if(s.done){
        updatePolling=false; runStop(s.elapsed||0);
        const short=(s.storage||[]).length>0;
        runTitle(short ? 'Not enough storage — nothing was installed'
                       : (s.ok ? 'Update finished' : 'Update finished with a problem'));
        if(done) done.innerHTML = short
          ? ('<div class="ustorage">⛔ Not enough storage — nothing was installed or changed.'
            + '<pre>'+esc(s.storage.join('\\n'))+'</pre></div>')
          : s.ok
          // Neutral on purpose: a run can finish correctly having installed
          // nothing, because it worked out that an update cannot be applied here.
          // Calling that "errors" taught people to ignore the word.
          ? ('✅ Finished — see the log above. If anything was installed, '
            + (canControlG ? 'use <b>Restart dashboard</b> to load it.'
                           : 'restart this dashboard session to load it.'))
          : '⚠ Something went wrong — see the log above.';
        // Re-check, and repaint the banner from the ANSWER rather than leaving the
        // list the user just acted on sitting there. Without this the banner still
        // offered the three packages the run had just established cannot be
        // installed, so every visit looked like the update had never been done —
        // and the way to make that stop was to run it again, forever.
        checkUpdates(true);
        return;
      }
    }catch(e){}
    setTimeout(tick, 1500);
  };
  tick();
}
// ---- Which machine is this? + Shut down / Restart controls (local mode only).
let canUpdate=true;   // api_info.can_update — false on an install this user can't write
let updateModeG='update';  // api/updates update_mode — 'sync' on a site deployment
let canControlG=false; // api_info.can_control — Restart/Shut down wired up?
let suiteDir='';       // api_info.suite_dir — the cd path in the update instructions
async function loadInfo(){
  try{
    const r = await fetch('./api/info'); const d = await r.json();
    canControlG = !!d.can_control;
    suiteDir = d.suite_dir||'';
    if(d.can_update===false){ canUpdate=false; pollUpdates(); }
    controlToken=d.control_token||'';
    bootId=d.boot_id||'';
    document.getElementById('host').innerHTML =
      'This dashboard is running on <b>'+esc(d.host)+'</b>.';
    // The machine's name and its Restart / Shut down appear together, in local
    // mode only: under OOD the node belongs to the session and cannot be
    // restarted from here, so naming it would only invite the attempt.
    if(d.can_control){
      document.getElementById('ctl').style.display='';
      document.getElementById('host').style.display='';
    }
  }catch(e){ /* leave controls hidden */ }
}
function describeBlock(j){
  let msg=(j&&j.error)||'operation blocked';
  const active=(j&&j.active)||[], errors=(j&&j.errors)||[];
  // Each job with what to do about it: a queued job has not started and only
  // needs cancelling; a running one is someone's analysis — wait, or stop it
  // in the tool if it is not wanted. The status word alone did not say which.
  const advice = s => s==='queued'
    ? 'queued, not yet running — Cancel it in the tool, or wait for it'
    : s==='running'
      ? 'running — let it finish, or Stop it in the tool if it is not wanted'
      : s;
  if(active.length) msg+='\\n\\nActive analyses:\\n'+active.map(x=>
    '• '+x.tool+' — '+(x.name||x.id||'job')+' ('+advice(x.status)+')').join('\\n');
  if(errors.length) msg+='\\n\\nCould not verify:\\n'+errors.map(x=>
    '• '+x.tool+' — '+x.error).join('\\n');
  msg+='\\n\\nThis is deliberate: the suite never updates or restarts a tool while one of its analyses is active. '
     + 'Nothing was changed. Once no analysis is active, click the button again.';
  return msg;
}
function overlay(title,msg,doneGlyph){
  document.getElementById('otitle').textContent = title;
  document.getElementById('omsg').innerHTML = msg;
  const sp = document.getElementById('ospin');
  if(doneGlyph){ sp.className='ospin done'; sp.textContent=doneGlyph; }
  else { sp.className='ospin'; sp.textContent=''; }
  document.getElementById('overlay').style.display='flex';
}
async function shutdownDash(){
  if(!(await askOnPage({okLabel:'Shut down',message:
    "Shut the dashboard completely down?\\n\\n"+
    "This stops every idle tool server AND the dashboard itself — the "+
    "“bin/bdtools dashboard” command in your terminal will exit. Use this when "+
    "you are done working. If an analysis is running, shutdown is safely blocked "+
    "until it finishes or you stop it in that tool.\\n\\n"+
    "A web page cannot start it back up, so to reopen it you'll go to a terminal, open the "+
    "bioinformatic_diagnostic_tools folder, and run:\\n"+
    "    bin/bdtools dashboard"}))) return;
  try{
    const r=await controlFetch('./api/shutdown',{method:'POST'});
    if(!r.ok){
      const j=await r.json();
      askOnPage({notice:true,message:describeBlock(j)});
      return;
    }
  }catch(e){ askOnPage({notice:true,message:String(e)}); return; }
  overlay('Dashboard shut down',
    'Everything has stopped. You can close this tab.<br><br>'+
    'To start it again, open a terminal in the bioinformatic_diagnostic_tools folder and run '+
    '<code>bin/bdtools dashboard</code>.','⏻');
}
async function restartDash(){
  if(!(await askOnPage({okLabel:'Restart',message:
    "Restart the dashboard?\\n\\n"+
    "This stops idle tool servers and relaunches the dashboard so any updated "+
    "code takes effect. It comes back on this same web address within a few "+
    "seconds and this page will reconnect on its own. Active analyses safely block "+
    "restart until they finish or are stopped in their tool."}))) return;
  try{
    const r=await controlFetch('./api/restart',{method:'POST'});
    if(!r.ok){
      const j=await r.json();
      askOnPage({notice:true,message:describeBlock(j)});
      return;
    }
  }catch(e){ askOnPage({notice:true,message:String(e)}); return; }
  overlay('Restarting the dashboard…',
    'Stopping idle tool servers and reloading updated code. This page will reconnect automatically.');
  // The server exits, the terminal supervisor relaunches it on the same port; poll
  // until a DIFFERENT process answers, then reload to the fresh dashboard.
  //
  // "Answers at all" is not good enough, and getting that wrong is what made
  // Restart hang. The outgoing process keeps serving while it stops the tool
  // servers, so the first reply usually comes from the dashboard that is on its
  // way out; reloading then races its exit, and a reload that lands in the
  // changeover loses the page AND the script that was retrying. boot_id changes
  // only when a new process has taken the port, so that is what we wait for.
  const wasBoot=bootId;
  let tries=0;
  const ping=async()=>{
    tries++;
    try{
      const r=await fetch('./api/info',{cache:'no-store'});
      if(r.ok){
        const d=await r.json();
        if(!wasBoot || (d.boot_id && d.boot_id!==wasBoot)){
          overlay('Back up','Reloading…','✓'); setTimeout(()=>location.reload(),700); return;
        }
      }
    }catch(e){}
    if(tries===12){
      overlay('Restarting the dashboard…',
        'Still stopping tool servers. A backend that is slow to exit can hold this '+
        'up for a few seconds.');
    }
    if(tries>60){
      overlay('The dashboard has not come back',
        'It stopped, but nothing is answering on this address — the relaunch did not '+
        'succeed. Go to the terminal (or Console log) where you started it: it prints '+
        'why. Then start it again with <code>bin/bdtools dashboard</code>.'); return;
    }
    setTimeout(ping,1000);
  };
  setTimeout(ping,1200);
}
// The version-policy line at the foot of the page. ONE piece of state — data-open
// on #pol — drives both the stylesheet (display) and aria-expanded, so what a
// screen reader is told always matches what is on screen. Hovering or focusing
// the line opens the panel for as long as that lasts; a click PINS it (touch has
// no hover, and a reader wants to move the pointer over the text without it
// vanishing); Escape, a second click, or a click anywhere else unpins and closes
// it — and it stays closed until the pointer leaves and returns, which is what
// "dismissed" has to mean while the pointer is still on the line.
let policyPinned = false;
function setPolicy(open){
  const p = document.getElementById('pol'), b = document.getElementById('poltrig');
  if(!p || !b) return;
  if(open) fitPolicy(p);
  p.dataset.open = open ? 'true' : 'false';
  b.setAttribute('aria-expanded', String(open));
}
function togglePolicy(force){
  policyPinned = (typeof force === 'boolean') ? force : !policyPinned;
  setPolicy(policyPinned);
}
// The panel opens ABOVE the line, and the line is the last thing on the page. A
// deployment with two tools has less page above it than the panel is tall, and
// a box pushed above y=0 cannot be scrolled to — so the room is measured at
// each opening: the panel is capped to it (and scrolls inside), or, when there
// is almost none, opens below the line instead, where the page can grow.
function fitPolicy(p){
  const room = Math.floor(p.getBoundingClientRect().top + window.scrollY) - 12;
  if(room < 260){ p.dataset.flip = 'true'; p.style.removeProperty('--pol-room'); }
  else { p.dataset.flip = 'false'; p.style.setProperty('--pol-room', room + 'px'); }
}
(function(){
  const p = document.getElementById('pol');
  if(!p) return;
  p.addEventListener('mouseenter', () => { if(!policyPinned) setPolicy(true); });
  p.addEventListener('mouseleave', () => { if(!policyPinned) setPolicy(false); });
  p.addEventListener('focusin', () => { if(!policyPinned) setPolicy(true); });
  p.addEventListener('focusout', e => { if(!policyPinned && !p.contains(e.relatedTarget)) setPolicy(false); });
  document.addEventListener('click', e => { if(policyPinned && !p.contains(e.target)) togglePolicy(false); });
  document.addEventListener('keydown', e => { if(e.key === 'Escape' && p.dataset.open === 'true') togglePolicy(false); });
})();
load(); setInterval(load, 5000);
loadInfo();
pollUpdates();   // background update check — the cards above are usable immediately
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        """Reject a rebound Host before any handler runs (see _host_allowed)."""
        if _host_allowed(self.headers.get("Host", "")):
            return True
        self._send(403, json.dumps({
            "error": "forbidden (unexpected Host header). This dashboard answers "
                     "only on 127.0.0.1/localhost. Set BDTOOLS_ALLOWED_HOSTS to "
                     "add a name.",
        }))
        return False

    def do_GET(self):
        if not self._host_ok():
            return
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif path == "/api/info":
            # boot_id + the 503-while-exiting rule are what let the restart overlay
            # tell the outgoing process from the incoming one; see BOOT_ID below.
            self._send(503 if EXITING else 200, json.dumps(
                {"host": socket.gethostname(), "local": True, "can_control": True,
                 "can_update": True, "control_token": CONTROL_TOKEN,
                 # Where to run the commands the update panel prints. Naming the
                 # real directory turns "run this somewhere" into copy-and-paste.
                 "suite_dir": str(BIN_DIR.parent),
                 "boot_id": BOOT_ID, "restarting": EXITING}))
        elif path == "/api/tools":
            self._send(200, json.dumps(SUITE.state()))
        elif path == "/api/updates":
            # Non-blocking: kick off the (slow, network-heavy) check in the
            # background the first time it's asked for, and return whatever we
            # have right now so the page never waits on it.
            SUITE.check_updates_async()
            self._send(200, json.dumps(SUITE.updates_state()))
        elif path == "/api/update-status":
            self._send(200, json.dumps(SUITE.update_status()))
        elif path == "/api/activity":
            self._send(200, json.dumps(SUITE.activity()))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if not self._host_ok():
            return
        parsed = urlparse(self.path)
        supplied = self.headers.get("X-Bdtools-Control", "")
        if not secrets.compare_digest(supplied, CONTROL_TOKEN):
            self._send(403, json.dumps({"error": "forbidden (missing control token)"}))
            return
        if parsed.path == "/api/shutdown":
            if SUITE.update_job["running"]:
                self._send(409, json.dumps({
                    "error": "an update is still running", "safe": False,
                    "active": [], "errors": [{"tool": "dashboard", "error": "update in progress"}],
                }))
                return
            snapshot = SUITE.begin_quiesce()
            if not snapshot["safe"]:
                self._send(409, json.dumps({
                    "error": "active or unverifiable analyses prevent shutdown",
                    **snapshot,
                }))
                return
            self._send(200, json.dumps({"stopping": True}))
            _schedule_exit(0)
            return
        if parsed.path == "/api/restart":
            if SUITE.update_job["running"]:
                self._send(409, json.dumps({
                    "error": "an update is still running", "safe": False,
                    "active": [], "errors": [{"tool": "dashboard", "error": "update in progress"}],
                }))
                return
            snapshot = SUITE.begin_quiesce()
            if not snapshot["safe"]:
                self._send(409, json.dumps({
                    "error": "active or unverifiable analyses prevent restart",
                    **snapshot,
                }))
                return
            self._send(200, json.dumps({"restarting": True}))
            _schedule_exit(42)
            return
        if parsed.path == "/api/recheck":
            # Re-run readiness (after the user installs a database / fixes a dep).
            SUITE.refresh()
            self._send(200, json.dumps(SUITE.state()))
            return
        if parsed.path == "/api/check-updates":
            # Manual "re-check" — force a fresh background check, return at once.
            SUITE.check_updates_async(force=True)
            self._send(200, json.dumps(SUITE.updates_state()))
            return
        if parsed.path == "/api/apply-updates":
            target = (parse_qs(parsed.query).get("target") or ["all"])[0]
            names = {t["name"] for t in SUITE.tools}
            valid = ({"all", "bdtools", "packages:all", "env:all"} | names
                     | {f"packages:{n}" for n in names} | {f"env:{n}" for n in names})
            if target not in valid:
                self._send(400, json.dumps({"error": f"unknown update target: {target}"}))
                return
            if SUITE.update_job["running"]:
                self._send(409, json.dumps({
                    "started": False, "error": "an update is already running",
                }))
                return
            snapshot = SUITE.prepare_update(target)
            if not snapshot["safe"]:
                self._send(409, json.dumps({
                    "started": False,
                    "error": "active or unverifiable analyses prevent updates",
                    **snapshot,
                }))
                return
            started, err = SUITE.apply_updates(target)
            if not started and target != "bdtools":
                SUITE.finish_update()
            code = 200 if started else 409
            self._send(code, json.dumps({"started": started, "error": err}))
            return
        if parsed.path == "/api/launch":
            tool = (parse_qs(parsed.query).get("tool") or [""])[0]
            names = {t["name"] for t in SUITE.tools}
            if tool not in names:
                self._send(400, json.dumps({"error": "unknown tool"}))
                return
            url, err = SUITE.launch(tool)
            if url:
                self._send(200, json.dumps({"url": url}))
            else:
                print(f"launch {tool} failed: {err or 'launch failed'}", file=sys.stderr, flush=True)
                self._send(500, json.dumps({"error": err or "launch failed"}))
        else:
            self._send(404, json.dumps({"error": "not found"}))


def main():
    global SUITE, BOUND_HOST
    ap = argparse.ArgumentParser(description="Bioinformatic Diagnostic Tools — local dashboard.")
    ap.add_argument("--port", type=int, default=None, help="dashboard port (default: 8080 or a free port)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    # An operator who deliberately binds somewhere else must not be locked out
    # by the Host guard.
    BOUND_HOST = args.host

    # If the dashboard is already running on the default port, don't start a
    # second copy — just reopen the browser to it (handles double-clicking twice).
    if args.port is None and _is_dashboard(args.host, 8080):
        url = f"http://{args.host}:8080/"
        print(f"The dashboard is already running — opening {url}")
        if not args.no_browser:
            _open(url)
        return

    port = args.port
    if port is None:
        port = 8080 if not port_open(args.host, 8080) else free_port()

    SUITE = Suite()
    SUITE.check_updates_async()  # warm the update check in the background
    httpd = ThreadingHTTPServer((args.host, port), Handler)
    write_dashboard_state(STATE_FILE, port, CONTROL_TOKEN)
    url = f"http://{args.host}:{port}/"
    n_installed = sum(1 for t in SUITE.tools if t["installed"])
    bar = "=" * 64
    print(f"""
{bar}
  Bioinformatic Diagnostic Tools (bdtools) — your dashboard is running.

  Open this in your web browser:
      {url}

  {n_installed} of {len(SUITE.tools)} tools are installed and ready. Click a tool to launch it.

  Keep this window open while you work.
  To stop everything: close this window (or press Control-C).
  To start it again later, just re-open the dashboard (see the README).
{bar}
""", flush=True)
    if not args.no_browser:
        threading.Thread(target=lambda: (time.sleep(1), _open(url)), daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped. Re-open it any time with 'bin/bdtools dashboard'.")
    finally:
        _stop_tools()
        remove_dashboard_state(STATE_FILE)


def _is_dashboard(host, port):
    """True if our dashboard is already serving on host:port."""
    if not port_open(host, port):
        return False
    try:
        import urllib.request
        body = urllib.request.urlopen(f"http://{host}:{port}/", timeout=2).read(400).decode("utf-8", "replace")
        # Marker meta tag, not the display title — the title is branding and will
        # change again; this check deciding "is this our dashboard" must not.
        # Older dashboards predate the marker, so accept either.
        return 'name="bdtools-dashboard"' in body or "Diagnostic Tools" in body
    except Exception:
        return False


def _open(url):
    for cmd in (["open", url], ["xdg-open", url], ["wslview", url]):
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            continue


if __name__ == "__main__":
    main()
