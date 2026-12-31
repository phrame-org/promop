"""Mint the phrame-wearable concept for Oura's activity time (#3048).

Oura's medium and high activity time is movement-based (about 3 METs and up),
so it is not the heart-rate intensity minutes LOINC 55411-3 holds for Garmin
and Apple, and no LOINC or SNOMED concept means the same thing. Minted locally
the way 0383 minted the phone sync's; ``omop_core/concept_fixtures.py`` carries
the same row.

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

# The id continues the block 0143 opened at 2029606350.
CONCEPT = dict(concept_id=2029606371,
               concept_name='Activity time, medium and high intensity (movement-based)',
               domain_id='Observation', concept_code='phrame-wear-activity-time')


def mint(apps, schema_editor):
    Concept = apps.get_model('omop_core', 'Concept')
    Domain = apps.get_model('omop_core', 'Domain')
    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    ConceptClass = apps.get_model('omop_core', 'ConceptClass')

    Domain.objects.get_or_create(
        domain_id=CONCEPT['domain_id'],
        defaults={'domain_name': CONCEPT['domain_id'], 'domain_concept_id': 0})
    Vocabulary.objects.get_or_create(
        vocabulary_id=VOCABULARY_ID,
        defaults={'vocabulary_name': 'Phrame Wearable Metrics', 'vocabulary_reference': '',
                  'vocabulary_version': '', 'vocabulary_concept_id': 0})
    ConceptClass.objects.get_or_create(
        concept_class_id=CONCEPT_CLASS_ID,
        defaults={'concept_class_name': CONCEPT_CLASS_ID, 'concept_class_concept_id': 0})

    if Concept.objects.filter(vocabulary_id=VOCABULARY_ID, concept_code=CONCEPT['concept_code']).exists():
        return
    concept_id = CONCEPT['concept_id']
    if Concept.objects.filter(concept_id=concept_id).exists():
        # Another concept sits at the id. Take the next free local one rather
        # than fail the deploy; the code is what callers resolve by.
        highest = Concept.objects.aggregate(top=Max('concept_id'))['top'] or 0
        concept_id = max(highest, LOCAL_CONCEPT_ID_MIN) + 1
        logger.warning('concept_id %s is taken; minting %s at %s instead.',
                       CONCEPT['concept_id'], CONCEPT['concept_code'], concept_id)
    Concept.objects.create(
        concept_id=concept_id, concept_name=CONCEPT['concept_name'], domain_id=CONCEPT['domain_id'],
        vocabulary_id=VOCABULARY_ID, concept_class_id=CONCEPT_CLASS_ID, standard_concept=None,
        concept_code=CONCEPT['concept_code'], source='HealthKey',
        valid_start_date=datetime.date(1970, 1, 1), valid_end_date=datetime.date(2099, 12, 31))


def reverse_noop(apps, schema_editor):
    """Deliberately does nothing: an approved mapping and the rows it wrote point
    at the concept, and a concept left behind is a valid row either way."""


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0392_wearable_body_sleep_workout_fields'),
    ]

    operations = [
        migrations.RunPython(mint, reverse_noop),
    ]
