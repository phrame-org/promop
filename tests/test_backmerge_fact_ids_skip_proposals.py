"""The fact id a PATCH returns is never a proposal's row (back-merge 2026-11-29).

cb-v2's dated edits (#2439) return the id of the fact a PATCH projected, for a
later date correction. dev's provisional data (#2434) puts a proposal's rows
beside approved ones, at the same concept and source value. The projection
writes approved rows only, so the lookup must not answer with a proposal's row,
however recent its pk.
"""
from datetime import date

import pytest

from django.contrib.contenttypes.models import ContentType

from omop_core.models import Measurement, ProvenanceRecord
from omop_core.services.omop_projection import (
    PROJECTION_PROVENANCE_REASON, move_owned_fact_date, projected_fact_id,
)
from tests.factories import ConceptFactory, MeasurementFactory, PersonFactory

pytestmark = pytest.mark.django_db

DAY = date(2026, 11, 2)
LATER = date(2026, 11, 9)
LATEST = date(2026, 11, 16)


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



def _owned(row):
    ProvenanceRecord.objects.create(
        content_type=ContentType.objects.get_for_model(Measurement), object_id=row.pk,
        source='PATIENT_SELF', source_user_id='patient|1',
        modification_reason=PROJECTION_PROVENANCE_REASON)
    return row


def test_a_proposal_on_the_target_day_does_not_block_a_date_correction():
    person, projection, row = _setup()
    approved = _owned(row(None))
    row(80, day=LATER)

    moved = move_owned_fact_date(person, 'hemoglobin_g_dl', 11.5, projection, LATER)

    assert moved == approved.pk
    approved.refresh_from_db()
    assert approved.measurement_date == LATER


def test_a_newer_proposal_with_the_same_value_does_not_hide_the_owned_fact():
    person, projection, row = _setup()
    approved = _owned(row(None))
    row(80, day=LATEST)

    moved = move_owned_fact_date(person, 'hemoglobin_g_dl', 11.5, projection, LATER)

    assert moved == approved.pk
    approved.refresh_from_db()
    assert approved.measurement_date == LATER
