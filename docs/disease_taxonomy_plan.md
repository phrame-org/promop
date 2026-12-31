# Disease taxonomy restructuring (#2968) — inventory and delivery plan

Status: decisions recorded after independent Codex Astra review, 2026-12-03.
#2969 (breast attributes) has since merged; Phase 1 is in progress on
`feat/2968-taxonomy-audit`. Ready for owner confirmation of the Phase 4 draft
before filing child issues.
Base branch: `cb-v2`.
Issue: [#2968](https://github.com/phrame-org/promop/issues/2968).
Related: [#2969](https://github.com/phrame-org/promop/issues/2969) (breast
tumor laterality and location).

This document is the spec/inventory stage. It records what exists today, why
the requested change is larger than a label edit, and a phased delivery plan.
It does not implement anything.

The first draft was reviewed independently by `gpt-6.2-astra` (read-only,
high effort). Its corrections are folded in below and marked **[Astra]**. Its
main verdict: keep the two-level model, but **activate the picker only after
disease-level scope and the consumer contract exist**, and do not rename the
existing therapy `Disease` codes.

## 1. Why this matters

The patient editor's **Disease Category** and **Disease** dropdowns are the
front door to every disease-specific behaviour in promop: which fields the
disease tab renders, which concepts an extractor is told are relevant, which
therapy catalog is offered, and which trials CancerBot can consider. Today the
same list serves as a diagnosis picker, a category filter and a field-scope
registry, and it contains duplicates, synonyms, histological subtypes, disease
statuses, anatomical locations and history entries.

The requested restructure is therefore a taxonomy change plus an identity
change, not a copy edit: **the selected disease, not its category, must drive
disease-specific attributes and matching.** The current code does the opposite
in several places.

## 2. Verified current state

### 2.1 The overlapping "disease" sources

| Source | Rows | Role today |
|---|---:|---|
| `DiseaseCategory` (`omop_core/models.py:3219`) | 6 enum values: `BC`, `MM`, `FL`, `CLL`, `MCL`, `Other` | Hardcoded fallback and legacy identity |
| `DiseaseCategoryChoice` (`models.py:3228`) | 7 seeded rows: the enum plus `DLBCL` (migration `0325`) | The live category list; curators may add rows (PC, PANC, ...) |
| `DiseaseCategoryMapping` (`models.py:3241`) | 141 seeded rows, 136 case-insensitively unique | **Both** the Disease dropdown source and the name→category resolver |
| `Disease` vocabulary (`models.py:3214`) | **9 seeded rows** **[Astra]**: `C3242` MM, `C3209` FL, `C9335` BC, `C2987` CLL, `MCL`, `DLBCL`, `C4872` lung, `C5105` colorectal, `other` | Therapy catalog disease; NCI-coded, with local codes for MCL/DLBCL |
| `PatientRecord.disease` / `disease_slug(s)` | Free text plus derived slugs | What is stored on the patient |

`DiseaseCategoryMapping` map counts (migration `0318`; `0325` moves DLBCL out
of `Other` on a clean seed, leaving `Other` 41 and DLBCL 1):

| Category | Rows |
|---|---:|
| `Other` | 41 after `0325` (42 in `0318`) |
| `MM` | 38 |
| `BC` | 36 |
| `FL` | 13 |
| `CLL` | 8 |
| `MCL` | 4 |
| `DLBCL` | 1 after `0325` |
| **Total** | **141** |

Composition of the 141 names (keyword counts, overlapping):

- 12 breast entries encode laterality or quadrant/location.
- 8 are personal/family history entries.
- 16 are status/progression entries.
- 44 contain subtype/grade/stage/cell-type words.
- 5 pairs differ only by case.

The issue's proposed list is **25 diseases in 4 categories**, a reduction of
about 82% from 141. **[Astra]** five match literally and nine match ignoring
case; 16 are new (the earlier "nine exact" count was case-sensitive).

| Proposed category | Diseases | New names |
|---|---:|---:|
| Breast Neoplasms / Solid Tumors | 1 | 0 |
| Plasma Cell Disorders | 9 | 7 |
| B-Cell Lymphomas | 12 | 7 |
| CLL and Related Disorders | 3 | 2 |
| **Total** | **25** | **16** |

### 2.2 Where the category is used as the disease identity

This is the part that makes the change structural. If only the category labels
are changed, these readers collapse distinct diseases into one:

| Consumer | Today | Effect of broadening categories without a disease layer |
|---|---|---|
| `patient_record_service._canonicalize_disease` (`:2608`) | A mapped name becomes the **category label**; exact FL/MCL names hit `_DISEASE_ALIASES` first, and DLBCL has its own category today. `_CATEGORY_TITLES_FALLBACK` (`:2524`) is the 5-category map. | Repointing the mappings to BCL makes FL grade/site variants and DLBCL names enter `PatientRecord.disease` as `B-Cell Lymphomas`; `disease_slug` becomes `b-cell-lymphomas`. |
| `_CANONICAL_DISEASES` (`:2678`) | Five exact strings shared with EXACT/CancerBot: MM, FL, BC, CLL, MCL. | New/collapsed names stop matching CancerBot's trial disease keys; adding titles is a **precedence** change, not proof of eligibility. **[Astra]** |
| `disease_profiles.SEED_DISEASE_FIELDS` (`:45`) | 99 field memberships keyed by category code (BC 31, FL 13, MM 26, CLL 21, MCL 8). Migrations `0347` (88), `0383` (8), `0390` (2 breast attributes) and `0407` (1 distant-metastasis field, #3069) seed them. | Merging FL/MCL/DLBCL gives them one extension; a disease can no longer own a field. |
| `FieldDiseaseMembership` / `FieldChoiceDisease` | `disease` columns hold `DiseaseCategoryChoice` codes. | Same collapse for field scope and answer scope. |
| `DiseaseTab.tsx:417` | A `switch` on a disease type derived from the category picks the hand-authored section (breast, lymphoma/FL, myeloma, CLL, MCL). DLBCL has no section. | `B-Cell Lymphomas` can render only one section; DLBCL still has none. |
| `patient_visible_fields.DISEASE_TYPE_CATEGORY` (`:91`) | Maps `breast/lymphoma/myeloma/cll/mcl` → `BC/FL/MM/CLL/MCL`. | One category cannot map to five sections. |
| `disease_relevance.patient_diseases` (`:227`) | Returns category codes; `disease_relevance.diseases()` returns every category but `Other`. | Relevance sets and `?disease=` API keys collapse. `RelevanceSignal.disease` is `max_length=10` (`models.py:2678`), so a title-derived key will not fit. **[Astra]** |
| `genomics_catalog.disease_code` (`:69`) | Built-in aliases plus `DiseaseCategoryMapping`; returns category codes. | Genomics priority markers (`genomics_catalog_v1.json`) are category-coded. |
| `treatment_catalog._CATEGORY_TO_NCI` (`:21`) | `BC→C9335`, `MM→C3242`, `FL→C3209`, `CLL→C2987`, `MCL→MCL`, `Other→''`. | Therapy catalog selection cannot distinguish SMM/MGUS/FLBCL etc. |
| `patient_portal/api/views.py:1748` | `?disease_category=` expands mapping rows; `?disease=` resolves the enum then exact name/slug. | Category filter works, disease filter becomes ambiguous. |
| `views.py:1872` | Patient-list filter options: categories + `diseases_by_category` from the mapping table. | The dropdown still shows all 141 names. |
| `views.py:6851` | Analytics labels are derived from category titles. | Org disease stats merge FL/MCL/DLBCL. |

### 2.3 Additional consumers found by the independent review **[Astra]**

| Area | Missed consumer | Consequence |
|---|---|---|
| Patient writes / ingest | `patient_record_service.py:2242` (direct edit slug), `omop_write_service.py:195` (50-char truncation), `patient_portal/api/views.py:3512` and `:5330` (FHIR recognizer), `provisional_record.py:425`/`:1437` | Dropdown-only fix leaves PATCH, refresh, FHIR upload and the provisional pass disagreeing on identity. The FHIR uploader emits `MM` as a slug. |
| Multiple cancers / PHR | `serializers.py:1073`, `disease_profiles.py:265`, `PatientDetail.tsx:1044`, `DiseaseTab.tsx:450`, `cancer_details.py:46`/`:274`, `phr/views.py:281`/`:506`, `phr/labs.py:199`, `phr/therapy.py:313` | FL and MCL on the **same patient** can lose sections, misattribute measurements and mix chart overlays. |
| Proposals / attestation | `provisional_record.py`, `custom_field_values.py:662`, `provisional_confirm.py:125`, `provisional.ts:35`/`:141`, `fieldScope.ts:75` | A collapsed slug can admit another diagnosis's proposal; a missing section can let a patient confirm past an invisible blocker. |
| Curation / extraction | `concept_to_code.py:90`, `ConceptToCodeTab.tsx:274`, `FieldMappingPage.tsx:287`, `mappingHub.ts:46`, `DiseaseCategoryPage.tsx:206`, `RelevanceSignalsPage.tsx:25`, `serializers.py:2062`, `field_choices.py:240`, `disease_field_sets.py:130`, `views.py:12836`/`:13126` (mapping-hub count and `DiseaseCategoryMapping` CRUD) | Other endpoints keep rejecting aliases or exporting different scopes. `RelevanceSignalsPage` hardcodes five diseases; the mapping CRUD endpoints rewrite the rows that become aliases. |
| Editors / federation | `GeneralTab.tsx:216`, `useDiseaseCategories.ts:38`/`:196`, `PatientList.tsx:158`/`:263`, `federation/PatientInfo.tsx:38`, `therapyContext.ts:5`, `federation/patientFormStore.ts:326`, `TherapyLinesPanel.tsx:57`, `api/urls.py:35` | A standalone dropdown test can coexist with an ht-phr DLBCL patient seeing FL fields or an empty therapy picker. Category change can clear the stored disease. |
| Therapy / surveys | `therapy_line_import.py:51`/`:72`, `episode_service.py:389`, `survey_record_mapping.py:494`, `survey_record_revision.py:220`, `api/regimens.py:26`, `views.py:12968`, `patient_record_service.py:3948` | Two valid line 1s can become a duplicate; a slug change can suppress POD24. |
| Transfer / fixtures | `reference_transfer.py:105`/`:129`, `field_curation_transfer.py:247`/`:654`/`:810`, `instance_data.py:147`, `patient_transfer.py:397`, `copy_reference_data.py:34`, `dump_field_curation.py:33`, `load_field_curation.py:81` | Answer scope is deleted before unknown codes are filtered; zero rows offers the answer to everyone. `Disease.code` is copied as a natural key. |
| Generated contracts | `0162`, `0217`, `0365`, `field_curation_v1.json:6370`, `genomics_catalog_v1.json:20`, `load_therapy_reference_data.py:190`, `generate_therapy_csvs.py:133`, `export_field_mapping_inventory.py:191`, `populate_genomics_sample_data.py:169`, `patientReport.ts:261` | Seeded field choices, inventory and downloadable reports independently encode disease decisions. |

### 2.4 Hardcoded category-code maps

| File | Map |
|---|---|
| `omop_core/services/patient_visible_fields.py:91` | `DISEASE_TYPE_CATEGORY` |
| `omop_core/services/patient_record_service.py:2524` | `_CATEGORY_TITLES_FALLBACK` |
| `omop_core/services/genomics_catalog.py:69` | `disease_code` aliases |
| `omop_core/services/treatment_catalog.py:21` | `_CATEGORY_TO_NCI`, `DISEASE_TITLES` |
| `frontend/src/api/therapyContext.ts` | `diseaseToDiseaseCode` |
| `frontend/src/components/Patient/PatientDetail.tsx:1064` | `DISEASE_LABELS` |
| `frontend/src/utils/fieldScope.ts:55` | generated `DISEASE_TYPE_CATEGORY` consumer |
| `omop_core/services/sample_patient_stage.py:16`, `sample_disease_profiles.py`, `field_inventory*.py`, `populate_genomics_sample_data.py` | Sample/dev tooling keyed by BC/MM/FL/CLL/MCL |

### 2.5 Migrations and reference data that must move

| Migration | What it seeds |
|---|---|
| `0056`, `0057`, `0178` | `Disease` vocabulary (therapy), NCI/local codes and titles |
| `0162`, `0217` | Field choices per disease |
| `0221` | Therapy catalogs per NCI/local disease code |
| `0318` | 141 `DiseaseCategoryMapping` rows |
| `0321` | 6 `DiseaseCategoryChoice` rows |
| `0325` | `DLBCL` category and remap |
| `0347`, `0383`, `0390`, `0407` | 99 `FieldDiseaseMembership` rows (BC 31, FL 13, MM 26, CLL 21, MCL 8; `0407` is #3069's distant-metastasis field) |
| `0389`, `0390` | Breast tumor laterality/location columns, answers and BC scope (#2969, already merged) |
| `0376` | Hematologic spread scope by category (five diagnoses including DLBCL) |

### 2.6 Tests and docs that pin the current model

Tests: `tests/test_disease_category_mapping.py`,
`test_disease_category_filter.py`, `test_disease_profiles.py`,
`test_multi_disease_filter_2182.py`, `test_scoped_field_choices.py`,
`test_hematologic_spread_repair.py`, `test_provisional_custom_fields.py`,
`test_patient_visible_fields.py`, `test_disease_relevance.py`,
`test_lines_per_cancer.py`, `test_phr_lines_per_cancer.py`, plus 15 frontend
tests under `frontend/src/components/**`.

Docs: `docs/disease_relevance.md`, `docs/field_concept_mapping_architecture.md`,
`docs/field_concept_mapping_plan.md` (§10.2), `docs/provisional_data_plan.md`,
`docs/application-roles.md`, `docs/adr/0001-vocabulary-source-of-truth.md`,
`docs/DERIVATION_CHANGELOG.md`.

## 3. Problem statement

Three different questions are answered by one list:

1. **What group does this patient belong to for browsing?** (category)
2. **What disease does this patient have?** (diagnosis identity)
3. **Which fields, catalogs and trials apply?** (profile)

Today (1) and (2) share `DiseaseCategoryMapping`, and (3) is keyed by (1).
The issue requires (3) to be keyed by (2). That is the work.

**[Astra]** The collapse is not uniform: exact FL/MCL names hit
`_DISEASE_ALIASES` first, while grade variants, site-specific MCL and mapped
DLBCL reach the category-title lookup. Repointing mappings to `BCL` would
therefore produce *inconsistent* identities for the same diagnosis on later
derivation, not one clean merge. A label edit alone rewrites nothing until the
next derivation.

## 4. Target model

Two levels, with scope on the specific disease. **[Astra]** extend the
existing `Disease` vocabulary rather than creating a second disease table:
the vocabulary already owns therapy catalogs, regimen FKs and outcome M2Ms.

```
DiseaseCategoryChoice (display grouping, curator-managed)
  └── Disease (existing vocabulary, extended)
        ├── immutable taxonomy_code / slug
        ├── display name (title), acronym, category, active
        └── DiseaseAlias (spellings, legacy codes, namespaces)

FieldDiseaseMembership / FieldChoiceDisease / RelevanceSignal
  └── reference the Disease taxonomy key, not DiseaseCategory.code
```

Sketch:

```python
class Disease(models.Model):  # existing table, additive columns
    code = models.CharField(...)              # KEEP: therapy/import natural key
    title = models.CharField(...)             # display name
    taxonomy_code = models.CharField(max_length=10, unique=True)  # NEW: short, immutable
    category = models.ForeignKey(DiseaseCategoryChoice, null=True, ...)
    acronym = models.CharField(max_length=20, blank=True)
    active = models.BooleanField(default=True)     # selectable in the picker
    # no single `parent`: catalog and trial crosswalks are separate

class DiseaseAlias(models.Model):
    name = models.TextField()
    disease = models.ForeignKey(Disease, ...)
    namespace = models.CharField(max_length=20)  # diagnosis | category | catalog | trial | episode_slug
    provenance = models.CharField(max_length=40)
    # unique on (namespace, normalized name)
```

`taxonomy_code` is a short, immutable **namespaced** key allocated by the
crosswalk (for example `dx-mm`, `dx-smm`, `dx-mgus`, `dx-pcl`, `dx-fl`,
`dx-flbcl`, `dx-dlbcl`, `dx-mcl`, `dx-cll`, `dx-sll`, `dx-mbl`, `dx-breast`),
**not** the title-derived slug. The `dx-` prefix keeps it in a different
case-insensitive key space from the legacy category codes (`MM`, `FL`, `MCL`,
`CLL`), so `dx-mm` (one disease) and `MM` (the historical category cohort) can
coexist without one resolver collapsing into the other. It fits the current
`RelevanceSignal.disease` limit (10) and the 30-character scope columns. The
display slug stays `disease_slug` (title-derived) and is the persisted patient
and Episode identity; a slug rename needs a slug alias, not a taxonomy-code
change. If a key cannot stay within 10 characters, Phase 2 adds an explicit
`AlterField` for `relevance_signal.disease`,
`field_disease_membership.disease` and `field_choice_disease.disease`, and a
test asserts every key fits the smallest remaining limit.

`Disease.code` remains the therapy natural key. The 19 new rows get an NCIt
code where a reviewed one exists, otherwise a documented local code; both are
allocated in the Phase 1 disposition, not invented by a migration. All nine
existing `Disease` rows (including lung `C4872`, colorectal `C5105`, the
`C2987` row whose title is `CLL`, and `other`) are dispositioned row by row in
Phase 1: target taxonomy, category, active flag, title change.

`DiseaseAlias` is unique on `(namespace, normalized name)`. The 141 seeded
spellings contain five case-only pairs, so the seed writes **136 normalized
alias rows** and keeps the accepted display spelling on the row; the resolver
folds case before lookup.

**[Astra]** Keep `Disease.code` unchanged (`C3242`, `MCL`, `DLBCL`, ...).
Renaming it to a short taxonomy slug breaks exact-code therapy imports, admin
writes and reference copies even where FK ids survive. Add `taxonomy_code`
instead. Keep the existing five submitted titles as compatibility values.

Separate crosswalks are required. A single `parent` cannot express "shares a
regimen catalog", "belongs to this clinical family" and "meets this trial's
disease criterion":

- `DiseaseAlias(namespace='catalog')` or a dedicated catalog-link table;
- `DiseaseAlias(namespace='trial')` or a dedicated trial-key table;
- `DiseaseCategoryChoice` for display grouping.

### Disease list (proposed, 25 default selectable)

| Category | Diseases |
|---|---|
| Breast Neoplasms | Breast Cancer |
| Plasma Cell Disorders | Multiple Myeloma (MM), Smoldering Multiple Myeloma (SMM), Monoclonal Gammopathy of Undetermined Significance (MGUS), Plasma Cell Leukemia (PCL), Solitary Bone Plasmacytoma, Extramedullary Plasmacytoma, AL Amyloidosis, POEMS Syndrome, Plasma Cell Neoplasm, Unspecified |
| B-Cell Lymphomas | Follicular Lymphoma (FL), Follicular Large B-Cell Lymphoma (FLBCL), Large B-Cell Lymphoma, Unspecified (LBCL), Diffuse Large B-Cell Lymphoma (DLBCL), Mantle Cell Lymphoma (MCL), Marginal Zone Lymphoma (MZL), Primary Mediastinal Large B-Cell Lymphoma (PMBCL), High-Grade B-Cell Lymphoma (HGBL), Burkitt Lymphoma (BL), Lymphoplasmacytic Lymphoma (LPL), Other Specified B-Cell Lymphoma, B-Cell Lymphoma, Unspecified |
| CLL and Related Disorders | Chronic Lymphocytic Leukemia (CLL), Small Lymphocytic Lymphoma (SLL), Monoclonal B-Cell Lymphocytosis, CLL-Type (MBL) |

The acronym is a display/search aid; the stored title stays the full name so
the five existing CancerBot-compatible strings do not change.

## 5. Data-migration rules

1. **Keep the five submitted titles and their slugs; correct the broader
   buckets separately.** Exact `Multiple Myeloma`, `Follicular Lymphoma`,
   `Breast Cancer`, `Chronic Lymphocytic Leukemia` and `Mantle Cell
   Lymphoma` keep their strings and slugs. Records already flattened into a
   broader bucket (`MM`, `Other`) are the exception: today
   `_canonicalize_disease` stores the category label, so a smoldering myeloma
   or marginal-zone lymphoma record is indistinguishable from the bucket.
   Phase 1 audits the raw condition/source evidence and Phase 7 applies a
   staged, clinically approved identity correction; it must honour
   `user_edited_fields` and never overwrite a user edit. AC 6 is scoped to the
   five canonical titles, not to a claim that no slug ever changes.
2. **Old names become aliases, not deletions.** Every one of the 141 seeded
   spellings and every curator-added `DiseaseCategoryMapping` row gets a
   checked-in reviewed disposition (source spelling, namespace, target
   taxonomy code / `context-only` / `Other`, owner, date). The DB enforces
   exact-text uniqueness while the API checks `iexact`; the alias seed stores
   136 normalized rows for the 141 spellings (five case-only pairs) and keeps
   the accepted spelling. A missing disposition fails an audit command with a
   non-zero exit, as `audit_sct_history` does today.
3. **Status, history and location names stay resolvable.** They disappear from
   the picker but resolve on ingest and in filters.
4. **Acronyms are display/search aliases; the persisted key is `dx-*`.**
   `MM`, `SMM`, `MGUS`, `FL`, `DLBCL`, `MCL`, `CLL`, `SLL`, `MBL`, `LPL`,
   `MZL`, `BL`, `PMBCL`, `HGBL`, `FLBCL`, `LBCL`, `PCL` resolve to their
   disease in the `diagnosis` namespace. In the `category` namespace, `MM`,
   `FL`, `MCL`, `CLL` and `DLBCL` keep their historical **category cohort**
   semantics. A resolver call names its namespace; there is no context-free
   `resolve("MM")` that returns both.
5. **`Other` is a category fallback with an explicit membership.** The
   category remains the fallback for a diagnosis with no canonical disease,
   but `?disease=Other` and `?disease_category=Other` read an explicit
   membership set seeded from today's complement; they are not a live
   complement of whatever the mapping table happens to hold. Derivation does
   not write `Other` over the raw `PatientRecord.disease`. The migration
   records the before/after `Other` cohort, and a new unmapped text does not
   silently join it. `Other` has no extension. Curator-created categories
   (`PC`, `PANC`, ...) and their mappings are preserved, not overwritten.
6. **Legacy codes are namespaced and context-aware.** `?disease=FL`, field
   scope `FL` and feedback `FL` must continue to mean **follicular lymphoma**,
   not the whole BCL category. A legacy category code such as
   `?disease_category=FL/MM/MCL/DLBCL/CLL` must keep its historical
   **cohort**, which is a set of diseases, not one disease; store that set in a
   legacy-cohort table (or keep the original category on each mapping row)
   because `DiseaseAlias` points at one disease and cannot represent it. The
   CLL cohort explicitly includes `Monoclonal B-Cell Lymphocytosis, CLL-Type`.
   `category_codes()`, `clean_codes()` and `disease_relevance.diseases()` must
   consult the same legacy map, or the old values are rejected after the
   rename. In `?disease=`, dispatch order is: exact `dx-*` value selects one
   disease; **any category code** selects that category's cohort — legacy
   (`MM/FL/MCL/CLL/DLBCL`) through the legacy map, current (`BN/PCD/BCL/CLLR`)
   through its disease set, and `Other` through its explicit membership set;
   otherwise the diagnosis alias is used. The MM, CLL, BN and `Other` cases are
   tested because they are the ones where the cohort differs from one disease.
   Taxonomy keys are `dx-*`; legacy category codes stay unprefixed,
   so the two key spaces cannot collide case-insensitively. Phase 4 extends
   `category_codes()`/`extension_codes()`/`clean_codes()` and the transfer
   `known` sets to enumerate and accept `dx-*`, and resolves a legacy code to
   that code's `dx-*` set rather than an empty set.
7. **Scope migration is explicit.** Existing memberships move from category
   code to disease taxonomy code with a reviewed table. Category-wide fields
   are duplicated per disease only where clinicians confirm they apply;
   removing the last membership makes a field **base**, which broadens it to
   everyone. `0376`'s `hematologic_spread` scope needs its own review. Scope
   rows must not be deleted before unknown codes are filtered; an unresolved
   code leaves the existing scope untouched and warns, mirroring the
   membership path. A field whose scope set would become empty without a
   reviewed disposition is a release blocker. **[Astra]**
8. **The migration is idempotent and reversible where feasible.** Unrecognised
   values are preserved and logged, per the vocabulary-remap rule in
   `AGENTS.md`.
9. **Transfer and fixtures move taxonomy first.** `copy_reference_data`,
   `field_curation_transfer` and `patient_transfer` must load the new taxonomy
   and aliases before memberships; an old fixture must not turn a restricted
   answer into a global one. `DiseaseAlias` joins
   `instance_data._REFERENCE_COPIED_EXPLICIT` and
   `reference_transfer.copied_tables()`; the field-curation fixture format
   carries the taxonomy version. **[Astra]**
10. **Ingest and derivation must recognise every selectable diagnosis.**
    `_is_oncologic` and `cancer_details.CANCER_FAMILIES` currently exclude
    MGUS, MBL, plasmacytoma, AL amyloidosis and POEMS. Phase 3 extends the
    predicate with **explicit code-family rules**, not generic keywords such
    as "amyloidosis" or "lymphocytosis", and tests that each of the 25
    survives a refresh/ingest. It also asserts that a named non-cancer
    condition (ATTR cardiac amyloidosis, reactive lymphocytosis, non-malignant
    gammopathy) is still rejected and that an existing treated cancer keeps
    its primary `disease`/`disease_slug` and line owner. A manually-only
    diagnosis must be documented and exempted from AC 10.
11. **Therapy resolution is exact, not substring.** `treatment_catalog.disease_code`
    currently matches "myeloma" inside "Smoldering Multiple Myeloma" and
    "follicular" inside FLBCL, silently inheriting MM/FL catalogs and outcomes.
    Resolve the taxonomy code first; a disease with no `DiseaseTherapyRegimen`
    rows gets an explicit unsupported/empty result, not a parent's catalog.
12. **Episode identity needs a slug alias.** `find_disease_episode` matches the
    stored truncated slug exactly, and the FHIR uploader already writes `MM`.
    Add a slug-alias namespace and one normalisation path for PATCH, FHIR and
    backfill; test an Episode created under each current slug, including `MM`.
13. **Context-only is not a diagnosis.** DCIS/LCIS may canonicalise to Breast
    Cancer as today, but personal/family history and high-risk names must
    resolve only to a non-diagnosis context marker; the resolver must not let
    them set `PatientRecord.disease`/`disease_slugs`. `_is_context_only_disease`
    must also cover `history of`/`hx of`, not only family history and risk
    phrases. Records that already stored a history-derived disease are
    corrected in the Phase 7 staged audit, not silently erased.
14. **Clinical sign-off is an explicit gate.** The 25 names, the 141
    dispositions, the per-disease scope, the catalog/trial dispositions and
    the progression/catch-all rules are recorded in the checked-in
    disposition file and signed by the clinical owner before Phases 2 and 5
    are considered done.

Schema changes in Phase 2 are additive: `Disease.taxonomy_code`,
`Disease.category`, `Disease.acronym`, `Disease.active`,
`DiseaseCategoryChoice.selectable/published`, and `DiseaseAlias`.
`DiseaseCategoryChoice.selectable` gates the picker; `published` gates the
category/relevance read APIs; `Disease.active` gates the disease list. Phase 2
keeps the seven existing rows (`BC/MM/FL/CLL/MCL/DLBCL/**Other**`)
`published=True, selectable=True` exactly as today, seeds
`BN/PCD/BCL/CLLR` as `published=False, selectable=False`, and seeds the 25
diseases `active=False`. It does **not** merge or rewrite memberships. Phase 4
performs the reviewed membership rewrite (`FieldDiseaseMembership.disease`,
`FieldChoiceDisease.disease`) from category keys to `dx-*` keys and extends
`category_codes()`/`extension_codes()`/`clean_codes()` to enumerate and accept
`dx-*` while still resolving the legacy map. Phase 6 publishes the new rows,
retires the legacy rows from the picker (`selectable=False`, `published=True`)
and keeps them as legacy-cohort aliases. Renaming a category cannot be a delete/recreate: the delete guard
refuses an in-use category, and three rows (FL/MCL/DLBCL) cannot be merged by a
rename. The `DiseaseCategoryMapping` CRUD endpoints (`views.py:13126`) and the
mapping-hub count (`:12836`) are repointed to the same data; Phase 1 audits
**every** mapping row, not only the 141 seeded ones.

### 5.1 Phase 1 crosswalk artifact

`docs/disease_taxonomy_crosswalk.csv` is the working disposition file. It has
188 proposed rows: the 141 seeded spellings, the 25 canonical diseases, 18
acronym aliases, two installation-only PC rows and two unmatched patient
strings from `ctomop_dev`. Columns:

| Column | Meaning |
|---|---|
| `source` | The spelling or acronym |
| `current_category` | Today's `DiseaseCategoryMapping.category`; blank for canonical/acronym/installation rows, `unmatched` for patient strings with no mapping row |
| `installation_category` | The category this installation assigns when it differs from the seed or is installation-only (`LEU`, `PC`) |
| `installation_note` | The reported provenance of that override |
| `target_code` | `dx-*` taxonomy key, or blank for `context_only`/`other`/`needs_review` |
| `target_disease` | Canonical display name |
| `disposition` | `diagnosis`, `context_only`, `other` or `needs_review` |
| `laterality` / `location` | Backfill hint for the breast attributes (#2969) |
| `notes` | Review reason |
| `status` | `proposed` until a clinical owner approves |
| `owner` / `reviewed_at` | Sign-off |

The 188 rows include three installation category overrides on `ctomop_dev`
(the three leukaemias assigned `LEU`), two PC-only rows, and two unmatched
patient strings: the 88-record
`Diffuse large B-cell lymphoma.activated B-cell subtype [Likelihood] in Tissue`
and the `Follicular lymphoma grade 3b` string (1 record on the 2026-12-06
snapshot; 0 primaries on 2026-12-21, where it remains only as a secondary
`follicular-lymphoma-grade-3b` slug). `Diffuse large B-cell
lymphoma` is assigned `DLBCL` by the clean seed after `0325` as well as on
`ctomop_dev`, so it is not an installation override. The five blank primary
values are a separate cohort and must be counted in the Phase 1 baseline, not
silently folded into `Other`.

All rows start `proposed`; Phase 1 is done when every row is `approved` or
explicitly `context_only`/`other` with an owner and date. The audit command
(Phase 2) fails when a `DiseaseCategoryMapping` row has no crosswalk row, when
a canonical code is missing, or when a `dx-*` code is not in the 25. It also
asserts that the five case-only pairs resolve to the same target.

### 5.2 Phase 2 `Disease.code` allocation

`docs/disease_taxonomy_codes.csv` is the proposed allocation for the 25
diseases plus the three uncategorised existing rows:

- six existing codes stay unchanged: `C9335`, `C3242`, `C3209`, `C2987`,
  `MCL`, `DLBCL`;
- lung `C4872`, colorectal `C5105` and `other` stay too, uncategorised and
  inactive in the picker;
- the 19 new diseases use an NCIt candidate where a reviewed one exists,
  otherwise a documented `LOCAL-*` key (see `code_source` and
  `code_review_status`). All candidates start `needs terminology review`;
  no code is renamed;
- `phase6_active` is `false` for lung, colorectal and `other`, `true` for the
  25 selectable diseases;
- `catalog_disposition` is `Existing`, `Limited`, `Unsupported`,
  `Legacy links only` or `Legacy sentinel`. `Unsupported` means no default
  disease-specific regimen, outcome or trial mapping; it does not delete
  installation-authored links.

The table is a proposal until the terminology review and #3098 sign-off. It
does not authorize clinical equivalence; that remains #3097/#3099.

**Post-sign-off note (2026-12-21):** #3097 approved the crosswalk and code
allocation with the #3099 clinical-rule decisions; the reviewed tables are
checked in as `docs/disease_taxonomy_crosswalk.csv` and
`docs/disease_taxonomy_codes.csv` (PCN `C4665`, BCL-NOS `C3457`; CLL/Lung/
Colorectal keep legacy internal keys and use corrected terminology aliases
`C3163`/`C7377`/`C2955`). Phase 2 schema/seed/aliases are implemented
(`0435`/`0436`, depending on `0434_merge_cb_v2_and_dev_20261231`); the
remaining gates are the #3098 consumer slice (`#3113`) and #3099 rules.


## 6. Phased delivery (epic, not one PR)

**[Astra]** Reordered: do not activate the picker until scope and the minimum
consumer contract exist.

| # | Child issue | Content | Depends on | Estimate |
|---|---|---|---|---:|
| 1 | Clinical crosswalk and migration audit | Checked-in disposition for all 141 spellings (and every non-seed curator row), 25 diagnoses, 9 existing `Disease` rows, legacy codes, 19 new `Disease.code`s, progression/transformation rules, catch-all precedence, oncologic-predicate exceptions, the five plasma-cell names already used as MM-extension fields, and installation conflicts; count ambiguous historical records | — | 3–4 d + clinical |
| 2 | Additive taxonomy schema and seed (A) | Extend `Disease` with short `dx-*` `taxonomy_code`/category/acronym/active; add `DiseaseCategoryChoice.selectable/published`; `DiseaseAlias`; keep the seven existing category rows selectable+published, seed `BN/PCD/BCL/CLLR` neither, seed the 25 diseases `active=False`, 136 normalized aliases; opt-in read API; legacy responses unchanged | 1 + clinical | 3–4 d |
| 3 | Resolver, writers and Episode compatibility | PATCH, shared form, OMOP refresh, provisional pass and FHIR agree on identity; extend `_is_oncologic`/`CANCER_FAMILIES` with code-family rules; normalise the FHIR `MM` slug; add episode slug aliases; old Episode parents, two line 1s, primary ranking and pending edits survive replay | 2 | 4–5 d |
| 4 | Scope and transfer (C) | Rewrite memberships and answer scopes to `dx-*` with a reviewed table; extend `category_codes()`/`extension_codes()`/`clean_codes()` to enumerate/accept `dx-*` while resolving legacy codes to their `dx-*` set; same-group FL+MCL retains distinct fields, answers, relevance signals and genomics markers; old fixtures and copies preserve restricted/retired scopes; filter unknown codes before deleting; carry taxonomy+aliases in the fixture | 3 + clinical | 5–7 d |
| 5 | Consumer contract (minimum E) | Existing therapy keys and five CB titles pass fixtures; exact taxonomy-first therapy resolution with explicit unsupported results; all 25 diseases have an explicit supported/unsupported outcome per consumer | 2 + clinical | 3–4 d |
| 6 | Picker, curator UI, filters and federation (activate B) | Publish categories/diseases and retire legacy rows from the picker (`selectable=False`, `published=True`); rewrite `?disease`/`?disease_category`/`Other` over the taxonomy; one section per disease (25→section map), multi-cancer dedupe by disease, attestation union, `CANCER_FAMILIES`; standalone and ht-phr agree; saved cohorts and exports preserved | 4, 5 | 4–5 d |
| 7 | Versioned re-derivation rollout | Staging preview and clinically approved identity correction for records flattened into `MM`/`Other`; every changed diagnosis, slug, proposal and line owner accounted for before a resumable backfill; unresolved cases keep evidence | 6 | 3–4 d |
| 8 | Breast consolidation and attribute backfill (#2969 is merged) | The two attributes and their BC scope already exist. This phase removes the 12 location/laterality disease spellings from the picker, aliases them to Breast Cancer, and backfills laterality/location from attributable condition/text evidence; unknown is retained where history cannot support a value | 2, #2969 | 2–3 d |

Phase A can be one PR only if it is **additive and invisible** to existing
readers. Today the category endpoint enumerates every row, and relevance
immediately supports every category except `Other`, so seeding BCL in the live
table publishes it to old clients. Phase 2 therefore seeds categories with
`selectable=False` and a published/read gate; Phase 6 flips them. Schema plus
an isolated seed/read API can ship together; live alias remapping, destructive
cleanup and patient re-derivation stay in later releases. **[Astra]**

## 7. Acceptance criteria (epic-level)

1. After Phase 6 the **default seed** offers 5 selectable categories (4 +
   Other) and 25 selectable diseases; installation-specific categories (PC,
   PANC) and their mappings are preserved. Phase 2 keeps the seven existing
   rows (`BC/MM/FL/CLL/MCL/DLBCL/Other`) selectable+published exactly as
   today, seeds `BN/PCD/BCL/CLLR` non-selectable/non-published and the 25
   diseases `active=False`, and leaves `/v1/disease-categories/`, the
   General-tab picker and the relevance set unchanged; Phase 6 publishes the
   new rows and retires the legacy ones from the picker (`selectable=False`,
   `published=True`). "Exactly five" describes the default seed after Phase 6.
   **[Astra]**
2. No alias, status, history or location entry appears in the disease picker.
3. Choosing `B-Cell Lymphomas` then `Diffuse Large B-Cell Lymphoma` stores
   `Diffuse Large B-Cell Lymphoma`; it does not store `B-Cell Lymphomas`.
4. A record with `Follicular Lymphoma` and a record with `Mantle Cell
   Lymphoma` get different field extensions and different disease-tab
   sections. A **single patient with both** also keeps both sections, both
   line sets and correctly attributed facts. **[Astra]**
5. A checked-in disposition covers every mapping row (the 141-spelling seed
   baseline plus every curator-added row), its namespace, target `dx-*` code /
   `context-only` / `Other`, owner and date. An audit command reads
   `DiseaseCategoryMapping` and the new taxonomy and exits non-zero for any
   row without a disposition, as `audit_sct_history` does. **[Astra]**
6. The five existing CancerBot-compatible disease strings, the nine
   `Disease.code` values, therapy-regimen FKs and outcome M2Ms are unchanged.
   `disease_slug` is unchanged for the five canonical titles; records already
   flattened into `MM`/`Other` are corrected only by the Phase 7 staged,
   clinically approved backfill. **[Astra]**
7. `?disease=FL` still means follicular lymphoma. `?disease=MM/MCL/DLBCL/CLL`
   preserves the historical category cohort too (legacy category namespace);
   only a `dx-*` value selects one disease. `?disease_category=BC` / `BN` and
   the category label return the same cohort; saved
   `?disease_category=FL/MM/MCL/DLBCL/CLL` keep their historical cohorts
   (the CLL cohort includes `Monoclonal B-Cell Lymphocytosis, CLL-Type`), and
   each new category (`BN/PCD/BCL/CLLR`) works in both `?disease=` and
   `?disease_category=`, and `?disease=Other` reads its explicit membership
   set. The `dx-*` key space does not collide with the legacy category
   codes. **[Astra]**
8. Pre-upgrade Episodes still resolve after a rename; a patient with FL and
   MCL keeps two line 1s, correct outcomes and PHR tracks. A FHIR-created
   `disease_slug='MM'` and a derivation-created `multiple-myeloma` resolve to
   the same Episode. **[Astra]**
9. No patient record loses a disease value going forward; `Other` is never
   written over the raw diagnosis; context-only names (including personal
   `history of`/`hx of`) never set `disease`/`disease_slugs`. Records that
   already stored a history-derived disease are listed and corrected in the
   Phase 7 audit. The audit reports every unmapped value instead of dropping
   it. **[Astra]**
10. The relevance API, genomics catalog and therapy picker accept a `dx-*`
    key and return per-disease results. `RelevanceSignal.disease` and both
    30-character scope columns fit the key, or the migration widens them.
    Old category codes still resolve to their historical `dx-*` set, not an
    empty set; the Phase 4 enumerators and `clean_codes()` accept `dx-*`.
    A new disease with no specific set falls back to its category until
    curated, and an unsupported catalog is an explicit empty result.
11. Reference copy and field-curation import preserve restricted and retired
    scopes; an old fixture with an unknown code leaves the existing scope
    untouched rather than globalising the answer; `DiseaseAlias` travels with
    `copy_reference_data`. **[Astra]**
12. Tests cover the alias resolver, both filters, scope migration, tab
    selection, Episode compatibility, transfer and the five legacy names.
13. Each of the 25 selectable diagnoses survives an OMOP condition/refresh:
    MGUS, MBL, plasmacytoma, AL amyloidosis and POEMS are included in
    `_is_oncologic`/`CANCER_FAMILIES` through explicit code-family rules. A
    named non-cancer condition is still rejected, and an existing treated
    cancer keeps its primary `disease`/`disease_slug` and line owner. Any
    intentionally manual-only diagnosis is named and exempted.
14. No field's scope set becomes empty and no field becomes base without a
    reviewed disposition; a before/after membership diff is part of the
    release evidence.
15. `?disease=Other` and `?disease_category=Other` are backed by an explicit
    membership set seeded from today's complement, not a live complement; the
    migration records the before/after `Other` cohort, and no new disease is
    returned by `Other`.
16. Every selectable disease has a section mapping; a single patient with
    FL and DLBCL gets two sections, and attestation blockers union every
    section on screen.
17. Therapy resolution is taxonomy-first: SMM, FLBCL and PCL do not inherit
    MM/FL regimens or outcomes by substring.
18. `taxonomy_code` fits every key column (or the widening migration is
    present), and no two Episode keys share the same 42-character prefix.
19. The five plasma-cell names currently used as MM-extension fields
    (`mgus`, `smoldering_multiple_myeloma`, `plasma_cell_leukemia`,
    `al_amyloidosis`, `poems_syndrome`) have a Phase 1 disposition, and every
    selectable disease's section is non-empty or explicitly marked "no
    disease-specific fields yet".
20. The disposition includes a precedence/progression row per overlapping
    bucket and a fixture for MGUS+MM and MZL→DLBCL that asserts one active
    cancer vs a linked second primary, with line ownership and analytics
    counts.
21. A fact typed to a condition occurrence belongs to that condition's
    disease; unlinked facts belong to the primary cancer. The rule is stated
    and tested for a patient with FL and DLBCL.
22. The 12 breast location/laterality disease spellings are gone from the
    picker and resolve to Breast Cancer; `breast_tumor_laterality` and
    `breast_tumor_location` are backfilled from attributable evidence where
    unambiguous and left `Unknown` otherwise; no patient's disease value is
    lost.

## 8. Testing plan

| Layer | What | Count |
|---|---|---:|
| Unit | Alias resolver (namespaces), legacy category aliases, canonicalization, slug stability | +14 |
| Model/migration | 141 dispositions; unmapped reported; replay idempotent; `Disease.code`/FKs intact | +6 |
| API | categories, diseases, filters (old and new codes, saved cohorts), scope reads/writes | +12 |
| Integration | PATCH/refresh/FHIR/provisional agree; FL+MCL same patient; Episode replay; transfer old/new | +8 |
| Frontend | General tab cascade, patient list, field-scope picker, disease tab sections, ht-phr | +10 |
| Regression | Existing 18 disease/line/relevance test files stay green | — |

## 9. Out of scope

- Further changes to the breast laterality/location attributes themselves
  (their columns, answers and BC scope landed in #2969); #2968 only consolidates
  the disease spellings and backfills them.
- Changing CancerBot/EXACT matching code in their repositories; promop
  publishes the crosswalk and contract.
- Re-curating therapy regimens for the 19 new diseases; each disease gets an
  explicit supported/unsupported catalog and trial disposition.
- Replacing `PatientRecord`'s flat table with per-disease tables.

## 10. Decisions (owner, 2026-12-03)

Round 1:

1. **Phased delivery** (A taxonomy, B picker, C disease-level scope, D breast
   consolidation, E downstream contract), not one large PR.
2. Category name: **Breast Neoplasms**.
3. New category codes: **BN / PCD / BCL / CLLR**, with legacy
   `BC/MM/FL/CLL/MCL/DLBCL` as legacy-cohort aliases. Diagnosis keys are
   namespaced `dx-*`, so `dx-mm` and the legacy `MM` cohort cannot collide.
4. **25 default selectable diseases** plus aliases; everything else resolves to
   `Other` or a reviewed context-only marker.
5. New **`DiseaseAlias`** table, not an extra flag on
   `DiseaseCategoryMapping`.
6. **#2969 merged before #2968.** The laterality/location attributes and their
   `BC` scope now exist. #2968 still owns removing the 12 location/laterality
   disease spellings from the picker, aliasing them to Breast Cancer, and
   backfilling the attributes from attributable evidence; #2969 remains the
   place for any further attribute changes.

Round 2 (after the Astra review):

7. **Extend the existing `Disease` vocabulary** with a short `dx-*`
   `taxonomy_code`, category, acronym and active flag. Do not create a second
   disease table.
8. **Keep `disease_slug`** as the persisted patient/Episode identity. The
   taxonomy code is internal; Episode keys are not rewritten. New aliases make
   old keys continue to resolve.
9. **Preserve every legacy category cohort.** A saved
   `?disease_category=FL/MM/MCL/DLBCL/CLL` keeps its historical cohort; the
   CLL cohort includes `Monoclonal B-Cell Lymphocytosis, CLL-Type`. The new
   BCL/PCD/CLLR filters are separate values. This is not a silent cohort
   expansion.
10. **Activate the picker only after Phase C and minimum Phase E.** No public
    dropdown, ht-phr routing or federated activation before scope and consumer
    contracts exist.
11. **Keep `Disease.code` unchanged** (`C3242`, `C3209`, `C9335`, `C2987`,
    `MCL`, `DLBCL`, `C4872`, `C5105`, `other`). `taxonomy_code` is added
    alongside it for diagnosis identity.
12. **DCIS/LCIS may canonicalise to Breast Cancer as today; personal/family
    history and high-risk entries are not diagnosis aliases.** They resolve to
    a non-diagnosis context marker, are hidden from the picker, never set
    `PatientRecord.disease`/`disease_slugs`, and are dispositioned again in
    #2969 if they need their own attributes. Records that already stored a
    history-derived disease are corrected in Phase 7.

Implications:

- `DiseaseAlias` is namespaced (`diagnosis`, `category`, `catalog`, `trial`);
  the same spelling may mean different things in different namespaces.
- `RelevanceSignal.disease` is widened (or given a short key) because the
  current column is 10 characters.
- `Disease.code` stays the therapy natural key; catalog and trial crosswalks
  are separate links, not a single `parent`.
- Legacy category codes are resolved by **context**, not by one global map:
  patient filters (`?disease=`, `?disease_category=`) keep the historical
  cohort (e.g. `MM` = every former MM-category diagnosis; `FL` = follicular
  lymphoma only). `RelevanceSignal` keeps the historical key it was written
  with (a legacy `MM` still resolves). Field/answer scopes are rewritten to
  `dx-*` in Phase 4; a legacy lookup resolves to that code's `dx-*` set, and
  only a `dx-*` value selects one disease.
- Clinical sign-off is required for the 25 dispositions and for the per-disease
  field/catalog/trial mapping. The engineering spec can seed defaults, but it
  must not invent clinical scope.

## 11. Phase 1 baseline measurements

Staging/production distribution was not queried in this session because no
database credential was available. In this repository `DATABASE_URL` is the
only variable Django reads, and in `.env` it is **production**. A staging
command names it explicitly as `DATABASE_URL="${STAGING_DATABASE_URL:?...}"`;
a production read-only check leaves `.env`'s own `DATABASE_URL` unchanged.
There is no `PROD_DATABASE_URL`.

The `ctomop_dev` baseline was first captured 2026-12-06 and re-run
2026-12-21 for the engineering review of PR #3064; the database changed between
snapshots (details in
[`disease_taxonomy_baseline.md`](disease_taxonomy_baseline.md)). Both filter
parameters are baselined separately:

- `?disease_category=` expands the explicit mapping rows for that category;
- `?disease=` first matches a `DiseaseCategory` enum value (the historical
  six), then falls back to an exact name/slug; `Other` is a complement over
  secondary slugs, and `DLBCL` is already outside the enum.

```sql
-- 1. Category mapping counts, including installation-only categories
SELECT category, count(*) AS mappings
FROM disease_category_mapping
GROUP BY 1 ORDER BY 2 DESC;

-- 2. Distinct persons per stored disease, separating user-edited identity
SELECT disease,
       count(DISTINCT person_id) AS persons,
       count(*) FILTER (WHERE user_edited_fields ? 'disease') AS user_edited,
       count(*) FILTER (WHERE disease_slug IS NULL OR disease_slug = '') AS no_slug
FROM patient_record
WHERE disease IS NOT NULL AND disease <> ''
GROUP BY 1 ORDER BY 2 DESC;

-- 3. Stored names no mapping resolves
SELECT p.disease, count(DISTINCT p.person_id) AS persons
FROM patient_record p
LEFT JOIN disease_category_mapping m
  ON lower(m.disease_name) = lower(p.disease)
WHERE p.disease IS NOT NULL AND p.disease <> '' AND m.id IS NULL
GROUP BY 1 ORDER BY 2 DESC;

-- 4. Raw condition evidence behind records flattened into MM / Other
SELECT c.condition_source_value, co.concept_name,
       count(DISTINCT c.person_id) AS persons
FROM condition_occurrence c
LEFT JOIN concept co ON co.concept_id = c.condition_concept_id
WHERE c.is_erroneous = false
GROUP BY 1, 2 ORDER BY 3 DESC;

-- 5. Scalar disease_slug vs multi-cancer disease_slugs
SELECT (disease_slug IS NOT NULL AND disease_slug <> '') AS has_scalar,
       (disease_slugs IS NOT NULL
        AND jsonb_array_length(disease_slugs) > 0) AS has_array,
       count(*) AS persons
FROM patient_record
GROUP BY 1, 2 ORDER BY 1, 2;

-- 6. Dual-slug records (37 on the 2026-12-06 snapshot; 89 on 2026-12-21)
SELECT person_id, disease, disease_slug, disease_slugs
FROM patient_record
WHERE jsonb_array_length(COALESCE(disease_slugs, '[]'::jsonb)) > 1;

-- 7. Multiple Disease Episodes per person (candidate alias pairs) and line owners
-- Each (person, episode_source_value) is unique, so aliases such as
-- disease:MM and disease:multiple-myeloma appear as separate rows for one
-- person. List the stored keys too: more than one row may be an alias pair or
-- genuinely distinct cancers and needs review.
SELECT person_id,
       array_agg(episode_source_value ORDER BY episode_source_value) AS disease_episode_keys,
       count(*) AS disease_episodes
FROM episode
WHERE episode_concept_id = 32528
GROUP BY 1 HAVING count(*) > 1;

SELECT person_id, episode_parent_id, count(*) AS lines
FROM episode
WHERE episode_parent_id IS NOT NULL
GROUP BY 1, 2 ORDER BY 3 DESC;

-- 8. Field and answer scopes by disease key
SELECT disease, count(*) AS fields
FROM field_disease_membership
GROUP BY 1 ORDER BY 2 DESC;

SELECT disease, count(*) AS choices
FROM field_choice_disease
GROUP BY 1 ORDER BY 2 DESC;

-- 9. ?disease_category=Other: explicit mapping rows (then add slug matches)
SELECT count(DISTINCT p.person_id) AS persons
FROM patient_record p
JOIN disease_category_mapping m
  ON lower(m.disease_name) = lower(p.disease)
WHERE m.category = 'Other';

-- 10. ?disease=Other: the current complement over non-Other names/labels/slugs.
-- Match the view's trimmed primary text, the historical five enum labels, the
-- canonicalized label slug of each non-Other mapping name, and raw slugs of
-- context-only mapping names (which _canonicalize_disease returns unchanged).
WITH known_names AS (
    SELECT lower(trim(disease_name)) AS name
    FROM disease_category_mapping WHERE category <> 'Other'
    UNION
    SELECT lower(label)
    FROM disease_category_choice
    WHERE code IN ('BC', 'MM', 'FL', 'CLL', 'MCL')
),
known_slugs AS (
    SELECT regexp_replace(lower(trim(COALESCE(c.label,
             CASE m.category WHEN 'BC' THEN 'Breast Cancer'
                              WHEN 'MM' THEN 'Multiple Myeloma'
                              WHEN 'FL' THEN 'Follicular Lymphoma'
                              WHEN 'CLL' THEN 'Chronic Lymphocytic Leukemia'
                              WHEN 'MCL' THEN 'Mantle Cell Lymphoma'
                              ELSE m.category END))), '[^a-z0-9]+', '-', 'g') AS slug
    FROM disease_category_mapping m
    LEFT JOIN disease_category_choice c ON c.code = m.category
    WHERE m.category <> 'Other'
    UNION
    SELECT regexp_replace(lower(label), '[^a-z0-9]+', '-', 'g')
    FROM disease_category_choice
    WHERE code IN ('BC', 'MM', 'FL', 'CLL', 'MCL')
    UNION
    SELECT regexp_replace(lower(trim(disease_name)), '[^a-z0-9]+', '-', 'g')
    FROM disease_category_mapping
    WHERE category <> 'Other'
      AND (lower(trim(disease_name)) LIKE 'family history%'
           OR lower(trim(disease_name)) LIKE 'fh of %'
           OR lower(trim(disease_name)) LIKE 'fh:%'
           OR lower(trim(disease_name)) LIKE 'at high risk%'
           OR lower(trim(disease_name)) LIKE 'at increased risk%'
           OR lower(trim(disease_name)) LIKE 'at risk for %'
           OR lower(trim(disease_name)) LIKE 'at risk of %'
           OR lower(trim(disease_name)) LIKE 'risk of %'
           OR lower(trim(disease_name)) LIKE 'screening for %')
)
SELECT count(DISTINCT p.person_id) AS persons
FROM patient_record p
WHERE p.disease IS NOT NULL AND trim(p.disease) <> ''
  AND lower(trim(p.disease)) NOT IN (SELECT name FROM known_names)
  AND NOT EXISTS (
      SELECT 1 FROM known_slugs ks
      WHERE p.disease_slugs IS NOT NULL
        AND p.disease_slugs @> jsonb_build_array(ks.slug)
  );

-- 11. Blank primary values (a separate cohort from Other)
SELECT count(*) AS blank_primary
FROM patient_record
WHERE disease IS NULL OR trim(disease) = '';

-- 12. ?disease=DLBCL: today's literal name/slug path, outside the enum
SELECT count(DISTINCT person_id) AS persons
FROM patient_record
WHERE lower(disease) = 'dlbcl'
   OR COALESCE(disease_slugs, '[]'::jsonb) @> '["dlbcl"]'::jsonb;
```

### 11.1 `ctomop_dev` baseline (re-run 2026-12-21)

The baseline is recorded in
[`disease_taxonomy_baseline.md`](disease_taxonomy_baseline.md). Key results:

| Measure | Value |
|---|---:|
| Patient records | 3,008 |
| `DiseaseCategoryMapping` rows | 143 (141 seed + 2 PC) |
| Categories | 9 (`LEU` and `PC` installation-only) |
| Distinct non-blank `disease` values | 7 |
| Blank primary | 5 |
| User-edited `disease` | 4 |
| Scalar `disease_slug` only / both / neither | 0 / 3,001 / 7 |
| Multi-cancer (`disease_slugs` > 1) | 89 |
| `FieldDiseaseMembership` rows | 97 |
| `FieldChoiceDisease` rows | 0 |

Filter cohorts:

| Filter | Persons | Note |
|---|---:|---|
| `?disease_category=BC` | 1,000 | 999 BC + 1 FL with a secondary breast slug |
| `?disease_category=MM` | 1,000 | — |
| `?disease_category=FL` | 1,003 | 912 FL + 2 FL grade I + 88 DLBCL activated via secondary FL slug + 1 MCL whose only slug is FL |
| `?disease_category=DLBCL` | 0 | the 88 activated-B-cell strings do not match the DLBCL mapping row |
| `?disease_category=Other` | 0 | — |
| `?disease_category=PC` | 1 | — |
| `?disease_category=MCL` | 1 | — |
| `?disease=FL` | 1,003 | same as category |
| `?disease=MCL` | 1 | same as category |
| `?disease=Other` | 0 | was 52 (51 DLBCL activated + 1 FL grade 3b) on 2026-12-06 |
| `?disease=DLBCL` | 0 | literal path |

The database has no Disease Episodes (`episode_concept_id = 32528`): all 5,296
episodes are treatment-regimen episodes and no row has a parent. It is also
pre-#2969/pre-#3069 (no breast attribute or distant-metastasis-site columns),
so the 97/BC-27 scope counts are not the current code's 99/BC-31. Re-run this
baseline after the migration graph is current before using it as a release
number.

The 89 multi-slug records are the 88 activated-B-cell records (raw slug +
`follicular-lymphoma`) and one FL record (`follicular-lymphoma` +
`follicular-lymphoma-grade-3b`); the one FL record with only a `breast-cancer`
slug and the one MCL record with only a `follicular-lymphoma` slug are
primary-text/slug mismatches, not multi-slug.

The 88-record activated-B-cell DLBCL cohort is the main Phase 1 decision: on
2026-12-21 all 88 are in the FL cohort through a secondary
`follicular-lymphoma` slug and 0 are in `?disease=Other` (on 2026-12-06 the
split was 37 FL / 51 `Other`). Assigning them `dx-dlbcl` leaves them in FL if
the secondary slug is retained; removing or reclassifying that slug moves all
88 out of the FL cohort.

Migration lineage and environment ownership are recorded separately in
[`disease_taxonomy_migration_lineage.md`](disease_taxonomy_migration_lineage.md).
The 2026-12-07 lineage snapshot recorded cb-v2 ending at `0390` and dev at
`0393`, both diverging at `0382`; on 2026-12-21 the observed leaves are cb-v2
`0419_race_other_detail_3327` and `origin/dev`
`0405_wearable_workout`. The graphs still diverge at `0382`, and no merge
migration joins them. The graph join is owned by `@LeoMo42`; Phase 2 must not
add a numbered migration until that owner's synchronization PR and merge
migration land.

## 12. Independent review findings and disposition

Two independent review rounds were run against this draft on 2026-12-03: the
`gpt-6.2-astra` research review, two `hk-code-review` passes (structured and
adversarial), and a fresh-context review of the revised document. The blocking
themes below are resolved in the plan; the phase and acceptance criterion that
carries each resolution are named.

| # | Finding | Disposition | Phase / AC |
|---|---|---|---|
| 1 | Rule 1 froze the current lossy canonicalisation, so SMM/MGUS/PCL/MZL records would stay `Multiple Myeloma`/`Other` and the new cohorts start empty. | Rule 1 now separates the five stable titles from a staged, clinically approved identity correction; Phase 1 audits raw conditions and Phase 7 applies it with `user_edited_fields` protection. The measurement section includes a raw-condition query. | 1, 7 / AC 6, 9 |
| 2 | The canonical key was undefined; `RelevanceSignal.disease` is 10, scope columns 30, Episode keys 42, and title slugs up to 100. | `taxonomy_code` is a short immutable `dx-*` key (≤10), not the title slug; `disease_slug` remains the persisted slug. Phase 2 widens the 10/30 columns if any key needs it and tests every key against the smallest limit. | 2 / AC 10, 18 |
| 3 | Legacy category codes could not be represented by a single-disease `DiseaseAlias`, and `category_codes()` reads rows only. | Rule 6 adds a legacy-cohort table (legacy code → set of disease keys) and requires `category_codes()`, `clean_codes()` and `disease_relevance.diseases()` to consult it. Phase 2 keeps the legacy rows non-selectable, Phase 4 rewrites memberships, Phase 6 retires the rows from the picker; `CLL` includes MBL-CLL-type. | 2, 4, 6 / AC 7 |
| 4 | `?disease=` still switches on the six-value enum; `?disease=Other` is a complement, so new categories return nothing and new diseases leak into `Other`. | Phase 6 rewrites both filters over the taxonomy. `Other` is an explicit membership seeded from today's complement, covers `?disease_category=Other`, and records its before/after cohort movement. | 6 / AC 7, 15 |
| 5 | `_is_oncologic`/`CANCER_FAMILIES` exclude MGUS, MBL, plasmacytoma, AL amyloidosis and POEMS, so refresh/ingest can never derive them. | Rule 10 and Phase 3 use explicit code-family rules, not generic keywords; AC 13 adds negative non-cancer cases and asserts the primary/line owner of an existing treated cancer is unchanged. | 3 / AC 13 |
| 6 | Episode identity is exact-match on a 42-character slug; the FHIR uploader already writes `MM`, and there is no slug alias. | Rule 12 adds an `episode_slug` alias namespace and one normalisation path for PATCH/FHIR/backfill. | 3 / AC 8 |
| 7 | `treatment_catalog.disease_code` matches substrings, so SMM inherits MM and FLBCL inherits FL catalogs/outcomes. | Rule 11 and Phase 5 resolve taxonomy first and return an explicit unsupported/empty result where no catalog exists. | 5 / AC 17 |
| 8 | `field_curation_transfer` deletes answer scope before filtering unknown codes; the fixture cannot carry the taxonomy; `DiseaseAlias` is not in the copy tables. | Rule 7/9 filters before deleting, carries taxonomy+aliases in the fixture and adds `DiseaseAlias` to reference copy. | 4 / AC 11 |
| 9 | Phase A "seed categories" would publish BN/PCD/BCL/CLLR to old clients and relevance immediately. | `selectable` gates the picker, `published` gates the category/relevance read APIs. Phase 2 leaves the seven existing rows selectable+published, seeds the four new rows neither, and the 25 diseases `active=False`; Phase 4 rewrites scope; Phase 6 publishes/retires. AC 1 applies after Phase 6. | 2, 4, 6 / AC 1 |
| 10 | The 25-list does not define progression vs second primary (MGUS→MM, MBL→CLL, MZL→DLBCL) or catch-all precedence. | Phase 1 records the progression/transformation rule and a precedence table for LBCL/DLBCL-NOS/FL-grade-3B/unspecified buckets in the disposition file; AC 20 requires a fixture per overlapping bucket. | 1 / AC 20 |
| 11 | Multi-cancer sections still dedupe by category; `CANCER_FAMILIES` knows only eight slugs; attestation uses one category. | Phase 6 emits one section per disease with a 25→section map, dedupes by disease, unions attestation blockers and extends `CANCER_FAMILIES`; AC 21 states the shared-field attribution rule. | 6 / AC 4, 16, 21 |
| 12 | The nine existing `Disease` rows and the 19 new `Disease.code` values were not dispositioned. | Phase 1 dispositions all nine rows (including lung/colorectal and the `C2987` title) and allocates the 19 new codes (NCIt or documented local). | 1 / AC 6 |
| 13 | "Context-only aliases of Breast Cancer" contradicts the resolver's early context-only return, and four history spellings are not context-only today. | Rule 13 keeps DCIS/LCIS canonicalisation, covers personal `history of`/`hx of`, and makes history/high-risk resolve only to a non-diagnosis marker. Phase 7 corrects records already storing one. | 3, 7 / AC 9 |
| 14 | AC 5/9 used undefined artefacts ("reviewed", "reports every unmapped value"), and no AC protected a field from silently becoming base. | Rule 2/14 require a checked-in disposition file, an audit command that reads every mapping row, non-zero exit, and a before/after membership diff. | 1, 4 / AC 5, 14 |
| 15 | Five plasma-cell concepts (`mgus`, `smoldering_multiple_myeloma`, `plasma_cell_leukemia`, `al_amyloidosis`, `poems_syndrome`) are already MM-extension **field names**, not diseases. | Phase 1 dispositions each name; AC 19 requires each selectable disease's section to be non-empty or explicitly "no disease-specific fields yet". | 1, 6 / AC 19 |
| 16 | Phase 2 and Phase 4 both claimed the membership rewrite, and AC 1's five categories were unreachable in Phase 2. | Phase 2 leaves the seven existing rows selectable+published, seeds the new rows neither, and does not rewrite scope; Phase 4 owns the reviewed rewrite; Phase 6 publishes/retires legacy rows (`selectable=False`, `published=True`). AC 1 is scoped to after Phase 6. | 2, 4, 6 / AC 1, 14 |

### 12.1 Phase 1 crosswalk review corrections (PR #3064 comment)

The 2026-12-03 review comment on PR #3064 added five corrections; all are
recorded in this branch:

| # | Correction | Resolution |
|---|---|---|
| 1 | 19 new `Disease.code` values, not 16. Of the 25 diseases, six already have a `Disease` row; the other 19 are new, while all nine existing rows (including lung, colorectal and `other`) stay. | `docs/disease_taxonomy_plan.md` now says 19 in §4, the Phase 1 child row, §9 and §12. The crosswalk allocates all 25 `dx-*` codes. |
| 2 | Two unmatched patient strings were missing: the 88-record DLBCL activated-B-cell value and the `Follicular lymphoma grade 3b` value. | Both are in `docs/disease_taxonomy_crosswalk.csv` with `disposition=needs_review`; the review must settle concept/provenance for the first and FL/FLBCL precedence for the second. The grade 3b string was 1 primary record on 2026-12-06 and is a secondary slug only on 2026-12-21. The five blank primary values are called out as a separate baseline cohort. |
| 3 | `?disease=` and `?disease_category=` need separate baselines; `Other` and `DLBCL` take different paths. | §11 now separates the two parameters, includes the complement-over-slugs `?disease=Other`, the explicit `?disease_category=Other`, the literal `?disease=DLBCL` path, and requires preserving `Other` and installation-specific `PC`/`LEU`. |
| 4 | The seed count hid six installation differences on `ctomop_dev`: four category overrides (`LEU` ×3, `DLBCL` ×1) and two PC-only rows. | The crosswalk has `installation_category`/`installation_note` columns, records the three leukaemia overrides and adds `Malignant neoplasm of prostate` and `Prostate Cancer` under `PC`. `Diffuse large B-cell lymphoma` matches the clean `0325` seed, not an installation override. The audit asserts the five case-only pairs agree on their target. |
| 5 | §11 was an occurrence count, not a Phase 1 baseline. | §11 now counts distinct persons, separates user-edited identity, cross-tabs scalar `disease_slug` against `disease_slugs` (37 dual records on 2026-12-06; 89 on the 2026-12-21 re-run), aggregates alias-equivalent Episode keys and line parents, and covers field/answer scopes by disease. |

The `ctomop_dev` baseline was re-run on 2026-12-21 and the drift from the
2026-12-06 snapshot is recorded in the baseline document; the crosswalk is
still `proposed`, not clinically approved.

The low-severity review findings (line references pointing at docstrings,
`PROD_DATABASE_URL`) are corrected above. The plan remains a **planning**
artifact: it deliberately records clinical decisions as gates rather than
inventing them.
