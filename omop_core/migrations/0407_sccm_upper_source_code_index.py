import django.db.models.functions.text
from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    """Index UPPER(source_code) on source_code_concept_mapping (#3381).

    The resolver matches codes with ``source_code__iexact``, which Django
    compiles to ``UPPER(source_code::text) = UPPER(%s)``. No index covered that
    expression, so every code-mapping lookup scanned the vocabulary's rows, or
    the whole table, and a statistics refresh on production made the planner
    prefer a sequential scan outright (lookups from ~2.5 s to ~16 s, CPU above
    90% under the ETL's traffic).

    Built CONCURRENTLY so writes to the table keep flowing during the build:
    a plain CREATE INDEX holds a SHARE lock that blocks every mapping save and
    every lookup that queues a code. That cannot run in a transaction, hence
    ``atomic = False``, and a cancelled or failed build leaves an INVALID index
    of the same name, so the leading DROP ... IF EXISTS lets ``migrate`` retry
    cleanly (the pattern of 0128).
    """

    atomic = False

    dependencies = [
        ('omop_core', '0406_wearable_skin_temp_deviation_field'),
    ]

    operations = [
        migrations.RunSQL(
            sql='DROP INDEX CONCURRENTLY IF EXISTS ix_sccm_upper_code',
            reverse_sql=migrations.RunSQL.noop,
        ),
        AddIndexConcurrently(
            model_name='sourcecodeconceptmapping',
            index=models.Index(
                django.db.models.functions.text.Upper('source_code'),
                models.F('source_vocabulary_id'),
                name='ix_sccm_upper_code',
            ),
        ),
    ]
