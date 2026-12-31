"""Rename the sign-up organization "HealthKey PHR" (slug ``phr``) to PHRAME.

The organization name is shown on the sign-up page, in invitation emails and
on the Patients list. Only the row whose slug is ``phr`` and whose name is
still exactly "HealthKey PHR" is touched, so an organization an operator
already renamed, and every other organization, is left alone. Running it
twice changes nothing. It cannot be undone: the old name is not kept, and
reversing is a no-op.
"""
from django.db import migrations

OLD_NAME = 'HealthKey PHR'
NEW_NAME = 'PHRAME'
SLUG = 'phr'


def rename(apps, schema_editor):
    Organization = apps.get_model('omop_core', 'Organization')
    Organization.objects.filter(slug=SLUG, name=OLD_NAME).update(name=NEW_NAME)


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0383_mint_phone_sync_local_concepts'),
    ]

    operations = [
        migrations.RunPython(rename, migrations.RunPython.noop),
    ]
