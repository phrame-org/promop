"""Migration-backed aliases honor the approved FCM destination and curator edits."""
import importlib
import json
from pathlib import Path

import pytest

from omop_core.models import FieldConceptMapping, SourceCodeConceptMapping
from omop_core.mapping.code_resolution import resolve_source_code
from omop_core.services.patient_record_service import _LOINC_LAB_FIELDS
from tests.factories import ConceptFactory, VocabularyFactory
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

seed = importlib.import_module('omop_core.migrations.0285_approve_lab_extractor_aliases')
calcium_seed = importlib.import_module(
    'omop_core.migrations.0423_approve_calcium_aliases')
molar_seed = importlib.import_module(
    'omop_core.migrations.0432_approve_molar_crab_lab_aliases')


def test_alias_seed_covers_every_real_approved_extractor_alias():
    fixture = json.loads((Path(__file__).parents[1] / 'omop_core' / 'data'
                          / 'field_curation_v1.json').read_text())
    approved = {row['field_name']: row['concept_code'] for row in fixture['mappings']
                if row['status'] == 'approved' and row['vocabulary_id'] == 'LOINC'}
    expected = {code for code, (field, _) in _LOINC_LAB_FIELDS.items()
                if field in approved and code != approved[field]}
    # 0285 is applied history and still names the generator's old urine M-spike
    # code, which is not LOINC; 0385 retires that alias and the table dropped it.
    retired_by_0385 = {'32730-5'}
    aliases = (set(seed.ALIASES) | set(calcium_seed.ALIASES)
               | set(molar_seed.ALIASES))
    assert aliases - retired_by_0385 == expected
    assert retired_by_0385 <= set(seed.ALIASES)


def _seed():
    run_data_migration('0285_approve_lab_extractor_aliases', 'approve_aliases')


def test_seeds_approved_alias_before_athena_and_is_idempotent():
    FieldConceptMapping.objects.create(
        field_name='monoclonal_protein_serum', status='approved',
        vocabulary_id='LOINC', concept_code='33358-3', omop_table='measurement',
    )
    _seed()
    _seed()
    row = SourceCodeConceptMapping.objects.get(
        organization=None, source_vocabulary_id='LOINC', source_code='51435-6',
    )
    assert row.status == 'approved'
    assert row.target_concept_id == 3046299
    assert row.origin_system == 'lab-extractor-alias-v1'


def test_does_not_override_curated_source_mapping_or_proposed_field():
    FieldConceptMapping.objects.create(
        field_name='monoclonal_protein_serum', status='approved',
        vocabulary_id='LOINC', concept_code='33358-3', omop_table='measurement',
    )
    FieldConceptMapping.objects.create(
        field_name='kappa_flc', status='proposed', vocabulary_id='LOINC',
        concept_code='104544-2', omop_table='measurement',
    )
    curated = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='LOINC', source_code='51435-6', status='rejected',
    )
    _seed()
    curated.refresh_from_db()
    assert curated.status == 'rejected'
    assert not SourceCodeConceptMapping.objects.filter(
        source_vocabulary_id='LOINC', source_code='36916-5',
    ).exists()


def test_replaces_only_machine_generated_athena_identity():
    FieldConceptMapping.objects.create(
        field_name='monoclonal_protein_serum', status='approved',
        vocabulary_id='LOINC', concept_code='33358-3', omop_table='measurement',
    )
    source = ConceptFactory(
        concept_code='51435-6', vocabulary=VocabularyFactory(vocabulary_id='LOINC'),
    )
    identity = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='LOINC', source_code='51435-6',
        source_concept=source, target_concept=source, status='approved',
        origin='import', origin_system='athena-direct', source='Athena',
    )
    _seed()
    identity.refresh_from_db()
    assert identity.target_concept_id == 3046299
    assert identity.source_concept_id == source.concept_id
    assert identity.origin_system == 'lab-extractor-alias-v1'


def test_promotes_untouched_import_gap_but_not_curator_proposal():
    FieldConceptMapping.objects.create(
        field_name='kappa_flc', status='approved',
        vocabulary_id='LOINC', concept_code='104544-2', omop_table='measurement',
    )
    gap = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='LOINC', source_code='36916-5', status='proposed',
        origin='import', origin_system='fhir-upload', occurrence_count=17,
    )
    curated = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='LOINC', source_code='80515-0', status='proposed',
        origin='curator',
    )
    _seed()
    gap.refresh_from_db()
    curated.refresh_from_db()
    assert gap.status == 'approved'
    assert gap.target_concept_id == 1091621
    assert gap.occurrence_count == 17
    assert curated.status == 'proposed'


def test_import_resolver_uses_auto_approved_alias_after_athena_load():
    target = ConceptFactory(
        concept_id=3046299, concept_code='33358-3',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC'),
    )
    FieldConceptMapping.objects.create(
        field_name='monoclonal_protein_serum', concept=target,
        status='approved', vocabulary_id='LOINC', concept_code='33358-3',
        omop_table='measurement',
    )
    _seed()

    resolved, mapping = resolve_source_code(
        source_code='51435-6', source_vocabulary_id='LOINC',
        omop_table='measurement',
    )
    assert resolved == target
    assert mapping.status == 'approved'


calcium_mapping_seed = importlib.import_module(
    'omop_core.migrations.0422_calcium_field_mappings')


def _calcium_field_mapping():
    return FieldConceptMapping.objects.create(
        field_name='ionized_calcium_mg_dl', status='approved',
        vocabulary_id='LOINC', concept_code='17863-2',
        omop_table='measurement', source_value='17863-2',
    )


def test_calcium_alias_seed_is_idempotent_and_approves_both_si_codes():
    _calcium_field_mapping()
    FieldConceptMapping.objects.create(
        field_name='albumin_corrected_serum_calcium_mg_dl', status='approved',
        vocabulary_id='LOINC', concept_code='46099-8',
        omop_table='measurement', source_value='46099-8',
    )
    run_data_migration('0423_approve_calcium_aliases', 'approve_calcium_aliases')
    run_data_migration('0423_approve_calcium_aliases', 'approve_calcium_aliases')
    aliases = {
        row.source_code: row
        for row in SourceCodeConceptMapping.objects.filter(
            organization=None, source_vocabulary_id='LOINC',
            source_code__in=['1995-0', '29265-6'],
        )
    }
    assert aliases['1995-0'].target_concept_id == 3027694
    assert aliases['29265-6'].target_concept_id == 3047107
    assert all(row.status == 'approved' for row in aliases.values())
    assert SourceCodeConceptMapping.objects.filter(
        organization=None, source_vocabulary_id='LOINC',
        source_code__in=['1995-0', '29265-6'],
    ).count() == 2


def test_calcium_alias_seed_respects_curator_notes_and_decisions():
    _calcium_field_mapping()
    FieldConceptMapping.objects.create(
        field_name='albumin_corrected_serum_calcium_mg_dl', status='approved',
        vocabulary_id='LOINC', concept_code='46099-8',
        omop_table='measurement', source_value='46099-8',
    )
    rejected = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='LOINC', source_code='1995-0', status='rejected',
    )
    from django.utils import timezone
    noted = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='LOINC', source_code='29265-6', status='approved',
        origin='import', origin_system='athena-direct', source='Athena',
        notes='Curator note', curator_note_at=timezone.now(),
    )
    run_data_migration('0423_approve_calcium_aliases', 'approve_calcium_aliases')
    rejected.refresh_from_db()
    noted.refresh_from_db()
    assert rejected.status == 'rejected'
    assert noted.target_concept_id == 3047107
    assert noted.notes == 'Curator note'
    assert noted.curator_note_at is not None


def test_calcium_mapping_seed_uses_a_distinct_projection_key_on_collision():
    FieldConceptMapping.objects.create(
        field_name='serum_calcium_mg_dl', status='approved',
        vocabulary_id='LOINC', concept_code='17861-6',
        omop_table='measurement', source_value='17863-2',
    )
    run_data_migration(
        '0422_calcium_field_mappings', 'seed_mappings')
    mapping = FieldConceptMapping.objects.get(field_name='ionized_calcium_mg_dl')
    assert mapping.concept_code == '17863-2'
    assert mapping.source_value
    assert mapping.source_value != '17863-2'


def _seed_molar():
    run_data_migration('0432_approve_molar_crab_lab_aliases', 'approve_molar_aliases')


def _crab_field_mappings():
    for field, code in (('serum_calcium_mg_dl', '17861-6'),
                        ('serum_creatinine_mg_dl', '2160-0'),
                        ('hemoglobin_g_dl', '718-7')):
        FieldConceptMapping.objects.create(
            field_name=field, status='approved', vocabulary_id='LOINC',
            concept_code=code, omop_table='measurement', source_value=code,
        )


def test_the_molar_crab_aliases_are_approved_once():
    _crab_field_mappings()
    _seed_molar()
    _seed_molar()

    rows = SourceCodeConceptMapping.objects.filter(
        organization=None, source_vocabulary_id='LOINC', status='approved')
    assert sorted(rows.values_list('source_code', 'target_concept_id')) == [
        ('14682-9', 3016723), ('2000-8', 3006906), ('59260-0', 3000963)]


def test_the_molar_seed_takes_over_an_unreviewed_htfhir_identity_only():
    """The HT-FHIR crossmap import files a code as a proposal for its own
    concept; a reviewed, rejected or curator-made row is a decision."""
    from patient_portal.models import Identity

    _crab_field_mappings()
    loinc = VocabularyFactory(vocabulary_id='LOINC')
    concepts = {code: ConceptFactory(concept_code=code, vocabulary=loinc)
                for code in molar_seed.ALIASES}

    def proposal(code, **extra):
        return SourceCodeConceptMapping.objects.create(**{
            'source_vocabulary_id': 'LOINC', 'source_code': code,
            'target_concept': concepts[code], 'status': 'proposed',
            'origin': 'import', 'origin_system': 'HT-FHIR', 'source': 'HT-FHIR',
            **extra})

    machine = proposal('2000-8')
    reviewed = proposal('14682-9', reviewer=Identity.objects.create(
        issuer='local', sub='alias-curator', uid='alias-curator'))
    rejected = proposal('59260-0', status='rejected')

    _seed_molar()

    for row in (machine, reviewed, rejected):
        row.refresh_from_db()
    assert (machine.status, machine.target_concept_id) == ('approved', 3006906)
    assert machine.source_concept_id == concepts['2000-8'].concept_id
    assert reviewed.status == 'proposed'
    assert rejected.status == 'rejected'
