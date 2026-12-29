"""Seed CB's cyclophosphamide palliative/salvage supportive regimen (CB #6204).

CancerBot's multiple-myeloma supportive picker offers
``cyclophosphamide_palliative`` ("Cyclophosphamide palliative/salvage"), but
the 0221 catalog seed predates that row and the regimen catalog had no
``TherapyRegimen`` with the code, so a CB supportive-therapy entry for it was
refused during the PI-to-PR migration. This migration adds the regimen and its
MM supportive link, mirroring the 0221 seed.

No standard concept is attached: the catalog concept is curation metadata on
PROMOP's side and a course writes its own assertions at concept 0 either way.
"""
from django.db import migrations

REGIMEN_CODE = 'cyclophosphamide_palliative'
REGIMEN_TITLE = 'Cyclophosphamide palliative/salvage'
DISEASE_CODE = 'C3242'
DISEASE_TITLE = 'Multiple Myeloma'


def seed(apps, schema_editor):
    alias = schema_editor.connection.alias
    Disease = apps.get_model('omop_core', 'Disease')
    Regimen = apps.get_model('omop_core', 'TherapyRegimen')
    Round = apps.get_model('omop_core', 'TherapyRound')
    Link = apps.get_model('omop_core', 'DiseaseTherapyRegimen')

    regimen = Regimen.objects.using(alias).filter(code=REGIMEN_CODE).first()
    if regimen is None:
        conflicting = Regimen.objects.using(alias).filter(title=REGIMEN_TITLE).first()
        if conflicting is not None:
            raise RuntimeError(
                f'Cannot seed {REGIMEN_CODE}: title {REGIMEN_TITLE!r} is already used by '
                f'TherapyRegimen {conflicting.code!r}. Resolve the catalog row before migrating.')
        regimen = Regimen.objects.using(alias).create(
            code=REGIMEN_CODE,
            title=REGIMEN_TITLE,
            source_name='cancerbot supportive therapy catalog',
        )

    disease = (Disease.objects.using(alias).filter(code=DISEASE_CODE).first()
               or Disease.objects.using(alias).filter(title__iexact=DISEASE_TITLE).first())
    if disease is None:
        disease = Disease.objects.using(alias).create(code=DISEASE_CODE, title=DISEASE_TITLE)

    therapy_round, _ = Round.objects.using(alias).get_or_create(
        code='supportive_therapy', defaults={'title': 'Supportive Therapy'})
    Link.objects.using(alias).get_or_create(
        disease=disease, round=therapy_round, regimen=regimen)


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0405_bone_imaging_unknown_marker_3184'),
    ]

    # Catalog rows may be referenced by patient courses; retain on rollback.
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
