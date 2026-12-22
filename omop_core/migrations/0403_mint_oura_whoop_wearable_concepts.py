"""Mint the phrame-wearable concepts for what Oura and WHOOP report that no LOINC means.

Sleep efficiency, the night's skin temperature as a difference from the person's
own baseline (a deviation is not LOINC 39106-0, the temperature of the skin),
Oura's breathing disturbance index, and WHOOP's sleep debt and sleep consistency.
Minted locally the way 0393 minted Oura's activity time;
``omop_core/concept_fixtures.py`` carries the same rows.

Matched on (vocabulary, code), not the id: a concept already here is kept.
"""
import datetime
import logging

from django.db import migrations
from django.db.models import Max

logger = logging.getLogger(__name__)

LOCAL_CONCEPT_ID_MIN = 2_000_000_000
VOCABULARY_ID = 'phrame-wearable'
CONCEPT_CLASS_ID = 'Clinical Observation'

# The ids continue the block 0393 reached (2029606371).
CONCEPTS = [
    dict(concept_id=2029606372, concept_name='Sleep efficiency', domain_id='Measurement',
         concept_code='phrame-wear-sleep-efficiency'),
    dict(concept_id=2029606373, concept_name='Skin temperature deviation from baseline',
         domain_id='Measurement', concept_code='phrame-wear-skin-temp-deviation'),
    dict(concept_id=2029606374, concept_name='Breathing disturbance index', domain_id='Measurement',
         concept_code='phrame-wear-breathing-disturbance'),
    dict(concept_id=2029606375, concept_name='Sleep debt', domain_id='Measurement',
         concept_code='phrame-wear-sleep-debt'),
    dict(concept_id=2029606376, concept_name='Sleep consistency', domain_id='Measurement',
         concept_code='phrame-wear-sleep-consistency'),
]


def mint(apps, schema_editor):
    Concept = apps.get_model('omop_core', 'Concept')
    Domain = apps.get_model('omop_core', 'Domain')
    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    ConceptClass = apps.get_model('omop_core', 'ConceptClass')

    Domain.objects.get_or_create(
        domain_id='Measurement', defaults={'domain_name': 'Measurement', 'domain_concept_id': 0})
    Vocabulary.objects.get_or_create(
        vocabulary_id=VOCABULARY_ID,
        defaults={'vocabulary_name': 'Phrame Wearable Metrics', 'vocabulary_reference': '',
                  'vocabulary_version': '', 'vocabulary_concept_id': 0})
    ConceptClass.objects.get_or_create(
        concept_class_id=CONCEPT_CLASS_ID,
        defaults={'concept_class_name': CONCEPT_CLASS_ID, 'concept_class_concept_id': 0})

    for concept in CONCEPTS:
        if Concept.objects.filter(vocabulary_id=VOCABULARY_ID, concept_code=concept['concept_code']).exists():
            continue
        concept_id = concept['concept_id']
        if Concept.objects.filter(concept_id=concept_id).exists():
            # Another concept sits at the id: take the next free local one rather than
            # fail the deploy; the code is what callers resolve by.
            highest = Concept.objects.aggregate(top=Max('concept_id'))['top'] or 0
            concept_id = max(highest, LOCAL_CONCEPT_ID_MIN) + 1
            logger.warning('concept_id %s is taken; minting %s at %s instead.',
                           concept['concept_id'], concept['concept_code'], concept_id)
        Concept.objects.create(
            concept_id=concept_id, concept_name=concept['concept_name'], domain_id=concept['domain_id'],
            vocabulary_id=VOCABULARY_ID, concept_class_id=CONCEPT_CLASS_ID, standard_concept=None,
            concept_code=concept['concept_code'], source='HealthKey',
            valid_start_date=datetime.date(1970, 1, 1), valid_end_date=datetime.date(2099, 12, 31))


def reverse_noop(apps, schema_editor):
    """Deliberately does nothing: an approved mapping and the rows it wrote point
    at the concept, and a concept left behind is a valid row either way."""


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0402_open_wearables_day_by_source'),
    ]

    operations = [
        migrations.RunPython(mint, reverse_noop),
    ]
