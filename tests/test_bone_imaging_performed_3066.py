"""``bone_imaging_result`` asks whether bone imaging was performed (#3066).

The SME decision: SNOMED 1343575007 "Imaging of skeletal system" (procedure).
Any performed procedure in its hierarchy answers Yes, imported or written by the
patient's own Yes; no procedure leaves the field unknown, never No; only the
patient's answer can be No. Migration 0403 re-points the mapping, keeps the
True answers as pending patient answers and clears the False defaults.
"""
import importlib
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.db import connection, migrations
from django.db.migrations.loader import MigrationLoader
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from omop_core.models import (
    Concept, ConceptAncestor, FieldConceptMapping, PatientRecord, ProcedureOccurrence,
    RecordRevision,
)
from omop_core.services.patient_record_service import (
    clear_descendant_cache, refresh_patient_record,
)
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal.models import Identity, PatientUser
from tests.conftest import FIELD_CURATION_FIXTURE
from tests.factories import (
    ConceptFactory, DomainFactory, PatientRecordFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

MIGRATION = '0403_bone_imaging_performed_3066'
UNKNOWN_MARKER_MIGRATION = '0405_bone_imaging_unknown_marker_3184'
FIELD = 'bone_imaging_result'
ROOT_CODE = '1343575007'
ROOT_ID = 1076439
CHILD_ID = 8_930_661     # a bone scan under the root
OTHER_ID = 8_930_662     # a chest X-ray, outside the hierarchy
OLD_CODE = '24646-7'
OLD_ID = 2100000012
EHR_TYPE = 32817
SELF_REPORT_TYPE = 32865


@pytest.fixture(autouse=True)
def _fresh_hierarchy():
    clear_descendant_cache()
    yield
    clear_descendant_cache()


def _concept(concept_id, code, vocabulary_id, name, domain_id, standard='S'):
    existing = Concept.objects.filter(pk=concept_id).first()
    if existing is not None:
        return existing
    return ConceptFactory(
        concept_id=concept_id, concept_code=code, concept_name=name,
        vocabulary=VocabularyFactory(vocabulary_id=vocabulary_id),
        domain=DomainFactory(domain_id=domain_id, domain_name=domain_id),
        standard_concept=standard,
    )


@pytest.fixture()
def concepts():
    _concept(EHR_TYPE, str(EHR_TYPE), 'Type Concept', 'EHR', 'Type Concept')
    _concept(SELF_REPORT_TYPE, str(SELF_REPORT_TYPE), 'Type Concept',
             'Patient self-reported', 'Type Concept')
    root = _concept(ROOT_ID, ROOT_CODE, 'SNOMED', 'Imaging of skeletal system', 'Procedure')
    child = _concept(CHILD_ID, '41747008', 'SNOMED', 'Bone scan', 'Procedure')
    other = _concept(OTHER_ID, '399208008', 'SNOMED', 'Plain chest X-ray', 'Procedure')
    old = _concept(OLD_ID, OLD_CODE, 'LOINC', 'Bone lesion XR study', 'Observation', standard=None)
    for concept in (root, child):
        ConceptAncestor.objects.get_or_create(
            ancestor_concept=root, descendant_concept=concept,
            defaults={'min_levels_of_separation': 0 if concept is root else 1,
                      'max_levels_of_separation': 0 if concept is root else 1},
        )
    return {'root': root, 'child': child, 'other': other, 'old': old}


def _stale_mapping(concepts):
    return FieldConceptMapping.objects.create(
        field_name=FIELD, concept=concepts['old'],
        vocabulary_id='LOINC', concept_code=OLD_CODE,
        unit='', omop_table='Observation', source_value='', value_kind='',
        status='proposed', provenance='system_generated',
        notes='Auto-proposed from field suggestion.',
    )


def _run(function, migration=MIGRATION):
    """Run a RunPython against historical models, as ``migrate`` does."""
    with override_settings(MIGRATION_MODULES={}):
        state = MigrationLoader(connection).project_state([('omop_core', migration)])
    module = importlib.import_module(f'omop_core.migrations.{migration}')
    getattr(module, function)(state.apps, SimpleNamespace(connection=connection))


def _correct(concepts, settings):
    settings.CELERY_BROKER_URL = ''
    _stale_mapping(concepts)
    _run('correct_mapping')


_next_pk = iter(range(9_300_000, 9_400_000))


def _procedure(person, concept, *, days_ago=3, erroneous=False):
    return ProcedureOccurrence.objects.create(
        procedure_occurrence_id=next(_next_pk), person=person,
        procedure_concept=concept,
        procedure_date=timezone.localdate() - timedelta(days=days_ago),
        procedure_type_concept_id=EHR_TYPE, procedure_source_value=concept.concept_code,
        is_erroneous=erroneous,
    )


def _patch(record, payload, *, shared_form=False):
    client = APIClient()
    client.force_authenticate(
        Identity.objects.create_user(email='bone-imaging-staff@example.test', is_staff=True))
    return client.patch(
        f'/api/v1/patient-records/{record.person_id}/', payload, format='json',
        **({'HTTP_X_PATIENT_FORM': '1'} if shared_form else {}),
    )


def _patient_patch(record, payload, *, shared_form=False):
    identity = Identity.objects.create_user(
        email=f'bone-imaging-patient-{record.pk}@example.test')
    PatientUser.objects.create(identity=identity, person=record.person)
    client = APIClient()
    client.force_authenticate(identity)
    return client.patch(
        f'/api/v1/patient-records/{record.person_id}/', payload, format='json',
        **({'HTTP_X_PATIENT_FORM': '1'} if shared_form else {}),
    )


def _answer_source_value():
    return 'patient-record:bone_imaging_result'


# -- The mapping ---------------------------------------------------------------


def test_migration_repoints_the_stale_proposal_to_the_procedure(concepts, settings):
    _correct(concepts, settings)

    row = FieldConceptMapping.objects.get(field_name=FIELD)
    assert (row.concept_id, row.vocabulary_id, row.concept_code) == (ROOT_ID, 'SNOMED', ROOT_CODE)
    assert (row.omop_table, row.value_kind, row.status) == ('Procedure', 'boolean', 'approved')
    assert row.provenance == 'migration 0403'
    assert '#3066' in row.notes


def test_migration_creates_the_row_an_instance_never_seeded(concepts, settings):
    settings.CELERY_BROKER_URL = ''
    _run('correct_mapping')

    row = FieldConceptMapping.objects.get(field_name=FIELD)
    assert (row.concept_id, row.status, row.omop_table) == (ROOT_ID, 'approved', 'Procedure')


def test_migration_leaves_a_rejection_and_a_curators_concept_alone(concepts, settings):
    settings.CELERY_BROKER_URL = ''
    row = _stale_mapping(concepts)
    row.status = 'rejected'
    row.save()
    _run('correct_mapping')
    assert FieldConceptMapping.objects.get(field_name=FIELD).concept_id == OLD_ID

    row.status = 'approved'
    row.concept = concepts['other']
    row.vocabulary_id, row.concept_code = 'SNOMED', '399208008'
    row.save()
    _run('correct_mapping')
    assert FieldConceptMapping.objects.get(field_name=FIELD).concept_id == OTHER_ID


def test_fixture_names_the_same_recipe_as_the_migration():
    module = importlib.import_module(f'omop_core.migrations.{MIGRATION}')
    rows = json.loads(FIELD_CURATION_FIXTURE.read_text())['mappings']
    row = next(r for r in rows if r['field_name'] == FIELD)
    assert row['concept_id'] == ROOT_ID
    assert (row['concept_vocabulary_id'], row['concept_code_resolved']) == module.NEW_PAIR
    assert (row['vocabulary_id'], row['concept_code']) == module.NEW_PAIR
    for key in ('omop_table', 'value_kind', 'source_value', 'status', 'provenance', 'notes'):
        assert row[key] == module.SPEC[key], key


def test_descriptor_projects_an_affirmative_only_procedure(concepts, settings):
    _correct(concepts, settings)

    entry = build_writable_field_descriptor()[FIELD]

    assert entry['writable'] is True
    assert entry['tri_state'] is True
    projection = entry['projection']
    assert projection['omop_table'] == 'procedure'
    assert projection['concept_id'] == ROOT_ID
    assert projection['affirmative_only'] is True
    assert projection['best_effort'] is True
    assert projection['retract_by_answer_key'] is True
    assert projection['source_value'] == 'patient-record:bone_imaging_result'

    from omop_core.services.patient_form import patient_form_descriptors
    assert patient_form_descriptors(build_writable_field_descriptor())[FIELD]['label'] == (
        'Bone imaging performed')


# -- Derivation ----------------------------------------------------------------


def test_an_imported_procedure_in_the_hierarchy_answers_yes(concepts):
    record = PatientRecordFactory()
    _procedure(record.person, concepts['child'])

    assert refresh_patient_record(record.person).bone_imaging_result is True


def test_the_root_procedure_itself_answers_yes(concepts):
    record = PatientRecordFactory()
    _procedure(record.person, concepts['root'])

    assert refresh_patient_record(record.person).bone_imaging_result is True


@pytest.mark.parametrize('kind', ['none', 'outside', 'erroneous', 'scheduled'])
def test_no_performed_bone_procedure_leaves_it_unknown_not_no(concepts, kind):
    record = PatientRecordFactory()
    if kind == 'outside':
        _procedure(record.person, concepts['other'])
    elif kind == 'erroneous':
        _procedure(record.person, concepts['child'], erroneous=True)
    elif kind == 'scheduled':
        _procedure(record.person, concepts['child'], days_ago=-7)

    assert refresh_patient_record(record.person).bone_imaging_result is None


def test_an_unloaded_hierarchy_leaves_it_unknown():
    record = PatientRecordFactory()

    assert refresh_patient_record(record.person).bone_imaging_result is None


def test_a_stale_default_false_is_cleared_by_the_refresh(concepts):
    record = PatientRecordFactory()
    PatientRecord.objects.filter(pk=record.pk).update(bone_imaging_result=False,
                                                      user_edited_fields=[])

    assert refresh_patient_record(record.person).bone_imaging_result is None


# -- The patient's answer ----------------------------------------------------


@pytest.mark.parametrize('shared_form', [False, True], ids=['native', 'shared-form'])
def test_a_yes_writes_the_procedure_and_reads_back(concepts, settings, shared_form):
    _correct(concepts, settings)
    record = PatientRecordFactory()

    response = _patch(record, {FIELD: True}, shared_form=shared_form)

    assert response.status_code == 200, response.data
    fact = ProcedureOccurrence.objects.get(person=record.person, is_erroneous=False)
    assert fact.procedure_concept_id == ROOT_ID
    refreshed = refresh_patient_record(record.person)
    assert refreshed.bone_imaging_result is True
    # The procedure backs the answer, so it is no longer pending.
    assert FIELD not in (refreshed.user_edited_fields or [])


@pytest.mark.parametrize('shared_form', [False, True], ids=['native', 'shared-form'])
def test_a_no_after_a_yes_withdraws_the_procedure_and_stays_no(concepts, settings, shared_form):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    assert _patch(record, {FIELD: True}, shared_form=shared_form).status_code == 200

    response = _patch(record, {FIELD: False}, shared_form=shared_form)

    assert response.status_code == 200, response.data
    assert not ProcedureOccurrence.objects.filter(
        person=record.person, is_erroneous=False).exists()
    refreshed = refresh_patient_record(record.person)
    assert refreshed.bone_imaging_result is False
    assert FIELD in refreshed.user_edited_fields


def test_a_no_writes_no_procedure(concepts, settings):
    _correct(concepts, settings)
    record = PatientRecordFactory()

    assert _patch(record, {FIELD: False}).status_code == 200

    assert not ProcedureOccurrence.objects.filter(person=record.person).exists()
    assert refresh_patient_record(record.person).bone_imaging_result is False


def test_a_staff_no_leaves_an_imported_root_coded_procedure_alone(concepts, settings):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    imported = _procedure(record.person, concepts['root'], days_ago=30)

    assert _patch(record, {FIELD: False}).status_code == 200

    imported.refresh_from_db()
    assert imported.is_erroneous is False


def test_the_answer_is_not_a_procedure_history_entry(concepts, settings):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    assert _patch(record, {FIELD: True}).status_code == 200
    assert ProcedureOccurrence.objects.filter(
        person=record.person, procedure_concept_id=ROOT_ID).exists()
    _procedure(record.person, concepts['child'])

    refreshed = refresh_patient_record(record.person)

    assert [item['concept_id'] for item in refreshed.prior_procedures] == [CHILD_ID]
    assert _patch(record, {FIELD: False}).status_code == 200
    refreshed = refresh_patient_record(record.person)
    assert [item['concept_id'] for item in refreshed.prior_procedures] == [CHILD_ID]


def test_the_legacy_fact_applier_refuses_the_occurrence_recipe(concepts, settings):
    from omop_core.models import Measurement, Observation
    from omop_core.services.field_write_service import apply_field_writes
    _correct(concepts, settings)
    record = PatientRecordFactory()

    result = apply_field_writes(record.person, {FIELD: True})

    assert FIELD in result.rejected
    assert FIELD not in result.applied
    assert not Measurement.objects.filter(person=record.person).exists()
    assert not Observation.objects.filter(person=record.person).exists()
    assert not ProcedureOccurrence.objects.filter(person=record.person).exists()


def test_the_editor_is_not_offered_what_the_fact_applier_refuses(concepts, settings):
    from omop_core.services.field_write_service import owned_writable_fields
    _correct(concepts, settings)

    assert FIELD not in owned_writable_fields()


@pytest.mark.parametrize('shared_form', [False, True], ids=['native', 'shared-form'])
def test_a_concept_derivation_cannot_read_keeps_the_answer_pending(concepts, settings, shared_form):
    settings.CELERY_BROKER_URL = ''
    # A curator's own approved procedure, outside the hierarchy the reader uses.
    FieldConceptMapping.objects.create(
        field_name=FIELD, concept=concepts['other'], vocabulary_id='SNOMED',
        concept_code='399208008', omop_table='Procedure', value_kind='boolean',
        status='approved', provenance='curator', notes='Local decision.',
    )
    assert 'projection' not in build_writable_field_descriptor()[FIELD]
    record = PatientRecordFactory()

    assert _patch(record, {FIELD: True}, shared_form=shared_form).status_code == 200

    assert not ProcedureOccurrence.objects.filter(person=record.person).exists()
    refreshed = refresh_patient_record(record.person)
    assert refreshed.bone_imaging_result is True
    assert FIELD in refreshed.user_edited_fields


def test_the_approval_backfill_does_not_project_a_carried_answer(concepts, settings):
    from omop_core.services.omop_projection import project_field_to_omop
    _correct(concepts, settings)
    record = PatientRecordFactory()
    PatientRecord.objects.filter(pk=record.pk).update(
        bone_imaging_result=True, user_edited_fields=[])
    _run('carry_answers')

    mapping = FieldConceptMapping.objects.get(field_name=FIELD)
    assert project_field_to_omop(mapping) == 0
    mapping.notes += ' (edited)'
    mapping.save()

    assert not ProcedureOccurrence.objects.filter(person=record.person).exists()
    record.refresh_from_db()
    assert record.bone_imaging_result is True
    assert FIELD in record.user_edited_fields


def test_a_scalar_fact_under_another_mapping_does_not_override_the_procedure(concepts, settings):
    from omop_core.models import Observation
    settings.CELERY_BROKER_URL = ''
    FieldConceptMapping.objects.create(
        field_name=FIELD, concept=concepts['old'], vocabulary_id='LOINC',
        concept_code=OLD_CODE, omop_table='Observation', value_kind='boolean',
        status='approved', provenance='curator', notes='Local decision.',
    )
    record = PatientRecordFactory()
    _procedure(record.person, concepts['child'])
    Observation.objects.create(
        observation_id=next(_next_pk), person=record.person, observation_concept=concepts['old'],
        observation_date=timezone.localdate(), observation_type_concept_id=EHR_TYPE,
        observation_source_value=OLD_CODE, value_as_number=0.0,
    )

    assert refresh_patient_record(record.person).bone_imaging_result is True


def test_the_curation_suggestion_names_a_writable_table():
    from omop_core.services.field_descriptor import get_all_field_descriptors
    from omop_core.services.write_descriptor import mapping_target_for
    suggestion = {row['field_name']: row for row in get_all_field_descriptors()}[FIELD]['suggestion']

    assert (suggestion['concept_code'], suggestion['vocabulary_id']) == (ROOT_CODE, 'SNOMED')
    assert mapping_target_for(suggestion['omop_table']) == 'procedure'


# -- Stored answers ------------------------------------------------------------


def test_migration_keeps_true_and_clears_false(concepts):
    kept = PatientRecordFactory()
    marked_false = PatientRecordFactory()
    default_false = PatientRecordFactory()
    unknown = PatientRecordFactory()
    PatientRecord.objects.filter(pk=kept.pk).update(
        bone_imaging_result=True, user_edited_fields=['tumor_stage'])
    PatientRecord.objects.filter(pk=marked_false.pk).update(
        bone_imaging_result=False, user_edited_fields=[FIELD, 'tumor_stage'])
    PatientRecord.objects.filter(pk=default_false.pk).update(
        bone_imaging_result=False, user_edited_fields=[])
    PatientRecord.objects.filter(pk=unknown.pk).update(
        bone_imaging_result=None, user_edited_fields=['tumor_stage'])

    _run('carry_answers')

    for record in (kept, marked_false, default_false, unknown):
        record.refresh_from_db()
    assert kept.bone_imaging_result is True
    assert kept.user_edited_fields == ['tumor_stage', FIELD]
    assert marked_false.bone_imaging_result is None
    assert marked_false.user_edited_fields == ['tumor_stage']
    assert default_false.bone_imaging_result is None
    assert default_false.user_edited_fields == []
    assert unknown.user_edited_fields == ['tumor_stage']


def test_a_carried_true_survives_the_refresh(concepts):
    record = PatientRecordFactory()
    PatientRecord.objects.filter(pk=record.pk).update(
        bone_imaging_result=True, user_edited_fields=[])
    _run('carry_answers')

    refreshed = refresh_patient_record(record.person)

    assert refreshed.bone_imaging_result is True
    assert FIELD in refreshed.user_edited_fields


def test_the_migration_reaches_the_single_cb_v2_leaf():
    with override_settings(MIGRATION_MODULES={}):
        graph = MigrationLoader(None).graph
    leaf, = graph.leaf_nodes('omop_core')
    assert ('omop_core', MIGRATION) in graph.forwards_plan(leaf)


# -- Review follow-ups (#3184) -------------------------------------------------


def test_a_yes_dated_on_the_clients_next_day_is_not_read_as_future(concepts, settings, monkeypatch):
    """A patient east of UTC saves on their day, which is the server's tomorrow."""
    _correct(concepts, settings)
    record = PatientRecordFactory()
    tomorrow = timezone.localdate() + timedelta(days=1)
    with monkeypatch.context() as patch:
        patch.setattr(timezone, 'localdate', lambda: tomorrow)
        # The shared form drops the pending marker as soon as the answer is
        # acknowledged, so nothing but the reader can bring the answer back.
        assert _patch(record, {FIELD: True}, shared_form=True).status_code == 200
    record.refresh_from_db()
    assert FIELD not in (record.user_edited_fields or [])

    fact = ProcedureOccurrence.objects.get(person=record.person, is_erroneous=False)
    assert fact.procedure_date == tomorrow
    # A refresh outside that request (a Celery worker, an ETL pass) runs on the
    # server's clock and must still read the answer.
    assert refresh_patient_record(record.person).bone_imaging_result is True


def test_the_answer_row_counts_even_dated_tomorrow(concepts):
    record = PatientRecordFactory()
    _procedure(record.person, concepts['child'], days_ago=-1)
    ProcedureOccurrence.objects.filter(person=record.person).update(
        procedure_source_value=_answer_source_value())

    assert refresh_patient_record(record.person).bone_imaging_result is True


def test_a_staff_no_withdraws_the_patients_yes(concepts, settings):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    assert _patient_patch(record, {FIELD: True}).status_code == 200
    assert ProcedureOccurrence.objects.filter(person=record.person, is_erroneous=False).exists()

    assert _patch(record, {FIELD: False}).status_code == 200

    assert not ProcedureOccurrence.objects.filter(
        person=record.person, is_erroneous=False).exists()
    assert ProcedureOccurrence.objects.filter(
        person=record.person, is_erroneous=True,
        procedure_source_value=_answer_source_value()).exists()


def test_a_patients_no_withdraws_the_staff_yes(concepts, settings):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    assert _patch(record, {FIELD: True}).status_code == 200

    assert _patient_patch(record, {FIELD: False}).status_code == 200

    assert not ProcedureOccurrence.objects.filter(
        person=record.person, is_erroneous=False).exists()


def test_a_no_never_withdraws_an_imported_procedure(concepts, settings):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    imported = _procedure(record.person, concepts['root'], days_ago=30)

    assert _patient_patch(record, {FIELD: False}).status_code == 200

    imported.refresh_from_db()
    assert imported.is_erroneous is False


def test_a_native_yes_is_acknowledged_so_a_shared_form_echo_writes_nothing(
        concepts, settings, monkeypatch):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    assert _patch(record, {FIELD: True}).status_code == 200
    record.refresh_from_db()
    # Both write paths agree: the procedure backs the answer, so it is not pending.
    assert FIELD not in (record.user_edited_fields or [])

    tomorrow = timezone.localdate() + timedelta(days=1)
    with monkeypatch.context() as patch:
        patch.setattr(timezone, 'localdate', lambda: tomorrow)
        response = _patch(record, {FIELD: True}, shared_form=True)

    assert response.status_code == 200, response.data
    assert ProcedureOccurrence.objects.filter(
        person=record.person, is_erroneous=False).count() == 1


def test_an_echo_of_a_derived_yes_writes_no_second_procedure(concepts, settings):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    _procedure(record.person, concepts['child'])
    assert refresh_patient_record(record.person).bone_imaging_result is True
    record.refresh_from_db()

    response = _patch(record, {FIELD: True}, shared_form=True)

    assert response.status_code == 200, response.data
    assert ProcedureOccurrence.objects.filter(person=record.person).count() == 1
    record.refresh_from_db()
    assert FIELD not in (record.user_edited_fields or [])


def test_an_echo_of_unknown_does_not_pin_the_field(concepts, settings):
    _correct(concepts, settings)
    record = PatientRecordFactory()

    assert _patch(record, {FIELD: None}, shared_form=True).status_code == 200

    record.refresh_from_db()
    assert FIELD not in (record.user_edited_fields or [])
    _procedure(record.person, concepts['child'])
    assert refresh_patient_record(record.person).bone_imaging_result is True


@pytest.mark.parametrize('shared_form', [False, True], ids=['native', 'shared-form'])
def test_an_explicit_unknown_withdraws_the_yes_and_adds_no_marker(concepts, settings, shared_form):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    assert _patch(record, {FIELD: True}, shared_form=shared_form).status_code == 200

    assert _patch(record, {FIELD: None}, shared_form=shared_form).status_code == 200

    assert not ProcedureOccurrence.objects.filter(
        person=record.person, is_erroneous=False).exists()
    refreshed = refresh_patient_record(record.person)
    assert refreshed.bone_imaging_result is None
    assert FIELD not in (refreshed.user_edited_fields or [])


@pytest.mark.parametrize('shared_form', [False, True], ids=['native', 'shared-form'])
def test_an_explicit_unknown_does_not_hide_an_imported_procedure(concepts, settings, shared_form):
    _correct(concepts, settings)
    record = PatientRecordFactory()
    _procedure(record.person, concepts['child'])
    assert refresh_patient_record(record.person).bone_imaging_result is True
    record.refresh_from_db()

    assert _patch(record, {FIELD: None}, shared_form=shared_form).status_code == 200

    record.refresh_from_db()
    assert FIELD not in (record.user_edited_fields or [])
    # Unknown means no evidence, so the recorded procedure still answers the field.
    assert refresh_patient_record(record.person).bone_imaging_result is True


def test_the_migration_records_a_cleared_answer_in_the_history():
    marked_false = PatientRecordFactory()
    default_false = PatientRecordFactory()
    PatientRecord.objects.filter(pk=marked_false.pk).update(
        bone_imaging_result=False, user_edited_fields=[FIELD])
    PatientRecord.objects.filter(pk=default_false.pk).update(
        bone_imaging_result=False, user_edited_fields=[])

    _run('carry_answers')

    revision = RecordRevision.objects.get(patient_record_id=marked_false.pk, field=FIELD)
    assert (revision.old_value, revision.new_value) == ('False', None)
    assert revision.changed_by == 'migration:0403'
    # The column's old default was never an answer: no history row for it.
    assert not RecordRevision.objects.filter(patient_record_id=default_false.pk, field=FIELD).exists()


def test_the_migration_records_an_authored_no_whose_marker_was_cleared():
    """A No that projected successfully has no marker; its history is the trace."""
    record = PatientRecordFactory()
    PatientRecord.objects.filter(pk=record.pk).update(
        bone_imaging_result=False, user_edited_fields=[])
    RecordRevision.objects.create(
        patient_record_id=record.pk, field=FIELD, changed_by='42',
        old_value='True', new_value='False')

    _run('carry_answers')

    revision = RecordRevision.objects.get(
        patient_record_id=record.pk, field=FIELD, changed_by='migration:0403')
    assert (revision.old_value, revision.new_value) == ('False', None)


def test_the_migration_ignores_a_no_the_patient_corrected_to_yes():
    """Only the latest revision describes the current False."""
    record = PatientRecordFactory()
    PatientRecord.objects.filter(pk=record.pk).update(
        bone_imaging_result=False, user_edited_fields=[])
    for old, new in (('True', 'False'), ('False', 'True')):
        RecordRevision.objects.create(
            patient_record_id=record.pk, field=FIELD, changed_by='42',
            old_value=old, new_value=new)

    _run('carry_answers')

    assert not RecordRevision.objects.filter(
        patient_record_id=record.pk, changed_by='migration:0403').exists()


def test_the_migration_orders_revisions_by_time_not_id():
    """A copied patient keeps changed_at but gets ids newest-first."""
    record = PatientRecordFactory()
    PatientRecord.objects.filter(pk=record.pk).update(
        bone_imaging_result=False, user_edited_fields=[])
    # The newer answer is inserted first, so it has the lower id while the
    # older one keeps the older timestamp: id order alone would pick the Yes.
    newer_no = RecordRevision.objects.create(
        patient_record_id=record.pk, field=FIELD, changed_by='42',
        old_value='True', new_value='False')
    older_yes = RecordRevision.objects.create(
        patient_record_id=record.pk, field=FIELD, changed_by='42',
        old_value='False', new_value='True')
    RecordRevision.objects.filter(pk=newer_no.pk).update(changed_at=timezone.now())
    RecordRevision.objects.filter(pk=older_yes.pk).update(
        changed_at=timezone.now() - timedelta(days=1))

    _run('carry_answers')

    assert RecordRevision.objects.filter(
        patient_record_id=record.pk, changed_by='migration:0403').exists()


def test_the_reverse_refuses_once_an_answer_exists():
    record = PatientRecordFactory()
    PatientRecord.objects.filter(pk=record.pk).update(
        bone_imaging_result=True, user_edited_fields=[FIELD])

    with pytest.raises(RuntimeError, match='Refusing'):
        _run('refuse_reverse')


def test_the_reverse_is_safe_with_no_answers():
    PatientRecordFactory()

    _run('refuse_reverse')  # does not raise


def test_the_reverse_is_wired_to_the_migration():
    module = importlib.import_module(f'omop_core.migrations.{MIGRATION}')
    reverses = [op.reverse_code for op in module.Migration.operations
                if isinstance(op, migrations.RunPython)]

    assert reverses == [migrations.RunPython.noop, module.refuse_reverse]


@pytest.mark.parametrize('shared_form', [False, True], ids=['native', 'shared-form'])
@pytest.mark.parametrize('answer, pending', [(False, True), (None, False)], ids=['no', 'unknown'])
def test_an_answer_still_withdraws_after_the_mapping_moves_away(
        concepts, settings, shared_form, answer, pending):
    """Creating a procedure needs the mapping; cleaning up one already written does not."""
    _correct(concepts, settings)
    record = PatientRecordFactory()
    assert _patch(record, {FIELD: True}, shared_form=shared_form).status_code == 200
    mapping = FieldConceptMapping.objects.get(field_name=FIELD)
    mapping.concept = concepts['other']
    mapping.concept_code = '399208008'
    mapping.save()
    assert 'projection' not in build_writable_field_descriptor()[FIELD]

    response = _patch(record, {FIELD: answer}, shared_form=shared_form)

    assert response.status_code == 200, response.data
    assert not ProcedureOccurrence.objects.filter(
        person=record.person, is_erroneous=False).exists()
    record.refresh_from_db()
    assert (FIELD in (record.user_edited_fields or [])) is pending


def test_the_unknown_marker_migration_releases_only_an_unknown_answer(concepts):
    unknown = PatientRecordFactory()
    no = PatientRecordFactory()
    yes = PatientRecordFactory()
    # An old marker cannot tell a real Unknown answer from one added without
    # an answer, so the migration leaves the procedure rows alone.
    answer = _procedure(unknown.person, concepts['root'])
    ProcedureOccurrence.objects.filter(pk=answer.pk).update(
        procedure_source_value=_answer_source_value())
    imported = _procedure(unknown.person, concepts['child'])
    PatientRecord.objects.filter(pk=unknown.pk).update(
        bone_imaging_result=None, user_edited_fields=[FIELD, 'tumor_stage'],
        derivation_version=52)
    PatientRecord.objects.filter(pk=no.pk).update(
        bone_imaging_result=False, user_edited_fields=[FIELD], derivation_version=52)
    PatientRecord.objects.filter(pk=yes.pk).update(
        bone_imaging_result=True, user_edited_fields=[FIELD], derivation_version=52)

    _run('release_unknown_markers', migration=UNKNOWN_MARKER_MIGRATION)

    for record in (unknown, no, yes):
        record.refresh_from_db()
    answer.refresh_from_db()
    imported.refresh_from_db()
    assert unknown.user_edited_fields == ['tumor_stage']
    assert no.user_edited_fields == [FIELD]
    assert yes.user_edited_fields == [FIELD]
    assert answer.is_erroneous is False
    assert imported.is_erroneous is False
    # The released record is re-derived by the default backfill cohort.
    assert unknown.derivation_version == 0
    assert no.derivation_version == 52
    assert refresh_patient_record(unknown.person).bone_imaging_result is True


def test_a_second_read_of_the_hierarchy_costs_no_query(concepts, django_assert_num_queries):
    from omop_core.services.patient_record_service import (
        _build_snapshot, _get_performed_procedure_data,
    )
    record = PatientRecordFactory()
    _procedure(record.person, concepts['child'])
    snapshot = _build_snapshot(record.person)
    assert _get_performed_procedure_data(record.person, snapshot)[FIELD] is True

    with django_assert_num_queries(0):
        assert _get_performed_procedure_data(record.person, snapshot)[FIELD] is True
