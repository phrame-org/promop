# Breast tumor laterality and location: OMOP mapping plan

Plan for [#3103](https://github.com/phrame-org/promop/issues/3103), the OMOP
mapping of the two Breast Cancer attributes added by
[#2969](https://github.com/phrame-org/promop/issues/2969). Prepared against
`cb-v2` on 2026-12-07. **This document proposes; it approves nothing.** The
reviewable rows are seeded as `proposed` by migration `0392`, and a curator
plus an approver (the two-person rule) decide them.

The attributes themselves are unchanged: `breast_tumor_laterality` is one
curated answer, `breast_tumor_location` a comma-joined set, both scoped to
Breast Cancer (`BC`) and written to `PatientRecord` first. While the mappings
are proposed, both stay **record-only**: no fact is written and no value is
read back from OMOP.

## What is implemented

The projection seam, not the clinical decision:

| Piece | Where |
|---|---|
| One fact per selected site, with clears and history | `omop_core/services/answer_set_projection.py` |
| Descriptor wiring; a proposed mapping keeps the record-only entry | `omop_core/services/write_descriptor.py` |
| Dispatch from the shared scalar writer | `omop_core/services/omop_projection.py` |
| Readback on derivation (own rows, before the cleared-history filter) | `omop_core/services/patient_record_service.py` |
| Proposed field recipes, answer concepts and legacy spellings | `omop_core/migrations/0392_propose_breast_tumor_mappings.py` |

Laterality needs no new engine: with an approved mapping of `value_kind =
concept` the existing scalar recipe writes `value_as_string` and
`value_as_concept_id` in one Observation, and the generic read during
derivation answers the field from either column. The set field gets the
per-answer recipe because one text under one concept cannot say *which* sites
were selected.

The answer concepts come from the approved `value_as_concept` decisions
(`field_value_mappings.answer_concept_ids(..., decisions_only=True)`), so the
answers, the answer editor and the projection cannot disagree. A primary
`FieldChoiceCode` alone is deliberately not accepted for these two fields: the
issue asks for a reviewed destination per answer. A spelling is resolved
against the field's own answer set, scope included (a Breast Cancer-scoped
answer still projects for a breast record), and an unknown spelling is refused
rather than guessed. A patient's save keeps its self-report type and
provenance on every site row, and its clears are written by the same author; a
laterality save keeps them because it uses the scalar writer.

## Candidate representations (curator + SME decision)

### Laterality

**Candidate A — preferred for review.** One Observation per record:

| Part | Candidate |
|---|---|
| question concept | *to be chosen*; SNOMED `272741003` "Laterality" is an attribute, not a finding, and may not be a valid Observation concept in this vocabulary |
| `value_as_string` | the stored answer, e.g. `Left` |
| `value_as_concept_id` | Left `7771000`, Right `24028007`, Bilateral `51440002` (SNOMED qualifier values used by the HL7 body-site laterality value set) |

**Candidate B.** One Observation per answer at a breast-structure concept
(ICHOM breast cancer IG: `80248007` left breast structure, `73056007` right
breast structure). This needs the per-answer set recipe and asserts "left
breast structure" rather than "laterality = left".

**Not used.** `condition_occurrence`. Laterality belongs to the cancer
condition, not to a patient-record attribute; writing it there would duplicate
or alter the condition model that CB/EXACT read, and the record would stop
being the single place the attribute lives.

### Location

**One Observation per selected site**, at the site's own reviewed concept.
Candidate concepts (HL7 FHIR US Breast Cancer IG `BreastSiteVS`, SNOMED CT
body structure):

| Answer | Candidate | Note |
|---|---|---|
| Upper Outer Quadrant (UOQ) | `76365002` | |
| Upper Inner Quadrant (UIQ) | `77831004` | |
| Lower Outer Quadrant (LOQ) | `33564002` | |
| Lower Inner Quadrant (LIQ) | `19100000` | |
| Central Portion of Breast | `49058007` | |
| Nipple and Areola | `24142002` | "Nipple structure" |
| Axillary Tail of Breast | `38412008` | |
| Overlapping Sites of Breast | `276825009` | a SNOMED *qualifier value*; approval will refuse it unless it is a standard answer in this vocabulary |
| Other Specified Site | — | proposed `no_equivalent` |
| Unknown | — | proposed `no_equivalent` |

The **field-level concept** is the recipe's gate and the reviewed question, not
the value of every row; it is left blank for the curator. LOINC `21855-2`
"Primary site Cancer" (NAACCR topography) is a candidate only if its ICD-O
values are not intended to be stored per row. A one-fact structured value is
rejected: it would put the list in `value_as_string` and make every site
lookup a text match.

Row shape: `observation_concept_id` = the site's reviewed concept,
`observation_source_value = breast-location:<choice code>`, `value_as_string` =
the answer as the record holds it. `value_as_concept_id` is not written: the
site concept is the row's concept, and a second copy as the "value" would
suggest the fact records a coded answer about something else. A deselected
site is cleared by a dated row that keeps the earlier facts as history.

### "Unknown" and "Other Specified Site"

Both are proposed `no_equivalent`: no standard concept describes them as an
anatomical site, and a guessed one would assert a finding nobody reviewed.

* For **location**, a set with such an answer is **not projected at all** (not
  even its reviewed sites), and the edit stays pending in `user_edited_fields`.
  The record is the only place the answer lives until a concept is approved.
* For **laterality**, the scalar recipe writes the question fact as text with
  no value concept (the answer still saves), which matches how an approved
  `no_equivalent` behaves for any concept-valued answer. If the SME prefers no
  fact at all, the field-level recipe is left unapproved for `Unknown` and the
  value stays record-only like a location set.

## Legacy spellings (#2968 Phase 8)

Migration `0392` adds aliases for the spellings a backfill may write. They are
additive and a curator may edit them. A backfilled value therefore projects
under the same reviewed answer, and the fact keeps the spelling the record
holds; derivation reads it back unchanged. A spelling neither a choice nor an
alias names is refused by the projection (the record keeps it) rather than
mapped to a nearby site.

## Delivery gates

1. **Now (this PR).** Seam, descriptor wiring, proposed rows, aliases and
   tests. No approved mapping, so staging writes nothing. The PR must be read
   as "the mechanism exists", not "the mapping is done".
2. **Curator + SME.** Fill the two field-level concepts, review every answer
   candidate (or record `no_equivalent`), and approve. Approval is the switch:
   `write_descriptor` only builds a projection from an approved, resolved
   mapping. An answer approved after the field's mapping re-runs the field's
   pending projection, so either order works.
3. **Staging verification, after approval.** On Render staging:
   - `manage.py resolve_field_value_mappings --dry-run` and
     `manage.py resolve_field_concept_mappings --dry-run` report no unresolved
     candidate code;
   - two test patients (one laterality only, one laterality plus two sites)
     are PATCHed through the UI and through `X-Patient-Form: 1`, and the
     Observations are read back with the concept, source key and text;
   - a re-derivation (`backfill_patient_records --all` or the patient's
     Generate OMOP) leaves both record values byte-for-byte equal;
   - the patient IDs and the fact IDs are recorded in the issue.
   Until then, staging shows record-only values and the mapping page shows two
   proposals.
4. **Not closed by this work.** #3103 stays open after the merge: it closes
   when an approved mapping and the staging verification are recorded. This
   repository's lane is `cb-v2`, which closes no issue by itself.

## Out of scope

Changing the attribute values, the Breast Cancer scope or the disease taxonomy
(#2968). CB/EXACT matcher behaviour. Reusing `FieldChoiceCode` as the answer
concept: `FieldValueConceptMapping` is the reviewable table, carries
`no_equivalent`, and a code alone must not make an approved field write an
un-reviewed answer concept.

## Tests

`tests/test_breast_tumor_omop_mapping.py`: the proposed seed writes nothing and
reads nothing; the native PATCH and the shared form write the laterality fact
and the site rows; a concept-only import answers laterality; a removed site is
cleared and history stays; a site with no reviewed concept keeps the whole
edit pending; a legacy spelling projects under its reviewed site; the seed is
additive and withdraws only its own proposals.
