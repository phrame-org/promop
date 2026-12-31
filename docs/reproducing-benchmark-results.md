# Reproducing Benchmark Results

This guide explains how to reproduce the benchmarks published in the PRomop paper, either
against the exact published cohort or against one you generate locally. Both cohorts are
fully synthetic — no real patient data is involved either way.

---

## The two benchmarks

### 1. Trial-eligibility benchmark (`benchmark_trial_eligibility`)

Measures how long it takes to fetch the **20 fields** most commonly required
for clinical trial eligibility screening, via two query paths:

| Path | Mechanism |
|------|-----------|
| **PatientRecord** | Single indexed lookup on the `patient_record` table — the fast path used in production |
| **Raw OMOP** | Reconstructs the same 20 fields live from `person`, `measurement`, `observation`, and `condition_occurrence` using 21 correlated subqueries |

Both paths apply the same rules to the same rows, so they return the same fields: age in
completed years from the birth date, the disease from the latest cancer condition (by concept
name, or by source value where the row has no concept), the R-ISS stage of a myeloma patient
before the overall stage group, and blood counts only where the row carries a unit the
projection can read. The command prints, per field, how many patients each
path returned a value for and how the two values compare.

`benchmark_projection_costs` (Step 3b) times what the projection costs to keep: re-deriving a
record, a materialized view as the alternative, bare-SQL reads, storage, and the break-even
read count.

### 2. Full PatientRecord benchmark (`benchmark_patient_record`)

Measures how long it takes to retrieve the **full PatientRecord** (~120
OMOP-derived fields) via two paths:

| Path | Mechanism |
|------|-----------|
| **PatientRecord read** | Single `SELECT *` on `patient_record` with `select_related('person')` |
| **Live OMOP derivation** | Runs all 19 section-extractor functions from `patient_record_service.py`, issuing multiple queries each against the underlying OMOP tables |

Both benchmarks include a warm-up pass before timing to avoid cold-cache bias.

---

## Prerequisites

### 1. Install PROMOP

```bash
git clone https://github.com/phrame-org/promop.git
cd promop
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Set up a local PostgreSQL database

```bash
# macOS — postgresql@18 with pgvector via Homebrew, on port 5433 (see AGENTS.md)
brew install postgresql@18 pgvector
echo "port = 5433" >> /opt/homebrew/var/postgresql@18/postgresql.conf
brew services start postgresql@18

export PATH="/opt/homebrew/opt/postgresql@18/bin:$PATH"
psql -p 5433 -d postgres \
  -c "CREATE ROLE postgres WITH SUPERUSER CREATEDB CREATEROLE LOGIN;"
psql -p 5433 -U postgres -d postgres \
  -c "CREATE DATABASE promop_bench OWNER postgres;"
```

Use a database of its own for the benchmark, and keep `bench` in its name.
`benchmark_projection_costs` re-derives every record of the cohort and creates (then drops) a
materialized view; it and `benchmark_eligibility_search` refuse a database that is not on this
machine, or whose name has neither `bench` nor `test` as a word of its own (`promop_bench`,
`test_promop`; not `promop_latest`), unless `--allow-remote` is passed.

### 3. Apply migrations

> `SECRET_KEY` rather than `DEBUG=True`, deliberately. Either satisfies the
> settings guard, but `DEBUG` wraps every cursor in `CursorDebugWrapper`,
> which records and re-renders each query — measured at ~3 µs per query. The
> paths compared here differ by an order of magnitude in query count, so that
> overhead would land asymmetrically and flatter the ratio.

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py migrate --noinput
```

### 4. Choose a cohort route

There are two, and Step 1 covers both:

| | Route A — published cohort | Route B — generate locally |
|---|---|---|
| Source | Zenodo [10.5281/zenodo.25015583](https://doi.org/10.5281/zenodo.25015583) | PRomop's own myeloma generator, on your machine |
| Download | `synthea_mm_1000.json`, ~270 MB | none |
| Reproduces published numbers | yes — same 1,000 patients | ratio yes, absolute values no |

**Route A** is the one to use when checking the paper's figures: it is the exact cohort those
numbers came from, 1,000 synthetic multiple myeloma patients, and Steps 3, 3b and 3c all run on
it. **Route B** needs no download and no citation, and is the better choice for adapting the
benchmark to a different cohort size.

The paper's original submission ran Step 3 on a Synthea breast cancer cohort. That cohort is
still published; [The breast cancer cohort](#the-breast-cancer-cohort) below says how to load
it and what Step 3 gives on it.

---

## Step 1 — Load the cohort

### Route A — import the published cohort

Download `synthea_mm_1000.json` from the Zenodo record above. It is the cohort as
`export_org_patients` writes it: 1,000 patients, about 224,000 OMOP rows, among them 2,345
episodes (lines of therapy) and the 9,028 episode events that tie them to drug exposures.

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py import_org_patients --input synthea_mm_1000.json --create-missing-concepts

psql -p 5433 -U postgres -d promop_bench \
  -c "VACUUM (FULL, ANALYZE) patient_record" -c "ANALYZE"
```

The export records the org it came from (`synthea-mm`), so that org is created and
used by default. Pass `--org <slug> --create-org` to load it somewhere else.

The published figures were measured with the OHDSI Athena vocabulary loaded before the import
(see [concept-mapping.md](concept-mapping.md) for `load_athena_vocabularies`) and on a
`patient_record` table compacted by the `VACUUM` above.
[Step 3c](#the-cohort-behind-the-figures) says what the option, the `VACUUM` and the
vocabulary each change.

**What happens:**
- Creates the `synthea-mm` organization
- Inserts one `Person` per patient, with all OMOP CDM rows (`Measurement`, `Observation`,
  `ConditionOccurrence`, `DrugExposure`, …) under fresh sequence-backed PKs
- Derives each `PatientRecord` from those rows via `refresh_patient_record` — the same path
  every other write in the system uses
- Concepts the local `Concept` table lacks are created from the definitions the file carries;
  without `--create-missing-concepts` their rows are remapped to `concept_id=0`. The
  `*_source_value` fields the benchmarks use as their LOINC fallback are always preserved
- Episodes and their events, when the file has them, are imported under new ids, each event
  following its episode and its drug exposure (or other row) to theirs. An event is left out,
  and counted in the summary, when its row is not in the file or when this database lacks the
  concept that names its table. Only the episode and its events travel: an export leaves out a
  line of therapy that was retracted, and carries no line's assertion or patient-reported
  detail, so a line recorded with no drug exposures arrives as a header the derivation does not
  count

**Options:**

| Option | Effect |
|--------|--------|
| `--create-org` | Create the target org if it does not exist |
| `--replace` | Delete and reimport patients whose `person_id` already exists |
| `--dry-run` | Parse and validate without writing |
| `--snapshot-patient-record` | Write the exported projection verbatim instead of deriving it |
| `--create-missing-concepts` | Create a concept this database lacks from the definition the export carries, instead of remapping its rows to `concept_id=0`. The myeloma file needs it for Step 3c; the breast cancer file predates concept definitions and does not take it |

Use `--snapshot-patient-record` only if you need a field that derivation cannot reconstruct —
one enriched at export time with no OMOP row behind it. Everything the two benchmarks read
derives correctly without it.

Expected summary:

```
Import complete
  Patients in file  :     1000
  Imported          :     1000
  Replaced          :        0
  Skipped (exists)  :        0
  Errors            :        0
```

### Route B — generate the cohort locally

`generate_import_enrich_synthea_mm` runs the whole pipeline as one command: generate a
multiple myeloma FHIR bundle with PRomop's own generator (`generate_fhir_bundle --disease mm`;
no Synthea JAR is involved, whatever the command's name suggests), import it into OMOP under a
target org, then run the myeloma enrichment pass, which fills gaps in the condition and
procedure rows and derives each `PatientRecord` from the imported OMOP rows.

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py generate_import_enrich_synthea_mm \
    --count 100 \
    --output /tmp/synthea_mm_100.json \
    --org-slug synthea-mm \
    --seed 20260704 \
    --wipe-existing
```

**What happens:**
- Creates the `synthea-mm` organization (`--wipe-existing` first deletes any existing org of
  that slug and cascades to its patients, so the command is safe to re-run)
- Generates 100 multiple myeloma patients as a FHIR R4 Bundle at `--output`
- Imports the bundle through `import_fhir_bundle`, writing OMOP CDM rows
  (`Measurement`, `Observation`, `ConditionOccurrence`, `DrugExposure`, …)
- Runs the enrichment pass, after which each patient has one derived `PatientRecord` row
- Concept FK values absent from the local `Concept` table resolve to `concept_id=0`; the
  `*_source_value` fields the benchmarks use as fallback are always preserved

**Useful options:**

| Option | Default | Effect |
|--------|---------|--------|
| `--count N` | 100 | Cohort size |
| `--org-slug SLUG` | `synthea-mm` | Org to create and import into |
| `--seed N` | — | Random seed for the generator |
| `--rrmm-ratio F` | 0.80 | Fraction of patients with at least one prior line of therapy |
| `--wipe-existing` | off | Delete the target org and its patients before generating |
| `--import-batch-size N` | 1 | Patients per import batch |

> **On exact reproducibility with Route B.** A cohort generated locally has other patients
> than the published one, so other values, and absolute latency is hardware- and
> cache-dependent in any case. Use `--count 1000` to match the published cohort size, which
> is what governs the ratio. **The reproducible result on Route B is the relative speedup
> between the `PatientRecord` and raw-OMOP paths**, not the absolute millisecond figures.
> Route A reproduces the cohort itself; its timings are subject to the same caveats.

---

## Step 2 — Verify the cohort

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py shell -c "
from omop_core.models import PatientRecord
qs = PatientRecord.objects.filter(organization__slug='synthea-mm')
print('Patients:          ', qs.count())
print('disease set:       ', qs.exclude(disease=None).count())
print('hemoglobin set:    ', qs.exclude(hemoglobin_g_dl=None).count())
print('stage set:         ', qs.exclude(stage=None).count())
print('ECOG set:          ', qs.exclude(ecog_performance_status=None).count())
"
```

In the published Route A cohort all four counts are 1,000. Two things in it decide what both
benchmark paths can return: its neutrophil counts are filed under LOINC 26499-4, which the
`anc_thousand_per_ul` field does not read (it reads 751-8), and a myeloma cohort has no
breast-cancer receptor results. Those four of the 20 fields are empty in this cohort on either
path.

---

## Step 3 — Trial-eligibility benchmark

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py benchmark_trial_eligibility \
    --org-slugs synthea-mm \
    --repeat 5 \
    --output trial-eligibility-results.json
```

**Options:**

| Option | Default | Description |
|--------|---------|-------------|
| `--org-slugs` | `synthea-mm` | Comma-separated org slugs |
| `--person-ids` | — | Override cohort with explicit `person_id` list |
| `--limit N` | all | Cap cohort size |
| `--repeat N` | 1 | Repeat timed passes N times (more samples) |
| `--order` | `interleaved` | `interleaved`: each pass shuffles the patients and, for each patient, draws at random which path is timed first. `sequential`: every PatientRecord read of a pass, then every raw-OMOP read |
| `--seed N` | new each run | Seed for the shuffles; printed and written to the JSON, so a run can be repeated in the same order |
| `--output FILE` | — | Write the results as JSON to this path |

Each path gets one untimed warm-up pass over every patient. In the default order neither path
is timed as a block, so cache state, background load and thermal drift fall on both alike.

**The 20 eligibility fields and their raw OMOP source:**

| PatientRecord field | OMOP table | Lookup key |
|---------------------|------------|-----------|
| `patient_age` | `person` | completed years from `year_of_birth`, `month_of_birth`, `day_of_birth` |
| `gender` | `person` | `gender_concept.concept_name` |
| `disease` | `condition_occurrence` | concept name, or `condition_source_value` at concept 0, contains cancer/neoplasm/carcinoma/… |
| `stage` | `measurement` / `observation` | R-ISS (`hko:r-iss-stage`) before LOINC 21908-9, concept code before source value, first usable answer |
| `ecog_performance_status` | `observation` | concept name icontains `ecog` |
| `karnofsky_performance_score` | `observation` | concept name icontains `karnofsky` |
| `hemoglobin_g_dl` | `measurement` | LOINC 718-7 or 59260-0 |
| `platelet_count_thousand_per_ul` | `measurement` | LOINC 777-3 |
| `anc_thousand_per_ul` | `measurement` | LOINC 751-8 |
| `wbc_count_thousand_per_ul` | `measurement` | LOINC 6690-2 |
| `serum_creatinine_mg_dl` | `measurement` | LOINC 2160-0, 38483-4 or 14682-9 |
| `creatinine_clearance_ml_min` | `measurement` | LOINC 2164-2 |
| `serum_calcium_mg_dl` | `measurement` | LOINC 17861-6, 49765-1 or 2000-8 |
| `bilirubin_total_mg_dl` | `measurement` | LOINC 1975-2 |
| `ast_u_l` | `measurement` | LOINC 1920-8 |
| `alt_u_l` | `measurement` | LOINC 1742-6 |
| `albumin_g_dl` | `measurement` | LOINC 1751-7 |
| `her2_status` | `measurement` | concept code LOINC 48676-1 |
| `estrogen_receptor_status` | `measurement` | concept code LOINC 16112-5 |
| `progesterone_receptor_status` | `measurement` | concept code LOINC 16113-3 |

The raw OMOP path is one statement: `patient_age` and `gender` read the
`person` row itself, `stage` takes four correlated subqueries (R-ISS and then
LOINC 21908-9, each in `measurement` then `observation`, also in a cohort that has
no R-ISS), and every other field takes one. Lab codes come from the curated field
mappings, so a run may read approved aliases beyond the codes listed, and the labs
kept as a reported pair are converted from their stored unit. The query is not a
second implementation of the derivation; the run reports where the two differ.
The PatientRecord path reads all 20 fields in a single
`.values()` call on the indexed `patient_record` table.

**Example output.** Verbatim from a run against the 1,000-patient published cohort (Route A)
with `--repeat 5`, settings loaded with `DEBUG` off. The raw query has since
gained the lab routing and unit conversion described above, so rerun it for current timings:

```
Benchmarking 1000 patient(s), 5 repeat pass(es) per path, order interleaved (seed 2083441513)...

patient_record pull: {'n': 5000, 'mean_ms': 0.326, 'median_ms': 0.324, 'p95_ms': 0.384, 'min_ms': 0.252, 'max_ms': 0.931}
OMOP pull:           {'n': 5000, 'mean_ms': 9.336, 'median_ms': 9.193, 'p95_ms': 9.87, 'min_ms': 8.804, 'max_ms': 28.282}

patient_record is ~28.6x faster than the OMOP pull (mean 0.326ms vs 9.336ms; median 0.324ms vs 9.193ms, ~28.4x)
Per-pass speedup (mean): 28.2x to 29.0x over 5 passes
Avg populated eligibility fields: patient_record=16.0/20, OMOP=16.0/20

Field coverage and agreement over 1000 patient(s):
  field                            projection  raw OMOP  equal  rounded  truncated  different
  patient_age                            1000      1000   1000        0          0          0
  gender                                 1000      1000   1000        0          0          0
  disease                                1000      1000    999        0          0          1
  stage                                  1000      1000   1000        0          0          0
  ecog_performance_status                1000      1000   1000        0          0          0
  karnofsky_performance_score            1000      1000   1000        0          0          0
  hemoglobin_g_dl                        1000      1000   1000        0          0          0
  platelet_count_thousand_per_ul         1000      1000   1000        0          0          0
  anc_thousand_per_ul                       0         0      0        0          0          0
  wbc_count_thousand_per_ul              1000      1000   1000        0          0          0
  serum_creatinine_mg_dl                 1000      1000   1000        0          0          0
  creatinine_clearance_ml_min            1000      1000   1000        0          0          0
  serum_calcium_mg_dl                    1000      1000   1000        0          0          0
  bilirubin_total_mg_dl                  1000      1000     96      904          0          0
  ast_u_l                                1000      1000   1000        0          0          0
  alt_u_l                                1000      1000   1000        0          0          0
  albumin_g_dl                           1000      1000   1000        0          0          0
  her2_status                               0         0      0        0          0          0
  estrogen_receptor_status                  0         0      0        0          0          0
  progesterone_receptor_status              0         0      0        0          0          0
  Returned by both paths: 16; projection only: 0 []; raw only: 0 []; neither: 4 ['anc_thousand_per_ul', 'her2_status', 'estrogen_receptor_status', 'progesterone_receptor_status']
  "rounded" / "truncated": the raw value equals the stored one once rounded (half up) or cut to the decimals the PatientRecord column keeps.

Code 58ff84c1996be4da8f9fbc2039ea0503deb31e24; PostgreSQL 18.4 (Homebrew); Python 3.12.14; Django 5.2.17; Apple M5 Pro, 24.0 GB; macOS-26.4.1-arm64-arm-64bit
```

How to read it:

- **mean / median / p95** are over all timed reads of a path (patients × passes). The speedup
  is given on the means and on the medians, and per pass, since repeated reads of the same
  patients are not independent samples.
- **Field coverage and agreement** lists, per field, how many patients each path returned a
  value for, and for the patients both returned one, whether the values are equal, equal once
  the raw value is rounded or cut to the decimals the `PatientRecord` column keeps, or
  different. The bilirubin and albumin columns keep one decimal; `ast_u_l` and `alt_u_l` are
  integer columns, and the derivation cuts the fraction off rather than rounding it.
- **The last line** records the code revision, database, interpreter and machine. A run with
  uncommitted changes says so.

On the published cohort both paths return the same 16 fields. The other four are empty on both:
the three receptor statuses do not apply to myeloma, and the cohort's neutrophil counts are
filed under a code the field does not read (Step 2). Of the 16, bilirubin is equal once the raw
value is rounded to the column's one decimal, and `disease` differs in one patient, who has two
cancer condition rows: the raw query takes the newest and the projection ranks them.

Latency depends on hardware and on what else the machine is doing, and the ratio moves with
both: twelve runs of this command on the machine above gave 27.7x to 29.4x on the means. The figures in the paper's Table 2 are those
of the run and environment its Supplementary Appendix B names; compare a run of your own with
its ratio rather than with its milliseconds.

The JSON output (`trial-eligibility-results.json`) has this shape:

```json
{
  "patient_record": {"n": 5000, "mean_ms": 0.326, "median_ms": 0.324, "p95_ms": 0.384, "min_ms": 0.252, "max_ms": 0.931},
  "omop":           {"n": 5000, "mean_ms": 9.336, "median_ms": 9.193, "p95_ms": 9.87, "min_ms": 8.804, "max_ms": 28.282},
  "speedup_mean":   28.6,
  "speedup_median": 28.4,
  "passes":         [{"patient_record": {"...": "..."}, "omop": {"...": "..."}, "speedup_mean": 29.0, "speedup_median": 28.5}, "..."],
  "patients":       1000,
  "repeat":         5,
  "order":          "interleaved",
  "seed":           2083441513,
  "avg_populated":  {"patient_record": 16, "omop": 16},
  "fields":         {"bilirubin_total_mg_dl": {"projection_returned": 1000, "raw_returned": 1000, "both_empty": 0, "projection_only": 0, "raw_only": 0, "equal": 96, "equal_at_stored_precision": 904, "equal_truncated": 0, "different": 0, "examples": [["1.4", "1.37000"]]}, "...": {}},
  "fields_returned_by": {"both": ["patient_age", "..."], "projection_only": [], "raw_only": [], "neither": ["anc_thousand_per_ul", "..."]},
  "environment":    {"commit": "58ff84c1...", "uncommitted_changes": false, "postgresql": "18.4 (Homebrew)", "python": "3.12.14", "django": "5.2.17", "cpu": "Apple M5 Pro", "memory_gb": 24.0, "debug": false, "run_at": "..."},
  "person_ids":     [1001, 1002, "..."],
  "org_slugs":      ["synthea-mm"],
  "criteria_fields": ["patient_age", "gender", "..."]
}
```

---

## Step 3b — What the projection costs to keep (`benchmark_projection_costs`)

The read benchmark leaves out everything the projection costs. This command times that side on
the same cohort and the same 20 fields. **It writes:** it re-derives every record of the cohort
and creates, then drops, a materialized view, so run it only against the benchmark database.

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py benchmark_projection_costs \
    --org-slugs synthea-mm \
    --repeat 5 \
    --output projection-costs-results.json
```

| Option | Default | Description |
|--------|---------|-------------|
| `--org-slugs` | `synthea-mm` | Comma-separated org slugs |
| `--person-ids` | — | Override cohort with explicit `person_id` list |
| `--limit N` | all | Cap cohort size |
| `--repeat N` | 5 | Timed read passes over the cohort, and timed refreshes of the view |
| `--seed N` | new each run | Seed for the interleaved read order; recorded in the output |
| `--skip-rederive` | off | Do not time `refresh_patient_record` (then no record is written) |
| `--allow-remote` | off | Run against a database that is not a local benchmark or test database (see below) |
| `--output FILE` | — | Write the results as JSON to this path |

The command refuses to run unless the database is on this machine **and** its name has
`bench` or `test` as a word of its own. The host alone is not enough: a deployment reached through a proxy or a
tunnel answers on `localhost` too. `benchmark_eligibility_search` (Step 3c) applies the same rule.

What it measures:

| Measure | How |
|---------|-----|
| Re-derivation | `refresh_patient_record` once per patient, all columns, timed singly; the total is the sequential time for the cohort |
| Materialized view | `CREATE MATERIALIZED VIEW` over the raw query's 20 columns for the cohort, then `REFRESH MATERIALIZED VIEW` `--repeat` times. It holds what SQL returns: no unit handling, no rounding, no rule |
| Reads | The 20 fields for one patient four ways, interleaved in random order: the projection through the Django ORM (the read Step 3 times), the projection in bare SQL, the materialized view in bare SQL, and the raw OMOP query through the ORM |
| Storage | `patient_record` (rows alone, and with indexes and out-of-line values) against the OMOP clinical tables with their indexes |
| Break-even | Re-derivation time divided by the time one projection read saves over the raw query: how many reads of a patient repay one re-derivation of that patient |

**Example output.** Verbatim from a run against the published cohort, same machine and revision
as the example in Step 3:

```
1000 patient(s), 5 pass(es), seed 1633527839

Re-derivation (refresh_patient_record, one patient): {'n': 1000, 'mean_ms': 27.36, 'median_ms': 26.455, 'p95_ms': 31.75, 'min_ms': 23.22, 'max_ms': 73.721, 'total_s': 27.4}

Materialized view over 1000 patient(s): build 0.337 s; full refresh median 0.331 s over 5 (min 0.33, max 0.34)

Reads of the 20 fields for one patient (interleaved):
  projection_orm           {'n': 5000, 'mean_ms': 0.334, 'median_ms': 0.328, 'p95_ms': 0.411, 'min_ms': 0.249, 'max_ms': 1.509}
  projection_sql           {'n': 5000, 'mean_ms': 0.162, 'median_ms': 0.158, 'p95_ms': 0.198, 'min_ms': 0.113, 'max_ms': 0.578}
  materialized_view_sql    {'n': 5000, 'mean_ms': 0.12, 'median_ms': 0.117, 'p95_ms': 0.15, 'min_ms': 0.086, 'max_ms': 1.155}
  raw_omop_orm             {'n': 5000, 'mean_ms': 9.702, 'median_ms': 9.351, 'p95_ms': 10.521, 'min_ms': 8.821, 'max_ms': 33.466}

Storage: patient_record 3.4 MB of rows, 6.3 MB with indexes and out-of-line values; OMOP clinical tables with indexes 52.6 MB. Re-derivation leaves dead rows until vacuum, so the first figure grows between vacuums.

Break-even: one re-derivation (26.455 ms at the median) is repaid after 2.9 reads of that patient (9.023 ms saved per read at the median; 2.9 reads on means)
```

Two comparisons in it are easy to misread:

- **Bare SQL against the ORM.** The projection read costs 0.16 ms in bare SQL and 0.33 ms
  through the ORM: the difference is Django building the query and the row, not the database.
  Step 3 times the ORM read on both paths, which is what an application pays. A figure for the
  materialized view is only comparable with the bare-SQL projection read.
- **Refreshing the view against re-deriving the records.** The view refreshes for the whole
  cohort in under a second, and re-deriving 1,000 records takes about half a minute. They do
  different work: the view re-runs one SQL statement over 20 columns, and a re-derivation
  rebuilds every column of a record through the derivation code (unit handling, rules,
  composites, provenance). The view also refreshes as a whole, where a record is re-derived
  alone when its patient's data changes.

---

## Step 3c — A 20-criterion eligibility search (`benchmark_eligibility_search`)

Step 3 fetches 20 fields for one patient at a time. This command times the other use: one
statement that finds every patient who meets 20 eligibility criteria, the search the paper's
join-count table describes. It reads only, and it runs over every patient in the database, so
point it at a database that holds one cohort.

The criteria: age, sex, disease, stage, ECOG, Karnofsky, ten laboratory limits (hemoglobin,
platelets, white cells, creatinine, creatinine clearance, calcium, bilirubin, AST, ALT,
albumin), one to three prior lines of therapy, prior daratumumab, prior autologous stem cell
transplant, and CRAB criteria met. Sixteen are fields Step 3 fetches; the other four reach
`episode`, `episode_event`, `drug_exposure` and `procedure_occurrence`.

It needs a cohort whose patients have lines of therapy, drug exposures and procedures. The
published cohort of Step 1 has them. The breast cancer cohort of the original submission has
none, so no patient there meets the criteria (the command stops and says so).

### The cohort behind the figures

The figures below come from the published cohort of Step 1 (Route A), loaded as that step
shows into a database that holds nothing else. Three things in those lines matter:

- **`--create-missing-concepts`.** The file defines the 128 concepts its rows name
  (vocabulary, code, name, domain, class). A concept your database has under the same id, or
  under another id with the same vocabulary and code, is used as it is; one it lacks is
  created from the file. The search needs this: the cohort's transplant procedure sits on a
  concept its source instance created itself (SNOMED 58336002, under that number as its id),
  which no vocabulary download supplies and which the command names by id. Without the option
  those rows go to `concept_id=0` and the command stops, naming the missing concept.
- **The `VACUUM`.** The import writes each `PatientRecord` and then re-derives it, which
  leaves the table at nearly twice its size; PostgreSQL then reads all of it for the
  projection's statement (about 0.68 ms here instead of 0.65). The figures were measured on a
  compact table, which is also what a database in steady use has.
- **The vocabulary.** The figures were measured with the OHDSI Athena vocabulary loaded
  (4.4 million concepts, 38 million relationships; see
  [concept-mapping.md](concept-mapping.md) for `load_athena_vocabularies`). The raw statements
  join `concept` and `concept_relationship`, so their plans and times depend on those tables.
  Load it before the import to reproduce the timings. Without it the import still works and
  all three statements return the same 35 patients, but the raw statements take different
  times, as the table below shows.

What the same file gave on the machine of the example below, 15 passes each:

| Database | `projection` | `raw_correlated` | `raw_set_based` | Patients found |
|----------|-------------:|-----------------:|----------------:|---------------:|
| Imported from the file, vocabulary loaded | 0.65 ms | 86 ms (133×) | 44 ms (69×) | 35 |
| Imported from the file, no vocabulary | 0.76 ms | 68 ms (90×) | 137 ms (181×) | the same 35 |

A cohort generated locally (`generate_fhir_bundle --disease mm`) has other patients, so other
counts and times. The command finds the transplant by concept id 58336002, the generator's
SNOMED code, so it runs only where the generated procedures are filed under a concept of that
id; where they are not, it stops and names the concept.

### Running it

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py benchmark_eligibility_search \
    --repeat 15 \
    --explain \
    --output eligibility-search-results.json
```

| Option | Default | Description |
|--------|---------|-------------|
| `--repeat N` | 5 | Timed passes; each pass runs every statement once, in random order, after one untimed pass |
| `--seed N` | new each run | Seed for the order; recorded in the output |
| `--skip NAMES` | — | Leave out `raw_correlated`, `raw_set_based` or both (comma-separated) |
| `--pg-set NAME=VALUE` | — | A PostgreSQL setting for the session (`work_mem=256MB`, `jit=off`); repeatable, recorded in the output |
| `--explain` | off | Add each statement's plan figures: buffers, scan nodes, rows read, planning and execution time |
| `--print-sql` | off | Print the three statements and stop |
| `--allow-remote` | off | Run against a database that is not a local benchmark or test database (the rule of Step 3b) |
| `--output FILE` | — | Write the results as JSON to this path |

Three statements are timed, all as bare SQL through one connection:

| Statement | What it is |
|-----------|------------|
| `projection` | `SELECT person_id FROM patient_record WHERE` the 20 predicates |
| `raw_correlated` | The same search over the OMOP tables, one correlated subquery per criterion: the shape a criterion-by-criterion translation produces |
| `raw_set_based` | The same search rewritten by hand to read each OMOP table once: codes resolved to concept ids once, the newest row per patient and item taken in one pass, then joined |

The raw statements follow the derivation's rules for the rows they read: accepted rows only,
the newest result per laboratory item by concept code or source value, counts only in a unit
the projection reads, R-ISS before ISS, lines of therapy backed by an accepted drug exposure,
and daratumumab matched through its ingredient. They leave out what this cohort never
exercises: the choice among several cancers, the IMWG fallback for CRAB, a regimen named only
by concept, and lines under a second cancer. They are also simpler than the derivation in
three places: ECOG and Karnofsky are read from `observation` alone, a blood count's unit is
read from `unit_source_value` and not from a UCUM `unit_concept`, and age is computed from
`current_date`, where the projection holds the age as of its last derivation (re-derive
before a run so a birthday since then does not move a patient at the limit). A whole-number
column (AST, ALT, ECOG, Karnofsky) is cut with `trunc()`, as the projection cuts it with
`int()`.

**The command fails unless all three statements return the same patients**, so a figure is
only printed for searches that agree. It also fails when no patient meets the criteria,
because statements that return nobody agree without having been compared, and when the
database lacks the two concepts the prior-treatment criteria name by id (daratumumab,
35605744, and the cohort's autologous transplant, 58336002).

The speedup printed beside each raw statement is its median over the projection's median. Cite
the lower of the two: the set-based form is the faster at 1,000 patients, the correlated form
at 10,000 under PostgreSQL's default memory settings.

**Example output.** From a run on an Apple M5 Pro MacBook Pro (24 GB, macOS 26.4.1,
PostgreSQL 18.4 with default settings, the Athena vocabulary loaded) over 1,000 synthetic
multiple myeloma patients. An earlier run on the same database gave 131× and 68×:

```
1000 patients, 35 meet all 20 criteria
  projection      median      0.645 ms  (min 0.538, max 0.706)  returned 35  tables named 1
  raw_correlated  median     86.081 ms  (min 85.784, max 90.391)  returned 35  tables named 71  133.5x
  raw_set_based   median     44.280 ms  (min 43.923, max 45.531)  returned 35  tables named 21  68.7x
```

---

## Step 4 — Full PatientRecord benchmark

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py benchmark_patient_record \
    --org-slugs synthea-mm \
    --disease-filter "" \
    --repeat 3 \
    --output full-patient-record-results.json
```

**Options:**

| Option | Default | Description |
|--------|---------|-------------|
| `--org-slugs` | `abc-foundation,bbc-foundation` | Comma-separated org slugs |
| `--person-ids` | — | Override cohort with explicit `person_id` list |
| `--disease-filter` | `breast` | PatientRecord.disease substring filter; pass `""` for all diseases |
| `--limit N` | all | Cap cohort size |
| `--repeat N` | 1 | Repeat timed passes N times |
| `--output FILE` | — | Write raw JSON stats to file |

**What the live OMOP derivation runs:**

The OMOP-direct path calls these 19 section functions (in order), each issuing
independent queries against the OMOP tables:

| # | Section function | OMOP tables queried |
|---|------------------|-------------------|
| 1 | `_get_demographics` | `person`, `person_language_skill` |
| 2 | `_get_location_data` | `location` (via `person.location_id`) |
| 3 | `_get_disease_data` | `condition_occurrence` |
| 4 | `_get_treatment_data` | `drug_exposure`, `episode`, `episode_event` |
| 5 | `_get_vitals_data` | `measurement` |
| 6 | `_get_biomarker_data` | `measurement`, `observation` |
| 7 | `_get_staging_data` | `measurement`, `observation` |
| 8 | `_get_social_data` | `observation` |
| 9 | `_get_behavior_data` | `measurement` |
| 10 | `_get_infection_data` | `condition_occurrence` |
| 11 | `_get_assessment_data` | `observation` |
| 12 | `_get_laboratory_data` | `measurement` |
| 13 | `_get_performance_data` | `observation` |
| 14 | `_get_genetic_mutations` | `measurement` |
| 15 | `_get_cll_data` | `measurement`, `observation`, `drug_exposure`, `condition_occurrence` |
| 16 | `_get_lymphoma_data` | `measurement`, `observation`, `condition_occurrence` |
| 17 | `_get_bc_clinical_data` | `observation` |
| 18 | `_get_prior_procedures` | `procedure_occurrence` |
| 19 | `_get_wearable_data` | `measurement`, `observation` |

After all sections run, `_compute_derived_fields` adds `bmi` (height + weight)
and `tp53_disruption` (from genetic mutations) without additional DB queries.

**Example output:**

```
Benchmarking 100 patient(s), 3 repeat pass(es) per path...

patient_record read: {'n': 300, 'mean_ms': 1.8, 'median_ms': 1.5, 'p95_ms': 3.4, ...}
OMOP-direct derive:  {'n': 300, 'mean_ms': 84.2, 'median_ms': 79.6, 'p95_ms': 131.7, ...}

patient_record is ~46.8x faster than live OMOP derivation (mean 1.8ms vs 84.2ms)
Avg populated fields per OMOP derivation: 67.3 (out of 19 sections called)
```

The full-derivation speedup is much larger than the trial-eligibility speedup
because 19 sections × multiple queries each compounds the OMOP overhead, while
the PatientRecord read cost is essentially constant regardless of how many
fields are requested.

The JSON output (`full-patient-record-results.json`) has this shape:

```json
{
  "patient_record": {"n": 300, "mean_ms": 1.8, ...},
  "omop_direct":    {"n": 300, "mean_ms": 84.2, ...},
  "person_ids":     [1001, 1002, "..."],
  "repeat":         3,
  "disease_filter": ""
}
```

---

## OMOP → PatientRecord field reference

The classification of every column (direct, selected, aggregated, inferred, clinically-derived,
alias, unit label, entered, metadata), its source and method, the columns whose default is not
null, and the columns that repeat another column with their unit are generated from the code:

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py generate_field_appendix --output docs/patientrecord-field-appendix.md
# only the columns the model had at a given revision, classified by the current code:
#   --at-revision <git revision>
# what differs from an existing listing ({section: [[name, type, kind, text], ...]}):
#   --compare appendix_rows.json
```

The committed output is [`patientrecord-field-appendix.md`](patientrecord-field-appendix.md).
The tables below describe the same sources by extractor.

This table documents every OMOP source that feeds a PatientRecord column.
All "most recent" lookups order by `*_date DESC` and take the first row.

### Demographics — `_get_demographics`

| PatientRecord field | OMOP table | Source |
|---------------------|------------|--------|
| `patient_age` | `person` | Completed years from the birth date, computed when the record is saved |
| `gender` | `person` | `gender_concept.concept_name` → M/F/U; fallback: `gender_source_value` |
| `race` | `person` | `race_concept.concept_name`; fallback: `race_source_value` |
| `ethnicity` | `person` | `ethnicity_concept.concept_name`; fallback: `ethnicity_source_value` |
| `languages_skills` | `person_language_skill` | Comma-joined `language_concept.concept_name: skill_level` pairs |

### Location — `_get_location_data`

| PatientRecord field | OMOP table | Source |
|---------------------|------------|--------|
| `country` | `location` | `location.country` (via `person.location_id`) |
| `region` | `location` | `location.state` |
| `city` | `location` | `location.city` |
| `postal_code` | `location` | `location.zip` |
| `latitude` | `location` | `location.latitude` |
| `longitude` | `location` | `location.longitude` |

### Disease — `_get_disease_data`

| PatientRecord field | OMOP table | Source |
|---------------------|------------|--------|
| `disease` | `condition_occurrence` | Most-recent row where `condition_concept.concept_name` icontains cancer / neoplasm / malignant / lymphoma / leukemia / myeloma / carcinoma / sarcoma / tumor |
| `diagnosis_date` | `condition_occurrence` | `condition_start_date` of the matched cancer condition; fallback: earliest `condition_start_date` for any condition |
| `condition_clinical_status` | `condition_occurrence` | Most-recent `condition_status_concept.concept_name` or `condition_status_source_value` mapped to: active / remission / relapse / resolved |
| `disease_slug` | — | URL-safe slug derived from `disease` field |
| `plasma_cell_leukemia` | `condition_occurrence` | A recorded PCL diagnosis (`plasma cell leukaemia`/`leukemia`, remission and secondary included) → `True`; another recorded cancer with none → `False`; no recorded cancer → unknown (#2739) |

### Treatment lines — `_get_treatment_data`

Lines of therapy are projected from the stored `episode` + `episode_event` rows (OMOP
Oncology extension) of the patient's primary cancer. A refresh builds no line from
`drug_exposure`: a patient with drug exposures and no stored episode has no therapy-line
fields. Episodes are written by the therapy-line editor and import, by reviewed ARTEMIS
output, and by the rule-based service that runs when a FHIR bundle is imported
(`infer_lot`), which is where drug exposures are grouped into lines.

| PatientRecord field | OMOP table | Source |
|---------------------|------------|--------|
| `first_line_therapy` | `episode` | Regimen name of the stored line with episode_number=1 |
| `first_line_therapy_id` | `episode` / `concept` | HemOnc concept_id for the regimen |
| `first_line_date` | `episode` | `episode_start_date` |
| `first_line_start_date` | `episode` | `episode_start_date` |
| `first_line_end_date` | `episode` | `episode_end_date` |
| `second_line_therapy` | `episode` | Regimen name of the stored line with episode_number=2 |
| `second_line_therapy_id` | `episode` / `concept` | HemOnc concept_id |
| `second_line_date` | `episode` | Start date |
| `second_line_start_date` | `episode` | `episode_start_date` |
| `second_line_end_date` | `episode` | `episode_end_date` |
| `later_therapy` | `episode` | First stored line with episode_number ≥ 3 |
| `later_date` | `episode` | Start date of the first later line |
| `later_therapies` | `episode` | JSON array of all stored lines with episode_number ≥ 3 |
| `later_therapy_ids` | `episode` / `concept` | JSON array of HemOnc concept_ids |
| `line_of_therapy`, `therapy_lines_count` | `episode` | Wording for, and count of, the stored lines |
| `concomitant_medications` | `drug_exposure` | Up to 5 most-recent drug concept names |

### Vitals — `_get_vitals_data`

| PatientRecord field | OMOP table | LOINC |
|---------------------|------------|-------|
| `systolic_blood_pressure` | `measurement` | 8480-6 |
| `diastolic_blood_pressure` | `measurement` | 8462-4 |
| `heartrate` | `measurement` | 8867-4 |
| `weight` | `measurement` | 29463-7 |
| `height` | `measurement` | 8302-2 |
| `temperature` | `measurement` | 8310-5 |

(`weight_units`, `height_units` are derived from `unit_source_value` on the
same measurement row.)

### Biomarkers — `_get_biomarker_data`

| PatientRecord field | OMOP table | LOINC / concept filter |
|---------------------|------------|----------------------|
| `estrogen_receptor_status` | `measurement` | 16112-5 |
| `progesterone_receptor_status` | `measurement` | 16113-3 |
| `her2_status` | `measurement` | 48676-1 |
| `ki67_proliferation_index` | `measurement` | 85319-2 |
| `histologic_type` | `measurement` | 59847-4 |
| `pd_l1_tumor_cells` | `measurement` / `observation` | 85147-7 / concept name icontains `pd-l1` |
| `pd_l1_ic_percentage` | `measurement` | 85309-3 |
| `pd_l1_combined_positive_score` | `measurement` | 85310-1 |
| `pd_l1_assay` | `observation` | concept name icontains `pd-l1 assay` |
| `menopausal_status` | `observation` | concept name icontains `menopausal` |
| `tnbc_status` | `observation` | concept name icontains `triple negative` |
| `hr_status` | `observation` | concept name icontains `hormone receptor` |
| `hrd_status` | `observation` | concept name icontains `homologous recombination` |

### Staging — `_get_staging_data`

| PatientRecord field | OMOP table | LOINC |
|---------------------|------------|-------|
| `stage` | `measurement` / `observation` | R-ISS (`hko:r-iss-stage`, no LOINC code) where present, else 21908-9 (overall clinical stage) |
| `tumor_stage` | `measurement` / `observation` | 21905-5 (T-stage) |
| `nodes_stage` | `measurement` / `observation` | 21906-3 (N-stage) |
| `distant_metastasis_stage` | `measurement` / `observation` | 21901-4 (M-stage) |
| `metastatic_status` | `observation` | concept name icontains `metastatic` |
| `bone_only_metastasis_status` | `observation` / `measurement` | local concept `hko:bone-only-metastasis`, read by `_get_assertion_data` (#3068) |
| `staging_modalities` | `observation` | concept name icontains `staging` |

### Laboratory results — `_get_laboratory_data`

All "most recent non-null `value_as_number`" from `measurement`, matched first
by `measurement_concept.concept_code` (LOINC), then by
`measurement_source_value` if no concept match is found.

#### Complete blood count (CBC)

| PatientRecord field | Primary LOINC | Alternate LOINC | Source-value alias |
|---------------------|--------------|----------------|-------------------|
| `hemoglobin_g_dl` | 718-7 | 59260-0 | Hemoglobin [Mass/volume] in Blood |
| `hematocrit_percent` | 20570-8 | 4544-3 | Hematocrit [Volume Fraction] of Blood |
| `wbc_count_thousand_per_ul` | 6690-2 | — | Leukocytes [#/volume] in Blood · White blood cell count |
| `rbc_million_per_ul` | 789-8 | — | Erythrocytes [#/volume] in Blood · Red blood cell count |
| `platelet_count_thousand_per_ul` | 777-3 | — | Platelets [#/volume] in Blood · Platelets |
| `anc_thousand_per_ul` | 751-8 | — | Neutrophils [#/volume] in Blood · Absolute Neutrophil Count |
| `alc_thousand_per_ul` | 731-0 | — | Lymphocytes [#/volume] in Blood · Absolute Lymphocyte Count |
| `amc_thousand_per_ul` | 742-7 | — | Monocytes [#/volume] in Blood · Absolute Monocyte Count |

#### Comprehensive metabolic panel (CMP)

| PatientRecord field | Primary LOINC | Alternate LOINC | Source-value alias |
|---------------------|--------------|----------------|-------------------|
| `serum_calcium_mg_dl` | 17861-6 | 49765-1, 2000-8 | Calcium [Mass/volume] in Serum or Plasma · Serum Calcium · Calcium |
| `serum_creatinine_mg_dl` | 2160-0 | 38483-4, 14682-9 | Creatinine [Mass/volume] in Serum or Plasma · Serum Creatinine · Creatinine |
| `creatinine_clearance_ml_min` | 2164-2 | — | Creatinine Clearance |
| `egfr_ml_min_173m2` | 62238-1 | 33914-3 | GFR/BSA pred CKD-EPI ArA |
| `bun_mg_dl` | 3094-0 | 6299-2 | Urea nitrogen [Mass/volume] in Serum or Plasma · Blood Urea Nitrogen |
| `sodium_meq_l` | 2951-2 | 2947-0 | Sodium [Moles/volume] in Serum or Plasma · Sodium |
| `potassium_meq_l` | 2823-3 | 6298-4 | Potassium [Moles/volume] in Serum or Plasma · Potassium |
| `magnesium_mg_dl` | 2601-3 | — | Magnesium [Mass/volume] in Serum or Plasma · Magnesium |
| `glucose_mg_dl` | 2345-7 | 2339-0 | Glucose [Mass/volume] in Serum or Plasma · Glucose |

#### Liver function / cardiac / other

| PatientRecord field | Primary LOINC | Alternate LOINC | Source-value alias |
|---------------------|--------------|----------------|-------------------|
| `bilirubin_total_mg_dl` | 1975-2 | — | Bilirubin.total [Mass/volume] in Serum or Plasma · Total Bilirubin |
| `alt_u_l` | 1742-6 | — | Alanine aminotransferase … · ALT |
| `ast_u_l` | 1920-8 | — | Aspartate aminotransferase … · AST |
| `alkaline_phosphatase_u_l` | 6768-6 | — | Alkaline phosphatase … · Alkaline Phosphatase |
| `albumin_g_dl` | 1751-7 | — | Albumin [Mass/volume] in Serum or Plasma · Albumin |
| `total_protein` | 2885-2 | — | Protein [Mass/volume] in Serum or Plasma |
| `troponin_ng_ml` | 10839-9 | — | Troponin I.cardiac … |
| `bnp_pg_ml` | 42637-9 | — | BNP [Mass/volume] in Serum or Plasma |
| `hba1c_percent` | 4548-4 | — | Hemoglobin A1c/Hemoglobin.total in Blood · HbA1c |
| `ldh_u_l` | 2532-0 | — | Lactate dehydrogenase … · LDH |
| `beta2_microglobulin` | 1952-1 | — | Beta-2-Microglobulin … |
| `c_reactive_protein` | 1988-5 | — | C reactive protein … |
| `esr` | 30341-2 | — | Erythrocyte sedimentation rate |

#### Multiple myeloma disease burden

| PatientRecord field | LOINC | Description |
|---------------------|-------|-------------|
| `monoclonal_protein_serum` | 51435-6 | Serum M-spike (M-protein) |
| `monoclonal_protein_urine` | 42482-0 | Urine M-spike 24 h |
| `kappa_flc` | 36916-5 | Kappa free light chains |
| `lambda_flc` | 33944-0 | Lambda free light chains |
| `clonal_plasma_cells` | 26098-4 | Plasma cells % in bone marrow |

### Behavior / lifestyle — `_get_behavior_data`

All from `measurement` matched by LOINC code; `value_as_string` for
categorical fields, `value_as_number` for numeric.

| PatientRecord field | LOINC | Type |
|---------------------|-------|------|
| `smoking_status` | 72166-2 | str |
| `pack_years` | 63640-7 | float |
| `alcohol_use` | 74013-4 | str |
| `drinks_per_week` | 44940-5 | int |
| `exercise_frequency` | 68516-4 | str |
| `exercise_minutes_per_week` | 89555-7 | int |
| `diet_type` | 88365-2 | str |
| `sleep_quality` | 93831-6 | str |
| `stress_level` | 73985-4 | str |
| `social_support` | 93033-9 | str |
| `employment_status` | 74165-2 | str |
| `education_level` | 82589-3 | str |
| `marital_status` | 45404-1 | str |
| `insurance_type` | 76513-1 | str |
| `number_of_dependents` | 63512-8 | int |
| `annual_household_income` | 63586-2 | int |

### Performance status — `_get_performance_data`

| PatientRecord field | OMOP table | Concept name filter |
|---------------------|------------|-------------------|
| `ecog_performance_status` | `observation` | concept name icontains `ecog` |
| `karnofsky_performance_score` | `observation` | concept name icontains `karnofsky` |

### Assessment — `_get_assessment_data`

| PatientRecord field | OMOP table | Concept name filter |
|---------------------|------------|-------------------|
| `measurable_disease_by_recist_status` | `observation` | concept name icontains `measurable_disease` |

### Genetic mutations — `_get_genetic_mutations`

| PatientRecord field | OMOP table | LOINC codes |
|---------------------|------------|------------|
| `genetic_mutations` | `measurement` | 21636-6 (BRCA1), 79208-5 (BRCA2), 103680-5 (TP53), 12375-4 (KRAS), 81704-2 (EGFR), 60034-6 (PIK3CA) |

Result is a JSON array: `[{gene, origin, interpretation}, …]`

`_compute_derived_fields` adds `tp53_disruption` (nullable boolean) derived from
`genetic_mutations` without further DB queries. It is true for a qualifying
present pathogenic TP53 finding under the existing assessment/status rule,
and null otherwise. Null is unknown, not a negative result; del(17p) is not
aggregated. See the [consumer contract](genomics_architecture.md#genomic-features-and-finding-terminology).

### Wearable / device data — `_get_wearable_data`

30-day rolling window; artifact filtering applied before aggregation.
Metrics require ≥ 7 valid days (`WEARABLE_MIN_VALID_DAYS`) to be emitted.

| PatientRecord field | OMOP table | LOINC | Unit |
|---------------------|------------|-------|------|
| `median_daily_steps_30d` | `measurement` | 55423-8 | steps/day |
| `active_minutes_per_day_30d` | `measurement` | 77592-4 | min/day |
| `resting_heart_rate_avg_30d` | `measurement` | 40443-4 | bpm |
| `hrv_sdnn_avg_30d` | `measurement` | 80404-7 | ms |
| `oxygen_saturation_min_30d` | `measurement` | 59408-5 | % (min over window) |
| `respiratory_rate_avg_30d` | `measurement` | 9279-1 | breaths/min |
| `sleep_duration_hours_avg_30d` | `observation` | 93832-4 | hours |
| `wearable_last_sync_at` | `measurement` | any of the above | most-recent date |
| `wearable_coverage_ratio_30d` | `measurement` | any of the above | fraction of 30 days with ≥ 1 reading |
| `activity_trend_30d` | `measurement` | 55423-8 | improving / declining / stable (vs. first-half average) |

**Artifact bounds applied before aggregation:**

| Metric | Min | Max |
|--------|-----|-----|
| SpO₂ | 70.0 % | 100.0 % |
| Resting HR | 20 bpm | 300 bpm |
| HRV SDNN | 1 ms | 300 ms |
| Respiratory rate | 4 /min | 60 /min |
| Steps | 0 | 100,000 |
| Active minutes | 0 | 1,440 |
| Sleep duration | 0 h | 24 h |

### MM-specific — `_get_mm_specific_data`

| PatientRecord field | OMOP table | LOINC |
|---------------------|------------|-------|
| `bone_lesions` | `measurement` / `observation` | phrame-observation `hko:number-of-bone-lesions` (a count bucket) |
| `bone_lesion_presence` | `measurement` / `observation` | phrame-observation `hko:bone-lesions`, legacy `24646-7`, or a count |
| `meets_crab` | `measurement` / `observation` | phrame-observation `hko:meets-crab-criteria`; without one, IMWG 2014 CRAB derived from the record's hemoglobin, calcium, creatinine, clearance or eGFR, and bone lesions |
| `meets_slim` | — | derived from `clonal_plasma_cells`, `kappa_flc`, `lambda_flc`, `kappa_lambda_ratio`; null unless a criterion is met or both are assessed |

### CLL-specific — `_get_cll_data`

| PatientRecord field | OMOP table | Source |
|---------------------|------------|--------|
| `absolute_lymphocyte_count` | `measurement` | LOINC 731-0 |
| `serum_beta2_microglobulin_level` | `measurement` | LOINC 1952-1 / 48094-6 |
| `binet_stage` | `observation` | concept name icontains `binet` |
| `tumor_burden` | `observation` | concept name icontains `tumor burden` |
| `disease_activity` | `observation` | concept name icontains `disease activity` |
| `bone_marrow_involvement` | `observation` | concept name icontains `bone marrow` |
| `hepatomegaly` | `observation` | concept name icontains `hepatomegaly` |
| `splenomegaly` | `observation` | concept name icontains `splenomegaly` |
| `lymphadenopathy` | `observation` | concept name icontains `lymphadenopathy` |
| `btk_inhibitor_refractory` | `drug_exposure` | drug name icontains ibrutinib / acalabrutinib / zanubrutinib |
| `bcl2_inhibitor_refractory` | `drug_exposure` | drug name icontains venetoclax |
| `lymphocyte_doubling_time` | `observation` | concept name icontains `doubling time` |

### Lymphoma-specific — `_get_lymphoma_data`

| PatientRecord field | OMOP table | Source |
|---------------------|------------|--------|
| `flipi_score` | `observation` | concept name icontains `flipi` |
| `gelf_criteria_status` | `observation` | concept name icontains `gelf` |
| `tumor_grade` | `observation` / `measurement` | concept name icontains `tumor grade` |
| `lugano_stage` | `observation` | concept name icontains `lugano` |

### Breast cancer clinical — `_get_bc_clinical_data`

| PatientRecord field | OMOP table | Concept filter |
|---------------------|------------|---------------|
| `peripheral_neuropathy_grade` | `observation` | concept name icontains `peripheral neuropathy` |
| `toxicity_grade` | `observation` | SNOMED 446401000124104 by vocabulary and code (the CTCAE grade finding), or a concept name containing `toxicity grade`, or both `adverse event` and `grade` (#3142) |
| `renal_adequacy_status` | `observation` | concept name icontains `renal adequacy` |

### Infection — `_get_infection_data`

| PatientRecord field | OMOP table | Concept filter |
|---------------------|------------|---------------|
| `infection_status` | `condition_occurrence` | concept name icontains infection / sepsis / fever / pneumonia / covid |
| `infection_type` | `condition_occurrence` | `condition_concept.concept_name` |
| `infection_date` | `condition_occurrence` | `condition_start_date` |

### Prior procedures — `_get_prior_procedures`

| PatientRecord field | OMOP table | Source |
|---------------------|------------|--------|
| `prior_procedures` | `procedure_occurrence` | JSON array of `procedure_concept.concept_name` values, ordered by `procedure_date` |

### Social — `_get_social_data`

| PatientRecord field | OMOP table | Concept name filter |
|---------------------|------------|-------------------|
| `marital_status` | `observation` | icontains `marital` |
| `insurance_type` | `observation` | icontains `insurance` |
| `housing_status` | `observation` | icontains `housing` |
| `annual_household_income` | `observation` | icontains `income` |
| `employment_status` | `observation` | icontains `employment` |
| `caregiver_type` | `observation` | icontains `caregiver` |

### Computed (no additional DB queries)

| PatientRecord field | Source |
|---------------------|--------|
| `bmi` | Derived from `weight` (kg) and `height` (cm): weight / (height/100)² |
| `tp53_disruption` | Nullable boolean: true for qualifying present pathogenic TP53; null otherwise (unknown, not negative) |

---

## The breast cancer cohort

The paper's original submission ran Step 3 on 1,000 Synthea breast cancer patients. That
cohort is still published as `synthea_bc_1000.json` (~249 MB) at Zenodo
[10.5281/zenodo.21430170](https://doi.org/10.5281/zenodo.21430170). Load it into a database of
its own, since Step 3c runs over every patient of a database:

```bash
psql -p 5433 -U postgres -d postgres -c "CREATE DATABASE promop_bench_bc OWNER postgres;"

DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench_bc" SECRET_KEY=dev-only-secret \
  python manage.py migrate --noinput

DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench_bc" SECRET_KEY=dev-only-secret \
  python manage.py import_org_patients --input synthea_bc_1000.json

DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench_bc" SECRET_KEY=dev-only-secret \
  python manage.py benchmark_trial_eligibility --org-slugs synthea-bc --repeat 5
```

This cohort is no longer the reference one: reproduce the paper's figures with the myeloma
cohort of Route A. If you do use it, load the Athena vocabulary first (`load_athena_vocabularies`, see
[concept-mapping.md](concept-mapping.md)). Without it every measurement is stored at
`concept_id=0`, which this cohort cannot be repaired from (it carries no concept definitions),
and the PatientRecord path can populate fewer of the 20 fields than the raw-OMOP path, which
falls back to `*_source_value`. A reader who skipped the vocabulary reported 11 populated
fields on PatientRecord against 14 on raw OMOP (and about 21x instead of ~36x); that gap is
under investigation (#1941) and is not a valid benchmark result. To check the load, use
`organization__slug='synthea-bc'` in the Step 2 snippet: the cohort has 1,000 patients, so the
`Patients` and `disease set` counts are 1,000, while `ECOG set` is 0 by design (no ECOG rows).

The file predates concept definitions, so it takes no `--create-missing-concepts`: it holds no
vocabulary concepts (every concept is 0 after the import), no measurement units and no
`episode` rows. Both paths return the same 14 of the 20 fields on it. The other six are empty
on both: the export has no ECOG, Karnofsky or creatinine-clearance rows, and its platelet,
neutrophil and white-cell results carry no unit, which both paths require. On the machine and
at the code of the Step 3 example three runs gave 23.1x on the means (0.318 ms
against 7.346 ms in the first). Step 3b runs on it with `--org-slugs synthea-bc`; Step 3c does not, since it has
no lines of therapy.

### Generating a breast cancer cohort locally

`generate_import_enrich_synthea_bc` runs the whole pipeline as one command: generate a
breast-cancer Synthea bundle, import it into OMOP under a target org, then run the
breast-cancer enrichment pass so `PatientRecord` can derive its fields from the imported
OMOP rows.

```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench_bc" SECRET_KEY=dev-only-secret \
  python manage.py generate_import_enrich_synthea_bc \
    --count 100 \
    --output /tmp/synthea_bc_100.json \
    --org-slug synthea-bc \
    --seed 20260704 \
    --wipe-existing
```

**What happens:**
- Creates the `synthea-bc` organization (`--wipe-existing` first deletes any existing org of
  that slug and cascades to its patients, so the command is safe to re-run)
- Generates 100 breast-cancer patients as a FHIR R4 Bundle at `--output`
- Imports the bundle through `import_fhir_bundle`, writing OMOP CDM rows
  (`Measurement`, `Observation`, `ConditionOccurrence`, `DrugExposure`, …)
- Runs the enrichment pass, after which the signal chain has derived one `PatientRecord`
  row per patient
- Concept FK values absent from the local `Concept` table resolve to `concept_id=0`; the
  `*_source_value` fields the benchmarks use as fallback are always preserved

**Useful options:**

| Option | Default | Effect |
|--------|---------|--------|
| `--count N` | 100 | Cohort size |
| `--org-slug SLUG` | `synthea-bc` | Org to create and import into |
| `--seed N` | — | Synthea random seed |
| `--jar-path PATH` | — | Location of `synthea-with-dependencies.jar` |
| `--wipe-existing` | off | Delete the target org and its patients before generating |
| `--import-batch-size N` | 1 | Patients per import batch |

This route needs the Synthea JAR: see
[Synthetic patient generation](SYNTHETIC_PATIENT_GENERATION.md) for obtaining
`synthea-with-dependencies.jar`, and pass its location with `--jar-path` if it is not on the
default search path. Parts of the enrichment step are probabilistic (wearable readings,
best-response assignment, some behavioral fields), so regenerating does not reproduce the
published breast cancer cohort value for value.

---

## Running the steps separately

`generate_import_enrich_synthea_bc` is a wrapper, and `generate_import_enrich_synthea_mm` is
one of the same shape (its first stage is `generate_fhir_bundle --disease mm`). To run the
stages of the breast cancer one individually — to import a bundle you already have, for
instance:

```bash
# Generate only
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench_bc" SECRET_KEY=dev-only-secret \
  python manage.py generate_synthea_bc --count 100 --output /tmp/synthea_bc_100.json

# Import an existing FHIR Bundle into OMOP under an org (creates the org if needed)
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench_bc" SECRET_KEY=dev-only-secret \
  python manage.py import_fhir_bundle \
    --file /tmp/synthea_bc_100.json \
    --org synthea-bc \
    --batch-size 10
```

`import_fhir_bundle` also takes `--directory` for a tree of per-patient bundles and
`--start-from N` to resume after a failure.

---

## Troubleshooting

**`No matching patients found` from a benchmark command** — verify the import:
```bash
DATABASE_URL="postgresql://postgres@localhost:5433/promop_bench" SECRET_KEY=dev-only-secret \
  python manage.py shell -c "
from omop_core.models import PatientRecord
print(PatientRecord.objects.filter(organization__slug='synthea-mm').count())
"
```

**High concept remapping count during import** — expected on a fresh DB with
no Athena vocabulary loaded. For the myeloma cohort both benchmark paths fall back to
`*_source_value` and read the same rows. For the breast cancer cohort load the vocabulary
first (see [the breast cancer cohort](#the-breast-cancer-cohort)): without it the two paths
have been seen to populate different numbers of fields.

**Absolute latency differs from the published numbers** — query latency is
hardware- and cache-dependent, and the ratio between the paths moves with the
machine as well (27.7x to 29.4x on the Apple M5 Pro of the examples above). The
paper's Supplementary Appendix B names the environment of its Table 2. Every
run prints its own code revision, database version and machine, and writes
them to the JSON: quote those with any figure you report.

**The ratio changes from run to run** — use the default `--order interleaved`.
With `--order sequential` each path is timed as a block. Measured on the machine above with
the breast cancer cohort, the PatientRecord block then read faster
(0.22 ms on the mean in two runs, against 0.31 to 0.32 ms interleaved) while the
raw-OMOP block did not change, which put the ratio at 32.6x and 31.9x where interleaved runs
gave 23.1x. A run reports its order; do not compare ratios across orders.
