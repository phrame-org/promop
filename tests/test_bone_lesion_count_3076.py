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
    _get_mm_specific_data, refresh_patient_record,
)
from omop_core.services.write_descriptor import build_writable_field_descriptor
from tests.factories import (
    ConceptFactory, MeasurementFactory, ObservationFactory, PersonFactory,
)

pytestmark = pytest.mark.django_db

migration = importlib.import_module('omop_core.migrations.0391_bone_lesion_count_3076')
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


def test_a_legacy_presence_record_value_becomes_unknown():
    from omop_core.models import PatientRecord

    person = PersonFactory()
    PatientRecord.objects.create(person=person, bone_lesions='Present')

    migration.seed_bone_lesion_count(django_apps, None)

    assert PatientRecord.objects.get(person=person).bone_lesions is None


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


def test_a_presence_only_fact_leaves_the_count_empty():
    person = PersonFactory()
    present = ConceptFactory()
    MeasurementFactory(
        person=person, measurement_source_value='24646-7',
        value_as_concept_id=present.concept_id,
    )

    assert 'bone_lesions' not in _get_mm_specific_data(person)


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
