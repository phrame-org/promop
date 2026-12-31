"""#3076: ``bone_lesions`` is a count bucket, not presence.

The field gets a local count concept and three curated answers. A count fact
keeps its bucket; a presence-only fact leaves the count empty; a count for
another site is a different concept and cannot populate it.
"""
import importlib

import pytest
from django.apps import apps as django_apps

from omop_core.models import Concept, FieldChoice, FieldConceptMapping
from omop_core.services.multi_answer import normalise_single
from omop_core.services.patient_record_service import (
    _get_mm_specific_data, derive_meets_crab, refresh_patient_record,
)
from omop_core.services.write_descriptor import build_writable_field_descriptor
from tests.factories import (
    ConceptFactory, MeasurementFactory, ObservationFactory, PersonFactory,
)

pytestmark = pytest.mark.django_db

migration = importlib.import_module('omop_core.migrations.0391_bone_lesion_count_3076')
presence_migration = importlib.import_module(
    'omop_core.migrations.0393_bone_lesion_presence_3076')
BONE_COUNT = 'hko:number-of-bone-lesions'


def test_migration_mints_the_concept_and_the_three_answers():
    migration.seed_bone_lesion_count(django_apps, None)

    concept = Concept.objects.get(
        vocabulary_id='phrame-observation', concept_code=BONE_COUNT)
    mapping = FieldConceptMapping.objects.get(field_name='bone_lesions')
    assert mapping.concept_id == concept.concept_id
    assert mapping.status == 'approved'
    assert mapping.value_kind == 'string'
    assert mapping.omop_table == 'observation'

    answers = list(
        FieldChoice.objects.filter(field_name='bone_lesions')
        .order_by('sort_order').values_list('value', flat=True)
    )
    assert answers == ['1', '2', 'more than 2']

    entry = build_writable_field_descriptor()['bone_lesions']
    assert entry['writable'] is True
    assert [option['value'] for option in entry['options']] == [
        '1', '2', 'more than 2',
    ]


def test_a_legacy_presence_record_value_keeps_its_presence():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    PatientRecord.objects.create(person=person, bone_lesions='Absent')

    migration.seed_bone_lesion_count(django_apps, None)
    assert PatientRecord.objects.get(person=person).bone_lesions == 'Absent'

    presence_migration.backfill_presence(django_apps, None)

    record = PatientRecord.objects.get(person=person)
    assert record.bone_lesions is None
    assert record.bone_lesion_presence is False


def test_a_legacy_count_is_normalised_and_counts_as_presence():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    PatientRecord.objects.create(person=person, bone_lesions='More than 2')

    migration.seed_bone_lesion_count(django_apps, None)
    presence_migration.backfill_presence(django_apps, None)

    record = PatientRecord.objects.get(person=person)
    assert record.bone_lesions == 'more than 2'
    assert record.bone_lesion_presence is True


@pytest.mark.parametrize('legacy', ['More than 2', '>2', '3', '3.0'])
def test_a_recognised_count_spelling_is_not_cleared(legacy):
    from omop_core.models import PatientRecord

    person = PersonFactory()
    PatientRecord.objects.create(person=person, bone_lesions=legacy)

    migration.seed_bone_lesion_count(django_apps, None)

    assert PatientRecord.objects.get(person=person).bone_lesions == 'more than 2'


def test_an_unknown_answer_loses_the_count_but_not_an_invented_presence():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    PatientRecord.objects.create(person=person, bone_lesions='Unknown')

    migration.seed_bone_lesion_count(django_apps, None)
    presence_migration.backfill_presence(django_apps, None)
    presence_migration.backfill_presence(django_apps, None)

    record = PatientRecord.objects.get(person=person)
    assert record.bone_lesions is None
    assert record.bone_lesion_presence is None


def test_a_retired_presence_answer_is_not_offered():
    from django.utils import timezone

    migration.seed_bone_lesion_count(django_apps, None)
    FieldChoice.objects.create(
        field_name='bone_lesions', display='Yes', code='yes', value='Yes',
        retired_at=timezone.now(),
    )

    entry = build_writable_field_descriptor()['bone_lesions']
    assert [option['value'] for option in entry['options']] == [
        '1', '2', 'more than 2',
    ]


@pytest.mark.parametrize(
    ('kwargs', 'expected'),
    [
        ({'value_as_number': 1}, '1'),
        ({'value_as_number': 2}, '2'),
        ({'value_as_number': 5}, 'more than 2'),
        ({'value_as_string': 'more than 2'}, 'more than 2'),
        ({'value_as_string': '3'}, 'more than 2'),
    ],
)
def test_a_count_fact_keeps_its_bucket(kwargs, expected):
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT, **kwargs)

    assert _get_mm_specific_data(person)['bone_lesions'] == expected


def test_a_full_refresh_keeps_the_normalized_bucket():
    """The generic curated reader must not write the raw 5 back over the bucket."""
    migration.seed_bone_lesion_count(django_apps, None)
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_source_value=BONE_COUNT, value_as_number=5)

    assert refresh_patient_record(person).bone_lesions == 'more than 2'


def test_a_presence_only_fact_keeps_presence_and_leaves_the_count_empty():
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='24646-7', value_as_number=1,
    )

    data = _get_mm_specific_data(person)
    assert 'bone_lesions' not in data
    assert data['bone_lesion_presence'] is True


def test_a_negative_presence_fact_is_crab_evidence():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='24646-7', value_as_number=0,
    )

    data = _get_mm_specific_data(person)
    record = PatientRecord(
        person=person, hemoglobin_g_dl=12, serum_calcium_mg_dl=9,
        creatinine_clearance_ml_min=60,
        bone_lesion_presence=data['bone_lesion_presence'],
    )

    assert derive_meets_crab(record) is False


def test_a_positive_presence_fact_is_crab_evidence():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='24646-7', value_as_number=1,
    )

    data = _get_mm_specific_data(person)
    record = PatientRecord(
        person=person, hemoglobin_g_dl=12, serum_calcium_mg_dl=9,
        creatinine_clearance_ml_min=60,
        bone_lesion_presence=data['bone_lesion_presence'],
    )

    assert derive_meets_crab(record) is True


def test_a_count_is_presence_and_wins_over_a_presence_fact():
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='24646-7', value_as_number=0,
        measurement_date='2026-01-01',
    )
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT, value_as_number=2,
        measurement_date='2026-01-02',
    )

    data = _get_mm_specific_data(person)
    assert data['bone_lesions'] == '2'
    assert data['bone_lesion_presence'] is True


def test_a_full_refresh_keeps_a_negative_presence_fact_for_crab():
    """The CB contract: normal labs plus "no lesions seen" is "not met"."""
    from omop_core.models import PatientRecord

    person = PersonFactory()
    PatientRecord.objects.create(
        person=person, hemoglobin_g_dl=12, serum_calcium_mg_dl=9,
        creatinine_clearance_ml_min=60,
        user_edited_fields=[
            'hemoglobin_g_dl', 'serum_calcium_mg_dl', 'creatinine_clearance_ml_min',
        ],
    )
    MeasurementFactory(
        person=person, measurement_source_value='24646-7', value_as_number=0,
    )

    record = refresh_patient_record(person)
    assert record.bone_lesion_presence is False
    assert record.meets_crab is False


def test_a_coded_presence_answer_is_read():
    person = PersonFactory()
    absent = ConceptFactory(concept_name='Negative')
    MeasurementFactory(
        person=person, measurement_source_value='24646-7',
        value_as_concept=absent,
    )

    assert _get_mm_specific_data(person)['bone_lesion_presence'] is False


def test_a_presence_fact_is_found_by_its_resolved_concept():
    """A hospital row keeps its own source code but resolves to the LOINC."""
    person = PersonFactory()
    resolved = ConceptFactory(concept_code='24646-7')
    MeasurementFactory(
        person=person, measurement_concept=resolved,
        measurement_source_value='HOSP-77', value_as_number=0,
    )

    assert _get_mm_specific_data(person)['bone_lesion_presence'] is False


def test_an_exact_zero_count_is_absence_without_a_bucket():
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT, value_as_number=0,
    )

    data = _get_mm_specific_data(person)
    assert 'bone_lesions' not in data
    assert data['bone_lesion_presence'] is False


def test_a_greater_than_one_count_is_presence_without_a_bucket():
    person = PersonFactory()
    operator = ConceptFactory(concept_code='>')
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT,
        operator_concept=operator, value_as_number=1,
    )

    data = _get_mm_specific_data(person)
    assert 'bone_lesions' not in data
    assert data['bone_lesion_presence'] is True


@pytest.mark.parametrize('operator,number,expected', [
    ('>', 0, True),
    ('<', 1, False),
    ('<=', 0, False),
])
def test_an_operator_row_states_presence_without_a_bucket(
        operator, number, expected):
    person = PersonFactory()
    concept = ConceptFactory(concept_code=operator)
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT,
        operator_concept=concept, value_as_number=number,
    )

    data = _get_mm_specific_data(person)
    assert 'bone_lesions' not in data
    assert data['bone_lesion_presence'] is expected


def test_an_unsupported_operator_states_nothing():
    person = PersonFactory()
    concept = ConceptFactory(concept_code='!=')
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT,
        operator_concept=concept, value_as_number=2,
    )

    data = _get_mm_specific_data(person)
    assert 'bone_lesions' not in data
    assert 'bone_lesion_presence' not in data


@pytest.mark.parametrize('number,expected', [(0, False), (1, True)])
def test_a_numeric_presence_answer_is_a_boolean(number, expected):
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='24646-7',
        value_as_number=number,
    )

    assert _get_mm_specific_data(person)['bone_lesion_presence'] is expected


@pytest.mark.parametrize('number', [-1, 2])
def test_a_non_boolean_presence_number_is_undecided(number):
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='24646-7',
        value_as_number=number,
    )

    assert 'bone_lesion_presence' not in _get_mm_specific_data(person)


@pytest.mark.parametrize('operator,number', [('<', 0), ('<=', -1)])
def test_an_impossible_bound_states_nothing(operator, number):
    person = PersonFactory()
    concept = ConceptFactory(concept_code=operator)
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT,
        operator_concept=concept, value_as_number=number,
    )

    data = _get_mm_specific_data(person)
    assert 'bone_lesions' not in data
    assert 'bone_lesion_presence' not in data


@pytest.mark.parametrize('concept_id,expected', [
    (4172703, '2'),      # equal to
    (4172704, 'more than 2'),  # greater than, from a count of 2
])
def test_a_standard_omop_operator_is_resolved(concept_id, expected):
    person = PersonFactory()
    operator = ConceptFactory(concept_id=concept_id, concept_code=str(concept_id))
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT,
        operator_concept=operator, value_as_number=2,
    )

    assert _get_mm_specific_data(person)['bone_lesions'] == expected


def test_a_string_count_keeps_its_operator():
    person = PersonFactory()
    operator = ConceptFactory(concept_code='>')
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT,
        operator_concept=operator, value_as_string='0',
    )

    data = _get_mm_specific_data(person)
    assert 'bone_lesions' not in data
    assert data['bone_lesion_presence'] is True


def test_a_newer_zero_count_is_terminal():
    """An exact 0 is the newest answer; an older bucket must not resurrect."""
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT, value_as_number=1,
        measurement_date='2026-01-01',
    )
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT, value_as_number=0,
        measurement_date='2026-02-01',
    )

    data = _get_mm_specific_data(person)
    assert 'bone_lesions' not in data
    assert data['bone_lesion_presence'] is False


def test_a_string_zero_count_is_absence():
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT,
        value_as_string='0',
    )

    assert _get_mm_specific_data(person)['bone_lesion_presence'] is False


def test_a_genuine_count_edit_owns_the_presence():
    from omop_core.models import PatientRecord
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )

    person = PersonFactory()
    record = PatientRecord.objects.create(
        person=person, bone_lesions='2', bone_lesion_presence=True,
        user_edited_fields=['bone_lesions'],
        hemoglobin_g_dl=12, serum_calcium_mg_dl=9,
        creatinine_clearance_ml_min=60,
    )
    recompute_patient_record_fields(
        record, changed_fields={'bone_lesions'},
        presence_trigger_fields={'bone_lesions'})
    assert record.bone_lesion_presence is True
    assert record.meets_crab is True

    record.bone_lesions = None
    recompute_patient_record_fields(
        record, changed_fields={'bone_lesions'},
        presence_trigger_fields={'bone_lesions'})
    assert record.bone_lesion_presence is None
    assert record.meets_crab is None
    # The clear stays pending until its projection is acknowledged; only the
    # presence marker is dropped.
    assert 'bone_lesions' in (record.user_edited_fields or [])
    assert 'bone_lesion_presence' not in (record.user_edited_fields or [])


def test_a_pending_clear_survives_a_refresh():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT, value_as_number=2)
    # The fact's signal created the record; the patient then clears the count.
    PatientRecord.objects.filter(person=person).update(
        bone_lesions=None, user_edited_fields=['bone_lesions'])

    record = refresh_patient_record(person)
    assert record.bone_lesions is None
    # The cleared count fact no longer speaks for presence either.
    assert record.bone_lesion_presence is None
    assert record.meets_crab is None


def test_a_pending_absence_outranks_an_imported_count():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT, value_as_number=2)
    PatientRecord.objects.filter(person=person).update(
        bone_lesions=None, bone_lesion_presence=False,
        hemoglobin_g_dl=12, serum_calcium_mg_dl=9,
        creatinine_clearance_ml_min=60,
        user_edited_fields=[
            'bone_lesion_presence', 'hemoglobin_g_dl',
            'serum_calcium_mg_dl', 'creatinine_clearance_ml_min',
        ])

    record = refresh_patient_record(person)
    assert record.bone_lesions == '2'
    assert record.bone_lesion_presence is False
    assert record.meets_crab is False


def test_a_pending_count_sets_presence_on_refresh():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value='24646-7', value_as_number=0)
    # The negative presence fact derived first; the patient then enters a count.
    PatientRecord.objects.filter(person=person).update(
        bone_lesions='2', user_edited_fields=['bone_lesions'])

    record = refresh_patient_record(person)
    assert record.bone_lesions == '2'
    assert record.bone_lesion_presence is True


def test_an_echoed_count_does_not_replace_a_migrated_presence():
    """The shared form echoes every value; only a genuine edit may move it."""
    from omop_core.models import PatientRecord
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )

    person = PersonFactory()
    record = PatientRecord.objects.create(
        person=person, bone_lesions=None, bone_lesion_presence=False,
        user_edited_fields=['bone_lesion_presence'],
    )
    recompute_patient_record_fields(
        record, changed_fields={'bone_lesions'}, presence_trigger_fields=set())

    assert record.bone_lesion_presence is False
    assert record.user_edited_fields == ['bone_lesion_presence']


def test_a_pending_presence_edit_keeps_its_marker_through_the_migration():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    PatientRecord.objects.create(
        person=person, bone_lesions='Absent', user_edited_fields=['bone_lesions'])

    migration.seed_bone_lesion_count(django_apps, None)
    presence_migration.backfill_presence(django_apps, None)

    record = PatientRecord.objects.get(person=person)
    assert record.user_edited_fields == ['bone_lesion_presence']
    assert refresh_patient_record(person).bone_lesion_presence is False


def test_a_pending_unknown_answer_keeps_a_pending_clear():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT, value_as_number=2)
    PatientRecord.objects.filter(person=person).update(
        bone_lesions='Unknown', user_edited_fields=['bone_lesions'])

    migration.seed_bone_lesion_count(django_apps, None)
    presence_migration.backfill_presence(django_apps, None)

    record = PatientRecord.objects.get(person=person)
    assert record.bone_lesions is None
    assert record.user_edited_fields == ['bone_lesions']

    refreshed = refresh_patient_record(person)
    assert refreshed.bone_lesions is None
    assert refreshed.meets_crab is None


def test_the_presence_column_has_provenance_and_feeds_crab():
    from omop_core.services.provenance_registry import get_registry

    registry = get_registry()
    entry = registry['bone_lesion_presence']
    assert '24646-7' in entry.source_values
    assert BONE_COUNT in entry.source_values
    assert 'bone_lesion_presence' in registry['meets_crab'].constituent_fields


def test_a_count_is_read_by_its_resolved_concept_too():
    """An ETL row keeps the hospital source code but resolves to the local concept."""
    person = PersonFactory()
    # The reader matches the resolved concept's code; the vocabulary is the
    # factory's, which keeps this test independent of the fixture seed.
    concept = ConceptFactory(concept_code=BONE_COUNT)
    MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value='HOSP-123', value_as_number=2,
    )

    assert _get_mm_specific_data(person)['bone_lesions'] == '2'


def test_a_greater_than_operator_keeps_the_more_than_two_bucket():
    person = PersonFactory()
    operator = ConceptFactory(concept_code='>')
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT,
        operator_concept=operator, value_as_number=2,
    )

    assert _get_mm_specific_data(person)['bone_lesions'] == 'more than 2'


def test_an_equality_operator_keeps_an_exact_count():
    person = PersonFactory()
    operator = ConceptFactory(concept_code='=')
    MeasurementFactory(
        person=person, measurement_source_value=BONE_COUNT,
        operator_concept=operator, value_as_number=2,
    )

    assert _get_mm_specific_data(person)['bone_lesions'] == '2'


def test_a_plain_patch_cannot_store_a_presence_answer():
    with pytest.raises(ValueError):
        normalise_single('Yes', options=['1', '2', 'more than 2'], stored='')

    assert normalise_single('2', options=['1', '2', 'more than 2'], stored='') == '2'


def test_a_count_for_another_site_does_not_populate_it():
    person = PersonFactory()
    other_site = ConceptFactory(concept_code='36768186')
    MeasurementFactory(
        person=person, measurement_concept=other_site,
        measurement_source_value='HOSP-SITE', value_as_number=3,
    )

    assert 'bone_lesions' not in _get_mm_specific_data(person)
