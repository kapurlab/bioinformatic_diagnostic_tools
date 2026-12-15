#!/usr/bin/env bash
# update-packages.sh — move a tool's ANALYSIS packages to the newest release on
# their conda channel, then bump the manifest pin to match.
#
#   bdtools update-packages <tool|all> [--dry-run] [--to NAME=VERSION] [--yes]
#   bdtools update-packages <tool|all> --check-pins [--platform L1,L2]
#
# A package is only moved to a version installable on EVERY platform the lab deploys
# to (default linux-64, osx-64, osx-arm64). Cross-platform consistency outranks being
# current: an update that lands on Linux and cannot land on macOS does not make the
# lab more current, it makes two machines disagree about what produced a result.
# --local-only overrides, for a machine-specific experiment.
#
# --check-pins verifies that the versions pinned in tools.yml can actually be
# installed on every platform the lab deploys to (default linux-64, osx-64,
# osx-arm64). Run it whenever you change a pin: a pin can be jointly unsatisfiable,
# or installable here and impossible elsewhere. Needs the network; takes minutes.
#
# This is deliberately NOT part of `bdtools update <tool>`. That command moves the
# GUI checkout to a new release tag and rebuilds its environment; this one changes
# the science inside an existing environment. Different blast radius, different
# decision, so a different command — and the dashboard shows them as separate
# updates for the same reason.
#
# What one package update does, in order:
#
#   1. resolve the newest version on the channel (api.anaconda.org, no solve),
#   2. conda install <pkg>=<newest> into the tool's env,
#   3. RE-APPLY the tool's local patches. This step is why a bare `conda install`
#      is not a safe way to do this by hand: vsnp_gui carries kapurlab patches to
#      the packaged vsnp3 (the minus-strand annotation fix among them), and a fresh
#      package overwrites the patched files. Losing that silently changes results,
#      which is the worst possible failure mode for a diagnostic tool.
#   4. verify the env still imports/runs the tool's entry point,
#   5. rewrite the pin in tools.yml so the next build reproduces this version.
#
# Any step failing leaves the remaining packages alone and reports at the end.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

TARGET=""
TO=""
ASSUME_YES=0
CHECK_PINS=0
LOCAL_ONLY=0
ALLOW_REPORT_ONLY=0
CONDA_BIN=""
# The platforms the lab deploys to. A pin has to be installable on all of them.
PLATFORMS="linux-64,osx-64,osx-arm64"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; export DRY_RUN; shift;;
    --to)      TO="${2:?--to needs NAME=VERSION}"; shift 2;;
    --to=*)    TO="${1#--to=}"; shift;;
    --yes|-y)  ASSUME_YES=1; shift;;
    --check-pins) CHECK_PINS=1; shift;;
    --local-only) LOCAL_ONLY=1; shift;;
    --allow-report-only) ALLOW_REPORT_ONLY=1; shift;;
    --platform)   PLATFORMS="${2:?--platform needs a comma-separated list}"; shift 2;;
    --platform=*) PLATFORMS="${1#--platform=}"; shift;;
    -h|--help) sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0;;
    -*)        die "unknown option: $1 (see: bdtools update-packages --help)";;
    *)         TARGET="$1"; shift;;
  esac
done
[[ -n "${TARGET}" ]] || die "usage: bdtools update-packages <tool|all> [--to NAME=VERSION]"

_need_python
PKG_PY="${KT_BIN_DIR}/lib/packages.py"

# --check-pins — can the pins in tools.yml actually be installed, on every platform
# the lab deploys to?
#
# This is the gate that was missing, and both pin mistakes would have been caught by
# it. A pin can be wrong in two ways that nothing offline detects:
#   * jointly unsatisfiable — each package is fine alone, the set is not
#     (ncbi-amrfinderplus 4.2.7 + kraken2 2.17.1 + mlst 2.35.0);
#   * fine here, impossible elsewhere — mlst 2.34+ is NOARCH, so it looks portable,
#     and still cannot be installed on macOS because it depends on libxcrypt1, which
#     has no macOS build.
#
# It runs a real dry-run solve per tool per platform, so it needs the network and
# takes minutes. Run it when changing a pin, not on every command.
#
# CONDA_OVERRIDE_OSX is required for the osx targets: solving for a foreign platform
# otherwise fails on a missing __osx virtual package, which reads exactly like a real
# dependency conflict and sends you after the wrong thing. linux-64 needs the same
# for __glibc when the host is not Linux — see _solve_env_for.

# _solve_env_for <platform> — set SOLVE_ENV to the `env VAR=…` prefix a dry-run
# solve for <platform> needs on THIS host. The virtual packages a foreign platform
# requires are absent unless overridden, and their absence reads exactly like a real
# conflict: from a Mac every linux-64 solve failed on "__glibc … missing on the
# system", so a Mac's gate refused vsnp3 3.37 (via vcflib -> libzlib) and irma 1.4.0
# (via samtools -> openssl) on Linux, where both install. On a Linux host the real
# glibc is detected and is the right answer, so it is not overridden. 2.28 is EL8,
# the oldest Linux the lab deploys to.
#
# Always starts with `env`, so the array is never empty: macOS's /bin/bash is 3.2,
# where "${arr[@]}" of an empty array under `set -u` is an unbound-variable error.
# The old `pre=()` for linux-64 killed the gate's subshell on its first platform,
# the substitution came back empty, and empty means "installable everywhere" — on a
# Mac the gate passed every set without solving anything.
_solve_env_for() {
  SOLVE_ENV=(env)
  case "$1" in
    osx-*)   SOLVE_ENV+=(CONDA_OVERRIDE_OSX=13.0);;
    linux-*) [[ "$(uname -s)" == Linux ]] || SOLVE_ENV+=(CONDA_OVERRIDE_GLIBC=2.28);;
  esac
}

check_pins() {
  local conda; conda="$(detect_conda)" || die "conda/mamba not found."
  CONDA_BIN="${conda}"
  conda_use_libmamba "${conda}"
  local failures=0 checked=0
  local tool specs plat spec pkg ver pyver
  for tool in $(targets); do
    specs="$(manifest_get "${tool}" packages 2>/dev/null || true)"
    [[ -n "${specs}" ]] || continue
    local -a want=()
    for spec in ${specs}; do
      pkg="${spec##*::}"; ver="${pkg#*=}"; pkg="${pkg%%=*}"
      [[ -n "${ver}" && "${ver}" != "${pkg}" ]] && want+=("${pkg}=${ver}")
    done
    [[ ${#want[@]} -gt 0 ]] || continue
    # Match the python the tool's env is built with, since that constrains the solve.
    pyver="$(_tool_pyver "${tool}" "$(tool_env_prefix "${tool}" 2>/dev/null || true)")"
    log "${tool}: ${want[*]}  (${pyver})"
    for plat in ${PLATFORMS//,/ }; do
      checked=$((checked + 1))
      local logf="${BDTOOLS_HOME}/logs/${tool}-pins-${plat}.log"
      mkdir -p "$(dirname "${logf}")"
      _solve_env_for "${plat}"
      if conda_logged "${logf}" "${SOLVE_ENV[@]}" "${conda}" create --dry-run -y -n "bdtools-pincheck-$$" \
           --platform "${plat}" -c conda-forge -c bioconda \
           "${pyver}" "${want[@]}"; then
        ok "  ${plat}: installable"
      else
        failures=$((failures + 1))
        local why; why="$(_solve_headline "${logf}")"
        case "$(conda_failure_kind "${logf}")" in
          conflict|unavailable) warn "  ${plat}: NOT installable";;
          *) warn "  ${plat}: could not be checked — conda stopped before solving"
             why="$(conda_stop_line "${logf}")";;
        esac
        [[ -n "${why}" ]] && info "      ${why}"
        info "      full output: ${logf}"
      fi
    done
  done
  echo
  if [[ ${checked} -eq 0 ]]; then
    warn "no pinned analysis packages found to check."
    return 0
  fi
  if [[ ${failures} -gt 0 ]]; then
    warn "${failures} of ${checked} pin/platform combination(s) cannot be installed."
    info "  Pick versions that solve everywhere the lab deploys, then re-run this."
    return 1
  fi
  ok "every pinned package set is installable on: ${PLATFORMS}"
}

targets() {
  if [[ "${TARGET}" == "all" ]]; then manifest_names; else
    manifest_has "${TARGET}" || die "no tool named '${TARGET}' in the manifest"
    echo "${TARGET}"
  fi
}

# Two different outcomes, deliberately kept apart:
#   FAILED  — something broke: conda missing, an install that failed after its solve
#             succeeded, patches that did not re-apply. Exit 1; a human must look.
#   BLOCKED — the suite correctly worked out that an update cannot be applied here
#             (the version does not exist for this OS, or it conflicts with the env).
#             Nothing is wrong and nothing was left half-done, so exit 0.
# Conflating them made "did what it could, and said why" print as
# "⚠ Update finished with errors", which teaches people to ignore real errors.
FAILED=()
BLOCKED=()
REPORT_ONLY=()
CHANGED=0

# Everything packages.py already knows: which env actually runs this tool, what is
# installed in it, and what the channel has. Asking it (rather than re-deriving)
# keeps the CLI and the dashboard from ever disagreeing about what needs updating.
# The separator between the fields of one record, written by records_for and
# read by update_one_tool. It was a tab, and a tab is IFS WHITESPACE: `read`
# folds a run of them into one, so an EMPTY field vanishes and every field
# after it moves left. The one record with an empty field in the middle is a
# declared package the env does not have (installed = ""): its env path slid
# out of `env`, and the loop said "not installed here - skipping" about the
# very packages it existed to add. Ames HPC, 2026-11-19: vsnp_gui's env lacked
# blast, mafft and sra-tools (pinned for v0.4.154, after that env was built),
# and `update-packages vsnp_gui` skipped all three and ended "nothing to
# install". The unit separator is not whitespace, so empty fields stay put.
REC_SEP=$'\037'

records_for() {  # records_for <tool> -> pkg channel installed latest pinned env held reason pin_target, REC_SEP between
  "${PYBIN}" - "${PKG_PY}" "$1" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("bdtools_packages", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
for rec in mod.report([sys.argv[2]]):
    # The reason travels with the record so the CLI and the dashboard badge give
    # the same answer. Whitespace-collapsed because it is one field of a line and
    # conda's headline can carry newlines.
    reason = " ".join((rec.get("held_reason") or "").split())
    print("\x1f".join([rec["package"], rec["channel"], rec["installed"],
                        rec["latest"], rec["pinned"], rec["env"],
                        "held" if rec.get("held") else "", reason,
                        rec.get("pin_target") or ""]))
PY
}

# _want_version <installed> <latest> <pinned> - the version a plain run moves a
# package to. Normally the newest on the channel. A declared package the env
# LACKS is added at the version tools.yml pins: that is the version the release
# that needs it was checked with, it is what every other install of the tool
# has, and (being the pin) it skips the cross-platform solves. Newest only when
# nothing is pinned.
_want_version() {
  if [[ -z "$1" && -n "$3" ]]; then printf '%s' "$3"; else printf '%s' "$2"; fi
}

# _solve_headline, _solve_is_unavailable and the other readers of a failed
# solve's log live in lib/common.sh: complete-env.sh reads the same logs.

# Can this exact spec set be installed on EVERY platform the lab deploys to?
# Echoes the platforms that failed. Empty output means "installable everywhere".
#
# This is the gate that makes cross-platform stability outrank version currency: an
# update that lands on Linux and cannot land on macOS does not make the lab more
# current, it makes two machines disagree about what produced a result. A lab running
# one older version everywhere is in a better position than one running the newest
# version in half the building.
_unavailable_platforms() {  # _unavailable_platforms <tool> <pyver> <spec>...
  local tool="$1" pyver="$2"; shift 2
  local plat bad=() logf rc
  for plat in ${PLATFORMS//,/ }; do
    logf="${BDTOOLS_HOME}/logs/${tool}-gate-${plat}.log"
    mkdir -p "$(dirname "${logf}")"
    _solve_env_for "${plat}"
    rc=0
    conda_logged "${logf}" "${SOLVE_ENV[@]}" "${CONDA_BIN}" create --dry-run -y \
          -n "bdtools-gate-$$" --platform "${plat}" -c conda-forge -c bioconda \
          "${pyver}" "$@" || rc=$?
    [[ ${rc} -eq 0 ]] || bad+=("${plat}")
    # Out of time proves nothing and stops the update: no point timing out twice more.
    [[ ${rc} -ne 124 ]] || break
  done
  # :- for the same bash 3.2 reason: an empty `bad` is the all-clear, not an error.
  printf '%s' "${bad[*]:-}"
}

# _tool_pyver <tool> [envdir] — the python the gate solves with: the env's own
# python first, then conda_setup/environment.yml, then 3.10.
#
# The env comes first because not every tool declares one. vsnp_gui has no
# conda_setup/environment.yml (its env is `conda create vsnp3=<pin> snp-dists`, so
# python is whatever that pin solves to — 3.13 today), the gate fell through to
# python=3.10, and vsnp3 3.37 requires python >=3.12,<3.14. Every platform then
# "could not install" a version that installs on all of them, and the HPC held
# vsnp3 at 3.36 (2026-10-29). The env being updated is the one fact here about
# what this tool actually runs on.
_tool_pyver() {
  local v="" f
  if [[ -n "${2:-}" ]]; then
    for f in "$2"/conda-meta/python-3.*.json; do
      [[ -e "${f}" ]] || continue
      v="$(basename "${f}" | sed -nE 's/^python-(3\.[0-9]+)\..*/python=\1/p')"
      [[ -n "${v}" ]] && break
    done
  fi
  [[ -n "${v}" ]] || \
    v="$(grep -m1 -oE 'python=3\.[0-9]+' "$(tool_dir "$1")/conda_setup/environment.yml" 2>/dev/null || true)"
  printf '%s' "${v:-python=3.10}"
}

# Can SPECS go into this env? The request that was answered is left in
# SOLVE_SPECS, for the install to repeat word for word.
#
# Asked the short way first (just the packages that move), which takes seconds in
# most envs. In a large one it can search for hours: the solver may keep or move
# every other package and tries combinations of them. Naming what the tool's env
# was built from as well settles those first. amr_plus_gui's env, linux-64,
# ncbi-amrfinderplus 4.2.7 -> 4.2.22, six orderings: the short request finished 2
# of 6 in under two minutes, the full one 6 of 6 in 8-12 s with the same answer
# plus a newer seqkit. It can move such extras, so it is the second try, not the
# first, and it never takes an analysis package below the version installed
# (env_spec.asked_for). KEEP is what tools.yml pins and this run leaves alone, as installed.
SOLVE_SPECS=()
KEEP=()
# The order the answer came in (PYTHONHASHSEED, see conda_logged), for the install.
SOLVE_SEED=0
# conda_logged, asked again in another order when conda itself crashes: conda
# 25.7.0 (libmambapy 2.0.8) died on signal 11 for three of six orders of the full
# request while wording a refusal it gave plainly for the other three.
_solve_once() {   # LOG CMD...
  local rc seed
  for seed in 0 1 2; do
    SOLVE_SEED="${seed}"; rc=0
    PYTHONHASHSEED="${seed}" conda_logged "$@" || rc=$?
    case "${rc}" in 134|139) ;; *) return ${rc};; esac
  done
  return ${rc}
}
_solve_in_env() {   # TOOL LOG CONDA ENVDIR SPEC...
  local tool="$1" logf="$2" conda="$3" envdir="$4" rc=0 s t0=${SECONDS}; shift 4
  local first="${BDTOOLS_SOLVE_FIRST_SECS:-180}"
  SOLVE_SPECS=("$@")
  SOLVE_LIMIT="${first}" _solve_once "${logf}" "${conda}" install --dry-run -y -p "${envdir}" \
      -c conda-forge -c bioconda "${SOLVE_SPECS[@]}" || rc=$?
  [[ ${rc} -eq 124 ]] || return ${rc}
  info "  no answer after $(elapsed_since "${t0}"); asking again with the rest of ${tool}'s packages named, which narrows the search…"
  SOLVE_SPECS+=(${KEEP[@]+"${KEEP[@]}"})
  while IFS= read -r s; do [[ -n "${s}" ]] && SOLVE_SPECS+=("${s}"); done < <(
    "${PYBIN}" "${KT_BIN_DIR}/lib/env_spec.py" "${tool}" --env "${envdir}" --field asked \
        --except "$(IFS=,; echo "${SOLVE_SPECS[*]}")" 2>/dev/null || true)
  _solve_once "${logf}" "${conda}" install --dry-run -y -p "${envdir}" \
      -c conda-forge -c bioconda "${SOLVE_SPECS[@]}"
}

update_one_tool() {
  local tool="$1" pkg channel installed latest pinned env
  # Same gate as `bdtools update`: conda installing into a live env is smaller than
  # a rebuild, but it is still a change to the software that produces results, and
  # `all` reaches every tool. tools.yml decides; --allow-report-only overrides for
  # one named tool.
  if ! require_updatable "${tool}" "${ALLOW_REPORT_ONLY}" update-packages \
        "$([[ "${TARGET}" == "all" ]] && echo 0 || echo 1)"; then
    REPORT_ONLY+=("${tool}")
    return 0
  fi
  local dir; dir="$(tool_dir "${tool}")"
  local any=0 envdir="" specs=() plan=() at_pin=1 t_tool=${SECONDS} t_step

  # Collect every package that needs to move, then install them in ONE conda
  # transaction. Per-package transactions cannot work in a coupled bioinformatics
  # env: each solve sees the others at their OLD versions, so a set that is only
  # jointly satisfiable is rejected one member at a time.
  local hold reason
  local catchup
  KEEP=()
  while IFS="${REC_SEP}" read -r pkg channel installed latest pinned env hold reason catchup; do
    [[ -n "${pkg}" ]] || continue
    any=1
    [[ -n "${env}" ]] && envdir="${env}"
    local want; want="$(_want_version "${installed}" "${latest}" "${pinned}")"
    # Behind its pin: the pin first, as the dashboard offers it (packages.py
    # pin_target). The newest is the next run's question, once the env is on it.
    [[ -n "${catchup}" ]] && want="${catchup}"
    if [[ -n "${TO}" ]]; then
      if [[ "${TO%%=*}" != "${pkg}" ]]; then
        [[ -z "${installed}" ]] || KEEP+=("${pkg}=${installed}")
        continue
      fi
      want="${TO#*=}"
    elif [[ "${hold}" == "held" ]]; then
      # Held: a newer release exists but this env cannot take it — either declared
      # in tools.yml, or established by a solve that was tried on this machine and
      # refused. Say so once rather than run a solve that is known to fail; the
      # recorded reason distinguishes the two, so this no longer sends someone to
      # tools.yml to look for an explanation that was never written there.
      # --to overrides, to try a version by hand.
      [[ -z "${installed}" ]] || KEEP+=("${pkg}=${installed}")
      ok "${tool}/${pkg} held at ${installed} (newer: ${latest:-?})"
      info "    ${reason:-this env cannot take it; see tools.yml}"
      continue
    fi
    if [[ -z "${env}" ]]; then
      # "not installed here" was the only thing this said, and on Ames it said it
      # about blast, mafft and sra-tools while vsnp_gui was installed and running
      # -- the record line had dropped the env (fixed 2026-11-20, a6f40ad). If a
      # run still reaches here for a tool that IS installed, the code is older
      # than that fix, so say how to tell.
      warn "${tool}: no environment resolved — skipping ${pkg}."
      info "  If ${tool} is not installed on this machine:  bdtools install ${tool}"
      info "  If it IS installed, this suite checkout predates the 2026-11-20 fix."
      info "  Check, in the suite folder:"
      info "      grep -c REC_SEP bin/update-packages.sh     # 0 = too old, then: bin/bdtools pull"
      continue
    fi
    if [[ -z "${want}" ]]; then
      warn "${tool}/${pkg}: could not determine the newest version (offline?) — skipping"
      continue
    fi
    if [[ "${want}" == "${installed}" ]]; then
      KEEP+=("${pkg}=${installed}")
      ok "${tool}/${pkg} is already ${installed}"
      # Deliberately NOT rewriting the pin to match what happens to be installed.
      # A pin is a cross-platform decision; mirroring local reality made this
      # command overwrite it on every run, and since the answer differs per platform
      # (mlst 2.35.0 installs on Linux and cannot exist on macOS) two machines would
      # fight over tools.yml indefinitely. Drift is REPORTED instead —
      # `bdtools versions` flags it — and a pin only moves when a package is
      # actually installed here, below.
      [[ "${pinned}" != "${installed}" ]] && info \
        "    note: tools.yml pins ${pkg}=${pinned} (installed here: ${installed})"
      continue
    fi
    specs+=("${pkg}=${want}")
    plan+=("${pkg}|${channel}|${installed}|${want}")
    [[ "${want}" == "${pinned}" ]] || at_pin=0
  done < <(records_for "${tool}")

  [[ ${any} -eq 1 ]] || { info "${tool}: no analysis packages declared in tools.yml — nothing to do"; return 0; }
  [[ ${#specs[@]} -gt 0 ]] || return 0

  local p
  for p in "${plan[@]}"; do
    IFS='|' read -r pkg channel installed want <<< "${p}"
    log "${tool}: ${pkg} ${installed:-none} -> ${want}"
  done
  info "  env: ${envdir}"

  # The site's conda, else the one that built this env, else any (common.sh).
  local conda; conda="$(conda_for_env "${envdir}")" || {
    FAILED+=("${tool}: conda not found — declare the site's CONDA_BASE in sites/site.conf"); return 0; }
  CONDA_BIN="${conda}"
  conda_use_libmamba "${conda}"
  say_conda "${conda}"

  # Solve before installing. An unsatisfiable set is the normal outcome for an
  # older env — a newer package can need a newer libcurl/zlib/perl than something
  # else in the env can tolerate — and it deserves one clear sentence, not a
  # 200-line solver tree presented as "conda install failed".
  # Before the solve, so the dry run and the install that follows it are answering
  # the same question. A solve on one platform and an install on another can
  # disagree, and the disagreement surfaces as an install that fails after a
  # "successful" solve.
  _pin_env_subdir "${envdir}"
  local solvelog="${BDTOOLS_HOME}/logs/${tool}-package-solve.log"
  mkdir -p "$(dirname "${solvelog}")"
  info "  checking whether these versions can coexist in this env…"
  t_step=${SECONDS}
  if ! _solve_in_env "${tool}" "${solvelog}" "${conda}" "${envdir}" "${specs[@]}"; then
    # Only a solve that ran and said no is evidence about this env. A pin in
    # conda's own settings, or package lists it could not download, stop conda
    # before it asks the env anything: say which, and remember nothing (see
    # conda_failure_kind in lib/common.sh — SciComp, 2026-12-08).
    local kind; kind="$(conda_failure_kind "${solvelog}")"
    if [[ "${kind}" != conflict && "${kind}" != unavailable ]]; then
      explain_conda_stop "${tool}" "${kind}" "${solvelog}" "${conda}" "${envdir}"
      FAILED+=("${CONDA_STOP_SUMMARY}")
      return 0
    fi
    local why; why="$(_solve_headline "${solvelog}")"
    local _blockwhy="conflicts with this environment"
    # Name the platform actually solved for, which on Apple Silicon is the env's
    # osx-64, not the host's Darwin/arm64.
    [[ "${kind}" == unavailable ]] && \
      _blockwhy="not available for ${CONDA_SUBDIR:-$(uname -s) $(uname -m)}"
    for p in "${plan[@]}"; do
      IFS='|' read -r pkg channel installed want <<< "${p}"
      BLOCKED+=("${tool}/${pkg}: staying on ${installed} — ${want} ${_blockwhy}")
    done
    # Remember it, so the dashboard stops offering an update this machine has
    # already proven it cannot apply. Keyed by version: a newer release is tried
    # again. --to always overrides.
    for p in "${plan[@]}"; do
      IFS='|' read -r pkg channel installed want <<< "${p}"
      "${PYBIN}" - "${PKG_PY}" "${tool}" "${pkg}" "${want}" "${why}" <<'PYREC'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("bdtools_packages", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
mod.record_unsatisfiable(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
PYREC
    done
    if [[ "${kind}" == unavailable ]]; then
      warn "${tool}: those versions are not available for this platform ($(uname -s) $(uname -m))."
      [[ -n "${why}" ]] && info "  conda: ${why}"
      info "  Nothing local can fix this — the build does not exist for this OS."
      info "  (A noarch package can still be unusable here: mlst 2.34+ needs"
      info "   libxcrypt1, which has no macOS build.) Options:"
      info "    • stay on what you have — it is the newest that exists for this OS"
      info "    • if the manifest pins the unavailable version, pin one that exists"
      info "      everywhere you deploy:  bin/bdtools versions ${tool}"
    else
      warn "${tool}: these versions cannot coexist in the existing env."
      [[ -n "${why}" ]] && info "  conda: ${why}"
      info "  This is a property of the env, not a failed download. Options:"
      info "    • rebuild the env FROM NOTHING, which re-solves everything together"
      info "      and sheds stale packages the conflict comes from (--rebuild is"
      info "      additive and cannot remove anything — it will loop right back here):"
      info "        bin/bdtools install ${tool} --fresh"
      info "    • update one package only:  bin/bdtools update-packages ${tool} --to <pkg>=<ver>"
      info "    • leave it: the env keeps working on the versions it has."
    fi
    info "  Not offered again until a newer version appears. Full solver output:"
    info "    ${solvelog}"
    return 0
  fi
  ok "  the set solves here ($(elapsed_since "${t_step}"))"

  # ...and must solve everywhere else too, or it does not get applied. --local-only
  # is the deliberate escape hatch for a machine-specific experiment.
  #
  # Not when every package is moving to exactly the version tools.yml pins. A
  # pin is checked on every platform before it goes into tools.yml (by this
  # very gate on the machine that moved it, or `--check-pins`), and the answer
  # depends only on the package set, not on which machine asks — so each site
  # re-proving it was three full solves per tool for an answer already on
  # record. On the Ames HPC that made a two-package update run past half an
  # hour (2026-11-03). Moving PAST the pin still runs the whole gate.
  if [[ ${LOCAL_ONLY} -eq 0 && ${at_pin} -eq 1 ]]; then
    ok "  ${specs[*]}: the version(s) tools.yml pins — checked on ${PLATFORMS} when pinned, not solved again here"
  elif [[ ${LOCAL_ONLY} -eq 0 ]]; then
    info "  checking the same set on ${PLATFORMS}…"
    t_step=${SECONDS}
    local badplats; badplats="$(_unavailable_platforms "${tool}" "$(_tool_pyver "${tool}" "${envdir}")" "${specs[@]}")"
    # A platform whose solve never ran (package lists it could not download, a pin
    # in conda's settings) proved nothing about the set. Stop without recording,
    # as for the in-env solve above: "not installable on osx-arm64" written from a
    # failed download would hold the update on every later run.
    local gplat gkind greal=() gunchecked=()
    for gplat in ${badplats}; do
      gkind="$(conda_failure_kind "${BDTOOLS_HOME}/logs/${tool}-gate-${gplat}.log")"
      case "${gkind}" in
        conflict|unavailable) greal+=("${gplat}");;
        *) gunchecked+=("${gplat}");;
      esac
    done
    if [[ ${#gunchecked[@]} -gt 0 ]]; then
      local glog="${BDTOOLS_HOME}/logs/${tool}-gate-${gunchecked[0]}.log"
      explain_conda_stop "${tool}" "$(conda_failure_kind "${glog}")" "${glog}" "${conda}" "${envdir}"
      FAILED+=("${CONDA_STOP_SUMMARY} (while checking ${gunchecked[*]})")
      return 0
    fi
    badplats="${greal[*]:-}"
    if [[ -n "${badplats}" ]]; then
      for p in "${plan[@]}"; do
        IFS='|' read -r pkg channel installed want <<< "${p}"
        BLOCKED+=("${tool}/${pkg}: staying on ${installed} — ${want} is not installable on ${badplats}")
        "${PYBIN}" - "${PKG_PY}" "${tool}" "${pkg}" "${want}" "not installable on ${badplats}" <<'PYREC'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("bdtools_packages", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
mod.record_unsatisfiable(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
PYREC
      done
      ok "${tool}: not applied — ${specs[*]} cannot be installed on: ${badplats}"
      info "  Cross-platform consistency outranks being current: applying this here"
      info "  would leave this machine running something the rest of the lab cannot."
      info "  Override for a local experiment only:  --local-only"
      return 0
    fi
    ok "  installable on ${PLATFORMS} ($(elapsed_since "${t_step}"))"
  fi

  # Room for it: the solve above says what it downloads. Stops the whole run
  # (exit 28) — the next tool's env is on the same disks. A dry run reports it
  # and goes on.
  storage_preflight_env "${tool}" "${envdir}" update \
    "the ${tool} package update (${specs[*]})" "bin/bdtools update-packages ${TARGET}" "${solvelog}"

  if [[ "${DRY_RUN}" -eq 1 ]]; then
    for p in "${plan[@]}"; do
      IFS='|' read -r pkg channel installed want <<< "${p}"
      info "  [dry-run] ${tool}: ${pkg} would become ${want}"
    done
    CHANGED=1
    return 0
  fi

  # vsnp3's reference locations live in a file the package itself ships, so
  # replacing the package replaces the file. Copied out first, put back after
  # (common.sh, env_config_save) — the Ames 3.36 -> 3.37 loss.
  if ! env_config_save "${tool}" "${envdir}"; then
    FAILED+=("${tool}: not updated — could not save a copy of its env's configuration first (see above)")
    return 0
  fi
  local _irc=0
  info "  installing…"
  t_step=${SECONDS}
  _conda_install_set "${conda}" "${envdir}" "${SOLVE_SPECS[@]}" || _irc=$?
  env_config_restore "${tool}" "${envdir}"
  # It installed, but not for everyone: the Ames 3.37 update (common.sh,
  # env_access_settle). The run must not end "Done" over a tool only its
  # updater can open.
  if [[ -n "${ENV_ACCESS_PROBLEM}" ]]; then
    FAILED+=("${tool}: ${ENV_ACCESS_PROBLEM} — repair: bin/bdtools access ${tool} --fix")
    ENV_ACCESS_PROBLEM=""
  fi
  if [[ ${_irc} -ne 0 ]]; then
    FAILED+=("${tool}: conda install failed after a successful solve — see ${solvelog}")
    return 0
  fi
  ok "  installed ($(elapsed_since "${t_step}"))"

  # Local patches, re-applied. A new package overwrites the patched files, and
  # apply.sh is idempotent precisely so this is safe after every package change.
  if [[ -x "${dir}/deploy/vsnp3-patches/apply.sh" ]]; then
    log "${tool}: re-applying local patches over the new package(s)"
    if ! run "${dir}/deploy/vsnp3-patches/apply.sh" "${envdir}"; then
      FAILED+=("${tool}: PATCHES DID NOT RE-APPLY — results may be wrong until fixed")
      return 0
    fi
  fi

  # Still runnable? A package update that breaks the env should be reported now,
  # not on the next analysis.
  t_step=${SECONDS}
  if "${KT_BIN_DIR}/bdtools" doctor "${tool}" >/dev/null 2>&1; then
    ok "  self-check passed ($(elapsed_since "${t_step}"))"
  else
    warn "${tool}: doctor reports a problem after the update — run: bin/bdtools doctor ${tool}"
  fi

  for p in "${plan[@]}"; do
    IFS='|' read -r pkg channel installed want <<< "${p}"
    _bump_pin "${tool}" "${pkg}" "${channel}" "${want}"
    ok "${tool}: ${pkg} is now ${want}"
  done
  info "  ${tool} took $(elapsed_since "${t_tool}") in all"
  CHANGED=1
}

# Solve for the platform the env was BUILT for, never the host's.
#
# An env's architecture is fixed when it is created, and on Apple Silicon these
# envs are deliberately built osx-64 under Rosetta (install-local.sh's
# ensure_conda_subdir — most of the bioinformatics closure has no arm64 build).
# Nothing here pinned that, so bumping a pin on a Mac ran an osx-arm64 solve
# against an osx-64 prefix and linked arm64 packages into it. conda reports
# success; the tool then dies whenever the analysis reaches one of them —
# "mach-o file, but is an incompatible architecture" out of kraken2's perl deps,
# an hour into someone's day, from a command that only claimed to change a
# version number. install-local.sh has enforced this rule for its own solves all
# along; update-packages is the other door into the same env.
_pin_env_subdir() {   # ENVDIR
  local sd; sd="$(env_conda_subdir "$1")"
  [[ -n "${sd}" ]] || return 0
  export CONDA_SUBDIR="${sd}"
  local foreign; foreign="$(env_foreign_subdirs "$1")"
  [[ -n "${foreign}" ]] && warn "$1 already contains $(printf '%s' "${foreign}" | tr '\n' ';') package(s) — a mixed-architecture env; installing cannot remove them (bin/bdtools doctor explains the rebuild)."
  return 0
}

# The channel index the dry-run solve fetched moments ago is reused rather than
# downloaded again (-C/--use-index-cache: the cached copy even if expired). The
# same index makes the install's solve the one the dry run just approved, and on
# shared storage the fetch is a real part of each solve's cost. conda only —
# mamba's flags differ across its major versions, so it fetches as before.
# In the order the dry run was answered (_solve_once), so with the same answer.
_conda_install_set() {
  local conda="$1" envdir="$2" cache=(); shift 2
  _pin_env_subdir "${envdir}"
  [[ "$(basename "${conda}")" == conda ]] && cache=(--use-index-cache)
  PYTHONHASHSEED="${SOLVE_SEED:-0}" \
    run "${conda}" install -y -p "${envdir}" ${cache[@]+"${cache[@]}"} -c conda-forge -c bioconda "$@"
}

# Rewrite one entry of a tool's `packages:` list in tools.yml, leaving the others
# (and the file's comments and formatting) alone.
_bump_pin() {  # _bump_pin <tool> <pkg> <channel> <version>
  local tool="$1" pkg="$2" channel="$3" version="$4"
  local current; current="$(manifest_get "${tool}" packages || true)"
  [[ -n "${current}" ]] || return 0
  local out=() spec
  for spec in ${current}; do
    if [[ "${spec}" == *"::${pkg}="* || "${spec}" == "${pkg}="* || "${spec}" == "${pkg}" ]]; then
      out+=("${channel}::${pkg}=${version}")
    else
      out+=("${spec}")
    fi
  done
  local joined; joined="$(IFS=,; echo "${out[*]}")"
  joined="[${joined//,/, }]"
  run manifest_set "${tool}" packages "${joined}"
}

# NOT in a subshell: FAILED and CHANGED are set inside update_one_tool, and a
# subshell would discard both — reporting "everything is already up to date" after
# a run that failed, which is the one outcome this script must never produce.
# `|| FAILED+=` keeps set -e from aborting the whole run on one tool.
if [[ ${CHECK_PINS} -eq 1 ]]; then
  check_pins
  exit $?
fi

for tool in $(targets); do
  update_one_tool "${tool}" || FAILED+=("${tool}: update aborted")
done

echo
if [[ ${#REPORT_ONLY[@]} -gt 0 ]]; then
  ok "left alone (report-only in tools.yml): ${REPORT_ONLY[*]}"
  info "  Their package versions are still reported by 'bdtools versions'."
fi
if [[ ${#BLOCKED[@]} -gt 0 ]]; then
  ok "${#BLOCKED[@]} package(s) cannot be updated on this machine — left as they are:"
  for b in "${BLOCKED[@]}"; do info "  • ${b}"; done
  info "  Recorded, so they are not offered again until a newer release appears."
  info "  This is not a failure: the tools keep working on the versions they have."
fi
if [[ ${#FAILED[@]} -gt 0 ]]; then
  echo
  warn "finished with problems that need attention:"
  for f in "${FAILED[@]}"; do info "  • ${f}"; done
  exit 1
fi
if [[ ${CHANGED} -eq 1 && "${DRY_RUN}" -eq 1 ]]; then
  ok "dry run: nothing was installed and tools.yml is unchanged."
  info "  The [dry-run] lines above say what a real run would change."
elif [[ ${CHANGED} -eq 1 ]]; then
  ok "package updates complete. Restart the dashboard to pick them up."
  info "  tools.yml now pins what is installed — commit it to share this set."
elif [[ ${#BLOCKED[@]} -eq 0 && ${#REPORT_ONLY[@]} -eq 0 ]]; then
  ok "nothing to install: every declared package is at its newest version, or held."
  info "  Held packages are listed above with the newer version they cannot take."
fi
exit 0
