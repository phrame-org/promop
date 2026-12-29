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
    FieldConceptMapping.objects.create(field_name=field, read_only=True, status='approved')
    after = build_writable_field_descriptor()
    assert after[field]['writable'] is False and after[field]['read_only'] is True


def test_read_only_defaults_off():
    assert FieldConceptMapping().read_only is False


def test_a_built_in_field_set_read_only_refuses_an_edit(record, staff):
    field = 'ecog_performance_status'
    assert build_writable_field_descriptor()[field]['writable'] is True
    FieldConceptMapping.objects.create(field_name=field, read_only=True, status='approved')
    response = staff.patch(f'/api/patient-info/{record.person_id}/', {field: 1}, format='json')
    assert response.status_code == 200
    assert getattr(stored(record), field) != 1


def test_a_rejected_mapping_does_not_lock_the_field(db, staff, record):
    field = 'ecog_performance_status'
    FieldConceptMapping.objects.create(field_name=field, read_only=True, status='rejected')
    assert build_writable_field_descriptor()[field]['writable'] is True
    response = staff.patch(f'/api/patient-info/{record.person_id}/', {field: 1}, format='json')
    assert response.status_code == 200
    assert getattr(stored(record), field) == 1


def test_a_questionnaire_style_write_is_not_dropped(db, record):
    from patient_portal.api.views import apply_patient_record_patch
    field = 'ecog_performance_status'
    FieldConceptMapping.objects.create(field_name=field, read_only=True, status='approved')
    actor = Identity.objects.create_user(email='survey@example.org', is_staff=True)
    apply_patient_record_patch(record.person, record, {field: 2}, actor=actor)
    assert getattr(stored(record), field) == 2


# A lab result is stored as a reported value, its unit and a canonical value; a
# lock on any of them covers the result, whichever column an edit names.
PAIRS = [
    ('hemoglobin_g_dl', 'hemoglobin_level', 'hemoglobin_level_units', 9.1, 'G/DL'),
    ('serum_creatinine_mg_dl', 'serum_creatinine_level', 'serum_creatinine_level_units', 1.9, 'MG/DL'),
    ('albumin_g_dl', 'albumin_level', 'albumin_level_units', 3.1, 'G/DL'),
    ('platelet_count_thousand_per_ul', 'platelet_count', 'platelet_count_units', 111000, 'CELLS/UL'),
]


@pytest.mark.parametrize('canonical,source,unit,value,unit_code', PAIRS)
@pytest.mark.parametrize('locked', ['canonical', 'source'])
def test_a_locked_lab_result_takes_no_edit_through_its_other_columns(
        record, staff, canonical, source, unit, value, unit_code, locked):
    FieldConceptMapping.objects.update_or_create(
        field_name=canonical if locked == 'canonical' else source,
        defaults={'read_only': True, 'status': 'approved'})
    url = f'/api/patient-info/{record.person_id}/'

    for edit in ({source: value, unit: unit_code}, {canonical: 5}):
        assert staff.patch(url, edit, format='json').status_code == 200
        saved = stored(record)
        assert getattr(saved, source) is None and getattr(saved, canonical) is None

    offered = staff.get(WRITABLE, {'person_id': record.person_id}).data
    for name in (canonical, source):
        assert offered[name]['writable'] is False and offered[name]['read_only'] is True


@pytest.mark.parametrize('canonical,source,unit,value,unit_code', PAIRS)
def test_the_shared_form_refuses_a_locked_lab_result(
        record, canonical, source, unit, value, unit_code):
    from omop_core.services.patient_form import apply_patient_form_patch
    FieldConceptMapping.objects.update_or_create(
        field_name=canonical, defaults={'read_only': True, 'status': 'approved'})

    saved, result = apply_patient_form_patch(record.person, {source: value, unit: unit_code})
    assert source in result.rejected
    assert getattr(saved, source) is None and getattr(saved, canonical) is None

    saved, result = apply_patient_form_patch(record.person, {canonical: 5})
    assert canonical in result.rejected
    assert getattr(saved, canonical) is None


def test_every_canonical_lab_value_knows_its_source_pair():
    from omop_core.services.source_pair_dates import with_paired_fields
    for field, entry in build_writable_field_descriptor().items():
        if entry.get('normalised_read_model'):
            assert set(entry['inputs']) <= with_paired_fields([field]), field
