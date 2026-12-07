"""Body measures and blood pressure through the phone sync: stored under their
HealthKit codes and mapped to standard LOINC concepts, approved from the seed."""
from django.core.management import call_command
from django.test import TestCase

from tests.factories import ConceptFactory
from omop_core.models import Concept, SourceCodeConceptMapping as SCCM
from omop_core.management.commands.seed_wearable_device_mappings import (
    APPLE_PHONE_APPROVED_METRICS,
)
from omop_core.services import open_wearables as ow
from omop_core.services.mappings import WEARABLE_ARTIFACT_BOUNDS, WEARABLE_PHONE_METRICS
from omop_core.services.wearable_parsers import apple_metric_codes

NEW = {
    'HKQuantityTypeIdentifierBodyMassIndex': ('body_mass_index', '39156-5'),
    'HKQuantityTypeIdentifierBodyFatPercentage': ('body_fat_percentage', '41982-0'),
    'HKQuantityTypeIdentifierHeight': ('height', '8302-2'),
    'HKQuantityTypeIdentifierWaistCircumference': ('waist_circumference', '8280-0'),
    'HKQuantityTypeIdentifierBloodPressureSystolic': ('blood_pressure_systolic', '8480-6'),
    'HKQuantityTypeIdentifierBloodPressureDiastolic': ('blood_pressure_diastolic', '8462-4'),
}


class RegistryTest(TestCase):
    def test_each_type_has_a_key_a_loinc_code_and_bounds(self):
        codes = apple_metric_codes()
        for hk, (key, loinc) in NEW.items():
            self.assertEqual(codes[key], hk)
            row = WEARABLE_PHONE_METRICS[key]
            self.assertEqual((row['vocab'], row['code']), ('LOINC', loinc))
            self.assertIn(key, WEARABLE_ARTIFACT_BOUNDS)

    def test_they_are_the_approved_set(self):
        # Workout time moved to a standard LOINC code with its 30-day field (#3048).
        self.assertEqual({m[6] for m in APPLE_PHONE_APPROVED_METRICS},
                         {k for k, _ in NEW.values()} | {'workout_minutes'})


class SeedTest(TestCase):
    def setUp(self):
        for _key, loinc in NEW.values():
            if not Concept.objects.filter(vocabulary_id='LOINC', concept_code=loinc).exists():
                ConceptFactory(vocabulary_id='LOINC', concept_code=loinc, concept_name=loinc,
                               domain_id='Measurement', standard_concept='S')

    def test_seed_creates_them_approved(self):
        call_command('seed_wearable_device_mappings', verbosity=0)
        for hk, (key, loinc) in NEW.items():
            row = SCCM.objects.get(source_vocabulary_id='Apple', source_code=hk, organization=None)
            self.assertEqual(row.status, 'approved', hk)
            self.assertEqual(row.target_concept.concept_code, loinc)
            self.assertEqual(row.metric_key, key)

    def test_an_unreviewed_hl7_proposal_is_approved_but_a_curators_destination_is_not(self):
        hk = 'HKQuantityTypeIdentifierHeight'
        other = 'HKQuantityTypeIdentifierBodyMassIndex'
        SCCM.objects.create(
            organization=None, source_vocabulary_id='Apple', source_code=hk, status='proposed',
            domain_id='Measurement', origin_system='HL7 PHR',
            target_concept=Concept.objects.get(vocabulary_id='LOINC', concept_code='8302-2'))
        wrong = ConceptFactory(vocabulary_id='LOINC', concept_code='0000-0', concept_name='other',
                               domain_id='Measurement', standard_concept='S')
        SCCM.objects.create(
            organization=None, source_vocabulary_id='Apple', source_code=other, status='proposed',
            domain_id='Measurement', origin_system='HL7 PHR', target_concept=wrong)
        call_command('seed_wearable_device_mappings', verbosity=0)
        self.assertEqual(SCCM.objects.get(source_vocabulary_id='Apple', source_code=hk).status, 'approved')
        self.assertEqual(SCCM.objects.get(source_vocabulary_id='Apple', source_code=other).status, 'proposed')


class ReadingTest(TestCase):
    def read(self, hk, value, unit):
        record = {'type': hk.replace('HKQuantityTypeIdentifier', ''), 'value': value, 'unit': unit,
                  'startDate': '2026-11-20T08:00:00Z', 'endDate': '2026-11-20T08:00:00Z'}
        return record

    def test_unit_tables_cover_the_new_metrics(self):
        for key in ('body_mass_index', 'body_fat_percentage', 'height', 'waist_circumference',
                    'blood_pressure_systolic', 'blood_pressure_diastolic'):
            self.assertIn(key, ow._UNIT_FACTORS)
        self.assertEqual(ow._UNIT_FACTORS['height']['m'], 100.0)
        self.assertIn('body_fat_percentage', ow._PERCENT_METRICS)
