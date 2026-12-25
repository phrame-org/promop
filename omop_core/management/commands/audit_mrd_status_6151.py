"""Read-only audit of legacy MRD outcome data before/after #6151 migration.

    python manage.py audit_mrd_status_6151 [--patient-ids 1,2]

Counts legacy MRD outcomes in PatientRecord columns and LOT-N-outcome
Observations, including destination conflicts that the migration leaves
untouched. Writes nothing; safe against any database.
"""
import importlib

from django.apps import apps
from django.core.management.base import BaseCommand
from django.db.models import Q

from omop_core.services.mrd_status import MRD_OUTCOME_FIELDS, MRD_STATUS_FIELDS


def _migration():
    return importlib.import_module(
        'omop_core.migrations.0426_migrate_legacy_mrd_6151')


class Command(BaseCommand):
    help = 'Audit legacy MRD outcome rows and conflicts (#6151), read-only.'

    def add_arguments(self, parser):
        parser.add_argument('--patient-ids', default='',
                            help='Comma-separated Person IDs (default: all).')

    def handle(self, *args, **options):
        from omop_core.models import Observation, PatientRecord

        migration = _migration()
        ids = sorted({
            int(value) for value in options['patient_ids'].split(',')
            if value.strip()
        })
        person_ids = ids or None

        qs = PatientRecord.objects.filter(
            Q(first_line_outcome__in=migration.LEGACY_MRD_OUTCOMES)
            | Q(second_line_outcome__in=migration.LEGACY_MRD_OUTCOMES)
            | Q(later_outcome__in=migration.LEGACY_MRD_OUTCOMES)
        )
        if person_ids is not None:
            qs = qs.filter(person_id__in=person_ids)
        rows = slots = conflicts = 0
        by_slot = {field: 0 for field in MRD_OUTCOME_FIELDS}
        for values in qs.values_list(
                'id', 'first_line_outcome', 'first_line_mrd_status',
                'second_line_outcome', 'second_line_mrd_status',
                'later_outcome', 'later_mrd_status').iterator(chunk_size=500):
            rows += 1
            for index, (outcome_field, status_field) in enumerate(zip(
                    MRD_OUTCOME_FIELDS, MRD_STATUS_FIELDS)):
                outcome = values[1 + index * 2]
                status = values[2 + index * 2]
                if not migration._is_legacy(outcome):
                    continue
                slots += 1
                by_slot[outcome_field] += 1
                if not migration._blank(status) and status != 'negative':
                    conflicts += 1

        obs_qs = Observation.objects.filter(
            is_erroneous=False,
            confidence__isnull=True,
            observation_source_value__startswith='LOT-',
            observation_source_value__endswith='-outcome',
        )
        if person_ids is not None:
            obs_qs = obs_qs.filter(person_id__in=person_ids)
        obs_rows = obs_legacy = 0
        for value in obs_qs.values_list('value_as_string', flat=True).iterator(chunk_size=500):
            obs_rows += 1
            if migration._is_legacy(value):
                obs_legacy += 1

        self.stdout.write(f'PatientRecord legacy MRD rows: {rows}')
        self.stdout.write(f'PatientRecord legacy MRD line slots: {slots}')
        for field, count in by_slot.items():
            self.stdout.write(f'  {field}: {count}')
        self.stdout.write(
            f'Conflicting PatientRecord slot(s) kept: {conflicts}')
        self.stdout.write(
            f'LOT-N-outcome observations scanned: {obs_rows}; '
            f'legacy MRD outcome observations: {obs_legacy}')
