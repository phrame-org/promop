"""Remove the retired MRD therapy outcome from existing catalogs (#6151).

0221/0424 already seeded the MRD row on live instances. MRD is a per-line
status, not a conventional treatment response, so the catalog row is deleted
from databases that still have it. Reverse is a no-op: the row cannot be
reconstructed after it has been removed, and a rollback of the application
will not offer MRD anyway.

The frozen seed constants in 0221/0424 were also updated to omit MRD so a
fresh install never seeds it before this migration runs; this migration still
cleans every instance that applied their earlier version.
"""
from django.db import migrations

RETIRED_CODE = 'MRD'


def retire_mrd_outcome(apps, schema_editor):
    Outcome = apps.get_model('omop_core', 'TherapyOutcome')
    alias = schema_editor.connection.alias
    Outcome.objects.using(alias).filter(code=RETIRED_CODE).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0426_migrate_legacy_mrd_6151'),
    ]

    operations = [
        migrations.RunPython(retire_mrd_outcome, migrations.RunPython.noop),
    ]
