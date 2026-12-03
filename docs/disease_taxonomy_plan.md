# Disease taxonomy restructuring (#2968) — inventory and delivery plan

Status: decisions recorded after independent Codex Astra review, 2026-12-03.
Ready for owner confirmation of the Phase 4 draft before filing child issues.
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
| `patient_record_service._canonicalize_disease` (`:2608`) | A mapped name becomes the **category label**. `_CATEGORY_TITLES_FALLBACK` (`:2524`) is the 5-category map. | Every FL/MCL/DLBCL name enters `PatientRecord.disease` as `B-Cell Lymphomas`; `disease_slug` becomes `b-cell-lymphomas`. |
| `_CANONICAL_DISEASES` (`:2678`) | Five exact strings shared with EXACT/CancerBot: MM, FL, BC, CLL, MCL. | New/collapsed names stop matching CancerBot's trial disease keys; adding titles is a **precedence** change, not proof of eligibility. **[Astra]** |
| `disease_profiles.SEED_DISEASE_FIELDS` (`:45`) | 96 field memberships keyed by category code (BC 28, FL 13, MM 26, CLL 21, MCL 8). Migrations `0347` (88) + `0383` (8) seed them. | Merging FL/MCL/DLBCL gives them one extension; a disease can no longer own a field. |
| `FieldDiseaseMembership` / `FieldChoiceDisease` | `disease` columns hold `DiseaseCategoryChoice` codes. | Same collapse for field scope and answer scope. |
| `DiseaseTab.tsx:417` | A `switch` on a disease type derived from the category picks the hand-authored section (breast, lymphoma/FL, myeloma, CLL, MCL). DLBCL has no section. | `B-Cell Lymphomas` can render only one section; DLBCL still has none. |
| `patient_visible_fields.DISEASE_TYPE_CATEGORY` (`:91`) | Maps `breast/lymphoma/myeloma/cll/mcl` → `BC/FL/MM/CLL/MCL`. | One category cannot map to five sections. |
| `disease_relevance.patient_diseases` (`:227`) | Returns category codes; `disease_relevance.diseases()` returns every category but `Other`. | Relevance sets and `?disease=` API keys collapse. `RelevanceSignal.disease` is `max_length=10` (`models.py:2678`), narrower than the 40-character sketch. **[Astra]** |
| `genomics_catalog.disease_code` (`:69`) | Built-in aliases plus `DiseaseCategoryMapping`; returns category codes. | Genomics priority markers (`genomics_catalog_v1.json`) are category-coded. |
| `treatment_catalog._CATEGORY_TO_NCI` (`:21`) | `BC→C9335`, `MM→C3242`, `FL→C3209`, `CLL→C2987`, `MCL→MCL`, `Other→''`. | Therapy catalog selection cannot distinguish SMM/MGUS/FLBCL etc. |
| `patient_portal/api/views.py:1748` | `?disease_category=` expands mapping rows; `?disease=` resolves the enum then exact name/slug. | Category filter works, disease filter becomes ambiguous. |
| `views.py:1872` | Patient-list filter options: categories + `diseases_by_category` from the mapping table. | The dropdown still shows all 141 names. |
| `views.py:6851` | Analytics labels are derived from category titles. | Org disease stats merge FL/MCL/DLBCL. |

### 2.3 Additional consumers found by the independent review **[Astra]**

| Area | Missed consumer | Consequence |
|---|---|---|
| Patient writes / ingest | `patient_record_service.py:2224` (direct edit slug), `omop_write_service.py:195` (50-char truncation), `patient_portal/api/views.py:3512` and `:5330` (FHIR recognizer), `provisional_record.py:469`/`:1445` | Dropdown-only fix leaves PATCH, refresh, FHIR upload and the provisional pass disagreeing on identity. The FHIR uploader emits `MM` as a slug. |
| Multiple cancers / PHR | `serializers.py:1073`, `disease_profiles.py:265`, `PatientDetail.tsx:1044`, `DiseaseTab.tsx:450`, `cancer_details.py:46`/`:274`, `phr/views.py:281`/`:506`, `phr/labs.py:199`, `phr/therapy.py:313` | FL and MCL on the **same patient** can lose sections, misattribute measurements and mix chart overlays. |
| Proposals / attestation | `provisional_record.py`, `custom_field_values.py:662`, `provisional_confirm.py:125`, `provisional.ts:35`/`:141`, `fieldScope.ts:75` | A collapsed slug can admit another diagnosis's proposal; a missing section can let a patient confirm past an invisible blocker. |
| Curation / extraction | `concept_to_code.py:78`/`:97`, `ConceptToCodeTab.tsx:274`, `FieldMappingPage.tsx:287`, `mappingHub.ts:46`, `DiseaseCategoryPage.tsx:206`, `RelevanceSignalsPage.tsx:25`, `serializers.py:2062`, `field_choices.py:240`, `disease_field_sets.py:130` | Other endpoints keep rejecting aliases or exporting different scopes. `RelevanceSignalsPage` hardcodes five diseases. |
| Editors / federation | `GeneralTab.tsx:216`, `useDiseaseCategories.ts:38`/`:196`, `PatientList.tsx:158`/`:263`, `federation/PatientInfo.tsx:38`, `therapyContext.ts:5`, `federation/patientFormStore.ts:326`, `TherapyLinesPanel.tsx:57`, `api/urls.py:35` | A standalone dropdown test can coexist with an ht-phr DLBCL patient seeing FL fields or an empty therapy picker. Category change can clear the stored disease. |
| Therapy / surveys | `therapy_line_import.py:51`/`:72`, `episode_service.py:389`, `survey_record_mapping.py:494`, `survey_record_revision.py:220`, `api/regimens.py:26`, `views.py:12968`, `patient_record_service.py:3948` | Two valid line 1s can become a duplicate; a slug change can suppress POD24. |
| Transfer / fixtures | `reference_transfer.py:105`/`:129`, `field_curation_transfer.py:247`/`:654`/`:810`, `instance_data.py:147`, `patient_transfer.py:358`, `copy_reference_data.py:34`, `dump_field_curation.py:33`, `load_field_curation.py:81` | Answer scope is deleted before unknown codes are filtered; zero rows offers the answer to everyone. `Disease.code` is copied as a natural key. |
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
| `0347`, `0383` | 96 `FieldDiseaseMembership` rows |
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
    taxonomy_code = models.SlugField(unique=True)  # NEW: stable identity
    category = models.ForeignKey(DiseaseCategoryChoice, null=True, ...)
    acronym = models.CharField(max_length=20, blank=True)
    active = models.BooleanField(default=True)     # selectable in the picker
    # no single `parent`: catalog and trial crosswalks are separate

class DiseaseAlias(models.Model):
    name = models.TextField()
    disease = models.ForeignKey(Disease, ...)
    namespace = models.CharField(max_length=20)  # diagnosis | category | catalog | trial
    provenance = models.CharField(max_length=40)
    # unique on (namespace, normalized name)
```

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

1. **Never rewrite a patient's stored disease when the old value already has a
   canonical disease.** The five existing canonical names keep their strings
   and slugs; `PatientRecord.disease_slugs` stays stable.
2. **Old names become aliases, not deletions.** Every one of the 141 rows gets
   an explicit reviewed disposition: a canonical disease, `Other`, or
   "context only". The DB enforces exact-text uniqueness while the API checks
   `iexact`; normalize a separate unique key. **[Astra]**
3. **Status, history and location names stay resolvable.** They disappear from
   the picker but resolve on ingest and in filters.
4. **Acronyms are aliases.** `MM`, `SMM`, `MGUS`, `FL`, `DLBCL`, `MCL`, `CLL`,
   `SLL`, `MBL`, `LPL`, `MZL`, `BL`, `PMBCL`, `HGBL`, `FLBCL`, `LBCL`, `PCL`
   resolve to their disease.
5. **`Other` keeps its meaning.** A diagnosis with no canonical disease
   resolves to `Other`; `Other` has no extension. Curator-created categories
   (`PC`, `PANC`, ...) and their mappings are preserved, not overwritten.
6. **Legacy codes are namespaced aliases.** `?disease=FL`, field scope `FL`
   and feedback `FL` must continue to mean **follicular lymphoma**, not the
   whole BCL category. `?disease_category=FL` historically selected the FL
   cohort; expanding it to every BCL patient is a cohort change that must be
   preserved as legacy behavior or explicitly versioned. **[Astra]**
7. **Scope migration is explicit.** Existing memberships move from category
   code to disease taxonomy code with a reviewed table. Category-wide fields
   are duplicated per disease only where clinicians confirm they apply;
   removing the last membership makes a field **base**, which broadens it to
   everyone. `0376`'s `hematologic_spread` scope needs its own review. **[Astra]**
8. **The migration is idempotent and reversible where feasible.** Unrecognised
   values are preserved and logged, per the vocabulary-remap rule in
   `AGENTS.md`.
9. **Transfer and fixtures move taxonomy first.** `copy_reference_data`,
   `field_curation_transfer` and `patient_transfer` must load the new taxonomy
   before memberships; an old fixture must not turn a restricted answer into a
   global one. **[Astra]**

## 6. Phased delivery (epic, not one PR)

**[Astra]** Reordered: do not activate the picker until scope and the minimum
consumer contract exist.

| # | Child issue | Content | Depends on | Estimate |
|---|---|---|---|---:|
| 1 | Clinical crosswalk and migration audit | Reviewed disposition for all 141 spellings, 25 diagnoses, legacy codes and installation conflicts; count ambiguous historical records | — | 2–3 d + clinical |
| 2 | Additive taxonomy schema and seed (A) | Extend `Disease` with `taxonomy_code`/category/acronym/active; `DiseaseAlias`; seed categories, 25 diseases, 141 aliases; opt-in read API; legacy responses unchanged | 1 | 3–4 d |
| 3 | Resolver, writers and Episode compatibility | PATCH, shared form, OMOP refresh, provisional pass and FHIR agree on identity; old Episode parents, two line 1s, primary ranking and pending edits survive replay | 2 | 3–5 d |
| 4 | Scope and transfer (C) | Same-group FL+MCL retains distinct fields, answers, relevance signals and genomics markers; old fixtures and copies preserve restricted/retired scopes | 3 + clinical | 5–7 d |
| 5 | Consumer contract (minimum E) | Existing therapy keys and five CB titles pass fixtures; all 25 diseases have an explicit supported/unsupported outcome per consumer | 2 | 2–3 d |
| 6 | Picker, curator UI, filters and federation (activate B) | Standalone and ht-phr show reviewed choices/sections; saved cohorts, exports, multi-disease stats and confirmations agree with the API | 4, 5 | 3–5 d |
| 7 | Versioned re-derivation rollout | Staging preview accounts for every changed diagnosis, slug, proposal and line owner before a resumable backfill; unresolved cases keep evidence | 6 | 2–3 d |
| 8 | Breast attributes (#2969) | Laterality and location from attributable evidence; unknown retained where history cannot support a value | 2, #2969 | 2–3 d |

Phase A can be one PR only if it is **additive and invisible** to existing
readers. Today the category endpoint enumerates every row, and relevance
immediately supports every category except `Other`, so seeding BCL in the live
table publishes it to old clients. Schema plus an isolated seed/read API can
ship together; live alias remapping, destructive cleanup and patient
re-derivation stay in later releases. **[Astra]**

## 7. Acceptance criteria (epic-level)

1. The **default seed** offers 5 categories (4 + Other) and 25 selectable
   diseases; installation-specific categories (PC, PANC) and their mappings
   are preserved. "Exactly five" describes the default seed only. **[Astra]**
2. No alias, status, history or location entry appears in the disease picker.
3. Choosing `B-Cell Lymphomas` then `Diffuse Large B-Cell Lymphoma` stores
   `Diffuse Large B-Cell Lymphoma`; it does not store `B-Cell Lymphomas`.
4. A record with `Follicular Lymphoma` and a record with `Mantle Cell
   Lymphoma` get different field extensions and different disease-tab
   sections. A **single patient with both** also keeps both sections, both
   line sets and correctly attributed facts. **[Astra]**
5. All 141 seeded names, acronyms and legacy codes resolve through the
   namespaced alias resolver; a reviewed "context only" or "unresolved"
   outcome is allowed. Every source spelling has an explicit disposition.
6. The five existing CancerBot-compatible disease strings, `Disease.code`
   values, therapy-regimen FKs and outcome M2Ms are unchanged; `disease_slug`
   for existing records does not change. **[Astra]**
7. `?disease=FL` still means follicular lymphoma. `?disease_category=BC` /
   `BN` and the category label return the same cohort; a saved
   `?disease_category=FL` keeps its old follicular-lymphoma cohort, and the
   BCL filter is a separate value. **[Astra]**
8. Pre-upgrade Episodes still resolve after a rename; a patient with FL and
   MCL keeps two line 1s, correct outcomes and PHR tracks. **[Astra]**
9. No patient record loses a disease value; the migration reports every
   unmapped value instead of dropping it.
10. The relevance API, genomics catalog and therapy picker accept a disease
    key and return per-disease results; `RelevanceSignal.disease` fits the new
    key length. Old category codes still resolve.
11. Reference copy and field-curation import preserve restricted and retired
    scopes; an old fixture cannot make an answer global. **[Astra]**
12. Tests cover the alias resolver, both filters, scope migration, tab
    selection, Episode compatibility, transfer and the five legacy names.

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

- Adding the breast laterality/location attributes themselves (#2969).
- Changing CancerBot/EXACT matching code in their repositories; promop
  publishes the crosswalk and contract.
- Re-curating therapy regimens for the 16 new diseases; each disease gets an
  explicit supported/unsupported catalog and trial disposition.
- Replacing `PatientRecord`'s flat table with per-disease tables.

## 10. Decisions (owner, 2026-12-03)

Round 1:

1. **Phased delivery** (A taxonomy, B picker, C disease-level scope, D breast
   consolidation, E downstream contract), not one large PR.
2. Category name: **Breast Neoplasms**.
3. New category codes: **BN / PCD / BCL / CLLR**, with legacy
   `BC/MM/FL/CLL/MCL/DLBCL` as aliases.
4. **25 default selectable diseases** plus aliases; everything else resolves to
   `Other` or a reviewed context-only alias.
5. New **`DiseaseAlias`** table, not an extra flag on
   `DiseaseCategoryMapping`.
6. **#2968 before #2969**: old breast spellings become aliases now; laterality
   and location attributes are added in #2969.

Round 2 (after the Astra review):

7. **Extend the existing `Disease` vocabulary** with `taxonomy_code`, category,
   acronym and active flag. Do not create a second disease table.
8. **Keep `disease_slug`** as the persisted patient/Episode identity. The
   taxonomy code is internal; Episode keys are not rewritten. New aliases make
   old keys continue to resolve.
9. **Preserve the legacy `?disease_category=FL` cohort.** It keeps selecting
   follicular lymphoma; the new BCL filter is a separate value. This is not a
   silent cohort expansion.
10. **Activate the picker only after Phase C and minimum Phase E.** No public
    dropdown, ht-phr routing or federated activation before scope and consumer
    contracts exist.
11. **Keep `Disease.code` unchanged** (`C3242`, `C3209`, `C9335`, `C2987`,
    `MCL`, `DLBCL`, `C4872`, `C5105`, `other`). `taxonomy_code` is added
    alongside it for diagnosis identity.
12. **Breast DCIS/LCIS, history, family history and high-risk entries are
    context-only aliases of Breast Cancer**: resolvable, hidden from the
    picker, and dispositioned again in #2969 if they need their own attributes.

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
  lymphoma only), while field/answer scope and relevance signals keep the
  historical profile key they were written with. New disease keys select one
  disease.
- Clinical sign-off is required for the 25 dispositions and for the per-disease
  field/catalog/trial mapping. The engineering spec can seed defaults, but it
  must not invent clinical scope.

## 11. Measurement commands

Staging/production distribution was not queried in this session because no
database credential was available. In this repository production and staging
are reached by naming `DATABASE_URL` explicitly (`$PROD_DATABASE_URL` /
`$STAGING_DATABASE_URL`); `PROD_DATABASE_URL` alone is not the connection
variable. **[Astra]** These read-only queries quantify the migration:

```sql
-- current categories and their mapping counts
SELECT category, count(*) FROM disease_category_mapping GROUP BY 1 ORDER BY 2 DESC;

-- distinct disease text on records and how many patients carry each
SELECT disease, count(*) FROM patient_record
WHERE disease IS NOT NULL AND disease <> ''
GROUP BY 1 ORDER BY 2 DESC;

-- names on records that no mapping resolves
SELECT p.disease, count(*) FROM patient_record p
LEFT JOIN disease_category_mapping m ON lower(m.disease_name) = lower(p.disease)
WHERE p.disease IS NOT NULL AND p.disease <> '' AND m.id IS NULL
GROUP BY 1 ORDER BY 2 DESC;

-- memberships by category
SELECT disease, count(*) FROM field_disease_membership GROUP BY 1 ORDER BY 2 DESC;

-- records with more than one cancer and their slugs
SELECT person_id, disease, disease_slug, disease_slugs FROM patient_record
WHERE jsonb_array_length(COALESCE(disease_slugs, '[]'::jsonb)) > 1;
```
