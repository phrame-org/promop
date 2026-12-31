"""ER/PR expression tiers and HER2-low receptor choices (#2864).

Migrations 0196/0197 collapsed ``ER+/PR+ with low/high expression`` into
``Positive`` and ``HER2 low`` into ``Equivocal``. The clinical decision (Samar,
2026-12-20) keeps the tier as its own ER/PR answer and makes ``HER2-low`` its
own HER2 answer, distinct from ``Equivocal``.

This migration only adds data: it does not edit the already-applied 0196/0197
migrations. It:

1. adds the new entries to the ER, PR and HER2 ``VocabularyLookup`` tables
   (which are the enforced dropdown source for those fields);
2. adds matching ``FieldChoice`` rows and legacy spelling aliases;
3. normalises any remaining legacy raw values on ``PatientRecord``.
"""
from django.db import migrations

# Codes reused from the pre-0196 vocabulary for the new tier/low answers.
_ER_PR_NEW_VOCAB = [
    ('er_plus_with_low_exp', 'Positive with low expression'),
    ('er_plus_with_hi_exp', 'Positive with high expression'),
    ('unknown', 'Unknown'),
]
_PR_NEW_VOCAB = [
    ('pr_plus_with_low_exp', 'Positive with low expression'),
    ('pr_plus_with_hi_exp', 'Positive with high expression'),
    ('unknown', 'Unknown'),
]
_HER2_NEW_VOCAB = [
    ('her2_low', 'HER2-low'),
    ('unknown', 'Unknown'),
]

_FIELD_CHOICES = {
    'estrogen_receptor_status': [
        ('positive_with_low_expression', 'Positive with low expression',
         ['ER+ with low expression', 'er_plus_with_low_exp'], 4),
        ('positive_with_high_expression', 'Positive with high expression',
         ['ER+ with high expression', 'er_plus_with_hi_exp'], 5),
    ],
    'progesterone_receptor_status': [
        ('positive_with_low_expression', 'Positive with low expression',
         ['PR+ with low expression', 'pr_plus_with_low_exp'], 4),
        ('positive_with_high_expression', 'Positive with high expression',
         ['PR+ with high expression', 'pr_plus_with_hi_exp'], 5),
    ],
    'her2_status': [
        ('her2_low', 'HER2-low', ['HER2 low', 'her2_low'], 4),
    ],
}

_ER_VALUE_REMAP = {
    'Unknown': 'Unknown',
    'UNKNOWN': 'Unknown',
    'POSITIVE': 'Positive',
    'NEGATIVE': 'Negative',
    'EQUIVOCAL': 'Equivocal',
    'ER+': 'Positive',
    'ER-': 'Negative',
    'ER+ with low expression': 'Positive with low expression',
    'ER+ with high expression': 'Positive with high expression',
    'er_plus': 'Positive',
    'er_minus': 'Negative',
    'er_plus_with_low_exp': 'Positive with low expression',
    'er_plus_with_hi_exp': 'Positive with high expression',
}
_PR_VALUE_REMAP = {
    'Unknown': 'Unknown',
    'UNKNOWN': 'Unknown',
    'POSITIVE': 'Positive',
    'NEGATIVE': 'Negative',
    'EQUIVOCAL': 'Equivocal',
    'PR+': 'Positive',
    'PR-': 'Negative',
    'PR+ with low expression': 'Positive with low expression',
    'PR+ with high expression': 'Positive with high expression',
    'pr_plus': 'Positive',
    'pr_minus': 'Negative',
    'pr_plus_with_low_exp': 'Positive with low expression',
    'pr_plus_with_hi_exp': 'Positive with high expression',
}
_HER2_VALUE_REMAP = {
    'Unknown': 'Unknown',
    'UNKNOWN': 'Unknown',
    'POSITIVE': 'Positive',
    'NEGATIVE': 'Negative',
    'EQUIVOCAL': 'Equivocal',
    'HER2+': 'Positive',
    'HER2-': 'Negative',
    'HER2 low': 'HER2-low',
    'HER2-low': 'HER2-low',
    'her2_plus': 'Positive',
    'her2_minus': 'Negative',
    'her2_low': 'HER2-low',
    'INDETERMINATE': 'Equivocal',
    'Indeterminate': 'Equivocal',
}


def _fold(text):
    return ' '.join(str(text).split()).casefold()


def _seed_vocab(apps, model_name, entries):
    Model = apps.get_model('omop_core', model_name)
    for code, title in entries:
        Model.objects.update_or_create(code=code, defaults={'title': title})


def _ensure_choice(apps, field_name, code, display, sort_order):
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    choice = FieldChoice.objects.filter(
        field_name=field_name, context_key='', code=code,
    ).first()
    if choice is None:
        choice = FieldChoice.objects.filter(
            field_name=field_name, context_key='', display=display,
        ).first()
    if choice is not None:
        return choice
    return FieldChoice.objects.create(
        field_name=field_name,
        context_key='',
        code=code,
        display=display,
        sort_order=sort_order,
    )


def _ensure_alias(apps, choice, alias):
    FieldChoiceAlias = apps.get_model('omop_core', 'FieldChoiceAlias')
    alias_text = ' '.join(str(alias).split())
    if not alias_text or _fold(alias_text) == _fold(choice.display):
        return
    existing = FieldChoiceAlias.objects.filter(
        field_name=choice.field_name,
        context_key=choice.context_key,
        alias_key=_fold(alias_text),
    ).first()
    if existing is not None:
        return
    FieldChoiceAlias.objects.create(
        choice=choice,
        field_name=choice.field_name,
        context_key=choice.context_key,
        alias_key=_fold(alias_text),
        alias=alias_text,
        source='migration',
    )


def _remap_records(apps, field_name, mapping):
    import logging

    from django.db.models import Count

    logger = logging.getLogger(__name__)
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    folded = {_fold(key): value for key, value in mapping.items()}
    target_values = set(mapping.values())
    # Update only rows still holding the legacy value read here. A patient edit
    # landing between this scan and the update changes the value (or its
    # column), so the conditional update no longer matches and cannot overwrite
    # the newer answer; primary-key bulk_update would have been stale.
    counts = (
        PatientRecord.objects.exclude(
            **{f'{field_name}__isnull': True},
        ).exclude(**{field_name: ''})
        .values(field_name).annotate(count=Count('pk'))
    )
    unrecognized = 0
    for row in counts:
        current = row[field_name]
        target = mapping.get(current) or folded.get(_fold(current))
        if target is None:
            if current not in target_values:
                unrecognized += row['count']
            continue
        if target != current:
            PatientRecord.objects.filter(**{field_name: current}).update(
                **{field_name: target})
    if unrecognized:
        logger.warning(
            'PatientRecord.%s: %d unrecognized receptor value(s) preserved as-is.',
            field_name, unrecognized,
        )


def add_receptor_choices(apps, schema_editor):
    _seed_vocab(apps, 'EstrogenReceptorStatus', _ER_PR_NEW_VOCAB)
    _seed_vocab(apps, 'ProgesteroneReceptorStatus', _PR_NEW_VOCAB)
    _seed_vocab(apps, 'Her2Status', _HER2_NEW_VOCAB)

    for field_name, entries in _FIELD_CHOICES.items():
        for code, display, aliases, sort_order in entries:
            choice = _ensure_choice(apps, field_name, code, display, sort_order)
            for alias in aliases:
                _ensure_alias(apps, choice, alias)

    _remap_records(apps, 'estrogen_receptor_status', _ER_VALUE_REMAP)
    _remap_records(apps, 'progesterone_receptor_status', _PR_VALUE_REMAP)
    _remap_records(apps, 'her2_status', _HER2_VALUE_REMAP)


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0416_conditionprojection')]

    operations = [
        # Additive data plus legacy remapping; rolling back cannot reconstruct
        # whether a choice pre-existed or restore collapsed old values.
        migrations.RunPython(add_receptor_choices, migrations.RunPython.noop),
    ]
