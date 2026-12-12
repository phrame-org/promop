# Disease catalog identity and the unsupported contract (#3098)

This is the engineering decision for the therapy, outcome, relevance and trial
consumers of the disease vocabulary while the 25-disease taxonomy is built
(#2968). It does not add the Phase 2 schema (`Disease.taxonomy_code`,
`DiseaseAlias`, `DiseaseCategoryChoice.selectable/published`); it fixes the
identity rule the existing consumers use so Phase 2 can replace the resolver
without changing an answer.

## Identity is exact

A disease value resolves to one catalog code by an **exact** legacy spelling
(`BC`, `MM`, `FL`, `CLL`, `MCL`, `DLBCL`, and the six titles), or by an
exact `Disease.code` / `Disease.title`. There is no substring match and the
legacy `DiseaseCategoryMapping` is **not** a catalog identity source. `Other`
is a sentinel: `disease_code('Other')` still returns `'Other'` for legacy
callers, but `catalog_code` returns `None` and no disease-specific catalog is
served.

The 25-disease list splits `MM`, `FL` and `CLL` into finer diagnoses:
`Smoldering Multiple Myeloma`, `Monoclonal Gammopathy of Undetermined
Significance`, `Plasma Cell Leukemia`, `Follicular Large B-Cell Lymphoma`,
`Monoclonal B-Cell Lymphocytosis, CLL-Type` and the rest. A legacy row that
files one of those under `MM`/`FL`/`CLL` is a category suggestion, not evidence
that the subtype has the parent's regimens or outcomes. Those three categories
are listed in `omop_core/services/disease_taxonomy.py` as
`UNSAFE_CATEGORY_PROMOTIONS`; the catalog and relevance resolvers do not follow
them. A category the list does **not** split (`BC`, `MCL`, `DLBCL`, an
installation's own category) still resolves through its legacy spelling. The
General-tab picker keeps listing all 136 normalized seeded names, while a name
that resolves only through an `MM`/`FL`/`CLL` category row is unsupported.

The 88 `Diffuse large B-cell lymphoma.activated B-cell subtype [Likelihood] in
Tissue` strings and one `Follicular lymphoma grade 3b` string are `needs_review`
in the Phase 1 crosswalk. They have no exact alias, so they are unsupported -
no parent catalog and no relevance set - until #3097 dispositions them. Do not
add them to the category-wide fallback.

Three things are deliberately still on the legacy path until their phase:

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
FLBCL, SMM and PCL), `tests/test_disease_category_mapping.py`,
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
