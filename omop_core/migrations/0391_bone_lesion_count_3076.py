"""Give ``bone_lesions`` its own count concept (#3076).

Neither standard concept fits: OMOP 36768186 is presence, SNOMED 246206008 is
a count for any anatomical site. The field stores a count bucket (1 / 2 /
more than 2), so it gets a local HK concept and three curated answers. The
five existing CancerBot answers are already in that shape and are preserved by
the choices, not rewritten.

The write path stores the answer as ``value_as_string``; the reader accepts an
imported ``value_as_number`` too, and leaves the count empty for a fact that
carries only presence (no number or bucket). A count for another site cannot
populate it: it is a different concept.
"""
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import migrations
from django.db.models import Max
from django.utils import timezone

LOCAL_CONCEPT_ID_MIN = 2_000_000_000


CONCEPT_ID = 2_100_007_901
CONCEPT_CODE = 'hko:number-of-bone-lesions'
VOCABULARY_ID = 'phrame-observation'

#: Curated, human-entered clinical assertion.
_EHR_TYPE_CONCEPT_ID = 32817

ANSWERS = (
    ('1', '1', '1'),
    ('2', '2', '2'),
    ('More than 2', 'more than 2', 'more_than_2'),
)


def seed_bone_lesion_count(apps, schema_editor):
    # 0240 / 0327 keep their seed out of Django-runner test databases, where a
    # test may create its own row; this one does the same.
    if schema_editor is not None:
        name = str(schema_editor.connection.settings_dict.get('NAME') or '')
        if name.startswith('test_'):
            return

    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    Domain = apps.get_model('omop_core', 'Domain')
    ConceptClass = apps.get_model('omop_core', 'ConceptClass')
    Concept = apps.get_model('omop_core', 'Concept')
    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')

    Vocabulary.objects.get_or_create(
        vocabulary_id=VOCABULARY_ID,
        defaults={
            'vocabulary_name': 'HealthKey local observation source concepts',
            'vocabulary_reference': 'https://healthkey.ai',
            'vocabulary_version': '1.0',
            'vocabulary_concept_id': 0,
        },
    )
    Domain.objects.get_or_create(
        domain_id='Observation',
        defaults={'domain_name': 'Observation', 'domain_concept_id': 0},
    )
    ConceptClass.objects.get_or_create(
        concept_class_id='Clinical Observation',
        defaults={
            'concept_class_name': 'Clinical Observation',
            'concept_class_concept_id': 0,
        },
    )

    concept = Concept.objects.filter(
        vocabulary_id=VOCABULARY_ID, concept_code=CONCEPT_CODE,
    ).order_by('concept_id').first()
    if concept is not None:
        if not concept.source:
            Concept.objects.filter(pk=concept.pk).update(source='HealthKey')
    else:
        concept_id = CONCEPT_ID
        if Concept.objects.filter(concept_id=concept_id).exists():
            # Another concept sits at the id on this instance. Mint above the
            # highest local id; the code is what callers resolve by.
            highest = Concept.objects.aggregate(top=Max('concept_id'))['top'] or 0
            if highest >= 2_147_483_647:
                # concept_id is int4. Do not overflow the deploy; the field
                # stays record-only until the id space is freed.
                return
            concept_id = max(highest, LOCAL_CONCEPT_ID_MIN) + 1
        concept = Concept.objects.create(
            concept_id=concept_id,
            vocabulary_id=VOCABULARY_ID,
            concept_code=CONCEPT_CODE,
            concept_name='Number of bone lesions',
            domain_id='Observation',
            concept_class_id='Clinical Observation',
            standard_concept=None,
            source='HealthKey',
            valid_start_date=date(1970, 1, 1),
            valid_end_date=date(2099, 12, 31),
            invalid_reason=None,
        )

    FieldConceptMapping.objects.update_or_create(
        field_name='bone_lesions',
        defaults=dict(
            concept=concept,
            vocabulary_id=VOCABULARY_ID,
            concept_code=CONCEPT_CODE,
            omop_table='observation',
            source_value=CONCEPT_CODE,
            value_kind='string',
            type_concept_id=_EHR_TYPE_CONCEPT_ID,
            status='approved',
            # Reset the presence recipe's shape and attribution rather than
            # inheriting what update_or_create leaves out.
            unit='',
            value_vocabulary='',
            multiple=False,
            provenance='curator',
            reviewer=None,
            reviewed_at=None,
            notes=(
                'Local mint (#3076): count bucket, not presence and not an '
                'all-site count.'
            ),
        ),
    )

    # The old Yes / No / Unknown picker described presence. Retire it and
    # upsert the three count answers by stable code, so curated answer
    # attributes (aliases, concepts, scopes) survive.
    now = timezone.now()
    keep = {code for _display, _value, code in ANSWERS}
    for choice in FieldChoice.objects.filter(field_name='bone_lesions'):
        if choice.code in keep:
            continue
        if choice.retired_at is None:
            FieldChoice.objects.filter(pk=choice.pk).update(retired_at=now)

    for order, (display, value, code) in enumerate(ANSWERS):
        choice = (
            FieldChoice.objects.filter(field_name='bone_lesions', code=code)
            .order_by('pk').first()
        )
        if choice is None:
            FieldChoice.objects.create(
                field_name='bone_lesions', display=display, sort_order=order,
                code=code, value=value, value_type='text',
            )
        else:
            FieldChoice.objects.filter(pk=choice.pk).update(
                display=display, sort_order=order, value=value,
                value_type='text', retired_at=None,
            )

    # Recognised spellings of the three buckets are normalised, not cleared:
    # CB writes "More than 2", ">2" and "3" for the same answer, and a
    # record-first pending edit has no OMOP fact to recover it from. A value
    # that is not a count (the presence answers this field used to hold) is
    # left for 0393, which reads its presence meaning before clearing it.
    for record in PatientRecord.objects.exclude(
            bone_lesions__isnull=True).exclude(bone_lesions='').iterator():
        text = str(record.bone_lesions).strip().casefold()
        if text in ('1', '2'):
            bucket = text
        elif text in ('more than 2', 'more than two', '>2'):
            bucket = 'more than 2'
        else:
            try:
                number = Decimal(text)
            except (InvalidOperation, TypeError, ValueError):
                continue
            if not number.is_finite() or number != number.to_integral_value():
                continue
            number = int(number)
            if number in (1, 2):
                bucket = str(number)
            elif number > 2:
                bucket = 'more than 2'
            else:
                continue
        if record.bone_lesions != bucket:
            PatientRecord.objects.filter(pk=record.pk).update(
                bone_lesions=bucket)


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0390_seed_breast_tumor_attributes')]

    operations = [
        # The concept and mapping stay on rollback: deleting them would leave
        # stored patient facts pointing at a concept that no longer exists.
        migrations.RunPython(seed_bone_lesion_count, migrations.RunPython.noop),
    ]
