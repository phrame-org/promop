# ProMap Extraction Plan

## Proposed repository description

> AI-powered medical code mapping for OMOP. ProMap gives terminology curators and
> SMEs a focused, purpose-built workspace — separate from clinical record management —
> to map source codes to standard concepts at scale.

## Why

**1. Separation of concerns.** promop has grown large. Clinical record management,
wearable sync, ETL ingest, derivation pipelines, and curator tooling all live in one
codebase. Pulling the mapping surface into its own project makes both codebases smaller,
easier to reason about, and independently deployable.

**2. A direct, safer workspace for mapper SMEs.** Today a terminology curator must log
in to promop — a system that also holds protected patient data. ProMap gives SMEs a
single-purpose tool at `promap.phrame.org` with no exposure to clinical records. Simpler
onboarding, narrower attack surface, clearer role boundaries.

---

ProMap is a standalone, closed-source code-mapping product extracted from promop's curator
tooling. It offers the full "source code → standard OMOP concept" workflow — AI-powered
suggestion, approval pipelines, axis variants, LOINC/SNOMED evidence, analytics, public
voting, wearable mapping — as a deployable web service.

ProMap follows the same pattern as PRism and PROlog: it is a **separate Django + React
project that reads and writes promop's shared PostgreSQL database directly**. No separate
database, no sync layer, no caching, no webhook infrastructure. The database is the
integration point.

---

## 1. Architecture

```
┌─────────────────────────────────────────────────────────┐
│  promop (Render web + worker)                           │
│  - ETL ingest, PatientRecord, derivation, wearables     │
│  - reads SourceCodeConceptMapping for ingest resolution │
│  - keeps its own mapping UI until ProMap is verified    │
└────────────────────────┬────────────────────────────────┘
                         │
              shared PostgreSQL database
              (same DATABASE_URL)
                         │
┌────────────────────────┴────────────────────────────────┐
│  ProMap (separate Render web service)                   │
│  - curator UI: Code to Concept, Concept to Code, etc.   │
│  - Suggest pipeline, approval workflows, analytics      │
│  - reads and writes SourceCodeConceptMapping directly   │
│  - imports omop_core as a dependency                    │
└─────────────────────────────────────────────────────────┘
```

ProMap connects to promop's database with the same `DATABASE_URL`. When a ProMap curator
approves a mapping, the row is written directly to `SourceCodeConceptMapping`. promop's
`code_resolution.py` reads that same row on the next ingest — no event, no sync, no lag.

This is not new: PRism reads aggregated patient data from promop's tables; PROlog reads
survey definitions. ProMap reads and writes the mapping tables. The pattern is proven.

---

## 2. Boundaries

### 2.1 ProMap owns (UI and business logic)

| Layer | Scope |
|---|---|
| **Models** | `SourceCodeConceptMapping`, `SourceCodeAxisVariant`, `MappingSuggestionReview`, `MappingDestinationCandidate`, `ConceptMappingPriority`, `ConceptMappingDone`, `ConceptMappingLock`, `ConceptMappingNote`, `CodeMappingUpload`, `SuggestRun`, `AxisVariantRefresh`, `MappingVoteShare`, `MappingVoteSubmission`, `MappingVoteEmail`, `MappingVote`, `LoincCodeClass`, `ConceptEmbedding`, `RegimenMappingGap` |
| **Services** | Everything under `omop_core/mapping/` and mapping-related services in `omop_core/services/` (suggest, axis variants, loinc axes, snomed, canonical units, co-occurring labs, concept-to-code, facility browse, mapping browse, reverse suggest, table relocation, source vocabularies, mapping votes, wearable mapping export) |
| **API** | All routes under `/code-mappings/`, `/concept-to-code/`, `/public/mapping-votes/`, `/code-mappings/wearables-export/`, `/code-mappings/facility-browse/`, `/code-mappings/vote-shares/`, `/code-mappings/accuracy/` |
| **Frontend** | All files under `CodeMappings/`, `ConceptToCode/`, `FacilityBrowse/`, `MappingHub/`, `MappingAccuracy/`, `EditMappingDialog/`, plus mapping utility files (`mappingSearch.ts`, `mappingLinks.ts`, `destinationSearch.ts`, `codeMappingTypes.ts`, `loincAxes.ts`, `snomed.ts`, etc.) |
| **Vocabulary management** | `load_athena_vocabularies`, `sync_loinc_release`, `build_concept_embeddings`, `refresh_suggest_synonym_terms` |
| **Management commands** | `enqueue_unmapped_source_codes`, `sweep_provisional_rows` (mapping side), `fill_provisional_record`, `seed_wearable_device_mappings` |

### 2.2 Stays in promop

| What | Why |
|---|---|
| `code_resolution.py` and `resolve_source_code` | On the ingest hot path; reads the shared DB tables ProMap writes |
| Re-point jobs (`repoint_jobs.py`, `repoint_clinical_rows`) | Write clinical rows; patient data stays in promop |
| Provisional data sweep (`provisional_sweep.py`) | Reads proposals from shared DB; writes patient_record_provisional |
| PatientRecord derivation | Patient read model |
| `PatientSourceCode` | Patient-scoped inventory |
| Wearable sync, Garmin/Oura/WHOOP | Device data, patient-scoped |
| Clinical tables (Measurement, Observation, etc.) | Patient data |
| `Organization`, `Identity`, `GroupAccess` | Account and tenancy system; ProMap imports these read-only |
| Field mapping reads for derivation | `resolve_lab_code_fields` etc. stay in promop; `FieldConceptMapping` rows are authored in ProMap and read from the shared DB |
| Source-code upload jobs (`source_code_upload_jobs.py`) | Writes `PatientSourceCode` and updates `occurrence_count` on `SourceCodeConceptMapping` via the shared DB |

### 2.3 Shared (same tables, accessed by both)

| Table | promop reads/writes | ProMap reads/writes |
|---|---|---|
| `SourceCodeConceptMapping` | reads for ingest resolution; `occurrence_count` updated by upload jobs | full CRUD by curator |
| `FieldConceptMapping` | reads for derivation | authored by curator |
| `Concept`, `ConceptSynonym`, etc. | reads | reads; vocabulary load also writes |
| `LoincCodeClass` | reads | writes (vocabulary load) |
| `ConceptEmbedding` | reads (vector search) | writes (embedding build) |
| `SuggestRun` | — | writes |
| `SourceCodeAxisVariant` | reads (`resolve_source_code_variant`) | full CRUD |
| `MappingVote*` | — | full CRUD |

---

## 3. How ProMap references promop's models

ProMap imports `omop_core` from promop as a Python dependency, the same way PROlog imports
`prolog_surveys`. Options in order of preference:

**Option A — pip install from GitHub (recommended for closed source)**

ProMap's `requirements.txt`:
```
omop-core @ git+https://github.com/phrame-org/promop.git@main#subdirectory=omop_core_pkg
```
`omop_core_pkg/` is a thin wrapper that packages `omop_core` as an installable library.
ProMap's `INSTALLED_APPS` includes `omop_core`; migrations run from promop (the owner).

**Option B — shared git submodule**

promop's `omop_core/` is a git submodule in ProMap. Simpler but couples the release cycle.

**Option C — same Django project, separate app**

ProMap is a Django app (`promap`) within promop's project, served by a separate Render web
service pointing at the same codebase. Fewest moving parts; least separation. Suitable for
the initial phases before ProMap is fully independent.

**Migration ownership:** Regardless of option, **promop owns and runs all migrations**
for the shared tables. ProMap never runs `migrate` on shared tables. If ProMap needs a
new column on a shared table, the migration lives in promop's `omop_core/migrations/`.

---

## 4. Deployment

ProMap is a separate Render web service (`promap`) on the same DATABASE_URL as promop.
It runs its own gunicorn with its own frontend build. It has no worker of its own initially;
Celery tasks (Suggest, embedding build, re-point) are queued to promop's broker and consumed
by promop's worker (`promop-worker`). ProMap registers its tasks in promop's Celery app.

```
Render services (shared DB):
  promop          (branch main)   ← existing production
  promop-worker   (branch main)   ← existing worker; also runs ProMap tasks
  promap          (branch main of promap repo) ← new
```

If Celery task isolation becomes a concern later, ProMap gets its own worker. For now one
worker is simpler.

---

## 5. What ProMap adds (new tables in the shared DB)

ProMap needs a small number of its own tables that do not exist in promop. These live in
the shared DB but are owned by ProMap's migrations. They concern ProMap's product layer,
not promop's clinical data:

- **`ProMapSession`** (optional): if ProMap has its own auth flow distinct from promop's
  `Identity`, it needs session / API-key rows. If ProMap reuses promop's `Identity`
  (simplest), this is not needed.
- **`ProMapAuditLog`**: ProMap-side curator actions that need an audit trail independent
  of promop's `RecordRevision` (which is patient-data-scoped).

Whether these are needed depends on how ProMap handles authentication (see §7, open
questions). For the initial phases, ProMap reuses promop's `Identity` / `GroupAccess`
and adds nothing new.

---

## 6. Phased Plan

The rule: **promop's code mapping capabilities are not removed until ProMap is fully
verified**. promop and ProMap coexist on the same DB; the same mapping rows power both.

### Phase 0 — ProMap scaffolding (2–3 weeks)

**Goal:** A runnable ProMap Django + React project, talking to the shared DB, showing
the curator UI with live data.

1. Create the `promap` GitHub repository (private, under phrame-org).
2. Bootstrap Django project using Option C (a Django app within promop's project,
   served separately). This avoids packaging friction in Phase 0.
3. Copy the mapping service files and API views from promop into `promap/`. Do not
   delete them from promop yet.
4. Copy the frontend mapping components into ProMap's frontend package.
5. Configure a new Render service `promap-staging` pointing at `STAGING_DATABASE_URL`.
6. ProMap's curator UI should load with live mapping data from staging.
7. Run the curator smoke test against ProMap standalone.

**Exit criterion:** A curator can open ProMap's UI, search codes, run Suggest, and approve
a mapping. The approval is visible in promop's UI because it's the same DB row.

---

### Phase 1 — Feature parity and test coverage (3–4 weeks)

**Goal:** ProMap passes all of promop's mapping-related tests.

1. Port all mapping tests from `tests/test_mapping_*.py`, `patient_portal/tests.py`
   mapping sections, and `frontend/src/components/CodeMappings/**/*.test.tsx` into
   ProMap.
2. ProMap's CI runs these tests against a test DB cloned from the shared schema.
3. Identify any mapping feature that relies on patient-data models in ways that need
   abstraction (co-occurring labs is the most likely candidate — see §7).
4. Confirm Suggest pipeline runs end-to-end on ProMap: UMLS bridge, lexical retrieval,
   vector retrieval, Jev ranker, auto-approval.
5. Confirm wearable mapping tab, public voting, accuracy analytics all work.

**Exit criterion:** ProMap CI is green. No features missing vs. promop's mapping surface.

---

### Phase 2 — Harden and promote (2–3 weeks)

**Goal:** ProMap is the preferred curator entry point; promop's mapping UI stays as fallback.

1. Update promop's mapping pages to link to ProMap's URL as the canonical location.
2. Keep promop's own mapping API alive (same DB, no conflict). Curators can use either.
3. Run ProMap on production (`promap` Render service, `DATABASE_URL` = production).
4. Monitor for divergence or unexpected coupling.

**Exit criterion:** Curator team uses ProMap daily for 2+ weeks with no issues.

---

### Phase 3 — Remove promop's mapping UI and API (2–3 weeks)

**Goal:** promop no longer serves the curator interface; ProMap is the sole entry point.

Only after Phase 2 is verified:

1. Remove from promop:
   - `frontend/src/components/CodeMappings/`, `ConceptToCode/`, etc.
   - Mapping API views and URL registrations
   - Mapping management commands (`enqueue_unmapped_source_codes`,
     `refresh_suggest_synonym_terms`, `build_concept_embeddings`, `fill_provisional_record`,
     `seed_wearable_device_mappings`) — these move to ProMap
   - Mapping services that ProMap now owns exclusively
2. Keep in promop (they read the shared DB tables ProMap writes):
   - `code_resolution.py` and `resolve_source_code`
   - `repoint_jobs.py`
   - `provisional_sweep.py`
   - `axis_variants.py` (the `resolve_source_code_variant` read path)
   - `source_code_upload_jobs.py` (updates `occurrence_count` on shared tables)

**Exit criterion:** `git grep` for removed components returns zero hits in promop. All
patient-data tests pass. ProMap is the sole curator UI.

---

## 7. Role model

ProMap reuses promop's shared `Identity` and `GroupAccess` tables. Accounts and org
membership are created in promop and read by ProMap — no second identity store.

The login gateway enforces project scope: analysts hold a `GroupAccess` row in the
shared DB but **cannot log into promop**. They log into ProMap only. This means the
two projects' different approval rules never surface to the same user, so there is no
behavioural conflict.

| Role | ProMap permissions |
|---|---|
| `org_admin` | propose, approve, manage invitations (same as promop) |
| `analyst` | propose and **approve** (broader than promop's analyst, which is propose-only) |
| `doctor` | propose only |

ProMap's permission helpers (`_can_approve_mappings`, `_can_manage_mappings`) are
implemented fresh in ProMap's own codebase; they are not imported from promop. The
divergence — analysts can approve in ProMap but not in promop — is enforced by which
app the user can reach, not by DB-level role differences.

---

## 8. Open Questions

1. **Co-occurring labs.** `co_occurring_labs.py` reads `PatientSourceCode` (patient data
   that stays in promop). ProMap running against the shared DB can read these tables
   directly — patient data access controls permitting. The question is whether ProMap
   should have read access to patient tables at all, or whether co-occurring labs should
   be served by promop's API and embedded in ProMap's UI via iframe or API call. Simplest
   path: ProMap reads these tables directly (same DB, same ORM).

2. **Celery tasks.** ProMap's Suggest runs and embedding builds are queued to promop's
   broker and consumed by promop's worker. This means promop's worker must have ProMap's
   code installed. If ProMap is a Django app within promop (Option C), this is automatic.
   If ProMap is a separate package, promop's worker's Docker image must include it.

3. **ProMap's own schema migrations.** If ProMap ever needs new tables (audit log,
   ProMap-specific settings), who runs those migrations? Options: (a) they live in
   promop's `omop_core/migrations/` and are deployed with promop; (b) ProMap runs its
   own migrations on startup via its own Django app. Option (b) is cleaner for
   separation. The shared tables always stay in promop's migrations.

---

## 8. What Does Not Change

The following are explicitly **not** in scope for ProMap extraction and require no
modification:

- `code_resolution.py` — stays in promop, reads same DB tables
- `repoint_jobs.py` — stays in promop
- `provisional_sweep.py` — stays in promop
- `source_code_upload_jobs.py` — stays in promop
- All clinical table models — stay in promop
- `PatientRecord` derivation — stays in promop
- Wearable sync services — stay in promop
- `PatientSourceCode` — stays in promop
- `FieldConceptMapping` reads for derivation — stays in promop

No new abstractions, no interfaces, no caches. ProMap and promop share a database.

---

## 9. Performance: Move Vector Retrieval to HNSW

The current vector retrieval in `semantic_candidates()` does an **exact cosine scan** over
all 1.5M rows of `ConceptEmbedding` using pgvector's `<=>` operator. It costs ~0.3s per
code. Switching to an **HNSW (Hierarchical Navigable Small World) approximate nearest-
neighbour index** cuts this to ~5–15ms per code — a 20–50× speedup.

### What to do

```sql
-- Drop the existing exact index (if any) and create an HNSW index.
-- m=16, ef_construction=64 are pgvector defaults; tune upward for better recall.
CREATE INDEX CONCURRENTLY ix_concept_embedding_hnsw
    ON concept_embedding
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
```

```python
# In semantic_candidates(), set ef_search before the query to control recall/speed trade-off.
# 40 is the pgvector default; 100 gives better recall at modest extra cost.
cursor.execute("SET LOCAL hnsw.ef_search = 100")
```

A Django migration wraps the `CREATE INDEX CONCURRENTLY` via `SeparateDatabaseAndState` so
it does not block the table during the build (~10–20 minutes on 1.5M rows).

### Trade-offs

| | Exact (current) | HNSW |
|---|---|---|
| Latency per code | ~300ms | ~5–15ms |
| Recall | 100% | ~95–98% (tunable via `ef_search`) |
| Index build time | — | ~10–20 min, non-blocking |
| Index size | — | ~3–6 GB additional |
| Re-build needed when | — | New embeddings added (incremental insert supported by pgvector ≥0.6) |

Recall loss at 95–98% means 2–5% of Suggest runs miss the optimal vector candidate. The
UMLS bridge, lexical trigram retrieval, and curator priority already cover most of those
cases. The ranker (Jev / cross-encoder) sees a merged pool from all retrieval paths, so a
missed vector candidate rarely changes the final answer.

### When to do this

Phase 1 of the ProMap extraction (§6, feature parity). ProMap owns vocabulary management
including `ConceptEmbedding`, so the migration and the `ef_search` setting live in ProMap.
The index is on the shared DB; both ProMap's Suggest and any future promop vector reads
benefit automatically.

---

*Last updated: 2026-12-16*
