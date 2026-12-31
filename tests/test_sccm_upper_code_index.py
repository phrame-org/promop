"""The resolver's case-insensitive code match is served by an index (#3381).

Every resolver query on source_code_concept_mapping matches the code with
``source_code__iexact``, which Django compiles to
``UPPER(source_code::text) = UPPER(%s)``. The btree on
``(organization, source_vocabulary_id, source_code)`` cannot serve that
expression, so a lookup read every row of the vocabulary, or the whole table:
on production that kept the database at 90% CPU under the ETL's lookups.

These tests hold ``ix_sccm_upper_code`` to the queries that need it. The risk
is that the index expression and the query expression drift apart (a lookup
written as ``Upper()``, ``Lower()`` or ``__iexact`` on another column), and
the planner then silently scans again.

pytest builds the schema from model state (``--no-migrations``), so the index
exists here because the model declares it; the Django runner and
``tests/test_fresh_migrate.py`` exercise migration 0407 itself.
"""
import pytest
from django.db import connection
from django.db.models.functions import Upper

from omop_core.mapping.code_resolution import _mapping_scope, approved_mapping_for
from omop_core.models import SourceCodeConceptMapping

pytestmark = pytest.mark.django_db

INDEX = 'ix_sccm_upper_code'


def _mapping(code, vocabulary='LOINC', status='approved', organization=None):
    return SourceCodeConceptMapping.objects.create(
        organization=organization, source_vocabulary_id=vocabulary, source_code=code,
        source_code_description=code, domain_id='Measurement', omop_table='measurement',
        status=status, origin='import')


def _rows():
    """Three rows to find, among enough global rows in both vocabularies that
    an index on organization or vocabulary alone is clearly the costlier way
    to them. With only the three, every index costs the same and the planner
    may pick the organization index (``organization IS NULL``) instead."""
    SourceCodeConceptMapping.objects.bulk_create(
        SourceCodeConceptMapping(
            source_vocabulary_id=vocabulary, source_code=f'filler-{vocabulary}-{n}',
            source_code_description='filler', domain_id='Measurement',
            omop_table='measurement', status='approved', origin='import')
        for vocabulary in ('LOINC', '') for n in range(300))
    rows = (
        _mapping('2345-7'),
        _mapping('718-7', status='proposed'),
        _mapping('M-Protein, Serum', vocabulary=''),
    )
    with connection.cursor() as cursor:
        cursor.execute('ANALYZE source_code_concept_mapping')
    return rows


def _no_seqscan():
    """Make the planner use an index wherever one can answer the query.

    A few hundred rows never justify an index on cost, so without this the
    plan would be a sequential scan whether or not the index could serve the
    expression. SET LOCAL lasts for the test's transaction only.
    """
    with connection.cursor() as cursor:
        cursor.execute('SET LOCAL enable_seqscan = off')


def test_model_declares_the_index():
    index = next(i for i in SourceCodeConceptMapping._meta.indexes if i.name == INDEX)
    assert index.expressions[0] == Upper('source_code')


def test_index_exists_on_upper_source_code():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT indexdef FROM pg_indexes"
            " WHERE tablename = 'source_code_concept_mapping' AND indexname = %s",
            [INDEX],
        )
        rows = cursor.fetchall()
    assert len(rows) == 1
    assert 'upper((source_code)::text)' in rows[0][0]


def test_approved_lookup_is_served_by_the_index():
    """``approved_mapping_for``: what every lookup asks first."""
    glucose, _, _ = _rows()
    queryset = _mapping_scope('LOINC', '2345-7').filter(status='approved')
    _no_seqscan()

    plan = queryset.explain()

    assert INDEX in plan
    assert 'Seq Scan' not in plan
    assert approved_mapping_for('LOINC', '2345-7') == glucose


def test_uncoded_text_matches_case_insensitively_through_the_index():
    """A free-text source in another case is the same test, and still indexed."""
    _, _, m_protein = _rows()
    queryset = _mapping_scope('', 'M-PROTEIN, SERUM')
    _no_seqscan()

    plan = queryset.explain()

    assert INDEX in plan
    assert list(queryset) == [m_protein]


def test_lookup_without_a_vocabulary_is_served_by_the_index():
    """Code and table alone (the inventory and re-point checks)."""
    _rows()
    queryset = SourceCodeConceptMapping.objects.filter(
        source_code__iexact='718-7', omop_table='measurement')
    _no_seqscan()

    plan = queryset.explain()

    assert INDEX in plan
    assert 'Seq Scan' not in plan
