"""
Management command: benchmark_projection_costs

What the PatientRecord projection costs to keep, beside what it saves on a
read. benchmark_trial_eligibility times the read; this command times the rest:

    1. Reads of the 20 trial-eligibility fields, four ways, interleaved:
         projection, Django ORM      PatientRecord.objects...values(...).get()
         projection, bare SQL        SELECT ... FROM patient_record WHERE person_id = %s
         materialized view, bare SQL SELECT ... FROM <view> WHERE person_id = %s
         raw OMOP, Django ORM        the correlated-subquery query, per patient
       The first two read the same row of the same table. They differ by what
       the client does: the ORM builds and compiles a query and maps the row,
       the bare statement does neither. A materialized view can only be
       compared with the bare statement, so both are reported.
    2. Re-derivation: refresh_patient_record() per patient, the write the
       projection pays when a patient's OMOP facts change.
    3. A materialized view of the raw eligibility query over the cohort: the
       time to build and to refresh it. It holds the query's 20 columns as
       SQL returns them: no unit conversion, disease title or derived field,
       and it refreshes for every patient at once. Its refresh time is not
       comparable with re-derivation, which rebuilds every PatientRecord field
       for one patient.
    4. Storage: the patient_record table against the OMOP clinical tables.
    5. Break-even: reads of one patient per re-derivation at which the
       projection has repaid its write.

The command WRITES: it re-derives every record in the cohort and creates, then
drops, a materialized view. It refuses a database that is not on this machine,
or whose name does not have "bench" or "test" as a word, unless --allow-remote is
given: a deployment reached through a proxy answers on localhost too.

Usage:
    python manage.py benchmark_projection_costs --org-slugs synthea-mm --repeat 5 --output costs.json
"""
import json
import random
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from omop_core.management.commands.benchmark_trial_eligibility import (
    TRIAL_ELIGIBILITY_FIELDS,
    _cohort_person_ids,
    _fetch_omop_trial_row,
    _fetch_patient_record_trial_row,
    _speedup,
    _stats,
    is_benchmark_database,
    environment,
    omop_trial_queryset,
)
from omop_core.models import PatientRecord, Person
from omop_core.services.patient_record_service import refresh_patient_record

VIEW_NAME = 'promop_bench_trial_eligibility_mv'
OMOP_CLINICAL_TABLES = (
    'person', 'condition_occurrence', 'drug_exposure', 'measurement', 'observation',
    'procedure_occurrence', 'episode', 'episode_event',
)


def _is_local_database():
    """A benchmark or test database on this machine (see ``is_benchmark_database``)."""
    return is_benchmark_database()


def _projection_sql():
    columns = ', '.join(
        connection.ops.quote_name(PatientRecord._meta.get_field(name).column)
        for name in TRIAL_ELIGIBILITY_FIELDS
    )
    table = connection.ops.quote_name(PatientRecord._meta.db_table)
    return f'SELECT {columns} FROM {table} WHERE person_id = %s'  # nosec B608


def _read_sql(sql):
    def read(person_id):
        with connection.cursor() as cursor:
            cursor.execute(sql, [person_id])
            return cursor.fetchone()
    return read


def _relation_bytes(tables):
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT COALESCE(SUM(pg_total_relation_size(to_regclass(name))), 0) '
            'FROM unnest(%s::text[]) AS name WHERE to_regclass(name) IS NOT NULL',
            [list(tables)],
        )
        return int(cursor.fetchone()[0])


class Command(BaseCommand):
    help = (
        'Time what the PatientRecord projection costs: re-derivation, a materialized-view '
        'alternative, bare-SQL reads, storage and the break-even read count.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--org-slugs', default='synthea-mm',
                            help='Comma-separated organization slugs to scope the cohort to.')
        parser.add_argument('--person-ids', default='',
                            help='Comma-separated person_ids — overrides --org-slugs.')
        parser.add_argument('--limit', type=int, default=None)
        parser.add_argument('--repeat', type=int, default=5,
                            help='Timed read passes over the cohort, and timed view refreshes.')
        parser.add_argument('--seed', type=int, default=None,
                            help='Seed for the interleaved read order. Default: new each run, recorded.')
        parser.add_argument('--skip-rederive', action='store_true',
                            help='Do not time refresh_patient_record (no record is written).')
        parser.add_argument('--allow-remote', action='store_true',
                            help='Run against a database that is not a local benchmark or test database.')
        parser.add_argument('--output', default='', help='Write the results as JSON to this path.')

    def handle(self, *args, **options):
        if not _is_local_database() and not options['allow_remote']:
            raise CommandError(
                'This command re-derives records and creates a materialized view. The configured database '
                'is not a benchmark or test database on this machine; pass --allow-remote if that is intended.'
            )
        org_slugs = [s.strip() for s in options['org_slugs'].split(',') if s.strip()]
        person_ids = _cohort_person_ids(org_slugs, options['person_ids'], options['limit'])
        # Every step reads or rebuilds a record, so a person without one is not in the cohort.
        with_record = set(PatientRecord.objects.filter(person_id__in=person_ids)
                          .values_list('person_id', flat=True))
        person_ids = [pid for pid in person_ids if pid in with_record]
        if not person_ids:
            raise CommandError('No matching patients found for the given cohort.')
        repeat = max(1, options['repeat'])
        seed = options['seed'] if options['seed'] is not None else random.SystemRandom().randrange(2 ** 31)
        rng = random.Random(seed)
        env = environment()
        if env['debug']:
            self.stderr.write(self.style.WARNING('DEBUG is on: query recording skews every timing here.'))
        self.stdout.write(f'{len(person_ids)} patient(s), {repeat} pass(es), seed {seed}')

        result = {
            'patients': len(person_ids), 'repeat': repeat, 'seed': seed,
            'org_slugs': org_slugs, 'criteria_fields': TRIAL_ELIGIBILITY_FIELDS, 'environment': env,
        }

        if not options['skip_rederive']:
            result['rederivation'] = self._rederive(person_ids)

        view = connection.ops.quote_name(VIEW_NAME)
        with connection.cursor() as cursor:
            cursor.execute(f'DROP MATERIALIZED VIEW IF EXISTS {view}')
        try:
            result['materialized_view'] = self._build_view(view, person_ids, repeat)
            result['reads'] = self._reads(view, person_ids, repeat, rng)
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f'DROP MATERIALIZED VIEW IF EXISTS {view}')

        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_relation_size(%s::regclass)', [PatientRecord._meta.db_table])
            heap = int(cursor.fetchone()[0])
        result['storage_bytes'] = {
            'patient_record_rows': heap,
            'patient_record': _relation_bytes([PatientRecord._meta.db_table]),
            'omop_clinical_tables': _relation_bytes(OMOP_CLINICAL_TABLES),
        }
        self.stdout.write(
            f'\nStorage: patient_record {heap / 1024 ** 2:.1f} MB of rows, '
            f'{result["storage_bytes"]["patient_record"] / 1024 ** 2:.1f} MB with indexes and '
            f'out-of-line values; OMOP clinical tables with indexes '
            f'{result["storage_bytes"]["omop_clinical_tables"] / 1024 ** 2:.1f} MB. Re-derivation '
            f'leaves dead rows until vacuum, so the first figure grows between vacuums.'
        )

        result['break_even'] = self._break_even(result)
        if options['output']:
            with open(options['output'], 'w') as handle:
                json.dump(result, handle, indent=2)
            self.stdout.write(self.style.SUCCESS(f'\nResults written to {options["output"]}'))

    def _rederive(self, person_ids):
        people = Person.objects.in_bulk(person_ids)
        samples = []
        started = time.perf_counter()
        for pid in person_ids:
            person = people.get(pid)
            if person is None:
                continue
            t0 = time.perf_counter()
            refresh_patient_record(person)
            samples.append(time.perf_counter() - t0)
        wall = time.perf_counter() - started
        stats = _stats(samples)
        stats['total_s'] = round(wall, 1)
        self.stdout.write(self.style.SUCCESS(
            f'\nRe-derivation (refresh_patient_record, one patient): {stats}'
        ))
        return stats

    def _build_view(self, view, person_ids, repeat):
        sql, params = omop_trial_queryset().filter(person_id__in=person_ids).query.sql_with_params()
        with connection.cursor() as cursor:
            t0 = time.perf_counter()
            cursor.execute(f'CREATE MATERIALIZED VIEW {view} AS {sql}', params)
            create_s = time.perf_counter() - t0
            # The view holds the query's own columns; person_id is not one of them.
            cursor.execute('SELECT 1 FROM pg_attribute WHERE attrelid = %s::regclass AND attname = %s',
                           [VIEW_NAME, 'person_id'])
            if cursor.fetchone() is None:
                raise CommandError('The raw OMOP query no longer selects person_id; the view cannot be keyed.')
            cursor.execute(f'CREATE UNIQUE INDEX {VIEW_NAME}_person ON {view} (person_id)')
            refreshes = []
            for _ in range(repeat):
                t0 = time.perf_counter()
                cursor.execute(f'REFRESH MATERIALIZED VIEW {view}')
                refreshes.append(time.perf_counter() - t0)
            cursor.execute('SELECT pg_total_relation_size(%s::regclass)', [VIEW_NAME])
            size = int(cursor.fetchone()[0])
        refresh = _stats(refreshes)
        stats = {
            'create_s': round(create_s, 3),
            'refresh_median_s': round(refresh['median_ms'] / 1000, 3),
            'refresh_min_s': round(refresh['min_ms'] / 1000, 3),
            'refresh_max_s': round(refresh['max_ms'] / 1000, 3),
            'refreshes': len(refreshes),
            'bytes': size,
            'columns': 'the raw query\'s columns as SQL returns them; no derivation',
        }
        self.stdout.write(self.style.SUCCESS(
            f'\nMaterialized view over {len(person_ids)} patient(s): build {stats["create_s"]} s; '
            f'full refresh median {stats["refresh_median_s"]} s over {stats["refreshes"]} '
            f'(min {stats["refresh_min_s"]}, max {stats["refresh_max_s"]})'
        ))
        return stats

    def _reads(self, view, person_ids, repeat, rng):
        paths = {
            'projection_orm': _fetch_patient_record_trial_row,
            'projection_sql': _read_sql(_projection_sql()),
            'materialized_view_sql': _read_sql(f'SELECT * FROM {view} WHERE person_id = %s'),  # nosec B608
            'raw_omop_orm': _fetch_omop_trial_row,
        }
        missing = (PatientRecord.DoesNotExist, Person.DoesNotExist)
        for pid in person_ids:      # warm-up, untimed
            for read in paths.values():
                try:
                    read(pid)
                except missing:
                    pass
        samples = {name: [] for name in paths}
        names = list(paths)
        for _ in range(repeat):
            visit = list(person_ids)
            rng.shuffle(visit)
            for pid in visit:
                rng.shuffle(names)
                for name in names:
                    try:
                        t0 = time.perf_counter()
                        paths[name](pid)
                        samples[name].append(time.perf_counter() - t0)
                    except missing:
                        continue
        stats = {name: _stats(values) for name, values in samples.items()}
        self.stdout.write('\nReads of the 20 fields for one patient (interleaved):')
        for name in paths:
            self.stdout.write(self.style.SUCCESS(f'  {name:24} {stats[name]}'))
        return stats

    def _break_even(self, result):
        reads, rederivation = result.get('reads') or {}, result.get('rederivation') or {}
        out = {}
        for key in ('mean_ms', 'median_ms'):
            saved = None
            if reads.get('raw_omop_orm', {}).get(key) and reads.get('projection_orm', {}).get(key):
                saved = reads['raw_omop_orm'][key] - reads['projection_orm'][key]
            cost = rederivation.get(key)
            out[key] = {
                'rederivation_ms': cost,
                'saved_per_read_ms': round(saved, 3) if saved is not None else None,
                'reads_to_break_even': round(cost / saved, 1) if cost and saved and saved > 0 else None,
            }
        speedup = _speedup(reads.get('projection_orm', {}), reads.get('raw_omop_orm', {}), 'mean_ms')
        out['read_speedup_mean'] = speedup
        if out['median_ms']['reads_to_break_even']:
            self.stdout.write(self.style.SUCCESS(
                f'\nBreak-even: one re-derivation ({out["median_ms"]["rederivation_ms"]} ms at the median) '
                f'is repaid after {out["median_ms"]["reads_to_break_even"]} reads of that patient '
                f'({out["median_ms"]["saved_per_read_ms"]} ms saved per read at the median; '
                f'{out["mean_ms"]["reads_to_break_even"]} reads on means)'
            ))
        return out
