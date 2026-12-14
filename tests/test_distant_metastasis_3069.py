"""Sites of distant metastasis is a multi-answer attribute across solid tumours (#3069).

The field is record-only until a curator approves a reviewed per-answer recipe;
an approved recipe writes one Observation per selected site and derivation
reads the same set back. ``None`` asserts that no site is involved and cannot
be stored beside a site; missing information stays unpopulated and is never
read as ``None``.
"""
import importlib
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import (
    DiseaseCategoryChoice, FieldChoice, FieldConceptMapping, FieldDiseaseMembership,
    FieldValueConceptMapping, Observation, PatientRecord,
)
from omop_core.services import field_value_mappings as fvm
from omop_core.services import multi_answer
from omop_core.services.answer_set_projection import (
    FIELDS as SET_FIELDS, SOURCE_PREFIXES, source_prefix,
)
from omop_core.services.omop_projection import CLEAR_VALUE
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.write_descriptor import build_writable_field_descriptor
from omop_core.signals import suppress_patient_record_refresh
from patient_portal.models import Identity
from tests.factories import (
    ConceptFactory, DomainFactory, ObservationFactory, PatientRecordFactory,
    PersonFactory, VocabularyFactory,
)
from tests.migration_utils import run_data_migration

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('disease_extensions')]

MIGRATION = importlib.import_module(
    'omop_core.migrations.0407_distant_metastasis_answers_3069')
FIELD = 'distant_metastasis_sites'
PREFIX = SOURCE_PREFIXES[FIELD]

ANSWERS = tuple(display for _, display in MIGRATION.FIELD_CHOICES[FIELD])


@pytest.fixture(autouse=True)
def _answers(db):
    """The option rows come from migration 0407, which pytest skips."""
    for order, (code, display) in enumerate(MIGRATION.FIELD_CHOICES[FIELD]):
        FieldChoice.objects.get_or_create(
            field_name=FIELD, code=code,
            defaults={'display': display, 'sort_order': order})
    DiseaseCategoryChoice.objects.get_or_create(code='BC', defaults={'label': 'Breast Cancer'})
    FieldDiseaseMembership.objects.get_or_create(
        field_name=FIELD, disease='BC', defaults={'provenance': MIGRATION.SEED_PROVENANCE})


def concept(code, *, vocab='LOINC', domain='Observation', name=None, **kwargs):
    VocabularyFactory(vocabulary_id=vocab, vocabulary_name=vocab, vocabulary_version='2026-09')
    DomainFactory(domain_id=domain, domain_name=domain)
    return ConceptFactory(
        vocabulary_id=vocab, concept_code=code, domain_id=domain,
        concept_name=name or f'{vocab} {code}', **kwargs)


def client():
    api = APIClient()
    api.force_authenticate(Identity.objects.create_user(
        email='distant-metastasis-3069@example.test', is_staff=True))
    return api


def record(**fields):
    return PatientRecordFactory(person=PersonFactory(), **fields)


def decide(field_name, answers):
    """Approve the answer decisions: concept -> mapped, None -> no_equivalent."""
    for code, target in answers.items():
        choice = FieldChoice.objects.get(field_name=field_name, code=code)
        if target is None:
            mapping = fvm.propose(
                choice, outcome='no_equivalent',
                rationale='No standard concept describes this non-anatomical answer.')
        else:
            mapping = fvm.propose(choice, concept_id=target.pk)
        fvm.approve(mapping)


def _observations(person, **filters):
    return Observation.objects.filter(person=person, **filters)


def _sites(person):
    return {
        row.observation_source_value: row
        for row in _observations(person).filter(observation_source_value__startswith=PREFIX)
    }


# ── Column, seed, proposal ──────────────────────────────────────────────────

def test_the_field_is_a_nullable_multi_answer_column():
    record_row = PatientRecord.objects.create(person=PersonFactory())
    assert record_row.distant_metastasis_sites is None

    record_row.distant_metastasis_sites = 'Bone, Lung'
    record_row.save()
    record_row.refresh_from_db()
    assert record_row.distant_metastasis_sites == 'Bone, Lung'


def test_the_seed_creates_answers_scope_and_a_proposed_mapping():
    # Prove the migration itself writes the answers and the scope, not the
    # test fixture: a deployed instance has neither before it runs.
    FieldChoice.objects.filter(field_name=FIELD).delete()
    FieldDiseaseMembership.objects.filter(field_name=FIELD).delete()
    run_data_migration('0407_distant_metastasis_answers_3069', 'seed')

    choices = list(FieldChoice.objects.filter(field_name=FIELD).order_by('sort_order'))
    assert [(c.code, c.display) for c in choices] == [
        ('bone', 'Bone'), ('lung', 'Lung'), ('liver', 'Liver'),
        ('central_nervous_system', 'Central Nervous System'),
        ('distant_lymph_nodes', 'Distant Lymph Nodes'),
        ('peritoneum', 'Peritoneum'), ('pleura', 'Pleura'), ('skin', 'Skin'),
        ('other', 'Other'), ('none', 'None'),
    ]
    assert FieldDiseaseMembership.objects.filter(field_name=FIELD, disease='BC').exists()

    mapping = FieldConceptMapping.objects.get(field_name=FIELD)
    assert mapping.status == 'proposed'
    assert mapping.concept_id is None
    assert mapping.omop_table == 'observation'
    assert mapping.multiple is True
    assert mapping.value_kind == 'concept'
    assert mapping.source_value == 'distant-metastasis'
    assert '44667-4' in mapping.notes

    candidates = {
        mapping.choice.code: mapping
        for mapping in FieldValueConceptMapping.objects.select_related('choice')
        if mapping.choice.field_name == FIELD
    }
    assert set(candidates) == {
        'bone', 'lung', 'liver', 'central_nervous_system', 'distant_lymph_nodes',
        'peritoneum', 'pleura', 'skin', 'other', 'none',
    }
    assert all(m.status == 'proposed' for m in candidates.values())
    assert candidates['bone'].vocabulary_id == 'LOINC'
    assert candidates['bone'].concept_code == 'LA4277-5'
    assert candidates['none'].concept_code == 'LA137-2'
    assert candidates['other'].outcome == 'no_equivalent'
    assert candidates['bone'].outcome == 'mapped'


def test_a_proposed_mapping_writes_no_fact_and_reads_none_back():
    run_data_migration('0407_distant_metastasis_answers_3069', 'seed')
    record_row = record()
    api = client()

    descriptor = build_writable_field_descriptor()
    entry = descriptor[FIELD]
    assert entry['writable'] is True
    assert entry['multiple'] is True
    assert 'projection' not in entry
    assert [option['value'] for option in entry['options']] == list(ANSWERS)

    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['Bone', 'Lung']}, format='json')
    assert response.status_code == 200, response.data
    record_row.refresh_from_db()
    assert record_row.distant_metastasis_sites == 'Bone, Lung'
    assert not _observations(record_row.person).exists()

    # An imported fact is not read while the mapping is a proposal either.
    question = concept('44667-4', name='Site of distant metastasis in Breast tumor')
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value=PREFIX + 'bone', value_as_string='Bone')
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Bone, Lung'
    assert _observations(record_row.person).count() == 1


# ── None cannot sit beside a site ───────────────────────────────────────────

def test_none_cannot_be_combined_with_a_site():
    with pytest.raises(multi_answer.AnswerConflict):
        multi_answer.normalise(['Bone', 'None'], field=FIELD)
    with pytest.raises(multi_answer.AnswerConflict):
        multi_answer.normalise('None, Lung', field=FIELD)
    assert multi_answer.normalise(['None'], field=FIELD) == 'None'
    # A null list item is missing input, never the answer None.
    assert multi_answer.normalise([None], field=FIELD) is None
    assert multi_answer.normalise(['Bone', None], field=FIELD) == 'Bone'
    # The rule belongs to the field, not to every multi-answer set.
    assert multi_answer.normalise(['None', 'Bone']) == 'None, Bone'


def test_the_api_refuses_none_beside_a_site_and_accepts_none_alone():
    record_row = record()
    api = client()

    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['Bone', 'None']}, format='json')
    assert response.status_code == 400
    assert FIELD in response.data
    record_row.refresh_from_db()
    assert record_row.distant_metastasis_sites is None

    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['None']}, format='json')
    assert response.status_code == 200, response.data
    record_row.refresh_from_db()
    assert record_row.distant_metastasis_sites == 'None'

    # A null item in the list is not the None answer.
    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: [None]}, format='json')
    assert response.status_code == 200, response.data
    record_row.refresh_from_db()
    assert record_row.distant_metastasis_sites is None


def test_the_shared_form_refuses_none_beside_a_site():
    record_row = record()
    api = client()

    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['None', 'Liver']}, format='json', HTTP_X_PATIENT_FORM='1')
    assert response.status_code == 400
    record_row.refresh_from_db()
    assert record_row.distant_metastasis_sites is None


# ── Approved recipe: one fact per site ──────────────────────────────────────

@pytest.fixture
def sites_recipe(settings):
    settings.CELERY_BROKER_URL = ''
    question = concept('44667-4', name='Site of distant metastasis in Breast tumor')
    sites = {
        'bone': concept('LA4277-5', name='Bone'),
        'lung': concept('LA4579-4', name='Lung'),
        'liver': concept('LA4584-4', name='Liver'),
        'none': concept('LA137-2', name='None'),
    }
    FieldConceptMapping.objects.create(
        field_name=FIELD, concept=question,
        vocabulary_id=question.vocabulary_id, concept_code=question.concept_code,
        omop_table='observation', source_value='distant-metastasis',
        value_kind='concept', multiple=True, status='approved', provenance='test')
    decide(FIELD, {**sites, 'other': None})
    return question, sites


def test_the_native_patch_writes_one_fact_per_site_and_reads_the_set_back(sites_recipe):
    _question, sites = sites_recipe
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['Bone', 'Lung']}, format='json')

    assert response.status_code == 200, response.data
    rows = _sites(record_row.person)
    assert set(rows) == {PREFIX + 'bone', PREFIX + 'lung'}
    # The question is the fact's concept; the LOINC answer is its value.
    assert rows[PREFIX + 'bone'].observation_concept_id == _question.pk
    assert rows[PREFIX + 'bone'].value_as_concept_id == sites['bone'].pk
    assert rows[PREFIX + 'bone'].value_as_string == 'Bone'
    assert rows[PREFIX + 'lung'].observation_concept_id == _question.pk
    assert rows[PREFIX + 'lung'].value_as_concept_id == sites['lung'].pk
    entry = build_writable_field_descriptor()[FIELD]
    assert entry['multiple'] is True
    assert {'bone', 'lung', 'liver', 'none'} <= set(entry['projection']['choice_projections'])
    assert entry['projection']['choice_projections']['bone']['value_kind'] == 'concept'
    record_row.refresh_from_db()
    assert FIELD not in record_row.user_edited_fields
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Bone, Lung'


def test_the_shared_form_writes_the_site_set(sites_recipe):
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['Liver']}, format='json', HTTP_X_PATIENT_FORM='1')

    assert response.status_code == 200, response.data
    rows = _sites(record_row.person)
    assert set(rows) == {PREFIX + 'liver'}
    assert rows[PREFIX + 'liver'].value_as_concept_id == sites_recipe[1]['liver'].pk
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Liver'


def test_none_alone_writes_the_none_fact(sites_recipe):
    _question, sites = sites_recipe
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['None']}, format='json')

    assert response.status_code == 200, response.data
    rows = _sites(record_row.person)
    assert set(rows) == {PREFIX + 'none'}
    assert rows[PREFIX + 'none'].observation_concept_id == _question.pk
    assert rows[PREFIX + 'none'].value_as_concept_id == sites['none'].pk
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'None'


def test_removing_a_site_clears_its_row_and_keeps_history(sites_recipe):
    yesterday = timezone.localdate() - timedelta(days=1)
    record_row = record()
    api = client()
    with patch('django.utils.timezone.localdate', return_value=yesterday):
        api.patch(f'/api/v1/patient-records/{record_row.person_id}/',
                  {FIELD: ['Bone', 'Lung']}, format='json')

    api.patch(f'/api/v1/patient-records/{record_row.person_id}/',
              {FIELD: ['Lung']}, format='json')

    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Lung'
    removed = _observations(record_row.person).get(
        observation_source_value=PREFIX + 'bone',
        observation_date=timezone.localdate())
    assert removed.value_source_value == CLEAR_VALUE
    assert _observations(record_row.person).filter(
        observation_source_value=PREFIX + 'bone',
        observation_date=yesterday, value_as_string='Bone').exists()


def test_missing_information_stays_unpopulated_and_is_not_none(sites_recipe):
    record_row = record()
    assert refresh_patient_record(record_row.person).distant_metastasis_sites is None

    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['Bone']}, format='json')
    assert response.status_code == 200, response.data
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: None}, format='json')
    assert response.status_code == 200, response.data
    record_row.refresh_from_db()
    assert record_row.distant_metastasis_sites is None
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == ''
    # No fact asserts "None" from an empty answer.
    assert not _observations(record_row.person).filter(
        observation_concept_id=sites_recipe[1]['none'].pk).exists()


def test_a_site_with_no_reviewed_concept_writes_nothing_and_stays_pending(sites_recipe):
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['Bone', 'Other']}, format='json')

    assert response.status_code == 200, response.data
    record_row.refresh_from_db()
    assert record_row.distant_metastasis_sites == 'Bone, Other'
    assert not _observations(record_row.person).exists()
    assert FIELD in record_row.user_edited_fields


def test_an_imported_observation_at_the_question_is_read_back(sites_recipe):
    question, sites = sites_recipe
    record_row = record()
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='44667-4',
            observation_date=timezone.localdate() - timedelta(days=3),
            value_as_concept=sites['lung'], value_as_string='Lung')
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='44667-4',
            observation_date=timezone.localdate() - timedelta(days=2),
            value_as_string='Liver')

    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Lung, Liver'


def test_a_contradictory_fact_set_publishes_no_answer(sites_recipe):
    record_row = record()
    with suppress_patient_record_refresh():
        for code, display in (('none', 'None'), ('bone', 'Bone')):
            ObservationFactory(
                person=record_row.person,
                observation_concept=sites_recipe[0],
                observation_source_value=PREFIX + code,
                value_as_string=display)
        record_row.distant_metastasis_sites = 'None'
        record_row.save()

    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'None'


def test_the_seed_is_additive_and_skips_a_missing_category():
    FieldChoice.objects.filter(field_name=FIELD).delete()
    FieldDiseaseMembership.objects.filter(field_name=FIELD).delete()
    run_data_migration('0407_distant_metastasis_answers_3069', 'seed')
    FieldChoice.objects.filter(field_name=FIELD, code='bone').update(display='Bone (curated)')
    run_data_migration('0407_distant_metastasis_answers_3069', 'seed')
    assert FieldChoice.objects.filter(field_name=FIELD).count() == 10
    assert FieldChoice.objects.get(field_name=FIELD, code='bone').display == 'Bone (curated)'

    FieldChoice.objects.filter(field_name=FIELD).delete()
    FieldDiseaseMembership.objects.filter(field_name=FIELD).delete()
    DiseaseCategoryChoice.objects.filter(code='BC').delete()
    run_data_migration('0407_distant_metastasis_answers_3069', 'seed')
    assert FieldChoice.objects.filter(field_name=FIELD).count() == 10
    assert not FieldDiseaseMembership.objects.filter(field_name=FIELD).exists()
    DiseaseCategoryChoice.objects.get_or_create(code='BC', defaults={'label': 'Breast Cancer'})


def test_a_stored_contradictory_set_is_not_projected(sites_recipe):
    from omop_core.services.omop_projection import project_single_value
    record_row = record(distant_metastasis_sites='Bone, None')
    projection = build_writable_field_descriptor()[FIELD]['projection']

    assert project_single_value(
        record_row.person, FIELD, 'Bone, None', projection) is False
    assert not _sites(record_row.person)


def test_an_edit_supersedes_an_older_import_and_a_newer_import_still_counts(sites_recipe):
    question, _sites = sites_recipe
    record_row = record()
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='44667-4',
            observation_date=timezone.localdate() - timedelta(days=2),
            value_as_string='Bone')
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Bone'

    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['Lung']}, format='json')
    assert response.status_code == 200, response.data
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Lung'

    # A newer import than the keyed edit counts again.
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='44667-4',
            observation_date=timezone.localdate() + timedelta(days=1),
            value_as_string='Bone')
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == (
        'Bone, Lung')


def test_clearing_the_record_supersedes_an_imported_site(sites_recipe):
    question, _sites = sites_recipe
    record_row = record(distant_metastasis_sites='Bone')
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='44667-4',
            observation_date=timezone.localdate() - timedelta(days=2),
            value_as_string='Bone')

    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: None}, format='json')
    assert response.status_code == 200, response.data
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == ''


def test_an_explicit_clear_of_imported_facts_removes_the_last_site(sites_recipe):
    from omop_core.services.omop_projection import CLEAR_VALUE
    question, _sites = sites_recipe
    record_row = record(distant_metastasis_sites='Bone')
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='44667-4',
            observation_date=timezone.localdate() - timedelta(days=2),
            value_as_string='Bone')
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='44667-4',
            observation_date=timezone.localdate() - timedelta(days=1),
            value_source_value=CLEAR_VALUE)

    assert refresh_patient_record(record_row.person).distant_metastasis_sites == ''


def test_a_renamed_label_keeps_the_stored_answer(sites_recipe):
    choice = FieldChoice.objects.get(field_name=FIELD, code='bone')
    choice.value = 'Bone'
    choice.display = 'Bone metastasis'
    choice.save()
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {FIELD: ['Bone']}, format='json')

    assert response.status_code == 200, response.data
    row = _sites(record_row.person)[PREFIX + 'bone']
    assert row.value_as_string == 'Bone'
    assert row.value_as_concept_id == sites_recipe[1]['bone'].pk
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Bone'


def test_a_shared_answer_concept_does_not_guess_the_site(sites_recipe):
    question, sites = sites_recipe
    skin = FieldChoice.objects.get(field_name=FIELD, code='skin')
    mapping = fvm.propose(skin, concept_id=sites['bone'].pk)
    fvm.approve(mapping)
    record_row = record(distant_metastasis_sites='Liver')
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='44667-4',
            observation_date=timezone.localdate() - timedelta(days=1),
            value_as_concept=sites['bone'])
    # Two live choices share the concept and the row has no text: no answer.
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Liver'

    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='44667-4',
            observation_date=timezone.localdate(),
            value_as_concept=sites['bone'], value_as_string='Skin')
    # Text names the choice even though the concept is shared.
    assert refresh_patient_record(record_row.person).distant_metastasis_sites == 'Skin'
