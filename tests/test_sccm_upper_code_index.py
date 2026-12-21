"""The expression index on UPPER(source_code) serves the resolver's lookups (#3371).

Every SCCM read on the ingest path matches ``source_code__iexact``, which Django
compiles to ``UPPER(source_code::text) = UPPER(%s)``. With no index on that
expression, each lookup the code-mapping lookup endpoint makes read every
mapping row of its vocabulary. These tests run the resolver's own queries and
hold each one to the index.

pytest builds the schema from model state (``--no-migrations``), so the index
exists here because the model declares it; the Django runner and
``tests/test_fresh_migrate.py`` exercise migration 0406 itself.
"""
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from omop_core.mapping.code_resolution import approved_mapping_for
from omop_core.models import SourceCodeConceptMapping
from tests.factories import OrganizationFactory

pytestmark = pytest.mark.django_db

INDEX = 'ix_sccm_upper_code_vocab'
TABLE = 'source_code_concept_mapping'
EPIC = 'urn:oid:1.2.840.114350.1.13.99999.7.10.688867.4150'
SNOMED_OID = 'urn:oid:2.16.840.1.113883.6.96'


def _seed(organization):
    """Synthetic codes across a standard, an OID-alias and a hospital-local system."""
    rows = [
        SourceCodeConceptMapping(
            source_vocabulary_id=vocabulary, source_code=f'TEST-{vocabulary[-4:]}-{n}',
            organization=organization if vocabulary == EPIC else None,
            omop_table='measurement',
            status='approved' if n % 2 else 'proposed',
        )
        for vocabulary in ('LOINC', SNOMED_OID, EPIC)
        for n in range(1000)
    ]
    SourceCodeConceptMapping.objects.bulk_create(rows)
    with connection.cursor() as cursor:
        cursor.execute(f'ANALYZE {TABLE}')


def _no_seqscan():
    """Make the planner use an index wherever one can answer the query.

    SET LOCAL lasts for the test's transaction only.
    """
    with connection.cursor() as cursor:
        cursor.execute('SET LOCAL enable_seqscan = off')


def _plan(sql):
    with connection.cursor() as cursor:
        cursor.execute(f'EXPLAIN {sql}')
        return '\n'.join(row[0] for row in cursor.fetchall())


def _assert_served(sql):
    plan = _plan(sql)
    assert INDEX in plan, plan
    assert f'Seq Scan on {TABLE}' not in plan, plan


def _sccm_lookups(captured):
    return [
        q['sql'] for q in captured.captured_queries
        if f'FROM "{TABLE}"' in q['sql'] and 'UPPER(' in q['sql']
    ]


def test_index_exists_on_upper_code_then_vocabulary():
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT indexdef FROM pg_indexes WHERE tablename = %s AND indexname = %s',
            [TABLE, INDEX],
        )
        rows = cursor.fetchall()
    assert len(rows) == 1
    assert 'upper((source_code)::text), source_vocabulary_id' in rows[0][0]


@pytest.mark.parametrize(
    ('vocabulary', 'scoped'),
    [('LOINC', False), (SNOMED_OID, False), (EPIC, True)],
    ids=['global', 'oid-alias', 'organization-scoped'],
)
def test_resolver_lookups_are_served_by_the_index(vocabulary, scoped):
    """_resolution_vocabulary, _mapping_scope and approved_mapping_for, as the endpoint calls them."""
    organization = OrganizationFactory()
    _seed(organization)
    _no_seqscan()
    code = f'test-{vocabulary[-4:]}-7'

    with CaptureQueriesContext(connection) as captured:
        mapping = approved_mapping_for(vocabulary, code, organization if scoped else None)

    assert mapping is not None
    assert mapping.source_code == code.upper()
    lookups = _sccm_lookups(captured)
    assert lookups
    for sql in lookups:
        _assert_served(sql)


def test_lookup_without_a_source_system_is_served_by_the_index():
    """Callers that match the code alone (the source-value re-resolve) still use it."""
    _seed(OrganizationFactory())
    _no_seqscan()
    queryset = SourceCodeConceptMapping.objects.filter(
        source_code__iexact='test-OINC-9', omop_table='measurement', status='approved',
    )

    plan = queryset.explain()

    assert INDEX in plan, plan
    assert f'Seq Scan on {TABLE}' not in plan, plan
    assert queryset.count() == 1
