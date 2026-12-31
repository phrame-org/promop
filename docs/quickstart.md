# Quickstart: Load and Query Patient Data

This tutorial walks you through generating synthetic FHIR patients, importing them into PRomop,
and querying the resulting `PatientRecord` projections via the API.

**Prerequisites:** local setup complete — database created and the full Athena
vocabulary loaded. The order is required: migrate `omop_core` through `0200`,
load the full Athena release, then apply the remaining migrations. Migration
`0201` seeds phrame-labs-to-loinc mappings and cannot safely run before its LOINC
concepts exist. See the [README](../README.md) and
[vocabulary guide](vocabularies.md) for the exact commands.

---

## 1. Load the full Athena vocabulary, then finish migrations

For a fresh clinical or production database, use this order. Do not substitute
the retired `seed_omop_concepts` development fixture for a full Athena load.

```bash
DATABASE_URL="postgresql://postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py migrate omop_core 0200 --noinput

DATABASE_URL="postgresql://postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py load_athena_vocabularies --gdrive

DATABASE_URL="postgresql://postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py migrate --noinput
```

## 2. Create an admin user and start the backend

`import_fhir_bundle` (step 5) and the API both need a staff user. `setup_admin` creates one from
`ADMIN_EMAIL` and `ADMIN_PASSWORD`; the examples below use these values.

```bash
DATABASE_URL="postgresql://postgres@localhost:5432/promop_dev" DEBUG=True \
  ADMIN_EMAIL=admin@example.com ADMIN_PASSWORD=secret \
  .venv/bin/python manage.py setup_admin
```

Then start the server, and leave it running while you work in a second terminal:

```bash
DATABASE_URL="postgresql://postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py runserver
```

The API is now available at `http://localhost:8000/api/v1/`.

---

## 3. Generate a synthetic FHIR bundle

PRomop ships a generator that produces realistic FHIR R4 Bundles for multiple disease types.
Start with 10 multiple myeloma patients:

```bash
DATABASE_URL="postgresql://postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py generate_fhir_bundle \
    --disease mm \
    --count 10 \
    --seed 42 \
    --output /tmp/mm_bundle.json
```

The `--seed` flag makes the run reproducible — remove it to get a different set each time.

Each generated patient includes demographics, lab values (CBC, chemistry panel, beta-2
microglobulin, LDH), disease staging (ISS/R-ISS), therapy history, and biomarker results.

Other supported diseases:

```bash
# Follicular lymphoma
.venv/bin/python manage.py generate_fhir_bundle --disease fl   --count 10 --output /tmp/fl_bundle.json

# Breast cancer
.venv/bin/python manage.py generate_fhir_bundle --disease breast-cancer --count 10 --output /tmp/bc_bundle.json
```

---

## 4. Inspect the bundle (optional)

The output is a standard FHIR R4 Bundle. Each patient contributes a `Patient` resource plus
`Observation`, `Condition`, `MedicationStatement`, and `Procedure` resources:

```bash
# Count resource types in the bundle
python3 -c "
import json, collections
b = json.load(open('/tmp/mm_bundle.json'))
counts = collections.Counter(e['resource']['resourceType'] for e in b['entry'])
for rt, n in sorted(counts.items()):
    print(f'  {rt}: {n}')
"
```

Expected output for 10 patients:
```
  Condition: 10
  Encounter: 10
  MedicationStatement: ~20-30
  Observation: ~150-250
  Patient: 10
  Procedure: ~10-20
```

---

## 5. Import the bundle

`import_fhir_bundle` loads the FHIR data directly into OMOP tables, bypassing HTTP timeouts.
Specify an organization slug — it is created automatically if it does not exist:

```bash
DATABASE_URL="postgresql://postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py import_fhir_bundle /tmp/mm_bundle.json \
    --org demo-org \
    --batch-size 5 \
    -v 2
```

The `-v 2` flag prints a per-patient summary showing how many measurements, drug exposures,
and episodes were written:

```
Patient 1/10 — Smith, Jane
  Measurements: 24   DrugExposures: 3   Episodes: 2
Patient 2/10 — Johnson, Robert
  Measurements: 31   DrugExposures: 4   Episodes: 3
...
Done. Imported 10 patients into org 'demo-org'.
```

After each batch, PRomop automatically:
1. Writes OMOP records: `Person`, `Measurement`, `DrugExposure`, `Episode`, `EpisodeEvent`
2. Runs `refresh_patient_record` to rebuild the `PatientRecord` projection for each patient
3. Runs `infer_lot_for_person` to derive structured therapy lines

---

## 6. Verify in the admin UI

Open `http://localhost:8000/admin/` and log in with the admin user from step 2.

Navigate to **Omop Core → Patient records** to see the imported records. Each row is a
`PatientRecord` — click any patient to see the full projection: demographics,
staging, lab values, therapy lines, and biomarkers all in one place.

---

## 7. Query via the API

### Browse interactively

Open `http://localhost:8000/api/v1/docs/` — the Swagger UI lets you explore and call every
endpoint without writing any code.

### Sign in

The API does not accept a username and password on each request unless the server runs with
`ENABLE_BASIC_AUTH=true`. Sign in once and reuse the session cookie:

```bash
curl -s -c cookies.txt -H 'Content-Type: application/json' \
  -d '{"username": "admin@example.com", "password": "secret"}' \
  http://localhost:8000/api/v1/auth/login/
```

### Fetch the patient list

```bash
curl -s -b cookies.txt \
  http://localhost:8000/api/v1/patient-records/ | python3 -m json.tool | head -60
```

The response is a JSON array. A row looks like this (abridged; values vary):

```json
{
  "person_id": 2,
  "organization_slug": "demo-org",
  "disease": "Multiple Myeloma",
  "stage": "R-ISS III",
  "age": 67,
  "ecog_performance_status": 1,
  "therapy_lines_count": 2,
  ...
}
```

### Filter by disease or org

```bash
# All multiple myeloma patients
curl -s -b cookies.txt \
  "http://localhost:8000/api/v1/patient-records/?disease=Multiple+Myeloma"

# Patients in a specific org
curl -s -b cookies.txt \
  "http://localhost:8000/api/v1/patient-records/?org=demo-org"
```

### Retrieve a single patient record

The full record, with labs, staging and therapy lines, is addressed by the `person_id` from the
list:

```bash
curl -s -b cookies.txt \
  http://localhost:8000/api/v1/patient-records/2/
```

---

## 8. Try another disease

Repeat steps 3–5 with a different disease type to see multiple cohorts side by side:

```bash
DATABASE_URL="postgresql://postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py generate_fhir_bundle \
    --disease fl --count 10 --seed 42 --output /tmp/fl_bundle.json

DATABASE_URL="postgresql://postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py import_fhir_bundle /tmp/fl_bundle.json \
    --org demo-org --batch-size 5

# Now query across both disease types
curl -s -b cookies.txt \
  "http://localhost:8000/api/v1/patient-records/" | python3 -c "
import json, sys
for p in json.load(sys.stdin):
    print(p['person_id'], p['disease'], '-', p['stage'])
"
```

---

## What just happened

The import pipeline mirrors what PRomop does with real EHR data:

```
FHIR Bundle (generated or from an EHR)
        │
        ▼  import_fhir_bundle / upload_fhir endpoint
OMOP tables — Measurement, ConditionOccurrence, DrugExposure, Episode
        │
        ▼  post_save signal chain (automatic)
PatientRecord — 300+ column projection, one row per patient
        │
        ▼
REST API  /api/v1/patient-records/
```

The `PatientRecord` projection is what makes eligibility queries fast: a 20-criterion
search that requires 27–39 joins over raw OMOP runs as a flat predicate over a single table.

---

## Next steps

- **Full API reference:** [API_SURFACE.md](API_SURFACE.md)
- **LOINC / SNOMED / HemOnc concept mapping:** [docs/concept-mapping.md](concept-mapping.md)
- **Synthetic data options:** [SYNTHETIC_PATIENT_GENERATION.md](SYNTHETIC_PATIENT_GENERATION.md)
- **Research background:** [paper.md](../paper.md)
- **Deployment to Render:** [README.md § Deployment](../README.md#deployment-render)
