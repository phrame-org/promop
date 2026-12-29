"""Lifestyle / self-assessment concepts (#3070, cancerbot#5925).

Five PatientRecord answers used to have no writable concept: the three LOINC
codes their recipes named (``75985-6``, ``75618-3``, ``74204-0``) are not in the
vocabulary, so migration 0160 skipped them, and the tobacco and concomitant
answers had none at all. Migration 0410 points them at the reviewed concepts and
mints ``hko:concomitant-medication``.

The negated columns write the *presence* answer their concept names; the reader
inverts it back. These tests pin that boundary in both directions, because
writing the stored value unchanged would store the opposite of what the patient
answered, and nothing on the record would show it.
"""
import importlib
from datetime import date

import pytest
from django.apps import apps as global_apps

from omop_core.models import Concept, FieldConceptMapping, Observation, PatientRecord
from omop_core.services.omop_projection import CLEAR_VALUE
from omop_core.services.field_write_service import apply_field_writes
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.write_descriptor import build_writable_field_descriptor
from tests.factories import (
    ConceptFactory,
    PatientRecordFactory,
    PersonFactory,
    VocabularyFactory,
)

pytestmark = pytest.mark.django_db

#: field, vocabulary, concept code — the SME decision in promop#3070. The
#: issue names the concepts by OMOP concept id; the mapping keys the fact by the
#: vocabulary code, which is what these are.
REVIEWED = (
    ('consent_capability', 'SNOMED', '405627000'),
    ('no_mental_health_disorder_status', 'SNOMED', '74732009'),
    ('no_substance_use_status', 'SNOMED', '424848002'),
    ('no_tobacco_use_status', 'SNOMED', '110483000'),
    ('no_concomitant_medication_status', 'phrame-observation', 'hko:concomitant-medication'),
)

LEGACY_CODES = ('75985-6', '75618-3', '74204-0')

#: code → (field, field value that means "the concept applies", stored answer).
#: The last element is the fact's ``value_as_string``: the four ``no_*`` fields
#: store the negation, so "the concept applies" is stored as ``True``.
POLARITY = (
    ('424848002', 'no_substance_use_status', False, 'True'),
    ('74732009', 'no_mental_health_disorder_status', False, 'True'),
    ('110483000', 'no_tobacco_use_status', False, 'True'),
    ('hko:concomitant-medication', 'no_concomitant_medication_status', False, 'True'),
    ('405627000', 'consent_capability', False, 'False'),
)


def _type_concepts():
    ConceptFactory(concept_id=32865, concept_code='PT-SELF-REPORT',
                   concept_name='Patient self-report',
                   vocabulary=VocabularyFactory(vocabulary_id='Type Concept'))
    ConceptFactory(concept_id=32817, concept_code='OMOP4976890', concept_name='EHR',
                   vocabulary=VocabularyFactory(vocabulary_id='Type Concept'))


def _standard_concepts():
    snomed = VocabularyFactory(vocabulary_id='SNOMED')
    return {
        code: ConceptFactory(vocabulary=snomed, concept_code=code, concept_name=name)
        for code, name in (
            ('405627000', 'Self consent'),
            ('74732009', 'Mental disorder'),
            ('424848002', 'Recreational drug user'),
            ('110483000', 'Tobacco user'),
        )
    }


def _run_seed():
    migration = importlib.import_module(
        'omop_core.migrations.0410_lifestyle_self_assessment_3070',
    )
    migration.seed_lifestyle_mappings(global_apps, None)


def test_seed_points_every_field_at_its_reviewed_concept():
    _type_concepts()
    concepts = _standard_concepts()

    _run_seed()

    rows = {
        row.field_name: row
        for row in FieldConceptMapping.objects.filter(status='approved')
    }
    for field, vocabulary, code in REVIEWED:
        row = rows[field]
        assert (row.vocabulary_id, row.concept_code) == (vocabulary, code)
        assert row.omop_table == 'observation'
        assert row.value_kind == 'boolean'
        assert row.type_concept_id == 32817
        assert row.source_value == code
    for code, concept in concepts.items():
        assert rows[[f for f, _v, c in REVIEWED if c == code][0]].concept_id == concept.concept_id

    minted = Concept.objects.get(concept_code='hko:concomitant-medication')
    assert minted.vocabulary_id == 'phrame-observation'
    assert minted.domain_id == 'Observation'
    assert rows['no_concomitant_medication_status'].concept_id == minted.concept_id


def test_seed_uses_no_legacy_code_and_is_idempotent():
    _type_concepts()
    _standard_concepts()

    _run_seed()
    snapshot = dict(FieldConceptMapping.objects.values_list('field_name', 'concept_code'))
    _run_seed()

    assert dict(FieldConceptMapping.objects.values_list('field_name', 'concept_code')) == snapshot
    assert not set(snapshot.values()) & set(LEGACY_CODES)
    assert Concept.objects.filter(concept_code='hko:concomitant-medication').count() == 1


def test_seeded_mappings_make_the_fields_writable():
    _type_concepts()
    concepts = _standard_concepts()

    _run_seed()

    descriptor = build_writable_field_descriptor()
    entry = descriptor['no_mental_health_disorder_status']
    assert entry['writable'] is True
    assert entry['projection']['concept_id'] == concepts['74732009'].concept_id
    assert entry['projection']['source_value'] == '74732009'
    assert entry['projection']['omop_table'] == 'observation'


@pytest.mark.parametrize(('code', 'field', 'answer', 'stored'), POLARITY)
def test_a_write_stores_the_concept_answer_and_reads_back(code, field, answer, stored):
    _type_concepts()
    _standard_concepts()
    _run_seed()
    person = PersonFactory()
    PatientRecordFactory(person=person)
    today = date(2026, 12, 14)

    result = apply_field_writes(person, {field: answer}, today=today)

    assert field in result.applied, result.rejected
    fact = Observation.objects.get(person=person, observation_date=today)
    assert fact.observation_source_value == code
    assert fact.value_as_string == stored
    assert getattr(refresh_patient_record(person), field) is answer


def test_consent_true_is_a_self_consent_yes():
    """405627000 is direct polarity: Yes says consent is the patient's own."""
    _type_concepts()
    _standard_concepts()
    _run_seed()
    person = PersonFactory()
    PatientRecordFactory(person=person)
    today = date(2026, 12, 14)

    apply_field_writes(person, {'consent_capability': True}, today=today)

    assert Observation.objects.get(person=person).value_as_string == 'True'
    assert refresh_patient_record(person).consent_capability is True


def test_a_legacy_coded_fact_still_reads_through_its_alias():
    """An import that wrote an invalid LOINC answer is not silently dropped."""
    person = PersonFactory()
    PatientRecordFactory(person=person)
    concept = ConceptFactory(concept_code='74204-0', concept_name='Non-prescription drug use')
    Observation.objects.create(
        observation_id=1,
        person=person,
        observation_concept=concept,
        observation_date=date(2026, 1, 1),
        observation_type_concept_id=32817,
        observation_source_value='74204-0',
        value_as_string='no',
    )

    assert refresh_patient_record(person).no_substance_use_status is True


def test_smoking_status_does_not_answer_the_tobacco_flag():
    """The categorical LOINC 72166-2 writer is not "current tobacco use"."""
    from tests.factories import MeasurementFactory

    person = PersonFactory()
    PatientRecordFactory(person=person)
    concept = ConceptFactory(concept_code='72166-2', concept_name='Smoking status')
    MeasurementFactory(
        person=person,
        measurement_concept=concept,
        measurement_date=date(2026, 1, 1),
        measurement_source_value='72166-2',
        value_as_string='Current smoker',
    )

    record = refresh_patient_record(person)

    assert record.smoking_status == 'Current smoker'
    assert record.no_tobacco_use_status is None


def test_the_reviewed_tobacco_answer_outranks_the_legacy_smoking_questionnaire():
    """72166-2 answers written by the old questionnaire feed the flag; the
    reviewed fact decides when both exist (#3070)."""
    _type_concepts()
    person = PersonFactory()
    PatientRecordFactory(person=person)
    smoking = ConceptFactory(concept_code='72166-2', concept_name='Smoking status')
    current = ConceptFactory(
        concept_code='LA18976-3', concept_name='Current smoker',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC'),
    )
    tobacco_user = ConceptFactory(
        concept_code='110483000', concept_name='Tobacco user',
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'),
    )
    Observation.objects.create(
        observation_id=1, person=person, observation_concept=smoking,
        observation_date=date(2026, 1, 1), observation_type_concept_id=32817,
        observation_source_value='72166-2', value_as_concept=current,
    )
    Observation.objects.create(
        observation_id=2, person=person, observation_concept=tobacco_user,
        observation_date=date(2026, 2, 1), observation_type_concept_id=32865,
        observation_source_value='110483000', value_as_string='False',
    )

    assert refresh_patient_record(person).no_tobacco_use_status is True


def test_seed_keeps_the_row_when_the_vocabulary_has_not_loaded():
    """A fresh instance migrates before Athena; resolution fills the FK later."""
    _type_concepts()

    _run_seed()

    row = FieldConceptMapping.objects.get(field_name='no_substance_use_status')
    assert row.concept_id is None
    assert (row.vocabulary_id, row.concept_code) == ('SNOMED', '424848002')
    assert row.status == 'approved'
    assert row.source_value == '424848002'
    # The descriptor cannot project without the concept, but the field is not
    # a candidate for a later fallback write either.
    assert 'no_substance_use_status' not in {
        field for field, entry in build_writable_field_descriptor().items()
        if entry.get('projection')
    }


def test_resolution_attaches_the_concept_after_the_vocabulary_loads():
    from omop_core.services.field_concept_resolution import resolve_field_concept_mappings

    _type_concepts()
    _run_seed()
    concepts = _standard_concepts()

    resolve_field_concept_mappings()

    row = FieldConceptMapping.objects.get(field_name='no_substance_use_status')
    assert row.concept_id == concepts['424848002'].concept_id
    entry = build_writable_field_descriptor()['no_substance_use_status']
    assert entry['projection']['concept_id'] == concepts['424848002'].concept_id


def test_seed_does_not_overwrite_a_rejected_local_decision():
    _type_concepts()
    concepts = _standard_concepts()
    FieldConceptMapping.objects.create(
        field_name='no_tobacco_use_status', concept=concepts['110483000'],
        vocabulary_id='SNOMED', concept_code='110483000',
        omop_table='observation', source_value='110483000',
        value_kind='boolean', status='rejected',
    )

    _run_seed()

    row = FieldConceptMapping.objects.get(field_name='no_tobacco_use_status')
    assert row.status == 'rejected'


def test_the_descriptor_carries_the_write_polarity():
    _type_concepts()
    _standard_concepts()

    _run_seed()

    descriptor = build_writable_field_descriptor()
    for field, _vocab, _code in REVIEWED:
        expected = 'direct' if field == 'consent_capability' else 'inverse'
        assert descriptor[field]['polarity'] == expected, field


def test_a_cleared_tobacco_answer_supersedes_the_questionnaire():
    """The newest reviewed row means unknown, even with an older smoking answer."""
    _type_concepts()
    person = PersonFactory()
    PatientRecordFactory(person=person)
    smoking = ConceptFactory(concept_code='72166-2', concept_name='Smoking status')
    current = ConceptFactory(
        concept_code='LA18976-3', concept_name='Current smoker',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC'),
    )
    tobacco_user = ConceptFactory(
        concept_code='110483000', concept_name='Tobacco user',
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'),
    )
    Observation.objects.create(
        observation_id=1, person=person, observation_concept=smoking,
        observation_date=date(2026, 1, 1), observation_type_concept_id=32817,
        observation_source_value='72166-2', value_as_concept=current,
    )
    Observation.objects.create(
        observation_id=2, person=person, observation_concept=tobacco_user,
        observation_date=date(2026, 2, 1), observation_type_concept_id=32865,
        observation_source_value='110483000', value_as_string='',
    )

    assert refresh_patient_record(person).no_tobacco_use_status is None


def test_the_legacy_tobacco_audit_sees_the_reviewed_fact_as_support():
    """The repair must not clear an answer a reviewed 110483000 fact supports."""
    from io import StringIO

    from django.core.management import call_command

    person = PersonFactory()
    PatientRecordFactory(person=person, no_tobacco_use_status=True)
    concept = ConceptFactory(
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'),
        concept_code='110483000', concept_name='Tobacco user',
    )
    Observation.objects.create(
        observation_id=1, person=person, observation_concept=concept,
        observation_date=date(2026, 2, 1), observation_type_concept_id=32817,
        observation_source_value='110483000', value_as_string='False',
    )

    out = StringIO()
    call_command('audit_legacy_pregnancy_tobacco', stdout=out)

    assert 'unattributed_true' not in out.getvalue()


@pytest.mark.parametrize('table', ['observation', 'measurement'])
def test_a_real_tobacco_clear_suppresses_the_questionnaire(table):
    """A tombstone is a reviewed answer: it keeps the older 72166-2 answer out."""
    _type_concepts()
    person = PersonFactory()
    PatientRecordFactory(person=person)
    smoking = ConceptFactory(
        concept_code='72166-2', concept_name='Smoking status',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC'),
    )
    current = ConceptFactory(
        concept_code='LA18976-3', concept_name='Current smoker',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC'),
    )
    tobacco_user = ConceptFactory(
        concept_code='110483000', concept_name='Tobacco user',
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'),
    )
    Observation.objects.create(
        observation_id=1, person=person, observation_concept=smoking,
        observation_date=date(2026, 1, 1), observation_type_concept_id=32817,
        observation_source_value='72166-2', value_as_concept=current,
    )
    if table == 'observation':
        Observation.objects.create(
            observation_id=2, person=person, observation_concept=tobacco_user,
            observation_date=date(2026, 2, 1), observation_type_concept_id=32865,
            observation_source_value='110483000', value_source_value=CLEAR_VALUE,
        )
    else:
        from tests.factories import MeasurementFactory
        MeasurementFactory(
            person=person, measurement_concept=tobacco_user,
            measurement_date=date(2026, 2, 1), measurement_source_value='110483000',
            value_source_value=CLEAR_VALUE,
        )

    record = refresh_patient_record(person)

    assert record.no_tobacco_use_status is None
    assert record.tobacco_use_details is None


def test_a_real_clear_still_hides_an_older_provisional_tobacco_answer():
    """The provisional pass must not propose an answer a newer real clear removed,
    even when the proposed row is filed under another source key."""
    from omop_core.services.patient_record_service import (
        _build_snapshot, _get_assertion_data,
    )
    from omop_core.services.provisional_record import _view
    from omop_core.signals import suppress_patient_record_refresh

    _type_concepts()
    person = PersonFactory()
    PatientRecordFactory(person=person)
    tobacco_user = ConceptFactory(
        concept_code='110483000', concept_name='Tobacco user',
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'),
    )
    with suppress_patient_record_refresh():
        Observation.objects.create(
            observation_id=1, person=person, observation_concept=tobacco_user,
            observation_date=date(2026, 3, 1), observation_type_concept_id=32865,
            observation_source_value='110483000', value_source_value=CLEAR_VALUE,
        )
        Observation.objects.create(
            observation_id=2, person=person, observation_concept=tobacco_user,
            observation_date=date(2026, 2, 1), observation_type_concept_id=32865,
            observation_source_value='HOSP-TOBACCO', value_as_string='True',
            confidence=60,
        )

    snapshot = _build_snapshot(person)
    view = _view(snapshot, snapshot.provisional_measurements,
                 snapshot.provisional_observations)

    assert _get_assertion_data(person, view).get('no_tobacco_use_status') is None


def test_a_created_fields_clear_does_not_hide_the_reviewed_tobacco_answer():
    """A created field may share the concept; its own key is not tobacco's."""
    from omop_core.services.patient_record_service import (
        _build_snapshot, _get_assertion_data,
    )
    from omop_core.services.provisional_record import _view
    from omop_core.signals import suppress_patient_record_refresh

    _type_concepts()
    person = PersonFactory()
    PatientRecordFactory(person=person)
    tobacco_user = ConceptFactory(
        concept_code='110483000', concept_name='Tobacco user',
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'),
    )
    with suppress_patient_record_refresh():
        Observation.objects.create(
            observation_id=1, person=person, observation_concept=tobacco_user,
            observation_date=date(2026, 3, 1), observation_type_concept_id=32865,
            observation_source_value='custom:team_tobacco_note',
            value_source_value=CLEAR_VALUE,
        )
        Observation.objects.create(
            observation_id=2, person=person, observation_concept=tobacco_user,
            observation_date=date(2026, 2, 1), observation_type_concept_id=32865,
            observation_source_value='HOSP-TOBACCO', value_as_string='True',
            confidence=60,
        )

    snapshot = _build_snapshot(person)
    view = _view(snapshot, snapshot.provisional_measurements,
                 snapshot.provisional_observations)

    # The proposed row carries the presence answer ("uses tobacco"); the record
    # stores its negation. A custom clear that leaked in would return None.
    assert _get_assertion_data(person, view).get('no_tobacco_use_status') is False


@pytest.mark.parametrize('value', [CLEAR_VALUE, 'maybe'])
def test_a_concomitant_clear_or_unusable_assertion_releases_the_legacy_answer(value):
    _type_concepts()
    concept = ConceptFactory(
        vocabulary=VocabularyFactory(vocabulary_id='phrame-observation'),
        concept_code='hko:concomitant-medication',
        concept_name='Concomitant medication',
    )
    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_concomitant_medication_status=True,
        legacy_preserved_fields=['no_concomitant_medication_status'],
    )
    Observation.objects.create(
        observation_id=1, person=person, observation_concept=concept,
        observation_date=date(2026, 2, 1), observation_type_concept_id=32817,
        observation_source_value='hko:concomitant-medication',
        value_as_string=None if value == CLEAR_VALUE else value,
        value_source_value=value,
    )

    record = refresh_patient_record(person)

    assert record.no_concomitant_medication_status is None
    assert record.legacy_preserved_fields == []


def test_a_reviewed_clear_hides_an_older_imported_answer_in_the_other_table():
    """A clear written through the reviewed key also retires an older imported
    Measurement under the same concept."""
    from tests.factories import MeasurementFactory

    _type_concepts()
    concept = ConceptFactory(
        concept_code='405627000', concept_name='Self consent',
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'),
    )
    person = PersonFactory()
    PatientRecordFactory(person=person)
    MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value='405627000', measurement_date=date(2026, 1, 1),
        value_as_number=1,
    )
    Observation.objects.create(
        observation_id=1, person=person, observation_concept=concept,
        observation_date=date(2026, 2, 1), observation_type_concept_id=32865,
        observation_source_value='405627000', value_source_value=CLEAR_VALUE,
    )

    assert refresh_patient_record(person).consent_capability is None

    Observation.objects.create(
        observation_id=2, person=person, observation_concept=concept,
        observation_date=date(2026, 3, 1), observation_type_concept_id=32865,
        observation_source_value='405627000', value_as_string='True',
    )
    assert refresh_patient_record(person).consent_capability is True


def test_the_native_patch_releases_the_legacy_answer():
    from patient_portal.models import Identity
    from rest_framework.test import APIClient

    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_concomitant_medication_status=True,
        legacy_preserved_fields=['no_concomitant_medication_status'],
    )
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(
        email='legacy-concomitant@example.test', is_staff=True))

    response = client.patch(
        f'/api/v1/patient-records/{person.person_id}/',
        {'no_concomitant_medication_status': False}, format='json')

    assert response.status_code == 200, response.content
    record = PatientRecord.objects.get(person=person)
    assert record.no_concomitant_medication_status is False
    assert record.legacy_preserved_fields == []
    assert refresh_patient_record(person).no_concomitant_medication_status is False


def test_a_newer_reviewed_tobacco_answer_wins_over_an_older_clear():
    _type_concepts()
    person = PersonFactory()
    PatientRecordFactory(person=person)
    tobacco_user = ConceptFactory(
        concept_code='110483000', concept_name='Tobacco user',
        vocabulary=VocabularyFactory(vocabulary_id='SNOMED'),
    )
    Observation.objects.create(
        observation_id=1, person=person, observation_concept=tobacco_user,
        observation_date=date(2026, 1, 1), observation_type_concept_id=32865,
        observation_source_value='110483000', value_source_value=CLEAR_VALUE,
    )
    Observation.objects.create(
        observation_id=2, person=person, observation_concept=tobacco_user,
        observation_date=date(2026, 2, 1), observation_type_concept_id=32865,
        observation_source_value='110483000', value_as_string='True',
    )

    assert refresh_patient_record(person).no_tobacco_use_status is False


def test_a_legacy_concomitant_answer_survives_repeated_refreshes_without_becoming_pending():
    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_concomitant_medication_status=True,
        legacy_preserved_fields=['no_concomitant_medication_status'],
    )

    first = refresh_patient_record(person)
    second = refresh_patient_record(person)

    assert first.no_concomitant_medication_status is True
    assert second.no_concomitant_medication_status is True
    assert second.user_edited_fields == []
    assert second.legacy_preserved_fields == ['no_concomitant_medication_status']


def test_a_reviewed_concomitant_fact_supersedes_the_legacy_answer():
    _type_concepts()
    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_concomitant_medication_status=True,
        legacy_preserved_fields=['no_concomitant_medication_status'],
    )
    concept = ConceptFactory(
        vocabulary=VocabularyFactory(vocabulary_id='phrame-observation'),
        concept_code='hko:concomitant-medication',
        concept_name='Concomitant medication',
    )
    Observation.objects.create(
        observation_id=1, person=person, observation_concept=concept,
        observation_date=date(2026, 2, 1), observation_type_concept_id=32817,
        observation_source_value='hko:concomitant-medication',
        value_as_string='True',
    )

    record = refresh_patient_record(person)

    assert record.no_concomitant_medication_status is False
    assert record.legacy_preserved_fields == []


def test_a_pending_concomitant_edit_is_not_overwritten_by_the_legacy_answer():
    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_concomitant_medication_status=True,
        user_edited_fields=['no_concomitant_medication_status'],
        legacy_preserved_fields=['no_concomitant_medication_status'],
    )
    record = refresh_patient_record(person)
    record.no_concomitant_medication_status = False
    record.user_edited_fields = ['no_concomitant_medication_status']
    record.save(update_fields=['no_concomitant_medication_status', 'user_edited_fields'])

    refreshed = refresh_patient_record(person)

    assert refreshed.no_concomitant_medication_status is False
    assert refreshed.user_edited_fields == ['no_concomitant_medication_status']
    assert refreshed.legacy_preserved_fields == []


def test_an_authored_clear_releases_the_legacy_concomitant_answer():
    from omop_core.services.patient_form import apply_patient_form_patch

    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_concomitant_medication_status=True,
        legacy_preserved_fields=['no_concomitant_medication_status'],
    )

    saved, result = apply_patient_form_patch(
        person, {'no_concomitant_medication_status': None})

    assert 'no_concomitant_medication_status' in result.applied
    assert saved.no_concomitant_medication_status is None
    assert saved.legacy_preserved_fields == []
    assert refresh_patient_record(person).no_concomitant_medication_status is None


def test_a_shared_form_echo_of_the_legacy_answer_keeps_the_carry_over():
    from omop_core.services.patient_form import apply_patient_form_patch

    _type_concepts()
    _standard_concepts()
    _run_seed()
    person = PersonFactory()
    PatientRecordFactory(
        person=person, no_concomitant_medication_status=True,
        legacy_preserved_fields=['no_concomitant_medication_status'],
    )

    saved, result = apply_patient_form_patch(
        person, {'no_concomitant_medication_status': True})

    assert 'no_concomitant_medication_status' in result.applied
    assert saved.no_concomitant_medication_status is True
    assert saved.user_edited_fields == []
    assert saved.legacy_preserved_fields == ['no_concomitant_medication_status']
    assert not Observation.objects.filter(
        person=person, observation_source_value='hko:concomitant-medication').exists()


def test_the_internal_carry_over_marker_is_not_in_the_api_payload():
    from patient_portal.api.serializers import PatientRecordSerializer

    record = PatientRecordFactory(
        no_concomitant_medication_status=True,
        legacy_preserved_fields=['no_concomitant_medication_status'],
    )

    payload = PatientRecordSerializer(record).data

    assert 'legacy_preserved_fields' not in payload
    assert 'pending_source_pair_dates' not in payload


def test_the_migration_marks_only_the_unbacked_unpending_legacy_cohort():
    import importlib
    from types import SimpleNamespace

    _type_concepts()
    concept = ConceptFactory(
        vocabulary=VocabularyFactory(vocabulary_id='phrame-observation'),
        concept_code='hko:concomitant-medication',
        concept_name='Concomitant medication',
    )
    unbacked = PatientRecordFactory(no_concomitant_medication_status=True)
    backed = PatientRecordFactory(no_concomitant_medication_status=True)
    pending = PatientRecordFactory(
        no_concomitant_medication_status=False,
        user_edited_fields=['no_concomitant_medication_status'],
    )
    provisional = PatientRecordFactory(no_concomitant_medication_status=True)
    erroneous = PatientRecordFactory(no_concomitant_medication_status=True)
    from omop_core.signals import suppress_patient_record_refresh
    with suppress_patient_record_refresh():
        Observation.objects.create(
            observation_id=1, person=backed.person, observation_concept=concept,
            observation_date=date(2026, 2, 1), observation_type_concept_id=32817,
            observation_source_value='hko:concomitant-medication',
            value_as_string='True',
        )
        Observation.objects.create(
            observation_id=2, person=provisional.person, observation_concept=concept,
            observation_date=date(2026, 2, 1), observation_type_concept_id=32817,
            observation_source_value='hko:concomitant-medication',
            value_as_string='True', confidence=50,
        )
        Observation.objects.create(
            observation_id=3, person=erroneous.person, observation_concept=concept,
            observation_date=date(2026, 2, 1), observation_type_concept_id=32817,
            observation_source_value='hko:concomitant-medication',
            value_as_string='True', is_erroneous=True,
        )

    migration = importlib.import_module(
        'omop_core.migrations.0412_preserve_legacy_concomitant_answer_3070')
    migration.mark_legacy_cohort(
        global_apps, SimpleNamespace(connection=SimpleNamespace(alias='default')))

    for record in (unbacked, backed, pending, provisional, erroneous):
        record.refresh_from_db()
    assert unbacked.legacy_preserved_fields == ['no_concomitant_medication_status']
    assert backed.legacy_preserved_fields == []
    assert pending.legacy_preserved_fields == []
    assert pending.user_edited_fields == ['no_concomitant_medication_status']
    assert provisional.legacy_preserved_fields == ['no_concomitant_medication_status']
    assert erroneous.legacy_preserved_fields == ['no_concomitant_medication_status']
