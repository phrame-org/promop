"""The bulk FHIR importer: race is validated before the wipe, local codes are kept."""
import json
from datetime import date
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.db import connection

from omop_core.models import Observation, Person
from omop_core.services.local_code_system import LOCAL_CODE_SYSTEM
from omop_core.services.mappings import HK_OBSERVATION_SYSTEM
from patient_portal.models import Identity
from tests.factories import OrganizationFactory, PatientRecordFactory

pytestmark = pytest.mark.django_db


def test_overlong_race_is_refused_before_wipe_existing(tmp_path):
    org = OrganizationFactory(slug='wipe-guard')
    record = PatientRecordFactory(organization=org)
    bundle = {
        'resourceType': 'Bundle',
        'entry': [{
            'resource': {
                'resourceType': 'Patient',
                'extension': [{
                    'url': 'https://healthkey.ai/fhir/StructureDefinition/race',
                    'valueString': 'A' * 256,
                }],
            },
        }],
    }
    path = tmp_path / 'bundle.json'
    path.write_text(json.dumps(bundle))

    with pytest.raises(CommandError, match='at most 255 characters'):
        call_command(
            'bulk_import_fhir_bundle',
            file=str(path),
            org_slug='wipe-guard',
            wipe_existing=True,
            stdout=StringIO(),
            stderr=StringIO(),
        )

    assert Person.objects.filter(pk=record.person_id).exists()


@pytest.mark.parametrize('system', [HK_OBSERVATION_SYSTEM, LOCAL_CODE_SYSTEM])
def test_a_local_code_is_kept_under_either_of_its_urls(tmp_path, monkeypatch, system):
    # The command reconnects between batches, which would end the test's transaction.
    monkeypatch.setattr(connection, 'close', lambda: None)
    Identity.objects.create_user(email='importer@example.test', is_staff=True)
    bundle = {
        'resourceType': 'Bundle',
        'entry': [
            {'fullUrl': 'urn:uuid:p1', 'resource': {
                'resourceType': 'Patient', 'id': 'p1', 'gender': 'female',
                'birthDate': '1960-01-01', 'name': [{'family': 'Local', 'given': ['Code']}]}},
            {'resource': {
                'resourceType': 'Observation', 'id': 'o1', 'status': 'final',
                'subject': {'reference': 'Patient/p1'}, 'effectiveDateTime': '2026-01-01',
                'code': {'coding': [{'system': system, 'code': 'hko:number-of-bone-lesions'}],
                         'text': 'Number of bone lesions'},
                'valueString': '1'}},
        ],
    }
    path = tmp_path / 'bundle.json'
    path.write_text(json.dumps(bundle))

    call_command('bulk_import_fhir_bundle', file=str(path), org_slug='local-codes',
                 skip_refresh=True, stdout=StringIO(), stderr=StringIO())

    assert Observation.objects.get().observation_source_value == 'hko:number-of-bone-lesions'


def test_the_generated_myeloma_burden_observations_have_distinct_ids():
    from collections import defaultdict
    from omop_core.management.commands._mm_generator import Command

    patient = defaultdict(lambda: 1, id='p1', bone_lesions=True, bone_lesions_count='2',
                          meets_crab=True, disease_type='IgG')
    ids = [obs['id'] for obs in Command()._disease_burden_obs(patient, date(2026, 1, 1))]
    assert len(ids) == len(set(ids))
