# PatientRecord-First Write Architecture

This is the current architecture for interactive edits. UI edits save to PatientRecord;
OMOP-derived values are not read-only merely because they were imported.
Explicit computations such as BMI remain read-only for authorized editors.

## Problem

The original write architecture had two frontend paths:

1. **OMOP-mapped fields** (hemoglobin, ANC, etc.) wrote to OMOP clinical endpoints
   (`POST /v1/measurements/`, `POST /v1/observations/`), then relied on `post_save`
   signals to re-derive `PatientRecord`.

2. **Unmapped fields** (planned_therapies, etc.) wrote directly to `PatientRecord` via PATCH.

This created several problems:

- **Split brain**: the frontend needed to classify every field and route it to the
  right endpoint, duplicating backend logic.
- **User edits lost on derivation**: when derivation re-ran (triggered by any OMOP
  write), it overwrote PatientRecord from OMOP tables — wiping any value that wasn't
  yet backed by an OMOP fact.
- **Mapping-approval disconnect**: approving a `FieldConceptMapping` didn't
  retroactively project existing user edits into OMOP, leaving a gap.
- **Fragile save path**: the frontend had to fetch the writable-field descriptor,
  split edits by target, write OMOP facts individually (with supersede logic), then
  PATCH only the remaining fields — and an error in any step could leave the save
  half-done.

## Solution

**All UI edits write to PatientRecord first.** The backend handles OMOP projection
as a side-effect for fields with approved mappings.

### Write flow

```
User edits a field
    |
    v
Frontend: PATCH /api/patient-info/{person_id}/
    |  (all writable fields in one request, including Person profile fields)
    v
Backend: PatientRecordSerializer.save()
    |  (value lands on PatientRecord immediately)
    |
    +---> user_edited_fields tracking (for derivation preservation)
    |
    +---> _project_mapped_fields()
    |       |
    |       +---> For each changed, validated field with a descriptor projection:
    |       |       project_single_value() upserts the OMOP fact
    |       |
    |       +---> acknowledge successful scalar projections
    |
    +---> recompute aliases and calculated fields from PatientRecord
    |
    v
Response to frontend
```

### Profile fields

Since PR #1163, profile edits use the same PatientRecord PATCH as clinical
edits. The backend saves profile values, then `_project_profile_fields()` updates
Person (demographics, contact information, and birth fields) or its Location row
(address and coordinates), without calling `refresh_patient_record()`.
Patient name uses the same PATCH and updates Person's name columns; its response
field is not a stored PatientRecord column. Clinician validation fields retain
their staff access checks.

Birth-date precision is part of that profile contract on both native PATCH and
the shared form. A date-only edit preserves Person's known precision; changing
from year/month to a full date requires an explicit precision edit. Year-only
and month-only values use day/month 1 as PatientRecord placeholders, while the
unknown Person components and `birth_datetime` remain null. Precision and date
may be sent together in either order; a precision-only edit updates both the
read-model pair and Person without a full history refresh.

Race's uncoded "Other Race" answer can carry a free-text detail in
`PatientRecord.race_other_detail` / `Person.race_other_detail`; the category
stays "Other Race" with no concept. Leaving "Other Race" clears the detail, a
new non-empty detail beside another category is a 400, and an unchanged
autosave echo does not rewrite Person's original source text. Race source
values are limited to 255 characters on every write path (no silent
truncation).

### Confirming a proposal

A value the record shows as Provisional (from a mapping not yet approved) is not on
`PatientRecord`. A patient approves one by entering it, which is this PATCH. A professional
who may write the patient approves it with
`POST /api/v1/patient-records/{person_id}/confirm-provisional/`
(`omop_core/services/provisional_confirm.py`), which is the same write with the value taken from
the server's current proposal instead of the client: it locks the record, reads the overlay, and
calls `apply_patient_record_patch` once with every confirmed field, so the value lands on
`PatientRecord` first, is tracked in `user_edited_fields` until OMOP holds it, projects through the
field's descriptor, and drops its mark, exactly as an equivalent PATCH does (a revision row names the
caller). The projected fact is dated when the reading was taken (`as_of`), not today as a typed edit's is.
Only fields an OMOP projection (or a Person/Location column) acknowledges are confirmable: any other would stay
pinned in `user_edited_fields`. It writes no clinical row of its own beyond that projection, approves no
mapping, and never sets `validated`. See the provisional data plan, "Staff confirm provisional values".

### Created fields

A field added through Field Concept Mapping (`CustomPatientField`) has no
column: its value is a key of `PatientRecord.custom_fields`. Its edits follow
the same path (#2669, `omop_core/services/custom_field_values.py`):

- **The PATCH carries `custom_fields: {<name>: <value>}`**, partial by key:
  a key not named is untouched, and one whose value is what the record holds
  is not an edit. The editors send only the keys the user changed
  (`frontend/src/utils/addedFieldEdits.ts`), never the object they read,
  which also holds computed results and other people's values as they were.
  A key that is not an approved, non-computed created field is ignored, as a
  read-only column is. Values are coerced by the field's type (text, number,
  ISO date, boolean); `null` or `""` clears; a value of the wrong type is a
  400 that names the field and saves nothing.
- **A dropdown holds one of its answers.** A field of type `choice` takes the
  stored value of one of its live answers (`FieldChoice` rows under its name), as
  text or a number sent for a numeric value; anything else, a retired answer
  included, is a 400 that lists the answers and saves nothing. A value the record
  already holds is not an edit, so a retired answer already stored is never refused
  when a client echoes it. See
  [created dropdowns](field_concept_mapping_architecture.md#created-dropdown-fields).
- **PatientRecord first.** The value is written to `custom_fields` and marked
  pending in `user_edited_fields` as `custom_fields.<name>`; no column name
  has a dot, so the two never collide. A `RecordRevision` is written under the
  same name.
- **Forward into OMOP** with `project_single_value`, from the field's own
  mapping and under its source key (`custom:<name>`), typed by the author as
  any other edit. A Measurement or Observation projection acknowledges the
  edit. An occurrence table records a boolean yes and nothing else, since an
  occurrence cannot hold a number, a date, text or a no; a table with no
  writer, a source key longer than the table's source column and a failed
  write all leave the value pending on the record.
- **Derivation keeps it.** `refresh_patient_record` rebuilds `custom_fields`
  from OMOP and puts a pending value back until derivation produces the same
  answer. An entered row is read back as entered (a boolean's 0 or 1, a
  date's own value); an imported row answers a boolean by existing and a date
  by its own date, and a dropdown by the answer its text or its
  `value_as_concept_id` stands for (none when it stands for none). The latest fact answers the field, so a newer import
  replaces an entered value and on one day the entered value wins. A value
  cleared in the editor stays cleared against imported facts of that day or
  before (`cleared_days`); a later import, or a value entered after the
  clear by anyone, becomes current.
- **The descriptor lists them.** `GET /api/v1/patient-records/writable-fields/`
  adds an entry per created field (`custom: true`, `container:
  "custom_fields"`), writable when approved and not computed, read-only for a
  caller without write access, and scoped by `?disease=` like a column. The
  entries are added at the endpoint, not in `build_writable_field_descriptor`,
  which the save path calls on every PATCH.

- **Provisional values (#2857).** With provisional data on, a proposal-based row also
  answers a created field the record leaves empty, marked
  `provisional_fields["custom_fields.<name>"]`; the PATCH of that key is an approval
  and drops the mark (`mirror_user_edit`). See [the plan](provisional_data_plan.md#created-fields-as-built-2857).

`recompute_formula_field`, which runs when a formula changes, writes only
the computed keys of `custom_fields`, under the record's lock, so it cannot
put an entered value back to what it was.

Not covered: whether the field belongs to the record's disease is not
enforced (#2333), and a pending created-field edit is not re-projected when
its mapping is changed and re-approved.

## Write Descriptor Changes

The `build_writable_field_descriptor()` function now returns `KIND_DIRECT` with
`target: 'patient_record'` for all clinical fields. Fields with approved OMOP
mappings carry a `projection` key:

```python
# Field with an approved mapping (e.g., hemoglobin via LOINC 718-7):
{
    'kind': 'direct',
    'writable': True,
    'target': 'patient_record',
    'value_kind': 'number',
    'unit': 'g/dL',
    'projection': {
        'omop_table': 'measurement',
        'concept_id': 3000963,
        'code': '718-7',
        'vocabulary': 'LOINC',
        'display': 'Hemoglobin',
        'unit': 'g/dL',
        'unit_concept_id': 8713,
        'type_concept_id': 32865,
        'source_value': '718-7',
    },
}

# Field without a mapping (e.g., planned_therapies):
{
    'kind': 'direct',
    'writable': True,
    'target': 'patient_record',
    'value_kind': 'string',
    'reason': 'Written directly to PatientRecord. No OMOP mapping yet.',
}
```

### Episode-derived therapy lines

`first_line_*`, `second_line_*` and `later_*` are projections of a persisted
therapy line (an `Episode` grouping its `DrugExposure`s, plus `LOT-<n>-outcome`
and friends). A direct column write is accepted and then replaced by the next
derivation — that was #2106 — so the descriptor offers exactly the first line of
each group as a **writable control that authors the line**:

```python
{
    'kind': 'direct',
    'writable': True,
    'target': 'patient_record',
    'value_kind': 'string',
    'options': [{'value': 'vrd', 'label': 'VRd'}, ...],
    'authored_episode': {'line_number': 3, 'part': 'therapy'},
    'reason': 'Written as a therapy line (an Episode grouping its facts); '
              'this column is derived from that line.',
}
```

Both PATCH routes route those names to
`omop_core/services/therapy_line_form.py`, which calls `author_therapy_line`
(the same service the therapy-lines editor uses) and then refreshes the record
once. Nothing writes `user_edited_fields` for them: that marker means "keep this
column against derivation", which is the opposite of what a projection needs —
and a marker left by an older direct write is cleared when the line is authored,
so it cannot pin the old value over the new line. The audit for a line is the
line itself (`Episode`, `TherapyLineAssertion`), exactly as in the editor.

Three further rules, each of which has a test:

- the value is compared with the record before it is treated as an edit, because
  the native editor PATCHes the whole GET representation and every line field
  arrives on every save;
- a line that already has a recorded composition refuses a therapy change: the
  editor owns the drug list, and asserting a different regimen here would leave
  the stored exposures describing the old one;
- the write joins the request's transaction, so a refusal rolls back the rest of
  the PATCH instead of committing half of it.

`later_therapies` (the per-line read model) stays computed and unwritable; a
second 3L+ line is authored in the editor, where the per-line contract lives.

### Per-line MRD status (#6151, CancerBot #6151)

`first_line_mrd_status`, `second_line_mrd_status` and `later_mrd_status` are
closed-domain answers (`negative`, `positive`, blank = Unknown). They are not
treatment outcomes: the outcome catalog no longer offers `MRD`, and a new
outcome write of any legacy MRD spelling (`MRD`, `Minimal Residual Disease
Negativity`, `Minimal Residual Disease (MRD) Negativity`) is refused while an
unchanged stored legacy value still reads and echoes safely.

These fields are episode-derived like the other line fields (`authored_episode`
with `part: 'mrd_status'`), so a save is written through the therapy-line
writer, never directly to an OMOP endpoint. The writer stores the line-local
`LOT-<n>-mrd-status` Observation under the no-match concept (the same shape as
`LOT-<n>-intent` / `LOT-<n>-discontinuation`) and derivation reads it back into
the flat fields. That source key is deliberately **not** mapped to LOINC
`98847-0`: the existing overall `mrd_status` column owns that curated mapping
and continues to read only its own LOINC/OMOP Genomic/NCIt/SNOMED facts, so a
per-line MRD status never overwrites or creates an overall MRD result. No
`FieldConceptMapping` row is seeded for the three per-line fields.

The refractory formula treats a non-empty MRD status only as evidence that its
line was received; its polarity never decides refractory status. Legacy MRD
outcome values remain "no conventional response" (Unknown). Migration 0426
moves unambiguous legacy outcomes in both `PatientRecord` and `LOT-N-outcome`
observations to `negative`, clears the outcome, audits/keeps conflicting
destinations untouched, and is idempotent; its reverse is a no-op.

Relation to cancerbot-org/cancerbot#6096: on `cb-v2` the #5650 refractory
formula (received line without conventional outcome, MRD not a conventional
response) is already present from #3160, so this PR does not introduce a
second rule. It adds the #6151 per-line MRD status evidence and legacy-outcome
mapping on top of it; #6096's remaining `dev` alignment stays on the `dev`
track (PR #3159), which this `cb-v2` PR does not touch. The later-line slot
pairing limitation tracked by phrame-org/promop#3191 remains out of scope.

### KIND_EDITABLE is retired for clinical fields

The `KIND_EDITABLE` constant still exists for backward compatibility. It is no
longer emitted for clinical PatientRecord fields; all writable clinical fields
are `KIND_DIRECT`. The descriptor still uses it to label the dedicated
genomics/structured editors (`genomics_*` and `genetic_mutations`), which have
their own recipes rather than the scalar PATCH path.

### Vocabulary not loaded

When the vocabulary doesn't carry a concept (e.g., LOINC not loaded), the field is
still `KIND_DIRECT` and writable — the value lands on PatientRecord and is preserved
across derivation. No `projection` key is present, so no OMOP fact is created.

## OMOP Projection

### At PATCH time (`project_single_value`)

Both the provider PATCH and `/patient-info/me/` use the same save path.
Changed, validated fields use the writable descriptor, including built-in
LOINC/SNOMED recipes and approved curated mappings, to call
`project_single_value()`:

- Matches `(person_id, concept_id, source_value, current local date)`, excluding
  erroneous rows. Repeated edits on the same day update that day's row, including
  a matching imported row. Its original provenance is retained.
- Creates a new row dated today when there is no matching row today. Earlier
  dates remain unchanged as history.
- Carries the descriptor's value kind, units, and unit concept into the fact.
- Types the fact by its author. When the patient (`/patient-info/me/`) or a
  verified representative saves, the fact is Patient self-report (32865), not
  the recipe's type, and same-day matching considers only facts of that type:
  a patient's answer is its own fact beside a clinical one, never an update
  that takes over the clinical fact's type and provenance. The patient's own
  writes also get a `PATIENT_SELF` `ProvenanceRecord`, as PHR entries do.
  Other editors keep the recipe's type (curated recipes default to EHR,
  32817) and never update a patient's self-report fact, unless the recipe is
  itself typed self-report. Without concept 32865 loaded, the recipe's type
  stands (#1959), except for pinned current-state fields (#5521): their
  best-effort projection is skipped so a patient answer cannot take over a
  clinical fact.
- Serializes same-day writes with database locks. Projection uses a savepoint,
  so a failed projection leaves the PatientRecord edit pending.
- A cleared Measurement or Observation stores null answer columns with
  `value_source_value = "PatientRecord:cleared"`. Derivation excludes that row
  and preceding rows with the same concept/source key, without changing stored
  history. A subsequent day's result becomes current; correcting today's clear
  reuses today's row and removes the marker. The one field read from more than
  one source key is `toxicity_grade` (#3142): its grade finding is also
  imported under other keys, so a clear written through the field's mapping
  hides the grade rows under another key or table from the clear's own day
  back, for that field alone. Rows under the clear's own full key (concept,
  source, event and field) keep the ordinary newest-by-date-and-id rule, so a
  later same-day grade under that key still answers; a grade dated after the
  clear answers too, and another field's rows under its own key are untouched.
- Occurrence tables cannot express null or negative answers. Such edits remain
  pending on PatientRecord until an appropriate answer mapping is available.
- A field whose answer is current state rather than an OMOP-readable result may
  mark its projection `best_effort` (for example the current-diagnosis
  myeloma-related disorders). The shared form writes PatientRecord first and
  mirrors an affirmative answer into its occurrence as a side effect; a
  projection failure never fails the save. No/Unknown creates no fact and
  retracts the rows an earlier Yes wrote (flagged `is_erroneous`, never
  deleted), scoped to the recipe's own rows and the same kind of author, so a
  later derivation cannot keep reading a fact the record has withdrawn. A
  dated No (a questionnaire answer, by its submission) retracts only the rows
  it is newer than, and every No keeps its own moment in
  `AffirmativeAnswerRetraction`, so an older answer applied later is ordered
  against it (#3030). That ordering covers the pinned recipes (the
  myeloma-related disorders); `bone_imaging_result`, a `best_effort`
  procedure answer, keeps #3176's behaviour (#3179).
  The rows such a recipe writes carry a `patient-record:<field>` source value:
  derivation never reads them back into the answer, and the primary-cancer
  selector, the diagnosis-date fallback and the active-condition flags all skip
  them, so a current-state answer can neither become a Yes from imported
  history, nor displace the diagnosis the record is about, nor count as another
  active malignancy.
- The shared form (`apply_patient_form_patch`) follows the same rule as the
  native PATCH: a direct edit never calls `refresh_patient_record()`. It
  recomputes the record's own dependent fields and returns; derivation, when it
  next runs, sees the OMOP side effect alongside the record's history.
- Sets `_skip_patient_record_refresh = True` on the OMOP instance to avoid
  recursive derivation.
- Direct UI saves never call `refresh_patient_record()` or load the patient's
  OMOP history, even when projection creates or updates a fact. PatientRecord
  already contains the entered value. Aliases, BMI, receptor calculations, and
  approved formulas are recomputed from its current fields instead.
  **Named exception: a computed verdict may read the facts that own it.** A save
  that names a SLiM input (`clonal_plasma_cells`, `kappa_flc`, `lambda_flc`,
  `kappa_lambda_ratio`) also reads the patient's SLiM evidence once, after
  projection and under the record lock, through the refresh's own snapshot and
  scan (`slim_components_for_edit`). Without it the save would state a
  `meets_slim` the next refresh immediately corrects: the record selects the two
  chains independently, and it holds only the newest marrow result, so it cannot
  reconstruct the scan's same-event pair or an older qualifying marrow (#2885).
  Every other direct save takes no OMOP read, and the verdict is still not
  re-derived from OMOP into the record's other fields.
- Successful scalar Measurement/Observation projections remove the field's pending
  edit marker, including when today's fact already has the same value. Failed,
  unmapped, structured, and occurrence-only writes retain their pending protection.
- External OMOP imports, corrections, deletions, and explicit refresh requests
  still use the full OMOP-to-PatientRecord refresh. Approved scalar mappings
  are read during that refresh, so fields without a built-in extractor also
  retain their projected values and can receive newer imported results.
- Direct edits do not advance `derived_at` or `derivation_version`; those
  identify the last full OMOP refresh.

### At mapping approval (`project_field_to_omop`)

When a curator approves a `FieldConceptMapping`, the `post_save` signal triggers
`project_field_to_omop()`, which backfills all PatientRecords that have a
pending user-edited value for that field. It filters by `user_edited_fields`,
not by comparing typed columns to an empty string, and uses the same dated
writer and unit recipe as PATCH. Records with no pending edits are untouched.
Dedicated writers and pinned current-state fields that require author-aware
projection are exceptions: approval does not invent authorship from a recipe.
Medication contexts likewise stay pending when no per-attribute author is
available; existing self-report facts are not duplicated as EHR facts.

## Derivation Preservation

`refresh_patient_record()` snapshots `user_edited_fields` before derivation and
restores pending values, including nulls, until derivation represents the saved
value. Matching fields drop from `user_edited_fields`; stale facts cannot erase
a pending edit after a projection failure. Dependent calculations run after
pending values are restored.

### Source pairs and their units

A source pair is one assertion: the number and the unit the reader chose. Once
the pair is authoritative, derivation keeps both pending — the extractor can
reproduce the canonical number but not the reader's unit — so a later import
cannot relabel `120 g/L` as `12 g/dL` in the pair. A full refresh restores a
pending pair before recompute. An explicit canonical event (a `changed_fields`
canonical write or import) retires it regardless of dates, and a numerical
match alone does not. This is the `_SOURCE_PAIR_FIELDS` rule in
`patient_record_service.py`.

A newer imported result also retires it (#2426). Otherwise a patient's older
answer — its pending pair masking derivation for good — would keep hiding
today's result from CRAB, SLiM and the trial matcher. The recorded day decides:
the pair is retired when the result derivation now selects for the field's
canonical is *strictly later* than the day the pair was entered. A same-day
result leaves it pending, an unusable or unproven newer result leaves it pending
(the extractor records no day for one), and a pair whose entered day is unknown
does too. The old projected fact stays history; nothing is deleted.

Every retirement path writes one `RecordRevision` row (`changed_by='system'`)
per pair column whose stored value changes: the full refresh above, an explicit
canonical write through `recompute_patient_record_fields()` or the
descriptor-driven `_retire_source_pairs()`, so the entry that leaves the record
is still in its history — the pair value, its unit, and a canonical marker the
patient had edited. A pair column that was not marked pending is derived, not a
patient entry, and gets no row.

The pair is also the dated target (#2397): a patient-entered lab result carries
the day it was drawn, not the day it was typed, and the canonical projection is
that same dated result. The pair is marked `dated` only when its canonical has a
resolved projection — without a target there is no fact to carry the date, so a
dated envelope is refused rather than silently stamped with today.

The entered day is kept in `PatientRecord.pending_source_pair_dates`, a
server-managed mapping of the pair's source field to `YYYY-MM-DD` (the
serializer exposes it read-only and omits it from responses). It is written
before projection, so a failed projection keeps both the value and its day, and
a retry records the answer on the day it was first entered instead of today.
Only an authored pair is dated: an autosave echo of a pending pair keeps its
recorded day, and an undated *change* is a new result on the day it is saved. An
entry lives only while its pair is pending; retiring the pair removes it with
the marker.

Because the pair stays pending until one of those events, an older dated pair
remains the record's current answer even though its fact is history — the
editor must not promise otherwise.

A pending condition-code edit has a similar server-managed memory after a failed
combined title/code projection. When an old title-only `ConditionOccurrence` for
the same concept is withdrawn, `PatientRecord.pending_condition_onsets` keeps its
onset keyed by the pending code field, author type, target concept and latest
`RecordRevision`. A matching retry uses that date only when it creates a new
occurrence; candidate reuse, sentinel upgrades and retirement are unchanged, and
another diagnosis's onset is never transferred. A successful projection or a
superseding code edit or clear expires the entry (#3282).

## Frontend Simplification

### Before (split brain)

```typescript
// Clinical edits → OMOP endpoints
await writeFieldValues(personId, clinicalEdits);
// Direct edits → PatientRecord PATCH
await api.patch(`/patient-info/${personId}/`, directFields);
```

### After (single path)

```typescript
// Clinical and profile edits → one PatientRecord PATCH
await api.patch(`/patient-info/${personId}/`, patchFields);
```

The frontend does not choose an OMOP table. Clinical and profile edits share
the PatientRecord PATCH; the backend routes onward writes to Person/Location or
mapped clinical facts. Full OMOP-to-PatientRecord derivation belongs to the
import/ingestion path, not an interactive save.

## Key Files

| File | Role |
|------|------|
| `omop_core/services/write_descriptor.py` | Builds field descriptors with projection metadata |
| `omop_core/services/omop_projection.py` | `project_single_value()` (PATCH-time) and `project_field_to_omop()` (mapping approval) |
| `omop_core/services/custom_field_values.py` | Created fields: coercion, pending tracking, projection and read-back |
| `patient_portal/api/views.py` | `partial_update()` calls `_project_mapped_fields()` after save |
| `omop_core/services/patient_record_service.py` | Derivation snapshots/restores `user_edited_fields` |
| `omop_core/signals.py` | `post_save` on `FieldConceptMapping` triggers projection |
| `frontend/src/components/Patient/PatientDetail.tsx` | Provider editor doSave |
| `frontend/src/federation/PatientInfo.tsx` | Federation view doSave |
| `frontend/src/hooks/useWritableFields.ts` | FieldDescriptor type with projection |

## Invariants

1. **Every user edit is captured immediately** — the PatientRecord PATCH always
   lands, regardless of mapping state. No edit is lost because a field lacks a
   mapping.

2. **Projection is best-effort** — a projection failure does not roll back the
   PatientRecord write. The value is safely stored and projection can be retried.

3. **Derivation cannot overwrite user edits** — `user_edited_fields` tracking
   ensures user values persist until derivation represents the saved value.

4. **Mapping approval triggers eligible backfill** — existing user edits are
   projected when a mapping is approved, except author-sensitive fields whose
   pending data cannot establish fact authorship.

5. **The frontend has one write path** — no more split between OMOP and
   PatientRecord. The descriptor still carries projection metadata for the date
   picker UI, but routing is server-side.
