"""A mapped field is editable by default; a curator can set it read-only."""
import pytest
from rest_framework.test import APIClient

from omop_core.models import FieldConceptMapping
from omop_core.services.source_pair_dates import (
    SOURCE_PAIR_FIELDS, UNIT_FIELD_DEFAULTS, with_paired_fields,
)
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


# A lab result is stored as a reported value, its unit and (but for direct
# bilirubin) a canonical value; a lock on any of them covers the result.
LOCKS = [(source, locked) for source in sorted(SOURCE_PAIR_FIELDS)
         for locked in sorted(with_paired_fields([source]))]


def _lock(field):
    FieldConceptMapping.objects.update_or_create(
        field_name=field, defaults={'read_only': True, 'status': 'approved'})


def _edits(source):
    """One edit through the reported value, one through the canonical value."""
    canonical = with_paired_fields([source]) - SOURCE_PAIR_FIELDS[source]
    units = SOURCE_PAIR_FIELDS[source] - {source}
    return [{source: 2, **{unit: UNIT_FIELD_DEFAULTS[unit] for unit in units}},
            *({name: 2} for name in canonical)]


@pytest.mark.parametrize('source,locked', LOCKS)
def test_a_locked_lab_result_takes_no_edit_through_any_of_its_columns(record, staff, source, locked):
    _lock(locked)
    group = with_paired_fields([source])
    before = {name: getattr(stored(record), name) for name in group}

    for edit in _edits(source):
        response = staff.patch(f'/api/patient-info/{record.person_id}/', edit, format='json')
        assert response.status_code == 200, response.data
        assert {name: getattr(stored(record), name) for name in group} == before

    offered = staff.get(WRITABLE, {'person_id': record.person_id}).data
    assert [name for name in group if offered[name]['writable']] == []


@pytest.mark.parametrize('source,locked', LOCKS)
def test_the_shared_form_refuses_a_locked_lab_result(record, source, locked):
    from omop_core.services.patient_form import apply_patient_form_patch
    _lock(locked)
    group = with_paired_fields([source])
    before = {name: getattr(stored(record), name) for name in group}

    for edit in _edits(source):
        saved, result = apply_patient_form_patch(record.person, dict(edit))
        assert set(edit) <= set(result.rejected)
        assert {name: getattr(saved, name) for name in group} == before


# One column under two API names; a lock on either name closes both.
REFRACTORY = ('treatment_refractory_status', 'refractory_status')


@pytest.mark.parametrize('locked', REFRACTORY)
@pytest.mark.parametrize('edited', REFRACTORY)
def test_a_locked_column_takes_no_edit_through_its_other_name(record, staff, locked, edited):
    from omop_core.models import Observation
    from omop_core.services.patient_form import apply_patient_form_patch
    _lock(locked)
    offered = staff.get(WRITABLE, {'person_id': record.person_id}).data
    assert [name for name in REFRACTORY if offered[name]['writable']] == []

    edit = {edited: 'Primary Refractory'}
    response = staff.patch(f'/api/patient-info/{record.person_id}/', edit, format='json')
    assert response.status_code == 200, response.data
    _, result = apply_patient_form_patch(record.person, dict(edit))

    assert edited in result.rejected
    assert stored(record).treatment_refractory_status != 'Primary Refractory'
    assert not Observation.objects.filter(person=record.person).exists()


def test_every_editable_second_name_is_locked_with_its_column():
    from omop_core.services.provisional_record import read_only_fields
    aliases = {name: entry['canonical'] for name, entry in build_writable_field_descriptor().items()
               if entry.get('writable') and entry.get('canonical')}
    assert aliases
    for alias, column in aliases.items():
        FieldConceptMapping.objects.all().delete()
        _lock(column)
        assert alias in read_only_fields(), alias


def test_every_canonical_lab_value_knows_its_source_pair():
    for field, entry in build_writable_field_descriptor().items():
        if entry.get('normalised_read_model'):
            assert set(entry['inputs']) <= with_paired_fields([field]), field
