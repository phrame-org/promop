# Disease taxonomy Phase 1 baseline — `ctomop_dev`

Read-only baseline for #2968, first captured 2026-12-06 and re-run
2026-12-21 from `ctomop_dev`. Every query ran in a read-only transaction. This
document contains aggregates only; no names, addresses or other patient
identifiers.

## Re-run 2026-12-21

The 2026-12-06 snapshot did not reproduce unchanged: 3,006 patient records were
updated on 2026-12-09 and 2 on 2026-12-20. The tables below are the 2026-12-21
re-run. The main changes from 2026-12-06 are:

- `Follicular Lymphoma` 911 → 912; `Follicular lymphoma grade 3b` is no longer
  a stored primary value (one `Follicular Lymphoma` record carries a secondary
  `follicular-lymphoma-grade-3b` slug instead).
- User-edited `disease`: 5 → 4.
- Multi-slug records: 37 → 89; all 88 activated-B-cell DLBCL records now carry
  a secondary `follicular-lymphoma` slug.
- `?disease_category=FL`: 950 → 1,003; `?disease=Other`: 52 → 0.
- Scalar `disease_slug` only / scalar + `disease_slugs`: 1,606 / 1,395 →
  0 / 3,001.

## Environment

| Item | Value |
|---|---|
| Database | `ctomop_dev` |
| Patient records | 3,008 |
| `DiseaseCategoryMapping` rows | 143 |
| Categories | 9: `BC`, `CLL`, `DLBCL`, `FL`, `LEU`, `MCL`, `MM`, `Other`, `PC` |
| Latest `omop_core` migrations | `0406`, `0405`, `0404`, `0403`, `0402`, `0401` |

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
- Three seed rows have an installation category override:
  `Acute lymphoid leukemia`, `Acute myeloid leukemia, disease` and
  `Acute myeloid leukemia in remission` (`Other` → `LEU`).
- `Diffuse large B-cell lymphoma` (`DLBCL`) matches the clean seed after
  migration `0325`; it is not an installation override.
- `Other` is 38 rows here, not 41 on the clean seed, because of those three
  leukaemia overrides.

## Patient disease values

| Stored `disease` | Persons |
|---|---:|
| `Multiple Myeloma` | 1,000 |
| `Breast Cancer` | 999 |
| `Follicular Lymphoma` | 912 |
| `Diffuse large B-cell lymphoma.activated B-cell subtype [Likelihood] in Tissue` | 88 |
| `Follicular lymphoma grade I, extranodal and solid organ sites` | 2 |
| `Mantle Cell Lymphoma` | 1 |
| `Prostate Cancer` | 1 |
| blank | 5 |

Four records carry a user-edited `disease` (`user_edited_fields` contains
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
| `FL` | 1,003 | 912 `Follicular Lymphoma` + 2 `Follicular lymphoma grade I...` + 88 DLBCL activated-B-cell with a secondary `follicular-lymphoma` slug + 1 `Mantle Cell Lymphoma` whose only slug is `follicular-lymphoma` |
| `MCL` | 1 | `Mantle Cell Lymphoma` |
| `CLL` | 0 | — |
| `DLBCL` | 0 | the 88 activated-B-cell strings do not match the `Diffuse large B-cell lymphoma` mapping row |
| `Other` | 0 | no patient carries an exact `Other` mapping name |
| `PC` | 1 | `Prostate Cancer` |
| `LEU` | 0 | — |

The 1 `Follicular Lymphoma` record with only a `breast-cancer` slug and the 1
`Mantle Cell Lymphoma` record with only a `follicular-lymphoma` slug are
primary-text/slug mismatches, not multi-slug records. The 89 multi-slug
records are the 88 activated-B-cell records (raw slug + `follicular-lymphoma`)
and one `Follicular Lymphoma` record (`follicular-lymphoma` +
`follicular-lymphoma-grade-3b`).

### `?disease=`

| Value | Persons | Note |
|---|---:|---|
| `BC` | 1,000 | same as the category cohort |
| `MM` | 1,000 | same |
| `FL` | 1,003 | same; includes the 88 DLBCL/FL overlap and the MCL record whose only slug is `follicular-lymphoma` |
| `MCL` | 1 | same |
| `CLL` | 0 | — |
| `Other` | 0 | complement over non-Other names/labels/slugs; every non-blank record resolves to a known non-Other value or slug |
| `DLBCL` | 0 | outside the six-value enum; literal name/slug path finds nothing |
| `BN/PCD/BCL/CLLR` | 0 | codes do not exist yet |

`?disease=Other` is the current complement over non-Other names/labels/slugs,
not an explicit `Other` membership.

## Structural counts

| Measure | Count |
|---|---:|
| Scalar `disease_slug` only | 0 |
| Scalar + `disease_slugs` | 3,001 |
| Neither | 7 |
| Multi-cancer (`disease_slugs` length > 1) | 89 |
| Blank primary `disease` | 5 |
| User-edited `disease` | 4 |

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
99 memberships (BC 31) including the #2969 breast attributes and the #3069
distant-metastasis sites; this database pre-dates those migrations, which
explains the difference.

## Unmatched patient values

| Stored value | Persons | Current reachability |
|---|---:|---|
| `Diffuse large B-cell lymphoma.activated B-cell subtype [Likelihood] in Tissue` | 88 | 88 via FL secondary slug, 0 via `?disease=Other`, 0 via DLBCL |
| `Follicular lymphoma grade 3b` | 0 as primary | one `Follicular Lymphoma` record carries the `follicular-lymphoma-grade-3b` slug alongside `follicular-lymphoma` |

The 88-record DLBCL string needs source concept/domain/provenance review before
it is assigned `dx-dlbcl`: that changes the legacy FL cohort if the secondary
`follicular-lymphoma` slug is removed or reclassified (if the slug is kept,
the 88 stay in FL and also become reachable through DLBCL). That is a cohort
change and must be explicit in the clinical disposition.

## Implications for Phase 1/2

1. **The activated-B-cell DLBCL cohort is effectively invisible to DLBCL
   filters today.** All 88 are currently in FL through a secondary
   `follicular-lymphoma` slug; none is in `?disease=Other` or
   `?disease_category=DLBCL`. The crosswalk row stays `needs_review`.
2. **Preserving the legacy FL cohort means 1,003, not 912.** The 88
   DLBCL/FL overlap, the MCL record whose only slug is `follicular-lymphoma`
   and the 2 FL grade I records are data, not a filter bug; the taxonomy
   migration must decide whether those patients stay FL, become DLBCL-only, or
   carry both diagnoses.
3. **`?disease=Other` is empty at this snapshot.** The explicit `Other`
   membership in the new taxonomy must be seeded from the current complement
   and then corrected; it is not a safe baseline for "unclassified".
4. **BC's 1,000 includes one FL patient with a secondary breast slug.** The
   category cohort and the primary-disease count differ; preserve the cohort
   explicitly.
5. **This database has no Disease Episodes.** The Phase 3 Episode alias test
   needs a populated database or a fixture; this baseline cannot prove line
   ownership.
6. **The database is pre-#2969 and pre-#3069.** The field-scope counts
   (97, BC 27) are not the current code seed (99, BC 31); re-run the baseline
   after the migration graph is current before treating these as release
   numbers.

## Queries

The read-only queries used are the ones in
[`disease_taxonomy_plan.md`](disease_taxonomy_plan.md) §11, plus the
category/filter cohort script that applies the view's name+slug matching. The
script was run with `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY` and
read no identifiers beyond aggregate counts.
