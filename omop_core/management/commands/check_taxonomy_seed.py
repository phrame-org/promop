"""Read-only baseline check for a fresh cb-v2 install.

The `fresh_migrate` CI leg applies every migration to an empty database. That
proves the graph runs, but not that the disease taxonomy seed is the one the
code expects. This command asserts the seed a fresh instance gets:

* the nine existing `Disease` natural keys;
* the seven seeded disease-category codes;
* every `SEED_DISEASE_FIELDS` `disease-tab-seed v1` field/disease pair
  (99 on current cb-v2: BC 31, CLL 21, FL 13, MCL 8, MM 26);
* the two breast attribute columns on the record and its provisional mirror,
  in both the models and the migrated database schema.

It writes nothing. Run it after `migrate` on a disposable database.
"""
from collections import Counter

from django.core.exceptions import FieldDoesNotExist
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection

from omop_core.models import (
    Disease,
    DiseaseCategoryChoice,
    FieldDiseaseMembership,
    PatientRecord,
    PatientRecordProvisional,
)
from omop_core.services import disease_profiles

# The nine rows seeded by 0056/0057/0178/0221. `other` is the historical
# sentinel, not a picker diagnosis.
EXPECTED_DISEASE_CODES = frozenset({
    'C2987', 'C3209', 'C3242', 'C4872', 'C5105', 'C9335', 'DLBCL', 'MCL', 'other',
})

# 0321 seeds six; 0325 adds DLBCL.
EXPECTED_CATEGORY_CODES = frozenset({
    'BC', 'CLL', 'DLBCL', 'FL', 'MCL', 'MM', 'Other',
})

BREAST_COLUMNS = ('breast_tumor_laterality', 'breast_tumor_location')


class Command(BaseCommand):
    help = 'Verify the fresh-install disease taxonomy seed (read-only).'

    def handle(self, *args, **options):
        errors = []

        disease_codes = set(Disease.objects.values_list('code', flat=True))
        if disease_codes != EXPECTED_DISEASE_CODES:
            errors.append(
                'Disease codes differ: missing=%s extra=%s'
                % (sorted(EXPECTED_DISEASE_CODES - disease_codes),
                   sorted(disease_codes - EXPECTED_DISEASE_CODES))
            )

        category_codes = set(DiseaseCategoryChoice.objects.values_list('code', flat=True))
        if category_codes != EXPECTED_CATEGORY_CODES:
            errors.append(
                'DiseaseCategoryChoice codes differ: missing=%s extra=%s'
                % (sorted(EXPECTED_CATEGORY_CODES - category_codes),
                   sorted(category_codes - EXPECTED_CATEGORY_CODES))
            )

        expected_pairs = {
            (field_name, code)
            for code, fields in disease_profiles.SEED_DISEASE_FIELDS.items()
            for field_name in fields
        }
        actual_pairs = set(
            FieldDiseaseMembership.objects
            .filter(provenance=disease_profiles.SEED_PROVENANCE)
            .values_list('field_name', 'disease')
        )
        if actual_pairs != expected_pairs:
            missing = sorted(expected_pairs - actual_pairs)
            extra = sorted(actual_pairs - expected_pairs)
            errors.append(
                'disease-tab-seed v1 pairs differ: expected=%d actual=%d '
                'missing=%s extra=%s'
                % (len(expected_pairs), len(actual_pairs), missing[:10], extra[:10])
            )

        for model in (PatientRecord, PatientRecordProvisional):
            table = model._meta.db_table
            try:
                with connection.cursor() as cursor:
                    db_columns = {
                        column.name
                        for column in connection.introspection.get_table_description(cursor, table)
                    }
            except DatabaseError:
                db_columns = set()
            for name in BREAST_COLUMNS:
                try:
                    field = model._meta.get_field(name)
                except FieldDoesNotExist:
                    errors.append('%s is missing %s' % (model.__name__, name))
                    continue
                if field.column not in db_columns:
                    errors.append(
                        '%s is missing database column %s.%s'
                        % (model.__name__, table, field.column)
                    )

        by_category = Counter(
            FieldDiseaseMembership.objects
            .filter(provenance=disease_profiles.SEED_PROVENANCE)
            .values_list('disease', flat=True)
        )
        by_provenance = Counter(
            FieldDiseaseMembership.objects.values_list('provenance', flat=True)
        )
        self.stdout.write(
            'Disease=%d Category=%d seed_pairs=%d by_category=%s by_provenance=%s'
            % (len(disease_codes), len(category_codes), len(actual_pairs),
               dict(sorted(by_category.items())), dict(sorted(by_provenance.items())))
        )

        if errors:
            raise CommandError('\n'.join(errors))
        self.stdout.write(self.style.SUCCESS('disease taxonomy fresh-install seed is consistent'))
