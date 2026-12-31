"""Mapped list-valued SCT fields round-trip through OMOP projection and refresh.

``FieldConceptMapping.multiple`` stores several answers comma-joined in one
string fact, and the SCT reader splits that text on commas. A list answer
passed through ``str()`` was stored as its Python repr, which the reader then
split into malformed labels; after the projection cleared the pending marker,
the next refresh overwrote the record with those labels.
"""
import pytest

from django.core.exceptions import ValidationError

from omop_core.models import FieldConceptMapping, Observation
from omop_core.services.omop_projection import CLEAR_VALUE, projection_for_descriptor
from omop_core.services.patient_form import apply_patient_form_patch
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.write_descriptor import build_writable_field_descriptor
from tests.factories import PatientRecordFactory, PersonFactory

pytestmark = pytest.mark.django_db


def _approve_sct_mapping(field_name, source_value, vocabulary):
    return FieldConceptMapping.objects.create(
        field_name=field_name,
        concept_id=32817,
        vocabulary_id='',
        concept_code='',
        omop_table='observation',
        source_value=source_value,
        value_kind='string',
        type_concept_id=32817,
        value_vocabulary=vocabulary,
        multiple=True,
        status='approved',
    )


def test_the_sct_list_projection_carries_multiple():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')

    entry = build_writable_field_descriptor()['stem_cell_transplant_history']

    assert entry['multiple'] is True
    assert entry['projection']['multiple'] is True
    assert projection_for_descriptor(entry)['multiple'] is True


@pytest.mark.parametrize('labels', [
    ['autologous SCT'],
    ['autologous SCT', 'tandem SCT'],
    ['allogeneic SCT', 'tandem SCT'],
])
def test_mapped_sct_history_list_round_trips_through_refresh(labels):
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(person=person)

    record, result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': labels})

    assert 'stem_cell_transplant_history' in result.applied
    fact = Observation.objects.get(
        person=person, observation_source_value='mm-sct-history')
    assert fact.value_as_string == ', '.join(labels)
    assert fact.value_as_string != str(labels)
    record.refresh_from_db()
    assert record.stem_cell_transplant_history == labels
    assert 'stem_cell_transplant_history' not in (record.user_edited_fields or [])

    refreshed = refresh_patient_record(person)
    assert refreshed.stem_cell_transplant_history == labels
    assert 'stem_cell_transplant_history' not in (refreshed.user_edited_fields or [])


def test_mapped_sct_eligibility_list_round_trips_through_refresh():
    _approve_sct_mapping('sct_eligibility', 'mm-sct-eligibility', 'SctEligibility')
    labels = ['eligible for autologous SCT', 'ineligible for allogeneic SCT']
    assert len(str(labels)) > 60
    assert len(', '.join(labels)) <= 60
    person = PersonFactory()
    PatientRecordFactory(person=person)

    _record, result = apply_patient_form_patch(
        person, {'sct_eligibility': labels})

    assert 'sct_eligibility' in result.applied
    fact = Observation.objects.get(
        person=person, observation_source_value='mm-sct-eligibility')
    assert fact.value_as_string == ', '.join(labels)
    assert refresh_patient_record(person).sct_eligibility == labels


def test_shared_form_normalises_duplicate_and_padded_sct_labels():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(person=person)

    record, result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': [
            ' autologous SCT ', 'autologous SCT', 'tandem SCT',
        ]})

    assert 'stem_cell_transplant_history' in result.applied
    assert record.stem_cell_transplant_history == ['autologous SCT', 'tandem SCT']
    fact = Observation.objects.get(
        person=person, observation_source_value='mm-sct-history')
    assert fact.value_as_string == 'autologous SCT, tandem SCT'
    assert refresh_patient_record(person).stem_cell_transplant_history == [
        'autologous SCT', 'tandem SCT']


def test_shared_form_accepts_a_comma_string_for_the_sct_list():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(person=person)

    record, _result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': 'autologous SCT, tandem SCT'})

    assert record.stem_cell_transplant_history == ['autologous SCT', 'tandem SCT']
    assert refresh_patient_record(person).stem_cell_transplant_history == [
        'autologous SCT', 'tandem SCT']


@pytest.mark.parametrize('transplant_type', ['autologous', 'allogeneic'])
def test_shared_form_rejects_contradictory_sct_eligibility(transplant_type):
    _approve_sct_mapping('sct_eligibility', 'mm-sct-eligibility', 'SctEligibility')
    labels = [
        f'eligible for {transplant_type} SCT',
        f'ineligible for {transplant_type} SCT',
    ]
    person = PersonFactory()
    record = PatientRecordFactory(person=person)

    with pytest.raises(ValidationError, match='cannot be both eligible and ineligible'):
        apply_patient_form_patch(person, {'sct_eligibility': labels})

    record.refresh_from_db()
    assert not record.sct_eligibility
    assert not Observation.objects.filter(
        person=person, observation_source_value='mm-sct-eligibility').exists()


def test_shared_form_rejects_an_unknown_sct_label():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(person=person)

    with pytest.raises(ValidationError, match='unrecognized answers'):
        apply_patient_form_patch(
            person, {'stem_cell_transplant_history': ['not a transplant']})

    assert not Observation.objects.filter(
        person=person, observation_source_value='mm-sct-history').exists()


def test_shared_form_preserves_the_explicit_no_transplant_answer():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(person=person)

    record, _result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': ['None']})

    assert record.stem_cell_transplant_history == ['None']
    fact = Observation.objects.get(
        person=person, observation_source_value='mm-sct-history')
    assert fact.value_as_string == 'None'
    assert refresh_patient_record(person).stem_cell_transplant_history == ['None']


def test_shared_form_rejects_duplicate_or_mixed_none_sct_labels():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(person=person)

    for labels in (['None', 'None'], ['None', 'tandem SCT']):
        with pytest.raises(ValidationError, match='None cannot be combined'):
            apply_patient_form_patch(
                person, {'stem_cell_transplant_history': labels})

    assert not Observation.objects.filter(
        person=person, observation_source_value='mm-sct-history').exists()


def test_unchanged_empty_sct_echo_writes_no_fact():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    record = PatientRecordFactory(person=person, stem_cell_transplant_history=[])

    _record, result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': []})

    assert 'stem_cell_transplant_history' in result.applied
    record.refresh_from_db()
    assert record.stem_cell_transplant_history == []
    assert not record.user_edited_fields
    assert not Observation.objects.filter(
        person=person, observation_source_value='mm-sct-history').exists()


def test_clearing_a_nonempty_sct_list_writes_the_clear_tombstone():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(person=person)
    apply_patient_form_patch(
        person, {'stem_cell_transplant_history': ['autologous SCT', 'tandem SCT']})

    record, _result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': []})

    fact = Observation.objects.get(
        person=person, observation_source_value='mm-sct-history')
    assert fact.value_source_value == CLEAR_VALUE
    assert fact.value_as_string is None
    assert refresh_patient_record(person).stem_cell_transplant_history == []


def test_shared_form_keeps_a_stored_legacy_sct_label_when_adding_one():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(
        person=person, stem_cell_transplant_history=['legacy SCT'])

    record, _result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': ['legacy SCT', 'tandem SCT']})

    assert record.stem_cell_transplant_history == ['legacy SCT', 'tandem SCT']
    fact = Observation.objects.get(
        person=person, observation_source_value='mm-sct-history')
    assert fact.value_as_string == 'legacy SCT, tandem SCT'


def test_shared_form_follows_the_mapping_value_vocabulary_for_sct_labels():
    from omop_core.models import HistologicType

    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    FieldConceptMapping.objects.filter(
        field_name='stem_cell_transplant_history').update(
            value_vocabulary='HistologicType')
    HistologicType.objects.create(code='custom-sct', title='custom SCT label')
    person = PersonFactory()
    PatientRecordFactory(person=person)

    record, _result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': ['custom SCT label']})

    assert record.stem_cell_transplant_history == ['custom SCT label']
    fact = Observation.objects.get(
        person=person, observation_source_value='mm-sct-history')
    assert fact.value_as_string == 'custom SCT label'


def test_shared_form_rejects_a_comma_inside_a_new_sct_label():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(person=person)

    with pytest.raises(ValidationError, match='cannot contain commas'):
        apply_patient_form_patch(
            person, {'stem_cell_transplant_history': ['autologous SCT, outside center']})

    assert not Observation.objects.filter(
        person=person, observation_source_value='mm-sct-history').exists()


def test_unchanged_nonempty_legacy_sct_echo_writes_no_fact():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, stem_cell_transplant_history=['legacy SCT'])

    _record, result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': ['legacy SCT']})

    assert 'stem_cell_transplant_history' in result.applied
    assert not Observation.objects.filter(
        person=person, observation_source_value='mm-sct-history').exists()
    record.refresh_from_db()
    assert record.stem_cell_transplant_history == ['legacy SCT']


def test_shared_form_ignores_an_incomplete_mapping_vocabulary_override():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    FieldConceptMapping.objects.filter(
        field_name='stem_cell_transplant_history').update(
            concept=None, value_vocabulary='HistologicType')
    person = PersonFactory()
    PatientRecordFactory(person=person)

    record, _result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': ['autologous SCT']})

    assert record.stem_cell_transplant_history == ['autologous SCT']


def test_native_serializer_accepts_an_unchanged_no_transplant_echo():
    from patient_portal.api.serializers import PatientRecordSerializer

    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, stem_cell_transplant_history=['None'])

    serializer = PatientRecordSerializer(
        record, data={
            'stem_cell_transplant_history': ['None'],
            'planned_therapies': 'VRd',
        }, partial=True)

    assert serializer.is_valid(), serializer.errors


def test_unchanged_empty_sct_echo_across_none_and_list_writes_no_fact():
    _approve_sct_mapping('stem_cell_transplant_history', 'mm-sct-history', 'StemCellTransplant')
    person = PersonFactory()
    PatientRecordFactory(person=person, stem_cell_transplant_history=None)

    _record, result = apply_patient_form_patch(
        person, {'stem_cell_transplant_history': []})

    assert 'stem_cell_transplant_history' in result.applied
    assert not Observation.objects.filter(
        person=person, observation_source_value='mm-sct-history').exists()
