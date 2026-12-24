# 🎓 Training — a hands-on walkthrough of the Kapur Lab diagnostic tools

<!-- html-copy-note:start -->
> 📄 **Want a copy you can hand to someone?** [`TRAINING.html`](https://kapurlab.github.io/bioinformatic_diagnostic_tools/TRAINING.html) is this same guide as a
> **standalone HTML file** — one self-contained document, no network and nothing to install. The link
> opens it in your browser: share the link, or save the page from your browser to keep a copy.
> Regenerate it after editing this guide with `docs/build_training_html.py`.
<!-- html-copy-note:end -->

This guide teaches you to run every tool in the suite from start to finish, using
**real, public sequencing data** that you can copy and paste straight into each
tool. No prior command-line experience is assumed — everything happens in the
web dashboard.

Work through it top to bottom the first time. After that, each **module** stands
on its own, so you can jump to the tool you need.

📊 **Slides:** [vSNP3 — the whole process](https://kapurlab.github.io/bioinformatic_diagnostic_tools/vsnp3_orientation_slides.html) covers Modules 4–5 at a glance.
For hands-on practice in the vSNP3 GUI, [vSNP3 GUI training: find where two outbreaks came from](https://kapurlab.github.io/bioinformatic_diagnostic_tools/vsnp3_gui_training.html)
is a step-by-step guide (an SOP), from the first install to reading the tree.
For foot-and-mouth disease virus, [vSNP3 GUI training, FMDV mode: type four samples and place them](https://kapurlab.github.io/bioinformatic_diagnostic_tools/vsnp3_gui_fmdv_training.html)
is the same kind of guide for Module 9.

**What you will learn**

| Module | Tool | You will… | Data used |
|---|---|---|---|
| 1 | **IRMA** | Assemble influenza genomes from raw reads and read the QC report | Influenza A reads |
| 2 | **GenoFLU** | Genotype an assembled H5 influenza genome (clade 2.3.4.4b) | IRMA output from Module 1 |
| 3 | **Kraken ID-Parse** | See what is really in a sample, then extract one taxon's reads | TB reads, clean and contaminated |
| 4 | **vSNP3 (intro)** | Learn the two-step SNP workflow on *M. tuberculosis*/*M. bovis* | TB reads |
| 5 | **vSNP3 (phylogeny)** | Build a SNP tree across the whole *M. tuberculosis* complex | MTBC lineage panel |
| 6 | **AMRFinderPlus** | Find antimicrobial-resistance genes in a bacterial isolate | *Pasteurella*, *E. coli* reads |
| 7 | **MLST** | Assign a sequence type (ST) to an isolate | *Pasteurella* reads |
| 8 | **kSNP** | Build a reference-free SNP tree from finished genomes | MTBC genome accessions |
| 9 | **vSNP3 (FMDV mode)** | Type foot-and-mouth disease virus samples, place them on a VP1 tree, compare them genome-wide | FMDV reads (nanopore and Illumina) and GenBank genomes |

> ⏱ **Time:** Modules 1, 3, 6, 7, 8 take ~10–30 min each — plus another hour if
> you run Module 3's optional BLAST part. vSNP3 (Modules 4–5) takes longer
> because it aligns every read — budget an hour, most of it unattended while the
> job runs.

---

## Part A — Before you begin (read once)

### A.1 Open the dashboard

Everything starts from the dashboard — a home page listing your installed tools.

- **Desktop launcher (if one was made for you):** double-click
  **Kapur Lab Dashboard** — on your Desktop (macOS) or in your applications menu
  (Linux/WSL). No terminal window appears; your browser just opens. If you don't
  have it yet, run `bin/bdtools make-launcher` once, **or**
- **macOS:** double-click **`Open Dashboard.command`** in the
  `bioinformatic_diagnostic_tools` folder, **or**
- **Any system (Terminal):**
  ```bash
  cd <path to repo>/bioinformatic_diagnostic_tools
  bin/bdtools dashboard
  ```

Your browser opens to **http://127.0.0.1:8080/**. Each tool is a card — click
**Launch** and the tool opens in a new tab. **Leave the small dashboard window
open while you work.**

> On an Open OnDemand cluster there is no local dashboard — your tools appear as
> cards in your institution's OOD portal instead. The in-tool steps below are
> identical.

### A.2 Three tools need reference databases first

Most tools are ready to go. Three need a one-time database download:

| Tool | Needs | Set up with |
|---|---|---|
| **Kraken ID-Parse** (Module 3) | **Kraken2 DB** *(required)* | `bin/bdtools setup-databases kraken` |
| **Kraken ID-Parse** (Module 3) | BLAST DB *(only for the full BLAST mode — optional)* | `bin/bdtools setup-databases blast` |
| **vSNP3** (Modules 4–5) | vSNP3 reference set | `bin/bdtools setup-databases vsnp-refs vsnp-deps` |
| **AMRFinderPlus** (Module 6) | **AMRFinderPlus database** *(required — the conda package ships the program only)* | `bin/bdtools setup-databases amrfinder` |
| **AMRFinderPlus** (Module 6) | Kraken2 DB *(only for automatic organism detection — optional)* | `bin/bdtools setup-databases kraken` |
| **vSNP3, FMDV mode** (Module 9) | **FMDV reference library** *(required for Module 9 only; built on your machine in about five minutes)* | `bin/bdtools setup-databases fmdv` |

Run those before the relevant module. The Kraken2 DB is shared: set it up once
and both Kraken ID-Parse and AMRFinderPlus use it. If you skip it, AMRFinderPlus
still works — you just pick the organism by hand — but Kraken ID-Parse cannot run
at all without it. The **AMRFinderPlus database is not optional** either: without
it the run finishes, writes a report, and contains no AMR calls (`amrfinder`
exits 1 with `No valid AMRFinder database is found`). If a tool card shows a
**"needs setup"** badge, that's what it's telling you, and `bin/bdtools doctor
amr_plus_gui` names which database is missing.

> Check anything at any time with `bin/bdtools doctor` — it lists each tool, what
> it needs, and the exact command to fix a gap.

### A.3 How every tool works — the shared layout

**All the tools share the same screen layout.** Learn it once here and every
module will feel familiar. From top to bottom you'll see:

1. **Settings** *(collapsible)* — database paths and where your projects are
   saved. Defaults are fine; you rarely touch this.
2. **Projects & Samples** — on the **left**, create and open a *project* (a named
   folder that holds your data and results). Expand a project to see its samples,
   each with a **checkbox**.
3. **Inputs** — on the **right**, this is how you get data *into* a project.
   Every tool offers the same four ways:
   - **Choose Files** / drag-and-drop — upload files from your computer.
   - **Link** — point at a folder already on the server (no copying).
   - **SRA Download** — **paste accession numbers (SRR/ERR/DRR) and the tool
     downloads the reads for you.** ← the reads-based tools use this. When it
     finishes, a per-sample status list shows which accessions downloaded and
     which failed, so a partial batch is obvious.
   - **Download genome FASTA by accession** *(kSNP, MLST, GenoFLU)* — paste
     GenBank/RefSeq genome accessions (e.g. `NC_000962`) or assembly accessions
     (`GCA_`/`GCF_`); the tool fetches assembled FASTA. GenoFLU also accepts a
     **BioSample** (e.g. `SAMN60641678`) and pulls that isolate's 8 influenza
     segments as one genome. (GenoFLU uses this instead of an SRA read download,
     since it genotypes assembled genomes.)
4. **Run …** — pick your options and click **▶ Run selected (N)**, where N is the
   number of samples you checked.
5. **Pipeline Log** *(collapsible)* — live output while the job runs. It ends with
   `[DONE]`.
6. **Results** — tables, trees, reports, and download links appear here when the
   run finishes. Click a sample to load its results.

**The universal recipe** — every module below is a variation of these five steps:

> **① Create a project → ② paste accessions into SRA Download → ③ check the
> samples → ④ Run selected → ⑤ read the Results.**

> **vSNP3 is laid out a little differently** (Modules 4, 5 and 9). Its Inputs pane
> has four tabs, and reads come in on the **SRA** tab. You do not tick samples:
> in **Step 1**, click **Grab ready-to-run samples**, then **Run**, and every
> sample not yet Complete is aligned. Step 2 has its own **Build comparison
> set** and **Run**. Its log pane is called **Live Logs**.

### A.4 A note on the data in this guide

Every accession below is a **public** record from NCBI's Sequence Read Archive
(SRA) or GenBank. The tools download them for you — you never handle files by
hand. The very first download of a sample can take a few minutes depending on its
size and your connection; downloads are cached, so re-running is instant.

**How the data tables work.** Each dataset is shown as a **two-column,
tab-delimited table** — an `Accession` column and a label. Two ways to use it:

- **Into Excel:** select the whole block (including the header row) and paste it
  into a worksheet — the tab between the columns drops each value into its own
  cell, so you get a tidy accession + label spreadsheet.
- **Into a tool:** paste just the **`Accession`** column into the tool's **SRA
  Download** box (or, for kSNP, its accession box). The label column is only there
  for your reference — leave it out when loading a tool.

---

## Module 1 — IRMA: assemble an influenza genome

**What it does.** IRMA (the CDC's Iterative Refinement Meta-Assembler) takes raw
influenza sequencing reads and reconstructs the eight genome segments, reports
per-segment coverage and quality, predicts the subtype (e.g. H5N1), and can build
submission-ready FASTA headers.

**Input.** Raw reads (FASTQ) — exactly what SRA gives you.

### The data

```
Accession	Organism
SRR36749644	Influenza A virus
SRR36749648	Influenza A virus
SRR36749650	Influenza A virus
SRR36749472	Influenza A virus
SRR37580742	Influenza A virus
```

*Influenza A virus (IAV) whole-genome sequencing runs. We'll use the same set for
GenoFLU in Module 2.*

### Steps

1. On the dashboard, **Launch** **IRMA**.
2. In **Projects & Samples** (left), type a project name — e.g. `IAV_training` —
   and click **Create**.
3. In **Inputs** (right), make sure `IAV_training` is selected in the dropdown.
4. Find the **SRA Download** box, **paste the five accessions above** (one per
   line), and click **Download**. Watch the **Pipeline Log** — each run appears in
   the project when it finishes downloading.
5. *(Optional)* Open **Sample Metadata** to build submission-ready FASTA headers.
   Every field is optional and each shows an example: **host** (e.g. `chicken`),
   **state** (`California`), **collection_year** (`2023`), **subtype** (`H5N1`).
   The tool builds each defline as `A/host/state/sample/year(subtype)`; anything
   you leave blank becomes `unknown_host`, `unknown_subtype`, etc. (Note the
   field is **subtype** — e.g. `H5N1` — not "strain"; `H5N1` is a subtype.) The
   result is an NCBI-submission-style header per segment, for example:

   ```
   >Seq1 [organism=Influenza A virus](A/chicken/California/24-000127-003-original/2023(H5N1)) segment 1, polymerase PB2 (PB2) gene, complete cds.
   >Seq4 [organism=Influenza A virus](A/chicken/California/24-000127-003-original/2023(H5N1)) segment 4, hemagglutinin (HA) gene, complete cds.
   ```

   This is only needed if you plan to submit sequences to NCBI; skip it for
   training.
6. In **Projects & Samples**, expand the project and **check the box** next to each
   sample you want to run — or use the project's **Select all** checkbox to check
   every sample at once.
7. In the **Run IRMA** section:
   - **IRMA module:** leave on **`FLU`** (it's `CoV` for SARS-CoV-2).
   - **Run GenoFLU genotyping:** ✅ **tick this on.** IRMA will assemble *and*
     genotype in one pass — a preview of Module 2.
8. Click **▶ Run selected (5)**. Assembly takes several minutes per sample; they
   run one after another.
9. When the log shows `[DONE]`, click a sample name to open its **Results**.

### How to read the output

- **Subtype banner** — e.g. **`H5N1`**. This is IRMA's call from the HA and NA
  segments.
- **Per-segment table** — one row per influenza segment (PB2, PB1, PA, HA, NP, NA,
  M, NS). The columns that matter:
  - **Coverage %** — how much of the segment was reconstructed. You want this
    high (near 100%).
  - **Read depth** — average reads stacked at each position. Higher = more
    confident. Thin coverage (low depth) means a shaky consensus.
  - **Verdict** — **PASS** (assembled well), **REVIEW** (present but unusual), or
    **FAIL** (missing/too low). A complete influenza genome is **8/8 segments
    PASS**.
- **Report (PDF)** — a shareable lab report: QC of the input reads, the
  per-segment table, and — appended at the end — a **per-segment coverage plot
  for every segment** (all 8 IRMA coverage reports rolled into the one PDF).
- **Result files** — the Results list labels each file so you know what you're
  opening: **IRMA assembly & QC statistics (Excel workbook)** vs. the two GenoFLU
  genotype files, which are now distinguished as **Excel workbook** and
  **tab-delimited text**.
- **Submission FASTA** — the consensus sequences, one per segment.
- **GenoFLU genotype** (because you ticked it on) — the clade/genotype call; we
  interpret this in the next module.

> 💡 **Seeing what ran.** After a run, the **Current run** pane (right) lists the
> samples that ran with a **search box** and a **date filter** (Today / Last 7d /
> Last 30d). Click a sample there to open its results — you don't have to go back
> to Projects to find them.

> 🔎 **Teaching point.** If a sample has, say, 7/8 segments PASS and NA at 60%
> coverage, that's a *partial* genome — usable for subtyping but not for a
> confident whole-genome genotype. The verdict column tells you at a glance.

---

## Module 2 — GenoFLU: genotype an H5 influenza genome

**What it does.** GenoFLU (USDA) assigns a **genotype** to a North-American H5
influenza genome — it BLASTs each of the eight segments against curated
references and reports the clade/subclade (e.g. **`2.3.4.4b`**) plus a per-segment
lineage breakdown. It's how you tell whether a genome is the "cattle" H5N1
genotype **B3.13** vs. another constellation.

**Input.** An **assembled** genome (FASTA) — *not* raw reads. GenoFLU genotypes;
it does not assemble. So you must assemble first (Module 1).

### Two ways to run it

**The easy way (already done):** you ticked **Run GenoFLU genotyping** in Module 1,
so IRMA already produced a genotype for each sample. Open a sample's IRMA Results
and read the **GenoFLU genotype** section. For most work, this is all you need.

**The standalone way (this module):** run the dedicated GenoFLU tool on the FASTA
that IRMA produced. This is the pattern you'd use for genomes assembled elsewhere.

### Steps

1. **Launch** **GenoFLU** from the dashboard.
2. Open the **same project you assembled in Module 1** (e.g. `IAV_training`), or
   create a new one. GenoFLU now **lists the genomes IRMA assembled in that
   project automatically** — each sample's submission/assembly FASTA appears as a
   ready-to-run sample (no copying or uploading needed).
3. Need a genome that wasn't assembled here? Use **Download genome FASTA by
   accession** (GenoFLU's Inputs pane — this replaces the old SRA read download,
   since GenoFLU genotypes *assembled* genomes):
   - paste GenBank/RefSeq nucleotide accessions or a `GCA_`/`GCF_` assembly, **or**
   - paste a **BioSample** (e.g. `SAMN60641678`) or sample name — GenoFLU pulls
     that isolate's **8 influenza segments** and saves them as one multi-FASTA
     genome ready to genotype. You can also still **Choose Files** / **Link** an
     assembly from elsewhere.
4. Leave **Percent-identity threshold** at its default (**98%**, the USDA
   surveillance standard).
5. Check the sample and click **▶ Run selected (1)**.
6. Open **Results**.

### How to read the output

- **Genotype banner** — the headline call, e.g. **`B3.13`** or a clade like
  **`2.3.4.4b`**. A **green** badge means all 8 segments were confidently
  assigned; **amber** means the genome was incomplete, so the call is provisional.
- **Per-segment table** — for each segment: the assigned **lineage**, the
  **% identity** to the best reference, and mismatches. Reading down this column
  tells you if the genome is a "clean" constellation or a **reassortant** (segments
  from different lineages).
- **Report (PDF)** — the same information in a lab-report format.

> 🔎 **Teaching point.** The genotype is the *combination* of all eight segment
> lineages. That's why an incomplete assembly (amber badge) can't be given a firm
> genotype — a missing segment could change the constellation. Always check the
> IRMA verdict (8/8 PASS) before trusting a genotype.

---

## Module 3 — Kraken ID-Parse: what is actually in this sample?

**What it does.** Kraken2 labels **every read** with a taxon by matching its
k-mers against a database of known genomes. This tool wraps that in the three
jobs a diagnostic lab actually has:

1. **Identify** — classify the reads and draw an interactive **Krona** chart of
   everything found. It answers *"what is in this tube?"* without you having to
   assume the answer first.
2. **Parse** — extract only the reads belonging to a **target taxon** (and
   everything below it in the taxonomy) and leave them as clean `FASTQ.gz`. That
   is a **decontaminated sample** you can re-run through vSNP3, IRMA, or anything
   else in the suite.
3. **Identify by BLAST** — assemble those parsed reads, BLAST the contigs for a
   species-level call, and build coverage charts against the best-matching
   reference genomes.

**Input.** Paired FASTQ reads — upload, **Link**, or **SRA Download**, exactly as
in Part A.3. (This tool's SRA box also accepts **SRX / SRS / PRJNA** accessions
and expands them to their runs.)

**Why it comes before vSNP3.** Every reference-based tool assumes it already knows
what the organism is. When mapping is poor, or a submitter's label looks wrong,
this is the tool that tells you what you actually sequenced — and hands back
cleaned reads so the run can go ahead. Module 4 uses it exactly that way.

### Before you begin — databases

| Mode you want to run | Needs | Set up with |
|---|---|---|
| Kraken + Krona only, and Kraken + parse | **Kraken2 database** *(required)* | `bin/bdtools setup-databases kraken` |
| Kraken + parse + BLAST | also a **BLAST database** | `bin/bdtools setup-databases blast` |

`setup-databases kraken` downloads **`k2_standard_08gb`** (~8 GB) and points the
tool at it for you. `setup-databases blast` stages NCBI's
**`ref_prok_rep_genomes`** (representative *prokaryote* genomes, tens of GB) —
only needed for the full BLAST mode, so skip it for now if you're just screening.
Check either at any time with `bin/bdtools doctor kraken_id_parse_gui`.

### Choosing and adding a Kraken2 database

**Kraken can only report what is in its database.** Anything not represented comes
back as *unclassified* — or, worse, as the nearest relative that *is* in there. So
the database is a scientific choice, not an install detail. Prebuilt indexes are
published at **<https://benlangmead.github.io/aws-indexes/k2>** (that page lists
each index's current size and build date):

| Index family | Contains | Pick it when… |
|---|---|---|
| **Viral** | viruses only (< 1 GB) | you only care about viral content and want it fast |
| **Standard-8 / Standard-16** *(the suite's default is Standard-8)* | the Standard content, capped to fit 8 or 16 GB | you're on a laptop or a modest VM |
| **Standard** | archaea, bacteria, viral, plasmid, **human**, UniVec_Core (tens of GB) | you have the RAM and want the uncapped index |
| **PlusPF / PlusPFP** | Standard **+ protozoa + fungi** (PFP adds plants) | your targets include protozoa or fungi — e.g. the **Apicomplexa** taxon in the dropdown |
| **core_nt** | very broad nucleotide collection (hundreds of GB) | a server-class machine, and you need maximum breadth |

> 🧠 **RAM is the real constraint.** Kraken2 loads its index into memory, so plan
> on needing **about as much RAM as the index is big**. That is why the capped
> Standard-8 build is the suite's default — it runs on a laptop.

> ⚠️ **Two consequences worth knowing before you read your first chart.**
> **(1)** The Standard family has **no protozoa and no fungi** — a *Theileria* or
> *Aspergillus* sample screened against Standard-8 looks mostly unclassified.
> Use **PlusPF** for those. **(2)** It contains **human but no livestock
> genomes**, so **bovine host reads mostly land in "unclassified"** rather than
> being named. A large unclassified fraction in a veterinary sample is usually
> host DNA, not a failed run.

**To add another index**, download and unpack it (its folder must contain
`hash.k2d`, `opts.k2d` and `taxo.k2d` — Kraken2 reads all three), then either:

- **in Kraken ID-Parse** — **Settings → Kraken2 databases**: click **Browse…**
  and choose the folder, or paste its path and click **Add**. To make it the one
  new runs use, click **Use** beside it, then **Save & Refresh**; or
- **in vSNP** — in the **Run Kraken ID Parse** window, **Manage…** beside
  **Kraken2 database** opens the same list, with the same **Browse…** and
  **Add**; or
- **from the umbrella repo** —
  ```bash
  python3 bin/lib/db_config.py kraken --kraken-db /path/to/kraken2/k2_pluspf
  ```

A database added in either tool appears in both, so switching index for a single
run is one click in the **Kraken2 DB path** dropdown (Kraken ID-Parse) or the
**Kraken2 database** dropdown (vSNP). A folder that is not a Kraken2 database, or
that your account cannot open, is refused with the reason.

**On a shared server, look at the list first.** Databases under **Shared with
everyone here** are kept by your site's admin: there is nothing to add, and the
first one your account can open is already selected. One marked **cannot open** is
closed to your account; under the dropdown, **How to open it** names the owner and
the command to send them. An admin adding a database leaves **Share it with
everyone here** ticked to put it on that list.

### The three run modes — the concept to learn here

You pick one **Run mode** card before every run. They are cumulative: each does
everything the one above it does, and more.

| Run mode | Needs | Leaves you with | Roughly |
|---|---|---|---|
| **Kraken + Krona only** | Kraken2 DB | Krona chart, the top-taxon verdict and a short report. No target taxon needed. | a few min/sample |
| **Kraken + parse reads** | + a **target taxon** | the target's reads as `FASTQ.gz`, a statistics workbook and a run report | a few min more |
| **Kraken + parse + BLAST** | + a **BLAST DB** | assembly, a BLAST species call, coverage charts, the full report | budget most of an hour |

### The data

```
Accession	Why this one
SRR28623786	M. tuberculosis complex isolate — the sample the suite validates this tool against
SRR1173725	One of the poor-mapping TB samples from Module 4 — here you see what else is in it
```

*Two samples of the same declared organism: one clean, one that vSNP3 struggles
with. Reading them side by side is the whole point of this module.*

### Part 1 — Identify: what is in the tube?

1. *(First-time only)* `bin/bdtools setup-databases kraken`.
2. **Launch** **Kraken ID-Parse** from the dashboard — its card reads **Kraken ID
   / Parse**. Create a project — e.g. `kraken_training`. (Projects are shared with
   vSNP3, so this one will be visible there too.)
3. **Inputs → SRA Download** → paste both accessions → **Download**.
4. Expand the project and **check** both samples.
5. In **Configure & Run**, choose the **Kraken + Krona only** mode card. Leave
   **Target name** alone — this mode doesn't use it.
6. Confirm **Kraken2 DB path** is filled in (it is, if `setup-databases` ran).
7. Click **▶ Run selected (2)**.

### How to read the identification

The **Results** table gives you the verdict per sample:

| Column | What it tells you |
|---|---|
| **Mode** | Which run mode produced the row: Krona only, Parsed reads or Full ID. |
| **Kraken: most reads** | The species or species group (e.g. *M. tuberculosis complex*) holding the most reads, and its share. Below it, *then …*: the biggest call from a **different** lineage — *this is your contamination line.* |
| **Target reads** | Parse and BLAST modes: the share of reads extracted for the target name, the read count, and the target. |
| **Identification (BLAST)** | BLAST mode: the organism the assembly matched best, and its share of the assembled bases. |
| **QC** | pass / review / fail, with the reason behind the chip. |
| **Open** | **📊 Krona** — the interactive chart — and **📄 Report**, the run report (every mode). |
| **Files** | Expands to the run's output files — everything lands in `<project>/kraken/<sample>/`. |

**Open the 📊 Krona chart.** It is a zoomable ring: the centre holds all the
reads, and each ring outwards is one rank deeper (domain → phylum → … →
species). **Click a wedge to zoom into it**; click the centre, or the lineage
breadcrumb at the top, to come back out. Wedge size *is* the read proportion — a
contaminant is a wedge that has no business being there.

**What you should see:**

- **`SRR28623786`** — one dominant *Mycobacterium* wedge (~96% of reads). A clean
  isolate looks like this: one big wedge, a thin rim of noise.
- **`SRR1173725`** — a busier chart: the target is there, but it shares the
  space. What else shows up is the likely reason vSNP3 maps this one poorly, and
  the *then …* line under **Kraken: most reads** names the biggest of them.

**Open the 📄 Report** for either sample. Its first page is the answer: the most
abundant taxon (or, in BLAST mode, the identification), the key numbers, what is
in the sample, and a **Needs attention** box that lists anything to check before
using the result — or says *Nothing flagged*.

> 🔎 **Teaching point — read the complex, not the species.** For MTBC the
> *species* row is misleading: *M. tuberculosis*, *M. bovis*, *M. orygis* and the
> rest are near-identical, so Kraken splits reads across all of them and no single
> species looks dominant. The suite's own validation asserts the **genus**
> (~96% *Mycobacterium*) for exactly this reason. Zoom out one ring in Krona and
> judge at the **complex/genus** level; use vSNP3 or MLST when you need the member.

> 💡 **Unclassified is information too.** A high unclassified fraction is normal
> for veterinary samples (no livestock genomes in the Standard index) and for
> targets your index doesn't cover — see the database table above. It is not, by
> itself, a failed run.

### Part 2 — Parse: extract the target's reads

Now clean up `SRR1173725` so vSNP3 can use it.

1. Same project. Uncheck `SRR28623786` and leave **`SRR1173725`** checked, then
   choose the **Kraken + parse reads** mode card.
2. In **Target name**, select **`Mycobacterium tuberculosis complex`**. If the
   name you need isn't in the list, click **Manage…**: it lists the names Kraken
   reported in this project's runs — click one, then **Save** — or type a name
   (it must match the Kraken report **exactly**; the box says whether Kraken
   reported it). Saved names are yours: they live in
   `~/.config/kraken_id_parse_gui/target_names.yaml`, survive tool updates, show
   up in the vSNP GUI's Kraken dialog too, and can be removed from **Manage…**.
3. Click **▶ Run selected (1)**.

**What you get**, in `<project>/kraken/<sample>/`:

- **`<sample>_<taxon>_R1.fastq.gz` / `_R2.fastq.gz`** — the parsed reads: the
  target taxon **and its children**, everything else dropped. These are the
  deliverable of this mode.
- **Run statistics workbook** (`*_stats.xlsx`) and **Report HTML/PDF** — input read
  QC (read counts, % passing Q30, mean quality, average length), the taxon and
  **Taxon ID**, total input reads, **extracted reads** and the **extraction rate
  (%)**, plus the classification summary.
- **Bracken results workbook** — abundance re-estimation. *Linux and OOD only:*
  Bracken has no macOS build, so on a Mac the run prints a warning, skips it, and
  carries on.

The number to look at is the **extraction rate** — what fraction of the input
reads belonged to your target. A sample that is only partly target comes back as a
smaller but much cleaner FASTQ pair, which is exactly why its mapping improves on
the re-run.

> ⚠️ **If the taxon isn't found**, the run stops cleanly and says so: the workbook
> records `Extracted Reads: No Reads Found` and the sample is flagged in Results.
> Nine times out of ten the name doesn't match what Kraken reports — check the
> spelling against the Krona chart.

**Hand the parsed reads to vSNP3.** Both tools see the same project folder, so in
the vSNP GUI you can **Import → Step 1** the parsed reads and re-run alignment on
them. Module 4 does this from the other direction — launching this same parse from
a vSNP3 Step 1 Results row, without leaving vSNP.

### Part 3 — Identify by BLAST (optional; needs the BLAST database)

Use this when the read-level call is not enough — an unknown isolate, or a
species-level answer you want to see evidence for.

1. *(First-time only)* `bin/bdtools setup-databases blast`.
2. Check **`SRR28623786`**, choose the **Kraken + parse + BLAST** mode card, keep
   the target taxon, and confirm **BLAST DB path** points at
   `…/blast/ref_prok_rep_genomes`.
3. Click **▶ Run selected (1)** and expect it to take a while — it assembles,
   BLASTs, downloads the top reference sequences, and aligns your reads back to
   them.

Extra outputs in the **Files** cell:

| File | What it is |
|---|---|
| **BLAST summary** | Top hits for each contig — accession, % identity, bit score, organism. The species call and its evidence. |
| **De novo assembly FASTA** | The contigs assembled from the parsed reads. |
| **Reference-guided FASTA** | The consensus built by mapping the original reads back to the best-matching reference. |
| **Coverage & Variants (interactive)** | Coverage across each reference with variants marked — open this one first. |
| **Coverage graph PDF** | The same coverage, print-ready for a report. |
| **Report HTML / PDF** | Everything above in one document: read QC, extraction, assembly stats (contigs, longest contig, N50, mean coverage), the BLAST table and the coverage figures. |

**How to judge it:** a confident identification is a **high-identity BLAST hit
covered evenly across the reference**. Patchy coverage with a high identity
usually means only part of the organism is present (or too few reads); even
coverage at mediocre identity means the true organism isn't in the database and
you're seeing its nearest relative.

> ⚠️ **Match the BLAST database to the target.** `ref_prok_rep_genomes` holds
> *prokaryotes* — it can identify the MTBC sample above, but it cannot identify a
> virus. For viral targets stage a database that contains them (e.g. `core_nt`)
> and select it in **BLAST DB path**. The pipeline also carries taxon-specific
> logic for some targets — an **Orbivirus** run, for example, goes on to separate
> **bluetongue virus** from **epizootic hemorrhagic disease virus** and orders the
> coverage by segment.

> 🔎 **Teaching point — three tools, three kinds of answer.** Kraken answers
> *"what is in here?"* from reads, in minutes, across everything in its database.
> BLAST answers *"which species, and how good is the match?"* from an assembly.
> vSNP3 and kSNP answer *"how are these isolates related?"* — but only once you
> already know what they are. Screening first is what keeps the later answer
> honest.

---

## Module 4 — vSNP3: the two-step SNP workflow (introduction)

> 🖥 **Slides first?** [**vSNP3 — the whole process**](https://kapurlab.github.io/bioinformatic_diagnostic_tools/vsnp3_orientation_slides.html) is a twelve-slide
> walkthrough of everything in Modules 4 and 5: what the two steps do, how the reference-type database is
> organised, how defining SNPs split large sets into groups, and how a SNP call is validated in the reads.
> The link opens the slides in your browser. Hover the underlined phrases to see the matching bdtools
> screen, and use **Print / PDF** if you want a paper copy.

> 🧭 **Then practise in the GUI.** [**vSNP3 GUI training: find where two outbreaks came from**](https://kapurlab.github.io/bioinformatic_diagnostic_tools/vsnp3_gui_training.html)
> is a step-by-step guide (an SOP) for the vSNP3 GUI, written in short, plain sentences. It starts with the
> first install (macOS, Linux or Windows: a switch picks your computer), then shows how to start the tools
> again later, then runs 26 public *M. bovis* samples through Step 1 and Step 2. Every step shows what to
> click and what you should see, and the SRA numbers and sample names have Copy buttons. The places and
> outbreaks in it are made up for training. The link opens it in your browser.

**What it does.** vSNP3 (USDA) is the suite's high-resolution SNP tool for
bacteria and viruses. It answers *"how closely related are these isolates?"* —
the application is for outbreak surveillance. This example will use TB as
the practice organism.

**The two-step model — the single most important concept:**

- **Step 1 — one sample at a time.** Align a sample's reads to a reference genome
  and call its variants, producing a per-sample **VCF** file. Do this once per
  sample.
- **Step 2 — compare many samples.** Collect the Step 1 VCFs with zero coverage
  (`zc.vcf`), build a **SNP table** (who differs from whom, and where) and a
  **phylogenetic tree**. Using **defining SNPs**, samples are arranged into
  meaningful small groups to speed analysis time and provide detailed focus to
  the relevant samples.

The power of this split: you run Step 1 once, then re-run Step 2 as often as you
like — adding samples, changing thresholds — **without repeating the major
computation workload of alignment and SNP calling.**

### The data

```
Accession	Organism
SRR12882448	M. tuberculosis complex
SRR1173725	M. tuberculosis complex
SRR998630	M. tuberculosis complex
SRR7236232	M. tuberculosis complex
SRR6797355	M. tuberculosis complex
SRR10251192	M. tuberculosis complex
SRR10251191	M. tuberculosis complex
SRR10251185	M. tuberculosis complex
SRR10251193	M. tuberculosis complex
```

*A small TB / M. bovis complex set — enough to learn Step 1 → QC → Step 2.*

*SRR6797355 is a paired run that also carries a few reads without a mate. Both
archives serve those as a third, tiny file; vSNP3 leaves it out (Step 1 aligns
the pair), so the nine accessions give nine samples.*

### Step 1 — align and call variants

1. **First-time only:** set up the reference databases (Part A.2):
   ```bash
   bin/bdtools setup-databases vsnp-refs vsnp-deps
   ```
2. **Launch** **vSNP3**. If a yellow **Setup required** banner shows at the top,
   fill in the **vSNP3 path** and **Projects root** under **Settings** and click
   **Save & Refresh**. With no banner there is nothing to do: the setup check
   runs by itself.
3. In **Projects**, type the name `TB_intro`. In the list beside it
   (**-- reference (optional) --**), choose **`Mycobacterium_H37`**
   (*M. tuberculosis*); the other built-in TB reference is
   **`Mycobacterium_AF2122`** (*M. bovis*). Click **Create**, then click the new
   project to open it. The reference stays with the project: to use another one,
   make a new project.
   *Skipped the list?* Then choose the reference in **Step 1**, under
   **Reference**. The **Reference Editor** further up the page has a reference
   list too, but that one only picks which reference's spreadsheets to edit: it
   does not set the reference a run uses.
4. In **Inputs**, click the **SRA** tab. Paste the nine accessions above into the
   box and click **Download**. Under the button, vSNP3 shows how many are
   finished, which are downloading, and how much of each has arrived. When it
   says **Download complete: 9 of 9 downloaded**, the samples are listed under
   **Ready to run** (9).
5. In **Step 1**, click **Grab ready-to-run samples**. Each sample appears in
   the **Samples** list as *Not started*.
6. Click **Run**. Step 1 processes a few samples in parallel; use **Stop** to
   halt if needed. This is the slow part — reads are being aligned. If **Run** is
   grey, the project has no reference yet: a note under the button says where to
   choose it (step 3).

> ⏳ **A download that seems stuck.** Each accession has its own line while it
> downloads. A line that says **nothing new for N min** means the archive has
> stopped sending; vSNP3 restarts that transfer from where it stopped. If it
> stays quiet, press **Stop** and then **Download** again later: finished files
> are kept, and the rest carry on. If a yellow note says the computer
> **downloads from the European archive (ENA), the slow route**, ask whoever
> looks after bdtools there to run the command it shows, which turns on NCBI's
> faster route.

### Review quality before you go on

Look at **Step 1 Results**, to the right of Step 1. It fills in as samples
finish. This is a mandatory checkpoint. The **QC** column flags each sample
**PASS**, **REVIEW** or **FAIL** on two numbers (the rules are under **QC
criteria**):

| Metric | PASS | REVIEW | FAIL | Why it matters |
|---|---|---|---|---|
| **Avg Depth** | 30× or more | 10–30× | under 10× | Low depth = unreliable SNP calls. |
| **Mapping %** | 90% or more | 70–90% | under 70% | Low mapping = contamination or the wrong reference. |

Also look at these. They do not change the flag:

| Column | Healthy | Why it matters |
|---|---|---|
| **Zero Cov %** | under 5% | High = wrong reference or poor library. |
| **R1 Q20 / R2 Q20** | over 50% | Low = a poor-quality sequencing run. |
| **Quality SNPs** | typical for the organism | A spike often means the *wrong reference* or contamination. |

Tick **Exclude** (the first column) for any sample that fails. The tick saves
by itself, and Step 2 leaves those samples out. The Exclude box does not select
a sample for anything else.

### Low mapping? Decontaminate with Kraken, then re-run Step 1

In this dataset **`SRR1173725`** and **`SRR998630`** map poorly to the reference
(their QC flag is **REVIEW** or **FAIL**). Low mapping usually means
**contaminated reads** — host DNA or other bacteria mixed in with the target.
Rather than discard the samples, clean them and try again. This is
[Module 3](#module-3--kraken-id-parse-what-is-actually-in-this-sample)'s parse
step, launched from inside vSNP so you never leave Step 1 — run it there first
if you want to *see* what the contamination is before removing it. It needs
Kraken ID-Parse and a Kraken2 database (Part A.2); with no database to use, the
window asks for one, and you can add it there.

1. In **Step 1 Results**, find the sample's row. A sample flagged REVIEW or FAIL
   has a **Clean reads…** button beside its name. Click it. (For any other
   sample: click **Files** in its row, then **🧬 Kraken ID**.) A sample whose
   Step 1 run stopped with an error has a row too, marked **ERROR** with the
   reason beneath; its **Kraken ID…** button opens the same window on
   **Kraken + Krona only**, to see what is in the sample.
2. The **Run Kraken ID Parse** window opens with **Parse reads only (skip
   BLAST)** chosen. Set **Target name** to **Mycobacterium tuberculosis
   complex** — this keeps only the reads that classify to the complex and drops
   the contaminating ones. Click **▶ Run** and wait for **✓ Finished**. You can
   close the window while it runs.
3. There is nothing to import. The cleaned reads are added to the project as a
   new sample, listed under **Ready to run** with a name like
   `SRR1173725-Mycobacterium-tuberculosis-complex`.
4. In **Step 1**, click **Grab ready-to-run samples**, then **Run**. Only the
   new (cleaned) samples are aligned — samples already marked **Complete** are
   skipped, so this is quick. (Tick **Force re-run** only if you deliberately
   want to re-align everything.)
5. Re-check the QC for the cleaned samples — mapping should now be much higher.
   Tick **Exclude** for the original, uncleaned sample so Step 2 compares the
   clean one.

> **Which samples have been through Kraken?** Each shows **✓ Kraken** beside
> its name in Step 1 Results. Click it to open the row's **Files**: there is
> one **📊 Krona** button for each Kraken2 database the sample was run against,
> with the database's name on it. Run the same database again and its button
> opens the newest chart; the earlier charts stay in **Open Folder**. A chart
> from before vSNP recorded the database may be named by its date instead.

### Step 2 — build the SNP table and tree

1. Go to **Step 2**. On the **Compare this project** tab, leave box 1 (this
   project's own samples) ticked. The heading **N VCF files in vcf_database**
   below the boxes counts every VCF Step 1 has added. If you excluded samples
   in Step 1 Results, a second number beside it, **· M will be run**, says how
   many the next Run compares; the excluded ones are marked in the list.
   If you copied a VCF into the folder yourself, click **Refresh** beside the
   heading: it reads the folder again and names what is new.
2. Click **Run**. It first copies in anything missing (your Step 1 VCFs, any
   ticked reference database), checks that they all used the **same
   reference** (it refuses to mix references — that's correct behavior), then
   starts the comparison.
3. When it finishes, **Step 2 Results** shows the newest comparison (pick older
   ones from the **Comparison:** list). Click **▶** next to a group to see its
   files.

### How to read the output

- **`<group>_cascade1_table-<date>.xlsx` (the cascading SNP table)** — the
  go-to SNP table. Each row is a sample, each column a SNP position, and each
  cell shows the base that sample carries. It's called *cascading* because the
  positions and samples are ordered so shared SNPs line up into a staircase —
  samples that carry the same block of SNPs sit together, making related groups
  easy to read off at a glance. Samples that share the same pattern of SNPs are
  closely related. This is the table you'd put in a report.
  `<group>_sorted_table-<date>.xlsx` is the same table in the order of the tree.

> 🖱 **Try it.** Open the cascading table of the **`H37Rv-orygis`** group (the
> *M. orygis* group under `Mycobacterium_H37`), then click one of its SNP cells —
> the viewer shows the read **alignment at that position**, so you can confirm
> the call directly in the reads.
- **`<group>_<date>.tre` (phylogenetic tree)** — click **View tree** to open it
  in the built-in viewer (or open the file in FigTree). **Branch length ≈ number
  of SNPs.** Isolates on a tight cluster (a handful of SNPs apart) are plausibly
  linked; isolates far apart are not.
- **`vSNP_step2_summary-<date>.html`** — an interactive summary tying it
  together, in the comparison's folder.
- **IUPAC codes in the table** — a pure base (`A/C/G/T`) is a clean call. A letter
  like **`R`, `Y`, `M`, `K`, `S`, `W`** means a *mixed* position (two bases at
  once) — a red flag for contamination or co-infection. A **`-`** means no
  coverage there.

> 🔎 **Teaching point.** "How many SNPs apart is a real outbreak link?" depends on
> the organism, but for TB, isolates within ~5–12 SNPs are often considered
> potentially linked. The tree and the SNP table are two views of the same
> answer — always look at both.

---

## Module 5 — vSNP3: a whole-complex phylogeny

Now scale up. This module builds a tree spanning the **entire *M. tuberculosis*
complex** — every human lineage plus the animal-adapted members (*M. bovis*,
*M. caprae*, *M. orygis*, *M. microti*, and more). It's the same Step 1 → Step 2
workflow as Module 4, just with a broader, labeled panel so you can *see* the
lineage structure in the tree.

### The data — MTBC representation panel

Paste any subset (or all) of these into **SRA Download**. Each is labeled with the
lineage/species it represents, so you can confirm the tree groups them correctly.

```
Accession	Lineage / species
ERR212113	Lineage 1
ERR270648	Lineage 1
ERR2704680	Lineage 1
SRR671797	Lineage 2
ERR2704702	Lineage 2
ERR234100	Lineage 2
ERR553373	Lineage 2
ERR221591	Lineage 3
SRR6797316	Lineage 3
SRR6964550	Lineage 3
ERR2704693	Lineage 3
ERR234198	Lineage 4
ERR270639	Lineage 4
SRR671750	Lineage 4
ERR2704709	Lineage 4
ERR234113	Lineage 5
ERR234680	Lineage 5
ERR2704812	Lineage 5
ERR2704686	Lineage 5
ERR234186	Lineage 6
ERR2383628	Lineage 6
ERR270805	Lineage 6
ERR2704681	Lineage 6
ERR1200604	Lineage 7
ERR181435	Lineage 7
ERR756345	Lineage 7
ERR2704711	Lineage 7
SRR10828835	Lineage 8
SRR1173725	Lineage 8
ERR181314	Lineage 9
ERR181315	Lineage 9
ERR4192384	Lineage 9
ERR2516384	Lineage 10
ERR2707158	Lineage 10
ERR212091	M. bovis
SRR5216728	M. bovis
SRR7983754	M. bovis
SRR1791695	M. bovis
ERR10430697	M. caprae
ERR10430698	M. caprae
ERR1462610	M. caprae
SRR7617662	M. caprae
ERR027295	M. microti
ERR553376	M. microti
ERR027297	M. microti
SRR3647357	M. microti
SRR3500411	M. mungi
ERR015582	M. orygis
ERR234682	M. orygis
SRR6797355	M. orygis
SRR5642711	M. orygis
SRR1239336	M. pinnipedii
SRR1239339	M. pinnipedii
SRR7693584	M. pinnipedii
ERR970409	M. suricattae
ERR970410	M. suricattae
ERR970412	M. suricattae
ERR266120	M. canettii
```

> 💡 **Start small.** This is a large panel — dozens of genomes, each aligned
> individually in Step 1, which is time-consuming. For a first pass, pick **~2
> samples per lineage** (say 12–16 total). Add the rest later and just re-run
> Step 2 — no re-alignment needed. That's the payoff of the two-step design.

### Steps

Identical to Module 4:

1. New project — e.g. `MTBC_phylogeny`. In the list beside the name, choose
   **one common reference** (e.g. **`Mycobacterium_H37`**) so the whole panel
   aligns to the same coordinates and Step 2 can compare them all in one tree.
2. **Inputs → SRA** tab → paste your chosen accessions → **Download**.
3. **Step 1**: **Grab ready-to-run samples** → **Run**.
4. **Step 1 Results**: review, and tick **Exclude** for any failures (it saves
   by itself).
5. **Step 2**: **Run**.

> 🏷 **Label the tree with your own names.** The tree tips default to the
> accession. To show readable names (lineage/species), give each sample a label
> **before Step 2**: in the **Reference Editor**, find **Sample Metadata**,
> click **Bulk paste (tab-delimited)**, and paste two columns — the sample name
> (the VCF file-stem, e.g. `ERR015582`) and its label (e.g. `L2_Beijing`,
> `M_orygis_ERR015582`). Step 2 renames the tips to your labels. (This is also
> how you'd re-label an outbreak set for a report.)

### How to read the output

Open the **tree** (the group's `<group>_<date>.tre`; click **View tree**). Because you know each sample's true lineage from
the labels above, this is a self-checking exercise:

- Samples of the **same lineage should form clusters** (clades) together.
- Look at how the lineages that are **historically regarded as human-adapted**
  vs. **animal-adapted** fall out on the tree. The human lineages (Lineages 1–4,
  7, …) and the animal-associated species (*M. bovis*, *M. caprae*, *M. orygis*,
  *M. microti*, *M. pinnipedii*, …) each tend to group among their own kind — a
  useful sanity check that the panel resolved as expected.
- If a sample lands in the "wrong" clade, it's usually a QC problem (low coverage,
  wrong reference) you can trace back in the Step 1 stats.

The **cascading SNP table** shows the shared-SNP patterns that *define* each
lineage — the columns of SNPs that all Lineage-2 samples share, for instance.

> 📏 **These tables get big.** A whole-complex SNP table has thousands of
> positions across dozens of samples — far too large to read cell-by-cell. That's
> exactly why we use **defining SNPs** to collapse the panel into smaller, more
> meaningful **outbreak groups**: instead of the full matrix, you work with the
> handful of SNPs that define a cluster, which is what makes a report legible.

---

## Module 6 — AMRFinderPlus: antimicrobial-resistance genes

**What it does.** AMRFinderPlus (NCBI) scans a bacterial genome for **acquired
resistance genes** and **resistance-conferring point mutations**. The GUI adds two
conveniences: it **assembles** raw reads for you (so you can start from SRA), and
it **detects the organism** (via Kraken2) so it can screen for the right
species-specific mutations.

**Input.** Raw reads (FASTQ) or an assembled genome (FASTA). We'll start from
reads.

### The data

Two isolates — put both in one project, or one each. The *Pasteurella* isolate is reused for MLST in Module 7.

```
Accession	Organism
SRR28320745	Pasteurella multocida
SRR39605045	Escherichia coli
```

### Steps

1. *(Required, first-time)* install the AMRFinderPlus database:
   `bin/bdtools setup-databases amrfinder`. Nothing is detected without it — the
   run still writes a report, it just has no AMR calls in it.
   *(Recommended)* also set up the Kraken2 DB for automatic organism detection:
   `bin/bdtools setup-databases kraken`. Without that one you just pick the
   organism manually — that's fine.
2. **Launch** **AMRFinderPlus**. Create a project — e.g. `AMR_training`.
3. **Inputs → SRA Download** → paste `SRR28320745` (and/or `SRR39605045`) →
   **Download**. When it finishes, a **per-sample status list** shows which
   accessions downloaded (`✓`) and which failed (`✗`); if one fails, the Pipeline
   Log has the per-method reason, and you can just retry that accession.
4. Expand the project and **check** the sample.
5. In **Run AMRFinderPlus**:
   - **Force organism** — leave on **Auto-detect (recommended)** if you set up
     Kraken2. Otherwise choose the species by hand (e.g. `Escherichia` for the
     *E. coli* run). The organism selection matters: it enables the correct
     **point-mutation** screen for that species.
   - **`--plus`** — leave ✅ on to also report virulence/stress/biocide genes.
6. Click **▶ Run selected (1)**. The tool assembles the reads, QCs the assembly,
   optionally types it (MLST), then runs AMRFinderPlus.
7. Open **Results**.

### How to read the output

The **resistance table** is the main output. Key columns:

| Column | What it tells you |
|---|---|
| **Element symbol** | The gene or mutation, e.g. `blaROB-1`, `tet(H)`, `gyrA_S83L`. |
| **Class / Subclass** | The drug class it affects, e.g. `BETA-LACTAM` / `Cephalosporin`. |
| **Method** | *How* it was found — see below. |
| **% Identity / % Coverage** | How well the hit matches the reference gene. Near 100% = a confident, full-length match. |

**Report (HTML + PDF).** Beyond the table, the run produces a comprehensive
**report** — open **Report (HTML)** in the browser or **Report (PDF)** to share.
It gathers the input read QC, assembly QC, organism identification (Kraken +
**MLST scheme, ST and alleles**), the full resistance table and an AMR summary in
one professional document, styled to match the suite's other tool reports.

**The Method column is your confidence guide:**

- **`ALLELE` / `EXACT`** — an exact match to a known resistance gene. High
  confidence.
- **`POINT`** — a resistance-conferring **point mutation** (e.g. a fluoroquinolone
  mutation in `gyrA`). Only screened when the organism is known — hence the
  organism selection in step 5.
- **`PARTIAL` / `INTERNAL_STOP`** — a truncated or interrupted gene. Flag for
  review — it may not confer resistance.

> 🔎 **Teaching point.** A gene being *present* is not the same as resistance being
> *expressed*, and `% coverage < 100%` (a partial hit) deserves a second look.
> AMRFinderPlus reports the genotype; clinical interpretation is a further step.
> Compare the *E. coli* result (typically a rich set of acquired genes) with the
> *Pasteurella* result (usually sparser) to see how organism and resistance
> content vary.

---

## Module 7 — MLST: assign a sequence type

**What it does.** MLST (Multi-Locus Sequence Typing) reads the alleles at a fixed
set of ~7 housekeeping genes and looks up the combination in the PubMLST database
to assign a **Sequence Type (ST)** — a compact, portable label for a strain.
Identical STs across isolates suggest they're the same clone.

**Input.** Raw reads (assembled for you) or an assembled genome. It **auto-detects
the scheme** — you don't tell it the species.

### The data — same isolate as Module 6

```
Accession	Organism
SRR28320745	Pasteurella multocida
```

Reusing the *Pasteurella* isolate lets you see two tools describe one organism:
its **resistance genes** (Module 6) and its **strain type** (here).

### Steps

1. **Launch** **MLST**. Create a project — e.g. `MLST_training`.
2. Get the isolate in: **Inputs → SRA Download** → paste `SRR28320745` →
   **Download** (MLST assembles the reads for you). Or, if you already have an
   assembly, use **Download genome FASTA by accession** to fetch a GenBank/RefSeq
   or `GCA_`/`GCF_` genome directly — the same downloader kSNP and GenoFLU use.
   MLST can type an assembly with no read-download/assembly step.
3. Expand the project, **check** the sample.
4. In **Run MLST**, leave **Force scheme** on **Autodetect (recommended)** — the
   tool picks the right scheme from the assembly.
5. Click **▶ Run selected (1)**.
6. Read the inline result / **Results** pane.

### How to read the output

- **Scheme** — the PubMLST scheme that matched, e.g. `pmultocida_rirdc` for
  *Pasteurella multocida*. This confirms the species.
- **ST** — the **Sequence Type**, e.g. `ST 13`. This is the headline result.
- **Allele numbers** — the allele called at each locus (e.g. `adk: 1`, `est: 2`,
  …). The combination *is* the ST.
- **Badges:**
  - **novel** — one or more alleles aren't in the database (marked `~`). Possibly
    a new variant; worth confirming.
  - **partial** — an allele call was incomplete (marked `?`), usually from an
    assembly gap — lower confidence.

> 🔎 **Teaching point.** MLST and AMRFinderPlus are complementary: MLST answers
> *"which strain is this?"* and AMRFinderPlus answers *"what resistance does it
> carry?"*. In fact AMRFinderPlus can call MLST internally to cross-check the
> organism — that's why the two tools share a project layout.

---

## Module 8 — kSNP: a reference-free SNP tree

**What it does.** kSNP4 builds a SNP matrix and phylogenetic tree **without a
reference genome and without alignment** — it compares genomes by their k-mers
(short DNA words). Use it when you have *finished genomes* (assemblies) and want a
quick, alignment-free tree — for example, to place unknown isolates among known
references.

**Input.** **Assembled genomes (FASTA)** — not reads. Conveniently, kSNP can
**download genomes directly by accession number.**

### The data — MTBC reference genomes (by accession)

kSNP takes **GenBank/RefSeq genome accessions**, not SRA runs. Paste these into
kSNP's **"Download genome FASTA by accession"** box (not the SRA box):

```
Accession	Lineage / species
CP041800	Lineage 1
CP017920	Lineage 2
CP046309	Lineage 3
NC_000962	Lineage 4 (M. tuberculosis H37Rv reference)
CP020381	Lineage 4
CP089775	Lineage 4
CP041837	Lineage 4
CP069067	Lineage 5
NZ_CP014617	Lineage 6
CP041791	Lineage 7
CP048071	Lineage 8
NC_002945	M. bovis
CP109681	M. bovis BCG
CP016401	M. caprae
LR882497	M. microti
CP063804	M. orygis
```

### Steps

1. **Launch** **kSNP**. Create a project — e.g. `MTBC_ksnp`.
2. In **Inputs**, find **"Download genome FASTA by accession"**, paste the
   accessions above (the labels are just notes — paste the accession column), and
   keep **"Name files by organism / strain metadata (recommended)"** ✅ ticked so
   the tree labels are readable. Click **Fetch FASTA**.
3. *(Optional but recommended)* In the file list, click the **✎ (pencil)** next to
   each genome to give it a short, clear label (e.g. `L4_H37Rv`, `M_bovis`). **This
   label becomes the name in the tree** — clean names now save confusion later.
4. Expand the project and make sure the genomes you want are **checked** (kSNP
   needs at least 2).
5. In **Run kSNP4**, the defaults are the validated standard:
   - **k-mer size** — leave **blank** so *Kchooser4* picks the optimum
     automatically.
   - **Core-SNP analysis**, **Maximum-likelihood tree**, **Per-SNP VCF** — leave
     ✅ on.
   - **min_frac** — leave at **0.8**.
6. Click **▶ Run kSNP4**.
7. Open **Results**.

### How to read the output

The **Results** pane gives you three SNP counts and a quality verdict:

- **Core SNPs** — SNPs present in **every** genome. **The core-SNP tree is the one
  to trust** — no missing data.
- **All (pan) SNPs** — every SNP found in any genome. Most detail, but some
  positions are missing in some genomes.
- **Majority SNPs** — a middle ground (present in ≥ `min_frac` of genomes).

Then the trees:

- Open **`tree.core_SNPs.parsimony.tre`** first — the most reliable. Because you
  loaded labeled MTBC lineages, the genomes should again group by lineage, with
  *M. bovis*/BCG/*M. caprae*/*M. orygis* clustering in the animal-adapted part.
- **FCK (Fraction of Core K-mers)** in the metrics strip is your sanity check:
  **≥ 0.1** means the genomes share enough sequence for reliable SNP detection.
  A very low FCK means the set is too divergent for kSNP to resolve well.

> 🔎 **Teaching point.** kSNP (reference-free, from assemblies) and vSNP3
> (reference-based, from reads) answer the same *"how related?"* question by
> different routes. kSNP is fast and needs no reference — great for a quick look or
> when no good reference exists. vSNP3 is the validated, reference-anchored
> workflow for diagnostic reporting. Running the same organisms through both
> (Modules 4–5 vs. here) is a great way to understand the trade-offs.

---

## Module 9 — vSNP3, FMDV mode: type foot-and-mouth disease virus

**What it does.** FMDV mode is a kind of vSNP3 project for foot-and-mouth
disease virus. It answers three questions about a sample: **which serotype and
lineage is it**, **what in GenBank is it closest to**, and, for samples that
share a lineage, **how many SNPs apart are they**.

**Why it needs its own mode.** Modules 4 and 5 used one reference genome for
the whole project. That works for *M. bovis*, where every isolate is more than
99% identical to the reference. FMDV is far more diverse: two lineages of the
same serotype can differ at one base in five, and reads stop mapping long before
that. So in FMDV mode **the reference is chosen for each sample**, from a
library of 79 lineage genomes, by letting the sample's own reads vote on VP1
(the capsid gene that serotype and lineage are defined on). After that choice,
everything is the vSNP3 you already know.

> 🧭 **Prefer a screenshot for every click?** [**vSNP3 GUI training, FMDV mode**](https://kapurlab.github.io/bioinformatic_diagnostic_tools/vsnp3_gui_fmdv_training.html)
> walks through this same module one step per page, with what you should see
> after each step.

**Input.** Any of four, mixed freely in one project: a **Nanopore run folder**
(one FASTQ per barcode, as MinKNOW wrote it), **FASTQ files** you already have, **public
reads from SRA**, or a **sequence instead of reads** (a FASTA, a GenBank file, or
an accession).

### Before you begin — one-time setup

FMDV mode reads a reference library that is built on your machine, once. With
the machine online:

```bash
bin/bdtools setup-databases fmdv
```

It takes about five minutes and ends with `FMDV reference library ready`. Then
restart vSNP3 from the dashboard (**↻ Restart**). If the command says the
environment lacks `blastn`, run `bin/bdtools install vsnp_gui` first: it adds
the two extra programs FMDV mode uses (BLAST+ and mafft), then try again.

A lab that does not work on FMDV can skip all of this; ordinary vSNP3 projects
never use the library.

### The data

Four public samples. Two are reads, two are finished genomes.

```
Accession	What it is	Goes in
SRR34371563	Nanopore reads, serotype SAT1 (TAN/27/2012)	SRA tab
SRR18685705	Illumina paired reads, serotype SAT1 (Kenya 2016)	SRA tab
EU448369	GenBank genome, serotype O (O1/BFS 1860/UK/67)	Sequences tab
HM625673	GenBank genome, serotype O (O/K/48/2005, Kenya)	Sequences tab
```

### Steps

1. **Launch** **vSNP3**. In **Projects**, type a name (e.g. `FMDV_training`).
   In the reference list beside it choose **FMDV mode (reference chosen per
   sample)**, then click **Create**. Click the new project to select it.
2. Look at **Inputs**. It has four tabs: **Nanopore run**,
   **FASTQ files**, **Sequences**, **SRA**. Whatever tab the data comes in by,
   it lands on the right under **Ready to run**.
3. Click the **SRA** tab. Paste the two `SRR` accessions, one per line, and
   click **Download**. Wait for **Download complete: 2 of 2 downloaded** (under
   a minute on a good connection).
4. Click the **Sequences** tab. Type the two GenBank accessions, one per line,
   and click **Import**. In a few seconds it says **Imported.** and both
   genomes are under **Ready to run**. (**Review first** shows what was found
   before anything is written: each record is a genome, VP1 has been located in
   it, and a note says the library already holds it.)
   - A genome is turned into **simulated reads** so that it can go through
     Step 1 like any sample. It is badged **Simulated** from here on, so nobody
     mistakes its numbers for a sequenced sample's.
   - A FASTA or GenBank **file** works the same way: drop it on the same tab.
5. **Ready to run** now lists four samples. Click **Grab into Step 1**.
6. In **Step 1**, under **Reference**, the box **FMDV mode, foot-and-mouth
   disease virus only: choose the lineage reference per sample** is ticked.
   Leave the three scope lists on **Auto**. You do not
   need to tick **Nanopore (ONT) reads**: long reads are detected per sample.
   Click **Run**. Four samples take about a minute.
7. In **Step 1 Results**, click **Refresh**.

> 🧪 **Have a nanopore run?** On the **Nanopore run** tab, paste the run folder
> MinKNOW wrote (the one holding `fastq_pass/`) and click **Preview**. Each
> barcode is listed with the name its `sample_sheet.csv` gives it (columns
> `barcode,sample_id`; the tab has a template). Nothing is written until you
> click **Import**. Each barcode becomes one FASTQ under **Ready to run**.

### How to read Step 1 Results

One row per sample. You should see:

| Sample | QC | Read type | Reference | Serotype | Lineage | Topotype (VP1) |
|---|---|---|---|---|---|---|
| SRR34371563 | PASS | ONT | SAT1-I_KM268899 | SAT1 | I | SAT1 I |
| SRR18685705 | PASS | Paired | SAT1-I_KM268899 | SAT1 | I | SAT1 I |
| EU448369 | N/A | Simulated | O-EURO-SA-O1_AY593837 | O | EURO-SA/O1 | O EURO-SA/O1 |
| HM625673 | N/A | Simulated | O-EA-2_MH053318 | O | EA-2 | O EA-2 |

- **Reference** — the lineage genome this sample's reads chose. Different
  samples in one project have different references; that is the point of the
  mode.
- **Reference choice** — a list above the table, once the project has been run
  under more than one choice. Set the serotype, topotype or genome in **Step 1**
  to something other than **Auto** and click **Run**: the samples are aligned
  again against that choice, and the results you already had are kept. The list
  then holds both, and picking one shows its results straight away — nothing is
  run again. Step 2, the reports and IGV all read whichever choice is shown.
  Each choice keeps a full set of alignments, so **The choices this project
  keeps**, under the list, can throw one away.
- **Serotype** and **Lineage** — the reads' vote. **Topotype (VP1)** — the
  typing: the sample's own VP1 sequence compared against about nine thousand
  GenBank VP1 records, named after the nearest annotated one.
- **Identity** — how close the reads sit to the chosen reference. Low identity
  with a correct serotype means "no close genome in the library", not a failed
  run.
- **QC** uses lines set for an 8 kb amplicon genome: genome covered, depth,
  mapping rate. The two imported genomes read **N/A**, because depth and
  coverage would only describe the simulation.
- **Files** on a row holds **Stats** (the stats workbook), **IGV** (the
  alignment), and the one-page **FMDV report** for that sample (**PDF** beside it
  is the same page for printing).

### Step 2 — VP1 first

In an FMDV project the **Step 2** panel opens on a **VP1** tab, because
serotype, topotype and lineage are all defined on VP1.

1. Box 1, **What each sample is**, repeats the calls: **4 of 4 identified**.
2. In box 2, **Where they sit among known strains**, set **Serotype** to
   **SAT1 (2 samples)**, leave **Tree** on **Fast (GTRCAT)**, and click **Build
   VP1 tree**. It aligns the samples' VP1 with the library's lineage panel and a
   backbone of GenBank records, and builds a tree with 50 bootstraps: a few
   minutes. Then do the same for **O (2 samples)**; the O tree is larger (about
   200 sequences) and takes longer. **Thorough (GTRGAMMA)** with 100 bootstraps
   is there when you want it, and takes several times longer.
3. **Step 2 Results** shows one tree run at a time, with five views:
   - **Typing** (what each sample is) — the call table, with report buttons
     per sample.
   - **Tree** (where each sample sits) — start with **Samples with their
     relatives**: your samples, their nearest records and one record per other
     lineage, so every label can be read. **Every sequence** is the full tree,
     and **One sample on its own…** is the figure a sample's report prints.
   - **Neighbours** — for each sample, the records within 3% of its nearest,
     with country, year and host.
   - **Sites** — the VP1 positions that vary among the samples and their
     neighbours, as nucleotides or amino acids.
   - **Files** — the Newick tree and the alignment.

You should find: **SRR34371563** identical on VP1 to **MT602086.1** (the
published genome of the same isolate, TAN/27/2012); **SRR18685705** nearest
**MH882609**, a Kenya 2016 record, at 98.9%; **EU448369** among the UK 1967–68
O1 records at 100%; **HM625673** on itself, Kenya 2005, at 100%.

### Step 2 — whole-genome SNPs within a lineage

The second tab, **Genome SNPs: this project**, is ordinary vSNP3 Step 2, for samples
that landed on the **same** reference.

1. In **Compare on reference**, choose **SAT1-I_KM268899 (2 samples)**. The
   two O samples are on other references and are left out; the panel says so.
2. Click **Run**.

With only two samples the table is short. What gives it meaning is context: the
other genomes of the serotype called against the same reference. A site that
works on FMDV builds those once per reference (see `docs/FMDV_MODE.md` in the
vsnp_gui repository, "Step 2 context"), and they then appear as tick boxes
under **Reference databases**. With the SAT1 databases ticked, this run places
SRR34371563 **0 SNPs** from MT602086.1 and 6 from the reference, with the next
genome more than 380 SNPs away: the same virus, to within sequencing error.

**Defining SNPs, filter positions and the remove list work as in any vSNP3
project.** Each lineage is an ordinary vSNP3 reference with its own
`_define_filter.xlsx` and `_remove_from_analysis.xlsx`. Once a lineage is
chosen in **Compare on reference**, the panel lists what vSNP3 will read for
it (the defining-SNP groups, the filtered positions, the samples on the remove
list) with a button, **Edit these in the Reference Editor**. The Reference
Editor opens on that lineage, names every lineage this project's samples are
on, and **Add group**, **Filter positions** and **Remove from analysis** work
exactly as they do for a TB or *Brucella* reference. There is nothing to set
up: the FMDV library's lineage references are always available (vsnp_gui
v0.4.167 or later).

### The run report

At the top of **Step 1 Results** (**FMDV run report: HTML / PDF**) and of the
VP1 view (**Report for the whole run: Open / Download PDF**) is the page for the
outbreak team: one paragraph saying which
serotypes and lineages are present, one table of calls with the notes that
change how a call is read, and the trees. The sample reports hold the detail.

> 🔎 **Teaching point.** A serotype call from reads, a lineage call from VP1,
> and a SNP distance are three different kinds of evidence. The first two place
> a sample among everything known; only the third says two samples are the same
> virus. FMDV mode gives them in that order because that is the order an
> outbreak asks the questions in.

---

## Wrap-up — what you've learned

| You started with… | Tool | You produced… |
|---|---|---|
| Influenza reads (SRA) | IRMA | Assembled genome, subtype, QC report |
| An influenza assembly | GenoFLU | A genotype call (clade/constellation) |
| TB reads (SRA) | Kraken ID-Parse | A taxonomic profile + clean, single-taxon reads |
| TB reads (SRA) | vSNP3 | Per-sample VCFs → SNP table + tree |
| An MTBC panel | vSNP3 | A whole-complex phylogeny |
| Bacterial reads | AMRFinderPlus | A resistance-gene profile |
| A bacterial isolate | MLST | A sequence type (ST) |
| Genome accessions | kSNP | A reference-free SNP tree |
| FMDV reads and genomes | vSNP3, FMDV mode | A serotype and lineage per sample, a VP1 tree, a SNP comparison |

**The one pattern to remember:** *create a project → paste accessions → check
samples → Run → read the Results.* Every tool in the suite follows it. (In
vSNP3, "check samples" is **Grab ready-to-run samples**: every sample not yet
Complete runs.)

### Where to go next

- **Something won't run?** `bin/bdtools doctor` explains every gap and its fix.
- **Reference databases:** [the README's Reference databases section](../README.md#-reference-databases).
- **Validate your install** against known-good results: `bin/bdtools test all`.
- **Per-tool detail:** each tool has its own README and `docs/` in its repository
  (e.g. vSNP3 ships a comprehensive user guide under `docs/`).

> ⚠️ **A note on interpretation.** These tools report genotypes, resistance
> genotypes, and genetic distances. Turning those into a *diagnostic conclusion*
> is a professional judgment that combines this output with clinical and
> epidemiological context. Two tools in the suite (Bovine MHC Typer, NCBI Submit)
> carry development-status notices on their dashboard cards — heed them.
