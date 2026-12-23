"""Seed Minimal Response (MR) for multiple myeloma (CancerBot #6150, #6284).

CancerBot #6150 added Minimal Response (MR) as an MM-only therapy outcome.
The 0221 seed predates it, so installations that already have the TherapyOutcome
catalog need a data migration; a fresh install runs 0221 and then this one.
MR is linked to the MM disease row only, keeping FL, CLL, MCL, BC and DLBCL
without it. An instance whose 0221 seed left no rows gets the seven-outcome
baseline too, so adding MR cannot shrink the disease catalog.
"""
from django.db import migrations
from django.db.models import F

DISEASES = {
    'C3242': 'Multiple Myeloma', 'C3209': 'Follicular Lymphoma',
    'C9335': 'Breast Cancer', 'C2987': 'Chronic Lymphocytic Leukemia',
    'MCL': 'Mantle Cell Lymphoma', 'DLBCL': 'Diffuse Large B-Cell Lymphoma',
}
BASE_OUTCOMES = [
    ('CR', 'Complete Response', 'Complete Response (CR)'),
    ('sCR', 'Stringent Complete Response', 'Stringent Complete Response (sCR)'),
    ('VGPR', 'Very Good Partial Response', 'Very Good Partial Response (VGPR)'),
    ('PR', 'Partial Response', 'Partial Response (PR)'),
    ('MRD', 'Minimal Residual Disease Negativity', 'Minimal Residual Disease (MRD) Negativity'),
    ('SD', 'Stable Disease', 'Stable Disease (SD)'),
    ('PD', 'Progressive Disease', 'Progressive Disease (PD)'),
]
BC_OUTCOME_CODES = {'CR', 'PR', 'SD', 'PD'}
DISEASE_CODE = 'C3242'
DISEASE_TITLE = 'Multiple Myeloma'
OUTCOME_CODE = 'MR'
OUTCOME_VALUE = 'Minimal Response'
OUTCOME_TITLE = 'Minimal Response (MR)'
# CancerBot places MR after PR and before MRD.
OUTCOME_SORT_ORDER = 4


def _disease(Disease, alias, code, title):
    disease = (
        Disease.objects.using(alias).filter(code=code).first()
        or Disease.objects.using(alias).filter(title__iexact=title).first()
    )
    if disease is None:
        disease = Disease.objects.using(alias).create(code=code, title=title)
    return disease


def _seed_base_catalog(Outcome, Disease, alias):
    diseases = {
        code: _disease(Disease, alias, code, title)
        for code, title in DISEASES.items()
    }
    for order, (code, value, title) in enumerate(BASE_OUTCOMES):
        outcome, _ = Outcome.objects.using(alias).get_or_create(
            code=code,
            defaults={'value': value, 'title': title, 'sort_order': order},
        )
        outcome.diseases.add(*[
            disease for disease_code, disease in diseases.items()
            if disease_code != 'C9335' or code in BC_OUTCOME_CODES
        ])


def seed(apps, schema_editor):
    alias = schema_editor.connection.alias
    Disease = apps.get_model('omop_core', 'Disease')
    Outcome = apps.get_model('omop_core', 'TherapyOutcome')

    if not Outcome.objects.using(alias).exclude(code=OUTCOME_CODE).exists():
        _seed_base_catalog(Outcome, Disease, alias)

    disease = _disease(Disease, alias, DISEASE_CODE, DISEASE_TITLE)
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
    else:
        changed = []
        if outcome.value != OUTCOME_VALUE:
            outcome.value = OUTCOME_VALUE
            changed.append('value')
        if outcome.title != OUTCOME_TITLE:
            outcome.title = OUTCOME_TITLE
            changed.append('title')
        if outcome.sort_order != OUTCOME_SORT_ORDER:
            Outcome.objects.using(alias).filter(
                sort_order__gte=OUTCOME_SORT_ORDER
            ).exclude(pk=outcome.pk).update(sort_order=F('sort_order') + 1)
            outcome.sort_order = OUTCOME_SORT_ORDER
            changed.append('sort_order')
        if changed:
            outcome.save(update_fields=changed)
    outcome.diseases.set([disease])


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0420_explicit_negative_answer_conflicts_2493'),
    ]

    # Catalog rows may be referenced by patient observations; retain on rollback.
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
