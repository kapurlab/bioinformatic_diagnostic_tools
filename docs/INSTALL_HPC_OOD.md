# Deploying bdtools on an institutional Open OnDemand cluster

**bdtools** (Kapur Laboratory bioinformatic diagnostic tools) is a suite of nine
bacterial/viral whole-genome-sequencing diagnostic GUIs. On Open OnDemand it is
published as **one app**: a dashboard that allocates a compute node once per
session and runs whichever tools the user opens on that same node.

There are two ways to install it. They are independent — read the one you need.

| | [Path A — site-wide](#path-a--site-wide-install-admin) | [Path B — personal sandbox](#path-b--personal-sandbox-app-no-admin-rights) |
|---|---|---|
| Who runs it | An OOD administrator (needs `sudo`) | Any user, in their own `$HOME` |
| Who can then use bdtools | **Everyone with OOD access** | Only that one user |
| Where it appears | The OOD app list, for all users | **Develop → My Sandbox Apps** |
| Good for | Production | Proving the install before Path A; development |

If your goal is "make bdtools available to everyone on our cluster", you want
**Path A**. Path B is the low-risk rehearsal — it needs no admin action and runs
on the real scheduler under real site authentication, so it is the fastest way to
find site-specific problems before touching `/var/www/ood`.

---

## Before you start — the six things that actually go wrong

Please read these. They are the failures we have seen, not hypotheticals.

1. **Install everything on storage the compute nodes mount.** You run the
   installer on a login node, but every session runs on a **compute node**. The
   umbrella checkout, the tool environments, the conda base and the databases
   must all be visible from there. `sites/site.conf.example` defaults to
   `/srv/<site>`, which is right for a single lab server and wrong on a cluster:
   `/srv`, `/opt`, `/usr/local` and `/tmp` are usually the login node's own disk.
   An install there looks complete, and every session ends immediately with
   **Completed**. conda environments cannot be moved once built, so choosing the
   wrong path means building everything again. Pick the path first:
   [Step 0](#step-0--choose-a-path-the-compute-nodes-can-see).
2. **This is a `batch_connect` app, not a Passenger app.** If you are following
   OSC's [Passenger app tutorial](https://osc.github.io/ood-documentation/latest/tutorials/tutorials-passenger-apps.html),
   you are reading about a different kind of app — one that runs on the OOD web
   node. bdtools runs on a **compute node** via the scheduler. See
   [Which kind of OOD app this is](#which-kind-of-ood-app-this-is).
3. **Order matters: build the tool environments *before* installing the card.**
   The dashboard needs a Python that has `starlette`, `httpx` and `uvicorn`, and
   it gets that from a tool environment. Install the card first and the session
   will start and immediately exit with an error.
4. **vSNP does not build with the standard command.** `bdtools install all
   --server` reports `install failed: vsnp_gui` with the exact command for
   [Step 3b](#3b-vsnp_gui--build-the-shared-vsnp3-environment), which builds its
   shared `vsnp3` environment. That step is not optional. Until it runs, vSNP
   will not open for **anyone**. A site tool never borrows a user's own conda
   environment, so it cannot work for whoever happened to install it and fail for
   everyone else. See [A tool opens for one user and not another](#a-tool-opens-for-one-user-and-not-another).
5. **Install only the dashboard card.** Each tool also ships its own per-tool
   card. Those still work, but each one starts *its own* scheduler job, and they
   have **no application-level authentication**. Registering them defeats the
   point of the dashboard. See [Why one card](#why-one-card-and-not-nine).
6. **Reference data is not downloaded for you.** Only two of the nine tools need
   any, and it is about 36 GB, but you must stage it and it must be visible **on
   the compute nodes**. Read [Reference databases](#reference-databases) before
   you tell users the app is ready — otherwise tools open fine and fail at run
   time.

---

## Which kind of OOD app this is

`ood/apps/bdtools_dashboard/manifest.yml` declares `role: batch_connect`. A
session works like this:

```
Browser ──► OOD web node ──► /rnode/<compute-node>/<port>/ ──► dashboard (0.0.0.0:$port)
   (site auth, mod_ood_proxy)                                        │  on the compute node
                                                                     ├─► vsnp_gui   on 127.0.0.1:p1
                                                                     ├─► mlst_gui   on 127.0.0.1:p2
                                                                     └─► … one per tool opened
```

The user launches one session. The dashboard is the only process OOD proxies to.
Each tool the user clicks is started by the dashboard on **loopback** on that same
node and reverse-proxied under `/t/<tool>/`.

This matters because the workloads are real: read alignment, assembly, tree
building, and a Kraken2 classification that reads an 8 GB (or larger) index. They
cannot run on the web node, which is why this is not a Passenger app.

What *does* carry over from the Passenger tutorial is the parts that are the same
for every app role: apps live in `/var/www/ood/apps/sys/<app>`, a `manifest.yml`
makes them appear in the dashboard, and `~/ondemand/dev` is the sandbox mechanism.

### Why one card and not nine

| | Nine per-tool cards | One dashboard card |
|---|---|---|
| Scheduler jobs | One **per tool opened** | One **per session** |
| Authentication | None at the app layer | Per-session token **+** OOD-username match |
| Network exposure | Each tool binds `0.0.0.0` on the node | Tools bind `127.0.0.1`; only the dashboard is proxied |

The dashboard's security model, in full:

- Each tool binds `127.0.0.1` on the compute node, so it is unreachable from
  other nodes or by other users even if they guess the host and port.
- The dashboard requires **both**:
  - the per-session secret generated by the `batch_connect` `basic` template
    (`$password`), handed to the browser once as `?t=…` and then held as an
    HttpOnly cookie; and
  - an `X-Forwarded-User` header equal to the session owner. `mod_ood_proxy` sets
    and overwrites that header (`/opt/ood/mod_ood_proxy/lib/ood/proxy.lua:26` in
    OOD 3.1.16), so a user cannot forge it. If the header is absent the token
    still applies; set `BDTOOLS_STRICT_USER_HEADER=1` to hard-require it.
- Nothing runs as root. No daemon is added to the web node. No setuid binaries.

Proxy requirements, so you can check them against your site's configuration:
Server-Sent Events (`text/event-stream`) must stream **unbuffered** (that is how
run progress reaches the browser), and HTTP `Range`/`206` must pass through (vSNP
serves BAM/BAI to an embedded IGV viewer). **No WebSockets are used anywhere.**

---

## Prerequisites

| Requirement | Notes |
|---|---|
| Open OnDemand already running | This guide does **not** install OOD core. Verified against 3.1.16. |
| A cluster definition | `/etc/ood/config/clusters.d/<id>.yml`. You will need `<id>`. |
| Slurm | The card emits Slurm flags. Another scheduler needs the usual adapter change — see [Non-Slurm sites](#non-slurm-sites). |
| `conda` with the **libmamba** solver | Used to build nine tool environments. A recent miniforge is fine. On a site where an admin pins the conda module, check what you have first — see [Which solver you have](#which-solver-you-have). |
| A shared filesystem | Must be readable by all users **and mounted on the compute nodes**. |
| CPU architecture | `linux-64` is the tested path and has builds for everything. `linux-aarch64` (Graviton, Ampere, ARM HPC) supports most of the suite — kraken2, spades, blast, AMRFinderPlus, vsnp3, snp-dists all have aarch64 builds — but `blat` and `table2asn` do not, so `irma_gui` and `ncbi_submit_gui` cannot be installed there, and Linux has no translation layer to work around it. Verify on the actual cluster before committing: `bin/bdtools rebuild-native --report` solves each tool's real spec and names anything blocking. |
| Disk | ~21 GB for the nine tool environments + conda base; ~36 GB for reference databases. Budget 60 GB and you will not be tight. See [Reference databases](#reference-databases). |
| Node.js ≥ 20.19 | **Optional.** Every tool ships a prebuilt frontend, and the installer uses it. Only needed if you want to rebuild frontends from source. |

You do **not** need to change Apache/nginx, PAM, authentication, dashboard
branding, Unix groups, or `clusters.d`. The installer does not touch them.

### Which solver you have

These nine environments are large mixed conda-forge/bioconda solves, and the
solver behind them is the difference between minutes and hours. What matters is
that **libmamba** does the solving — not whether you type `conda` or `mamba`.
Since conda 23.10 libmamba *is* conda's default solver, so on a current conda
there is nothing to do. On a cluster where the conda module is pinned by an
administrator, it may be older. Check before Step 3:

```bash
conda --version
conda config --show solver 2>/dev/null || echo "no solver option — conda predates it"
mamba --version 2>/dev/null || echo "no mamba"
type -t conda
```

| What you have | What to do |
|---|---|
| conda ≥ 23.10 | Nothing. libmamba is already the default. If a `.condarc` still says `solver: classic`, `bdtools` uses libmamba for its own installs and updates anyway, and says which file asked for classic (`BDTOOLS_CONDA_SOLVER=classic` keeps it). Your own `conda` commands still follow that file. |
| Older conda, but `conda config --show solver` works | `export CONDA_SOLVER=libmamba` before Step 3. If the solver is missing, `conda install -n base conda-libmamba-solver` first (or ask your admin to). |
| Older conda, no libmamba available, `mamba` 1.x on `PATH` | This is the one case where mamba is the right answer: `export CONDA_FRONTEND="$(command -v mamba)"` before Step 3. |
| `mamba` 2.x | Do **not** point the build at it. mamba 2.5 ran `amr_plus_gui`'s environment at 100% CPU for over two hours without finishing, while conda/libmamba solved the identical spec in about six minutes. Use conda from the same base instead. |

Two things the installer already does for you, so do not add them by hand:
`CONDA_CHANNEL_PRIORITY=strict`, and remapping the Anaconda `defaults` channel
onto conda-forge/bioconda. It also exports `CONDA_FRONTEND` pointing at `conda`
so that tools shipping their own `deploy/install.sh` do not reach for mamba
behind your back. Any of these that you set yourself wins.

If `type -t conda` prints `function` rather than `file`, that is normal for a
module-based install — `bdtools` resolves a real binary and never a shell
function. Setting `CONDA_BASE` (Path A: in `sites/site.conf`; Path B:
`--conda-base`) removes all guesswork about which base is used.

---

## Path A — site-wide install (admin)

Roughly 45 minutes of your attention, plus unattended download time for conda
environments and reference data.

### Step 0 — Choose a path the compute nodes can see

Everything in this guide goes under one root, `SITE_ROOT`: the umbrella checkout,
the nine tool checkouts and their conda environments, and by default the reference
databases. Sessions run on compute nodes, so that root must be on storage **every
compute node mounts**, readable by every user. Use your cluster's shared software
or project space (often `/project/<group>`, `/apps` or `/software`; your storage
admin will know). A directory that exists only on the login node does not work.

Check the candidate path **from a compute node** before you build anything:

```bash
# Add -p <partition> and/or -A <account> if your site requires them.
srun -N1 -n1 -t 5 ls -ld /shared/apps/bdtools
```

That must list the directory. `No such file or directory` means the compute nodes
cannot see it, so pick another path. On the login node,
`df -hT /shared/apps/bdtools` should show a network or parallel filesystem
(`nfs`, `nfs4`, `lustre`, `gpfs`, `beegfs`, `ceph`…). `xfs`, `ext4` or `tmpfs`
there means that machine's own disk.

The same applies to `CONDA_BASE`, because the dashboard's update buttons run conda
from inside a session, and to `DATABASES_ROOT` if you put it somewhere else.

**Choose before Step 3.** A conda environment records its own path inside its
files, so it cannot be moved after it is built. A wrong root means rebuilding
every environment. `bdtools install --server` checks this: on a Slurm cluster, it
refuses to build under a root on the installing machine's local disk.

### Step 1 — Clone the umbrella repository

Clone it onto the shared filesystem from Step 0, at the path you intend to keep.
The dashboard's session script resolves the checkout by path, so this is not a
throwaway location.

```bash
sudo mkdir -p /shared/apps/bdtools/tools
sudo git clone https://github.com/kapurlab/bioinformatic_diagnostic_tools.git \
  /shared/apps/bdtools/tools/bioinformatic_diagnostic_tools
cd /shared/apps/bdtools/tools/bioinformatic_diagnostic_tools
```

Substitute your own path for `/shared/apps/bdtools` throughout. It becomes
`SITE_ROOT` in the next step; tool checkouts and environments live under
`${SITE_ROOT}/tools` (`TOOLS_ROOT`), and the umbrella **must** end up at
`$TOOLS_ROOT/bioinformatic_diagnostic_tools` — the rendered card's session
script looks for it there and nowhere else. (An earlier revision of this guide
cloned it one level up, directly under `SITE_ROOT`; a card rendered against that
layout fails at launch with `cannot find the bioinformatic_diagnostic_tools
checkout`.)

### Step 2 — Write `sites/site.conf`

This single file is where every site-specific value lives. The installer reads it
and substitutes your paths, cluster name, group names and branding into the card as
it renders it — the ordinary templating step any packaged OOD app does. Tool code
contains no site paths; it reads what this file declares (see
[Everything resolves from one file](#everything-resolves-from-one-file)).

```bash
cp sites/site.conf.example sites/site.conf
```

Now edit it. These are the fields that matter:

| Field | Set it to | Example |
|---|---|---|
| `SITE_NAME` | Short lowercase slug for your site | `psu` |
| `SITE_DISPLAY` | Human-readable name, used in titles | `"Penn State ICDS"` |
| `SITE_ROOT` | Shared root for tools, refs, projects: the [Step 0](#step-0--choose-a-path-the-compute-nodes-can-see) path, mounted on every compute node. **Not** the example file's `/srv/<site>` default, which is for a single lab server | `/shared/apps/bdtools` |
| `CLUSTER_NAME` | **Your cluster id** — must match `/etc/ood/config/clusters.d/<id>.yml` | `roar` |
| `TOOLS_ROOT` | Where tool checkouts and environments go | `${SITE_ROOT}/tools` |
| `CONDA_BASE` | An existing conda/miniforge base, also visible from the compute nodes. The card is rendered with it, and it is the **only** conda base a session searches for a tool's named env (`<CONDA_BASE>/envs/<env>`). The conda on a user's own `PATH` is never used | `${TOOLS_ROOT}/miniforge3` |
| `SYS_APPS_DIR` | OOD system apps directory | `/var/www/ood/apps/sys` |
| `DATABASES_ROOT` | Where reference databases will live | `${SITE_ROOT}/databases` |

`CLUSTER_NAME` is the one value you cannot guess. If you are unsure, list what
exists:

```bash
ls /etc/ood/config/clusters.d/
```

Everything else in `site.conf.example` is optional and documented inline.

**Now load those values into your shell.** Later steps in this guide use
`$SITE_ROOT` and `$TOOLS_ROOT`, and they are *not* set for you — `site.conf` is
read by the installer, not by your login shell. Source it, and make it fail loudly
rather than quietly expanding to nothing:

```bash
set -a; . sites/site.conf; set +a
: "${SITE_ROOT:?SITE_ROOT is not set — check sites/site.conf}"
: "${TOOLS_ROOT:?TOOLS_ROOT is not set — check sites/site.conf}"
echo "SITE_ROOT=$SITE_ROOT"; echo "TOOLS_ROOT=$TOOLS_ROOT"
```

> **Do not skip this.** With `SITE_ROOT` unset, a later line like
> `sudo mkdir -p $SITE_ROOT/databases/kraken2` expands to
> `sudo mkdir -p /databases/kraken2` and silently creates directories at the root
> of the filesystem. Run the block above in **every new shell** you use for this
> install, and re-run it after any edit to `site.conf`.

### Step 3 — Build the tool environments

**Do this before installing the card.**

#### 3a. The seven standard tools

A tool install builds the environment only — per-tool cards are sunset, and
the dashboard is the only card you will register. (`--no-card` is accepted
from older scripts and means the same thing; `--with-card` exists for a site
that genuinely wants a dedicated single-tool card.)

Review first:

```bash
sudo bin/bdtools install all --server --site-conf sites/site.conf --dry-run
```

Then run it for real:

```bash
sudo bin/bdtools install all --server --site-conf sites/site.conf
```

This clones each tool at its pinned tag into `$TOOLS_ROOT/<tool>` and builds its
conda environment at `$TOOLS_ROOT/<tool>/env`. Expect it to take a while;
`amr_plus_gui` and `kraken_id_parse_gui` are multi-GB environments.

> **Read the output.** Each tool ends with the environment every user's session
> will launch it from:
>
> ```
> ok every user's session launches mlst_gui from /shared/apps/bdtools/tools/mlst_gui/env (site tool env)
> ```
>
> `vsnp_gui` instead ends `install failed: vsnp_gui`, naming the command for
> Step 3b. That is expected until 3b has run. Run it, then re-run
> `sudo bin/bdtools install vsnp_gui --server --site-conf sites/site.conf` to
> confirm. `kraken_id_parse_gui` has no installer of its own; this command builds
> it from its environment file, and Step 3c is the manual equivalent.

#### 3b. `vsnp_gui` — build the shared `vsnp3` environment

vSNP is the largest tool and does not use the common layout. Its analysis engine
lives in a **sibling** environment at `$TOOLS_ROOT/vsnp3`, shared with the GUI, and
it ships its own installer.

That installer, `deploy/install_ood.sh`, is a full site-bootstrap script with
phases for Unix groups, storage, OOD cards and cron. **You only want the
`toolchain` phase**: the conda `vsnp3` environment, its web-server dependencies,
the Kapur Lab patches, and the reference path. Naming the phase explicitly is
what keeps it from touching anything else.

It reads its **own** `deploy/site.conf`. Write that from the umbrella's
`sites/site.conf` rather than by hand, from the umbrella checkout:

```bash
bash bin/vsnp-site-conf.sh            # prefix with sudo if vsnp_gui/deploy is root-owned
```

It sets `SITE_ROOT`, `CLUSTER_NAME` and `CONDA_BASE` from your site file, and
`VSNP3_PREFIX` to `$TOOLS_ROOT/vsnp3`, the only place a session looks for vSNP. It
takes `VSNP3_VERSION` from `tools.yml`. It fills in `ADMIN_USER` and `SERVERNAME`,
which the installer refuses to run without, and leaves `NPM_BIN` empty so the
shipped frontend is used rather than rebuilt as root. It refuses if `CONDA_BASE`
holds no conda, because the installer would otherwise skip the env with only a
warning. An existing `deploy/site.conf` is edited in place, with a backup. Then:

```bash
cd $TOOLS_ROOT/vsnp_gui
sudo ./deploy/install_ood.sh --site-conf deploy/site.conf --dry-run toolchain
sudo ./deploy/install_ood.sh --site-conf deploy/site.conf toolchain
```

Confirm the environment exists and carries both the analysis tools and the web
server dependencies:

```bash
$TOOLS_ROOT/vsnp3/bin/python -c 'import fastapi, uvicorn, pydantic; print("web deps OK")'
ls $TOOLS_ROOT/vsnp3/bin/vsnp3_step1.py $TOOLS_ROOT/vsnp3/bin/snp-dists
```

#### 3c. `kraken_id_parse_gui` — build from its environment file

Step 3a already does this. Use the command below only if you are building the
environment by hand. This tool has no `deploy/` directory at all. Its environment
file documents the exact command, and `-p` puts the environment where the
launcher looks for it:

```bash
cd $TOOLS_ROOT/kraken_id_parse_gui
sudo conda env create -p $TOOLS_ROOT/kraken_id_parse_gui/env \
  -f conda_setup/environment.yml
```

Verify:

```bash
$TOOLS_ROOT/kraken_id_parse_gui/env/bin/kraken2 --version
```

#### 3d. Confirm all nine

```bash
BDTOOLS_TOOLSDIR=$TOOLS_ROOT bin/bdtools doctor
bin/bdtools launch-check        # the env every user's session launches each tool from
```

`BDTOOLS_TOOLSDIR` is required here. Without it, `doctor` and `status` inspect
*your personal* checkouts and will happily report a healthy suite while the shared
install is broken. Every tool should report `environment present` and
`programs on PATH`. Database findings are expected at this stage — Step 4 fixes
those.

### Step 4 — Stage the reference databases

Do this now, before the card exists, so the app is usable the first time anyone
opens it. Full detail is in [Reference databases](#reference-databases) below;
come back here when you are done.

### Step 5 — Install the dashboard card

```bash
sudo bin/bdtools install --server --dashboard --site-conf sites/site.conf --dry-run
```

The dry run prints exactly which files it will write (six of them) into
`$SYS_APPS_DIR/bdtools_dashboard`. Read it, then:

```bash
sudo bin/bdtools install --server --dashboard --site-conf sites/site.conf
```

Two warnings in the output are worth understanding:

- `no clusters.d/<name>.yml` — your `CLUSTER_NAME` does not match a real cluster
  definition. **Fix this**; the card's form pins that cluster and the session
  cannot submit without it.
- `no tool env has starlette+httpx+uvicorn yet` — you skipped Step 3. Go back.

If you would rather not use the installer, the card is an ordinary OOD app: copy
`ood/apps/bdtools_dashboard/` to `$SYS_APPS_DIR/bdtools_dashboard/`, set
`form.yml`'s `cluster:`, and replace the two install-path defaults at the top of
`template/script.sh.erb` with your `TOOLS_ROOT`. Substituting those values is the
only thing the installer does to the card, so a hand copy is a supported path —
just diff the result against the source so you can see exactly what changed.

### Step 6 — Make the session take a full node

The card ships a *sized* request: 16 cores, 64 GB, 8 hours, with partition and
account as form fields. Those defaults comfortably cover concurrent
bacterial-WGS work.

To give each session a **whole node instead**, edit
`$SYS_APPS_DIR/bdtools_dashboard/submit.yml.erb`. Replace the `native:` block:

```erb
  native:
    - "--nodes=1"
    - "--ntasks=1"
    - "--cpus-per-task=<%= context.num_cores.to_i %>"
    - "--mem=<%= context.mem_gb.to_i %>G"
    - "--partition=<%= context.slurm_partition.to_s.strip %>"
```

with:

```erb
  native:
    - "--nodes=1"
    - "--exclusive"
    - "--mem=0"
    - "--partition=<%= context.slurm_partition.to_s.strip %>"
```

`--exclusive` reserves the entire node for the session; `--mem=0` requests all of
that node's memory. Every tool the user opens then shares the whole node.

Two consequences to decide about deliberately:

- The **CPU cores** and **Memory** form fields no longer control the allocation.
  Either remove them from `form.yml`'s `form:` list to avoid misleading users, or
  leave them as documentation of intent.
- Exclusive whole-node jobs queue longer than sized ones, and they bill for the
  whole node. On a busy shared partition the sized default is often the better
  user experience. **Our recommendation:** keep the sized request, and set
  `num_cores`/`mem_gb` defaults in `form.yml` to your standard node size. Users
  who need less can dial it down, and nothing sits in the queue waiting for a
  fully idle node.

Also in `form.yml`: the partition and account fields are free-text and default to
empty. If your site has specific partitions, or requires `--account`, replace the
text field with a `select` so users cannot guess wrong:

```yaml
  slurm_partition:
    widget: "select"
    label: "Slurm partition"
    options:
      - ["Open (shared)", "open"]
      - ["Standard", "standard"]
```

### Step 7 — Verify

Do all six. Items 4 and 5 exercise proxy behaviour that nothing else tests.

1. **The card appears.** Log into OOD. "Diagnostic Tools Dashboard" is listed
   under Bioinformatics.
2. **A session starts.** Launch it. The job queues, then starts. If it fails
   immediately, read the session's `output.log` — the session script prints the
   checkout path, the Python it selected, and the port. A session that goes
   straight to **Completed** with `cannot find the bioinformatic_diagnostic_tools
   checkout` usually means the compute node cannot see `SITE_ROOT`: see
   [Step 0](#step-0--choose-a-path-the-compute-nodes-can-see).
3. **The dashboard loads.** Click the connect button. The landing page opens at
   `/rnode/<host>/<port>/?t=…` and lists the nine tools.
4. **A tool opens and runs.** Open one and start a small job. Live progress
   updates confirm SSE is streaming unbuffered. *(If the page loads but progress
   never moves, your proxy is buffering.)*
5. **Range requests work.** In vSNP, open a result with the IGV panel and confirm
   the alignment renders. *(This is the only check that covers HTTP 206.)*
6. **Another user cannot reach the session.** Both halves of the auth model are
   worth confirming separately. With a session running, from any shell that can
   reach the compute node:

   ```bash
   # (a) no session token at all -> rejected
   curl -s -w ' [%{http_code}]\n' http://<compute-node>:<port>/

   # (b) VALID token but a different username -> still rejected
   curl -s -w ' [%{http_code}]\n' \
     -H 'X-Forwarded-User: someone-else' \
     'http://<compute-node>:<port>/?t=<session-token>'
   ```

   Both must return **403**. Check (b) is the important one: it proves that
   knowing the token is not sufficient. Its body reads
   `forbidden (user mismatch)`, which distinguishes it from a token failure. Read
   the token off the session card's "Open Diagnostic Tools" link — it is the `?t=`
   query parameter — or from `BDTOOLS_SESSION_TOKEN` in the rendered `script.sh`
   in the session directory. (It is deliberately *not* written to `output.log`.)

   To require the username header rather than merely enforcing it when present,
   set `BDTOOLS_STRICT_USER_HEADER=1` in the card's `template/script.sh.erb`; a
   request with no header then returns `forbidden (missing user header)`.

---

## Reference databases

Reference data is **not** bundled with the tools and **not** downloaded by the
installer. You stage it once, on shared storage, and all users read the same copy.

### What is actually required

Only two of the nine tools need external reference data. This is smaller than
people expect:

| Database | Needed by | Size | Required? |
|---|---|---|---|
| Kraken2 `k2_standard_08gb` | `kraken_id_parse_gui` | **8.1 GB** | Yes, for that tool |
| BLAST `ref_prok_rep_genomes` | `kraken_id_parse_gui` | **25 GB** | Yes, for that tool |
| vSNP `reference_options` | `vsnp_gui` | **3.2 GB** | Yes, for vSNP |
| vsnp3 test dataset | `vsnp_gui` | small | Optional (validation runs) |
| AMRFinderPlus database | `amr_plus_gui` | — | **No** — ships inside the conda environment |
| BoLA MHC references | `mhc_gui` | — | **No** — ships in the repository |
| *(nothing)* | `mlst_gui`, `genoflu_gui`, `irma_gui`, `ksnp_gui`, `ncbi_submit_gui` | — | These need no external data |

**Baseline total: about 36 GB.**

Optionally, a much larger Kraken2 index (for example `k2_core_nt`, ~307 GB) gives
broader classification. It is a straight swap of the `kraken_db` path. Start with
the 8 GB index — it works, and you can grow later.

### Recommended layout

Anchor everything under your `SITE_ROOT`. vSNP in particular derives several
paths from one root, so this layout is not arbitrary:

```
$SITE_ROOT/
├── databases/
│   ├── kraken2/k2_standard_08gb/          # Kraken2 index (hash.k2d etc.)
│   └── blast/ref_prok_rep_genomes.*       # BLAST database files
├── refs/
│   ├── kraken2/locations/
│   │   └── kraken_databases.txt           # Kraken2 databases every user is offered
│   └── vsnp3/
│       ├── reference_options/             # vSNP reference sets
│       └── vcf_db_folders/                # shared VCF databases (optional)
├── tools/                                 # $TOOLS_ROOT — checkouts + envs
└── projects/                              # shared results (see Permissions)
```

### Fetching the data

Kraken2 indexes are re-published periodically and old archives are removed, so
**get a current link** rather than trusting the dated example below. The index
collection lists every prebuilt build with its size and date:
**<https://benlangmead.github.io/aws-indexes/k2>**. Copy the `.tar.gz` link for the
build you want (*Standard-8* is the one referenced throughout this guide).

```bash
# Kraken2 standard 8 GB index — replace the URL with a current one from the page above
sudo mkdir -p $SITE_ROOT/databases/kraken2/k2_standard_08gb
cd $SITE_ROOT/databases/kraken2
sudo curl -fL -O https://genome-idx.s3.amazonaws.com/kraken/k2_standard_08_GB_20260226.tar.gz
sudo tar -xzf k2_standard_08_GB_20260226.tar.gz -C k2_standard_08gb
```

The extracted directory must contain `hash.k2d`, `opts.k2d` and `taxo.k2d` — the
index and its taxonomy travel together, and Kraken reads all three from that one
directory:

```bash
ls $SITE_ROOT/databases/kraken2/k2_standard_08gb/hash.k2d
```

```bash
# BLAST ref_prok_rep_genomes (update_blastdb.pl ships in any tool env with BLAST+).
# `sudo env PATH=...`, not a bare sudo: the script is `#!/usr/bin/env perl`, and
# sudo's secure_path would hand it the system perl instead of its own env's.
sudo mkdir -p $SITE_ROOT/databases/blast
cd $SITE_ROOT/databases/blast
sudo env PATH="$TOOLS_ROOT/kraken_id_parse_gui/env/bin:$PATH" \
  $TOOLS_ROOT/kraken_id_parse_gui/env/bin/update_blastdb.pl \
  --decompress ref_prok_rep_genomes
```

```bash
# vSNP reference options
sudo mkdir -p $SITE_ROOT/refs/vsnp3
sudo git clone https://github.com/USDA-VS/vSNP_reference_options.git \
  $SITE_ROOT/refs/vsnp3/reference_options
```

> `bin/bdtools setup-databases` also downloads these, but it is built for
> single-user laptop installs: it records the location in the **running user's**
> `~/.local/share/bdtools/` and wires the **running user's** `~/.config`. On a
> multi-user server it would configure only your own account. Stage the data by
> hand as above.

### How each tool finds its data

This is the part that decides whether users see a working app.

**vSNP — handled for you.** vSNP reads one environment variable,
`VSNP_GUI_SITE_ROOT`, once at start-up, and derives everything from it:

| Derived path | Purpose |
|---|---|
| `$VSNP_GUI_SITE_ROOT/refs/vsnp3/reference_options` | reference sets |
| `$VSNP_GUI_SITE_ROOT/refs/vsnp3/vcf_db_folders` | shared VCF databases |
| `$VSNP_GUI_SITE_ROOT/tools/vsnp3` | the analysis environment |
| `$VSNP_GUI_SITE_ROOT/projects` | shared projects root |

The dashboard's **launcher** sets it — not the session script, and not the card.
`bin/lib/tool_launch.py` resolves the deployment's roots through `bin/lib/site_paths.py`
and hands `VSNP_GUI_SITE_ROOT` to vSNP as it starts it, taking the value from the
`SITE_ROOT` you declared in `sites/site.conf`. Nothing to do — but if you
hand-copied the card instead of using the installer, or vSNP reports no
references, check what the launcher will actually resolve. Run it as a **normal
user**, not as root — the answer depends on whose account the session runs in:

```bash
REPO=$TOOLS_ROOT/bioinformatic_diagnostic_tools
python3 $REPO/bin/lib/site_paths.py $REPO
```

The `site_root` field in that JSON is the value vSNP will receive. `null` means
no `SITE_ROOT` is readable from that account: confirm `$REPO/sites/site.conf`
exists and is world-readable, because that is the copy an ordinary user's session
reads. (`install --server` also records the same values under the *installing*
account's `~/.local/share/bdtools/site.conf`, which other users cannot see — so a
root-only check will look fine while every user session resolves nothing.)

Do **not** grep the card's `template/script.sh.erb` for this variable. It is
deliberately not there, so an empty result is an artifact of the check, not a
finding.

**vSNP also needs its references registered**, which is a separate step from
staging them. The `vsnp3` environment reads a path file:

```bash
echo "$SITE_ROOT/refs/vsnp3/reference_options" | \
  sudo tee $TOOLS_ROOT/vsnp3/dependencies/reference_options_paths.txt
```

Without that file, the references are on disk and vSNP still cannot see them.

**Kraken/BLAST — handled for you, provided you used the layout above.**
`kraken_id_parse_gui` takes `BDTOOLS_DB_ROOT` and looks for
`kraken2/k2_standard_08gb` and `blast/ref_prok_rep_genomes` beneath it. Both
values are exported for you — by the dashboard's launcher, and by the tool's own
card if you install one.

If your data is somewhere other than `$DATABASES_ROOT/kraken2/…` and
`$DATABASES_ROOT/blast/…`, you have two ordinary choices:

- **Point the site configuration at it.** Set `DB_ROOT` in `sites/site.conf` to
  whatever directory holds your `kraken2/` and `blast/` subdirectories. This is a
  configuration change, nothing more.
- **Let users select it.** In the tool, **Settings** → *Kraken2 databases* and
  *BLAST databases*. Saved per user.

**To offer Kraken2 databases to everyone, keep the shared list.** One text file,
one database folder per line, anywhere on storage the compute nodes can read:

```
$SITE_ROOT/refs/kraken2/locations/kraken_databases.txt
```

Every user whose account can open a listed database sees it in Kraken ID Parse
and in vSNP's *Run Kraken ID Parse* window without adding it, and the first one
they can open is selected until they choose another. Edit the file by hand (lines
starting with `#` are notes, and stay), or use **Add** in either tool with
**Share it with everyone here** ticked; that box appears for accounts that can
write the file, and the first Add creates it. A listed database an account cannot
open is shown to that user as closed, with its owner and the command that opens
it. To keep the file elsewhere, set `KRAKEN_DB_LIST` in `sites/site.conf`.

If neither the site nor the user has set a path, the field is simply blank and the
tool asks for one. It will not invent a path and then fail on it.

**AMRFinderPlus — nothing to do.** The database ships inside the conda
environment and `amrfinder` finds it. Only configure a path if you want to
override it with a newer database; the tool checks version compatibility and
refuses a mismatched one rather than failing obscurely.

### Everything resolves from one file

Setting `SITE_ROOT` correctly in Step 2 is most of the configuration. The launcher
turns your `sites/site.conf` into these variables and hands them to every tool
(`bin/lib/site_paths.py` is the single resolver):

| Variable | Resolved from | Consumed by |
|---|---|---|
| `BDTOOLS_DB_ROOT` | `DB_ROOT`, else `$SITE_ROOT/databases` | reference-database lookups |
| `BDTOOLS_SHARED_PROJECTS_ROOT` | `SHARED_PROJECTS_ROOT`, else `$SITE_ROOT/projects` | shared results listing — **but see the caveat below** |
| `BDTOOLS_SITE_ROOT` | `SITE_ROOT` | tools keeping several trees under one root (vSNP) |
| `BDTOOLS_KRAKEN_DB_LIST` | `KRAKEN_DB_LIST`, else `$SITE_ROOT/refs/kraken2/locations/kraken_databases.txt` | the Kraken2 databases offered to every user (Kraken ID Parse, vSNP) |
| `BDTOOLS_TOOLS_ROOT` | `TOOLS_ROOT` | finding a sibling tool |

**How complete this is, precisely.** Every **reference-database** path a tool needs
comes from the values above, so nothing you install carries a database path
belonging to another site.

**Shared projects is only partly converted.** A `SHARED_PROJECTS_ROOT` you set here
reaches four of the nine tools:

| | Tools | Reads |
|---|---|---|
| Honours your setting | `amr_plus_gui`, `kraken_id_parse_gui` | `BDTOOLS_SHARED_PROJECTS_ROOT` |
| | `vsnp_gui` | `VSNP_GUI_SHARED_PROJECTS_ROOT`, else `$SITE_ROOT/projects` |
| | `mlst_gui` | its own `MLST_SHARED_PROJECTS` |
| **Does not** | `genoflu_gui`, `irma_gui`, `ksnp_gui`, `ncbi_submit_gui`, `mhc_gui` | a fixed path from the original lab server |

The five in the bottom row check that the directory exists before offering it, so on
your cluster that check fails and they show an **empty** shared-projects area (or
none, depending on the tool). Nothing breaks and no wrong path is displayed — but do
not promise users a shared results area in those five yet. Per-user `~/projects`
works everywhere, in every tool.

So setting `SITE_ROOT` correctly in Step 2 is most of the configuration. To see
exactly what your deployment resolves, ask it:

```bash
bin/lib/site_paths.py .
```

That prints the resolved roots as JSON, along with the site configuration it read
them from. Run it before Step 5 and confirm the paths are the ones you intend.

### Permissions

Reference data is read-only to users; only admins curate it:

```bash
sudo chown -R root:root $SITE_ROOT/databases $SITE_ROOT/refs
sudo chmod -R a+rX      $SITE_ROOT/databases $SITE_ROOT/refs
```

For results, decide how much users should see of each other's work. Both are in
production use:

- **Private results only** — no shared projects directory. Each user works in
  `~/projects`. Simplest, and the right default if your users are not one team.
- **Shared, read-only visibility** — create `$SITE_ROOT/projects` mode `0755`.
  Everyone can see and open every project; users still write to `~/projects`.
  This is the Kapur Lab configuration.
- **Shared and collaborative** — `$SITE_ROOT/projects` owned by a group, mode
  `2775` (setgid so new files inherit the group). Users write into shared
  projects directly. Only do this if they are genuinely one team.

Every path must be mounted **on the compute nodes**, not just the login and web
nodes. A database that resolves on the login node and not on the compute node
produces a tool that looks configured and fails at run time.

### What users see when data is missing

Tools degrade honestly rather than silently: the affected tool reports the
missing database and names the path it looked for. To check the whole suite the
way a user experiences it:

```bash
BDTOOLS_TOOLSDIR=$TOOLS_ROOT bin/bdtools doctor
```

---

## Path B — personal sandbox app (no admin rights)

Everything lands in `$HOME`; nothing system-wide; no `sudo`. The tool runs as a
normal `batch_connect` session on the real scheduler under real site
authentication. This is both the recommended rehearsal for Path A and the normal
route for a developer.

### Do you have permission? (usually you must ask)

**Check first, in five seconds:** log into OOD and look for a **Develop** menu in
the top navigation bar. If it is there, you are set — skip to
[Install](#install). If it is not, read on: on a stock OOD site, enabling it is an
*administrator* action, not something you can do yourself.

By default OOD looks for a per-user gateway directory that only root can create.
Creating `~/ondemand/dev` yourself does nothing unless your site has opted into
the "everyone a developer" configuration. So send your admin this request — it is
two commands, affects only your account, and grants no elevated privileges:

```bash
# Enable OOD sandbox apps for user <username>
sudo mkdir -p /var/www/ood/apps/dev/<username>
sudo ln -s /home/<username>/ondemand/dev /var/www/ood/apps/dev/<username>/gateway
```

Adjust the home-directory path if your site does not use `/home/<username>`. After
that, the Develop menu appears the next time you load the Dashboard (restart your
web session if it does not).

Admins who want this available to everyone can instead enable app development
site-wide, so that any user who creates `~/ondemand/dev` gets the Develop menu —
see [Enabling App Development](https://osc.github.io/ood-documentation/latest/how-tos/app-development/enabling-development-mode.html).
The dashboard's own check is `app_development_enabled?` in
`dashboard/config/configuration_singleton.rb`, which also honours an
`OOD_APP_DEVELOPMENT` environment variable set via `pun_custom_env` in
`/etc/ood/config/nginx_stage.yml`.

Some sites restrict sandbox apps deliberately. If yours does, that is a
conversation with your admin rather than something to work around — and it is a
good reason to go straight to Path A.

### Install

```bash
git clone https://github.com/kapurlab/bioinformatic_diagnostic_tools.git
cd bioinformatic_diagnostic_tools
bin/bdtools install --sandbox all --dry-run
bin/bdtools install --sandbox all
```

Then register the card you actually want to launch — the consolidated
dashboard, the same one Path A installs site-wide:

```bash
bin/bdtools install --sandbox --dashboard --cluster <your-cluster-id>
```

One session for the whole suite, authenticated, with every tool on the node it
already allocated. The per-tool cards the previous command linked still work and
are described below, but they are one scheduler job each and have no
application-level authentication — prefer the dashboard, and read
[Limitations](#limitations-and-who-can-access-your-sandbox-session) before you
rely on the per-tool ones.

`all` installs the whole suite, one tool at a time. A tool that fails does not
abort the rest — read the summary at the end for any `install failed:` lines.

> **What `--dry-run` cannot check: the cards.** Nothing is cloned in a dry run, so
> the card-detection step looks inside a checkout that does not exist yet, finds no
> `ood/apps`, and warns `cannot link a card` — followed by a paragraph about a
> missing `*_sandbox` card, with an *empty* name in the quotes. Both lines are
> artifacts of the empty checkout, not findings. All nine tools do ship a
> `<tool>_sandbox` card. For the same reason the dry run reports `generic sandbox
> install for vsnp_gui`, even though the real run delegates to vsnp_gui's own
> installer. What the dry run genuinely verifies is narrower: the manifest
> resolves, the nine pinned tags and clone URLs are right, and the target paths
> are right.

For each tool this checks out the source under
`~/.local/share/bdtools/checkouts/<tool>`, builds its conda environment, writes
`~/.config/<tool>/sandbox.env` recording the source and environment paths, and
symlinks an OOD card into `~/ondemand/dev/<tool>`.

`vsnp_gui` takes a different route — it has its own `deploy/setup-sandbox.sh`,
which the installer delegates to. That script also applies the vsnp3 patches and
registers references, so vSNP is the best-supported sandbox tool.

### The one edit you must make per card — after the install, not before

This applies to the **per-tool** cards only. The dashboard route above takes
`--cluster` on the command line and writes the id for you, outside the checkout.

Every sandbox card ships with a placeholder cluster:

```yaml
cluster: "CHANGE_ME"
```

Nothing rewrites it — the sandbox installer does not know your cluster id — and a
card left as `CHANGE_ME` will not submit. This applies to vsnp_gui too: its own
`deploy/setup-sandbox.sh` does not set the cluster either.

**Order matters.** The cards live *inside* the checkouts that the install creates,
so there is nothing to edit until `install --sandbox` has actually run. Run the
`sed` beforehand and the glob matches no files, `sed` reports `can't read …: No
such file or directory`, and you have changed nothing while appearing to have done
something. The real deadline is before you **launch** a card, not before you
install.

**Step 1 — find your cluster id.** It is the filename minus `.yml`:

```bash
ls /etc/ood/config/clusters.d/
```

**Step 2 — set it in every installed card.** Replace `PUT_YOUR_CLUSTER_ID_HERE`
with what the previous command showed:

```bash
CLUSTER_ID=PUT_YOUR_CLUSTER_ID_HERE
sed -i "s/cluster: \"CHANGE_ME\"/cluster: \"${CLUSTER_ID}\"/" ~/.local/share/bdtools/checkouts/*/ood/apps/*_sandbox/form.yml
```

**Step 3 — confirm it took.** You should get one line per installed tool, and no
`CHANGE_ME` anywhere in the output:

```bash
grep -H '^cluster:' ~/.local/share/bdtools/checkouts/*/ood/apps/*_sandbox/form.yml
```

> These files are inside git checkouts, so the edit shows up as a local
> modification and `bdtools update` — which force-checks-out — will discard it.
> Re-apply the `sed` after updating, and re-run the `grep` to prove it.

Then: **Develop → My Sandbox Apps → *tool* →** set partition →  **Launch**.

### Limitations and who can access your sandbox session

Be clear-eyed about these. A sandbox install is for rehearsal and development, not
for serving a group.

1. **No application-level authentication, and the tool listens on all
   interfaces.** Every per-tool card — sandbox and production alike — starts
   `uvicorn` with `--host 0.0.0.0` and no token check. Anyone who can reach
   `/rnode/<host>/<port>/` can use your running session: they see your data, and
   they can start jobs that run as **you**.

   Concretely, **any authenticated OOD user at your site** who learns the host and
   port can reach it. It is not exposed to the internet, and other sites cannot
   see it, but it is not private to you either. Only the consolidated dashboard
   (Path A) closes this: loopback binding plus a per-session token plus an
   OOD-username match.

   Practical mitigation: keep sandbox sessions short, and do not put patient or
   otherwise sensitive data through one. Use Path A for anything real.

2. **Home-directory disk.** Nine conda environments plus a conda base is about
   21 GB in `$HOME` (measured on the reference install). Many HPC home quotas are
   10–50 GB, and conda failures part-way through a quota-exhausted build are ugly
   to diagnose. Check first:

   ```bash
   quota -s 2>/dev/null || df -h "$HOME"
   ```

   If home is too small, install a subset (`bin/bdtools install --sandbox
   mlst_gui ksnp_gui`) or relocate with `--prefix /path/with/space`.

3. **Reference databases are not staged.** Same data as Path A, and the same
   sizes. If your site already has a shared copy, point the tools at it in each
   tool's Settings rather than downloading another 36 GB into your home
   directory. For vSNP specifically, its own sandbox installer can copy and
   register the reference set for you — but that flag is not accepted by the
   `bdtools` wrapper, so call the script directly:

   ```bash
   ~/.local/share/bdtools/checkouts/vsnp_gui/deploy/setup-sandbox.sh \
     --refs-from /shared/path/vSNP_reference_options
   ```

   `--refs-from` takes any rsync source, local or `user@host:/path`. Run it
   without the flag and it prints the directory to copy references into.

4. **One scheduler job per tool — unless you install the dashboard.** The
   per-tool sandbox cards are one job each, so opening three tools queues three
   jobs, and none of them is authenticated (see 1 above). The consolidated
   dashboard installs per-user too, and is the better rehearsal for Path A
   because it is the card Path A actually installs:

   ```bash
   bin/bdtools install --sandbox --dashboard --cluster <your-cluster-id>
   ```

   That renders the card into `~/ondemand/dev/bdtools_dashboard` with your
   cluster id in place and this checkout's path baked in, so the umbrella can
   live wherever you cloned it. `--cluster` is detected automatically when the
   host defines exactly one cluster; pass it explicitly otherwise — the
   installer refuses to guess, because a wrong id fails at **Launch**, not at
   install time.

   Unlike the per-tool cards, this one is a **copy** rather than a symlink into
   the checkout, so `bdtools update` cannot revert your cluster edit — there is
   no `sed` to re-apply afterwards. Re-run the command to pick up a new release;
   it replaces the card wholesale, so a file dropped by a newer release does not
   linger in yours.

   > **Upgrading from the old instructions?** Earlier revisions of this guide had
   > you symlink `~/ondemand/dev/bdtools_dashboard` at `ood/apps/bdtools_dashboard`
   > inside the checkout. The installer detects that link and replaces it with a
   > rendered copy; it will not write through it into your checkout. Nothing to
   > undo by hand.

   It still needs a Python with `starlette`, `httpx` and `uvicorn`, which any
   tool's environment supplies — so install at least one tool first.

5. **Only you can use it.** Sandbox apps appear under *your* Develop menu only.
   Making bdtools available to colleagues means Path A.

6. **Removing a sandbox card needs a web-server restart.** The OOD dashboard
   caches the app list in your PUN, and it reads each entry's git remote by
   `chdir`-ing into it. Delete a card directory while the PUN is live and *My
   Sandbox Apps* answers **Internal Server Error** —
   `Errno::ENOENT ... @ dir_chdir0 - /var/www/ood/apps/dev/<user>/gateway/<card>`
   — even though your `~/ondemand/dev` is perfectly fine. Nothing is broken on
   disk; the process is holding a stale listing. After removing a card, click
   **`</>` → Restart Web Server** (or visit `/nginx/stop` once), then reload.

---

## Updating an existing deployment

Server checkouts are deliberately **not** managed by `bdtools update`. That
command force-checks-out, which would silently discard any site or licensing
commits in a server tree. `install --server` instead verifies that each
checkout's `HEAD` exactly matches the tag pinned in `tools.yml` and refuses to
build a stale or diverged tree — so a rebuild cannot quietly ship the wrong
commit.

To promote a new release:

```bash
cd $TOOLS_ROOT/<tool>
sudo git fetch --tags
sudo git checkout <new-tag>            # reconcile any local commits first
cd $TOOLS_ROOT/bioinformatic_diagnostic_tools
sudo bin/bdtools install <tool> --server --site-conf sites/site.conf --dry-run
sudo bin/bdtools install <tool> --server --site-conf sites/site.conf
BDTOOLS_TOOLSDIR=$TOOLS_ROOT bin/bdtools doctor <tool>
```

To see what your deployment is actually running versus what is pinned:

```bash
BDTOOLS_TOOLSDIR=$TOOLS_ROOT bin/bdtools status
```

Set `BDTOOLS_TOOLSDIR` every time. Without it these commands report your personal
checkouts, and a badly out-of-date server install looks current.

### Updating a sandbox install (Path B)

Sandbox checkouts *are* bdtools-owned, so `bdtools update` manages them — the
refusal above applies only to server trees:

```bash
cd <your umbrella checkout>
git pull                     # the umbrella itself
bin/bdtools update all       # tool checkouts and their environments
bin/bdtools install --sandbox --dashboard --cluster <your-cluster-id>
```

**The last line is not optional.** The dashboard card is a copy, which is what
stops `bdtools update` from reverting your cluster id — and it is equally what
stops the card from updating itself. Skip it and you keep launching the previous
release's session script against a checkout that has moved on. Re-rendering also
drops any file the new release removed.

The per-tool cards have the opposite problem: they are symlinks into the
checkouts, so the force-checkout *does* reach them and discards the `cluster:`
edit. Re-apply the `sed` from
[The one edit you must make per card](#the-one-edit-you-must-make-per-card--after-the-install-not-before)
after every update.

---

## Troubleshooting

Every session writes an `output.log` you can read from the OOD session card. The
session script prints the checkout it resolved, the Python it chose, and the port
it bound — start there.

| Symptom | Cause | Fix |
|---|---|---|
| Session starts then exits immediately | No Python with `starlette`+`httpx`+`uvicorn` | Build a tool environment (Step 3) |
| Session goes straight to **Completed**; `output.log` says `cannot find the bioinformatic_diagnostic_tools checkout` and `This card was installed for <path>, which does not exist on this compute node` | The install is on the login node's own disk, not storage the compute nodes mount | [Moving an install the compute nodes cannot see](#moving-an-install-the-compute-nodes-cannot-see) |
| `ERROR: cannot find the bioinformatic_diagnostic_tools checkout` (without the line above) | Umbrella is not at `$TOOLS_ROOT/bioinformatic_diagnostic_tools` | Move it there, or fix `SHARED_REPO` in the card's `script.sh.erb` |
| Card missing from the app list | Not rendered into `$SYS_APPS_DIR` | Re-run Step 5; check `manifest.yml` exists in the destination |
| Job never submits | `cluster:` does not match a real cluster, or partition is blank/invalid | Fix `form.yml`; compare with `ls /etc/ood/config/clusters.d/`. Sandbox cards ship `CHANGE_ME` — see [The one edit you must make per card](#the-one-edit-you-must-make-per-card--after-the-install-not-before) |
| Environment build spins at 100% CPU for hours | mamba 2.x solver, or conda's classic solver | [Which solver you have](#which-solver-you-have) |
| Dashboard loads, a tool 404s | That tool's environment was not built | `bdtools doctor`; Steps 3b/3c are the usual culprits |
| Blank page, assets 404 | Frontend assets requested from an absolute root path | Run `bin/bdtools lint`, which fails on non-relative asset URLs |
| Run progress never updates | Proxy is buffering SSE | Ensure `text/event-stream` is streamed unbuffered |
| IGV/BAM panel will not load | HTTP `Range`/`206` not passed through | Allow range requests through the proxy |
| Tool reports a missing database | Data not staged, or path not visible on the compute node | [Reference databases](#reference-databases); confirm compute-node mounts |
| A database field is blank on first launch | No path declared, or the data is not at the expected subpath | Set `DB_ROOT` in `sites/site.conf`, or set it per user in the tool's Settings |
| A tool reports a path from some other site | An old `~/.config/<tool>/config.json` is being reused | Saved user settings win over site defaults; clear or correct that file |

### A tool opens for one user and not another

A site tool launches from **site state only**, in this order: the shared sibling
env (`$TOOLS_ROOT/vsnp3`, for vSNP), the tool's own `$TOOLS_ROOT/<tool>/env`, then
`<CONDA_BASE>/envs/<env>` with `CONDA_BASE` from `sites/site.conf` (rendered into
the card). An env counts only if `uvicorn` and `fastapi` are in its own
site-packages. Nothing per-user is consulted: not `~/.config/<tool>/sandbox.env`,
not `~/.local/share/bdtools`, not the conda that `conda init` puts on a user's
`PATH`, and not `~/.local` user site-packages. So every user gets the same tool,
or the same error. Before this rule, a site whose vSNP env was never built
opened vSNP from the installer's personal conda, for the installer only
(USDA, 2026-10-29).

To see what every user's session will run, from the umbrella checkout:

```bash
bin/bdtools launch-check
```

It prints one line per tool. `OK` lines name the env and where it came from. A
tool marked `personal install` was not recognised as a site tool; the umbrella
must sit at `$TOOLS_ROOT/bioinformatic_diagnostic_tools`. `FIX` lines say what to
build. It exits 1 if any site tool has no env. For the full plan of one tool:
`BDTOOLS_TOOLSDIR=$TOOLS_ROOT python3 bin/lib/tool_launch.py show vsnp_gui 0`. With none, the dashboard
card and `bdtools doctor` show the same message: every path checked and the
command that builds the env. If the env it mentions finding through your own
account is meant to be the site's, declare its base for everyone with
`CONDA_BASE=<base>` in `sites/site.conf`, then re-render the card (Step 5).

#### The env is found, but some of its files are unreadable to other users

The env can be the right one and still not open for everyone. On the Ames HPC
(2026-11-04), vSNP opened for the admin who had run the vsnp3 3.36 → 3.37
package update, and for everyone else it died at startup with:

```
ImportError: libssl.so.3: cannot open shared object file: No such file or directory
```

The file was there. The update had run through a conda whose package cache was
in that admin's home directory. `/home` and `/project` are separate NFS
exports, so conda copied each new file into the shared env instead of linking
it, and the copy kept the file's NFSv4 ACL. Every file the update installed
granted the admin's home-directory group, where the rest of the env grants the
cluster's users. Some facts that make this hard to spot:

- `ls -l` shows the same `-rwx------+` on good and bad files, and plain
  `getfacl` shows no entries. On NFSv4 the access is in `nfs4_getfacl`.
- The loader reports a library it may not read as **"No such file"**, because
  the last place it searched had none.
- The same import can pass on a login node that has its own system copy of the
  library. A login-node check proves nothing about the compute nodes.

To check and repair, run this from the umbrella checkout, as the files' owner or
an administrator:

```bash
bin/bdtools access vsnp_gui
bin/bdtools access vsnp_gui --fix --dry-run
bin/bdtools access vsnp_gui --fix
```

Without a tool name it checks every tool, and the site's shared conda
(`CONDA_BASE` in `sites/site.conf`). `bin/bdtools access conda` checks the
shared conda alone. When the site declares none, it checks the conda that built
each tool's env, which is the one a package update falls back to. Every package update runs that conda, so an account that
cannot run it cannot update anything, even though every tool still starts. On
the Ames HPC (2026-12-15) the IRMA and AMRFinderPlus updates ended `conda ended
with exit code 126` on every try. An update that meets this now says
`this account may not run conda` and gives both commands.

The env's top directory defines who
the env is shared with. `access` lists every file those principals cannot read,
grouped by what the file grants instead and who owns it. `--fix` gives each one
the exact ACL that the other files of its kind (directory, executable, other
file) carry. On a filesystem without ACLs it adds the missing group/other bits
instead. vSNP's reference list (`dependencies/reference_options_paths.txt` in the
vsnp3 env) is checked like any other file: every vSNP user has to be able to
read it and update it. Symlinks are not changed. A symlink that leads out of the
tree to something the env's users cannot reach is listed as a note.
`launch-check` now prints `FIX` for such a tool instead of `OK`.

Every conda transaction bdtools runs now ends with the same check. Whatever the
transaction wrote that the env's readers cannot read is repaired on the spot. A
package update that cannot repair it fails with the command to run, rather
than ending "Done".

### Moving an install the compute nodes cannot see

If the suite was built where only the login node can see it, here is what can be
moved and what has to be rebuilt:

| What | Under | Move or rebuild |
|---|---|---|
| Reference databases | `DATABASES_ROOT` | **Move.** Plain files: `rsync -a` them to the new root. |
| Umbrella and tool checkouts | `TOOLS_ROOT/<repo>` | **Move or re-clone.** A git checkout does not depend on its path. |
| Tool environments | `TOOLS_ROOT/<tool>/env`, `TOOLS_ROOT/vsnp3` | **Rebuild.** conda writes absolute paths into scripts and libraries, so a moved env fails in ways that look unrelated. |
| conda base, if it was under the old root | `CONDA_BASE` | **Reinstall** miniforge at the new path before rebuilding. A copied one still names its old python on the first line of `bin/conda`. bdtools starts such a conda through the copy's own python, so package updates work until it is reinstalled; typed by hand it fails with `bad interpreter` wherever the old path is missing. |
| The card | `$SYS_APPS_DIR/bdtools_dashboard` | **Re-render.** The installer writes `TOOLS_ROOT` into its session script, so it still points at the old path until Step 5 runs again. |

In order:

1. Choose and check the new root from a compute node
   ([Step 0](#step-0--choose-a-path-the-compute-nodes-can-see)).
2. Set `SITE_ROOT` (and `CONDA_BASE`, `DATABASES_ROOT` if set on their own) in
   `sites/site.conf`, then re-run Step 2's `source` block in your shell.
3. Put the umbrella at `$TOOLS_ROOT/bioinformatic_diagnostic_tools` (Step 1) and
   run everything below from there.
4. Rebuild the environments: Step 3, all of 3a–3d, with `--dry-run` first.
5. Move the databases to the new `DATABASES_ROOT` (Step 4).
6. Re-render the card (Step 5), then verify (Step 7).
7. Delete the old tree only after a session works.

### Non-Slurm sites

`submit.yml.erb` emits Slurm flags (`--nodes`, `--cpus-per-task`, `--mem`,
`--partition`, `--account`). For another scheduler, replace the `native:` list
with your adapter's equivalent; nothing else in the card is scheduler-specific.
The `batch_connect` `basic` template and the single proxied port work the same way
under any adapter.

---

## Known limitations — please read before scheduling the work

We would rather you hear these from us than discover them.

- **The Slurm submission path has now been run at one site.** In August 2026 the
  dashboard card was launched per-user (Path B) at an institutional Slurm site
  running OOD 4, and the templates were corrected against real behaviour there: the ERB
  binding exposes form attributes as bare locals (no `context`), sbatch args
  render only when a partition is given, and `before.sh` mints the session token
  itself. The reference deployment still runs OOD 3.1.16 with the
  **`linux_host`** adapter (no scheduler), so a new Slurm site should still
  treat its first launch as a verification step — but expect it to verify, not
  to need surgery. Rehearsing with Path B remains the cheap way to prove it.

  Everything short of handing the job to a scheduler *is* checked automatically,
  and you can run that check yourself before you install anything:

  ```bash
  bin/bdtools lint
  ```

  For every card it confirms the YAML parses, each `form:` field has an
  `attributes:` definition, the ERB renders under real ERB, the rendered
  submission carries the `batch_connect` keys OOD requires with **no scheduler
  flag that rendered to an empty value**, and the shell templates pass
  `bash -n`. That covers the mistakes an unrun template usually hides. What it
  cannot tell you is whether your partition names, account string and node limits
  are right for your cluster — that is what the first real launch is for.
- **For databases, per-user settings outrank site defaults.** Every tool keeps its
  preferences in `~/.config/<tool>/config.json`, and a saved **database** path wins
  over what the site declares. That is what you want day to day, but it means a user
  who ran an earlier build keeps whatever paths they had — if someone reports a
  stale path, look there first. Two documented exceptions run the other way:
  `amr_plus_gui` and `vsnp_gui` take the **shared-projects** root from the
  deployment in preference to a saved value (an empty value deliberately disables
  the shared area, which is how a laptop switches off a server-only path), and a
  *local* `bdtools install` repoints vSNP's derived reference paths. Neither applies
  to a server deployment's database configuration.
- **Two tools are labelled "under active development"** in `tools.yml`: `mhc_gui`
  (DRB3 typing is production-ready, Class I calls are provisional; not validated
  for diagnostic use) and `ncbi_submit_gui` (review generated submission files
  before sending them to NCBI). Their dashboard cards carried a notice saying so
  until 2026-09-02, when the lab retired it; `CAVEAT` in
  `bin/lib/suite_common.py` is where such a notice is declared should a site want
  one back. If you would rather not offer a tool at all, the dashboard lists
  exactly what is in `tools.yml`
  — remove that tool's entry, or point the card at a trimmed copy of the manifest
  by exporting `BDTOOLS_MANIFEST=/path/to/site-tools.yml` in
  `template/script.sh.erb`. The second option leaves the repository untouched,
  which keeps future updates clean.
- **kSNP4 is a vendored 545 MB SourceForge package**, not a conda package, and
  x86_64 only. It unpacks group-unreadable, so a shared install needs
  `chmod -R a+rX` over `ksnp_gui/vendor/`. There is no build for ARM Linux.
- **`bdtools doctor` is not fully deployment-aware.** For vSNP it can report
  missing modules or references based on per-user paths even when the shared
  install is correct. Treat a doctor failure as a prompt to check the specific
  path it names, not as proof the deployment is broken.

---

## Reference

- [OOD_DASHBOARD.md](OOD_DASHBOARD.md) — the dashboard's design and auth model
- [SYSADMIN.md](SYSADMIN.md) — installer phases and per-tool card mechanics
- [OOD_ADMIN_HANDOFF.md](OOD_ADMIN_HANDOFF.md) — one-page summary for a planning meeting
- [../ansible/](../ansible/) — an `osc.ood`-style role, if you manage OOD with Ansible
Open OnDemand documentation (the `latest` links track current OOD; this suite is
verified against 3.1.16, so expect minor wording differences):

- [Interactive Apps](https://osc.github.io/ood-documentation/latest/how-tos/app-development/interactive.html)
  — the `batch_connect` app role this suite uses (`form.yml`, `submit.yml.erb`,
  `template/`)
- [Enabling App Development](https://osc.github.io/ood-documentation/latest/how-tos/app-development/enabling-development-mode.html)
  — the per-user gateway symlink that turns on the Develop menu (Path B)
- [App Development overview](https://osc.github.io/ood-documentation/latest/how-tos/app-development.html)
- [Passenger app tutorial](https://osc.github.io/ood-documentation/latest/tutorials/tutorials-passenger-apps.html)
  — a *different* app role, included here only because it is often circulated by
  mistake for this kind of app; see
  [Which kind of OOD app this is](#which-kind-of-ood-app-this-is)
