# Disease taxonomy Phase 1 baseline — `ctomop_dev`

Read-only baseline for #2968, captured 2026-12-06 from `ctomop_dev`
(`PROMOP_DB_URL` in `/Users/lm/work/biblum/cancerbot/.env`). Every query ran in
a read-only transaction. This document contains aggregates only; no names,
addresses or other patient identifiers.

## Environment

| Item | Value |
|---|---|
| Database | `ctomop_dev` |
| Patient records | 3,008 |
| `DiseaseCategoryMapping` rows | 143 |
| Categories | 9: `BC`, `CLL`, `DLBCL`, `FL`, `LEU`, `MCL`, `MM`, `Other`, `PC` |
| Latest `omop_core` migrations | `0393`, `0392`, `0391`, `0390_wearable_loinc_metric_fields`, `0389_field_mapping_read_only` |

The database is not on the current `cb-v2` migration lineage: its `0389`/`0390`
are not the #2969 breast-attribute migrations, and `patient_record` has no
`breast_tumor_laterality`/`breast_tumor_location` columns. Treat the numbers
below as a **data distribution baseline**, not as a schema baseline for the
current code.

## Mapping inventory vs the 141-row seed

| Category | Rows |
|---|---:|
| `MM` | 38 |
| `Other` | 38 |
| `BC` | 36 |
| `FL` | 13 |
| `CLL` | 8 |
| `MCL` | 4 |
| `LEU` | 3 |
| `PC` | 2 |
| `DLBCL` | 1 |
| **Total** | **143** |

Seed comparison:

- 141 seed names are present; no seed name is missing.
- Two rows are installation-only: `Malignant neoplasm of prostate` and
  `Prostate Cancer`, both under `PC`.
- Four seed rows have an installation category override:
  `Diffuse large B-cell lymphoma` (`Other` → `DLBCL`) and three leukaemias
  (`Other` → `LEU`): `Acute lymphoid leukemia`,
  `Acute myeloid leukemia, disease`, `Acute myeloid leukemia in remission`.
- `Other` is 38 rows here, not 41/42, because of those four overrides.

## Patient disease values

| Stored `disease` | Persons |
|---|---:|
| `Multiple Myeloma` | 1,000 |
| `Breast Cancer` | 999 |
| `Follicular Lymphoma` | 911 |
| `Diffuse large B-cell lymphoma.activated B-cell subtype [Likelihood] in Tissue` | 88 |
| `Follicular lymphoma grade I, extranodal and solid organ sites` | 2 |
| `Mantle Cell Lymphoma` | 1 |
| `Follicular lymphoma grade 3b` | 1 |
| `Prostate Cancer` | 1 |
| blank | 5 |

Five records carry a user-edited `disease` (`user_edited_fields` contains
`disease`). Blank primary values are a separate cohort from `Other`.

## Current filter cohorts

The counts below mirror the current `PatientRecordViewSet` filters: a category
matches `disease__iexact` against its mapping names/labels **or** a
`disease_slugs` entry against a slug derived from those names.

### `?disease_category=`

| Category | Persons | Composition |
|---|---:|---|
| `BC` | 1,000 | 999 `Breast Cancer` + 1 `Follicular Lymphoma` with a secondary `breast-cancer` slug |
| `MM` | 1,000 | all `Multiple Myeloma` |
| `FL` | 950 | 911 `Follicular Lymphoma` + 2 `Follicular lymphoma grade I...` + 37 DLBCL activated-B-cell with a secondary `follicular-lymphoma` slug |
| `MCL` | 1 | `Mantle Cell Lymphoma` |
| `CLL` | 0 | — |
| `DLBCL` | 0 | the 88 activated-B-cell strings do not match the `Diffuse large B-cell lymphoma` mapping row |
| `Other` | 0 | no patient carries an exact `Other` mapping name |
| `PC` | 1 | `Prostate Cancer` |
| `LEU` | 0 | — |

### `?disease=`

| Value | Persons | Note |
|---|---:|---|
| `BC` | 1,000 | same as the category cohort |
| `MM` | 1,000 | same |
| `FL` | 950 | same; includes the 37 DLBCL/FL overlap |
| `MCL` | 1 | same |
| `CLL` | 0 | — |
| `Other` | 52 | 51 DLBCL activated-B-cell + 1 `Follicular lymphoma grade 3b` |
| `DLBCL` | 0 | outside the six-value enum; literal name/slug path finds nothing |
| `BN/PCD/BCL/CLLR` | 0 | codes do not exist yet |

`?disease=Other` is the current complement over non-Other names/labels/slugs,
not an explicit `Other` membership. It currently contains mostly the DLBCL
activated-B-cell cohort.

## Structural counts

| Measure | Count |
|---|---:|
| Scalar `disease_slug` only | 1,606 |
| Scalar + `disease_slugs` | 1,395 |
| Neither | 7 |
| Multi-cancer (`disease_slugs` length > 1) | 37 |
| Blank primary `disease` | 5 |
| User-edited `disease` | 5 |

## Disease Episodes and line parents

`episode` has 5,296 rows, **all** with `episode_concept_id = 32531`
(Treatment Regimen Episode). There are **no** Disease Episodes
(`episode_concept_id = 32528`) and **no** rows with `episode_parent_id`.
Alias-equivalent Disease Episode keys and line-parent movement cannot be
measured on this database; the Phase 3 Episode test needs a database that has
Disease Episodes.

## Field and answer scopes

| Disease | `FieldDiseaseMembership` fields |
|---|---:|
| `BC` | 27 |
| `CLL` | 22 |
| `MM` | 20 |
| `FL` | 14 |
| `MCL` | 9 |
| `PC` | 4 |
| `DLBCL` | 1 |
| **Total** | **97** |

`FieldChoiceDisease` has **0** rows on this database. The current code seeds
98 memberships (BC 30) including the #2969 breast attributes; this database
pre-dates those migrations, which explains the difference.

## Unmatched patient values

| Stored value | Persons | Current reachability |
|---|---:|---|
| `Diffuse large B-cell lymphoma.activated B-cell subtype [Likelihood] in Tissue` | 88 | 37 via FL secondary slug, 51 via `?disease=Other`, 0 via DLBCL |
| `Follicular lymphoma grade 3b` | 1 | `?disease=Other` |

The 88-record DLBCL string needs source concept/domain/provenance review before
it is assigned `dx-dlbcl`: doing so would move 37 patients out of the legacy
FL cohort and 51 out of `?disease=Other`. That is a cohort change and must be
explicit in the clinical disposition.

## Implications for Phase 1/2

1. **The activated-B-cell DLBCL cohort is effectively invisible to DLBCL
   filters today.** It is split between FL (37) and `Other` (51). The
   crosswalk row stays `needs_review`.
2. **Preserving the legacy FL cohort means 950, not 911.** The 37
   DLBCL/FL overlap is data, not a filter bug; the taxonomy migration must
   decide whether those patients are FL, DLBCL, or both.
3. **`?disease=Other` is not a safe "Other" baseline.** 51 of its 52 patients
   are the DLBCL activated-B-cell cohort; the explicit `Other` membership in
   the new taxonomy must be seeded from the current complement and then
   corrected.
4. **BC's 1,000 includes one FL patient with a secondary breast slug.** The
   category cohort and the primary-disease count differ; preserve the cohort
   explicitly.
5. **This database has no Disease Episodes.** The Phase 3 Episode alias test
   needs a populated database or a fixture; this baseline cannot prove line
   ownership.
6. **The database is pre-#2969.** The field-scope counts (97, BC 27) are not
   the current code seed (98, BC 30); re-run the baseline after the migration
   graph is current before treating these as release numbers.

## Queries

The read-only queries used are the ones in
[`disease_taxonomy_plan.md`](disease_taxonomy_plan.md) §11, plus the
category/filter cohort script that applies the view's name+slug matching. The
script was run with `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY` and
read no identifiers beyond aggregate counts.
