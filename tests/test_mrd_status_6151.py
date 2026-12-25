"""Port of cancerbot-org/cancerbot#6151: MRD is a per-line status, not an outcome."""
from datetime import date
from importlib import import_module

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from rest_framework.test import APIClient

from omop_core.api.lines import lines_of_therapy
from omop_core.api.serializers import TherapyLineWriteSerializer
from omop_core.models import (
    Disease, FieldConceptMapping, Observation, PatientRecord,
    TherapyOutcome, TherapyRegimen,
)
from omop_core.services.mappings import CONCEPT_TREATMENT_REGIMEN
from omop_core.services.mrd_status import LEGACY_MRD_OUTCOMES
from omop_core.services.patient_form import apply_patient_form_patch
from omop_core.services.patient_record_service import refresh_patient_record
from omop_core.services.refractory_status import UNKNOWN, refractory_status_from_lines
from omop_core.services.treatment_catalog import outcomes_for_disease
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal.models import Identity
from tests.factories import (
    ConceptClassFactory, ConceptFactory, DomainFactory, ObservationFactory,
    PatientRecordFactory, VocabularyFactory,
)
from tests.migration_utils import run_data_migration
from tests.test_episode_service import _seed_episode_writer_concepts

pytestmark = pytest.mark.django_db

MYELOMA = 'Multiple myeloma'
REGIMEN_ID = 35806260
LINE_MRD_FIELDS = (
    ('first_line_mrd_status', 1),
    ('second_line_mrd_status', 2),
    ('later_mrd_status', 3),
)


def _vocabulary():
    """Seed the writer concepts plus a myeloma regimen, as the shared form uses."""
    _seed_episode_writer_concepts()
    hemonc = VocabularyFactory(vocabulary_id='HemOnc', vocabulary_name='HemOnc')
    regimen = ConceptFactory(
        concept_id=REGIMEN_ID, concept_name='VRd', concept_code='1642',
        vocabulary=hemonc, concept_class=ConceptClassFactory(concept_class_id='Regimen'),
        domain=DomainFactory(domain_id='Drug'), standard_concept='S',
    )
    TherapyRegimen.objects.get_or_create(code='vrd', defaults={
        'title': 'VRd', 'concept': regimen})
    return regimen


@pytest.fixture
def patient():
    _vocabulary()
    return PatientRecordFactory(disease=MYELOMA).person


def _record(person):
    return PatientRecord.objects.get(person=person)


def _lines(person, n):
    from omop_oncology.models import Episode
    return Episode.objects.filter(
        person=person, episode_number=n,
        episode_concept_id=CONCEPT_TREATMENT_REGIMEN,
    )


def _line(person, n, **kwargs):
    from omop_core.services.episode_service import upsert_therapy_line_episode
    return upsert_therapy_line_episode(
        person, line_number=n, start_date=date(2024, 1, n),
        source_value=f'line {n}', **kwargs,
    )


class TestCatalogAndAPI:
    def test_retired_mrd_is_excluded_even_when_a_legacy_catalog_row_exists(self):
        disease = Disease.objects.create(code='C3242', title='Multiple Myeloma')
        legacy = TherapyOutcome.objects.create(
            code='MRD', value='Minimal Residual Disease Negativity',
            title='Minimal Residual Disease (MRD) Negativity',
        )
        legacy.diseases.add(disease)
        TherapyOutcome.objects.create(
            code='CR', value='Complete Response', title='Complete Response (CR)',
        ).diseases.add(disease)

        rows = outcomes_for_disease('C3242')
        assert [row['code'] for row in rows] == ['CR']

        identity = Identity.objects.create_user(email='mrd-catalog@example.test')
        client = APIClient()
        client.force_authenticate(identity)
        response = client.get('/api/v1/therapy-outcomes/', {'disease': 'C3242'})
        assert response.status_code == 200
        assert [row['code'] for row in response.data] == ['CR']

    def test_migration_0427_removes_the_legacy_mrd_catalog_row(self):
        Disease.objects.create(code='C3242', title='Multiple Myeloma')
        TherapyOutcome.objects.create(
            code='MRD', value='Minimal Residual Disease Negativity',
            title='Minimal Residual Disease (MRD) Negativity',
        )
        run_data_migration('0427_retire_mrd_therapy_outcome_6151', 'retire_mrd_outcome')
        assert not TherapyOutcome.objects.filter(code='MRD').exists()
        # Idempotent rerun.
        run_data_migration('0427_retire_mrd_therapy_outcome_6151', 'retire_mrd_outcome')
        assert not TherapyOutcome.objects.filter(code='MRD').exists()


class TestDescriptorAndProjection:
    def test_line_mrd_status_is_writable_without_a_loinc_mapping(self):
        loinc = ConceptFactory(
            vocabulary__vocabulary_id='LOINC', concept_code='98847-0',
            concept_name='Minimal residual disease status',
            domain__domain_id='Observation',
        )
        FieldConceptMapping.objects.update_or_create(
            field_name='mrd_status',
            defaults={
                'concept': loinc, 'vocabulary_id': 'LOINC',
                'concept_code': '98847-0', 'omop_table': 'observation',
                'value_kind': 'string', 'source_value': '98847-0',
                'status': 'approved',
            },
        )
        descriptor = build_writable_field_descriptor()
        assert descriptor['mrd_status']['projection']['concept_code'] == '98847-0'
        for field, line in LINE_MRD_FIELDS:
            entry = descriptor[field]
            assert entry['writable'] is True
            assert entry['target'] == 'patient_record'
            assert entry['authored_episode'] == {
                'line_number': line, 'part': 'mrd_status'}
            assert [option['value'] for option in entry['options']] == [
                'negative', 'positive']
            assert 'projection' not in entry

    def test_per_line_status_does_not_conflict_with_overall_mrd_status(self, patient):
        loinc = ConceptFactory(
            vocabulary__vocabulary_id='LOINC', concept_code='98847-0',
            concept_name='Minimal residual disease status',
            domain__domain_id='Observation',
        )
        FieldConceptMapping.objects.update_or_create(
            field_name='mrd_status',
            defaults={
                'concept': loinc, 'vocabulary_id': 'LOINC',
                'concept_code': '98847-0', 'omop_table': 'observation',
                'value_kind': 'string', 'source_value': '98847-0',
                'status': 'approved',
            },
        )
        ObservationFactory(
            person=patient, observation_concept=loinc,
            observation_source_value='98847-0', observation_date=date(2024, 1, 1),
            value_as_string='MRD Positive',
        )

        _, result = apply_patient_form_patch(patient, {
            'later_therapy': 'vrd', 'later_date': date(2024, 5, 1),
            'later_mrd_status': 'negative',
        })

        assert not result.rejected, result.rejected
        record = refresh_patient_record(patient)
        assert record.mrd_status == 'MRD Positive'
        assert record.later_mrd_status == 'negative'
        line_obs = Observation.objects.get(
            person=patient, observation_source_value='LOT-3-mrd-status')
        assert line_obs.observation_concept_id == 0
        assert line_obs.value_as_string == 'negative'
        assert not Observation.objects.filter(
            person=patient, observation_concept=loinc,
            observation_source_value='LOT-3-mrd-status').exists()


class TestSharedFormLineWrite:
    def test_write_read_and_clear_per_line_mrd_status(self, patient):
        _, result = apply_patient_form_patch(patient, {
            'later_therapy': 'vrd', 'later_date': date(2024, 5, 1),
            'later_mrd_status': 'negative',
        })
        assert not result.rejected, result.rejected
        assert 'later_mrd_status' in result.applied
        record = _record(patient)
        assert record.later_mrd_status == 'negative'
        line = _lines(patient, 3).get()
        obs = Observation.objects.get(
            person=patient, observation_source_value='LOT-3-mrd-status')
        assert obs.value_as_string == 'negative'
        assert obs.observation_concept_id == 0
        assert obs.observation_event_id == line.episode_id

        _, result = apply_patient_form_patch(
            patient, {'later_mrd_status': 'positive'})
        assert not result.rejected, result.rejected
        _record(patient).refresh_from_db()
        assert _record(patient).later_mrd_status == 'positive'
        obs.refresh_from_db()
        assert obs.value_as_string == 'positive'

        _, result = apply_patient_form_patch(patient, {'later_mrd_status': ''})
        assert not result.rejected, result.rejected
        assert _record(patient).later_mrd_status is None
        assert not Observation.objects.filter(
            person=patient, observation_source_value='LOT-3-mrd-status').exists()

    def test_invalid_mrd_status_is_rejected(self, patient):
        _, result = apply_patient_form_patch(patient, {
            'later_therapy': 'vrd', 'later_date': date(2024, 5, 1),
            'later_mrd_status': 'unknown',
        })
        assert 'later_mrd_status' in result.rejected
        assert not _lines(patient, 3).exists()

    @pytest.mark.parametrize('value', sorted(LEGACY_MRD_OUTCOMES))
    def test_new_mrd_outcome_is_refused_but_legacy_echo_is_readable(
            self, patient, value):
        _, result = apply_patient_form_patch(patient, {
            'later_therapy': 'vrd', 'later_date': date(2024, 5, 1),
            'later_outcome': value,
        })
        assert 'later_outcome' in result.rejected
        assert 'MRD is no longer a treatment outcome' in result.rejected['later_outcome']

        # A legacy row still reads, and an unchanged echo is a no-op.
        result_line = _line(patient, 3)
        ObservationFactory(
            person=patient,
            observation_source_value='LOT-3-outcome',
            observation_event_id=result_line.episode.episode_id,
            observation_date=date(2024, 4, 1),
            value_as_string=value,
        )
        record = refresh_patient_record(patient)
        assert record.later_outcome == value
        assert record.treatment_refractory_status == UNKNOWN
        _, result = apply_patient_form_patch(patient, {'later_outcome': value})
        assert not result.applied
        assert not result.rejected

    def test_authoring_service_refuses_a_new_mrd_outcome(self, patient):
        from omop_core.services.episode_service import author_therapy_line
        from omop_core.services.therapy_errors import TherapyLineValidationError
        with pytest.raises(TherapyLineValidationError) as exc:
            author_therapy_line(
                patient, line_number=1, start_date=date(2024, 1, 1),
                outcome='MRD',
            )
        assert exc.value.code == 'mrd_outcome_retired'


class TestNativeAndLineAPI:
    def _client(self):
        user = get_user_model().objects.create_superuser(
            email='mrd-provider@example.com', password='x')
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def test_native_patch_writes_and_refuses(self, patient):
        client = self._client()
        response = client.patch(
            f'/api/v1/patient-records/{patient.pk}/',
            {
                'first_line_therapy': 'vrd',
                'first_line_date': '2024-01-01',
                'first_line_outcome': 'Complete Response',
                'first_line_mrd_status': 'positive',
            },
            format='json',
        )
        assert response.status_code == 200, response.content
        record = _record(patient)
        assert record.first_line_outcome == 'Complete Response'
        assert record.first_line_mrd_status == 'positive'
        assert record.treatment_refractory_status == 'Not Refractory'
        assert response.data['first_line_mrd_status'] == 'positive'

        invalid = client.patch(
            f'/api/v1/patient-records/{patient.pk}/',
            {'first_line_mrd_status': 'maybe'}, format='json')
        assert invalid.status_code == 400

        retired = client.patch(
            f'/api/v1/patient-records/{patient.pk}/',
            {'first_line_outcome': 'MRD'}, format='json')
        assert retired.status_code == 400
        assert _record(patient).first_line_outcome == 'Complete Response'

    def test_line_serializer_and_lines_of_therapy(self, patient):
        serializer = TherapyLineWriteSerializer(data={
            'person': patient.pk, 'line_number': 1,
            'start_date': '2024-01-01', 'composition_unknown': True,
            'mrd_status': 'negative',
        })
        assert serializer.is_valid(), serializer.errors
        from omop_core.services.episode_service import author_therapy_line
        author_therapy_line(
            patient, line_number=1, start_date=date(2024, 1, 1),
            mrd_status='negative',
        )
        record = refresh_patient_record(patient)
        assert record.first_line_mrd_status == 'negative'
        line = lines_of_therapy(record)[0]
        assert line['mrd_status'] == 'negative'

        bad = TherapyLineWriteSerializer(data={
            'person': patient.pk, 'line_number': 1,
            'start_date': '2024-01-01', 'composition_unknown': True,
            'mrd_status': 'bad',
        })
        assert not bad.is_valid()
        assert 'mrd_status' in bad.errors

    def test_bulk_import_accepts_mrd_status_and_refuses_mrd_outcome(self, patient):
        from patient_portal.api.therapy_line_import import (
            TherapyLineImportSerializer,
        )

        good = TherapyLineImportSerializer(data={
            'person': patient.pk,
            'lines': [{
                'line_number': 1, 'start_date': '2024-01-01',
                'mrd_status': 'positive',
            }],
        })
        assert good.is_valid(), good.errors
        bad = TherapyLineImportSerializer(data={
            'person': patient.pk,
            'lines': [{
                'line_number': 1, 'start_date': '2024-01-01',
                'outcome': 'MRD',
            }],
        })
        assert not bad.is_valid()

    def test_line_api_patch_allows_unchanged_legacy_mrd_outcome_echo(self, patient):
        client = self._client()
        line = _line(patient, 1)
        ObservationFactory(
            person=patient, observation_source_value='LOT-1-outcome',
            observation_event_id=line.episode.episode_id,
            observation_date=date(2024, 2, 1), value_as_string='MRD',
        )
        response = client.patch(
            f'/api/v1/therapy-lines/{line.episode.episode_id}/',
            {'outcome': 'MRD', 'intent': 'Curative', 'mrd_status': 'positive'},
            format='json',
        )
        assert response.status_code == 200, response.content
        record = refresh_patient_record(patient)
        assert record.first_line_outcome == 'MRD'
        assert record.first_line_intent == 'Curative'
        assert record.first_line_mrd_status == 'positive'

    def test_later_mrd_status_reads_the_line_it_authors(self, patient):
        _line(patient, 3)
        _line(patient, 4, mrd_status='positive', outcome='Stable Disease')
        record = refresh_patient_record(patient)
        assert record.later_mrd_status is None
        assert next(
            line for line in lines_of_therapy(record) if line['line'] == 4
        )['mrd_status'] == 'positive'

        _line(patient, 3, mrd_status='negative', outcome='Stable Disease')
        record = refresh_patient_record(patient)
        assert record.later_mrd_status == 'negative'
        assert next(
            line for line in lines_of_therapy(record) if line['line'] == 3
        )['mrd_status'] == 'negative'


class TestRefractoryRule:
    @pytest.mark.parametrize('status', ['negative', 'positive'])
    def test_mrd_status_only_marks_line_received(self, status):
        empty = ((None, None), (None, None), (None, None))
        assert refractory_status_from_lines(
            None, empty, mrd_statuses=(status, None, None)) == UNKNOWN
        assert refractory_status_from_lines(
            1, (('VRd', 'Complete Response'), (None, None), (None, None)),
            mrd_statuses=(status, None, None)) == 'Not Refractory'
        assert refractory_status_from_lines(
            1, (('VRd', 'Stable Disease'), (None, None), (None, None)),
            mrd_statuses=(status, None, None)) == 'Primary Refractory'
        # Both polarities produce exactly the same result.
        assert refractory_status_from_lines(
            1, (('VRd', 'Stable Disease'), (None, None), (None, None)),
            mrd_statuses=(status, None, None)) == refractory_status_from_lines(
            1, (('VRd', 'Stable Disease'), (None, None), (None, None)),
            mrd_statuses=('negative' if status == 'positive' else 'positive',
                          None, None))

    @pytest.mark.parametrize('legacy', sorted(LEGACY_MRD_OUTCOMES))
    def test_legacy_mrd_outcome_is_unknown_conventional_response(self, legacy):
        assert refractory_status_from_lines(
            1, (('VRd', legacy), (None, None), (None, None))) == UNKNOWN

    def test_model_save_and_refresh_use_mrd_status_as_line_received_evidence(self, patient):
        record = _record(patient)
        record.first_line_therapy = 'VRd'
        record.first_line_mrd_status = 'negative'
        record.save()
        record.refresh_from_db()
        assert record.treatment_refractory_status == UNKNOWN

        _line(patient, 1, outcome='Stable Disease', mrd_status='positive')
        refreshed = refresh_patient_record(patient)
        assert refreshed.first_line_mrd_status == 'positive'
        assert refreshed.first_line_outcome == 'Stable Disease'
        assert refreshed.treatment_refractory_status == 'Primary Refractory'


class TestLegacyMigration:
    def test_patient_record_legacy_outcomes_move_to_negative_and_clear_outcome(self):
        _vocabulary()
        record = PatientRecordFactory(
            disease=MYELOMA,
            first_line_therapy='VRd',
            first_line_outcome='MRD',
            second_line_therapy='KRd',
            second_line_outcome='Minimal Residual Disease Negativity',
        )
        assert PatientRecord.objects.get(pk=record.pk).first_line_outcome == 'MRD'

        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        record.refresh_from_db()
        assert record.first_line_mrd_status == 'negative'
        assert record.second_line_mrd_status == 'negative'
        assert record.first_line_outcome is None
        assert record.second_line_outcome is None
        assert record.treatment_refractory_status == UNKNOWN
        obs = Observation.objects.filter(
            person=record.person, observation_source_value__endswith='-mrd-status',
            is_erroneous=False,
        )
        assert {(o.observation_source_value, o.value_as_string)
                for o in obs} == {
            ('LOT-1-mrd-status', 'negative'),
            ('LOT-2-mrd-status', 'negative'),
        }

        # Idempotent: rerunning changes nothing and creates no duplicate facts.
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        assert Observation.objects.filter(
            person=record.person, observation_source_value__endswith='-mrd-status',
            is_erroneous=False,
        ).count() == 2

        # A refresh preserves the record-only migrated answer.
        refreshed = refresh_patient_record(record.person)
        assert refreshed.first_line_mrd_status == 'negative'
        assert refreshed.second_line_mrd_status == 'negative'

    def test_later_outcome_migration_uses_the_actual_later_line(self):
        _vocabulary()
        record = PatientRecordFactory(
            disease=MYELOMA, later_therapy='DRd', later_outcome='MRD',
            later_therapies=[{'lineNumber': 4, 'therapy': 'DRd'}],
        )
        PatientRecord.objects.filter(pk=record.pk).update(
            later_therapies=[{'lineNumber': 4, 'therapy': 'DRd'}])
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        record.refresh_from_db()
        assert record.later_mrd_status == 'negative'
        assert record.later_outcome is None
        assert not Observation.objects.filter(
            person=record.person,
            observation_source_value='LOT-3-mrd-status').exists()
        assert Observation.objects.filter(
            person=record.person,
            observation_source_value='LOT-4-mrd-status',
            value_as_string='negative').exists()

    def test_case_and_whitespace_legacy_values_are_migrated_and_unknown(self):
        _vocabulary()
        record = PatientRecordFactory(
            disease=MYELOMA, first_line_therapy='VRd',
            first_line_outcome='  mrd  ',
        )
        assert refractory_status_from_lines(
            1, (('VRd', '  mrd  '), (None, None), (None, None))) == UNKNOWN
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        record.refresh_from_db()
        assert record.first_line_mrd_status == 'negative'
        assert record.first_line_outcome is None

    def test_invalid_existing_status_and_unlinked_positive_are_conflicts(self):
        _vocabulary()
        person = PatientRecordFactory(disease=MYELOMA).person
        line = _line(person, 1)
        ObservationFactory(
            person=person, observation_source_value='LOT-1-outcome',
            observation_event_id=line.episode.episode_id,
            value_as_string='MRD',
        )
        ObservationFactory(
            person=person, observation_source_value='LOT-1-mrd-status',
            observation_event_id=line.episode.episode_id,
            value_as_string='indeterminate',
        )
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        assert Observation.objects.get(
            person=person, observation_source_value='LOT-1-mrd-status',
        ).value_as_string == 'indeterminate'
        assert Observation.objects.filter(
            person=person, observation_source_value='LOT-1-outcome',
            is_erroneous=False).exists()

        other_person = PatientRecordFactory(disease=MYELOMA).person
        other_line = _line(other_person, 1)
        ObservationFactory(
            person=other_person, observation_source_value='LOT-1-outcome',
            observation_event_id=other_line.episode.episode_id,
            value_as_string='MRD',
        )
        ObservationFactory(
            person=other_person, observation_source_value='LOT-1-mrd-status',
            observation_event_id=None, value_as_string='positive',
        )
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        status_row = Observation.objects.get(
            person=other_person, observation_source_value='LOT-1-mrd-status')
        assert status_row.value_as_string == 'positive'
        assert not Observation.objects.filter(
            person=other_person, observation_source_value='LOT-1-mrd-status',
            value_as_string='negative').exists()

    def test_audit_command_reports_legacy_and_observation_conflicts(self, capsys):
        _vocabulary()
        person = PatientRecordFactory(disease=MYELOMA).person
        line = _line(person, 1)
        ObservationFactory(
            person=person, observation_source_value='LOT-1-outcome',
            observation_event_id=line.episode.episode_id,
            value_as_string=' mrd ',
        )
        ObservationFactory(
            person=person, observation_source_value='LOT-1-mrd-status',
            observation_event_id=None, value_as_string='positive',
        )
        call_command('audit_mrd_status_6151')
        output = capsys.readouterr().out
        assert 'Legacy MRD LOT-N-outcome observations: 1' in output
        assert 'conflicting observation destination(s) kept: 1' in output

    def test_record_migration_honours_existing_positive_status_observation(self):
        from omop_core.signals import suppress_patient_record_refresh
        _vocabulary()
        record = PatientRecordFactory(
            disease=MYELOMA, first_line_therapy='VRd',
            first_line_outcome='MRD',
        )
        with suppress_patient_record_refresh():
            ObservationFactory(
                person=record.person, observation_source_value='LOT-1-mrd-status',
                observation_event_id=None, value_as_string='positive',
            )
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        record.refresh_from_db()
        assert record.first_line_outcome == 'MRD'
        assert record.first_line_mrd_status is None

    def test_error_flagged_legacy_outcome_does_not_break_later_outcome_edit(self):
        from omop_core.services.episode_service import author_therapy_line
        _vocabulary()
        person = PatientRecordFactory(disease=MYELOMA).person
        line = _line(person, 1)
        ObservationFactory(
            person=person, observation_source_value='LOT-1-outcome',
            observation_event_id=line.episode.episode_id, value_as_string='MRD',
        )
        ObservationFactory(
            person=person, observation_source_value='LOT-1-mrd-status',
            observation_event_id=line.episode.episode_id,
            value_as_string='negative',
        )
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        author_therapy_line(
            person, line_number=1, start_date=date(2024, 1, 1),
            outcome='Complete Response',
        )
        record = refresh_patient_record(person)
        assert record.first_line_outcome == 'Complete Response'
        assert record.first_line_mrd_status == 'negative'

    def test_low_level_writer_refuses_invalid_mrd_status(self, patient):
        from omop_core.services.episode_service import upsert_therapy_line_episode
        from omop_core.services.therapy_errors import TherapyLineValidationError
        with pytest.raises(TherapyLineValidationError) as exc:
            upsert_therapy_line_episode(
                patient, line_number=1, start_date=date(2024, 1, 1),
                mrd_status='maybe',
            )
        assert exc.value.code == 'mrd_status_invalid'

    def test_legacy_negative_destination_repairs_missing_observation(self):
        _vocabulary()
        record = PatientRecordFactory(
            disease=MYELOMA, first_line_therapy='VRd',
            first_line_outcome='MRD',
        )
        PatientRecord.objects.filter(pk=record.pk).update(
            first_line_mrd_status='negative')
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        record.refresh_from_db()
        assert record.first_line_outcome is None
        assert Observation.objects.filter(
            person=record.person, observation_source_value='LOT-1-mrd-status',
            value_as_string='negative', is_erroneous=False).exists()
        assert refresh_patient_record(record.person).first_line_mrd_status == 'negative'

    def test_reverse_sync_and_lines_by_disease_carry_mrd_status(self, patient):
        from types import SimpleNamespace
        from omop_core.services.omop_write_service import sync_to_omop
        from omop_core.services.disease_episodes import lines_by_disease
        sync_to_omop(
            SimpleNamespace(
                person=patient, first_line_therapy='VRd',
                first_line_start_date=date(2024, 1, 1),
                first_line_outcome='MRD', first_line_mrd_status='negative',
            ),
            {'first_line_therapy', 'first_line_start_date',
             'first_line_outcome', 'first_line_mrd_status'},
            today=date(2024, 1, 1),
        )
        record = refresh_patient_record(patient)
        assert record.first_line_outcome is None
        assert record.first_line_mrd_status == 'negative'

        line = _lines(patient, 1).get()
        Observation.objects.filter(
            person=patient, observation_source_value='LOT-1-mrd-status',
        ).update(value_as_string='not-a-status')
        assert lines_by_disease(patient)[0]['lines'][0]['mrd_status'] is None
        Observation.objects.filter(
            person=patient, observation_source_value='LOT-1-mrd-status',
        ).update(value_as_string='positive')
        assert lines_by_disease(patient)[0]['lines'][0]['mrd_status'] == 'positive'
        assert line is not None

    def test_enrich_extractor_converts_legacy_mrd_outcome(self):
        from omop_core.management.commands.enrich_synthea_mm_omop_data import (
            _extract_therapy_lines,
        )
        lines = _extract_therapy_lines([{
            'medicationCodeableConcept': {'text': 'VRd'},
            'effectivePeriod': {'start': '2024-01-01'},
            'extension': [
                {'url': 'http://example.org/therapy-line', 'valueInteger': 1},
                {'url': 'http://example.org/therapy-outcome', 'valueString': 'MRD'},
            ],
        }])
        assert lines[1]['outcome'] is None
        assert lines[1]['mrd_status'] == 'negative'

    def test_reverse_sync_preserves_a_preserved_legacy_conflict(self):
        from omop_core.services.omop_write_service import sync_to_omop
        _vocabulary()
        person = PatientRecordFactory(disease=MYELOMA).person
        line = _line(person, 1)
        ObservationFactory(
            person=person, observation_source_value='LOT-1-outcome',
            observation_event_id=line.episode.episode_id,
            value_as_string='MRD',
        )
        ObservationFactory(
            person=person, observation_source_value='LOT-1-mrd-status',
            observation_event_id=line.episode.episode_id,
            value_as_string='indeterminate',
        )
        record = refresh_patient_record(person)
        assert record.first_line_outcome == 'MRD'
        sync_to_omop(record, {'first_line_intent'})
        assert Observation.objects.get(
            person=person, observation_source_value='LOT-1-mrd-status',
        ).value_as_string == 'indeterminate'

    def test_survey_revision_reads_current_outcome_not_retired_row(self):
        from patient_portal.survey_record_revision import _lines_now
        from omop_core.services.episode_service import author_therapy_line
        _vocabulary()
        person = PatientRecordFactory(disease=MYELOMA).person
        line = _line(person, 1)
        ObservationFactory(
            person=person, observation_source_value='LOT-1-outcome',
            observation_event_id=line.episode.episode_id, value_as_string='MRD',
        )
        ObservationFactory(
            person=person, observation_source_value='LOT-1-mrd-status',
            observation_event_id=line.episode.episode_id,
            value_as_string='negative',
        )
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        author_therapy_line(
            person, line_number=1, start_date=date(2024, 1, 1),
            outcome='Complete Response',
        )
        now = _lines_now(person, None)
        assert now[1]['outcome'] == 'Complete Response'

    def test_conflicting_destination_is_kept_and_reported(self):
        _vocabulary()
        record = PatientRecordFactory(
            disease=MYELOMA, first_line_therapy='VRd',
            first_line_outcome='MRD',
        )
        PatientRecord.objects.filter(pk=record.pk).update(
            first_line_mrd_status='positive')
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        record.refresh_from_db()
        assert record.first_line_mrd_status == 'positive'
        assert record.first_line_outcome == 'MRD'

    def test_reverse_is_noop(self):
        migration = import_module(
            'omop_core.migrations.0426_migrate_legacy_mrd_6151')
        operation = migration.Migration.operations[0]
        assert operation.reverse_code.__name__ == 'noop'

    def test_omop_outcome_observation_is_moved_to_line_mrd_status(self):
        _vocabulary()
        person = PatientRecordFactory(disease=MYELOMA).person
        line = _line(person, 1)
        ObservationFactory(
            person=person,
            observation_source_value='LOT-1-outcome',
            observation_event_id=line.episode.episode_id,
            observation_date=date(2024, 2, 1),
            value_as_string='Minimal Residual Disease (MRD) Negativity',
        )

        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        assert not Observation.objects.filter(
            person=person, observation_source_value='LOT-1-outcome').exists()
        moved = Observation.objects.get(
            person=person, observation_source_value='LOT-1-mrd-status')
        assert moved.value_as_string == 'negative'
        assert moved.observation_concept_id == 0
        record = refresh_patient_record(person)
        assert record.first_line_mrd_status == 'negative'
        assert record.first_line_outcome is None

    def test_existing_negative_status_clears_legacy_outcome_and_positive_conflicts(self):
        _vocabulary()
        person = PatientRecordFactory(disease=MYELOMA).person
        line = _line(person, 1)
        ObservationFactory(
            person=person,
            observation_source_value='LOT-1-outcome',
            observation_event_id=line.episode.episode_id,
            value_as_string='MRD',
        )
        ObservationFactory(
            person=person,
            observation_source_value='LOT-1-mrd-status',
            observation_event_id=line.episode.episode_id,
            value_as_string='negative',
        )
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        legacy = Observation.objects.get(
            person=person, observation_source_value='LOT-1-outcome')
        assert legacy.is_erroneous is True
        record = refresh_patient_record(person)
        assert record.first_line_mrd_status == 'negative'
        assert record.first_line_outcome is None

        other_person = PatientRecordFactory(disease=MYELOMA).person
        other_line = _line(other_person, 1)
        ObservationFactory(
            person=other_person,
            observation_source_value='LOT-1-outcome',
            observation_event_id=other_line.episode.episode_id,
            value_as_string='MRD',
        )
        ObservationFactory(
            person=other_person,
            observation_source_value='LOT-1-mrd-status',
            observation_event_id=other_line.episode.episode_id,
            value_as_string='positive',
        )
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        assert Observation.objects.filter(
            person=other_person, observation_source_value='LOT-1-outcome',
            is_erroneous=False).exists()
        record = refresh_patient_record(other_person)
        assert record.first_line_outcome == 'MRD'
        assert record.first_line_mrd_status == 'positive'
        assert record.treatment_refractory_status == UNKNOWN

    def test_backfill_command_is_idempotent_and_dry_run_writes_nothing(self):
        _vocabulary()
        record = PatientRecordFactory(
            disease=MYELOMA, first_line_therapy='VRd',
            first_line_outcome='MRD',
        )
        call_command('backfill_legacy_mrd_6151', '--dry-run')
        record.refresh_from_db()
        assert record.first_line_outcome == 'MRD'
        assert record.first_line_mrd_status is None

        call_command('backfill_legacy_mrd_6151')
        record.refresh_from_db()
        assert record.first_line_outcome is None
        assert record.first_line_mrd_status == 'negative'
        before = Observation.objects.filter(
            person=record.person, observation_source_value__endswith='-mrd-status').count()
        call_command('backfill_legacy_mrd_6151')
        assert Observation.objects.filter(
            person=record.person, observation_source_value__endswith='-mrd-status').count() == before

    def test_flat_later_status_conflict_does_not_apply_to_another_later_line(self):
        _vocabulary()
        person = PatientRecordFactory(disease=MYELOMA).person
        line3 = _line(person, 3)
        line4 = _line(person, 4)
        ObservationFactory(
            person=person, observation_source_value='LOT-3-outcome',
            observation_event_id=line3.episode.episode_id,
            value_as_string='MRD',
        )
        ObservationFactory(
            person=person, observation_source_value='LOT-4-mrd-status',
            observation_event_id=line4.episode.episode_id,
            value_as_string='positive',
        )
        record = _record(person)
        PatientRecord.objects.filter(pk=record.pk).update(
            later_outcome='MRD', later_mrd_status='positive',
            later_therapies=[{'lineNumber': 3}, {'lineNumber': 4}])
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        assert Observation.objects.filter(
            person=person, observation_source_value='LOT-3-outcome',
            is_erroneous=False).exists()
        assert not Observation.objects.filter(
            person=person, observation_source_value='LOT-3-mrd-status').exists()
        assert Observation.objects.filter(
            person=person, observation_source_value='LOT-4-mrd-status',
            value_as_string='positive', is_erroneous=False).exists()

    def test_positive_status_on_another_later_line_does_not_block_migration(self):
        _vocabulary()
        person = PatientRecordFactory(disease=MYELOMA).person
        line3 = _line(person, 3)
        line4 = _line(person, 4)
        record = _record(person)
        PatientRecord.objects.filter(pk=record.pk).update(
            later_outcome='MRD',
            later_therapies=[{'lineNumber': 3}, {'lineNumber': 4}])
        ObservationFactory(
            person=person, observation_source_value='LOT-3-outcome',
            observation_event_id=line3.episode.episode_id,
            value_as_string='MRD',
        )
        ObservationFactory(
            person=person, observation_source_value='LOT-4-mrd-status',
            observation_event_id=line4.episode.episode_id,
            value_as_string='positive',
        )
        run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        assert Observation.objects.filter(
            person=person, observation_source_value='LOT-3-outcome',
            is_erroneous=False).exists() is False
        assert Observation.objects.filter(
            person=person, observation_source_value='LOT-3-mrd-status',
            value_as_string='negative', is_erroneous=False).exists()
        assert Observation.objects.filter(
            person=person, observation_source_value='LOT-4-mrd-status',
            value_as_string='positive', is_erroneous=False).exists()

    def test_failed_observation_creation_rolls_back_record_update(self):
        from omop_core.models import Concept
        record = PatientRecordFactory(
            disease=MYELOMA, first_line_therapy='VRd',
            first_line_outcome='MRD',
        )
        Concept.objects.filter(concept_id=0).delete()
        assert not Concept.objects.filter(concept_id=0).exists()
        with pytest.raises(RuntimeError, match='Concept 0'):
            run_data_migration('0426_migrate_legacy_mrd_6151', 'forwards')
        record.refresh_from_db()
        assert record.first_line_outcome == 'MRD'
        assert record.first_line_mrd_status is None

    def test_dry_run_does_not_advance_observation_sequence(self):
        from django.db import connection
        _vocabulary()
        record = PatientRecordFactory(
            disease=MYELOMA, first_line_therapy='VRd',
            first_line_outcome='MRD',
        )
        with connection.cursor() as cursor:
            cursor.execute(
                'SELECT last_value, is_called FROM observation_observation_id_seq')
            before = cursor.fetchone()
        call_command('backfill_legacy_mrd_6151', '--dry-run')
        with connection.cursor() as cursor:
            cursor.execute(
                'SELECT last_value, is_called FROM observation_observation_id_seq')
            after = cursor.fetchone()
        assert after == before
        record.refresh_from_db()
        assert record.first_line_outcome == 'MRD'

    def test_reverse_sync_rejects_invalid_mrd_status(self, patient):
        from types import SimpleNamespace
        from omop_core.services.omop_write_service import sync_to_omop
        from omop_core.services.therapy_errors import TherapyLineValidationError
        with pytest.raises(TherapyLineValidationError) as exc:
            sync_to_omop(
                SimpleNamespace(
                    person=patient, first_line_therapy='VRd',
                    first_line_start_date=date(2024, 1, 1),
                    first_line_mrd_status='bogus',
                ),
                {'first_line_therapy', 'first_line_start_date',
                 'first_line_mrd_status'},
                today=date(2024, 1, 1),
            )
        assert exc.value.code == 'mrd_status_invalid'

    def test_reverse_sync_ignores_another_lines_mrd_status_fact(self, patient):
        from types import SimpleNamespace
        from omop_core.services.omop_write_service import sync_to_omop
        line = _line(patient, 1)
        other_event_id = line.episode.episode_id + 999_999
        ObservationFactory(
            person=patient, observation_source_value='LOT-1-mrd-status',
            observation_event_id=other_event_id, value_as_string='positive',
        )
        sync_to_omop(
            SimpleNamespace(
                person=patient, first_line_therapy='VRd',
                first_line_start_date=date(2024, 1, 1),
                first_line_outcome='MRD',
            ),
            {'first_line_therapy', 'first_line_start_date', 'first_line_outcome'},
            today=date(2024, 1, 1),
        )
        target = Observation.objects.get(
            person=patient, observation_source_value='LOT-1-mrd-status',
            observation_event_id=line.episode.episode_id,
        )
        assert target.value_as_string == 'negative'
        assert Observation.objects.filter(
            person=patient, observation_event_id=other_event_id,
            value_as_string='positive').exists()
