"""Migration 0327 mints the BCMA marker whether or not its usual id is free (#2427).

Runtime minting can already have handed out 2100007900. The marker then takes
another id: the deploy goes on and the concept that holds the id is untouched.
"""
import importlib
import pytest
from django.apps import apps

from omop_core.models import Concept, ConceptClass, Domain, FieldConceptMapping, Vocabulary
from omop_core.services.pk import next_pk
from tests.factories import ConceptFactory

pytestmark = pytest.mark.django_db

migration = importlib.import_module('omop_core.migrations.0327_hk_genomics_bcma_marker')
BCMA_ID = 2_100_007_900
BCMA_CODE = 'phrame-marker:bcma-expression'


@pytest.fixture(autouse=True)
def _no_preseeded_marker():
    Concept.objects.filter(pk=BCMA_ID).delete()
    Concept.objects.filter(vocabulary_id='phrame-genomics', concept_code=BCMA_CODE).delete()


def test_a_vacant_id_is_seeded_and_a_rerun_is_idempotent():
    migration.seed_bcma_marker(apps, None)
    migration.seed_bcma_marker(apps, None)
    concept = Concept.objects.get(pk=BCMA_ID)
    assert (concept.vocabulary_id, concept.concept_code) == ('phrame-genomics', BCMA_CODE)


def _marker():
    return Concept.objects.get(vocabulary_id='phrame-genomics', concept_code=BCMA_CODE)


def test_an_unrelated_concept_on_the_id_keeps_it_and_the_marker_goes_above_every_concept():
    occupant = ConceptFactory(concept_id=BCMA_ID, concept_code='LOCAL-MINT-44',
                              concept_name='A runtime mint')
    highest = ConceptFactory(concept_id=BCMA_ID + 97, concept_code='LOCAL-MINT-141')
    highest_id = max(highest.pk, Concept.objects.order_by('-pk').first().pk)

    migration.seed_bcma_marker(apps, None)
    migration.seed_bcma_marker(apps, None)

    marker = _marker()
    assert marker.pk > highest_id
    assert (marker.concept_name, marker.source, marker.standard_concept) == (
        'BCMA protein expression', 'HealthKey', None)
    occupant.refresh_from_db()
    assert (occupant.concept_code, occupant.concept_name) == ('LOCAL-MINT-44', 'A runtime mint')


def test_runtime_minting_goes_on_above_a_marker_that_moved():
    ConceptFactory(concept_id=BCMA_ID, concept_code='LOCAL-MINT-44')
    migration.seed_bcma_marker(apps, None)
    assert next_pk(Concept, 'concept_id') > _marker().pk


def test_the_marker_already_under_another_id_is_kept():
    migration.seed_bcma_marker(apps, None)
    Concept.objects.filter(pk=BCMA_ID).delete()
    elsewhere = ConceptFactory(concept_id=BCMA_ID + 5, concept_code=BCMA_CODE,
                               concept_name='BCMA protein expression',
                               standard_concept=None, source='HealthKey',
                               domain=Domain.objects.get(domain_id='Measurement'),
                               concept_class=ConceptClass.objects.get(concept_class_id='Lab Test'),
                               vocabulary=Vocabulary.objects.get(vocabulary_id='phrame-genomics'))
    migration.seed_bcma_marker(apps, None)
    assert _marker().pk == elsewhere.pk
    assert not Concept.objects.filter(pk=BCMA_ID).exists()


@pytest.mark.parametrize('change', [
    {'concept_name': 'Something else'}, {'standard_concept': 'S'},
    {'invalid_reason': 'D'}, {'source': 'Athena'},
])
def test_the_code_with_another_identity_stops_the_migration_by_name(change):
    migration.seed_bcma_marker(apps, None)
    Concept.objects.filter(pk=BCMA_ID).update(**change)
    with pytest.raises(RuntimeError, match='bcma-expression already exists under a different identity'):
        migration.seed_bcma_marker(apps, None)


def test_the_later_mints_also_step_over_an_occupied_id():
    """A marker that moved can sit on an id a later migration prefers."""
    later = {
        '0391_bone_lesion_count_3076': 'seed_bone_lesion_count',
        '0402_bone_only_metastasis_concept_3068': 'seed_bone_only_metastasis',
        '0410_lifestyle_self_assessment_3070': 'seed_lifestyle_mappings',
        '0413_pdl1_assay_clone_version_3125': 'seed_pdl1_assay_concept',
        '0428_mint_other_chemotherapy_4459': 'mint_other_chemotherapy',
    }
    codes = [BCMA_CODE, 'hko:number-of-bone-lesions', 'hko:bone-only-metastasis',
             'hko:concomitant-medication', 'hko:pd-l1-assay-clone-version',
             'hkd:other-chemotherapy']
    FieldConceptMapping.objects.filter(concept__concept_code__in=codes).delete()
    Concept.objects.filter(concept_code__in=codes).delete()
    # The ids the later migrations prefer are all taken, by a mint or the marker.
    for offset in (0, 2, 3, 4):
        ConceptFactory(concept_id=BCMA_ID + offset, concept_code=f'LOCAL-MINT-{offset}')
    highest_id = Concept.objects.order_by('-pk').first().pk

    migration.seed_bcma_marker(apps, None)
    for module, seed in later.items():
        getattr(importlib.import_module(f'omop_core.migrations.{module}'), seed)(apps, None)

    minted = Concept.objects.filter(concept_code__in=codes)
    assert sorted(minted.values_list('concept_code', flat=True)) == sorted(codes)
    assert _marker().pk > highest_id
    for offset in (0, 2, 3, 4):
        assert Concept.objects.get(pk=BCMA_ID + offset).concept_code == f'LOCAL-MINT-{offset}'
