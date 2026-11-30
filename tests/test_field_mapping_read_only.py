"""A mapped field is editable by default; a curator can set it read-only."""
import pytest
from rest_framework.test import APIClient

from omop_core.models import FieldConceptMapping
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal.models import Identity
from tests.test_custom_field_values import (  # noqa: F401  (fixtures)
    WRITABLE, created_field, patch, record, staff, stored,
)

pytestmark = pytest.mark.django_db


def test_a_created_field_is_editable_unless_set_read_only(record, staff):
    created_field('free_note')
    created_field('locked_note')
    FieldConceptMapping.objects.filter(field_name='locked_note').update(read_only=True)
    data = staff.get(WRITABLE, {'person_id': record.person_id}).data
    assert data['free_note']['writable'] is True
    assert data['locked_note']['writable'] is False
    assert data['locked_note']['read_only'] is True


def test_a_read_only_created_field_takes_no_value(record, staff):
    created_field('locked_note')
    FieldConceptMapping.objects.filter(field_name='locked_note').update(read_only=True)
    response = staff.patch(f'/api/patient-info/{record.person_id}/',
                           {'custom_fields': {'locked_note': 'x'}}, format='json')
    # Ignored, as a value for a computed or unapproved created field is.
    assert response.status_code == 200, response.data
    assert (stored(record).custom_fields or {}).get('locked_note') is None


def test_a_built_in_field_set_read_only_is_not_writable():
    before = build_writable_field_descriptor()
    field = next(f for f, e in sorted(before.items()) if e.get('writable') and not e.get('custom'))
    FieldConceptMapping.objects.create(field_name=field, read_only=True, status='proposed')
    after = build_writable_field_descriptor()
    assert after[field]['writable'] is False and after[field]['read_only'] is True


def test_read_only_defaults_off():
    assert FieldConceptMapping().read_only is False


def test_a_built_in_field_set_read_only_refuses_an_edit(record, staff):
    field = 'ecog_performance_status'
    assert build_writable_field_descriptor()[field]['writable'] is True
    FieldConceptMapping.objects.create(field_name=field, read_only=True, status='proposed')
    response = staff.patch(f'/api/patient-info/{record.person_id}/', {field: 1}, format='json')
    assert response.status_code == 200
    assert getattr(stored(record), field) != 1
