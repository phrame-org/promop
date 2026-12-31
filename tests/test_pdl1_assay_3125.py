"""#3125: ``pd_l1_assay`` is the PD-L1 clone/version, not its scoring method.

LOINC 105302-4 (Immune stain PD-L1 scoring method) was the auto-proposed
concept for a field that stores SP142 / 22C3 / SP263 / 28-8 / Other. The field
gets a local phrame-observation concept and those five answers. Imported records
are read from clone-specific LOINC questions whose names identify the clone.
"""
import importlib
from datetime import timedelta

import pytest
from django.apps import apps as django_apps
from django.utils import timezone

from omop_core.concept_fixtures import _CONCEPTS
from omop_core.models import (
    Concept, FieldChoice, FieldChoiceAlias, FieldConceptMapping, Observation,
    PatientRecord,
)
from omop_core.services.omop_projection import CLEAR_VALUE, project_single_value
from omop_core.services.patient_record_service import (
    _get_biomarker_data, refresh_patient_record,
)
from omop_core.services.write_descriptor import build_writable_field_descriptor
from omop_core.signals import suppress_patient_record_refresh
from tests.factories import (
    ConceptFactory, MeasurementFactory, ObservationFactory, PersonFactory,
    VocabularyFactory,
)

pytestmark = pytest.mark.django_db

migration = importlib.import_module(
    'omop_core.migrations.0413_pdl1_assay_clone_version_3125')
CONCEPT_CODE = 'hko:pd-l1-assay-clone-version'
ANSWERS = ['SP142', '22C3', 'SP263', '28-8', 'Other']

#: The LOINC questions that name a clone, and the answer each identifies.
CLONE_CODES = [
    ('83052-1', '22C3'),
    ('83054-7', '22C3'),
    ('85147-7', '22C3'),
    ('83055-4', '28-8'),
    ('83056-2', '28-8'),
    ('85148-5', '28-8'),
    ('83057-0', 'SP142'),
    ('85149-3', 'SP142'),
    ('99064-8', 'SP263'),
]

#: Codes the built-in score recipes also write; a numeric row names no assay.
SCORE_CODES = ['83054-7', '83055-4']


def _seed():
    migration.seed_pdl1_assay_concept(django_apps, None)


def _concept():
    return Concept.objects.get(
        vocabulary_id='phrame-observation', concept_code=CONCEPT_CODE)


def _assay_facts(person):
    return Observation.objects.filter(
        person=person, observation_concept_id=_concept().concept_id)


def _ehr_type_concept():
    """The curated mapping's type concept; projection refuses a missing one."""
    return ConceptFactory(
        concept_id=32817, concept_code='32817', concept_name='EHR',
        vocabulary_id='Type Concept', domain_id='Type Concept',
        concept_class_id='Type Concept',
    )


def _clone_concept(code):
    return ConceptFactory(concept_code=code)


def _source_only_concept():
    """A hospital concept that is not a LOINC code."""
    return ConceptFactory(
        concept_code='HOSP-PDL1',
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'))


def test_migration_mints_the_concept_and_maps_the_field():
    _seed()

    concept = _concept()
    assert concept.concept_id == migration.CONCEPT_ID
    assert concept.concept_name == 'PD-L1 Assay (Clone/Version)'
    assert concept.domain_id == 'Observation'
    assert concept.concept_class_id == 'Clinical Observation'
    assert concept.standard_concept is None
    assert concept.source == 'HealthKey'

    mapping = FieldConceptMapping.objects.get(field_name='pd_l1_assay')
    assert mapping.concept_id == concept.concept_id
    assert mapping.vocabulary_id == 'phrame-observation'
    assert mapping.concept_code == CONCEPT_CODE
    assert mapping.source_value == CONCEPT_CODE
    assert mapping.omop_table == 'observation'
    assert mapping.value_kind == 'string'
    assert mapping.type_concept_id == 32817
    assert mapping.status == 'approved'


def test_the_five_existing_answers_keep_their_stored_values():
    _seed()

    choices = list(
        FieldChoice.objects.filter(field_name='pd_l1_assay')
        .order_by('sort_order')
    )
    assert [choice.display for choice in choices] == ANSWERS
    assert [choice.stored_value for choice in choices] == ANSWERS
    assert [choice.code for choice in choices] == [
        'ventana_sp142', 'dako_22c3_pharm_dx', 'sp263', '28_8', 'other',
    ]
    assert all(choice.retired_at is None for choice in choices)
    aliases = {
        choice.display: sorted(choice.aliases.values_list('alias', flat=True))
        for choice in choices
    }
    assert aliases['SP142'] == ['VENTANA SP142']
    assert aliases['22C3'] == ['Dako 22C3 pharmDx']

    entry = build_writable_field_descriptor()['pd_l1_assay']
    assert entry['writable'] is True
    assert [option['value'] for option in entry['options']] == ANSWERS


def test_cancerbot_option_keys_resolve_to_the_answers():
    from omop_core.services.field_choices import resolve

    _seed()

    assert resolve('pd_l1_assay', 'ventana_sp142').stored_value == 'SP142'
    assert resolve(
        'pd_l1_assay', 'dako_22c3_pharm_dx').stored_value == '22C3'
    assert resolve('pd_l1_assay', 'Dako 22C3 pharmDx').stored_value == '22C3'
    assert resolve('pd_l1_assay', 'sp263').stored_value == 'SP263'
    assert resolve('pd_l1_assay', '28_8').stored_value == '28-8'
    assert resolve('pd_l1_assay', 'other').stored_value == 'Other'
    assert resolve('pd_l1_assay', '22C3').stored_value == '22C3'


def test_the_seed_fixture_matches_the_migration():
    """A test database seeded from concept_fixtures has the same row."""
    row = next(
        concept for concept in _CONCEPTS
        if concept['concept_code'] == CONCEPT_CODE
    )
    assert row['concept_id'] == migration.CONCEPT_ID
    assert row['concept_name'] == 'PD-L1 Assay (Clone/Version)'
    assert row['domain_id'] == 'Observation'
    assert row['vocabulary_id'] == 'phrame-observation'
    assert row['concept_class_id'] == 'Clinical Observation'
    assert row['standard_concept'] is None
    assert row['source'] == 'HealthKey'


@pytest.mark.parametrize('answer', ANSWERS + ['Free text from an older import'])
def test_an_existing_patient_answer_is_not_rewritten(answer):
    person = PersonFactory()
    PatientRecord.objects.create(person=person, pd_l1_assay=answer)

    _seed()

    record = PatientRecord.objects.get(person=person)
    assert record.pd_l1_assay == answer
    # #3125 review: the migration writes no OMOP fact for a stored answer.
    assert not _assay_facts(person).exists()


def test_a_direct_answer_projects_to_the_local_observation():
    _seed()
    _ehr_type_concept()
    concept = _concept()
    person = PersonFactory()
    projection = build_writable_field_descriptor()['pd_l1_assay']['projection']
    assert projection['omop_table'] == 'observation'

    assert project_single_value(
        person, 'pd_l1_assay', 'SP263', projection) is True

    observation = Observation.objects.get(
        person=person, observation_source_value=CONCEPT_CODE)
    assert observation.observation_concept_id == concept.concept_id
    assert observation.value_as_string == 'SP263'


def test_an_answer_reads_back_from_its_local_observation():
    _seed()
    concept = _concept()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value=CONCEPT_CODE, value_as_string='28-8',
        observation_date='2026-01-01',
    )

    assert refresh_patient_record(person).pd_l1_assay == '28-8'


@pytest.mark.parametrize(('code', 'answer'), CLONE_CODES)
def test_a_clone_specific_loinc_question_populates_the_assay(code, answer):
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept(code),
        measurement_source_value=code, value_as_string='positive')

    assert _get_biomarker_data(person)['pd_l1_assay'] == answer


def test_a_source_only_clone_code_is_read():
    """A hospital row keeps its own concept but carries the LOINC as source."""
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_source_only_concept(),
        measurement_source_value='83052-1', value_as_string='positive')

    assert _get_biomarker_data(person)['pd_l1_assay'] == '22C3'


def test_the_newest_clone_specific_question_wins():
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1', value_as_number=1,
        measurement_date='2026-01-01')
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83057-0'),
        measurement_source_value='83057-0', value_as_number=1,
        measurement_date='2026-02-01')

    assert _get_biomarker_data(person)['pd_l1_assay'] == 'SP142'


def test_a_clone_specific_observation_is_read_too():
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_clone_concept('99064-8'),
        observation_source_value='99064-8',
        observation_date='2026-03-01', value_as_string='positive')

    assert _get_biomarker_data(person)['pd_l1_assay'] == 'SP263'


def test_a_resolved_concept_identifies_the_clone():
    person = PersonFactory()
    concept = ConceptFactory(concept_code='83056-2')
    MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value='HOSP-77', value_as_number=1)

    assert _get_biomarker_data(person)['pd_l1_assay'] == '28-8'


def test_the_resolved_loinc_wins_over_a_conflicting_source_code():
    person = PersonFactory()
    concept = ConceptFactory(concept_code='83057-0')
    MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value='83052-1', value_as_number=1)

    assert _get_biomarker_data(person)['pd_l1_assay'] == 'SP142'


def test_a_resolved_non_clone_loinc_vetoes_a_stale_source_code():
    person = PersonFactory()
    concept = ConceptFactory(concept_code='105302-4', vocabulary_id='LOINC')
    MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value='83052-1', value_as_number=1)

    assert 'pd_l1_assay' not in _get_biomarker_data(person)


@pytest.mark.parametrize('code', SCORE_CODES)
def test_a_numeric_score_question_does_not_state_a_clone(code):
    """The built-in CPS/IC recipes write these codes; the user named no assay."""
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept(code),
        measurement_source_value=code, value_as_number=5)

    assert 'pd_l1_assay' not in _get_biomarker_data(person)


@pytest.mark.parametrize('code', [
    '105302-4',  # Immune stain PD-L1 scoring method
    '85146-9',   # PD-L1 immune cells, a generic result
    '105305-7',  # PD-L1 immune-cell area fraction, a generic result
])
def test_a_code_that_does_not_name_a_clone_states_nothing(code):
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_source_value=code, value_as_number=1)

    assert 'pd_l1_assay' not in _get_biomarker_data(person)


def test_a_local_answer_wins_over_an_imported_clone():
    _seed()
    concept = _concept()
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1', value_as_number=1,
        measurement_date='2026-01-01')
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value=CONCEPT_CODE, value_as_string='SP142',
        observation_date='2026-02-01')

    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_a_newer_imported_clone_supersedes_an_older_local_answer():
    _seed()
    concept = _concept()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value=CONCEPT_CODE, value_as_string='SP142',
        observation_date='2026-01-01')
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1', value_as_number=1,
        measurement_date='2026-02-01')

    assert refresh_patient_record(person).pd_l1_assay == '22C3'


def test_a_local_answer_wins_a_same_day_tie():
    _seed()
    concept = _concept()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value=CONCEPT_CODE, value_as_string='SP142',
        observation_date='2026-02-01')
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1', value_as_number=1,
        measurement_date='2026-02-01')

    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_a_clear_suppresses_older_imported_clone_evidence():
    _seed()
    concept = _concept()
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1', value_as_number=1,
        measurement_date='2026-01-01')
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value=CONCEPT_CODE,
        value_source_value=CLEAR_VALUE, observation_date='2026-02-01')

    assert refresh_patient_record(person).pd_l1_assay is None

    # A test taken after the clear may answer the field again.
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1', value_as_number=1,
        measurement_date='2026-03-01')
    assert refresh_patient_record(person).pd_l1_assay == '22C3'


def test_an_approved_different_mapping_is_preserved():
    other = ConceptFactory(
        concept_code='existing-clone-recipe', vocabulary_id='phrame-observation')
    FieldConceptMapping.objects.create(
        field_name='pd_l1_assay', concept=other,
        vocabulary_id='phrame-observation', concept_code='existing-clone-recipe',
        omop_table='observation', source_value='existing-clone-recipe',
        value_kind='string', type_concept_id=32817, status='approved',
        provenance='reviewer@example.com',
    )

    _seed()

    mapping = FieldConceptMapping.objects.get(field_name='pd_l1_assay')
    assert mapping.concept_id == other.concept_id
    # The local concept is still minted, and no answer is lost.
    assert _concept() is not None
    assert FieldChoice.objects.filter(field_name='pd_l1_assay').count() == 5


def test_the_populated_instance_branch_replaces_only_the_proposal():
    """The real upgrade shape: proposed 105302-4 plus curator-edited answers."""
    FieldConceptMapping.objects.create(
        field_name='pd_l1_assay', vocabulary_id='LOINC',
        concept_code='105302-4', omop_table='Observation',
        status='proposed', provenance='system_generated',
    )
    renamed = FieldChoice.objects.create(
        field_name='pd_l1_assay', display='VENTANA SP142',
        code='ventana_sp142')
    retired = FieldChoice.objects.create(
        field_name='pd_l1_assay', display='22C3',
        code='dako_22c3_pharm_dx', retired_at=timezone.now())

    _seed()

    mapping = FieldConceptMapping.objects.get(field_name='pd_l1_assay')
    assert mapping.concept_id == _concept().concept_id
    assert mapping.status == 'approved'
    assert mapping.vocabulary_id == 'phrame-observation'

    renamed.refresh_from_db()
    retired.refresh_from_db()
    assert (renamed.display, renamed.code, renamed.value) == (
        'VENTANA SP142', 'ventana_sp142', 'SP142')
    assert retired.retired_at is not None
    assert {choice.stored_value for choice in FieldChoice.objects.filter(
        field_name='pd_l1_assay', context_key='')} == set(ANSWERS)


def test_a_scoped_or_retired_answer_is_not_relabelled():
    scoped = FieldChoice.objects.create(
        field_name='pd_l1_assay', display='SP142', context_key='trial',
        code='ventana_sp142')
    retired = FieldChoice.objects.create(
        field_name='pd_l1_assay', display='22C3',
        code='dako_22c3_pharm_dx', retired_at=timezone.now())

    _seed()

    scoped.refresh_from_db()
    retired.refresh_from_db()
    assert (scoped.display, scoped.code, scoped.context_key) == (
        'SP142', 'ventana_sp142', 'trial')
    assert retired.code == 'dako_22c3_pharm_dx'
    assert retired.retired_at is not None
    # The unscoped default is still offered beside the scoped answer.
    assert FieldChoice.objects.filter(
        field_name='pd_l1_assay', context_key='', display='SP142').exists()


def _preserve_mapping_with_empty_source():
    """An approved curator recipe that stores under its concept code."""
    other = ConceptFactory(
        concept_code='curator-assay-recipe', vocabulary_id='phrame-observation')
    FieldConceptMapping.objects.filter(field_name='pd_l1_assay').update(
        concept=other, vocabulary_id='phrame-observation',
        concept_code='curator-assay-recipe', omop_table='observation',
        source_value='', value_kind='string', type_concept_id=32817,
        status='approved', provenance='reviewer@example.com',
    )
    return other


def test_a_clear_under_a_preserved_mapping_stays_clear():
    _seed()
    other = _preserve_mapping_with_empty_source()
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1',
        value_as_string='positive', measurement_date='2026-01-01')
    ObservationFactory(
        person=person, observation_concept=other,
        observation_source_value='curator-assay-recipe',
        value_source_value=CLEAR_VALUE, observation_date='2026-02-01')

    assert refresh_patient_record(person).pd_l1_assay is None


def test_an_answer_under_a_preserved_mapping_reads_back():
    _seed()
    other = _preserve_mapping_with_empty_source()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=other,
        observation_source_value='curator-assay-recipe',
        value_as_string='SP263', observation_date='2026-02-01')

    assert refresh_patient_record(person).pd_l1_assay == 'SP263'


def test_an_unbacked_stored_value_is_cleared_by_refresh():
    person = PersonFactory()
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')

    assert refresh_patient_record(person).pd_l1_assay is None


def test_a_user_edited_stored_value_survives_refresh():
    person = PersonFactory()
    PatientRecord.objects.create(
        person=person, pd_l1_assay='SP142',
        user_edited_fields=['pd_l1_assay'])

    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_a_clone_question_replaces_a_stored_value_on_refresh():
    person = PersonFactory()
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1',
        value_as_string='positive', measurement_date='2026-01-01')

    assert refresh_patient_record(person).pd_l1_assay == '22C3'






def test_a_repointed_local_row_is_not_a_local_answer():
    _seed()
    person = PersonFactory()
    clone = _clone_concept('83052-1')
    ObservationFactory(
        person=person, observation_concept=clone,
        observation_source_value=CONCEPT_CODE, value_as_string='positive',
        observation_date='2026-01-01')

    assert _get_biomarker_data(person)['pd_l1_assay'] == '22C3'


def test_a_numeric_score_without_text_states_no_clone():
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83054-7'),
        measurement_source_value='83054-7', value_as_number=None,
        value_as_string=None)

    assert 'pd_l1_assay' not in _get_biomarker_data(person)


def test_a_local_clear_clears_a_demo_profile_value():
    _seed()
    concept = _concept()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_source_value='demo:pd_l1_assay',
        value_as_string='22C3', observation_date='2026-01-01')
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value=CONCEPT_CODE,
        value_source_value=CLEAR_VALUE, observation_date='2026-02-01')

    assert refresh_patient_record(person).pd_l1_assay is None


def test_a_curator_choice_identity_and_value_survive():
    choice = FieldChoice.objects.create(
        field_name='pd_l1_assay', display='SP142', code='custom_sp142',
        value='VENTANA SP142')

    _seed()

    choice.refresh_from_db()
    assert (choice.display, choice.code, choice.value) == (
        'SP142', 'custom_sp142', 'SP142')
    from omop_core.services.field_choices import resolve
    assert resolve('pd_l1_assay', 'ventana_sp142').pk == choice.pk
    assert resolve('pd_l1_assay', 'SP142').pk == choice.pk
    assert resolve('pd_l1_assay', 'VENTANA SP142').pk == choice.pk


def _linked_measurement(person, code, **kwargs):
    return MeasurementFactory(
        person=person, measurement_concept=_clone_concept(code),
        measurement_source_value=code,
        measurement_event_id=1,
        meas_event_field_concept=ConceptFactory(concept_code='EVENT-FIELD'),
        **kwargs)


def test_a_diagnosis_linked_clone_question_is_not_read():
    person = PersonFactory()
    _linked_measurement(person, '83052-1', value_as_string='positive')

    assert 'pd_l1_assay' not in _get_biomarker_data(person)


def test_a_diagnosis_linked_clear_does_not_clear_an_unlinked_clone():
    _seed()
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1', value_as_string='positive',
        measurement_date='2026-01-01')
    ObservationFactory(
        person=person, observation_concept=_concept(),
        observation_source_value=CONCEPT_CODE,
        value_source_value=CLEAR_VALUE, observation_date='2026-02-01',
        observation_event_id=1,
        obs_event_field_concept=ConceptFactory(concept_code='EVENT-FIELD'))

    assert refresh_patient_record(person).pd_l1_assay == '22C3'




def test_a_linked_row_under_a_preserved_mapping_does_not_hide_an_unlinked_answer():
    _seed()
    other = _preserve_mapping_with_empty_source()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=other,
        observation_source_value='curator-assay-recipe',
        value_as_string='SP142', observation_date='2026-01-01')
    ObservationFactory(
        person=person, observation_concept=other,
        observation_source_value='curator-assay-recipe',
        value_as_string='positive', observation_date='2026-02-01',
        observation_event_id=1,
        obs_event_field_concept=ConceptFactory(concept_code='EVENT-FIELD'))

    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_an_unlinked_clear_beats_a_linked_row_under_a_preserved_mapping():
    _seed()
    other = _preserve_mapping_with_empty_source()
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83052-1'),
        measurement_source_value='83052-1', value_as_string='positive',
        measurement_date='2026-01-01')
    ObservationFactory(
        person=person, observation_concept=other,
        observation_source_value='curator-assay-recipe',
        value_source_value=CLEAR_VALUE, observation_date='2026-02-01')
    ObservationFactory(
        person=person, observation_concept=other,
        observation_source_value='curator-assay-recipe',
        value_as_string='positive', observation_date='2026-03-01',
        observation_event_id=1,
        obs_event_field_concept=ConceptFactory(concept_code='EVENT-FIELD'))

    assert refresh_patient_record(person).pd_l1_assay is None




def test_a_later_answer_under_a_preserved_mapping_beats_its_clear():
    _seed()
    other = _preserve_mapping_with_empty_source()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=other,
        observation_source_value='curator-assay-recipe',
        value_source_value=CLEAR_VALUE, observation_date='2026-01-01')
    ObservationFactory(
        person=person, observation_concept=other,
        observation_source_value='curator-assay-recipe',
        value_as_string='SP142', observation_date='2026-02-01')

    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_a_write_does_not_reuse_a_linked_assay_fact():
    _seed()
    _ehr_type_concept()
    concept = _concept()
    person = PersonFactory()
    linked = ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value=CONCEPT_CODE, value_as_string='positive',
        observation_date=timezone.localdate(),
        observation_event_id=1,
        obs_event_field_concept=ConceptFactory(concept_code='EVENT-FIELD'))
    projection = build_writable_field_descriptor()['pd_l1_assay']['projection']

    assert project_single_value(
        person, 'pd_l1_assay', 'SP263', projection) is True

    linked.refresh_from_db()
    assert linked.value_as_string == 'positive'
    written = Observation.objects.get(
        person=person, observation_concept_id=concept.concept_id,
        observation_source_value=CONCEPT_CODE, observation_event_id__isnull=True,
        value_as_string='SP263')
    assert written.observation_id != linked.observation_id


def _preserve_mapping_to(code):
    concept = ConceptFactory(concept_code=code, vocabulary_id='LOINC')
    FieldConceptMapping.objects.filter(field_name='pd_l1_assay').update(
        concept=concept, vocabulary_id='LOINC', concept_code=code,
        omop_table='measurement', source_value=code, value_kind='string',
        type_concept_id=32817, status='approved',
        provenance='reviewer@example.com')
    return concept


def test_a_preserved_clone_code_mapping_stores_the_clone_not_the_report_text():
    _seed()
    concept = _preserve_mapping_to('85147-7')
    person = PersonFactory()
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=person, measurement_concept=concept,
            measurement_source_value='85147-7', value_as_string='Positive',
            measurement_date='2026-01-01')

    assert refresh_patient_record(person).pd_l1_assay == '22C3'


def test_a_rejected_mapping_is_preserved():
    other = ConceptFactory(
        concept_code='rejected-clone-recipe', vocabulary_id='phrame-observation')
    mapping = FieldConceptMapping.objects.create(
        field_name='pd_l1_assay', concept=other,
        vocabulary_id='phrame-observation', concept_code='rejected-clone-recipe',
        omop_table='observation', source_value='rejected-clone-recipe',
        value_kind='string', type_concept_id=32817, status='rejected',
        provenance='reviewer@example.com')

    _seed()

    mapping.refresh_from_db()
    assert mapping.status == 'rejected'
    assert mapping.concept_id == other.concept_id


def test_an_existing_alias_prevents_a_duplicate_choice():
    existing = FieldChoice.objects.create(
        field_name='pd_l1_assay', display='Ventana assay',
        code='custom_sp142', value='SP142')
    FieldChoiceAlias.objects.create(
        choice=existing, field_name='pd_l1_assay', context_key='',
        alias='SP142', alias_key='sp142', source='curator')

    _seed()

    assert not FieldChoice.objects.filter(
        field_name='pd_l1_assay', context_key='', display='SP142').exists()
    from omop_core.services.field_choices import resolve
    assert resolve('pd_l1_assay', 'SP142').pk == existing.pk
    assert FieldChoice.objects.filter(
        field_name='pd_l1_assay', context_key='').count() == 5


# --- #3125 review (adamblum, 2026-12-10) ---------------------------------


def _seed_historical(saves_mapping=True):
    """Run the seed as a deploy does: no mapping-approval signal.

    ``_seed`` passes the live app registry, so saving the mapping fires
    ``field_concept_mapping_saved`` and projects pending answers. The real
    migration saves historical models, which send no signals.
    """
    from unittest import mock

    with mock.patch('omop_core.signals._project_field_sync') as project:
        _seed()
    assert project.called is saves_mapping, 'mapping save expectation'


def test_the_migration_writes_no_fact_and_keeps_a_pending_answer():
    person = PersonFactory()
    PatientRecord.objects.create(
        person=person, pd_l1_assay='SP142', user_edited_fields=['pd_l1_assay'])

    _seed_historical()

    record = PatientRecord.objects.get(person=person)
    assert record.user_edited_fields == ['pd_l1_assay']
    assert not _assay_facts(person).exists()
    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_an_unmarked_stored_value_re_derives_after_the_migration():
    # Not a user's answer: stale derived text or a demo-profile fallback.
    person = PersonFactory()
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')

    _seed_historical()

    assert not _assay_facts(person).exists()
    assert refresh_patient_record(person).pd_l1_assay is None


def _projected_pending_answer(person, answer='SP142'):
    """A pre-migration pending answer, projected by the operator's backfill."""
    from omop_core.services.omop_projection import project_field_to_omop

    PatientRecord.objects.create(
        person=person, pd_l1_assay=answer, user_edited_fields=['pd_l1_assay'])
    _seed_historical()
    assert not _assay_facts(person).exists()
    _ehr_type_concept()
    project_field_to_omop(FieldConceptMapping.objects.get(field_name='pd_l1_assay'))
    record = PatientRecord.objects.get(person=person)
    assert 'pd_l1_assay' not in (record.user_edited_fields or [])
    assert _assay_facts(person).get().observation_date == timezone.localdate()


def test_a_projected_pending_answer_beats_an_older_import():
    person = PersonFactory()
    _projected_pending_answer(person)
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=person, measurement_concept=_clone_concept('83052-1'),
            measurement_source_value='83052-1', value_as_string='positive',
            measurement_date=timezone.localdate() - timedelta(days=30))

    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_a_newer_import_replaces_a_projected_pending_answer():
    person = PersonFactory()
    _projected_pending_answer(person)
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=person, measurement_concept=_clone_concept('83052-1'),
            measurement_source_value='83052-1', value_as_string='positive',
            measurement_date=timezone.localdate() + timedelta(days=1))

    assert refresh_patient_record(person).pd_l1_assay == '22C3'


def _scoring_method_mapping(status):
    concept = ConceptFactory(concept_code='105302-4', vocabulary_id='LOINC')
    return FieldConceptMapping.objects.create(
        field_name='pd_l1_assay', concept=concept, vocabulary_id='LOINC',
        concept_code='105302-4', omop_table='observation',
        source_value='105302-4', value_kind='string', type_concept_id=32817,
        status=status, provenance='reviewer@example.com')


def test_an_approved_scoring_method_recipe_is_preserved():
    mapping = _scoring_method_mapping('approved')

    _seed()

    mapping.refresh_from_db()
    assert mapping.concept_code == '105302-4'
    assert mapping.provenance == 'reviewer@example.com'


def test_a_proposed_scoring_method_recipe_is_replaced():
    _scoring_method_mapping('proposed')

    _seed()

    assert FieldConceptMapping.objects.get(
        field_name='pd_l1_assay').concept_code == CONCEPT_CODE


@pytest.mark.parametrize('code, _answer', CLONE_CODES)
def test_an_approved_clone_question_recipe_is_re_pointed(code, _answer):
    concept = ConceptFactory(concept_code=code, vocabulary_id='LOINC')
    FieldConceptMapping.objects.create(
        field_name='pd_l1_assay', concept=concept, vocabulary_id='LOINC',
        concept_code=code, omop_table='measurement', source_value=code,
        value_kind='string', type_concept_id=32817, status='approved',
        provenance='reviewer@example.com')

    _seed()

    mapping = FieldConceptMapping.objects.get(field_name='pd_l1_assay')
    assert mapping.concept_code == CONCEPT_CODE
    assert mapping.status == 'approved'


def test_a_later_clone_question_recipe_is_not_used_for_writes():
    _seed()
    _ehr_type_concept()
    _preserve_mapping_to('85147-7')

    entry = build_writable_field_descriptor()['pd_l1_assay']

    assert entry['writable'] is True
    assert entry['target'] == 'patient_record'
    assert 'projection' not in entry
    assert 'clone question' in entry['reason']


# --- #3136 round-2 review ------------------------------------------------


def _clone_recipe(code, status='approved'):
    concept = ConceptFactory(concept_code=code, vocabulary_id='LOINC')
    FieldConceptMapping.objects.create(
        field_name='pd_l1_assay', concept=concept, vocabulary_id='LOINC',
        concept_code=code, omop_table='measurement', source_value=code,
        value_kind='string', type_concept_id=32817, status=status,
        provenance='reviewer@example.com')
    return concept


@pytest.mark.parametrize('status', ['rejected', 'proposed'])
def test_a_non_approved_clone_question_recipe_is_kept(status):
    _clone_recipe('85147-7', status=status)

    _seed()

    mapping = FieldConceptMapping.objects.get(field_name='pd_l1_assay')
    assert (mapping.concept_code, mapping.status) == ('85147-7', status)


def test_the_seed_does_not_give_two_choices_one_spelling():
    coded = FieldChoice.objects.create(
        field_name='pd_l1_assay', display='Ventana', code='ventana_sp142',
        value='VENTANA-SP142')
    owner = FieldChoice.objects.create(
        field_name='pd_l1_assay', display='Clone SP142', code='clone_b',
        value='B')
    FieldChoiceAlias.objects.create(
        choice=owner, field_name='pd_l1_assay', context_key='',
        alias='SP142', alias_key='sp142', source='curator')

    _seed()

    coded.refresh_from_db()
    assert coded.value == 'VENTANA-SP142'
    from omop_core.services.field_choices import resolve
    assert resolve('pd_l1_assay', 'SP142').pk == owner.pk


def test_a_later_clone_recipe_does_not_give_an_import_the_local_tie_break():
    _seed()
    concept = _preserve_mapping_to('85147-7')
    person = PersonFactory()
    with suppress_patient_record_refresh():
        local = ObservationFactory(
            person=person, observation_concept=_concept(),
            observation_source_value=CONCEPT_CODE, value_as_string='SP142',
            observation_date='2026-02-01')
        # An id above the observation's, so a same-day tie broken on ids
        # would go to the import.
        report = MeasurementFactory(
            measurement_id=local.pk + 1_000_000,
            person=person, measurement_concept=concept,
            measurement_source_value='85147-7', value_as_string='Positive',
            measurement_date='2026-02-01')
    assert report.pk > local.pk

    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_a_non_loinc_recipe_with_a_clone_like_code_keeps_its_projection():
    _seed()
    _ehr_type_concept()
    concept = ConceptFactory(
        concept_code='85147-7',
        vocabulary=VocabularyFactory(vocabulary_id='HOSP-LAB'))
    FieldConceptMapping.objects.filter(field_name='pd_l1_assay').update(
        concept=concept, vocabulary_id='HOSP-LAB', concept_code='85147-7',
        omop_table='measurement', source_value='85147-7', value_kind='string',
        type_concept_id=32817, status='approved',
        provenance='reviewer@example.com')

    entry = build_writable_field_descriptor()['pd_l1_assay']

    assert entry['projection']['concept_id'] == concept.concept_id


def _witness(person):
    from patient_portal import survey_record_mapping as srm
    found = srm._latest_field_fact(person, 'pd_l1_assay', {}, [])
    return found and str(found[0])


def test_the_witness_sees_a_text_clone_report():
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('85147-7'),
        measurement_source_value='85147-7', value_as_string='Positive',
        measurement_date='2026-05-01')

    assert _witness(person) == '2026-05-01'


def test_the_witness_ignores_rows_the_reader_ignores():
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83054-7'),
        measurement_source_value='83054-7', value_as_number=12,
        measurement_date='2026-05-01')
    _linked_measurement(person, '83052-1', value_as_string='positive',
                        measurement_date='2026-05-02')
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(
            concept_code='12345-6', vocabulary_id='LOINC'),
        measurement_source_value='85147-7', value_as_string='positive',
        measurement_date='2026-05-03')

    assert _witness(person) is None
    assert 'pd_l1_assay' not in _get_biomarker_data(person)


def test_an_approved_clone_recipe_with_rows_is_kept(caplog):
    """Its rows may be its own answers and clears; re-pointing would strand them."""
    concept = _clone_recipe('85147-7')
    person = PersonFactory()
    with suppress_patient_record_refresh():
        row = MeasurementFactory(
            person=person, measurement_concept=concept,
            measurement_source_value='85147-7', value_as_string='SP142',
            measurement_date='2026-03-01')

    _seed_historical(saves_mapping=False)

    mapping = FieldConceptMapping.objects.get(field_name='pd_l1_assay')
    assert (mapping.concept_code, mapping.status) == ('85147-7', 'approved')
    row.refresh_from_db()
    assert (row.measurement_concept_id, row.measurement_source_value) == (
        concept.concept_id, '85147-7')
    assert 'not re-pointed' in caplog.text


def test_a_raw_text_only_score_row_states_no_clone():
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83055-4'),
        measurement_source_value='83055-4', value_as_number=None,
        value_as_string=None, value_source_value='Positive')

    assert 'pd_l1_assay' not in _get_biomarker_data(person)
    assert _witness(person) is None


def test_the_witness_ignores_a_no_matching_concept_value():
    ConceptFactory(
        concept_id=0, concept_code='0', concept_name='No matching concept',
        vocabulary=VocabularyFactory(vocabulary_id='None'))
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('83054-7'),
        measurement_source_value='83054-7', value_as_number=None,
        value_as_string=None, value_as_concept_id=0)

    assert 'pd_l1_assay' not in _get_biomarker_data(person)
    assert _witness(person) is None


@pytest.mark.parametrize(('concept_code', 'stored_code', 're_pointed'), [
    ('85147-7', '105302-4', True),    # the concept is a clone question
    ('105302-4', '85147-7', False),   # only the stale column says so
])
def test_the_recipe_is_classified_by_its_concept(concept_code, stored_code, re_pointed):
    concept = ConceptFactory(concept_code=concept_code, vocabulary_id='LOINC')
    FieldConceptMapping.objects.create(
        field_name='pd_l1_assay', concept=concept, vocabulary_id='LOINC',
        concept_code=stored_code, omop_table='measurement',
        source_value=concept_code, value_kind='string', type_concept_id=32817,
        status='approved', provenance='reviewer@example.com')

    _seed()

    mapping = FieldConceptMapping.objects.get(field_name='pd_l1_assay')
    assert (mapping.concept_code == CONCEPT_CODE) is re_pointed


def test_score_rows_do_not_keep_a_recipe_on_a_score_code():
    concept = _clone_recipe('83054-7')
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=PersonFactory(), measurement_concept=concept,
            measurement_source_value='83054-7', value_as_number=12)

    _seed()

    assert FieldConceptMapping.objects.get(
        field_name='pd_l1_assay').concept_code == CONCEPT_CODE


def test_a_newer_clone_import_holds_back_a_questionnaire_without_a_projection():
    """A kept clone recipe has no write projection; the witness still runs."""
    from patient_portal import survey_record_mapping as srm
    from datetime import date, datetime, timezone as dt_timezone
    person = PersonFactory()
    MeasurementFactory(
        person=person, measurement_concept=_clone_concept('85147-7'),
        measurement_source_value='85147-7', value_as_string='Positive',
        measurement_date='2026-05-01')

    newer = srm._newer_fields(
        {'pd_l1_assay': 'SP142'}, {}, {}, person, None, date(2026, 4, 1),
        datetime(2026, 4, 1, tzinfo=dt_timezone.utc))

    assert newer == {'pd_l1_assay'}
