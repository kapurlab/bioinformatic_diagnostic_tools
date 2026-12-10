#!/usr/bin/env bash
# setup-databases.sh — download the suite's shared reference databases and
# point each GUI at them. These are large (tens of GB) and licensed/distributed
# by third parties, so they are NOT bundled with the tools — they're fetched
# on demand into a location you choose, once per machine (or once per lab).
#
#   setup-databases.sh [--home | --shared | --root DIR] [--dry-run] [DB ...]
#
# Location (where the databases are written):
#   --home        ~/databases                      (per-user; a laptop)
#   --shared      /srv/kapurlab/databases           (one copy for everyone)
#   --root DIR    a custom root
#   (no flag, interactive TTY: you're asked home vs shared)
#
# DB (which databases; default: all):
#   kraken        Kraken2 k2_standard_08gb        -> <root>/kraken2/k2_standard_08gb
#   blast         BLAST ref_prok_rep_genomes      -> <root>/blast/ref_prok_rep_genomes
#   amrfinder     NCBI AMRFinderPlus database     -> <root>/amrfinderplus/<version>
#                 (the conda package ships the PROGRAM only — no database at
#                 all — so without this step every AMR run exits 1 having
#                 already written a report: the 2026-08-23 lab run)
#   vsnp-refs     USDA-VS vSNP_reference_options  -> <root>/vsnp3/reference_options
#   vsnp-deps     USDA-VS vsnp3 test dependencies -> <root>/vsnp3/vsnp_dependencies
#   vcf-dbs       kapurlab vcf_db_directories     -> <root>/vsnp3/vcf_db_directories
#                 (Step 2 VCF comparison DBs; seeded ONCE into the GUI's
#                 vcf_db_folders root — later removals/additions are yours)
#   fmdv          FMDV reference library          -> <root>/fmdv/fmdv_refs
#                 (vsnp_gui's FMDV mode: 79 lineage genomes, their VP1 panel,
#                 the GenBank VP1 sets for typing and trees. BUILT here, not
#                 downloaded: vsnp_gui's bin/fmdv_library_build.sh fetches
#                 NanoFMDV from GitHub and the annotations from NCBI, about
#                 five minutes and 60 MB. ONLY WHEN NAMED: a lab that does not
#                 work on foot-and-mouth disease has no use for it, so plain
#                 `setup-databases` leaves it out.)
#
# Consumers wired automatically (a database is wired into EVERY tool that reads
# it — amr_plus_gui has its own kraken_db key for organism detection, and a
# second, unwired copy of that path is how a stale /srv value survived):
#   kraken        -> kraken_id_parse_gui, amr_plus_gui
#   blast         -> kraken_id_parse_gui  (~/.config/kraken_id_parse_gui/config.json)
#   amrfinder     -> amr_plus_gui         (~/.config/amr_plus_gui/config.json)
#   vsnp-*        -> vsnp_gui             (reference locations + config.json)
#   vcf-dbs       -> vsnp_gui             (vcf_db_folders root, one-time)
#   fmdv          -> vsnp_gui             (<site>/refs/fmdv, which FMDV mode reads)
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"

# ---- sources (single source of truth; mirror these in the README) ----------
KRAKEN_URL="https://genome-idx.s3.amazonaws.com/kraken/k2_standard_08_GB_20260226.tar.gz"
BLAST_DBNAME="ref_prok_rep_genomes"
VSNP_REFS_REPO="https://github.com/USDA-VS/vSNP_reference_options.git"
VSNP_DEPS_REPO="https://github.com/USDA-VS/vsnp3_test_dataset.git"

# The "shared" location comes from what this deployment declares (site.conf
# DB_ROOT / SITE_ROOT, via site_paths), not from a literal. It used to be this
# lab's own path, which meant anyone else choosing "shared" was offered
# /srv/kapurlab/databases as though it were a general convention — a directory
# that exists on exactly one set of machines. Empty here means "this machine has
# no shared root declared", and we ask instead of suggesting someone else's.
SHARED_ROOT_DEFAULT="$("${PYBIN:-python3}" - "${KT_BIN_DIR}/lib" "${REPO_DIR}" <<'PY' 2>/dev/null || true
import sys
sys.path.insert(0, sys.argv[1])
import site_paths
# Pass the repo so the admin-edited sites/site.conf counts, not just the
# per-machine record that a previous run may have left behind.
cfg = site_paths.site_config(sys.argv[2])
for key in ("DB_ROOT", "DATABASES_ROOT"):
    if (cfg.get(key) or "").strip():
        print(cfg[key].strip()); break
else:
    root = (cfg.get("SITE_ROOT") or "").strip()
    if root:
        print(root.rstrip("/") + "/databases")
PY
)"
HOME_ROOT_DEFAULT="${HOME}/databases"
# The root an earlier run recorded (written below, every run). A run that names
# no location goes there again. It used to fall back to Home instead and then
# RECORD Home, so `setup-databases fmdv`, which is what the GUI tells a user to
# type, on a machine whose databases live anywhere else, built the library in
# ~/databases and repointed every tool's database root to it.
RECORDED_ROOT=""
if [[ -f "${BDTOOLS_HOME}/db-root" ]]; then
  RECORDED_ROOT="$(head -n 1 "${BDTOOLS_HOME}/db-root" 2>/dev/null || true)"
  RECORDED_ROOT="${RECORDED_ROOT%/}"
fi

ROOT=""; LOC=""; WANT=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --home)    LOC="home";   shift;;
    --shared)  LOC="shared"; shift;;
    --root)    ROOT="$2";    shift 2;;
    --dry-run) DRY_RUN=1; export DRY_RUN; shift;;
    -h|--help) sed -n '2,44p' "$0" | sed 's/^# \{0,1\}//'; exit 0;;
    kraken|blast|amrfinder|vsnp-refs|vsnp-deps|vcf-dbs|fmdv) WANT+=("$1"); shift;;
    all) shift;;                       # explicit "all" == default
    -*)  die "unknown option: $1";;
    *)   die "unknown database: $1 (kraken|blast|amrfinder|vsnp-refs|vsnp-deps|vcf-dbs|fmdv|all)";;
  esac
done
# "all" is every database every lab needs. fmdv is deliberately not in it: it
# is built for the labs that run FMDV mode, by name (`setup-databases fmdv`).
[[ ${#WANT[@]} -gt 0 ]] || WANT=(kraken blast amrfinder vsnp-refs vsnp-deps vcf-dbs)

# ---- resolve the install root ---------------------------------------------
if [[ -z "${ROOT}" ]]; then
  if [[ -z "${LOC}" && -n "${RECORDED_ROOT}" ]]; then
    if [[ -t 0 && -t 1 ]]; then
      echo "This machine's databases are in ${RECORDED_ROOT}."
      read -r -p "Press Enter to use it again, or type c to choose another location: " ans
      case "${ans}" in c|C) ;; *) ROOT="${RECORDED_ROOT}";; esac
    else
      ROOT="${RECORDED_ROOT}"
    fi
    [[ -z "${ROOT}" ]] || log "using the database root recorded on this machine (--home, --shared or --root DIR changes it)"
  fi
fi
if [[ -z "${ROOT}" ]]; then
  if [[ -z "${LOC}" ]]; then
    if [[ -t 0 && -t 1 ]]; then
      # What option 2 offers is whatever this machine DECLARES. With nothing
      # declared, or with the same path Home already offers, printing it as
      # "Shared" reads like two different choices that happen to agree.
      if [[ -z "${SHARED_ROOT_DEFAULT}" ]]; then
        shared_label="you type the path — nothing declared on this machine"
      elif [[ "${SHARED_ROOT_DEFAULT}" == "${HOME_ROOT_DEFAULT}" ]]; then
        shared_label="${SHARED_ROOT_DEFAULT} — same as Home; no separate shared root is declared here"
      else
        shared_label="${SHARED_ROOT_DEFAULT}"
      fi
      echo "Where should reference databases be installed?"
      echo "  1) Home    (${HOME_ROOT_DEFAULT})        — just this user"
      echo "  2) Shared  (${shared_label})  — one copy for the whole machine/lab"
      echo "  3) Custom  (you type the path)"
      read -r -p "Choose [1/2/3] (default 1): " ans
      case "${ans}" in 2) LOC="shared";; 3) LOC="custom";; *) LOC="home";; esac
    else
      LOC="home"   # non-interactive default
    fi
  fi
  case "${LOC}" in
    home)   ROOT="${HOME_ROOT_DEFAULT}";;
    # "Shared" is whatever this machine declares, and always editable. With no
    # declared root there is nothing sensible to suggest, so require a path
    # rather than offer one that belongs to another site.
    shared) if [[ -t 0 && -t 1 ]]; then
              if [[ -n "${SHARED_ROOT_DEFAULT}" ]]; then
                read -r -p "Shared location [${SHARED_ROOT_DEFAULT}]: " sp
                ROOT="${sp:-${SHARED_ROOT_DEFAULT}}"
              else
                read -r -p "Shared location (full path): " sp
                ROOT="${sp}"
                [[ -n "${ROOT}" ]] || die "no path given"
              fi
            else
              ROOT="${SHARED_ROOT_DEFAULT}"
              [[ -n "${ROOT}" ]] || die "no shared database root is configured on this machine.
  Pass --root DIR, or declare DB_ROOT (or SITE_ROOT) in sites/site.conf."
            fi;;
    custom) read -r -p "Database directory: " ROOT
            [[ -n "${ROOT}" ]] || die "no path given";;
  esac
fi
ROOT="${ROOT/#\~/${HOME}}"   # expand a leading ~ the user typed
ROOT="${ROOT%/}"
log "database root: ${ROOT}"
# Pre-check writability with a plain-language message instead of a raw mkdir
# error. Walk up to the nearest existing ancestor and test it.
if [[ ${DRY_RUN} -eq 0 ]]; then
  _anc="${ROOT}"; while [[ ! -e "${_anc}" && "${_anc}" != "/" ]]; do _anc="$(dirname "${_anc}")"; done
  if [[ ! -w "${_anc}" ]]; then
    die "Can't write to ${ROOT} (blocked at ${_anc}).
    • For a shared location like /srv/..., re-run with sudo, or
    • choose a folder you own — e.g. your home: bin/bdtools setup-databases --home"
  fi
  mkdir -p "${ROOT}" 2>/dev/null || die "could not create ${ROOT}"
fi
# Persist the chosen root so vsnp_gui's local build (install-local.sh) and
# re-runs of this script find the same databases.
if [[ ${DRY_RUN} -eq 0 ]]; then
  mkdir -p "${BDTOOLS_HOME}"
  printf '%s\n' "${ROOT}" > "${BDTOOLS_HOME}/db-root"
  # Also record it as site config. Tool backends contain NO database path of
  # their own — they read BDTOOLS_DB_ROOT, which the launcher resolves from here
  # (bin/lib/site_paths.py). Without this the same code would have to embed a
  # site layout, which is only ever right on one machine.
  "${PYBIN:-python3}" - "${KT_BIN_DIR}/lib" "${ROOT}" <<'PY' 2>/dev/null || true
import sys
sys.path.insert(0, sys.argv[1])
import site_paths
site_paths.write_site_file({"DB_ROOT": sys.argv[2]})
PY
fi

KRAKEN_DEST="${ROOT}/kraken2/k2_standard_08gb"
AMR_DEST="${ROOT}/amrfinderplus"
BLAST_DIR="${ROOT}/blast"
BLAST_DB="${BLAST_DIR}/${BLAST_DBNAME}"
VSNP_REFS="${ROOT}/vsnp3/reference_options"
VSNP_DEPS="${ROOT}/vsnp3/vsnp_dependencies"
FMDV_DEST="${ROOT}/fmdv/fmdv_refs"

want() { local x; for x in "${WANT[@]}"; do [[ "$x" == "$1" ]] && return 0; done; return 1; }
fetcher() { command -v curl >/dev/null 2>&1 && echo "curl" || { command -v wget >/dev/null 2>&1 && echo "wget"; }; }

# ---- downloads (each idempotent: skip if the dest already has content) -----
# kraken2 needs taxo.k2d, opts.k2d AND hash.k2d, and its wrapper aborts on the
# first one missing. Checking only hash.k2d called a half-extracted directory
# "present" here and made it doctor-green, and the failure then surfaced mid-run
# as `does not contain necessary file taxo.k2d` (the AMR pipeline's organism
# detection, 2026-08-23). One list, used for both the skip and the verify.
KRAKEN_FILES=(taxo.k2d opts.k2d hash.k2d)
# Present is not the right one. NCAH, 2026-12-10: k2_viral had been extracted
# into the folder named k2_standard_08gb, its own tarball still lying beside it,
# so hash.k2d was 0.65 GB of the ~7 GB the standard build carries. All three
# names were there, so this function said "present", re-running setup-databases
# changed nothing, and kraken2 loaded it, ran, and classified 0.1% of a TB
# sample — a viral database holds no Mycobacterium. It had been that way since
# August, for every user of the shared copy. The floor is far under the real
# size: it separates the right database from a wrong or half-arrived one, not
# one build from another.
KRAKEN_MIN_HASH=$(( 4 * 1024 * 1024 * 1024 ))
file_bytes() {   # FILE — 0 when it is not there (GNU and BSD stat differ)
  stat -c%s "$1" 2>/dev/null || stat -f%z "$1" 2>/dev/null || echo 0
}
kraken_db_complete() {   # DIR
  local f; for f in "${KRAKEN_FILES[@]}"; do [[ -f "${1}/${f}" ]] || return 1; done
  [[ "$(file_bytes "${1}/hash.k2d")" -ge ${KRAKEN_MIN_HASH} ]] || return 1
}
kraken_db_missing() {    # DIR — why it is not usable, in one phrase
  local f; for f in "${KRAKEN_FILES[@]}"; do
    [[ -f "${1}/${f}" ]] || { printf 'no %s' "${f}"; return 0; }
  done
  printf 'hash.k2d is only %s GB' "$(( $(file_bytes "${1}/hash.k2d") / 1024 / 1024 / 1024 ))"
}
fetch_kraken() {
  if kraken_db_complete "${KRAKEN_DEST}"; then ok "kraken2 DB present: ${KRAKEN_DEST}"; return; fi
  if [[ -d "${KRAKEN_DEST}" && -n "$(ls -A "${KRAKEN_DEST}" 2>/dev/null)" ]]; then
    warn "kraken2 DB at ${KRAKEN_DEST} is incomplete ($(kraken_db_missing "${KRAKEN_DEST}")) — re-downloading"
  fi
  # Room for it (common.sh, storage_preflight; exit 28 when there is none). The
  # archive streams straight into tar and is never on disk, so the extracted
  # DB is the whole need: 8.0 GiB measured for k2_standard_08_GB_20260226,
  # plus headroom.
  storage_preflight "the Kraken2 database download" "bin/bdtools setup-databases kraken" \
    "$(( 8704 * 1024 * 1024 )):${KRAKEN_DEST}:Kraken2 k2_standard_08gb, extracted"
  log "downloading Kraken2 k2_standard_08gb (~8 GB) -> ${KRAKEN_DEST}"
  local f; f="$(fetcher)" || die "need curl or wget to download the Kraken2 DB"
  run mkdir -p "${KRAKEN_DEST}"
  if [[ ${DRY_RUN} -eq 1 ]]; then echo "  [dry-run] ${f} ${KRAKEN_URL} | tar -xz -C ${KRAKEN_DEST}"; return; fi
  if [[ "${f}" == curl ]]; then
    curl -fL "${KRAKEN_URL}" | tar -xz -C "${KRAKEN_DEST}"
  else
    wget -qO- "${KRAKEN_URL}" | tar -xz -C "${KRAKEN_DEST}"
  fi
  kraken_db_complete "${KRAKEN_DEST}" \
    || die "Kraken2 DB extracted but it is not whole ($(kraken_db_missing "${KRAKEN_DEST}")) — check the download"
  ok "kraken2 DB ready: ${KRAKEN_DEST}"
}

# arch_prefix ENVDIR — the /usr/bin/arch pin under which a program from this
# env must run, derived from the platform the env was BUILT for (conda-meta)
# and never from `uname -m` (a translated process reports x86_64 exactly when
# its inherited slice preference is the thing that must be overridden). Mirrors
# the production launchers (install-local.sh:arch_prefix).
#
# It exists here because update_blastdb.pl is an env PERL SCRIPT run outside
# any pinned launcher — the exact shape of the August incident: a universal
# env perl with single-arch XS bundles, launched from a process tree preferring
# the other slice, dies loading Cwd with a mach-o error nothing on disk
# explains. This script is spawned by `bdtools install` and `bdtools
# setup-databases` (bin/bdtools), i.e. possibly under a translated dashboard or
# terminal, so the caller's inherited preference is precisely what cannot be
# trusted.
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

# update_blastdb.pl ships with the `blast` conda package, which lives in the
# kraken_id_parse_gui env — the tool that reads this database.
#
# The search used to be "<checkout>/env/bin, then PATH". A tool installed as a
# NAMED conda env (tools.yml declares `env: kraken_id_parse`) has no
# <checkout>/env at all, so on those machines the whole answer came down to
# `command -v` — i.e. to whatever the INVOKING shell happened to have activated.
# From (base) that is a miss, and `setup-databases blast` then told an operator
# whose kraken_id_parse_gui was installed and healthy to go install it. Their
# workaround was `conda activate kraken_id_parse` and update_blastdb.pl by hand,
# which is precisely the work this command exists to do for them (a lab Mac,
# 2026-08-25).
#
# So ask this machine where that env is, in ONE place, so the search below and
# the advice that follows it can never name different envs:
#   1. what the LAUNCHER resolves — the env the tool actually runs from;
#   2. the prefix the build recorded — still true when tool_launch refuses to
#      speak for a checkout that is gone or half-there;
#   3. the in-checkout env, the shape this code used to assume was the only one.
# Empty means this machine has no such env, which is the only state in which
# "install kraken_id_parse_gui first" is honest advice.
kraken_env_prefix() {
  local p
  p="$(tool_env_prefix kraken_id_parse_gui 2>/dev/null || true)"
  [[ -n "${p}" ]] && { printf '%s' "${p}"; return 0; }
  p="$(recorded_env_prefix kraken_id_parse_gui 2>/dev/null || true)"
  [[ -n "${p}" ]] && { printf '%s' "${p}"; return 0; }
  p="$(tool_dir kraken_id_parse_gui)/env"
  [[ -d "${p}" ]] && { printf '%s' "${p}"; return 0; }
  return 0
}

# The tool's own env first; PATH is a last resort (a system BLAST+, a module
# load), never the deciding vote it had become.
find_update_blastdb() {
  local envdir; envdir="$(kraken_env_prefix)"
  [[ -n "${envdir}" && -x "${envdir}/bin/update_blastdb.pl" ]] && {
    echo "${envdir}/bin/update_blastdb.pl"; return 0; }
  command -v update_blastdb.pl 2>/dev/null && return 0
  return 1
}

# What to say when there is no update_blastdb.pl to run. "Install
# kraken_id_parse_gui first" is true only when the tool has no env on this
# machine; said to someone whose env is right there, it sends them to reinstall
# a working tool — which is what the old single message did on every named-env
# install, because the search, not the install, was what had failed.
blast_updater_advice() {
  local envdir; envdir="$(kraken_env_prefix)"
  if [[ -n "${envdir}" ]]; then
    warn "kraken_id_parse_gui's env has no update_blastdb.pl: ${envdir}/bin"
    info "  The tool is installed — its BLAST+ package is not. Add it, then re-run:"
    info "    bin/bdtools install kraken_id_parse_gui --rebuild"
  else
    warn "update_blastdb.pl not found — install kraken_id_parse_gui first (its env ships BLAST), then re-run."
    info "    bin/bdtools install kraken_id_parse_gui"
    # Only here: a machine with no such env may still have BLAST+ from a system
    # package or a module load. Printing this path in the case ABOVE would name
    # a program that is precisely the thing reported missing.
    info "  Or, with any BLAST+ of your own on PATH:"
    info "    mkdir -p ${BLAST_DIR} && cd ${BLAST_DIR} && update_blastdb.pl --decompress ${BLAST_DBNAME}"
  fi
}

# blast_db_bytes_needed NAME — peak bytes update_blastdb.pl --decompress needs,
# from NCBI's <name>-{nucl,prot}-metadata.json; empty when it cannot be read.
# ref_prok_rep_genomes, 2026-10-25: 26.7 GB unpacked in 27 volumes.
blast_db_bytes_needed() {
  local kind meta f; f="$(fetcher)" || return 0
  for kind in nucl prot; do
    if [[ "${f}" == curl ]]; then
      meta="$(curl -fsL --max-time 30 "https://ftp.ncbi.nlm.nih.gov/blast/db/${1}-${kind}-metadata.json" 2>/dev/null || true)"
    else
      meta="$(wget -qO- --timeout=30 "https://ftp.ncbi.nlm.nih.gov/blast/db/${1}-${kind}-metadata.json" 2>/dev/null || true)"
    fi
    [[ -n "${meta}" ]] || continue
    printf '%s' "${meta}" | "${PYBIN}" -c '
import json, sys
try:
    d = json.load(sys.stdin)
    total = int(d["bytes-total"]); vols = max(1, int(d.get("number-of-volumes") or 1))
except Exception:
    sys.exit(0)
print(total + total // vols + 512 * 1024 ** 2)' 2>/dev/null && return 0
  done
  return 0
}

fetch_blast() {
  if compgen -G "${BLAST_DB}.*" >/dev/null 2>&1; then ok "BLAST DB present: ${BLAST_DB}"; return; fi
  local ublast; if ! ublast="$(find_update_blastdb)"; then blast_updater_advice; return; fi
  # The env the script resolved from (its bin's parent) — covers both the kraken
  # env and a PATH hit that happens to live inside some other env; a system
  # install has no conda-meta and counts as no env at all, staying unpinned and
  # keeping the caller's PATH.
  local _envdir _run_path="${PATH}"
  _envdir="$(dirname "$(dirname "${ublast}")")"
  [[ -d "${_envdir}/conda-meta" ]] || _envdir=""
  # Room for it: NCBI publishes each database's size beside it. update_blastdb.pl
  # downloads every volume and then unpacks them one at a time, deleting each
  # archive as it goes — so the peak is about the unpacked total plus one volume.
  # Unreachable metadata only means "not checked", never a refusal.
  local _bneed; _bneed="$(blast_db_bytes_needed "${BLAST_DBNAME}")"
  if [[ -n "${_bneed}" ]]; then
    storage_preflight "the BLAST ${BLAST_DBNAME} download" "bin/bdtools setup-databases blast" \
      "${_bneed}:${BLAST_DIR}:BLAST ${BLAST_DBNAME}, unpacked"
  else
    info "  could not read ${BLAST_DBNAME}'s size from NCBI — downloading without a storage check"
  fi
  log "downloading BLAST ${BLAST_DBNAME} (large; tens of GB) -> ${BLAST_DIR}"
  # Say which copy is about to run: the whole failure this replaced was two
  # sides disagreeing about where update_blastdb.pl lives, in silence.
  info "  update_blastdb.pl: ${ublast}${_envdir:+   (env: ${_envdir})}"
  run mkdir -p "${BLAST_DIR}"
  # Pin from that env. Prepended as argv, not spliced into a command string.
  local _archp _arch_cmd=()
  _archp="$(arch_prefix "${_envdir}")"
  [[ -n "${_archp}" ]] && read -ra _arch_cmd <<< "${_archp}"
  # Run it the way an activated env would. update_blastdb.pl is a `#!/usr/bin/env
  # perl` script, so WHICH perl interprets it — and whether that perl has the
  # modules it loads — is decided by PATH at exec time, never by the absolute
  # path we invoke it under. Handing an env script to the base environment's
  # interpreter is a Can't-locate-in-@INC away from failing for a reason that
  # has nothing to do with BLAST. Putting the env's bin in front is exactly what
  # `conda activate` did for the operator who ran this by hand.
  [[ -n "${_envdir}" ]] && _run_path="${_envdir}/bin:${PATH}"
  if [[ ${DRY_RUN} -eq 1 ]]; then
    echo "  [dry-run] (cd ${BLAST_DIR} && ${_envdir:+PATH=${_envdir}/bin:\$PATH }${_archp:+${_archp} }${ublast} --decompress ${BLAST_DBNAME})"
    return
  fi
  ( cd "${BLAST_DIR}" && PATH="${_run_path}" ${_arch_cmd[@]+"${_arch_cmd[@]}"} "${ublast}" --decompress "${BLAST_DBNAME}" ) \
    || die "update_blastdb.pl failed for ${BLAST_DBNAME}"
  ok "BLAST DB ready: ${BLAST_DB}"
}

# The AMRFinderPlus database is a SEPARATE download: bioconda's
# ncbi-amrfinderplus package contains 15 files and no data at all, so a fresh env
# has the program and nothing to run it against. The README used to say the
# database ships inside the conda environment — believing that is why this was
# the one reference database with no install path, no check, and no mention in
# the training docs, until a run wrote a report with zero AMR calls and
# `amrfinder` exit 1 (2026-08-23).
#
# Downloaded with the env's own amrfinder_update (arch-pinned like blast's
# update_blastdb.pl, for the same reason): it lays out <root>/amrfinderplus/
# <version>/ plus a `latest` symlink it keeps current, and builds the BLAST/HMMER
# indexes locally — which is why this cannot be a plain tarball fetch.
find_amrfinder_update() {
  local envdir; envdir="$(tool_env_prefix amr_plus_gui 2>/dev/null || true)"
  [[ -n "${envdir}" && -x "${envdir}/bin/amrfinder_update" ]] && {
    echo "${envdir}/bin/amrfinder_update"; return 0; }
  command -v amrfinder_update 2>/dev/null && return 0
  return 1
}

# Ask the checker doctor uses, not a second copy of the rule: a database the
# installed binary cannot read is worse than none, and amrfinder blames the
# download for it ("The BLAST database for AMRProt was not found. Use amrfinder
# -u") when the real mismatch is 4.x data against a 3.x program.
# ok | no | unknown — set by verify_amrfinder_db, read by wire_amr, because
# pointing a tool's config at a database its own binary refuses is a finding the
# user never chose. Left "unknown" when there is no amrfinder to ask.
AMR_DB_VERDICT="unknown"
verify_amrfinder_db() {   # ENVBIN
  local out; out="$("${PYBIN}" - "${KT_BIN_DIR}/lib" "${AMR_DEST}/latest" "${1}" <<'PY' 2>/dev/null || true
import sys
sys.path.insert(0, sys.argv[1])
import check
ok, detail = check.check_amrfinder_db(sys.argv[2], sys.argv[3])
print(("ok " if ok else ("skip " if ok is None else "no ")) + (detail or ""))
PY
)"
  case "${out}" in
    ok*)   AMR_DB_VERDICT="ok";   ok "amrfinder reads it: ${out#ok }";;
    no*)   AMR_DB_VERDICT="no"
           warn "installed, but this env's amrfinder cannot use it: ${out#no }"
           info "  remedy: bin/bdtools install amr_plus_gui --fresh   (rebuilds at the amrfinder tools.yml pins)";;
    *)     AMR_DB_VERDICT="unknown";;   # nothing to ask — doctor will grade it
  esac
}

fetch_amrfinder() {
  local updater="" envdir=""
  updater="$(find_amrfinder_update || true)"
  [[ -n "${updater}" ]] && envdir="$(dirname "$(dirname "${updater}")")"
  if [[ -f "${AMR_DEST}/latest/version.txt" ]]; then
    ok "AMRFinderPlus DB present: ${AMR_DEST}/latest ($(cat "${AMR_DEST}/latest/version.txt"))"
    # Re-checked, not just counted: a present database can still be one this
    # env's amrfinder cannot read, and a re-run is exactly what someone tries
    # after the AMR step failed.
    [[ -n "${envdir}" ]] && verify_amrfinder_db "${envdir}/bin"
    return
  fi
  if [[ -z "${updater}" ]]; then
    warn "amrfinder_update not found — install amr_plus_gui first (its env ships AMRFinderPlus), then re-run."
    info "  bin/bdtools install amr_plus_gui"
    return
  fi
  log "downloading the AMRFinderPlus database -> ${AMR_DEST}"
  run mkdir -p "${AMR_DEST}"
  local _archp _arch_cmd=()
  _archp="$(arch_prefix "${envdir}")"
  [[ -n "${_archp}" ]] && read -ra _arch_cmd <<< "${_archp}"
  if [[ ${DRY_RUN} -eq 1 ]]; then echo "  [dry-run] ${_archp:+${_archp} }${updater} -d ${AMR_DEST}"; return; fi
  ${_arch_cmd[@]+"${_arch_cmd[@]}"} "${updater}" -d "${AMR_DEST}" \
    || die "amrfinder_update failed for ${AMR_DEST}"
  [[ -f "${AMR_DEST}/latest/version.txt" ]] \
    || die "amrfinder_update finished but ${AMR_DEST}/latest/version.txt is missing — check the download"
  ok "AMRFinderPlus DB ready: ${AMR_DEST}/latest ($(cat "${AMR_DEST}/latest/version.txt"))"
  verify_amrfinder_db "${envdir}/bin"
}

clone_or_skip() {  # repo dest label
  local repo="$1" dest="$2" label="$3"
  if [[ -n "$(ls -A "${dest}" 2>/dev/null)" ]]; then ok "${label} present: ${dest}"; return; fi
  log "cloning ${label} -> ${dest}"
  run mkdir -p "$(dirname "${dest}")"
  run git clone --depth 1 "${repo}" "${dest}" || die "git clone failed: ${repo}"
}
fetch_vsnp_refs() { clone_or_skip "${VSNP_REFS_REPO}" "${VSNP_REFS}" "vSNP reference options"; }
fetch_vsnp_deps() {
  # The test dataset repo is large; we only want its vsnp_dependencies subtree.
  if [[ -n "$(ls -A "${VSNP_DEPS}" 2>/dev/null)" ]]; then ok "vsnp_dependencies present: ${VSNP_DEPS}"; return; fi
  local tmp="${ROOT}/vsnp3/.vsnp3_test_dataset"
  log "cloning USDA-VS vsnp3 test dataset (for vsnp_dependencies) -> ${VSNP_DEPS}"
  if [[ ${DRY_RUN} -eq 1 ]]; then
    echo "  [dry-run] git clone --depth 1 ${VSNP_DEPS_REPO} ${tmp} && mv ${tmp}/vsnp_dependencies ${VSNP_DEPS}"
    return
  fi
  rm -rf "${tmp}"
  git clone --depth 1 "${VSNP_DEPS_REPO}" "${tmp}" || die "git clone failed: ${VSNP_DEPS_REPO}"
  if [[ -d "${tmp}/vsnp_dependencies" ]]; then
    mkdir -p "$(dirname "${VSNP_DEPS}")"
    mv "${tmp}/vsnp_dependencies" "${VSNP_DEPS}"
    rm -rf "${tmp}"
    ok "vsnp_dependencies ready: ${VSNP_DEPS}"
  else
    rm -rf "${tmp}"
    die "vsnp_dependencies/ not found in ${VSNP_DEPS_REPO} — repo layout changed?"
  fi
}

# ---- FMDV reference library (vsnp_gui's FMDV mode) --------------------------
# Built, not downloaded. NanoFMDV (Shaw et al. 2025) carries no licence file,
# so neither this repo nor vsnp_gui redistributes its genomes; vsnp_gui's
# builder fetches them from NanoFMDV's own repository and derives the library
# with the tools in vsnp_gui's env (blastn, makeblastdb, sourmash). Same env
# resolution as kraken_env_prefix: what a launch would pick, then what the
# build recorded, then the in-checkout env.
vsnp_env_prefix() {
  local p
  p="$(tool_env_prefix vsnp_gui 2>/dev/null || true)"
  [[ -n "${p}" ]] && { printf '%s' "${p}"; return 0; }
  p="$(recorded_env_prefix vsnp_gui 2>/dev/null || true)"
  [[ -n "${p}" ]] && { printf '%s' "${p}"; return 0; }
  p="$(tool_dir vsnp_gui)/env"
  [[ -d "${p}" ]] && { printf '%s' "${p}"; return 0; }
  return 0
}

FMDV_READY="no"
fetch_fmdv() {
  local dir builder envp tool missing=()
  dir="$(tool_dir vsnp_gui)"
  builder="${dir}/bin/fmdv_library_build.sh"
  if [[ ! -f "${builder}" ]]; then
    warn "FMDV library: the vsnp_gui at ${dir} has no bin/fmdv_library_build.sh (FMDV mode arrived in v0.4.154)."
    info "  Move it to the pinned release, then run this again:"
    info "      bin/bdtools update vsnp_gui && bin/bdtools setup-databases fmdv"
    return 0
  fi
  envp="$(vsnp_env_prefix)"
  if [[ -z "${envp}" || ! -x "${envp}/bin/python" ]]; then
    warn "FMDV library: vsnp_gui has no environment on this machine yet, and the build needs its tools."
    info "      bin/bdtools install vsnp_gui && bin/bdtools setup-databases fmdv"
    return 0
  fi
  for tool in blastn makeblastdb sourmash; do
    [[ -x "${envp}/bin/${tool}" ]] || missing+=("${tool}")
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    warn "FMDV library: ${envp} lacks ${missing[*]} (tools.yml pins mafft and blast for vsnp_gui since v0.4.154)."
    # update-packages, not install: it adds exactly the declared packages this
    # env lacks with everything else frozen, which is what a shared site wants
    # (install rebuilds more and launches the tool). `pull` first because the
    # command only learned to add a MISSING package on 2026-11-19 -- before
    # that it skipped them and said "nothing to install" (Ames).
    info "  Add them to that env, then run this again:"
    info "      bin/bdtools pull && bin/bdtools update-packages vsnp_gui && bin/bdtools setup-databases fmdv"
    info "  On a personal install, bin/bdtools install vsnp_gui does the same and launches the tool."
    return 0
  fi
  log "building the FMDV reference library -> ${FMDV_DEST}"
  info "  NanoFMDV from GitHub, annotations from NCBI: about five minutes. A second run only fills in what is missing."
  if [[ ${DRY_RUN} -eq 1 ]]; then
    echo "  [dry-run] ${builder} --lib ${FMDV_DEST}   (PATH=${envp}/bin first)"
    FMDV_READY="yes"   # so the link it would make is shown too
    return 0
  fi
  mkdir -p "${FMDV_DEST}"
  if PATH="${envp}/bin:${PATH}" FMDV_PYTHON="${envp}/bin/python" bash "${builder}" --lib "${FMDV_DEST}"; then
    FMDV_READY="yes"
    ok "FMDV reference library ready: ${FMDV_DEST}"
  else
    warn "FMDV library: the build stopped before it finished (its own message is above)."
    info "  Nothing else was changed. Run it again when the cause is fixed:  bin/bdtools setup-databases fmdv"
  fi
}

# Where the vSNP GUI on THIS machine reads <root>/refs from: the launcher's own
# answer (tool_launch.vsnp_gui_site_root), never "does a personal site folder
# exist". That was the rule here, three times over, and it is the rule the
# launcher dropped: an old personal install leaves <BDTOOLS_HOME>/vsnp3-site
# behind on a machine whose GUI now runs from a shared site. On the Ames HPC
# (2026-11-20) `setup-databases fmdv --shared` built the library under the
# site's database root, linked it into the running user's own
# ~/.local/share/bdtools/vsnp3-site/refs, said "ok", and the GUI, which reads
# /project/shared/bdtools/refs, still had no library. Empty when vsnp_gui is
# not on this machine.
VSNP_GUI_SITE=""; VSNP_GUI_SITE_ASKED=0
vsnp_gui_site() {
  if [[ ${VSNP_GUI_SITE_ASKED} -eq 0 ]]; then
    VSNP_GUI_SITE_ASKED=1
    VSNP_GUI_SITE="$("${PYBIN:-python3}" - "${KT_BIN_DIR}/lib" <<'PY' 2>/dev/null || true
import sys
sys.path.insert(0, sys.argv[1])
import tool_launch
print(tool_launch.vsnp_gui_site_root() or "")
PY
)"
  fi
  printf '%s' "${VSNP_GUI_SITE}"
}
# True when the GUI here runs off the personal site tree install-local.sh builds.
vsnp_gui_is_local_site() {
  local site="${BDTOOLS_HOME}/vsnp3-site" gui
  gui="$(vsnp_gui_site)"
  [[ -d "${site}" && -n "${gui}" && "$(cd "${gui}" 2>/dev/null && pwd -P)" == "$(cd "${site}" && pwd -P)" ]]
}

# Problems that leave a database unusable by the tool it was set up for. The
# run ends on them instead of on "Database setup complete".
SETUP_PROBLEMS=()

# vsnp_gui reads the library from <site>/refs/fmdv (config.py fmdv_reflib_default),
# beside the vsnp3 references, and since v0.4.161 from <database root>/fmdv/
# fmdv_refs as well. A link at the site, like reference_options, so the launch
# context finds it and no path is frozen into anyone's config.json.
#
# The link is a means. What this step answers for is the end: THE GUI FINDS THE
# LIBRARY. So after linking, the GUI's own code is asked where it will look
# (tool_launch.vsnp_gui_fmdv_library, in the env and environment a launch
# gets), and the run says "ok" only if that is the library just built.
wire_fmdv() {
  want fmdv || return 0
  # Only a library the build finished is linked: a half-built one linked into
  # the site would have the GUI offer FMDV mode and fail inside it.
  [[ "${FMDV_READY}" == "yes" ]] || return 0
  local site refs link linked="no" why=""
  site="$(vsnp_gui_site)"
  if [[ -z "${site}" ]]; then
    warn "FMDV library: vsnp_gui is not installed on this machine, so nothing links the library into it."
    info "  Its install will find it under the database root (${FMDV_DEST})."
    return 0
  fi
  refs="${site}/refs"; link="${refs}/fmdv"
  if [[ ${DRY_RUN} -eq 1 ]]; then
    echo "  [dry-run] ln -sfn ${FMDV_DEST} ${link}"
    echo "  [dry-run] then ask the vSNP GUI where it will read the library from"
    return 0
  fi
  if [[ -d "${link}" && ! -L "${link}" ]]; then
    if [[ "$(cd "${link}" && pwd -P)" == "$(cd "${FMDV_DEST}" && pwd -P)" ]]; then
      linked="yes"
    else
      why="${link} is a folder of its own, not a link, and was left alone"
    fi
  elif ! mkdir -p "${refs}" 2>/dev/null; then
    why="$(id -un) cannot create ${refs}"
  elif ! ln -sfn "${FMDV_DEST}" "${link}" 2>/dev/null; then
    why="$(id -un) cannot write ${link}"
  else
    linked="yes"
  fi

  # The end, checked from the consumer's side.
  local answer seen ready how
  answer="$("${PYBIN:-python3}" - "${KT_BIN_DIR}/lib" <<'PY' 2>/dev/null || true
import sys
sys.path.insert(0, sys.argv[1])
import tool_launch
path, ready, how = tool_launch.vsnp_gui_fmdv_library()
print(path)
print("yes" if ready else "no")
print(how)
PY
)"
  seen="$(printf '%s\n' "${answer}" | sed -n 1p)"
  ready="$(printf '%s\n' "${answer}" | sed -n 2p)"
  how="$(printf '%s\n' "${answer}" | sed -n 3p)"
  if [[ "${ready}" == "yes" && -n "${seen}" \
        && "$(cd "${seen}" 2>/dev/null && pwd -P)" == "$(cd "${FMDV_DEST}" && pwd -P)" ]]; then
    [[ "${linked}" == "yes" ]] && ok "vsnp_gui: ${link} -> ${FMDV_DEST}"
    ok "the vSNP GUI finds the library: ${seen}"
    info "  Checked by asking $([[ "${how}" == "gui" ]] && echo "the GUI's own code, as a launch from here runs it" || echo "the lookup the GUI is known to do")."
    info "  No restart is needed for the Sequences tab: press Import again."
    if [[ "${linked}" != "yes" ]]; then
      info "  (No link at ${link}: ${why}. The GUI finds it under the database root instead.)"
    fi
    return 0
  fi
  if [[ "${ready}" == "yes" ]]; then
    warn "FMDV library: the vSNP GUI reads a DIFFERENT library, ${seen}, not the one just built at ${FMDV_DEST}."
    info "  That one comes first in its lookup. Nothing was removed. To use the new one, the owner of ${site} runs:"
    info "      ln -sfn ${FMDV_DEST} ${link}"
    SETUP_PROBLEMS+=("FMDV library: built at ${FMDV_DEST}, but the vSNP GUI reads another at ${seen}")
    return 0
  fi
  warn "FMDV library: built, but the vSNP GUI on this machine CANNOT SEE IT yet."
  info "  It is at        ${FMDV_DEST}"
  info "  The GUI looks at ${link}"
  [[ -n "${why}" ]] && info "  The link was not made: ${why}."
  info "  Either of these fixes it:"
  info "    • the account that owns ${site} runs, once:"
  info "          mkdir -p ${refs} && ln -sfn ${FMDV_DEST} ${link}"
  info "    • or move vsnp_gui to v0.4.161 or later, which also looks under the database root:"
  info "          bin/bdtools update vsnp_gui        (a shared site: its usual tool update)"
  SETUP_PROBLEMS+=("FMDV library: built at ${FMDV_DEST}, but the vSNP GUI cannot see it (${why:-no link at ${link}})")
}

# ---- wire the GUIs --------------------------------------------------------
wire_kraken() {
  local args=()
  # Complete, not merely present: pointing a config at a half-extracted DB is
  # how a path that looks configured produces `does not contain necessary file
  # taxo.k2d` at run time.
  want kraken && kraken_db_complete "${KRAKEN_DEST}" && args+=(--kraken-db "${KRAKEN_DEST}")
  want blast  && compgen -G "${BLAST_DB}.*" >/dev/null 2>&1 && args+=(--blast-db "${BLAST_DB}")
  [[ ${#args[@]} -gt 0 ]] || return 0
  if [[ ${DRY_RUN} -eq 1 ]]; then echo "  [dry-run] db_config.py kraken ${args[*]}"; return; fi
  "${PYBIN}" "${KT_BIN_DIR}/lib/db_config.py" kraken "${args[@]}"
}

# amr_plus_gui reads TWO of these databases: AMRFinderPlus, and the same Kraken2
# DB kraken_id_parse_gui uses — under its own `kraken_db` key. Wiring only the
# Kraken GUI left that second copy of the path untouched, and a lab Mac kept a
# /srv/... value there long after the local DB was installed. Doctor now grades
# that key, which is how the stale path surfaced (2026-08-23) — and the remedy it
# printed, `setup-databases kraken`, could not fix the finding it printed it for.
# One database, every consumer of it, in one place.
wire_amr() {
  local args=()
  want kraken && kraken_db_complete "${KRAKEN_DEST}" && args+=(--kraken-db "${KRAKEN_DEST}")
  if want amrfinder && [[ -f "${AMR_DEST}/latest/version.txt" ]]; then
    if [[ "${AMR_DB_VERDICT}" == "no" ]]; then
      warn "not pointing amr_plus_gui at ${AMR_DEST}/latest — its amrfinder cannot read it"
      info "  the tool keeps using the database in its own env until the remedy above is applied"
    else
      args+=(--amrfinder-db "${AMR_DEST}/latest")
    fi
  fi
  [[ ${#args[@]} -gt 0 ]] || return 0
  if [[ ${DRY_RUN} -eq 1 ]]; then echo "  [dry-run] db_config.py amr ${args[*]}"; return; fi
  "${PYBIN}" "${KT_BIN_DIR}/lib/db_config.py" amr "${args[@]}"
}

# vsnp_gui keys its reference root off VSNP_GUI_SITE_ROOT and the launcher
# self-heals config.json to the site path on every start. So when a local
# vsnp site exists we re-point the site's reference_options symlink at the DB
# (survives self-heal) and register both DB folders as reference locations.
# With no site yet, we write the config key directly; install-local.sh's
# build_vsnp_local will adopt the DB root (it reads BDTOOLS_HOME/db-root).
wire_vsnp() {
  want vsnp-refs || want vsnp-deps || return 0
  local site="${BDTOOLS_HOME}/vsnp3-site"
  local deps_reg="${site}/tools/vsnp3/dependencies/reference_options_paths.txt"
  # The personal tree only when the GUI here really runs off it (vsnp_gui_site).
  # A personal tree left behind beside a shared site is nobody's reference set,
  # and repointing it changed nothing the GUI reads.
  if [[ -d "${site}" ]] && { vsnp_gui_is_local_site || [[ -z "$(vsnp_gui_site)" ]]; }; then
    if [[ ${DRY_RUN} -eq 1 ]]; then
      echo "  [dry-run] repoint ${site}/refs/vsnp3/reference_options -> ${VSNP_REFS}; register refs+deps"
      return
    fi
    mkdir -p "${site}/refs/vsnp3" "${site}/tools/vsnp3/dependencies"
    [[ -d "${VSNP_REFS}" ]] && ln -sfn "${VSNP_REFS}" "${site}/refs/vsnp3/reference_options"
    local p
    for p in "${VSNP_REFS}" "${VSNP_DEPS}"; do
      [[ -d "${p}" ]] || continue
      registry_add_line "${deps_reg}" "${p}"   # hardlink-safe (see common.sh)
    done
    ok "vsnp_gui: reference_options -> ${VSNP_REFS}; registered reference locations"
  else
    if [[ ${DRY_RUN} -eq 1 ]]; then echo "  [dry-run] db_config.py vsnp --refs-root ${VSNP_REFS}"; return; fi
    [[ -d "${VSNP_REFS}" ]] && "${PYBIN}" "${KT_BIN_DIR}/lib/db_config.py" vsnp --refs-root "${VSNP_REFS}"
    if [[ -n "$(vsnp_gui_site)" ]]; then
      info "  vsnp_gui here runs from a shared site ($(vsnp_gui_site)); the site's own reference sets were left as they are."
    else
      info "  vsnp_gui not installed locally yet — its install will adopt these databases (${BDTOOLS_HOME}/db-root)."
    fi
  fi
}

# Step 2 VCF comparison databases. The clone lands under the database root;
# the folders are linked (once) into whichever vcf_db_folders root this
# machine's vSNP GUI actually reads: the local site tree when there is one,
# else the declared SITE_ROOT layout.
wire_vcf_dbs() {
  want vcf-dbs || return 0
  # Where the GUI on this machine reads them from (vsnp_gui_site): the personal
  # tree only when the GUI really runs off it, else the site it is deployed in.
  local target="" gui_site
  gui_site="$(vsnp_gui_site)"
  [[ -n "${gui_site}" ]] && target="${gui_site}/refs/vsnp3/vcf_db_folders"
  if [[ -z "${target}" ]]; then
    target="${ROOT}/vsnp3/vcf_db_folders"
    warn "no local vsnp site or SITE_ROOT declared — VCF DBs land at ${target};"
    warn "  add them in the vSNP GUI (VCF DB folders) or set SITE_ROOT and re-run."
  fi
  seed_vcf_db_directories "${target}" "${ROOT}/vsnp3"
}

# ---- run -------------------------------------------------------------------
want kraken    && fetch_kraken
want blast     && fetch_blast
want amrfinder && fetch_amrfinder
want vsnp-refs && fetch_vsnp_refs
want vsnp-deps && fetch_vsnp_deps
want fmdv      && fetch_fmdv
wire_kraken
wire_amr
wire_vsnp
wire_vcf_dbs
wire_fmdv

echo
if [[ ${#SETUP_PROBLEMS[@]} -gt 0 ]]; then
  warn "finished with problems that need attention (root: ${ROOT}):"
  for _p in "${SETUP_PROBLEMS[@]}"; do info "  • ${_p}"; done
  info "The fix for each is in its own message above."
  exit 1
fi
ok "Database setup complete (root: ${ROOT})."
info "Installed GUIs now point at these databases. Restart a running tool to pick up new paths:"
info "    bin/bdtools dashboard --restart"
