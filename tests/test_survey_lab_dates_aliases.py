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
import json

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
from prolog_surveys.definitions.loader import load_definition
from tests.test_survey_record_mapping import patient, response_at  # noqa: F401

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


def test_qtcf_is_not_an_alias_witness(hemoglobin, patient):  # noqa: F811
    """The QTcF reader re-reads 8632-1 by concept code, so an alias witness would diverge."""
    concept = ConceptFactory(
        concept_id=8632, concept_code='8632-1', concept_name='QTcF',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC', vocabulary_name='LOINC'),
        domain=DomainFactory(domain_id='Measurement', domain_name='Measurement'))
    FieldConceptMapping.objects.create(
        field_name='qtcf_value', concept=concept, vocabulary_id='LOINC',
        concept_code='8632-1', omop_table='Measurement', status='approved',
        value_kind='number')
    SourceCodeConceptMapping.objects.create(
        organization=None, source_vocabulary_id='LOINC', source_code='7777-7',
        target_concept=concept, status='approved', omop_table='Measurement')

    assert 'qtcf_value' not in srm._alias_witness_fields()
    assert srm._lab_alias_codes({'qtcf_value'}) == {}
    # The count selection has its own rules; WBC is read by the dated scalar pass.
    assert 'wbc_count_thousand_per_ul' in srm._alias_witness_fields()


def test_a_row_at_another_loinc_concept_under_the_alias_source_is_not_a_witness(hemoglobin, patient):  # noqa: F811
    """The effective code is the concept's when it is LOINC-shaped, not the source value."""
    record, _ = patient
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    other = ConceptFactory(
        concept_id=4544, concept_code='4544-3', concept_name='Hematocrit',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC', vocabulary_name='LOINC'),
        domain=DomainFactory(domain_id='Measurement', domain_name='Measurement'))
    Measurement.objects.create(
        measurement_id=9702, person=record.person, measurement_concept=other,
        measurement_date=newer.date(), measurement_datetime=newer,
        measurement_type_concept_id=32817, value_as_number=40.0,
        measurement_source_value=ALIAS)

    dropped = srm._newer_fields(
        {'hemoglobin_g_dl': 12.0}, _projections(), srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)

    assert dropped == set()


def test_a_text_only_alias_row_is_not_a_witness(hemoglobin, patient):  # noqa: F811
    """The scalar lab reader answers from a number, so a text-only row is no fact."""
    record, _ = patient
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    Measurement.objects.create(
        measurement_id=9703, person=record.person, measurement_concept_id=0,
        measurement_date=newer.date(), measurement_datetime=newer,
        measurement_type_concept_id=32817, value_as_string='<5',
        measurement_source_value=ALIAS)

    dropped = srm._newer_fields(
        {'hemoglobin_g_dl': 12.0}, _projections(), srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)

    assert dropped == set()


# --- through apply_response: the wiring, not only the helpers -------------------

HB_DEFINITION = {
    'schema_version': 1, 'slug': 'hb-check', 'version': '1.0', 'status': 'draft',
    'default_language': 'en', 'languages': ['en'], 'title': {'en': 'Labs'},
    'sections': [{'key': 's1', 'title': {'en': 'Labs'}, 'questions': [
        {'key': 'note', 'type': 'text', 'text': {'en': 'Anything else?'}, 'required': False},
    ]}],
}
HB_MAPPING = {
    'mapping_version': 1, 'survey': 'hb-check', 'versions': ['1.0'],
    'record': [{'field': 'hemoglobin_level', 'value': 12.0}],
}


@pytest.fixture
def hb_mapped(settings, tmp_path):
    (tmp_path / 'hb.json').write_text(json.dumps(HB_MAPPING))
    settings.PROLOG_RECORD_MAPPING_DIRS = [str(tmp_path)]
    settings.CELERY_BROKER_URL = ''
    srm.reset_cache()
    yield load_definition(json.loads(json.dumps(HB_DEFINITION)), activate=True).version
    srm.reset_cache()


def test_an_older_pair_response_yields_to_a_newer_alias_import(hemoglobin, patient, hb_mapped):  # noqa: F811
    record, _ = patient
    _newer_alias_fact(record, timezone.now() - dt.timedelta(days=1))

    applied = srm.apply_response(
        response_at(hb_mapped, record, {}, timezone.now() - dt.timedelta(days=2)))

    assert applied.fields == []
    assert not Measurement.objects.filter(
        person=record.person, measurement_concept_id=718).exists()


def test_a_repeated_pair_answer_projects_its_own_day(hemoglobin, patient, hb_mapped):  # noqa: F811
    """An unchanged answer is still that day's reading, so it projects one (the echo case)."""
    record, _ = patient
    PatientRecord.objects.filter(pk=record.pk).update(hemoglobin_level=12.0)
    answered = timezone.now() - dt.timedelta(days=3)

    applied = srm.apply_response(response_at(hb_mapped, record, {}, answered))

    assert applied.fields == ['hemoglobin_level']
    fact = Measurement.objects.get(person=record.person, measurement_concept_id=718)
    assert fact.measurement_date == answered.date()
    assert fact.measurement_datetime == answered
