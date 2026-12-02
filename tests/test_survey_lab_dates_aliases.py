"""A questionnaire answer on a lab pair is dated by its submission, and an alias import is a witness (#3030).

Two gaps from the #3012 review:

- a patch naming only a source pair's source gets its canonical added by the
  serializer, and both the canonical's fact and the pair's remembered day were
  the application day, so a backfilled answer beat a newer import;
- derivation reads a lab field through its approved LOINC aliases, while the
  "newer value stands" witness did not, so an alias-coded import was invisible
  to it.
"""
import datetime as dt

import pytest
from django.utils import timezone

from omop_core.models import (
    FieldConceptMapping, Measurement, PatientRecord, RecordRevision, SourceCodeConceptMapping,
)
from omop_core.services.omop_projection import projection_for_descriptor
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal import survey_record_mapping as srm
from patient_portal.api.views import apply_patient_record_patch
from tests.factories import (
    ConceptFactory, DomainFactory, VocabularyFactory,
)
from tests.test_survey_record_mapping import patient  # noqa: F401

pytestmark = pytest.mark.django_db

HEMOGLOBIN = '718-7'
ALIAS = '9999-9'


@pytest.fixture
def hemoglobin(patient):  # noqa: F811
    """An approved hemoglobin mapping plus one approved LOINC alias for it."""
    concept = ConceptFactory(
        concept_id=718, concept_code=HEMOGLOBIN, concept_name='Hemoglobin',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC', vocabulary_name='LOINC'),
        domain=DomainFactory(domain_id='Measurement', domain_name='Measurement'))
    ConceptFactory(concept_id=32817, concept_name='EHR', concept_code='32817')
    FieldConceptMapping.objects.create(
        field_name='hemoglobin_g_dl', concept=concept, vocabulary_id='LOINC',
        concept_code=HEMOGLOBIN, omop_table='Measurement', status='approved',
        value_kind='number')
    SourceCodeConceptMapping.objects.create(
        organization=None, source_vocabulary_id='LOINC', source_code=ALIAS,
        target_concept=concept, status='approved', omop_table='Measurement')
    return concept


def _projections():
    descriptors = build_writable_field_descriptor()
    return {'hemoglobin_g_dl': projection_for_descriptor(descriptors['hemoglobin_g_dl'])}


def _newer_alias_fact(record, day):
    return Measurement.objects.create(
        measurement_id=9701, person=record.person, measurement_concept_id=0,
        measurement_date=day.date(), measurement_datetime=day,
        measurement_type_concept_id=32817, value_as_number=11.0,
        measurement_source_value=ALIAS)


def test_a_pair_answer_is_dated_by_its_submission(hemoglobin, patient):  # noqa: F811
    record, identity = patient
    answered = timezone.now() - dt.timedelta(days=3)

    apply_patient_record_patch(
        record.person, PatientRecord.objects.get(pk=record.pk),
        {'hemoglobin_level': 12.0}, actor=identity,
        as_of={'hemoglobin_level': (answered.date(), answered)},
        revision_source=RecordRevision.SOURCE_QUESTIONNAIRE)

    record = PatientRecord.objects.get(pk=record.pk)
    assert record.pending_source_pair_dates.get('hemoglobin_level') == answered.date().isoformat()
    fact = Measurement.objects.get(person=record.person, measurement_concept_id=718)
    assert fact.measurement_date == answered.date()
    assert fact.measurement_datetime == answered


def test_a_newer_alias_import_holds_the_answer_back(hemoglobin, patient):  # noqa: F811
    record, _ = patient
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _newer_alias_fact(record, newer)

    dropped = srm._newer_fields(
        {'hemoglobin_g_dl': 12.0}, _projections(), srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)

    assert 'hemoglobin_g_dl' in dropped


def test_an_older_alias_import_holds_nothing_back(hemoglobin, patient):  # noqa: F811
    record, _ = patient
    answered = timezone.now() - dt.timedelta(days=1)
    older = timezone.now() - dt.timedelta(days=2)
    _newer_alias_fact(record, older)

    dropped = srm._newer_fields(
        {'hemoglobin_g_dl': 12.0}, _projections(), srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)

    assert dropped == set()


def test_a_pair_source_is_withheld_with_its_canonical(hemoglobin, patient):  # noqa: F811
    record, _ = patient
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _newer_alias_fact(record, newer)
    witness = srm._with_pair_canonicals({'hemoglobin_level': 12.0})
    assert 'hemoglobin_g_dl' in witness

    dropped = srm._newer_fields(
        witness, _projections(), srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)

    assert {'hemoglobin_g_dl', 'hemoglobin_level'} <= dropped
