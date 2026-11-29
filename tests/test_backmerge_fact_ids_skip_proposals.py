"""The fact id a PATCH returns is never a proposal's row (back-merge 2026-11-29).

cb-v2's dated edits (#2439) return the id of the fact a PATCH projected, for a
later date correction. dev's provisional data (#2434) puts a proposal's rows
beside approved ones, at the same concept and source value. The projection
writes approved rows only, so the lookup must not answer with a proposal's row,
however recent its pk.
"""
from datetime import date

import pytest

from omop_core.services.omop_projection import projected_fact_id
from tests.factories import ConceptFactory, MeasurementFactory, PersonFactory

pytestmark = pytest.mark.django_db

DAY = date(2026, 11, 2)


def _setup():
    person = PersonFactory()
    concept = ConceptFactory(concept_code='718-7')
    lab_type = ConceptFactory(concept_code='TYPE-32817')
    projection = {'omop_table': 'measurement', 'concept_id': concept.pk,
                  'source_value': '718-7', 'type_concept_id': lab_type.pk}

    def row(confidence, day=DAY):
        return MeasurementFactory(
            person=person, measurement_concept=concept, measurement_source_value='718-7',
            measurement_date=day, measurement_type_concept=lab_type,
            value_as_number=11.5, confidence=confidence)
    return person, projection, row


def test_the_projected_fact_id_is_the_approved_row_not_a_newer_proposal():
    person, projection, row = _setup()
    approved = row(None)
    row(80)     # a same-day proposal, written after the approved fact

    assert projected_fact_id(person, 'hemoglobin_g_dl', 11.5, projection, DAY) == approved.pk

