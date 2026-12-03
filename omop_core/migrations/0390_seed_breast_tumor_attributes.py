"""Seed the breast tumor laterality and location answers and scope (#2969).

The two attributes are Breast Cancer's extension of the patient record: the
answers a curator may pick, and one membership row per attribute so a
non-breast record does not show them (#2331). Both values land on
``PatientRecord`` only; neither has a reviewed OMOP mapping yet, so nothing is
projected.

The seed is additive. A choice with the same stable code is left alone, so a
curator's label or a decision recorded on it survives a replay, and a category
this instance does not have gets no members. The disease-list restructure
(#2968) does not gate this: the attributes sit under ``BC``, the category that
exists today, and move with it when the categories change.
"""
from django.db import migrations

SEED_PROVENANCE = 'disease-tab-seed v1'

#: field_name -> (stable code, display) in the order the picker offers them.
FIELD_CHOICES = {
    'breast_tumor_laterality': (
        ('left', 'Left'),
        ('right', 'Right'),
        ('bilateral', 'Bilateral'),
        ('unknown', 'Unknown'),
    ),
    'breast_tumor_location': (
        ('uoq', 'Upper Outer Quadrant (UOQ)'),
        ('uiq', 'Upper Inner Quadrant (UIQ)'),
        ('loq', 'Lower Outer Quadrant (LOQ)'),
        ('liq', 'Lower Inner Quadrant (LIQ)'),
        ('central', 'Central Portion of Breast'),
        ('nipple_areola', 'Nipple and Areola'),
        ('axillary_tail', 'Axillary Tail of Breast'),
        ('overlapping', 'Overlapping Sites of Breast'),
        ('other', 'Other Specified Site'),
        ('unknown', 'Unknown'),
    ),
}

FIELD_DISEASE_SEED = {
    'BC': frozenset({'breast_tumor_laterality', 'breast_tumor_location'}),
}


def seed(apps, schema_editor):
    alias = schema_editor.connection.alias
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    Membership = apps.get_model('omop_core', 'FieldDiseaseMembership')
    Category = apps.get_model('omop_core', 'DiseaseCategoryChoice')

    for field_name, answers in sorted(FIELD_CHOICES.items()):
        held = set(
            FieldChoice.objects.using(alias)
            .filter(field_name=field_name)
            .values_list('code', flat=True)
        )
        FieldChoice.objects.using(alias).bulk_create([
            FieldChoice(
                field_name=field_name, code=code, display=display,
                sort_order=order, context_key='',
            )
            for order, (code, display) in enumerate(answers)
            if code not in held
        ])

    known = set(Category.objects.using(alias).values_list('code', flat=True))
    held = set(
        Membership.objects.using(alias)
        .filter(disease__in=[code for code in FIELD_DISEASE_SEED if code in known])
        .values_list('field_name', 'disease')
    )
    Membership.objects.using(alias).bulk_create([
        Membership(field_name=field_name, disease=code, provenance=SEED_PROVENANCE)
        for code, fields in sorted(FIELD_DISEASE_SEED.items())
        if code in known
        for field_name in sorted(fields)
        if (field_name, code) not in held
    ])


def unseed(apps, schema_editor):
    alias = schema_editor.connection.alias
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    Membership = apps.get_model('omop_core', 'FieldDiseaseMembership')

    for field_name, answers in FIELD_CHOICES.items():
        FieldChoice.objects.using(alias).filter(
            field_name=field_name, code__in=[code for code, _ in answers],
        ).delete()
    for code, fields in FIELD_DISEASE_SEED.items():
        Membership.objects.using(alias).filter(
            disease=code, field_name__in=sorted(fields),
            provenance=SEED_PROVENANCE,
        ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0389_breast_tumor_laterality_location'),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
