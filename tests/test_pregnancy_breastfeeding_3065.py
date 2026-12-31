"""Pregnancy and breastfeeding answers and the computed combined status (#3065).

The record holds two independent self-assessments. The combined
``no_pregnancy_or_lactation_status`` is computed from them, never authored and
never a separate OMOP fact; a missing or explicit Unknown answer is not a "no".
"""
import importlib

import pytest
from rest_framework.test import APIClient

from omop_core.models import (
    FieldChoice, FieldChoiceCode, FieldConceptMapping, Observation,
    PatientRecord,
)
from omop_core.services import pregnancy_status as answers
from omop_core.services.omop_projection import project_single_value, projection_for_descriptor
from omop_core.services.patient_form import apply_patient_form_patch
from omop_core.services.patient_record_service import (
    recompute_patient_record_fields,
    refresh_patient_record,
)
from omop_core.services.write_descriptor import (
    build_writable_field_descriptor,
    get_serializer_read_only_fields,
)
from tests.factories import (
    ConceptFactory, DomainFactory, MeasurementFactory, ObservationFactory,
    PatientRecordFactory, PersonFactory, VocabularyFactory,
)
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

MIGRATION = importlib.import_module(
    'omop_core.migrations.0401_pregnancy_breastfeeding_3065')

PREGNANCY = answers.PREGNANCY_STATUS_FIELD
BREASTFEEDING = answers.BREASTFEEDING_STATUS_FIELD
COMBINED = answers.COMBINED_FIELD


@pytest.fixture(autouse=True)
def _answers(db):
    """The choices 0401 seeds; pytest runs with --no-migrations."""
    for field_name, rows in MIGRATION.FIELD_CHOICES.items():
        for code, display, order, concept_code in rows:
            choice, _ = FieldChoice.objects.get_or_create(
                field_name=field_name, context_key='', code=code,
                defaults={'display': display, 'sort_order': order},
            )
            FieldChoiceCode.objects.get_or_create(
                choice=choice, vocabulary_id='LOINC', code=concept_code,
                defaults={'display': display, 'is_primary': True},
            )


@pytest.fixture
def observation_domain():
    return DomainFactory(domain_id='Observation', domain_name='Observation')


@pytest.fixture
def _projection_concepts(observation_domain):
    loinc = VocabularyFactory(vocabulary_id='LOINC')
    ConceptFactory(
        concept_id=32817, concept_code='32817', vocabulary_id='Type Concept',
        concept_name='EHR', domain=observation_domain,
    )
    question = ConceptFactory(
        concept_id=4000001, concept_code='82810-3', vocabulary_id='LOINC',
        concept_name='Pregnancy status', domain=observation_domain,
    )
    not_pregnant = ConceptFactory(
        concept_id=42530854, concept_code='LA26683-5', vocabulary_id='LOINC',
        concept_name='Not pregnant', domain=observation_domain,
    )
    pregnant = ConceptFactory(
        concept_id=45881770, concept_code='LA15173-0', vocabulary_id='LOINC',
        concept_name='Pregnant', domain=observation_domain,
    )
    unknown = ConceptFactory(
        concept_id=45877986, concept_code='LA4489-6', vocabulary_id='LOINC',
        concept_name='Unknown', domain=observation_domain,
    )
    return loinc, question, not_pregnant, pregnant, unknown


@pytest.fixture
def pregnancy_mapping(_projection_concepts):
    _vocab, question, *_answers = _projection_concepts
    return FieldConceptMapping.objects.create(
        field_name=PREGNANCY, concept=question, vocabulary_id='LOINC',
        concept_code='82810-3', omop_table='Observation', value_kind='concept',
        status='approved',
    )


# ---------------------------------------------------------------------------
# The two answers and the computed combination
# ---------------------------------------------------------------------------

def test_a_new_record_has_no_answers():
    record = PatientRecordFactory()

    assert record.pregnancy_status is None
    assert record.breastfeeding_status is None


def test_both_negative_answers_confirm_neither():
    record = PatientRecordFactory(
        pregnancy_status=answers.NOT_PREGNANT,
        breastfeeding_status=answers.NOT_CURRENTLY_BREASTFEEDING,
    )

    recompute_patient_record_fields(record)

    assert record.no_pregnancy_or_lactation_status is True


@pytest.mark.parametrize(('pregnancy', 'breastfeeding'), [
    (answers.PREGNANT, answers.NOT_CURRENTLY_BREASTFEEDING),
    (answers.PREGNANT, answers.CURRENTLY_BREASTFEEDING),
    (answers.NOT_PREGNANT, answers.CURRENTLY_BREASTFEEDING),
])
def test_a_positive_answer_denies_the_combined_answer(pregnancy, breastfeeding):
    record = PatientRecordFactory(
        pregnancy_status=pregnancy, breastfeeding_status=breastfeeding,
    )

    recompute_patient_record_fields(record)

    assert record.no_pregnancy_or_lactation_status is False


@pytest.mark.parametrize(('pregnancy', 'breastfeeding'), [
    (answers.NOT_PREGNANT, None),
    (None, answers.NOT_CURRENTLY_BREASTFEEDING),
    (answers.PREGNANCY_UNKNOWN, answers.NOT_CURRENTLY_BREASTFEEDING),
    (answers.NOT_PREGNANT, answers.PREGNANCY_UNKNOWN),
])
def test_a_missing_or_unknown_answer_stays_unknown(pregnancy, breastfeeding):
    record = PatientRecordFactory(
        pregnancy_status=pregnancy, breastfeeding_status=breastfeeding,
        no_pregnancy_or_lactation_status=True,
    )

    recompute_patient_record_fields(record)

    assert record.no_pregnancy_or_lactation_status is None


def test_a_blank_imported_answer_is_not_an_answer(pregnancy_mapping, _projection_concepts):
    _vocab, question, *_rest = _projection_concepts
    person = PersonFactory()
    PatientRecordFactory(person=person, no_pregnancy_or_lactation_status=True)
    ObservationFactory(
        person=person, observation_concept=question,
        observation_source_value='82810-3', observation_date='2026-12-01',
        value_as_string='',
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.pregnancy_status is None
    assert refreshed.no_pregnancy_or_lactation_status is True


def test_a_text_answer_in_another_case_is_normalised(
        pregnancy_mapping, _projection_concepts):
    _vocab, question, *_rest = _projection_concepts
    person = PersonFactory()
    PatientRecordFactory(person=person)
    ObservationFactory(
        person=person, observation_concept=question,
        observation_source_value='82810-3', observation_date='2026-12-01',
        value_as_string='PREGNANT',
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.pregnancy_status == answers.PREGNANT
    # A positive answer on either question settles the combination as False;
    # the missing breastfeeding answer does not make it unknown.
    assert refreshed.no_pregnancy_or_lactation_status is False


def test_a_refresh_keeps_the_legacy_answer_until_the_new_answers_exist():
    person = PersonFactory()
    PatientRecordFactory(person=person, no_pregnancy_or_lactation_status=True)

    refreshed = refresh_patient_record(person)

    assert refreshed.no_pregnancy_or_lactation_status is True
    assert refreshed.pregnancy_status is None
    assert refreshed.breastfeeding_status is None


def test_a_refresh_recomputes_once_an_answer_is_recorded():
    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_pregnancy_or_lactation_status=True,
        pregnancy_status=answers.PREGNANT,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.no_pregnancy_or_lactation_status is False


def test_a_stale_pending_marker_does_not_pin_the_old_answer():
    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_pregnancy_or_lactation_status=True,
        pregnancy_status=answers.PREGNANT,
        user_edited_fields=[COMBINED],
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.no_pregnancy_or_lactation_status is False
    assert COMBINED not in refreshed.user_edited_fields


def test_a_direct_edit_moves_the_combined_answer():
    person = PersonFactory()
    PatientRecordFactory(person=person, no_pregnancy_or_lactation_status=True)

    saved, result = apply_patient_form_patch(
        person,
        {PREGNANCY: answers.PREGNANT},
        allowed_fields={PREGNANCY},
    )

    assert PREGNANCY in result.applied
    assert saved.pregnancy_status == answers.PREGNANT
    assert saved.no_pregnancy_or_lactation_status is False


def test_a_whole_form_echo_keeps_the_legacy_answer():
    """An autosave echoes every value; an echoed NULL pair is not a clear."""
    person = PersonFactory()
    PatientRecordFactory(person=person, no_pregnancy_or_lactation_status=True)

    saved, _result = apply_patient_form_patch(
        person,
        {PREGNANCY: None, BREASTFEEDING: None, 'consent_capability': True},
        allowed_fields={PREGNANCY, BREASTFEEDING, 'consent_capability'},
    )

    assert saved.no_pregnancy_or_lactation_status is True


def test_clearing_both_answers_clears_the_combined_answer():
    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_pregnancy_or_lactation_status=True,
        pregnancy_status=answers.NOT_PREGNANT,
        breastfeeding_status=answers.NOT_CURRENTLY_BREASTFEEDING,
    )

    saved, _result = apply_patient_form_patch(
        person,
        {PREGNANCY: None, BREASTFEEDING: None},
        allowed_fields={PREGNANCY, BREASTFEEDING},
    )

    assert saved.pregnancy_status is None
    assert saved.breastfeeding_status is None
    assert saved.no_pregnancy_or_lactation_status is None


# ---------------------------------------------------------------------------
# Descriptor and write surface
# ---------------------------------------------------------------------------

def test_the_combined_field_is_computed_and_read_only():
    entry = build_writable_field_descriptor()[COMBINED]

    assert entry['kind'] == 'computed'
    assert entry['writable'] is False
    assert entry['inputs'] == [PREGNANCY, BREASTFEEDING]
    assert entry['value_kind'] == 'boolean'
    assert entry['tri_state'] is True
    assert COMBINED in get_serializer_read_only_fields()


def test_the_free_text_pregnancy_result_is_no_longer_writable():
    entry = build_writable_field_descriptor()['pregnancy_test_result_value']

    assert entry['kind'] == 'computed'
    assert entry['writable'] is False
    assert 'pregnancy_test_result_value' in get_serializer_read_only_fields()


def test_the_two_dropdowns_offer_the_ticket_answers():
    descriptor = build_writable_field_descriptor()

    assert [
        (option['value'], option.get('code'))
        for option in descriptor[PREGNANCY]['options']
    ] == [
        (answers.NOT_PREGNANT, 'LA26683-5'),
        (answers.PREGNANT, 'LA15173-0'),
        (answers.PREGNANCY_UNKNOWN, 'LA4489-6'),
    ]
    assert [
        (option['value'], option.get('code'))
        for option in descriptor[BREASTFEEDING]['options']
    ] == [
        (answers.CURRENTLY_BREASTFEEDING, 'LA29252-6'),
        (answers.NOT_CURRENTLY_BREASTFEEDING, 'LA29253-4'),
    ]
    assert MIGRATION.FIELDS[PREGNANCY][:2] == ('LOINC', '82810-3')
    assert MIGRATION.FIELDS[BREASTFEEDING][:2] == ('LOINC', '63895-7')


def test_an_answer_outside_the_list_is_refused():
    person = PersonFactory()
    PatientRecordFactory(person=person)
    client = APIClient()
    from patient_portal.models import Identity
    client.force_authenticate(Identity.objects.create_user(
        email='pregnancy-form@example.test', is_staff=True))

    response = client.patch(
        f'/api/v1/patient-records/{person.person_id}/',
        {PREGNANCY: 'Maybe'}, format='json',
    )

    assert response.status_code == 400, response.data
    assert PatientRecord.objects.get(person=person).pregnancy_status is None


# ---------------------------------------------------------------------------
# OMOP projection and read-back
# ---------------------------------------------------------------------------

def test_a_coded_answer_projects_to_value_as_concept(pregnancy_mapping, _projection_concepts):
    _vocab, _question, not_pregnant, *_rest = _projection_concepts
    person = PersonFactory()
    PatientRecordFactory(person=person)

    descriptor = build_writable_field_descriptor()
    projection = projection_for_descriptor(descriptor[PREGNANCY])

    assert projection['value_concept_map'][answers.NOT_PREGNANT] == not_pregnant.pk
    assert project_single_value(
        person, PREGNANCY, answers.NOT_PREGNANT, projection) is True

    row = Observation.objects.get(person=person, observation_source_value='82810-3')
    assert row.observation_concept_id == _question.pk
    assert row.value_as_string == answers.NOT_PREGNANT
    assert row.value_as_concept_id == not_pregnant.pk


def test_the_shared_form_writes_the_observation(
        pregnancy_mapping, _projection_concepts):
    _vocab, question, not_pregnant, *_rest = _projection_concepts
    person = PersonFactory()
    PatientRecordFactory(person=person)

    saved, result = apply_patient_form_patch(
        person, {PREGNANCY: answers.NOT_PREGNANT}, allowed_fields={PREGNANCY},
    )

    assert PREGNANCY in result.applied
    assert saved.pregnancy_status == answers.NOT_PREGNANT
    row = Observation.objects.get(person=person, observation_source_value='82810-3')
    assert row.observation_concept_id == question.pk
    assert row.value_as_concept_id == not_pregnant.pk


def test_a_fact_is_read_back_as_its_answer(pregnancy_mapping, _projection_concepts):
    _vocab, question, _not_pregnant, pregnant, _unknown = _projection_concepts
    person = PersonFactory()
    PatientRecordFactory(person=person)
    ObservationFactory(
        person=person, observation_concept=question,
        observation_source_value='82810-3', observation_date='2026-12-01',
        value_as_concept=pregnant,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.pregnancy_status == answers.PREGNANT


# ---------------------------------------------------------------------------
# Existing data is preserved
# ---------------------------------------------------------------------------

def test_a_loinc_2106_3_result_does_not_answer_the_boolean():
    person = PersonFactory()
    PatientRecordFactory(person=person)
    concept = ConceptFactory(concept_code='2106-3', concept_name='Pregnancy test')
    MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value='2106-3', measurement_date='2026-12-01',
        value_as_string='Negative',
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.pregnancy_test_result_value == 'Negative'
    assert refreshed.pregnancy_test_result is None


def test_the_snomed_concept_answers_the_boolean():
    person = PersonFactory()
    PatientRecordFactory(person=person)
    concept = ConceptFactory(
        concept_id=4094448, concept_code='250425007', concept_name='Pregnancy test negative',
    )
    FieldConceptMapping.objects.create(
        field_name='pregnancy_test_result', concept=concept,
        vocabulary_id='SNOMED', concept_code='250425007',
        omop_table='Observation', status='approved',
    )
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value='250425007', observation_date='2026-12-01',
        value_as_number=1,
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.pregnancy_test_result is True


def test_existing_loinc_2106_3_results_still_derive():
    person = PersonFactory()
    PatientRecordFactory(person=person)
    concept = ConceptFactory(concept_code='2106-3', concept_name='Pregnancy test')
    MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value='2106-3', measurement_date='2026-12-01',
        value_as_string='Negative',
    )

    refreshed = refresh_patient_record(person)

    assert refreshed.pregnancy_test_result_value == 'Negative'


def test_the_retirement_changes_no_observation():
    """The retirement is a mapping decision; no clinical fact is deleted."""
    person = PersonFactory()
    row = ObservationFactory(
        person=person, observation_source_value='2106-3',
        observation_date='2026-12-01', value_as_string='Negative',
    )

    run_data_migration('0401_pregnancy_breastfeeding_3065', 'seed')

    assert Observation.objects.filter(pk=row.pk).exists()
