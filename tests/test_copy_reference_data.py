"""copy_reference_data: reference rows cross instances by natural key, links resolve on arrival.

Both instances are the test database here: read, wipe, apply. That is the same
round trip a real copy makes between two databases.
"""
from collections.abc import Callable

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from omop_core.management.commands import copy_reference_data
from omop_core.models import (
    Concept,
    ConceptMappingPriority,
    Disease,
    DiseaseTherapyRegimen,
    Ethnicity,
    MappingDestinationCandidate,
    MutationCode,
    MutationGene,
    Organization,
    SourceCodeConceptMapping,
    TherapyComponent,
    TherapyOutcome,
    TherapyRegimen,
    TherapyRegimenComponent,
    TherapyRound,
    Vocabulary,
)
from omop_core.services.reference_transfer import (
    apply_reference,
    apply_wearable_mappings,
    read_reference,
    read_wearable_mappings,
)
from omop_core.services.field_curation_transfer import TransferStats
from omop_core.services.instance_copy import register_source_connection
from tests.factories import ConceptFactory, ConceptClassFactory, DomainFactory, VocabularyFactory

pytestmark = pytest.mark.django_db


def _hk_concept(code: str = 'hkd:revlimid', concept_id: int = 2_000_000_500) -> Concept:
    """A HealthKey-minted drug placeholder."""
    return ConceptFactory(
        concept_id=concept_id, concept_code=code, concept_name='Revlimid placeholder',
        vocabulary=VocabularyFactory(vocabulary_id='phrame-drug', vocabulary_name='phrame-drug'),
        domain=DomainFactory(domain_id='Drug', domain_name='Drug'),
        concept_class=ConceptClassFactory(concept_class_id='Drug', concept_class_name='Drug'),
        standard_concept=None, source='HealthKey',
    )


def _hemonc() -> Vocabulary:
    """The HemOnc vocabulary row, so HemOnc concepts have a real vocabulary FK."""
    return VocabularyFactory(vocabulary_id='HemOnc', vocabulary_name='HemOnc')


def _roundtrip(wipe: Callable[[], None]) -> TransferStats:
    """Read reference data, run wipe, then write it back."""
    payload = read_reference('default')
    wipe()
    return apply_reference(payload)


def test_lookups_and_their_links_are_recreated():
    gene = MutationGene.objects.create(code='TP53', title='TP53')
    MutationCode.objects.create(code='TP53-R175H', title='TP53 R175H', gene=gene)
    Ethnicity.objects.create(code='hispanic', title='Hispanic or Latino')

    def wipe():
        MutationCode.objects.all().delete()
        MutationGene.objects.all().delete()
        Ethnicity.objects.all().delete()

    _roundtrip(wipe)

    assert MutationCode.objects.get(code='TP53-R175H').gene.code == 'TP53'
    assert Ethnicity.objects.filter(code='hispanic').exists()


def test_existing_rows_are_overwritten_by_natural_key():
    Ethnicity.objects.create(code='hispanic', title='Hispanic or Latino', llm_hint='source hint')
    payload = read_reference('default')
    Ethnicity.objects.filter(code='hispanic').update(llm_hint='local hint')

    stats = apply_reference(payload)

    assert Ethnicity.objects.get(code='hispanic').llm_hint == 'source hint'
    assert stats.updated['Ethnicity'] == 1
    assert Ethnicity.objects.count() == 1


def test_a_copied_mapping_is_stamped_with_this_instances_clock():
    """updated_at is auto_now, which bulk writes skip; a copied row carries the
    source's clock in the payload, and a warehouse reading this instance's
    updated_since delta would never see it (#2451)."""
    from datetime import datetime, timezone as dt_timezone
    from django.utils import timezone

    long_ago = datetime(2020, 1, 1, tzinfo=dt_timezone.utc)
    row = SourceCodeConceptMapping.objects.create(source_vocabulary_id='ICD10CM', source_code='Z00.0')
    SourceCodeConceptMapping.objects.filter(pk=row.pk).update(updated_at=long_ago)
    payload = read_reference('default')
    assert payload  # the source's rows carry the old timestamp
    before = timezone.now()

    apply_reference(payload)  # overwrite ...
    assert SourceCodeConceptMapping.objects.get(pk=row.pk).updated_at >= before
    SourceCodeConceptMapping.objects.filter(pk=row.pk).delete()
    apply_reference(payload)  # ... and create
    assert SourceCodeConceptMapping.objects.get(source_code='Z00.0').updated_at >= before


def test_therapy_links_and_outcome_diseases_follow_codes_not_ids():
    concept = ConceptFactory(concept_id=35_100_001, concept_code='R-CHOP', vocabulary=_hemonc())
    regimen = TherapyRegimen.objects.create(code='r-chop', title='R-CHOP', concept=concept)
    component = TherapyComponent.objects.create(code='rituximab', title='Rituximab')
    TherapyRegimenComponent.objects.create(regimen=regimen, component=component)
    disease = Disease.objects.create(code='fl', title='Follicular lymphoma')
    TherapyOutcome.objects.create(code='cr', title='Complete response', value='CR').diseases.add(disease)

    def wipe():
        TherapyRegimenComponent.objects.all().delete()
        TherapyOutcome.objects.all().delete()
        for model in (TherapyRegimen, TherapyComponent, Disease):
            model.objects.all().delete()
        # Recreated with a different pk, as on another instance.
        Disease.objects.create(code='other', title='Other')

    _roundtrip(wipe)

    link = TherapyRegimenComponent.objects.get()
    assert (link.regimen.code, link.component.code) == ('r-chop', 'rituximab')
    assert link.regimen.concept_id == concept.concept_id
    assert list(TherapyOutcome.objects.get(code='cr').diseases.values_list('code', flat=True)) == ['fl']


def test_missing_concept_is_cleared_and_reported():
    concept = ConceptFactory(concept_id=35_100_002, concept_code='BR', vocabulary=_hemonc())
    TherapyRegimen.objects.create(code='br', title='BR', concept=concept)

    def wipe():
        TherapyRegimen.objects.all().delete()
        Concept.objects.filter(pk=concept.pk).delete()

    stats = _roundtrip(wipe)

    assert TherapyRegimen.objects.get(code='br').concept_id is None
    assert stats.cleared_concepts == 1
    assert any('HemOnc:BR' in w for w in stats.warnings)


def test_healthkey_concept_gets_a_local_id_and_mappings_resolve_to_it():
    placeholder = _hk_concept()
    mapping = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='RxNorm', source_code='337535', target_concept=placeholder,
        destination_vocabulary_id='phrame-drug', omop_table='drug_exposure', status='proposed',
        domain_id='Drug',
    )
    MappingDestinationCandidate.objects.create(
        mapping=mapping, target_vocabulary_id='phrame-drug', target_concept_code='hkd:revlimid',
        target_concept=placeholder,
    )

    def wipe():
        SourceCodeConceptMapping.objects.all().delete()
        Concept.objects.filter(pk=placeholder.pk).delete()
        # Another instance already used that id for something else.
        _hk_concept(code='hkd:unrelated', concept_id=placeholder.pk)

    _roundtrip(wipe)

    copied = Concept.objects.get(vocabulary_id='phrame-drug', concept_code='hkd:revlimid')
    assert copied.concept_id != placeholder.pk
    assert SourceCodeConceptMapping.objects.get(source_code='337535').target_concept_id == copied.concept_id
    candidate = MappingDestinationCandidate.objects.get()
    assert (candidate.mapping.source_code, candidate.target_concept_id) == ('337535', copied.concept_id)


def test_candidates_follow_same_code_to_the_right_hospital_mapping():
    placeholder = _hk_concept()
    organizations = [
        Organization.objects.create(name='Hospital A', slug='candidate-hospital-a'),
        Organization.objects.create(name='Hospital B', slug='candidate-hospital-b'),
    ]
    for index, organization in enumerate(organizations):
        mapping = SourceCodeConceptMapping.objects.create(
            organization=organization,
            source_vocabulary_id='http://open.epic.com/FHIR/StructureDefinition/observation-flowsheet-id',
            source_code='10627', target_concept=placeholder,
            destination_vocabulary_id='phrame-drug', omop_table='measurement',
            status='proposed', domain_id='Measurement',
        )
        MappingDestinationCandidate.objects.create(
            mapping=mapping, target_vocabulary_id='phrame-drug',
            target_concept_code=f'hkd:candidate-{index}', target_concept=placeholder,
        )

    _roundtrip(lambda: SourceCodeConceptMapping.objects.all().delete())

    assert {
        (candidate.mapping.organization.slug, candidate.target_concept_code)
        for candidate in MappingDestinationCandidate.objects.select_related(
            'mapping__organization'
        )
    } == {
        ('candidate-hospital-a', 'hkd:candidate-0'),
        ('candidate-hospital-b', 'hkd:candidate-1'),
    }


def test_dry_run_writes_nothing():
    Ethnicity.objects.create(code='hispanic', title='Hispanic or Latino')
    payload = read_reference('default')
    Ethnicity.objects.all().delete()

    stats = apply_reference(payload, dry_run=True)

    assert stats.created['Ethnicity'] == 1
    assert not Ethnicity.objects.exists()


def test_command_requires_a_source_url(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv('SOURCE_DATABASE_URL', raising=False)
    with pytest.raises(CommandError, match='SOURCE_DATABASE_URL'):
        call_command('copy_reference_data')


def test_source_failure_is_reported_as_a_command_error(monkeypatch: pytest.MonkeyPatch):
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError('connection lost mid-stream')

    monkeypatch.setattr(copy_reference_data.Command, '_warn_on_release_mismatch', lambda self: None)
    monkeypatch.setattr(copy_reference_data, 'read_reference', lambda *a, **k: {})
    monkeypatch.setattr(copy_reference_data, 'apply_reference', boom)
    with pytest.raises(CommandError, match='Could not copy from the source database'):
        call_command('copy_reference_data', '--source-url', 'postgresql://u:p@localhost/db')


def test_source_connection_is_registered_read_only():
    from django.db import connections

    alias = 'test_copy_source'
    try:
        register_source_connection('postgresql://u:p@example.invalid:5432/instance_a', alias)
        config = connections.databases[alias]
        assert (config['NAME'], config['HOST']) == ('instance_a', 'example.invalid')
        assert config['OPTIONS']['options'] == '-c default_transaction_read_only=on'
    finally:
        connections.databases.pop(alias, None)


def test_source_connection_carries_the_defaults_django_applies_at_startup():
    """Without them the first query on a late alias dies on KeyError: 'TIME_ZONE'."""
    from django.db import connections
    from django.db.utils import ConnectionHandler

    alias = 'test_copy_source_defaults'
    try:
        register_source_connection('postgresql://u:p@example.invalid:5432/instance_a', alias)
        config = connections.databases[alias]
        default = ConnectionHandler({'default': {
            'ENGINE': config['ENGINE'], 'NAME': 'instance_a',
        }}).settings['default']
        assert set(default) <= set(config)
        assert set(default['TEST']) <= set(config['TEST'])
    finally:
        connections.databases.pop(alias, None)


def test_lab_markers_copy_by_loinc_code():
    from patient_portal.models import LabMarker

    LabMarker.objects.create(loinc_code='718-7', label='Hemoglobin', rank=11, panels=['CBC'])
    LabMarker.objects.create(loinc_code='48378-4', rank=1, disease_slugs=['myeloma'])
    payload = read_reference('default')
    LabMarker.objects.filter(loinc_code='718-7').update(rank=99, panels=[])
    LabMarker.objects.filter(loinc_code='48378-4').delete()

    stats = apply_reference(payload)

    assert LabMarker.objects.get(loinc_code='718-7').rank == 11
    assert LabMarker.objects.get(loinc_code='718-7').panels == ['CBC']
    assert LabMarker.objects.get(loinc_code='48378-4').disease_slugs == ['myeloma']
    assert stats.updated['LabMarker'] == 1
    assert LabMarker.objects.count() == 2


def _therapy_fixture() -> tuple[TherapyRegimen, TherapyComponent, Disease]:
    concept = ConceptFactory(concept_id=35_100_010, concept_code='VRd', vocabulary=_hemonc())
    regimen = TherapyRegimen.objects.create(code='vrd', title='VRd', concept=concept)
    component = TherapyComponent.objects.create(code='bortezomib', title='Bortezomib')
    TherapyRegimenComponent.objects.create(regimen=regimen, component=component)
    disease = Disease.objects.create(code='C3242', title='Multiple Myeloma')
    round_obj = TherapyRound.objects.create(code='first_line_therapy', title='First Line Therapy')
    DiseaseTherapyRegimen.objects.create(disease=disease, round=round_obj, regimen=regimen)
    return regimen, component, disease


def test_only_therapy_copies_its_lookups_and_leaves_other_reference_data_alone():
    from omop_core.services.reference_transfer import GROUPS

    _therapy_fixture()
    Ethnicity.objects.create(code='hispanic', title='Hispanic or Latino')
    payload = read_reference('default', tables=GROUPS['therapy'])

    # Wipe both the therapy rows and an unrelated lookup: only therapy must come back.
    TherapyRegimenComponent.objects.all().delete()
    DiseaseTherapyRegimen.objects.all().delete()
    TherapyRegimen.objects.all().delete()
    TherapyComponent.objects.all().delete()
    Disease.objects.all().delete()
    TherapyRound.objects.all().delete()
    Ethnicity.objects.all().delete()

    stats = apply_reference(payload, tables=GROUPS['therapy'])

    link = TherapyRegimenComponent.objects.get()
    assert (link.regimen.code, link.component.code) == ('vrd', 'bortezomib')
    # The round and disease the link points at travel with it, or the link clears.
    assert DiseaseTherapyRegimen.objects.get().round.code == 'first_line_therapy'
    assert not Ethnicity.objects.exists()
    assert stats.created['TherapyRegimen'] == 1
    assert 'Ethnicity' not in stats.created


def test_a_filtered_selection_is_closed_over_its_foreign_keys():
    from omop_core.services.reference_transfer import copied_tables, selected_tables

    chosen = selected_tables(['DiseaseTherapyRegimen'])
    labels = {table.label for table in chosen}
    assert {'DiseaseTherapyRegimen', 'Disease', 'TherapyRound', 'TherapyRegimen'} <= labels
    copied_models = {table.model for table in copied_tables()}
    chosen_models = {t.model for t in chosen}
    for table in chosen:
        for field in (*table.model._meta.concrete_fields, *table.model._meta.many_to_many):
            if not field.is_relation:
                continue
            if field.related_model in copied_models:
                assert field.related_model in chosen_models, (
                    f'{table.label}.{field.name} points at a table the selection left behind')


def test_an_unknown_table_is_refused_with_the_known_names():
    from omop_core.services.reference_transfer import selected_tables

    with pytest.raises(ValueError, match='TherapyRegimen'):
        selected_tables(['NoSuchTable'])


def test_a_filtered_payload_is_not_silently_applied_unfiltered():
    from omop_core.services.reference_transfer import GROUPS

    payload = read_reference('default', tables=['Ethnicity'])
    with pytest.raises(ValueError, match='does not carry'):
        apply_reference(payload, tables=GROUPS['therapy'])
    with pytest.raises(ValueError, match='unfiltered'):
        apply_reference(payload)


def test_an_unknown_group_is_refused_by_the_command():
    with pytest.raises(CommandError):
        call_command(
            'copy_reference_data', '--source-url', 'postgresql://u:p@example.invalid/db',
            '--only', 'no-such-group')


def test_the_command_narrows_a_run_to_the_named_group(monkeypatch: pytest.MonkeyPatch):
    seen: dict[str, object] = {}

    def fake_read(using, stream=False, tables=None):
        seen['read'] = tables
        return {
            'local_concepts': {'vocabularies': [], 'domains': [], 'classes': [], 'concepts': []},
            'tables': {}, 'curation': {}, 'candidates': [], 'axis_variants': [],
        }

    def fake_apply(payload, prune=False, dry_run=False, tables=None):
        seen['apply'] = tables
        return TransferStats()

    monkeypatch.setattr(copy_reference_data, 'read_reference', fake_read)
    monkeypatch.setattr(copy_reference_data, 'apply_reference', fake_apply)
    monkeypatch.setattr(copy_reference_data.Command, '_warn_on_release_mismatch', lambda self: None)

    call_command(
        'copy_reference_data', '--source-url', 'postgresql://u:p@example.invalid/db',
        '--only', 'therapy')

    assert seen['read'] == seen['apply']
    assert 'TherapyRegimen' in seen['read']
    assert 'Disease' in seen['read']


def test_prune_is_refused_on_a_filtered_run():
    with pytest.raises(CommandError, match='--prune'):
        call_command(
            'copy_reference_data', '--source-url', 'postgresql://u:p@example.invalid/db',
            '--only', 'therapy', '--prune')


def test_second_therapy_run_creates_nothing():
    from omop_core.services.reference_transfer import GROUPS

    _therapy_fixture()
    payload = read_reference('default', tables=GROUPS['therapy'])
    apply_reference(payload, tables=GROUPS['therapy'])

    stats = apply_reference(payload, tables=GROUPS['therapy'])

    assert not {k: v for k, v in stats.created.items() if v}
    assert not {k: v for k, v in stats.skipped.items() if v}
    assert TherapyRegimenComponent.objects.count() == 1
    assert DiseaseTherapyRegimen.objects.count() == 1


def test_a_host_without_patient_portal_skips_the_lab_marker_table(monkeypatch: pytest.MonkeyPatch):
    from django.apps import apps as django_apps

    from omop_core.services import reference_transfer

    real = django_apps.is_installed
    monkeypatch.setattr(
        django_apps, 'is_installed',
        lambda app_label: False if app_label == 'patient_portal' else real(app_label))
    reference_transfer.copied_tables.cache_clear()
    reference_transfer._related_keys.cache_clear()
    try:
        assert 'LabMarker' not in {t.label for t in reference_transfer.copied_tables()}
        assert reference_transfer.unavailable_tables() == ['LabMarker']

        # The full copy still runs: a host with no patient data table is not a failure.
        Ethnicity.objects.create(code='hispanic', title='Hispanic or Latino')
        payload = read_reference('default')
        Ethnicity.objects.all().delete()
        apply_reference(payload)
        assert Ethnicity.objects.filter(code='hispanic').exists()
    finally:
        reference_transfer.copied_tables.cache_clear()
        reference_transfer._related_keys.cache_clear()


def test_an_outcome_targets_disease_through_its_m2m_link():
    from omop_core.services.reference_transfer import selected_tables

    chosen = selected_tables(['TherapyOutcome'])

    assert 'Disease' in {table.label for table in chosen}


def test_an_outcome_keeps_its_diseases_when_only_outcomes_are_selected():
    disease = Disease.objects.create(code='fl', title='Follicular lymphoma')
    TherapyOutcome.objects.create(code='cr', title='Complete response', value='CR').diseases.add(disease)
    payload = read_reference('default', tables=['TherapyOutcome'])
    assert 'Disease' in payload['tables']

    Disease.objects.all().delete()
    TherapyOutcome.objects.all().delete()
    apply_reference(payload, tables=['TherapyOutcome'])

    assert list(
        TherapyOutcome.objects.get(code='cr').diseases.values_list('code', flat=True)
    ) == ['fl']


def test_a_filtered_run_leaves_field_and_code_mappings_alone():
    from omop_core.services.reference_transfer import GROUPS

    _therapy_fixture()
    mapping = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='ICD10CM', source_code='Z00.0')
    payload = read_reference('default', tables=GROUPS['therapy'])
    assert payload['curation'] == {}

    SourceCodeConceptMapping.objects.filter(pk=mapping.pk).update(source_code='Z99.9')
    apply_reference(payload, tables=GROUPS['therapy'])

    assert SourceCodeConceptMapping.objects.get(pk=mapping.pk).source_code == 'Z99.9'


def test_a_skipped_row_is_not_counted_as_a_cleared_link():
    concept = ConceptFactory(concept_id=35_100_020, concept_code='PRI', vocabulary=_hemonc())
    ConceptMappingPriority.objects.create(concept=concept, position=1)
    payload = read_reference('default')

    ConceptMappingPriority.objects.all().delete()
    Concept.objects.filter(pk=concept.pk).delete()
    stats = apply_reference(payload)

    assert stats.skipped['ConceptMappingPriority'] == 1
    assert stats.cleared_concepts == 0


def test_a_code_mapping_concept_cleared_is_counted():
    concept = ConceptFactory(concept_id=35_100_030, concept_code='NOPE', vocabulary=_hemonc())
    SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='ICD10CM', source_code='Z00.0', source_concept=concept)
    payload = read_reference('default')

    Concept.objects.filter(pk=concept.pk).delete()
    stats = apply_reference(payload)

    assert stats.cleared_concepts >= 1
    assert SourceCodeConceptMapping.objects.get(source_code='Z00.0').source_concept_id is None


def test_person_labels_come_from_the_source_when_this_host_has_no_patient_portal(
    monkeypatch: pytest.MonkeyPatch,
):
    from django.apps import apps as django_apps
    from patient_portal.models import Identity

    from omop_core.services import reference_transfer
    from omop_core.services.field_mapping_provenance import CURATOR_PROVENANCE

    Identity.objects.create(issuer='urn:test', sub='abc', uid='urn:test:abc', name='Lars Burgess')
    for code, origin in (('A1', 'Lars Burgess'), ('A2', 'urn:test|abc'), ('A3', 'Epic import')):
        SourceCodeConceptMapping.objects.create(
            source_vocabulary_id='ICD10CM', source_code=code, origin_system=origin)

    real = django_apps.is_installed
    monkeypatch.setattr(
        django_apps, 'is_installed',
        lambda label: False if label == 'patient_portal' else real(label))
    reference_transfer.copied_tables.cache_clear()
    reference_transfer._related_keys.cache_clear()
    try:
        apply_reference(read_reference('default'))
    finally:
        reference_transfer.copied_tables.cache_clear()
        reference_transfer._related_keys.cache_clear()

    assert {
        m.source_code: m.origin_system
        for m in SourceCodeConceptMapping.objects.filter(source_code__in=['A1', 'A2', 'A3'])
    } == {'A1': CURATOR_PROVENANCE, 'A2': CURATOR_PROVENANCE, 'A3': 'Epic import'}


def test_selected_tables_accepts_a_model_label_in_any_case():
    from omop_core.services.reference_transfer import selected_tables

    labels = {table.label for table in selected_tables(['omop_core.therapyregimen'])}

    assert 'TherapyRegimen' in labels


def test_the_command_accepts_a_table_label(monkeypatch: pytest.MonkeyPatch):
    seen: dict[str, object] = {}

    def fake_read(using, stream=False, tables=None):
        seen['read'] = tables
        return {
            'local_concepts': {'vocabularies': [], 'domains': [], 'classes': [], 'concepts': []},
            'tables': {}, 'curation': {}, 'candidates': [], 'axis_variants': [],
        }

    def fake_apply(payload, prune=False, dry_run=False, tables=None):
        seen['apply'] = tables
        return TransferStats()

    monkeypatch.setattr(copy_reference_data, 'read_reference', fake_read)
    monkeypatch.setattr(copy_reference_data, 'apply_reference', fake_apply)
    monkeypatch.setattr(copy_reference_data.Command, '_warn_on_release_mismatch', lambda self: None)

    call_command(
        'copy_reference_data', '--source-url', 'postgresql://u:p@example.invalid/db',
        '--table', 'omop_core.DiseaseTherapyRegimen')

    assert seen['read'] == seen['apply']
    assert {'DiseaseTherapyRegimen', 'Disease', 'TherapyRound', 'TherapyRegimen'} <= set(seen['read'])


def test_a_table_this_host_cannot_carry_is_not_reported_as_a_typo(monkeypatch: pytest.MonkeyPatch):
    from django.apps import apps as django_apps

    from omop_core.services import reference_transfer

    real = django_apps.is_installed
    monkeypatch.setattr(
        django_apps, 'is_installed',
        lambda label: False if label == 'patient_portal' else real(label))
    reference_transfer.copied_tables.cache_clear()
    try:
        with pytest.raises(CommandError, match='skipped by design'):
            call_command(
                'copy_reference_data', '--source-url', 'postgresql://u:p@example.invalid/db',
                '--table', 'LabMarker')
    finally:
        reference_transfer.copied_tables.cache_clear()


def test_second_therapy_run_applies_a_source_change():
    from omop_core.services.reference_transfer import GROUPS

    _therapy_fixture()
    apply_reference(read_reference('default', tables=GROUPS['therapy']), tables=GROUPS['therapy'])

    TherapyRegimen.objects.filter(code='vrd').update(title='VRd updated')
    stats = apply_reference(read_reference('default', tables=GROUPS['therapy']), tables=GROUPS['therapy'])

    assert stats.updated['TherapyRegimen'] == 1
    assert TherapyRegimen.objects.get(code='vrd').title == 'VRd updated'


# ── --wearables: the Wearables tab's mappings and the concepts they name ──

def _release_concept(concept_id: int, vocabulary_id: str, code: str, domain_id: str = 'Measurement') -> Concept:
    """A concept a vocabulary release would have loaded."""
    return ConceptFactory(
        concept_id=concept_id, concept_code=code, concept_name=f'{vocabulary_id} {code}',
        vocabulary=VocabularyFactory(vocabulary_id=vocabulary_id, vocabulary_name=vocabulary_id),
        domain=DomainFactory(domain_id=domain_id, domain_name=domain_id),
        concept_class=ConceptClassFactory(concept_class_id='Clinical Observation',
                                          concept_class_name='Clinical Observation'),
        standard_concept='S', source='athena',
    )


def _wearable_mapping(code: str, target: Concept, **extra: object) -> SourceCodeConceptMapping:
    return SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='Oura', source_code=code, target_concept=target,
        destination_vocabulary_id=target.vocabulary_id, omop_table='measurement', status='approved',
        domain_id='Measurement', metric_key=code.removeprefix('oura_'), **extra,
    )


def test_wearables_copy_brings_mappings_units_and_the_concepts_they_name():
    steps = _release_concept(40_758_552, 'LOINC', '55423-8')
    unit = _release_concept(8_541, 'UCUM', '/min', domain_id='Unit')
    minted = ConceptFactory(
        concept_id=2_000_000_600, concept_code='phrame-wear-activity-time', concept_name='Activity time',
        vocabulary=VocabularyFactory(vocabulary_id='phrame-wearable', vocabulary_name='phrame-wearable'),
        domain=steps.domain, concept_class=steps.concept_class, standard_concept=None, source='HealthKey',
    )
    _wearable_mapping('oura_steps', steps, destination_unit_concept=unit)
    _wearable_mapping('oura_active_minutes', minted)
    hospital = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='ICD10CM', source_code='C90.0', omop_table='condition', status='proposed',
        domain_id='Condition',
    )
    payload = read_wearable_mappings('default')

    SourceCodeConceptMapping.objects.all().delete()
    Concept.objects.filter(pk__in=[steps.pk, unit.pk, minted.pk]).delete()
    # UCUM and the local vocabulary have no other concept here, so their rows go too.
    Vocabulary.objects.filter(vocabulary_id__in=['UCUM', 'phrame-wearable']).delete()
    stats = apply_wearable_mappings(payload)

    assert stats.created == {'Concept (HealthKey)': 1, 'Concept (release)': 2, 'code_mappings': 2}
    assert stats.warnings == []
    # A release concept keeps the release's id, so a later vocabulary load finds its row.
    assert Concept.objects.get(vocabulary_id='LOINC', concept_code='55423-8').pk == steps.pk
    copied = SourceCodeConceptMapping.objects.get(source_code='oura_steps')
    assert (copied.target_concept_id, copied.destination_unit_concept_id) == (steps.pk, unit.pk)
    assert (copied.status, copied.metric_key) == ('approved', 'steps')
    local = Concept.objects.get(vocabulary_id='phrame-wearable', concept_code='phrame-wear-activity-time')
    assert SourceCodeConceptMapping.objects.get(source_code='oura_active_minutes').target_concept_id == local.pk
    # Nothing outside the wearable vocabularies is read or written.
    assert not SourceCodeConceptMapping.objects.filter(source_code=hospital.source_code).exists()


def test_wearables_copy_leaves_other_mappings_and_existing_concepts_alone():
    steps = _release_concept(40_758_552, 'LOINC', '55423-8')
    _wearable_mapping('oura_steps', steps)
    hospital = SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='ICD10CM', source_code='C90.0', omop_table='condition', status='approved',
        domain_id='Condition', notes='kept',
    )
    payload = read_wearable_mappings('default')
    Concept.objects.filter(pk=steps.pk).update(concept_name='the name here')
    SourceCodeConceptMapping.objects.filter(source_vocabulary_id='Oura').update(status='proposed')

    stats = apply_wearable_mappings(payload)

    assert stats.created.get('Concept (release)', 0) == 0
    assert Concept.objects.get(pk=steps.pk).concept_name == 'the name here'
    assert SourceCodeConceptMapping.objects.get(source_code='oura_steps').status == 'approved'
    hospital.refresh_from_db()
    assert (hospital.status, hospital.notes) == ('approved', 'kept')


def test_wearables_copy_does_not_reuse_an_id_another_concept_holds():
    steps = _release_concept(40_758_552, 'LOINC', '55423-8')
    _wearable_mapping('oura_steps', steps)
    payload = read_wearable_mappings('default')
    SourceCodeConceptMapping.objects.all().delete()
    Concept.objects.filter(pk=steps.pk).update(concept_code='another-code')

    stats = apply_wearable_mappings(payload)

    assert stats.skipped['Concept (release)'] == 1
    assert any('LOINC:55423-8' in w and 'another concept here' in w for w in stats.warnings)
    assert SourceCodeConceptMapping.objects.get(source_code='oura_steps').target_concept_id is None


def test_wearables_dry_run_writes_nothing():
    steps = _release_concept(40_758_552, 'LOINC', '55423-8')
    _wearable_mapping('oura_steps', steps)
    payload = read_wearable_mappings('default')
    SourceCodeConceptMapping.objects.all().delete()
    Concept.objects.filter(pk=steps.pk).delete()

    stats = apply_wearable_mappings(payload, dry_run=True)

    assert stats.created['code_mappings'] == 1
    assert not SourceCodeConceptMapping.objects.exists()
    assert not Concept.objects.filter(pk=steps.pk).exists()


def test_wearables_cannot_be_combined_with_prune(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('SOURCE_DATABASE_URL', 'postgresql://example.invalid/source')
    with pytest.raises(CommandError, match='--prune cannot be combined with --wearables'):
        call_command('copy_reference_data', '--wearables', '--prune')
