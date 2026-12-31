"""Give ``bone_only_metastasis_status`` its own concept (#3068).

Neither standard concept means "metastatic disease restricted to bone":
LOINC LA4202-3 is a *recurrence* in bone only, and LOINC 44667-4 with the
answer Bone says bone metastases are present, not that they are the only
ones. The SME decision (#3068, cancerbot#5924) is a local Observation concept
with a Yes / No answer, so this mints ``hko:bone-only-metastasis`` and points
the field's approved mapping at it.

The answer is a curated assertion: ``_get_assertion_data`` reads it back from
either fact table, the same way as the refractory concepts minted by 0180.
Bone metastases recorded under any other concept never populate it.

Stored PatientRecord values are not rewritten here. A value derived from
44667-4 (or from an Observation whose concept name contained "bone only
metastas") is cleared by the next refresh because nothing derives it any more
(DERIVATION_VERSION 48); a pending patient edit survives that refresh. A
patient answer that agreed with such a derived value is not pending: an
earlier refresh found it backed by the fact and dropped the marker, so it
is cleared too.

Before this migration the field was writable on the record only, so an answer
saved then is a pending edit with no OMOP fact. The migration saves historical
models, so the runtime approval signal does not fire and such an edit is not
projected; new saves project normally, and a pre-existing pending answer stays
on the record until the answer is changed (or re-submitted through a
questionnaire) or an operator runs
``omop_core.project_field_to_omop`` on the approved mapping (there is no
management command for it today), as for 0396.
"""
from datetime import date

from django.db import migrations
from django.db.models import Max

LOCAL_CONCEPT_ID_MIN = 2_000_000_000

# 2_100_007_902 is taken by the PD-L1 assay concept (#3125, not yet merged).
CONCEPT_ID = 2_100_007_903
CONCEPT_CODE = 'hko:bone-only-metastasis'
CONCEPT_NAME = 'Bone-only metastasis'
VOCABULARY_ID = 'phrame-observation'
FIELD_NAME = 'bone_only_metastasis_status'

#: Curated, human-entered clinical assertion.
_EHR_TYPE_CONCEPT_ID = 32817


def seed_bone_only_metastasis(apps, schema_editor):
    # 0240 / 0327 / 0391 keep their seed out of Django-runner test databases,
    # where a test may create its own row; this one does the same.
    if schema_editor is not None:
        name = str(schema_editor.connection.settings_dict.get('NAME') or '')
        if name.startswith('test_'):
            return

    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    Domain = apps.get_model('omop_core', 'Domain')
    ConceptClass = apps.get_model('omop_core', 'ConceptClass')
    Concept = apps.get_model('omop_core', 'Concept')
    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')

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
            concept_name=CONCEPT_NAME,
            domain_id='Observation',
            concept_class_id='Clinical Observation',
            standard_concept=None,
            source='HealthKey',
            valid_start_date=date(1970, 1, 1),
            valid_end_date=date(2099, 12, 31),
            invalid_reason=None,
        )

    FieldConceptMapping.objects.update_or_create(
        field_name=FIELD_NAME,
        defaults=dict(
            concept=concept,
            vocabulary_id=VOCABULARY_ID,
            concept_code=CONCEPT_CODE,
            omop_table='observation',
            source_value=CONCEPT_CODE,
            value_kind='boolean',
            type_concept_id=_EHR_TYPE_CONCEPT_ID,
            status='approved',
            # Reset the LA4202-3 recipe's shape and attribution rather than
            # inheriting what update_or_create leaves out.
            unit='',
            value_vocabulary='',
            multiple=False,
            provenance='curator',
            reviewer=None,
            reviewed_at=None,
            notes=(
                'Local mint (#3068): metastatic disease restricted to bone. '
                'LA4202-3 is recurrence only; 44667-4 = Bone is presence, '
                'not exclusivity.'
            ),
        ),
    )


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0401_pregnancy_breastfeeding_3065')]

    operations = [
        # The concept and mapping stay on rollback: deleting them would leave
        # stored patient facts pointing at a concept that no longer exists.
        migrations.RunPython(seed_bone_only_metastasis, migrations.RunPython.noop),
    ]
