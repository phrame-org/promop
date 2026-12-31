"""Join the cb-v2 and dev migration lines (#2418). No operations."""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0434_open_wearables_sleep_night_dated'),
        ('omop_core', '0436_seed_disease_taxonomy_phase2'),
    ]

    operations = []
