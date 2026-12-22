"""Load the wearable mapping rows a database is missing; never touch one it has (#3317).

Run on every deploy (scripts/prepare-deployment.sh). The wearable seeders'
lists are the single source of which rows exist; this finds the ones the
database lacks and has the seeders create just those, so a row added to a seed
reaches staging and production at the next deploy, with no migration and no
command run by hand.

What it will not do:

- Change a row a person or a seed wrote. A curator's edit, approval, rejection,
  destination or status stays as it is; a seeder run with ``--create-only`` or
  without ``--update-seeded`` writes nothing but new rows, with one exception.

The exception (#3373): a code a device import queued before its seed row
existed. A sync can store a metric before the deploy that brings its seed row;
the import queues the code itself, proposed and with no destination, and the row
then "exists". Left alone it never got a destination and every reading of the
metric stayed unresolved. While nobody has touched such a row (no proposer,
reviewer, curator's save or note, still the import's stamp) the device seeder
makes it the seed row: the seed's destination and status, and an approved one's
stored readings are re-pointed and their holders' records derived. Reported as
"adopted". Only the device seeder does this; a code another seeder owns that an
import queued first is still left for a curator.

It also will not:

- Create a row whose proposed concept is not loaded. It is reported as waiting,
  and the next run (or the vocabulary load, which runs the device seed) adds it
  once the concept is there. A missing optional vocabulary is never an error.

Exit codes:

- normal run: 0 when it finished, whether or not rows are waiting for a concept;
  non-zero only when a seeder failed (a database error), and then nothing it
  was writing is kept (each seeder is one transaction).
- ``--check`` (writes nothing): 0 when no row is missing that a run would load
  or adopt and every code the ingest paths can emit has a seed row; 1 otherwise. Rows
  that wait for an unloaded concept are listed as warnings and do not fail the
  check, unless ``--strict`` is given.
"""

import sys

from django.core.management import call_command
from django.core.management.base import BaseCommand

from omop_core.services import wearable_mapping_seeds as seeds

SEEDER_OPTIONS = {
    'seed_wearable_device_mappings': {'create_only': True},
    'seed_openwearables_mappings': {'skip_unresolved': True},
    'seed_hl7_phr_mappings': {'skip_unresolved': True},
}


def _describe(row):
    target = f'{row.target[0]}:{row.target[1]}' if row.target else 'no proposed concept'
    return f'{row.vocabulary}:{row.code} -> {target} ({row.seeder})'


class Command(BaseCommand):
    help = ('Load the wearable mapping rows that are missing, and only those; '
            'existing rows are never changed. --check reports without writing.')

    def add_arguments(self, parser):
        parser.add_argument(
            '--check', action='store_true',
            help='Write nothing. List the missing rows and any code ingest can emit '
                 'that no seed holds; exit 1 if a run would load rows or a code is uncovered.')
        parser.add_argument(
            '--strict', action='store_true',
            help='With --check, also exit 1 for rows waiting on a concept that is not loaded.')

    def handle(self, **options):
        uncovered = seeds.uncovered_codes()
        loadable, waiting = seeds.missing_rows()
        queued = seeds.import_queued()

        for vocabulary, code in uncovered:
            self.stderr.write(self.style.ERROR(
                f'No seed row for {vocabulary}:{code}, a code the ingest paths can emit: add it to '
                'the wearable seeders (not to a migration).'))
        for row in waiting:
            self.stdout.write(self.style.WARNING(
                f'  waiting, concept not loaded: {_describe(row)}'))

        if options['check']:
            for row in loadable:
                self.stdout.write(self.style.ERROR(f'  missing: {_describe(row)}'))
            for row in queued:
                self.stdout.write(self.style.ERROR(
                    f'  queued by an import, not yet the seed\'s row: {_describe(row)}'))
            self.stdout.write(
                f'{len(loadable)} missing, {len(queued)} queued by an import, '
                f'{len(waiting)} waiting for a concept, '
                f'{len(uncovered)} emitted codes without a seed row.')
            if loadable or queued or uncovered or (options['strict'] and waiting):
                sys.exit(1)
            return

        for row in loadable:
            self.stdout.write(f'  to create: {_describe(row)}')
        for row in queued:
            self.stdout.write(f'  to adopt (queued by an import): {_describe(row)}')
        for seeder in seeds.SEEDERS:
            call_command(seeder, verbosity=0, **SEEDER_OPTIONS[seeder])

        still_loadable, still_waiting = seeds.missing_rows()
        left = {row.key for row in still_loadable} | {row.key for row in still_waiting}
        created = [row for row in loadable if row.key not in left]
        for row in created:
            self.stdout.write(self.style.SUCCESS(f'  created: {_describe(row)}'))
        still_queued = {row.key for row in seeds.import_queued()}
        adopted = [row for row in queued if row.key not in still_queued]
        for row in adopted:
            self.stdout.write(self.style.SUCCESS(f'  adopted: {_describe(row)}'))
        self.stdout.write(
            f'Wearable mappings: {len(created)} created, {len(adopted)} adopted, '
            f'{len(still_waiting)} waiting for a concept, {len(still_loadable)} still missing.')
        if still_loadable:
            self.stderr.write(self.style.WARNING(
                'Some rows a run should load are still missing: ' + ', '.join(
                    f'{row.vocabulary}:{row.code}' for row in still_loadable)))
