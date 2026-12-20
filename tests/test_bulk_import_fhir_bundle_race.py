"""The bulk FHIR importer validates race before its destructive wipe."""
import json
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from omop_core.models import Person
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
