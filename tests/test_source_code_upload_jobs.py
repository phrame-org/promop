"""A source-code upload returns on commit; a job runs its two evidence passes (#3149)."""
import json
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from omop_core.mapping import axis_variants
from omop_core.models import PatientSourceCode, SourceCodeConceptMapping
from omop_core.services import source_code_upload_jobs as jobs
from omop_core.tasks import source_code_upload_passes_task
from tests.factories import OrganizationFactory, PatientRecordFactory, PersonFactory

pytestmark = pytest.mark.django_db

LAB = 'urn:oid:1.2.840.114350.1.13.0.1.7.2.768282'
BROKER = 'redis://example.invalid/0'
DELAY = 'omop_core.tasks.source_code_upload_passes_task.delay'


@pytest.fixture
def client(django_user_model):
    instance = APIClient()
    instance.force_authenticate(django_user_model.objects.create_user(
        email='source-code-upload-jobs@test.com', is_staff=True))
    return instance


@pytest.fixture
def patient():
    person = PersonFactory()
    PatientRecordFactory(person=person, organization=OrganizationFactory())
    return person


def url(person):
    return f'/api/v1/patient-records/{person.person_id}/source-codes/'


def entry(code, **overrides):
    return {'source_value': code, 'source_vocabulary_id': LAB, 'omop_table': 'measurement', **overrides}


def mapping(code, **overrides):
    return SourceCodeConceptMapping.objects.create(**{
        'source_vocabulary_id': LAB, 'source_code': code, 'omop_table': 'measurement',
        'occurrence_count': 7, **overrides})


def held(code, unit, count=1, person=None, **overrides):
    """Another patient's row for *code*: what the passes read beside the upload's own."""
    return PatientSourceCode.objects.create(**{
        'person': person or PersonFactory(), 'source_value': code, 'source_vocabulary_id': LAB,
        'omop_table': 'measurement', 'source_unit': unit, 'occurrence_count': count, **overrides})


def state():
    """What the passes write, for every mapping."""
    return {
        (m.source_vocabulary_id, m.source_code, m.organization_id): (
            m.occurrence_count, m.axis_variant_count, m.source_group_occurrence_count,
            sorted((v.axis_key, v.units, v.occurrence_count) for v in m.axis_variants.all()))
        for m in SourceCodeConceptMapping.objects.all()
    }


def run_queued(delay):
    """Run every task the upload queued, as a worker would: from its JSON message."""
    for call in delay.call_args_list:
        assert not call.kwargs
        source_code_upload_passes_task(*json.loads(json.dumps(call.args)))


# ---------------------------------------------------------------------------
# With a broker: the request queues, a worker runs
# ---------------------------------------------------------------------------

def test_with_a_broker_the_upload_queues_the_passes_and_runs_neither(
        client, patient, settings, django_capture_on_commit_callbacks):
    settings.CELERY_BROKER_URL = BROKER
    glucose, potassium = mapping('GLU'), mapping('K')
    held('GLU', 'mmol/L', count=4)

    with patch(DELAY) as delay, \
            patch.object(axis_variants, 'refresh_multi_unit_codes') as refresh, \
            patch.object(axis_variants, 'rebuild_seen_counts') as seen, \
            django_capture_on_commit_callbacks(execute=True):
        response = client.post(url(patient), {'source_codes': [
            entry('GLU', source_unit='mg/dL', occurrence_count=3), entry('K', occurrence_count=2),
        ]}, format='json')

    assert response.status_code == 201
    assert response.json() == {'created': 2, 'updated': 0}
    refresh.assert_not_called()
    seen.assert_not_called()
    delay.assert_called_once_with([[LAB, 'GLU'], [LAB, 'K']], [])
    glucose.refresh_from_db(); potassium.refresh_from_db()
    assert (glucose.occurrence_count, glucose.axis_variant_count) == (7, 0)
    assert potassium.occurrence_count == 7

    run_queued(delay)
    glucose.refresh_from_db(); potassium.refresh_from_db()
    # GLU: this patient's 3 and the other's 4, in two units. K: this patient's 2.
    assert (glucose.occurrence_count, glucose.axis_variant_count) == (7, 2)
    assert (potassium.occurrence_count, potassium.axis_variant_count) == (2, 0)


def test_nothing_is_queued_until_the_upload_commits(client, patient, settings, django_capture_on_commit_callbacks):
    settings.CELERY_BROKER_URL = BROKER
    with patch(DELAY) as delay:
        with django_capture_on_commit_callbacks() as callbacks:
            response = client.post(url(patient), {'source_codes': [entry('GLU')]}, format='json')
            assert response.status_code == 201
            delay.assert_not_called()
        assert len(callbacks) == 1
        callbacks[0]()
    delay.assert_called_once()


def test_a_final_chunk_queues_the_codes_its_prune_removed(
        client, patient, settings, django_capture_on_commit_callbacks):
    """Their Seen counts are rebuilt too, and no variant refresh is asked for them."""
    settings.CELERY_BROKER_URL = BROKER
    PatientSourceCode.objects.create(person=patient, source_value='OLD', source_vocabulary_id=LAB,
                                     omop_table='measurement', occurrence_count=9, upload_id='run-0')
    old = mapping('OLD')
    held('OLD', 'g/dL', count=5)

    with patch(DELAY) as delay, django_capture_on_commit_callbacks(execute=True):
        response = client.post(url(patient), {
            'source_codes': [entry('GLU')], 'upload_id': 'run-1', 'final': True}, format='json')

    assert response.status_code == 201
    assert response.json() == {'created': 1, 'updated': 0, 'deleted': 1}
    delay.assert_called_once_with([[LAB, 'GLU']], [[LAB, 'OLD']])
    run_queued(delay)
    old.refresh_from_db()
    assert old.occurrence_count == 5


def test_the_requests_query_count_does_not_grow_with_the_keys(
        client, settings, django_capture_on_commit_callbacks):
    settings.CELERY_BROKER_URL = BROKER
    counts = []
    for size in (3, 60):
        person = PersonFactory()
        PatientRecordFactory(person=person, organization=OrganizationFactory())
        for n in range(size):
            mapping(f'S{size}-{n}')
            held(f'S{size}-{n}', 'mg/dL')
            held(f'S{size}-{n}', 'mmol/L')
        body = {'source_codes': [entry(f'S{size}-{n}', source_unit='mg/dL') for n in range(size)],
                'upload_id': f'run-{size}', 'final': True}
        with patch(DELAY) as delay, django_capture_on_commit_callbacks(execute=True), \
                CaptureQueriesContext(connection) as queries:
            assert client.post(url(person), body, format='json').status_code == 201
        delay.assert_called_once()
        counts.append(len(queries))
    assert counts[0] == counts[1], counts


def test_a_queue_outage_runs_the_passes_inline_and_asks_the_broker_once(settings, monkeypatch):
    settings.CELERY_BROKER_URL = BROKER
    monkeypatch.setattr(jobs, 'BATCH', 2)
    codes = [f'C{n}' for n in range(5)]
    rows = {code: mapping(code) for code in codes}
    for code in codes:
        held(code, 'mg/dL', count=3)

    with patch(DELAY, side_effect=ConnectionError('broker down')) as delay:
        jobs.dispatch({(LAB, code) for code in codes})

    delay.assert_called_once()
    for row in rows.values():
        row.refresh_from_db()
        assert row.occurrence_count == 3


# ---------------------------------------------------------------------------
# No broker: inline, after commit
# ---------------------------------------------------------------------------

def test_without_a_broker_the_passes_run_inline_after_commit(
        client, patient, settings, django_capture_on_commit_callbacks):
    settings.CELERY_BROKER_URL = ''
    glucose, potassium = mapping('GLU'), mapping('K')
    held('GLU', 'mmol/L', count=4)

    with patch(DELAY) as delay, django_capture_on_commit_callbacks() as callbacks:
        response = client.post(url(patient), {'source_codes': [
            entry('GLU', source_unit='mg/dL', occurrence_count=3), entry('K', occurrence_count=2),
        ]}, format='json')
        assert response.json() == {'created': 2, 'updated': 0}
        glucose.refresh_from_db()
        assert glucose.occurrence_count == 7  # not before the commit

    for callback in callbacks:
        callback()
    delay.assert_not_called()
    glucose.refresh_from_db(); potassium.refresh_from_db()
    assert (glucose.occurrence_count, glucose.axis_variant_count) == (7, 2)
    assert (potassium.occurrence_count, potassium.axis_variant_count) == (2, 0)


def test_a_pass_that_fails_inline_does_not_fail_the_upload_or_the_other_pass(
        client, patient, settings, django_capture_on_commit_callbacks):
    settings.CELERY_BROKER_URL = ''
    glucose = mapping('GLU')
    with patch.object(axis_variants, 'refresh_multi_unit_codes', side_effect=RuntimeError('boom')), \
            django_capture_on_commit_callbacks(execute=True):
        response = client.post(url(patient), {'source_codes': [entry('GLU', occurrence_count=3)]}, format='json')
    assert response.status_code == 201
    glucose.refresh_from_db()
    assert glucose.occurrence_count == 3


# ---------------------------------------------------------------------------
# The job gives what the request used to
# ---------------------------------------------------------------------------

def test_batched_passes_give_the_counts_and_flags_one_pass_over_every_key_gave(patient, monkeypatch):
    """More keys than a batch, two vocabularies, removed codes, a canonical id and a hospital's own row."""
    monkeypatch.setattr(jobs, 'BATCH', 4)
    organization = patient.patient_record.organization
    snomed_oid = 'urn:oid:2.16.840.1.113883.6.96'
    written, removed = set(), set()
    for n in range(11):
        code = f'W{n:02d}'
        mapping(code, omop_table='' if n % 4 == 0 else 'measurement')
        if n % 3 == 0:
            mapping(code, organization=organization)
        held(code, 'mg/dL', count=n + 1, person=patient)
        held(code, 'mmol/L' if n % 2 else 'mg/dL', count=2)
        written.add((LAB, code))
    for n in range(6):
        code = f'R{n}'
        mapping(code, axis_variant_count=2)
        held(code, 'g/dL', count=n + 3)
        removed.add((LAB, code))
    # A mapping stored under the canonical id of the vocabulary the rows name.
    mapping('S1', source_vocabulary_id='SNOMED', omop_table='condition')
    held('S1', '', count=6, person=patient, source_vocabulary_id='SNOMED', omop_table='condition')
    written.add((snomed_oid, 'S1'))
    untouched = mapping('ZZZ')
    held('ZZZ', 'mg/dL', count=40)

    before = state()
    with transaction.atomic():
        # What the upload ran in the request before #3149.
        axis_variants.refresh_multi_unit_codes(written)
        touched = written | removed
        touched |= {(jobs.canonical_source_vocabulary(vocab), code) for vocab, code in touched}
        axis_variants.rebuild_seen_counts(touched)
        expected = state()
        transaction.set_rollback(True)
    assert state() == before and expected != before

    queued = jobs.batches(*jobs.key_sets(written, removed))
    assert len(queued) > 3
    for written_keys, other_keys in json.loads(json.dumps(queued)):
        source_code_upload_passes_task(written_keys, other_keys)
    assert state() == expected
    untouched.refresh_from_db()
    assert untouched.occurrence_count == 7

    # Idempotent: a duplicate or retried task changes nothing.
    for written_keys, other_keys in queued:
        source_code_upload_passes_task(written_keys, other_keys)
    assert state() == expected


def test_batches_are_bounded_sorted_and_name_each_code_once(monkeypatch):
    monkeypatch.setattr(jobs, 'BATCH', 3)
    snomed_oid = 'urn:oid:2.16.840.1.113883.6.96'
    sent = {(LAB, f'W{n}') for n in range(5)} | {(snomed_oid, 'S1'), (None, 'TEXT'), (LAB, '')}
    written, others = jobs.key_sets(sent, {(LAB, 'W1'), (LAB, 'R1')})

    # Variants are refreshed for the codes written, under the vocabulary they were sent in.
    assert written == {(LAB, f'W{n}') for n in range(5)} | {(snomed_oid, 'S1'), ('', 'TEXT')}
    # Seen counts alone: a removed code, and a written one under its canonical id.
    assert others == {(LAB, 'R1'), ('SNOMED', 'S1')}

    queued = jobs.batches(written, others)
    assert all(len(written_keys) + len(other_keys) <= 3 for written_keys, other_keys in queued)
    listed = [tuple(key) for batch in queued for keys in batch for key in keys]
    assert sorted(listed) == sorted(written | others)
    assert [tuple(key) for written_keys, _ in queued for key in written_keys] == sorted(written)
    assert jobs.batches(written, others) == queued
    assert json.loads(json.dumps(queued)) == [list(batch) for batch in queued]
    assert jobs.batches(set()) == [] and jobs.queue_passes(set()) == 0


def test_the_largest_upload_makes_small_task_messages():
    """5,000 codes written, as many removed, each under a long vocabulary id."""
    vocabulary = 'urn:oid:1.2.840.114350.1.13.999.2.7.2.768282'
    written, others = jobs.key_sets({(vocabulary, f'{n:012d}') for n in range(5000)},
                                    {(vocabulary, f'R{n:011d}') for n in range(5000)})
    queued = jobs.batches(written, others)
    assert len(queued) == 20
    assert max(len(json.dumps(batch)) for batch in queued) < 40_000


def test_the_task_runs_both_passes_and_then_raises_so_it_is_retried():
    glucose = mapping('GLU')
    held('GLU', 'mg/dL', count=3)
    with patch.object(axis_variants, 'refresh_multi_unit_codes', side_effect=RuntimeError('boom')):
        with pytest.raises(RuntimeError, match='boom'):
            source_code_upload_passes_task([[LAB, 'GLU']], [[LAB, 'GLU']])
    glucose.refresh_from_db()
    assert glucose.occurrence_count == 3
    task = source_code_upload_passes_task
    assert task.name == 'omop_core.source_code_upload_passes'
    # A direct call raises with or without these; they are what retries on a worker.
    assert (task.autoretry_for, task.retry_backoff, task.max_retries) == ((Exception,), 60, 3)
    assert task.ignore_result is True


# ---------------------------------------------------------------------------
# Outside a test's transaction: what production does
# ---------------------------------------------------------------------------

@pytest.mark.django_db(transaction=True)
def test_the_task_is_sent_after_the_rows_are_committed_and_before_the_response(client, patient, settings):
    """No request-wide transaction exists, so the dispatch follows the view's own
    commit at once: the worker reads the upload's rows, the prune included."""
    settings.CELERY_BROKER_URL = BROKER
    PatientSourceCode.objects.create(person=patient, source_value='OLD', source_vocabulary_id=LAB,
                                     omop_table='measurement', upload_id='run-0')
    seen_at_send = []

    def record(*_args):
        assert not connection.in_atomic_block
        seen_at_send.append(set(PatientSourceCode.objects.filter(person=patient).values_list('source_value', flat=True)))

    with patch(DELAY, side_effect=record) as delay:
        response = client.post(url(patient), {
            'source_codes': [entry('GLU')], 'upload_id': 'run-1', 'final': True}, format='json')
        assert response.status_code == 201
        delay.assert_called_once_with([[LAB, 'GLU']], [[LAB, 'OLD']])
    assert seen_at_send == [{'GLU'}]


# ---------------------------------------------------------------------------
# A code already waiting in the queue is not queued again
# ---------------------------------------------------------------------------

@pytest.fixture
def shared_cache(monkeypatch, settings):
    """The test process plays the web service and the worker, so its cache is shared."""
    settings.CELERY_BROKER_URL = BROKER
    monkeypatch.setattr(jobs, '_shared_cache', lambda: True)
    cache.clear()
    yield
    cache.clear()


def test_a_second_upload_of_a_waiting_code_queues_only_what_is_new(shared_cache):
    glucose, potassium = mapping('GLU'), mapping('K')
    held('GLU', 'mg/dL', count=3)
    with patch(DELAY) as delay:
        jobs.dispatch({(LAB, 'GLU')})
        # Another patient's upload while that task waits: GLU is covered, K is not.
        held('GLU', 'mmol/L', count=4)
        held('K', 'mmol/L', count=2)
        jobs.dispatch({(LAB, 'GLU'), (LAB, 'K')})
        # And a third that names nothing new sends nothing.
        jobs.dispatch({(LAB, 'GLU')}, {(LAB, 'K')})
    assert [call.args for call in delay.call_args_list] == [([[LAB, 'GLU']], []), ([[LAB, 'K']], [])]

    # The waiting task reads the rows as they are when it runs, the later upload's included.
    run_queued(delay)
    glucose.refresh_from_db(); potassium.refresh_from_db()
    assert (glucose.occurrence_count, glucose.axis_variant_count) == (7, 2)
    assert potassium.occurrence_count == 2


def test_once_its_task_has_started_a_code_is_queued_again(shared_cache):
    mapping('GLU')
    with patch(DELAY) as delay:
        jobs.dispatch({(LAB, 'GLU')})
        run_queued(delay)
        jobs.dispatch({(LAB, 'GLU')})
    assert delay.call_count == 2


def test_a_code_waiting_for_its_seen_count_alone_is_queued_when_it_is_written(shared_cache):
    with patch(DELAY) as delay:
        jobs.dispatch(set(), {(LAB, 'GLU')})   # removed by one upload
        jobs.dispatch({(LAB, 'GLU')})          # written by the next: variants too
        jobs.dispatch(set(), {(LAB, 'GLU')})   # covered by the second
    assert [call.args for call in delay.call_args_list] == [([], [[LAB, 'GLU']]), ([[LAB, 'GLU']], [])]


def test_codes_run_inline_after_a_queue_outage_are_not_left_marked(shared_cache):
    mapping('GLU')
    with patch(DELAY, side_effect=ConnectionError('broker down')):
        jobs.dispatch({(LAB, 'GLU')})
    with patch(DELAY) as delay:
        jobs.dispatch({(LAB, 'GLU')})
    delay.assert_called_once()


def test_a_cache_that_fails_or_is_per_process_queues_everything(settings, monkeypatch):
    settings.CELERY_BROKER_URL = BROKER
    with patch(DELAY) as delay:
        # Per process (the default here): a marker no worker could clear is never set.
        jobs.dispatch({(LAB, 'GLU')})
        jobs.dispatch({(LAB, 'GLU')})
        assert delay.call_count == 2
        monkeypatch.setattr(jobs, '_shared_cache', lambda: True)
        with patch.object(jobs.cache, 'get_many', side_effect=ConnectionError('cache down')):
            jobs.dispatch({(LAB, 'GLU')})
            jobs.dispatch({(LAB, 'GLU')})
    assert delay.call_count == 4
