"""The PATCH and the wearable importer take a patient's row locks in one order (#3027).

The record PATCH locks the ``PatientRecord`` row, then the ``Person`` row (its
projection); the wearable importer used to lock the person first and the record
inside the writer. Two writers for one patient then formed AB-BA: one held the
record and waited for the person, the other held the person and waited for the
record. PostgreSQL aborts one of them.

The order is now the same for both, and this file holds it two ways: the SQL a
single wearable write emits, and two real writers running at once.
"""
import datetime as dt
import threading
from types import SimpleNamespace
from unittest import mock

import pytest
from django.db import connections
from django.test.utils import CaptureQueriesContext

from omop_core.models import PatientRecord
from omop_core.services.wearable_parsers import WearableSample
from patient_portal.api.views import PatientRecordViewSet, apply_patient_record_patch
from patient_portal.models import Identity, PatientUser
from tests.factories import (
    ConceptFactory, DomainFactory, PatientRecordFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def patient():
    ConceptFactory(
        concept_id=32865, concept_name='Patient self-report', concept_code='32865',
        vocabulary=VocabularyFactory(vocabulary_id='Type Concept', vocabulary_name='Type Concept'))
    ConceptFactory(
        concept_id=32817, concept_name='EHR', concept_code='32817',
        vocabulary=VocabularyFactory(vocabulary_id='Type Concept', vocabulary_name='Type Concept'))
    # A performance score has a projection, so the PATCH locks the Person row.
    ConceptFactory(
        concept_code='89247-1', concept_name='ECOG Performance Status score',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC', vocabulary_name='LOINC'),
        domain=DomainFactory(domain_id='Measurement', domain_name='Measurement'))
    record = PatientRecordFactory(disease='Follicular Lymphoma', stage='')
    identity = Identity.objects.create_user(email=f'p{record.person_id}@example.test')
    PatientUser.objects.create(identity=identity, person=record.person)
    return record, identity


def _lock_statements(queries):
    """The row-lock statements in the order they ran, as (what, sql)."""
    locks = []
    for entry in queries.captured_queries:
        sql = entry['sql']
        if 'FOR UPDATE' not in sql.upper() and 'FOR NO KEY UPDATE' not in sql.upper():
            continue
        if 'patient_record' in sql:
            locks.append('record')
        elif '"person"' in sql:
            locks.append('person')
    return locks


def _wearable(record):
    PatientRecordViewSet()._store_wearable_samples(
        SimpleNamespace(user=None), record.person, 'garmin',
        [WearableSample('steps', dt.date.today(), 100.0)], 'activity.fit', False)


def test_the_wearable_importer_takes_the_record_before_the_person(patient):
    """The SQL itself: the record row is locked first, as the PATCH does it."""
    record, _ = patient

    with CaptureQueriesContext(connections['default']) as queries:
        _wearable(record)

    locks = _lock_statements(queries)
    assert 'person' in locks, locks
    assert locks.index('record') < locks.index('person'), locks


def test_the_patch_takes_the_record_before_the_person(patient):
    record, identity = patient

    with CaptureQueriesContext(connections['default']) as queries:
        apply_patient_record_patch(
            record.person, PatientRecord.objects.get(pk=record.pk),
            {'ecog_performance_status': 1}, actor=identity)

    locks = _lock_statements(queries)
    assert 'person' in locks, locks
    assert locks.index('record') < locks.index('person'), locks
    # NO KEY UPDATE: a bulk write inserts first (key-share on the person) and
    # derives after, so a stronger lock here would deadlock it (#3027).
    assert any('FOR NO KEY UPDATE' in entry['sql'].upper()
               and '"person"' in entry['sql'] for entry in queries.captured_queries)


def _wait_then(original, ready, barrier):
    """Signal that this writer holds its first lock, then meet the other one."""
    def wrapper(*args, **kwargs):
        ready.set()
        try:
            barrier.wait(timeout=3)
        except threading.BrokenBarrierError:
            pass  # the other writer is already queued behind our first lock
        return original(*args, **kwargs)
    return wrapper


def test_the_two_writers_do_not_deadlock(patient):
    """A PATCH and a wearable import for one patient, at the same moment.

    Each writer pauses after its first lock so both are inside their
    transactions before either asks for the second. With the person taken
    first by the importer, the two then wait on each other and PostgreSQL
    aborts one (`deadlock detected`, after its one-second detector). With one
    order, the second writer simply queues behind the first.
    """
    record, identity = patient
    barrier = threading.Barrier(2)
    patch_ready = threading.Event()
    failures = []

    def run(target, *args):
        try:
            target(*args)
        except Exception as exc:  # a deadlock reaches here as an OperationalError
            failures.append(exc)
        finally:
            connections.close_all()

    def patch():
        run(lambda: apply_patient_record_patch(
            record.person, PatientRecord.objects.get(pk=record.pk),
            {'ecog_performance_status': 1}, actor=identity))

    with mock.patch.object(
            PatientRecordViewSet, '_project_mapped_fields',
            staticmethod(_wait_then(
                PatientRecordViewSet._project_mapped_fields, patch_ready, barrier))), \
         mock.patch.object(
             PatientRecordViewSet, '_write_wearable_samples',
             _wait_then(PatientRecordViewSet._write_wearable_samples,
                        threading.Event(), barrier)):
        first = threading.Thread(target=patch, name='patch')
        first.start()
        assert patch_ready.wait(10), 'the PATCH never reached its projection'
        second = threading.Thread(target=run, args=(_wearable, record), name='wearable')
        second.start()
        first.join(30)
        second.join(30)

    assert not first.is_alive() and not second.is_alive(), 'a writer never finished'
    assert not failures, failures


def test_erasing_a_record_takes_the_record_before_the_person(patient):
    """The same order where a person lock is taken for the wearable sign-out."""
    from patient_portal.erasure import erase_record

    record, _ = patient

    with CaptureQueriesContext(connections['default']) as queries:
        erase_record(record.person)

    locks = _lock_statements(queries)
    assert 'person' in locks, locks
    assert locks.index('record') < locks.index('person'), locks


def test_closing_an_account_takes_the_record_before_the_person(patient):
    """The other erasure path: the person goes with a cascade, so the record lock comes first."""
    from patient_portal.erasure import close_account

    record, _ = patient

    with CaptureQueriesContext(connections['default']) as queries:
        close_account(record.person)

    locks = _lock_statements(queries)
    assert 'person' in locks, locks
    assert locks.index('record') < locks.index('person'), locks
