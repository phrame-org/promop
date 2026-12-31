# Disease.code allocation and existing-row dispositions (#3098)

Status: Phase 1 decision record (2026-12-07), updated after clinical sign-off
in #3097 (2026-12-21). Phase 2 schema, seed, aliases and tests are implemented
on `cb-v2` (migrations `0435`/`0436`); merging remains gated by the #3100
migration-graph synchronization (`#3102`) and the remaining engineering slice
of #3098 (`#3113`). The reviewed decisions are applied in
`docs/disease_taxonomy_crosswalk.csv` and `docs/disease_taxonomy_codes.csv`.

Related: #2968 (epic), #3064 (Phase 1 crosswalk, baseline and CSV), #3097
(clinical names), #3099 (progression and scope), #3100 (lineage), #3113
(engineering slice, draft).

The machine-readable 28-row allocation is
`docs/disease_taxonomy_codes.csv` in #3064. This document records what the CSV
does not carry: the nine existing rows' keep/rename/merge/retire decisions,
terminology provenance, conflict audit, and the unsupported consumer contract.
The table below is the reviewed view of the same 28 rows; it is not a second
allocation file.

The CSV's current columns are `category`, `taxonomy_code`, `disease`,
`proposed_disease_code`, `code_source`, `code_review_status`,
`catalog_disposition`, `phase6_active`, `source_note`, `notes` and `status`.
This document adds `acronym`, `phase2_active` and the existing-row action. If
#3064 is updated before merge, add those three columns there and keep this
document as the reviewed disposition; do not create a second CSV.

## 1. Inputs

| Source | What it supplies |
|---|---|
| `docs/disease_taxonomy_plan.md` §4, §5, §10 | Two-level model, `dx-*` keys, migration rules, owner decisions |
| `docs/disease_taxonomy_crosswalk.csv` (#3064) | 188 rows (source spellings plus `dx-*` keys and acronyms), target `dx-*` / context-only / Other, #3097's five data questions and #3099's three rules |
| `docs/disease_taxonomy_baseline.md` (#3064) | `ctomop_dev`, 2026-12-06: 3,008 records, 143 mapping rows, 9 categories, current cohort counts |
| `docs/disease_taxonomy_codes.csv` (#3064) | 28 proposed rows: 25 diseases + lung, colorectal, `other` |
| NCIt EVS REST (`api-evsrest.nci.nih.gov`, checked 2026-12-07) | Preferred term and synonyms for every NCIt candidate and every existing numeric code |
| #3113 `docs/disease_catalog_consumer_contract.md` | Engineering contract for an unsupported diagnosis, both mounts and both UI surfaces |

Owner split: terminology lookup and provenance are owned by @LeoMo42;
clinical equivalence and names remain #3097 / #3099; the Phase 2 migration
belongs to a separate Phase 2 issue.

## 2. The 25 selectable diseases

`P2 active` is the Phase 2 seed value. All 25 rows are seeded `active=False`;
`Disease.active` gates the new disease list, not the existing therapy catalog.
`P6 active` is the Phase 6 value after the picker is published. `Catalog` is
the disposition, not a guarantee that the rows already exist.

| Category | `dx-*` | Display title | Acronym | `Disease.code` | Code source | Review status | Catalog | P2 active | P6 active | Existing row action |
|---|---|---|---|---|---|---|---|---|---|---|
| BN | `dx-breast` | Breast Cancer | BC | `C9335` | NCIt (preferred: Malignant Breast Neoplasm; synonym: Breast Cancer) | approved (existing) | Existing | false | true | keep code/title/PK |
| PCD | `dx-mm` | Multiple Myeloma | MM | `C3242` | NCIt (preferred) | approved (existing) | Existing | false | true | keep code/title/PK |
| PCD | `dx-smm` | Smoldering Multiple Myeloma | SMM | `C7149` | NCIt candidate (preferred) | needs terminology review | Unsupported | false | true | new |
| PCD | `dx-mgus` | Monoclonal Gammopathy of Undetermined Significance | MGUS | `C3996` | NCIt candidate (preferred) | needs terminology review | Unsupported | false | true | new |
| PCD | `dx-pcl` | Plasma Cell Leukemia | PCL | `C3180` | NCIt candidate (preferred) | needs terminology review | Unsupported | false | true | new |
| PCD | `dx-sbp` | Solitary Bone Plasmacytoma | SBP | `C7812` | NCIt candidate (preferred: Solitary Plasmacytoma of Bone; synonym: Solitary Osseous Plasmacytoma) | needs terminology review | Unsupported | false | true | new |
| PCD | `dx-emp` | Extramedullary Plasmacytoma | EMP | `C4002` | NCIt candidate (preferred: Extraosseous Plasmacytoma; synonym: Extramedullary Plasmacytoma) | needs terminology review | Unsupported | false | true | new |
| PCD | `dx-al` | AL Amyloidosis | AL | `C158963` | NCIt candidate (preferred) | needs terminology review | Unsupported | false | true | new |
| PCD | `dx-poems` | POEMS Syndrome | POEMS | `C80303` | NCIt candidate (preferred) | needs terminology review | Unsupported | false | true | new |
| PCD | `dx-pcn` | Plasma Cell Neoplasm, Unspecified | PCN | `C4665` | NCIt approved by #3097 (Plasma Cell Neoplasm; broader than NOS, retained as distinct taxonomy identifier) | approved | Unsupported | false | true | new |
| BCL | `dx-fl` | Follicular Lymphoma | FL | `C3209` | NCIt (preferred) | approved (existing) | Existing | false | true | keep code/title/PK |
| BCL | `dx-flbcl` | Follicular Large B-Cell Lymphoma | FLBCL | `C7192` | NCIt candidate (preferred: Grade 3b Follicular Lymphoma; synonym: FLBCL / Follicular Large B-Cell Lymphoma) | needs terminology review | Unsupported | false | true | new |
| BCL | `dx-lbcl` | Large B-Cell Lymphoma, Unspecified | LBCL | `LOCAL-LBCL-NOS` | local proposal; NCIt C8851 is DLBCL, not this residual bucket | needs terminology review | Unsupported | false | true | new |
| BCL | `dx-dlbcl` | Diffuse Large B-Cell Lymphoma | DLBCL | `DLBCL` | existing local code (NCIt equivalent C8851; code stays) | approved (existing) | Limited (Phase 5 verifies) | false | true | keep code/title/PK |
| BCL | `dx-mcl` | Mantle Cell Lymphoma | MCL | `MCL` | existing local code (NCIt equivalent C4337; code stays) | approved (existing) | Existing | false | true | keep code/title/PK |
| BCL | `dx-mzl` | Marginal Zone Lymphoma | MZL | `C4341` | NCIt candidate (preferred) | needs terminology review | Unsupported | false | true | new |
| BCL | `dx-pmbcl` | Primary Mediastinal Large B-Cell Lymphoma | PMBCL | `C9280` | NCIt candidate (preferred; clinical acronym `PMBCL`, NCIt synonyms `PMBL`/`PMLCL`) | needs terminology review | Unsupported | false | true | new |
| BCL | `dx-hgbl` | High-Grade B-Cell Lymphoma | HGBL | `C138211` | NCIt candidate (preferred: High Grade B-Cell Lymphoma) | needs terminology review | Unsupported | false | true | new |
| BCL | `dx-bl` | Burkitt Lymphoma | BL | `C2912` | NCIt candidate (preferred) | needs terminology review | Unsupported | false | true | new |
| BCL | `dx-lpl` | Lymphoplasmacytic Lymphoma | LPL | `C3212` | NCIt candidate (preferred) | needs terminology review | Unsupported | false | true | new |
| BCL | `dx-bcl-oth` | Other Specified B-Cell Lymphoma | BCL-other | `LOCAL-BCL-OTHER` | local proposal; no exact NCIt entity | needs terminology review | Unsupported | false | true | new |
| BCL | `dx-bcl-nos` | B-Cell Lymphoma, Unspecified | BCL-NOS | `C3457` | NCIt approved by #3097 (B-Cell Non-Hodgkin Lymphoma; do not infer a subtype) | approved | Unsupported | false | true | new |
| CLLR | `dx-cll` | Chronic Lymphocytic Leukemia | CLL | `C2987` | existing legacy code; current NCIt C2987 is Diarrhea, CLL is C3163. The code stays for therapy/import compatibility. | approved (existing) | Existing | false | true | keep code; keep stored title `CLL`, full name becomes a display alias |
| CLLR | `dx-sll` | Small Lymphocytic Lymphoma | SLL | `C7540` | NCIt candidate (preferred; `SLL` acronym) | needs terminology review | Unsupported | false | true | new |
| CLLR | `dx-mbl` | Monoclonal B-Cell Lymphocytosis, CLL-Type | MBL | `C199373` | NCIt candidate (preferred: Monoclonal B-Cell Lymphocytosis, Chronic Lymphocytic Leukemia Type) | needs terminology review | Unsupported | false | true | new |

## 3. The three legacy rows

These are not in the 25-disease picker. They keep their primary keys, codes and
titles for existing links and filters. They are never seeded active or
categorised.

| Stored title | `Disease.code` | Code source | Catalog | P2 active | P6 active | Action |
|---|---|---|---|---|---|---|
| Lung Cancer | `C4872` | existing legacy code; current NCIt C4872 is Breast Carcinoma, lung carcinoma is C4878. Do not treat as an NCIt code. | Legacy links only | false | false | keep row/PK/code; uncategorised; not in the picker |
| Colorectal Cancer | `C5105` | existing NCIt code, but NCIt's preferred term is Colorectal Adenocarcinoma; the title is broader than the code. | Legacy links only | false | false | keep row/PK/code; uncategorised; not in the picker |
| Other | `other` | local sentinel | Legacy sentinel | false | false | keep row/PK/code; no `taxonomy_code`; not a diagnosis |

## 4. The nine existing rows, one by one

No row is renamed, merged or retired in Phase 2. "Retire" below means retire
from the picker, never delete: a `Disease` PK is referenced by
`DiseaseTherapyRegimen`, `TherapyOutcome.diseases` and the transfer/copy path.

| Code | Stored title | Canonical display | Acronym | Category | `dx-*` | P2 active | P6 active | Disposition |
|---|---|---|---|---|---|---|---|---|
| `C9335` | Breast Cancer | Breast Cancer | BC | BN | `dx-breast` | false | true | keep; existing catalog |
| `C3242` | Multiple Myeloma | Multiple Myeloma | MM | PCD | `dx-mm` | false | true | keep; existing catalog |
| `C3209` | Follicular Lymphoma | Follicular Lymphoma | FL | BCL | `dx-fl` | false | true | keep; existing catalog |
| `C2987` | CLL | Chronic Lymphocytic Leukemia | CLL | CLLR | `dx-cll` | false | true | keep code and stored title; display alias; existing catalog |
| `MCL` | Mantle Cell Lymphoma | Mantle Cell Lymphoma | MCL | BCL | `dx-mcl` | false | true | keep; existing catalog |
| `DLBCL` | Diffuse Large B-Cell Lymphoma | Diffuse Large B-Cell Lymphoma | DLBCL | BCL | `dx-dlbcl` | false | true | keep; limited catalog |
| `C4872` | Lung Cancer | Lung Cancer | — | — | — | false | false | keep; uncategorised; legacy links only |
| `C5105` | Colorectal Cancer | Colorectal Cancer | — | — | — | false | false | keep; uncategorised; legacy links only |
| `other` | Other | Other | — | — | — | false | false | keep; sentinel; not a diagnosis |

None of the nine is renamed, merged or deleted. `C4872`, `C5105` and `other`
are retired from the picker and stay uncategorised. The six catalog rows are
kept; Phase 6 retires the legacy **category** rows from the picker while the
`Disease` rows stay active under their new categories. `C2987` is the only row
with a title question, and the decision is to keep the stored title (see
§4.1).

### 4.1 `C2987` title decision

Decision: **do not rename the stored `Disease.title` in Phase 2.** It stays
`CLL`; `Chronic Lymphocytic Leukemia` is the canonical display name and a
`DiseaseAlias(namespace='diagnosis')`. Reasons:

- `Disease.code` is the therapy/import natural key and `Disease.title` is
  unique in `VocabularyLookup`; a title change is a data migration with a
  collision risk for a cosmetic gain.
- The five CancerBot-compatible submitted strings keep their meaning;
  `Disease.code` is the compatibility key, and the diagnosis alias carries the
  full display name.
- The resolver already accepts `Chronic Lymphocytic Leukemia` for `C2987`
  (`treatment_catalog._ALIASES` in #3113; the legacy substring path on
  `cb-v2`), so no consumer needs the stored title to change.
  `DISEASE_TITLES` is a code-to-display map; its title branch does not match
  the stored `CLL` row.

Rollout collision check (must return 0 rows before Phase 2 writes aliases):

```sql
SELECT code, title
FROM vocabulary_disease
WHERE lower(title) = lower('Chronic Lymphocytic Leukemia')
  AND code <> 'C2987';
```

On the clean seed the only CLL row is `C2987 / CLL`, so the expected result is
0. An installation that copied reference data or added a `Disease` row must run
this check; `VocabularyLookup` does not enforce case-insensitive title
uniqueness, so the pre-check is the gate, not the database constraint.

The Phase 2 disease-list API must not read `Disease.title` alone for this row:
it would expose `CLL`, while the reviewed display is `Chronic Lymphocytic
Leukemia`. The list must use the reviewed display title (or the diagnosis
alias) and the acronym. If the full name is stored as a `DiseaseAlias`, the
alias uniqueness check in §5.5 is the second gate; do not rely on the
`vocabulary_disease.title` check for it.

### 4.2 `C4872` and `C2987` are legacy codes, not current NCIt codes

The NCIt EVS lookup on 2026-12-07 returned:

- `C2987` → **Diarrhea**; `C3163` → Chronic Lymphocytic Leukemia.
- `C4872` → **Breast Carcinoma**; `C4878` → Lung Carcinoma.

Both rows were seeded and later labelled as NCIt by migration `0057`, so their
`source_name='NCI Thesaurus (NCIt)'` is inaccurate. The code values must not be
renamed (#3098 AC2, plan §10 decision 11), and no new mapping may use them as
NCIt codes. Phase 2 should correct only the provenance metadata:

| Code | Phase 2 `source_name` | Phase 2 `source_url` |
|---|---|---|
| `C2987` | `Legacy HealthTree code (current NCIt C2987 is Diarrhea; CLL is C3163)` | NCIt browser |
| `C4872` | `Legacy HealthTree code (current NCIt C4872 is Breast Carcinoma; lung carcinoma is C7377)` | NCIt browser |
| `MCL` | `HealthTree local code (NCIt equivalent C4337)` | NCIt browser |
| `DLBCL` | `HealthTree local code (NCIt equivalent C8851)` | NCIt browser |
| `other` | `HealthTree sentinel` | blank |

`C5105` stays NCIt-sourced, with a note that the title is broader than NCIt's
preferred term (Colorectal Adenocarcinoma). The same note applies to every
candidate whose proposed display title is an NCIt synonym, paraphrase or
shortened form rather than the preferred term (SBP, EMP, FLBCL, MBL); the code
is verified, the display name is a #3097 decision.

### 4.3 Local codes are deliberate

Two rows keep local codes after the #3097 clinical review; the other two
residual buckets now use the approved NCIt codes:

| Local code | Why not NCIt | Adjacent code that must not be used |
|---|---|---|
| `LOCAL-LBCL-NOS` | "Large B-Cell Lymphoma, Unspecified" is broader than DLBCL; `C8851` is DLBCL. | `C8851` |
| `LOCAL-BCL-OTHER` | "Other Specified B-Cell Lymphoma" has no exact NCIt entity; the nearest terms are specific subtypes. | `C3457`, `C80291` |

`Plasma Cell Neoplasm, Unspecified` now uses `C4665` and `B-Cell Lymphoma,
Unspecified` uses `C3457`, both approved by #3097; they remain distinct
taxonomy buckets so terminology hierarchy never auto-equates them.

`LOCAL-*` values are documented local codes, not NCIt codes. `Disease.code`
accepts them (TextField), and the `dx-*` key stays the identity; a later
terminology review may replace a local code only through the reviewed
allocation, not an ad-hoc rename.

HemOnc is not used for `Disease.code`. Its disease concepts are UUID-based
vocabulary identifiers, while the existing natural key is an NCIt/local short
code used by therapy imports and admin writes; putting a HemOnc UUID in
`Disease.code` would be a rename in all but name. HemOnc remains a candidate
for `DiseaseAlias(namespace='catalog')` where a regimen catalog is HemOnc-based,
not for the identity key.

## 5. Conflict audit

### 5.1 Database constraints

| Table/column | Constraint | Consequence for this allocation |
|---|---|---|
| `vocabulary_disease.code` | `unique=True` (`VocabularyLookup`) | All 28 codes must be unique. The 19 new codes do not collide with the nine existing codes. |
| `vocabulary_disease.title` | `unique=True`, case-sensitive | New titles must be unique. The pre-check for case-insensitive duplicates is separate. |
| `vocabulary_disease.taxonomy_code` (Phase 2) | unique, max 10; nullable required for the legacy rows | The 25 get `dx-*`; `C4872`, `C5105` and `other` have no taxonomy code. Make the column `null=True` (Postgres permits multiple NULLs), or assign reviewed sentinel keys; a non-null unique column cannot hold three blanks. |
| `disease_category_choice.code` | `unique=True`, max 30 | `BN`, `PCD`, `BCL`, `CLLR` are new; the seven existing codes and installation codes are untouched. |
| `disease_category_mapping.disease_name` | `unique=True` (exact text) | One spelling maps to one category. The API checks `iexact`; the alias seed folds case. |
| `disease_alias` (Phase 2) | unique on `(namespace, normalized name)` | The same spelling may exist in `diagnosis`, `category`, `catalog` and `trial` namespaces; it may not repeat inside one namespace. |
| `relevance_signal.disease` | `max_length=10` | The longest `dx-*` keys are `dx-bcl-oth` and `dx-bcl-nos` at 10 characters. All 25 fit; no widening needed for these keys. |
| `field_disease_membership.disease` | `max_length=30` | All `dx-*` keys fit. |

### 5.2 Case-only alias pairs

The 141 seeded `DiseaseCategoryMapping` spellings contain five case-only pairs,
so the source spellings normalize to 136 rows, keeping the accepted display
spelling:

- `Multiple Myeloma` / `Multiple myeloma`
- `Multiple myeloma in remission` / `MULTIPLE MYELOMA IN REMISSION`
- `Follicular Lymphoma` / `Follicular lymphoma`
- `Chronic Lymphocytic Leukemia` / `Chronic lymphocytic leukemia`
- `Mantle Cell Lymphoma` / `Mantle cell lymphoma`

The resolver folds case before lookup. A missing disposition for any mapping
row (including the two installation PC rows and the two unmatched record
spellings) is an audit failure, not an empty alias.

`136` is the normalized count of the 141 source spellings, not the total alias
count. The crosswalk adds the 25 `dx-*` keys and 18 acronym rows (`BC`, `MM`,
`SMM`, `MGUS`, `PCL`, `FL`, `FLBCL`, `LBCL`, `DLBCL`, `MCL`, `MZL`, `PMBCL`,
`HGBL`, `BL`, `LPL`, `CLL`, `SLL`, `MBL`; SBP, EMP, AL, POEMS and PCN have no
acronym row) as resolver aliases; Phase 2/4 must seed or accept those too. The
188-row crosswalk is `141 original spellings + 25 dx keys + 18 acronyms + 2 PC
+ 2 unmatched`; the alias seed normalizes the 141 to 136, seeds only the
diagnosis subset into the diagnosis namespace, and dispositions the
context-only/`other` rows separately. It must not drop the `dx-*` or acronym
aliases.

### 5.3 The same spelling in two namespaces

`MM`, `FL`, `MCL`, `CLL`, `DLBCL` and `BC` appear in both the diagnosis
namespace and the legacy category namespace:

- `diagnosis`: `BC` → `dx-breast`, `MM` → `dx-mm` (one disease), `FL` →
  `dx-fl`, `CLL` → `dx-cll`, `MCL` → `dx-mcl`, `DLBCL` → `dx-dlbcl`.
- `category`: `MM`, `FL`, `MCL`, `CLL`, `DLBCL` keep the historical **cohort**
  (a set of diseases), and `BC` is the Breast Cancer cohort.

There is no context-free `resolve("MM")` that returns both. Every resolver call
names its namespace. In Phase 1 the patient filters are unchanged; Phase 6
owns the legacy-cohort table and the filter rewrite.

### 5.4 Installation conflicts: PC, LEU and DLBCL

`PC` and `LEU` are installation-only categories, not in the default seed.
`DLBCL` is a default category added by migration `0325`, with an installation
mapping override; it is listed here because it collides with the `Disease` row
of the same name.

| Category | Rows | Patients | Disposition |
|---|---:|---:|---|
| `PC` (Prostate Cancer) | 2 mapping rows (`Prostate Cancer`, `Malignant neoplasm of prostate`); 4 `FieldDiseaseMembership` rows in the baseline | 1 (`?disease_category=PC`) | Keep the category, both mappings and the four field memberships. No `Disease` row, no `dx-*`; the therapy catalog is unsupported, but the field extension is not empty. Phase 2 must not delete or re-category them. |
| `LEU` (Leukemia) | 3 mapping rows (acute lymphoid, acute myeloid, AML in remission); 0 field memberships in the baseline | 0 | Keep the category and mappings. No `Disease` row, no `dx-*`; unsupported, base record only. |
| `DLBCL` | 1 mapping row, remapped from `Other` by `0325` | 0 via the literal filter; the 88 activated-B-cell strings do not match the row | Keep the category as a legacy cohort. The `Disease` row `DLBCL` is a different table: inactive in Phase 2, active under `BCL` in Phase 6. Phase 6 retires the category from the picker (`selectable=False`, `published=True`) but does not merge it into `BCL`. |

Phase 2 adds `DiseaseCategoryChoice.selectable/published`. The migration must
not assume "new column = hide": set the pre-existing rows (including PC and
LEU) to their current visible state, then explicitly seed `BN/PCD/BCL/CLLR`
with `selectable=False, published=False`. The default seed must never create
PC or LEU; it must only preserve them.

### 5.5 Name and key collisions

Run these checks before Phase 2 writes the 19 rows and aliases. The first
three must return 0 rows. The pre-flight is expected to return only the nine
intended existing rows, with verified PKs; any other match is a failure.

```sql
-- case-insensitive duplicate titles (the unique constraint is case-sensitive)
SELECT lower(title), count(*)
FROM vocabulary_disease
GROUP BY 1 HAVING count(*) > 1;

-- case-insensitive duplicate codes (the unique constraint is case-sensitive)
SELECT lower(code), count(*)
FROM vocabulary_disease
GROUP BY 1 HAVING count(*) > 1;

-- a code that is another row's title, which makes exact lookup ambiguous
SELECT a.code, b.title
FROM vocabulary_disease a
JOIN vocabulary_disease b ON lower(a.code) = lower(b.title)
WHERE a.id <> b.id;

-- duplicate normalized alias inside a namespace (after Phase 2)
SELECT namespace, lower(name), count(*)
FROM disease_alias
GROUP BY 1, 2 HAVING count(*) > 1;

-- pre-flight against the proposed set, not only installed rows.
-- Load the proposed 28 (code, title) pairs into proposed(code, title) first.
-- Expected: only the nine intended existing rows (matched by id); every
-- other match fails, including a cross-column match.
SELECT 'code' AS kind, p.code, p.title AS proposed_title, d.id, d.code AS installed_code, d.title AS installed_title
FROM proposed p
JOIN vocabulary_disease d ON lower(d.code) = lower(p.code)
UNION ALL
SELECT 'title', p.code, p.title, d.id, d.code, d.title
FROM proposed p
JOIN vocabulary_disease d ON lower(d.title) = lower(p.title)
WHERE lower(d.code) <> lower(p.code)
UNION ALL
SELECT 'code_is_installed_title', p.code, p.title, d.id, d.code, d.title
FROM proposed p
JOIN vocabulary_disease d ON lower(d.title) = lower(p.code)
WHERE lower(d.code) <> lower(p.code)
UNION ALL
SELECT 'title_is_installed_code', p.code, p.title, d.id, d.code, d.title
FROM proposed p
JOIN vocabulary_disease d ON lower(d.code) = lower(p.title)
WHERE lower(d.title) <> lower(p.title);
```

The first three checks compare installed rows only; an installation could
already use `C7149` for a different title, or use `C7149` as another row's
title, and still return zero rows for the first one. The pre-flight compares
both columns in both directions (proposed code vs installed code, proposed
title vs installed title, proposed code vs installed title, proposed title vs
installed code) and returns `d.id`. It must fail on any match unless the id is
one of the nine verified existing rows: the existing PK, code and title are
verified, and the new seed keeps that PK. A new row must not reuse an installed
code or title. Run the same comparison for the proposed category codes and the
proposed alias names in each namespace.

The proposed allocation has no code/title collision and no duplicate title.
The `dx-*` keys are unique and at most 10 characters. The 136 is the normalized
count of the 141 source spellings, not the diagnosis-alias count: the crosswalk
dispositions 90 source spellings as diagnosis (85 after the five case-only
pairs), 17 as context-only and 34 as `other`. Phase 2 must seed only the
diagnosis subset and verify every source row's disposition; 136 proves
coverage, not alias validity.

### 5.6 `Other` is not a disease row

The `Disease` row `other` stays as a legacy sentinel. `Other` is a category
fallback with explicit membership from #3097/#3099, not a live complement, and
it has no extension. The two `Other` filters have different baselines (§6.4),
so Phase 6 must keep two explicit sets or version one; it must not silently
converge them. No new diagnosis is silently added to `Other`. In Phase 1 the
current complement behaviour is unchanged.

## 6. Unsupported consumer contract

The engineering slice is #3113. Its contract is adopted here with two
clarifications: "supported" is per consumer, and the relevance shapes are the
actual HTTP shapes. §6.5 lists the corrections that must land in #3113 before
it leaves draft.

- **Therapy and outcomes:** supported means one of the six catalog-backed codes
  (`C9335`, `C3242`, `C3209`, `C2987`, `MCL`, `DLBCL`) or an exact `Disease`
  row with at least one `DiseaseTherapyRegimen` or `TherapyOutcome` link.
- **Relevance:** supported means a `DiseaseCategoryChoice` other than `Other`
  (including installation categories `PC`/`LEU`), even when its extension is
  empty. An explicit unknown name is a `400`; a patient's set is the union of
  the resolved diseases, so an unsupported primary does not erase a supported
  secondary. An empty patient set means the record resolved no disease.
- **Field scope:** categories, not the therapy catalog; `PC` keeps its four
  configured fields, `LEU` has none (base record only). Both remain
  category-supported even though their therapy catalog is unsupported. The
  Disease tab's `record_category` still follows the legacy category until
  Phase 4; #3113 intentionally leaves that path unchanged.
- **Trial matching:** the record's own disease string; no catalog support rule
  applies in promop.

### 6.1 API shapes

| Consumer | Request | Answer for an unsupported diagnosis |
|---|---|---|
| Regimens (product mount) | `GET /api/v1/therapy-regimens/?disease=<name>&round=<round>` | `200 []` |
| Regimens (packaged mount) | `GET /federation/v1/therapy-regimens/?disease=<name>&round=<round>` | `200 []` |
| Outcomes (product mount) | `GET /api/v1/therapy-outcomes/?disease=<name>` | `200 []` |
| Outcomes (packaged mount) | `GET /federation/v1/therapy-outcomes/?disease=<name>` | `200 []` |
| Supportive therapy write | `POST /api/v1/supportive-therapies/` | `400` with a `regimen_code` error: `Select an available supportive therapy for this disease.` |
| Relevance, explicit disease | `GET /api/v1/relevance/?disease=<name>` | `400` with a `disease` error string: `Unsupported disease '<name>'. Supported: ...` |
| Relevance, by patient | `GET /api/v1/relevance/?person_id=<id>` | `200` with `version`, `person_id`, empty `diseases`, empty `concepts`, empty `unmapped_fields` when no disease on the record resolved; a supported secondary still returns its set |
| Writable fields, explicit disease | `GET /api/v1/patient-records/writable-fields/?disease=<name>` | `400` with a `detail` string: `Unknown disease '<name>'. Choose from the Disease Categories: ...` |
| Relevance signal write | `POST /api/v1/relevance/signals/` | `400` with a per-row error object keyed by the submitted row index, e.g. `{"1": {"disease": ["Unsupported disease '<name>'."]}}` when row index 1 fails (DRF 3.18.2; assert the exact shape in the HTTP test) |
| Trial matching | CancerBot/EXACT compares `PatientInfo.disease` with `trials_trial.disease` | the record's own string; a record whose stored disease names the subtype inherits no parent key. The 19 new diseases get no trial key until Phase 5/6. |

The guarantee above applies to a record whose stored `disease` already names
the subtype. Derivation still flattens legacy spellings through
`_canonicalize_disease`: for example `Smoldering myeloma`, `Plasma cell
leukemia`, `Myeloma-associated amyloidosis`, `Osteosclerotic myeloma` and
`Plasma cell neoplasm` become `Multiple Myeloma`, and the FL/CLL grade/status
variants become their category title. Such a record is a parent record for
every consumer and matches the parent trial string until the Phase 7 identity
correction. Phase 3/7 must not be treated as done by this contract.

Patient relevance has the same caveat through a second path:
`patient_diseases` reads conditions through `disease_keys_on_record`, whose
`disease_slug` canonicalizes them. A PCL-only condition therefore becomes
`multiple-myeloma` and can resolve `MM` until #3113 uses the original condition
name or the crosswalk target. The test matrix above covers PCL-only and
PCL+MM.

The relevance endpoint is product-only; the packaged API has no relevance
route. "Both mounts" in AC3 applies to regimens and outcomes. `Outcomes` for
an absent disease (`''`/`null`) and for `Other` keep the default catalog; that
is not the unsupported case.

### 6.2 UI surfaces

| Surface | What the user sees |
|---|---|
| Standalone Treatment tab, planned picker | No request with the parent code; the picker is empty and says `No disease-specific planned therapies are available for this diagnosis yet.` |
| Standalone therapy-line dialog | `No disease-specific regimens are available for this diagnosis yet. Search all regimens instead.`; the search-all route stays available. |
| Standalone supportive-therapy dialog | The select is disabled and says `No supportive therapies are available for this diagnosis yet.`; saving a new course is disabled. |
| Federated store (`patientFormStore`) | `options: []`, `writable: false`, `retryable: false`, `reason` and `options_note` = `No disease-specific planned therapies are available for this diagnosis yet.` |
| Federated panel (`TherapyLinesPanel`) | The same therapy-line dialog message and the same disabled picker. |
| Patient read | `disease_catalog_code` carries the server-resolved code, or `null` when the diagnosis is unsupported. The client takes it first; the local exact map is only the fallback for an older host payload. |

The empty answer is the contract. A client must say that the catalog is
missing and offer the manual route; it must not render a blank picker with no
explanation.

### 6.3 Test matrix for AC3

| Layer | Case | Expected |
|---|---|---|
| Product API | `GET /api/v1/therapy-regimens/?disease=Smoldering Multiple Myeloma&round=first_line_therapy` | `200 []`, no MM rows |
| Packaged API | same on `/federation/v1/therapy-regimens/` | `200 []` |
| Product API | `GET /api/v1/therapy-outcomes/?disease=Plasma Cell Leukemia` | `200 []`, no MM defaults |
| Packaged API | same on `/federation/v1/therapy-outcomes/` | `200 []` |
| Product API | `GET /api/v1/therapy-regimens/?disease=Follicular Large B-Cell Lymphoma&round=first_line_therapy` | `200 []`, no FL rows |
| Packaged API | same on `/federation/v1/therapy-regimens/` | `200 []` |
| Product API | `GET /api/v1/therapy-outcomes/?disease=Follicular Large B-Cell Lymphoma` | `200 []`, no FL defaults |
| Packaged API | same on `/federation/v1/therapy-outcomes/` | `200 []` |
| Product API | `GET /api/v1/relevance/?disease=Follicular Large B-Cell Lymphoma` | `400`, `disease` error string |
| Product API | `POST /api/v1/relevance/signals/` with Follicular Large B-Cell Lymphoma | `400`, index-keyed per-row error object |
| Product API | `POST /api/v1/supportive-therapies/` with Follicular Large B-Cell Lymphoma | `400`, `regimen_code` error |
| Product API | `GET /api/v1/relevance/?disease=Smoldering Multiple Myeloma` | `400`, `disease` error string |
| Product API | `GET /api/v1/relevance/?disease=Prostate Cancer` | `200`, `diseases: ["PC"]` (fixture: PC category + four memberships, not in the default seed); therapy catalog stays `[]` |
| Product API | `GET /api/v1/relevance/?person_id=<record with only Smoldering Multiple Myeloma>` | `200`, `person_id`, empty `diseases`/`concepts` |
| Product API | `GET /api/v1/relevance/?person_id=<record with only a Plasma cell leukemia condition>` | `200`, empty set (must not resolve MM) |
| Product API | same patient plus a genuine `Multiple Myeloma` condition | `200`, `diseases: ["MM"]` |
| Product API | `GET /api/v1/patient-records/writable-fields/?disease=Smoldering Multiple Myeloma` | `400`, `detail` string |
| Product API | `POST /api/v1/relevance/signals/` with a mixed valid/invalid batch containing Smoldering Multiple Myeloma | `400`, index-keyed per-row error object; the valid row is not reported as created |
| Product API | `POST /api/v1/supportive-therapies/` with Smoldering Multiple Myeloma | `400`, `regimen_code` error |
| Frontend | standalone Treatment tab / dialog / supportive dialog, with SMM and FLBCL | exact empty-state strings, no parent-code request |
| Frontend | federated store / panel, with SMM and FLBCL | `options: []`, `writable: false`, exact note, no parent-code request |
| Regression | `?disease_category=MM/FL/BC/PC`, `?disease=Other` | baseline counts unchanged in Phase 1 |

### 6.4 Legacy cohorts must not move in Phase 1

The engineering slice changes the catalog resolver, not the patient filters.
The baseline counts therefore stay until Phase 6:

- `?disease_category=MM` = 1,000; `?disease_category=FL` = 950;
  `?disease_category=BC` = 1,000; `?disease_category=PC` = 1.
- `?disease=MM` / `FL` / `BC` still resolve the same conditional paths;
  `?disease=Other` remains the current complement (52) until Phase 6.
- `?disease_category=Other` is 0 on the same baseline: the category filter
  reads mapping rows, while `?disease=Other` is a complement. These are two
  different saved cohorts.
- `Disease.code`, `DiseaseTherapyRegimen` FKs and `TherapyOutcome` M2Ms are
  untouched.
- `disease_catalog_code` is additive; the record CSV export suppresses the
  resolution (the field remains a `null` column unless the export filters the
  key out).

Phase 6 must not silently converge the two `Other` filters. One explicit
membership set cannot preserve both the 52-record `?disease=Other` complement
and the 0-record `?disease_category=Other` mapping cohort. Keep two explicit
sets, or version one with #3097 approval and record the before/after counts.
The `Other` **category** remains selectable and published after Phase 6 (the
fifth category of the 4+Other default); the `other` `Disease` row stays
inactive and unpickable. #3097 Q3/Q4 decide whether the FL/BC cohort numbers
are preserved as-is or versioned.

### 6.5 Corrections required in #3113 before it leaves draft

These are findings against the draft engineering slice, not Phase 1 decisions.
They do not change the allocation above.

1. **`UNSAFE_CATEGORY_PROMOTIONS` is category-wide, but the unsafe set is
   name-specific.** `MM`, `FL` and `CLL` are blocked as whole categories, so
   every non-exact mapping row under them is unsupported, including names that
   the crosswalk dispositions to the parent disease: `Follicular lymphoma
   grade 3a` -> `dx-fl`, `Multiple myeloma in remission` -> `dx-mm`,
   `Relapse multiple myeloma` -> `dx-mm`, `Chronic lymphoid leukemia in
   remission` -> `dx-cll`. The ticket only requires SMM, MGUS, PCL, FLBCL,
   MBL and the other split diagnoses not to inherit. Fix: require an approved
   per-name target for promotion, not a category-wide rule or a denylist
   (which would still promote every unreviewed new spelling). The target is
   different per consumer:
   - therapy catalog: an approved `dx-*` diagnosis target;
   - relevance and explicit `writable-fields/?disease=` reads: an approved
     category target, which may be an installation category (`PC`, `LEU`)
     even when there is no `dx-*`. The Disease tab's `record_category` keeps
     its legacy category lookup through Phase 3/4; #3113 deliberately does
     not change it, so do not apply this rule to the tab.
   `Family history of breast cancer` is the existing example: the crosswalk
   marks it `context_only`, but the `BC` category promotes it into relevance.
   Add tests for a reviewed remission alias, a context-only spelling, an
   unreviewed spelling, and `Prostate Cancer` → relevance `PC` with an empty
   therapy catalog. This is the highest-risk correction: it is a catalog
   **and relevance** regression for existing records, not merely a missing
   new-disease case.
2. **DLBCL category promotion is ambiguous.** The contract calls `DLBCL` safe
   because the 25-list does not split DLBCL itself, but the large B-cell family
   is split (PMBCL, HGBL, LBCL, FLBCL) and `DiseaseCategoryMapping` is
   curator-editable. Both the catalog resolver (`_CATEGORY_TO_NCI`, which now
   has `'DLBCL': 'DLBCL'` in #3113) and the relevance resolvers
   (`genomics_catalog.disease_code`, `disease_profiles.resolver`) promote any
   DLBCL mapping row, so a mis-filed PMBCL or HGBL row would inherit DLBCL's
   catalog and relevance set. The one seeded DLBCL row is exact and already
   resolves. Fix: add the reviewed exact DLBCL spellings to `_ALIASES`, or
   resolve the mapping row's crosswalk target, in both paths; keep a non-exact
   DLBCL name unsupported until it has its own alias. Test that the exact
   spelling keeps the catalog and a non-exact name gets no catalog and
   `400`/empty relevance.
3. **The federated store treats `Other` as unsupported.** `patientFormStore`
   computes `namedDisease` without excluding `Other`, while `TreatmentTab`
   excludes it. `Other` is a sentinel, not a named diagnosis; both surfaces
   must agree. Add `Other` to the exclusion and a test on both surfaces.
4. **The relevance rows in the contract are not exact.** Explicit
   `?disease=<unsupported>` returns `400` with a `disease` string;
   `?person_id=` returns `200` including `person_id` and an empty set only
   when no disease on the record resolved; the writable-fields read returns
   `400 {"detail": ...}`; the signal write is an index-keyed per-row error
   object because the serializer is `many=True`. State all four shapes and
   test the HTTP paths, not only the service function; include a mixed
   valid/invalid batch.
5. **The 88 activated-B-cell DLBCL records and one FL grade 3b record are
   `needs_review` in the crosswalk.** They have no target code, so #3113
   presents them as unsupported. That is the correct safe state pending
   #3097, but the contract's "DLBCL is safe" sentence must say it applies to
   the exact legacy spelling, not to the category or these unmatched strings.
   This is a documentation correction, not a code change.
6. **`disease_catalog_code` is resolved per record in the serializer.** A list
   read with many non-exact legacy names (the 88 DLBCL activated strings) runs
   `Disease` and `DiseaseCategoryMapping` lookups per row; the canonical six
   are cheap aliases, the unmatched rows are not. Cache the resolution by
   distinct `disease` text for the request, or bulk-resolve/annotate. Add a
   query-count regression test for the list read.
7. **Two earlier findings are already fixed in #3113 head `07db7fd`; keep
   their tests.** The contract now accepts `DiseaseTherapyRegimen` or
   `TherapyOutcome`, and `patient_diseases` has `_unsafe_parent` to drop a
   PCL/SMM condition's flattened parent. The test matrix above is the
   acceptance check for both; no further code change is requested here.
8. **The contract says "135 seeded names"; the correct normalized count is
   136** (141 spellings minus the five case-only pairs). Update the sentence so
   the alias audit and the fixture agree.

## 7. Phase 2 and Phase 6 gates

Do not write the Phase 2 seed from this document. Phase 2 starts only after:

- #3097 has a disposition for every crosswalk row and answers the five data
  questions;
- #3099 has the progression/catch-all precedence rule;
- #3100 has the migration graph/upgrade environment decision (cb-v2/dev graph
  join, owner, test matrix);
- the Phase 2 seed issue owns reconciliation of installation-authored `Disease`
  rows and the migration/FK/M2M survival test.

The derivation caveat in §6 is not a Phase 2 deliverable: Phase 2 seeds the
rows, Phase 3 makes PATCH/refresh/FHIR agree on identity, and Phase 7 applies
the clinically approved correction to records already flattened to `MM`/`Other`.
Phase 2 must not claim that seeding the 25 rows fixes those records.

Phase 2 must prove, in its own test:

- the nine existing `Disease` PKs, codes and titles are unchanged;
- `DiseaseTherapyRegimen` FKs and `TherapyOutcome.diseases` M2Ms survive the
  seed and a replay;
- 25 rows are seeded `active=False`, 19 with the proposed codes; the six
  existing rows keep their codes;
- `Disease.taxonomy_code` is nullable (or the three legacy rows get reviewed
  sentinel keys); the 25 `dx-*` values are unique and at most 10 characters;
- the diagnosis subset of the source spellings (85 distinct after folding the
  five case-only pairs), the 25 `dx-*` keys and the 18 acronyms are unique on
  `(namespace, lower(name))`; the 136 normalized source spellings are not all
  diagnosis aliases;
- the installed title/ambiguity checks return 0, and the proposed-vs-installed
  pre-flight matches only the nine existing rows with verified PKs;
- every `dx-*` key fits `relevance_signal.disease` (10) and the 30-character
  scope columns;
- `PC`, `LEU` and the `DLBCL` category survive with their mappings and current
  visibility; `PC`'s four field memberships and `LEU`'s zero are preserved,
  and no membership row is rewritten. Record actual pre/post counts (the
  pre-#2969 `ctomop_dev` baseline is 97; the current code seed is 98);
- no `FieldDiseaseMembership` / `FieldChoiceDisease` row is rewritten.

Phase 6 publishes the 25 diseases (`active=True`), retires the legacy
categories from the picker (`selectable=False`, `published=True`), keeps the
legacy cohorts, and makes `Other` explicit for both filters (two sets, or one
versioned set approved by #3097; see §6.4). It does not rename `Disease.code`
and does not merge the `DLBCL` category into the `BCL` category.

## 8. Open questions

| Question | Owner | Effect |
|---|---|---|
| `dx-flbcl` display: `Follicular Large B-Cell Lymphoma` or NCIt's `Grade 3b Follicular Lymphoma`? | #3097 | Title/acronym and `C7192` equivalence; `dx-flbcl` stays. `C7192` is provisional until #3097 confirms the grade 3b entity. |
| `dx-pcn`: keep the residual `LOCAL-PCN-NOS`, or use `C4665` Plasma Cell Neoplasm? | #3097 | Code allocation; local is the safe default until an exact entity is approved. |
| The 88 activated-B-cell DLBCL records and one FL grade 3b record | #3097 | Whether they become `dx-dlbcl` / `dx-flbcl`; until then they are unsupported, not parent-inherited. |
| Do the FL/BC legacy cohorts stay at 950/1,000 or become 911/999? | #3097 Q3/Q4 | Cohort preservation in Phase 6; not a Phase 2 seed change. |
| How does the seed treat an installation with extra `Disease` rows or a pre-existing `C2987` title? | Phase 2 seed issue, with #3100 graph/upgrade evidence | Collision and lineage gate. |

Settled for Phase 2: `C2987` keeps the stored title `CLL`;
`Chronic Lymphocytic Leukemia` is the display alias. A later rename is a
separate, versioned decision with the collision gate; this ticket does not
reopen it.

## 9. References

- Epic: #2968; phase 1 clinical: #3097; progression/scope: #3099; lineage:
  #3100; engineering slice: #3113.
- Plan: `docs/disease_taxonomy_plan.md` §4, §5, §10.
- Crosswalk and baseline: #3064 (`docs/disease_taxonomy_crosswalk.csv`,
  `docs/disease_taxonomy_baseline.md`, `docs/disease_taxonomy_codes.csv`).
- Engineering contract: #3113 `docs/disease_catalog_consumer_contract.md`.
- NCIt EVS REST: <https://api-evsrest.nci.nih.gov/api/v1/concept/ncit/>.
