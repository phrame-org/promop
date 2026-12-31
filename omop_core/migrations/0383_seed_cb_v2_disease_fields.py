"""Scope the disease-tab fields cb-v2 added to their diseases' extensions.

0347 seeded each disease's extension from the fields its tab rendered on dev.
The cb-v2 tabs also render these, which 0347 does not name, so without rows
they would be part of every record's base. Additive and only for a field
nobody has scoped yet: a field with any row is a curator's decision and is
left alone. A category this instance lacks is skipped.

Historical models and this file's own copy of the rows only (#2440).
"""
from django.db import migrations

# The seed's own label: curation export keeps only this one as a seed and
# reports every other label as a curator's scope.
SEED_PROVENANCE = 'disease-tab-seed v1'

FIELD_DISEASE_SEED = {
    'BC': frozenset({'tnbc_status'}),
    'MM': frozenset({
        'mgus', 'smoldering_multiple_myeloma', 'waldenstrom_macroglobulinemia',
        'igm_multiple_myeloma', 'al_amyloidosis', 'poems_syndrome', 'plasma_cell_leukemia',
    }),
}


def seed(apps, schema_editor):
    alias = schema_editor.connection.alias
    Membership = apps.get_model('omop_core', 'FieldDiseaseMembership')
    Category = apps.get_model('omop_core', 'DiseaseCategoryChoice')
    known = set(Category.objects.using(alias).values_list('code', flat=True))
    names = {name for fields in FIELD_DISEASE_SEED.values() for name in fields}
    scoped = set(Membership.objects.using(alias).filter(field_name__in=names)
                 .values_list('field_name', flat=True))
    Membership.objects.using(alias).bulk_create([
        Membership(field_name=field_name, disease=code, provenance=SEED_PROVENANCE)
        for code, fields in sorted(FIELD_DISEASE_SEED.items())
        if code in known
        for field_name in sorted(fields)
        if field_name not in scoped
    ])


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0382_merge_cb_v2_and_dev_20261129'),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
