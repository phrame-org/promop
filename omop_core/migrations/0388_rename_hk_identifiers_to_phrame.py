"""Rename the project's own ``HK-`` / ``hk-`` identifiers to begin ``phrame-``.

Every identifier this project mints for itself now begins ``phrame-`` in lower
case (#2978):

* vocabulary ids -- ``HK-Labs`` -> ``phrame-labs``, ``HK-Wearable`` ->
  ``phrame-wearable``, ``HK-Observation``, ``HK-Regimen``, ``HK-Drug``,
  ``HK-Language``, ``HK-Procedure``, ``HK-Condition``, ``HK-Units``: the
  ``vocabulary`` row, ``concept.vocabulary_id`` and every other column that
  names a vocabulary;
* concept codes of the locally minted concepts -- ``HK-WEAR-RUNNING-POWER`` ->
  ``phrame-wear-running-power`` -- wherever a (vocabulary, code) pair is stored
  as text;
* ``origin_system`` stamps -- ``HK-Labs`` / ``HK-LABS`` / ``hk-labs`` ->
  ``phrame-labs``, ``hk-labs-seed``, ``HK-ETL``, ``hk-wearables-apple`` /
  ``-apple-watch`` / ``-garmin`` / ``-oura``.

Not touched: service credential ids (``hk-labs``, ``hk-labs-sync``), which an
external deployment's token file names, and external FHIR code-system URLs.

Idempotent: a value that already begins ``phrame-`` is left alone, a concept or
vocabulary whose new name is taken is left under the old one (and reported).
The reverse restores the names this project used, from a fixed table: an
``origin_system`` that was ``HK-LABS`` or ``hk-labs`` comes back as ``HK-Labs``,
and a vocabulary or code this migration never knew about is left as it is.
"""
import logging

import django.db.models.deletion
from django.db import migrations, models

logger = logging.getLogger(__name__)

# (model, field) pairs that hold a vocabulary id as text.
VOCABULARY_COLUMNS = [
    ('VocabularyVersionHistory', 'vocabulary_id'),
    ('SourceToConceptMap', 'source_vocabulary_id'),
    ('SourceToConceptMap', 'target_vocabulary_id'),
    ('SourceCodeConceptMapping', 'source_vocabulary_id'),
    ('SourceCodeConceptMapping', 'destination_vocabulary_id'),
    ('CodeMappingUpload', 'source_vocabulary_id'),
    ('MappingSuggestionReview', 'source_vocabulary_id'),
    ('MappingDestinationCandidate', 'target_vocabulary_id'),
    ('FieldConceptMapping', 'vocabulary_id'),
    ('FieldConceptMapping', 'value_vocabulary'),
    ('FieldValueConceptMapping', 'vocabulary_id'),
    ('FieldValueConceptMapping', 'question_vocabulary_id'),
    ('FieldValueConceptMappingRevision', 'vocabulary_id'),
    ('FieldChoiceCode', 'vocabulary_id'),
    ('SourceSystemFacility', 'source_vocabulary_id'),
    ('SuggestRun', 'source_vocabulary_id'),
    ('ReverseSuggestDecline', 'source_vocabulary_id'),
    ('PatientSourceCode', 'source_vocabulary_id'),
]

# (model, code field, vocabulary field) pairs that hold a concept code as text.
CODE_COLUMNS = [
    ('FieldConceptMapping', 'concept_code', 'vocabulary_id'),
    ('FieldValueConceptMapping', 'concept_code', 'vocabulary_id'),
    ('FieldValueConceptMapping', 'question_concept_code', 'question_vocabulary_id'),
    ('FieldValueConceptMappingRevision', 'concept_code', 'vocabulary_id'),
    ('FieldChoiceCode', 'code', 'vocabulary_id'),
    ('MappingDestinationCandidate', 'target_concept_code', 'target_vocabulary_id'),
]

# (model, field) pairs that hold a source-system stamp as text.
ORIGIN_COLUMNS = [
    ('SourceCodeConceptMapping', 'origin_system'),
    ('SourceCodeConceptMapping', 'source'),
    ('RegimenMappingGap', 'source_system'),
]

# Vocabulary ids as this project spelled them, and as they are now. The
# reverse and the stamps below use the same table, so the two agree.
VOCABULARIES = {
    'HK-Labs': 'phrame-labs',
    'HK-Wearable': 'phrame-wearable',
    'HK-Regimen': 'phrame-regimen',
    'HK-Observation': 'phrame-observation',
    'HK-Drug': 'phrame-drug',
    'HK-Language': 'phrame-language',
    'HK-Procedure': 'phrame-procedure',
    'HK-Condition': 'phrame-condition',
    'HK-Units': 'phrame-units',
}
ORIGINS = {
    **VOCABULARIES,
    'HK-LABS': 'phrame-labs',
    'HK-ETL': 'phrame-etl',
    'hk-labs': 'phrame-labs',
    'hk-labs-seed': 'phrame-labs-seed',
    'hk-wearables-apple': 'phrame-wearables-apple',
    'hk-wearables-apple-watch': 'phrame-wearables-apple-watch',
    'hk-wearables-garmin': 'phrame-wearables-garmin',
    'hk-wearables-oura': 'phrame-wearables-oura',
    'HK-Wearable-Apple': 'phrame-wearable-apple',
    'HK-Wearable-Garmin': 'phrame-wearable-garmin',
}
# Reverse: first spelling wins, so 'phrame-labs' returns as 'HK-Labs'.
REVERSE_ORIGINS = {}
for _old, _new in ORIGINS.items():
    REVERSE_ORIGINS.setdefault(_new, _old)
REVERSE_VOCABULARIES = {new: old for old, new in VOCABULARIES.items()}


def _new_vocabulary(value):
    """The new id for an old vocabulary id, or None when it is not one."""
    if value in VOCABULARIES:
        return VOCABULARIES[value]
    if value.startswith('HK-'):
        return 'phrame-' + value[3:].lower()
    return None


def _new_code(code):
    return 'phrame-' + code[3:].lower() if code.startswith('HK-') else None


def _old_code(code):
    return 'HK-' + code[len('phrame-'):].upper() if code.startswith('phrame-') else None


def _rename_vocabulary_rows(apps, mapping):
    """Move the ``vocabulary`` row and its concepts: ``mapping`` is old -> new."""
    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    Concept = apps.get_model('omop_core', 'Concept')
    for old, new in mapping.items():
        row = Vocabulary.objects.filter(pk=old).first()
        if row is None:
            continue
        if not Vocabulary.objects.filter(pk=new).exists():
            values = {f.attname: getattr(row, f.attname) for f in Vocabulary._meta.concrete_fields}
            values['vocabulary_id'] = new
            Vocabulary.objects.create(**values)
        # The new row exists now, so the foreign key is satisfied either way.
        Concept.objects.filter(vocabulary_id=old).update(vocabulary_id=new)
        Vocabulary.objects.filter(pk=old).delete()


def _rename_concept_codes(apps, vocabularies, convert):
    Concept = apps.get_model('omop_core', 'Concept')
    skipped = 0
    for concept in Concept.objects.filter(vocabulary_id__in=vocabularies).iterator():
        new = convert(concept.concept_code)
        if new is None or new == concept.concept_code:
            continue
        if Concept.objects.filter(vocabulary_id=concept.vocabulary_id, concept_code=new).exists():
            skipped += 1
            continue
        Concept.objects.filter(pk=concept.pk).update(concept_code=new)
    if skipped:
        logger.warning('%d concept code(s) kept their old name: the new one is taken.', skipped)


def _rename_text_columns(apps, columns, mapping, fallback):
    for model, field in columns:
        Model = apps.get_model('omop_core', model)
        values = set(
            Model.objects.filter(**{f'{field}__regex': r'^(HK-|hk-|phrame-)'})
            .values_list(field, flat=True).distinct()
        )
        for old in values:
            new = mapping.get(old) or fallback(old)
            if new and new != old:
                Model.objects.filter(**{field: old}).update(**{field: new})


def _rename_pairs(apps, vocabularies, convert):
    """Rename codes stored as text beside a vocabulary column."""
    for model, code_field, vocab_field in CODE_COLUMNS:
        Model = apps.get_model('omop_core', model)
        rows = Model.objects.filter(**{f'{vocab_field}__in': vocabularies})
        for old in set(rows.values_list(code_field, flat=True).distinct()):
            new = convert(old or '')
            if new and new != old:
                rows.filter(**{code_field: old}).update(**{code_field: new})


def forwards(apps, schema_editor):
    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    mapping = dict(VOCABULARIES)
    for vocabulary_id in Vocabulary.objects.filter(vocabulary_id__startswith='HK-').values_list(
            'vocabulary_id', flat=True):
        mapping.setdefault(vocabulary_id, _new_vocabulary(vocabulary_id))
    _rename_vocabulary_rows(apps, mapping)
    _rename_text_columns(apps, VOCABULARY_COLUMNS, mapping, _new_vocabulary)
    _rename_concept_codes(apps, set(mapping.values()), _new_code)
    _rename_pairs(apps, set(mapping.values()), _new_code)
    _rename_text_columns(apps, ORIGIN_COLUMNS, ORIGINS, _new_vocabulary)


def backwards(apps, schema_editor):
    mapping = dict(REVERSE_VOCABULARIES)
    _rename_vocabulary_rows(apps, mapping)
    _rename_text_columns(apps, VOCABULARY_COLUMNS, mapping, lambda value: None)
    _rename_concept_codes(apps, set(mapping.values()), _old_code)
    _rename_pairs(apps, set(mapping.values()), _old_code)
    _rename_text_columns(apps, ORIGIN_COLUMNS, REVERSE_ORIGINS, lambda value: None)


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0387_patient_record_user_edited_fields_gin'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
        migrations.AlterField(
            model_name='personlanguageskill',
            name='skill_concept',
            field=models.ForeignKey(blank=True, db_column='skill_concept_id', help_text='phrame-language concept coding skill_level', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='person_language_skill_levels', to='omop_core.concept'),
        ),
        migrations.AlterField(
            model_name='regimenmappinggap',
            name='quarantine_concept',
            field=models.ForeignKey(blank=True, db_column='quarantine_concept_id', help_text='phrame-* quarantine concept minted for this name, if any', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='mapping_gaps_quarantined', to='omop_core.concept'),
        ),
        migrations.AlterField(
            model_name='sourcecodeconceptmapping',
            name='destination_unit_concept',
            field=models.ForeignKey(blank=True, db_constraint=False, help_text='UCUM or phrame-units concept for the destination unit. Per-mapping, not per-destination-concept.', null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='sccm_destination_units', to='omop_core.concept'),
        ),
        migrations.AlterField(
            model_name='sourcecodeconceptmapping',
            name='destination_vocabulary_id',
            field=models.CharField(blank=True, db_index=True, default='', help_text='Vocabulary of the destination concept. An phrame-* value means the concept was minted locally; a standard vocabulary (SNOMED, LOINC, ...) means a curator re-pointed it at real Athena content.', max_length=20),
        ),
        migrations.AlterField(
            model_name='sourcecodeconceptmapping',
            name='origin_system',
            field=models.CharField(blank=True, default='', help_text="Ingest channel that raised it, e.g. 'fhir-upload', 'phrame-labs'.", max_length=50),
        ),
        migrations.AlterField(
            model_name='sourcecodeconceptmapping',
            name='source_vocabulary_id',
            field=models.CharField(blank=True, db_index=True, default='', help_text='External code system the code arrived in (ICD10CM, LOINC, SNOMED, NDC, ...). Blank means uncoded — a paper lab test name or free text from a note, which is legitimate and common. Never an phrame-* vocabulary: those are minting destinations, not source systems.', max_length=255),
        ),
    ]
