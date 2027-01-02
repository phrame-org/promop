# Changelog

All notable changes to PRomop are documented here.

---

## [Unreleased]

### Changed

- **AI-written wearable notes and workout tips are now opt-in, off by default** — nothing about
  a patient goes to Anthropic through them, and no cached note is shown, until the patient turns
  them on (the Wearables tab, or the phone app through `sdk/users/<user_id>/ai-consent/`). Every
  existing patient starts off. The answer is kept as the consent purpose `ai_insights`.

### Fixed

- **A line of therapy recorded without a start date no longer gets an invented one** (#2866) —
  the day the answer was given was stored as the line's start, often after its end, and the last
  treatment date was then unknown. The line is now marked as having no known start
  (`start_date_unknown`): the record and the patient's therapy list leave the start empty, the
  organization export and the Episode API carry the mark beside the placeholder date, and a start
  given later replaces it. CancerBot's line sync no longer links drugs by date to a line with no
  known start. Lines stored before this are unchanged, and `bulk_import_fhir_bundle` (synthetic
  cohorts) still dates a line without a start today.
- **Migration 0327 no longer stops a deploy when concept id 2100007900 is taken** (#2427) — an
  instance that minted local concepts at run time can already hold that id. The BCMA marker then
  takes an id above every existing concept, and the concept that holds 2100007900 is left as it is.
- **A workout saved to a health store twice is listed once** (#3433) — an app that saves a
  workout to Apple Health or Health Connect again gives it a new id, and the Workouts list showed
  the second copy as another session. Rows with the same source, activity, start and end now count
  once when the list is read. Stored rows are unchanged.
- **The Sleep note is written again when a new night arrives** — the note beside Sleep was
  checked against the 30-day figures only, so one written before last night had synced could keep
  naming an older night for twelve hours, or all day. It is now also checked against the newest
  nights.
- **The phone summary says when data last arrived** (#3366) — `wearable-summary/` sent only
  `last_sync_at`, which is the last day of the 30-day window at midnight, and the phone apps
  showed it as "Last sync 00:00" in the afternoon. It now also sends `last_received_at`: the
  newest of the connected accounts' own times (a Garmin push or key sync, an Oura, WHOOP or
  phone sync, whether or not it brought new values) and the newest file upload. `last_sync_at`
  is unchanged.
- **A connected WHOOP account is read in the background** (#3367) — WHOOP pushes nothing, and
  only Oura had a scheduled read, so a patient who used only the phone app saw no new WHOOP
  days or workouts until they opened the website's Wearables tab or tapped Sync. The worker
  now reads each connected account every four hours (`WHOOP_BACKGROUND_SYNC_HOURS`; 0 switches
  it off), as the account that connected it and only while that account is still the record's
  patient, paced to WHOOP's shared allowance of 100 requests a minute and 10,000 a day: ten
  accounts a minute, nothing for ten minutes after WHOOP says too many requests, and an account
  that cannot be read waits an hour or a day before it is tried again. The worker needs `WHOOP_CLIENT_ID`, `WHOOP_CLIENT_SECRET` and the token key.
- **The Total Energy chart shows the days added up from active and basal energy** (#3363) —
  the 30-day value has counted such a day since #3353, but the daily series behind the chart
  (`wearable-metric/`, and the phone's `wearable-summary/`) read only reported totals, so a
  patient with only Apple or Garmin data had a number and no chart. Those days are now in the
  series, as a source named "Active + basal" beside any device that reports a total, and the
  plotted days reproduce the stored value.
- **A day whose total is 0 is a day on every summed metric's chart** (#3363) — a device's
  reading of 0 (no active energy burned, no steps) was left out of the chart's days though the
  stored 30-day value counts it. It is now plotted and counted, per device and combined, for
  steps, active minutes, distance, flights, energy, sleep and the other daily totals.
- **A derived Total Energy day is one device's own active + basal** (#3365) — the two halves
  were each taken from the device with the larger figure for the day, so a patient with two
  devices could get one's active energy added to the other's basal energy: a total nobody
  measured. A day is now one device's sum, the larger where several devices have both, and a
  day no single device has both halves for is not derived. Stored values change at each
  record's next derivation.
- **Total Energy no longer counts a day in progress as a full day** (#3365) — a device's
  active and basal energy so far today was averaged in with the finished days, pulling the
  30-day value down, and so was the last day of a device that stopped syncing part way
  through it. A device's newest day is now left out until that device sends a later one.
  Reported totals (Oura, WHOOP) already left the open day out. The chart follows both rules.

## [1.4.0] — 2026-12-20

Everything since 1.3.0 (16 September). The defining changes are wearables, the
patient's own record, and consent: workouts, Garmin and Oura sync, and phone
syncs of Apple Health and Health Connect arrive as source codes you can map and
trace to OMOP rows; a member can download, edit and withdraw permission over
their own record, with consent model v2, therapy-line self-report and a PDF/FHIR
export; and code mapping gets faster saves, LOINC axis variants and a better
Suggest. No migration is new since the last release to production (0405 shipped
with it); the Oura/WHOOP mapping seed migration (#3292) was reverted (#3320) and
those rows load at deploy instead (`ensure_wearable_mappings`, #3317), the nine for
sleep efficiency, total energy and temperature approved (#3323). A database that already
holds any of them as proposed keeps them proposed until a curator approves them.

This release also carries: one workout from several devices (#3313, #3314), phone
sleep efficiency, time awake and time in bed (#3309), Garmin sleep efficiency
(#3307), and the fix for the Garmin sync 500 after a successful sync (#3310,
#3311).

### Changed

- **Devices that name an activity differently are still one workout** (#3356) — a session counts as
  recorded twice when two devices' recordings overlap by at least half of the shorter one, whatever each
  called it (Whoop's Weightlifting and Oura's Strength Training). The workout takes the name of the
  recording with the most figures (distance, energy, average and max heart rate), the longest on a tie.

- **A workout recorded by several devices is one workout** (#3313) — sessions of the same
  activity from different sources that overlap by at least half of the shorter one are listed once. It
  names every device (`sources`; `source` and `source_label` stay the longest recording's), takes the longest
  recording's times, and keeps the superset of the figures: the highest distance, energy and max heart rate,
  and any average heart rate or title only one device had. Merged when listed; stored rows stay one per device.
  Two sessions of one device are never merged.

- **The Garmin backfill asks for at most 85 days, ending a minute ago** — a 90-day
  range ending the same second has failed on prod with a Cloudflare 502 from
  Garmin's own server (`origin_bad_gateway`) on every try. The endpoint still accepts
  `days` 1 to 90 and answers with the days really asked.

- **A refused Garmin backfill logs Garmin's reply** — `garmin_backfill_refused_reply`
  (status, content type, length, and a JSON error's field names with the short plain words under them, 12 fields at most, fields that name a credential hidden; never the raw body) beside `garmin_oauth_refused`, for backfill
  calls only; token and sign-in replies are still not logged. Garmin answers 502 to the
  backfill on prod and the status alone does not say why.

### Added

- **`POST /api/v1/garmin/backfill/` — a Garmin "full sync"** — asks Garmin to push the
  last 1 to 90 days (default 90) of each summary type this server reads (dailies,
  sleeps, HRV, pulse ox, respiration, body composition, blood pressure, user
  metrics, health snapshot; activities) to the Garmin webhook, according to what
  the patient allowed. Garmin only pushes new data after a connection is made, so
  this is how history arrives. The caller must be signed in as a patient and have a
  connected Garmin account; it stores nothing itself, the history comes through the
  same webhook and reader as new data, and a day sent twice is not counted twice.
  Garmin limits the history one account may ask for per minute (it answers 429 to ten
  90-day requests at once), so one background task per type is queued a minute apart
  (about ten minutes for everything), each retrying on Garmin's 429. Limited to 3 asks
  an hour. Tests: `tests/test_garmin_oauth.py` (what is sent to
  Garmin) and `GarminOAuthEndpointTest` (who may ask, and the answers).
- **`own_patient_person_id` on `GET /api/v1/user/` (security-relevant)** — the
  `person_id` of the identity's own active `PatientUser` link, whatever else it is
  (staff, org admin, doctor, analyst); null without a link, and nothing is ever
  created for the asking. It lets the PHRAME phone apps offer the patient
  experience (wearable code, summaries) to a provider's own record. `person_id`,
  `is_patient` and `patient_person_for` are unchanged (still null for providers), so
  routing and `PatientSelfScopePermission` treat providers as before; the field
  grants no access, and the endpoints it leads to authorise as they always did.
  Tests: `tests/test_own_patient_person_id.py`.
- **Patient-only sign-up for an organization** — `Organization.allows_patient_only_signup`
  (org settings: "Allow patient sign-up (own record only)") lists the org in
  `signup-directory` and lets anyone register through `patient-signup/` with ONLY the
  `patient` role, unlike the public-demo setting that makes every signup a doctor. Email
  verification is unchanged; the two settings are mutually exclusive.

### Changed

- **Local Other Chemotherapy class concept for CancerBot (#4459)** — migration 0428 mints `hkd:other-chemotherapy` "Other Chemotherapy" in `HK-Drug` at concept id `2100010000` (`source='HealthKey'`, non-standard, `Component Class`, `Drug` domain) so CancerBot's residual `other_chemotherapy` class can keep a concept in its therapy crosswalk. The mapping is crosswalk-only on CancerBot's ADR-A lane; no runtime matching behavior changes.

- **MRD is a per-line status, not a treatment outcome (CancerBot #6151)** — the base and disease-aware therapy-outcome catalogs (`treatment_catalog.OUTCOMES`, seeds 0221/0424, both `/therapy-outcomes/` APIs) no longer offer `MRD`; migration 0427 removes an existing catalog row. `first_line_mrd_status`, `second_line_mrd_status` and `later_mrd_status` (`negative`/`positive`/blank Unknown) are PatientRecord-first line answers authored through the shared form/native PATCH/therapy-line API and stored as `LOT-<n>-mrd-status` line observations under the no-match concept, never as LOINC 98847-0 (the overall `mrd_status` field keeps that mapping and is unaffected). Legacy `LOT-N-outcome`/PatientRecord MRD spellings are migrated to `negative` with outcome cleared by idempotent migration 0426 (conflicts kept and audited; reverse noop; backfill/audit commands included); unchanged legacy echoes read safely while new MRD outcome writes are refused. The refractory rule treats a non-empty MRD status only as line-received evidence, never by polarity, and legacy MRD outcomes remain Unknown. Relation to cancerbot#6096: `cb-v2` already carries the #5650 rule; this PR adds #6151 on top and does not touch the `dev` alignment (#3159) or #3191 later-slot pairing. Derivation 75.

- **Race "Other Race" accepts a free-text detail** (#3327) — selecting "Other Race" can now carry an optional "Please specify" value stored in the new `race_other_detail` columns on `PatientRecord` and `Person`; the category answer remains "Other Race" and its concept stays null. Changing the category away from "Other Race" clears the detail, and a newly changed non-empty detail beside another category is refused. `Person.race_source_value` is widened from 50 to 255 characters (migration 0419), and the shared form, native PATCH, legacy Person PATCH and import paths now reject over-long race values with a 400/import error instead of truncating or failing at the database. Existing category codes (`1`–`5`, `5.02`) and the uncoded answers are unchanged.

- **An unassessed CRAB/SLiM verdict reads "Insufficient information" in the patient report and tab** (#2908) — a NULL derived `meets_crab` / `meets_slim` is a verdict the record could not settle from the available evidence, not a patient's own "Unknown" answer. Yes and No are unchanged, an absent key still omits the report row, and other tri-state fields keep "Unknown"; derivation is unchanged.

- **Middle Eastern or North African (MENA) is a coded Race option** (#2718) — the Race picker now offers "Middle Eastern or North African" as standard OMOP Race concept `5.02` instead of leaving it uncoded. In OMOP's `concept_ancestor` `5.02` is a child of White (`5`), but the 2024 OMB standards make MENA a category of its own: PROMOP resolves, writes and reads race by its own concept/code and does not use `concept_ancestor` for race grouping, filtering or matching, so MENA is not rolled up under White. Existing category codes are unchanged; a follow-up tracks future race grouping/subgrouping (#3312).

- **Toxicity grade is read from grade rows only, and its clear reaches grades imported under another source key** (#3142) — `toxicity_grade` took the newest observation whose concept name contains `adverse event`, which the CTCAE grade finding's own name contains, so a generic adverse-event observation with a number could answer the field and hide a mapped grade as the newer row. The reader now names the grade by vocabulary and code (SNOMED 446401000124104) or by a name that says it is a grade (`toxicity grade`, or `adverse event` with `grade`), and the latest answer still wins. A clear written through the field's mapping hid only the rows of its own source key, so a refresh brought back a grade imported under another key; it now hides those grades from its own day back, for this field alone, while a grade dated after the clear still answers (and a later grade under the clear's own key, including the same day, stays). Derivation 57.

- **Questionnaire answers to the current-state Yes/No fields are ordered by submission in both directions** (#3030) — `mgus`, `smoldering_multiple_myeloma`, `waldenstrom_macroglobulinemia`, `al_amyloidosis`, `poems_syndrome` (the pinned `affirmative_only` recipes) write a fact for a Yes only. Before, an older response applied later (a retry, or a backfill out of submission order) won either way: an older No erased a newer Yes, and an older Yes came back after a newer No. A No or Unknown now keeps its own day and moment per person and field (new table `affirmative_answer_retraction`, migration 0404). A dated No withdraws only rows it is newer than. The answer witness reads both the withdrawal and any live fact under the recipe's concept, imported diagnoses included. Moments compare as instants. For these fields, a same-day fact or withdrawal that cannot be ordered (no time on one side) keeps the current value, and evidence at the answer's very instant holds back a Yes against a withdrawal and a No or an Unknown against a fact, so a replay of the same answer still applies (a No and an Unknown of the same instant are not told apart: #3189); lab answers keep the #3019 rule, under which the answer wins. A typed answer is dated when it is saved (a typed Yes's fact carries that time, also when it reuses its author's row of the day; a fact given only a day stays date-only), a typed No still withdraws every row of its author, and an Unknown is ordered like a No. **An unchanged shared-form save is no author's answer**: it neither writes nor withdraws a fact and does not make the field pending, whoever saves the form, so a clinician's save that leaves such a field alone no longer records a clinician Yes (the product owner's decision on #3030). An Unknown drops the write-time rule of a clear only when the record's current answer left its evidence. Known limit: that check asks whether such evidence exists, not whether this answer left it, so a Yes saved without a fact (its write failed, or it predates 32865) next to an older import of the same concept can still be cleared by an older Unknown applied late; storing every answer, Yes included, closes it (#3189). Without the self-report type concept (32865) a patient's Yes writes no fact, so an older No applied after a newer Yes is not held back there; a clear is still ordered by the No's withdrawal. An answer given as `1` or `"true"` is ordered as the Yes it is stored as. `bone_imaging_result`, `affirmative_only` since #3066, is not covered: its Yes is a procedure with its own carry-over and keeps #3176's behaviour (#3179). `igm_multiple_myeloma` has no concept and stays ordered only by an ordered backfill. There is no backfill: no record mapping in this repository writes these fields, and a No given before this release has no withdrawal record, so it is ordered only against facts.
- **A same-day duplicate lab result no longer writes a row under id 0** — the FHIR upload keeps a patient's new Measurements pending until one bulk insert. A second result of the same concept, day and source updated the pending row with `save()`, which inserted it under its placeholder id 0: an extra row for that patient, and on the next patient's duplicate an update of row 0 that moved it to them. The duplicate now updates the pending row in memory (the bundle's last value still wins, as before). promop.cancerbot.org held no id-0 row and no duplicate (person, concept, day, source) group on 2026-12-10; other databases can be checked with `Measurement.objects.filter(measurement_id=0)`. Such a row is an extra copy of another row of the same person, concept, day and source (its value may be stale, since a later upload updates only the real row), and it is not removed when its upload is deleted; delete it after checking that the copy exists.
- **An uploaded assessment Observation keeps its time of day** (#3167) — the FHIR upload's assessment path (ECOG, Karnofsky, clinical TNM stage group/T/N/M, sleep duration, smoking status, RECIST response) read only the date of `effectiveDateTime` / `effectivePeriod.start`, so every row sat at midnight and counted as earlier than a same-day questionnaire answer it followed (#3012). It now keeps the resource's moment, as the lab and Condition loops do: the day is the one the resource states, the moment its instant. A date alone, or a time the parser cannot read, is midnight of its day, as before. A malformed `effectivePeriod` (null or a string) skips that resource instead of failing the whole patient. De-duplication is unchanged (the first assessment of a concept, source and day in a bundle, and a row stored by an earlier upload, stand); rows already stored keep their midnight. Keeping the Measurement copy of an assessment and its Observation the same reading is tracked separately.
- **"Bone Imaging Normal" becomes "Bone Imaging Performed"** — `bone_imaging_result` asks whether bone imaging was performed, whatever it found, as the clinical owner decided in #3066 (CancerBot #5924). It maps to SNOMED 1343575007 "Imaging of skeletal system" (procedure) instead of LOINC 24646-7, a lesion code. A Yes is written as a ProcedureOccurrence under that concept; a No or Unknown writes nothing and withdraws the procedure an earlier Yes wrote. Derivation 50 reads the field as Yes from any performed procedure in the concept's hierarchy, so an imported bone scan, skeletal CT or DEXA fills it in; with no such procedure the field is unknown, and only the patient's answer can make it No. The answer's procedure carries its own source value (`patient-record:bone_imaging_result`), so a No withdraws only what a Yes wrote, never an imported procedure, and it is not listed in `prior_procedures`. A patient's pending No stays No even if a bone-imaging procedure is imported later, as every pending answer does today (ordering by date is #3030). The legacy fact applier (`apply_field_writes`) now refuses a field whose recipe targets a condition, drug exposure or procedure, instead of writing it as a Measurement, and `owned_writable_fields` no longer offers such a field to an editor that saves through it; the record-first paths (the native PATCH and the patient form) store these answers. A procedure is written only when the approved concept is inside the hierarchy derivation reads; any other approved concept keeps the answer on the record. The mapping-approval backfill (`project_field_to_omop`) skips the field, because a carried answer has no known author. Migration 0403 approves the mapping, keeps existing Yes answers as pending patient answers and clears every stored No to unknown (the old question's No never said that no imaging was done). Run `backfill_patient_records` after deploying. A carried Yes stays a pending answer, with no procedure behind it, until it is saved again.
- **A patient's bone-imaging Yes survives the day boundary** (#3184) — the review follow-ups of #3176. The reader no longer applies the future-date gate to the answer's own procedure row (`patient-record:bone_imaging_result`): a Yes is dated on the client's calendar day, which can be the server's tomorrow, and it states that imaging happened rather than scheduling it (derivation 52). A No withdraws that row whatever its author type or concept, so a patient's Yes followed by a clinician's No, or the reverse, no longer leaves a live procedure behind; an imported procedure is still never withdrawn. An unchanged echo of the field through the shared form is not a new answer: it writes no second procedure and adds no marker. An explicit Unknown no longer pins the field against a recorded procedure: the answer's own rows are withdrawn and derivation decides, while a No still stays pending, and migration 0405 releases the Unknown markers saved before this release (leaving the procedure rows alone, since an old marker cannot tell a real Unknown answer from one added without an answer), so a recorded procedure is no longer hidden behind them. A No or Unknown still withdraws the answer's procedure when the mapping can no longer write one (a rejected or moved concept): cleanup uses the answer's fixed key, not the mapping. Migration 0403's reverse now refuses once answers exist instead of silently no-opping, and a cleared No is written to `RecordRevision` where 0403 has not run yet (an instance that already applied it keeps no history for values it cleared: the reverse guard reaches it, the forward write does not).
- **Bone-only metastasis has its own concept and an OMOP recipe** — `bone_only_metastasis_status` is mapped to a local HealthKey concept, `hko:bone-only-metastasis` "Bone-only metastasis" (HK-Observation, Observation, Yes/No), as the clinical owner decided in #3068: LOINC LA4202-3 describes a recurrence only, and LOINC 44667-4 with the answer Bone says bone metastases are present, not that they are the only ones. Before, an edit stayed on the record only; now a written answer is stored as an Observation and read back, and an imported FHIR Observation coded with the local concept populates it. Bone metastases recorded any other way leave it unknown. Migration 0402 mints the concept and re-points the approved mapping; derivation 48 drops the 44667-4 reader. Run `backfill_patient_records` after deploying. An answer saved before this release is a pending edit with no OMOP fact; it is projected when the answer is changed (or re-submitted through a questionnaire) or when an operator runs `omop_core.project_field_to_omop` on the approved mapping. An answer that agreed with a value derived from 44667-4 is no longer pending and is cleared by the backfill like the derived value; `preview_rederivation` lists it among the `cleared` records.
- **Pregnancy and breastfeeding are two answers, and the combined answer is
  computed** — the Behavior tab asks "Pregnancy Status" (LOINC 82810-3) and
  "Breastfeeding Status" (LOINC 63895-7) as independent dropdowns, written as
  Observations whose answers are `value_as_concept_id` (Not pregnant
  42530854, Pregnant 45881770, Unknown 45877986; Currently breastfeeding
  36309502, Not currently breastfeeding 36308795). "No Pregnancy or Lactation
  Status" is no longer an authored field or a separate OMOP fact: it is
  computed from the two answers, `False` on a positive answer, `True` only
  when both are negative, and unknown when either is missing or Unknown.
  Missing answers never confirm that a patient is neither pregnant nor
  breastfeeding. "Negative Pregnancy Test Result" moves from LOINC 2106-3,
  which it shared with the free-text result, to SNOMED 250425007 / OMOP
  4094448 "Pregnancy test negative" (Observation). The free-text "Pregnancy
  Test Result" leaves the CancerBot configuration: its write mapping is
  retired, while its column, its LOINC 2106-3 derivation and every clinical
  fact stay. Migration 0401 seeds the answers and mappings, re-points only
  seed-shaped rows and unpins the combined answer; derivation 47 re-derives
  existing records. Run `backfill_patient_records` after deploying. The stored
  free-text value remains in the API and its OMOP facts but is no longer on the
  Behavior tab or the PDF report, and a host that still posts the retired
  combined answer must move to the two fields: the shared form refuses a
  changed value with a 400 (#3065).
- **History and the Labs views label a number with its verified unit, and `/min`
  reads bpm only for a heart rate** — the measurement and observation reads
  carry `stored_unit` (the unit `canonical_units.stored_unit` proves for
  `value_as_number`, `null` when none can be shown) and `concept_code`, so
  History no longer prints a converted value's source unit (10 g/L read as
  "10 g/dL") and a raw UCUM code reaches a reader only through
  `displayUnitLabel`. The seeds file breaths/min, steps/min and beats/min under
  the one `/min` code, so that code now reads `/min` unless the concept is a
  heart rate (LOINC 8867-4, 40443-4, phrame-wear-walk-hr) or the row carries the
  patient form's `{beats}/min`, which read bpm; an unresolved row takes its code
  from the source concept, as the PHR read model does. The write fields,
  including `unit_source_value`, are unchanged (#3140).
- **Field-mapping inventory keeps its proposed seed mappings current** — the
  generated artifact's `toxicity_grade` row now names SNOMED
  `446401000124104` / OMOP `763789` (the CTCAE grade finding, `value_kind`
  number), with its candidate and existing-code evidence. The artifact's
  approved `planned_therapies`, `disease_activity`, `tumor_grade` and
  `hepatitis_c_status` seed identities, value shapes and descriptors are brought
  in line with the fixture too. `manage.py export_field_mapping_inventory
  --check` validates every seed-provenance mapping, its candidate/evidence and
  descriptor projection against the curation fixture without a database, and CI
  runs it; approved review changes stay live state (#3141).
- **Plasma cell leukemia is derived from the diagnosis, not a marrow count** —
  `plasma_cell_leukemia` read LOINC 47082-2 (plasma cells/100 marrow cells), so
  any positive marrow count became leukemia. Its write mapping named an
  unsupported table, so it could not project a fact, but the field was still
  written directly on `PatientRecord` and typed answers existed. It is now
  `True` when a
  recorded diagnosis is PCL (remission, secondary and additional diagnoses
  included), `False` when another cancer is recorded and none is PCL, and
  unknown when no cancer is recorded. The field is computed and read-only;
  migration 0399 retires the mapping row and clears a pre-existing pending
  answer, whose pin would otherwise override the diagnosis. Derivation 44
  re-derives existing records: a positive 47082-2-only record moves `True` to
  `False`/unknown. British-spelled cancers now count for `disease` too, so
  preview `disease`, `disease_slug(s)` and `diagnosis_date` as well as the flag.
  `backfill_patient_records` does not run on deploy — run it after deploying
  (#2739).
- **Treatment-related toxicity grade names the CTCAE grade finding** — the
  field's mapping moves from SNOMED 246112005 "Severity" (OMOP 4077563, an
  attribute with no scale) to SNOMED 446401000124104 / OMOP 763789, "National
  Cancer Institute common terminology criteria for adverse event grade
  finding", an Observation and standard. Answers stay the numeric grades in
  `value_as_number` and keep their patient-reported type. Migration 0395
  re-points a proposed mapping only; an approved mapping keys its projected
  answers and clears to the old concept, so it is left for a curator who can
  review that transition, and no clinical fact is relabelled (#3104).
  Derivation 41 orders the mapping's exact-key answer against the CTCAE
  reader's newest row by date, so a newer imported grade is not overwritten
  by an older mapped one and a same-day edit wins. The highest historical
  versus current unresolved meaning is CancerBot #6126, not a change here.
- **“No answer yet.” follows the saved pre-existing-conditions answer** —
  unselecting the last recorded category before Save no longer claims the answer
  was cleared. The widget reports the draft as an unsaved change and keeps the
  saved answer named, including after a failed Save; the note returns only once a
  clear reaches the host (#3061).
- **Pre-existing conditions: one checklist and one Save** — the category list
  is a plain checklist, "No pre-existing conditions" is one exclusive answer
  saved in one action (`set_none`), and the technical buttons and messages are
  gone. Performance Status and Pregnancy or Breastfeeding are no longer
  categories (ECOG/Karnofsky and "Not Pregnant or Lactating" carry them), and
  migration 0388 moves existing answers (#2719).
- **Code Mapping, Wearables tab: a Source System column and dropdown** — the
  first column is Source System (HealthKit, Garmin, ...), sortable. Sorted by
  it, each section is one collapsed entry per system, opened to load that
  system's codes. A Source Systems dropdown beside "All" limits the tab to the
  systems ticked (`source_systems` on `GET /api/v1/code-mappings/`; a section
  ordered by `source_system` returns `system_groups`; the group endpoint takes
  `group_system`). The "Download all wearable mappings" buttons, the Download
  menu on the "All" line and the "auto-approved (Suggest)" checkbox are gone
  from that tab; the Concept to Code tab keeps the download.
- **Source-code upload answers on commit** — `POST
  /api/v1/patient-records/<id>/source-codes/` returns once its rows are
  committed. The codes' Seen counts and axis-variant flags are brought up to
  date afterwards, in batches of 500 codes: on a worker
  (`omop_core.source_code_upload_passes`) when `CELERY_BROKER_URL` is set,
  inline after commit otherwise. The response is unchanged; a count or flag
  can trail it by the queue's delay (#3149).

### Added

- **Minimal Response (MR) is an MM-only therapy outcome** (cancerbot-org/cancerbot#6284) — the therapy-outcome catalog gains `MR` ("Minimal Response (MR)") for Multiple Myeloma only, matching CancerBot #6150. Migration 0424 seeds the `TherapyOutcome` row linked to the MM disease row for installations that already ran 0221, placing it after PR and before MRD; the fallback catalog applies the same scope when no `TherapyOutcome` rows are loaded. The product and federated `/therapy-outcomes/` endpoints, the packaged therapy-line serializer and the shared form accept `MR` for an MM line (and scope the shared-form choices to the patient's disease) and continue to reject it for FL, CLL, MCL, BC, DLBCL and unknown diseases. MR counts as a conventional non-refractory response in the refractory-status calculation, as in CancerBot.
- **Race and Ethnicity offer a non-response answer** — the Race picker adds
  "Other Race" and "Prefer not to answer", and Ethnicity adds "Prefer not to
  answer". They are stored as source text with no OMOP concept (OMOP's
  "Other Race" and "Unknown" are retired), and "Prefer not to answer" stays
  distinct from a missing value (#2718).
- **`copy_reference_data` runs on a host without `patient_portal`, and can
  copy one part of the set** — `--only GROUP` / `--table LABEL` narrow a run to
  a foreign-key/m2m-closed selection (for example the therapy catalog), a
  filtered run leaves the field and code mappings out, `--prune` is refused
  there, tables whose app this host does not install are skipped and reported,
  and the run counts the concept links it cleared so a missing vocabulary load
  cannot read as a clean copy (#2716).
- **Interactive date validation follows the browser's calendar day** —
  PatientRecord and therapy-line writes include the browser's IANA timezone,
  including serializer validation, so a valid local "today" is not rejected
  around UTC midnight. Missing or invalid timezone hints use the configured
  server timezone.
- **Derived verdicts are not offered as direct writes** — fields that
  `refresh_patient_record`/`recompute_patient_record_fields` own
  (`measurable_disease_imwg`, `measurable_disease_iwcll`, `metastatic_status`,
  `renal_adequacy_status`, `no_other_active_malignancies`,
  `no_active_infection_status`, `patient_age`) are now reported as computed with
  the facts that drive them, on both the legacy and shared descriptors. A caller
  could previously PATCH one of these verdicts, only for the next save to
  overwrite it, and the dialog could not explain which inputs mattered.
- **Complex eligibility subforms edit their source facts, not their verdict** —
  the SLiM, CRAB, MIPI/MIPI-c and High-Risk-MCL rows stay computed and
  non-authorable, but their inputs are now ordinary editable fields in the same
  recursive dialog instead of being disabled by the row's compatibility gate.
  Descriptors report `compatibility_scope: "result"` so a host can keep the
  result read-only without freezing its sources. Editing a CRAB or SLiM input
  re-derives that verdict in the same request from the record's canonical
  values (`derive_meets_crab`, `derive_meets_slim`), keeping the existing
  thresholds and the involved-chain burden guard; unknown inputs stay unknown
  instead of asserting "not met". The CRAB renal alternative (serum creatinine
  > 2 mg/dL when no clearance is recorded) is now applied on both the direct-edit
  and OMOP paths. Full SLiM/MIPI-parity with Trial Details (MRI lesions, MIPI
  result ownership) remains a documented clinical decision (#5482).

- **A deployment's own patient invitation email** — `PATIENT_INVITATION_EMAIL`,
  set in a deployment's settings module, names a function
  `(invitation, accept_url) -> (subject, body)` that writes the invitation
  email, for both the first send and "Send the invitation again". A deployment
  whose members are not PROMOP's patients can then use its own name and
  wording instead of "your health record on PROMOP". Empty (the default):
  PROMOP's email, unchanged.
- **Email through Twilio SendGrid** — set `SENDGRID_API_KEY` (a key with Mail
  Send permission) and promop sends through SendGrid's SMTP relay instead of
  Mailgun; `SENDGRID_SMTP_HOST` names the relay, `smtp.eu.sendgrid.net` for an
  EU-resident account (default `smtp.sendgrid.net`). SMTP, not SendGrid's HTTP
  API, because the API refuses a part whose type has parameters, such as a
  calendar invite's `text/calendar; method=REQUEST`. Open, click and
  subscription tracking are off on every message (`promop.mail`, SendGrid's
  `X-SMTPAPI` header), so links (password resets, invitations) go to the app,
  not through SendGrid's redirect, and SendGrid adds no unsubscribe footer of
  its own. Values are stripped of surrounding whitespace (a key pasted into a
  secret with its newline). Mailgun is unchanged and is used when only its
  variables are set; `EMAIL_BACKEND` still overrides both.
- **Wearables: link an Oura account** — the Oura Ring section of the Wearables
  tab gains Connect Oura, Sync now and Disconnect. A patient approves this
  site's Oura app once on Oura's own page (OAuth2, PKCE) and the site reads
  their steps, active minutes and energy, sleep, HRV, resting heart rate,
  breathing rate, blood oxygen and VO2 max from Oura's API: the last 90 days
  at first, then from a few days before the last sync, right after connecting
  and when the tab opens with a sync older than 12 hours. The days go through
  the same rules and `Oura` source codes as the export upload, and a later day
  from either replaces the same day from the other. Needs `OURA_CLIENT_ID`,
  `OURA_CLIENT_SECRET` and `GARMIN_TOKEN_KEY` on the web service and an Oura app
  registered with the redirect URL `<APP_BASE_URL>/api/v1/oura/oauth/callback/`;
  Oura caps an unapproved app at ten users. Nothing syncs while the tab is
  closed (#2900). See
  [wearable-omop-mapping.md](docs/wearable-omop-mapping.md#oura-account-by-oauth).
- **Wearables: upload an Oura Ring export** — an "Oura Ring" section on the
  Wearables tab, directly below Garmin, takes the data export Oura's Membership
  Hub sends (the zip, or any of its CSV files). Steps, active minutes and
  energy, sleep duration, HRV (RMSSD), resting heart rate, breathing rate,
  blood oxygen and VO2 max become ordinary source codes under a new `Oura`
  vocabulary, seeded as *proposed* mappings, so the readings are provisional
  until a curator approves them. Its uploads list collapsed in the section. The
  file layout is Oura's documented API V2 one and has not been checked against
  a real export (#2889). See
  [wearable-omop-mapping.md](docs/wearable-omop-mapping.md#oura-ring-export).
- **PHR therapy: whether a line's response had been assessed** —
  `GET /api/v1/phr/therapy/` returns `response_assessed` beside each line's
  other detail: false when the patient said their response had not been
  assessed yet, true when they gave one (its type is the line's `outcome` when
  known), absent otherwise or on a line from the record. A patient app can now
  show "not assessed yet" instead of a blank response (#2894).

- **Wearables: each 30-day value links to its OMOP rows and charts its history** —
  every 30-day aggregate on the Wearables tab has a chart icon to its right that
  opens a popup chart of the metric's daily values over time, with the 30 days
  the aggregate covers shaded and accepted and provisional days told apart. For
  staff and org admins a second icon opens the OMOP tab at the concept group the
  rows are in (a list in the popup when they are in several). New
  `GET /api/v1/patient-records/<id>/wearable-metric/?field=`; the chart is for
  anyone who may read the record, the groups only for those who see the OMOP tab
  (#2887).
- **Wearables: each device's uploads sit in its own section, collapsed** — the
  Wearables tab's one "Upload History" block is gone. Garmin's uploads are an
  "Uploads (N)" row at the bottom of the Garmin section, Apple Health's and
  Android's at the bottom of the Phone health app section, each closed until
  opened and each upload still opening to its samples and deleting as before.
  An upload with no section on the page stays reachable in a closed block of
  its own (#2861).
- **OMOP tab: measurements and observations by concept; a wearable code opens to its readings** —
  the OMOP tab lists Measurements and Observations right after Person, one
  collapsed entry per concept (name, code, vocabulary, rows, latest and
  earliest moment), rows at concept 0 under an Unresolved heading by source
  value, and a purple watch on a group of a wearable's rows. Opening a concept
  reads its rows, newest first, a page at a time
  (`GET /api/v1/patient-records/<id>/omop-rows/`); every table section folds.
  On the Source Codes tab an arrow under **every** source code (wearable or
  not, in the Wearables, Unmapped, Proposed and Approved sections; measurement,
  observation, condition, drug and procedure codes) opens the rows stored for
  it, closed until asked (`GET /api/v1/patient-records/<id>/source-code-rows/`).
  Wearable rows store only a date, and are shown as such (#2863). See
  [wearable-omop-mapping.md](docs/wearable-omop-mapping.md#reading-the-rows-back).

- **A closed account's partner token no longer opens a new account** — a
  Firebase or PHR-host token stays valid after the account it opened is
  closed, and the next request carrying it used to provision a new, empty
  account. The deletion log now keeps a keyed digest of the closed sign-in,
  and a partner sign-in whose account was closed within
  `ACCOUNT_CLOSED_BLOCK_SECONDS` (a day by default, `0` for off) gets a 401
  "This account was closed." (#2851). See
  [member erasure](docs/member_erasure_architecture.md#a-closed-accounts-partner-token).

- **Erasures survive a backup restore** — `manage.py export_erasures` writes
  the deletion log (the audit trail's signed `ERASE` rows) as JSON lines to
  keep outside the database, and `manage.py replay_erasures <file>` erases
  again, after a restore, whoever the export says was erased and the
  restored database does not know about: accounts are closed again,
  withdrawals are put back and their records erased. Every line must carry
  this deployment's signature or nothing is replayed; a row made after the
  entry (a reused id) is never touched; a second run does nothing (#2852).
  See [member erasure](docs/member_erasure_architecture.md#after-a-restore-from-a-backup).

- **Wearables: readings come in as source codes, provisional or accepted by
  their mapping** — a device import (Garmin, Apple Health, a phone's sync)
  now files each row under the device's own code (`steps` under `Garmin`)
  and records it in the patient's source-code inventory, so a wearable code
  is resolved exactly as a hospital's is (#2835). An approved mapping gives
  accepted rows; a proposed one gives provisional rows while
  `PROVISIONAL_DATA_ENABLED` is on; with neither the reading is stored
  unresolved and waits, where it used to be dropped. Approving the mapping
  accepts its rows and rejecting it reverts them, through the same re-point
  as any other code. A wearable device's curated proposal qualifies with no
  ranker's score, at the confidence floor. The Source Codes tab opens with a
  Wearables section saying what each device code's rows are, and each 30-day
  metric on the Wearables tab is marked Accepted or Provisional. Migration
  0371 re-files the wearable rows already stored.

- **Patients: a record whose patient also works here is marked, and the
  Patient role links to the record** — a patient whose sign-in account also
  holds another role (a staff account, or an org admin, doctor or analyst
  grant) now shows "Staff", "Also org admin", "Also doctor" or "Also analyst"
  under the name on the Patients list. Staff see every such role; an org
  admin sees the roles granted at the organizations they administer by a
  direct grant; nobody else is told, a record whose demographics are
  withheld is never marked, and the grant every sign-up at a public demo
  organization receives is not counted. On My Profile the Patient role links to the
  account's own record, and on an organization's Access Grants a patient
  grant links to its record when the reader can open it (it is shown as
  "Patient" there, no longer as a Doctor/Analyst choice with a Premium box
  the server refuses). The new fields are
  on `/api/v1/` only (#2838).
- **Garmin Connect sync: the Personal API key is saved for next time** — the
  sync by key used the key once and kept it nowhere, so a patient pasted it
  for every sync. A key Garmin has accepted is now saved, encrypted under
  `GARMIN_TOKEN_KEY`, and the next sync needs no key in the field. "Save this
  key for next time" starts ticked and can be unticked for a one-off sync;
  "Remove saved key" deletes it. Nothing returns the key, only the account
  that saved it can sync with it, it is removed when Garmin says it is no
  longer valid, and it is erased with the record. A deployment without
  `GARMIN_TOKEN_KEY` saves nothing. Syncing still happens only when the
  patient presses Sync (#2834).
- **Wearables: sync Apple Health and Health Connect from a phone app, with
  no extra server** — PRomop now answers the paths the Open Wearables mobile
  SDK calls (`/api/v1/sdk/users/{id}/sync`, `/api/v1/token/refresh` and the
  rest), so an app built on that SDK is pointed at a PRomop deployment and
  syncs straight into the patient's record (#2810). The patient makes a
  one-time code under "Phone health app" on the Wearables tab and types it
  into the app. The SDK's raw records become one value per metric per day by
  the `export.zip` parser's rule, each record counted once. Between a sync
  and an upload for the same day, the larger figure stands for a summed
  metric and the sync's for an averaged one. HealthKit works as installed;
  Android (Health Connect or Samsung Health) is written once its mappings are
  approved. `OPEN_WEARABLES_SYNC_ENABLED=false` switches it off.
- **OMOP writes: resolve the code and upsert in one call** —
  `POST /api/v1/{measurements,observations,conditions,drug-exposures,procedures}/upsert_if_mapped/`
  takes the bulk write's rows without a concept, resolves each row's source
  code as `code-mappings/lookup/` does, and writes the rows that have an
  approved mapping (#2813). A code with none is queued for curators and its
  rows are left out; the response lists them. One round trip where a producer
  made two.

- **Wearables: connect a Garmin account by OAuth** — where a deployment has a
  Garmin Connect Developer Program app (`GARMIN_CLIENT_ID`,
  `GARMIN_CLIENT_SECRET`, `GARMIN_WEBHOOK_SECRET`, `GARMIN_TOKEN_KEY`), the Wearables tab gains
  "Garmin account": the patient approves access once on Garmin's page and
  Garmin then pushes their daily summaries, sleep, HRV, pulse ox, respiration
  and VO2 max to `POST /api/v1/garmin/webhooks/<secret>/`, written through the
  same writer and replace-the-day rule as the key-based sync (#2802). Tokens
  are stored encrypted under a key of their own and used only to tell Garmin
  about a disconnect.

- **Wearables: sync from Garmin Connect with the patient's own Personal API
  key** — the Wearables tab gains "Sync from Garmin Connect": paste a Garmin
  Connect Personal API key, pick 7, 30 or 90 days, and the daily steps,
  distance, active minutes, calories, resting heart rate, respiration, SpO2,
  overnight HRV, sleep and VO2 max are written as the `.fit` upload writes them
  (`POST /api/v1/patient-records/sync-garmin/`, #2794). The key is used for that
  one request and stored nowhere. A day's total from the API replaces the rows
  earlier Garmin uploads wrote for that day, so steps and sleep are not counted
  twice. The panel shows only to a patient on their own record. Adds
  `garmin-connect-personal-api-python`.

- **Wearable upload history records the rows each upload wrote** — deleting an
  upload now removes the rows that upload wrote and no others (a row another
  upload had already stored used to go too), in one transaction with one
  re-derivation instead of one per row; history from before is still matched
  by value. The history row is saved with the rows, so an upload whose history
  cannot be saved writes nothing (#2794).

- **Patient invitations never accepted are deleted after a retention period**
  — `PATIENT_INVITATION_RETENTION_DAYS` (0, the default, keeps them) and
  `purge_unaccepted_invitations` (run daily; `--days`, `--dry-run`): an
  invitation last sent more than N days ago and expired or cancelled goes, and
  what it did to a person who never made an account is undone: the address it
  put there is removed, or the one it replaced restored; an address the record
  already held stays, and so does the person (#2786). Invitations record when
  they were last sent and whether they set the address (migration
  `patient_portal` 0031); each run writes an audit event.

- **The member's record export includes their permissions and contact
  choices** — the PDF gains a "Permissions and contact choices" section (the
  answers now, the documents accepted, every answer with who recorded it), and
  the FHIR file one R4 `Consent` per answer and acceptance, with the legacy
  `PatientConsent` flags (the HealthKit data-sharing switch) too, so a full
  access request is answered. The staff export is unchanged (#2784).

- **A consent purpose that requires another** (`requires`, migration
  `patient_portal` 0030) — it cannot be granted while the purpose it requires
  is not, and is withdrawn with it (a `system` event, in the history and the
  ledger) when that grant ends: withdrawing "My record" switches off the
  permissions that depend on it. See
  [Consent v2](docs/consent-v2.md#a-purpose-that-requires-another) (#2782).

- **`INVITE_TTL_DAYS`** — how long a patient invitation link lasts, in days
  (default 7, as before; 1 to 90, anything else stops startup), from the
  environment. The invitation's expiry and the email's "This link expires in
  N days" follow it; org (staff) invitations keep 7 days (#2780).

- **Facts about the patient for questionnaires** — with PROlog 0.7.0 a
  questionnaire may declare facts and show a question only when one holds;
  promop supplies them (`PROLOG_FACTS_PROVIDER`,
  `patient_portal.prolog_facts`) when a signed-in patient starts a response.
  The first is `latest_therapy_line_response`: whether the response of their
  latest line of therapy had been assessed, from the new
  `TherapyLineDetail.response_assessed` (migration `omop_oncology` 0012),
  which a record mapping writes from the patient's answer. A check-in can then
  ask about that response again. See
  [PROlog surveys](docs/prolog-surveys.md#what-v070-added).

- **Nothing is added to a record while its permission is withdrawn** —
  `consent.record_permitted(person)` is false while a member's latest answer
  to an `erases_record_on_withdrawal` purpose is anything but a grant (they
  withdrew it, or said no and never agreed), until they give it.
  Meanwhile PROlog account questionnaires refuse to start, record mappings
  write nothing, the member's own record patches (other than their name), PHR
  writes, patient sync and wearable uploads are refused with 403 (an auto-save
  that changes nothing is not); deletes and
  the consent endpoints stay open. See `docs/member_erasure_architecture.md`.

- **Withdrawing the permission a record depends on deletes the health
  answers** — a consent purpose marked `erases_record_on_withdrawal` (consent
  file or admin) deletes, when withdrawn, the member's questionnaire responses,
  every clinical row, journal entries and documents, and rebuilds the record
  from what is left; the account, membership, sign-up facts and permission
  history stay. Any answer that ends the grant does it, not only "withdrawn";
  a back-dated or migrated answer does not, and a token that may only read
  cannot make one (`MemberWritePermission` on the member's consent endpoints).
  Closing an account now also deletes the provenance of what it deleted.
  Each erasure, and each account closed, writes its own audit-trail entry
  (`method` `ERASE`) naming the person and who asked, with no content, from
  any caller; uploaded documents' stored files are deleted once it commits. See
  `docs/member_erasure_architecture.md`.

- **Questionnaire answers can write the patient's own record** — a deployment
  supplies record mappings (`PROLOG_RECORD_MAPPING_DIRS`, JSON, one per survey
  and its reviewed versions) naming which answers fill which `PatientRecord`
  fields and which describe lines of therapy. When a response to a mapped
  version is submitted, promop applies it as the patient: record fields through
  the save path of `PATCH /api/v1/patient-records/me/` (now
  `apply_patient_record_patch`), lines through `author_therapy_line`, every row
  typed patient self-report (32865), the lines asserted by `questionnaire`. A
  mapping writes only what an answer gives and never clears a field; applying
  again writes the same values. `manage.py apply_record_mappings --check`
  checks the mappings against their survey versions, and `--survey`/`--response`
  apply them to responses submitted earlier. It runs once, when a response
  becomes submitted, on a worker when Celery has a broker; a line the writer
  refuses is left out without losing the rest; a line from the EHR or a
  clinician is never overwritten; a response through an invitation link writes
  nothing; and a broken mapping file fails the system check
  `patient_portal.E007`. Off by default: with no mapping
  directories, answers stay in the survey tables. See
  [Survey record mapping](docs/survey-record-mapping_architecture.md).
- **How the cancer is managed, how it is today, and where care happens** —
  three `PatientRecord` fields (migration `omop_core` 0359, with the provisional
  table): `disease_management` (watch and wait, receiving treatment, monitored,
  maintenance, …), `disease_status` (in remission, stable, relapsed or
  progressed, …) and `care_setting`. Written directly to the record until
  concepts are curated, editable in the General tab with patient-facing
  choices, and writable by survey record mappings.
- **Record mappings name a line as "next" or "latest", and keep what the patient
  said about it** — a later questionnaire can add the next line after the
  person's last, or update their latest (an end date, a return). The new
  `TherapyLineDetail` (one per line, migration `omop_oncology` 0011) keeps each
  line date's precision and the answers with no OMOP row yet (still receiving,
  clinical trial, maintenance, expected end), and the responses that wrote the
  line, so applying a response again never adds a line.
  `GET /api/v1/phr/therapy/` returns them with each line (`precision`,
  `came_back`, `ongoing`, `clinical_trial`, `maintenance`, `expected_end`).
- **A therapy line can be written as patient self-report** —
  `author_therapy_line(..., type_concept_id=32865)` types the line's Episode,
  drug exposures and observations with it; the default stays EHR (32817).

- **Sign-up records country, year of birth and the sign-up declarations** —
  `POST /api/v1/patient-invitations/accept/` takes the form's `country`
  (ISO alpha-2 from the deployment's pilot list), `year_of_birth` (written
  year-only, never a month that was not given) and `consent` (the `sign_up`
  stage declarations and every document, each at the version shown),
  recorded through consent v2 in the same transaction as the account; a
  missing or declined declaration is a 400 and republished wording a 409,
  and nothing of a refused sign-up survives. A year that cannot reach the
  country's minimum age is refused; the age check is otherwise the
  declaration. Whether the declarations are required is the record's
  organisation's call (`Organization.requires_signup_declarations`, off by
  default, migration 0343), so the hospital record claim on the same
  instance is unchanged. The minimum age is per country
  (`PHR_SIGNUP_MINIMUM_AGES`, default 18) and the country list is
  `PHR_SIGNUP_COUNTRIES`. The public
  `GET /api/v1/phr/signup/policy/` serves the form the countries, ages,
  declarations and documents with their current versions. The FLF pilot's
  draft texts are in `patient_portal/data/consent/flf-pilot.json`. Also
  fixes acceptance never granting the member the `patient` role at the
  record's organisation, committing a half-made account on a refusal, and
  two requests racing on one token both being accepted. See [Sign-up through an invitation](docs/phr-signup.md).
  (#2596)
- **The PHR record PDF renders Cyrillic, Greek and extended Latin names** —
  the export is set in DejaVu Sans, bundled under `patient_portal/api/phr/fonts/`
  and embedded in each PDF, instead of reportlab's built-in Helvetica, whose
  glyphs stop at Western Latin. A member's name, drug or facility in
  Russian, Greek, Polish or Vietnamese reads as written; CJK remains a
  documented gap. See [PHR record export](docs/phr-record-export.md). (#2308)
- **A member can download their own record from the PHR API** —
  `GET /api/v1/phr/record/export/?format=fhir` is the signed FHIR R4 bundle
  the person-id export serves, resolved through the member's own link so no
  id is needed, and `?format=pdf` is the same record as a PDF, one page per
  section (about, diagnoses, lines of therapy, check-ins, medications,
  procedures, labs), built from the section builders the app's screens read.
  `?lang=` is accepted as on `consent/`; the PDF's text is English for now.
  Every export writes a `record_view` audit row carrying `detail.export`, and
  the integrity headers of both FHIR exports are now readable cross-origin
  (#1603). Adds `reportlab`. See [PHR record export](docs/phr-record-export.md).
  (#2308)
- **Consent model v2** — purposes (permissions, contact preferences,
  declarations) and legal documents are data with versioned texts per
  language, loaded by `load_consent_texts` or edited in the admin, so legal
  rewording is a new version and not a code change. Every answer is an
  append-only `ConsentEvent` carrying the version seen; withdrawal keeps the
  grant in the history. A `ConsentLedgerEntry` store with no link to the
  account holds the email address and permission history and outlives
  deletion. `/api/v1/phr/consent/` serves sign-up, settings and "confirm the
  new Terms"; `has_consent(person, key)` and `persons_granting(key)` are the
  enforcement points, with a per-country gate, though nothing enforces
  through them yet. See [consent model v2](docs/consent-v2.md).
- **Versioned clinical source-input SDK on dev** — opt-in, per-field approved
  source writes for laboratory ULN ratios, explicit swallowing answers and SCT
  dates append corrections/clear tombstones and verify refreshed readback.
  Three nullable projections add no medical defaults or mapping approvals.
  Existing INR/seconds and native SCT behavior remain distinct; see
  [the contract](docs/cb_clinical_inputs_architecture.md) and
  [rollout gates](docs/cb_clinical_inputs_plan.md).
- **A curator can walk the source codes again after loading patients** — the
  Concept to Code tab's Source-code coverage heading now carries the walk
  panel: when the last walk began, how many patients have source codes first
  seen since, and a button (approval rights) that records a rebuild request
  for the worker. While a walk is queued or running the panel shows its
  progress. (#2050)
- **The walk reports how much LOINC axis evidence the data holds** — a rebuild
  counts, over the codes it walks, how many have each axis settled and from
  what, how many carry only a hint, and how many have patients that disagree
  on it. The panel shows the table, so whether anything beyond units ever
  settles an axis is visible at a glance. (#2051)
- **The patient can confirm that the recorded treatment history is complete** —
  the Treatment tab now carries "This is my complete treatment history". Until it
  is ticked, the number of recorded lines is a lower bound ("at least N"); the
  projection exposes `therapy_history_complete` as null, and only an explicit
  confirmation makes it true. Confirming is a statement about the list, not a
  clinical fact: withdrawing it returns the record to the lower bound, and a
  patient copy carries the confirmation with the record. The write goes through
  the packaged endpoint, so an embedding host applies its own write gate and
  per-person authorization (#1924).
- **An ETL can write a patient's lines of therapy** — `POST
  /api/v1/therapy-lines/bulk_upsert/` takes one person's lines as the source
  states them (number, dates, ongoing, regimen label, outcome) and writes them
  through the canonical line writer in one all-or-nothing request, deriving the
  record once. Patients imported through the OMOP row endpoints had no lines,
  because none of those endpoints writes an `Episode`, and the per-line editor
  POST refuses the `system/etl.write` credential. Regimen labels resolve to a
  concept only through the curated regimen table or an exact HemOnc name;
  anything else keeps the label as the line's name and is queued as a regimen
  mapping gap, so an abbreviation such as "R" is never guessed (#1969).

- **An ETL can write a patient's lines of therapy** — `POST
  /api/v1/therapy-lines/bulk_upsert/` takes one person's lines as the source
  states them (number, dates, ongoing, regimen label, outcome) and writes them
  through the canonical line writer in one all-or-nothing request, deriving the
  record once. Patients imported through the OMOP row endpoints had no lines,
  because none of those endpoints writes an `Episode`, and the per-line editor
  POST refuses the `system/etl.write` credential. Regimen labels resolve to a
  concept only through the curated regimen table or an exact HemOnc name;
  anything else keeps the label as the line's name and is queued as a regimen
  mapping gap, so an abbreviation such as "R" is never guessed (#1969).

- **A recorded line no longer has to name its drugs, and a wrong line can be
  withdrawn** — the therapy editor offers "I don't know which drugs were given",
  which records that the line happened with an unknown composition instead of
  refusing to save. That is a deliberate choice, not an empty form: a payload
  with no drugs, no regimen and no such statement is still rejected. Separately,
  each line has a Remove action that retracts the claim it happened; the line
  leaves the history and its imported drug exposures are kept, which is a
  different action from ticking "drugs unknown" on an existing line, where the
  line stays and only its composition is cleared. The write payload carries
  `composition_unknown` and `DELETE /v1/therapy-lines/<id>/` performs the
  retraction (#1924).

- **The patient-info widget ships with the therapy editor** — `npm run
  build:widget` produces the self-contained bundle a host on another React
  version mounts, and that bundle now includes the treatment editor, so a
  federated patient can author and correct lines instead of reading a
  read-only history. The build entry exposes `mount`/`unmount` with
  `{apiBase, token, readOnly}`, hands the base to the clinical transport and
  hides tabs whose endpoints only the standalone product provides. The
  treatment tab withholds its authoring controls when the host mounts
  read-only, instead of offering a write the server will refuse. Structured
  `lines_of_therapy` moved into `omop_core.api` so a host can project the same
  per-line payload the standalone record uses (#1924).

- **The therapy editor's endpoints ship in the package** — `omop_core.api`
  serves the five calls the patient widget makes (`therapy-lines`,
  `therapy-outcomes`, `therapy-regimens` list and detail, `concepts/search`)
  from the installed wheel, so an embedding host can run the editor instead of
  only deriving from data it cannot author. Host policy stays out: permissions,
  the per-person write check and the `PatientRecord` payload shape are seams a
  host overrides. The in-place API now imports the same serializers, queries and
  viewset, so the two surfaces cannot drift. Requires the `api` extra
  (`djangorestframework`) (#1924).

- **Download a patient record as PDF or FHIR** — the patient record view has a
  Download button beside the patient's name and number, for every role that can
  open the record (patients included; it used to be patient-only and FHIR-only).
  *PDF report* prints the tabs in order under their own labels, holding only
  fields with a value, plus therapy lines, supportive therapy, genomic findings
  and, for a patient's own copy, allergies and immunizations. It is generated in
  the browser from the loaded record, so it reflects unsaved edits and needs no
  new endpoint or dependency. Its layout is extracted from the tab components
  (`node scripts/tab-layout.mjs`), and a test fails when the generated layout is
  stale or misses a field the tabs render. *FHIR R4 bundle* now saves the signed
  export byte for byte, keeping its digest and signature valid (#1961).

- **Concept mapping priority** — on Code Mapping → Concept to Code, curators
  rank concepts by dragging rows, typing a priority (1 is first; clear it to
  unrank) or the up/down buttons. Ranked concepts come first on every page and
  under every filter; a page-size selector (50/100/250/500) and *Ranked only*
  bring concepts from later pages within reach. `POST
  /api/v1/concept-to-code/priority/` moves one concept and renumbers the list.
  Code-to-concept Suggest keeps a ranked concept that lexical search matched but
  cut, marks ranked candidates for the ranker as a tie-breaker between equally
  good matches, and notes when the winner is ranked. `copy_reference_data`
  carries the ranking by concept key (#1914).

- **Edit Mapping from Concept to Code, with example patients' Source
  Metadata** — every source code listed under a concept opens the Edit Mapping
  dialog (a code with no mapping row opens as a New Mapping), with the concept
  offered as the destination when the code has none. The dialog lists up to
  three patients whose source inventory carries the exact source system and
  code, and shows the chosen patient's Source Metadata
  (`GET /api/v1/concept-to-code/source-examples/`, administrators only, limited
  to patients the curator can open, read-only). After a Suggest run with a
  ranker, suggestions without a confidence score are hidden; unranked runs and
  the Existing mappings and Find source codes lists are unchanged (#1915, #1911).

### Changed

- **`protein_expressions` is a multi-answer record field (#2574)** — the seeded
  curation row projected the comma-joined marker set into one
  `Observation.value_as_string` (60 characters), so a realistic selection could
  not be projected, and the federated editor treated the field as a scalar. The
  row is removed (migration 0346 deletes it only while it is the untouched
  system-generated projection, so a curator's row survives, and relabels
  stored answers from the pre-v32 form — `CD5: positive` → `CD5 +ve`, the
  kappa/lambda spellings — without freezing the field), the descriptor
  reports `multiple: true` with the curated options, list and comma-string
  writes are normalised and validated against those options, and imported
  markers are mapped to the picker's labels (`CD5: positive` → `CD5 +ve`) for
  every curated marker. `DERIVATION_VERSION` 32. A value the picker does not
  know stays visible and removable instead of blocking an edit.
- **A patient's own record edits are recorded as patient self-report** — a
  `PatientRecord` PATCH by the patient (`/patient-info/me/`) or their verified
  representative projects its OMOP facts with type 32865 (Patient self-report)
  instead of the recipe's type, which for curated mappings defaults to EHR.
  The patient's own facts also get a `PATIENT_SELF` provenance row, as PHR
  entries do. Same-day matching keeps the two apart in both directions: a
  patient's answer sits beside a clinical fact recorded the same day instead of
  overwriting it and taking over its type and provenance, and a later clinician,
  staff or service edit that day writes its own fact rather than the patient's.
  Their types are otherwise unchanged. Without concept 32865 loaded, the recipe
  type stands (#1959).
- **Wearables: one Garmin section** — the linked Garmin account and the sync
  by Personal API key sat apart on the Wearables tab, with the phone app's
  panel between them and nothing to say how they differ. They are now one
  "Garmin" section: "Automatic updates" (connect the account once and Garmin
  sends each new day by itself, from the day you connect) and under it "Sync
  past days" (up to 90 past days, read when you ask, with a key that is not
  stored). The phone health app follows the section (#2832).
- **PROlog 0.8.0** (from 0.7.0) — `PROLOG_STATS_MIN_COUNT` (RUN-24): small
  numbers are not shown in PROlog's survey report and admin; promop reads
  `PROLOG_STATS_MIN_COUNT` from the environment (0 shows every count; a value
  that is not a whole number of 0 or more stops startup). No migrations, no
  dependency changes. See
  [PROlog surveys](docs/prolog-surveys.md#what-v080-added).
- **PROlog 0.7.0** (from 0.6.0) — facts about the participant, supplied by
  the host (DEF-14, RUN-23), and `prolog_surveys` migration `0004` (the
  response's facts). See [PROlog surveys](docs/prolog-surveys.md#what-v070-added).
- **PROlog 0.6.0** (from 0.5.0) — `participation.repeatable`: a repeatable
  instrument (a regular check-in) starts a new response after a finished one,
  saying when the last was completed, instead of showing it as completed. No
  migrations, no dependency changes, no promop code changes. See
  [PROlog surveys](docs/prolog-surveys.md#what-v060-added).
- **PROlog 0.5.0** (from 0.4.8) — survey definitions gain partial dates
  (`config.precision`: a month and year, or the year alone, stored as
  `YYYY-MM` or `YYYY`), answers given instead of a date on a date question
  ("not sure", "still receiving", stored as `{"option": k}`), and `any`
  groups in `visible_if` (an OR inside its AND). 0.4.9 is included: a section
  may decline its interstitial and keep its description on its first
  question. No migrations, no dependency changes, no promop code changes;
  existing definitions behave as before. See
  [PROlog surveys](docs/prolog-surveys.md#what-v050-added).
- **The code-mapping full read takes HealthTree's export shape** —
  `GET /api/v1/code-mappings/?sort=updated_at` pages in `(updated_at, id)`
  order behind an opaque `cursor` that is signed and bound to its query, so
  a row re-saved and committed mid-read comes round again in the same run and a token
  replayed against another `updated_since` or filter is a 400. `limit`
  (1 to 1000) replaces `page_size`, `include_total=true` asks for
  `X-Total-Count` on a cursor read, and `updated_since` is an RFC 3339
  instant whose offset is required: a bare date or a naive datetime is a
  400, not a guess at UTC. The two-day-old `ordering=id&after=` cursor is
  gone; nothing used it. See [Code Mapping API](docs/code-mapping-api.md). (#2513)
- **One instruction file for every coding agent** — `AGENTS.md` now holds the
  whole rulebook (the former `CLAUDE.md` content and the former `AGENTS.md`
  conventions), and `CLAUDE.md` is `@AGENTS.md` plus a short Claude Code
  section, so Claude Code, Codex and the rest read the same file. Personal
  additions go in the gitignored `CLAUDE.local.md`. (#2236)
- **The deployed commit sits under the PRomop logo** — in tiny type, with
  the full SHA as a tooltip, so a report from staging names its build. It
  comes from the new public `GET /api/v1/version/`, which answers with
  Render's `RENDER_GIT_COMMIT` (or a checkout's `HEAD`) only when it is a Git
  commit (#2016).

- **LOINC axes read the record units first, and lead with the variants** —
  a code whose records all arrive in mass-concentration units showed every
  axis as "Not settled" when its stored metadata carried only a reference-range
  unit; record units now settle Property (when they agree) and Scale (whenever
  records carry units) ahead of the metadata's one sample. When the units
  imply several axis sets, the LOINC axes panel leads with the variants, their
  units and destinations, and folds the shared axes under them. The SNOMED
  evidence section is hidden on any LOINC axis evidence, not only a settled
  lab property (`snomed-attributes` answers `applies: false` with
  `loinc_evidence`) (#2014).

- **Suggest fills in a LOINC for each axis variant** — a source code whose
  units imply several LOINC axis sets no longer needs one Suggest click and
  one pick per variant. In Edit Mapping, Suggest also posts to
  `code-mappings/<id>/axis-variants/suggest/`, which suggests a standard LOINC
  for every variant without a destination under that variant's axes and
  stores it as proposed; the LOINC axes panel then shows each with Approve.
  The Concept to Code preview does the same for each flagged candidate and
  lists the variants, with their units and destinations, under the code, where
  an approver can approve them. The SNOMED evidence section is hidden when
  the source's evidence says it is a lab value, since its destination is a
  LOINC (`snomed-attributes` answers `applies: false` with `lab_signal`)
  (#2012).

- **The concept's source-code dialog opens on Suggested source codes** — and
  has two views instead of three: the Find source codes list is gone, since
  Suggest reaches the same rows with the ranker's evidence attached. Existing
  mappings is grouped by status: approved first and folded, then the proposals
  open for review, then rejected, folded, each group fetched and paged on its
  own (`status=` on the detail endpoint, with `status_counts` for the headers).
  Propose selected is gone too; Approve selected proposes a vocabulary-only
  candidate from its preview and approves it in the same click (#2010).

- **A patient's own record edits are recorded as patient self-report** — a
  `PatientRecord` PATCH by the patient (`/patient-info/me/`) or their verified
  representative projects its OMOP facts with type 32865 (Patient self-report)
  instead of the recipe's type, which for curated mappings defaults to EHR.
  The patient's own facts also get a `PATIENT_SELF` provenance row, as PHR
  entries do. Same-day matching keeps the two apart in both directions: a
  patient's answer sits beside a clinical fact recorded the same day instead of
  overwriting it and taking over its type and provenance, and a later clinician,
  staff or service edit that day writes its own fact rather than the patient's.
  Their types are otherwise unchanged. Without concept 32865 loaded, the recipe
  type stands (#1959).

- **Mapping saves return immediately** — approving or re-pointing a code
  mapping (Concept to Code, Code to Concept, group approve, CSV upload) writes the mapping
  and returns; the stored clinical rows move to the new concept in a background
  job (`omop_core.repoint_mapping_rows`, Celery when `CELERY_BROKER_URL` is set,
  inline after commit otherwise). The destinations still to move are kept in
  `deferred_repoint_concept_ids`, so a lost or duplicate task loses nothing. The
  save response's `repoint` is now `{"queued": true, "from_concept_ids": [...]}`
  rather than row counts. The approval-time unit-mismatch confirmation (`409
  unit_mismatch_confirmation_required`, `confirm_unit_mismatch`) is removed:
  values are normalized when clinical rows are loaded from codes. A failed job
  is retried three times; `manage.py run_queued_repoints <id>…|--all` moves
  whatever is still queued. A CSV upload queues one job per approved mapping
  (#1952).

- **Clearer source-code curation evidence** — Edit Mapping now keeps Source
  Code Value beside Source Description, only loads publisher terminology for
  catalogs actually present, makes hospital/organization attribution explicit,
  omits redundant coding counts, explains value types outside the three extract
  categories, and labels grouped section totals and same-description record
  counts explicitly (#1691).

### Fixed

- **The History tab reads a measurement the way the Labs screens do (#2612)** —
  the Lab Results and Observations tables printed the stored decimal verbatim
  (`96.71500`; a JS float could reach the same cell as `96.71499999999999`).
  Both now use one `labValueText` — two decimals, and a nonzero result that
  two decimals would erase (the free-light-chain ratio `0.004`) keeps up to the
  five places a fact column stores — and the Labs card and results list use the
  same function, so a value cannot read differently on two screens. A blank
  decimal (`""` from a null `DecimalField`) is absent, not `0`; a group holding
  a qualitative answer stays a table instead of being charted as zero; and the
  trend chart drops blank values and prints its Y-axis ticks without binary
  noise.
- **Latitude and longitude stop rendering as empty boxes (#2616)** — a record
  without a point showed two empty number inputs, which read as a broken
  control; the postal-code lookup fills city and region, not the point. A
  record with a point still shows both (read-only when the caller may not
  edit, and kept mounted while a correction is typed), a record without one
  says "Not recorded." with an explicit **Add coordinates** action for a
  caller who may write both sides (the pair opens focused on the first input
  and can be cancelled), a non-owner reading a record whose patient suppresses
  demographics says "Withheld or not recorded.", and a host mounted through
  the federation adapter (`showCoordinates={false}`) gets neither — the states
  never read the same.
- **The patient report asks a boolean the way the form does (#2640)** — the
  downloadable record printed every boolean as "Yes"/"No", even where the form
  offers reviewed wording ("HIV Positive" / "No HIV", #2608). The download now
  reads the descriptor's `answer_labels` for each row, so the paper copy asks
  the same question as the screen; a boolean without reviewed wording keeps
  Yes/No.
- **The native tab and the report carry every reviewed boolean pair (#3112)** —
  the plain writable descriptor attached `answer_labels` only to the three
  negated viral-status columns, so pregnancy, lactation, concomitant medication
  and plasma cell leukemia printed Yes/No on every surface that reads it alone
  (the native tab and the downloadable report) while the shared form used the
  reviewed words. Every pair in `BOOLEAN_ANSWERS` now travels with its own
  canonical column; a negated view still carries none, because its value is the
  canonical answer, inverted.
- **A direct SLiM-input save reads the scan's evidence (#2885)** — a PATCH of
  `clonal_plasma_cells`, `kappa_flc`, `lambda_flc` or `kappa_lambda_ratio` wrote
  PatientRecord and derived both SLiM criteria from the record's own columns, so
  it could pair two chains from different draws into a light-chain positive, or
  lose an older qualifying marrow that the record's newest-result column no
  longer held. The save now re-reads the refresh's own per-criterion evidence
  once, after projection and under the record lock: the same snapshot and slim
  scan the full derivation uses (`_slim_components_from_snapshot`), not a
  hand-written query. Only what is still pending after projection overrides a
  criterion; a confirmed projection is evidence the scan already holds. An edit
  that names no SLiM input takes no OMOP read at all, and an in-memory
  `recompute_patient_record_fields` caller still derives from the record. The
  scan itself now reads every live marrow result an approved mapping carries in
  either OMOP table when the routed Measurements do not establish Sixty, on the
  refresh and the save alike, so an older qualifying result counts and a deleted
  row stays unknown; there is no fallback to the stored column. A pending value
  the next refresh would confirm by value (at the column's precision) is not an
  override either. Observation-backed chains are never paired by an edit. An
  autosave echo of an unchanged SLiM value is not an edit, so it neither becomes
  pending nor projects a new fact. Both contracts (native PATCH and
  `X-Patient-Form: 1`) share the wrapper. The narrow read measured 6 snapshot
  queries + 1 routing lookup (2 when approved lab mappings exist) and one
  in-memory scan (plus one slim-mapping lookup when no Measurement establishes
  Sixty or a chain value is missing; ~5.9 s on a 157 k-measurement patient;
  ~1.9 s at 39 k), against 32 queries for the full refresh. `DERIVATION_VERSION` 37, because a PATCH never advanced the version and a v36
  direct save can hold the wrong verdict. The bump makes every record below 37
  stale, and the backfill has no SLiM cohort filter: a normal authorized run
  re-derives the whole instance (optionally `--organization`). Compare
  `meets_slim` with `preview_rederivation --field meets_slim` first to see which
  records change, then plan the full run at the usual cost.
- **A SLiM criterion with no evidence reads unknown, on the scan and on refresh
  (#2876)** — the OMOP scan started from `False`, so a plasma-cell result below
  60 % with no same-event free-light-chain pair read "not met", while an edit of
  the same inputs answered unknown. Each criterion is now assessed separately
  and three-valued, and one shared rule combines them. A refresh also merges
  per criterion: a pending edit replaces only its own criterion and the other
  keeps the scan's answer, so mixed-draw chains no longer make a pending marrow
  value read `True`, and a pending chain no longer loses an older qualifying
  marrow. A single pending chain is never paired with another draw's
  counterpart, so it leaves the light criterion unknown instead of asserting a
  ratio from two draws. Records move `False` → `None` where neither criterion is
  positive and one was never assessed; the patient report prints Unknown for
  that state instead of dropping the row. A direct edit's answer stays
  provisional until the next refresh settles it (#2885). `DERIVATION_VERSION`
  35; compare `meets_slim` per patient with
  `preview_rederivation --field meets_slim` and re-derive with
  `backfill_patient_records`.
- **The patient report prints an explicit Unknown for the tri-state answers
  (#2830)** — the report dropped a field whose value formatted to `null`, so a
  stored `NULL` (the third state of a tri-state answer: "no known answer",
  whether the patient picked Unknown or never answered — migration 0347 keeps
  both as `NULL`) read exactly like a question that was never asked. Every
  tri-state answer the tabs render now prints "Unknown": the pulmonary, bone
  imaging and pregnancy test-done answers and the six myeloma-related
  disorders (`mgus`, `smoldering_multiple_myeloma`,
  `waldenstrom_macroglobulinemia`, `igm_multiple_myeloma`, `al_amyloidosis`,
  `poems_syndrome`). Every other empty field is still omitted, and the
  medication answer is deliberately left out because no tab collects it (its
  legacy column default would otherwise print as a patient answer). A backend
  test keeps the report's list equal to the descriptor's `tri_state` set minus
  that one field.
- **A pending verdict input decides the verdict on refresh (#2732)** —
  `refresh_patient_record` derives `meets_slim` from OMOP and then restores
  pending edits, but the restored SLiM inputs never reached the final
  recompute, so a patient who edited clonal plasma cells (or a light chain)
  saw the stale OMOP verdict until they edited something else. The refresh now
  re-derives `meets_slim` from the record's final inputs whenever a SLiM input
  survives the refresh as pending, exactly as a direct edit does.
  `DERIVATION_VERSION` 34; re-derive stale records with
  `backfill_patient_records` (the cohort is records whose `user_edited_fields`
  names a SLiM input), comparing `meets_slim` with `preview_rederivation`
  first.
- **A `bulk_update` batch releases the keys it changes before writing any
  group (#2709)** — the endpoint applies one `UPDATE` per patched column set,
  so a key transfer between two rows (clear on one, set on another) failed with
  409 whenever the destination group happened to run first. The rows are
  locked and validated as before; the keys the batch changes are then cleared
  in the same transaction before the groups are written, so the transfer no
  longer depends on row or group order. Only a row that holds a key is
  released, so stamping unkeyed rows writes each row once.
- **The eligibility benchmark reads stage and the receptors the way their
  extractors do, and the coded labs by their effective code (#2708)** — the number subqueries matched
  `concept_code OR source_value`, so a row whose LOINC concept names a
  different analyte was read through its source value (a creatinine concept
  with an AST source value reported AST); they now use the effective-code
  precedence of the paired labs, and creatinine clearance, AST and ALT take
  their accepted codes from `resolve_lab_code_fields()`. `stage` follows
  `_get_staging_data`: R-ISS before ISS, Measurement before Observation,
  concept-coded rows before source-only ones, the first row with a usable
  answer (not empty, not a boolean RECIST result), no entered-in-error or
  provisional rows, and the reviewed stage label. HER2, ER and PR follow
  `_first_by_code`: concept code only, the newest real row, its answer concept
  before its string before its source value. The benchmark times the two reads
  and does not compare values; the fields it still reads differently (age,
  disease, performance scores, lab row selection and display-name labs,
  cleared history, the stage's uncoded fallbacks and source units,
  record-level overrides) are listed in the command's
  docstring and stay in #2708.
- **A row-level write cannot take another row's `source_record_key`, and the
  key field no longer trims (#2484)** — `PATCH /api/v1/measurements/<pk>/` and
  the observation equivalent skipped DRF's uniqueness validator so the keyed
  upsert could match by key, but the row-level path answered a 500 when it hit
  the `(person, source_record_key)` index. The index violation is now
  translated to 409, so a move onto another row's key answers 409 rather than
  500, including when a concurrent write takes the key first. The key field is
  declared with `trim_whitespace=False`, so a padded key is refused instead of
  being trimmed into a valid one that silently targets an existing row; the
  bulk ingest shares the field, so a padded key there now fails the batch with
  400 rather than being trimmed.
- **A keyed row no longer hides an unkeyed copy of the same reading (#2483)** —
  attribution narrowing could keep only the keyed row for a content key, so the
  keyed fallback saw no unkeyed candidate and the replay inserted a duplicate.
  The fallback now reads the unkeyed candidates captured before the narrowing,
  and still counts their distinct attributions to decide ambiguity.
- **The eligibility benchmark reads lab pairs with the derivation's range gate
  (#2475)** — `benchmark_trial_eligibility` converted a paired lab value but
  never applied the canonical column's range, so a negative or
  out-of-column value came back as a number while the derivation treats it as
  no evidence. The five paired fields (hemoglobin, creatinine, albumin, serum
  calcium, total bilirubin) now apply the same `*_canonical_in_range` predicate
  after conversion, and their measurement query names a row the way
  `_measurement_code` names the coded representation: a LOINC-shaped concept
  code wins over the source value, so a molar 59260-0 row carrying a 718-7
  source value is no longer read as g/dL hemoglobin. The paired fields and the
  ANC/platelet counts take their accepted codes from
  `resolve_lab_code_fields()`, the curation tables the derivation itself reads,
  so a curator-approved alias is not dropped for a hardcoded list; WBC keeps
  its single code because its derivation path converts only `6690-2`. The
  display-name and legacy-name read paths, the number/text builders and the
  person-scoped resolution remain approximations and are tracked in #2708.
  Read-only command: `PatientRecord` and `DERIVATION_VERSION` are unchanged.
- **A zero unit concept is not a unit on the lab-results summary (#2481)** —
  the summary SQL joined `concept` on `unit_concept_id` unconditionally, so a
  result whose `unit_concept_id` is OMOP's concept 0 ("No matching concept")
  printed that placeholder as its unit ("13.2 No matching concept"), and a
  configured canonical unit could not convert against it. The join now skips
  concept 0, so a result with no reported unit text shows no unit on the
  summary and the same conversion warning as the values and measurement-detail
  endpoints, which already read such a row as unitless.
- **Acronym fields carry their reviewed labels in the shared form (#2652)** —
  `capitalize()` only upper-cases the first character, so the shared-form
  descriptor served to CB and Trial Details (`X-Patient-Form: 1`) read "Sct
  eligibility", "Transformed to dlbcl", "Pd l1 assay", "Hba1c percent", "Flipi
  score", "Esr", "Pt seconds", "No hiv status", "Genomics brca1" and about
  sixty more. Those rows now carry the reviewed spelling (SCT, DLBCL, PD-L1,
  eGFR, HbA1c, FLIPI, GELF, HR, HRD, TNBC, BTK, BCL-2, ESR1, POD24, TP53,
  ANC/ALC/AMC/RBC, AST/ALT, BNP, CEA, PSA, INR, PT/aPTT and their ULN ratios,
  MRD, HER2, ECOG, BMI, VO2), the gene and cytogenetic notation the genomics
  rows need (`Genomics BRCA1`, `Genomics t(4;14)`, `Genomics del(17p)`), or the
  native tab's expanded wording ("Triple negative status", "Prothrombin
  time"), plus the lab units the tabs show. Contract tests now fail when a
  served label keeps the fallback spelling for the acronym tokens the
  descriptor serves today and for any symbol carrying a digit, and require
  every `genomics_*` row and every negated row to be reviewed. A reviewed unit
  fills only entries that never project: a label table must not decide a
  written fact's `unit_source_value`.
- **SCT and DLBCL transformation dates carry reviewed labels (#2601)** — both
  dates and their precision companions were missing from `FORM_LABELS`, so the
  descriptor fell back to the verbose name through `capitalize()` and served
  "Sct date", "Sct date precision", "Dlbcl transformation date" and "Dlbcl
  transformation date precision". The reviewed spelling is now pinned by a
  descriptor test.
- **The clinician-validation block is staff-only on every descriptor (#2604)** —
  `validated`, `validated_by`, `validation_date` and
  `suppress_demographics_for_others` are dropped from a nonstaff caller's PATCH,
  but only the shared-form descriptor said so; the native editor reads the plain
  (person-scoped) one and kept offering boxes whose saves vanished. Both
  descriptors now answer for the caller, including the `envelope=1` shape.
- **`meets_crab` has one rule on refresh and on edit (#2480, #2482, #2485)** —
  without an explicit 89599-5 result, a full refresh now derives CRAB with
  `derive_meets_crab` from the record's canonical hemoglobin, calcium,
  clearance, creatinine and bone-lesion fields, as an edit already did, instead
  of reading its own fixed LOINCs. An approved calcium alias or a coded EHR
  clearance sets CRAB on refresh; an old clearance no longer counts forever,
  and a 0 mL/min clearance is a placeholder, not renal failure; eGFR no longer
  stands in for clearance (the SME rule, CancerBot #3593, names only CrCl and
  creatinine); only a recognised `bone_lesions` answer (Yes, Present, a count)
  is a lesion, so "Unknown" or other text is unknown;
  a fully negative work-up stores `False`. Creatinine is still read only when
  no clearance is recorded (#2521), and an edit still overwrites a stated
  89599-5 verdict (#2520). `DERIVATION_VERSION` 31.
- **SI serum creatinine is stored in mg/dL (#2438)** — a 2160-0 or 38483-4
  result in umol/L was stored as that many mg/dL, so a normal 80 umol/L read as
  renal failure in CRAB, renal adequacy and matching. Derivation now converts it
  in the same newest-result pass as hemoglobin and calcium, keeps the reported
  pair for eGFR, and leaves the field unknown when the newest unit cannot be
  read. `DERIVATION_VERSION` 30.

- **Invented and mis-identified standard codes retired from the demo
  generators, fixtures and seeds** — an audit of every LOINC, SNOMED and
  RxNorm code the myeloma, follicular-lymphoma and breast-cancer generators,
  `concept_fixtures` and the bulk importer emit, against the loaded LOINC
  release and Athena, found 24 spellings in no release (`24646-7` "bone
  lesions", `47082-2` "plasma cell leukemia", `32730-5` urine M-spike,
  `11286-7` drinks per week, `77243-3` annual income, `21908-9-riss`, ...),
  five of them with Concept rows minted under `vocabulary_id='LOINC'`, and
  a dozen real codes used for something else (`89599-5` "Meets CRAB" is a
  Toxoplasma culture, `57905-2` "myeloma type" a stool haemoglobin test,
  pomalidomide coded as clonidine, vincristine as a yeast). Each is now the
  real code, the field's approved mapping, or a HealthKey `HK-Observation`
  concept where no vocabulary says the thing (bone lesions, CRAB, R-ISS
  stage, IMWG measurable disease, refractory drug classes, prior lines,
  consent capability, the FL transformation flag). Migration `0385` mints those,
  recodes stored rows (a row under a mis-identified real code moves only
  when it has the generator's shape), repoints the mapping rows and deletes
  the invented concepts. `concept_fixtures` seeds real LOINC codes under
  their Athena ids instead of promop's `90010xx`. The bulk importer and the
  generators share one HealthKey FHIR code system,
  `https://healthkey.ai/fhir/CodeSystem/hk-observation`.

- **Computed rows offer the pencil only when a source is editable (#2244)** —
  a computed value whose dependency chain bottoms out in fields the record does
  not own (No Active Infection → `active_infection_status` → OMOP condition
  facts, and the same for No Other Active Malignancies) now renders read-only
  with the reason instead of opening a dialog with no control. The shared
  editor walks `inputs` and alias `canonical` through a cycle guard; genuinely
  editable chains and the cycle explanation are unchanged.
- **Author-sensitive medication context and partial DOB (#2129)** — mapping
  approval no longer projects pending medication attributes without reliable
  per-attribute authorship or duplicates patient self-report as EHR. Pending
  answers remain visible in PatientRecord/PHR. Read-only shared DOB displays
  only the known year/month instead of placeholder date components.
- **Native DOB pair validation (#2129)** — normalize date and precision inside
  the existing cross-field validator, keeping PatientRecord, Person and the
  PATCH response consistent on both legacy and v1 routes. Promoting a partial
  DOB to a full date requires explicit day precision.
- **cb-v2 backmerge data contracts (#2129)** — retain raw OMOP measurement
  numbers, units and reference ranges during import and mapping repoints;
  canonical units remain an additive read model, preserving retry identity and
  avoiding lossy/overflowing write-time conversion. Preserve maintenance through
  editor serialization (including omission by older clients), keep late-line
  progression dates per line, and honor partial DOB precision in both native
  and shared profile writers. Patient filters retain literal diagnoses and
  support categories; family-history/risk categories do not assert patient
  cancer. PHR names require source-vocabulary evidence rather than guessing from
  a bare code. Seen-count existence, totals and rebuilds agree on OID aliases
  and truncated source-code keys. No existing clinical data is rewritten.

- **Wearables: file upload, upload history and delete only on your own
  record** — the three act on the signed-in person's own record, but the tab
  showed them on every record: an account that is a patient and also staff,
  an org admin or a doctor could upload a `.fit` on somebody else's page, be
  told it was uploaded there, and have the rows land on their own record,
  beside their own upload history under that patient's name. The controls
  now show only on your own record, and the server refuses an upload that
  names another record (#2819).

- **Wearables: the Garmin panels show on your own record in the provider
  console** — an account that is a patient and also staff, an org admin or a
  doctor never gets patient mode, so "Sync from Garmin Connect" and "Garmin
  account" were hidden on its own record although the server allowed both.
  They now show wherever the page is the signed-in person's own record, and
  the return from Garmin's consent page lands on that record (#2816).

- **A reset request's response time no longer says whether the account
  exists** — only an existing account waited for the mail provider, so the
  time to answer told an address with an account from one without. The email
  is now handed to a Celery worker (`patient_portal.send_password_reset`,
  given only the account's id) when there is a broker, which retries a failing
  mail provider; when the broker cannot take it, or there is none, it is sent
  inline, and the request never fails over it.

- **Password-reset emails name the app the account belongs to** — like the
  verification email, a reset email names the installation's org and signs off
  as it, and its link goes to the installation's `/reset-password` page where
  that app has one (`FAMILY_AUTH_RESET_APPS`; otherwise PROMOP's page, as
  before). Staff, and grants that run the org, expired or at an inactive org,
  keep PROMOP's links. A reset the account holder asked for no longer says an
  administrator started it.
- **A reset request was refused after a few unrelated anonymous requests** —
  the reset limit (5 a minute) had no scope of its own, so it inherited DRF's
  `anon` history and counted every anonymous request from the address against
  5: on a shared network the first reset could get 429. Asking for a link and
  completing a reset now each have their own limit (`password_reset`,
  `password_reset_confirm`), and both count a signed-in caller too: the views
  take no authentication, as an anonymous rate limit skips anyone signed in.
- **A member who had answered a questionnaire could not close their
  account** — `DELETE /api/v1/patient-records/me/` failed with a server error,
  because a survey response protects its participant. Closing an account now
  takes the admin delete's path (`patient_portal.erasure.close_account`), which
  removes the responses first.

- **A lookup's Seen bump is provisional** — `code-mappings/lookup/` asks once
  per code per batch, not once per record, so its sighting now adds one only
  while the instance holds no per-patient source-code rows for the code, and
  sets the count from the rows once they exist; per-record callers such as
  FHIR sync still add one. Each per-patient upload sets the Seen count of the
  codes it wrote or removed from their rows. (#2123)
- **Seen counts come from this instance's patients** — a rebuild walk now
  starts by setting every mapped code's Seen count, in one statement, from the
  per-patient source-code rows, per vocabulary and code, instead of leaving
  the hospital-code extract's number, which counted every coding of an
  observation and so showed one figure for the order-system and result-system
  codes of a test. A code with no patient rows here keeps its count; a later
  seed, inventory or snapshot load does not raise the count of a code that
  has patient rows here. (#2121)
- **One migration leaf again** — #2073 (`0313_widen_axis_key`) and #2072
  (`0313_add_b_symptom_fields`, `0314_b_symptom_mappings`) both branched from
  0312, leaving `dev` with two leaves, every PR's backend check red and the
  deploys of `140e3601` and `10cf269f` failed in Test. Merge migration
  `0315_merge_20261028_0615` joins them. (#2080)
- **A refresh whose worker was killed is picked up without a deploy** — the
  stale-heartbeat sweep ran at worker boot and twice in the next three minutes,
  then never again. Cloud Run shuts the old instance down after the new worker
  is up, so a walk killed that way went stale after the last recheck and stayed
  `running` until the next deploy; the redelivered message found a row that was
  not `queued` and skipped it. A live worker now sweeps every five minutes, so
  a stranded request is requeued and resumed within about one stale interval.
  (#2048)
- **Unit counts come from the instance's own patients** — migration 0307 asks
  the worker to rewrite every code's stored unit evidence from the source codes
  on its loaded patients and the stored measurements, then refresh its axis
  variants, through the same durable request as the variant walk. The seeded
  label-level counts (#2041) are replaced, a variant the evidence no longer
  shows is deleted unless a curator decided it, and a later seed or inventory
  load leaves patient-derived evidence alone. `manage.py refresh_axis_variants
  --rebuild-evidence` does the same by hand. (#2043)
- **Unit counts in the axis variants table are the code's own** — the
  hospital code seed took each unit's count from the inventory CSV, whose unit
  rows are a label-level join repeated for every code with the label, so every
  albumin code of a hospital showed the same `g/dL 10, % 1`. The seed build now
  takes the per-code count, patients and values from the v2 extract and leaves
  out a unit the CSV knows only for the label, so nothing reads it as the
  code's evidence. Instances seeded before this need the seed rebuilt and
  reloaded. (#2041)
- **A variant's suggestion candidates say how to use them** — the blue
  candidates area names the variant it is for ("Suggestion candidates for the
  % variant"), every row has a **Use** button (the winner's reads **Use
  winner**), the variant's current destination is marked, and the confirmation
  appears with the variants. The variant row's search button reads **Search
  destination**, so it is not mistaken for applying the suggestion. (#2036)
- **The "Axes shared by every variant" fold is gone** — on every instance
  measured it settled nothing but Scale, which each variant row shows, and no
  curator had ever entered a shared axis; the six-axis table stays for a code
  with one axis set. Saved entries still reach Suggest. (#2037)
- **Concept to Code Suggest moves on instead of repeating declined codes** — a
  run used to retrieve the same best-`limit` sources every time, so when the
  ranker declined all of them ("25 without a confidence score hidden") the next
  click found nothing new. Declines are now remembered per concept and skipped
  by later runs and by the estimate, which says how many are skipped; "Retry
  declined" searches them again. The Suggest button sits on the same line as
  the ranker and the limit, and the run summary says the hidden codes were
  declined and that the next run moves on. (#2034)
- **A `%` variant is no longer suggested the mass-concentration LOINC** — a
  unit that fits several LOINC properties (`%`, `U/L`, `IU/L`, `{ratio}`) now
  settles the property to that set instead of none, so albumin in `%` keeps
  the fraction codes and excludes 1751-7 the way the `mmol/L` variant already
  did. The sets come from the properties of the LOINC codes that list the unit
  among their example units; `mIU/L`, `mIU/mL` and `g/g` turned out to name one
  property each and now settle it; on a loaded instance the sets are read from
  the LOINC table's example units, so a new release is followed. Units with the
  same set (`U/L`, `IU/L`) are one variant. Suggesting a variant reads the axis
  values its units imply now, not the ones stored before this change, and a
  variant stored under the older per-unit key is re-keyed, keeping its
  destination. The dialog shows a set as "any of …". (#2029)
- **A running Suggest no longer locks the Concept to Code list** — opening a
  source code to edit it, approving a variant in place, folding a group and
  paging wait only for a write in progress; the search's own controls and the
  batch selection still wait for the run. An edit saved while the run streams
  is kept when the next poll replaces the run's candidates. (#2028)
- **The Edit Mapping dialog says it is loading the LOINC axes** — the section
  is on screen as soon as the dialog opens, with a status line that names how
  many axis values the queue flagged, instead of appearing without warning once
  the unit evidence has been scanned. (#2030)
- **A deploy mid-walk no longer costs the axis variant refresh six hours** —
  the request row now carries a `progress_at` heartbeat written after every
  batch. A `running` request with no heartbeat for 15 minutes lost its worker
  to the deploy that replaced the pool, and the next worker boot requeues it
  and resumes at its `done` offset instead of waiting for the six-hour task
  limit and starting over. (#2023)
- **The commit stamp is filled in on HealthTree GCP** — the Cloud Run image
  now carries `GIT_COMMIT`, passed by the deploy workflow as a build argument,
  so `/api/v1/version/` and the line under the logo show the deployed commit
  there as well as on Render. (#2024)

- **The bulk LOINC axis variant backfill no longer runs inside `migrate`** —
  migrations 0300 and 0301 walked every multi-unit code during the release
  step. On the HealthTree GCP instance, which holds the data with the most such
  codes, the walk outlived the Cloud Run migrate job's one-hour task limit on
  every attempt, so no deploy reached traffic between 21 and 24 October. Both
  migrations are now no-ops and migration 0303 records an `axis_variant_refresh`
  request that the Celery worker performs (`omop_core.refresh_axis_variants`,
  six-hour limit, progress on the row). A worker publishes queued requests when
  it starts, so a rolling deploy cannot lose one, and `manage.py
  refresh_axis_variants --queue` records a request by hand. (#2021)

- **A known line of therapy is no longer lost when its drugs are unknown** —
  the canonical writer now records that a line happened, independently of the
  exposures that describe it. A line named without a drug list (a mapped
  regimen, or a patient-reported line whose drugs were never recorded) counts
  as one prior line instead of reading as "no prior therapy", and reports an
  unknown composition rather than an empty one: the per-line payload now says
  `composition_known: false`. A header row that no writer asserted is still
  ignored, so a partial import cannot invent treatment. Retracting a line
  entered in error withdraws it without deleting imported exposures, and saving
  the line again restores it; clearing composition keeps the line with unknown
  drugs (#1924).

- **Editing a line of therapy no longer rewrites unrelated administrations** —
  every drug exposure now belongs to one line and is addressed by its own id,
  with its own dates, instead of being re-identified by patient, drug name and
  date. Correcting a drug or its dates updates only the exposure the line owns;
  exposures shared with another line or imported from an EHR are copied before
  an edit and never retracted. Saving the form again, or editing only the
  outcome, keeps the existing ids and individual administration periods, and a
  line's dates no longer overwrite them. Repeated administrations of the same
  drug are preserved, an ambiguous legacy name is refused instead of guessed,
  and a future-dated administration is refused because the history records
  treatment received rather than planned. The write is one transaction with a
  bounded retry on lock contention, so a concurrent bulk edit cannot leave a
  partially written line; ARTEMIS materialization uses the same boundary
  (#1926).

### Added

- **Source evidence in Edit Mapping** — the dialog now shows the hospital
  organization (or explicit unattributed state), source record/patient counts,
  raw units, supplied per-unit percentiles, and source reference-range evidence.
  Source retirement and its OMOP concept id are compact inline annotations;
  manual UMLS lookup is left to Suggest. Hospital-code imports retain the v2
  evidence and use its deduplicated label count so sibling Epic codings on the
  same observations do not inflate grouped Seen (#1688).

- **Epic/Cerner hospital-code inventory backfill** — an idempotent management
  command unions the deletion-cleaned HealthTree Parquet inventory with
  supplement-only keys from the earlier CSV, preserves exact vendor tenant
  systems, and attaches raw per-code unit evidence to approval warnings. This
  populates the data-driven Epic and Cerner Code Mapping tabs without treating
  ingestion-channel labels as hospital organizations (#1683).

- **Asynchronous Athena setup and refresh** — deployment preparation now queues
  durable Athena work instead of downloading and scanning the vocabulary in
  Render pre-deploy. New instances and changed Drive artifacts load on the
  dedicated Celery `athena` queue with deduplicated queued/running state,
  observable success/failure receipts, retryable failures, and a task/visibility
  window sized for the full initial release (#1674).

- **Athena freshness and scoped deploy deltas** — the Athena sync compares the
  selected artifact in the governed Google Drive folder with a durable local
  receipt. An unchanged Drive file exits before downloading the archive or
  touching vocabulary tables; a changed artifact is SHA-256 fingerprinted and
  passed through the existing insert-only loader under a database advisory lock
  and transaction. Only absent rows commit, failures roll back to the previous
  published release, and check/dry-run/apply modes record structured outcomes
  and per-table delta counts (#1652).

- **Code Mapping CSV upload** — mapping users can upload source-code
  inventories from the Code Mapping page with a source vocabulary and editable
  provenance (defaulting to their email). The atomic importer accepts `source
  code`, `source description`, and optional `seen count`, preserves existing
  curation decisions, reports row-level validation errors, and deduplicates
  identical artifacts so encounter counts cannot be applied twice (#1656).

- **LOINC loads itself from loinc.org** — `sync_loinc_release` checks
  `GET /api/v1/Loinc` for the published version and, when ours is older, streams
  the release archive and loads both tables from it: `LoincTable/Loinc.csv` into
  `LoincCodeClass` (including the `property` and `scale_type` that migration
  0249 added and no load had ever filled), and `AccessoryFiles/PartFile/Part.csv`
  into `LoincClass` — LOINC models CLASS as a Part, which is why the archive has
  no file named after classes. The loaded release is recorded in `LoincRelease`,
  so "is our copy stale" finally has an answer. The deployment bootstrap runs
  the check and queues the load on Celery; a hand-run Cloud Run job, a one-off
  GCS bucket and a dependency on an hk-labs checkout all go away. Needs
  `LOINC_USER` / `LOINC_PASSWORD` (#1624).


- **Label rollup for the Code Mapping queue** — a "Group by label" toggle shows
  one review row per label instead of one per vendor code, ordered by the
  group's summed Seen and paginated by group. Expanding a row fetches its codes
  from `GET /v1/code-mappings/group/`, which renders them exactly as queue rows.
  A group names a destination only when every member agrees. Off by default;
  the flat queue is unchanged (#1571).

- **Label grouping key for code mappings** — `SourceCodeConceptMapping` gains
  `source_label_norm`, a database-generated normalisation of
  `source_code_description`. Vendor-local codes are opaque (Epic flowsheet ids,
  Cerner `codeSet/72` numbers) but their display text is not, and the same text
  arrives under thousands of codes: in a 721,620-code HealthTree extract
  `albumin` appeared under 2,557. The row key stays
  `(source_vocabulary_id, source_code)` and ingest resolution is unchanged;
  this is a grouping key, so one review row and one ranker call can stand for a
  label instead of a code. NULL means the row belongs to no group — the label
  is absent, blank, punctuation only, or stored at the column limit and so
  possibly truncated (#1571).

### Changed

- **Security review is scoped to security-sensitive GitHub controls** — ordinary
  CI/test workflows and repository automation under `.github/` no longer need
  an automatic Lars review request or independent writer approval solely because
  of their directory. CODEOWNERS and the status policy still protect security
  policy, deployment, release, publishing, CodeQL, custom-action, ownership, and
  dependency-update controls (#1681).

- **Faster backend CI provisioning** — ordinary pytest runs no longer download
  Chromium or install its operating-system libraries. A separate path-gated
  smoke job performs the real browser install and launch when Playwright or
  deployment packaging changes. Backend and async jobs use a cached, pinned
  `uv` installer. Pytest retains its faster file-grouped xdist scheduler and
  slow-test report after CI measurement showed work stealing was slower for
  this database-heavy suite (#1678).

- **Render staging prepares once per deploy** — the staging web service gains a
  `preDeployCommand` running `scripts/prepare-deployment.sh`, the release phase
  Cloud Run already has via its gated `<service>-migrate` job. A failure now
  stops the deploy and leaves the running version serving, instead of producing
  a crash-looping instance. `start.sh` still prepares on boot as well until a
  Blueprint sync is confirmed to have applied the hook — the script is
  idempotent, so the second run is a no-op. Production waits until `dev`
  reaches `main`: a Blueprint sync applies settings to every service it
  declares, whatever branch each deploys from, so pointing production at a
  script only `dev` has failed its deploys with status 127 (#1625).

- **Deployment preparation is stated once** — the checks, migration and
  vocabulary bootstrap a deployment must complete before serving now live in
  `scripts/prepare-deployment.sh`, which `start.sh` invokes. Render's sequence is
  unchanged; the point is that Cloud Run's `<service>-migrate` job can run the
  same steps instead of its own copy defined outside this repository (#1625).

- **Code Mapping queue order** — every section now defaults to Seen descending.
  Unmapped grouped by Provenance first; that is a no-op on a tab holding one
  provenance, and on a tab holding several it buried the rows a Suggest run had
  just answered, because a run rewrites `origin_system` from `''` to
  `suggest v0.4`, which sorts last ascending. Provenance stays sortable and
  gains a filter control, which finds curator-edited rows in one click however
  many there are (#1575).

- **Copying between instances** — models are classified as system, reference or
  patient data (`omop_core/services/instance_data.py`). `copy_curation` is
  renamed `copy_reference_data` and now also copies lookups, therapy reference data,
  mapping destination candidates and PHRAME concepts.
  New `copy_patient` copies patients, by id or `--filter-org-id`, with every
  link remapped.

## [1.3.0] — 2026-09-16

251 commits since 1.2.0. The defining changes are genomics, federation, and
code mapping intelligence: cytogenetic and molecular markers land as structured
OMOP facts, the patient UI ships as a Module Federation remote, and Suggest
learns three retrieval strategies with accuracy tracking.

### Added

- **Genomics tab** — structured entry for cytogenetic markers (del(17p),
  del(11q), t(4;14), t(14;16), gain(1q), etc.), TP53 disruption status, clone
  fraction, and molecular findings. Values stored as coded OMOP Observations
  with LOINC concepts; derived markers projected onto PatientRecord for
  eligibility matching (#1166, #1208, #1209, #1249).
- **`populate_genomics_sample_data`** management command seeds realistic
  genomics profiles on sample patients (#1213).
- **Module Federation** — patient info and lab results exposed as federation
  remotes (`PatientInfo`, `LabResults` bridges) for the ht-phr host app.
  Federated patient view includes History tab and conditionally-shown Disease
  tab (#1114, #1362, #1364).
- **OMOP pages through clinical transport** — federated views fetch paginated
  OMOP data through the clinical transport layer (#1366).
- **History tab** — Summary tab renamed to History; trend chart icons added to
  Labs tab. Concept display names exposed on History tab endpoints (#1343,
  #1355).
- **Clinical Summary tab** — read-only clinical summary view (#1192).
- **Disease selector on General tab** — disease selector moved from standalone
  control to General tab; Disease tab shown conditionally based on selection
  (#1348).
- **Multi-strategy Suggest** — code mapping suggestions use a three-tier
  waterfall: UMLS CUI bridge, lexical trigram retrieval, and vector reranking.
  Per-code cost dropped from 17.8s to 3.5s. Runs queued on Celery with
  progress polling; inline fallback for deployments without Redis (#1081,
  #1093).
- **Suggest accuracy dashboard** — tracks suggestion acceptance rates by model
  version and source vocabulary, with per-tab and overall metrics (#1058,
  #6404).
- **UMLS source enrichment** — source code mappings enriched with UMLS
  preferred names and CUI metadata for curator context (#12e7ee2).
- **Bulk OMOP updates and deletes** — `PATCH /bulk_update/` and
  `POST /bulk_delete/` on the five clinical endpoints for batch corrections
  and reconciliation (#e4439074).
- **ICD-10 tab consolidation** — ICD-10-CM merged into the ICD-10 tab with
  UMLS lookup and SNOMED candidate concept resolution (#1028, #1042, #1044).
- **Treatment tab overhaul** — PatientRecord-first writes, complete treatment
  editors with supportive courses, dated history, and line-of-therapy tracking
  (#1139, #1160).
- **Trial favorites and saved filters** — per-user trial favorites, registered
  interest, and saved filter persistence (#1142).
- **Conditional preferences writes** — `If-Match` / `If-Unmodified-Since` on
  preferences PATCH to prevent lost updates (#1312).
- **Patient list enrichment** — clinical context badges, audience views,
  genomics and therapy counts, and sample stage population (#1234, #1254).
- **Code mapping copy between instances** — `copy_curation --tables
  code_mappings` copies `SourceCodeConceptMapping` rows between PRomop
  deployments, re-resolving concept FKs by vocabulary and code (#f7593832).
- **LOINC unit display in code mappings** — `measurement_type` and
  `suggested_unit` shown on mapping rows, destination options, and as a
  dedicated "Unit" field in the Destination panel. Broad coverage via
  `LoincCodeClass.example_units` from `Loinc.csv` (~41k codes with units)
  (#1376, #1381, #1382).
- **Semantic retrieval for mappings** — context-grounded search expansion using
  embeddings for mapping suggestions (#1164).
- **Sentry error monitoring** behind `SENTRY_DSN` environment variable.
- **PROlog survey runner** — PROlog integrated as a Django app (v0.1.0 through
  v0.4.2), replacing the project's own survey feature. Survey responses bound
  to PRomop-minted persons; runner frontend served when mounted (#1328).
- **ARTEMIS episode materialization** — adapter for episode artifact generation
  with source interval validation and stale artifact rejection.
- **Destination count and Seen count columns** in Code Mappings table (#1080).
- **PRomop branding** — logo on every page, administration titles, browser tab
  title and favicon (#1262, #1264, #1287, #1305).
- **HealthTree CSV occurrence frequencies** loaded into Seen counts (#1105).
- **Patient record attestation** and admin-gated field visibility (#1165).
- **Vocabulary content checksums** — verifiable checksums published on
  vocabulary releases (#1222).

### Changed

- **`promop` is canonical** — project renamed from `ctomop` with deployment
  compatibility retained (#1294).
- **Browser auth switched from OAuth tokens to sessions** — eliminates token
  refresh races and simplifies the frontend auth flow (#1216).
- **Refresh performance** — linear scans converted to O(1) index lookups in
  `refresh_patient_record`, reducing derivation cost on large patients (#1248).
- **Profile writes unified** through PatientRecord PATCH, skipping the OMOP
  read-back for direct edits (#1159, #1163).
- **Security controls decoupled from DEBUG** — production security posture no
  longer tied to the debug flag (#1211).
- **CI optimized** — backend suites run concurrently, skipped for
  frontend-only changes, and documentation-only changes skip application
  suites entirely (#1270, #1291, #1320).
- **Legacy `/api/` sunset extended** to 2026-12-01 (#271).
- **Python 3.12 required** for Render deploys and local development.
- **Date of birth correctable** via person endpoint.

### Fixed

- **FHIR and CSV uploads restored** for organization admins and staff (#1261).
- **Scoped Org Admins** can edit patient records (#1252).
- **Sensitive profile fields** gated behind staff access (#1206).
- **Password reset** targets active local identities only (#1302).
- **HTTPS-only OAuth redirect** boundary enforced as documented (#1339).
- **SMART scopes** enforced for shared service tokens (#1085).
- **Service identity security** — staff-managed application tokens (#1218).
- **Breast cancer question codes** corrected for Ki-67, methodology and nodal
  status (#1227).
- **TP53 disease prevalence** matched by substring instead of exact name
  (#1357); `tp53_disruption` returns `False` for absent status instead of
  `None` (#1359).
- **ANC and platelet projection units** normalized (#1289).
- **Render worker** can run any management command without HTTP config (#1338).
- **Cytogenetic multiselect** — each value mapped to its own Observation
  (#1208).
- **Startup contract** — `prepare_production_database` replaces retired concept
  seeder, bounded vocabulary bootstrap (#1124).
- **Mapping dialog** — retired concept metadata, destination search by OMOP
  concept ID, UMLS check, curated source value fallback (#968, #970).
- **Suggest** — multi-CUI overflow, embedding resilience to connection drops,
  snapshot-based recomputation skip, suggestion provenance versioning.
- Multiple migration graph conflicts resolved across concurrent branches.

### Migration notes

| Item | Details |
|------|---------|
| Migration endpoint | `omop_core.0238_loinc_code_class_example_units` |
| Total migrations | 239 (up from 202 in v1.2.0) |
| Post-migrate step | Run `load_loinc_classes` with a LOINC archive to populate `example_units` |
| Breaking changes | None — all additions are backwards-compatible |

### Known issues

- `{beat}/min` unit display strips braced text in the frontend (#1383) —
  display-only, data is correct.

---

## [1.0.0] — 2026-07-04

First stable release. Deployed in production across the HealthTree Foundation and CancerBot,
supporting approximately 17,500 oncology patients and trial matching against 6,000 actively
recruiting trials.

### Core architecture
- OMOP CDM v5.4 PostgreSQL schema as the authoritative clinical record
- `PatientRecord` — 286-column denormalized projection auto-derived via Django signal chain on every OMOP write; reduces a 20-criterion eligibility search from 27–39 joins over raw OMOP to zero
- FHIR R4 Bundle ingestion (`upload_fhir` endpoint + `import_fhir_bundle` management command) mapping observations → `Measurement`, conditions → `ConditionOccurrence`, medications → `DrugExposure` + `Episode`
- Line-of-therapy inference from `DrugExposure` / `Episode` records (ARTEMIS-derived heuristics)

### API
- Versioned REST API at `/api/v1/` with OpenAPI 3.0 schema (`/api/v1/schema/`) and Swagger UI (`/api/v1/docs/`)
- Legacy `/api/` paths retained with `Deprecation` / `Sunset` / `Link` headers (sunset: 2026-09-01)
- `GET /api/v1/patient-records/me/` — patient self-service record access, guarded against auto-provisioning clinical users

### Multi-tenant access control
- Organization model with role-based `GroupAccess` (org admin, doctor, navigator)
- Org invitation flow with email (Mailgun) and OIDC support
- Inter-org trust rules (`OrgTrust`) and public aggregated org statistics
- Service-token ACL bypass for machine-to-machine integrations
- SMART on FHIR authorization + OAuth2 (django-oauth-toolkit)

### Disease-specific extensions (oncology)
- Multiple myeloma: ISS/R-ISS staging, beta-2 microglobulin, FISH cytogenetics, stem cell transplant history/eligibility, therapy line tracking
- Follicular lymphoma: FLIPI, bone marrow involvement, transformation status; HemOnc concept-driven FHIR generator
- Breast cancer: ER/PR/HER2 status, HER2 IHC/ISH, Ki-67, TNM staging
- CLL: CLL-IPI, IGHV mutation status, del(17p)/del(11q)
- Wearable summary fields (step count, resting heart rate, sleep, HRV, SpO2)

### Developer experience
- `generate_fhir_bundle --disease {breast-cancer|mm|fl}` — reproducible synthetic FHIR patient generator
- `import_fhir_bundle` — batch FHIR import with `--org`, `--batch-size`, `--start-from` (resume support)
- Audit log middleware — structured JSON log for every mutating API request
- 640+ backend tests; CI on GitHub Actions (PostgreSQL 16)

## [1.2.0] — 2026-09-04

501 commits since 1.1.0. The defining changes are vocabulary governance and a writable
clinical surface: Athena becomes a first-class dependency, source-code-to-concept
mappings gain a reviewable approval pipeline, and the UI can write clinical facts back
into OMOP — not just display a derived projection.

### Upgrade requirement — load the Athena vocabularies before deploying

```bash
python manage.py load_athena_vocabularies --path /path/to/athena --concepts-only
```

Clinical foreign keys resolve against loaded vocabulary. **Without this load** the
writable-field descriptor reports no editable fields, demographic corrections save
as text with a null concept, and derivation silently reads nothing.

`--concepts-only` skips `concept_relationship`, `concept_ancestor`,
`concept_synonym` and `drug_strength` — the difference between an 11-second load
and streaming ~26M rows to add a handful of concepts.

Newly in `VOCAB_SCOPE`, all of which were in the Athena bundle all along and
simply never loaded:

- **`Gender`, `Race`, `Ethnicity`** — `Person.race_concept` could not previously
  hold a real concept on any deployment.
- **`Episode`, `CDM`** — `32531` Treatment Regimen (what line-of-therapy episodes
  point at) and `1147094` `drug_exposure.drug_exposure_id` (referenced by
  `EpisodeEvent`). Both were hand-seeded; Athena supplies them with identical ids,
  names and codes.

### Removed

- **`seed_omop_concepts` is removed.** It maintained 99 concepts by hand, 97 of
  which Athena already supplies. Offering it as an operator command made it a
  competing source of truth for concepts, which is how a locally invented concept
  ends up occupying an id the vocabulary owns — what happened with `3000963`,
  turning every unmapped lab into a haemoglobin result and leaving 19 staging
  patients with a haemoglobin of 1.0 g/dL. The data survives as
  `omop_core/concept_fixtures.py`, imported only by tests that need concepts
  without a 4.6 GB Athena bundle. Locally-minted `HK-Wearable` concepts arrive
  via migration 0143.

### Added

- **Source code concept mapping (SCCM) framework** — a reviewable, approvable
  pipeline for mapping source codes to standard OMOP concepts. Doctors and
  analysts propose mappings; administrators approve them. Unapproved mappings do
  not enter the clinical record (#820, #830, #834, #848, #849, #856, #872, #875).
- **Code mapping administration hub** — visual interface with approval queues,
  role-based gates, source vocabulary tabs (Athena sync, CR mirroring), batch
  ETL crossmap import, and mapping coverage statistics (#894, #896, #898).
- **Multiple source vocabulary imports** — UMLS/MRCONSO direct import with
  streaming loads (#983), HK-Labs curated LOINC mappings auto-approved on deploy
  (#941), HealthTree FHIR crossmaps (#891, #912), CureHub FHIR crossmaps (#924),
  and OpenWearables vocabulary (#909).
- **Batch concept lookup** — `GET /api/concepts/lookup/` resolves vocabulary + code
  pairs in bulk, so an ETL pipeline does not need one round-trip per code.
- **Auto-suggest mappings** — unmapped fields get suggested mappings based on name
  similarity, concept domain, and vocabulary context (#682, #856).
- **Field mapping transfer** — `copy_curation` management command copies
  curated mappings between PRomop instances. Matching is by natural key, concept
  FKs are re-resolved by `(vocabulary_id, concept_code)`, and reviewer attribution
  is cleared (#981).
- **UMLS and vocabulary release management** — release caching and pinning (#980),
  direct vocabulary release publishing, nested archive support, and streaming UMLS
  imports without full-archive caching.
- **Writable-field descriptor endpoint** — clients query which fields are writable,
  what concepts they accept, and how to write them as OMOP facts (#605).
- **Writable demographics** — Gender, Race, and Ethnicity are now correctable with
  coded OMOP concepts, not free text. Six location fields updatable through the
  Person endpoint (#608, #609).
- **Labs tab writes OMOP Measurement facts** directly, with concept resolution and
  unit normalization, driven by the writable-field descriptor (#602).
- **Blood tab writes OMOP facts** for hematology values through the same
  descriptor-driven pipeline (#622, #955).
- **Disease, Behavior, and Wearable tabs** rendered from the field descriptor, so
  new fields appear in the UI without frontend changes (#645, #647, #649, #651).
- **Treatment tab** — clinicians author lines of therapy through the API with
  structured regimen references, drug class categorization, and a disease-filtered
  regimen picker (#637, #639, #641, #672).
- **Therapy reference tables** — curated CSV-seeded therapy and component reference
  data, regimen picker filtered by disease, drug class categorization, and
  line-of-therapy metadata (#763–#767, #775, #776).
- **Custom patient fields** — foundation for organization-specific patient
  attributes, so each deployment can extend the record without forking the
  schema (#727).
- **Field mapping enhancements** — concept mapping interface for PatientRecord
  fields (#595, #616), tabbed layout with synonym management (#624), compound
  field mappings (#674), curated field mapping units (#689, #704), field formulas
  with derivation (#675).
- **Async derivation with Celery** — `?skip_refresh=true` suppresses PatientRecord
  rebuild on bulk POST and row-level PATCH/DELETE; `POST
  /api/v1/patient-records/{person_id}/refresh/` queues derivation on Celery,
  returns `202 Accepted` with a task ID. Inline dispatcher for dev without Redis.
  25-second statement timeout on both paths. Signed inline task IDs. Status
  polling at `/api/v1/derivation-status/{task_id}/` (#678).
- **FHIR DocumentReference ingestion** — clinical documents attached to a patient
  record are captured in OMOP (#569).
- **FHIR observation ranges and interpretation** — reference ranges and abnormal
  flags from the source system are mapped and stored (#562).
- **FHIR observation deduplication by concept** — duplicate observations from
  multi-provider patients are collapsed rather than stacked (#561).
- **Skipped FHIR resource reporting** — resources that cannot be ingested are
  logged with the reason, creating an audit trail for data completeness (#570).
- **Clinical OMOP list pagination** on the five clinical endpoints (#564).
- **Clinical list filters** for conditions, measurements, observations, drug
  exposures, and procedures (#565).
- **Single-POST upsert** — row-level clinical POSTs now upsert on event identity,
  matching the bulk path (#567).
- **Clinical provenance idempotency** — re-synced clinical writes do not duplicate
  provenance records (#558).
- **Apple/Garmin wearable code mappings** — curated mappings managed through the
  SCCM approval workflow, with database-driven ingest configuration (#923, #951).
- **Language skills** — a patient's language capabilities (speak, read, write, sign)
  are settable from the API and UI, coded with HK-Language concepts, and flattened
  for matching (#808, #813, #821).
- **Organization-scoped signup** — patients can self-register and associate with an
  organization through an email-filtered invitation flow (#572, signup filters).
- **Pending organization invitations** visible on user profile.
- **Sign Up tab** on the homepage login page (#572).
- **Vocabulary load from Google Drive** — `load_athena_vocabularies --gdrive` for
  deployments that store the Athena bundle on GDrive (#631).
- **Validation fields modelled as person equivalences** (#783).
- **`load_mappings` command** — integrated with `load_athena_vocabularies` for
  deploying mapping artifacts alongside vocabulary loads (#977).
- **HK-Labs SCCM seed migration** — migration `0201` seeds approved HK-Labs-to-LOINC
  mappings; deployment gate in `start.sh` enforces Athena load before applying (#972).
- **Tab-field overlap ESLint rule** — prevents a field from rendering an editable
  box on two tabs; replaces the runtime test (#955).

### Changed

- **Value concepts coded, not just questions** — observation and measurement
  answers resolve to coded concepts, not just source text (#774, #723).
- **Refresh prefetch** — OMOP rows prefetched to eliminate 504s on large patients
  during PatientRecord derivation (#541).
- **Refresh snapshot reuse** — LOT inference reuses the refresh snapshot instead of
  re-querying (#617).
- **Concept-zero repointing** — unambiguous concept-zero clinical rows safely
  repointed to the correct concept, gated on source provenance (#846).
- **Destructive vocabulary replacement blocked** when patient data references
  the vocabulary (#681).
- React pinned to 19.2.6 (#pin-react-19.2.6).
- DRF bumped from 3.15.2 to 3.17.2 for CVE fixes.
- Tailwind preflight scoped to stop leaking into the federation host document.
- Theme vars no longer written as inline styles on the root element.
- Docker stack made configurable and able to start with `DEBUG` off (#553).
- Fixed database-name portability: removed hardcoded `ctomop` assumptions (#551).

### Fixed

- **Unmapped-lab concept collision** — stopped the unmapped-lab fallback from
  occupying a real concept's id, which turned every unmapped lab into a false
  haemoglobin result (#599).
- **BMI derivation** for metre-height inputs (#769).
- **Regimen naming** — stopped a combination from being named after one of its
  drugs (#642).
- **Upsert timezone normalization** — upsert key datetimes normalized to avoid
  timezone-aware/naive mismatches creating duplicates (#531, #533).
- **Superseded-row upsert match** — a superseded row is no longer matched by a
  later identical write (#649 followup).
- **Projection patch** — sending an edit no longer drops derived fields from the
  save payload (#627).
- **Domain box overflow** — domain box value no longer bleeds into adjacent fields
  in the code mapping UI (#928).
- **Org cascade** — `manage_language_skills` stopped minting concepts and matching
  by name (#812).
- **Audit log** — deprecation warnings use a separate logger to avoid polluting
  the structured audit log (#879).
- **Clinical session auth** enforced by role (#555).
- **Clinical query filter validation** — unknown filters rejected with 400 (#563).
- **CORS provenance headers** — `X-Provenance-Source` and `X-Provenance-User-Id`
  allowed through CORS (#554).
- **M-Protein type values** updated (#811).
- **CLL/DLBCL disease string variants** handled in the regimen picker (#798).
- **Frontend lint regressions** — `set-state-in-effect` violations fixed in the
  field-mapping load (#630) and synonym dialog (#638).
- **P0 security audit findings** closed (#756): token cache expiry (#759),
  signing-key work (#749).
- **Boolean assertion coercion** wired into Measurement/Observation serializers
  (#881).
- Multiple migration graph conflicts resolved: merged migration heads at 0154,
  0176, 0177, 0178, 0179, 0184, 0185, 0200.

### Migration notes

| Item | Details |
|------|---------|
| Migration endpoint | `omop_core.0201_seed_hklabs_sccm` |
| Total migrations | 202 (up from 201 in v1.1.0) |
| Order requirement | Migrate through 0200, load Athena vocabularies, then apply 0201 |
| Vocabulary load time | ~11 seconds (`--concepts-only`) |
| Deployment gate | `start.sh` enforces Athena load before applying 0201 |
| Breaking changes | 1 — `seed_omop_concepts` removed, replaced by Athena vocabulary load |

---

## [1.1.0] — 2026-08-20

485 commits since 1.0.0. The defining change is architectural: `PatientRecord` became a
**derived read model**. Clinical data is written to OMOP CDM tables and the projection is
rebuilt from those facts; nothing writes the projection directly any more.

### Changed

- **`PatientRecord` is derive-only.** FHIR upload, CSV ingestion, and the OMOP CRUD
  endpoints all write OMOP rows and let the signal chain re-derive the projection. The
  FHIR write-through path was removed, and the derive-only contract is enforced and
  documented.
- **`PatientInfo` renamed to `PatientRecord`** across the backend. The legacy
  `/api/patient-info/` wire format (`patient_info`, `patient_info_id` keys) is unchanged.
- Profile writes moved from `PatientRecord` to `Person`.
- Password minimum raised to 12 characters, matching the analytics (PRism) app.

### Added

- **Bulk OMOP row writes** on the five clinical endpoints, accepting a JSON array with
  one transaction per batch, per-index validation errors, and a 1,000-row cap (#454).
  Idempotent by default: rows upsert on event identity so an ETL re-run or a retry
  converges instead of duplicating.
- **Deferred derivation** — `?skip_refresh=true` on bulk POST and row-level PATCH/DELETE,
  with `POST /api/v1/patient-records/{person_id}/refresh/` to derive afterwards (#532).
- **Patient portal**: first-class patient role, org-scoped invites, patient self-signup,
  consent grants, surveys, messages, allergies, immunizations, and settings (#264, #284).
- **Wearable ingestion** — Apple Watch and Garmin metrics normalized to OMOP rows, upload
  history, 30-day averages, and auto-detection of file type.
- **Vocabulary management** — releases, snapshots with release pinning and
  `X-Vocab-Release-Id` (#371), scope enforcement on release/snapshot endpoints (#344),
  concept graph endpoints (#232), and concept search by name and domain/class.
- **Derivation versioning and per-field OMOP provenance** (#358, #360).
- **PHR-S FM conformance controls** — persisted audit trail with review API (#295),
  retention/archival (#298), standards-based audit format (#303), tamper-evidence,
  hash chaining and break-glass access (#304, #318), authentication controls including
  lockout, no-reuse and forced change (#302, #319), message confidentiality (#308),
  entered-in-error and revision history (#307), FHIR exchange integrity and interchange
  agreements (#306), and terminology maintenance (#305).
- **Standard OMOP CDM 5.4 tables** for conformance, plus line-of-therapy unification with
  per-line outcome persistence in OMOP.
- **Follicular lymphoma pipeline** — Synthea FL generation with realistic timelines and
  mortality (#227), and FL → DLBCL transformation tracking.
- **mCODE FHIR import** support.
- `bulk_import_fhir_bundle` for fast synthetic cohort loading.
- CI now runs the pytest suite as well as the Django runner (#426).

### Fixed

- **Concept integrity**: clinical rows repointed off concepts that used their code as their
  id, `drug_exposure` repointed off locally-minted drug concepts, `Concept.source`
  backfilled, concept 0 metadata corrected, and locally-minted wearable concepts
  quarantined. Stopped minting fake HemOnc concepts (#236).
- CLL ALC unit mismatch in the iwCLL threshold (#544); MM disease-burden labs mapped to the
  LOINC codes real data uses (#537); direct bilirubin LOINC mapping; tumor and lymph-node
  size disambiguated.
- HER2 `Equivocal` receptor results preserved through the projection (#220);
  `valueString` persisted for lab observations (#218); `best_response` persisted (#205);
  `death_date` exposed through the patient_info view.
- Org cascade now deletes all person-FK tables it previously missed.
- 19 of 21 npm security advisories resolved.

---

## 2026-06-08

### Fixed
- **Migration 0085 idempotency — AddField** (#128)
  `sct_date` and `sct_eligibility` columns on `patient_info` already existed in production from a prior partial deploy. Wrapped both `AddField` operations in `SeparateDatabaseAndState` with `ADD COLUMN IF NOT EXISTS` SQL so the migration is safe to replay on any database state.

- **Migration 0085 idempotency — CreateModel** (#127)
  `vocabulary_sct_eligibility` table already existed in production. Wrapped `CreateModel` in `SeparateDatabaseAndState` with `CREATE TABLE IF NOT EXISTS` SQL, plus idempotent `DO $$ ... IF NOT EXISTS` blocks for unique constraints.

### Added
- **PHR-ETL integration — Person identity endpoints** (#124)
  Three new API endpoints for the phr-etl data pipeline:
  - `POST /api/persons/find_or_create/` — resolves `(actor_iss, actor_sub)` OIDC identity to a stable `person_id`; auto-provisions on first call; idempotent across organizations.
  - `PATCH /api/persons/{person_id}/` — fill-if-empty demographic patch; only writes fields that are `null` or a recognized placeholder; returns `updated_fields` list.
  - `GET /api/concepts/lookup/?lookup=VOCAB:code` — batch OMOP concept lookup by vocabulary + code pairs.
  - Added `actor_iss` / `actor_sub` fields to `Person` model with partial unique constraint.
  - 18 new backend tests.

---

## 2026-06-07

### Added
- **SCT fields for Multiple Myeloma** (#115)
  Stem cell transplant tracking on `PatientInfo`:
  - `stem_cell_transplant_history` (JSONField) — vocabulary: autologous SCT / allogeneic SCT / tandem SCT.
  - `sct_date` (DateField) — transplant date; future dates rejected by serializer.
  - `sct_eligibility` (JSONField) — new `SctEligibility` vocabulary (eligible/ineligible for autologous/allogeneic SCT); contradictory pairs rejected.
  - FHIR extensions in MM bundle generator + upload handler.
  - `populate_sct_sample_data` management command.
  - `audit_sct_history` management command.

---

## 2026-06-06

### Fixed
- **Dependabot vulnerabilities** (#122)
  Patched react-router open redirect and ws memory disclosure.

### Added
- **Patient surveys, race/MRD fields, MM FHIR bundle, LOT drug classification** (#118)
  Patient survey model and API; race field; MRD (minimal residual disease) field; updated MM FHIR bundle generator; line-of-therapy drug classification.

---

## 2026-06-04

### Fixed
- **Person ID removed from bulk_delete error responses** (#117) — resolves TODO #4.
- **Disease selection persists after save** (#116) — fixes issues #110 and #113.
- **Cross-org email fallback security fix + non-superuser sync auth tests** (#111) — resolves issues #17 and #18.

---

## 2026-06-01

### Fixed
- **OMOP sequence self-heal + ScopedTokenPermission test fix** (#108)
  Auto-repairs out-of-sync PostgreSQL sequences on startup; fixes test fallout from ScopedTokenPermission changes.
