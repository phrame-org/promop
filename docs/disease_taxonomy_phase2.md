# Disease taxonomy Phase 2 — approved seed and aliases (#3097 / #2968)

Implemented the reviewed Phase 1 decisions in the additive Phase 2 schema and
seed. Migration `0435_disease_taxonomy_phase2` adds:

- `Disease.taxonomy_code` (nullable unique, max 10 chars), `category`,
  `acronym`, `active`;
- `DiseaseCategoryChoice.selectable` and `published`;
- `DiseaseAlias` with unique `(namespace, normalized_name)` and the accepted
  display spelling on `name`.

Migration `0436_seed_disease_taxonomy_phase2` writes the reviewed state from
`docs/disease_taxonomy_crosswalk.csv` and `docs/disease_taxonomy_codes.csv`
(frozen copy in `omop_core/migrations/_disease_taxonomy_phase2.py`):

- 25 `dx-*` diseases seeded `active=False`; the 9 existing `Disease` PKs,
  codes and titles are preserved. `C2987` keeps stored title `CLL`;
  `Chronic Lymphocytic Leukemia` is a diagnosis alias.
- 19 new diseases with reviewed codes: `C4665` for
  `dx-pcn` and `C3457` for `dx-bcl-nos`; `LOCAL-LBCL-NOS` and
  `LOCAL-BCL-OTHER` remain local. `C4872`, `C5105` and `other` stay
  uncategorised, inactive legacy rows.
- Four new categories `BN`/`PCD`/`BCL`/`CLLR` seeded
  `selectable=False, published=False`; the seven existing rows and any
  installation categories (`PC`, `LEU`) keep their visible state.
- `DiseaseAlias(namespace='diagnosis')`: 127 rows — the approved diagnosis
  spellings, the 25 `dx-*` keys and the approved acronyms. `MBL` generic is not
  an alias; only confirmed CLL-type MBL resolves to `dx-mbl`.
  `DiseaseAlias(namespace='terminology')`: 23 valid clinical terminology codes
  including corrected `C3163`→CLL, `C7377`→Lung Cancer, `C2955`→Colorectal
  Cancer. Legacy wrong codes `C2987`/`C4872`/`C5105` are deliberately absent.
- Context-only (`Myeloma kidney`, personal history, family history, ER-positive
  tumor, activated B-cell LOINC lab, etc.) and `other` rows are not diagnosis
  aliases. Personal-history/complication rows keep their
  `fallback_target` (`dx-mm`/`dx-breast`) for the later resolver/backfill; no
  patient value is rewritten, and disease status/active disease is not assumed.
- No `DiseaseCategoryMapping`, `FieldDiseaseMembership`,
  `FieldChoiceDisease` or `PatientRecord` row is rewritten in Phase 2.

Verification:

- `manage.py check_taxonomy_seed` asserts 28 diseases, 25 taxonomy codes,
  11 categories, hidden Phase 2 categories, inactive rows and alias counts.
- `manage.py audit_disease_taxonomy` reads the shipped reviewed taxonomy resource
  (`omop_core/data/disease_taxonomy_v1.json`) and fails on uncovered mappings,
  missing targets/aliases, non-diagnosis aliases exposed as diagnoses, or
  legacy wrong codes exposed as terminology aliases.
- Tests: `tests/test_disease_taxonomy_phase2.py` and
  `tests/test_check_taxonomy_seed.py` cover seed PK/FK/M2M survival,
  clarification mappings, context/other/needs-review handling, unknown
  diagnoses, installation categories, terminology corrections, historical
  preservation and migration/doc sync.

Migrations `0435`/`0436` depend on `0434_merge_cb_v2_and_dev_20261231`, the
cb-v2/dev graph join (#3100/#3102, now on `cb-v2`). Still open separately:
#3098 engineering slice (`#3113`) remains draft for consumer resolution; #3099
progression/field-scope/breast-backfill rules are recorded but not applied
here (field scope deferred by #3099; patient identity correction stays
Phase 7).
