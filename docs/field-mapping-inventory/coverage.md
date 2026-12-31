# Field and value reference inventory

Snapshot: 2026-12-15T16:13:48.800321+00:00. Schema: 1.

**Inventory remains incomplete. No candidates are clinically approved by this export.**

8878 source rows; 6002 have no direct scalar-field destination (see source/catalog routing below); 5252 have no attached candidate.

| Source | Rows |
|---|---:|
| cancerbot_history | 394 |
| cancerbot_live | 4145 |
| cancerbot_source | 175 |
| cancerbot_static | 82 |
| descriptor_option | 912 |
| frontend_constant | 544 |
| frontend_control | 458 |
| frontend_provider | 195 |
| genomics_catalog | 42 |
| promop_catalog | 976 |
| promop_choice | 308 |
| promop_field | 469 |
| promop_model_choice | 178 |

| Disposition | Rows |
|---|---:|
| ambiguous | 76 |
| needs_review | 4548 |
| not_applicable | 403 |
| requires_structured_representation | 3851 |

## Inventory acceptance evidence

Scope counts overlap; source rows retain their identities and dispositions. Accounting checks do not approve concepts, establish runtime completion or close issues.

Accounting checks pass: False. Review status: `pending_semantic_acceptance`.

| #21 field | Representation | Disposition | Validation flags |
|---|---|---|---|
| `tumor_stage` | scoped_question_and_answer | requires_structured_representation | existing_candidate_fails_mechanical_screen, existing_mapping_code_differs_from_read_recipe |
| `nodes_stage` | scoped_question_and_answer | requires_structured_representation | None recorded |
| `distant_metastasis_stage` | scoped_question_and_answer | requires_structured_representation | existing_candidate_fails_mechanical_screen, existing_mapping_code_differs_from_read_recipe |
| `staging_modalities` | assessment_context | requires_structured_representation | existing_candidate_fails_mechanical_screen |
| `metastatic_status` | canonical_assessment_and_alias | needs_review | existing_mapping_domain_disagrees_with_table |
| `metastasis_status` | canonical_assessment_and_alias | needs_review | None recorded |
| `lymph_node_status` | scoped_nodal_assessment | needs_review | existing_mapping_uses_excluded_question_code |
| `bone_only_metastasis_status` | scoped_extent_assessment | needs_review | existing_candidate_fails_mechanical_screen |
| `tumor_size` | numeric_measurement | needs_review | existing_mapping_domain_disagrees_with_table |
| `histologic_type` | question_and_answer_or_occurrence | needs_review | None recorded |
| `biopsy_grade` | question_and_answer | needs_review | None recorded |
| `menopausal_status` | question_and_answer | needs_review | existing_candidate_fails_mechanical_screen |
| `ki67_proliferation_index` | numeric_measurement | needs_review | None recorded |
| `hr_status` | explicit_or_derived_assessment | needs_review | existing_candidate_fails_mechanical_screen |
| `hrd_status` | question_and_answer | needs_review | existing_mapping_domain_disagrees_with_table |
| `ecog_assessment_date` | linked_event_date | needs_review | existing_mapping_domain_disagrees_with_table |
| `test_date` | linked_event_date | needs_review | None recorded |
| `test_methodology` | linked_test_metadata | needs_review | existing_mapping_domain_disagrees_with_table |
| `test_specimen_type` | linked_test_metadata | needs_review | None recorded |
| `oncotype_dx_score` | scoped_numeric_measurement | needs_review | existing_mapping_domain_disagrees_with_table, existing_mapping_uses_excluded_question_code |
| `androgen_receptor_status` | question_and_answer | needs_review | None recorded |

| #26 scope | Source bindings | Source occurrences | Missing runtime fields | Owner |
|---|---:|---:|---|---|
| MM stage/progression | 2 | 76 | None recorded | #1228 |
| MM bone lesions | 1 | 17 | None recorded | #1228 |
| Transplant history/eligibility | 2 | 55 | None recorded | #1228 |
| Treatment response | 6 | 63 | None recorded | #1228 |
| FL stage/grade | 2 | 71 | None recorded | #1228 |
| FLIPI inputs/score/risk | 6 | 19 | None recorded | #1228 |
| GELF criteria/aggregate | 6 | 30 | None recorded | #1228 |
| Cytogenetic/molecular markers | 12 | 235 | None recorded | #1229 |
| BC pathology/TNM/basis | 6 | 201 | None recorded | #1227 |
| BC receptors/HR/HRD | 5 | 102 | None recorded | #1227 |
| BC PD-L1 assay/scores | 1 | 20 | None recorded | #1227 |
| Menopause | 1 | 14 | None recorded | #1227 |
| Nested genetic catalogs | 8 | 749 | None recorded | #1229 |
| CLL Rai/Binet | 7 | 76 | None recorded | #1228 |
| Protein expression/polarity | 2 | 159 | None recorded | #1229 |
| Richter transformation | 6 | 37 | None recorded | #1228 |
| Burden/morphology/activity | 13 | 61 | morphologic_variant | #1228 |
| Managed therapy catalogs/lines | 58 | 3216 | None recorded | #1230 |
| Pre-existing categories | 2 | 95 | None recorded | #1228 |
| Neuropathy/toxicity/polarity | 3 | 22 | None recorded | #1228 |
| Demographic/language/admin lookups | 3 | 71 | None recorded | #1228 |
| MCL parity | 28 | 553 | bulky_disease_criteria, disease_behavior, disease_subtype, extranodal_sites, high_risk_mcl_criteria, mipi_c_risk, mipi_risk, morphologic_variant | #1228 |

Accounting gaps:

- #26 field evidence missing: MM stage/progression: r_iss_stage

## Coverage gaps

- CancerBot: 0 public lists lack reference coverage; 0 planned lists lack source eligibility coverage. Reference membership is distinct from destination and clinical mapping approval.
- CancerBot source routes are recorded separately from immutable source context; missing destinations and clinical equivalence remain review items. Seed/migration retirement history still requires reconciliation.
- Frontend: 0 controls and 0 constants lack provider accounting. Descriptor source: base_descriptors_captured. Source routing does not certify destination semantics.
- Reference catalogs preserve codes, links and destination candidates; unresolved destination/context is never inferred from labels.
- Exact labels and synonyms are lexical evidence only; case-sensitive search is not exhaustive and no-equivalent requires separate review.
- Existing approved statuses are preserved; candidate semantic meaning, destination domains and vocabulary lineage still require review.

## CancerBot public-list reconciliation

| Coverage | Lists |
|---|---:|
| covered_by_live_export | 118 |
| covered_by_static_source | 51 |
| excluded_trial_search | 3 |

Static results describe the checked-in source definitions, including empty and blank-only lists. They do not certify a deployed CancerBot version. Trial-search exclusions retain their source evidence. Unresolved providers below require reference data; model names come from source imports, not label matching.

| Unresolved list | Source models |
|---|---|

## Implementation destination accounting

Source/consumer routing assigns implementation work. It does not approve concepts, merge aliases, infer retirement or certify runtime field availability.

| Destination evidence | Source rows |
|---|---:|
| existing_reference_catalog | 989 |
| field_destination_recorded | 2557 |
| frontend_consumers_recorded | 332 |
| historical_source_evidence | 394 |
| retained_source_evidence | 204 |
| source_consumers_recorded | 4400 |
| trial_search_metadata | 2 |

Rows awaiting a source/consumer routing disposition: 0. Missing runtime fields and ambiguous clinical contexts remain explicit even when source routing is known.

## CancerBot destination routing

Source review status: `source_routes_recorded`.

Routes retain source disease, line, nested keys and representation warnings separately from immutable source identity. A recorded route is not clinical equivalence or an approved answer mapping.

| Route status | Bindings |
|---|---:|
| destination_missing | 8 |
| source_route_recorded | 164 |

| Source list | Missing PRomop destination |
|---|---|
| diseaseBehaviorsMcl | disease_behavior |
| diseaseSubtypesMcl | disease_subtype |
| morphologicVariants | morphologic_variant |
| bulkyDiseaseCriteria | bulky_disease_criteria |
| highRiskMclCriteria | high_risk_mcl_criteria |
| extranodalSites | extranodal_sites |
| mipiRisks | mipi_risk |
| mipiCRisks | mipi_c_risk |

## CancerBot-derived staging therapy catalogs

Staging is the authoritative source for these catalogs, as confirmed by the user. Catalog and disease/round link rows are already included in the reference export.

| Catalog | Rows |
|---|---:|
| regimens | 245 |
| components | 187 |
| classes | 91 |
| disease_round_links | 682 |

| Public list | Catalog options | Disease code | Round |
|---|---:|---|---|
| therapiesAll | 245 | all | all |
| therapyComponentsAll | 187 | all | all |
| therapyTypesAll | 91 | all | all |
| therapiesMm | 112 | C3242 | all |
| therapiesFl | 86 | C3209 | all |
| therapiesBc | 124 | C9335 | all |
| therapiesCll | 89 | C2987 | all |
| therapiesMcl | 98 | MCL | all |
| therapyComponentsMm | 89 | C3242 | all |
| therapyComponentsFl | 74 | C3209 | all |
| therapyComponentsBc | 98 | C9335 | all |
| therapyTypesMm | 51 | C3242 | all |
| therapyTypesFl | 50 | C3209 | all |
| therapyTypesBc | 53 | C9335 | all |
| therapiesFirstLineMm | 20 | C3242 | first_line_therapy |
| therapiesFirstLineFl | 8 | C3209 | first_line_therapy |
| therapiesFirstLineBc | 23 | C9335 | first_line_therapy |
| therapiesFirstLineCll | 23 | C2987 | first_line_therapy |
| therapiesFirstLineMcl | 14 | MCL | first_line_therapy |
| therapiesSecondLineMm | 21 | C3242 | second_line_therapy |
| therapiesSecondLineFl | 17 | C3209 | second_line_therapy |
| therapiesSecondLineBc | 24 | C9335 | second_line_therapy |
| therapiesSecondLineCll | 14 | C2987 | second_line_therapy |
| therapiesSecondLineMcl | 20 | MCL | second_line_therapy |
| therapiesLaterLineMm | 31 | C3242 | later_line_therapy |
| therapiesLaterLineFl | 22 | C3209 | later_line_therapy |
| therapiesLaterLineBc | 40 | C9335 | later_line_therapy |
| therapiesLaterLineCll | 14 | C2987 | later_line_therapy |
| therapiesLaterLineMcl | 22 | MCL | later_line_therapy |
| supportiveTherapiesMm | 60 | C3242 | supportive_therapy |
| supportiveTherapiesFl | 56 | C3209 | supportive_therapy |
| supportiveTherapiesBc | 76 | C9335 | supportive_therapy |
| supportiveTherapiesCll | 59 | C2987 | supportive_therapy |
| supportiveTherapiesMcl | 69 | MCL | supportive_therapy |

Staging membership above is preserved as independent evidence. Where live CancerBot rows are supplied, the public binding references those rows instead. PlannedTherapy is a separate CancerBot source catalog; its disease/round eligibility never proves administration or a mapping to a PRomop regimen. Planned lists still awaiting source eligibility: 0. Unknown/Other sentinels are recorded separately from catalog counts.


## CancerBot source history

Definitions only; no migration, patient or trial table is read or executed. Recorded scopes distinguish clinical source repairs from trial/platform metadata. Definition coverage never certifies execution, clinical aliases or current membership. Absence never establishes retirement.

Migration definition accounting complete: True.

| History evidence | Count |
|---|---:|
| schema_events | 91 |
| catalog_events | 10 |
| historical_seed_options | 309 |
| source_scope_recorded | 51 |
| literal_seed_definitions_recorded | 20 |
| source_noop | 21 |
| reviewed_catalog_rule | 6 |

| Catalog scope | Old code | Replacement | Rule |
|---|---|---|---|
| PatientInfo | `40` | `(none)` | Clear the obsolete numeric grade-4 value to null; this is not selection of Unknown or a valid breast biopsy grade. |
| Disease | `mm` | `MM` | Repoint disease relationships and deduplicate, or rename when uppercase counterpart is absent. Do not normalize unrelated codes. |
| Disease | `fl` | `FL` | Repoint disease relationships and deduplicate, or rename when uppercase counterpart is absent. Do not normalize unrelated codes. |
| Disease | `bc` | `BC` | Repoint disease relationships and deduplicate, or rename when uppercase counterpart is absent. Do not normalize unrelated codes. |
| TrialType | `targeted_therapy_all` | `(none)` | Trial-type search category removed; this is not a Therapy, component or class catalog retirement. |
| Therapy, TherapyComponent, TherapyComponentCategory | `i` | `ixazomib` | Replacement must exist in the same catalog level; unresolved references abort removal. |
| Therapy, TherapyComponent, TherapyComponentCategory | `s` | `selinexor` | Replacement must exist in the same catalog level; unresolved references abort removal. |
| Therapy, TherapyComponent, TherapyComponentCategory | `t` | `tazemetostat` | Replacement must exist in the same catalog level; unresolved references abort removal. |
| TherapyComponent | `st._john_s_wort` | `st._john's_wort` | Repoint duplicate to canonical component, or rename if canonical absent; no global punctuation normalization. |
| Therapy | `nsaids` | `(none)` | Misclassified regimen removed; concomitant medication remains a separate source identity. |

## Priority gene and marker field mappings (#1311)

42 distinct fields across 51 disease memberships. Source-only parents remain supported by the Genomics Measurement/event contract. An Observation-domain concept cannot certify a standard Measurement parent. Field question coverage does not approve gene/variant answer concepts.

| Disease | Fields | Storage incomplete | Source-only parent | Standard parent candidate requiring review |
|---|---:|---:|---:|---:|
| BC | 6 | 0 | 0 | 6 |
| CLL | 8 | 0 | 4 | 4 |
| FL | 5 | 0 | 1 | 4 |
| MCL | 16 | 0 | 8 | 8 |
| MM | 16 | 0 | 9 | 7 |

## Reconciliation

Duplicate source identities: 0. Shared destination/value/context groups: 283. These groups are evidence for review, not automatic aliases.

| Validation flag | Source rows |
|---|---:|
| existing_candidate_fails_mechanical_screen | 375 |
| existing_mapping_code_differs_from_read_recipe | 5 |
| existing_mapping_domain_disagrees_with_table | 99 |
| existing_mapping_uses_excluded_question_code | 2 |
| read_recipe_candidate_fails_mechanical_screen | 5 |

## Reference table counts

| Table | Rows |
|---|---:|
| custom_patient_field | 1 |
| disease_category_choice | 7 |
| disease_category_mapping | 141 |
| disease_therapy_regimen | 682 |
| field_choice | 308 |
| field_choice_code | 75 |
| field_concept_mapping | 336 |
| field_formula | 12 |
| field_synonym | 1 |
| omop_core_therapyoutcome | 7 |
| omop_core_therapyoutcome_diseases | 39 |
| therapy_class | 91 |
| therapy_component | 187 |
| therapy_component_class | 490 |
| therapy_regimen | 245 |
| therapy_regimen_component | 391 |
| therapy_round | 5 |
| vocabulary_binet_stage | 3 |
| vocabulary_breast_cancer_first_line_therapy | 16 |
| vocabulary_breast_cancer_later_line_therapy | 33 |
| vocabulary_breast_cancer_second_line_therapy | 11 |
| vocabulary_cancer_stage | 5 |
| vocabulary_disease | 9 |
| vocabulary_disease_activity | 5 |
| vocabulary_disease_progression | 4 |
| vocabulary_distant_metastasis_stage | 3 |
| vocabulary_ecog_status | 6 |
| vocabulary_estrogen_receptor_status | 3 |
| vocabulary_ethnicity | 5 |
| vocabulary_flipi_score | 6 |
| vocabulary_follicular_lymphoma_grade | 4 |
| vocabulary_gelf_criteria | 3 |
| vocabulary_her2_status | 3 |
| vocabulary_histologic_type | 12 |
| vocabulary_hr_status | 4 |
| vocabulary_hrd_status | 2 |
| vocabulary_infection_status | 3 |
| vocabulary_karnofsky_score | 11 |
| vocabulary_language | 3 |
| vocabulary_language_skill_level | 2 |
| vocabulary_measurable_disease | 3 |
| vocabulary_morphologic_variant | 3 |
| vocabulary_mutation_code | 161 |
| vocabulary_mutation_gene | 5 |
| vocabulary_mutation_interpretation | 6 |
| vocabulary_mutation_origin | 2 |
| vocabulary_myeloma_type | 12 |
| vocabulary_nodes_stage | 14 |
| vocabulary_peripheral_neuropathy_grade | 5 |
| vocabulary_post_transformation_outcome | 6 |
| vocabulary_pre_existing_condition_category | 9 |
| vocabulary_progesterone_receptor_status | 3 |
| vocabulary_protein_expression | 18 |
| vocabulary_richter_transformation | 5 |
| vocabulary_sct_eligibility | 4 |
| vocabulary_staging_modality | 3 |
| vocabulary_stem_cell_transplant | 3 |
| vocabulary_toxicity_grade | 5 |
| vocabulary_tumor_burden | 3 |
| vocabulary_tumor_stage | 15 |

## Vocabulary provenance

Both release mechanisms and vocabulary history are recorded separately in the manifest. An Athena release label does not certify individual concept lineage.

- SNOMED: `SNOMED CT (synthetic, benchmark seed)`. All attached candidates fail the vocabulary provenance screen; coordinate #461/#623.
- LOCAL: `synthetic enrichment`. All attached candidates fail the vocabulary provenance screen; coordinate #461/#623.
- sct: `synthetic`. All attached candidates fail the vocabulary provenance screen; coordinate #461/#623.

## Representation decisions

| Scope | Required representation | Owner |
|---|---|---|
| Ethnicity / race | Keep CancerBot ancestry/race categories distinct from the PRomop Hispanic/Latino ethnicity picker; reconcile the legacy Ethnicity lookup without merging Person race and ethnicity. | #1228 |
| bone_lesions | Keep count and >2 comparator separate from presence; do not equate source counts with Yes/No. | #1228 |
| GELF / FLIPI | Retain CancerBot seven and PRomop eight GELF criteria with threshold conflicts explicit; aggregate is separate. Retain five FLIPI inputs, numeric score and risk separately. | #1228 |
| TNM and staging basis | Retain tumor, system, edition and c/p/yp basis. Imaging modality is a separate event. | #1227 |
| ISS / R-ISS / legacy stage; Rai / Binet | Keep disease and staging system in identity; legacy I–IV has unresolved system, never infer R-ISS. | #1228 |
| Markers and genetics | Use frozen Genomics findings/components; retain gene, variant, origin, interpretation, polarity and independent results. | #1229 |
| Treatment outcomes | Retain disease/response system and event; MRD and response categories may require separate observations (#253). | #1228 |
| Therapy catalogs and rounds | Reuse regimen/component/class and disease/round links; preserve planned versus administered status. | #1230 |
| Administrative / computed / legacy | Use existing descriptor categories and formulas; retain compatibility aliases and no-concept administrative representations. | #1223 |
| Unknown / none / absent / equivocal | Preserve distinct typed source keys; missing or cleared values never become selected Unknown. | #1224 |
