# Disease catalog identity and the unsupported contract (#3098)

This is the engineering decision for the therapy, outcome, relevance and trial
consumers of the disease vocabulary while the 25-disease taxonomy is built
(#2968). It does not add the Phase 2 schema (`Disease.taxonomy_code`,
`DiseaseAlias`, `DiseaseCategoryChoice.selectable/published`); it fixes the
identity rule the existing consumers use so Phase 2 can replace the resolver
without changing an answer.

## Identity is exact

A disease value resolves to one catalog code by an **exact** legacy spelling
(`BC`, `MM`, `FL`, `CLL`, `MCL`, `DLBCL`, `Other`, and the six titles), or by an
exact `Disease.code` / `Disease.title`. There is no substring match and the
legacy `DiseaseCategoryMapping` is **not** a catalog identity source.

The 25-disease list splits `MM`, `FL` and `CLL` into finer diagnoses:
`Smoldering Multiple Myeloma`, `Monoclonal Gammopathy of Undetermined
Significance`, `Plasma Cell Leukemia`, `Follicular Large B-Cell Lymphoma`,
`Monoclonal B-Cell Lymphocytosis, CLL-Type` and the rest. A legacy row that
files one of those under `MM`/`FL`/`CLL` is a category suggestion, not evidence
that the subtype has the parent's regimens or outcomes. Those three categories
are listed in `omop_core/services/disease_taxonomy.py` as
`UNSAFE_CATEGORY_PROMOTIONS`; the catalog and relevance resolvers do not follow
them. A category the list does **not** split (`BC`, `MCL`, `DLBCL`, an
installation's own category) still resolves through its legacy spelling, so the
135 seeded names and the General-tab picker keep working.

Two things are deliberately still on the legacy path until their phase:

- **Derivation** (`_canonicalize_disease`) still rewrites a legacy name to its
  parent, so a record already flattened to `Multiple Myeloma` is an MM record
  and keeps the MM catalog. Phase 7 performs the clinically approved identity
  correction; this contract governs a record whose `disease` already names the
  subtype.
- **The Disease tab's field profile** (`record_category`) still uses the legacy
  category until Phase 4 rewrites the scopes, so an SMM record can show the MM
  section while its catalog/relevance set is empty. That is the known Phase 4
  gap, not a second identity rule.
- **A condition-derived secondary cancer** is still canonicalized by
  derivation, so a PCL condition becomes the `multiple-myeloma` key. The
  relevance reader drops the primary's own legacy parent from the secondary set
  (so a PCL primary does not get MM back), but a genuinely distinct parent
  cancer on the same record is not distinguishable until Phase 7; that
  correction is the Phase 7 audit, not a new identity rule.

`Disease.code` and every primary key stay as they are. The 19 new codes are the
proposal in `docs/disease_taxonomy_codes.csv` in the Phase 1 artifact (#3064;
that file is not on this branch yet):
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
| Supportive therapy write | `POST /api/v1/supportive-therapies/` | `400` with `"Select an available supportive therapy for this disease."` (the existing wording) |
| Relevance | `GET /api/v1/relevance/?disease=…`, the writable-fields read, and the signal write | no disease set; the signal write is `400 "Unsupported disease …"` |
| Trial matching | the trial row's `disease` | the record's own string. A record whose `disease` names the subtype does not match the parent trial string. A record already flattened to `Multiple Myeloma` by derivation still matches MM; see the Phase 7 caveat above. No trial key exists for the 19 new diseases until Phase 5/6. |

An absent disease (`''`/`null`) is not a diagnosis: outcomes keep the default
catalog because a line can be authored before the record names one, and the
regimen list is unfiltered only when the caller sent no `disease`.

The empty answer is the contract. A client must show that it is empty and offer
the manual route, not render a blank picker.

## The two UI surfaces

Both ask with the exact diagnosis. The patient-record read carries
`disease_catalog_code`, the code the server's own resolver returned (null when
unsupported), and `frontend/src/api/therapyContext.ts::diseaseToDiseaseCode`
takes it first. Without that field (an older host payload), the helper resolves
the six exact spellings; a named diagnosis not resolved is unsupported, and the
category tab (`diseaseType`) is used only when no diagnosis is named.

- **Standalone Treatment tab / dialog** — with no disease code the planned
  picker is disabled, the dialog says "No disease-specific regimens are
  available for this diagnosis yet. Search all regimens instead." and the
  search-all route stays available.
- **Federated store** (`patientFormStore`) — an unsupported diagnosis sets
  `options: []` and `options_note: "No disease-specific planned therapies are
  available for this diagnosis yet."`; it does not ask `/v1/therapy-regimens/`
  with the parent code.

Tests: `tests/test_disease_catalog_unsupported.py` (resolver, outcomes,
regimens, relevance, both API mounts), `tests/test_disease_category_mapping.py`,
`tests/test_disease_profiles.py`, `frontend/src/api/therapyContext.test.ts`,
`frontend/src/federation/patientFormStore.test.ts`,
`frontend/src/components/PatientInfo/TherapyLineDialog.test.tsx`.

## What is deliberately not here

- `Disease.taxonomy_code`, `DiseaseAlias`, `DiseaseCategoryChoice.selectable`
  and the Phase 2 seed: separate phase.
- The Phase 2 seed/FK/M2M survival test (`Disease` PKs, regimen FKs, outcome
  M2Ms): it belongs with that migration.
- Clinical decisions on names, progression and catch-all precedence: #3097 and
  #3099.
- Re-curating the 19 new diseases' regimens: the ticket records
  supported/unsupported, not the full catalog.
