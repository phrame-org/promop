"""Join the cb-v2 and dev migration histories (#3100).

`cb-v2` and `dev` diverged after `0381_rankers_disagree`:

* cb-v2 ends at `0393_bone_lesion_presence_3076` (after #3121; its line also
  has `0391_bone_lesion_count_3076` and `0392_propose_breast_tumor_mappings`);
* dev ends at `0393_mint_oura_activity_time_concept`.

Both histories are now present on the merge branch, so this empty migration is
the single `omop_core` leaf. It changes no schema or data. Applied migration
names on either side are never renumbered.

Run the upgrade checks from a disposable database after this lands: migrate
from empty, from the cb-v2 leaf and from the dev leaf.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0393_bone_lesion_presence_3076'),
        ('omop_core', '0393_mint_oura_activity_time_concept'),
    ]

    operations = []
