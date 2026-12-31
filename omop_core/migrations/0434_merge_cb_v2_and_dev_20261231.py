"""Join the cb-v2 and dev migration lines (#2418). No operations."""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0432_attach_molar_crab_lab_concepts'),
        ('omop_core', '0433_request_missed_garmin_activities'),
    ]

    operations = []
