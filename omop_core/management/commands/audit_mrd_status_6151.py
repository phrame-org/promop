"""Read-only audit of legacy MRD outcome data before/after #6151 migration.

    python manage.py audit_mrd_status_6151 [--patient-ids 1,2]

Counts legacy MRD outcomes in PatientRecord columns and LOT-N-outcome
Observations, including destination conflicts that the migration leaves
untouched (a non-negative status field/observation). Writes nothing; safe
against any database.
"""
import importlib

from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import connection


def _migration():
    return importlib.import_module(
        'omop_core.migrations.0426_migrate_legacy_mrd_6151')


class Command(BaseCommand):
    help = 'Audit legacy MRD outcome rows and conflicts (#6151), read-only.'

    def add_arguments(self, parser):
        parser.add_argument('--patient-ids', default='',
                            help='Comma-separated Person IDs (default: all).')

    def handle(self, *args, **options):
        from omop_core.models import PatientRecord

        migration = _migration()
        alias = connection.alias
        ids = sorted({
            int(value) for value in options['patient_ids'].split(',')
            if value.strip()
        })
        person_ids = ids or None

        legacy_observations = migration._legacy_outcome_observations(
            apps, alias, person_ids)
        obs_person_ids = {obs.person_id for obs, _line in legacy_observations}
        record_rows = list(
            migration._legacy_record_rows(apps, alias, person_ids)
            .values_list(
                'person_id', 'first_line_outcome', 'first_line_mrd_status',
                'second_line_outcome', 'second_line_mrd_status',
                'later_outcome', 'later_mrd_status', 'later_therapies',
            )
        )
        record_rows = [
            row for row in record_rows
            if any(migration._is_legacy(value) for value in (
                row[1], row[3], row[5]))
        ]
        person_ids_for_status = (
            {row[0] for row in record_rows} | obs_person_ids)
        existing_status = migration._existing_status_index(
            apps, alias, person_ids_for_status)
        legacy_lines = {}
        for obs, line in legacy_observations:
            legacy_lines.setdefault(obs.person_id, set()).add(line)

        rows = slots = conflicts = 0
        by_slot = {field: 0 for field in migration.OUTCOME_FIELDS}
        for row in record_rows:
            (person_id, first_outcome, first_mrd, second_outcome, second_mrd,
             later_outcome, later_mrd, later_therapies) = row
            rows += 1
            outcomes = (first_outcome, second_outcome, later_outcome)
            mrds = (first_mrd, second_mrd, later_mrd)
            for index, outcome in enumerate(outcomes):
                if not migration._is_legacy(outcome):
                    continue
                slots += 1
                by_slot[migration.OUTCOME_FIELDS[index]] += 1
                destination = mrds[index]
                if not migration._blank(destination):
                    if migration._status_kind(destination) != 'negative':
                        conflicts += 1
                        continue
                if index < 2:
                    line = index + 1
                else:
                    line = migration._later_target_line(
                        later_therapies, legacy_lines.get(person_id))
                status_rows = existing_status.get((person_id, line), ())
                if any(migration._status_kind(value) not in ('blank', 'negative')
                       for _pk, value, _event in status_rows):
                    conflicts += 1

        record_statuses = {}
        if legacy_observations:
            for row in PatientRecord.objects.filter(
                    person_id__in=obs_person_ids).values(
                    'person_id', 'first_line_mrd_status',
                    'second_line_mrd_status', 'later_mrd_status',
                    'later_therapies'):
                record_statuses[row['person_id']] = row
        observation_conflicts = 0
        for obs, line_number in legacy_observations:
            record_row = record_statuses.get(obs.person_id, {})
            record_status = record_row.get(
                'first_line_mrd_status' if line_number == 1 else
                'second_line_mrd_status' if line_number == 2 else
                'later_mrd_status')
            flat_later_line = migration._later_target_line(
                record_row.get('later_therapies'),
                legacy_lines.get(obs.person_id))
            rows_existing = existing_status.get((obs.person_id, line_number), ())
            if (migration._record_status_conflict(
                    record_status, line_number,
                    flat_later_line=flat_later_line)
                    or any(migration._status_kind(value) not in ('blank', 'negative')
                           for _pk, value, _event in rows_existing)):
                observation_conflicts += 1

        self.stdout.write(f'PatientRecord legacy MRD rows: {rows}')
        self.stdout.write(f'PatientRecord legacy MRD line slots: {slots}')
        for field, count in by_slot.items():
            self.stdout.write(f'  {field}: {count}')
        self.stdout.write(
            f'Conflicting PatientRecord slot(s) kept: {conflicts}')
        self.stdout.write(
            f'Legacy MRD LOT-N-outcome observations: {len(legacy_observations)}; '
            f'conflicting observation destination(s) kept: {observation_conflicts}')
