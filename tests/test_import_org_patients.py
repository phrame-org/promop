"""Round-trip coverage for export_org_patients → import_org_patients.

The importer exists so the published benchmark cohort (Zenodo 10.5281/zenodo.21430170,
an export_org_patients JSON document) can be loaded into a fresh deployment. These tests
pin the two properties that makes it usable for that: the round trip preserves the OMOP
facts, and an export that predates a schema change still imports.
"""
import json

from io import StringIO

import pytest
from django.core.management import call_command, CommandError

from omop_core.models import (
    Concept,
    ConditionOccurrence,
    DrugExposure,
    Measurement,
    Observation,
    Organization,
    PatientRecord,
    Person,
    PersonLanguageSkill,
    SKILL_LEVEL_CHOICES,
)
from omop_core.management.commands.import_org_patients import resolve_concepts
from omop_core.services.pk import LOCAL_CONCEPT_MIN_ID
from omop_oncology.models import Episode, EpisodeEvent, TherapyLineAssertion
from tests.factories import (
    ConceptFactory,
    ConditionOccurrenceFactory,
    DrugExposureFactory,
    MeasurementFactory,
    ObservationFactory,
    OrganizationFactory,
    PatientRecordFactory,
    PersonFactory,
)

pytestmark = pytest.mark.django_db


def _build_cohort(slug='src-org', n=2):
    """Create an org with n patients, each carrying a few OMOP rows."""
    org = OrganizationFactory(slug=slug, name=slug.title())
    for i in range(n):
        person = PersonFactory(year_of_birth=1960 + i)
        PatientRecordFactory(person=person, organization=org, disease='breast cancer')
        MeasurementFactory(
            person=person,
            measurement_concept=ConceptFactory(
                concept_name='Hemoglobin', concept_code='718-7'
            ),
            value_as_number=12.5 + i,
            measurement_source_value='718-7',
        )
        ObservationFactory(
            person=person,
            observation_concept=ConceptFactory(
                concept_name='ECOG performance status', concept_code='ECOG'
            ),
            value_as_number=1,
            observation_source_value='ECOG',
        )
        ConditionOccurrenceFactory(
            person=person,
            condition_concept=ConceptFactory(
                concept_name='Malignant neoplasm of breast', concept_code='254837009'
            ),
            condition_source_value='254837009',
        )
    return org


def _export(tmp_path, slug='src-org'):
    path = tmp_path / 'export.json'
    call_command('export_org_patients', org=slug, output=str(path), stdout=StringIO())
    return path


def _wipe_source(org):
    """Remove the source cohort so the import lands in a clean namespace."""
    Person.objects.all().delete()
    org.delete()


class TestRoundTrip:
    def test_import_recreates_patients_and_omop_rows(self, tmp_path):
        org = _build_cohort(n=2)
        path = _export(tmp_path)
        _wipe_source(org)
        assert PatientRecord.objects.count() == 0

        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, stdout=StringIO(),
        )

        assert Organization.objects.filter(slug='dest-org').exists()
        assert PatientRecord.objects.filter(organization__slug='dest-org').count() == 2
        assert Measurement.objects.count() == 2
        assert Observation.objects.count() == 2
        assert ConditionOccurrence.objects.count() == 2

    def test_source_values_survive_the_round_trip(self, tmp_path):
        """The benchmark reads *_source_value as its LOINC fallback."""
        org = _build_cohort(n=1)
        path = _export(tmp_path)
        _wipe_source(org)

        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, stdout=StringIO(),
        )

        assert Measurement.objects.first().measurement_source_value == '718-7'
        assert ConditionOccurrence.objects.first().condition_source_value == '254837009'

    def test_input_may_be_given_as_a_flag(self, tmp_path):
        """The published Zenodo record documents `--input`; both spellings work."""
        org = _build_cohort(n=1)
        path = _export(tmp_path)
        _wipe_source(org)

        call_command(
            'import_org_patients',
            input_flag=str(path), org='dest-org', create_org=True, stdout=StringIO(),
        )

        assert PatientRecord.objects.filter(organization__slug='dest-org').count() == 1

    def test_org_defaults_to_the_slug_recorded_in_the_export(self, tmp_path):
        """The Zenodo dataset publishes an import line with no --org; it must work."""
        org = _build_cohort(slug='src-org', n=1)
        path = _export(tmp_path)
        _wipe_source(org)

        call_command('import_org_patients', str(path), stdout=StringIO())

        assert PatientRecord.objects.filter(organization__slug='src-org').count() == 1

    def test_explicit_org_overrides_the_export_slug(self, tmp_path):
        org = _build_cohort(slug='src-org', n=1)
        path = _export(tmp_path)
        _wipe_source(org)

        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, stdout=StringIO(),
        )

        assert PatientRecord.objects.filter(organization__slug='dest-org').count() == 1
        assert not Organization.objects.filter(slug='src-org').exists()

    def test_missing_input_is_a_command_error(self):
        with pytest.raises(CommandError, match='positional argument or with --input'):
            call_command('import_org_patients', org='dest-org', stdout=StringIO())

    def test_race_other_detail_round_trips(self, tmp_path):
        org = _build_cohort(n=1)
        person = Person.objects.get()
        person.race_concept = None
        person.race_source_value = 'Other Race'
        person.race_other_detail = 'Anyvak'
        person.save(update_fields=['race_concept', 'race_source_value', 'race_other_detail'])
        path = _export(tmp_path)
        _wipe_source(org)

        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, stdout=StringIO(),
        )

        imported = Person.objects.get()
        assert imported.race_source_value == 'Other Race'
        assert imported.race_other_detail == 'Anyvak'
        assert PatientRecord.objects.get().race_other_detail == 'Anyvak'

    def test_import_drops_detail_beside_another_category(self, tmp_path):
        org = _build_cohort(n=1)
        path = _export(tmp_path)
        _wipe_source(org)
        payload = json.loads(path.read_text())
        payload['patients'][0]['person']['race_source_value'] = 'White'
        payload['patients'][0]['person']['race_other_detail'] = 'Anyvak'
        path.write_text(json.dumps(payload))

        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, stdout=StringIO(),
        )

        imported = Person.objects.get()
        assert imported.race_source_value == 'White'
        assert imported.race_other_detail is None

    def test_dry_run_reports_overlong_race(self, tmp_path):
        org = _build_cohort(n=1)
        path = _export(tmp_path)
        _wipe_source(org)
        payload = json.loads(path.read_text())
        payload['patients'][0]['person']['race_source_value'] = 'A' * 256
        path.write_text(json.dumps(payload))

        out = StringIO()
        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, dry_run=True, stdout=out,
        )

        assert 'ERROR' in out.getvalue()
        assert 'at most 255 characters' in out.getvalue()

    def test_dry_run_reports_overlong_snapshot_detail(self, tmp_path):
        org = _build_cohort(n=1)
        path = _export(tmp_path)
        _wipe_source(org)
        payload = json.loads(path.read_text())
        payload['patients'][0]['patient_record']['race'] = 'Other Race'
        payload['patients'][0]['patient_record']['race_other_detail'] = 'A' * 256
        path.write_text(json.dumps(payload))

        out = StringIO()
        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, dry_run=True,
            snapshot_patient_record=True, stdout=out,
        )

        assert 'ERROR' in out.getvalue()
        assert 'at most 255 characters' in out.getvalue()

    def test_dry_run_writes_nothing(self, tmp_path):
        org = _build_cohort(n=2)
        path = _export(tmp_path)
        _wipe_source(org)

        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, dry_run=True, stdout=StringIO(),
        )

        assert PatientRecord.objects.count() == 0
        assert Measurement.objects.count() == 0


class TestPatientRecordMode:
    """Derived by default; snapshot only when asked."""

    def test_default_derives_the_projection_from_omop(self, tmp_path):
        org = _build_cohort(n=1)
        path = _export(tmp_path)
        _wipe_source(org)

        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, stdout=StringIO(),
        )

        record = PatientRecord.objects.get(organization__slug='dest-org')
        # Derivation reads the Person row it just imported.
        assert record.patient_age is not None
        assert record.organization.slug == 'dest-org'

    def test_snapshot_mode_preserves_an_underivable_export_value(self, tmp_path):
        """A projection value with no OMOP row behind it survives only under --snapshot."""
        org = _build_cohort(n=1)
        record = PatientRecord.objects.get(organization=org)
        record.disease = 'enriched-value-with-no-omop-row'
        record.save(update_fields=['disease'])
        path = _export(tmp_path)
        _wipe_source(org)

        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True,
            snapshot_patient_record=True, stdout=StringIO(),
        )

        imported = PatientRecord.objects.get(organization__slug='dest-org')
        assert imported.disease == 'enriched-value-with-no-omop-row'
        assert imported.organization.slug == 'dest-org'

    def test_derived_mode_sets_the_target_org(self, tmp_path):
        """refresh_patient_record builds a bare record when none exists — org must survive."""
        org = _build_cohort(n=1)
        path = _export(tmp_path)
        _wipe_source(org)

        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True, stdout=StringIO(),
        )

        assert PatientRecord.objects.exclude(organization__slug='dest-org').count() == 0


class TestSchemaDrift:
    def test_export_field_absent_from_the_model_is_dropped_not_fatal(self, tmp_path):
        """An export outlives schema changes; a retired column must not abort the import."""
        org = _build_cohort(n=1)
        path = _export(tmp_path)
        _wipe_source(org)

        payload = json.loads(path.read_text())
        payload['patients'][0]['patient_record']['column_removed_last_release'] = 'x'
        path.write_text(json.dumps(payload))

        out = StringIO()
        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True,
            snapshot_patient_record=True, stdout=out,
        )

        assert PatientRecord.objects.filter(organization__slug='dest-org').count() == 1
        assert 'column_removed_last_release' in out.getvalue()

    def test_unknown_field_warning_is_emitted_once_not_per_patient(self, tmp_path):
        org = _build_cohort(n=3)
        path = _export(tmp_path)
        _wipe_source(org)

        payload = json.loads(path.read_text())
        for entry in payload['patients']:
            entry['patient_record']['column_removed_last_release'] = 'x'
        path.write_text(json.dumps(payload))

        out = StringIO()
        call_command(
            'import_org_patients', str(path),
            org='dest-org', create_org=True,
            snapshot_patient_record=True, stdout=out,
        )

        assert out.getvalue().count('column_removed_last_release') == 1


class TestOrgResolution:
    def test_missing_org_without_create_flag_is_an_error(self, tmp_path):
        org = _build_cohort(n=1)
        path = _export(tmp_path)
        _wipe_source(org)

        with pytest.raises(CommandError):
            call_command(
                'import_org_patients', str(path), org='nope', stdout=StringIO(),
            )


def _import(path, **options):
    out = StringIO()
    call_command('import_org_patients', str(path), org='dest-org', create_org=True, stdout=out, **options)
    return out.getvalue()


def _line_of_therapy(org):
    """One patient with a drug exposure tied to a treatment episode."""
    person = PersonFactory(year_of_birth=1958)
    PatientRecordFactory(person=person, organization=org)
    exposure = DrugExposureFactory(
        person=person, drug_concept=ConceptFactory(concept_name='daratumumab', concept_code='1721947'),
        drug_source_value='1721947',
    )
    episode = Episode.objects.create(
        episode_id=7001, person=person, episode_number=1, episode_start_date='2023-01-01',
        episode_concept=ConceptFactory(concept_name='Treatment Regimen', concept_code='OMOP4822037'),
        episode_object_concept=ConceptFactory(concept_name='Dara-Rd', concept_code='REGIMEN-1'),
        episode_type_concept=ConceptFactory(concept_name='EHR', concept_code='OMOP4976890'),
    )
    EpisodeEvent.objects.create(
        episode_id=episode.episode_id, event_id=exposure.drug_exposure_id,
        episode_event_field_concept=ConceptFactory(
            concept_name='drug_exposure.drug_exposure_id', concept_code='CDM150'),
    )
    return person


class TestEpisodes:
    """Lines of therapy live in episode and episode_event; the search benchmark reads them."""

    def test_an_episode_and_its_event_follow_their_rows_to_new_ids(self, tmp_path):
        org = OrganizationFactory(slug='src-org')
        _line_of_therapy(org)
        path = _export(tmp_path)
        EpisodeEvent.objects.all().delete()
        _wipe_source(org)
        # Another patient's rows hold the exported ids, so the import cannot reuse them.
        other = PersonFactory()
        DrugExposureFactory(person=other, drug_exposure_id=DrugExposure.objects.count() + 500_000)
        Episode.objects.create(
            episode_id=7001, person=other, episode_start_date='2020-01-01',
            episode_concept=ConceptFactory(concept_code='OMOP4822037'),
            episode_object_concept=ConceptFactory(concept_code='REGIMEN-1'),
            episode_type_concept=ConceptFactory(concept_code='OMOP4976890'),
        )

        _import(path)

        imported = PatientRecord.objects.get(organization__slug='dest-org').person
        episode = Episode.objects.get(person=imported)
        exposure = DrugExposure.objects.get(person=imported)
        assert episode.episode_id != 7001
        event = EpisodeEvent.objects.get()
        assert (event.episode_id, event.event_id) == (episode.episode_id, exposure.drug_exposure_id)
        assert event.episode_event_field_concept.concept_name == 'drug_exposure.drug_exposure_id'

    def test_an_event_whose_row_is_not_in_the_export_is_left_out_and_counted(self, tmp_path):
        org = OrganizationFactory(slug='src-org')
        _line_of_therapy(org)
        path = _export(tmp_path)
        EpisodeEvent.objects.all().delete()
        _wipe_source(org)
        payload = json.loads(path.read_text())
        payload['patients'][0]['omop']['episode_events'][0]['event_id'] = 987654321
        path.write_text(json.dumps(payload))

        printed = _import(path)

        assert Episode.objects.count() == 1 and EpisodeEvent.objects.count() == 0
        assert 'Episode events left out: 1' in printed

    def test_replacing_a_patient_removes_the_events_of_the_episodes_it_replaces(self, tmp_path):
        org = OrganizationFactory(slug='src-org')
        _line_of_therapy(org)
        path = _export(tmp_path)

        _import(path, replace=True)

        assert Episode.objects.count() == 1 and EpisodeEvent.objects.count() == 1
        assert EpisodeEvent.objects.get().episode_id == Episode.objects.get().episode_id

    def test_a_child_episode_follows_its_parent_to_the_new_id(self, tmp_path):
        org = OrganizationFactory(slug='src-org')
        person = _line_of_therapy(org)
        parent = Episode.objects.get()
        Episode.objects.create(
            episode_id=7002, person=person, episode_parent_id=parent.episode_id, episode_number=1,
            episode_start_date='2023-02-01', episode_concept=parent.episode_concept,
            episode_object_concept=parent.episode_object_concept,
            episode_type_concept=parent.episode_type_concept,
        )
        path = _export(tmp_path)
        EpisodeEvent.objects.all().delete()
        _wipe_source(org)
        # The exported ids are taken here, so both episodes must move.
        other = PersonFactory()
        for taken in (7001, 7002):
            Episode.objects.create(
                episode_id=taken, person=other, episode_start_date='2020-01-01',
                episode_concept=parent.episode_concept, episode_object_concept=parent.episode_object_concept,
                episode_type_concept=parent.episode_type_concept,
            )

        _import(path)

        imported = Episode.objects.exclude(person=other)
        child = imported.get(episode_parent_id__isnull=False)
        assert child.episode_id not in (7001, 7002)
        assert child.episode_parent_id == imported.get(episode_parent_id__isnull=True).episode_id

    def test_a_retracted_line_is_not_exported(self, tmp_path):
        org = OrganizationFactory(slug='src-org')
        _line_of_therapy(org)
        TherapyLineAssertion.objects.create(
            episode=Episode.objects.get(), state=TherapyLineAssertion.RETRACTED)

        omop = json.loads(_export(tmp_path).read_text())['patients'][0]['omop']

        assert omop['episodes'] == [] and omop['episode_events'] == []
        assert len(omop['drug_exposures']) == 1

    def test_an_event_whose_table_concept_is_not_held_here_is_counted_apart(self, tmp_path):
        org = OrganizationFactory(slug='src-org')
        _line_of_therapy(org)
        path = _export(tmp_path)
        EpisodeEvent.objects.all().delete()
        _wipe_source(org)
        Concept.objects.filter(concept_code='CDM150').delete()

        printed = _import(path)

        assert Episode.objects.count() == 1 and EpisodeEvent.objects.count() == 0
        assert 'by a concept this database does not hold' in printed
        assert 'not in the export' not in printed


class TestConceptResolution:
    """Concept ids differ between instances; an export says which concept each id was."""

    def _exported_hemoglobin(self, tmp_path):
        org = _build_cohort(n=1)
        concept = Concept.objects.get(concept_code='718-7')
        path = _export(tmp_path)
        _wipe_source(org)
        return path, concept

    def test_the_export_defines_every_concept_its_rows_name(self, tmp_path):
        path, concept = self._exported_hemoglobin(tmp_path)

        definition = json.loads(path.read_text())['concepts'][str(concept.concept_id)]

        assert definition['concept_code'] == '718-7'
        assert definition['vocabulary_id'] == concept.vocabulary_id
        assert definition['concept_name'] == 'Hemoglobin'

    def test_a_concept_held_here_under_another_id_is_followed(self, tmp_path):
        path, concept = self._exported_hemoglobin(tmp_path)
        exported_id = concept.concept_id
        Concept.objects.filter(pk=exported_id).update(concept_id=exported_id + 70_000)

        printed = _import(path)

        assert Measurement.objects.get().measurement_concept_id == exported_id + 70_000
        assert 'held here under another id' in printed

    def test_a_concept_this_database_lacks_goes_to_zero_unless_asked_for(self, tmp_path):
        path, concept = self._exported_hemoglobin(tmp_path)
        exported_id, vocabulary = concept.concept_id, concept.vocabulary_id
        concept.delete()

        printed = _import(path)
        assert Measurement.objects.get().measurement_concept_id == 0
        assert '--create-missing-concepts' in printed

        _import(path, replace=True, create_missing_concepts=True)
        created = Measurement.objects.get().measurement_concept
        assert (created.concept_id, created.vocabulary_id, created.concept_code) == (exported_id, vocabulary, '718-7')
        # A released vocabulary's concept is not marked as a local mint.
        assert created.source is None

    def test_an_id_that_names_another_concept_here_is_not_trusted(self, tmp_path):
        path, concept = self._exported_hemoglobin(tmp_path)
        Concept.objects.filter(pk=concept.concept_id).update(concept_code='2345-7', concept_name='Glucose')

        _import(path)

        assert Measurement.objects.get().measurement_concept_id == 0

    def test_a_created_concept_takes_a_new_id_when_its_exported_id_is_taken(self, tmp_path):
        path, concept = self._exported_hemoglobin(tmp_path)
        Concept.objects.filter(pk=concept.concept_id).update(concept_code='2345-7', concept_name='Glucose')

        _import(path, create_missing_concepts=True)

        created = Measurement.objects.get().measurement_concept
        assert created.concept_code == '718-7' and created.concept_id != concept.concept_id
        assert Concept.objects.get(pk=concept.concept_id).concept_code == '2345-7'

    def test_a_new_id_is_never_one_a_later_exported_concept_needs(self):
        """The id drawn for a taken one is the next free: the id another exported concept keeps."""
        base = LOCAL_CONCEPT_MIN_ID + 10
        for offset in range(1, 5):
            ConceptFactory(concept_id=base + offset, concept_code=f'HELD-{offset}')

        def definition(code):
            return {'vocabulary_id': 'phrame-labs', 'concept_code': code, 'concept_name': code,
                    'domain_id': 'Measurement', 'concept_class_id': 'Lab Test', 'standard_concept': None}

        definitions = {str(base + 2): definition('TAKEN-ID'), str(base + 5): definition('FREE-ID')}

        concept_map, report = resolve_concepts([base + 2, base + 5], definitions, create_missing=True)

        assert report['created'] == 2
        assert Concept.objects.get(concept_code='FREE-ID').concept_id == base + 5
        moved = Concept.objects.get(concept_code='TAKEN-ID')
        assert moved.concept_id not in range(base, base + 6)
        assert concept_map == {base + 2: moved.concept_id}
        assert moved.source == 'HealthKey'   # a local vocabulary's concept is a local mint
        assert Concept.objects.get(pk=base + 2).concept_code == 'HELD-2'

    def test_a_language_this_database_lacks_is_skipped_not_filed_under_no_concept(self, tmp_path):
        path, _concept = self._exported_hemoglobin(tmp_path)
        payload = json.loads(path.read_text())
        payload['patients'][0]['language_skills'] = [
            {'language_concept_id': 4180186, 'skill_level': SKILL_LEVEL_CHOICES[0][0]}]
        path.write_text(json.dumps(payload))

        _import(path)

        assert Measurement.objects.count() == 1
        assert not PersonLanguageSkill.objects.exists()

    def test_an_export_without_definitions_is_resolved_by_id_as_before(self, tmp_path):
        path, concept = self._exported_hemoglobin(tmp_path)
        payload = json.loads(path.read_text())
        del payload['concepts']
        path.write_text(json.dumps(payload))

        _import(path)
        assert Measurement.objects.get().measurement_concept_id == concept.concept_id

        with pytest.raises(CommandError, match='carries concept definitions'):
            _import(path, replace=True, create_missing_concepts=True)

    def test_a_dry_run_creates_no_concept(self, tmp_path):
        path, concept = self._exported_hemoglobin(tmp_path)
        concept.delete()

        printed = _import(path, dry_run=True, create_missing_concepts=True)

        assert 'would be created' in printed
        assert not Concept.objects.filter(concept_code='718-7').exists()
