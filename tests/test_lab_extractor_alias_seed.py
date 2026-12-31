"""Migration-backed aliases honor the approved FCM destination and curator edits."""
import importlib
import json
from pathlib import Path

import pytest

from omop_core.models import (
    Concept, FieldConceptMapping, FieldConceptMappingConcept, SourceCodeConceptMapping,
)
from omop_core.mapping.code_resolution import resolve_source_code
from omop_core.services.field_concept_resolution import resolve_field_concept_mappings
from omop_core.services.patient_record_service import (
    _LOINC_LAB_FIELDS, resolve_lab_code_fields,
)
from tests.factories import ConceptFactory, VocabularyFactory
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

seed = importlib.import_module('omop_core.migrations.0285_approve_lab_extractor_aliases')
calcium_seed = importlib.import_module(
    'omop_core.migrations.0423_approve_calcium_aliases')
molar_seed = importlib.import_module(
    'omop_core.migrations.0432_attach_molar_crab_lab_concepts')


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
    # The molar CRAB codes are additional concepts of their field, not aliases.
    molar = {code for _, code in molar_seed.MOLAR_CONCEPTS.values()}
    assert {row['field_name']: [e['concept_code'] for e in row['additional_concepts']]
            for row in fixture['mappings'] if row.get('additional_concepts')} == {
        field: [code] for field, (_, code) in molar_seed.MOLAR_CONCEPTS.items()}
    aliases = set(seed.ALIASES) | set(calcium_seed.ALIASES) | molar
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
    run_data_migration('0432_attach_molar_crab_lab_concepts', 'attach_molar_concepts')


@pytest.fixture
def crab_mappings():
    """The three approved mass mappings and every LOINC concept involved."""
    loinc = VocabularyFactory(vocabulary_id='LOINC')
    mappings = {}
    for field, (mass, molar) in molar_seed.MOLAR_CONCEPTS.items():
        ConceptFactory(concept_code=molar, vocabulary=loinc)
        mappings[field] = FieldConceptMapping.objects.create(
            field_name=field, status='approved', vocabulary_id='LOINC',
            concept=ConceptFactory(concept_code=mass, vocabulary=loinc),
            concept_code='', omop_table='measurement', source_value=mass,
        )
    return mappings


def _attached():
    return set(FieldConceptMappingConcept.objects.values_list(
        'mapping__field_name', 'concept__concept_code', 'status'))


def test_the_molar_concepts_are_attached_once(crab_mappings):
    """The mapping is matched by its concept, so a blank code column is fine."""
    _seed_molar()
    _seed_molar()

    assert _attached() == {
        ('serum_calcium_mg_dl', '2000-8', 'approved'),
        ('serum_creatinine_mg_dl', '14682-9', 'approved'),
        ('hemoglobin_g_dl', '59260-0', 'approved'),
    }
    routes = resolve_lab_code_fields()
    assert {code: routes[code][0] for code in ('2000-8', '14682-9', '59260-0')} == {
        '2000-8': 'serum_calcium_mg_dl', '14682-9': 'serum_creatinine_mg_dl',
        '59260-0': 'hemoglobin_g_dl'}
    assert not SourceCodeConceptMapping.objects.exists()


@pytest.mark.parametrize('source_value', ['', '59260-0', 'LAB-A'])
def test_the_molar_seed_respects_the_curator(crab_mappings, source_value):
    """A rejected concept stays rejected, a re-pointed field gets nothing, and
    neither the migration nor a later vocabulary load turns them back on."""
    hemoglobin = crab_mappings['hemoglobin_g_dl']
    FieldConceptMappingConcept.objects.create(
        mapping=hemoglobin, status='rejected', source_value=source_value,
        concept=Concept.objects.get(concept_code='59260-0'))
    calcium = crab_mappings['serum_calcium_mg_dl']
    calcium.concept = ConceptFactory(
        concept_code='49765-1', vocabulary=VocabularyFactory(vocabulary_id='LOINC'))
    calcium.save()

    _seed_molar()
    resolve_field_concept_mappings()

    assert _attached() == {('serum_creatinine_mg_dl', '14682-9', 'approved'),
                           ('hemoglobin_g_dl', '59260-0', 'rejected')}
    assert '59260-0' not in resolve_lab_code_fields()


def test_a_vocabulary_load_attaches_them_on_a_fresh_install(crab_mappings):
    """Migrations run before the vocabulary there, so 0432 finds no concept."""
    assert resolve_field_concept_mappings(dry_run=True).attached == 3
    assert not _attached()
    assert resolve_field_concept_mappings().attached == 3
    assert resolve_field_concept_mappings().attached == 0
    assert '14682-9' in resolve_lab_code_fields()


@pytest.mark.parametrize('attach', [_seed_molar, resolve_field_concept_mappings])
@pytest.mark.parametrize('status, served', [('proposed', True), ('rejected', False)])
def test_a_mapping_awaiting_approval_gets_its_molar_concept(
        crab_mappings, attach, status, served):
    """Routing reads it once the mapping is approved, with no later step."""
    mapping = crab_mappings['hemoglobin_g_dl']
    FieldConceptMapping.objects.filter(pk=mapping.pk).update(status=status)
    attach()
    assert mapping.additional_concepts.exists() is served
    FieldConceptMapping.objects.filter(pk=mapping.pk).update(status='approved')
    assert ('59260-0' in resolve_lab_code_fields()) is served


def test_a_dry_run_counts_what_unresolved_mappings_would_get(crab_mappings):
    FieldConceptMapping.objects.update(concept=None)
    for mapping in crab_mappings.values():
        FieldConceptMapping.objects.filter(pk=mapping.pk).update(
            concept_code=mapping.source_value)
    assert resolve_field_concept_mappings(dry_run=True).attached == 3
    assert resolve_field_concept_mappings().attached == 3


@pytest.mark.parametrize('field, mass, extra, source_value, routed', [
    ('hemoglobin_g_dl', '718-7', '20509-6', '', True),
    ('hemoglobin_g_dl', '718-7', '20509-6', '20509-6', True),
    # A code cannot say "only as LAB-A spells it".
    ('hemoglobin_g_dl', '718-7', '20509-6', 'LAB-A', False),
    # The glucose reader does not convert units: 5.5 mmol/L would be 5.5 mg/dL.
    ('glucose_mg_dl', '2345-7', '14749-6', '', False),
])
def test_an_additional_concept_is_routed_where_its_unit_is_read(
        field, mass, extra, source_value, routed):
    loinc = VocabularyFactory(vocabulary_id='LOINC')
    mapping = FieldConceptMapping.objects.create(
        field_name=field, status='approved', vocabulary_id='LOINC', concept_code=mass,
        concept=ConceptFactory(concept_code=mass, vocabulary=loinc),
        omop_table='measurement', source_value=mass)
    FieldConceptMappingConcept.objects.create(
        mapping=mapping, status='approved', source_value=source_value,
        concept=ConceptFactory(concept_code=extra, vocabulary=loinc))
    assert (extra in resolve_lab_code_fields()) is routed
