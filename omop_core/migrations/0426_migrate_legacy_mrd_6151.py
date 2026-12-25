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
  ``positive``, invalid status, or a conflicting status Observation) untouched
  and reports them; the legacy outcome remains readable as legacy data, and
  refractory derivation treats it as unknown;
- creates a missing line-local status Observation only for a record-only
  legacy answer that this migration actually moved, using the line identity
  established by the legacy observation or ``later_therapies`` (never a
  synthetic third-line fact when the real legacy answer is on line 4+);
- re-derives ``treatment_refractory_status`` only when the stored value equals
  the frozen old formula's result and no explicit override exists;
- uses conditional updates so a concurrent edit is never overwritten; a row
  still changing after retries is skipped for the backfill command rather than
  aborting the whole deploy migration; a rerun is idempotent.

Reverse is a no-op: the old outcome cannot be distinguished from an intentional
answer, and restoring it would re-introduce a retired outcome. Both formulas
and the legacy spellings are frozen here on purpose; do not import runtime
formulas.
"""
from datetime import date

from django.db import migrations, transaction
from django.db.models import Q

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
    'later_therapy', 'later_outcome', 'later_mrd_status', 'later_therapies',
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


def _status_kind(value):
    """Return 'blank', 'negative', 'positive', or 'invalid'.

    Exact lowercase matches derivation's ``normalize_mrd_status``; a legacy
    case/whitespace variant is an invalid conflict rather than silently
    skipped and later dropped by derivation.
    """
    if _blank(value):
        return 'blank'
    if value in ('negative', 'positive'):
        return value
    return 'invalid'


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


def _later_target_line(later_therapies, legacy_observation_lines):
    """The actual line a flat 3L+ legacy outcome belonged to."""
    observed = sorted(line for line in (legacy_observation_lines or ()) if line >= 3)
    if observed:
        return observed[0]
    numbers = []
    if isinstance(later_therapies, list):
        for entry in later_therapies:
            if not isinstance(entry, dict):
                continue
            number = entry.get('lineNumber', entry.get('line_number'))
            try:
                number = int(number)
            except (TypeError, ValueError):
                continue
            if number >= 3:
                numbers.append(number)
    if numbers:
        return min(numbers)
    return 3


def _record_status_conflict(record_status, existing_status, person_id, line_number):
    if _status_kind(record_status) in ('blank', 'negative'):
        return False
    if line_number < 3:
        return True
    # A flat later status may belong to another later line; do not treat that
    # line's positive status as a conflict for a different later line.
    for (other_person_id, other_line), rows in existing_status.items():
        if (other_person_id == person_id and other_line >= 3
                and other_line != line_number
                and any(_status_kind(value) not in ('blank', 'negative')
                        for _pk, value, _event in rows)):
            return False
    return True


def _existing_status_index(apps, alias, person_ids):
    """(person_id, line) -> [(pk, value_as_string, observation_event_id), ...]."""
    person_ids = sorted({pid for pid in person_ids if pid is not None})
    if not person_ids:
        return {}
    Observation = apps.get_model('omop_core', 'Observation')
    rows = Observation.objects.using(alias).filter(
        person_id__in=person_ids,
        is_erroneous=False,
        confidence__isnull=True,
        observation_source_value__startswith='LOT-',
        observation_source_value__endswith='-mrd-status',
    ).values_list(
        'pk', 'person_id', 'observation_source_value', 'value_as_string',
        'observation_event_id',
    )
    index = {}
    for pk, person_id, source, value, event_id in rows:
        line = _parse_line(source, 'mrd-status')
        if line is not None:
            index.setdefault((person_id, line), []).append((pk, value, event_id))
    return index


def _target_record(person_id, row, existing_status, legacy_observation_lines):
    """Return (updates, migrated_slots, conflicts, targets) for one record."""
    (
        lines_count,
        first_therapy, first_outcome, first_mrd,
        second_therapy, second_outcome, second_mrd,
        later_therapy, later_outcome, later_mrd, later_therapies,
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
    targets = []
    for index, outcome in enumerate(outcomes):
        if not _is_legacy(outcome):
            continue
        destination = mrds[index]
        if _blank(destination):
            if index < 2:
                line = index + 1
            else:
                line = _later_target_line(
                    later_therapies, legacy_observation_lines.get(person_id))
            status_rows = existing_status.get((person_id, line), ())
            if any(_status_kind(value) not in ('blank', 'negative')
                   for _pk, value, _event in status_rows):
                conflicts += 1
                continue
            new_mrds[index] = 'negative'
            new_outcomes[index] = None
            updates[MRD_FIELDS[index]] = 'negative'
            updates[OUTCOME_FIELDS[index]] = None
            migrated_slots += 1
            targets.append((person_id, line, 'negative'))
        elif _status_kind(destination) == 'negative':
            if index < 2:
                line = index + 1
            else:
                line = _later_target_line(
                    later_therapies, legacy_observation_lines.get(person_id))
            status_rows = existing_status.get((person_id, line), ())
            if any(_status_kind(value) not in ('blank', 'negative')
                   for _pk, value, _event in status_rows):
                conflicts += 1
                continue
            new_outcomes[index] = None
            updates[OUTCOME_FIELDS[index]] = None
            migrated_slots += 1
            targets.append((person_id, line, 'negative'))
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
    return updates, migrated_slots, conflicts, targets


def _retire_outcome(Observation, alias, obs):
    return (
        Observation.objects.using(alias)
        .filter(
            pk=obs.pk,
            is_erroneous=False,
            observation_source_value=obs.observation_source_value,
            value_as_string=obs.value_as_string,
        )
        .update(is_erroneous=True, erroneous_reason=ERRONEOUS_REASON)
    )


def _legacy_outcome_observations(apps, alias, person_ids):
    Observation = apps.get_model('omop_core', 'Observation')
    qs = Observation.objects.using(alias).filter(
        is_erroneous=False,
        confidence__isnull=True,
        observation_source_value__startswith='LOT-',
        observation_source_value__endswith='-outcome',
    )
    if person_ids is not None:
        qs = qs.filter(person_id__in=person_ids)
    result = []
    for obs in qs.order_by('pk').iterator(chunk_size=500):
        if not _is_legacy(obs.value_as_string):
            continue
        line = _parse_line(obs.observation_source_value, 'outcome')
        if line is not None:
            result.append((obs, line))
    return result


def _legacy_record_rows(apps, alias, person_ids):
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    qs = PatientRecord.objects.using(alias).filter(
        (~Q(first_line_outcome__isnull=True) & ~Q(first_line_outcome=''))
        | (~Q(second_line_outcome__isnull=True) & ~Q(second_line_outcome=''))
        | (~Q(later_outcome__isnull=True) & ~Q(later_outcome=''))
    )
    if person_ids is not None:
        qs = qs.filter(person_id__in=person_ids)
    return qs


def _apply_legacy_mrd(apps, alias, person_ids, *, allocate_observations=True):
    Observation = apps.get_model('omop_core', 'Observation')
    Concept = apps.get_model('omop_core', 'Concept')
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')

    legacy_observations = _legacy_outcome_observations(apps, alias, person_ids)
    legacy_observation_lines = {}
    for obs, line in legacy_observations:
        legacy_observation_lines.setdefault(obs.person_id, set()).add(line)

    record_qs = _legacy_record_rows(apps, alias, person_ids)
    record_ids = list(record_qs.values_list('person_id', flat=True))
    person_ids_for_status = set(record_ids) | {
        obs.person_id for obs, _line in legacy_observations
    }
    existing_status = _existing_status_index(apps, alias, person_ids_for_status)

    record_stats = {
        'record_rows': 0,
        'record_migrated_rows': 0,
        'record_migrated_slots': 0,
        'record_conflicts': 0,
        'rederived_status': 0,
        'skipped_rows': 0,
        'targets': [],
    }
    for pk, person_id, *raw_row in record_qs.values_list(
            'pk', 'person_id', *RECORD_FIELDS).iterator(chunk_size=500):
        current = tuple(raw_row)
        if not any(_is_legacy(value) for value in (
                current[2], current[5], current[8])):
            continue
        record_stats['record_rows'] += 1
        final_conflicts = 0
        completed = False
        for _attempt in range(MAX_ATTEMPTS):
            updates, slots, conflicts, targets = _target_record(
                person_id, current, existing_status, legacy_observation_lines)
            final_conflicts = conflicts
            if not updates:
                completed = True
                break
            updated = (
                PatientRecord.objects.using(alias)
                .filter(pk=pk, **dict(zip(RECORD_FIELDS, current)))
                .update(**updates)
            )
            if updated:
                record_stats['record_migrated_rows'] += 1
                record_stats['record_migrated_slots'] += slots
                if 'treatment_refractory_status' in updates:
                    record_stats['rederived_status'] += 1
                record_stats['targets'].extend(targets)
                completed = True
                break
            fresh = (
                PatientRecord.objects.using(alias)
                .filter(pk=pk).values_list(*RECORD_FIELDS).first()
            )
            if fresh is None:
                completed = True
                break
            current = tuple(fresh)
        if completed:
            record_stats['record_conflicts'] += final_conflicts
        else:
            record_stats['skipped_rows'] += 1

    observation_stats = {
        'observation_rows': 0,
        'observation_migrated': 0,
        'observation_cleared_outcomes': 0,
        'observation_conflicts': 0,
    }
    record_statuses = {}
    if legacy_observations:
        obs_person_ids = {obs.person_id for obs, _line in legacy_observations}
        for row in PatientRecord.objects.using(alias).filter(
                person_id__in=obs_person_ids).values(
                'person_id', 'first_line_mrd_status',
                'second_line_mrd_status', 'later_mrd_status'):
            record_statuses[row['person_id']] = row

    no_match = (
        Concept.objects.using(alias).filter(concept_id=0)
        .values_list('concept_id', flat=True).first()
    )
    for obs, line_number in legacy_observations:
        observation_stats['observation_rows'] += 1
        record_status = record_statuses.get(obs.person_id, {}).get(
            'first_line_mrd_status' if line_number == 1 else
            'second_line_mrd_status' if line_number == 2 else
            'later_mrd_status')
        if _record_status_conflict(
                record_status, existing_status, obs.person_id, line_number):
            observation_stats['observation_conflicts'] += 1
            continue
        rows = existing_status.get((obs.person_id, line_number), [])
        kinds = [(_status_kind(value), pk, value)
                 for pk, value, _event in rows]
        if any(kind not in ('blank', 'negative') for kind, _pk, _value in kinds):
            observation_stats['observation_conflicts'] += 1
            continue
        negative_rows = [item for item in kinds if item[0] == 'negative']
        if negative_rows:
            cleared = _retire_outcome(Observation, alias, obs)
            if cleared:
                observation_stats['observation_migrated'] += 1
                observation_stats['observation_cleared_outcomes'] += 1
            continue
        blank_rows = [item for item in kinds if item[0] == 'blank']
        if blank_rows:
            _kind, blank_pk, old_value = blank_rows[0]
            updated = (
                Observation.objects.using(alias)
                .filter(
                    pk=blank_pk, is_erroneous=False,
                    value_as_string=old_value,
                )
                .update(value_as_string='negative')
            )
            if not updated:
                observation_stats['observation_conflicts'] += 1
                continue
            existing_status[(obs.person_id, line_number)] = [
                (pk, 'negative', event)
                if pk == blank_pk else (pk, value, event)
                for pk, value, event in rows
            ]
            cleared = _retire_outcome(Observation, alias, obs)
            observation_stats['observation_migrated'] += 1
            if cleared:
                observation_stats['observation_cleared_outcomes'] += 1
            continue

        destination_source = f'LOT-{line_number}-mrd-status'
        updates = {
            'observation_source_value': destination_source,
            'value_as_string': 'negative',
        }
        if no_match is not None:
            updates['observation_concept_id'] = no_match
        updated = (
            Observation.objects.using(alias)
            .filter(
                pk=obs.pk,
                is_erroneous=False,
                observation_source_value=obs.observation_source_value,
                value_as_string=obs.value_as_string,
                observation_event_id=obs.observation_event_id,
            )
            .update(**updates)
        )
        if updated:
            observation_stats['observation_migrated'] += 1
            existing_status[(obs.person_id, line_number)] = [
                *rows, (obs.pk, 'negative', obs.observation_event_id),
            ]
        else:
            observation_stats['observation_conflicts'] += 1

    created = _create_missing_status_observations(
        apps, alias, record_stats.pop('targets'),
        allocate=allocate_observations)
    return {**record_stats, **observation_stats,
            'created_observations': created}


def _create_missing_status_observations(apps, alias, targets, *, allocate=True):
    if not targets:
        return 0
    Observation = apps.get_model('omop_core', 'Observation')
    Concept = apps.get_model('omop_core', 'Concept')
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')

    deduped = []
    seen = set()
    for person_id, line, status in targets:
        key = (person_id, line, status)
        if key not in seen:
            seen.add(key)
            deduped.append(key)
    person_ids = sorted({person_id for person_id, _line, _status in deduped})
    current_status = _existing_status_index(apps, alias, person_ids)
    record_dates = {}
    for row in PatientRecord.objects.using(alias).filter(
            person_id__in=person_ids).values(
            'person_id', 'first_line_date', 'second_line_date', 'later_date',
            'updated_at'):
        record_dates[row['person_id']] = row

    repaired = 0
    new_defs = []
    for person_id, line, status in deduped:
        rows = list(current_status.get((person_id, line), []))
        kinds = [(_status_kind(value), pk, value) for pk, value, _event in rows]
        if any(kind not in ('blank', 'negative') for kind, _pk, _value in kinds):
            continue
        if any(kind == 'negative' for kind, _pk, _value in kinds):
            continue
        if rows:
            _kind, pk, old_value = next(item for item in kinds if item[0] == 'blank')
            updated = (
                Observation.objects.using(alias)
                .filter(pk=pk, is_erroneous=False, value_as_string=old_value)
                .update(value_as_string=status)
            )
            if updated:
                repaired += 1
                current_status[(person_id, line)] = [
                    (row_pk, status, event) if row_pk == pk
                    else (row_pk, value, event)
                    for row_pk, value, event in rows
                ]
            continue
        new_defs.append((person_id, line, status))

    if not new_defs:
        return repaired
    no_match = (
        Concept.objects.using(alias).filter(concept_id=0).first()
    )
    if no_match is None:
        raise RuntimeError(
            'Concept 0 (No matching concept) is required to preserve '
            'migrated legacy MRD status observations; migration 0426 aborted.'
        )
    if not allocate:
        return repaired + len(new_defs)
    type_concept = (
        Concept.objects.using(alias).filter(concept_id=32817).first()
        or no_match
    )
    from omop_core.services.pk import next_pk_batch
    ids = next_pk_batch(Observation, 'observation_id', len(new_defs))
    rows = []
    for observation_id, (person_id, line, status) in zip(ids, new_defs):
        dates = record_dates.get(person_id, {})
        when = dates.get(
            'first_line_date' if line == 1 else
            'second_line_date' if line == 2 else
            'later_date')
        if when is None and dates.get('updated_at') is not None:
            when = dates['updated_at'].date()
        rows.append(Observation(
            observation_id=observation_id,
            person_id=person_id,
            observation_concept_id=no_match.concept_id,
            observation_date=when or date.today(),
            observation_type_concept_id=type_concept.concept_id,
            value_as_string=status,
            observation_source_value=f'LOT-{line}-mrd-status',
            observation_event_id=None,
            confidence=None,
            is_erroneous=False,
        ))
    if rows:
        # bulk_create deliberately bypasses the post_save refresh signal: a
        # data migration must not re-derive (and clear) the record it is
        # migrating while it is still writing.
        Observation.objects.using(alias).bulk_create(rows, batch_size=500)
    return repaired + len(rows)


def migrate_legacy_mrd(apps, alias, *, dry_run=False, person_ids=None):
    """Run both migration halves atomically and return aggregate counters."""
    with transaction.atomic(using=alias):
        stats = _apply_legacy_mrd(
            apps, alias, person_ids, allocate_observations=not dry_run)
        if dry_run:
            # Preview counts match the real run without allocating Observation
            # ids or writing lasting data.
            transaction.set_rollback(True, using=alias)
        return stats


def forwards(apps, schema_editor):
    alias = schema_editor.connection.alias
    stats = migrate_legacy_mrd(apps, alias)
    print(
        f"  #6151: {stats['record_rows']} PatientRecord row(s) with legacy MRD "
        f"outcome(s): {stats['record_migrated_slots']} line slot(s) on "
        f"{stats['record_migrated_rows']} row(s) moved to *_mrd_status='negative' "
        f"(outcome cleared); {stats['record_conflicts']} conflicting record "
        f"slot(s) kept; {stats['observation_rows']} legacy LOT-N-outcome "
        f"Observation(s): {stats['observation_migrated']} migrated; "
        f"{stats['observation_conflicts']} observation conflict(s) kept; "
        f"{stats['created_observations']} missing line status observation(s) "
        f"created/repaired; {stats['rederived_status']} refractory status(es) "
        f"re-derived; {stats['skipped_rows']} record(s) skipped after retry."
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
