"""Lines of therapy per cancer (#1739): a second cancer has its own line 1."""
from datetime import date

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from omop_core.models import Observation, PatientRecord
from omop_core.services.disease_episodes import (
    disease_slug,
    find_disease_episode,
    lines_by_disease,
    primary_lines,
)
from omop_core.services.episode_service import author_therapy_line, upsert_therapy_line_episode
from omop_core.services.mappings import (
    CONCEPT_DISEASE_FIRST_OCCURRENCE,
    CONCEPT_DRUG_EXPOSURE_FIELD,
    CONCEPT_EHR_TYPE,
    CONCEPT_TREATMENT_REGIMEN,
)
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.signals import suppress_patient_record_refresh
from omop_oncology.models import Episode
from tests.factories import (
    ConceptFactory,
    ConditionOccurrenceFactory,
    ObservationFactory,
    PatientRecordFactory,
    VocabularyFactory,
)

pytestmark = pytest.mark.django_db

MYELOMA, SECONDARY = 'Multiple myeloma', 'Breast Cancer'


def _concepts(disease_episode=True):
    omop = VocabularyFactory(vocabulary_id='OMOP', vocabulary_name='OMOP')
    ConceptFactory(concept_id=0, concept_name='No matching concept', concept_code='0', vocabulary=omop)
    ids = [(CONCEPT_TREATMENT_REGIMEN, 'Treatment Regimen'), (CONCEPT_EHR_TYPE, 'EHR'),
           (CONCEPT_DRUG_EXPOSURE_FIELD, 'drug_exposure_id')]
    if disease_episode:
        ids.append((CONCEPT_DISEASE_FIRST_OCCURRENCE, 'Disease First Occurrence'))
    for cid, name in ids:
        ConceptFactory(concept_id=cid, concept_name=name, concept_code=str(cid), vocabulary=omop)
    rx = VocabularyFactory(vocabulary_id='RxNorm', vocabulary_name='RxNorm')
    return {
        name: ConceptFactory(concept_id=cid, concept_name=name, concept_code=code, vocabulary=rx)
        for cid, name, code in ((1301025, 'lenalidomide', '6360'), (1518254, 'dexamethasone', '3264'),
                                (1344381, 'bicalutamide', '83008'))
    }


def _patient():
    """Myeloma (the primary: diagnosed most recently) and an earlier breast cancer."""
    record = PatientRecordFactory(disease=MYELOMA, disease_slug=disease_slug(MYELOMA))
    icd = VocabularyFactory(vocabulary_id='ICD10CM', vocabulary_name='ICD10CM')
    with suppress_patient_record_refresh():
        ConditionOccurrenceFactory(
            person=record.person, condition_start_date=date(2019, 5, 1),
            condition_concept=ConceptFactory(concept_name=SECONDARY, concept_code='C50.919', vocabulary=icd),
        )
        ConditionOccurrenceFactory(
            person=record.person, condition_start_date=date(2024, 3, 12),
            condition_concept=ConceptFactory(concept_name=MYELOMA, concept_code='C90.00', vocabulary=icd),
        )
    return record.person


def _drug(drugs, name):
    return {'concept_id': drugs[name].concept_id, 'source_value': name}


def test_each_cancer_has_its_own_line_1_with_its_own_outcome():
    drugs = _concepts()
    person = _patient()

    myeloma = author_therapy_line(person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
                                  start_date=date(2024, 4, 1), outcome='Partial Response')
    prostate = author_therapy_line(person, line_number=1, drugs=[_drug(drugs, 'bicalutamide')],
                                   start_date=date(2019, 6, 1), outcome='Complete Response',
                                   disease=SECONDARY)

    assert myeloma.episode.episode_id != prostate.episode.episode_id
    # Not filed under a cancer: the primary cancer's line, so unparented.
    assert Episode.objects.get(pk=myeloma.episode.pk).episode_parent_id is None
    assert Episode.objects.get(pk=prostate.episode.pk).episode_parent_id == \
        find_disease_episode(person, disease_slug(SECONDARY)).episode_id
    outcomes = dict(Observation.objects.filter(person=person, observation_source_value='LOT-1-outcome')
                    .values_list('observation_event_id', 'value_as_string'))
    assert outcomes == {myeloma.episode.episode_id: 'Partial Response',
                        prostate.episode.episode_id: 'Complete Response'}

    # Re-sending either line converges on it and leaves the other alone.
    again = author_therapy_line(person, line_number=1, drugs=[_drug(drugs, 'bicalutamide')],
                                start_date=date(2019, 6, 1), outcome='Stable Disease', disease=SECONDARY)
    assert again.episode.episode_id == prostate.episode.episode_id and not again.created
    assert Observation.objects.get(observation_event_id=myeloma.episode.episode_id).value_as_string == 'Partial Response'

    groups = {g['slug']: g for g in lines_by_disease(person)}
    assert groups[disease_slug(MYELOMA)]['primary'] and not groups[disease_slug(SECONDARY)]['primary']
    assert [line['outcome'] for line in groups[disease_slug(SECONDARY)]['lines']] == ['Stable Disease']
    # A line with no named regimen is named after its drugs, not its LOT-n label.
    assert [line['regimen'] for line in groups[disease_slug(SECONDARY)]['lines']] == ['bicalutamide']


def test_lines_written_before_the_change_belong_to_the_primary_cancer():
    _concepts()
    person = _patient()
    legacy = Episode.objects.create(
        episode_id=900_001, person=person, episode_concept_id=CONCEPT_TREATMENT_REGIMEN,
        episode_object_concept_id=0, episode_type_concept_id=CONCEPT_EHR_TYPE,
        episode_start_date=date(2024, 4, 1), episode_number=1, episode_source_value='LOT-1',
    )
    Observation.objects.create(
        observation_id=900_101, person=person, observation_concept_id=0, observation_date=date(2024, 9, 1),
        observation_type_concept_id=CONCEPT_EHR_TYPE, value_as_string='Partial Response',
        observation_source_value='LOT-1-outcome',
    )

    # Another cancer's line 1 is new; it does not take the old line.
    prostate = upsert_therapy_line_episode(person, line_number=1, start_date=date(2019, 6, 1),
                                           outcome='Complete Response', disease=SECONDARY)
    assert prostate.created and prostate.episode.episode_id != legacy.episode_id
    legacy.refresh_from_db()
    assert legacy.episode_parent_id is None
    assert Observation.objects.get(observation_id=900_101).observation_event_id is None

    # The primary cancer's line 1 is the old one, which takes its outcome.
    primary = upsert_therapy_line_episode(person, line_number=1, outcome='Stable Disease')
    assert primary.episode.episode_id == legacy.episode_id and not primary.created
    legacy.refresh_from_db()
    assert legacy.episode_parent_id is None
    # Naming the primary cancer files the line under it.
    named = upsert_therapy_line_episode(person, line_number=1, disease=MYELOMA)
    assert named.episode.episode_id == legacy.episode_id
    legacy.refresh_from_db()
    assert legacy.episode_parent_id == find_disease_episode(person, disease_slug(MYELOMA)).episode_id
    adopted = Observation.objects.get(observation_id=900_101)
    assert adopted.observation_event_id == legacy.episode_id and adopted.value_as_string == 'Stable Disease'


def test_the_record_s_flat_therapy_fields_stay_the_primary_cancer_s():
    drugs = _concepts()
    person = _patient()
    author_therapy_line(person, line_number=1, drugs=[_drug(drugs, 'lenalidomide'), _drug(drugs, 'dexamethasone')],
                        start_date=date(2024, 4, 1), end_date=date(2024, 10, 1), outcome='Partial Response')
    author_therapy_line(person, line_number=1, drugs=[_drug(drugs, 'bicalutamide')],
                        start_date=date(2019, 6, 1), end_date=date(2019, 12, 1),
                        outcome='Complete Response', disease=SECONDARY)
    # Ended: a cancer still on a line would be the primary (#1738).
    author_therapy_line(person, line_number=2, drugs=[_drug(drugs, 'bicalutamide')],
                        start_date=date(2020, 1, 1), end_date=date(2020, 6, 1), disease=SECONDARY)

    record = refresh_patient_record(person)

    assert record.disease_slug == disease_slug(MYELOMA)
    assert record.first_line_outcome == 'Partial Response'
    assert record.therapy_lines_count == 1
    assert not record.second_line_therapy
    assert 'bicalutamide' not in (record.first_line_therapy or '').lower()
    assert list(primary_lines(person).values_list('episode_number', flat=True)) == [1]


def test_outcome_catalog_follows_the_submitted_line_cancer():
    drugs = _concepts()
    person = _patient()
    staff = get_user_model().objects.create_user(
        email='lot-editor-post@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    refused = client.post('/api/v1/therapy-lines/', {
        'person': person.person_id, 'line_number': 1, 'start_date': '2019-06-01',
        'drugs': [_drug(drugs, 'bicalutamide')], 'disease': SECONDARY, 'outcome': 'MR',
    }, format='json')
    assert refused.status_code == 400, refused.data
    assert 'outcome' in refused.data
    assert not Episode.objects.filter(person=person).exists()

    PatientRecord.objects.filter(person=person).update(
        disease=SECONDARY, disease_slug=disease_slug(SECONDARY))
    accepted = client.post('/api/v1/therapy-lines/', {
        'person': person.person_id, 'line_number': 1, 'start_date': '2024-04-01',
        'drugs': [_drug(drugs, 'lenalidomide')], 'disease': MYELOMA, 'outcome': 'MR',
    }, format='json')
    assert accepted.status_code == 201, accepted.data
    episode_id = accepted.data['episode_id']
    assert Observation.objects.get(
        person=person, observation_event_id=episode_id,
        observation_source_value='LOT-1-outcome',
    ).value_as_string == 'Minimal Response'


def test_editing_a_line_validates_outcome_against_its_own_cancer():
    drugs = _concepts()
    person = _patient()
    staff = get_user_model().objects.create_user(
        email='lot-editor-patch@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    prostate = client.post('/api/v1/therapy-lines/', {
        'person': person.person_id, 'line_number': 1, 'start_date': '2019-06-01',
        'drugs': [_drug(drugs, 'bicalutamide')], 'disease': SECONDARY, 'outcome': 'Complete Response',
    }, format='json')
    assert prostate.status_code == 201, prostate.data
    refused = client.patch(
        f"/api/v1/therapy-lines/{prostate.data['episode_id']}/",
        {'outcome': 'MR'}, format='json')
    assert refused.status_code == 400, refused.data
    assert 'outcome' in refused.data

    PatientRecord.objects.filter(person=person).update(
        disease=SECONDARY, disease_slug=disease_slug(SECONDARY))
    myeloma = client.post('/api/v1/therapy-lines/', {
        'person': person.person_id, 'line_number': 1, 'start_date': '2024-04-01',
        'drugs': [_drug(drugs, 'lenalidomide')], 'disease': MYELOMA, 'outcome': 'Stable Disease',
    }, format='json')
    assert myeloma.status_code == 201, myeloma.data
    episode_id = myeloma.data['episode_id']
    accepted = client.patch(
        f'/api/v1/therapy-lines/{episode_id}/', {'outcome': 'MR'}, format='json')
    assert accepted.status_code == 200, accepted.data
    assert Observation.objects.get(
        person=person, observation_event_id=episode_id,
        observation_source_value='LOT-1-outcome',
    ).value_as_string == 'Minimal Response'


def test_line_edit_authorizes_before_outcome_validation():
    drugs = _concepts()
    person = _patient()
    line = author_therapy_line(
        person, line_number=1, drugs=[_drug(drugs, 'bicalutamide')],
        start_date=date(2019, 6, 1), outcome='Complete Response', disease=SECONDARY)
    outsider = get_user_model().objects.create_user(
        email='lot-outsider@example.test', password='pw')
    client = APIClient()
    client.force_authenticate(outsider)

    refused = client.patch(
        f'/api/v1/therapy-lines/{line.episode.episode_id}/',
        {'outcome': 'MR'}, format='json')

    assert refused.status_code == 403, refused.data
    assert 'outcome' not in refused.data

    refused_create = client.post('/api/v1/therapy-lines/', {
        'person': person.person_id, 'line_number': 1, 'start_date': '2019-06-01',
        'drugs': [_drug(drugs, 'bicalutamide')], 'disease': SECONDARY,
        'outcome': 'Minimal Response',
    }, format='json')

    assert refused_create.status_code == 403, refused_create.data
    assert 'outcome' not in refused_create.data


def test_removed_line_diagnosis_uses_current_primary_outcome_catalog():
    from omop_core.models import ConditionOccurrence

    drugs = _concepts()
    person = _patient()
    line = author_therapy_line(
        person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
        start_date=date(2024, 4, 1), outcome='Partial Response', disease=MYELOMA)
    assert Episode.objects.get(pk=line.episode.pk).episode_parent_id is not None
    with suppress_patient_record_refresh():
        ConditionOccurrence.objects.filter(
            person=person, condition_concept__concept_name=MYELOMA).delete()
    refresh_patient_record(person)
    staff = get_user_model().objects.create_user(
        email='lot-editor-stale@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    refused = client.patch(
        f'/api/v1/therapy-lines/{line.episode.episode_id}/',
        {'outcome': 'MR'}, format='json')

    assert refused.status_code == 400, refused.data
    assert 'outcome' in refused.data


def test_legacy_outcome_on_its_own_line_is_preserved():
    drugs = _concepts()
    person = _patient()
    line = author_therapy_line(
        person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
        start_date=date(2024, 4, 1), outcome='Legacy Clinical Response')
    staff = get_user_model().objects.create_user(
        email='lot-editor-preserve@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    accepted = client.patch(
        f'/api/v1/therapy-lines/{line.episode.episode_id}/',
        {'outcome': 'Legacy Clinical Response'}, format='json')

    assert accepted.status_code == 200, accepted.data

    Observation.objects.filter(
        person=person, observation_event_id=line.episode.episode_id,
        observation_source_value='LOT-1-outcome',
    ).update(observation_event_id=None)
    accepted = client.patch(
        f'/api/v1/therapy-lines/{line.episode.episode_id}/',
        {'outcome': 'Legacy Clinical Response'}, format='json')

    assert accepted.status_code == 200, accepted.data


def test_legacy_outcome_ignores_unlinked_rows_when_line_has_its_own_outcome():
    drugs = _concepts()
    person = _patient()
    line = author_therapy_line(
        person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
        start_date=date(2024, 4, 1), outcome='Stable Disease')
    ObservationFactory(
        person=person, observation_event_id=None,
        observation_source_value='LOT-1-outcome',
        value_as_string='Legacy Orphan')
    staff = get_user_model().objects.create_user(
        email='lot-editor-orphan@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    refused = client.patch(
        f'/api/v1/therapy-lines/{line.episode.episode_id}/',
        {'outcome': 'Legacy Orphan'}, format='json')

    assert refused.status_code == 400, refused.data
    assert 'outcome' in refused.data


def test_legacy_outcome_preservation_does_not_cross_cancers():
    drugs = _concepts()
    person = _patient()
    staff = get_user_model().objects.create_user(
        email='lot-editor-legacy@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    myeloma = client.post('/api/v1/therapy-lines/', {
        'person': person.person_id, 'line_number': 1, 'start_date': '2024-04-01',
        'drugs': [_drug(drugs, 'lenalidomide')], 'disease': MYELOMA, 'outcome': 'MR',
    }, format='json')
    assert myeloma.status_code == 201, myeloma.data
    prostate = client.post('/api/v1/therapy-lines/', {
        'person': person.person_id, 'line_number': 1, 'start_date': '2019-06-01',
        'drugs': [_drug(drugs, 'bicalutamide')], 'disease': SECONDARY, 'outcome': 'Stable Disease',
    }, format='json')
    assert prostate.status_code == 201, prostate.data
    assert myeloma.data['episode_id'] != prostate.data['episode_id']

    refused = client.patch(
        f"/api/v1/therapy-lines/{prostate.data['episode_id']}/",
        {'outcome': 'Minimal Response'}, format='json')

    assert refused.status_code == 400, refused.data
    assert 'outcome' in refused.data

    refused_post = client.post('/api/v1/therapy-lines/', {
        'person': person.person_id, 'line_number': 1, 'start_date': '2019-06-01',
        'drugs': [_drug(drugs, 'bicalutamide')], 'disease': SECONDARY,
        'outcome': 'Minimal Response',
    }, format='json')

    assert refused_post.status_code == 400, refused_post.data
    assert 'outcome' in refused_post.data


def test_editing_a_line_by_id_never_touches_another_cancers_line_with_the_same_number():
    drugs = _concepts()
    person = _patient()
    myeloma = author_therapy_line(person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
                                  start_date=date(2024, 4, 1))
    prostate = author_therapy_line(person, line_number=1, drugs=[_drug(drugs, 'bicalutamide')],
                                   start_date=date(2019, 6, 1), disease=SECONDARY)
    staff = get_user_model().objects.create_user(email='lot-editor@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    edited = client.patch(f'/api/v1/therapy-lines/{prostate.episode.episode_id}/', {
        'drugs': [_drug(drugs, 'bicalutamide')], 'end_date': '2019-12-01',
    }, format='json')
    assert edited.status_code == 200, edited.data
    assert edited.data['episode_id'] == prostate.episode.episode_id
    assert Episode.objects.get(pk=prostate.episode.pk).episode_end_date == date(2019, 12, 1)
    assert Episode.objects.get(pk=myeloma.episode.pk).episode_end_date is None

    created = client.post('/api/v1/therapy-lines/', {
        'person': person.person_id, 'line_number': 2, 'start_date': '2020-01-01',
        'drugs': [_drug(drugs, 'bicalutamide')], 'disease': SECONDARY,
    }, format='json')
    assert created.status_code == 201, created.data
    assert Episode.objects.get(pk=created.data['episode_id']).episode_parent_id == \
        find_disease_episode(person, disease_slug(SECONDARY)).episode_id


def test_old_lines_are_the_primary_cancers_without_a_backfill():
    _concepts()
    person = _patient()
    for n in (1, 2):
        Episode.objects.create(
            episode_id=900_010 + n, person=person, episode_concept_id=CONCEPT_TREATMENT_REGIMEN,
            episode_object_concept_id=0, episode_type_concept_id=CONCEPT_EHR_TYPE,
            episode_start_date=date(2024, n, 1), episode_number=n,
        )
    Observation.objects.create(
        observation_id=900_201, person=person, observation_concept_id=0, observation_date=date(2024, 9, 1),
        observation_type_concept_id=CONCEPT_EHR_TYPE, value_as_string='Curative',
        observation_source_value='LOT-2-intent',
    )
    upsert_therapy_line_episode(person, line_number=1, start_date=date(2019, 6, 1), disease=SECONDARY)

    assert set(primary_lines(person).values_list('episode_number', flat=True)) == {1, 2}
    groups = {g['slug']: g for g in lines_by_disease(person)}
    primary = groups[disease_slug(MYELOMA)]
    assert primary['primary'] and [line['line'] for line in primary['lines']] == [1, 2]
    assert primary['lines'][1]['intent'] == 'Curative'
    assert [line['line'] for line in groups[disease_slug(SECONDARY)]['lines']] == [1]


def test_a_disease_episode_alone_does_not_stop_line_inference():
    from omop_core.services.lot_inference_service import infer_lot_for_person

    _concepts()
    person = _patient()
    upsert_therapy_line_episode(person, line_number=1, start_date=date(2019, 6, 1), disease=SECONDARY)
    Episode.objects.filter(person=person, episode_concept_id=CONCEPT_TREATMENT_REGIMEN).delete()
    assert Episode.objects.filter(person=person).count() == 1  # the Disease Episode
    # Inference runs (it found no lines); with lines present it would skip.
    assert infer_lot_for_person(person, dry_run=True) == []


def test_without_the_disease_episode_concept_lines_stay_unparented_as_before():
    _concepts(disease_episode=False)
    person = _patient()
    first = upsert_therapy_line_episode(person, line_number=1, start_date=date(2024, 4, 1))
    assert first.episode is not None and first.episode.episode_parent_id is None
    assert upsert_therapy_line_episode(person, line_number=1, start_date=date(2024, 4, 1)).episode.episode_id == first.episode.episode_id
    # Naming the primary cancer is fine without the vocabulary: the line stays unparented.
    assert upsert_therapy_line_episode(person, line_number=1, disease=MYELOMA).episode.episode_parent_id is None
    assert PatientRecord.objects.filter(person=person).exists()


# ---------------------------------------------------------------- review fixes (pass 1)

def test_a_line_for_another_cancer_never_lands_on_the_primary_cancers_line():
    """Without the Disease Episode concept a second cancer's line cannot be told apart: refuse it."""
    _concepts(disease_episode=False)
    person = _patient()
    primary = upsert_therapy_line_episode(person, line_number=1, start_date=date(2024, 4, 1), outcome='Partial Response')

    with pytest.raises(ValueError):
        upsert_therapy_line_episode(person, line_number=1, start_date=date(2019, 6, 1), disease=SECONDARY)
    with pytest.raises(ValueError):
        upsert_therapy_line_episode(person, line_number=1, start_date=date(2019, 6, 1), disease='---')

    assert Episode.objects.get(pk=primary.episode.pk).episode_start_date == date(2024, 4, 1)


def test_a_line_for_a_cancer_the_record_does_not_have_is_refused():
    _concepts()
    person = _patient()
    with pytest.raises(ValueError):
        upsert_therapy_line_episode(person, line_number=1, start_date=date(2024, 4, 1), disease='Melanoma')
    assert not Episode.objects.filter(person=person).exists()


def test_lines_follow_the_primary_cancer_when_it_changes():
    """Lines nobody filed under a cancer are the primary cancer's, whichever that is now."""
    drugs = _concepts()
    person = _patient()
    author_therapy_line(person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
                        start_date=date(2024, 4, 1), end_date=date(2024, 10, 1), outcome='Partial Response')
    assert refresh_patient_record(person).therapy_lines_count == 1

    from omop_core.models import ConditionOccurrence

    icd = VocabularyFactory(vocabulary_id='ICD10CM', vocabulary_name='ICD10CM')
    with suppress_patient_record_refresh():
        # The myeloma diagnosis is closed and a later oncologic row with another
        # name becomes the primary (under any primary-cancer rule).
        ConditionOccurrence.objects.filter(person=person, condition_concept__concept_name=MYELOMA).update(
            condition_end_date=date(2025, 1, 15))
        ConditionOccurrenceFactory(
            person=person, condition_start_date=date(2025, 2, 1),
            condition_concept=ConceptFactory(concept_name='Plasma cell leukemia', concept_code='C90.10', vocabulary=icd),
        )
    record = refresh_patient_record(person)
    assert record.disease_slug != disease_slug(MYELOMA)
    assert record.therapy_lines_count == 1 and record.first_line_outcome == 'Partial Response'


def test_a_named_cancers_lines_go_to_the_primary_when_that_diagnosis_is_gone():
    """A Disease Episode whose cancer is no longer on the record (removed, renamed) is the primary's."""
    drugs = _concepts()
    person = _patient()
    line = author_therapy_line(person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
                               start_date=date(2024, 4, 1), disease=MYELOMA)
    from omop_core.models import ConditionOccurrence
    with suppress_patient_record_refresh():
        ConditionOccurrence.objects.filter(person=person, condition_concept__concept_name=MYELOMA).delete()
    assert refresh_patient_record(person).disease_slug == disease_slug(SECONDARY)
    assert line.episode.episode_id in set(primary_lines(person).values_list('episode_id', flat=True))


def test_a_cancer_gets_one_disease_episode_even_when_two_writers_race(monkeypatch):
    from django.db import IntegrityError, transaction

    from omop_core.services import disease_episodes

    _concepts()
    person = _patient()
    slug = disease_slug(SECONDARY)
    first = disease_episodes.disease_episode(person, slug)
    # A second Disease Episode for the same cancer is refused by the database.
    with pytest.raises(IntegrityError), transaction.atomic():
        Episode.objects.create(
            episode_id=900_999, person=person, episode_concept_id=CONCEPT_DISEASE_FIRST_OCCURRENCE,
            episode_object_concept_id=0, episode_type_concept_id=CONCEPT_EHR_TYPE,
            episode_start_date=date(2024, 1, 1), episode_source_value=f'disease:{slug}',
        )
    # A writer that looked before the other committed gets the existing row back.
    real = disease_episodes.find_disease_episode
    calls = []

    def stale_then_real(*args):
        calls.append(1)
        return None if len(calls) == 1 else real(*args)

    monkeypatch.setattr(disease_episodes, 'find_disease_episode', stale_then_real)
    assert disease_episodes.disease_episode(person, slug).episode_id == first.episode_id


def test_a_lines_observations_name_the_episode_field_they_point_at():
    _concepts()
    field = ConceptFactory(concept_id=1_147_000, concept_name='episode.episode_id', concept_code='episode.episode_id',
                           vocabulary=VocabularyFactory(vocabulary_id='CDM', vocabulary_name='CDM'))
    person = _patient()
    line = upsert_therapy_line_episode(person, line_number=1, start_date=date(2024, 4, 1),
                                       outcome='Partial Response', intent='Curative')
    rows = Observation.objects.filter(person=person, observation_event_id=line.episode.episode_id)
    assert rows.count() == 2
    assert set(rows.values_list('obs_event_field_concept_id', flat=True)) == {field.concept_id}


def test_a_second_cancers_outcome_works_when_the_primary_is_unsupported():
    """The write serializer validates against the line's cancer, not the primary."""
    from tests.factories import ConditionOccurrenceFactory, ConceptFactory

    drugs = _concepts()
    record = PatientRecordFactory(disease='Smoldering Multiple Myeloma')
    with suppress_patient_record_refresh():
        ConditionOccurrenceFactory(
            person=record.person,
            condition_concept=ConceptFactory(
                concept_name='Breast Cancer', concept_code='C50.919'),
            condition_source_value='Breast Cancer',
        )
    staff = get_user_model().objects.create_user(
        email='lot-secondary@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    created = client.post('/api/v1/therapy-lines/', {
        'person': record.person_id, 'line_number': 1, 'start_date': '2020-01-01',
        'drugs': [_drug(drugs, 'bicalutamide')], 'disease': 'Breast Cancer',
        'outcome': 'CR',
    }, format='json')
    assert created.status_code == 201, created.data
    episode_id = created.data['episode_id']
    assert Observation.objects.get(
        person=record.person, observation_event_id=episode_id,
        observation_source_value='LOT-1-outcome').value_as_string == 'Complete Response'

    edited = client.patch(f'/api/v1/therapy-lines/{episode_id}/', {
        'outcome': 'PR',
    }, format='json')
    assert edited.status_code == 200, edited.data
    assert Observation.objects.get(
        person=record.person, observation_event_id=episode_id,
        observation_source_value='LOT-1-outcome').value_as_string == 'Partial Response'


def test_patch_cannot_use_a_spoofed_disease_outcome_catalog():
    drugs = _concepts()
    record = PatientRecordFactory(disease='Smoldering Multiple Myeloma')
    line = author_therapy_line(
        record.person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
        start_date=date(2024, 4, 1))
    staff = get_user_model().objects.create_user(
        email='lot-spoof@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    response = client.patch(f'/api/v1/therapy-lines/{line.episode.episode_id}/', {
        'disease': 'Multiple Myeloma', 'outcome': 'CR',
    }, format='json')

    assert response.status_code == 400, response.data
    assert 'disease' in response.data
    assert not Observation.objects.filter(
        person=record.person, observation_event_id=line.episode.episode_id,
        observation_source_value='LOT-1-outcome').exists()


def test_patch_keeps_a_secondary_subtype_outcome_scoped_to_its_own_cancer():
    from omop_core.models import DiseaseCategoryMapping
    from tests.factories import ConditionOccurrenceFactory, ConceptFactory

    drugs = _concepts()
    DiseaseCategoryMapping.objects.create(
        disease_name='Plasma cell leukemia', category='MM')
    record = PatientRecordFactory(disease='Breast Cancer')
    with suppress_patient_record_refresh():
        ConditionOccurrenceFactory(
            person=record.person,
            condition_concept=ConceptFactory(
                concept_name='Plasma cell leukemia', concept_code='C-PCL'),
            condition_source_value='Plasma cell leukemia',
        )
    line = author_therapy_line(
        record.person, line_number=1, drugs=[_drug(drugs, 'bicalutamide')],
        start_date=date(2019, 6, 1), disease='Plasma Cell Leukemia')
    staff = get_user_model().objects.create_user(
        email='lot-pcl-secondary@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    response = client.patch(
        f'/api/v1/therapy-lines/{line.episode.episode_id}/',
        {'outcome': 'MR'}, format='json')

    assert response.status_code == 400, response.data
    assert 'outcome' in response.data


def test_patch_rejects_a_parent_echo_for_a_mapped_split_primary_diagnosis():
    from omop_core.models import DiseaseCategoryMapping

    drugs = _concepts()
    DiseaseCategoryMapping.objects.create(
        disease_name='Plasma cell leukemia', category='MM')
    record = PatientRecordFactory(disease='Plasma Cell Leukemia')
    PatientRecord.objects.filter(pk=record.pk).update(
        disease_slug='plasma-cell-leukemia')
    line = author_therapy_line(
        record.person, line_number=1, drugs=[_drug(drugs, 'bicalutamide')],
        start_date=date(2019, 6, 1))
    staff = get_user_model().objects.create_user(
        email='lot-split-echo@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    response = client.patch(
        f'/api/v1/therapy-lines/{line.episode.episode_id}/',
        {'disease': 'Multiple Myeloma', 'start_date': '2019-06-02'},
        format='json')

    assert response.status_code == 400, response.data
    assert 'disease' in response.data


def test_patch_accepts_the_stored_primary_slug_as_a_disease_echo():
    drugs = _concepts()
    person = _patient()
    PatientRecord.objects.filter(person=person).update(
        disease='Carcinoma of breast', disease_slug='carcinoma-of-breast')
    line = author_therapy_line(
        person, line_number=1, drugs=[_drug(drugs, 'bicalutamide')],
        start_date=date(2019, 6, 1))
    staff = get_user_model().objects.create_user(
        email='lot-slug-echo@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    response = client.patch(
        f'/api/v1/therapy-lines/{line.episode.episode_id}/',
        {'disease': 'carcinoma-of-breast', 'start_date': '2019-06-02'},
        format='json')

    assert response.status_code == 200, response.data


def test_patch_uses_an_installed_secondary_cancers_outcome_catalog():
    from omop_core.models import (
        Disease, DiseaseCategoryChoice, DiseaseCategoryMapping, TherapyOutcome,
    )
    from tests.factories import ConditionOccurrenceFactory, ConceptFactory

    drugs = _concepts()
    record = PatientRecordFactory(disease='Smoldering Multiple Myeloma')
    DiseaseCategoryChoice.objects.get_or_create(
        code='PC', defaults={'label': 'Prostate Cancer'})
    DiseaseCategoryMapping.objects.create(
        disease_name='Malignant neoplasm of prostate', category='PC')
    from omop_core.services.patient_record_service import invalidate_category_titles_cache
    invalidate_category_titles_cache()
    Disease.objects.create(code='SECONDARY-TEST', title='Prostate Cancer')
    outcome = TherapyOutcome.objects.create(
        code='CR-SECONDARY', title='Complete Response', value='Complete Response')
    outcome.diseases.add(Disease.objects.get(code='SECONDARY-TEST'))
    with suppress_patient_record_refresh():
        ConditionOccurrenceFactory(
            person=record.person,
            condition_concept=ConceptFactory(
                concept_name='Malignant neoplasm of prostate',
                concept_code='C61-TEST'),
            condition_source_value='Malignant neoplasm of prostate',
        )
    line = author_therapy_line(
        record.person, line_number=1, drugs=[_drug(drugs, 'bicalutamide')],
        start_date=date(2019, 6, 1), disease='Prostate Cancer')
    staff = get_user_model().objects.create_user(
        email='lot-installed@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    response = client.patch(f'/api/v1/therapy-lines/{line.episode.episode_id}/', {
        'outcome': 'CR-SECONDARY',
    }, format='json')

    assert response.status_code == 200, response.data
    assert Observation.objects.get(
        person=record.person, observation_event_id=line.episode.episode_id,
        observation_source_value='LOT-1-outcome').value_as_string == 'Complete Response'


def test_patch_date_only_works_with_a_long_stored_diagnosis():
    drugs = _concepts()
    long_disease = 'Smoldering Multiple Myeloma ' + ('x' * 120)
    record = PatientRecordFactory(disease=long_disease)
    line = author_therapy_line(
        record.person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
        start_date=date(2024, 4, 1))
    staff = get_user_model().objects.create_user(
        email='lot-long-diagnosis@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    response = client.patch(f'/api/v1/therapy-lines/{line.episode.episode_id}/', {
        'end_date': '2024-06-01',
    }, format='json')

    assert response.status_code == 200, response.data
    assert Episode.objects.get(pk=line.episode.episode_id).episode_end_date == date(2024, 6, 1)


def test_patch_without_a_line_diagnosis_rejects_a_supplied_disease():
    drugs = _concepts()
    record = PatientRecordFactory(disease='')
    line = author_therapy_line(
        record.person, line_number=1, drugs=[_drug(drugs, 'lenalidomide')],
        start_date=date(2024, 4, 1))
    staff = get_user_model().objects.create_user(
        email='lot-no-diagnosis@example.test', password='pw', is_staff=True)
    client = APIClient()
    client.force_authenticate(staff)

    response = client.patch(f'/api/v1/therapy-lines/{line.episode.episode_id}/', {
        'disease': 'Multiple Myeloma', 'outcome': 'CR',
    }, format='json')

    assert response.status_code == 400, response.data
    assert 'disease' in response.data
    assert not Observation.objects.filter(
        person=record.person, observation_event_id=line.episode.episode_id,
        observation_source_value='LOT-1-outcome').exists()
