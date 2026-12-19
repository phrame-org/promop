"""Seed the mappings for what Oura and WHOOP report beyond the shared metrics (#3288).

The code-to-concept rows for sleep efficiency, total energy, skin temperature and its
deviation, breathing disturbance, sleep debt and sleep consistency, so a deploy needs no
manual ``seed_wearable_device_mappings`` run. The rows are the seed's own for these codes
(the command still carries them, and creates none of them twice); all are *proposed*, so a
curator approves them before a reading counts as accepted.

Written against the historical models, with the rows spelled out here: the command reads the
live models, which a later migration may have changed. A row whose concept is not in this
database (LOINC loaded after the deploy) is skipped; the command run later adds it. A code an
upload queued before this ran, with no destination, is given one, still proposed.
"""
import logging

from django.db import migrations
from django.utils import timezone

logger = logging.getLogger(__name__)

UCUM = 'http://unitsofmeasure.org'
PCT = [{'code': '%', 'display': '%', 'system': UCUM}]
KCAL = [{'code': 'kcal', 'display': 'kcal', 'system': UCUM}]
CEL = [{'code': 'Cel', 'display': '°C', 'system': UCUM}]
HOUR = [{'code': 'h', 'display': 'h', 'system': UCUM}]

# (vocabulary, source code, description, target vocabulary, target code, metric key,
#  category, measure class, origin system, unit evidence)
ROWS = [
    ('Oura', 'oura_sleep_efficiency', 'Sleep efficiency (time asleep as a share of time in bed) (%)',
     'phrame-wearable', 'phrame-wear-sleep-efficiency', 'sleep_efficiency', 'Sleep',
     'Algorithmic estimate', 'phrame-wearables-oura', PCT),
    ('Oura', 'oura_total_energy', 'Total energy expenditure (24 hours) (kcal)',
     'LOINC', '41979-6', 'total_energy', 'Activity', 'Algorithmic estimate',
     'phrame-wearables-oura', KCAL),
    ('Oura', 'oura_skin_temperature_deviation', 'Skin temperature deviation from baseline (°C)',
     'phrame-wearable', 'phrame-wear-skin-temp-deviation', 'skin_temperature_deviation',
     'Body Composition', 'Algorithmic estimate', 'phrame-wearables-oura', CEL),
    ('Oura', 'oura_breathing_disturbance_index', 'Breathing disturbance index (nightly) (per hour)',
     'phrame-wearable', 'phrame-wear-breathing-disturbance', 'breathing_disturbance_index',
     'Blood & Respiratory', 'Algorithmic estimate', 'phrame-wearables-oura', [{'display': 'per hour'}]),
    ('Whoop', 'whoop_sleep_efficiency', 'Sleep efficiency (time asleep as a share of time in bed) (%)',
     'phrame-wearable', 'phrame-wear-sleep-efficiency', 'sleep_efficiency', 'Sleep',
     'Algorithmic estimate', 'phrame-wearables-whoop', PCT),
    ('Whoop', 'whoop_total_energy', 'Total energy expenditure (the cycle, from kilojoules) (kcal)',
     'LOINC', '41979-6', 'total_energy', 'Activity', 'Algorithmic estimate',
     'phrame-wearables-whoop', KCAL),
    ('Whoop', 'whoop_skin_temperature', 'Skin temperature (nightly) (°C)',
     'LOINC', '39106-0', 'skin_temperature', 'Body Composition', 'Direct measurement',
     'phrame-wearables-whoop', CEL),
    ('Whoop', 'whoop_sleep_debt', 'Sleep debt (extra sleep needed) (h)',
     'phrame-wearable', 'phrame-wear-sleep-debt', 'sleep_debt', 'Sleep',
     'Algorithmic estimate', 'phrame-wearables-whoop', HOUR),
    ('Whoop', 'whoop_sleep_consistency', 'Sleep consistency (%)',
     'phrame-wearable', 'phrame-wear-sleep-consistency', 'sleep_consistency', 'Sleep',
     'Algorithmic estimate', 'phrame-wearables-whoop', PCT),
]


def seed(apps, schema_editor):
    Concept = apps.get_model('omop_core', 'Concept')
    Mapping = apps.get_model('omop_core', 'SourceCodeConceptMapping')
    for (vocabulary, code, description, target_vocab, target_code, metric_key, category,
         measure_class, origin_system, evidence) in ROWS:
        target = Concept.objects.filter(vocabulary_id=target_vocab, concept_code=target_code).first()
        if target is None:
            logger.warning('0405: concept %s %s is not here; %s %s is left to seed_wearable_device_mappings.',
                           target_vocab, target_code, vocabulary, code)
            continue
        _row, created = Mapping.objects.get_or_create(
            organization=None, source_vocabulary_id=vocabulary, source_code=code,
            defaults={
                'domain_id': 'Measurement', 'source_code_description': description[:255],
                'target_concept': target, 'destination_vocabulary_id': target_vocab,
                'omop_table': 'measurement', 'source_unit_evidence': evidence,
                'category': category, 'measure_class': measure_class, 'metric_key': metric_key,
                'status': 'proposed', 'origin': 'import', 'origin_system': origin_system,
                'source': 'HealthKey', 'occurrence_count': 0,
            })
        if not created:
            # Queued by an upload before this ran: no destination, so give it this one,
            # still proposed, and only where nobody has chosen another.
            queued = Mapping.objects.filter(
                organization=None, source_vocabulary_id=vocabulary, source_code=code,
                status='proposed', target_concept__isnull=True)
            queued.update(target_concept=target, destination_vocabulary_id=target_vocab,
                          omop_table='measurement', domain_id='Measurement',
                          updated_at=timezone.now())
            queued.filter(source_code_description='').update(source_code_description=description[:255])


def reverse_noop(apps, schema_editor):
    """Deliberately does nothing: readings and approvals may already point at these rows."""


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0404_wearable_sleep_efficiency_total_energy_fields'),
    ]

    operations = [
        migrations.RunPython(seed, reverse_noop),
    ]
