"""Seed Minimal Response (MR) for multiple myeloma (CancerBot #6150, #6284).

CancerBot #6150 added Minimal Response (MR) as an MM-only therapy outcome.
The 0221 seed predates it, so installations that already have the TherapyOutcome
catalog need a data migration; a fresh install runs 0221 and then this one.
MR is linked to the MM disease row only, keeping FL, CLL, MCL, BC and DLBCL
without it.
"""
from django.db import migrations
from django.db.models import F

DISEASE_CODE = 'C3242'
DISEASE_TITLE = 'Multiple Myeloma'
OUTCOME_CODE = 'MR'
OUTCOME_VALUE = 'Minimal Response'
OUTCOME_TITLE = 'Minimal Response (MR)'
# CancerBot places MR after PR and before MRD.
OUTCOME_SORT_ORDER = 4


def seed(apps, schema_editor):
    alias = schema_editor.connection.alias
    Disease = apps.get_model('omop_core', 'Disease')
    Outcome = apps.get_model('omop_core', 'TherapyOutcome')

    disease = (
        Disease.objects.using(alias).filter(code=DISEASE_CODE).first()
        or Disease.objects.using(alias).filter(title__iexact=DISEASE_TITLE).first()
    )
    if disease is None:
        disease = Disease.objects.using(alias).create(
            code=DISEASE_CODE, title=DISEASE_TITLE)

    outcome = Outcome.objects.using(alias).filter(code=OUTCOME_CODE).first()
    if outcome is None:
        Outcome.objects.using(alias).filter(
            sort_order__gte=OUTCOME_SORT_ORDER
        ).update(sort_order=F('sort_order') + 1)
        outcome = Outcome.objects.using(alias).create(
            code=OUTCOME_CODE,
            value=OUTCOME_VALUE,
            title=OUTCOME_TITLE,
            sort_order=OUTCOME_SORT_ORDER,
        )
    outcome.diseases.set([disease])


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0420_explicit_negative_answer_conflicts_2493'),
    ]

    # Catalog rows may be referenced by patient observations; retain on rollback.
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
