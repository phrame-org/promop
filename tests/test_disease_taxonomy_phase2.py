"""Phase 2 disease taxonomy schema/seed, alias resolution and crosswalk audit (#3097)."""
import csv
from io import StringIO
from pathlib import Path

import importlib

import pytest
from django.apps import apps as django_apps
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.test import APIClient

from omop_core.migrations import _disease_taxonomy_phase2 as frozen
from omop_core.models import (
    Disease,
    DiseaseAlias,
    DiseaseCategoryChoice,
    DiseaseCategoryMapping,
    DiseaseTherapyRegimen,
    FieldDiseaseMembership,
    TherapyOutcome,
    TherapyRegimen,
    TherapyRound,
)
from omop_core.services import disease_profiles, disease_taxonomy, reference_transfer
from patient_portal.models import Identity
from tests.factories import OrganizationFactory, PatientRecordFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def taxonomy():
    disease_taxonomy.seed()
    disease_profiles.seed()


def _disease_by_taxonomy(code):
    return Disease.objects.get(taxonomy_code=code)


# ---------------------------------------------------------------------------
# Schema / seed
# ---------------------------------------------------------------------------

def test_frozen_migration_data_matches_runtime_and_checked_in_docs():
    data = disease_taxonomy.taxonomy_data()
    assert frozen.CATEGORIES == data['categories']
    assert frozen.DISEASES == data['diseases']
    assert frozen.DIAGNOSIS_ALIASES == data['diagnosis_aliases']
    assert frozen.TERMINOLOGY_ALIASES == data['terminology_aliases']

    docs = Path(__file__).resolve().parent.parent / 'docs'
    with (docs / 'disease_taxonomy_codes.csv').open(newline='') as handle:
        codes = list(csv.DictReader(handle))
    assert {(r['taxonomy_code'], r['proposed_disease_code']) for r in codes if r['taxonomy_code']} == {
        (d['taxonomy_code'], d['code']) for d in data['diseases'] if d['taxonomy_code']
    }
    with (docs / 'disease_taxonomy_crosswalk.csv').open(newline='') as handle:
        crosswalk = list(csv.DictReader(handle))
    assert len(crosswalk) == 188
    assert all(r['status'] == 'approved' and r['owner'] == 'SamarElkassas' for r in crosswalk)
    assert len(crosswalk) == len(data['sources'])
    for doc_row, json_row in zip(crosswalk, data['sources']):
        for doc_key, json_key in (
            ('source', 'source'), ('current_category', 'current_category'),
            ('installation_category', 'installation_category'),
            ('target_code', 'target_code'), ('target_disease', 'target_disease'),
            ('disposition', 'disposition'), ('laterality', 'laterality'),
            ('location', 'location'), ('status', 'status'),
            ('sme_decision', 'sme_decision'), ('owner', 'owner'),
            ('reviewed_at', 'reviewed_at'),
        ):
            assert doc_row[doc_key] == json_row[json_key], (doc_key, doc_row['source'])
    assert len(codes) == len(data['codes'])
    for doc_row, json_row in zip(codes, data['codes']):
        assert doc_row['category'] == json_row['category']
        assert doc_row['taxonomy_code'] == json_row['taxonomy_code']
        assert doc_row['disease'] == json_row['disease']
        assert doc_row['proposed_disease_code'] == json_row['proposed_disease_code']
        assert doc_row['catalog_disposition'] == json_row['catalog_disposition']
        assert (doc_row['phase6_active'].strip().lower() == 'true') == json_row['phase6_active']


def test_seed_seeds_twenty_five_diseases_and_hides_new_categories(taxonomy):
    assert Disease.objects.filter(taxonomy_code__isnull=False).count() == 25
    assert Disease.objects.exclude(taxonomy_code__isnull=True).filter(active=True).count() == 0
    assert Disease.objects.filter(code__in=['C4872', 'C5105', 'other']).filter(
        taxonomy_code__isnull=True).count() == 3

    for code in ('BN', 'PCD', 'BCL', 'CLLR'):
        category = DiseaseCategoryChoice.objects.get(code=code)
        assert not category.selectable and not category.published
    for code in ('BC', 'MM', 'FL', 'CLL', 'MCL', 'DLBCL', 'Other'):
        category = DiseaseCategoryChoice.objects.get(code=code)
        assert category.selectable and category.published

    assert _disease_by_taxonomy('dx-pcn').code == 'C4665'
    assert _disease_by_taxonomy('dx-bcl-nos').code == 'C3457'
    assert _disease_by_taxonomy('dx-lbcl').code == 'LOCAL-LBCL-NOS'
    assert _disease_by_taxonomy('dx-bcl-oth').code == 'LOCAL-BCL-OTHER'
    assert _disease_by_taxonomy('dx-cll').title == 'CLL'
    assert _disease_by_taxonomy('dx-cll').acronym == 'CLL'
    # Legacy internal codes are preserved, with provenance saying they are not
    # valid NCIt clinical terminology codes.
    for code in ('C2987', 'C4872', 'C5105'):
        row = Disease.objects.get(code=code)
        assert 'Legacy HealthTree code' in row.source_name
    # Stored titles of legacy rows are unchanged.
    assert Disease.objects.get(code='C4872').title == 'Lung Cancer'
    assert Disease.objects.get(code='C5105').title == 'Colorectal Cancer'
    assert Disease.objects.get(code='other').title == 'Other'


def test_seed_preserves_pks_therapy_regimen_fks_and_outcome_m2m(taxonomy):
    disease = Disease.objects.get(code='C3242')
    original_pk = disease.pk
    round_row = TherapyRound.objects.create(code='first_line_therapy', title='First Line')
    regimen = TherapyRegimen.objects.create(code='R-CHOP', title='R-CHOP')
    link = DiseaseTherapyRegimen.objects.create(
        disease=disease, round=round_row, regimen=regimen,
    )
    outcome = TherapyOutcome.objects.create(
        code='CR', title='Complete Response', value='Complete Response',
    )
    outcome.diseases.add(disease)

    disease_taxonomy.seed()

    disease.refresh_from_db()
    assert disease.pk == original_pk
    assert disease.code == 'C3242'
    assert disease.title == 'Multiple Myeloma'
    assert DiseaseTherapyRegimen.objects.get(pk=link.pk).disease_id == original_pk
    assert list(outcome.diseases.values_list('pk', flat=True)) == [original_pk]


def test_seed_does_not_rewrite_mappings_memberships_or_historical_records(taxonomy):
    mapping = DiseaseCategoryMapping.objects.create(
        disease_name='Multiple Myeloma', category='MM',
    )
    category = DiseaseCategoryChoice.objects.get(code='MM')
    membership = FieldDiseaseMembership.objects.get(field_name='stage', disease='MM')
    record = PatientRecordFactory(
        disease='Follicular lymphoma grade 3b',
        disease_slug='follicular-lymphoma-grade-3b',
    )
    before = (record.disease, record.disease_slug)

    disease_taxonomy.seed()

    mapping.refresh_from_db()
    assert (mapping.category, mapping.disease_name) == ('MM', 'Multiple Myeloma')
    assert DiseaseCategoryChoice.objects.filter(pk=category.pk).exists()
    membership.refresh_from_db()
    assert membership.disease == 'MM'
    record.refresh_from_db()
    assert (record.disease, record.disease_slug) == before


def test_installation_categories_are_preserved(taxonomy):
    pc = DiseaseCategoryChoice.objects.create(
        code='PC', label='Prostate Cancer', selectable=True, published=True,
    )
    DiseaseCategoryMapping.objects.create(disease_name='Prostate Cancer', category='PC')
    DiseaseCategoryMapping.objects.create(
        disease_name='Malignant neoplasm of prostate', category='PC',
    )
    FieldDiseaseMembership.objects.create(field_name='psa', disease='PC')

    disease_taxonomy.seed()

    pc.refresh_from_db()
    assert pc.selectable and pc.published
    assert DiseaseCategoryMapping.objects.filter(category='PC').count() == 2
    assert FieldDiseaseMembership.objects.filter(disease='PC', field_name='psa').exists()


# ---------------------------------------------------------------------------
# Alias / disposition resolution
# ---------------------------------------------------------------------------

def test_diagnosis_aliases_follow_reviewed_clarifications(taxonomy):
    cases = {
        'Plasma Cell Myeloma': 'dx-mm',
        'Plasma cell myeloma/plasmacytoma': 'dx-pcn',
        'Smoldering myeloma': 'dx-smm',
        'Asymptomatic multiple myeloma': 'dx-smm',
        'Indolent multiple myeloma': 'dx-smm',
        'Solitary osseous myeloma': 'dx-sbp',
        'Waldenstrom macroglobulinemia': 'dx-lpl',
        'Extranodal marginal zone B-cell lymphoma of mucosa-associated lymphoid tissue (MALT-lymphoma)': 'dx-mzl',
        'Malignant lymphoma - small lymphocytic': 'dx-sll',
        'Ductal carcinoma in situ of right breast': 'dx-breast',
        'Lobular carcinoma in situ of left breast': 'dx-breast',
        'Follicular lymphoma grade 3b': 'dx-flbcl',
        'Myeloma-associated amyloidosis': 'dx-al',
        'Monoclonal B-cell lymphocytosis chronic lymphocytic leukemia-type': 'dx-mbl',
    }
    for name, expected in cases.items():
        disease = disease_taxonomy.resolve_diagnosis(name)
        assert disease is not None, name
        assert disease.taxonomy_code == expected, name

    # Case and whitespace folding, while the accepted display spelling remains.
    alias = DiseaseAlias.objects.get(namespace='diagnosis', normalized_name='multiple myeloma')
    assert alias.name == 'Multiple Myeloma'
    assert disease_taxonomy.resolve_diagnosis('  multiple   MYELOMA ') == _disease_by_taxonomy('dx-mm')

    # The original source spelling/subtype is retained on the alias row.
    dcis = DiseaseAlias.objects.get(
        namespace='diagnosis',
        normalized_name='ductal carcinoma in situ of right breast',
    )
    assert dcis.name == 'Ductal carcinoma in situ of right breast'


def test_context_only_other_and_needs_review_never_become_diagnoses(taxonomy):
    non_diagnoses = {
        'Myeloma kidney': ('context_only', 'dx-mm'),
        'Hypogammaglobulinemia due to multiple myeloma': ('context_only', 'dx-mm'),
        'History of multiple myeloma': ('context_only', 'dx-mm'),
        'Hx of multiple myeloma': ('context_only', 'dx-mm'),
        'History of malignant neoplasm of breast': ('context_only', 'dx-breast'),
        'History of ductal carcinoma in situ of breast': ('context_only', 'dx-breast'),
        'Family history of multiple myeloma': ('context_only', None),
        'Family history of breast cancer': ('context_only', None),
        'Estrogen receptor positive tumor': ('context_only', None),
        'Diffuse large B-cell lymphoma.activated B-cell subtype [Likelihood] in Tissue': (
            'context_only', None,
        ),
        'Osteosclerotic myeloma': ('other', None),
        'Amyloidosis': ('other', None),
        'MBL': ('needs_review', None),
        'Unknown installation diagnosis': ('other', None),
    }
    for name, (disposition, fallback) in non_diagnoses.items():
        assert disease_taxonomy.resolve_diagnosis(name) is None, name
        assert disease_taxonomy.disposition(name) == disposition, name
        assert disease_taxonomy.fallback_target(name) == fallback, name
        if fallback:
            assert _disease_by_taxonomy(fallback).taxonomy_code == fallback
        assert not DiseaseAlias.objects.filter(
            namespace='diagnosis',
            normalized_name=disease_taxonomy.normalize_name(name),
        ).exists()


def test_dx_keys_and_acronyms_resolve_and_unknown_preserves_nothing(taxonomy):
    assert disease_taxonomy.resolve_diagnosis('dx-flbcl') == _disease_by_taxonomy('dx-flbcl')
    assert disease_taxonomy.resolve_diagnosis('FLBCL') == _disease_by_taxonomy('dx-flbcl')
    assert disease_taxonomy.resolve_diagnosis('MZL') == _disease_by_taxonomy('dx-mzl')
    assert disease_taxonomy.resolve_diagnosis('MM') == _disease_by_taxonomy('dx-mm')

    before = DiseaseAlias.objects.count()
    assert disease_taxonomy.resolve_diagnosis('Some newly invented diagnosis') is None
    assert DiseaseAlias.objects.count() == before
    assert disease_taxonomy.disposition('Some newly invented diagnosis') == 'other'


def test_installation_specific_disease_resolution(taxonomy):
    assert disease_taxonomy.installation_category('Prostate Cancer') == 'PC'
    assert disease_taxonomy.disposition('Prostate Cancer') == 'other'
    assert disease_taxonomy.resolve_diagnosis('Prostate Cancer') is None
    assert disease_taxonomy.installation_category('Acute myeloid leukemia, disease') == 'LEU'


def test_terminology_resolution_uses_corrected_codes_only(taxonomy):
    for legacy_wrong in ('C2987', 'C4872', 'C5105'):
        assert disease_taxonomy.resolve_terminology_code(legacy_wrong) is None
    assert disease_taxonomy.resolve_terminology_code('C3163').code == 'C2987'
    assert disease_taxonomy.resolve_terminology_code('C7377').code == 'C4872'
    assert disease_taxonomy.resolve_terminology_code('C2955').code == 'C5105'
    assert disease_taxonomy.resolve_terminology_code('C4665').taxonomy_code == 'dx-pcn'
    assert disease_taxonomy.resolve_terminology_code('C3457').taxonomy_code == 'dx-bcl-nos'
    # Local residual codes are not clinical terminology mappings.
    assert disease_taxonomy.resolve_terminology_code('LOCAL-LBCL-NOS') is None
    assert disease_taxonomy.resolve_terminology_code('MCL') is None


# ---------------------------------------------------------------------------
# Audit command
# ---------------------------------------------------------------------------

def _audit():
    return call_command('audit_disease_taxonomy', stdout=StringIO())


def test_audit_passes_on_reviewed_seed(taxonomy):
    DiseaseCategoryMapping.objects.create(disease_name='Multiple Myeloma', category='MM')
    _audit()


def test_audit_fails_for_uncovered_mapping_row(taxonomy):
    DiseaseCategoryMapping.objects.create(disease_name='Brand New Unmapped', category='Other')
    with pytest.raises(CommandError, match='no crosswalk disposition'):
        _audit()


def test_audit_fails_for_missing_diagnosis_alias(taxonomy):
    DiseaseAlias.objects.filter(
        namespace='diagnosis', normalized_name='follicular lymphoma',
    ).delete()
    with pytest.raises(CommandError, match='Missing/incorrect diagnosis alias'):
        _audit()


def test_audit_fails_for_wrong_legacy_terminology_alias(taxonomy):
    DiseaseAlias.objects.create(
        namespace='terminology', name='C2987', normalized_name='c2987',
        disease=Disease.objects.get(code='C2987'), provenance='test',
    )
    with pytest.raises(CommandError, match='must not be a clinical terminology alias'):
        _audit()


def test_audit_fails_for_non_diagnosis_alias(taxonomy):
    DiseaseAlias.objects.create(
        namespace='diagnosis', name='Myeloma kidney', normalized_name='myeloma kidney',
        disease=_disease_by_taxonomy('dx-mm'), provenance='test',
    )
    with pytest.raises(CommandError, match='is a diagnosis alias'):
        _audit()


def test_audit_fails_for_active_legacy_disease(taxonomy):
    Disease.objects.filter(code='C4872').update(active=True)
    with pytest.raises(CommandError, match='must stay inactive'):
        _audit()


def test_audit_fails_for_hidden_other_category(taxonomy):
    DiseaseCategoryChoice.objects.filter(code='Other').update(selectable=False)
    with pytest.raises(CommandError, match='Other category must stay visible'):
        _audit()


# ---------------------------------------------------------------------------
# Migration functions (run directly because pytest uses --no-migrations)
# ---------------------------------------------------------------------------

class _DummySchemaEditor:
    class connection:
        alias = 'default'


def _migration_module():
    return importlib.import_module('omop_core.migrations.0436_seed_disease_taxonomy_phase2')


def test_migration_seed_preserves_legacy_rows_and_reverse_keeps_them(taxonomy):
    migration = _migration_module()
    legacy = {
        code: Disease.objects.get(code=code).pk for code in ('C4872', 'C5105', 'other')
    }
    before_aliases = DiseaseAlias.objects.filter(provenance='crosswalk-3097-v1').count()
    assert before_aliases > 0

    migration.seed(django_apps, _DummySchemaEditor())
    migration.seed(django_apps, _DummySchemaEditor())  # idempotent replay

    for code, pk in legacy.items():
        assert Disease.objects.get(code=code).pk == pk
    assert Disease.objects.filter(taxonomy_code__isnull=False).count() == 25
    assert DiseaseAlias.objects.filter(
        namespace='terminology', normalized_name='c7377').get().disease.code == 'C4872'
    assert DiseaseAlias.objects.filter(
        namespace='terminology', normalized_name='c2955').get().disease.code == 'C5105'

    migration.unseed(django_apps, _DummySchemaEditor())
    for code, pk in legacy.items():
        assert Disease.objects.get(code=code).pk == pk
    # The 19 new rows created by this migration are removed; the nine
    # pre-existing rows (including the six taxonomy rows) stay.
    assert Disease.objects.filter(taxonomy_code__isnull=False).count() == 6
    assert not DiseaseAlias.objects.filter(provenance='crosswalk-3097-v1').exists()


def test_migration_rejects_conflicting_installed_identity(taxonomy):
    migration = _migration_module()
    Disease.objects.filter(code='C7149').delete()
    Disease.objects.create(code='C7149', title='Some Other Concept')
    before = Disease.objects.count()
    with pytest.raises(RuntimeError, match='pre-flight collision'):
        migration.seed(django_apps, _DummySchemaEditor())
    assert Disease.objects.count() == before


def test_migration_rejects_unverified_exact_new_identity(taxonomy):
    migration = _migration_module()
    Disease.objects.filter(code='C7149').delete()
    Disease.objects.create(code='C7149', title='Smoldering Multiple Myeloma')
    with pytest.raises(RuntimeError, match='pre-flight collision'):
        migration.seed(django_apps, _DummySchemaEditor())


def test_migration_rejects_diagnosis_alias_identity_collision(taxonomy):
    migration = _migration_module()
    Disease.objects.create(code='C111111', title='Chronic Lymphocytic Leukemia')
    with pytest.raises(RuntimeError, match='pre-flight collision'):
        migration.seed(django_apps, _DummySchemaEditor())


def test_migration_rejects_pre_existing_installation_category(taxonomy):
    migration = _migration_module()
    Disease.objects.filter(code__in=['C2987', 'C4872', 'C5105']).update(
        source_name='NCI Thesaurus (NCIt)',
    )
    DiseaseCategoryChoice.objects.filter(code='PCD').update(selectable=True, published=True)
    DiseaseCategoryMapping.objects.create(disease_name='Installation PCD mapping', category='PCD')
    with pytest.raises(RuntimeError, match='category collision'):
        migration.seed(django_apps, _DummySchemaEditor())


def test_migration_full_rollback_and_reapply(taxonomy):
    migration = _migration_module()
    migration.seed(django_apps, _DummySchemaEditor())
    legacy_pks = {
        code: Disease.objects.get(code=code).pk
        for code in ('C9335', 'C3242', 'C3209', 'C2987', 'MCL', 'DLBCL', 'C4872', 'C5105', 'other')
    }

    # 0436 reverse, then 0435 reverse drops taxonomy columns; a reapply
    # re-adds them with defaults. Simulation on the no-migrations test DB.
    migration.unseed(django_apps, _DummySchemaEditor())
    assert not DiseaseCategoryChoice.objects.filter(code__in=list(frozen.CATEGORIES)).exists()
    Disease.objects.filter(taxonomy_code__isnull=False).update(taxonomy_code=None)
    Disease.objects.update(category=None, acronym='')

    migration.seed(django_apps, _DummySchemaEditor())
    assert Disease.objects.filter(taxonomy_code__isnull=False).count() == 25
    for code, pk in legacy_pks.items():
        assert Disease.objects.get(code=code).pk == pk
    for code in ('BN', 'PCD', 'BCL', 'CLLR'):
        category = DiseaseCategoryChoice.objects.get(code=code)
        assert not category.selectable and not category.published


def test_migration_rollback_reapply_keeps_referenced_disease(taxonomy):
    migration = _migration_module()
    disease = Disease.objects.get(code='C7149')
    pk = disease.pk
    outcome = TherapyOutcome.objects.create(
        code='TEST-SMM', title='Test SMM outcome', value='Test SMM',
    )
    outcome.diseases.add(disease)

    migration.unseed(django_apps, _DummySchemaEditor())
    assert Disease.objects.filter(pk=pk).exists()
    Disease.objects.filter(taxonomy_code__isnull=False).update(taxonomy_code=None)
    Disease.objects.update(category=None, acronym='')

    migration.seed(django_apps, _DummySchemaEditor())
    disease.refresh_from_db()
    assert disease.pk == pk
    assert disease.taxonomy_code == 'dx-smm'
    assert list(outcome.diseases.values_list('pk', flat=True)) == [pk]
    for code in frozen.CATEGORIES:
        category = DiseaseCategoryChoice.objects.get(code=code)
        assert not category.selectable and not category.published


def test_migration_rollback_reapply_keeps_referenced_category(taxonomy):
    migration = _migration_module()
    mapping = DiseaseCategoryMapping.objects.create(
        disease_name='Installation PCD mapping', category='PCD',
    )
    migration.unseed(django_apps, _DummySchemaEditor())
    assert DiseaseCategoryChoice.objects.filter(code__in=list(frozen.CATEGORIES)).count() == 4
    Disease.objects.filter(taxonomy_code__isnull=False).update(taxonomy_code=None)
    Disease.objects.update(category=None, acronym='')
    DiseaseCategoryChoice.objects.filter(code__in=list(frozen.CATEGORIES)).update(
        selectable=True, published=True,
    )

    migration.seed(django_apps, _DummySchemaEditor())
    pcd = DiseaseCategoryChoice.objects.get(code='PCD')
    assert not pcd.selectable and not pcd.published
    assert DiseaseCategoryMapping.objects.filter(pk=mapping.pk, category='PCD').exists()


def test_migration_replay_rejects_installation_category_after_rollback(taxonomy):
    migration = _migration_module()
    migration.unseed(django_apps, _DummySchemaEditor())
    assert not DiseaseCategoryChoice.objects.filter(code__in=list(frozen.CATEGORIES)).exists()
    DiseaseCategoryChoice.objects.create(
        code='PCD', label=frozen.CATEGORIES['PCD']['label'],
    )
    DiseaseCategoryMapping.objects.create(
        disease_name='Installation PCD mapping', category='PCD',
    )
    with pytest.raises(RuntimeError, match='category collision'):
        migration.seed(django_apps, _DummySchemaEditor())


def test_migration_first_run_without_legacy_provenance_succeeds(taxonomy):
    migration = _migration_module()
    Disease.objects.filter(code__in=['C2987', 'C4872', 'C5105']).update(
        source_name='NCI Thesaurus (NCIt)',
    )
    DiseaseCategoryChoice.objects.filter(code__in=list(frozen.CATEGORIES)).delete()
    migration.seed(django_apps, _DummySchemaEditor())
    for code in frozen.CATEGORIES:
        category = DiseaseCategoryChoice.objects.get(code=code)
        assert not category.selectable and not category.published
    assert 'Legacy HealthTree code' in Disease.objects.get(code='C2987').source_name


def test_migration_rejects_pre_existing_exact_row_without_seed_ownership(taxonomy):
    migration = _migration_module()
    meta = next(m for m in frozen.DISEASES if m['code'] == 'C7149')
    Disease.objects.filter(code='C7149').delete()
    Disease.objects.filter(code__in=['C2987', 'C4872', 'C5105']).update(
        source_name='NCI Thesaurus (NCIt)',
    )
    Disease.objects.create(
        code='C7149', title='Smoldering Multiple Myeloma',
        source_name=meta['source_name'], source_url=meta['source_url'],
    )
    with pytest.raises(RuntimeError, match='pre-flight collision'):
        migration.seed(django_apps, _DummySchemaEditor())


def test_migration_replay_independent_of_copied_legacy_provenance(taxonomy):
    migration = _migration_module()
    disease = Disease.objects.get(code='C7149')
    outcome = TherapyOutcome.objects.create(
        code='TEST-SMM', title='Test SMM outcome', value='Test SMM',
    )
    outcome.diseases.add(disease)
    migration.unseed(django_apps, _DummySchemaEditor())
    Disease.objects.filter(taxonomy_code__isnull=False).update(taxonomy_code=None)
    Disease.objects.update(category=None, acronym='')
    # A reference copy from an older instance can restore the original NCIt
    # labels on the legacy rows while the referenced taxonomy row survives.
    Disease.objects.filter(code__in=['C2987', 'C4872', 'C5105']).update(
        source_name='NCI Thesaurus (NCIt)',
    )

    migration.seed(django_apps, _DummySchemaEditor())
    disease.refresh_from_db()
    assert disease.taxonomy_code == 'dx-smm'
    assert list(outcome.diseases.values_list('pk', flat=True)) == [disease.pk]


def test_migration_rejects_category_label_collision(taxonomy):
    migration = _migration_module()
    DiseaseCategoryChoice.objects.filter(code='PCD').update(label='Other plasma thing')
    with pytest.raises(RuntimeError, match='category collision'):
        migration.seed(django_apps, _DummySchemaEditor())


def test_reference_scope_paths_include_unpublished_categories(taxonomy):
    from omop_core.models import FieldChoice, FieldChoiceDisease
    from omop_core.services.field_curation_transfer import apply_payload, read_payload

    assert not ({'PCD', 'BN', 'BCL', 'CLLR'} & disease_profiles.category_codes())
    all_codes = disease_profiles.category_codes(include_unpublished=True)
    assert {'PCD', 'BN', 'BCL', 'CLLR'} <= all_codes

    FieldDiseaseMembership.objects.create(
        field_name='stage', disease='PCD', provenance='test',
    )
    choice = FieldChoice.objects.create(
        field_name='stage', display='Unpublished option', code='pcd_opt',
        context_key='test-context',
    )
    FieldChoiceDisease.objects.create(choice=choice, disease='PCD')

    payload = read_payload('default', tables=('memberships', 'choices'))
    assert 'PCD' in payload['membership_source']['categories']

    FieldDiseaseMembership.objects.filter(field_name='stage', disease='PCD').delete()
    FieldChoiceDisease.objects.filter(choice=choice, disease='PCD').delete()
    choice.delete()
    stale = FieldDiseaseMembership.objects.create(
        field_name='tumor_grade', disease='PCD', provenance='stale',
    )

    apply_payload(payload, tables=('memberships', 'choices'))

    assert FieldDiseaseMembership.objects.filter(
        field_name='stage', disease='PCD').exists()
    assert not FieldDiseaseMembership.objects.filter(pk=stale.pk).exists()
    restored = FieldChoice.objects.get(
        field_name='stage', code='pcd_opt', context_key='test-context',
    )
    assert FieldChoiceDisease.objects.filter(choice=restored, disease='PCD').exists()


# ---------------------------------------------------------------------------
# Visibility, canonical titles, reference copy
# ---------------------------------------------------------------------------

def test_every_canonical_display_title_resolves(taxonomy):
    for meta in disease_taxonomy.diseases():
        code = meta.get('taxonomy_code')
        if not code:
            continue
        disease = disease_taxonomy.resolve_diagnosis(meta['display_title'])
        assert disease is not None, meta['display_title']
        assert disease.taxonomy_code == code, meta['display_title']
        assert disease_taxonomy.disposition(meta['display_title']) == 'diagnosis'
        assert disease_taxonomy.target_taxonomy_code(meta['display_title']) == code


def test_legacy_disease_titles_and_codes_resolve_for_compatibility(taxonomy):
    lung = Disease.objects.get(code='C4872')
    colorectal = Disease.objects.get(code='C5105')
    assert disease_taxonomy.resolve_diagnosis('Lung Cancer') == lung
    assert disease_taxonomy.resolve_diagnosis('Colorectal Cancer') == colorectal
    assert disease_taxonomy.resolve_diagnosis('C4872') == lung
    assert disease_taxonomy.resolve_diagnosis('Other') is None


def test_hidden_new_categories_are_not_exposed_to_existing_readers(taxonomy):
    codes = disease_profiles.category_codes()
    assert {'BC', 'MM', 'FL', 'CLL', 'MCL', 'DLBCL', 'Other'} <= codes
    assert not ({'BN', 'PCD', 'BCL', 'CLLR'} & codes)

    user = Identity.objects.create_user(email='taxonomy-staff@example.test', is_staff=True)
    OrganizationFactory()
    client = APIClient()
    client.force_authenticate(user=user)
    response = client.get('/api/v1/disease-categories/')
    assert response.status_code == 200
    values = {row['value'] for row in response.data}
    assert {'BC', 'MM', 'FL', 'CLL', 'MCL', 'DLBCL', 'Other'} <= values
    assert not ({'BN', 'PCD', 'BCL', 'CLLR'} & values)

    DiseaseCategoryMapping.objects.create(disease_name='Hidden PCD mapping', category='PCD')
    PatientRecordFactory(disease='Multiple Myeloma')
    response = client.get('/api/patient-info/', {'page': 1, 'page_size': 1})
    assert response.status_code == 200
    values = {row['value'] for row in response.data['filter_options']['disease_categories']}
    assert not ({'BN', 'PCD', 'BCL', 'CLLR'} & values)
    assert 'PCD' not in response.data['filter_options']['diseases_by_category']

    # Management mapping list stays complete for curators/editor classification.
    response = client.get('/api/v1/disease-category-mappings/')
    assert response.status_code == 200
    assert any(row['category'] == 'PCD' for row in response.data)
    response = client.post(
        '/api/v1/disease-category-mappings/',
        {'disease_name': 'Hidden PCD API mapping', 'category': 'PCD'},
        format='json',
    )
    assert response.status_code == 400
    hidden_mapping = DiseaseCategoryMapping.objects.get(disease_name='Hidden PCD mapping')
    response = client.patch(
        f'/api/v1/disease-category-mappings/{hidden_mapping.pk}/',
        {'disease_name': 'Hidden PCD renamed'},
        format='json',
    )
    assert response.status_code == 400


def test_legacy_vocabulary_hides_inactive_taxonomy_rows(taxonomy):
    Disease.objects.create(code='INSTALL-DX', title='Installation Disease')
    user = Identity.objects.create_user(email='taxonomy-vocab@example.test', is_staff=True)
    OrganizationFactory()
    client = APIClient()
    client.force_authenticate(user=user)
    expected = {
        'C9335', 'C3242', 'C3209', 'C2987', 'MCL', 'DLBCL', 'C4872', 'C5105', 'other',
        'INSTALL-DX',
    }
    for url in ('/api/vocabularies/disease/', '/api/v1/vocabularies/disease/'):
        response = client.get(url)
        assert response.status_code == 200
        assert {row['code'] for row in response.data} == expected


def test_filter_options_hide_mappings_when_all_categories_unpublished(taxonomy):
    user = Identity.objects.create_user(email='taxonomy-hidden-all@example.test', is_staff=True)
    OrganizationFactory()
    client = APIClient()
    client.force_authenticate(user=user)
    DiseaseCategoryChoice.objects.update(published=False)
    DiseaseCategoryMapping.objects.create(disease_name='Hidden PCD mapping', category='PCD')
    PatientRecordFactory(disease='Multiple Myeloma')
    response = client.get('/api/patient-info/', {'page': 1, 'page_size': 1})
    assert response.status_code == 200
    options = response.data['filter_options']
    assert options['disease_categories'] == []
    assert 'PCD' not in options['diseases_by_category']
    assert 'Breast Cancer' not in options['diseases']


def test_category_titles_use_published_rows_only(taxonomy):
    from omop_core.services.patient_record_service import (
        _category_titles, invalidate_category_titles_cache,
    )
    invalidate_category_titles_cache()
    try:
        titles = _category_titles()
        assert titles['BC'] == 'Breast Cancer'
        assert 'PCD' not in titles
        DiseaseCategoryChoice.objects.filter(code='BC').update(published=False)
        invalidate_category_titles_cache()
        assert 'BC' not in _category_titles()
        DiseaseCategoryChoice.objects.update(published=False)
        invalidate_category_titles_cache()
        assert _category_titles() == {}
    finally:
        invalidate_category_titles_cache()


def test_disease_category_assigned_to_taxonomy_cannot_be_deleted(taxonomy):
    user = Identity.objects.create_user(email='taxonomy-staff2@example.test', is_staff=True)
    OrganizationFactory()
    client = APIClient()
    client.force_authenticate(user=user)
    response = client.delete('/api/v1/disease-categories/PCD/')
    assert response.status_code == 409
    assert 'disease(s) use this category' in response.data['detail']
    assert DiseaseCategoryChoice.objects.filter(code='PCD').exists()


def test_reference_copy_orders_category_before_disease_and_includes_aliases():
    labels = [table.label for table in reference_transfer.copied_tables()]
    assert labels.index('DiseaseCategoryChoice') < labels.index('Disease')
    assert 'DiseaseAlias' in labels


def test_reference_copy_preserves_disease_category_and_alias(taxonomy):
    category = DiseaseCategoryChoice.objects.create(
        code='ZZ', label='Zed Category', selectable=False, published=False,
    )
    disease = Disease.objects.create(
        code='C999999', title='Zed Test Disease', taxonomy_code='dx-zz',
        category=category, active=False,
    )
    DiseaseAlias.objects.create(
        disease=disease, namespace='diagnosis', name='Zed Alias',
        normalized_name='zed alias', provenance='test',
    )
    selected = ['DiseaseCategoryChoice', 'Disease', 'DiseaseAlias']
    payload = reference_transfer.read_reference('default', tables=selected)

    DiseaseAlias.objects.filter(disease=disease).delete()
    disease.delete()
    category.delete()

    reference_transfer.apply_reference(payload, tables=selected)
    restored = Disease.objects.get(code='C999999')
    assert restored.category.code == 'ZZ'
    assert DiseaseAlias.objects.get(
        namespace='diagnosis', normalized_name='zed alias',
    ).disease_id == restored.pk
