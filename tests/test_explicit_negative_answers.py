"""Explicit confirmations for the two derived negative states (#5666, #2493)."""
import json
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from django.db import IntegrityError

from omop_core.models import (
    ConceptAncestor, ConditionOccurrence, ExplicitNegativeAnswer, FieldFormula,
    GroupAccess, PatientRecord,
)
from omop_core.services.patient_record_service import (
    _compute_derived_fields,
    clear_descendant_cache,
    recompute_patient_record_fields,
    refresh_patient_record,
)
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal.models import Identity, PatientUser
from tests.factories import (
    ConceptFactory, ConditionOccurrenceFactory, DomainFactory,
    PatientRecordFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

INFECTION = 'no_active_infection_status'
MALIGNANCIES = 'no_other_active_malignancies'


@pytest.fixture(autouse=True)
def _clear_descendant_cache():
    clear_descendant_cache()


@pytest.fixture
def editor():
    record = PatientRecordFactory(
        active_infection_status=None,
        active_malignancies=None,
        no_active_infection_status=None,
        no_other_active_malignancies=None,
    )
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(
        email='negative-answer@example.test', is_staff=True))
    return record, client


def source_of(record, field):
    return (record.active_infection_status if field == INFECTION
            else record.active_malignancies)


def answer(editor, field, action, **extra):
    record, client = editor
    record.refresh_from_db()
    return client.post(
        f'/api/v1/patient-records/{record.person_id}/negative-answer/',
        {
            'field': field,
            'action': action,
            'expected_value': getattr(record, field),
            'expected_source': source_of(record, field),
            **extra,
        },
        format='json',
    )


def snapshot(editor, field):
    record, client = editor
    return client.get(
        f'/api/v1/patient-records/{record.person_id}/negative-answer/',
        {'field': field},
    )


def _snomed_condition(code, name, concept_id):
    return ConceptFactory(
        concept_id=concept_id,
        concept_code=code,
        concept_name=name,
        vocabulary=VocabularyFactory(
            vocabulary_id='SNOMED', vocabulary_name='SNOMED CT',
        ),
        domain=DomainFactory(domain_id='Condition', domain_name='Condition'),
    )


def _descendant(root, child):
    ConceptAncestor.objects.create(
        ancestor_concept=root,
        descendant_concept=child,
        min_levels_of_separation=1,
        max_levels_of_separation=1,
    )


def _infection_fact(person, *, end_date=None):
    root = _snomed_condition('40733004', 'Infectious disease', 8_950_001)
    infection = _snomed_condition('123456791', 'Acute infection', 8_950_002)
    _descendant(root, infection)
    fact = ConditionOccurrenceFactory(
        person=person,
        condition_concept=infection,
        condition_start_date=timezone.localdate() - timedelta(days=1),
        condition_end_date=end_date,
    )
    clear_descendant_cache()
    return fact


def _malignancy_concepts():
    root = _snomed_condition('363346000', 'Malignant neoplastic disease', 8_950_011)
    first = _snomed_condition('254837009', 'Malignant neoplasm of breast', 8_950_012)
    second = _snomed_condition('860002', 'Malignant neoplasm of lung', 8_950_013)
    _descendant(root, first)
    _descendant(root, second)
    clear_descendant_cache()
    return first, second


def _malignancy_facts(person, first, second):
    return [
        ConditionOccurrenceFactory(
            person=person,
            condition_concept=concept,
            condition_start_date=timezone.localdate() - timedelta(days=1),
        )
        for concept in (first, second)
    ]


def test_descriptor_exposes_both_negative_answers():
    from omop_core.services.explicit_negative_answers import FIELDS
    assert set(FIELDS) == set(ExplicitNegativeAnswer.ANSWER_FIELDS)
    descriptor = build_writable_field_descriptor()
    for field, label in ((INFECTION, 'Confirm no active infection'),
                         (MALIGNANCIES, 'Confirm no other active malignancies')):
        entry = descriptor[field]
        assert entry['kind'] == 'explicit-answer'
        assert entry['writable'] is False
        assert entry['answerable'] is True
        assert entry['endpoint'] == 'negative-answer'
        assert entry['actions'] == ['confirm_negative', 'withdraw']
        assert entry['action_labels']['confirm_negative'] == label


def test_confirm_no_active_infection_persists_across_recomputation(editor):
    record, _ = editor
    response = answer(editor, INFECTION, 'confirm_negative')
    assert response.status_code == 200, response.data
    assert response.data == {
        'field': INFECTION, 'value': True, 'confirmed': True,
        'conflicted': False, 'conflict_detail': None, 'source': None,
    }
    assert ExplicitNegativeAnswer.objects.filter(
        person=record.person, field=INFECTION, answer=True,
    ).exists()
    record.refresh_from_db()
    assert record.no_active_infection_status is True

    # A later contradicting source fact keeps both assertions and makes the
    # derived answer unknown (None), never True.
    record.active_infection_status = True
    _compute_derived_fields(record)
    assert record.no_active_infection_status is None
    assert record.active_infection_status is True
    assert ExplicitNegativeAnswer.objects.filter(
        person=record.person, field=INFECTION, answer=True,
    ).exists()


def test_withdraw_returns_to_the_source_value(editor):
    record, _ = editor
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    response = answer(editor, INFECTION, 'withdraw')
    assert response.status_code == 200, response.data
    assert response.data['conflicted'] is False
    assert response.data['conflict_detail'] is None
    record.refresh_from_db()
    assert record.no_active_infection_status is None
    assert not ExplicitNegativeAnswer.objects.exists()


def test_confirm_against_recorded_active_infection_is_conflicted(editor):
    """Older imported fact, newer attestation: both stay, derived is unknown."""
    record, _ = editor
    record.active_infection_status = True
    record.save(update_fields=['active_infection_status'])
    response = answer(editor, INFECTION, 'confirm_negative')
    assert response.status_code == 200, response.data
    assert response.data['field'] == INFECTION
    assert response.data['value'] is None
    assert response.data['confirmed'] is True
    assert response.data['conflicted'] is True
    assert 'active infection' in response.data['conflict_detail']
    assert response.data['source'] is True
    assert ExplicitNegativeAnswer.objects.filter(
        person=record.person, field=INFECTION, answer=True,
    ).exists()
    record.refresh_from_db()
    assert record.no_active_infection_status is None
    assert record.active_infection_status is True

    snap = snapshot(editor, INFECTION)
    assert snap.status_code == 200
    assert snap.data['value'] is None
    assert snap.data['confirmed'] is True
    assert snap.data['conflicted'] is True
    assert 'active infection' in snap.data['conflict_detail']


def test_confirm_against_more_than_one_active_malignancy_is_conflicted(editor):
    record, _ = editor
    record.active_malignancies = [{'name': 'primary'}, {'name': 'second'}]
    record.save(update_fields=['active_malignancies'])
    response = answer(editor, MALIGNANCIES, 'confirm_negative')
    assert response.status_code == 200, response.data
    assert response.data['value'] is None
    assert response.data['confirmed'] is True
    assert response.data['conflicted'] is True
    assert 'active malignancy' in response.data['conflict_detail']
    assert ExplicitNegativeAnswer.objects.filter(
        person=record.person, field=MALIGNANCIES, answer=True,
    ).exists()
    record.refresh_from_db()
    assert record.no_other_active_malignancies is None


def test_one_active_malignancy_is_consistent_with_no_other(editor):
    record, _ = editor
    record.active_malignancies = [{'name': 'primary'}]
    record.save(update_fields=['active_malignancies'])
    response = answer(editor, MALIGNANCIES, 'confirm_negative')
    assert response.status_code == 200, response.data
    assert response.data['conflicted'] is False
    assert response.data['conflict_detail'] is None
    record.refresh_from_db()
    assert record.no_other_active_malignancies is True


def test_stale_value_or_source_is_refused_without_writing(editor):
    record, _ = editor
    assert answer(editor, INFECTION, 'confirm_negative', expected_value=False).status_code == 409
    assert answer(editor, INFECTION, 'confirm_negative', expected_source=True).status_code == 409
    assert not ExplicitNegativeAnswer.objects.exists()


def test_snapshot_is_read_only(editor):
    record, _ = editor
    response = snapshot(editor, INFECTION)
    assert response.status_code == 200
    assert response.data == {
        'field': INFECTION, 'value': None, 'confirmed': False,
        'conflicted': False, 'conflict_detail': None, 'source': None,
    }
    assert not ExplicitNegativeAnswer.objects.exists()


def test_without_an_attestation_the_source_still_derives(editor):
    record, _ = editor
    record.active_infection_status = True
    _compute_derived_fields(record)
    assert record.no_active_infection_status is False
    record.active_malignancies = []
    _compute_derived_fields(record)
    assert record.no_other_active_malignancies is True


def test_attestation_then_imported_infection_conflicts_and_reconciles(editor):
    """Older attestation, newer imported fact: conflict is reflected in derivation."""
    record, _ = editor
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    fact = _infection_fact(record.person)

    refreshed = refresh_patient_record(record.person)
    assert refreshed.active_infection_status is True
    assert refreshed.no_active_infection_status is None
    assert ExplicitNegativeAnswer.objects.filter(
        person=record.person, field=INFECTION, answer=True,
    ).exists()
    snap = snapshot(editor, INFECTION)
    assert snap.data['value'] is None
    assert snap.data['confirmed'] is True
    assert snap.data['conflicted'] is True

    # Reconciliation: the imported fact is corrected/retracted and a refresh
    # makes the retained confirmation effective again.
    ConditionOccurrence.objects.filter(pk=fact.pk).update(
        condition_end_date=timezone.localdate() - timedelta(days=1))
    refreshed = refresh_patient_record(record.person)
    assert refreshed.active_infection_status is False
    assert refreshed.no_active_infection_status is True
    snap = snapshot(editor, INFECTION)
    assert snap.data['value'] is True
    assert snap.data['confirmed'] is True
    assert snap.data['conflicted'] is False
    assert snap.data['conflict_detail'] is None


def test_imported_infection_then_attestation_conflicts_and_withdraws(editor):
    """Older imported fact, newer attestation: conflict applies symmetrically."""
    record, _ = editor
    _infection_fact(record.person)
    refreshed = refresh_patient_record(record.person)
    assert refreshed.active_infection_status is True
    assert refreshed.no_active_infection_status is False

    response = answer(editor, INFECTION, 'confirm_negative')
    assert response.status_code == 200, response.data
    assert response.data['value'] is None
    assert response.data['conflicted'] is True
    assert answer(editor, INFECTION, 'withdraw').status_code == 200
    after = refresh_patient_record(record.person)
    assert after.active_infection_status is True
    assert after.no_active_infection_status is False
    assert not ExplicitNegativeAnswer.objects.exists()


def test_attestation_then_imported_malignancies_conflicts_and_reconciles(editor):
    record, _ = editor
    assert answer(editor, MALIGNANCIES, 'confirm_negative').status_code == 200
    first, second = _malignancy_concepts()
    facts = _malignancy_facts(record.person, first, second)

    refreshed = refresh_patient_record(record.person)
    assert len(refreshed.active_malignancies) == 2
    assert refreshed.no_other_active_malignancies is None
    snap = snapshot(editor, MALIGNANCIES)
    assert snap.data['value'] is None
    assert snap.data['confirmed'] is True
    assert snap.data['conflicted'] is True

    ConditionOccurrence.objects.filter(pk=facts[1].pk).update(
        condition_end_date=timezone.localdate() - timedelta(days=1))
    refreshed = refresh_patient_record(record.person)
    assert len(refreshed.active_malignancies) == 1
    assert refreshed.no_other_active_malignancies is True
    snap = snapshot(editor, MALIGNANCIES)
    assert snap.data['value'] is True
    assert snap.data['conflicted'] is False


def test_imported_malignancies_then_attestation_conflicts(editor):
    record, _ = editor
    first, second = _malignancy_concepts()
    _malignancy_facts(record.person, first, second)
    refreshed = refresh_patient_record(record.person)
    assert len(refreshed.active_malignancies) == 2
    assert refreshed.no_other_active_malignancies is False

    response = answer(editor, MALIGNANCIES, 'confirm_negative')
    assert response.status_code == 200, response.data
    assert response.data['value'] is None
    assert response.data['conflicted'] is True
    assert ExplicitNegativeAnswer.objects.filter(
        person=record.person, field=MALIGNANCIES, answer=True,
    ).exists()


def test_conflict_is_scoped_to_its_own_field(editor):
    record, _ = editor
    first, _second = _malignancy_concepts()
    ConditionOccurrenceFactory(
        person=record.person,
        condition_concept=first,
        condition_start_date=timezone.localdate() - timedelta(days=1),
    )
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    assert answer(editor, MALIGNANCIES, 'confirm_negative').status_code == 200
    _infection_fact(record.person)

    refreshed = refresh_patient_record(record.person)
    assert refreshed.active_infection_status is True
    assert refreshed.no_active_infection_status is None
    assert refreshed.no_other_active_malignancies is True
    assert snapshot(editor, INFECTION).data['conflicted'] is True
    assert snapshot(editor, MALIGNANCIES).data['conflicted'] is False


def test_audit_reports_a_later_contradiction(editor):
    record, _ = editor
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    record.active_infection_status = True
    record.save(update_fields=['active_infection_status'])
    _compute_derived_fields(record)
    out = StringIO()
    call_command('audit_explicit_negative_answers', stdout=out)
    output = out.getvalue()
    assert 'active infection is recorded' in output
    assert f'person={record.person_id}' in output
    assert record.no_active_infection_status is None


def test_patient_can_answer_own_record_but_not_someone_elses(editor):
    record, client = editor
    patient = Identity.objects.create_user(email='negative-patient@example.test')
    PatientUser.objects.create(identity=patient, person=record.person)
    client.force_authenticate(patient)
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    other = PatientRecordFactory()
    response = client.post(
        f'/api/v1/patient-records/{other.person_id}/negative-answer/',
        {'field': INFECTION, 'action': 'confirm_negative',
         'expected_value': None, 'expected_source': None}, format='json')
    assert response.status_code in (403, 404)


def test_analyst_cannot_confirm(editor):
    # Analysts have no patient access at all since #2417, so the record is not
    # even acknowledged: 404, not 403.
    record, client = editor
    analyst = Identity.objects.create_user(email='negative-analyst@example.test')
    GroupAccess.objects.create(identity=analyst, org=record.organization, role='analyst')
    client.force_authenticate(analyst)
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 404
    assert not ExplicitNegativeAnswer.objects.exists()


def test_unknown_field_is_refused(editor):
    record, client = editor
    response = client.post(
        f'/api/v1/patient-records/{record.person_id}/negative-answer/',
        {'field': 'no_such_answer', 'action': 'confirm_negative'}, format='json')
    assert response.status_code == 400


def test_shipped_formulas_are_inactive():
    import pathlib
    fixture = pathlib.Path(__file__).resolve().parents[1] / 'omop_core/data/field_curation_v1.json'
    data = json.loads(fixture.read_text())
    shipped = {row['field_name']: row['is_active'] for row in data['formulas']}
    assert shipped[INFECTION] is False
    assert shipped[MALIGNANCIES] is False


def test_malformed_post_is_a_400_not_a_500(editor):
    record, client = editor
    url = f'/api/v1/patient-records/{record.person_id}/negative-answer/'
    for body in ({'field': [], 'action': 'confirm_negative'}, []):
        response = client.post(url, body, format='json')
        assert response.status_code == 400, (body, response.status_code)
    assert not ExplicitNegativeAnswer.objects.exists()


def test_full_recompute_preserves_the_attestation(editor):
    record, _ = editor
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    record.active_infection_status = True
    record.save(update_fields=['active_infection_status'])
    record = recompute_patient_record_fields(record)
    assert record.no_active_infection_status is None
    assert ExplicitNegativeAnswer.objects.filter(
        person=record.person, field=INFECTION, answer=True,
    ).exists()

    record.active_infection_status = False
    record = recompute_patient_record_fields(record)
    assert record.no_active_infection_status is True


def test_an_explicit_answer_formula_cannot_be_active():
    row = FieldFormula.objects.create(
        field_name=INFECTION, formula='@not(active_infection_status)', is_active=False,
    )
    row.is_active = True
    with pytest.raises(IntegrityError):
        row.save()


def test_formula_api_refuses_an_explicit_answer_field():
    from patient_portal.api.serializers import FieldFormulaSerializer
    serializer = FieldFormulaSerializer(data={
        'field_name': INFECTION,
        'formula': '@not(active_infection_status)',
        'is_active': False,
    })
    assert not serializer.is_valid()


def test_audit_classifies_every_confirmation_in_one_query():
    """The audit fetched the PatientRecord once per attestation (#2489)."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    def run():
        out = StringIO()
        with CaptureQueriesContext(connection) as queries:
            call_command('audit_explicit_negative_answers', stdout=out)
        return len(queries.captured_queries), out.getvalue()

    infected = PatientRecordFactory(active_infection_status=True)
    ExplicitNegativeAnswer.objects.create(
        person=infected.person, field=INFECTION, confirmed_at=timezone.now())
    baseline, _ = run()

    two_cancers = PatientRecordFactory(active_malignancies=['a', 'b'])
    clean = PatientRecordFactory(active_infection_status=False)
    for record, field in ((two_cancers, MALIGNANCIES), (clean, INFECTION)):
        ExplicitNegativeAnswer.objects.create(
            person=record.person, field=field, confirmed_at=timezone.now())
    count, output = run()

    assert count == baseline
    assert f'person={infected.person_id} {INFECTION}: active infection is recorded' in output
    assert (f'person={two_cancers.person_id} {MALIGNANCIES}: '
            'more than one active malignancy is recorded') in output
    assert f'person={clean.person_id}' not in output
    assert '2 conflict(s) out of 3' in output


def test_formula_derived_source_conflict_keeps_negative_unknown(editor):
    record, _ = editor
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    FieldFormula.objects.create(
        field_name='active_infection_status', formula='1', is_active=True,
    )
    record = PatientRecord.objects.get(pk=record.pk)
    _compute_derived_fields(record)
    assert bool(record.active_infection_status) is True
    assert record.no_active_infection_status is None


def test_recompute_formula_field_keeps_attested_negative_conflicted(editor):
    from omop_core.services.patient_record_service import recompute_formula_field

    record, _ = editor
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    formula = FieldFormula.objects.create(
        field_name='active_infection_status', formula='1', is_active=False,
    )
    formula.is_active = True
    formula.save(update_fields=['is_active'])
    recompute_formula_field(formula)
    record.refresh_from_db()
    assert record.active_infection_status is True
    assert record.no_active_infection_status is None


def test_recompute_changed_source_is_conflict_aware(editor):
    record, _ = editor
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    record = PatientRecord.objects.get(pk=record.pk)
    record.active_infection_status = True
    record = recompute_patient_record_fields(
        record, changed_fields={'active_infection_status'})
    assert record.no_active_infection_status is None
    record.active_infection_status = False
    record = recompute_patient_record_fields(
        record, changed_fields={'active_infection_status'})
    assert record.no_active_infection_status is True


def test_invalid_active_malignancies_formula_does_not_break_recompute(editor):
    record, _ = editor
    record.active_malignancies = ['primary']
    record.save(update_fields=['active_malignancies'])
    assert answer(editor, MALIGNANCIES, 'confirm_negative').status_code == 200
    FieldFormula.objects.create(
        field_name='active_malignancies', formula='1', is_active=True,
    )
    record = PatientRecord.objects.get(pk=record.pk)
    _compute_derived_fields(record)
    assert record.active_malignancies == ['primary']
    assert record.no_other_active_malignancies is True


def test_malformed_stored_malignancies_stay_conflicted(editor):
    record, _ = editor
    record.active_malignancies = 'two, malignancies'
    record.save(update_fields=['active_malignancies'])
    response = answer(editor, MALIGNANCIES, 'confirm_negative')
    assert response.status_code == 200, response.data
    assert response.data['value'] is None
    assert response.data['conflicted'] is True
    record = PatientRecord.objects.get(pk=record.pk)
    _compute_derived_fields(record)
    assert record.no_other_active_malignancies is None
    record.active_malignancies = 'two, malignancies'
    record.save(update_fields=['active_malignancies'])
    response = answer(editor, MALIGNANCIES, 'withdraw')
    assert response.status_code == 200, response.data
    assert response.data['value'] is None
    record = PatientRecord.objects.get(pk=record.pk)
    _compute_derived_fields(record)
    assert record.no_other_active_malignancies is None


def test_repeated_confirmation_keeps_original_provenance(editor):
    record, _ = editor
    original_time = timezone.now() - timedelta(days=5)
    ExplicitNegativeAnswer.objects.create(
        person=record.person, field=INFECTION, answer=True,
        confirmed_at=original_time, source='patient-explicit',
    )
    record.no_active_infection_status = True
    record.save(update_fields=['no_active_infection_status'])
    response = answer(editor, INFECTION, 'confirm_negative')
    assert response.status_code == 200, response.data
    assert response.data['value'] is True
    row = ExplicitNegativeAnswer.objects.get(person=record.person, field=INFECTION)
    assert row.source == 'patient-explicit'
    assert row.confirmed_at == original_time


def test_snapshot_and_withdraw_agree_on_a_legacy_stale_conflict(editor):
    """A pre-migration conflicting row may store True while its snapshot is None."""
    record, client = editor
    record.active_infection_status = True
    record.no_active_infection_status = True
    record.save(update_fields=['active_infection_status', 'no_active_infection_status'])
    ExplicitNegativeAnswer.objects.create(
        person=record.person, field=INFECTION, confirmed_at=timezone.now())
    snap = snapshot(editor, INFECTION)
    assert snap.data['value'] is None
    assert snap.data['conflicted'] is True
    response = client.post(
        f'/api/v1/patient-records/{record.person_id}/negative-answer/',
        {'field': INFECTION, 'action': 'withdraw',
         'expected_value': snap.data['value'], 'expected_source': snap.data['source']},
        format='json')
    assert response.status_code == 200, response.data
    assert response.data['value'] is False
    assert response.data['confirmed'] is False
    assert response.data['conflicted'] is False
    record.refresh_from_db()
    assert record.no_active_infection_status is False


def test_migration_clears_only_conflicted_negative_columns():
    """0420 leaves attestations and facts intact and nulls only derived conflicts."""
    from tests.migration_utils import run_data_migration

    infected = PatientRecordFactory(
        active_infection_status=True, no_active_infection_status=True)
    ExplicitNegativeAnswer.objects.create(
        person=infected.person, field=INFECTION, confirmed_at=timezone.now())
    two_cancers = PatientRecordFactory(
        active_malignancies=['a', 'b'], no_other_active_malignancies=True)
    ExplicitNegativeAnswer.objects.create(
        person=two_cancers.person, field=MALIGNANCIES, confirmed_at=timezone.now())
    malformed = PatientRecordFactory(
        active_malignancies=1, no_other_active_malignancies=True)
    ExplicitNegativeAnswer.objects.create(
        person=malformed.person, field=MALIGNANCIES, confirmed_at=timezone.now())
    consistent = PatientRecordFactory(
        active_infection_status=False, no_active_infection_status=True)
    ExplicitNegativeAnswer.objects.create(
        person=consistent.person, field=INFECTION, confirmed_at=timezone.now())
    unconfirmed = PatientRecordFactory(
        active_infection_status=True, no_active_infection_status=True)

    run_data_migration(
        '0420_explicit_negative_answer_conflicts_2493',
        'clear_conflicted_negative_answers',
    )

    infected.refresh_from_db()
    two_cancers.refresh_from_db()
    malformed.refresh_from_db()
    consistent.refresh_from_db()
    unconfirmed.refresh_from_db()
    assert infected.active_infection_status is True
    assert infected.no_active_infection_status is None
    assert two_cancers.active_malignancies == ['a', 'b']
    assert two_cancers.no_other_active_malignancies is None
    assert malformed.active_malignancies == 1
    assert malformed.no_other_active_malignancies is None
    assert consistent.no_active_infection_status is True
    assert unconfirmed.no_active_infection_status is True
    assert ExplicitNegativeAnswer.objects.filter(person=infected.person).exists()
    assert ExplicitNegativeAnswer.objects.filter(person=two_cancers.person).exists()


def test_the_revision_names_the_user_who_answered(editor):
    """The endpoint hands ``write_answer`` a writer that takes the request (#2870 history)."""
    from omop_core.models import RecordRevision

    record, client = editor
    user = Identity.objects.get(email='negative-answer@example.test')
    assert answer(editor, INFECTION, 'confirm_negative').status_code == 200
    revisions = RecordRevision.objects.filter(patient_record=record, field=INFECTION)
    assert revisions.exists()
    assert set(revisions.values_list('changed_by', flat=True)) == {str(user.pk)}
