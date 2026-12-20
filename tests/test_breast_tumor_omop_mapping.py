"""Breast laterality and location reach OMOP only through reviewed mappings (#3103).

The attributes stay record-only while their mappings are proposed. An approved
recipe writes the fact on both write paths and derivation reads the same value
back; a value no curator has decided is never guessed.
"""
import importlib
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import (
    FieldChoice, FieldChoiceAlias, FieldConceptMapping, FieldValueConceptMapping,
    Observation,
)
from omop_core.services import field_value_mappings as fvm
from omop_core.services.answer_set_projection import FIELDS as SET_FIELDS, SOURCE_PREFIX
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

SEED = importlib.import_module('omop_core.migrations.0390_seed_breast_tumor_attributes')
PROPOSAL = importlib.import_module('omop_core.migrations.0392_propose_breast_tumor_mappings')

LATERALITY = 'breast_tumor_laterality'
LOCATION = 'breast_tumor_location'


@pytest.fixture(autouse=True)
def _answers(db):
    """The option rows come from migration 0390, which pytest skips."""
    for field_name, answers in SEED.FIELD_CHOICES.items():
        for order, (code, display) in enumerate(answers):
            FieldChoice.objects.get_or_create(
                field_name=field_name, code=code,
                defaults={'display': display, 'sort_order': order})
    from omop_core.services import disease_profiles
    disease_profiles.seed()


def concept(code, *, vocab='SNOMED', domain='Observation', name=None, **kwargs):
    VocabularyFactory(vocabulary_id=vocab, vocabulary_name=vocab, vocabulary_version='2026-09')
    DomainFactory(domain_id=domain, domain_name=domain)
    return ConceptFactory(
        vocabulary_id=vocab, concept_code=code, domain_id=domain,
        concept_name=name or f'{vocab} {code}', **kwargs)


def client():
    api = APIClient()
    api.force_authenticate(Identity.objects.create_user(
        email='breast-mapping-3103@example.test', is_staff=True))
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


SOURCE_KEY = {LATERALITY: 'breast-laterality', LOCATION: 'breast-location'}


def approve_field(field_name, question, *, multiple, value_kind='string'):
    return FieldConceptMapping.objects.create(
        field_name=field_name, concept=question,
        vocabulary_id=question.vocabulary_id, concept_code=question.concept_code,
        omop_table='observation', source_value=SOURCE_KEY[field_name],
        value_kind=value_kind, multiple=multiple, status='approved',
        provenance='test')


@pytest.fixture
def laterality_recipe(settings):
    settings.CELERY_BROKER_URL = ''
    question = concept('272741003', name='Laterality')
    left, right, bilateral = (
        concept('7771000', name='Left'),
        concept('24028007', name='Right'),
        concept('51440002', name='Bilateral'),
    )
    approve_field(LATERALITY, question, multiple=False, value_kind='concept')
    decide(LATERALITY, {'left': left, 'right': right, 'bilateral': bilateral,
                        'unknown': None})
    return question, {'left': left, 'right': right, 'bilateral': bilateral}


@pytest.fixture
def location_recipe(settings):
    settings.CELERY_BROKER_URL = ''
    question = concept('21855-2', name='Primary site Cancer')
    sites = {
        'uoq': concept('76365002', name='Upper outer quadrant of breast'),
        'uiq': concept('77831004', name='Upper inner quadrant of breast'),
        'loq': concept('33564002', name='Lower outer quadrant of breast'),
    }
    approve_field(LOCATION, question, multiple=True)
    decide(LOCATION, {**sites, 'unknown': None})
    return question, sites


def _observations(person, **filters):
    return Observation.objects.filter(person=person, **filters)


# ── Proposed: no fact, no readback ─────────────────────────────────────────

def test_the_seed_proposes_the_recipes_and_the_answer_candidates():
    run_data_migration('0392_propose_breast_tumor_mappings', 'seed')

    assert SET_FIELDS == frozenset({LOCATION, 'distant_metastasis_sites'})

    for field_name in (LATERALITY, LOCATION):
        mapping = FieldConceptMapping.objects.get(field_name=field_name)
        assert mapping.status == 'proposed'
        assert mapping.concept_id is None
        assert mapping.omop_table == 'observation'
        assert mapping.notes
    assert FieldConceptMapping.objects.get(field_name=LOCATION).multiple is True

    candidates = {
        mapping.choice.code: mapping
        for mapping in FieldValueConceptMapping.objects.select_related('choice')
        if mapping.role == 'value_as_concept'
    }
    assert set(candidates) == {
        'left', 'right', 'bilateral', 'unknown',
        'uoq', 'uiq', 'loq', 'liq', 'central', 'nipple_areola',
        'axillary_tail', 'overlapping', 'other',
    }
    assert all(m.status == 'proposed' for m in candidates.values())
    assert candidates['left'].vocabulary_id == 'SNOMED'
    assert candidates['left'].outcome == 'mapped'
    assert candidates['unknown'].outcome == 'no_equivalent'
    assert candidates['other'].outcome == 'no_equivalent'
    # Legacy spellings resolve to the same answer.
    assert FieldChoiceAlias.objects.filter(
        field_name=LOCATION, alias_key='upper inner quadrant of breast',
        choice__code='uiq').exists()
    assert FieldChoiceAlias.objects.filter(
        field_name=LATERALITY, alias_key='left breast', choice__code='left').exists()


def test_a_proposed_mapping_writes_no_fact_and_reads_none_back():
    run_data_migration('0392_propose_breast_tumor_mappings', 'seed')
    record_row = record()
    api = client()

    descriptor = build_writable_field_descriptor()
    assert 'projection' not in descriptor[LATERALITY]
    assert 'projection' not in descriptor[LOCATION]
    assert descriptor[LOCATION]['multiple'] is True

    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LATERALITY: 'Left', LOCATION: ['Upper Outer Quadrant (UOQ)']},
        format='json')
    assert response.status_code == 200, response.data
    record_row.refresh_from_db()
    assert record_row.breast_tumor_laterality == 'Left'
    assert record_row.breast_tumor_location == 'Upper Outer Quadrant (UOQ)'
    assert not _observations(record_row.person).exists()

    # An imported fact is not read while the mapping is a proposal either.
    question = concept('272741003')
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='breast-laterality',
            value_as_concept=concept('24028007'))
    assert refresh_patient_record(record_row.person).breast_tumor_laterality == 'Left'
    # The imported row is the only fact: no projection row was added.
    assert _observations(record_row.person).count() == 1


# ── Laterality: one coded question fact ────────────────────────────────────

def test_the_native_patch_writes_the_coded_laterality_and_reads_it_back(laterality_recipe):
    question, sides = laterality_recipe
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LATERALITY: 'Right'}, format='json')

    assert response.status_code == 200, response.data
    row = _observations(record_row.person).get()
    assert row.observation_concept_id == question.pk
    assert row.observation_source_value == 'breast-laterality'
    assert row.value_as_string == 'Right'
    assert row.value_as_concept_id == sides['right'].pk
    entry = build_writable_field_descriptor()[LATERALITY]
    assert entry['projection']['value_concept_map']['Right'] == sides['right'].pk
    record_row.refresh_from_db()
    assert LATERALITY not in record_row.user_edited_fields
    assert refresh_patient_record(record_row.person).breast_tumor_laterality == 'Right'


def test_the_shared_form_writes_the_same_laterality_fact(laterality_recipe):
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LATERALITY: 'Left'}, format='json', HTTP_X_PATIENT_FORM='1')

    assert response.status_code == 200, response.data
    row = _observations(record_row.person).get()
    assert (row.value_as_string, row.value_as_concept_id) == (
        'Left', laterality_recipe[1]['left'].pk)
    assert LATERALITY not in response.data['write']['rejected']


def test_a_concept_only_import_answers_the_laterality(laterality_recipe):
    question, sides = laterality_recipe
    record_row = record()
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=question,
            observation_source_value='breast-laterality',
            value_as_concept=sides['bilateral'])

    assert refresh_patient_record(record_row.person).breast_tumor_laterality == 'Bilateral'


# ── Location: one fact per site ────────────────────────────────────────────

def _sites(person):
    return {
        row.observation_source_value: row
        for row in _observations(person).filter(
            observation_source_value__startswith=SOURCE_PREFIX)
    }


def test_the_native_patch_writes_one_fact_per_site_and_reads_the_set_back(location_recipe):
    _question, sites = location_recipe
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Upper Outer Quadrant (UOQ)', 'Upper Inner Quadrant (UIQ)']},
        format='json')

    assert response.status_code == 200, response.data
    rows = _sites(record_row.person)
    assert set(rows) == {SOURCE_PREFIX + 'uoq', SOURCE_PREFIX + 'uiq'}
    assert rows[SOURCE_PREFIX + 'uoq'].observation_concept_id == sites['uoq'].pk
    assert rows[SOURCE_PREFIX + 'uoq'].value_as_string == 'Upper Outer Quadrant (UOQ)'
    assert rows[SOURCE_PREFIX + 'uiq'].observation_concept_id == sites['uiq'].pk
    entry = build_writable_field_descriptor()[LOCATION]
    assert entry['multiple'] is True
    assert set(entry['projection']['choice_projections']) == {'uoq', 'uiq', 'loq'}
    record_row.refresh_from_db()
    assert LOCATION not in record_row.user_edited_fields
    assert refresh_patient_record(record_row.person).breast_tumor_location == (
        'Upper Outer Quadrant (UOQ), Upper Inner Quadrant (UIQ)')


def test_the_shared_form_writes_the_site_set(location_recipe):
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Lower Outer Quadrant (LOQ)']},
        format='json', HTTP_X_PATIENT_FORM='1')

    assert response.status_code == 200, response.data
    assert set(_sites(record_row.person)) == {SOURCE_PREFIX + 'loq'}
    assert refresh_patient_record(record_row.person).breast_tumor_location == (
        'Lower Outer Quadrant (LOQ)')


def test_removing_a_site_clears_its_row_and_keeps_history(location_recipe):
    yesterday = timezone.localdate() - timedelta(days=1)
    record_row = record()
    api = client()
    with patch('django.utils.timezone.localdate', return_value=yesterday):
        api.patch(f'/api/v1/patient-records/{record_row.person_id}/',
                  {LOCATION: ['Upper Outer Quadrant (UOQ)', 'Lower Outer Quadrant (LOQ)']},
                  format='json')

    api.patch(f'/api/v1/patient-records/{record_row.person_id}/',
              {LOCATION: ['Lower Outer Quadrant (LOQ)']}, format='json')

    assert refresh_patient_record(record_row.person).breast_tumor_location == (
        'Lower Outer Quadrant (LOQ)')
    removed = _observations(record_row.person).get(
        observation_source_value=SOURCE_PREFIX + 'uoq',
        observation_date=timezone.localdate())
    assert removed.value_source_value == CLEAR_VALUE
    assert _observations(record_row.person).filter(
        observation_source_value=SOURCE_PREFIX + 'uoq',
        observation_date=yesterday, value_as_string='Upper Outer Quadrant (UOQ)').exists()


def test_a_site_with_no_reviewed_concept_writes_nothing_and_stays_pending(location_recipe):
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Upper Outer Quadrant (UOQ)', 'Unknown']}, format='json')

    assert response.status_code == 200, response.data
    record_row.refresh_from_db()
    assert record_row.breast_tumor_location == 'Upper Outer Quadrant (UOQ), Unknown'
    assert not _observations(record_row.person).exists()
    assert LOCATION in record_row.user_edited_fields

    # The reviewed site alone still projects.
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Upper Outer Quadrant (UOQ)']}, format='json')
    assert response.status_code == 200, response.data
    assert set(_sites(record_row.person)) == {SOURCE_PREFIX + 'uoq'}


def test_a_legacy_backfill_spelling_projects_under_the_reviewed_site(location_recipe):
    run_data_migration('0392_propose_breast_tumor_mappings', 'seed')
    record_row = record(breast_tumor_location='Upper Inner Quadrant of Breast')
    api = client()

    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Lower Outer Quadrant (LOQ)', 'Upper Inner Quadrant of Breast']},
        format='json')

    assert response.status_code == 200, response.data
    record_row.refresh_from_db()
    assert record_row.breast_tumor_location == (
        'Lower Outer Quadrant (LOQ), Upper Inner Quadrant of Breast')
    rows = _sites(record_row.person)
    assert set(rows) == {SOURCE_PREFIX + 'loq', SOURCE_PREFIX + 'uiq'}
    # The record's own text is preserved on the fact that carries it.
    assert rows[SOURCE_PREFIX + 'uiq'].value_as_string == 'Upper Inner Quadrant of Breast'
    # Readback returns the field's canonical answer order, membership intact.
    assert refresh_patient_record(record_row.person).breast_tumor_location == (
        'Upper Inner Quadrant of Breast, Lower Outer Quadrant (LOQ)')


def test_an_unlisted_site_writes_nothing(location_recipe):
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Chest wall']}, format='json')

    assert response.status_code == 400, response.data
    record_row.refresh_from_db()
    assert not _observations(record_row.person).exists()


# ── Authorship, decisions and clears ──────────────────────────────────────

def test_a_patient_answer_keeps_its_self_report_type_on_every_site(location_recipe):
    from omop_core.models import ProvenanceRecord
    from omop_core.services.omop_projection import project_single_value, projection_for_descriptor

    ConceptFactory(concept_id=32865, vocabulary_id='Type Concept', concept_code='32865',
                   concept_name='Patient self-report')
    record_row = record()
    projection = projection_for_descriptor(build_writable_field_descriptor()[LOCATION])
    assert project_single_value(
        record_row.person, LOCATION, 'Lower Outer Quadrant (LOQ)', projection,
        acknowledge_existing=True, type_concept_id=32865,
        patient_user_id='issuer|subject')

    row = _sites(record_row.person)[SOURCE_PREFIX + 'loq']
    assert row.observation_type_concept_id == 32865
    assert ProvenanceRecord.objects.filter(
        object_id=row.pk, source='PATIENT_SELF', source_user_id='issuer|subject').exists()


def test_a_withdrawn_answer_decision_still_clears_the_written_site(location_recipe):
    record_row = record()
    api = client()
    api.patch(f'/api/v1/patient-records/{record_row.person_id}/',
              {LOCATION: ['Upper Outer Quadrant (UOQ)', 'Lower Outer Quadrant (LOQ)']},
              format='json')

    decision = FieldValueConceptMapping.objects.get(
        choice__field_name=LOCATION, choice__code='uoq', status='approved')
    fvm.reject(decision, rationale='withdrawn in the test')

    response = api.patch(f'/api/v1/patient-records/{record_row.person_id}/',
                         {LOCATION: ['Lower Outer Quadrant (LOQ)']}, format='json')
    assert response.status_code == 200, response.data

    cleared = _observations(record_row.person).filter(
        observation_source_value=SOURCE_PREFIX + 'uoq').order_by('-observation_id').first()
    assert cleared.value_source_value == CLEAR_VALUE
    assert refresh_patient_record(record_row.person).breast_tumor_location == (
        'Lower Outer Quadrant (LOQ)')


def test_a_final_imported_clear_empties_the_record(location_recipe):
    _question, sites = location_recipe
    record_row = record()
    client().patch(f'/api/v1/patient-records/{record_row.person_id}/',
                   {LOCATION: ['Upper Outer Quadrant (UOQ)']}, format='json')
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=sites['uoq'],
            observation_date=timezone.localdate(),
            observation_source_value=SOURCE_PREFIX + 'uoq',
            value_source_value=CLEAR_VALUE)

    assert refresh_patient_record(record_row.person).breast_tumor_location == ''


def test_a_primary_code_alone_does_not_authorize_an_answer(location_recipe):
    from omop_core.models import FieldChoiceCode

    central = concept('49058007', name='Central portion of breast')
    choice = FieldChoice.objects.get(field_name=LOCATION, code='central')
    FieldChoiceCode.objects.create(
        choice=choice, vocabulary_id='SNOMED', code='49058007',
        display='Central portion of breast', is_primary=True)
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Central Portion of Breast']}, format='json')

    assert response.status_code == 200, response.data
    assert not _observations(record_row.person).exists()
    record_row.refresh_from_db()
    assert LOCATION in record_row.user_edited_fields
    assert FieldValueConceptMapping.objects.filter(
        choice=choice, status='approved').exists() is False


def test_the_table_spelling_saved_by_the_editor_is_normalised(location_recipe):
    FieldConceptMapping.objects.filter(field_name=LOCATION).update(omop_table='Observation')
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Lower Outer Quadrant (LOQ)']}, format='json')

    assert response.status_code == 200, response.data
    assert set(_sites(record_row.person)) == {SOURCE_PREFIX + 'loq'}


def test_two_answers_sharing_a_concept_read_by_their_own_key(location_recipe):
    _question, sites = location_recipe
    uiq = FieldChoice.objects.get(field_name=LOCATION, code='uiq')
    fvm.approve(fvm.propose(uiq, concept_id=sites['uoq'].pk))
    record_row = record()
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=sites['uoq'],
            observation_source_value=SOURCE_PREFIX + 'uiq', value_as_concept=sites['uoq'])

    assert refresh_patient_record(record_row.person).breast_tumor_location == (
        'Upper Inner Quadrant (UIQ)')


def test_an_answer_approved_after_the_field_mapping_projects_the_pending_edit(location_recipe):
    central = concept('49058007', name='Central portion of breast')
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Central Portion of Breast']}, format='json')
    assert response.status_code == 200, response.data
    assert not _observations(record_row.person).exists()

    choice = FieldChoice.objects.get(field_name=LOCATION, code='central')
    fvm.approve(fvm.propose(choice, concept_id=central.pk))

    assert set(_sites(record_row.person)) == {SOURCE_PREFIX + 'central'}
    record_row.refresh_from_db()
    assert LOCATION not in record_row.user_edited_fields


def test_only_an_approved_mapping_switches_the_reader_on(location_recipe):
    _question, sites = location_recipe
    FieldConceptMapping.objects.filter(field_name=LOCATION).update(status='proposed')
    record_row = record()
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=record_row.person, observation_concept=sites['uoq'],
            observation_source_value=SOURCE_PREFIX + 'uoq',
            value_as_string='Upper Outer Quadrant (UOQ)')

    assert refresh_patient_record(record_row.person).breast_tumor_location is None

    mapping = FieldConceptMapping.objects.get(field_name=LOCATION)
    mapping.status = 'approved'
    mapping.save()

    assert refresh_patient_record(record_row.person).breast_tumor_location == (
        'Upper Outer Quadrant (UOQ)')


def test_a_retired_answer_does_not_shadow_the_one_that_replaced_it(location_recipe):
    _question, sites = location_recipe
    from omop_core.services import field_choices

    retired = FieldChoice.objects.get(field_name=LOCATION, code='uoq')
    field_choices.rename(retired, 'Upper Outer Quadrant, retired')
    field_choices.set_retired(retired, True)
    replacement = FieldChoice.objects.create(
        field_name=LOCATION, display='Upper Outer Quadrant (UOQ)',
        code='uoq_replacement', sort_order=0)
    decide(LOCATION, {'uoq_replacement': sites['uoq']})

    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Upper Outer Quadrant (UOQ)']}, format='json')

    assert response.status_code == 200, response.data
    assert set(_sites(record_row.person)) == {SOURCE_PREFIX + 'uoq_replacement'}

    # Retiring the answer afterwards must not strand the written fact: a
    # deselect still clears the row it is, and readback sees the clear.
    field_choices.set_retired(replacement, True)
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/', {LOCATION: []}, format='json')
    assert response.status_code == 200, response.data
    assert _sites(record_row.person)[SOURCE_PREFIX + 'uoq_replacement'].value_source_value == (
        CLEAR_VALUE)
    assert refresh_patient_record(record_row.person).breast_tumor_location == ''


def test_a_retired_answers_concept_never_authorizes_the_live_answer(location_recipe):
    _question, _answer_concepts = location_recipe
    from omop_core.services import field_choices

    retired = FieldChoice.objects.get(field_name=LOCATION, code='uoq')
    field_choices.rename(retired, 'Upper Outer Quadrant, retired')
    field_choices.set_retired(retired, True)
    live = FieldChoice.objects.create(
        field_name=LOCATION, display='Upper Outer Quadrant (UOQ)',
        code='uoq_live', sort_order=0)

    record_row = record()
    api = client()
    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Upper Outer Quadrant (UOQ)']}, format='json')
    assert response.status_code == 200, response.data
    assert not _observations(record_row.person).exists()
    record_row.refresh_from_db()
    assert LOCATION in record_row.user_edited_fields

    live_concept = concept('1111111', name='Live upper outer quadrant')
    fvm.approve(fvm.propose(live, concept_id=live_concept.pk))

    row = _sites(record_row.person)[SOURCE_PREFIX + 'uoq_live']
    assert row.observation_concept_id == live_concept.pk
    record_row.refresh_from_db()
    assert LOCATION not in record_row.user_edited_fields


def test_an_approved_row_without_a_concept_or_a_set_stays_record_only(location_recipe):
    record_row = record()
    api = client()
    FieldConceptMapping.objects.filter(field_name=LOCATION).update(concept=None)
    assert 'projection' not in build_writable_field_descriptor()[LOCATION]
    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Upper Outer Quadrant (UOQ)']}, format='json')
    assert response.status_code == 200, response.data
    assert not _observations(record_row.person).exists()
    record_row.refresh_from_db()
    assert LOCATION in record_row.user_edited_fields

    question = concept('21855-2', name='Primary site Cancer')
    FieldConceptMapping.objects.filter(field_name=LOCATION).update(
        concept=question, multiple=False)
    assert 'projection' not in build_writable_field_descriptor()[LOCATION]
    response = api.patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Upper Inner Quadrant (UIQ)']}, format='json')
    assert response.status_code == 200, response.data
    assert set(_sites(record_row.person)) == set()


def test_two_sites_with_the_same_sort_order_both_read_back(location_recipe):
    _question, sites = location_recipe
    decide(LOCATION, {'liq': concept('19100000', name='Lower inner quadrant of breast')})
    FieldChoice.objects.filter(field_name=LOCATION, code='liq').update(sort_order=0)
    record_row = record()
    response = client().patch(
        f'/api/v1/patient-records/{record_row.person_id}/',
        {LOCATION: ['Upper Outer Quadrant (UOQ)', 'Lower Inner Quadrant (LIQ)']},
        format='json')

    assert response.status_code == 200, response.data
    value = refresh_patient_record(record_row.person).breast_tumor_location
    assert set(value.split(', ')) == {
        'Upper Outer Quadrant (UOQ)', 'Lower Inner Quadrant (LIQ)'}


# ── The seed ───────────────────────────────────────────────────────────────

def test_the_seed_is_additive_and_replay_changes_nothing():
    concept('7771000', name='Left')
    run_data_migration('0392_propose_breast_tumor_mappings', 'seed')
    counts = (
        FieldConceptMapping.objects.count(), FieldValueConceptMapping.objects.count(),
        FieldChoiceAlias.objects.count())

    # A curator decides on a proposal; the seed must not touch the decision.
    approved = FieldValueConceptMapping.objects.get(
        choice__field_name=LATERALITY, choice__code='left')
    fvm.approve(approved)
    run_data_migration('0392_propose_breast_tumor_mappings', 'seed')

    assert (FieldConceptMapping.objects.count(), FieldValueConceptMapping.objects.count(),
            FieldChoiceAlias.objects.count()) == counts
    assert FieldValueConceptMapping.objects.get(
        choice__field_name=LATERALITY, choice__code='left').status == 'approved'
