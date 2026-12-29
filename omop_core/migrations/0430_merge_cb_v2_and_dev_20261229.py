"""Join the cb-v2 and dev migration lines (#3100, #2418). No operations."""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0394_merge_cb_v2_and_dev_20261207'),
        ('omop_core', '0407_sccm_upper_source_code_index'),
        ('omop_core', '0429_chemistry_pair_precision_2430'),
    ]

    operations = []
