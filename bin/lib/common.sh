#!/usr/bin/env bash
# common.sh — shared helpers for the bdtools CLI.
# Sourced by bdtools and the install-*.sh scripts. Promoted/condensed from
# the proven vsnp_gui/deploy helpers (same logging + dry-run idiom).

# ---- repo + manifest locations --------------------------------------------
# REPO_DIR is the umbrella checkout root (parent of bin/).
KT_BIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "${KT_BIN_DIR}/.." && pwd)"
MANIFEST="${BDTOOLS_MANIFEST:-${REPO_DIR}/tools.yml}"
MANIFEST_PY="${KT_BIN_DIR}/lib/manifest.py"

# Where tool checkouts live for non-system installs. Override with --prefix or
# $BDTOOLS_HOME. Defaults to an XDG-friendly per-user location.
BDTOOLS_HOME="${BDTOOLS_HOME:-${XDG_DATA_HOME:-${HOME}/.local/share}/bdtools}"

DRY_RUN="${DRY_RUN:-0}"

# One id per command a person (or the dashboard) runs, shared by the scripts it
# calls — env_config_save tells "an attempt of this run" from "another run" by
# it. bin/bdtools sets a new one per command; a script run directly starts one.
: "${BDTOOLS_RUN_ID:=$$-$(date +%s)}"
export BDTOOLS_RUN_ID

# ---- logging (matches vsnp_gui/deploy) ------------------------------------
if [[ -t 1 ]]; then
  _c_blu=$'\e[1;34m'; _c_grn=$'\e[1;32m'; _c_ylw=$'\e[1;33m'; _c_red=$'\e[1;31m'; _c_rst=$'\e[0m'
else
  _c_blu=""; _c_grn=""; _c_ylw=""; _c_red=""; _c_rst=""
fi
log()  { printf '%s==>%s %s\n' "${_c_blu}" "${_c_rst}" "$*"; }
ok()   { printf '  %sok%s %s\n' "${_c_grn}" "${_c_rst}" "$*"; }
info() { printf '  %s\n' "$*"; }
warn() { printf '  %s!!%s %s\n' "${_c_ylw}" "${_c_rst}" "$*" >&2; }
die()  { printf '%sERROR%s %s\n' "${_c_red}" "${_c_rst}" "$*" >&2; exit 1; }

# need_writable PATH PHASE — ensure PATH (or its nearest existing ancestor) is
# writable; otherwise the phase needs sudo. Skipped under --dry-run.
need_writable() {
  [[ "${DRY_RUN:-0}" -eq 1 ]] && return 0
  local p="$1"
  while [[ ! -e "${p}" && "${p}" != "/" ]]; do p="$(dirname "${p}")"; done
  [[ -w "${p}" ]] || die "phase '$2' must write ${1}, which is not writable as $(whoami) — run under sudo"
}
# run CMD... — execute, or just print under --dry-run.
run()  { if [[ "${DRY_RUN}" -eq 1 ]]; then echo "  [dry-run] $*"; else "$@"; fi; }

# raise_file_limit — give this process, and everything it spawns, enough open
# files for the assembly stack. The shell mirror of
# tool_launch.raise_file_limit(); keep the two in step, because two launchers
# disagreeing about the environment they hand a tool is a failure mode this suite
# has already paid for more than once.
#
# macOS gives a GUI-launched process a soft limit of 256 files. shovill's KMC
# opens one temp file per k-mer bin and died at `Cannot open temporary file
# .../kmc_00253.bin` — file 253 of 256 minus stdio — so shovill failed and the
# AMR pipeline fell back to plain SPAdes, which printed its own ceiling in the
# same log ("Open file limit set to 256") and survived only because it needs 80.
# Nothing in either message names a limit, and no check of the install can see
# it: it is a property of the process that launched the tool. (Live 2026-08-23.)
BDTOOLS_WANT_NOFILE="${BDTOOLS_WANT_NOFILE:-8192}"
raise_file_limit() {
  local cur want
  cur="$(ulimit -Sn 2>/dev/null || echo 0)"
  [[ "${cur}" == "unlimited" ]] && return 0
  for want in "${BDTOOLS_WANT_NOFILE}" 4096 2048 1024; do
    [[ "${cur}" =~ ^[0-9]+$ ]] && (( want <= cur )) && return 0
    ulimit -Sn "${want}" 2>/dev/null && return 0
  done
  return 0   # never fail a launch over this; the header records what we got
}
file_limit() { ulimit -Sn 2>/dev/null || echo unknown; }


# ---- python interpreter ----------------------------------------------------
# Resolve the newest usable python3 (>=3.7) with NO action required from the
# user. Some HPC/OOD hosts default `python3` to an EOL 3.6 that lacks features
# the suite's stdlib-only helpers rely on (e.g. argparse's
# add_subparsers(required=...)). The suite's helpers need only a modern
# interpreter, not a dedicated env, so we prefer, in order:
#   1. an explicit override ($BDTOOLS_PYTHON),
#   2. the highest python3.X on PATH (a loaded module / venv, if any),
#   3. the conda base python already installed for the tool envs (modern,
#      >=3.9, needs no `module load` or activation),
#   4. plain `python3` (may be an old system 3.6 — last resort).
# NOTE: PYBIN is assigned at the END of this file, after conda_base_dir is
# defined, since step 3 calls it.
bd_python() {
  if [[ -n "${BDTOOLS_PYTHON:-}" ]]; then echo "${BDTOOLS_PYTHON}"; return 0; fi
  local c cbase
  for c in python3.13 python3.12 python3.11 python3.10 python3.9 python3.8 python3.7; do
    command -v "$c" >/dev/null 2>&1 && { echo "$c"; return 0; }
  done
  cbase="$(conda_base_dir 2>/dev/null || true)"
  [[ -n "${cbase}" && -x "${cbase}/bin/python3" ]] && { echo "${cbase}/bin/python3"; return 0; }
  command -v python3 >/dev/null 2>&1 && { echo python3; return 0; }
  return 1
}

# ---- manifest access ------------------------------------------------------
_need_python() { command -v "${PYBIN}" >/dev/null 2>&1 || die "python3 is required to read tools.yml"; }
manifest_suite_version() { _need_python; "${PYBIN}" "${MANIFEST_PY}" "${MANIFEST}" suite_version; }
manifest_names()         { _need_python; "${PYBIN}" "${MANIFEST_PY}" "${MANIFEST}" names; }
manifest_get()           { _need_python; "${PYBIN}" "${MANIFEST_PY}" "${MANIFEST}" get "$1" "$2"; }
manifest_set()           { _need_python; "${PYBIN}" "${MANIFEST_PY}" "${MANIFEST}" set "$1" "$2" "$3"; }
manifest_has() { manifest_names | grep -qxF "$1"; }

# ---- what bdtools is allowed to CHANGE -------------------------------------
# tools.yml's `updates:` field, defaulting to the safe answer. An env rebuild
# re-solves every dependency and a conda transaction that fails part-way can
# leave a tool that no longer runs — so changing a tool is opt-in per tool, and
# only vsnp_gui is opted in today. Reading and displaying versions is unaffected.
tool_updates_policy() {   # -> install | report
  local p; p="$(manifest_get "$1" updates 2>/dev/null || true)"
  [[ "${p}" == "install" ]] && { printf 'install'; return; }
  printf 'report'
}

# Gate every code path that would move a checkout or touch an env. Deliberately
# NOT overridable by an environment variable: the whole point is that no script,
# no dashboard button and no `all` sweep can decide this on the user's behalf.
# The override is an explicit flag on an explicitly named tool.
#
# `explain` is 0 for a sweep: eight tools × a five-line explanation is a wall of
# warnings for a run in which nothing went wrong, and a wall of warnings is how
# people learn to skip warnings. The caller lists them in one summary line
# instead. When the user named the tool, they get the full reason.
require_updatable() {   # require_updatable <tool> <allow_flag 0|1> <cmd> [explain 0|1]
  local tool="$1" allowed="${2:-0}" cmd="${3:-update}" explain="${4:-1}"
  [[ "$(tool_updates_policy "${tool}")" == "install" ]] && return 0
  [[ "${allowed}" -eq 1 ]] && {
    warn "${tool} is report-only in tools.yml — proceeding because --allow-report-only was given."
    return 0
  }
  if [[ "${explain}" -eq 1 ]]; then
    warn "${tool}: left unchanged — it is report-only in tools.yml."
    info "  Changing a tool is opt-in per tool. A rebuild re-solves the whole env,"
    info "  and a transaction that dies part-way can leave a working tool broken;"
    info "  being a release behind cannot. Versions are still read and reported."
    info "  To do it anyway, deliberately, one named tool at a time:"
    info "      bin/bdtools ${cmd} ${tool} --allow-report-only"
  fi
  return 1
}

# Dirty tracked paths in a tool checkout that are NOT regenerable build output —
# i.e. the ones that must actually stop us force-checking-out a pinned tag.
# Empty output means "safe to move".
#
# frontend/dist and frontend/package-lock.json are tracked but rewritten by every
# install (vite output hashes and npm's lockfile depend on the local Node), so a
# managed checkout is permanently dirty after its first build. install-local.sh's
# ensure_checkout used to require a completely clean tree, which meant it could
# never advance the pin again — it warned and then **built with the old code while
# announcing the new pin**. That is how a shipped ksnp_gui fix (v0.4.2) silently
# failed to reach a machine still running v0.4.0's installer.
#
# check-updates.sh had the correct tolerance list inline; this is that same rule in
# one place so the two callers cannot drift apart again.
#
# Python bytecode is the same defect one layer down, and worse: frontend/dist
# needs a BUILD to go dirty, while __pycache__ needs only for someone to RUN the
# tool once — the interpreter rewrites it on import. irma_gui and genoflu_gui
# have .pyc files committed upstream, so every launch made them permanently
# un-updatable, on every platform, for every user (live 2026-09-15: `update all`
# refused both with "has local source changes:
# backend/app/__pycache__/__init__.cpython-310.pyc"). Nothing is lost by
# tolerating them: bytecode is derived from the .py beside it, so a real source
# edit still shows up as that .py and still blocks. Committing .pyc is an
# upstream hygiene bug too, but that fix cannot reach a checkout that already
# has them tracked — an ignore rule does not apply to tracked files.
tool_blocking_edits() {
  local dir="$1" p
  { git -C "${dir}" diff --name-only 2>/dev/null
    git -C "${dir}" diff --cached --name-only 2>/dev/null; } | sort -u | while IFS= read -r p; do
    [[ -n "${p}" ]] || continue
    case "${p}" in
      frontend/dist|frontend/dist/*|frontend/package-lock.json) ;;
      # Regenerated by the interpreter on import — see the note above.
      __pycache__/*|*/__pycache__/*|*.pyc|*.pyo) ;;
      # Site-localized OOD card config: a deployment CANNOT run the cards
      # without writing its own cluster/account values into these (e.g.
      # ood/apps/*/submit.yml.erb). That edit is the install working as
      # designed, not a personal experiment — it must neither block an update
      # nor be destroyed by one. The updaters snapshot and restore these
      # around their force checkout (snapshot_site_edits below).
      ood/apps/*) ;;
      *) printf '%s\n' "${p}";;
    esac
  done
}

# The dirty tracked paths under ood/apps/ — the site-localized card config
# exempted above. Listed separately so an updater can carry them across a
# `git checkout -f` to a new tag.
tool_site_edits() {
  local dir="$1" p
  { git -C "${dir}" diff --name-only 2>/dev/null
    git -C "${dir}" diff --cached --name-only 2>/dev/null; } | sort -u | while IFS= read -r p; do
    case "${p}" in ood/apps/*) printf '%s\n' "${p}";; esac
  done
}

# snapshot_site_edits DIR — copy the site-localized edits to a temp dir and
# print its path ("" when there is nothing to preserve). Pair with
# restore_site_edits after the checkout moves; restore also removes the temp.
snapshot_site_edits() {
  local dir="$1" tmp="" p edits
  edits="$(tool_site_edits "${dir}")"
  [[ -n "${edits}" ]] || { printf ''; return 0; }
  tmp="$(mktemp -d)" || return 1
  while IFS= read -r p; do
    [[ -n "${p}" && -f "${dir}/${p}" ]] || continue
    mkdir -p "${tmp}/$(dirname "${p}")"
    cp -p "${dir}/${p}" "${tmp}/${p}"
  done <<< "${edits}"
  printf '%s' "${tmp}"
}

restore_site_edits() {  # DIR TMPDIR
  local dir="$1" tmp="$2" f rel
  [[ -n "${tmp}" && -d "${tmp}" ]] || return 0
  while IFS= read -r -d '' f; do
    rel="${f#"${tmp}"/}"
    mkdir -p "${dir}/$(dirname "${rel}")"
    cp -p "${f}" "${dir}/${rel}"
  done < <(find "${tmp}" -type f -print0)
  rm -rf "${tmp}"
}

# Resolve a tool's checkout, nearest-first:
#   1. $BDTOOLS_TOOLSDIR/<tool>  — what a launcher or OOD job script exported
#   2. $TOOLS_ROOT/<tool> from the site's own config (sites/site.conf, then the
#      per-machine record under BDTOOLS_HOME) — what the admin WROTE DOWN about
#      where this deployment keeps its tools.
#   3. <this checkout's parent>/<tool> — a SITE TREE. The umbrella installed at
#      <root>/tools/bioinformatic_diagnostic_tools has its siblings right there,
#      so the location of the script being run already says which deployment it
#      is talking about.
#   4. the managed per-user checkout
#
# Step 3 exists because step 1 is a variable someone has to remember to export,
# and forgetting it is silent: on a site whose umbrella lives at
# /project/shared/bdtools/tools/bioinformatic_diagnostic_tools, `bdtools
# check-updates` run from inside that very tree reported the OPERATOR's personal
# copies, and `bdtools install` built a second private one beside the shared
# tool everyone actually runs. Two checkouts, and every report about the wrong
# one — which is exactly how a shipped fix "does not apply" (2026-08-24).
# bin/bdtools's python search already resolved roots this way; tool_dir did not,
# and the two disagreeing is the whole bug.
#
# Step 2 came from the deployment step 3 cannot see (ICAR-NIVEDI, 2026-09-01):
# the umbrella cloned into the operator's home, the tools in /srv/icar/tools.
# Nothing is a sibling of anything, so `status` and `doctor` reported every
# deployed tool as "(not installed)" — on a box whose sites/site.conf had named
# TOOLS_ROOT the whole time. sync.sh already read that file; tool_dir did not,
# and two resolvers disagreeing is the same shape of bug the sibling rule fixed.
# Configuration outranks the sibling inference because it is a statement about
# the layout, where the sibling is a guess about what a parent directory means.
#
# Each step requires the directory to EXIST, so this recognises a site tree
# rather than assuming one: a laptop has no sibling checkout beside the umbrella
# and lands on step 3 exactly as before. Recognising it does not mean bdtools
# may rewrite it — `update` still refuses any checkout outside the managed
# per-user root (see check-updates.sh:apply_one), which is now a refusal the
# operator SEES instead of a silent divergence.
# The tools root this SITE configured, or nothing. Read exactly the way sync.sh
# reads it: sites/site.conf is sourced as bash, so `TOOLS_ROOT=${SITE_ROOT}/tools`
# expands the way its author meant, then the per-machine record the installer
# writes under BDTOOLS_HOME overrides — the same two files in the same order as
# site_paths.site_config(), which is what keeps the python resolver and this one
# agreeing. TOOLS_ROOT is unset first so a value merely exported in the caller's
# environment cannot count as configuration (python's reader would not see it).
# Empty output means "nothing configured". A configured root is a claim about
# the layout, not proof of it, so callers still check the path they build exists.
site_tools_root() {
  (
    set +eu
    unset TOOLS_ROOT
    local f
    for f in "${REPO_DIR}/sites/site.conf" "${BDTOOLS_HOME}/site.conf"; do
      # shellcheck disable=SC1090
      [[ -f "${f}" ]] && { source "${f}" >/dev/null 2>&1 || true; }
    done
    printf '%s\n' "${TOOLS_ROOT:-}"
  )
}

# git_trust DIR — let the git commands of THIS shell (and what it starts) open a
# checkout another account owns, by adding DIR to safe.directory in the
# environment. Nothing is written to anyone's git config, and it ends with the
# shell. Honoured from git 2.38; an older git ignores it and keeps refusing.
git_trust() {
  local d="$1" real n
  real="$(cd "${d}" 2>/dev/null && pwd -P)" || real="${d}"
  n="${GIT_CONFIG_COUNT:-0}"
  export "GIT_CONFIG_KEY_${n}=safe.directory" "GIT_CONFIG_VALUE_${n}=${d}" \
         "GIT_CONFIG_KEY_$((n + 1))=safe.directory" "GIT_CONFIG_VALUE_$((n + 1))=${real}" \
         "GIT_CONFIG_COUNT=$((n + 2))"
}

# may_deploy_to DIR — has this account been given the checkout to change? The
# filesystem already answers that: on a shared site the tools dir is group-
# writable to the accounts that deploy, whoever ran the original install. Never
# true for root, which can write everything, so being able to write proves
# nothing: git's refusal is what stops root running hooks from a tree some other
# account controls.
may_deploy_to() {
  [[ "${EUID}" -ne 0 && -w "$1" && -w "$1/.git" && -w "$1/.git/objects" ]]
}

# git_read DIR ARGS... — one READ-ONLY git command in a checkout of this
# deployment, for any account (lock-step with suite_common.git_read). git 2.35.2+
# refuses a repository another account owns, so on a site only the owners could
# read which release a shared checkout is on. The trust is for this one command;
# an older git that ignores it is handed the repository explicitly, which it does
# not check. Never use it for fetch, checkout or pull: those need may_deploy_to
# first (sync.sh), or git's refusal.
git_read() {
  local d="$1"; shift
  (
    git_trust "${d}"
    export GIT_TERMINAL_PROMPT=0
    git -C "${d}" "$@" 2>/dev/null || git --git-dir="${d}/.git" --work-tree="${d}" "$@"
  )
}

tool_dir() {
  local name="$1"
  local site_root; site_root="$(dirname "${REPO_DIR}")"
  local conf_root; conf_root="$(site_tools_root)"
  if [[ -n "${BDTOOLS_TOOLSDIR:-}" && -d "${BDTOOLS_TOOLSDIR}/${name}" ]]; then
    echo "${BDTOOLS_TOOLSDIR}/${name}"
  elif [[ -n "${conf_root}" && -d "${conf_root}/${name}/.git" ]]; then
    echo "${conf_root}/${name}"
  elif [[ -d "${site_root}/${name}/.git" ]]; then
    echo "${site_root}/${name}"
  else
    echo "${BDTOOLS_HOME}/checkouts/${name}"
  fi
}

# WHY tool_dir chose what it chose, as a sentence — or empty for the ordinary
# managed checkout. Deliberately a sibling of tool_dir and reading the SAME
# conditions in the SAME order: an explanation that can disagree with the
# decision is worse than none, because it sends people to look in the wrong
# place.
#
# The message this feeds exists because "refusing to update external checkout:
# <path>" says what was refused and not why that path became external, and the
# sibling rule below is invisible until it bites: cloning a tool repo NEXT TO
# the umbrella checkout silently makes it that tool's directory for every
# bdtools command (live 2026-09-15 — three tool repos cloned into the umbrella's
# parent for a one-off fix, and `update` then refused all three with nothing to
# connect the refusal to the clones).
tool_dir_origin() {   # NAME -> reason, or "" when this is the managed checkout
  local name="$1"
  local site_root; site_root="$(dirname "${REPO_DIR}")"
  local conf_root; conf_root="$(site_tools_root)"
  if [[ -n "${BDTOOLS_TOOLSDIR:-}" && -d "${BDTOOLS_TOOLSDIR}/${name}" ]]; then
    printf 'BDTOOLS_TOOLSDIR is set to %s, and %s/%s exists' \
           "${BDTOOLS_TOOLSDIR}" "${BDTOOLS_TOOLSDIR}" "${name}"
  elif [[ -n "${conf_root}" && -d "${conf_root}/${name}/.git" ]]; then
    printf "this site's site.conf sets TOOLS_ROOT=%s, and %s/%s is a git checkout" \
           "${conf_root}" "${conf_root}" "${name}"
  elif [[ -d "${site_root}/${name}/.git" ]]; then
    printf 'a clone of %s sits BESIDE this umbrella checkout, in %s — a tool repo next to the umbrella is treated as a developer checkout and wins over the managed one' \
           "${name}" "${site_root}"
  fi
  return 0
}

# Install this checkout's local ignore rules into .git/info/exclude.
#
# A conda env and a node_modules tree are built INSIDE a checkout, and neither
# belongs in a commit. The rules that can only be expressed at the repo root
# live here, per clone, rather than in a tracked file — .git/info/exclude is
# never pushed, so every checkout gets the protection and no repo carries a
# root-level ignore file. Rules scoped to one directory stay in that
# directory's own .gitignore, which IS tracked.
#
# Idempotent: the block is delimited and rewritten in place, never appended
# twice, and a checkout the user has edited by hand keeps their lines.
# Make a managed checkout's remote-tracking refs tell the truth.
#
# Every managed clone below is `git clone --branch <tag> --depth 1`, and cloning
# AT A TAG makes git write a single-tag fetch refspec:
#     remote.origin.fetch = +refs/tags/v0.2.1:refs/tags/v0.2.1
# With that in place `git fetch` never updates refs/remotes/origin/*, so
# origin/main stays frozen at install time forever. The visible damage is that
# ordinary git commands lie: `git log origin/main..HEAD` invents unpushed
# commits (nine, on a vsnp_gui checkout whose work was fully pushed), and
# `git push origin main` can be rejected as "behind its remote counterpart"
# while the remote is in fact identical — which reads like divergence and
# tempts a force-push that would destroy real history.
#
# Setting the standard refspec costs nothing and does not change what bdtools
# itself does: every managed fetch names its ref explicitly
# (`fetch --tags --depth 1 origin "${VERSION}"`), so none of them consult the
# default refspec. Shallow checkouts stay shallow — only branch tips arrive.
#
# Called on the existing-checkout path as well as after a fresh clone, so a
# machine installed before this existed is repaired by its next install.
normalize_checkout_remote() {
  local dir="${1:?checkout dir}"
  [[ -d "${dir}/.git" ]] || return 0
  git -C "${dir}" remote get-url origin >/dev/null 2>&1 || return 0
  local want='+refs/heads/*:refs/remotes/origin/*'
  local have; have="$(git -C "${dir}" config --get-all remote.origin.fetch 2>/dev/null | tr '\n' ' ')"
  case "${have}" in
    *"refs/heads/*"*) return 0 ;;   # already correct; leave it alone
  esac
  if [[ ${DRY_RUN:-0} -eq 1 ]]; then
    log "DRY-RUN: would set remote.origin.fetch in ${dir} to ${want}"
    return 0
  fi
  git -C "${dir}" config --replace-all remote.origin.fetch "${want}" 2>/dev/null || return 0
  # Populate origin/* once so the refs are usable immediately rather than after
  # some later fetch. Non-fatal: an offline install must still succeed.
  git -C "${dir}" -c core.autocrlf=false -c core.eol=lf fetch origin --quiet 2>/dev/null || true
}


install_checkout_excludes() {
  local dir="${1:?checkout dir}" exclude
  [[ -d "${dir}/.git" ]] || return 0
  exclude="$(git -C "${dir}" rev-parse --git-path info/exclude 2>/dev/null)" || return 0
  [[ -n "${exclude}" ]] || return 0
  [[ "${exclude}" = /* ]] || exclude="${dir}/${exclude}"

  if [[ ${DRY_RUN:-0} -eq 1 ]]; then
    log "DRY-RUN: would write ignore rules to ${exclude}"
    return 0
  fi

  mkdir -p "$(dirname "${exclude}")"
  local kept=""
  if [[ -f "${exclude}" ]]; then
    kept="$(awk '/^# >>> bdtools ignore rules >>>$/{skip=1} !skip{print} /^# <<< bdtools ignore rules <<<$/{skip=0}' "${exclude}")"
  fi
  { [[ -n "${kept}" ]] && printf '%s\n' "${kept}"
    cat <<'RULES'
# >>> bdtools ignore rules >>>
# Managed by bdtools; edits inside this block are overwritten. Add your own
# rules above or below it.
env/
node_modules/
node_modules
__pycache__/
*.pyc
*.pyo
.pytest_cache/
.DS_Store
*.swp
*.log
.env
.env.*
!.env.example
# per-machine config and credentials a tool writes beside itself
*.local.json
# macOS bundles built from a checkout
*.app/
*.icns
# a root .gitignore, if one exists here, is local to this checkout: git honours
# it whether or not it is tracked, so it works without being published
/.gitignore
# local working notes, kept on the machine that produced them
.claude/
CLAUDE.md
AGENTS.md
HANDOFF*.md
*_HANDOFF.md
docs/HANDOFF_*.md
docs/dev/
# <<< bdtools ignore rules <<<
RULES
  } > "${exclude}.tmp" && mv "${exclude}.tmp" "${exclude}"
}

# Ensure a tool is checked out at its manifest-pinned version (clones if absent).
# Honors DRY_RUN. Echoes nothing; callers use tool_dir to get the path.
ensure_checkout() {
  local name="$1" dir repo version
  dir="$(tool_dir "$name")"; repo="$(manifest_get "$name" repo)"; version="$(manifest_get "$name" version)"
  if [[ -d "${dir}/.git" ]]; then
    ok "checkout present: ${dir} ($(git -C "${dir}" describe --tags --always 2>/dev/null || echo '?'))"
    install_checkout_excludes "${dir}"
    normalize_checkout_remote "${dir}"
    return 0
  fi
  log "cloning ${name} @ ${version}"
  run mkdir -p "$(dirname "${dir}")"
  # -c core.autocrlf=false -c core.eol=lf on every managed clone/checkout: a
  # user's global autocrlf=true (routinely copied from a Windows gitconfig onto
  # WSL) materializes every tracked script with CRLF endings, and the first
  # shebanged script then dies at exec with "/usr/bin/env: 'bash\r': No such
  # file or directory". Managed checkouts are bdtools' own artifacts, so pinning
  # the working-tree translation inside them overrides nothing the user owns.
  # Kept in lock-step with install-local.sh:ensure_checkout, which pins the
  # same flags on its clone/fetch/checkout.
  run git clone --config core.autocrlf=false --config core.eol=lf --branch "${version}" --depth 1 "${repo}" "${dir}" \
    || die "git clone failed (${repo} @ ${version})"
  install_checkout_excludes "${dir}"
  normalize_checkout_remote "${dir}"
}

# ---- misc -----------------------------------------------------------------
# Pick a free TCP port on localhost (used by `bdtools local`).
find_free_port() {
  _need_python
  "${PYBIN}" - <<'PY'
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PY
}

# _wsl_kernel — the running kernel's version string ("" when unreadable).
# WSL is detected by the "microsoft" tag in /proc/version (both WSL1
# "-Microsoft" and WSL2 "-microsoft-standard-WSL2" carry it). A function
# rather than inline greps so (a) every caller detects WSL the same way and
# (b) tests can override it with a fabricated kernel string instead of
# needing a real WSL box.
_wsl_kernel() { cat /proc/version 2>/dev/null || true; }

# Open a URL in the user's browser, best-effort, cross-platform.
#
# On WSL the WINDOWS-side opener must be tried BEFORE xdg-open: xdg-utils is
# routinely installed as a dependency while no Linux browser is, so xdg-open
# exists, gets picked, is backgrounded with its output discarded — and the URL
# silently never opens. wslview (or the Windows shell) one line down would have
# worked. The user just sees a dashboard that "doesn't come up".
open_url() {
  local url="$1"
  case "$(_wsl_kernel)" in
    *[Mm]icrosoft*)
      if command -v wslview >/dev/null 2>&1; then wslview "$url" >/dev/null 2>&1 & return 0
      elif command -v powershell.exe >/dev/null 2>&1; then powershell.exe -c "start '$url'" >/dev/null 2>&1 & return 0
      elif command -v explorer.exe >/dev/null 2>&1; then explorer.exe "$url" >/dev/null 2>&1 & return 0
      fi;;   # no Windows opener found: fall through to the generic chain
  esac
  if command -v xdg-open >/dev/null 2>&1; then xdg-open "$url" >/dev/null 2>&1 &
  elif command -v open   >/dev/null 2>&1; then open "$url" >/dev/null 2>&1 &        # macOS
  elif command -v wslview >/dev/null 2>&1; then wslview "$url" >/dev/null 2>&1 &     # WSL without /proc/version access
  else warn "open ${url} in your browser"; fi
}

# Detect a usable conda/mamba base; prefer mamba (conda's classic solver hangs).
# The conda base a SITE builds its envs with, or nothing: the card's
# BDTOOLS_SITE_CONDA_BASE, else CONDA_BASE in the repo's own sites/site.conf —
# the two places, in that order, site_paths.site_conda_base() reads for launches.
# Never <BDTOOLS_HOME>/site.conf (one user's record) and never a CONDA_BASE merely
# exported by the caller's shell (unset before the file is sourced).
site_conda_base() {
  [[ -n "${BDTOOLS_SITE_CONDA_BASE:-}" ]] && { printf '%s\n' "${BDTOOLS_SITE_CONDA_BASE}"; return 0; }
  (
    set +eu
    unset CONDA_BASE
    # shellcheck disable=SC1091
    [[ -f "${REPO_DIR}/sites/site.conf" ]] && { source "${REPO_DIR}/sites/site.conf" >/dev/null 2>&1 || true; }
    printf '%s\n' "${CONDA_BASE:-}"
  )
}

# The conda that built an env, read from the env's own conda-meta/history
# ("# cmd: <base>/bin/conda create ..."), or nothing. Changing an env with the
# conda that made it is the safe default, and the history names it even on a
# site whose config does not.
env_creator_conda() {
  local hist="$1/conda-meta/history" exe base
  [[ -r "${hist}" ]] || return 1
  exe="$(sed -n 's/^# cmd: \([^ ]*\).*/\1/p' "${hist}" | head -1)"
  [[ -n "${exe}" ]] || return 1
  base="${exe%%/bin/*}"; base="${base%%/condabin/*}"; base="${base%%/lib/python*}"
  [[ "${base}" != "${exe}" && -x "${base}/bin/conda" ]] || return 1
  echo "${base}/bin/conda"
}

# The conda to change an existing env with: the site's, else the one that built
# the env, else whatever detect_conda finds.
conda_for_env() {
  local site c; site="$(site_conda_base 2>/dev/null || true)"
  [[ -n "${site}" && -x "${site}/bin/conda" ]] && { conda_runnable "${site}/bin/conda"; return 0; }
  c="$(env_creator_conda "$1")" && { conda_runnable "${c}"; return 0; }
  detect_conda
}

# The python a conda script's first line names, or nothing (a binary, or a
# `#!/usr/bin/env python` line, which finds its own). A path past the kernel's
# limit is written as a shell line that execs it:
#   #!/bin/sh
#   '''exec' "/long/prefix/bin/python" "$0" "$@"
_script_python() {   # SCRIPT
  local l1="" l2=""
  { IFS= read -r l1 || true; IFS= read -r l2 || true; } 2>/dev/null < "$1" || return 0
  case "${l1}" in
    '#!/bin/sh'*)
      [[ "${l2}" == *exec*'"'*'"'* ]] || return 0
      l2="${l2#*\"}"; printf '%s' "${l2%%\"*}";;
    '#!'*)
      l1="${l1#??}"; l1="${l1#"${l1%%[![:space:]]*}"}"; l1="${l1%%[[:space:]]*}"
      [[ "${l1}" == /usr/bin/env ]] || printf '%s' "${l1}";;
  esac
  return 0
}

# CONDA itself when this machine can start it, else a way to start it here.
#
# A conda folder that was copied to a new place still names its old python on
# the first line of bin/conda. On the Ames HPC (2026-12-15) the shared
# miniforge3 was copied from /local/bdtools, a disk only the login node has, to
# /project/shared/bdtools: conda worked on the login node, and on the compute
# node the dashboard runs on it died with "/local/…/python: bad interpreter",
# so IRMA and AMRFinderPlus were offered again after every try. The folder's
# own bin/python runs from anywhere, so a one-line wrapper starts conda through
# it. The wrapper keeps conda's own name, and say_conda names the real one.
conda_runnable() {   # CONDA -> path
  local c="$1" py base w
  py="$(_script_python "${c}")"
  if [[ -z "${py}" || "${py}" != /* || -x "${py}" ]]; then printf '%s\n' "${c}"; return 0; fi
  base="$(cd "$(dirname "${c}")/.." 2>/dev/null && pwd)" || base=""
  if [[ -z "${base}" || ! -x "${base}/bin/python" ]]; then printf '%s\n' "${c}"; return 0; fi
  w="${BDTOOLS_HOME}/cache/conda-moved/$(printf '%s|%s' "${c}" "${py}" | cksum | cut -d' ' -f1)/$(basename "${c}")"
  if [[ ! -x "${w}" ]]; then
    { mkdir -p "$(dirname "${w}")" \
        && printf '#!/bin/sh\n# conda: %s\n# names: %s\nexec "%s/bin/python" "%s" "$@"\n' \
             "${c}" "${py}" "${base}" "${c}" > "${w}.$$" \
        && chmod 755 "${w}.$$" && mv -f "${w}.$$" "${w}"; } 2>/dev/null \
      || { rm -f "${w}.$$" 2>/dev/null; printf '%s\n' "${c}"; return 0; }
  fi
  printf '%s\n' "${w}"
}

# Resolve a real conda/mamba BINARY (never a shell function). conda's shell init
# defines `conda` as a function that isn't visible to child scripts (e.g. a
# tool's deploy/install.sh), and `command -v conda` then prints just "conda",
# which is useless as a path. So probe explicit overrides, CONDA_EXE, and the
# common install bases, and only accept a `command -v` result if it's executable.
#
# A SITE's declared conda comes first (site_conda_base). Launches already use it
# (2c5430b); the update buttons did not, and they run in a dashboard session with
# no conda on PATH and no CONDA_EXE. On USDA SciComp (2026-11-12) "Update tool
# environments" for kraken_id_parse_gui failed "conda/mamba not found" while the
# site's conda, declared in sites/site.conf, launched vSNP fine.
detect_conda() {
  local c; c="$(_find_conda)" || return 1
  conda_runnable "${c}"
}

# Where conda is, before asking whether it starts here (conda_runnable).
_find_conda() {
  local base="${CONDA_BASE:-}" b p site
  site="$(site_conda_base 2>/dev/null || true)"
  [[ -n "${site}" && -x "${site}/bin/conda" ]] && { echo "${site}/bin/conda"; return 0; }
  [[ -n "${base}" && -x "${base}/bin/conda" ]] && { echo "${base}/bin/conda"; return 0; }
  [[ -n "${CONDA_EXE:-}" && -x "${CONDA_EXE}" ]] && { echo "${CONDA_EXE}"; return 0; }
  # This probe list is PINNED to tool_launch.py:_conda_bases() — same entries,
  # same order (${HOME} there is spelled ~). If the two drift, the dashboard
  # and doctor disagree about whether a tool is installed, which is a failure
  # mode this suite has already paid for. Change both or neither, and keep the
  # existing order first: it is the priority order deployments already rely on.
  # The second block exists because the first missed the most common
  # non-interactive install bases — /opt/conda (official Anaconda/Miniconda
  # Docker/WSL images and many HPC site installs), /opt/anaconda3,
  # /opt/mambaforge, /usr/local/{miniforge3,miniconda3}, and ~/opt/{anaconda3,
  # miniconda3} (the macOS graphical installer's DEFAULT location). On such
  # machines, any subprocess without an inherited CONDA_EXE (the dashboard,
  # cron, a delegated deploy/install.sh) found no conda at all and every
  # build/repair died "conda/mamba not found" while conda was installed.
  for b in "${HOME}/miniforge3" "${HOME}/miniconda3" "${HOME}/mambaforge" \
           "${HOME}/anaconda3" "/opt/miniforge3" "/opt/miniconda3" \
           "/opt/homebrew/Caskroom/miniforge/base" \
           "/opt/conda" "/opt/anaconda3" "/opt/mambaforge" \
           "/usr/local/miniforge3" "/usr/local/miniconda3" \
           "${HOME}/opt/anaconda3" "${HOME}/opt/miniconda3"; do
    [[ -x "${b}/bin/conda" ]] && { echo "${b}/bin/conda"; return 0; }
  done
  p="$(command -v mamba 2>/dev/null || true)"; [[ -n "${p}" && -x "${p}" ]] && { echo "${p}"; return 0; }
  p="$(command -v conda 2>/dev/null || true)"; [[ -n "${p}" && -x "${p}" ]] && { echo "${p}"; return 0; }
  return 1
}

# The conda base directory (parent of bin/) for the resolved binary, or empty.
conda_base_dir() {
  local bin; bin="$(_find_conda 2>/dev/null || true)"
  [[ -n "${bin}" ]] && dirname "$(dirname "${bin}")"
}

# ---- conda env platform ----------------------------------------------------
# host_conda_subdir — the conda platform this machine runs natively. Used to
# spot an env that cannot run here at all (one built on/for another arch), which
# otherwise surfaces as unexplained "Bad CPU type" / missing-symbol failures at
# run time rather than at install time.
host_conda_subdir() {
  local s m; s="$(uname -s)"; m="$(uname -m)"
  case "${s}:${m}" in
    Darwin:arm64)          echo osx-arm64;;
    Darwin:x86_64)         echo osx-64;;
    Linux:x86_64)          echo linux-64;;
    Linux:aarch64|Linux:arm64) echo linux-aarch64;;
    Linux:ppc64le)         echo linux-ppc64le;;
    *)                     echo "";;            # unknown: callers skip the check
  esac
}

# env_conda_subdir ENVDIR — the conda platform an EXISTING env was built for,
# read from the packages it actually contains (conda-meta/*.json "subdir"),
# ignoring noarch. Empty when the env doesn't exist or records nothing.
#
# Why this exists: an env's architecture is fixed at creation — every binary in
# it was linked for one subdir. Nothing was pinning the solver to that subdir on
# a later update, so an env created for one platform could be updated for
# another (the live case: an osx-64 env on Apple Silicon — see install-local.sh's
# ensure_conda_subdir — updated with an osx-arm64 solve). That mixes
# architectures inside one prefix: if you are lucky it fails in a post-link
# script, if you are not it fails at run time in a diagnostic pipeline.
# Callers pin CONDA_SUBDIR to this value before any conda op on an existing env.
#
# The trailing `|| true`s matter throughout: every grep here returns 1 on
# "nothing matched" (a noarch-only env), and callers run under `set -euo
# pipefail`, where that would abort the install instead of reporting "no
# architecture recorded".
_env_subdirs() {   # ENVDIR — one platform per installed package, noarch excluded
  local envdir="$1"
  { grep -ho '"subdir":[[:space:]]*"[^"]*"' "${envdir}"/conda-meta/*.json 2>/dev/null || true; } \
    | sed 's/.*"\([^"]*\)"[[:space:]]*$/\1/' | grep -v '^noarch$' || true
}

env_conda_subdir() {
  local envdir="${1:-}" out
  [[ -n "${envdir}" && -d "${envdir}/conda-meta" ]] || return 0
  # Majority vote: a partially-applied update can leave a few records from
  # another platform (that is exactly the bug above, seen in the wild as 4
  # osx-arm64 packages inside a 240-package osx-64 env), and the env's real
  # architecture is whatever the bulk of it was built for.
  out="$( _env_subdirs "${envdir}" | sort | uniq -c | sort -rn | awk 'NR==1{print $2}' || true )"
  printf '%s' "${out}"
}

# env_foreign_subdirs ENVDIR — "<count> <platform>" for each platform in the env
# that is NOT its majority one; empty when the env is coherent. A non-empty
# result means binaries that cannot run in this prefix were linked into it, which
# no further update can repair — the env has to be rebuilt.
env_foreign_subdirs() {
  local envdir="${1:-}" main out
  [[ -n "${envdir}" && -d "${envdir}/conda-meta" ]] || return 0
  main="$(env_conda_subdir "${envdir}")"
  [[ -n "${main}" ]] || return 0
  out="$( _env_subdirs "${envdir}" | grep -vxF "${main}" | sort | uniq -c \
          | awk '{print $1" "$2}' || true )"
  printf '%s' "${out}"
}

# Which python does this tool ACTUALLY run on?
#
# Ask tool_launch.resolve — the same resolver the dashboard launches through and
# that packages.env_dir_for reports versions from. Doctor used to answer this
# question on its own (checkout env, else a conda env matching the manifest's
# `env:` NAME), and on any machine where those disagree it audited an env the
# tool never touches. Live example: a shared site install runs vsnp_gui from the
# PREFIX env /srv/kapurlab/tools/vsnp3, while a stale personal `vsnp3` env from
# an old install still existed in the user's conda — doctor graded the personal
# one and reported fastapi/uvicorn/pydantic and snp-dists "missing", plus a fix
# ("rebuilds the vsnp3 env") that would have rebuilt a perfectly good env to cure
# a problem in a different one. Every finding was a false positive, and the card
# said "Needs setup before it can run" about a tool that was running.
#
# The heuristics stay as fallbacks for installs tool_launch cannot resolve.
tool_env_python() {
  local dir="$1" envname="$2" name="${3:-}" conda py
  if [[ -n "${name}" ]]; then
    # lib dir passed as argv[1], not via the environment: KT_BIN_DIR is a plain
    # shell variable in common.sh, never exported, so reading it from os.environ
    # here silently found nothing and every lookup fell through to the old
    # heuristics — the bug this function exists to fix, still happening.
    # "!" = a SITE tool with no site env. Then there is no fallback: both
    # fallbacks below are this shell's own view — <dir>/env without the web stack,
    # and `conda run -n` under whichever conda THIS user's PATH finds — and
    # answering with them made doctor grade an env the dashboard would never
    # launch for anyone else (tool_launch._site_tools_root, 2026-10-29).
    py="$("${PYBIN}" -c '
import os, sys
sys.path.insert(0, sys.argv[1])
try:
    import tool_launch
    d = (tool_launch.resolve(sys.argv[2], 0) or {}).get("env_dir") or ""
except Exception as exc:
    if type(exc).__name__ == "SiteEnvMissing":
        print("!")
        sys.exit(0)
    d = ""
if d and d != "(base)":
    p = os.path.join(d, "bin", "python")
    if os.path.exists(p):
        print(p)
' "${KT_BIN_DIR}/lib" "${name}" 2>/dev/null)"
    [[ "${py}" == "!" ]] && return 0
    [[ -n "${py}" ]] && { echo "${py}"; return; }
  fi
  if [[ -x "${dir}/env/bin/python" ]]; then echo "${dir}/env/bin/python"; return; fi
  conda="$(detect_conda 2>/dev/null || true)"
  if [[ -n "${conda}" && -n "${envname}" ]] \
     && "${conda}" env list 2>/dev/null | awk '{print $1}' | grep -qxF "${envname}"; then
    "${conda}" run -n "${envname}" sh -c 'echo $CONDA_PREFIX/bin/python' 2>/dev/null
  fi
}

# tool_env_problem TOOL — when TOOL is a site tool with no site env: the launcher's
# explanation on line 1 and the command that builds it on line 2. Nothing
# otherwise. doctor prints it, so the terminal says what the dashboard card says.
tool_env_problem() {
  "${PYBIN}" -c '
import sys
sys.path.insert(0, sys.argv[1])
try:
    import tool_launch
    tool_launch.resolve(sys.argv[2], 0)
except Exception as exc:
    if type(exc).__name__ == "SiteEnvMissing":
        root = tool_launch._site_tools_root(sys.argv[2], tool_launch.tool_dir(sys.argv[2]))
        print(exc)
        print(tool_launch.site_env_fix(sys.argv[2], root))
' "${KT_BIN_DIR}/lib" "$1" 2>/dev/null || true
}

# ---- the env a tool was actually BUILT into --------------------------------
#
# Recorded once, at the end of a successful build, and read by the launcher
# before it searches. Same idea as the db-root and vendor-root records: an
# answer this machine already established beats re-deriving it later under a
# different environment.
#
# WHY. "Which env is <tool>'s env" was answered by SEARCHING — the build asked
# `conda run -n <name>` under whichever conda detect_conda found, and the
# launcher took the first conda base on its probe list that had an env by that
# name. Those are the same answer only while the machine has exactly one conda
# base with that env in it. On the 2026-08-24 Ames HPC it had two:
#
#   built    /project/shared/miniconda3/envs/irma_gui   (complete: plotly, weasyprint)
#   launched /home/tstuber/miniforge3/envs/irma_gui     (older; plotly missing)
#
# The install succeeded, doctor graded the OTHER env, and IRMA would have
# written its HTML report with every chart silently absent — plotly's import is
# wrapped in a broad except precisely so a run never dies over a picture.
# Nothing in the install was wrong; the two sides just searched independently
# and a probe order decided which env a diagnostic result came out of.
#
# The record is advisory, never binding: a prefix that no longer holds a python
# is ignored and the search runs as before (tool_launch warns, because an env
# that was recorded and is now gone means something moved and the tool is about
# to run from somewhere its operator did not choose).
env_prefix_record() {   # TOOL -> path of the record file
  printf '%s/env-prefix/%s' "${BDTOOLS_HOME}" "$1"
}

record_env_prefix() {   # TOOL PREFIX
  local tool="$1" prefix="$2" f
  [[ -n "${tool}" && -n "${prefix}" && -x "${prefix}/bin/python" ]] || return 0
  f="$(env_prefix_record "${tool}")"
  if [[ ${DRY_RUN:-0} -eq 1 ]]; then
    echo "  [dry-run] record ${tool} env prefix -> ${prefix}"
    return 0
  fi
  mkdir -p "$(dirname "${f}")" 2>/dev/null || return 0
  printf '%s\n' "${prefix}" > "${f}" 2>/dev/null || return 0
  ok "recorded ${tool} env: ${prefix}"
}

recorded_env_prefix() {  # TOOL -> the recorded prefix if it still has a python
  local f p; f="$(env_prefix_record "$1")"
  [[ -r "${f}" ]] || return 0
  p="$(head -n1 "${f}" 2>/dev/null | tr -d '\r')"
  [[ -n "${p}" && -x "${p}/bin/python" ]] && printf '%s' "${p}"
  return 0
}

# tool_env_prefix TOOL — the env DIRECTORY the tool runs from ("" if none).
# Callers that operate on an env (restore, targeted conda repair) need the prefix
# rather than the interpreter, and must not re-derive it: a resolver that only
# knows <checkout>/env sees no env at all for every tool installed as a NAMED
# conda env, and the sensible-looking fallback — "no env, so rebuild it" — sends
# someone to rebuild a working install instead of repairing it.
tool_env_prefix() {   # TOOL
  local py; py="$(tool_env_python "$(tool_dir "$1")" "$(manifest_get "$1" env 2>/dev/null || true)" "$1")"
  [[ -n "${py}" ]] || return 0
  printf '%s' "${py%/bin/python}"
}

# --fresh — set a tool's env aside and build from nothing, putting it back if the
# build fails. Written for install-local.sh; shared here since 2026-09-02 because
# install-server.sh needs the same thing: doctor's own repair for an env holding a
# sibling tool's stale packages is `install <tool> --fresh`, and on a site install
# that flag was refused as unknown (ICAR-NIVEDI). Callers set TOOL and FRESH, arm
# `trap restore_env_from_fresh EXIT` (or call it from their own trap) around the
# build, and remove FRESH_ASIDE themselves once the new env passes its self-check.
# The single command to hand someone whose env is wrong in a way no update can
# repair: a mixed-architecture prefix, a python swapped out from under the pip
# layer, a half-linked transaction, a package set nobody can account for. Those
# all share one property — something is PRESENT that should not be — and every
# other mode here is additive. `--rebuild` is `conda env update`, which by
# design cannot remove anything; enforce_package_pins moves versions but not
# platforms. Up to now the answer was a two-part recipe (`rm -rf <env> &&
# bdtools install <tool>`) that nobody should be asked to type: get the path
# wrong and you delete the wrong env, and if the build then fails you are left
# with nothing at all. That is also why plain `install` refuses to touch an env
# that already exists.
#
# So this does not delete anything. It snapshots the package set, MOVES the
# prefix aside on the same filesystem — instant, and reversible — and builds from
# nothing. A conda env is not relocatable, but the copy is never run from its new
# path; it is only ever moved BACK, restoring the original prefix byte for byte.
# A failed build puts it back automatically. A build that passes its self-check
# removes it, and the snapshot stays behind either way, so `bdtools restore-env`
# can still name every package that was there.
#
# On Apple Silicon this is also the only way to fix a platform mistake: the
# subdir is decided when an env is created (ensure_conda_subdir), and with the
# old prefix gone, rule 2 gets to make that decision again from scratch.
FRESH_ASIDE=""; FRESH_ORIG=""
discard_env_for_fresh() {
  [[ ${FRESH} -eq 1 ]] || return 0
  local envdir; envdir="$(tool_env_prefix "${TOOL}" 2>/dev/null || true)"
  if [[ -z "${envdir}" || ! -d "${envdir}" ]]; then
    ok "--fresh: ${TOOL} has no env here yet — building a new one"
    return 0
  fi
  # Resolved through tool_env_python, so this is the env the tool actually LAUNCHES
  # with, which on a shared install can be one somebody else owns. Not ours to move.
  [[ -w "$(dirname "${envdir}")" && -w "${envdir}" ]]     || die "--fresh: ${envdir} is not yours to replace (no write permission).
       That is the env ${TOOL} runs from. Ask whoever owns it, or install your own copy."
  log "--fresh: replacing ${envdir}"
  snapshot_env "${TOOL}" "${envdir}"
  # The env's own configuration (vsnp3's reference locations) is not software
  # to start over: copied out here, put into the new env after its create.
  env_config_save "${TOOL}" "${envdir}" || die "--fresh: not replacing ${envdir} without a copy of the file above"
  local aside="${envdir}.bdtools-old-$(date +%Y%m%d%H%M%S)"
  if [[ "${DRY_RUN:-0}" -eq 1 ]]; then
    echo "  [dry-run] mv ${envdir} ${aside}"
    echo "  [dry-run] build a new env at ${envdir}, then remove ${aside}"
    return 0
  fi
  mv "${envdir}" "${aside}" \
    || die "--fresh: could not move ${envdir} aside. Is the tool still running? Stop it and retry."
  FRESH_ORIG="${envdir}"; FRESH_ASIDE="${aside}"
  ok "--fresh: old env set aside — it goes back automatically if this build fails"
}

# Put it back. Called from the build's EXIT trap, so it covers `die` too.
restore_env_from_fresh() {
  [[ -n "${FRESH_ASIDE}" && -d "${FRESH_ASIDE}" ]] || return 0
  rm -rf "${FRESH_ORIG}" 2>/dev/null || true
  if mv "${FRESH_ASIDE}" "${FRESH_ORIG}"; then
    env_config_forget "${TOOL}"   # it came back with the old env, untouched
    warn "--fresh: build failed — the previous env has been put back at ${FRESH_ORIG}"
    info "  It is exactly what it was, so the tool should run as it did before."
  else
    warn "--fresh: build failed AND the old env could not be moved back."
    info "  It is intact at ${FRESH_ASIDE} — restore it with:"
    info "      mv ${FRESH_ASIDE} ${FRESH_ORIG}"
  fi
  FRESH_ASIDE=""
}


# Build or refresh a tool's conda env straight from its spec — the path a tool
# takes when it ships no deploy/install.sh of its own.
#
#   env_from_spec DIR        DIR is the tool checkout; the env is DIR/env and the
#                            spec DIR/conda_setup/environment.yml
#
# ICAR-NIVEDI, 2026-09-02: `bdtools install --server kraken_id_parse_gui` moved
# the checkout to v0.2.22 and then said "has no deploy/install.sh — build its
# env+frontend manually" — kraken never had that script. v0.2.22's report stage
# imports weasyprint and plotly, both newly declared in its environment.yml, so
# every kraken job on that site would have failed at the report while `status`
# showed a clean install. The spec is a complete statement of the env; when a
# tool has nothing more to say, the spec alone is enough to act on.
#
# No env yet: `conda env create`. Env present: `conda env update`, which is
# additive — it installs what the spec now declares and removes nothing, the same
# semantics as install-local.sh --rebuild. A tool without a spec is left alone
# with a warning (vsnp_gui: its env is the shared vsnp3 one, built elsewhere).
# Dry-run aware via `run`; hooks hardened around the transaction for the same
# reason install-server.sh hardens them around deploy/install.sh.
# Returns 0 when the env is built or refreshed, 2 when there was no spec.
# arch_prefix ENVDIR — the /usr/bin/arch pin that launches a binary from this
# env on the slice the env was BUILT for, or empty when there is nothing to
# assert. Read from conda-meta, never from `uname -m`: inside a translated
# process uname -m reports x86_64, which is false exactly when the pin is most
# needed (the 2026-08-22 dashboard failure).
#
# bin/install-local.sh, bin/bdtools, bin/test.sh and bin/setup-databases.sh each
# carry their own copy, predating this one; tests/test_platform_guards.py holds
# all of them to the same mapping. This is the copy the shared library itself
# uses, so a new call site in common.sh does not have to add a sixth.
arch_prefix() {
  local envdir="${1:-}" sub
  [[ "$(uname -s)" == "Darwin" ]] || return 0
  [[ -x /usr/bin/arch ]] || return 0
  sub="$(env_conda_subdir "${envdir}" 2>/dev/null || true)"
  case "${sub}" in
    osx-arm64) printf '%s' "/usr/bin/arch -arm64";;
    osx-64)    printf '%s' "/usr/bin/arch -x86_64";;
  esac
  return 0
}

env_from_spec() {
  local dir="$1" spec conda
  spec="${dir}/conda_setup/environment.yml"
  if [[ ! -f "${spec}" ]]; then
    warn "$(basename "${dir}") has no deploy/install.sh and no conda_setup/environment.yml — nothing to build an env from"
    return 2
  fi
  conda="$(detect_conda)" || die "conda/mamba not found — cannot build $(basename "${dir}")/env from ${spec}"
  harden_conda_hooks "${dir}/env"
  if [[ -x "${dir}/env/bin/python" ]]; then
    # Solve for the platform this env was BUILT for — the rule install-local.sh
    # states as ensure_conda_subdir rule 1, which this path never went through.
    # `conda env update` on an existing prefix with no CONDA_SUBDIR solves for
    # the HOST, so on Apple Silicon an osx-64 env (the suite's own default
    # there) was updated with an osx-arm64 solve and ended up with packages from
    # two architectures in one prefix — the precise failure env_conda_subdir's
    # docstring describes, reachable through every server/OOD install because
    # only the local installer was ever fixed. An env's architecture is fixed at
    # creation; an update must never move it.
    local _sub; _sub="$(env_conda_subdir "${dir}/env")"
    if [[ -n "${_sub}" ]]; then
      export CONDA_SUBDIR="${_sub}"
      info "  platform: ${_sub} (pinned from the existing env, not the host)"
    fi
    log "$(basename "${dir}"): env present — updating it from conda_setup/environment.yml (additive)"
    # Recorded first, so `bdtools restore-env` can put the env back exactly if
    # the update leaves it worse — the promise install-local.sh makes before
    # every env change (_conda_step), kept on this path too.
    snapshot_env "${TOOL:-$(basename "${dir}")}" "${dir}/env"
    env_config_save "${TOOL:-$(basename "${dir}")}" "${dir}/env" || die "not updating ${dir}/env without a copy of the file above"
    local _rc=0
    run "${conda}" env update -p "${dir}/env" -f "${spec}" || _rc=$?
    env_config_restore "${TOOL:-$(basename "${dir}")}" "${dir}/env"
    [[ ${_rc} -eq 0 ]] || { restore_env_hint "${TOOL:-$(basename "${dir}")}"; die "conda env update failed for ${dir}/env"; }
  else
    # A FRESH env has no recorded platform to honour, and the policy for
    # choosing one on Apple Silicon lives in install-local.sh's
    # ensure_conda_subdir (osx-64 under Rosetta by default, native without it).
    # Restating that policy here would give the suite two answers that can
    # drift, so this path honours an explicit CONDA_SUBDIR and otherwise says
    # what it is about to do rather than deciding silently.
    if [[ -z "${CONDA_SUBDIR:-}" && "$(uname -s)" == "Darwin" && "$(uname -m)" == "arm64" ]]; then
      warn "$(basename "${dir}"): building a fresh env on Apple Silicon with no CONDA_SUBDIR set — conda will solve for the host (osx-arm64)."
      info "  That is correct for a native install. For the suite's usual osx-64-under-Rosetta"
      info "  env, export CONDA_SUBDIR=osx-64 before this build, or install with"
      info "  bin/bdtools install <tool>, which decides it (ensure_conda_subdir)."
      info "  Which tools can run native here:  bin/bdtools rebuild-native --report"
    fi
    log "$(basename "${dir}"): creating env from conda_setup/environment.yml (a solve can take several minutes)"
    run "${conda}" env create -p "${dir}/env" -f "${spec}" || die "conda env create failed for ${dir}/env"
    env_config_restore "${TOOL:-$(basename "${dir}")}" "${dir}/env"   # a --fresh rebuild's saved copy
  fi
  harden_conda_hooks "${dir}/env"
  if [[ -f "${dir}/backend/requirements.txt" ]]; then
    log "$(basename "${dir}"): pip install backend/requirements.txt"
    # Arch-pinned for the same reason generic_build pins its pip step: pip keys
    # wheel selection — and sdist compilation — off the RUNNING interpreter's
    # architecture, so a universal env python started from a translated ancestor
    # quietly fills the env with wrong-arch extension modules. conda-meta stays
    # clean, so the arch audit cannot see that damage.
    local _pipp _pipa=()
    _pipp="$(arch_prefix "${dir}/env")"
    [[ -n "${_pipp}" ]] && read -ra _pipa <<< "${_pipp}"
    run ${_pipa[@]+"${_pipa[@]}"} "${dir}/env/bin/python" -m pip install -r "${dir}/backend/requirements.txt" || die "pip install failed for ${dir}"
  fi
  return 0
}

# harden_conda_hooks ENVDIR — make an env's conda activate/deactivate hooks
# survive `set -u`. Idempotent; safe to call before and after every conda op.
#
# The compiler-toolchain packages (cctools/ld64/clang_*/gcc_*) ship
# etc/conda/{activate,deactivate}.d hooks that read $CONDA_BACKUP_<TOOL> with no
# default. conda sources those hooks around package post-link scripts, so under
# `set -u` the first package with a post-link script dies and takes the whole
# transaction with it:
#
#   deactivate_cctools_osx-64.sh: line 63: CONDA_BACKUP_AR: unbound variable
#   LinkError: post-link script failed for package ...::spades-4.3.0...
#
# conda then rolls back — so one upstream hook bug blocks every future env
# update for that tool, on every machine whose env has such a hook. Wrapping
# each affected hook in a save/restore of `set -u` fixes it without changing
# what the hook does.
#
# Plain `case $-` / `set` rather than a function with `local -`: these files are
# sourced by whatever shell the user (or conda) is running — bash for post-link
# scripts, zsh for an interactive `conda activate` on macOS — so the guard has to
# be portable shell. The one wart is that a hook which `return`s early leaves
# `set +u` set in the sourcing shell; harmless in both of those contexts, and far
# better than a failed transaction.
harden_conda_hooks() {
  local envdir="${1:-}" f n=0 first
  [[ "${DRY_RUN:-0}" -eq 1 ]] && return 0
  [[ -n "${envdir}" && -d "${envdir}" ]] || return 0
  for f in "${envdir}"/etc/conda/activate.d/*.sh "${envdir}"/etc/conda/deactivate.d/*.sh; do
    [[ -f "${f}" && -w "${f}" ]] || continue          # missing, or a read-only shared env: leave it
    grep -q 'CONDA_BACKUP_' "${f}" 2>/dev/null || continue   # only toolchain hooks have this bug
    grep -q 'bdtools set-u guard' "${f}" 2>/dev/null && continue   # already guarded
    # Keep any shebang on line 1 (cosmetic for a sourced file, but a file that
    # starts with a guard comment no longer looks like the script it is).
    first="$(head -1 "${f}" 2>/dev/null || true)"
    # Write through the original file (not a rename) so mode/ownership survive.
    { case "${first}" in '#!'*) printf '%s\n' "${first}";; esac
      printf '%s\n' \
        '# >>> bdtools set-u guard >>> (this hook reads CONDA_BACKUP_* unguarded)' \
        'case $- in *u*) _bdtools_reset_u=1; set +u ;; *) _bdtools_reset_u=0 ;; esac'
      case "${first}" in '#!'*) tail -n +2 "${f}";; *) cat "${f}";; esac
      printf '%s\n' \
        '[ "${_bdtools_reset_u:-0}" = 1 ] && set -u' \
        'unset _bdtools_reset_u' \
        '# <<< bdtools set-u guard <<<'
    } > "${f}.bdtools-tmp" 2>/dev/null || { rm -f "${f}.bdtools-tmp"; continue; }
    cat "${f}.bdtools-tmp" > "${f}" && n=$(( n + 1 ))
    rm -f "${f}.bdtools-tmp"
  done
  [[ ${n} -gt 0 ]] && ok "guarded ${n} conda activation hook(s) in ${envdir} against \`set -u\` (upstream CONDA_BACKUP_* bug)"
  return 0
}

# ---- env snapshots ---------------------------------------------------------
# Exactly what is installed in an env, written BEFORE anything changes it.
#
# conda rolls a failed transaction back, but a rollback is not a restore: it can
# leave an env that no longer imports what the tool needs, and there is then no
# record of what was in it. `conda list --explicit` is that record — a list of
# package URLs, resolved and reproducible, needing no solve to replay. It is a
# directory read of conda-meta, so it costs nothing to take on every change.
#
# Not covered: pip-installed packages (they are re-installed by the build's own
# pip step) and any file a user hand-edited inside the env.
_env_snapshot_file() { printf '%s' "${BDTOOLS_HOME}/state/${1}.env-explicit.txt"; }

snapshot_env() {   # snapshot_env TOOL ENVDIR
  local tool="$1" envdir="$2" f conda
  [[ "${DRY_RUN:-0}" -eq 1 ]] && return 0
  [[ -n "${tool}" && -x "${envdir}/bin/python" ]] || return 0
  conda="$(detect_conda 2>/dev/null)" || return 0
  f="$(_env_snapshot_file "${tool}")"
  mkdir -p "$(dirname "${f}")" 2>/dev/null || return 0
  # Keep one generation back: the most useful snapshot is sometimes the one from
  # before the change you are now trying to undo.
  [[ -f "${f}" ]] && cp -f "${f}" "${f}.prev" 2>/dev/null || true
  if "${conda}" list --explicit -p "${envdir}" > "${f}.tmp" 2>/dev/null \
     && grep -q '@EXPLICIT' "${f}.tmp"; then
    mv -f "${f}.tmp" "${f}"
  else
    rm -f "${f}.tmp"
  fi
  return 0
}

# Print how to put an env back, if we have a snapshot for it. Called when a build
# fails, because that is the moment the information is worth something.
restore_env_hint() {   # restore_env_hint TOOL
  local f; f="$(_env_snapshot_file "$1")"
  [[ -f "${f}" ]] || return 0
  info "  The env as it was before this run was recorded. To put it back exactly:"
  info "      bin/bdtools restore-env $1"
  info "    (snapshot: ${f})"
}

# ---- build state -----------------------------------------------------------
# Did a tool's env build finish? `bdtools update` must be able to answer that on
# the NEXT run, and it could not: the update force-checks-out the new tag and
# bumps the manifest pin BEFORE building (install-local.sh's ensure_checkout
# resolves the checkout against the pin, so the pin has to move first), and its
# fast path then skips any tool already at the target ref whose env has a
# python. A build that died half-way leaves exactly that state — new code, old
# env, python still present — so the next `bdtools update` said "already at
# <tag> with a built env — skipping" and never retried. These helpers record the
# failure so the retry cannot be silently skipped.
_build_state_file() { printf '%s' "${BDTOOLS_HOME}/state/${1}.build-failed"; }

build_state_fail() {   # TOOL REF DETAIL — remember that this build did not finish
  [[ "${DRY_RUN:-0}" -eq 1 ]] && return 0
  local f; f="$(_build_state_file "$1")"
  mkdir -p "$(dirname "${f}")" 2>/dev/null || return 0
  printf 'ref=%s\nwhen=%s\ndetail=%s\n' \
    "${2:-unknown}" "$(date '+%Y-%m-%d %H:%M:%S')" "${3:-}" > "${f}" 2>/dev/null || true
}

build_state_ok() {     # TOOL — this build finished; forget any recorded failure
  [[ "${DRY_RUN:-0}" -eq 1 ]] && return 0
  rm -f "$(_build_state_file "$1")" 2>/dev/null || true
}

# build_failed_for TOOL REF — did the last recorded build of TOOL fail at REF?
# A failure recorded against a different ref is stale (the tool has moved on)
# and is ignored; a failure with no ref recorded counts for any ref.
build_failed_for() {
  local f ref; f="$(_build_state_file "$1")"
  [[ -f "${f}" ]] || return 1
  ref="$(sed -n 's/^ref=//p' "${f}" 2>/dev/null | head -1)"
  [[ -z "${ref}" || "${ref}" == "unknown" || "${ref}" == "${2:-}" ]]
}

# ---- resolve the suite's python (deferred until conda_base_dir exists) -----
PYBIN="$(bd_python || true)"; : "${PYBIN:=python3}"

# ---- registry files that may be conda-cache hardlinks -----------------------
# vsnp3's dependencies/reference_options_paths.txt inside a conda env is a
# HARDLINK into the package cache (pkgs/vsnp3-*/dependencies/...). Writing it
# in place (>>, sed -i, `> file`) writes through to the cache, so every future
# `conda create ... vsnp3` on the machine is born pre-seeded with this
# install's paths — that is exactly how junk reference locations spread to
# fresh envs. Always rewrite via tmp+mv: the rename breaks the hardlink and
# edits only this install.
registry_add_line() {   # <file> <line> — append if absent, hardlink-safe
  local f="$1" line="$2" tmp
  grep -qxF "${line}" "${f}" 2>/dev/null && return 0
  mkdir -p "$(dirname "${f}")"
  tmp="$(mktemp "${f}.XXXXXX")" || return 1
  { [[ -f "${f}" ]] && cat "${f}"; printf '%s\n' "${line}"; } > "${tmp}" || { rm -f "${tmp}"; return 1; }
  mv -f "${tmp}" "${f}"
}

registry_remove_line() {  # <file> <line> — remove exact line, hardlink-safe
  local f="$1" line="$2" tmp
  [[ -f "${f}" ]] || return 0
  grep -qxF "${line}" "${f}" 2>/dev/null || return 0
  tmp="$(mktemp "${f}.XXXXXX")" || return 1
  grep -vxF "${line}" "${f}" > "${tmp}" || true
  mv -f "${tmp}" "${f}"
}

# ---- configuration that lives inside a conda env ----------------------------
# That same registry is a file the vsnp3 PACKAGE ships, so conda owns its path.
# Any transaction that replaces vsnp3 — `update-packages` (the dashboard's
# package update), a pin enforced by `install`/`update`, a --force-reinstall
# restore, a --fresh rebuild — unlinks this machine's file along with the old
# package and links the new package's copy, which lists only the upstream
# author's own paths. Ames HPC, 2026-11: the dashboard's vsnp3 3.36 -> 3.37
# update left the Reference Editor with one "path not found" location and
# Step 2 unable to find any project's reference folder, and nothing in the
# update's log said a thing had been lost.
#
# tools.yml names such files per tool (`env_config:`, paths inside the env).
# Every conda operation on a tool's env runs between env_config_save and
# env_config_restore, and what comes back is the ORIGINAL FILE, not a copy of
# it: the save hard-links it beside itself (.<name>.bdtools-kept), the
# transaction can only unlink the name, and the restore renames the link back
# over the package's copy. Same inode, so the same owner, group, permissions
# and ACLs, and a package update does not get to decide who may read or edit
# the site's reference locations. (A rename also leaves the package's copy, a
# hardlink into the package cache, untouched.) Who may is then checked like
# every other file in the env (env_access_settle below): every vSNP user must
# be able to read the list and, the site's decision of 2026-11-04, update it.
#
# Only when that link cannot be made (the kernel refuses hard links to another
# account's file under fs.protected_hardlinks, or a --fresh env lands on
# another filesystem) is a copy written instead: same contents, mode and ACLs,
# but owned by whoever ran the command — only root can give a file back to
# another account — and the message says so.
#
# A copy is also kept at ${BDTOOLS_HOME}/state/env-config/<tool>/<path> (one
# generation back as .prev) to compare against and to recover from by hand. A
# `.pending` beside it means "saved, not yet put back": an attempt that was
# killed mid-transaction leaves it, so the retry keeps what it saved BEFORE that
# attempt instead of saving the package's replacement over it. A pending copy
# from another run is never put back on its own — it may be older than edits
# made since — only named.
_env_config_stash() { printf '%s' "${BDTOOLS_HOME}/state/env-config/${1}/${2}"; }
_env_config_kept()  { printf '%s/.%s.bdtools-kept' "$(dirname "$1")" "$(basename "$1")"; }
_env_config_owner() { ls -ld "$1" 2>/dev/null | awk '{print $3 ":" $4}'; }
_env_config_field() { sed -n "s/^$2=//p" "$1" 2>/dev/null; }   # PENDING KEY

_env_config_same() {   # A B — same bytes?
  if command -v cmp >/dev/null 2>&1; then cmp -s "$1" "$2"; return; fi
  [[ "$(cat "$1" 2>/dev/null)" == "$(cat "$2" 2>/dev/null)" ]]
}

# _env_config_copy SRC DST — DST becomes a copy of SRC: its bytes always, and
# its mode, times and ACLs when they can be carried. 1, with cp's own words in
# ENV_CONFIG_COPY_ERR, only when the BYTES could not be copied.
#
# This was `cp -p SRC DST 2>/dev/null`, and it refused an update for two
# reasons that are not "the file cannot be read", while the message said
# exactly that (Ames HPC, 2026-11-20: `update-packages vsnp_gui` ran its
# eight-minute solve and stopped at "cannot copy ... Make it readable to
# tstuber", for a file tstuber could read):
#   * DST already there and read-only. cp -p gives the saved copy the
#     source's mode, so a read-only source left a copy the NEXT run could not
#     write over: the first save worked and every one after it failed. The
#     copy now goes to a new file that is renamed over the old one.
#   * the attributes would not travel. -p makes a mode or ACL that cannot be
#     set on the destination a failure, and the saved copy lives in a home
#     directory on another filesystem than the env. What the save exists for
#     is the bytes; the file's own attributes stay on the original, which is
#     what goes back (the hard link in _env_config_save_files).
ENV_CONFIG_COPY_ERR=""
ENV_CONFIG_COPY_ATTRS=1
_env_config_copy() {
  local src="$1" dst="$2" tmp err
  ENV_CONFIG_COPY_ERR=""; ENV_CONFIG_COPY_ATTRS=1
  if ! tmp="$(mktemp "${dst}.XXXXXX" 2>&1)"; then
    ENV_CONFIG_COPY_ERR="${tmp:-mktemp failed beside ${dst}}"; return 1
  fi
  if ! err="$(cp -p "${src}" "${tmp}" 2>&1)"; then
    # Bytes only, into a file nobody else can read: an update does not get
    # to widen who can read the site's file by way of its saved copy.
    ENV_CONFIG_COPY_ATTRS=0
    rm -f "${tmp}"
    if ! err="$(umask 077; cp "${src}" "${tmp}" 2>&1)"; then
      rm -f "${tmp}"; ENV_CONFIG_COPY_ERR="${err:-cp failed}"; return 1
    fi
  fi
  if ! err="$(mv -f "${tmp}" "${dst}" 2>&1)"; then
    rm -f "${tmp}"; ENV_CONFIG_COPY_ERR="${err:-mv failed}"; return 1
  fi
  return 0
}

_env_config_save_files() {   # TOOL ENVDIR — 1 when a declared file exists but cannot be copied
  local tool="$1" envdir="$2" rel src stash run kept why attrs
  [[ "${DRY_RUN:-0}" -eq 1 || -z "${tool}" || -z "${envdir}" ]] && return 0
  run="${BDTOOLS_RUN_ID}"
  for rel in $(manifest_get "${tool}" env_config 2>/dev/null || true); do
    src="${envdir}/${rel}"; stash="$(_env_config_stash "${tool}" "${rel}")"
    if [[ -f "${stash}.pending" ]]; then
      if [[ "$(_env_config_field "${stash}.pending" run)" == "${run}" ]]; then
        continue   # an attempt in THIS run never got to put it back: keep what it saved
      fi
      warn "${tool}: an earlier run was stopped while changing its env; the copy of ${rel} it saved is at ${stash}"
      rm -f "${stash}.pending"
    fi
    [[ -f "${src}" ]] || continue
    why=""
    if ! why="$(mkdir -p "$(dirname "${stash}")" 2>&1)"; then
      why="${why:-could not make $(dirname "${stash}")}"
    else
      why=""
      # The generation before is a courtesy, never a reason to refuse.
      if [[ -f "${stash}" ]] && ! _env_config_copy "${stash}" "${stash}.prev"; then
        info "  (the previous saved copy of ${rel} was not kept as .prev: ${ENV_CONFIG_COPY_ERR})"
      fi
      _env_config_copy "${src}" "${stash}" || why="${ENV_CONFIG_COPY_ERR}"
    fi
    if [[ -n "${why}" ]]; then
      warn "${tool}: cannot copy ${src} to ${stash} — not changing the env without a copy of it."
      info "  The update would replace it with the package's own copy."
      info "  What stopped the copy:  ${why}"
      if [[ ! -r "${src}" ]]; then
        info "  $(id -un) cannot read that file. Make it readable to $(id -un), or save it yourself, then run this again."
      else
        info "  $(id -un) can read that file, so the trouble is where the copy goes: $(dirname "${stash}")"
        info "  Check that folder can be written and has room, then run this again."
      fi
      return 1
    fi
    attrs="${ENV_CONFIG_COPY_ATTRS}"
    kept="$(_env_config_kept "${src}")"
    ln -f "${src}" "${kept}" 2>/dev/null || kept=""
    printf 'run=%s\nenv=%s\nkept=%s\nowner=%s\nwhen=%s\nattrs=%s\n' "${run}" "${envdir}" "${kept}" \
      "$(_env_config_owner "${src}")" "$(date '+%Y-%m-%d %H:%M:%S')" "${attrs}" > "${stash}.pending"
  done
  return 0
}

_env_config_restore_files() {   # TOOL ENVDIR — put back what a transaction replaced
  local tool="$1" envdir="$2" rel dst stash kept owner now attrs
  [[ "${DRY_RUN:-0}" -eq 1 || -z "${tool}" || -z "${envdir}" ]] && return 0
  for rel in $(manifest_get "${tool}" env_config 2>/dev/null || true); do
    dst="${envdir}/${rel}"; stash="$(_env_config_stash "${tool}" "${rel}")"
    [[ -f "${stash}.pending" && -f "${stash}" ]] || continue
    [[ "$(_env_config_field "${stash}.pending" run)" == "${BDTOOLS_RUN_ID}" ]] || continue
    # A failed create leaves no env to put it in; keep it pending for the retry.
    [[ -x "${envdir}/bin/python" ]] || continue
    kept="$(_env_config_field "${stash}.pending" kept)"
    owner="$(_env_config_field "${stash}.pending" owner)"
    attrs="$(_env_config_field "${stash}.pending" attrs)"
    # --fresh: the link went aside with the old env (discard_env_for_fresh).
    if [[ -n "${kept}" && ! -e "${kept}" && -n "${FRESH_ORIG:-}" && -n "${FRESH_ASIDE:-}" \
          && "${kept}" == "${FRESH_ORIG}/"* ]]; then
      kept="${FRESH_ASIDE}/${kept#"${FRESH_ORIG}/"}"
    fi
    if [[ -f "${dst}" ]] && _env_config_same "${stash}" "${dst}"; then
      [[ "${kept}" == "$(dirname "${dst}")/"* ]] && rm -f "${kept}"
      rm -f "${stash}.pending"; continue
    fi
    mkdir -p "$(dirname "${dst}")" 2>/dev/null || true
    # The original itself: renamed back in place, or — from an env set aside by
    # --fresh, which may yet be put back whole — linked, so both keep it.
    if [[ -n "${kept}" && -f "${kept}" ]] && _env_config_same "${stash}" "${kept}" \
       && if [[ "${kept}" == "$(dirname "${dst}")/"* ]]; then mv -f "${kept}" "${dst}"
          else ln -f "${kept}" "${dst}"; fi 2>/dev/null; then
      rm -f "${stash}.pending"
      ok "${tool}: kept this machine's ${rel} — the conda transaction had replaced it with the package's own copy"
      info "  put back as it was: same file, owner, group and permissions ($(grep -c . "${dst}" 2>/dev/null || echo 0) line(s))"
      continue
    fi
    if _env_config_copy "${stash}" "${dst}"; then
      rm -f "${stash}.pending"
      ok "${tool}: kept this machine's ${rel} — the conda transaction had replaced it with the package's own copy"
      if [[ "${attrs}" == "0" || "${ENV_CONFIG_COPY_ATTRS}" != "1" ]]; then
        # The original is gone and its permissions could not be saved with the
        # copy (or put on this one): the contents are back, readable by whoever
        # ran this. The access check that follows gives a shared env's file the
        # access its neighbours have; say so, since a person may need to look.
        info "  $(grep -c . "${dst}" 2>/dev/null || echo 0) line(s) carried over; a copy stays at ${stash}"
        warn "${tool}: its permissions could not be carried over, so ${dst} is readable by $(id -un) only until the access check below widens it."
        info "  Check afterwards with:  bin/bdtools access ${tool}"
      else
        info "  $(grep -c . "${dst}" 2>/dev/null || echo 0) line(s) carried over, with the same permissions; a copy stays at ${stash}"
      fi
      now="$(_env_config_owner "${dst}")"
      if [[ -n "${owner}" && "${now}" != "${owner}" ]]; then
        warn "${tool}: ${dst} is now owned by ${now} (it was ${owner}) — only root can give a file back to another account."
        info "  Restore the owner with:  sudo chown ${owner} ${dst}"
      fi
    else
      warn "${tool}: could not put back ${dst} (${ENV_CONFIG_COPY_ERR}) — the package's own copy is in place."
      info "  This machine's copy is saved at ${stash}. Put it back with:"
      info "      cp ${stash} ${dst}"
    fi
  done
  return 0
}

# ---- who can read an env after a transaction ------------------------------
# The same bracket also keeps a transaction from narrowing who can READ the env.
# Ames HPC, 2026-11-04: the dashboard's vsnp3 3.36 -> 3.37 update ran as one
# admin, through a conda whose package cache sat in his home directory. /home
# and /project are separate NFS exports, so conda copied every new file into the
# shared env instead of hard-linking it, and its copy carries the file's NFSv4
# ACL: each one arrived granting his home-directory group instead of the
# cluster's users. vSNP then started for him and died for everyone else with
# "libssl.so.3: cannot open shared object file: No such file or directory".
#
# After every transaction, bin/lib/env_access.py settle gives whatever it wrote
# that the env's own readers cannot read the access the rest of the env has
# (who the env's top directory is shared with defines who it is for). That
# includes the env_config files above: on Ames vsnp3's reference list came in
# with the same transaction and was just as unreadable. The start is taken before the transaction, less a margin for an NFS server
# clock ahead of this one; a create, rename or ACL write moves a file's ctime,
# which is what "since" compares.
ENV_ACCESS_SINCE=""
ENV_ACCESS_PROBLEM=""

env_access_mark() {   # note when the next transaction starts (the first mark wins)
  [[ -n "${ENV_ACCESS_SINCE}" ]] || ENV_ACCESS_SINCE="$(date +%s)"
}

env_access_settle() {   # TOOL ENVDIR — 1 (and ENV_ACCESS_PROBLEM) when what it wrote stays unreadable
  local tool="$1" envdir="$2" since="${ENV_ACCESS_SINCE}"
  ENV_ACCESS_SINCE=""
  [[ -n "${since}" && -d "${envdir}" ]] || return 0
  "${PYBIN:-python3}" "${KT_BIN_DIR}/lib/env_access.py" settle "${envdir}" \
      --since "$((since - 600))" ${tool:+--tool "${tool}"} && return 0
  ENV_ACCESS_PROBLEM="files this change wrote into ${envdir} cannot be read by everyone the env is shared with, so the tool will fail for them"
  return 1
}

env_config_save() {   # TOOL ENVDIR — 1 when a declared file exists but cannot be copied
  _env_config_save_files "$@" || return 1
  [[ "${DRY_RUN:-0}" -eq 1 || -z "${2:-}" ]] || env_access_mark
  return 0
}

env_config_restore() {   # TOOL ENVDIR — put back what a transaction replaced, then who can read it
  _env_config_restore_files "$@"
  [[ "${DRY_RUN:-0}" -eq 1 || -z "${2:-}" ]] || env_access_settle "${1:-}" "$2" || true
  return 0
}

# The old env came back whole (restore_env_from_fresh): nothing to put back,
# and its own hard link to the file is no longer needed.
env_config_forget() {   # TOOL
  local rel pending kept
  for rel in $(manifest_get "${1}" env_config 2>/dev/null || true); do
    pending="$(_env_config_stash "${1}" "${rel}").pending"
    kept="$(_env_config_field "${pending}" kept)"
    [[ -n "${kept}" ]] && rm -f "${kept}"
    rm -f "${pending}"
  done
}

# _kill_tree PID — SIGKILL PID and all descendants (mamba spawns worker children).
_kill_tree() {
  local p
  for p in $(pgrep -P "$1" 2>/dev/null); do _kill_tree "${p}"; done
  kill -9 "$1" 2>/dev/null || true
}

# ---- how long a step took, and which conda took it -------------------------
# A slow update can only be made faster once the log says which step was slow
# and which conda ran it. On the suite's build Mac a kraken2 package update
# solves in its env in 14 s and on three platforms in 26 s; on the Ames HPC the
# same update ran for over half an hour (2026-11-03) with nothing in the log to
# say where.
elapsed_since() {   # START (an earlier $SECONDS) -> "14s" or "3m 05s"
  local s=$(( SECONDS - $1 ))
  if (( s < 60 )); then printf '%ds' "${s}"; else printf '%dm %02ds' $(( s / 60 )) $(( s % 60 )); fi
}

# CONDA -> "conda 25.7.0, libmamba solver". The classic solver is the usual
# reason one machine's solves take many times longer than another's.
conda_describe() {
  local c="$1" v solver
  v="$("${c}" --version 2>/dev/null | head -1)"
  # No answer at all: conda did not run. Read as "no solver key", this said
  # "classic solver" and offered a solver switch for a conda this account could
  # not start (Ames HPC, 2026-12-15, exit 126).
  if [[ -z "${v}" ]]; then printf 'did not run'; return 0; fi
  case "$(basename "${c}")" in
    mamba|micromamba) printf '%s' "${v}"; return 0;;
  esac
  solver="$("${c}" config --show solver 2>/dev/null | sed -n 's/^solver:[[:space:]]*//p')"
  [[ -n "${solver}" ]] || solver="$("${c}" config --show experimental_solver 2>/dev/null \
                                    | sed -n 's/^experimental_solver:[[:space:]]*//p')"
  printf '%s, %s solver' "${v:-conda}" "${solver:-classic}"
}

# Solve with libmamba when conda's own settings say classic and libmamba is
# there to use. Exports CONDA_SOLVER for the rest of this run and changes no
# setting; say_conda says so.
#
# conda 26.3.2 ships libmamba and defaults to it, but one `solver: classic` line
# in any .condarc wins. On the Ames HPC (2026-12-15) the two-package update sat
# on its first solve for two hours that way, under a warning telling an admin how
# to change the setting. `conda info` names libmambapy only when the solver really
# loads, so a conda without it keeps what it has (and that warning).
# BDTOOLS_CONDA_SOLVER=classic keeps the classic solver.
_SOLVER_ASKED=""
_SOLVER_WAS=""     # where `classic` was set, once switched away from it
conda_use_libmamba() {   # CONDA
  [[ "$(basename "$1")" == conda && "${_SOLVER_ASKED}" != "$1" ]] || return 0
  _SOLVER_ASKED="$1"
  [[ "${BDTOOLS_CONDA_SOLVER:-}" != classic ]] || return 0
  # Captured, not piped into grep -q: under pipefail a conda still writing when
  # grep leaves would read as "not classic".
  local said
  said="$("$1" config --show solver 2>/dev/null || true)"
  [[ "${said}" =~ ^solver:[[:space:]]*classic ]] || return 0
  said="$(CONDA_SOLVER=libmamba "$1" info 2>/dev/null || true)"
  [[ "${said}" =~ solver/libmamba.*libmambapy/ ]] || return 0
  _SOLVER_WAS="$("$1" config --show-sources 2>/dev/null | awk '
    /^==> .* <==$/ { src = $0; sub(/^==> /, "", src); sub(/ <==$/, "", src); next }
    /^(experimental_)?solver:[ \t]*classic/ { was = src }
    END { printf "%s", was }' || true)"
  case "${_SOLVER_WAS}" in
    "")      _SOLVER_WAS="its settings";;
    envvars) _SOLVER_WAS="the CONDA_SOLVER environment variable";;
  esac
  export CONDA_SOLVER=libmamba
}

# Say once per run which conda is about to solve, and flag the classic solver.
_CONDA_SAID=""
say_conda() {   # CONDA
  [[ "${_CONDA_SAID}" == "$1" ]] && return 0
  _CONDA_SAID="$1"
  local d real="$1" names=""; d="$(conda_describe "$1")"
  case "$1" in
    */cache/conda-moved/*)
      real="$(sed -n 's/^# conda: //p' "$1" 2>/dev/null | head -1)"
      names="$(sed -n 's/^# names: //p' "$1" 2>/dev/null | head -1)";;
  esac
  info "  conda: ${real} (${d})"
  [[ -z "${names}" ]] || info "    started through its own python: its first line names ${names}, which is not on this machine"
  [[ -z "${_SOLVER_WAS}" ]] || info "    ${_SOLVER_WAS} asks for the slow classic solver; libmamba is used for this run instead"
  if [[ "${d}" == "did not run" ]]; then
    warn "this account could not run that conda (\`$1 --version\` gave nothing), so nothing below can be solved"
    info "  check it:  bin/bdtools access conda"
    info "  repair it, as its owner or an admin:  bin/bdtools access conda --fix"
  elif [[ "${d}" == *"classic solver" ]]; then
    warn "this conda uses the classic solver — every solve and install below takes many times"
    info "  longer than with libmamba (conda's default since 23.10). An admin can switch it for"
    info "  everyone who uses this conda:"
    info "      $1 install -n base conda-libmamba-solver"
    info "      $1 config --system --set solver libmamba"
  fi
}

# ---- why a conda solve stopped ------------------------------------------------
# A failed `conda install --dry-run` is not always "these versions conflict".
# Conda can stop before it solves anything, and then the env has told us nothing:
#   • a pin in conda's own settings (pinned_packages in a .condarc, the
#     CONDA_PINNED_PACKAGES variable, or the env's conda-meta/pinned) holds a
#     package at another version — SpecsConfigurationConflictError;
#   • it could not download the package lists (network, proxy, certificates,
#     an unaccepted channel licence).
# Both used to be reported as "these versions cannot coexist in the existing env
# … this is a property of the env, not a failed download", and recorded so the
# update was never offered again. On SciComp (2026-12-08) the cause was one line
# in the user's own ~/.condarc, `pinned_packages: [sra-tools=3.0.10]`, and the
# message sent him to rebuild the env. Only a solve that ran and said no is
# evidence about the env; everything else is said plainly and not recorded.

# The one-line reason a solve failed, out of conda's ~200-line dependency tree.
# The tree is worth keeping in a log; it is not worth being the whole answer.
#
# Several shapes have to be recognised, and the FIRST version of this matched only
# one of them — so a Mac user got "these versions cannot coexist" with no reason
# printed at all, which is worse than the tree:
#   • "requires X, but none of the providers can be installed"   (env conflict)
#   • "nothing provides X needed by Y"                           (missing build)
#   • "does not exist (perhaps a missing channel)"               (missing build)
#   • "PackagesNotFoundError" / "not available from current channels"
# Falls back to the first line under conda's own summary header, so something
# useful is always printed.
_solve_headline() {
  local out
  out="$(grep -m1 -E 'requires .*, but none of the providers can be installed|nothing provides .* needed by|does not exist \(perhaps a missing channel\)|not available from current channels|PackagesNotFoundError' "$1" 2>/dev/null || true)"
  if [[ -z "${out}" ]]; then
    out="$(sed -n '/Encountered problems while solving/,$p' "$1" 2>/dev/null \
           | sed -n '2p' || true)"
  fi
  # conda's own exception line next ("CondaHTTPError: HTTP 000 …"). Before it, the
  # fallback below took the first line with "failed" in it, which is conda's
  # progress line "Collecting package metadata (repodata.json): failed" — printed
  # just above the real error, and saying nothing about it (SciComp, 2026-12-08).
  [[ -z "${out}" ]] && out="$(conda_error_line "$1")"
  [[ -z "${out}" ]] && out="$(grep -E '[Ee]rror|[Ff]ailed' "$1" 2>/dev/null \
                              | grep -m1 -vE '^(Collecting package metadata|Solving environment)' || true)"
  out="$(printf '%s' "${out}" | sed 's/^[[:space:]]*-[[:space:]]*//;s/^[[:space:]]*//')"
  # "…not available from current channels:" names the package on the NEXT line, so
  # the headline alone would say nothing about WHICH package. Pull it in.
  if [[ "${out}" == *: ]]; then
    local nxt
    nxt="$(grep -A3 -m1 -F "${out}" "$1" 2>/dev/null | sed -n '2,4p' \
           | grep -m1 -E '^[[:space:]]*-' | sed 's/^[[:space:]]*-[[:space:]]*//' || true)"
    [[ -n "${nxt}" ]] && out="${out} ${nxt}"
  fi
  printf '%s' "${out}"
}

# Is the failure "this build does not exist here" rather than "it conflicts with
# what is in the env"? The remedy is completely different: rebuilding the env
# cannot conjure a macOS build of a Linux-only package, so suggesting it there sends
# someone on a long, futile rebuild. mlst 2.34+ is the live example — noarch, but it
# depends on libxcrypt1, which has no macOS build at all.
_solve_is_unavailable() {
  grep -qE 'nothing provides|does not exist \(perhaps a missing channel\)|not available from current channels|PackagesNotFoundError' "$1" 2>/dev/null
}


# The exception line conda itself raised, e.g. "CondaHTTPError: HTTP 000 CONNECTION
# FAILED for url …" or "SpecsConfigurationConflictError: Requested specs conflict
# with configured specs." Empty when there is none.
conda_error_line() {   # LOG
  grep -m1 -E '^[A-Za-z]*(Error|Exception):' "$1" 2>/dev/null | sed 's/[[:space:]]*$//' || true
}

# What conda said when it stopped for a reason none of the kinds below name:
# its own exception line, else mamba's ("critical libmamba Could not open
# lockfile …", which has no "Error:" in it), else the last thing it printed.
# Never empty when the log has anything in it. The Ames HPC run of 2026-12-11
# ended "irma_gui: conda stopped before solving" with nothing after it, and the
# same unexplained offer came back on every run.
conda_stop_line() {   # LOG
  local line
  line="$(conda_error_line "$1")"
  [[ -n "${line}" ]] || line="$(grep -m1 -E '^(critical|error)[[:space:]]+libmamba' "$1" 2>/dev/null                                 | sed -E 's/[[:space:]]+/ /g; s/ $//' || true)"
  [[ -n "${line}" ]] || line="$(grep -vE '^[[:space:]]*$' "$1" 2>/dev/null | tail -1                                 | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' || true)"
  printf '%s' "${line}"
}

# The memory this session may use, "64 GB", or "" when nothing says. A Slurm
# job's own figure first, then the cgroup the process runs in.
session_memory_limit() {
  local mb="${SLURM_MEM_PER_NODE:-}"
  if [[ -z "${mb}" && "${SLURM_MEM_PER_CPU:-}" =~ ^[0-9]+$ && "${SLURM_CPUS_ON_NODE:-}" =~ ^[0-9]+$ ]]; then
    mb=$(( SLURM_MEM_PER_CPU * SLURM_CPUS_ON_NODE ))
  fi
  if [[ "${mb}" =~ ^[0-9]+$ && "${mb}" -gt 0 ]]; then
    printf '%s GB' "$(( (mb + 512) / 1024 ))"; return 0
  fi
  local cg v f
  cg="$(awk -F: '$1 == "0" { print $3; exit }' /proc/self/cgroup 2>/dev/null || true)"
  for f in "/sys/fs/cgroup${cg}/memory.max" /sys/fs/cgroup/memory.max \
           /sys/fs/cgroup/memory/memory.limit_in_bytes; do
    [[ -r "${f}" ]] || continue
    v="$(cat "${f}" 2>/dev/null || true)"
    # cgroup v1 writes "no limit" as a number near 2^63.
    if [[ "${v}" =~ ^[0-9]+$ && ${#v} -lt 16 ]]; then
      printf '%s GB' "$(( v / 1073741824 ))"; return 0
    fi
  done
  return 0
}

# One line on how a conda command ended, for an exit that left no reason in
# its log. 128+N is signal N: 9 is the kernel's out-of-memory kill, and a
# process killed that way prints nothing.
conda_exit_note() {   # RC [ELAPSED]
  local rc="$1" sig lim
  if [[ "${rc}" -gt 128 ]]; then
    sig=$(( rc - 128 ))
    case "${sig}" in
      9)  lim="$(session_memory_limit)"
          printf 'conda was killed (signal 9) before it finished — most often it ran out of memory%s' \
                 "${lim:+; this session may use ${lim}}";;
      15) printf 'conda was stopped (signal 15) before it finished';;
      11) printf 'conda crashed (signal 11) before it finished';;
      6)  printf 'conda aborted (signal 6) before it finished';;
      *)  printf 'conda was stopped by signal %s before it finished' "${sig}";;
    esac
  elif [[ "${rc}" -eq 126 ]]; then
    # The shell found conda and was refused it: conda itself, or the python
    # its first line names, is not executable by this account. On a site
    # whose shared tree is shared through ACLs, files a later conda run wrote
    # can lack them (Ames HPC, 2026-11 and 2026-12).
    printf 'this account may not run conda (exit 126: it, or the python it starts, is not executable for this account) — check: bin/bdtools access conda; repair, as its owner or an admin: bin/bdtools access conda --fix'
  elif [[ "${rc}" -eq 127 ]]; then
    printf 'conda, or the python it starts, was not found (exit 127)'
  elif [[ "${rc}" -eq 124 ]]; then
    printf 'conda was still solving after %s and was stopped' "${2:-its time limit}"
  else
    printf 'conda ended with exit code %s' "${rc}"
  fi
}

# Run a conda command with everything it prints in LOG. On failure the log
# gains a last line saying how it ended (conda_exit_note), so a conda that dies
# without a word — the Ames HPC update of 2026-12-15 ended "conda stopped before
# solving" with an empty log — still leaves a reason that conda_stop_line
# quotes. Python output unbuffered, so what conda had printed reaches the log
# even when it is killed. Returns conda's own status.
#
# Says once a minute that it is still at it (on stderr: one caller reads
# stdout), and stops conda after SOLVE_LIMIT seconds, else BDTOOLS_SOLVE_MAX_SECS
# (default 2400, 0 = no limit), returning 124. A solve can spin for hours without
# ever answering, and it looked exactly like one that was working (Ames HPC,
# 2026-12-15).
#
# PYTHONHASHSEED is fixed because the order conda hands the solver its requests
# follows python's hash order, and on a hard set that order alone decides between
# one minute and never: ncbi-amrfinderplus 4.2.22 into amr_plus_gui's env, six
# seeds, two finished. Fixed, the install repeats the solve the dry run finished.
conda_logged() {   # LOG CMD...
  local logf="$1" rc=0 pid t0=${SECONDS} e=0 next=60 nap=0.1 took=""
  local limit="${SOLVE_LIMIT:-${BDTOOLS_SOLVE_MAX_SECS:-2400}}"; shift
  PYTHONUNBUFFERED=1 PYTHONHASHSEED="${PYTHONHASHSEED:-0}" "$@" > "${logf}" 2>&1 &
  pid=$!
  # A background job does not get the terminal's Ctrl-C: pass it on.
  trap '_kill_tree "${pid}"; exit 130' INT TERM
  while kill -0 "${pid}" 2>/dev/null; do
    sleep "${nap}"
    e=$(( SECONDS - t0 ))
    [[ ${e} -lt 2 ]] || nap=1
    if [[ ${limit} -gt 0 && ${e} -ge ${limit} ]]; then
      took="$(elapsed_since "${t0}")"
      _kill_tree "${pid}"
      break
    fi
    if [[ ${e} -ge ${next} ]]; then
      info "    … still solving ($(elapsed_since "${t0}"))" >&2
      next=$(( next + 60 ))
    fi
  done
  { wait "${pid}" || rc=$?; } 2>/dev/null
  trap - INT TERM
  [[ -z "${took}" ]] || rc=124
  if [[ ${rc} -ne 0 ]]; then
    # A refused or missing command: the shell said which file it could not
    # run, and that one line is the whole log; keep its words. bash 3.2 under
    # `set -e` reports the refusal as 1 rather than 126, so the line decides.
    local said="" code="${rc}" lines
    lines="$(grep -cvE '^[[:space:]]*$' "${logf}" 2>/dev/null || true)"
    if [[ "${lines:-0}" -le 1 ]]; then
      said="$(grep -m1 -E '(Permission denied|bad interpreter.*|cannot execute.*|[Nn]o such file or directory|command not found)$' \
                "${logf}" 2>/dev/null | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' || true)"
    fi
    if [[ -n "${said}" && ( ${rc} -eq 1 || ${rc} -eq 126 || ${rc} -eq 127 ) ]]; then
      case "${said}" in
        *"command not found"|*"No such file or directory") code=127;;
        *) code=126;;
      esac
    else
      said=""
    fi
    printf '\nbdtools: %s%s\n' "$(conda_exit_note "${code}" "${took}")" "${said:+ (the shell: ${said})}" \
      >> "${logf}" 2>/dev/null || true
  fi
  return ${rc}
}

# LOG -> timeout | pin | unavailable | conflict | fetch | other
#   timeout      bdtools stopped a solve that had not finished   (not evidence)
#   pin          a pinned spec in conda's settings blocks the request (not the env)
#   unavailable  the build does not exist for this platform      (evidence)
#   conflict     the solve ran and the set cannot coexist         (evidence)
#   fetch        conda could not download the package lists       (not evidence)
#   other        conda stopped for some other reason              (not evidence)
# The pin check comes first: conda prints "Collecting package metadata
# (repodata.json): failed" above that error too.
conda_failure_kind() {   # LOG
  local f="$1"
  # First: the classic solver prints "Found conflicts!" while still looking.
  if grep -q '^bdtools: conda was still solving after ' "${f}" 2>/dev/null; then
    echo timeout
  elif grep -qE 'SpecsConfigurationConflictError|Requested specs conflict with configured specs' "${f}" 2>/dev/null; then
    echo pin
  elif _solve_is_unavailable "${f}"; then
    echo unavailable
  elif grep -qE 'UnsatisfiableError|Encountered problems while solving|but none of the providers can be installed|Found conflicts|are incompatible|Could not solve for environment specs' "${f}" 2>/dev/null; then
    echo conflict
  elif grep -qE 'CondaHTTPError|CondaSSLError|SSLError|ProxyError|HTTP 000|CONNECTION FAILED|ConnectionError|Max retries exceeded|Could not resolve host|UnavailableInvalidChannel|CondaToSNonInteractiveError|Terms of Service have not been accepted|repodata\.json\): failed' "${f}" 2>/dev/null; then
    echo fetch
  else
    echo other
  fi
}

# The pinned specs conda named as blocking the request, one per line, from the
# "pinned specs:" list under SpecsConfigurationConflictError.
conda_conflicting_pins() {   # LOG
  awk '/^[[:space:]]*pinned specs:/ { p = 1; next }
       p && /^[[:space:]]*- / { sub(/^[[:space:]]*- /, ""); sub(/[[:space:]]+$/, ""); print; next }
       p { exit }' "$1" 2>/dev/null || true
}

# Where a pinned spec is set: the env's conda-meta/pinned, a .condarc path, or
# "envvars" (CONDA_PINNED_PACKAGES). Empty when it cannot be found.
conda_pin_source() {   # CONDA ENVDIR SPEC
  local conda="$1" envdir="$2" name="${3%%[=<>!~ ]*}"
  if [[ -f "${envdir}/conda-meta/pinned" ]] \
     && awk -v n="${name}" '{ s = $0; sub(/^[[:space:]]+/, "", s); sub(/[=<>!~ ].*/, "", s); if (s == n) f = 1 } END { exit !f }' \
            "${envdir}/conda-meta/pinned" 2>/dev/null; then
    printf '%s' "${envdir}/conda-meta/pinned"; return 0
  fi
  "${conda}" config --show-sources 2>/dev/null | awk -v n="${name}" '
    /^==> .* <==$/       { src = $0; sub(/^==> /, "", src); sub(/ <==$/, "", src); inpin = 0; next }
    /^pinned_packages:/  { inpin = 1; next }
    /^[^ \t-]/           { inpin = 0 }
    inpin && /^[ \t]*- / { v = $0; sub(/^[ \t]*- /, "", v); sub(/[=<>!~ ].*/, "", v)
                           if (v == n) { printf "%s", src; exit } }' || true
}

# Say why conda stopped short of a solve, and what fixes it. Sets
# CONDA_STOP_SUMMARY to one line for the run's closing summary. Records nothing:
# the env was never asked, so there is nothing to remember about it.
CONDA_STOP_SUMMARY=""
explain_conda_stop() {   # TOOL KIND LOG CONDA ENVDIR
  local tool="$1" kind="$2" logf="$3" conda="$4" envdir="$5"
  local line pins p src
  line="$(conda_stop_line "${logf}")"
  case "${kind}" in
    timeout)
      line="$(grep -m1 '^bdtools: conda was still solving after ' "${logf}" 2>/dev/null | sed 's/^bdtools: //' || true)"
      warn "${tool}: ${line}. It had not found an answer either way."
      info "  Give it longer: run the same command from a terminal with BDTOOLS_SOLVE_MAX_SECS=7200 in front."
      info "  Or rebuild the env, which solves everything together:  bin/bdtools install ${tool} --fresh"
      info "  Nothing was changed and nothing recorded. Full conda output: ${logf}"
      CONDA_STOP_SUMMARY="${tool}: ${line}"
      return 0
      ;;
    pin)
      pins="$(conda_conflicting_pins "${logf}")"
      warn "${tool}: conda would not try these versions — a pin in conda's settings on this machine holds:"
      while IFS= read -r p; do
        [[ -n "${p}" ]] || continue
        src="$(conda_pin_source "${conda}" "${envdir}" "${p}")"
        info "    ${p}"
        case "${src}" in
          "")
            info "      set somewhere in conda's settings; find it with:  ${conda} config --show-sources";;
          envvars)
            info "      set by the CONDA_PINNED_PACKAGES environment variable: unset it, then run this again";;
          */conda-meta/pinned)
            info "      set in the env's own pin file: ${src}"
            info "      remove that line, then run this again";;
          *)
            info "      set in ${src}"
            if [[ -w "${src}" ]]; then
              info "      remove it:  ${conda} config --file ${src} --remove pinned_packages ${p}"
            else
              info "      that file is not yours to change; ask whoever looks after this conda"
            fi;;
        esac
      done <<< "${pins}"
      [[ -n "${pins}" ]] || info "    (find it with:  ${conda} config --show-sources — look for pinned_packages)"
      info "  A setting on this machine, not a conflict in the env."
      CONDA_STOP_SUMMARY="${tool}: a conda pin on this machine blocks the update ($(printf '%s' "${pins}" | tr '\n' ' ' | sed 's/ *$//')) — see above"
      ;;
    fetch)
      warn "${tool}: conda could not download the package lists, so nothing was checked."
      [[ -n "${line}" ]] && info "  conda: ${line}"
      info "  A network, proxy or certificate problem on this machine, not a conflict in the env."
      CONDA_STOP_SUMMARY="${tool}: conda could not reach its channels${line:+ — ${line}}"
      ;;
    *)
      warn "${tool}: conda stopped before it could check these versions."
      [[ -n "${line}" ]] && info "  conda: ${line}"
      CONDA_STOP_SUMMARY="${tool}: conda stopped before solving${line:+ — ${line}}"
      ;;
  esac
  info "  Nothing was changed and nothing recorded: once that is fixed, run this again."
  info "  Full conda output: ${logf}"
}

# ---- room for an install -----------------------------------------------------
# Every install asks bin/lib/storage.py whether the filesystems it is about to
# write have room, and stops — exit 28 (ENOSPC), before writing anything — when
# one does not, with a block that says how much is needed, where, and how much
# is there (storage.py has the estimate and why running out half-way is the
# case worth stopping for). --dry-run prints the verdict and carries on.
# BDTOOLS_SKIP_STORAGE_CHECK=1 skips it, for a filesystem whose free space
# statvfs misreports.
STORAGE_PY="${KT_BIN_DIR}/lib/storage.py"
STORAGE_SHORT_EXIT=28

_storage_run() {   # storage.py args… — exits 28 when it says there is no room
  local rc=0
  if [[ "${BDTOOLS_SKIP_STORAGE_CHECK:-0}" == 1 ]]; then
    warn "storage check skipped (BDTOOLS_SKIP_STORAGE_CHECK=1)"; return 0
  fi
  [[ "${DRY_RUN:-0}" -eq 1 ]] && set -- "$@" --report-only
  "${PYBIN}" "${STORAGE_PY}" "$@" || rc=$?
  [[ ${rc} -eq 0 ]] && return 0
  [[ ${rc} -eq ${STORAGE_SHORT_EXIT} ]] && exit ${STORAGE_SHORT_EXIT}
  warn "the storage check could not run (exit ${rc}) — going ahead without it"
  return 0
}

# storage_preflight_env TOOL ENVDIR new|update WHAT RERUN [SOLVE_LOG]
# A conda operation on a tool's env: the env and conda's package cache.
# SOLVE_LOG is a `--dry-run` solve of the same change, when there is one — its
# download total is the best estimate there is.
storage_preflight_env() {
  local conda disk a=(env --tool "$1" --env "$2" --mode "$3" --what "$4" --rerun "$5")
  conda="$(detect_conda 2>/dev/null || true)"
  disk="$(manifest_get "$1" disk_gb 2>/dev/null || true)"
  [[ -n "${conda}" ]] && a+=(--conda "${conda}")
  [[ -n "${disk}" ]] && a+=(--disk-gb "${disk}")
  [[ -n "${6:-}" ]] && a+=(--solve-log "$6")
  _storage_run "${a[@]}"
}

# storage_preflight WHAT RERUN BYTES:PATH:LABEL… — anything else of known size.
storage_preflight() {
  local what="$1" rerun="$2" n a=(); shift 2
  for n in "$@"; do a+=(--need "${n}"); done
  _storage_run need --what "${what}" --rerun "${rerun}" "${a[@]}"
}

# ---- Step 2 VCF databases (kapurlab/vcf_db_directories) ---------------------
# The lab's curated VCF comparison databases for vSNP Step 2, published at
# github.com/kapurlab/vcf_db_directories with the exact 2-level layout the GUI
# auto-discovers under vcf_db_folders_root (<reference>/<db_name>/*.vcf).
# Seeded ONCE per machine: the marker means an admin who later removes a DB
# never has it silently re-added, and an existing entry of the same name is
# never overwritten. Clone failure is a warn, not a die — these databases are
# an enhancement, and the repo may be unreachable (offline install, private).
VCF_DB_DIRS_REPO="https://github.com/kapurlab/vcf_db_directories.git"

seed_vcf_db_directories() {  # <vcf_db_folders_root> <clone_parent_dir>
  local db_root="$1" clone_parent="$2"
  local marker="${BDTOOLS_HOME}/state/vcf-db-directories.seeded"
  [[ -f "${marker}" ]] && return 0
  [[ "${DRY_RUN:-0}" -eq 1 ]] && { echo "  [dry-run] clone ${VCF_DB_DIRS_REPO} -> ${clone_parent}/vcf_db_directories; link into ${db_root}"; return 0; }
  local dest="${clone_parent}/vcf_db_directories"
  if [[ ! -d "${dest}" ]]; then
    mkdir -p "${clone_parent}"
    # Same line-ending pin as ensure_checkout: a global autocrlf=true on WSL
    # would put CRLF into every cloned VCF, which vSNP's parsers then choke on.
    if ! git -c core.autocrlf=false -c core.eol=lf clone --depth 1 "${VCF_DB_DIRS_REPO}" "${dest}" 2>/dev/null; then
      warn "could not clone ${VCF_DB_DIRS_REPO} (offline?) — Step 2 VCF databases not seeded; re-run 'bdtools setup-databases vcf-dbs' later"
      return 0
    fi
  fi
  mkdir -p "${db_root}"
  local d name linked=0
  for d in "${dest}"/*/; do
    [[ -d "${d}" ]] || continue
    name="$(basename "${d}")"
    case "${name}" in .*) continue;; esac
    if [[ ! -e "${db_root}/${name}" ]]; then
      ln -sfn "${d%/}" "${db_root}/${name}" && linked=$((linked+1))
    fi
  done
  mkdir -p "${BDTOOLS_HOME}/state"
  printf 'when=%s\nclone=%s\nroot=%s\nlinked=%s\n' \
    "$(date -u +%FT%TZ)" "${dest}" "${db_root}" "${linked}" > "${marker}"
  ok "Step 2 VCF databases seeded: ${dest} -> ${db_root} (${linked} linked)"
}
