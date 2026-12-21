"""An index for the resolver's case-insensitive code match (#3371).

Every SCCM lookup on the ingest path (``_resolution_vocabulary``,
``_mapping_scope``, ``approved_mapping_for``, the lookup endpoint's resolver)
filters ``source_code__iexact``, which Django compiles to
``UPPER(source_code::text) = UPPER(%s)``. No index covered that expression, so
each lookup read every mapping row of its vocabulary. The code comes first
because some callers match it without a source system.

Built ``CONCURRENTLY`` so ingest keeps writing during the build; that cannot run
in a transaction, hence ``atomic = False``. An interrupted build leaves an
INVALID index of this name behind: drop it (``DROP INDEX CONCURRENTLY
ix_sccm_upper_code_vocab``) before migrating again.
"""

import django.db.models.functions.text
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ('omop_core', '0405_wearable_workout'),
    ]

    operations = [
        AddIndexConcurrently(
            model_name='sourcecodeconceptmapping',
            index=models.Index(
                django.db.models.functions.text.Upper('source_code'),
                models.F('source_vocabulary_id'),
                name='ix_sccm_upper_code_vocab',
            ),
        ),
    ]
