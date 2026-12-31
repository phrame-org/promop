"""Tests for the fresh-install disease taxonomy seed check."""
from io import StringIO

import pytest
from django.core.exceptions import FieldDoesNotExist
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from omop_core.models import (
    Disease,
    DiseaseCategoryChoice,
    FieldDiseaseMembership,
    PatientRecord,
    PatientRecordProvisional,
)
from omop_core.services import disease_profiles, disease_taxonomy


pytestmark = pytest.mark.django_db


@pytest.fixture
def seeded_taxonomy():
    disease_taxonomy.seed()
    disease_profiles.seed()


def run():
    return call_command('check_taxonomy_seed', stdout=StringIO())


def test_fresh_seed_passes(seeded_taxonomy):
    run()


def test_missing_disease_row_fails(seeded_taxonomy):
    Disease.objects.filter(code='MCL').delete()
    with pytest.raises(CommandError, match='Disease codes differ'):
        run()


def test_missing_taxonomy_code_fails(seeded_taxonomy):
    Disease.objects.filter(taxonomy_code='dx-flbcl').update(taxonomy_code=None)
    with pytest.raises(CommandError, match='Disease taxonomy codes differ'):
        run()


def test_phase2_category_visible_fails(seeded_taxonomy):
    DiseaseCategoryChoice.objects.filter(code='BN').update(selectable=True)
    with pytest.raises(CommandError, match='must stay hidden'):
        run()


def test_missing_alias_fails(seeded_taxonomy):
    from omop_core.models import DiseaseAlias
    DiseaseAlias.objects.filter(namespace='diagnosis', normalized_name='follicular lymphoma').delete()
    with pytest.raises(CommandError, match='diagnosis alias count differs'):
        run()


def test_legacy_terminology_alias_fails(seeded_taxonomy):
    from omop_core.models import Disease, DiseaseAlias
    DiseaseAlias.objects.create(
        namespace='terminology', name='C2987', normalized_name='c2987',
        disease=Disease.objects.get(code='C2987'), provenance='test',
    )
    with pytest.raises(CommandError, match='legacy wrong NCIt codes'):
        run()


def test_missing_category_row_fails(seeded_taxonomy):
    DiseaseCategoryChoice.objects.filter(code='DLBCL').delete()
    with pytest.raises(CommandError, match='DiseaseCategoryChoice codes differ'):
        run()


def test_missing_breast_column_fails(seeded_taxonomy, monkeypatch):
    original = PatientRecord._meta.get_field

    def get_field(name):
        if name == 'breast_tumor_location':
            raise FieldDoesNotExist(name)
        return original(name)

    monkeypatch.setattr(PatientRecord._meta, 'get_field', get_field)
    with pytest.raises(CommandError, match='PatientRecord is missing breast_tumor_location'):
        run()


def test_missing_database_breast_column_fails(seeded_taxonomy):
    table = PatientRecordProvisional._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(f'ALTER TABLE {table} DROP COLUMN breast_tumor_location')
    with pytest.raises(
        CommandError,
        match='PatientRecordProvisional is missing database column',
    ):
        run()


def test_missing_seed_pair_fails(seeded_taxonomy):
    FieldDiseaseMembership.objects.filter(
        provenance=disease_profiles.SEED_PROVENANCE,
    ).first().delete()
    with pytest.raises(CommandError, match='disease-tab-seed v1 pairs differ'):
        run()


def test_extra_seed_pair_fails(seeded_taxonomy):
    FieldDiseaseMembership.objects.create(
        field_name='not_a_field', disease='MM',
        provenance=disease_profiles.SEED_PROVENANCE,
    )
    with pytest.raises(CommandError, match='disease-tab-seed v1 pairs differ'):
        run()
