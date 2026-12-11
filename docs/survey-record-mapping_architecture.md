# Survey record mapping

Questionnaire answers written into the patient's own record, as the patient,
when a deployment says which answers mean what. Code:
`patient_portal/survey_record_mapping.py`. Command: `apply_record_mappings`.

## Why a mapping, and why data

PROlog stores what a person answered and writes nothing clinical (its DEP-7;
[prolog-surveys.md](prolog-surveys.md)). Some answers are, for the person
answering, facts about themselves: when they were diagnosed, the treatment they
had, how active they are this week. A patient-facing deployment wants those in
the record the person sees, and in OMOP, without asking twice.

Which answer means which field is the deployment's knowledge, not promop's: the
questions are its wording, versioned in its definitions. So the mapping is data
the deployment supplies and reviews with its definitions, named per exact
survey version, and promop interprets it. promop holds no question keys, no
wording and no deployment's rules.

## What happens on submit

1. PROlog's submit saves the response with `status=submitted`.
2. A `post_save` receiver (`patient_portal.apps`) sees a response *become*
   submitted (created submitted, or saved with its `status`) and, only when
   `PROLOG_RECORD_MAPPING_DIRS` is set, schedules the mapping for after the
   save commits: on a worker (`patient_portal.apply_record_mapping`) when Celery
   has a broker, inline otherwise. Another save of a submitted response (an
   admin edit, a script) applies nothing, so it never writes old answers over
   newer edits. A failure is logged with the command that retries it and never
   undoes the submission.
3. `apply_response` finds the mapping for the response's survey slug and
   version. None means nothing is written.
4. It writes as the participant's account (`PatientUser.identity`). A response
   with no account behind it writes nothing, and nor does one answered through
   an invitation link (`administration`): the link is its own credential, so
   whoever holds it answers as the person it names, and that is not the
   person's own edit.
   - **Record fields** go through `apply_patient_record_patch`, the save path of
     the patient's own `PATCH /api/v1/patient-records/me/`: the serializer's
     validation, `user_edited_fields`, the revision history (changed by the
     patient), projection typed 32865 with PATIENT_SELF provenance, recompute,
     and the provisional mirror.
   - **Lines of therapy** go through `author_therapy_line`, with every row typed
     32865 and the line asserted by `questionnaire`. A line's composition stays
     unknown; the answer's label is its source value. A line that is already on
     the record from the EHR or a clinician (not self-report, not asserted by a
     questionnaire) is never overwritten by an answer.
5. Everything for one response is one transaction, but each line is written in
   its own savepoint: a line the writer refuses (no start date, a future start,
   an end before the start) is logged and left out, and the record fields and
   the other lines stand. A record that names no cancer yet takes its lines
   unfiled, as the primary cancer's.

## The rules

A mapping writes only what an answer gives. A skipped or unanswered question, an
answer given instead of a date ("not sure"), an option the mapping does not
list, or a rule whose `when` does not hold writes nothing and clears nothing,
unless the mapping says the answer clears the field (below). `when` uses
PROlog's own condition engine, so a rule's condition means exactly what the
same condition means in `visible_if`.

A date answer is written as its first day; a record rule may name the field that
keeps its precision (`diagnosis_date_precision`).

**Clearing.** A date rule may list the options of its question that clear the
field: `"clears": ["not_sure"]`. A patient who gave a date before and now says
they are not sure has it removed, with its precision, but only when the value
is still their own: the last change to the field was theirs, to what it holds
now (`RecordRevision`). A value a clinician or an import gave stays. A line may
clear when the disease came back after it, `"clears": {"progression_date":
["not_sure"]}`, which removes only the progression the patient reported (typed
patient self-report); a clinical one stays. Its start and end dates cannot be
cleared: a line needs its start, and a line with no end is one still received.
`clears` is checked to sit on a date question. A date can also be cleared by
another answer: a record or detail rule with `"value": null` and a `when` (the
patient now says it was never transformed), or a line's `clears_when`, PROlog
conditions that clear its progression (`{"progression_date": [{"question":
"q_back", "op": "eq", "value": "no"}]}`). Either way only the patient's own
value is emptied. A clear never empties what was written after the response
was submitted, so applying an older response again (a retry, a backfill)
leaves newer answers alone.

**Adding up.** A numeric field may be the sum of several answers:
`{"field": "relapse_count", "sum": [{"answer": "q_after_first", "values":
{"yes_once": 1, "no": 0}}, …]}`. Each term maps an option to a number and may
have its own `when`; the field is written when at least one term counts. A
questionnaire that asks the same thing after each treatment gives the total
this way, where separate rules would let the last one win. A sum totals what
the response itself answers, so it suits a questionnaire that restates the
whole history each time (an FL profile), not one that asks about part of it.
Each term counts a whole number, or `null` for an answer that leaves the total
unknown ("not sure how many"): then the field is not written.

## Lines

A line rule names its line by number, as `"next"` (a new line after the
person's last: a treatment reported at a later questionnaire) or as `"latest"`
(their last line: a treatment reported as finished, or a return after it). A
numbered or next line needs its treatment (`regimen`); a latest one updates only
what its answers give, and is dropped when the person has no line yet.

A line's Episode keeps whole dates. `TherapyLineDetail`, one per line, keeps
what the Episode cannot: each date's precision (filled from the date answers),
and the line's own answers with no OMOP row yet, written by the line's `details`
rules: still receiving, a clinical trial, maintenance (whether, which medicine,
its dates), the expected end. The PHR therapy view returns them with the line.

The detail also lists the responses that wrote the line. Applying a response
again resolves each of its rules to the line it wrote, so a retry never adds a
line, and its "latest" stays the line that was latest before its own "next".

Applying a response again writes the same values: a retry, or a backfill with
`apply_record_mappings --survey <slug>`, is safe. A later response to the same
survey overwrites what an earlier one wrote, field by field and line by line;
an older one applied later leaves it alone (below), so the order a backfill
runs in does not decide the record.

**Every answer is the assessment of the day it was given (#3012).** Each record
field a response writes is dated by its submission (`as_of`, with its moment),
whether or not the value changed: a repeated answer on another day is that
day's fact, not a note on the first. A date answer is a *value* — the diagnosis
date, a line's dates — and is never used as the date of the fact that carries
it; the fact says the patient reported it that day, and the date says when the
thing happened. Which fields have a fact at all is the write descriptor's
answer (built-in recipe or approved `FieldConceptMapping`), so a new mapping
follows the rule without a list here.

**Never override a newer value.** An older response applied later (a retry, a
backfill) is held back per field by two witnesses:

- the record's last `RecordRevision` for the field, or revision rows a
  questionnaire wrote excluded — those are stamped when the response is
  *applied*, not answered, and would make the oldest answer win a backfill;
- the newest stored Measurement or Observation fact of the field, read from the
  same sources derivation reads (the descriptor's projection and the approved
  mappings), with the extractor's own broader read for a field that has one
  (the ECOG score matches a concept named "ecog", as its reader does).

A same-day fact with no moment cannot be ordered and does not hold the answer
back (#3019); a fact on a later day always does.

A current-state answer (a pinned `affirmative_only` recipe: the myeloma-related
disorders; `bone_imaging_result`, `affirmative_only` since #3066, keeps #3176's
behaviour, #3179) writes a fact for a Yes only,
so it has its own witness (#3030). A
No or an Unknown keeps its day and moment per person and field
(`AffirmativeAnswerRetraction`, moved only forward), and a dated No withdraws
only the rows it is newer than. The answer is held back by a withdrawal or a
live fact under the recipe's concept, any author's, that is newer than it. Two
moments compare as instants. When either side has none, evidence of the same
day cannot be ordered and keeps the current value, the reverse of the rule
above (the clinical owner's decision on #3030). Evidence at the answer's very
instant holds back only a conflicting answer (a withdrawal holds a Yes back, a
fact a No or an Unknown), so a replay of the same answer still applies; a No and an Unknown of the same
instant are both withdrawals and are not told apart (#3189). A typed
answer is dated when it was saved (in the client's calendar; the instant
decides), also when it reuses its author's row of the day. An unchanged
shared-form save is no author's answer: it neither writes nor withdraws a fact,
and does not make the field pending, whoever saves the form. An Unknown is ordered by this witness too, and keeps the
ownership rule of a clear; it drops the write-time rule only when the record's
current answer left its evidence (`affirmative_answer_is_dated`: a live fact for
a Yes, a withdrawal for a No). **Known limit:** that check asks whether such
evidence exists, not whether this answer left it. A Yes saved without a fact
(its write failed, or it predates 32865) next to an older import of the same
concept, or a No whose withdrawal failed next to an older one, can still be
cleared by an older Unknown applied late. Storing every answer's value and
moment, Yes included, closes it (#3189).
Without the self-report type concept (32865) a patient's Yes writes no fact:
a No is still dated, but an older No applied after a newer Yes is not held
back; a clear is ordered by the No's withdrawal, and a Yes keeps the write-time
rule. An answer given as `1` or `"true"` is ordered as the Yes it is stored as. `igm_multiple_myeloma` has no concept and no projection, so
only an ordered backfill orders it. A field and the fields that are the same answer
travel together — a score with its assessment day — so half an answer is never
written. The record witness and the write read the record under its row lock,
so a correction committed just before the answer is not invisible to them; the
fact witness reads the clinical tables, which a bulk import writes without that
lock, so a fact landing in the same instant is seen by derivation as usual.

The submission's moment also wins over the write clock a scoped projection
stamps (a field in `cancer_details.CODES` on a record with its diagnosis
condition). Without that, the fact's moment would be when the response was
applied, and a same-day retry would be refused as older than itself.

For a Measurement, an answer that cannot be ordered against a same-day fact it
does not own (a PHR-uploaded result, with no moment) sits beside it instead of
marking it entered in error, which is what the dated-correction rule does to
other sources' results (#2431). An Observation answer updates a same-day row of
the same concept and source in place, as any observation write does.

The witness reads the field's own mapping and built-in recipe, and for a lab
field the row its own reader selects — not a second list of codes. A lab field
is not answered "by its code": the scalar pass reads routed codes and their
approved LOINC aliases, display names and historical concept names, and the
count, FLC and pair readers each select a row by their own rule. So the witness
asks `selected_lab_measurements()` (`patient_record_service.py`), which walks
the person's real Measurements newest first (date, then row id, cleared history
left out, as derivation does) and records the first row that can answer each lab
field, by that field's family of columns:

| Field family | The row that decides it (the reader's own selection) |
|---|---|
| scalar labs | the dated pass `select_lab_value`: routed code (approved mapping + approved LOINC aliases), display name (`_SOURCE_VALUE_LAB_FIELDS`) or historical concept name (`_LEGACY_LAB_CONCEPT_FIELDS`), numeric |
| blood counts (ANC/ALC/AMC/platelets and their cells/µL legacy columns) | the newest row the count selection meets (routed code, display name or one of its concept names), whether or not its unit converts |
| FLC (kappa, lambda) | the first row the FLC pass meets (routed code or display name), whether or not its unit converts — the reader shows the lab's number |
| chemistry, hemoglobin and creatinine pairs (value, unit, canonical) | the same chronological pass, one row per pair; an unreadable unit leaves the whole pair unknown |
| QTcF | `_get_cll_data` wins whenever it finds a numeric row at **concept code** `8632-1`, whatever the alias row's date; with none, the row the lab pass routes to QTcF (an approved alias, or a LOINC-shaped source value) stands |
| `serum_beta2_microglobulin_level` | `_get_cll_data` again: a numeric row at concept code `48094-6` |

The row is read as derivation reads it: `_read_values_in_source_units` first
(#2249 — a value that cannot be shown in its source unit is not read, nor are
the older results of its test), then `without_cleared_history`, then the
reader's selection. A row the reader selects but cannot convert still decides
its field: the record then shows an explicit unknown (a count or a pair) or the
lab's own number (an FLC), and an older answer must not be written back — it
would be pinned as the record's own value and mask the newer result. A row with
no number answers no quantified lab field; only the count reader takes one, and
then as that same explicit unknown. The walk is bounded to the wanted fields'
test identities, so a questionnaire submit does not read the patient's whole
measurement history.

A source pair named by an answer is witnessed on its **canonical** field, which
the same row fills, and the pair is dropped as one group, because dropping only
the canonical would let the serializer add it back from the source the patch
still carries (#3030). `#2426`'s retirement reads a narrower thing —
`_get_laboratory_data`'s recorded winning date, which exists only for a field
the reader produced a value for — so an existing pending pair is left in place
behind an unusable newer result, where this witness holds a *new* answer back.

A source pair is also dated by the answer: `as_of` propagates from the pair's
source to its canonical, and `_authored_pair_dates` uses it, so the projected
fact and `pending_source_pair_dates` carry the submission day — not the day the
response was applied, on which a backfilled older answer would beat a newer
import (#2426, #3030).

Not witnesses: the imaging measurements `_get_cll_data` reads by concept name
or code (`spleen_size`, the largest lymph node) are not lab results and stay
outside this witness. A current-state answer has its own witness, the dated
withdrawal described above (#3030).

A response that cannot write a fact at all (no projection on the deployment)
leaves its fields pending and logs them: nothing can order responses then, so
only an ordered run (`apply_record_mappings`, submission order) keeps the
newest answer.

**The day belongs to the fact, not to a pending marker.** `ecog_assessment_date`
has no projection of its own — derivation reads the day from the score's fact
(#2996) — so the response writes it for the record to show it at once, and
drops it from `user_edited_fields` as soon as the score's projection succeeds.
Left pinned, it could never be acknowledged and would show the answered day
beside a later typed score on every refresh. While the score stays pending (no
projection, or a failed one) the day stays with it: they are one answer.

A **precision** a rule names is not the same thing. `diagnosis_date_precision`
is the patient's own answer about the date they gave, and the fact carries a
full day, so releasing its pending marker would let a refresh turn "March 2019"
into 1 March 2019. It stays pending until a refresh derives the same precision,
as any pending value the record cannot yet represent.

**Lines are ordered too.** A line's dates and regimen are values, so `as_of`
does not apply, but an older response applied later does not overwrite a line a
newer response wrote, and an older update does not retract one. The line
already names the responses that wrote it (`TherapyLineDetail.source_references`),
so the check is a comparison of their `submitted_at`, the same one
`_clear_own_progression` makes for its own clear.

## Checking a mapping

`apply_record_mappings --check` loads every mapping and checks it against the
survey versions it names: every question it reads exists, every option it lists
is offered. Loading refuses a mapping that is not readable JSON, names a field
`PatientRecord` does not have, or maps one survey version twice, and the system
check `patient_portal.E007` runs the load at startup, so a broken file fails
`check` and the deploy rather than every submission.

## Updating answers (revisable questionnaires)

PROlog's revisable questionnaires (RUN-4) let a patient update what they
submitted: a new response, which this mapping applies like any other. Two
things keep an update from undoing what has happened since:

- **It starts from the last answers, with what the record says differently
  now** (`survey_record_revision.revision_answers`, PROlog's
  `PROLOG_REVISION_ANSWERS_PROVIDER`). The last answers are replayed through
  the mapping; where the record now holds something other than they would
  write (a check-in finished a treatment, recorded its response), that answer
  is read back from the record: the option, date (at its stored precision),
  number or text its rule takes, and for a numbered line its regimen and
  names, dates, outcome and details, each from the line itself (its own
  LOT-n outcome and progression, never the record's summary of later lines).
  Everything unchanged stays exactly as the patient answered it. Nothing is
  guessed: a field several questions write (`relapse_count`) is left alone,
  as is a rule whose `when` the last answers do not meet and a field the last
  answers give nothing for (the mapping never clears a value, so the record's
  may be one taken back), unless that question was left unanswered. A last
  answer the record contradicts, with no single answer for what it says now,
  is left out and asked again. An answer from the record that its question's
  conditions would hide opens its way only through questions left unanswered
  and only where one answer does it; an answer the patient gave is never
  changed. PROlog checks every answer as one given now. With the record's
  permission withdrawn, the update starts from the last answers.
- **What an update takes out goes.** Submitting an update (a response with
  `revises`) retracts the patient's own lines that the mapping numbers, that
  this questionnaire wrote (one of the patient's responses to it is among the
  line's sources), and that the update no longer gives: they took the
  treatment out. A line another questionnaire added (a check-in's, perhaps
  after the update started) is not the update's to take out, nor is a line
  from the EHR or a clinician. Retracting keeps the row for audit. A record
  field an update no longer gives is not cleared.

## Not yet

- Fields with no `PatientRecord` column yet; their answers stay in the survey
  tables.
- Maintenance as drug exposures inside the line: it is the line's detail until
  its medicines are mapped to concepts.
