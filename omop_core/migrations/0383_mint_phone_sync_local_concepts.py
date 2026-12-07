"""Mint the HK-Wearable concepts the phone sync's Apple Watch metrics need (#2963).

Fourteen metrics an Apple Watch writes have no LOINC or SNOMED concept that
means the same thing (a day's lowest heart rate, running power, walking
asymmetry, workout minutes ...), so they are minted locally the way 0143 and
0343 minted theirs. ``WEARABLE_PHONE_METRICS`` in ``omop_core/services/mappings.py``
names them; ``omop_core/concept_fixtures.py`` carries the same list, and
``omop_core/tests.py`` asserts the copies agree.

Matched on (vocabulary, code), not the id: a concept already here is kept at
its id and only given ``source='HealthKey'`` when it has none.
"""
import datetime
import logging

from django.db import migrations
from django.db.models import Max

logger = logging.getLogger(__name__)

LOCAL_CONCEPT_ID_MIN = 2_000_000_000
VOCABULARY_ID = 'HK-Wearable'
CONCEPT_CLASS_ID = 'Clinical Observation'

# The ids continue the HK-Wearable block 0143 opened at 2029606350.
_HK_WEARABLE_CONCEPTS = [
    dict(concept_id=2029606357, concept_name='Heart rate, lowest of the day',
         domain_id='Measurement', concept_code='HK-WEAR-HR-MIN'),
    dict(concept_id=2029606358, concept_name='Heart rate, highest of the day',
         domain_id='Measurement', concept_code='HK-WEAR-HR-MAX'),
    dict(concept_id=2029606359, concept_name='Heart rate recovery, 1 minute after exercise (drop in beats per minute)',
         domain_id='Measurement', concept_code='HK-WEAR-HR-RECOVERY-1MIN'),
    dict(concept_id=2029606360, concept_name='Walking asymmetry percentage',
         domain_id='Measurement', concept_code='HK-WEAR-WALK-ASYMMETRY'),
    dict(concept_id=2029606361, concept_name='Sleeping wrist temperature',
         domain_id='Measurement', concept_code='HK-WEAR-WRIST-TEMP'),
    dict(concept_id=2029606362, concept_name='Running power',
         domain_id='Measurement', concept_code='HK-WEAR-RUNNING-POWER'),
    dict(concept_id=2029606363, concept_name='Running vertical oscillation',
         domain_id='Measurement', concept_code='HK-WEAR-RUN-VERT-OSC'),
    dict(concept_id=2029606364, concept_name='Running ground contact time',
         domain_id='Measurement', concept_code='HK-WEAR-RUN-GCT'),
    dict(concept_id=2029606365, concept_name='Cycling power',
         domain_id='Measurement', concept_code='HK-WEAR-CYCLING-POWER'),
    dict(concept_id=2029606366, concept_name='Cycling cadence',
         domain_id='Measurement', concept_code='HK-WEAR-CYCLING-CADENCE'),
    dict(concept_id=2029606367, concept_name='Cycling speed',
         domain_id='Measurement', concept_code='HK-WEAR-CYCLING-SPEED'),
    dict(concept_id=2029606368, concept_name='Mindful session time',
         domain_id='Measurement', concept_code='HK-WEAR-MINDFUL-MIN'),
    dict(concept_id=2029606369, concept_name='Workout time',
         domain_id='Measurement', concept_code='HK-WEAR-WORKOUT-MIN'),
    dict(concept_id=2029606370, concept_name='Workout sessions',
         domain_id='Measurement', concept_code='HK-WEAR-WORKOUT-COUNT'),
]


def _ensure_supporting_rows(apps):
    """Domain / Vocabulary / ConceptClass rows the concepts below reference."""
    Domain = apps.get_model('omop_core', 'Domain')
    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    ConceptClass = apps.get_model('omop_core', 'ConceptClass')

    for domain_id in sorted({row['domain_id'] for row in _HK_WEARABLE_CONCEPTS}):
        Domain.objects.get_or_create(
            domain_id=domain_id,
            defaults={'domain_name': domain_id, 'domain_concept_id': 0},
        )
    Vocabulary.objects.get_or_create(
        vocabulary_id=VOCABULARY_ID,
        defaults={'vocabulary_name': 'HealthKey Wearable Metrics',
                  'vocabulary_reference': '', 'vocabulary_version': '',
                  'vocabulary_concept_id': 0},
    )
    ConceptClass.objects.get_or_create(
        concept_class_id=CONCEPT_CLASS_ID,
        defaults={'concept_class_name': CONCEPT_CLASS_ID,
                  'concept_class_concept_id': 0},
    )


def mint_phone_sync_local_concepts(apps, schema_editor):
    Concept = apps.get_model('omop_core', 'Concept')
    _ensure_supporting_rows(apps)

    for row in _HK_WEARABLE_CONCEPTS:
        held = (
            Concept.objects
            .filter(vocabulary_id=VOCABULARY_ID, concept_code=row['concept_code'])
            .order_by('concept_id')
            .first()
        )
        if held is not None:
            if not held.source:
                Concept.objects.filter(pk=held.pk).update(source='HealthKey')
            if held.domain_id != row['domain_id']:
                # Kept as found: mappings and clinical rows may be filed by it.
                logger.warning(
                    '%s is already here in domain %s, not %s; left as it is.',
                    row['concept_code'], held.domain_id, row['domain_id'],
                )
            continue

        concept_id = row['concept_id']
        if Concept.objects.filter(concept_id=concept_id).exists():
            # Another concept sits at the id. Take the next free local one
            # rather than fail the deploy; the code is what callers resolve by.
            highest = Concept.objects.aggregate(top=Max('concept_id'))['top'] or 0
            concept_id = max(highest, LOCAL_CONCEPT_ID_MIN) + 1
            logger.warning(
                'concept_id %s is taken; minting %s at %s instead.',
                row['concept_id'], row['concept_code'], concept_id,
            )
        Concept.objects.create(
            concept_id=concept_id,
            concept_name=row['concept_name'],
            domain_id=row['domain_id'],
            vocabulary_id=VOCABULARY_ID,
            concept_class_id=CONCEPT_CLASS_ID,
            standard_concept=None,
            concept_code=row['concept_code'],
            source='HealthKey',
            valid_start_date=datetime.date(1970, 1, 1),
            valid_end_date=datetime.date(2099, 12, 31),
        )


def reverse_noop(apps, schema_editor):
    """Deliberately does nothing.

    Proposed and approved mappings, and any measurement or observation rows an
    approved one wrote, point at these concepts. Deleting them on rollback
    would cascade into that data or fail on the foreign key, and a concept left
    behind is a valid row either way. A ``source`` this migration filled in is
    left filled in: it was the correct value.
    """


class Migration(migrations.Migration):

    dependencies = [
        ("omop_core", "0382_open_wearables_unrecognized_types"),
    ]

    operations = [
        migrations.RunPython(mint_phone_sync_local_concepts, reverse_noop),
    ]
