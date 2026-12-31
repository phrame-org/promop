# Priority gene/marker storage coverage (#1311)

**42 effective fields across 51 disease memberships.**

Generated from the reference-only inventory (`manifest.json` → `priority_field_coverage`); it records storage dispositions, not clinical approval of catalog values or gene/variant answer concepts.

## Dispositions

| Disposition | Fields | Meaning |
| --- | ---: | --- |
| source_only_parent | 18 | supported source-only parent (concept 0 retained) |
| standard_parent_candidate_requires_review | 24 | standard Measurement parent candidate requires review |
| storage_recipe_incomplete | 0 | missing, unapproved or contract-incompatible storage recipe |

**Gate:** PASS — missing, unapproved and incompatible recipes fail; supported source-only parents and standard parent candidates pass.

## Per disease

### BC — 6 memberships (standard_parent_candidate_requires_review=6)

| Field | Gene | State | Problems | Parent recipe | Portable code | Concept target |
| --- | --- | --- | --- | --- | --- | --- |
| `genomics_brca1` | BRCA1 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 1100 | 35950928 (Measurement) |
| `genomics_brca2` | BRCA2 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 1101 | 35950178 (Measurement) |
| `genomics_pik3ca` | PIK3CA | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 8975 | 35953202 (Measurement) |
| `genomics_tp53` | TP53 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 11998 | 35948926 (Measurement) |
| `genomics_esr1` | ESR1 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 3467 | 35948983 (Measurement) |
| `genomics_palb2` | PALB2 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 26144 | 35949597 (Measurement) |

### CLL — 8 memberships (source_only_parent=4, standard_parent_candidate_requires_review=4)

| Field | Gene | State | Problems | Parent recipe | Portable code | Concept target |
| --- | --- | --- | --- | --- | --- | --- |
| `genomics_tp53` | TP53 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 11998 | 35948926 (Measurement) |
| `genomics_notch1` | NOTCH1 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 7881 | 35947617 (Measurement) |
| `genomics_sf3b1` | SF3B1 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 10768 | 35948718 (Measurement) |
| `genomics_atm` | ATM | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 795 | 35960740 (Measurement) |
| `genomics_del17p` | TP53 | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_del11q` | 11q | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_del13q` | 13q | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_trisomy12` | 12 | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |

### FL — 5 memberships (source_only_parent=1, standard_parent_candidate_requires_review=4)

| Field | Gene | State | Problems | Parent recipe | Portable code | Concept target |
| --- | --- | --- | --- | --- | --- | --- |
| `genomics_bcl2` | BCL2 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 990 | 35958594 (Measurement) |
| `genomics_ezh2` | EZH2 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 3527 | 35964476 (Measurement) |
| `genomics_kmt2d` | KMT2D | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 7133 | 35953669 (Measurement) |
| `genomics_crebbp` | CREBBP | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 2348 | 35949526 (Measurement) |
| `genomics_bcl6` | BCL6 | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |

### MCL — 16 memberships (source_only_parent=8, standard_parent_candidate_requires_review=8)

| Field | Gene | State | Problems | Parent recipe | Portable code | Concept target |
| --- | --- | --- | --- | --- | --- | --- |
| `genomics_tp53` | TP53 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 11998 | 35948926 (Measurement) |
| `genomics_myc` | MYC | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_kmt2d` | KMT2D | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 7133 | 35953669 (Measurement) |
| `genomics_notch1` | NOTCH1 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 7881 | 35947617 (Measurement) |
| `genomics_notch2` | NOTCH2 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 7882 | 35960756 (Measurement) |
| `genomics_nsd2` | NSD2 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 12766 | 35950774 (Measurement) |
| `genomics_cdkn2a` | CDKN2A | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 1787 | 35946721 (Measurement) |
| `genomics_smarca4` | SMARCA4 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 11100 | 35949914 (Measurement) |
| `genomics_ccnd1` | CCND1 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 1582 | 35963336 (Measurement) |
| `genomics_del17p` | TP53 | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_t1114` | CCND1/IGH | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_bcl2_amplification` | BCL2 | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_complex_karyotype` | Chromosomal | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_complex_karyotype_excl_t1114` | Chromosomal | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_atm_atr` | ATM/ATR | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_notch1_notch2` | NOTCH1/NOTCH2 | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |

### MM — 16 memberships (source_only_parent=9, standard_parent_candidate_requires_review=7)

| Field | Gene | State | Problems | Parent recipe | Portable code | Concept target |
| --- | --- | --- | --- | --- | --- | --- |
| `genomics_tp53` | TP53 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 11998 | 35948926 (Measurement) |
| `genomics_kras` | KRAS | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 6407 | 35948791 (Measurement) |
| `genomics_nras` | NRAS | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 7989 | 35950119 (Measurement) |
| `genomics_braf` | BRAF | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 1097 | 35948173 (Measurement) |
| `genomics_myc` | MYC | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_fam46c` | FAM46C | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 24712 | 35952051 (Measurement) |
| `genomics_dis3` | DIS3 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 20604 | 35948265 (Measurement) |
| `genomics_xbp1` | XBP1 | standard_parent_candidate_requires_review | — | measurement/json/multiple=True | 12801 | 35961405 (Measurement) |
| `genomics_del17p` | TP53 | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_t414` | FGFR3/NSD2/IGH | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_t1114` | CCND1/IGH | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_t1416` | IGH/MAF | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_gain1q` | 1q21 | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_hyperdiploidy` | Chromosomal | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_chromothripsis` | Chromosomal | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |
| `genomics_igh` | IGH | source_only_parent | — | measurement/json/multiple=True | 81252-9 | 21495010 (Observation) |

## Regenerate

```sh
python manage.py export_field_mapping_inventory --output docs/field-mapping-inventory/manifest.json --report docs/field-mapping-inventory/coverage.md
python manage.py export_genomics_priority_coverage --write
python manage.py export_genomics_priority_coverage --check
```

Source-only parents remain supported by the Genomics Measurement/event contract. An Observation-domain concept cannot certify a standard Measurement parent. Field question coverage does not approve gene/variant answer concepts.
