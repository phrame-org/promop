"""Breast tumor laterality and location are Breast Cancer attributes (#2969).

The disease list once encoded the side and the site in the disease name. Both
are patient-record answers now: a single choice and a multi-answer set, scoped
to Breast Cancer (#2331) and written to the record first, with no OMOP
projection until a mapping is reviewed.
"""
import importlib
import re
from pathlib import Path

import pytest
from rest_framework.test import APIClient

from omop_core.models import (
    DiseaseCategoryChoice, FieldChoice, FieldConceptMapping, FieldDiseaseMembership,
    Her2Status, PatientRecord,
)
from omop_core.services import disease_profiles, multi_answer
from omop_core.services.patient_record_service import (
    PATIENT_RECORD_OMOP_MAPPED_FIELDS, refresh_patient_record,
)
from omop_core.services.write_descriptor import (
    _DIRECT_MULTI_FIELDS, answer_options, build_writable_field_descriptor,
)
from patient_portal.models import Identity
from tests.factories import (
    ConceptFactory, ObservationFactory, PatientRecordFactory, PersonFactory,
    VocabularyFactory,
)
from tests.migration_utils import run_data_migration

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('disease_extensions')]

#: The migration's own table: the answers a fresh install and this suite get.
MIGRATION = importlib.import_module(
    'omop_core.migrations.0390_seed_breast_tumor_attributes')
BONE_MIGRATION = importlib.import_module(
    'omop_core.migrations.0391_bone_lesion_count_3076')
PREGNANCY_MIGRATION = importlib.import_module(
    'omop_core.migrations.0401_pregnancy_breastfeeding_3065')
CHOICES = MIGRATION.FIELD_CHOICES

LATERALITY = tuple(display for _, display in CHOICES['breast_tumor_laterality'])
LOCATION = tuple(display for _, display in CHOICES['breast_tumor_location'])


@pytest.fixture(autouse=True)
def _answers(db):
    """The option rows come from migration 0390, which pytest skips."""
    # SINGLE_FIELDS also holds bone_lesions, seeded by migration 0391.
    for order, (display, value, code) in enumerate(BONE_MIGRATION.ANSWERS):
        FieldChoice.objects.get_or_create(
            field_name='bone_lesions', code=code,
            defaults={'display': display, 'value': value,
                      'value_type': 'text', 'sort_order': order},
        )
    for field_name, answers in CHOICES.items():
        for order, (code, display) in enumerate(answers):
            FieldChoice.objects.get_or_create(
                field_name=field_name, code=code,
                defaults={'display': display, 'sort_order': order})
    # SINGLE_FIELDS also holds the two pregnancy answers, seeded by 0401.
    for field_name, rows in PREGNANCY_MIGRATION.FIELD_CHOICES.items():
        for code, display, order, _concept_code in rows:
            FieldChoice.objects.get_or_create(
                field_name=field_name, code=code,
                defaults={'display': display, 'sort_order': order})


def _constant(name):
    """The literal entries of a patientConstants.ts array."""
    source = (Path(__file__).resolve().parents[1]
              / 'frontend/src/components/PatientInfo/patientConstants.ts').read_text()
    match = re.search(rf'export const {name} = \[(.*?)\];', source, re.S)
    assert match, name
    return re.findall(r"'([^']*)'", match.group(1))


def _client():
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(
        email='breast-attributes-2969@example.test', is_staff=True))
    return client


def _record(**fields):
    return PatientRecordFactory(person=PersonFactory(), **fields)


def test_both_answers_are_nullable_record_columns():
    person = PersonFactory()
    record = PatientRecord.objects.create(person=person)

    assert record.breast_tumor_laterality is None
    assert record.breast_tumor_location is None

    record.breast_tumor_laterality = 'Left'
    record.breast_tumor_location = 'Upper Outer Quadrant (UOQ), Nipple and Areola'
    record.save()
    record.refresh_from_db()
    assert record.breast_tumor_laterality == 'Left'
    assert record.breast_tumor_location == 'Upper Outer Quadrant (UOQ), Nipple and Areola'


def test_the_descriptor_offers_a_single_choice_and_a_multi_answer_set():
    record = _record()
    response = _client().get(
        '/api/v1/patient-records/writable-fields/',
        {'person_id': record.person_id}, HTTP_X_PATIENT_FORM='1')

    laterality = response.data['breast_tumor_laterality']
    assert laterality['writable'] is True
    assert not laterality.get('multiple')
    assert [option['value'] for option in laterality['options']] == list(LATERALITY)

    location = response.data['breast_tumor_location']
    assert location['writable'] is True
    assert location['multiple'] is True
    assert [option['value'] for option in location['options']] == list(LOCATION)


def test_a_list_patch_stores_the_location_as_one_comma_joined_answer():
    record = _record()
    response = _client().patch(
        f'/api/v1/patient-records/{record.person_id}/',
        {'breast_tumor_location': ['Lower Outer Quadrant (LOQ)', 'Axillary Tail of Breast']},
        format='json', HTTP_X_PATIENT_FORM='1')

    assert response.status_code == 200, response.data.get('write')
    record.refresh_from_db()
    assert record.breast_tumor_location == 'Lower Outer Quadrant (LOQ), Axillary Tail of Breast'


def test_the_native_patch_accepts_the_list_and_the_laterality_text():
    record = _record()
    response = _client().patch(
        f'/api/v1/patient-records/{record.person_id}/',
        {'breast_tumor_location': ['Upper Inner Quadrant (UIQ)'],
         'breast_tumor_laterality': 'Right'},
        format='json')

    assert response.status_code == 200, response.data
    record.refresh_from_db()
    assert record.breast_tumor_location == 'Upper Inner Quadrant (UIQ)'
    assert record.breast_tumor_laterality == 'Right'


def test_an_unknown_location_is_refused_and_nothing_is_written():
    record = _record(breast_tumor_location='Upper Outer Quadrant (UOQ)')
    response = _client().patch(
        f'/api/v1/patient-records/{record.person_id}/',
        {'breast_tumor_location': ['Upper Outer Quadrant (UOQ)', 'Chest wall']},
        format='json')

    assert response.status_code == 400, response.data
    record.refresh_from_db()
    assert record.breast_tumor_location == 'Upper Outer Quadrant (UOQ)'


def test_an_unknown_laterality_is_refused_on_both_write_paths():
    record = _record(breast_tumor_laterality='Left')
    client = _client()

    native = client.patch(
        f'/api/v1/patient-records/{record.person_id}/',
        {'breast_tumor_laterality': 'Both'}, format='json')
    assert native.status_code == 400, native.data
    record.refresh_from_db()
    assert record.breast_tumor_laterality == 'Left'

    shared = client.patch(
        f'/api/v1/patient-records/{record.person_id}/',
        {'breast_tumor_laterality': 'Left, Right'},
        format='json', HTTP_X_PATIENT_FORM='1')
    assert shared.status_code == 400, shared.data
    record.refresh_from_db()
    assert record.breast_tumor_laterality == 'Left'


def test_a_mapping_cannot_fill_the_multi_site_answer_from_one_fact():
    record = _record()
    VocabularyFactory(vocabulary_id='SNOMED')
    concept = ConceptFactory(vocabulary_id='SNOMED', concept_code='X-2969-LOCATION')
    FieldConceptMapping.objects.create(
        field_name='breast_tumor_location', concept=concept,
        omop_table='observation', source_value='breast-site',
        value_kind='string', status='approved')
    ObservationFactory(
        person=record.person, observation_concept=concept,
        observation_source_value='breast-site',
        value_as_string='Upper Outer Quadrant (UOQ)')

    refresh_patient_record(record.person)
    record.refresh_from_db()

    # The descriptor has no projection for the set, and one scalar fact cannot
    # be read back as the whole answer.
    assert record.breast_tumor_location in (None, '')


def test_both_attributes_are_breast_cancers_extension_only():
    assert {'breast_tumor_laterality', 'breast_tumor_location'} <= set(
        disease_profiles.extension_fields('BC'))
    for disease in ('MM', 'FL', 'CLL', 'MCL', 'Other'):
        assert not {'breast_tumor_laterality', 'breast_tumor_location'} & set(
            disease_profiles.extension_fields(disease)), disease


def test_the_answer_inventories_stay_tied_to_the_descriptor():
    # The wire normaliser and the descriptor must agree on which fields are
    # sets; one list alone is the #2574 bug (a list stringified into a scalar).
    assert _DIRECT_MULTI_FIELDS == multi_answer.FIELDS
    answer_fields = multi_answer.FIELDS | multi_answer.SINGLE_FIELDS
    # A field the validator knows must have a descriptor entry, or a PATCH
    # silently stops validating it (empty options accept anything).
    assert answer_fields <= PATIENT_RECORD_OMOP_MAPPED_FIELDS
    assert multi_answer.FIELDS <= _DIRECT_MULTI_FIELDS

    descriptor = build_writable_field_descriptor()
    for field_name in multi_answer.SINGLE_FIELDS:
        entry = descriptor[field_name]
        assert not entry.get('multiple'), field_name
        assert entry['options'], field_name

    # The narrow reader the PATCH validates against offers exactly what the
    # editor shows. Another list field's answers may not be seeded in this test.
    for field_name in multi_answer.FIELDS | multi_answer.SINGLE_FIELDS:
        shown = descriptor[field_name].get('options', [])
        if shown:
            assert [option['value'] for option in answer_options({field_name})[field_name]] == [
                option['value'] for option in shown], field_name
    assert answer_options({'breast_tumor_location'})['breast_tumor_location']
    assert answer_options({'breast_tumor_laterality'})['breast_tumor_laterality']


def test_the_seed_migration_adds_the_answers_and_skips_a_missing_category():
    FieldChoice.objects.filter(field_name__in=(
        'breast_tumor_laterality', 'breast_tumor_location')).delete()
    FieldDiseaseMembership.objects.filter(field_name__in=(
        'breast_tumor_laterality', 'breast_tumor_location')).delete()
    DiseaseCategoryChoice.objects.filter(code='BC').delete()

    run_data_migration('0390_seed_breast_tumor_attributes', 'seed')
    # The answers are not disease-specific; only the scope waits for the category.
    assert FieldChoice.objects.filter(
        field_name='breast_tumor_laterality').count() == len(LATERALITY)
    assert not FieldDiseaseMembership.objects.filter(
        field_name='breast_tumor_laterality').exists()

    DiseaseCategoryChoice.objects.create(code='BC', label='Breast Cancer')
    run_data_migration('0390_seed_breast_tumor_attributes', 'seed')

    assert FieldChoice.objects.filter(
        field_name='breast_tumor_laterality').count() == len(LATERALITY)
    assert FieldChoice.objects.filter(
        field_name='breast_tumor_location').count() == len(LOCATION)
    assert set(FieldDiseaseMembership.objects.filter(
        field_name__in=('breast_tumor_laterality', 'breast_tumor_location'),
        disease='BC').values_list('field_name', flat=True)) == {
            'breast_tumor_laterality', 'breast_tumor_location'}
    for field_name, answers in CHOICES.items():
        assert list(FieldChoice.objects.filter(field_name=field_name)
                    .order_by('sort_order').values_list('code', 'display')) == list(answers)

    # A replay adds nothing, and a curator's label survives it.
    FieldChoice.objects.filter(
        field_name='breast_tumor_laterality', code='left').update(display='Left breast')
    run_data_migration('0390_seed_breast_tumor_attributes', 'seed')
    assert FieldChoice.objects.filter(
        field_name='breast_tumor_laterality').count() == len(LATERALITY)
    assert FieldChoice.objects.get(
        field_name='breast_tumor_laterality', code='left').display == 'Left breast'


def test_an_approved_vocabulary_mapping_is_read_the_way_the_descriptor_reads_it():
    FieldChoice.objects.get_or_create(
        field_name='protein_expressions', code='cd5-pos',
        defaults={'display': 'CD5 +ve', 'sort_order': 0})
    Her2Status.objects.create(code='pos', title='Positive')
    concept = ConceptFactory(concept_code='X-2969-VOCAB')
    for field_name in ('breast_tumor_laterality', 'breast_tumor_location',
                       'protein_expressions'):
        FieldConceptMapping.objects.create(
            field_name=field_name, concept=concept, vocabulary_id='SNOMED',
            concept_code=concept.concept_code, omop_table='observation',
            source_value=f'x-2969-{field_name}', value_kind='string', status='approved',
            value_vocabulary='Her2Status')

    descriptor = build_writable_field_descriptor()
    for field_name in multi_answer.FIELDS | multi_answer.SINGLE_FIELDS:
        assert [option['value'] for option in answer_options({field_name})[field_name]] == [
            option['value'] for option in descriptor[field_name].get('options', [])], field_name
    # The direct multi-answer branch keeps the curated FieldChoice set, whatever
    # a mapping says; the single answer follows its vocabulary, as the editor.
    assert [option['value'] for option in answer_options(
        {'breast_tumor_location'})['breast_tumor_location']] == list(LOCATION)
    assert [option['value'] for option in descriptor[
        'breast_tumor_laterality']['options']] == ['Positive']


def test_the_tab_lists_the_seeded_answers():
    assert _constant('BREAST_TUMOR_LATERALITY_OPTIONS') == list(LATERALITY)
    assert _constant('BREAST_TUMOR_LOCATION_OPTIONS') == list(LOCATION)
