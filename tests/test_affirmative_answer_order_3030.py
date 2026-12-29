"""Current-state answers are ordered by submission, in both directions (#3030).

An ``affirmative_only`` recipe (the myeloma-related disorders) writes a fact
for a Yes only; a No writes none and withdraws the rows a Yes wrote. Before
#3030 an older response applied later (a retry, a backfill out of order) won
either way: an older No erased a newer Yes, and an older Yes came back after a
newer No. The No's withdrawal is now dated, and the answer witness reads it.
"""
import datetime as dt
import json

import pytest
from django.utils import timezone

from omop_core.models import (
    AffirmativeAnswerRetraction, Concept, ConditionOccurrence, Observation, PatientRecord,
)
from omop_core.services.omop_projection import (
    affirmative_answer_stands_after, project_single_value,
)
from omop_core.services.write_descriptor import build_writable_field_descriptor
from omop_core.signals import suppress_patient_record_refresh
from patient_portal import survey_record_mapping as srm
from patient_portal.api.views import apply_patient_record_patch
from patient_portal.models import Identity, PatientUser
from prolog_surveys.definitions.loader import load_definition
from prolog_surveys.models import ResponseStatus, SurveyResponse
from tests.factories import (
    ConceptFactory, ConditionOccurrenceFactory, DomainFactory, PatientRecordFactory,
    VocabularyFactory,
)

pytestmark = pytest.mark.django_db

SLUG = 'disorders-example'
SMM, SMM_CONCEPT = 'smoldering_multiple_myeloma', 4184985
MGUS, MGUS_CONCEPT = 'mgus', 4149022


def _option(key):
    return {'key': key, 'label': {'en': key}}


DEFINITION = {
    'schema_version': 1, 'slug': SLUG, 'version': '1.0', 'status': 'draft',
    'default_language': 'en', 'languages': ['en'], 'title': {'en': 'Disorders'},
    'sections': [{'key': 's1', 'title': {'en': 'Disorders'}, 'questions': [
        {'key': 'smm', 'type': 'single', 'text': {'en': 'Smoldering myeloma?'}, 'required': False,
         'options': [_option('yes'), _option('no'), _option('not_sure')]},
        {'key': 'mgus', 'type': 'single', 'text': {'en': 'MGUS?'}, 'required': False,
         'options': [_option('yes'), _option('no')]},
    ]}],
}

MAPPING = {
    'mapping_version': 1, 'survey': SLUG, 'versions': ['1.0'],
    'record': [
        {'field': SMM, 'answer': 'smm', 'values': {'yes': True, 'no': False, 'not_sure': None}},
        {'field': MGUS, 'answer': 'mgus', 'values': {'yes': True, 'no': False}},
    ],
}

YES = {'smm': {'option': 'yes'}, 'mgus': {'option': 'yes'}}
UNSURE = {'smm': {'option': 'not_sure'}}
NO = {'smm': {'option': 'no'}, 'mgus': {'option': 'no'}}


@pytest.fixture
def mapped(settings, tmp_path):
    (tmp_path / 'disorders.json').write_text(json.dumps(MAPPING))
    settings.PROLOG_RECORD_MAPPING_DIRS = [str(tmp_path)]
    settings.CELERY_BROKER_URL = ''
    srm.reset_cache()
    yield load_definition(json.loads(json.dumps(DEFINITION)), activate=True).version
    srm.reset_cache()


def _seed_vocabulary():
    snomed = VocabularyFactory(vocabulary_id='SNOMED')
    types = VocabularyFactory(vocabulary_id='Type Concept')
    ConceptFactory(concept_id=32817, concept_code='32817', vocabulary=types, concept_name='EHR')
    ConceptFactory(concept_id=32865, concept_code='32865', vocabulary=types,
                   concept_name='Patient self-report')
    ConceptFactory(concept_id=SMM_CONCEPT, concept_code='413587002', vocabulary=snomed,
                   concept_name='Smoldering multiple myeloma',
                   domain=DomainFactory(domain_id='Condition'))
    ConceptFactory(concept_id=MGUS_CONCEPT, concept_code='35601003', vocabulary=snomed,
                   concept_name='MGUS', domain=DomainFactory(domain_id='Observation'))


@pytest.fixture
def patient():
    _seed_vocabulary()
    record = PatientRecordFactory(disease='Multiple Myeloma')
    identity = Identity.objects.create_user(email=f'p{record.person_id}@example.test')
    PatientUser.objects.create(identity=identity, person=record.person)
    return record, identity


def response_at(version, record, answers, submitted_at):
    """A submitted response nothing has applied yet (what a backfill reads)."""
    response = SurveyResponse.objects.create(
        survey_version=version, participant_id=record.person_id, language='en')
    for key, value in answers.items():
        response.answers.create(question_key=key, value=value, option_keys=[value['option']])
    SurveyResponse.objects.filter(pk=response.pk).update(
        status=ResponseStatus.SUBMITTED, submitted_at=submitted_at, updated_at=submitted_at)
    response.refresh_from_db()
    return response


def _live_answers(record):
    """The live rows the answers wrote, per field."""
    return {
        SMM: ConditionOccurrence.objects.filter(
            person=record.person, condition_concept_id=SMM_CONCEPT, is_erroneous=False).count(),
        MGUS: Observation.objects.filter(
            person=record.person, observation_concept_id=MGUS_CONCEPT, is_erroneous=False).count(),
    }


def _values(record):
    record = PatientRecord.objects.get(pk=record.pk)
    return {SMM: getattr(record, SMM), MGUS: getattr(record, MGUS)}


def _days_ago(days, hour=10):
    moment = timezone.now() - dt.timedelta(days=days)
    return moment.replace(hour=hour, minute=0, second=0, microsecond=0)


# --- both directions, different days and the same day ----------------------

@pytest.mark.parametrize('older, newer', [
    (_days_ago(3), _days_ago(1)),
    (_days_ago(2, hour=9), _days_ago(2, hour=15)),
], ids=['different days', 'same day'])
def test_an_older_no_applied_late_does_not_erase_a_newer_yes(mapped, patient, older, newer):
    record, _ = patient
    srm.apply_response(response_at(mapped, record, YES, newer))
    assert _values(record) == {SMM: True, MGUS: True}

    srm.apply_response(response_at(mapped, record, NO, older))

    assert _values(record) == {SMM: True, MGUS: True}
    assert _live_answers(record) == {SMM: 1, MGUS: 1}


@pytest.mark.parametrize('older, newer', [
    (_days_ago(3), _days_ago(1)),
    (_days_ago(2, hour=9), _days_ago(2, hour=15)),
], ids=['different days', 'same day'])
def test_an_older_yes_applied_late_does_not_return_after_a_newer_no(mapped, patient, older, newer):
    record, _ = patient
    srm.apply_response(response_at(mapped, record, NO, newer))
    assert _values(record) == {SMM: False, MGUS: False}

    srm.apply_response(response_at(mapped, record, YES, older))

    assert _values(record) == {SMM: False, MGUS: False}
    assert _live_answers(record) == {SMM: 0, MGUS: 0}


@pytest.mark.parametrize('first, then, expected', [
    (YES, NO, False),
    (NO, YES, True),
])
def test_answers_in_submission_order_still_take_effect(mapped, patient, first, then, expected):
    record, _ = patient
    srm.apply_response(response_at(mapped, record, first, _days_ago(3)))

    srm.apply_response(response_at(mapped, record, then, _days_ago(1)))

    assert _values(record) == {SMM: expected, MGUS: expected}
    assert _live_answers(record) == {SMM: int(expected), MGUS: int(expected)}


@pytest.mark.parametrize('answers', [YES, NO], ids=['yes', 'no'])
def test_a_written_answer_is_not_logged_as_a_failed_projection(mapped, patient, monkeypatch, answers):
    """A pinned answer stays pending after it is written; that is not a failure."""
    record, _ = patient
    warnings = []
    monkeypatch.setattr(srm.logger, 'warning',
                        lambda message, *args, **kwargs: warnings.append(message % args))

    srm.apply_response(response_at(mapped, record, answers, _days_ago(2)))

    assert _values(record) == {SMM: answers is YES, MGUS: answers is YES}
    assert not [text for text in warnings if 'did not project' in text]


def test_applying_the_same_response_again_is_not_held_back_by_itself(mapped, patient):
    record, _ = patient
    for answers in (YES, NO):
        response = response_at(mapped, record, answers, _days_ago(4 if answers is YES else 2))
        srm.apply_response(response)
        applied = srm.apply_response(SurveyResponse.objects.get(pk=response.pk))
        assert set(applied.fields) == {SMM, MGUS}
    assert _values(record) == {SMM: False, MGUS: False}


# --- the date-only fallback --------------------------------------------------

def test_a_same_day_fact_with_no_moment_keeps_the_current_value(mapped, patient):
    """An import dated the answer's day but with no time cannot be ordered
    against it: the record keeps its value rather than let the answer flip it."""
    record, _ = patient
    answered = _days_ago(2)
    with suppress_patient_record_refresh():
        imported = ConditionOccurrenceFactory(
            person=record.person, condition_concept=Concept.objects.get(concept_id=SMM_CONCEPT),
            condition_source_value='413587002', condition_start_date=answered.date(),
            condition_start_datetime=None, condition_type_concept_id=32817)
    PatientRecord.objects.filter(pk=record.pk).update(**{SMM: True})

    srm.apply_response(response_at(mapped, record, NO, answered))

    assert _values(record)[SMM] is True
    imported.refresh_from_db()
    assert imported.is_erroneous is False


def test_an_older_import_does_not_hold_back_a_newer_no_and_is_not_withdrawn(mapped, patient):
    """A patient's No withdraws only their own answer, never a clinician's diagnosis."""
    record, _ = patient
    with suppress_patient_record_refresh():
        imported = ConditionOccurrenceFactory(
            person=record.person, condition_concept=Concept.objects.get(concept_id=SMM_CONCEPT),
            condition_source_value='413587002', condition_start_date=_days_ago(30).date(),
            condition_type_concept_id=32817)
    srm.apply_response(response_at(mapped, record, YES, _days_ago(3)))

    srm.apply_response(response_at(mapped, record, NO, _days_ago(1)))

    assert _values(record)[SMM] is False
    imported.refresh_from_db()
    assert imported.is_erroneous is False
    assert ConditionOccurrence.objects.filter(
        person=record.person, condition_source_value=f'patient-record:{SMM}',
        is_erroneous=False).count() == 0


# --- a typed answer against a questionnaire answer ---------------------------

def test_an_older_questionnaire_yes_does_not_override_a_newer_typed_no(mapped, patient):
    record, identity = patient
    older = response_at(mapped, record, YES, _days_ago(2))
    srm.apply_response(older)
    apply_patient_record_patch(
        record.person, PatientRecord.objects.get(pk=record.pk), {SMM: False}, actor=identity)
    assert _values(record)[SMM] is False

    srm.apply_response(SurveyResponse.objects.get(pk=older.pk))  # a retry or a backfill

    assert _values(record)[SMM] is False
    assert _live_answers(record)[SMM] == 0


def test_a_newer_questionnaire_no_wins_over_a_typed_yes_earlier_the_same_day(mapped, patient):
    """A typed Yes is an answer given when it was saved, so a questionnaire No
    submitted later that day is newer, not unorderable."""
    record, identity = patient
    apply_patient_record_patch(
        record.person, PatientRecord.objects.get(pk=record.pk), {SMM: True}, actor=identity)
    typed = ConditionOccurrence.objects.get(person=record.person, condition_concept_id=SMM_CONCEPT)
    assert typed.condition_start_datetime is not None

    srm.apply_response(response_at(mapped, record, NO, timezone.now() + dt.timedelta(seconds=1)))

    assert _values(record)[SMM] is False
    assert _live_answers(record)[SMM] == 0


# --- Unknown ------------------------------------------------------------------

def test_an_older_unknown_applied_late_does_not_clear_a_newer_yes(mapped, patient):
    """A repeated Yes changes no value, so no revision names it; the fact does."""
    record, _ = patient
    srm.apply_response(response_at(mapped, record, YES, _days_ago(5)))
    newer = _days_ago(1)
    srm.apply_response(response_at(mapped, record, YES, newer))

    srm.apply_response(response_at(mapped, record, UNSURE, _days_ago(3)))

    assert _values(record)[SMM] is True
    assert ConditionOccurrence.objects.filter(
        person=record.person, condition_concept_id=SMM_CONCEPT, is_erroneous=False,
        condition_start_datetime=newer).exists()


def test_a_newer_unknown_in_a_backfill_clears_an_older_yes(mapped, patient):
    """Applied after the older Yes in one run: the Yes revision's write time is
    the run's, so only the submission orders them."""
    record, _ = patient
    older_yes = response_at(mapped, record, YES, _days_ago(5))
    newer_unknown = response_at(mapped, record, UNSURE, _days_ago(2))

    srm.apply_response(older_yes)
    srm.apply_response(newer_unknown)

    assert _values(record)[SMM] is None
    assert _live_answers(record)[SMM] == 0


# --- the projection layer ----------------------------------------------------

def _projection(field):
    return {**build_writable_field_descriptor()[field]['projection'], 'value_kind': 'boolean'}


def test_a_dated_no_withdraws_only_the_rows_it_is_newer_than(patient):
    record, _ = patient
    person = record.person
    smm = _projection(SMM)
    newer = _days_ago(1)
    assert project_single_value(person, SMM, True, smm, type_concept_id=32865,
                                as_of=newer.date(), as_of_datetime=newer) is True

    older = _days_ago(3)
    project_single_value(person, SMM, False, smm, type_concept_id=32865,
                         as_of=older.date(), as_of_datetime=older)

    assert ConditionOccurrence.objects.filter(
        person=person, condition_concept_id=SMM_CONCEPT, is_erroneous=False).count() == 1


def test_a_typed_no_still_withdraws_every_row_of_its_author(patient):
    record, _ = patient
    person = record.person
    smm = _projection(SMM)
    later = _days_ago(1)
    project_single_value(person, SMM, True, smm, type_concept_id=32865,
                         as_of=later.date(), as_of_datetime=later)

    project_single_value(person, SMM, False, smm, type_concept_id=32865)

    assert not ConditionOccurrence.objects.filter(
        person=person, condition_concept_id=SMM_CONCEPT, is_erroneous=False).exists()


def test_a_typed_withdrawal_and_a_submission_compare_as_instants(patient):
    """A typed day is local and a submission's day is UTC: the two instants
    decide, not the two calendars."""
    record, _ = patient
    person = record.person
    smm = _projection(SMM)
    withdrawn = timezone.now() - dt.timedelta(hours=2)
    # Written in a calendar a day ahead (a local day past midnight).
    project_single_value(person, SMM, False, smm, type_concept_id=32865,
                         as_of=withdrawn.date() + dt.timedelta(days=1), as_of_datetime=withdrawn)
    later = withdrawn + dt.timedelta(minutes=10)

    assert not affirmative_answer_stands_after(person, SMM, smm, later.date(), later)


def test_the_withdrawal_only_moves_forward(patient):
    record, _ = patient
    person = record.person
    smm = _projection(SMM)
    newer, older = _days_ago(1), _days_ago(3)
    project_single_value(person, SMM, False, smm, type_concept_id=32865,
                         as_of=newer.date(), as_of_datetime=newer)
    project_single_value(person, SMM, None, smm, type_concept_id=32865,
                         as_of=older.date(), as_of_datetime=older)

    mark = AffirmativeAnswerRetraction.objects.get(person=person, field_name=SMM)
    assert (mark.answered_on, mark.answered_at) == (newer.date(), newer)
    assert affirmative_answer_stands_after(person, SMM, smm, older.date(), older)
    assert not affirmative_answer_stands_after(person, SMM, smm, newer.date(), newer)


# --- the shared form ----------------------------------------------------------

def test_an_unchanged_shared_form_no_neither_redates_nor_withdraws(patient):
    """An echo of a stored No is not a No given now, by any author: it does
    not re-date the withdrawal, and it does not withdraw another author's
    Yes either (option A on #3030)."""
    from omop_core.services.patient_form import apply_patient_form_patch
    record, _ = patient
    person = record.person
    smm = _projection(SMM)
    answered = _days_ago(3)
    project_single_value(person, SMM, False, smm, type_concept_id=32865,
                         as_of=answered.date(), as_of_datetime=answered)
    project_single_value(person, SMM, True, smm)
    PatientRecord.objects.filter(pk=record.pk).update(**{SMM: False})

    apply_patient_form_patch(person, {SMM: False}, patient_author=False)

    mark = AffirmativeAnswerRetraction.objects.get(person=person, field_name=SMM)
    assert mark.answered_at == answered
    assert ConditionOccurrence.objects.filter(
        person=person, condition_concept_id=SMM_CONCEPT, is_erroneous=False).count() == 1


@pytest.mark.parametrize('echo_by_patient', [True, False], ids=['patient-echo', 'clinician-echo'])
def test_a_form_echo_of_a_yes_does_not_outrank_a_newer_no(mapped, patient, echo_by_patient):
    """A Yes, then a No submitted later but applied after a shared-form save
    that only echoed the Yes: the No is the newest answer and stands. Written,
    the echo was a fact timed now that the late No lost to (round 3 on #3030)."""
    from omop_core.services.patient_form import apply_patient_form_patch
    record, _ = patient
    person = record.person
    yes_at = _days_ago(3)
    # The Yes is the other author's: a clinician's when the patient echoes it.
    project_single_value(person, SMM, True, _projection(SMM),
                         type_concept_id=None if echo_by_patient else 32865,
                         as_of=yes_at.date(), as_of_datetime=yes_at)
    PatientRecord.objects.filter(pk=record.pk).update(**{SMM: True})
    no = response_at(mapped, record, NO, _days_ago(1))

    apply_patient_form_patch(
        person, {SMM: True}, patient_author=echo_by_patient,
        authorship={'type_concept_id': 32865} if echo_by_patient else None)
    srm.apply_response(no)

    assert _values(record)[SMM] is False


@pytest.mark.parametrize('dated_by', ['as_of', 'fact_date'])
def test_a_day_without_a_moment_stays_date_only(patient, dated_by):
    """A caller that names only the day writes a date-only fact: today's clock
    on a past day would order it after answers it preceded."""
    record, _ = patient
    day = _days_ago(10).date()

    project_single_value(record.person, SMM, True, _projection(SMM), **{dated_by: day})

    row = ConditionOccurrence.objects.get(
        person=record.person, condition_concept_id=SMM_CONCEPT, is_erroneous=False)
    assert (row.condition_start_date, row.condition_start_datetime) == (day, None)


def test_an_older_unknown_does_not_clear_a_yes_that_left_no_fact(mapped, patient):
    """A Yes saved before 32865 was loaded has no fact to order by: the
    write-time rule still keeps an older Unknown from clearing it."""
    from omop_core.models import Vocabulary
    record, _ = patient
    type_vocabulary = Concept.objects.get(concept_id=32865).vocabulary
    Concept.objects.filter(concept_id=32865).delete()
    srm.apply_response(response_at(mapped, record, YES, _days_ago(1)))
    assert _values(record)[SMM] is True
    ConceptFactory(concept_id=32865, concept_name='Patient self-report', concept_code='32865',
                   vocabulary=Vocabulary.objects.get(pk=type_vocabulary.pk))

    srm.apply_response(response_at(mapped, record, UNSURE, _days_ago(3)))

    assert _values(record)[SMM] is True


def test_a_yes_that_left_no_fact_is_logged_as_failed(mapped, patient, monkeypatch):
    """A pinned Yes stays pending on purpose, but one whose fact write failed
    is a failure and says so."""
    from omop_core.services import omop_projection
    record, _ = patient
    warnings = []
    monkeypatch.setattr(srm.logger, 'warning',
                        lambda message, *args, **kwargs: warnings.append(message % args))
    monkeypatch.setattr(omop_projection, 'project_single_value', lambda *a, **k: None)

    srm.apply_response(response_at(mapped, record, YES, _days_ago(2)))

    assert _values(record)[SMM] is True
    assert [text for text in warnings if 'did not project' in text and SMM in text]


def test_a_patient_no_is_dated_when_the_self_report_type_is_missing(patient):
    """No fact is written without 32865, but the No still has to be ordered."""
    from omop_core.services.patient_form import apply_patient_form_patch
    record, _ = patient
    person = record.person
    PatientRecord.objects.filter(pk=record.pk).update(**{SMM: True})

    apply_patient_form_patch(person, {SMM: False}, patient_author=True, authorship={})

    assert AffirmativeAnswerRetraction.objects.filter(person=person, field_name=SMM).exists()


def test_a_questionnaire_no_is_dated_when_the_self_report_type_is_missing(mapped, patient):
    record, _ = patient
    Concept.objects.filter(concept_id=32865).delete()
    answered = _days_ago(2)

    srm.apply_response(response_at(mapped, record, NO, answered))

    mark = AffirmativeAnswerRetraction.objects.get(person=record.person, field_name=SMM)
    assert mark.answered_at == answered


# --- round 2 -------------------------------------------------------------------

def test_an_unchanged_shared_form_yes_keeps_the_answers_moment(patient):
    """An echo of a Yes the author already has a fact for writes no new one."""
    from omop_core.services.patient_form import apply_patient_form_patch
    record, _ = patient
    person = record.person
    answered = _days_ago(3)
    project_single_value(person, SMM, True, _projection(SMM), type_concept_id=32865,
                         as_of=answered.date(), as_of_datetime=answered)
    PatientRecord.objects.filter(pk=record.pk).update(**{SMM: True})

    apply_patient_form_patch(person, {SMM: True}, patient_author=True,
                             authorship={'type_concept_id': 32865})

    rows = ConditionOccurrence.objects.filter(person=person, condition_concept_id=SMM_CONCEPT,
                                              is_erroneous=False)
    assert list(rows.values_list('condition_start_datetime', flat=True)) == [answered]


def test_a_retraction_and_a_withdrawal_order_by_instant_across_calendars(patient):
    """A Yes whose day was written a calendar ahead is still before a No
    given ten minutes later; the withdrawal advances to the later No."""
    record, _ = patient
    person = record.person
    smm = _projection(SMM)
    yes_at = _days_ago(2)
    project_single_value(person, SMM, True, smm, type_concept_id=32865,
                         as_of=yes_at.date() + dt.timedelta(days=1), as_of_datetime=yes_at)
    first_no = yes_at - dt.timedelta(hours=1)
    project_single_value(person, SMM, False, smm, type_concept_id=32865,
                         as_of=first_no.date() + dt.timedelta(days=1), as_of_datetime=first_no)
    later_no = yes_at + dt.timedelta(minutes=10)

    project_single_value(person, SMM, False, smm, type_concept_id=32865,
                         as_of=later_no.date(), as_of_datetime=later_no)

    assert not ConditionOccurrence.objects.filter(
        person=person, condition_concept_id=SMM_CONCEPT, is_erroneous=False).exists()
    assert AffirmativeAnswerRetraction.objects.get(person=person, field_name=SMM).answered_at == later_no


def test_without_the_self_report_type_an_older_unknown_does_not_clear_a_newer_yes(mapped, patient):
    """No fact is written to order by, so the clear keeps its write-time rule."""
    record, _ = patient
    Concept.objects.filter(concept_id=32865).delete()
    older_unknown = response_at(mapped, record, UNSURE, _days_ago(3))
    srm.apply_response(response_at(mapped, record, YES, _days_ago(1)))

    srm.apply_response(older_unknown)

    assert _values(record)[SMM] is True


def test_a_failed_withdrawal_date_does_not_lose_the_saved_answer(patient, monkeypatch):
    from omop_core.services import omop_projection
    from omop_core.services.patient_form import apply_patient_form_patch
    record, _ = patient

    def fail(*args, **kwargs):
        raise RuntimeError('lock timeout')

    monkeypatch.setattr(omop_projection, '_record_withdrawal', fail)
    PatientRecord.objects.filter(pk=record.pk).update(**{SMM: True})

    saved, _result = apply_patient_form_patch(record.person, {SMM: False},
                                              patient_author=True, authorship={})

    assert PatientRecord.objects.get(pk=record.pk).smoldering_multiple_myeloma is False


def test_a_typed_yes_reusing_its_row_of_the_day_records_its_moment(patient):
    """Its author's row of the day is reused, but the answer is given now:
    a date-only row must not stay unorderable against a later No."""
    record, _ = patient
    person = record.person
    smm = _projection(SMM)
    project_single_value(person, SMM, True, smm, type_concept_id=32865,
                         as_of=timezone.localdate())
    row = ConditionOccurrence.objects.get(
        person=person, condition_concept_id=SMM_CONCEPT, is_erroneous=False)
    assert row.condition_start_datetime is None
    before = timezone.now()

    project_single_value(person, SMM, True, smm, type_concept_id=32865)

    row.refresh_from_db()
    assert row.condition_start_datetime is not None
    assert row.condition_start_datetime >= before


@pytest.mark.parametrize('first, second', [(YES, NO), (NO, YES)], ids=['yes-then-no', 'no-then-yes'])
def test_conflicting_answers_of_one_instant_keep_the_current_value_on_replay(
        mapped, patient, first, second):
    """Two responses submitted at the same instant cannot be ordered: the
    second does not flip the first, on any replay; a replay of the first
    still applies."""
    record, _ = patient
    at = _days_ago(2)
    responses = [response_at(mapped, record, answers, at) for answers in (first, second)]
    expected = first is YES

    for _ in range(2):
        for response in responses:
            srm.apply_response(SurveyResponse.objects.get(pk=response.pk))
            assert _values(record)[SMM] is expected


# --- round 5: scope to the pinned recipes (option A) ---------------------------

def test_an_unchanged_shared_form_answer_is_not_made_pending(patient):
    """An echo is written but not protected: a pin would keep a value nobody
    asserted now from later derivation, as for an ECOG echo."""
    from omop_core.services.patient_form import apply_patient_form_patch
    record, _ = patient
    PatientRecord.objects.filter(pk=record.pk).update(**{SMM: True, 'user_edited_fields': []})

    apply_patient_form_patch(record.person, {SMM: True}, patient_author=True,
                             authorship={'type_concept_id': 32865})

    assert SMM not in PatientRecord.objects.get(pk=record.pk).user_edited_fields


def test_an_unchanged_shared_form_answer_keeps_a_pin_it_already_had(patient):
    from omop_core.services.patient_form import apply_patient_form_patch
    record, _ = patient
    PatientRecord.objects.filter(pk=record.pk).update(**{SMM: True, 'user_edited_fields': [SMM]})

    apply_patient_form_patch(record.person, {SMM: True}, patient_author=True,
                             authorship={'type_concept_id': 32865})

    assert SMM in PatientRecord.objects.get(pk=record.pk).user_edited_fields


@pytest.fixture(params=[(1, 0), ('True', 'False'), (1.0, 0.0)], ids=['int', 'title-case', 'float'])
def mapped_as_numbers(request, settings, tmp_path):
    """The same questionnaire, its answers mapped to values the record
    serializer reads as booleans, as a mapping may."""
    yes, no = request.param
    loose = json.loads(json.dumps(MAPPING))
    for row in loose['record']:
        row['values'] = {key: (None if value is None else yes if value else no)
                         for key, value in row['values'].items()}
    (tmp_path / 'disorders.json').write_text(json.dumps(loose))
    settings.PROLOG_RECORD_MAPPING_DIRS = [str(tmp_path)]
    settings.CELERY_BROKER_URL = ''
    srm.reset_cache()
    yield load_definition(json.loads(json.dumps(DEFINITION)), activate=True).version
    srm.reset_cache()


def test_an_answer_mapped_to_1_is_ordered_as_the_yes_it_is_stored_as(mapped_as_numbers, patient):
    """A No and a Yes of the same instant: the Yes is held back by the No's
    withdrawal whether the mapping says True, 1, "True" or 1.0. Read raw, such
    a value was not a Yes to the witness and the record became True."""
    record, _ = patient
    at = _days_ago(2)
    srm.apply_response(response_at(mapped_as_numbers, record, NO, at))

    srm.apply_response(response_at(mapped_as_numbers, record, YES, at))

    assert _values(record)[SMM] is False


def test_without_the_self_report_type_a_newer_unknown_clears_an_older_no(mapped, patient):
    """A backfill applies Monday's No, then Tuesday's Unknown. The No's
    revision is written at apply time, after Tuesday; its withdrawal is dated
    Monday whether or not 32865 is loaded, so the Unknown is newer and clears."""
    record, _ = patient
    Concept.objects.filter(concept_id=32865).delete()
    older_no = response_at(mapped, record, NO, _days_ago(5))
    newer_unknown = response_at(mapped, record, UNSURE, _days_ago(4))

    srm.apply_response(older_no)
    srm.apply_response(newer_unknown)

    assert _values(record)[SMM] is None


# bone_imaging_result is affirmative_only (#3176) but not pinned: #3030's
# ordering does not apply to it, and its answers keep #3176's behaviour (#3179).
from tests.test_bone_imaging_performed_3066 import (  # noqa: E402
    FIELD as BONE, ROOT_ID, _correct, _fresh_hierarchy, _patch, _run, concepts,  # noqa: F401
)


def test_a_carried_bone_imaging_yes_gets_its_procedure_when_the_form_is_saved(concepts, settings):
    """0403 carries a Yes without a procedure; the next save of the answer
    writes it (#3176). #3030's echo rule would have dropped that save."""
    _correct(concepts, settings)
    record = PatientRecordFactory()
    PatientRecord.objects.filter(pk=record.pk).update(**{BONE: True, 'user_edited_fields': []})
    _run('carry_answers')

    assert _patch(record, {BONE: True}, shared_form=True).status_code == 200

    from omop_core.models import ProcedureOccurrence
    assert ProcedureOccurrence.objects.filter(
        person=record.person, procedure_concept_id=ROOT_ID, is_erroneous=False).exists()


def test_a_bone_imaging_no_is_not_dated_by_a_withdrawal_mark(concepts, settings):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    assert _patch(record, {BONE: True}).status_code == 200

    assert _patch(record, {BONE: False}).status_code == 200

    assert not AffirmativeAnswerRetraction.objects.filter(
        person=record.person, field_name=BONE).exists()
