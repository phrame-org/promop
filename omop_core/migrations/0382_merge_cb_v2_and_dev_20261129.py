"""Join the cb-v2 and dev migration lines (back-merge 2026-11-29).

Both lines numbered from 0343 independently; neither touches the other's
tables, so the merge has no operations of its own.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0347_nullable_test_done_flags'),
        ('omop_core', '0381_rankers_disagree'),
    ]

    operations = []
