"""The History read labels a value with its verified unit (#3140).

History reads /api/v1/measurements/ and /api/v1/observations/, whose rows
carried only the raw `unit_source_value`. A row converted on write keeps the
unit it was sent in there while its number is in `unit_concept`'s, so History
printed "10 g/dL" for a value stored as 10 g/L (#2249).

The read now carries `stored_unit` -- the unit proven for the number, or None
when no unit can be shown -- and `concept_code`, so a client can tell a heart
rate from a respiratory rate before it spells a `/min` unit.
"""
from decimal import Decimal

import pytest

from tests.factories import (
    ConceptFactory, MeasurementFactory, ObservationFactory, PersonFactory,
)
from tests.test_canonical_units import _ucum_concept, setup_units  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db


def _measurement(source_unit, stored_unit, value, sent, **extra):
    return MeasurementFactory(
        unit_source_value=source_unit, value_as_number=Decimal(value),
        value_source_value=sent,
        unit_concept=_ucum_concept(stored_unit) if stored_unit else None, **extra,
    )


def _get(client, table, person):
    response = client.get(f'/api/v1/{table}/?person_id={person.pk}&page_size=100')
    assert response.status_code == 200, response.content
    key = f'{table[:-1]}_id'
    return {row[key]: row for row in response.json()['results']}


def test_a_converted_measurement_reads_its_stored_unit(setup_units):
    """The issue's row: 1 g/dL stored as 10 g/L, still sent as 1 g/dL."""
    client, _, concept, _ = setup_units
    person = PersonFactory()
    row = _measurement('g/dL', 'g/L', '10', '1', person=person, measurement_concept=concept)

    read = _get(client, 'measurements', person)[row.pk]

    assert read['stored_unit'] == 'g/L'
    assert read['unit_source_value'] == 'g/dL'  # the write contract is unchanged
    assert read['concept_code'] == '33358-3'


def test_a_measurement_in_its_source_unit_reads_that_unit(setup_units):
    client, _, concept, _ = setup_units
    person = PersonFactory()
    row = _measurement('mm[Hg]', None, '120', None, person=person, measurement_concept=concept)

    assert _get(client, 'measurements', person)[row.pk]['stored_unit'] == 'mm[Hg]'


def test_an_unproven_measurement_has_no_stored_unit(setup_units):
    """The sent number proves neither unit, so History must not label the value."""
    client, _, concept, _ = setup_units
    person = PersonFactory()
    row = _measurement('g/dL', 'g/L', '40', None, person=person, measurement_concept=concept)

    read = _get(client, 'measurements', person)[row.pk]

    assert read['stored_unit'] is None


def test_a_respiratory_rate_reads_the_shared_per_minute_code(setup_units):
    """/min is the code breaths, steps and beats share; the read keeps it."""
    client, _, _, _ = setup_units
    person = PersonFactory()
    concept = ConceptFactory(concept_code='9279-1', concept_name='Respiratory rate')
    row = _measurement('/min', None, '16', None, person=person, measurement_concept=concept)

    read = _get(client, 'measurements', person)[row.pk]

    assert (read['stored_unit'], read['concept_code']) == ('/min', '9279-1')


def test_an_unresolved_row_reads_no_concept_code(setup_units):
    """Concept 0 is OMOP's "no matching concept", not a code to show."""
    client, _, _, _ = setup_units
    person = PersonFactory()
    row = MeasurementFactory(
        person=person, measurement_concept_id=0, measurement_source_value='LOCAL-HGB')

    read = _get(client, 'measurements', person)[row.pk]

    assert (read['concept_code'], read['stored_unit']) == (None, None)


def test_an_observation_reads_its_stored_unit_and_code(setup_units):
    client, _, concept, _ = setup_units
    person = PersonFactory()
    row = ObservationFactory(
        person=person, observation_concept=concept,
        value_as_number=Decimal('10'), unit_source_value='g/dL',
        value_source_value='1', unit_concept=_ucum_concept('g/L'),
    )

    read = _get(client, 'observations', person)[row.pk]

    assert (read['stored_unit'], read['concept_code']) == ('g/L', '33358-3')
