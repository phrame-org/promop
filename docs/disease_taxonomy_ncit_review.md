# Disease-code terminology review (Phase 1, #3098)

Checked against the NCI Thesaurus EVS REST API (`api-evsrest.nci.nih.gov`),
NCIt release **26.11e**, on 2026-12-07. The lookup is engineering provenance:
it records what NCIt calls each code. It does **not** approve clinical
equivalence; that remains #3097/#3099.

## The 15 NCIt candidate codes and existing reference rows

This table has the 15 NCIt candidates for new `Disease.code` values plus four
existing rows for reference. The other four new `Disease.code` values are the
`LOCAL-*` keys listed below.

| Disease (catalog title) | Proposed `Disease.code` | NCIt preferred name | Match | Note |
|---|---|---|---|---|
| Smoldering Multiple Myeloma | C7149 | Smoldering Multiple Myeloma | exact | |
| Monoclonal Gammopathy of Undetermined Significance | C3996 | Monoclonal Gammopathy of Undetermined Significance | exact | |
| Plasma Cell Leukemia | C3180 | Plasma Cell Leukemia | exact | primary vs secondary PCL is clinical |
| Solitary Bone Plasmacytoma | C7812 | Solitary Plasmacytoma of Bone | wording | same concept, different preferred wording |
| Extramedullary Plasmacytoma | C4002 | Extraosseous Plasmacytoma | synonym | |
| AL Amyloidosis | C158963 | AL Amyloidosis | exact | |
| POEMS Syndrome | C80303 | POEMS Syndrome | exact | |
| Follicular Large B-Cell Lymphoma | C7192 | Grade 3b Follicular Lymphoma | synonym | the historical grade 3b record is #3099 |
| Marginal Zone Lymphoma | C4341 | Marginal Zone Lymphoma | exact | review MALT inputs in #3099 |
| Primary Mediastinal Large B-Cell Lymphoma | C9280 | Primary Mediastinal Large B-Cell Lymphoma | exact | |
| High-Grade B-Cell Lymphoma | C138211 | High Grade B-Cell Lymphoma | synonym | |
| Burkitt Lymphoma | C2912 | Burkitt Lymphoma | exact | |
| Lymphoplasmacytic Lymphoma | C3212 | Lymphoplasmacytic Lymphoma | exact | review Waldenström inputs in #3099 |
| Small Lymphocytic Lymphoma | C7540 | Small Lymphocytic Lymphoma | exact | |
| Monoclonal B-Cell Lymphocytosis, CLL-Type | C199373 | Monoclonal B-Cell Lymphocytosis, Chronic Lymphocytic Leukemia Type | wording | same concept, longer preferred name |
| Breast Cancer | C9335 | Malignant Breast Neoplasm | synonym | existing code, keep |
| Multiple Myeloma | C3242 | Multiple Myeloma | exact | existing code, keep |
| Follicular Lymphoma | C3209 | Follicular Lymphoma | exact | existing code, keep |
| Chronic Lymphocytic Leukemia | C2987 | **Diarrhea** | **different** | **not an NCIt CLL code**; keep the local natural key, do not rename |

`LOCAL-PCN-NOS`, `LOCAL-LBCL-NOS`, `LOCAL-BCL-OTHER` and `LOCAL-BCL-NOS` are
local residual buckets; NCIt has no single preferred concept for them.

## The three existing codes that look like NCIt but are not

These are `Disease.code` natural keys and must not be renamed (#3098). The table
records what NCIt actually holds at that code so a later `DiseaseAlias` can add
the correct terminology identity without touching the key.

| Existing row | Code | NCIt preferred name | Correct NCIt candidate | Disposition |
|---|---|---|---|---|
| Chronic Lymphocytic Leukemia (`CLL`) | C2987 | Diarrhea | C3163 Chronic Lymphocytic Leukemia | keep `C2987`; add `C3163` as a Phase 2 terminology alias after #3097 |
| Lung Cancer | C4872 | Breast Carcinoma | C7377 Malignant Lung Neoplasm (or C4878 Lung Carcinoma) | keep `C4872`; uncategorised/inactive as planned; terminology alias is Phase 2 |
| Colorectal Cancer | C5105 | Colorectal Adenocarcinoma | C2955 Colorectal Carcinoma | keep `C5105`; uncategorised/inactive; terminology alias is Phase 2 |

`C9335` is NCIt "Malignant Breast Neoplasm"; "Breast Cancer" is a synonym, so
the existing row is compatible.

## Recommendation to #3097

1. Approve the disease **names** and the allocation table independently of the
   NCIt labels; the exact/synonym rows above are engineering provenance, not a
   clinical claim.
2. Treat `C2987`, `C4872` and `C5105` as legacy local natural keys. Do not
   rename them. If a terminology identity is wanted, Phase 2 adds a
   `DiseaseAlias(namespace='terminology')` with `C3163` / `C7377` / `C2955`,
   approved by the clinical owner.
3. The four `LOCAL-*` rows stay local; no NCIt equivalence is asserted.

## Clinical review applied (#3097, 2026-12-21)

The clinical owner approved the 25 names and codes with these corrections;
the reviewed tables are encoded in `docs/disease_taxonomy_crosswalk.csv`,
`docs/disease_taxonomy_codes.csv` and migration `0436_seed_disease_taxonomy_phase2`:

- `Plasma Cell Neoplasm, Unspecified` uses `C4665` (Plasma Cell Neoplasm),
  not `LOCAL-PCN-NOS`.
- `B-Cell Lymphoma, Unspecified` uses `C3457` (B-Cell Non-Hodgkin Lymphoma),
  not `LOCAL-BCL-NOS`.
- `Large B-Cell Lymphoma, Unspecified` (`LOCAL-LBCL-NOS`) and
  `Other Specified B-Cell Lymphoma` (`LOCAL-BCL-OTHER`) keep local identifiers.
- The existing **internal** keys `C2987` (CLL), `C4872` (Lung Cancer) and
  `C5105` (Colorectal Cancer) stay on the `Disease` rows for migration
  compatibility, but are **not** valid clinical terminology mappings. Phase 2
  seeds `DiseaseAlias(namespace='terminology')` with the corrected codes
  `C3163`, `C7377` and `C2955`; `C2987`/`C4872`/`C5105` are not seeded there
  and the audit rejects them as clinical terminology aliases.

This file changes no `Disease.code` and no seed. The allocation remains
`docs/disease_taxonomy_codes.csv`.
