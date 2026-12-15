"""Treatment-related toxicity grade names the CTCAE grade finding (#3104).

The field used to be mapped to SNOMED 246112005 "Severity" (OMOP 4077563), a
non-standard Observation attribute that says nothing about what is graded. The
CTCAE parent finding is SNOMED 446401000124104 / OMOP 763789. Answers stay the
numeric grades 0-4 in ``value_as_number``, and a patient's answer keeps type
concept 32865 (patient self-report).

Migration 0395 re-points a **proposed** mapping only. An approved mapping keys
its projected answers and clears to the old concept, so it is left for a
curator who can review that transition; no clinical fact is relabelled.

Whether an answer means the highest historical grade or the current unresolved
one is CancerBot #6126, not this mapping: the reader still takes the latest
answer and never the highest.

The readback is hardened in #3142. The CTCAE finding's name contains ``adverse
event``, so the reader names the grade by vocabulary and code, or by a name
that says it is a grade; a generic adverse event with a number does not answer
the field. And a clear written through the field's mapping is ordered against
the grades imported under other source keys, for this field alone: a grade
cleared through the mapping does not come back on refresh because it was
imported under another key, and another field's rows are left to that field.
"""
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from omop_core.models import (
    CustomPatientField, FieldConceptMapping, Measurement, Observation, PatientRecord,
)
from omop_core.services.field_concept_resolution import resolve_field_concept_mappings
from omop_core.services.mappings import SUGGESTED_FIELD_CODES
from omop_core.services.omop_projection import CLEAR_VALUE, without_cleared_history
from omop_core.services.patient_form import apply_patient_form_patch
from omop_core.services.patient_record_service import (
    TOXICITY_GRADE_CONCEPT, _build_snapshot, _is_toxicity_grade_row,
    _latest_toxicity_observation, refresh_patient_record,
)
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal.models import Identity, PatientUser
from tests.factories import (
    ConceptFactory,
    DomainFactory,
    MeasurementFactory,
    ObservationFactory,
    PatientRecordFactory,
    PersonFactory,
    VocabularyFactory,
)
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

NEW_ID = 763789
NEW_CODE = '446401000124104'
NEW_NAME = (
    'National Cancer Institute common terminology criteria for adverse event '
    'grade finding'
)
OLD_ID = 4077563
OLD_CODE = '246112005'
FIXTURE = (
    Path(__file__).resolve().parents[1] / 'omop_core' / 'data' / 'field_curation_v1.json'
)
MIGRATION = '0395_toxicity_grade_ctcae'


def _snomed():
    return VocabularyFactory(vocabulary_id='SNOMED', vocabulary_name='SNOMED')


def _new_concept(*, standard_concept='S', domain_id='Observation'):
    return ConceptFactory(
        concept_id=NEW_ID, concept_code=NEW_CODE, concept_name=NEW_NAME,
        vocabulary=_snomed(), standard_concept=standard_concept,
        domain=DomainFactory(domain_id=domain_id, domain_name=domain_id),
    )


def _old_concept():
    return ConceptFactory(
        concept_id=OLD_ID, concept_code=OLD_CODE, concept_name='Severity',
        vocabulary=_snomed(), standard_concept=None,
        domain=DomainFactory(domain_id='Observation', domain_name='Observation'),
    )


def _type_concept(concept_id, name):
    return ConceptFactory(
        concept_id=concept_id, concept_code=f'TYPE-{concept_id}', concept_name=name,
        vocabulary=VocabularyFactory(
            vocabulary_id='Type Concept', vocabulary_name='Type Concept'),
    )


def _types():
    """The recipe's EHR type and the patient self-report type both exist."""
    return (
        _type_concept(32817, 'EHR'),
        _type_concept(32865, 'Patient self-report'),
    )


def _mapping(*, status='proposed', concept=None, concept_code=NEW_CODE,
             source_value='', value_kind='number', provenance=''):
    return FieldConceptMapping.objects.create(
        field_name='toxicity_grade', concept=concept, provenance=provenance,
        vocabulary_id='SNOMED', concept_code=concept_code,
        omop_table='Observation', value_kind=value_kind, status=status,
        source_value=source_value,
    )


def test_the_fixture_names_the_ctcae_parent_and_a_numeric_answer():
    data = json.loads(FIXTURE.read_text())
    row = next(r for r in data['mappings'] if r['field_name'] == 'toxicity_grade')

    assert (row['concept_vocabulary_id'], row['concept_code_resolved'], row['concept_id']) == (
        'SNOMED', NEW_CODE, NEW_ID)
    assert (row['vocabulary_id'], row['concept_code']) == ('SNOMED', NEW_CODE)
    assert row['omop_table'].lower() == 'observation'
    assert row['value_kind'] == 'number'
    assert row['multiple'] is False
    # The editor's suggestion must agree with the recorded mapping, or it
    # shows a proposed code that disagrees with the row forever.
    assert SUGGESTED_FIELD_CODES['toxicity_grade'] == (NEW_CODE, 'SNOMED')


def test_the_natural_key_resolves_to_the_loaded_concept():
    _new_concept()
    mapping = _mapping(concept=None)

    result = resolve_field_concept_mappings()

    mapping.refresh_from_db()
    assert result.resolved == 1
    assert mapping.concept_id == NEW_ID


def test_the_migration_repoints_a_proposed_mapping():
    _old_concept()
    _new_concept()
    mapping = _mapping(concept=_old_concept(), concept_code=OLD_CODE, value_kind='')

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    assert (mapping.vocabulary_id, mapping.concept_code) == ('SNOMED', NEW_CODE)
    assert mapping.concept_id == NEW_ID
    assert mapping.value_kind == 'number'
    assert mapping.source_value == ''
    assert mapping.status == 'proposed'
    assert not Observation.objects.exists()


def test_the_migration_preserves_a_curators_source_key():
    _old_concept()
    _new_concept()
    mapping = _mapping(
        concept=_old_concept(), concept_code=OLD_CODE,
        source_value='patient-record:toxicity_grade', value_kind='',
    )

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    assert mapping.concept_code == NEW_CODE
    assert mapping.source_value == 'patient-record:toxicity_grade'


def test_the_migration_leaves_an_approved_mapping_for_a_curator():
    old = _old_concept()
    _new_concept()
    mapping = _mapping(status='approved', concept=old, concept_code=OLD_CODE)

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    # Its projected answers and clears are keyed to the old concept; changing
    # the recipe here would orphan acknowledged answers on the next refresh.
    assert (mapping.vocabulary_id, mapping.concept_code, mapping.concept_id) == (
        'SNOMED', OLD_CODE, OLD_ID)
    assert mapping.status == 'approved'


def test_the_migration_leaves_a_curators_proposal_for_its_author():
    _old_concept()
    _new_concept()
    mapping = _mapping(
        concept=_old_concept(), concept_code=OLD_CODE, provenance='curator')

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    # A hand-authored proposal is not this migration's to rewrite.
    assert mapping.concept_code == OLD_CODE
    assert mapping.provenance == 'curator'


def test_the_migration_leaves_conflicting_identifiers_for_review():
    _old_concept()
    third = ConceptFactory(
        concept_id=302226006, concept_code='302226006',
        concept_name='Peripheral sensory neuropathy grade NCICTC',
        vocabulary=_snomed(),
        domain=DomainFactory(domain_id='Observation', domain_name='Observation'),
    )
    _new_concept()
    mapping = _mapping(concept=third, concept_code=OLD_CODE, value_kind='')

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    # Text says Severity, the resolved concept is another; a partial curator
    # update is theirs to resolve.
    assert mapping.concept_id == third.concept_id
    assert mapping.concept_code == OLD_CODE


def test_the_migration_leaves_the_mapping_for_a_later_vocabulary_load():
    _old_concept()
    mapping = _mapping(concept=None, concept_code=OLD_CODE, value_kind='')

    run_data_migration(MIGRATION, 'repair')

    mapping.refresh_from_db()
    # The text names the new pair; the concept is resolved once it is loaded.
    assert mapping.concept_code == NEW_CODE
    assert mapping.concept_id is None

    _new_concept()
    resolve_field_concept_mappings()
    mapping.refresh_from_db()
    assert mapping.concept_id == NEW_ID


def test_the_descriptor_projects_a_number_at_the_ctcae_concept():
    _mapping(status='approved', concept=_new_concept())
    _types()

    entry = build_writable_field_descriptor()['toxicity_grade']

    assert entry['writable'] is True
    assert entry['value_kind'] == 'number'
    projection = entry['projection']
    assert projection['concept_id'] == NEW_ID
    assert projection['source_value'] == NEW_CODE
    assert projection['omop_table'] == 'observation'


def test_a_patients_patch_writes_a_patient_reported_answer():
    _mapping(status='approved', concept=_new_concept())
    _types()
    record = PatientRecordFactory()
    identity = Identity.objects.create_user(email='toxicity-patient@example.test')
    PatientUser.objects.create(identity=identity, person=record.person)
    client = APIClient()
    client.force_authenticate(identity)

    response = client.patch(
        f'/api/v1/patient-records/{record.person_id}/',
        {'toxicity_grade': 2}, format='json',
    )

    assert response.status_code == 200, response.data
    record.refresh_from_db()
    assert record.toxicity_grade == 2
    row = Observation.objects.get(
        person=record.person, observation_concept_id=NEW_ID,
        observation_source_value=NEW_CODE,
    )
    assert row.value_as_number == Decimal('2.00000')
    assert row.value_as_string is None
    assert row.observation_type_concept_id == 32865


def test_the_shared_form_writes_both_a_clinical_and_a_patient_answer():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)

    _saved, result = apply_patient_form_patch(person, {'toxicity_grade': 3})

    assert 'toxicity_grade' in result.applied
    clinical = Observation.objects.get(
        person=person, observation_concept_id=NEW_ID,
        observation_type_concept_id=32817,
    )
    assert clinical.observation_source_value == NEW_CODE
    assert clinical.value_as_number == Decimal('3.00000')

    _saved, result = apply_patient_form_patch(
        person, {'toxicity_grade': 1},
        authorship={'type_concept_id': 32865}, patient_author=True,
    )

    assert 'toxicity_grade' in result.applied
    reported = Observation.objects.get(
        person=person, observation_concept_id=NEW_ID,
        observation_type_concept_id=32865,
    )
    assert reported.value_as_number == Decimal('1.00000')


def test_derivation_keeps_a_newer_imported_ctcae_answer():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 1, 1), value_as_number=4,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value='HOSPITAL-CTCAE', observation_type_concept_id=32817,
        observation_date=date(2026, 2, 1), value_as_number=1,
    )

    # The mapping's exact key holds the older answer; the newest CTCAE row is
    # an imported one under another key and must not be overwritten.
    assert refresh_patient_record(person).toxicity_grade == 1


def test_a_newer_mapping_edit_beats_an_older_ctcae_answer():
    _types()
    person = PersonFactory()
    _mapping(status='approved', concept=_old_concept(), concept_code=OLD_CODE)
    ObservationFactory(
        person=person, observation_concept_id=OLD_ID,
        observation_source_value=OLD_CODE,
        observation_date=date(2026, 2, 1), value_as_number=4,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=date(2026, 1, 1), value_as_number=1,
    )

    # A newer edit through the mapping must not disappear on refresh.
    assert refresh_patient_record(person).toxicity_grade == 4


def test_a_same_day_mapping_correction_beats_an_imported_row():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    # The projector updates its own row in place, so its id stays lower than a
    # hospital row imported later that day.
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 1, 1), value_as_number=5,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value='HOSPITAL-CTCAE', observation_type_concept_id=32817,
        observation_date=date(2026, 1, 1), value_as_number=2,
    )

    # A same-day correction through the mapping must survive the refresh.
    assert refresh_patient_record(person).toxicity_grade == 5


def test_a_newer_empty_ctcae_row_beats_an_older_mapping_answer():
    _types()
    person = PersonFactory()
    _mapping(status='approved', concept=_old_concept(), concept_code=OLD_CODE)
    ObservationFactory(
        person=person, observation_concept_id=OLD_ID,
        observation_source_value=OLD_CODE,
        observation_date=date(2026, 1, 1), value_as_number=4,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value='HOSPITAL-CTCAE', observation_type_concept_id=32817,
        observation_date=date(2026, 2, 1),
    )

    # The latest answer is empty; an older mapped grade must not resurrect it.
    assert refresh_patient_record(person).toxicity_grade is None


def test_derivation_reads_the_latest_answer_not_the_highest():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 1, 1), value_as_number=3,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 2, 1), value_as_number=1,
    )

    record = refresh_patient_record(person)

    # Latest wins even though an older answer was higher. Reading the highest
    # historical grade instead is CancerBot #6126.
    assert record.toxicity_grade == 1


def test_a_newer_answer_with_no_grade_does_not_resurrect_the_highest():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 1, 1), value_as_number=4,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32865,
        observation_date=date(2026, 2, 1),
    )

    record = refresh_patient_record(person)

    # The latest answer is the answer. It is not replaced by an older, higher
    # one, and it is not interpreted as "current unresolved" here either.
    assert record.toxicity_grade is None


# ── Readback hardening (#3142) ──────────────────────────────────────────────

# Real concepts of the loaded vocabulary: an adverse event that is no grade,
# the grade rows an earlier import wrote, and one of the CTCAE grades.
GENERIC_ADVERSE_EVENT = (1030155, 'LOINC', 'LP72057-0', 'Adverse event')
LEGACY_TOXICITY_GRADE = (37532514, 'CDISC', 'C82528-TOXGR', 'Toxicity Grade')
CTCAE_GRADE_3 = (763791, 'SNOMED', '446431000124107',
                 'Common terminology criteria for adverse events grade 3')
IMPORTED_KEY = 'HOSPITAL-CTCAE'
# The day the projector is made to write on, so rows can be placed around it.
CLEAR_DAY = date(2026, 6, 1)


def _concept(spec):
    concept_id, vocabulary_id, code, name = spec
    return ConceptFactory(
        concept_id=concept_id, concept_code=code, concept_name=name,
        vocabulary=VocabularyFactory(
            vocabulary_id=vocabulary_id, vocabulary_name=vocabulary_id),
        domain=DomainFactory(domain_id='Observation', domain_name='Observation'),
    )


def _imported_grade(person, day, value=None, source=IMPORTED_KEY):
    """A grade finding under *source*, as an importer files it."""
    return ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=source, observation_type_concept_id=32817,
        observation_date=day, value_as_number=value,
    )


def _patient_record():
    record = PatientRecordFactory()
    identity = Identity.objects.create_user(email='toxicity-patient@example.test')
    PatientUser.objects.create(identity=identity, person=record.person)
    client = APIClient()
    client.force_authenticate(identity)
    return record, client


def _patient_patch(client, record, value):
    with patch('omop_core.services.omop_projection.timezone.localdate',
               return_value=CLEAR_DAY):
        response = client.patch(
            f'/api/v1/patient-records/{record.person_id}/',
            {'toxicity_grade': value}, format='json',
        )
    assert response.status_code == 200, response.data


def _clear_row(person, source):
    row = Observation.objects.get(
        person=person, observation_source_value=source, value_source_value=CLEAR_VALUE,
    )
    assert row.observation_date == CLEAR_DAY
    return row


def test_the_reader_names_the_reviewed_finding():
    assert TOXICITY_GRADE_CONCEPT == ('SNOMED', NEW_CODE)


@pytest.mark.parametrize('spec', [LEGACY_TOXICITY_GRADE, CTCAE_GRADE_3])
def test_a_row_whose_concept_is_a_grade_still_answers(spec):
    _types()
    person = PersonFactory()
    concept = _concept(spec)
    ObservationFactory(
        person=person, observation_concept=concept,
        observation_source_value=concept.concept_code, observation_type_concept_id=32817,
        observation_date=date(2026, 1, 1), value_as_number=3,
    )

    # Legacy "toxicity grade" rows stay readable, and so does a CTCAE grade
    # named as one.
    assert refresh_patient_record(person).toxicity_grade == 3


def test_the_reviewed_finding_is_recognised_by_vocabulary_and_code():
    _types()
    person = PersonFactory()
    # The code is the reviewed one; the name is not the vocabulary's.
    renamed = ConceptFactory(
        concept_id=NEW_ID, concept_code=NEW_CODE, concept_name='CTCAE v5.0 grade',
        vocabulary=_snomed(),
        domain=DomainFactory(domain_id='Observation', domain_name='Observation'),
    )
    ObservationFactory(
        person=person, observation_concept=renamed,
        observation_source_value=IMPORTED_KEY, observation_type_concept_id=32817,
        observation_date=date(2026, 1, 1), value_as_number=2,
    )

    assert refresh_patient_record(person).toxicity_grade == 2


@pytest.mark.parametrize('name', [
    'Adverse event', 'Adverse event note', 'Vaccination adverse event',
    'Adverse event following complementary therapy', 'Recovering from adverse event',
    'Severity', 'Peripheral sensory neuropathy grade NCICTC',
])
def test_a_concept_that_is_no_grade_is_not_read(name):
    row = SimpleNamespace(observation_concept=SimpleNamespace(
        vocabulary_id='SNOMED', concept_code='999', concept_name=name))

    assert _is_toxicity_grade_row(row) is False


@pytest.mark.parametrize('name', [
    NEW_NAME, 'Common terminology criteria for adverse events grade 1',
    'Toxicity Grade', 'toxicity grade assessment',
])
def test_a_concept_that_is_a_grade_is_read(name):
    row = SimpleNamespace(observation_concept=SimpleNamespace(
        vocabulary_id='SNOMED', concept_code='999', concept_name=name))

    assert _is_toxicity_grade_row(row) is True


def test_a_generic_adverse_event_does_not_answer_the_grade():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    _imported_grade(person, date(2026, 1, 1), value=2, source=NEW_CODE)
    # Newer than the grade, and it carries a number: it is still no grade.
    adverse = _concept(GENERIC_ADVERSE_EVENT)
    ObservationFactory(
        person=person, observation_concept=adverse,
        observation_source_value=adverse.concept_code, observation_type_concept_id=32817,
        observation_date=date(2026, 2, 1), value_as_number=7,
    )

    assert refresh_patient_record(person).toxicity_grade == 2


def test_a_generic_adverse_event_alone_leaves_the_grade_empty():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    adverse = _concept(GENERIC_ADVERSE_EVENT)
    ObservationFactory(
        person=person, observation_concept=adverse,
        observation_source_value=adverse.concept_code, observation_type_concept_id=32817,
        observation_date=date(2026, 2, 1), value_as_number=7,
    )

    assert refresh_patient_record(person).toxicity_grade is None


def test_a_clear_reaches_the_rows_of_another_key():
    def row(pk, day, source):
        return SimpleNamespace(
            observation_id=pk, observation_date=day, observation_concept_id=NEW_ID,
            observation_source_value=source, value_source_value=None,
        )

    later = row(1, date(2026, 6, 2), IMPORTED_KEY)   # after the clear: a later answer
    own = row(4, CLEAR_DAY, NEW_CODE)               # the clear's key, same day, later id
    ahead = row(3, CLEAR_DAY, IMPORTED_KEY)         # another key, same day
    older = row(2, date(2026, 5, 1), IMPORTED_KEY)
    rows = [later, own, ahead, older]               # newest first, as the snapshot is
    clear = ('observation', (NEW_ID, NEW_CODE, None, None), CLEAR_DAY)

    # Under its own key the clear keeps its rule: a row that came later that
    # day is still an answer. Under another key the whole day is cleared.
    assert without_cleared_history(rows, 'observation') == [later, own, ahead, older]
    assert without_cleared_history(
        rows, 'observation', cross_clear=clear) == [later, own]
    # A clear in another table is no row's own key here, even with the same
    # concept and source value.
    in_measurements = ('measurement', (NEW_ID, NEW_CODE, None, None), CLEAR_DAY)
    assert without_cleared_history(
        rows, 'observation', cross_clear=in_measurements) == [later]


def test_a_patch_clear_hides_a_grade_imported_under_another_key():
    _mapping(status='approved', concept=_new_concept())
    _types()
    record, client = _patient_record()
    # Newer than anything the mapping's key holds: the row a refresh reads.
    _imported_grade(record.person, date(2026, 5, 1), value=4)

    _patient_patch(client, record, None)
    assert _clear_row(record.person, NEW_CODE).value_as_number is None

    # The clear is later than the imported grade, so the grade stays cleared.
    assert refresh_patient_record(record.person).toxicity_grade is None


def test_a_same_day_import_does_not_undo_the_clear():
    _mapping(status='approved', concept=_new_concept())
    _types()
    record, _client = _patient_record()
    _imported_grade(record.person, date(2026, 5, 1), value=4)
    _patient_patch(_client, record, None)
    # Filed after the clear, on its day. A same-day edit through the mapping
    # wins over an import, and a clear is such an edit.
    _imported_grade(record.person, CLEAR_DAY, value=3)

    assert refresh_patient_record(record.person).toxicity_grade is None


def test_a_grade_imported_after_the_clear_answers_the_field():
    _mapping(status='approved', concept=_new_concept())
    _types()
    record, client = _patient_record()
    _imported_grade(record.person, date(2026, 5, 1), value=4)
    _patient_patch(client, record, None)
    assert refresh_patient_record(record.person).toxicity_grade is None

    _imported_grade(record.person, date(2026, 6, 2), value=1)

    # A later real answer is not hidden by the earlier clear.
    assert refresh_patient_record(record.person).toxicity_grade == 1


def test_an_answer_entered_after_the_clear_wins_and_stays_the_patients():
    _mapping(status='approved', concept=_new_concept())
    _types()
    record, client = _patient_record()
    _imported_grade(record.person, date(2026, 5, 1), value=4)
    _patient_patch(client, record, None)
    _patient_patch(client, record, 2)

    assert refresh_patient_record(record.person).toxicity_grade == 2
    row = Observation.objects.get(person=record.person, observation_source_value=NEW_CODE)
    assert row.value_source_value != CLEAR_VALUE
    assert row.observation_type_concept_id == 32865


def test_a_clear_through_a_legacy_mapping_hides_an_older_ctcae_grade():
    _types()
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    # A mapping left at the old concept by migration 0395: its key is no grade
    # row, and its clear still has to reach the imported grades.
    _mapping(status='approved', concept=_old_concept(), concept_code=OLD_CODE)
    _imported_grade(person, date(2026, 5, 1), value=4)

    with patch('omop_core.services.omop_projection.timezone.localdate',
               return_value=CLEAR_DAY):
        _saved, _result = apply_patient_form_patch(person, {'toxicity_grade': None})
    assert _clear_row(person, OLD_CODE).value_as_number is None

    assert refresh_patient_record(person).toxicity_grade is None

    _imported_grade(person, date(2026, 6, 2), value=2)

    assert refresh_patient_record(person).toxicity_grade == 2


def test_a_clear_through_a_measurement_mapping_hides_an_older_ctcae_grade():
    _types()
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    mapping = _mapping(status='approved', concept=_new_concept())
    mapping.omop_table = 'Measurement'
    mapping.save()
    _imported_grade(person, date(2026, 5, 1), value=4)

    with patch('omop_core.services.omop_projection.timezone.localdate',
               return_value=CLEAR_DAY):
        _saved, _result = apply_patient_form_patch(person, {'toxicity_grade': None})
    marker = Measurement.objects.get(person=person, measurement_source_value=NEW_CODE)
    assert marker.value_source_value == CLEAR_VALUE

    # The clear is in another table than the grades it has to hide, and the
    # grade shares the clear's concept and source value.
    assert refresh_patient_record(person).toxicity_grade is None


def test_a_clear_hides_a_grade_sharing_its_key_in_another_table():
    _types()
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    mapping = _mapping(status='approved', concept=_new_concept())
    mapping.omop_table = 'Measurement'
    mapping.save()
    _imported_grade(person, date(2026, 5, 1), value=4, source=NEW_CODE)

    with patch('omop_core.services.omop_projection.timezone.localdate',
               return_value=CLEAR_DAY):
        _saved, _result = apply_patient_form_patch(person, {'toxicity_grade': None})
    assert Measurement.objects.get(
        person=person, measurement_source_value=NEW_CODE).value_source_value == CLEAR_VALUE

    assert refresh_patient_record(person).toxicity_grade is None


def test_a_clear_hides_a_grade_with_its_key_and_another_event_link():
    _mapping(status='approved', concept=_new_concept())
    _types()
    record, client = _patient_record()
    _imported_grade(record.person, date(2026, 5, 1), value=2, source=NEW_CODE)
    _patient_patch(client, record, None)
    # The same key as the clear, and dated earlier, but linked to another
    # encounter: the ordinary history filter keeps the two keys apart.
    imported = _imported_grade(record.person, date(2026, 4, 1), value=4, source=NEW_CODE)
    Observation.objects.filter(pk=imported.pk).update(observation_event_id=987654)

    assert refresh_patient_record(record.person).toxicity_grade is None


def _created_grade_field(name):
    """A created field that shares the grade concept, under a key of its own."""
    mapping = FieldConceptMapping.objects.create(
        field_name=name, concept=_new_concept(), vocabulary_id='SNOMED',
        concept_code=NEW_CODE, omop_table='Observation', source_value=f'custom:{name}',
        value_kind='number', status='approved',
    )
    return CustomPatientField.objects.create(
        field_name=name, display_name=name, tab='labs', field_type='number',
        mode='editable', mapping=mapping,
    )


def test_a_toxicity_clear_leaves_a_grade_field_of_its_own_in_place():
    _mapping(status='approved', concept=_new_concept())
    _types()
    record, client = _patient_record()
    _created_grade_field('worst_grade')
    # The created field's own answer, newer than the import: a newer import
    # would replace an entered value, as for any created field.
    ObservationFactory(
        person=record.person, observation_concept=_new_concept(),
        observation_source_value='custom:worst_grade', observation_type_concept_id=32817,
        observation_date=date(2026, 5, 20), value_as_number=3,
    )
    _imported_grade(record.person, date(2026, 5, 10), value=4)
    assert refresh_patient_record(record.person).custom_fields['worst_grade'] == 3

    _patient_patch(client, record, None)

    # The clear is later than both rows, and only the toxicity grade is its
    # field: the created field keeps its own answer under its own key.
    record = refresh_patient_record(record.person)
    assert record.toxicity_grade is None
    assert record.custom_fields['worst_grade'] == 3


def test_another_grade_fields_clear_does_not_clear_the_toxicity_grade():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    _created_grade_field('worst_grade')
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=date(2026, 5, 1), value_as_number=2,
    )
    # Clearing the created field in the editor writes this marker, under the
    # created field's own key.
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value='custom:worst_grade', observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_source_value=CLEAR_VALUE,
    )

    # A clear reaches other keys only for the field it was written through.
    assert refresh_patient_record(person).toxicity_grade == 2


def test_the_mapping_is_looked_up_only_where_a_clear_can_reach_a_grade():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    _imported_grade(person, date(2026, 5, 1), value=4)

    def mapping_queries(snapshot):
        with CaptureQueriesContext(connection) as captured:
            # One refresh asks the extractor and the curated pass.
            _latest_toxicity_observation(snapshot)
            _latest_toxicity_observation(snapshot)
        return [q for q in captured.captured_queries if 'field_concept_mapping' in q['sql']]

    assert not mapping_queries(_build_snapshot(person))

    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_source_value=CLEAR_VALUE,
    )
    snapshot = _build_snapshot(person)
    assert len(mapping_queries(snapshot)) == 1
    assert _latest_toxicity_observation(snapshot) is None


def test_an_unchanged_empty_grade_is_not_a_clear():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)

    # The shared form echoes the whole record on every save. A grade that was
    # already empty is not a clear anybody made.
    with patch('omop_core.services.omop_projection.timezone.localdate',
               return_value=CLEAR_DAY):
        apply_patient_form_patch(person, {'toxicity_grade': None})
    assert not Observation.objects.filter(
        person=person, value_source_value=CLEAR_VALUE).exists()

    # A grade the hospital files afterwards, dated before that save.
    _imported_grade(person, date(2026, 5, 1), value=4)

    assert refresh_patient_record(person).toxicity_grade == 4


def test_a_same_day_grade_under_the_mapping_key_after_the_clear_wins():
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_source_value=CLEAR_VALUE,
    )
    # A higher id on the same day, under the clear's own key: the ordinary
    # history rule keeps it, and the cross-key clear must not hide it.
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_as_number=3,
    )

    assert refresh_patient_record(person).toxicity_grade == 3


def test_a_clear_hides_the_other_event_link_grade_in_the_curated_reader():
    """A clear on the mapping key hides a grade under another event link, even
    when that hidden row is newer than the grade the extractor keeps."""
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_source_value=CLEAR_VALUE,
    )
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_as_number=3,
    )
    hidden = ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_as_number=4,
    )
    Observation.objects.filter(pk=hidden.pk).update(observation_event_id=987654)

    assert refresh_patient_record(person).toxicity_grade == 3


def test_a_same_day_measurement_grade_under_the_clear_key_stays():
    """A measurement-table mapping: the clear and a later same-day grade share
    the key, and the curated reader must keep the grade."""
    _types()
    person = PersonFactory()
    PatientRecord.objects.get_or_create(person=person)
    mapping = _mapping(status='approved', concept=_new_concept())
    mapping.omop_table = 'Measurement'
    mapping.save()
    MeasurementFactory(
        person=person, measurement_concept=_new_concept(),
        measurement_source_value=NEW_CODE, measurement_type_concept_id=32817,
        measurement_date=CLEAR_DAY, value_source_value=CLEAR_VALUE,
    )
    MeasurementFactory(
        person=person, measurement_concept=_new_concept(),
        measurement_source_value=NEW_CODE, measurement_type_concept_id=32817,
        measurement_date=CLEAR_DAY, value_as_number=3,
    )

    assert refresh_patient_record(person).toxicity_grade == 3


def test_a_toxicity_clear_does_not_refill_as_a_provisional_grade(settings):
    """A provisional grade under another event link sits behind the real clear:
    the provisional pass must not offer it as a proposal."""
    from omop_core.services import provisional_record
    settings.PROVISIONAL_DATA_ENABLED = True
    settings.CELERY_BROKER_URL = ''
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    record = PatientRecord.objects.get_or_create(person=person)[0]
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_source_value=CLEAR_VALUE,
    )
    proposed = ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_as_number=4, confidence=80,
    )
    Observation.objects.filter(pk=proposed.pk).update(observation_event_id=987654)

    values, _confidences = provisional_record.provisional_values(
        person, record, _build_snapshot(person))

    assert 'toxicity_grade' not in values


def test_a_clear_does_not_crash_on_a_provisional_measurement(settings):
    """A provisional measurement is not a grade row; the clear must not read
    observation fields from it (#3142 follow-up)."""
    from omop_core.services import provisional_record
    settings.PROVISIONAL_DATA_ENABLED = True
    settings.CELERY_BROKER_URL = ''
    _mapping(status='approved', concept=_new_concept())
    _types()
    person = PersonFactory()
    ObservationFactory(
        person=person, observation_concept=_new_concept(),
        observation_source_value=NEW_CODE, observation_type_concept_id=32817,
        observation_date=CLEAR_DAY, value_source_value=CLEAR_VALUE,
    )
    lab = MeasurementFactory(
        person=person, measurement_concept=_new_concept(),
        measurement_source_value='GLUCOSE', measurement_type_concept_id=32817,
        measurement_date=date(2026, 5, 1), value_as_number=90, confidence=80,
    )
    snapshot = _build_snapshot(person)

    kept = provisional_record._after_clears(
        snapshot, snapshot.provisional_measurements, 'measurement')

    assert [row.pk for row in kept] == [lab.pk]
