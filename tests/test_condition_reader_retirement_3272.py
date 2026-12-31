"""Non-code ConditionOccurrence readers exclude retired/erroneous rows (#3272)."""
from datetime import date
from unittest.mock import patch

import pytest
from django.http import HttpResponse
from django.test import RequestFactory

from omop_core.models import PatientRecord
from omop_core.services.patient_list_context import annotate_context
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.provenance_service import get_field_provenance
from omop_core.services.sample_patient_disease_status import (
    SAMPLE_DISEASE_STATUSES, ensure_sample_patient_disease_status,
)
from omop_core.signals import suppress_patient_record_refresh
from patient_portal import views as portal_views
from patient_portal.models import Identity, PatientUser
from tests.factories import (
    ConceptFactory, ConditionOccurrenceFactory, MeasurementFactory,
    PatientRecordFactory,
)

pytestmark = pytest.mark.django_db


def _condition(person, name, *, on='2024-01-01', erroneous=False, **extra):
    return ConditionOccurrenceFactory(
        person=person,
        condition_concept=ConceptFactory(concept_name=name),
        condition_source_value=name,
        condition_start_date=on,
        is_erroneous=erroneous,
        **extra,
    )


def test_legacy_portal_dashboard_and_health_records_exclude_erroneous_conditions():
    record = PatientRecordFactory()
    identity = Identity.objects.create_user(email='portal-reader@example.test')
    PatientUser.objects.create(identity=identity, person=record.person)
    with suppress_patient_record_refresh():
        active = _condition(record.person, 'Hypertension')
        _condition(record.person, 'Retired diagnosis', erroneous=True)
    request = RequestFactory().get('/portal/')
    request.user = identity

    with patch('patient_portal.views.render', return_value=HttpResponse()) as render:
        portal_views.dashboard(request)
    dashboard_context = render.call_args[0][2]
    assert [row.pk for row in dashboard_context['conditions']] == [active.pk]

    with patch('patient_portal.views.render', return_value=HttpResponse()) as render:
        portal_views.health_records(request)
    records_context = render.call_args[0][2]
    assert [row.pk for row in records_context['conditions']] == [active.pk]


def test_provenance_condition_lookup_excludes_erroneous_rows():
    record = PatientRecordFactory()
    with suppress_patient_record_refresh():
        active = _condition(record.person, 'Breast cancer', on='2020-01-01')
        _condition(
            record.person, 'Retired breast cancer', on='2025-01-01',
            erroneous=True)
    # A row is marked selected only when the stored value came from it.
    refresh_patient_record(record.person)

    provenance = get_field_provenance(record.person, 'disease')

    assert [row['id'] for row in provenance['source_rows']] == [active.pk]
    assert provenance['source_rows'][0]['selected'] is True


def test_sample_disease_status_ignores_erroneous_condition_status():
    record = PatientRecordFactory(condition_clinical_status=None)
    with suppress_patient_record_refresh():
        _condition(
            record.person, 'Retired diagnosis', on=date.today().isoformat(),
            erroneous=True, condition_status_source_value='remission')

    status, source = ensure_sample_patient_disease_status(record)

    assert source == 'synthetic fallback'
    assert status in SAMPLE_DISEASE_STATUSES


def test_clinical_fallbacks_ignore_erroneous_rows_for_list_and_source_codes():
    from rest_framework.test import APIClient

    record = PatientRecordFactory()
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=record.person, measurement_source_value='active-code')
        _condition(
            record.person, 'retired-code', erroneous=True)

    row = annotate_context(PatientRecord.objects.filter(pk=record.pk)).get()
    assert row.unmapped_source_code_count == 1

    api = APIClient()
    api.force_authenticate(Identity.objects.create_user(
        email='source-codes-reader@example.test', is_staff=True))
    response = api.get(
        f'/api/v1/patient-records/{record.person_id}/source-codes/')
    assert response.status_code == 200, response.data
    assert {entry['source_value'] for entry in response.data['source_codes']} == {
        'active-code'}
