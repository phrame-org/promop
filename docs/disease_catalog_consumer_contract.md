# Disease catalog identity and the unsupported contract (#3098)

This is the engineering decision for the therapy, outcome, relevance and trial
consumers of the disease vocabulary while the 25-disease taxonomy is built
(#2968). Phase 2 has merged on `cb-v2` (#3420, migrations
`0435_disease_taxonomy_phase2` / `0436_seed_disease_taxonomy_phase2`), so the
per-name targets below are derived from the shipped reviewed
`omop_core/data/disease_taxonomy_v1.json` / `docs/disease_taxonomy_crosswalk.csv`
instead of a frozen Phase 1 table. The consumer answers keep the exact identity
rule below.

## Identity is exact

A disease value resolves to one catalog code by an **exact** legacy spelling
(`BC`, `MM`, `FL`, `CLL`, `MCL`, `DLBCL`, and the six titles), by an exact
`Disease.code` / `Disease.title`, or by a **reviewed per-name target** from
`docs/disease_taxonomy_crosswalk.csv` (the Phase 1 dispositions in
`docs/disease_taxonomy_code_dispositions.md`). There is no substring match and
the legacy `DiseaseCategoryMapping` is **not** a catalog identity source: a
curator mapping row never promotes a name on its own. `Other` is a sentinel:
`disease_code('Other')` still returns `'Other'` for legacy callers, but
`catalog_code` returns `None` and no disease-specific catalog is served.

The per-name targets are in `omop_core/services/disease_taxonomy.py`:

- **Therapy and outcomes** resolve a reviewed diagnosis target (`dx-*`) to the
  proposed `Disease.code` in `docs/disease_taxonomy_codes.csv`. A name is
  supported when its code is one of the six catalog-backed codes or its exact
  `Disease` row has a `DiseaseTherapyRegimen` or `TherapyOutcome` link.
- **Relevance and explicit `writable-fields/?disease=` reads** resolve a
  reviewed category target: the legacy category for the six existing diseases,
  the taxonomy category for a new diagnosis (only when that category exists),
  or an installation category from the crosswalk (`PC`, `LEU`) even when there
  is no `dx-*` and therefore no therapy catalog.
- **Context-only history/risk spellings, `needs_review` spellings and
  unreviewed names have no target and never promote**, even when a
  `DiseaseCategoryMapping` row files them under a category. The General-tab
  picker keeps listing all 136 normalized seeded names (141 spellings minus
  the five case-only pairs); the Disease tab's `record_category` keeps its
  legacy lookup through Phase 3/4.

The 25-disease list splits `MM`, `FL` and `CLL` into finer diagnoses:
`Smoldering Multiple Myeloma`, `Monoclonal Gammopathy of Undetermined
Significance`, `Plasma Cell Leukemia`, `Follicular Large B-Cell Lymphoma`,
`Monoclonal B-Cell Lymphocytosis, CLL-Type` and the rest. Those names resolve
only to their own reviewed target (for example `dx-smm`, `dx-pcl`,
`dx-flbcl`), never to the parent's catalog or relevance set. A reviewed
remission or grade alias whose target is still the parent (`Multiple myeloma
in remission`, `Follicular lymphoma grade 3a`, `Chronic lymphoid leukemia in
remission` to their reviewed `dx-*` parent) does resolve to that parent by
name; the split diagnoses themselves do not.

`DLBCL` is resolved by its reviewed exact spellings (`DLBCL`, `Diffuse large
B-cell lymphoma`, `dx-dlbcl`), not by its category: the large B-cell family is
split (`PMBCL`, `HGBL`, `LBCL`, `FLBCL`) and `DiseaseCategoryMapping` is
curator-editable, so a non-exact DLBCL name gets no DLBCL catalog and no
relevance set. The approved #3097 dispositions now apply: the 88 `Diffuse large
B-cell lymphoma.activated B-cell subtype [Likelihood] in Tissue` strings remain
context only (LOINC assessment, not a confirmed DLBCL diagnosis), while
`Follicular lymphoma grade 3b` resolves to `dx-flbcl` (`C7192`). The approved
code corrections are `C4665` for `dx-pcn` and `C3457` for `dx-bcl-nos`; legacy
internal `C2987`/`C4872`/`C5105` stay keys and are not clinical terminology
aliases.

Three things are deliberately still on the legacy path until their phase:

- **Derivation** (`_canonicalize_disease`) still rewrites a legacy name to its
  parent, so a record already flattened to `Multiple Myeloma` is an MM record
  and keeps the MM catalog. Phase 7 performs the clinically approved identity
  correction; this contract governs a record whose `disease` already names the
  subtype. This is why a derived record can bypass the exact subtype resolver
  until Phase 7.
- **The Disease tab's field profile** (`record_category`) still uses the legacy
  category until Phase 4 rewrites the scopes, so an SMM record can show the MM
  section while its catalog/relevance set is empty. That is the known Phase 4
  gap, not a second identity rule.
- **Derived episode and line slugs** still come from `_canonicalize_disease`,
  so a PCL line or episode can carry the `multiple-myeloma` slug until Phase 7.
  Patient relevance reads the raw condition names, not the derived slugs: a
  PCL-only record gets no set, while a PCL record with a genuine MM condition
  still resolves `MM`.

Unreviewed ordinary spellings (for example `Triple negative breast cancer`,
`HER2-positive breast cancer`, `Infiltrating duct carcinoma of left breast`,
`Chronic lymphoid leukemia`, `Mantle cell lymphoma in remission`) fail closed:
they keep no parent catalog or relevance set until a reviewed alias is added.
Adding such aliases is a clinical/crosswalk change, not a resolver change.

`Disease.code` and every primary key stay as they are. The 19 new codes are the
proposal in `docs/disease_taxonomy_codes.csv` in the Phase 1 artifact (#3064):
six existing codes unchanged, 19 NCIt candidates or documented `LOCAL-*` keys,
and lung `C4872`, colorectal `C5105` and `other` uncategorised, inactive and
legacy-only. The terminology lookup is owned by Leo (`@LeoMo42`); clinical
equivalence remains #3097/#3099. `C2987` keeps the title `CLL` for the therapy
natural key and its existing records; `Chronic Lymphocytic Leukemia` becomes a
display alias in Phase 2 after a collision check (no other row holds that title).

## Supported means "has a catalog"

A disease is supported when it is one of the six catalog-backed codes, or when
its exact `Disease` row has at least one `DiseaseTherapyRegimen` or
`TherapyOutcome` link. Every
other exact diagnosis is **explicitly unsupported**: it gets an empty answer,
never a parent's catalog and never the unscoped defaults by accident.

| Consumer | Request | Answer for an unsupported diagnosis |
|---|---|---|
| Regimens (both mounts) | `GET /api/v1/therapy-regimens/?disease=…&round=…` and the packaged `/federation/v1/therapy-regimens/` | `200 []`; no `DiseaseCategoryMapping` promotion |
| Outcomes (both mounts) | `GET /api/v1/therapy-outcomes/?disease=…` and `/federation/v1/therapy-outcomes/` | `200 []`; no global defaults for a named unsupported diagnosis |
| Supportive therapy write | `POST /api/v1/supportive-therapies/` | `400` with a `regimen_code` error: `"Select an available supportive therapy for this disease."` (the existing wording) |
| Relevance, explicit disease | `GET /api/v1/relevance/?disease=…` | `400` with a `disease` error string: `"Unsupported disease '<name>'. Supported: …"` |
| Relevance, by patient | `GET /api/v1/relevance/?person_id=…` | `200` with `version`, `person_id`, and empty `diseases`/`concepts`/`unmapped_fields` only when no disease on the record resolved; a supported secondary still returns its set |
| Writable fields, explicit disease | `GET /api/v1/patient-records/writable-fields/?disease=…` | `400` with a `detail` string: `"Unknown disease '<name>'. Choose from the Disease Categories: …"` |
| Relevance signal write | `POST /api/v1/relevance/signals/` | `400` with an index-keyed per-row error object, e.g. `{"1": {"disease": ["Unsupported disease '<name>'."]}}` when row index 1 fails |
| Trial matching | the trial row's `disease` | the record's own string. A record whose `disease` names the subtype does not match the parent trial string. A record already flattened to `Multiple Myeloma` by derivation still matches MM; see the Phase 7 caveat above. No trial key exists for the 19 new diseases until Phase 5/6. |

Relevance is category-supported, not catalogue-supported: every
`DiseaseCategoryChoice` except `Other` is relevance-supported, including an
installation category (`PC`, `LEU`), and an empty extension is a valid set. An
explicit name that resolves to no category is the `400` above. `PC` keeps its
own field memberships; `LEU` has none.

An absent disease (`''`/`null`) is not a diagnosis: outcomes keep the default
catalog because a line can be authored before the record names one, and the
regimen list is unfiltered only when the caller sent no `disease`. `Other` is
the sentinel, not an unsupported diagnosis: it keeps the default outcomes and
gets no disease-specific planned or supportive catalog; the UI says so rather
than asking the user to select a disease.

The empty answer is the contract. A client must show that it is empty and offer
the manual route, not render a blank picker.

## The two UI surfaces

Both ask with the exact diagnosis. The patient-record read carries
`disease_catalog_code` and `disease_catalog_for`: the code the server's own
resolver returned (null when unsupported) and the disease text it describes.
`frontend/src/api/therapyContext.ts::diseaseToDiseaseCode` takes the code only
while `disease_catalog_for` matches the current `disease`, so an unsaved edit
cannot reuse the previous diagnosis's code. A code without
`disease_catalog_for` is ignored: a code-only payload cannot prove which
diagnosis it belongs to. Without the fields (an older host payload), the helper
resolves the six exact spellings; a named diagnosis not resolved is unsupported,
and the category tab (`diseaseType`) is used only when no diagnosis is named.

- **Standalone Treatment tab, planned picker** — with no disease code the
  picker is disabled; `Other` and a named unsupported diagnosis share the
  "No disease-specific planned therapies are available for this diagnosis
  yet." state, and a blank disease asks the user to select one.
- **Standalone therapy-line dialog** — a named unsupported diagnosis says "No
  disease-specific regimens are available for this diagnosis yet. Search all
  regimens instead." and the search-all route stays available. `Other` and a
  blank disease say "No disease identified — search by name instead." because
  neither is a diagnosis; `Other` keeps the default outcomes.
- **Federated store** (`patientFormStore`) — an unsupported diagnosis, and the
  `Other` sentinel, set `options: []`, `writable: false`, `retryable: false`
  and `options_note: "No disease-specific planned therapies are available for
  this diagnosis yet."`; neither asks `/v1/therapy-regimens/` with the parent
  code. A blank disease keeps the "Select a disease…" wording.

Tests: `tests/test_disease_catalog_unsupported.py` (resolver, outcomes,
regimens, relevance, writable fields and signals over HTTP, both API mounts;
FLBCL, SMM and PCL; reviewed per-name targets versus context-only, unreviewed
and `needs_review` names; exact versus non-exact DLBCL; PCL-only and PCL+MM
patient relevance; the serializer list-read query count),
`tests/test_disease_category_mapping.py`, `tests/test_disease_profiles.py`,
`frontend/src/api/therapyContext.test.ts`,
`frontend/src/federation/patientFormStore.test.ts`,
`frontend/src/components/PatientInfo/TherapyLineDialog.test.tsx`.

## What is deliberately not here

- Derivation/patient identity correction (`_canonicalize_disease`) and
  migration of already-flattened records: Phase 7, clinically approved
  correction.
- Field-scope rewrite and breast backfill: #3099 / Phase 4; the field profile
  stays on the legacy category meanwhile.
- Clinical decisions on progression/second primary and remaining catch-all
  precedence: #3099.
- Re-curating the 19 new diseases' regimens: this contract records
  supported/unsupported, not the full catalog.
- ETL readiness for unsupported diagnoses with outcomes: a bulk import with an
  outcome for a diagnosis that has no catalog is refused (400, naming the
  line) by contract; the ETL feed must not send such outcomes until a catalog
  exists.
