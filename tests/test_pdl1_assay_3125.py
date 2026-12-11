"""#3125: ``pd_l1_assay`` is the PD-L1 clone/version, not its scoring method.

LOINC 105302-4 (Immune stain PD-L1 scoring method) was the auto-proposed
concept for a field that stores SP142 / 22C3 / SP263 / 28-8 / Other. The field
gets a local HK-Observation concept and those five answers. Imported records
are read from clone-specific LOINC questions whose names identify the clone.
"""
import importlib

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
    'omop_core.migrations.0405_pdl1_assay_clone_version_3125')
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
        vocabulary_id='HK-Observation', concept_code=CONCEPT_CODE)


def _undated_assay_fact(person):
    return Observation.objects.filter(
        person=person, observation_concept_id=_concept().concept_id,
        observation_source_value=CONCEPT_CODE,
        observation_date='1970-01-01').first()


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
    assert mapping.vocabulary_id == 'HK-Observation'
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
    assert row['vocabulary_id'] == 'HK-Observation'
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
    assert _undated_assay_fact(person).value_as_string == answer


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
        concept_code='existing-clone-recipe', vocabulary_id='HK-Observation')
    FieldConceptMapping.objects.create(
        field_name='pd_l1_assay', concept=other,
        vocabulary_id='HK-Observation', concept_code='existing-clone-recipe',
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
    assert mapping.vocabulary_id == 'HK-Observation'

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
        concept_code='curator-assay-recipe', vocabulary_id='HK-Observation')
    FieldConceptMapping.objects.filter(field_name='pd_l1_assay').update(
        concept=other, vocabulary_id='HK-Observation',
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


def test_the_migration_projects_an_unbacked_answer_as_an_undated_fact():
    person = PersonFactory()
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')

    _seed()

    record = PatientRecord.objects.get(person=person)
    assert record.pd_l1_assay == 'SP142'
    assert 'pd_l1_assay' not in (record.user_edited_fields or [])
    assert _undated_assay_fact(person).value_as_string == 'SP142'
    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_a_record_explained_by_a_clone_question_is_not_marked_pending():
    person = PersonFactory()
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=person, measurement_concept=_clone_concept('83052-1'),
            measurement_source_value='83052-1', value_as_string='positive',
            measurement_date='2026-01-01')
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')

    _seed()

    record = PatientRecord.objects.get(person=person)
    assert 'pd_l1_assay' not in (record.user_edited_fields or [])
    assert _undated_assay_fact(person) is None
    assert refresh_patient_record(person).pd_l1_assay == '22C3'


def test_a_numeric_score_is_not_evidence_when_the_migration_protects_an_answer():
    person = PersonFactory()
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=person, measurement_concept=_clone_concept('83054-7'),
            measurement_source_value='83054-7', value_as_number=5)
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')

    _seed()

    record = PatientRecord.objects.get(person=person)
    assert 'pd_l1_assay' not in (record.user_edited_fields or [])
    assert _undated_assay_fact(person).value_as_string == 'SP142'
    assert refresh_patient_record(person).pd_l1_assay == 'SP142'


def test_a_textual_clone_question_is_evidence_when_the_migration_runs():
    person = PersonFactory()
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=person, measurement_concept=_clone_concept('83054-7'),
            measurement_source_value='83054-7', value_as_string='22C3',
            measurement_date='2026-01-01')
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')

    _seed()

    record = PatientRecord.objects.get(person=person)
    assert 'pd_l1_assay' not in (record.user_edited_fields or [])
    assert _undated_assay_fact(person) is None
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


def test_the_migration_projects_an_undated_fact_when_evidence_is_linked():
    person = PersonFactory()
    with suppress_patient_record_refresh():
        _linked_measurement(person, '83052-1', value_as_string='positive')
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')

    _seed()

    record = PatientRecord.objects.get(person=person)
    assert 'pd_l1_assay' not in (record.user_edited_fields or [])
    assert _undated_assay_fact(person).value_as_string == 'SP142'


def test_a_later_import_supersedes_the_undated_fact():
    person = PersonFactory()
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')
    _seed()
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=person, measurement_concept=_clone_concept('83052-1'),
            measurement_source_value='83052-1', value_as_string='positive',
            measurement_date='2026-01-01')

    record = refresh_patient_record(person)

    assert record.pd_l1_assay == '22C3'
    assert 'pd_l1_assay' not in (record.user_edited_fields or [])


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


def test_a_clear_under_a_clone_code_is_not_migration_evidence():
    person = PersonFactory()
    with suppress_patient_record_refresh():
        MeasurementFactory(
            person=person, measurement_concept=_clone_concept('85147-7'),
            measurement_source_value='85147-7',
            value_source_value=CLEAR_VALUE)
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')

    _seed()

    record = PatientRecord.objects.get(person=person)
    assert 'pd_l1_assay' not in (record.user_edited_fields or [])
    assert _undated_assay_fact(person).value_as_string == 'SP142'


def test_a_preserved_mapping_answer_is_not_pinned_by_the_migration():
    _seed()
    other = _preserve_mapping_with_empty_source()
    person = PersonFactory()
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=person, observation_concept=other,
            observation_source_value='curator-assay-recipe',
            value_as_string='SP263', observation_date='2026-02-01')
    PatientRecord.objects.create(person=person, pd_l1_assay='SP142')

    _seed()

    record = PatientRecord.objects.get(person=person)
    assert 'pd_l1_assay' not in (record.user_edited_fields or [])
    assert _undated_assay_fact(person) is None
    assert refresh_patient_record(person).pd_l1_assay == 'SP263'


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
        concept_code='rejected-clone-recipe', vocabulary_id='HK-Observation')
    mapping = FieldConceptMapping.objects.create(
        field_name='pd_l1_assay', concept=other,
        vocabulary_id='HK-Observation', concept_code='rejected-clone-recipe',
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
