"""Every reviewed boolean pair reaches the plain writable descriptor (#3112).

`answer_labels` is presentation metadata, but a surface that reads only
``build_writable_field_descriptor`` (the native tab, the patient report) has no
other way to learn the words. It used to be attached only to the three columns
the negated aliases point at, so the other four pairs printed Yes/No there
while the shared form printed the reviewed answers.
"""
import pytest
from rest_framework.test import APIClient

from omop_core.services.boolean_answers import BOOLEAN_ANSWERS
from omop_core.services.write_descriptor import (
    KIND_NEGATED,
    build_writable_field_descriptor,
)
from patient_portal.models import Identity

pytestmark = pytest.mark.django_db

# The reviewed table, spelled out: moving a pair is a contract change on every
# surface that prints it, not just a wording tweak.
PAIRS = {
    'hiv_status': ('HIV Positive', 'No HIV'),
    'hepatitis_b_status': ('Hepatitis B Positive', 'No Hepatitis B'),
    'hepatitis_c_status': ('Hepatitis C Positive', 'No Hepatitis C'),
    'pregnancy_test_result': ('Negative', 'Not negative'),
    'no_pregnancy_or_lactation_status': (
        'Not pregnant or lactating', 'Pregnant or lactating'),
    'no_concomitant_medication_status': (
        'No concomitant medication', 'Takes concomitant medication'),
    # Self-assessment columns that store the negation (#3070).
    'no_mental_health_disorder_status': (
        'No mental health disorder', 'Has a mental health disorder'),
    'no_tobacco_use_status': ('No tobacco use', 'Uses tobacco'),
    'no_substance_use_status': ('No recreational drug use', 'Uses recreational drugs'),
}

NEGATED = ('no_hiv_status', 'no_hepatitis_b_status', 'no_hepatitis_c_status')

WRITABLE_FIELDS = '/api/v1/patient-records/writable-fields/'


def test_the_pinned_table_is_the_reviewed_table():
    """The frozen wording above is a contract; this catches a pair added to the
    table later, which the parametrisation alone could not."""
    assert set(PAIRS) == set(BOOLEAN_ANSWERS)


@pytest.mark.parametrize(('field', 'labels'), sorted(PAIRS.items()))
def test_the_descriptor_pins_the_reviewed_pair(field, labels):
    entry = build_writable_field_descriptor()[field]

    assert entry['value_kind'] == 'boolean'
    assert entry['answer_labels'] == {'true': labels[0], 'false': labels[1]}


@pytest.mark.parametrize('field', sorted(PAIRS))
def test_the_plain_endpoint_carries_every_reviewed_pair(field):
    """No X-Patient-Form: the native tab and the report read this response."""
    client = APIClient()
    client.force_authenticate(
        Identity.objects.create_user(email='plain-descriptor@example.test', is_staff=True)
    )

    response = client.get(WRITABLE_FIELDS)

    assert response.status_code == 200, response.data
    true_label, false_label = PAIRS[field]
    assert response.data[field]['answer_labels'] == {
        'true': true_label, 'false': false_label,
    }


def test_the_per_patient_request_keeps_every_reviewed_pair():
    """The consumers ask for one person's descriptor with the envelope.

    `useWritableFields` and the report request
    ``?person_id=<id>&envelope=1``, which rebuilds each entry for the caller;
    labels must survive that branch too, not only the deployment-wide one.
    """
    from tests.factories import PatientRecordFactory

    record = PatientRecordFactory()
    client = APIClient()
    client.force_authenticate(
        Identity.objects.create_user(email='consumer-descriptor@example.test', is_staff=True)
    )

    response = client.get(
        WRITABLE_FIELDS, {'person_id': record.person_id, 'envelope': '1'})

    assert response.status_code == 200, response.data
    for field, (true_label, false_label) in PAIRS.items():
        assert response.data[field]['answer_labels'] == {
            'true': true_label, 'false': false_label,
        }, field


@pytest.mark.parametrize('field', NEGATED)
def test_a_negated_view_keeps_no_answers_of_its_own(field):
    """The negated row asks the opposite question; its labels belong to the
    canonical column it inverts, or a reader would see the answers twice."""
    entry = build_writable_field_descriptor()[field]

    assert entry['kind'] == KIND_NEGATED
    assert 'answer_labels' not in entry
