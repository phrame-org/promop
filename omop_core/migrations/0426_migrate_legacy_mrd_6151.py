"""#6151: move legacy MRD outcomes into per-line MRD status fields and line facts.

The retired response value ``MRD`` (and the old display spellings "Minimal
Residual Disease Negativity" / "Minimal Residual Disease (MRD) Negativity")
recorded MRD negativity, not a conventional response. This migration:

- copies every unambiguous legacy outcome in PatientRecord to the matching
  ``*_mrd_status = 'negative'`` and clears the outcome;
- transforms an unambiguous legacy ``LOT-N-outcome`` Observation into the
  line-local ``LOT-N-mrd-status`` Observation under the no-match concept (the
  same representation the line writer uses), and marks an outcome erroneous
  when a negative status row already exists;
- leaves conflicting destinations (for example an already recorded
  ``positive`` status) untouched and reports them; the legacy outcome remains
  readable as a legacy value, and refractory derivation treats it as unknown;
- creates a missing line-local status Observation for a record-only legacy
  value so a later PatientRecord refresh preserves the migrated answer;
- re-derives ``treatment_refractory_status`` only when the stored value equals
  the frozen old formula's result and no explicit override exists;
- uses conditional updates so a concurrent edit is never overwritten and a
  rerun is idempotent.

Reverse is a no-op: the old outcome cannot be distinguished from an intentional
answer, and restoring it would re-introduce a retired outcome. Both formulas
and the legacy spellings are frozen here on purpose; do not import runtime
formulas.
"""
from datetime import date

from django.db import migrations
from django.db.models import Max, Q

LEGACY_MRD_OUTCOMES = (
    'MRD',
    'Minimal Residual Disease Negativity',
    'Minimal Residual Disease (MRD) Negativity',
)
_LEGACY_NORMALIZED = frozenset(value.casefold() for value in LEGACY_MRD_OUTCOMES)
OUTCOME_FIELDS = ('first_line_outcome', 'second_line_outcome', 'later_outcome')
MRD_FIELDS = ('first_line_mrd_status', 'second_line_mrd_status', 'later_mrd_status')
THERAPY_FIELDS = ('first_line_therapy', 'second_line_therapy', 'later_therapy')
RECORD_FIELDS = (
    'therapy_lines_count',
    'first_line_therapy', 'first_line_outcome', 'first_line_mrd_status',
    'second_line_therapy', 'second_line_outcome', 'second_line_mrd_status',
    'later_therapy', 'later_outcome', 'later_mrd_status',
    'treatment_refractory_status', 'therapy_overrides',
)
LEVELS = ('Not Refractory', 'Primary Refractory', 'Secondary Refractory')
REFRACTORY_OUTCOMES = frozenset({
    'SD', 'Stable Disease', 'Stable Disease (SD)',
    'PD', 'Progressive Disease', 'Progressive Disease (PD)',
})
MAX_ATTEMPTS = 5
ERRONEOUS_REASON = 'Migrated legacy MRD outcome to per-line MRD status (#6151).'


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _is_legacy(value):
    return isinstance(value, str) and value.strip().casefold() in _LEGACY_NORMALIZED


def _status_value(value):
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ('negative', 'positive'):
            return text
    return None


def _formula(lines_count, therapies, outcomes, mrd_statuses, *, include_mrd):
    if lines_count == 0:
        return LEVELS[0]
    covered = min(lines_count or 0, 3)
    evidenced = [
        index < covered
        or not _blank(therapies[index])
        or not _blank(outcomes[index])
        or (include_mrd and not _blank(mrd_statuses[index]))
        for index in range(3)
    ]
    last = max((index for index, flag in enumerate(evidenced) if flag), default=-1)
    received = [index <= last for index in range(3)]
    if not any(received):
        return 'Unknown'
    if any(line_received and _blank(outcomes[index])
           for index, line_received in enumerate(received)):
        return 'Unknown'
    if any(_is_legacy(outcome) for outcome in outcomes if not _blank(outcome)):
        return 'Unknown'
    return LEVELS[min(
        sum(1 for outcome in outcomes if outcome in REFRACTORY_OUTCOMES),
        len(LEVELS) - 1,
    )]


def _target_record(row):
    """Return (updates, migrated_slots, conflicts) for one PatientRecord row."""
    (
        lines_count,
        first_therapy, first_outcome, first_mrd,
        second_therapy, second_outcome, second_mrd,
        later_therapy, later_outcome, later_mrd,
        stored_status, overrides,
    ) = row
    therapies = (first_therapy, second_therapy, later_therapy)
    outcomes = (first_outcome, second_outcome, later_outcome)
    mrds = (first_mrd, second_mrd, later_mrd)
    updates = {}
    new_outcomes = list(outcomes)
    new_mrds = list(mrds)
    migrated_slots = 0
    conflicts = 0
    for index, outcome in enumerate(outcomes):
        if not _is_legacy(outcome):
            continue
        destination = mrds[index]
        if _blank(destination):
            new_mrds[index] = 'negative'
            new_outcomes[index] = None
            updates[MRD_FIELDS[index]] = 'negative'
            updates[OUTCOME_FIELDS[index]] = None
            migrated_slots += 1
        elif destination == 'negative':
            new_outcomes[index] = None
            updates[OUTCOME_FIELDS[index]] = None
            migrated_slots += 1
        else:
            conflicts += 1

    old_status = _formula(
        lines_count, therapies, outcomes, mrds, include_mrd=False)
    new_status = _formula(
        lines_count, therapies, tuple(new_outcomes), tuple(new_mrds),
        include_mrd=True)
    overrides = overrides if isinstance(overrides, dict) else {}
    if ('treatment_refractory_status' not in overrides
            and stored_status == old_status and new_status != old_status):
        updates['treatment_refractory_status'] = new_status
    return updates, migrated_slots, conflicts


def _parse_line(source, suffix):
    if not isinstance(source, str):
        return None
    prefix = 'LOT-'
    tail = f'-{suffix}'
    if not (source.startswith(prefix) and source.endswith(tail)):
        return None
    middle = source[len(prefix):-len(tail)]
    if not middle.isdigit():
        return None
    number = int(middle)
    return number if number >= 1 else None


def _migrate_records(apps, alias, *, dry_run=False, person_ids=None,
                     outcomes_override=None, skip_missing_observations=False):
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    qs = PatientRecord.objects.using(alias).filter(
        Q(first_line_outcome__in=LEGACY_MRD_OUTCOMES)
        | Q(second_line_outcome__in=LEGACY_MRD_OUTCOMES)
        | Q(later_outcome__in=LEGACY_MRD_OUTCOMES)
    )
    if person_ids is not None:
        qs = qs.filter(person_id__in=person_ids)
    counters = {
        'rows': 0, 'migrated_rows': 0, 'migrated_slots': 0,
        'conflicts': 0, 'rederived_status': 0, 'created_observations': 0,
    }
    for pk, *row in qs.values_list('pk', *RECORD_FIELDS).iterator(chunk_size=500):
        counters['rows'] += 1
        current = tuple(row)
        for _ in range(MAX_ATTEMPTS):
            updates, slots, conflicts = _target_record(current)
            counters['conflicts'] += conflicts
            if not updates:
                break
            if dry_run:
                counters['migrated_rows'] += 1
                counters['migrated_slots'] += slots
                if 'treatment_refractory_status' in updates:
                    counters['rederived_status'] += 1
                break
            updated = (
                PatientRecord.objects.using(alias)
                .filter(pk=pk, **dict(zip(RECORD_FIELDS, current)))
                .update(**updates)
            )
            if updated:
                counters['migrated_rows'] += 1
                counters['migrated_slots'] += slots
                if 'treatment_refractory_status' in updates:
                    counters['rederived_status'] += 1
                break
            fresh = (
                PatientRecord.objects.using(alias)
                .filter(pk=pk).values_list(*RECORD_FIELDS).first()
            )
            if fresh is None:
                break
            current = tuple(fresh)
        else:
            raise RuntimeError(
                f'PatientRecord {pk} kept changing during migration 0426; run it again.')

    if not dry_run and not skip_missing_observations:
        counters['created_observations'] = _create_missing_status_observations(
            apps, alias, person_ids=person_ids)
    elif dry_run:
        counters['created_observations'] = _count_missing_status_observations(
            apps, alias, person_ids=person_ids)
    return counters


def _migrate_observations(apps, alias, *, dry_run=False, person_ids=None):
    Observation = apps.get_model('omop_core', 'Observation')
    Concept = apps.get_model('omop_core', 'Concept')
    no_match = (
        Concept.objects.using(alias).filter(concept_id=0)
        .values_list('concept_id', flat=True).first()
    )
    qs = (
        Observation.objects.using(alias)
        .filter(
            is_erroneous=False,
            confidence__isnull=True,
            observation_source_value__startswith='LOT-',
            observation_source_value__endswith='-outcome',
        )
        .order_by('pk')
    )
    if person_ids is not None:
        qs = qs.filter(person_id__in=person_ids)
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    slot_fields = {1: 'first_line_mrd_status', 2: 'second_line_mrd_status',
                   3: 'later_mrd_status'}
    record_statuses = {}
    counters = {'rows': 0, 'migrated': 0, 'cleared_outcomes': 0, 'conflicts': 0}
    for obs in qs.iterator(chunk_size=500):
        if not _is_legacy(obs.value_as_string):
            continue
        line_number = _parse_line(obs.observation_source_value, 'outcome')
        if line_number is None:
            continue
        counters['rows'] += 1
        if obs.person_id not in record_statuses:
            record_statuses[obs.person_id] = (
                PatientRecord.objects.using(alias)
                .filter(person_id=obs.person_id)
                .values(*slot_fields.values()).first()
            )
        record_row = record_statuses[obs.person_id]
        record_status = (record_row or {}).get(slot_fields.get(line_number))
        if not _blank(record_status) and record_status != 'negative':
            counters['conflicts'] += 1
            continue
        destination_source = f'LOT-{line_number}-mrd-status'
        existing_rows = list(
            Observation.objects.using(alias).filter(
                person_id=obs.person_id,
                observation_source_value=destination_source,
                is_erroneous=False,
                confidence__isnull=True,
            ).order_by('pk')
        )
        same_event = [
            row for row in existing_rows
            if row.observation_event_id == obs.observation_event_id
        ]
        if same_event:
            values = [_status_value(row.value_as_string) for row in same_event]
            if any(value not in (None, 'negative') for value in values):
                counters['conflicts'] += 1
                continue
            if any(value is None for value in values):
                blank_pks = [row.pk for row, value in zip(same_event, values)
                             if value is None]
                if not dry_run:
                    Observation.objects.using(alias).filter(
                        pk__in=blank_pks,
                    ).update(value_as_string='negative')
            if dry_run:
                counters['cleared_outcomes'] += 1
                counters['migrated'] += 1
                continue
            cleared = Observation.objects.using(alias).filter(
                pk=obs.pk, is_erroneous=False,
                observation_source_value=obs.observation_source_value,
                value_as_string=obs.value_as_string,
            ).update(is_erroneous=True, erroneous_reason=ERRONEOUS_REASON)
            if cleared:
                counters['cleared_outcomes'] += 1
                counters['migrated'] += 1
            continue

        if dry_run:
            counters['migrated'] += 1
            continue
        updates = {
            'observation_source_value': destination_source,
            'value_as_string': 'negative',
        }
        if no_match is not None:
            updates['observation_concept_id'] = no_match
        updated = Observation.objects.using(alias).filter(
            pk=obs.pk,
            is_erroneous=False,
            observation_source_value=obs.observation_source_value,
            value_as_string=obs.value_as_string,
            observation_event_id=obs.observation_event_id,
        ).update(**updates)
        if updated:
            counters['migrated'] += 1
    return counters


def _status_field_lines():
    return (
        ('first_line_mrd_status', 1, 'first_line_date'),
        ('second_line_mrd_status', 2, 'second_line_date'),
        ('later_mrd_status', 3, 'later_date'),
    )


def _missing_status_rows(apps, alias, person_ids=None):
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    Observation = apps.get_model('omop_core', 'Observation')
    qs = PatientRecord.objects.using(alias).filter(
        Q(first_line_mrd_status__in=['negative', 'positive'])
        | Q(second_line_mrd_status__in=['negative', 'positive'])
        | Q(later_mrd_status__in=['negative', 'positive'])
    ).only(
        'pk', 'person_id', 'first_line_mrd_status', 'second_line_mrd_status',
        'later_mrd_status', 'first_line_date', 'second_line_date', 'later_date',
        'updated_at',
    )
    if person_ids is not None:
        qs = qs.filter(person_id__in=person_ids)
    for record in qs.iterator(chunk_size=500):
        existing = set(
            Observation.objects.using(alias).filter(
                person_id=record.person_id,
                is_erroneous=False,
                confidence__isnull=True,
                observation_source_value__in=[
                    'LOT-1-mrd-status', 'LOT-2-mrd-status', 'LOT-3-mrd-status',
                ],
            ).values_list('observation_source_value', flat=True)
        )
        for field, line, date_field in _status_field_lines():
            value = getattr(record, field)
            if value not in ('negative', 'positive'):
                continue
            source = f'LOT-{line}-mrd-status'
            if source in existing:
                continue
            line_date = getattr(record, date_field, None)
            if line_date is None and record.updated_at is not None:
                line_date = record.updated_at.date()
            yield record, line, source, value, line_date or date.today()


def _create_missing_status_observations(apps, alias, person_ids=None):
    Observation = apps.get_model('omop_core', 'Observation')
    Concept = apps.get_model('omop_core', 'Concept')
    no_match = Concept.objects.using(alias).filter(concept_id=0).first()
    if no_match is None:
        return 0
    type_concept = (
        Concept.objects.using(alias).filter(concept_id=32817).first()
        or no_match
    )
    next_id = (
        Observation.objects.using(alias).aggregate(Max('observation_id'))[
            'observation_id__max'
        ] or 0
    ) + 1
    rows = []
    for record, _line, source, value, when in _missing_status_rows(
            apps, alias, person_ids=person_ids):
        rows.append(Observation(
            observation_id=next_id,
            person_id=record.person_id,
            observation_concept_id=no_match.concept_id,
            observation_date=when,
            observation_type_concept_id=type_concept.concept_id,
            value_as_string=value,
            observation_source_value=source,
            observation_event_id=None,
            confidence=None,
            is_erroneous=False,
        ))
        next_id += 1
    if rows:
        # bulk_create deliberately bypasses the post_save refresh signal: a
        # data migration must not re-derive (and clear) the record it is
        # migrating while it is still writing.
        Observation.objects.using(alias).bulk_create(rows, batch_size=500)
    return len(rows)


def _count_missing_status_observations(apps, alias, person_ids=None):
    return sum(1 for _ in _missing_status_rows(
        apps, alias, person_ids=person_ids))


def migrate_legacy_mrd(apps, alias, *, dry_run=False, person_ids=None):
    """Run both migration halves and return aggregate counters."""
    record_stats = _migrate_records(
        apps, alias, dry_run=dry_run, person_ids=person_ids,
        skip_missing_observations=True,
    )
    observation_stats = _migrate_observations(
        apps, alias, dry_run=dry_run, person_ids=person_ids)
    if dry_run:
        missing = _count_missing_status_observations(
            apps, alias, person_ids=person_ids)
    else:
        missing = _create_missing_status_observations(
            apps, alias, person_ids=person_ids)
    return {**record_stats, **observation_stats,
            'created_observations': missing}


def forwards(apps, schema_editor):
    alias = schema_editor.connection.alias
    stats = migrate_legacy_mrd(apps, alias)
    print(
        f"  #6151: {stats['rows']} PatientRecord row(s) with legacy MRD "
        f"outcome(s): {stats['migrated_slots']} line slot(s) on "
        f"{stats['migrated_rows']} row(s) moved to *_mrd_status='negative' "
        f"(outcome cleared); {stats['conflicts']} conflicting legacy slot(s) "
        f"kept; {stats['migrated']} LOT-N-outcome Observation(s) migrated; "
        f"{stats['created_observations']} missing line status observation(s) "
        f"created; {stats['rederived_status']} refractory status(es) "
        f"re-derived."
    )


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0425_patientrecord_line_mrd_status_6151'),
    ]

    operations = [
        # Not reversible from current values: a reverse pass cannot tell a
        # migrated value from an original answer or an override.
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
