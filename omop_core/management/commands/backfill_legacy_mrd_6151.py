"""Idempotent reconciliation for legacy MRD outcomes written after migration.

    python manage.py backfill_legacy_mrd_6151 [--dry-run] [--patient-ids 1,2]

Runs the same conditional, conflict-preserving migration logic as 0426 after
deploy. Repeat runs are no-ops once all unambiguous legacy rows have moved;
conflicting destinations are reported and left untouched. Reverse/no-op is the
migration's own: the old outcome cannot be reconstructed from a migrated value.
"""
import importlib

from django.apps import apps
from django.core.management.base import BaseCommand


def _migration():
    return importlib.import_module(
        'omop_core.migrations.0426_migrate_legacy_mrd_6151')


class Command(BaseCommand):
    help = 'Idempotently migrate legacy MRD outcomes to per-line MRD status (#6151).'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--patient-ids', default='',
                            help='Comma-separated Person IDs (default: all).')

    def handle(self, *args, **options):
        from django.db import connection

        migration = _migration()
        ids = sorted({
            int(value) for value in options['patient_ids'].split(',')
            if value.strip()
        })
        dry_run = options['dry_run']
        if dry_run:
            self.stdout.write(self.style.WARNING(
                'DRY RUN — no changes will be written.'))
        stats = migration.migrate_legacy_mrd(
            apps, connection.alias, dry_run=dry_run,
            person_ids=ids or None,
        )
        prefix = 'Would change' if dry_run else 'Changed'
        self.stdout.write(
            f"{prefix}: {stats['record_migrated_slots']} line slot(s) on "
            f"{stats['record_migrated_rows']} PatientRecord row(s); "
            f"{stats['observation_migrated']} LOT-N-outcome Observation(s); "
            f"{stats['created_observations']} missing line status "
            f"observation(s) created/repaired; "
            f"{stats['record_conflicts']} conflicting record slot(s) kept; "
            f"{stats['observation_conflicts']} observation conflict(s) kept; "
            f"{stats['rederived_status']} refractory status(es) re-derived; "
            f"{stats['skipped_rows']} record(s) skipped."
        )
