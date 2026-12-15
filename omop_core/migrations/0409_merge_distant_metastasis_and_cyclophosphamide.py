"""Join the cb-v2 migration lines from #3230 and #3232.

Both PRs branched from ``0405_bone_imaging_unknown_marker_3184`` and merged
back-to-back into ``cb-v2``: #3230 added ``0406_distant_metastasis_sites_3069``
→ ``0407_distant_metastasis_answers_3069``, and #3232 added
``0408_seed_cyclophosphamide_palliative``. Neither touches the other's tables,
so the merge has no operations of its own.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0407_distant_metastasis_answers_3069'),
        ('omop_core', '0408_seed_cyclophosphamide_palliative'),
    ]

    operations = []
