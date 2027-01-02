"""promop#2866: a line of therapy recorded without a start date says so."""
import json
from datetime import date
from io import StringIO

import pytest
from django.core.management import call_command

from omop_core.models import Concept, ConditionOccurrence, DrugExposure, PatientRecord
from omop_core.services.episode_service import author_therapy_line, upsert_therapy_line_episode
from omop_core.services.mappings import (
    CONCEPT_DRUG_EXPOSURE_FIELD, CONCEPT_EHR_TYPE, CONCEPT_TREATMENT_REGIMEN,
)
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.therapy_errors import TherapyLineValidationError
from omop_oncology.models import Episode, EpisodeEvent, TherapyLineDetail
from tests.factories import ConceptFactory, PersonFactory, VocabularyFactory

pytestmark = pytest.mark.django_db

TODAY = date(2024, 6, 15)
ENDED = date(2024, 3, 1)
STARTED = date(2023, 9, 1)


@pytest.fixture
def person():
    omop = VocabularyFactory(vocabulary_id='OMOP', vocabulary_name='OMOP')
    for concept_id in (0, CONCEPT_TREATMENT_REGIMEN, CONCEPT_EHR_TYPE, CONCEPT_DRUG_EXPOSURE_FIELD):
        ConceptFactory(concept_id=concept_id, concept_name='No matching concept' if not concept_id else str(concept_id),
                       concept_code=str(concept_id), vocabulary=omop)
    return PersonFactory()


def _write(person, line=1, **dates):
    return upsert_therapy_line_episode(
        person, line_number=line, source_value='VRd', today=TODAY, **dates).episode


def _stored(episode):
    episode = Episode.objects.get(pk=episode.pk)
    return episode.episode_start_date, episode.episode_end_date, episode.known_start_date


@pytest.mark.parametrize('dates, placeholder', [
    ({'end_date': ENDED}, ENDED), ({'start_date': None, 'end_date': ENDED}, ENDED), ({}, TODAY),
])
def test_a_line_without_a_start_keeps_a_placeholder_and_says_so(person, dates, placeholder):
    episode = _write(person, **dates)
    assert _stored(episode) == (placeholder, dates.get('end_date'), None)


def test_a_line_with_a_start_has_no_mark(person):
    episode = _write(person, start_date=STARTED, end_date=ENDED)
    assert _stored(episode) == (STARTED, ENDED, STARTED)
    assert not TherapyLineDetail.objects.filter(episode=episode).exists()


def test_a_later_start_replaces_the_placeholder(person):
    episode = _write(person, end_date=ENDED)
    _write(person, start_date=STARTED)
    assert _stored(episode) == (STARTED, ENDED, STARTED)


def test_a_start_equal_to_the_placeholder_is_a_known_start(person):
    episode = _write(person, end_date=ENDED)
    _write(person, start_date=ENDED)
    assert _stored(episode) == (ENDED, ENDED, ENDED)


def test_a_resend_without_a_start_changes_nothing(person):
    unknown, known = _write(person, end_date=ENDED), _write(person, 2, start_date=STARTED, end_date=ENDED)
    before = _stored(unknown), _stored(known)
    _write(person, start_date=None)
    _write(person, 2, start_date=None)
    assert (_stored(unknown), _stored(known)) == before


def test_the_placeholder_follows_the_end_date(person):
    episode = _write(person, end_date=ENDED)
    _write(person, end_date=date(2024, 1, 10))
    assert _stored(episode) == (date(2024, 1, 10), date(2024, 1, 10), None)


def test_the_record_has_no_start_for_the_line(person):
    _write(person, end_date=STARTED)
    _write(person, 2, end_date=ENDED)
    record = refresh_patient_record(person)
    record = PatientRecord.objects.get(pk=record.pk)
    assert (record.first_line_start_date, record.first_line_date, record.first_line_end_date) == (None, None, STARTED)
    assert (record.second_line_start_date, record.second_line_date, record.second_line_end_date) == (None, None, ENDED)
    assert record.last_treatment == ENDED
    assert record.line_of_therapy == '2'
    assert record.washout_period_duration in (None, '')


def test_the_later_slot_keeps_one_lines_dates_together(person):
    _write(person, 3, end_date=STARTED)
    _write(person, 4, start_date=date(2024, 1, 1), end_date=ENDED)
    record = refresh_patient_record(person)
    assert (record.later_start_date, record.later_date) == (None, None)
    assert str(record.later_end_date) == str(STARTED)
    assert [row['startDate'] for row in record.later_therapies] == [None, '2024-01-01']


def test_an_answer_stated_for_the_line_is_still_read(person):
    upsert_therapy_line_episode(
        person, line_number=1, source_value='VRd', today=TODAY, end_date=ENDED,
        intent='Curative', discontinuation_reason='Toxicity')
    record = refresh_patient_record(person)
    assert (record.first_line_intent, record.first_line_discontinuation_reason) == ('Curative', 'Toxicity')


def test_an_edit_of_something_else_leaves_the_start_unknown(person):
    episode = _write(person, end_date=ENDED)
    author_therapy_line(person, line_number=1, outcome='Complete Response')
    assert _stored(episode) == (ENDED, ENDED, None)
    # Not "the line ends before it starts": there is no start to compare with.
    author_therapy_line(person, line_number=1, start_date=None, end_date=date(2024, 1, 10))
    assert _stored(episode) == (date(2024, 1, 10), date(2024, 1, 10), None)
    author_therapy_line(person, line_number=1, start_date=STARTED)
    assert _stored(episode) == (STARTED, date(2024, 1, 10), STARTED)


def test_a_new_line_still_needs_a_start_when_authored(person):
    with pytest.raises(TherapyLineValidationError):
        author_therapy_line(person, line_number=1, end_date=ENDED)


def test_a_drug_is_not_given_the_placeholder_as_its_start(person):
    _write(person, end_date=ENDED)
    drug = ConceptFactory(concept_id=1336825, concept_name='bortezomib', concept_code='358258',
                          vocabulary=VocabularyFactory(vocabulary_id='RxNorm', vocabulary_name='RxNorm'))
    with pytest.raises(TherapyLineValidationError):
        author_therapy_line(person, line_number=1, drugs=[drug.concept_id])
    assert not DrugExposure.objects.filter(person=person).exists()
    author_therapy_line(person, line_number=1, drugs=[{'concept_id': drug.concept_id, 'start_date': STARTED}])
    assert DrugExposure.objects.get(person=person).drug_exposure_start_date == STARTED


def test_the_patient_sees_the_line_without_a_start(person):
    from patient_portal.api.phr.therapy import therapy_lines

    _write(person, end_date=ENDED)
    line, = therapy_lines(person, refresh_patient_record(person))
    assert 'start' not in line
    assert line['end'] == ENDED.isoformat()


def test_a_questionnaire_cannot_write_the_mark():
    from patient_portal.survey_record_mapping import _detail_fields

    assert 'start_date_unknown' not in _detail_fields()


def _patch(episode, **data):
    from patient_portal.api.serializers import EpisodeSerializer

    serializer = EpisodeSerializer(Episode.objects.get(pk=episode.pk), data=data, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return EpisodeSerializer(Episode.objects.get(pk=episode.pk)).data['start_date_unknown']


def test_the_episode_api_shows_the_mark_and_clears_it_with_a_new_start(person):
    episode = _write(person, end_date=ENDED)
    refresh_patient_record(person)
    assert _patch(episode, episode_start_date=ENDED) is True  # an echo of the placeholder is not an answer
    assert _patch(episode, episode_start_date=STARTED) is False
    assert PatientRecord.objects.get(person=person).first_line_start_date == STARTED


def test_the_mark_is_read_only_in_the_episode_api(person):
    episode = _write(person, end_date=ENDED)
    assert _patch(episode, start_date_unknown=False) is True


def test_a_start_corrected_in_django_admin_reaches_the_record(person, admin_client):
    from django.forms.models import model_to_dict

    episode = _write(person, end_date=ENDED)
    refresh_patient_record(person)
    form = {k: v for k, v in model_to_dict(Episode.objects.get(pk=episode.pk)).items() if v is not None}
    form.update(episode_start_date=STARTED, episode_start_datetime_0='', episode_start_datetime_1='',
                episode_end_datetime_0='', episode_end_datetime_1='')
    response = admin_client.post(f'/admin/omop_oncology/episode/{episode.pk}/change/', form)
    assert response.status_code == 302, response.content[:500]
    assert _stored(episode) == (STARTED, ENDED, STARTED)
    assert PatientRecord.objects.get(person=person).first_line_start_date == STARTED


def test_the_raw_omop_tab_shows_the_mark(person, admin_user):
    from rest_framework.test import APIClient

    _write(person, end_date=ENDED)
    refresh_patient_record(person)
    client = APIClient()
    client.force_authenticate(admin_user)
    tables = client.get(f'/api/patient-info/{person.person_id}/omop/').data['tables']
    row, = next(table for table in tables if table['key'] == 'episodes')['rows']
    assert row['start_date_unknown'] is True


def test_the_episode_api_moves_the_placeholder_with_the_end_date(person):
    episode = _write(person, end_date=ENDED)
    assert _patch(episode, episode_end_date=date(2024, 1, 10)) is True
    assert _stored(episode) == (date(2024, 1, 10), date(2024, 1, 10), None)


def test_an_answer_can_be_added_to_a_line_with_neither_date(person):
    _write(person)
    author_therapy_line(person, line_number=1, outcome='Complete Response', intent='Curative')
    assert refresh_patient_record(person).first_line_outcome == 'Complete Response'


@pytest.mark.parametrize('end', [ENDED, None])
def test_a_resend_links_no_drugs_by_date_to_a_line_without_a_start(person, end):
    from types import SimpleNamespace

    from omop_core.services.omop_write_service import sync_to_omop

    unrelated = ConceptFactory(concept_id=6809, concept_name='metformin', concept_code='6809',
                               vocabulary=VocabularyFactory(vocabulary_id='RxNorm', vocabulary_name='RxNorm'))

    def taken(pk, on):
        DrugExposure.objects.create(
            drug_exposure_id=pk, person=person, drug_concept=unrelated, drug_exposure_start_date=on,
            drug_type_concept=Concept.objects.get(pk=CONCEPT_EHR_TYPE), drug_source_value='metformin')

    def send(**fields):
        sync_to_omop(SimpleNamespace(
            person=person, first_line_therapy='VRd', first_line_end_date=end, **fields),
            {'first_line_therapy', *fields}, today=TODAY)

    def linked():
        return set(EpisodeEvent.objects.values_list('event_id', flat=True))

    taken(1, date(2015, 1, 1))
    send()
    send(first_line_outcome='Complete Response')
    assert linked() == set()
    assert refresh_patient_record(person).first_line_therapy == 'VRd'
    taken(2, date(2023, 10, 1))
    send(first_line_start_date=STARTED)
    assert linked() == {2}


def test_another_cancers_line_does_not_decide_the_drug_window(person):
    from types import SimpleNamespace

    from omop_core.services.omop_write_service import sync_to_omop
    from omop_core.services.mappings import CONCEPT_DISEASE_FIRST_OCCURRENCE

    first_occurrence = ConceptFactory(
        concept_id=CONCEPT_DISEASE_FIRST_OCCURRENCE, concept_name='Disease First Occurrence',
        concept_code=str(CONCEPT_DISEASE_FIRST_OCCURRENCE), vocabulary=VocabularyFactory(vocabulary_id='OMOP'))
    refresh_patient_record(person)
    PatientRecord.objects.filter(person=person).update(disease='Multiple myeloma', disease_slug='multiple-myeloma')
    ehr = Concept.objects.get(pk=CONCEPT_EHR_TYPE)
    # bulk_create: a saved row would derive the record again and make this cancer the primary one.
    ConditionOccurrence.objects.bulk_create([ConditionOccurrence(
        condition_occurrence_id=1, person=person, condition_concept_id=0, condition_start_date=STARTED,
        condition_type_concept=ehr, condition_source_value='Prostate cancer')])
    other = Episode.objects.create(
        episode_id=1, person=person, episode_concept=first_occurrence, episode_start_date=STARTED,
        episode_object_concept_id=0, episode_type_concept=ehr, episode_source_value='disease:prostate-cancer')
    secondary = _write(person, end_date=ENDED)
    Episode.objects.filter(pk=secondary.pk).update(episode_parent_id=other.pk)
    primary = _write(person, start_date=STARTED, end_date=ENDED)
    assert primary.pk > secondary.pk
    DrugExposure.objects.bulk_create([DrugExposure(
        drug_exposure_id=1, person=person, drug_concept_id=0, drug_exposure_start_date=date(2023, 10, 1),
        drug_type_concept=ehr, drug_source_value='bortezomib')])
    sync_to_omop(SimpleNamespace(person=person, first_line_therapy='VRd', first_line_end_date=ENDED),
                 {'first_line_therapy'}, today=TODAY)
    assert list(EpisodeEvent.objects.values_list('episode_id', flat=True)) == [primary.pk]


def test_the_printed_record_shows_the_end_alone():
    from patient_portal.api.phr.export import _when

    assert _when(None, '2024-03-01', 'ongoing') == '– 2024-03-01'
    assert _when(None, None, 'ongoing') == ''


def test_the_mark_travels_with_an_export(person, tmp_path):
    from tests.factories import OrganizationFactory

    source, target = OrganizationFactory(slug='line-src'), OrganizationFactory(slug='line-dst')
    _write(person, end_date=STARTED)
    _write(person, 2, start_date=STARTED, end_date=ENDED)
    PatientRecord.objects.filter(pk=refresh_patient_record(person).pk).update(organization=source)
    path = tmp_path / 'export.json'
    call_command('export_org_patients', org=source.slug, output=str(path), stdout=StringIO())
    rows = json.loads(path.read_text())['patients'][0]['omop']['episodes']
    assert [row.get('start_date_unknown') for row in rows] == [True, None]
    call_command('import_org_patients', str(path), org=target.slug, replace=True, stdout=StringIO())
    copies = Episode.objects.filter(person__patient_record__organization=target).order_by('episode_number')
    assert [copy.known_start_date for copy in copies] == [None, STARTED]
