"""The GIN index on PatientRecord.user_edited_fields serves the pending-edit scans (#2973).

"Which records have a pending edit of this field" is a jsonb containment test
that ran as a full scan of patient_record. These tests hold the index to the
queries that need it: the ORM's ``user_edited_fields__contains`` (the
projection, the medication-context backfill, created-field removal) and the
raw ``@>`` predicate ``custom_field_removal._jsonb_remove`` writes.

pytest builds the schema from model state (``--no-migrations``), so the index
exists here because the model declares it; the Django runner and
``tests/test_fresh_migrate.py`` exercise migration 0387 itself.
"""
import json

import pytest
from django.contrib.postgres.indexes import GinIndex
from django.db import connection

from omop_core.models import PatientRecord
from tests.factories import PatientRecordFactory

pytestmark = pytest.mark.django_db

INDEX = 'ix_pr_user_edited_fields'


def _records():
    """Three records: two with a pending edit of ``stage``, one with none."""
    return (
        PatientRecordFactory(user_edited_fields=['stage', 'hemoglobin_g_dl']),
        PatientRecordFactory(user_edited_fields=['stage']),
        PatientRecordFactory(user_edited_fields=[]),
    )


def _no_seqscan():
    """Make the planner use an index wherever one can answer the query.

    Three rows never justify an index on cost, so without this the plan would
    be a sequential scan whether or not the index could serve the operator.
    SET LOCAL lasts for the test's transaction only.
    """
    with connection.cursor() as cursor:
        cursor.execute('SET LOCAL enable_seqscan = off')


def test_model_declares_the_index():
    index = next(i for i in PatientRecord._meta.indexes if i.name == INDEX)
    assert isinstance(index, GinIndex)
    assert index.fields == ['user_edited_fields']


def test_index_exists_as_gin_on_patient_record():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename = 'patient_record' AND indexname = %s",
            [INDEX],
        )
        rows = cursor.fetchall()
    assert len(rows) == 1
    assert 'USING gin (user_edited_fields)' in rows[0][0]


def test_orm_contains_query_is_served_by_the_index():
    """The query project_field_to_omop and the backfills run."""
    with_stage_a, with_stage_b, _ = _records()
    queryset = PatientRecord.objects.filter(user_edited_fields__contains=['stage'])
    _no_seqscan()

    plan = queryset.explain()

    assert INDEX in plan
    assert 'Seq Scan' not in plan
    assert set(queryset.values_list('pk', flat=True)) == {with_stage_a.pk, with_stage_b.pk}


def test_raw_containment_predicate_is_served_by_the_index():
    """The predicate custom_field_removal._jsonb_remove(array=True) writes."""
    _, _, _ = _records()
    _no_seqscan()

    with connection.cursor() as cursor:
        cursor.execute(
            'EXPLAIN SELECT id FROM patient_record WHERE user_edited_fields @> %s::jsonb',
            [json.dumps(['hemoglobin_g_dl'])],
        )
        plan = '\n'.join(row[0] for row in cursor.fetchall())

    assert INDEX in plan
    assert 'Seq Scan' not in plan


def test_index_keeps_up_with_edits():
    """A pending edit added or cleared after the row was written is found, or not, at once."""
    record = PatientRecordFactory(user_edited_fields=[])
    _no_seqscan()
    pending = PatientRecord.objects.filter(user_edited_fields__contains=['stage'])
    assert not pending.exists()

    PatientRecord.objects.filter(pk=record.pk).update(user_edited_fields=['stage'])
    assert list(pending.values_list('pk', flat=True)) == [record.pk]

    PatientRecord.objects.filter(pk=record.pk).update(user_edited_fields=[])
    assert not pending.exists()
