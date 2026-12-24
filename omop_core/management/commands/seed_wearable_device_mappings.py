"""Seed SourceCodeConceptMapping rows for Apple HealthKit, Apple Watch, Garmin FIT, Oura and WHOOP metrics.

Creates one *approved* mapping per Apple or Garmin source code, derived from
the existing hard-coded mapping tables in wearable_parsers.py and mappings.py.
These mappings represent the code paths that are already proven in production.
The Oura Ring codes (#2889) are seeded *proposed*: a curator approves them, and
until then an Oura reading is provisional or unresolved, like any unreviewed code.
The WHOOP codes are seeded *proposed* as well. The exceptions are the rows listed in
``APPROVED_ROWS``, which are created *approved* (a row that already exists is never changed).

Idempotent: uses get_or_create on (source_vocabulary_id, source_code). All it
adds to a row that exists is the metric's source unit, its category, its
measure class and its metric key, each only where the row has none.
"""

import logging

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from omop_core.management.commands.seed_openwearables_mappings import (
    by_code,
    unit_evidence,
)
from omop_core.models import Concept, PatientSourceCode, SourceCodeConceptMapping
from omop_core.services import relocation_jobs, repoint_jobs
from omop_core.services.mappings import (
    APPLE_WATCH_METRICS,
    WEARABLE_DEVICE_ONLY_METRICS,
    WEARABLE_PHONE_METRICS,
)
from omop_core.services.wearable_parsers import apple_metric_codes
from omop_core.services.wearable_rows import (
    HEALTH_CONNECT_CODES,
    ORIGIN_SYSTEM as IMPORT_ORIGIN_SYSTEM,
    WATCH_CODE_PREFIX,
)
from omop_core.services.source_vocabularies import DOMAIN_TO_TABLE

logger = logging.getLogger(__name__)

# (source_code, display_name, unit, domain, dest_vocab, dest_code, metric_key)
# dest_vocab/dest_code resolve the target concept via (vocabulary_id, concept_code).
# metric_key is the internal key used by WEARABLE_CONCEPT_CODE, and the
# proposal's Internal Metric Key: it is seeded as the mapping's ``metric_key``,
# which the OpenWearables code for the same metric shares
# (OPENWEARABLES_METRIC_KEYS).

APPLE_METRICS = [
    ('HKQuantityTypeIdentifierStepCount', 'Step count', 'count', 'Observation', 'LOINC', '55423-8', 'steps'),
    ('HKQuantityTypeIdentifierAppleExerciseTime', 'Exercise time (active minutes)', 'min', 'Observation', 'LOINC', '55411-3', 'active_minutes'),
    ('HKQuantityTypeIdentifierRestingHeartRate', 'Resting heart rate', 'bpm', 'Measurement', 'LOINC', '40443-4', 'resting_hr'),
    ('HKQuantityTypeIdentifierHeartRateVariabilitySDNN', 'Heart rate variability (SDNN)', 'ms', 'Measurement', 'LOINC', '80404-7', 'hrv_sdnn'),
    ('HKQuantityTypeIdentifierOxygenSaturation', 'Oxygen saturation (SpO2)', '%', 'Measurement', 'LOINC', '59408-5', 'spo2'),
    ('HKQuantityTypeIdentifierRespiratoryRate', 'Respiratory rate', 'breaths/min', 'Measurement', 'LOINC', '9279-1', 'respiratory_rate'),
    ('HKQuantityTypeIdentifierVO2Max', 'VO2 max', 'mL/kg/min', 'Measurement', 'LOINC', '94122-9', 'vo2_max'),
    ('HKQuantityTypeIdentifierDistanceWalkingRunning', 'Walking + running distance', 'km', 'Measurement', 'LOINC', '112427-0', 'distance'),
    ('HKQuantityTypeIdentifierWalkingSpeed', 'Walking speed', 'km/hr', 'Measurement', 'LOINC', '41957-2', 'walking_speed'),
    ('HKQuantityTypeIdentifierWalkingStepLength', 'Walking step length', 'cm', 'Measurement', 'phrame-wearable', 'phrame-wear-step-length', 'walking_step_length'),
    ('HKQuantityTypeIdentifierWalkingDoubleSupportPercentage', 'Walking double support percentage', '%', 'Measurement', 'phrame-wearable', 'phrame-wear-dbl-support', 'walking_double_support_pct'),
    ('HKQuantityTypeIdentifierWalkingHeartRateAverage', 'Walking heart rate average', 'bpm', 'Measurement', 'phrame-wearable', 'phrame-wear-walk-hr', 'walking_hr_avg'),
    ('HKQuantityTypeIdentifierFlightsClimbed', 'Flights of stairs climbed', 'count', 'Observation', 'LOINC', '100304-5', 'flights_climbed'),
    ('HKQuantityTypeIdentifierActiveEnergyBurned', 'Active energy burned', 'kcal', 'Measurement', 'LOINC', '93819-1', 'active_energy'),
    ('HKQuantityTypeIdentifierBasalEnergyBurned', 'Basal energy expenditure', 'kcal', 'Measurement', 'phrame-wearable', 'phrame-wear-basal-energy', 'basal_energy'),
    ('HKQuantityTypeIdentifierBodyMass', 'Body weight', 'kg', 'Measurement', 'LOINC', '29463-7', 'body_mass'),
    ('HKCategoryTypeIdentifierSleepAnalysis', 'Sleep duration', 'h', 'Observation', 'LOINC', '93832-4', 'sleep_duration'),
]

# What the phone sync reads from an Apple Watch beyond the list above (#2963),
# from ``WEARABLE_PHONE_METRICS``. Seeded *proposed*: nobody has reviewed them,
# so a reading is provisional (an unscored proposal qualifies at the floor) or
# unresolved until a curator approves the mapping. A legacy row the HL7 PHR seed
# queued for the same code is kept, and only gets a destination it has none of.
_APPLE_CODES = apple_metric_codes()
APPLE_PHONE_METRICS = [
    (_APPLE_CODES[key], row['name'], row['seed_unit'],
     'Observation' if row.get('observation') else 'Measurement', row['vocab'], row['code'], key)
    for key, row in WEARABLE_PHONE_METRICS.items()
]
APPLE_PHONE_CATEGORIES = by_code({
    category: tuple(_APPLE_CODES[key] for key, row in WEARABLE_PHONE_METRICS.items()
                    if row['category'] == category)
    for category in {row['category'] for row in WEARABLE_PHONE_METRICS.values()}
})
APPLE_PHONE_MEASURE_CLASSES = by_code({
    measure_class: tuple(_APPLE_CODES[key] for key, row in WEARABLE_PHONE_METRICS.items()
                         if row['measure_class'] == measure_class)
    for measure_class in {row['measure_class'] for row in WEARABLE_PHONE_METRICS.values()}
})
APPLE_PHONE_METRIC_KEYS = {metric[0]: metric[6] for metric in APPLE_PHONE_METRICS}
# The ones whose destination is a standard LOINC code a curator would not argue with
# (BMI, body fat, height, waist, blood pressure) are seeded approved; see ``approved``
# in ``WEARABLE_PHONE_METRICS``.
APPLE_PHONE_APPROVED_METRICS = [
    metric for metric in APPLE_PHONE_METRICS if WEARABLE_PHONE_METRICS[metric[6]].get('approved')]
APPLE_PHONE_PROPOSED_METRICS = [
    metric for metric in APPLE_PHONE_METRICS if not WEARABLE_PHONE_METRICS[metric[6]].get('approved')]

# iOS 27's HRV RMSSD (#3032): the metric Garmin, Oura and Health Connect feed, at
# the same local concept. Seeded *proposed*, as Oura's is: nobody has reviewed it.
APPLE_RMSSD_METRICS = [
    ('HKQuantityTypeIdentifierHeartRateVariabilityRMSSD', 'Heart rate variability (RMSSD)', 'ms', 'Measurement',
     'phrame-wearable', 'phrame-wear-hrv-rmssd', 'hrv_rmssd'),
]
APPLE_RMSSD_CATEGORIES = by_code({'Heart & Cardiovascular': ('HKQuantityTypeIdentifierHeartRateVariabilityRMSSD',)})
APPLE_RMSSD_MEASURE_CLASSES = by_code({'Aggregate over interval': ('HKQuantityTypeIdentifierHeartRateVariabilityRMSSD',)})
APPLE_RMSSD_METRIC_KEYS = {metric[0]: metric[6] for metric in APPLE_RMSSD_METRICS}

# Health Connect's HRV is RMSSD (#438, #3319): the metric Garmin, Oura and Apple's iOS 27
# reading feed, at the same local concept. Seeded *proposed*, as every Health Connect mapping is.
HEALTH_CONNECT_RMSSD_CODE = HEALTH_CONNECT_CODES['hrv_rmssd']
HEALTH_CONNECT_RMSSD_METRICS = [
    (HEALTH_CONNECT_RMSSD_CODE, 'Heart rate variability (RMSSD)', 'ms', 'Measurement',
     'phrame-wearable', 'phrame-wear-hrv-rmssd', 'hrv_rmssd'),
]
HEALTH_CONNECT_RMSSD_CATEGORIES = {HEALTH_CONNECT_RMSSD_CODE: 'Heart & Cardiovascular'}
HEALTH_CONNECT_RMSSD_MEASURE_CLASSES = {HEALTH_CONNECT_RMSSD_CODE: 'Aggregate over interval'}
HEALTH_CONNECT_RMSSD_METRIC_KEYS = {HEALTH_CONNECT_RMSSD_CODE: 'hrv_rmssd'}

# What an Android phone's sync derives from a Health Connect record type: the
# sleep stages of a sleep session, a day's workout minutes and sessions (#3057).
# The code is the record type with a suffix (``wearable_rows.HEALTH_CONNECT_CODES``),
# never the bare metric key, which is Garmin's. Seeded *proposed*, as every
# Health Connect mapping is.
HEALTH_CONNECT_DERIVED_KEYS = ('sleep_rem_duration', 'sleep_deep_duration', 'sleep_light_duration',
                               'workout_minutes', 'workout_count')
HEALTH_CONNECT_DERIVED_METRICS = [
    (HEALTH_CONNECT_CODES[key], WEARABLE_PHONE_METRICS[key]['name'], WEARABLE_PHONE_METRICS[key]['seed_unit'],
     'Observation' if WEARABLE_PHONE_METRICS[key].get('observation') else 'Measurement',
     WEARABLE_PHONE_METRICS[key]['vocab'], WEARABLE_PHONE_METRICS[key]['code'], key)
    for key in HEALTH_CONNECT_DERIVED_KEYS
]
HEALTH_CONNECT_DERIVED_CATEGORIES = {
    HEALTH_CONNECT_CODES[key]: WEARABLE_PHONE_METRICS[key]['category'] for key in HEALTH_CONNECT_DERIVED_KEYS}
HEALTH_CONNECT_DERIVED_MEASURE_CLASSES = {
    HEALTH_CONNECT_CODES[key]: WEARABLE_PHONE_METRICS[key]['measure_class'] for key in HEALTH_CONNECT_DERIVED_KEYS}
HEALTH_CONNECT_DERIVED_METRIC_KEYS = {metric[0]: metric[6] for metric in HEALTH_CONNECT_DERIVED_METRICS}

# What the phone sync derives from a night's awake and in-bed spans (#3309): the same
# three metrics Garmin, Oura and WHOOP feed, at their concepts, filed under the
# record's code plus a suffix on each phone (``_APPLE_DERIVED_CODES``, ``HEALTH_CONNECT_CODES``).
# Seeded *proposed*, as the other phone-derived rows are.
PHONE_NIGHT_METRICS = {
    'sleep_awake': ('Time awake during the night', 'h', 'Observation', 'LOINC', '93828-2',
                    'Algorithmic estimate'),
    'sleep_time_in_bed': ('Time in bed', 'h', 'Measurement', 'LOINC', '103213-5',
                          'Algorithmic estimate'),
    'sleep_efficiency': ('Sleep efficiency (time asleep as a share of time in bed)', '%', 'Measurement',
                         'phrame-wearable', 'phrame-wear-sleep-efficiency', 'Algorithmic estimate'),
}
APPLE_NIGHT_METRICS = [
    (_APPLE_CODES[key], name, unit, domain, vocab, code, key)
    for key, (name, unit, domain, vocab, code, _cls) in PHONE_NIGHT_METRICS.items()]
APPLE_NIGHT_CATEGORIES = {row[0]: 'Sleep' for row in APPLE_NIGHT_METRICS}
APPLE_NIGHT_MEASURE_CLASSES = {_APPLE_CODES[key]: spec[5] for key, spec in PHONE_NIGHT_METRICS.items()}
APPLE_NIGHT_METRIC_KEYS = {metric[0]: metric[6] for metric in APPLE_NIGHT_METRICS}
HEALTH_CONNECT_NIGHT_METRICS = [
    (HEALTH_CONNECT_CODES[key], name, unit, domain, vocab, code, key)
    for key, (name, unit, domain, vocab, code, _cls) in PHONE_NIGHT_METRICS.items()]
HEALTH_CONNECT_NIGHT_CATEGORIES = {row[0]: 'Sleep' for row in HEALTH_CONNECT_NIGHT_METRICS}
HEALTH_CONNECT_NIGHT_MEASURE_CLASSES = {
    HEALTH_CONNECT_CODES[key]: spec[5] for key, spec in PHONE_NIGHT_METRICS.items()}
HEALTH_CONNECT_NIGHT_METRIC_KEYS = {metric[0]: metric[6] for metric in HEALTH_CONNECT_NIGHT_METRICS}

GARMIN_METRICS = [
    ('steps', 'Step count', 'count', 'Observation', 'LOINC', '55423-8', 'steps'),
    ('active_minutes', 'Active minutes', 'min', 'Observation', 'LOINC', '55411-3', 'active_minutes'),
    ('resting_hr', 'Resting heart rate', 'bpm', 'Measurement', 'LOINC', '40443-4', 'resting_hr'),
    ('hrv_rmssd', 'Heart rate variability (RMSSD)', 'ms', 'Measurement', 'phrame-wearable', 'phrame-wear-hrv-rmssd', 'hrv_rmssd'),
    ('spo2', 'Oxygen saturation (SpO2)', '%', 'Measurement', 'LOINC', '59408-5', 'spo2'),
    ('respiratory_rate', 'Respiratory rate', 'breaths/min', 'Measurement', 'LOINC', '9279-1', 'respiratory_rate'),
    ('sleep_duration', 'Sleep duration', 'h', 'Observation', 'LOINC', '93832-4', 'sleep_duration'),
    ('vo2_max', 'VO2 max', 'mL/kg/min', 'Measurement', 'LOINC', '94122-9', 'vo2_max'),
    ('distance', 'Walking + running distance', 'km', 'Measurement', 'LOINC', '112427-0', 'distance'),
    ('active_energy', 'Active energy burned', 'kcal', 'Measurement', 'LOINC', '93819-1', 'active_energy'),
    ('basal_energy', 'Basal energy expenditure', 'kcal', 'Measurement', 'phrame-wearable', 'phrame-wear-basal-energy', 'basal_energy'),
    ('sleep_deep_duration', 'Deep sleep duration', 'h', 'Observation', 'LOINC', '93831-6', 'sleep_deep_duration'),
    ('sleep_light_duration', 'Light sleep duration', 'h', 'Observation', 'LOINC', '93830-8', 'sleep_light_duration'),
    ('sleep_rem_duration', 'REM sleep duration', 'h', 'Observation', 'LOINC', '93829-0', 'sleep_rem_duration'),
    ('sleep_awake', 'Time awake during the night', 'h', 'Observation', 'LOINC', '93828-2', 'sleep_awake'),
    # Computed from asleep and awake time (#3307); Garmin supplies none.
    ('sleep_efficiency', 'Sleep efficiency (time asleep as a share of time in bed)', '%', 'Measurement', 'phrame-wearable', 'phrame-wear-sleep-efficiency', 'sleep_efficiency'),
    ('hr_24h_mean', 'Heart rate, mean of the day', 'bpm', 'Measurement', 'LOINC', '41924-2', 'hr_24h_mean'),
    ('hr_24h_max', 'Heart rate, highest of the day', 'bpm', 'Measurement', 'LOINC', '8873-2', 'hr_24h_max'),
    ('hr_24h_min', 'Heart rate, lowest of the day', 'bpm', 'Measurement', 'LOINC', '8883-1', 'hr_24h_min'),
    ('flights_climbed', 'Floors climbed', 'count', 'Observation', 'LOINC', '100304-5', 'flights_climbed'),
    ('body_mass', 'Body weight', 'kg', 'Measurement', 'LOINC', '29463-7', 'body_mass'),
    ('body_bmi', 'Body mass index', 'kg/m2', 'Measurement', 'LOINC', '39156-5', 'body_bmi'),
    ('body_fat_pct', 'Body fat percentage', '%', 'Measurement', 'LOINC', '41982-0', 'body_fat_pct'),
    ('bp_systolic', 'Systolic blood pressure', 'mmHg', 'Measurement', 'LOINC', '8480-6', 'bp_systolic'),
    ('bp_diastolic', 'Diastolic blood pressure', 'mmHg', 'Measurement', 'LOINC', '8462-4', 'bp_diastolic'),
    # A body-composition scale, activities and health snapshots (#3048).
    ('body_water_pct', 'Body water percentage', '%', 'Measurement', 'LOINC', '101684-9', 'body_water_pct'),
    ('body_muscle_mass', 'Muscle mass', 'kg', 'Measurement', 'LOINC', '73964-9', 'body_muscle_mass'),
    ('body_bone_mass', 'Bone mass', 'kg', 'Measurement', 'LOINC', '101685-6', 'body_bone_mass'),
    ('workout_minutes', 'Workout time (recorded activities)', 'min', 'Measurement', 'LOINC', '101691-4', 'workout_minutes'),
    ('hrv_sdnn', 'Heart rate variability (SDNN, health snapshot)', 'ms', 'Measurement', 'LOINC', '80404-7', 'hrv_sdnn'),
    # The ``skinTemp`` push: the night against the wearer's baseline, never a temperature (#3375).
    ('skin_temperature_deviation', 'Skin temperature deviation from baseline (overnight average)', '\u00b0C', 'Measurement', 'phrame-wearable', 'phrame-wear-skin-temp-deviation', 'skin_temperature_deviation'),
]

# The metrics an Oura Ring export carries (``oura_parser``), mapped to the
# concepts Garmin's are: Oura's HRV is RMSSD, its "lowest heart rate" is the
# resting heart rate it reports, and its sleep duration is time asleep.
OURA_METRICS = [
    ('oura_steps', 'Step count', 'count', 'Observation', 'LOINC', '55423-8', 'steps'),
    ('oura_resting_hr', 'Resting heart rate (lowest heart rate of the night)', 'bpm', 'Measurement', 'LOINC', '40443-4', 'resting_hr'),
    ('oura_hrv_rmssd', 'Heart rate variability (RMSSD)', 'ms', 'Measurement', 'phrame-wearable', 'phrame-wear-hrv-rmssd', 'hrv_rmssd'),
    ('oura_spo2', 'Oxygen saturation (SpO2)', '%', 'Measurement', 'LOINC', '59408-5', 'spo2'),
    ('oura_respiratory_rate', 'Respiratory rate (average breathing rate in sleep)', 'breaths/min', 'Measurement', 'LOINC', '9279-1', 'respiratory_rate'),
    ('oura_sleep_duration', 'Sleep duration', 'h', 'Observation', 'LOINC', '93832-4', 'sleep_duration'),
    ('oura_vo2_max', 'VO2 max', 'mL/kg/min', 'Measurement', 'LOINC', '94122-9', 'vo2_max'),
    ('oura_active_energy', 'Active energy burned', 'kcal', 'Measurement', 'LOINC', '93819-1', 'active_energy'),
    ('oura_sleep_deep_duration', 'Deep sleep duration', 'h', 'Observation', 'LOINC', '93831-6', 'sleep_deep_duration'),
    ('oura_sleep_light_duration', 'Light sleep duration', 'h', 'Observation', 'LOINC', '93830-8', 'sleep_light_duration'),
    ('oura_sleep_rem_duration', 'REM sleep duration', 'h', 'Observation', 'LOINC', '93829-0', 'sleep_rem_duration'),
    ('oura_sleep_awake', 'Time awake during the night', 'h', 'Observation', 'LOINC', '93828-2', 'sleep_awake'),
    ('oura_hr_24h_mean', 'Heart rate, mean of the day', 'bpm', 'Measurement', 'LOINC', '41924-2', 'hr_24h_mean'),
    ('oura_hr_24h_max', 'Heart rate, highest of the day', 'bpm', 'Measurement', 'LOINC', '8873-2', 'hr_24h_max'),
    ('oura_hr_24h_min', 'Heart rate, lowest of the day', 'bpm', 'Measurement', 'LOINC', '8883-1', 'hr_24h_min'),
    ('oura_sedentary_time', 'Sedentary time', 'h', 'Observation', 'LOINC', '87705-0', 'sedentary_time'),
    # Sleep timings and workouts (#3048): seeded approved, see APPROVED_ROWS.
    ('oura_sleep_time_in_bed', 'Time in bed', 'h', 'Measurement', 'LOINC', '103213-5', 'sleep_time_in_bed'),
    ('oura_workout_minutes', 'Workout time', 'min', 'Measurement', 'LOINC', '101691-4', 'workout_minutes'),
    ('oura_basal_energy', 'Basal energy expenditure', 'kcal', 'Measurement', 'phrame-wearable', 'phrame-wear-basal-energy', 'basal_energy'),
    ('oura_distance', 'Walking + running distance (estimated from activity)', 'km', 'Measurement', 'LOINC', '112427-0', 'distance'),
    # Read by Oura and WHOOP both, so each has a 30-day field (#3288).
    ('oura_sleep_efficiency', 'Sleep efficiency (time asleep as a share of time in bed)', '%', 'Measurement', 'phrame-wearable', 'phrame-wear-sleep-efficiency', 'sleep_efficiency'),
    ('oura_total_energy', 'Total energy expenditure (24 hours)', 'kcal', 'Measurement', 'LOINC', '41979-6', 'total_energy'),
    # Oura, Garmin and WHOOP feed it, so it has a 30-day field (#3375).
    ('oura_skin_temperature_deviation', 'Skin temperature deviation from baseline', '\u00b0C', 'Measurement', 'phrame-wearable', 'phrame-wear-skin-temp-deviation', 'skin_temperature_deviation'),
    *[(f'oura_{key}', row['name'], row['seed_unit'], 'Measurement', row['vocab'], row['code'], key)
      for key, row in WEARABLE_DEVICE_ONLY_METRICS.items() if 'oura' in row['devices']],
]

# Each metric's category in the wearable mapping proposal, as
# OPENWEARABLES_CATEGORIES is for the OpenWearables metrics.
APPLE_CATEGORIES = by_code({
    'Activity': (
        'HKQuantityTypeIdentifierStepCount', 'HKQuantityTypeIdentifierAppleExerciseTime',
        'HKQuantityTypeIdentifierDistanceWalkingRunning',
        'HKQuantityTypeIdentifierActiveEnergyBurned',
        'HKQuantityTypeIdentifierBasalEnergyBurned', 'HKQuantityTypeIdentifierFlightsClimbed',
    ),
    'Heart & Cardiovascular': (
        'HKQuantityTypeIdentifierRestingHeartRate',
        'HKQuantityTypeIdentifierHeartRateVariabilitySDNN',
        'HKQuantityTypeIdentifierWalkingHeartRateAverage',
    ),
    'Blood & Respiratory': (
        'HKQuantityTypeIdentifierOxygenSaturation', 'HKQuantityTypeIdentifierRespiratoryRate',
    ),
    'Body Composition': ('HKQuantityTypeIdentifierBodyMass',),
    'Fitness': ('HKQuantityTypeIdentifierVO2Max',),
    'Sleep': ('HKCategoryTypeIdentifierSleepAnalysis',),
    'Mobility & Gait': (
        'HKQuantityTypeIdentifierWalkingSpeed', 'HKQuantityTypeIdentifierWalkingStepLength',
        'HKQuantityTypeIdentifierWalkingDoubleSupportPercentage',
    ),
})

GARMIN_CATEGORIES = by_code({
    'Activity': ('steps', 'active_minutes', 'distance', 'active_energy', 'basal_energy',
                 'flights_climbed', 'workout_minutes'),
    'Heart & Cardiovascular': ('resting_hr', 'hrv_rmssd', 'hr_24h_mean', 'hr_24h_max',
                               'hr_24h_min', 'bp_systolic', 'bp_diastolic', 'hrv_sdnn'),
    'Blood & Respiratory': ('spo2', 'respiratory_rate'),
    'Body Composition': ('body_mass', 'body_bmi', 'body_fat_pct', 'body_water_pct',
                         'body_muscle_mass', 'body_bone_mass', 'skin_temperature_deviation'),
    'Fitness': ('vo2_max',),
    'Sleep': ('sleep_duration', 'sleep_deep_duration', 'sleep_light_duration',
              'sleep_rem_duration', 'sleep_awake', 'sleep_efficiency'),
})

OURA_CATEGORIES = by_code({
    'Activity': ('oura_steps', 'oura_active_energy', 'oura_sedentary_time',
                 'oura_basal_energy', 'oura_distance', 'oura_workout_minutes'),
    'Heart & Cardiovascular': ('oura_resting_hr', 'oura_hrv_rmssd', 'oura_hr_24h_mean',
                               'oura_hr_24h_max', 'oura_hr_24h_min'),
    'Blood & Respiratory': ('oura_spo2', 'oura_respiratory_rate'),
    'Fitness': ('oura_vo2_max',),
    'Sleep': ('oura_sleep_duration', 'oura_sleep_deep_duration', 'oura_sleep_light_duration',
              'oura_sleep_rem_duration', 'oura_sleep_awake', 'oura_sleep_time_in_bed',
              'oura_sleep_efficiency'),
    'Body Composition': ('oura_skin_temperature_deviation',),
})
OURA_CATEGORIES['oura_total_energy'] = 'Activity'
OURA_CATEGORIES['oura_breathing_disturbance_index'] = 'Blood & Respiratory'

# How each adapter produces the metric's value, as
# OPENWEARABLES_MEASURE_CLASSES is for the OpenWearables metrics.
APPLE_MEASURE_CLASSES = by_code({
    'Direct measurement': (
        'HKQuantityTypeIdentifierOxygenSaturation', 'HKQuantityTypeIdentifierRespiratoryRate',
        'HKQuantityTypeIdentifierBodyMass',
    ),
    'Aggregate over interval': (
        'HKQuantityTypeIdentifierStepCount', 'HKQuantityTypeIdentifierAppleExerciseTime',
        'HKQuantityTypeIdentifierRestingHeartRate',
        'HKQuantityTypeIdentifierDistanceWalkingRunning',
        'HKCategoryTypeIdentifierSleepAnalysis',
        'HKQuantityTypeIdentifierHeartRateVariabilitySDNN',
        'HKQuantityTypeIdentifierWalkingHeartRateAverage',
        'HKQuantityTypeIdentifierFlightsClimbed',
    ),
    'Algorithmic estimate': (
        'HKQuantityTypeIdentifierVO2Max', 'HKQuantityTypeIdentifierActiveEnergyBurned',
        'HKQuantityTypeIdentifierBasalEnergyBurned', 'HKQuantityTypeIdentifierWalkingSpeed',
        'HKQuantityTypeIdentifierWalkingStepLength',
        'HKQuantityTypeIdentifierWalkingDoubleSupportPercentage',
    ),
})

GARMIN_MEASURE_CLASSES = by_code({
    'Direct measurement': ('spo2', 'respiratory_rate', 'body_mass', 'body_bmi', 'body_fat_pct',
                           'bp_systolic', 'bp_diastolic', 'body_water_pct', 'body_muscle_mass', 'body_bone_mass'),
    'Aggregate over interval': (
        'steps', 'active_minutes', 'resting_hr', 'distance', 'sleep_duration', 'hrv_rmssd',
        'flights_climbed', 'hr_24h_mean', 'hr_24h_max', 'hr_24h_min', 'hrv_sdnn'),
    'Algorithmic estimate': ('vo2_max', 'active_energy', 'basal_energy', 'sleep_deep_duration',
                             'sleep_light_duration', 'sleep_rem_duration', 'sleep_awake',
                             'sleep_efficiency', 'skin_temperature_deviation'),
    'User-entered or device log': ('workout_minutes',),
})

OURA_MEASURE_CLASSES = by_code({
    'Direct measurement': ('oura_spo2', 'oura_respiratory_rate'),
    'Aggregate over interval': (
        'oura_steps', 'oura_resting_hr', 'oura_sleep_duration', 'oura_hrv_rmssd',
        'oura_hr_24h_mean', 'oura_hr_24h_max', 'oura_hr_24h_min', 'oura_sedentary_time'),
    'Algorithmic estimate': ('oura_vo2_max', 'oura_active_energy', 'oura_basal_energy', 'oura_distance',
                             'oura_sleep_deep_duration',
                             'oura_sleep_light_duration', 'oura_sleep_rem_duration',
                             'oura_sleep_awake', 'oura_sleep_time_in_bed', 'oura_sleep_efficiency',
                             'oura_total_energy', 'oura_skin_temperature_deviation',
                             'oura_breathing_disturbance_index'),
    'User-entered or device log': ('oura_workout_minutes',),
})

# {source_code: metric_key}, from the last element of each metric's tuple.
APPLE_METRIC_KEYS = {metric[0]: metric[6] for metric in APPLE_METRICS}
GARMIN_METRIC_KEYS = {metric[0]: metric[6] for metric in GARMIN_METRICS}
OURA_METRIC_KEYS = {metric[0]: metric[6] for metric in OURA_METRICS}

# The metrics a WHOOP sync reads (``whoop_parser``): metric key -> (name, unit).
# Each is mapped where Oura's code for the same metric is, with its domain,
# category and measure class, so the two devices cannot drift apart. The code
# is the metric key behind ``whoop_`` (``wearable_rows.WHOOP_CODE_PREFIX``).
WHOOP_DISPLAY = {
    'resting_hr': ('Resting heart rate (from the recovery)', 'bpm'),
    'hrv_rmssd': ('Heart rate variability (RMSSD)', 'ms'),
    'spo2': ('Oxygen saturation (SpO2)', '%'),
    'respiratory_rate': ('Respiratory rate (in the longest sleep)', 'breaths/min'),
    'hr_24h_mean': ('Heart rate, mean of the cycle', 'bpm'),
    'hr_24h_max': ('Heart rate, highest of the cycle', 'bpm'),
    'sleep_duration': ('Sleep duration', 'h'),
    'sleep_light_duration': ('Light sleep duration', 'h'),
    'sleep_deep_duration': ('Deep (slow wave) sleep duration', 'h'),
    'sleep_rem_duration': ('REM sleep duration', 'h'),
    'sleep_awake': ('Time awake during sleep', 'h'),
    'sleep_time_in_bed': ('Time in bed', 'h'),
    'workout_minutes': ('Workout time', 'min'),
    'steps': ('Step count (waking to waking)', 'count'),
    'active_minutes': ('Exercise minutes (workout heart-rate zones 3 to 5)', 'min'),
    'sleep_efficiency': ('Sleep efficiency (time asleep as a share of time in bed)', '%'),
    'total_energy': ('Total energy expenditure (the cycle, from kilojoules)', 'kcal'),
    # Not a figure WHOOP sends: the sync works it out from the nightly skin
    # temperature and the wearer's own earlier nights (whoop_parser, #3375).
    'skin_temperature_deviation': (
        'Skin temperature deviation from baseline (computed from nightly skin temperature)', '\u00b0C'),
}
_OURA_BY_KEY = {metric[6]: metric for metric in OURA_METRICS}
_GARMIN_BY_KEY = {metric[6]: metric for metric in GARMIN_METRICS}
# A WHOOP metric is mapped where Oura's code for it is, except one Oura reads
# differently: Oura's activity time is movement-based and has a concept of its
# own, while WHOOP's exercise minutes are heart-rate based, like Garmin's and
# Apple's, so they go where Garmin's go (LOINC 55411-3).
_WHOOP_LIKE_GARMIN = frozenset({'active_minutes'})


def _whoop_source(key):
    """(the metric's tuple, its category table, its measure-class table) on the
    device whose mapping WHOOP's follows."""
    if key in _WHOOP_LIKE_GARMIN:
        return _GARMIN_BY_KEY[key], GARMIN_CATEGORIES, GARMIN_MEASURE_CLASSES
    return _OURA_BY_KEY[key], OURA_CATEGORIES, OURA_MEASURE_CLASSES


_WHOOP_ONLY = {key: row for key, row in WEARABLE_DEVICE_ONLY_METRICS.items() if 'whoop' in row['devices']}
WHOOP_METRICS = [
    ('whoop_' + key, name, unit, *_whoop_source(key)[0][3:6], key)
    for key, (name, unit) in WHOOP_DISPLAY.items()
] + [
    # What only WHOOP reports: mapped from the metric's own entry (stored, no 30-day field).
    ('whoop_' + key, row['name'], row['seed_unit'], 'Measurement', row['vocab'], row['code'], key)
    for key, row in _WHOOP_ONLY.items()
]
WHOOP_CATEGORIES = {'whoop_' + key: _whoop_source(key)[1][_whoop_source(key)[0][0]] for key in WHOOP_DISPLAY}
WHOOP_MEASURE_CLASSES = {'whoop_' + key: _whoop_source(key)[2][_whoop_source(key)[0][0]] for key in WHOOP_DISPLAY}
WHOOP_CATEGORIES.update({'whoop_' + key: row['category'] for key, row in _WHOOP_ONLY.items()})
WHOOP_MEASURE_CLASSES.update({'whoop_' + key: row['measure_class'] for key, row in _WHOOP_ONLY.items()})
WHOOP_METRIC_KEYS = {metric[0]: metric[6] for metric in WHOOP_METRICS}


# The Apple Watch as a device of its own (#3390). Apple Health is a store: it holds
# what the watch recorded beside the iPhone's own count and a copy of what every
# other app wrote, and gives way to a connected device (#3388). The phone sync
# therefore counts the records the watch itself wrote a second time, under the
# ``AppleWatch`` vocabulary and the code ``watch_<metric key>``. Each row is the
# twin of the Apple row for the same metric (the records are the same HealthKit
# records, less the ones other hardware wrote): the same destination, unit,
# category, measure class and metric key, and the status that row is seeded with.
# Only the metrics a watch records (``APPLE_WATCH_METRICS``).
def _watch_twins(metrics):
    return [(WATCH_CODE_PREFIX + metric[6], metric[1] + ' (Apple Watch)') + tuple(metric[2:])
            for metric in metrics if metric[6] in APPLE_WATCH_METRICS]


def _watch_described(described, metrics):
    """An Apple set's category or measure class, per watch code."""
    return {WATCH_CODE_PREFIX + metric[6]: described[metric[0]]
            for metric in metrics if metric[6] in APPLE_WATCH_METRICS and metric[0] in described}


WATCH_APPROVED_METRICS = _watch_twins(APPLE_METRICS) + _watch_twins(APPLE_PHONE_APPROVED_METRICS)
WATCH_PROPOSED_METRICS = (_watch_twins(APPLE_PHONE_PROPOSED_METRICS) + _watch_twins(APPLE_RMSSD_METRICS)
                          + _watch_twins(APPLE_NIGHT_METRICS))
WATCH_METRICS = WATCH_APPROVED_METRICS + WATCH_PROPOSED_METRICS
_APPLE_DESCRIBED = (
    (APPLE_METRICS, APPLE_CATEGORIES, APPLE_MEASURE_CLASSES),
    (APPLE_PHONE_METRICS, APPLE_PHONE_CATEGORIES, APPLE_PHONE_MEASURE_CLASSES),
    (APPLE_RMSSD_METRICS, APPLE_RMSSD_CATEGORIES, APPLE_RMSSD_MEASURE_CLASSES),
    (APPLE_NIGHT_METRICS, APPLE_NIGHT_CATEGORIES, APPLE_NIGHT_MEASURE_CLASSES),
)
WATCH_CATEGORIES = {}
WATCH_MEASURE_CLASSES = {}
for _metrics, _categories, _classes in _APPLE_DESCRIBED:
    WATCH_CATEGORIES.update(_watch_described(_categories, _metrics))
    WATCH_MEASURE_CLASSES.update(_watch_described(_classes, _metrics))
WATCH_METRIC_KEYS = {metric[0]: metric[6] for metric in WATCH_METRICS}


# Rows seeded *proposed* although their vocabulary is seeded approved, because
# what the device reports is not quite what the standard concept means, so a
# curator should look before readings count as accepted. Readings under them
# are provisional until then. (Every Oura row is proposed already.)
PROPOSED_ROWS = frozenset({
    # Garmin's awake time counts time awake in bed, beyond "nighttime awakening".
    ('Garmin', 'sleep_awake'),
})

# Oura rows seeded approved, where the rest of Oura's are proposed: standard
# LOINC codes for exactly what the ring reports (#3048), and the sleep, energy and
# temperature rows (#3288) that give the two shared 30-day fields (sleep efficiency,
# total energy) and the device-only metrics, for both Oura and WHOOP (the rest of
# WHOOP's are proposed), and WHOOP's skin temperature deviation (#3375), which the
# sync works out for the 30-day field Oura and Garmin feed. Only a row this seed creates
# takes this status: one that
# exists is never changed, so a database that already holds them keeps its status.
APPROVED_ROWS = frozenset({
    ('Oura', 'oura_sleep_time_in_bed'),
    ('Oura', 'oura_workout_minutes'),
    ('Oura', 'oura_sleep_efficiency'),
    ('Oura', 'oura_total_energy'),
    ('Oura', 'oura_skin_temperature_deviation'),
    ('Oura', 'oura_breathing_disturbance_index'),
    ('Whoop', 'whoop_sleep_efficiency'),
    ('Whoop', 'whoop_total_energy'),
    ('Whoop', 'whoop_skin_temperature'),
    ('Whoop', 'whoop_skin_temperature_deviation'),
    ('Whoop', 'whoop_sleep_debt'),
    ('Whoop', 'whoop_sleep_consistency'),
})

# A seeded row whose destination this seed has since changed: (vocabulary, code)
# -> the (vocabulary, code) it was seeded at. Moved to the new destination, and
# approved, only while nobody has proposed, reviewed or re-pointed it.
SUPERSEDED_DESTINATIONS = {
    ('Apple', 'HKWorkoutType#minutes'): ('phrame-wearable', 'phrame-wear-workout-min'),
}


# How long after an adopted approval's re-point is queued its holders' records
# are derived, and how many holders one run derives for.
DERIVE_AFTER_SECONDS = 180
DERIVE_MAX_HOLDERS = 1000


def _derive_holders_later(person_ids):
    """Queue one derivation per patient who holds a code this run approved (#3373).

    The re-point of an adopted code marks its holders' records stale and
    derives nothing, and a sync derives only when it stored something new, so
    the 30-day fields the code feeds would wait for a changed day, which never
    comes for a device that has stopped syncing. Queued a little after the
    re-points (whose own tasks were queued first), and only where there is a
    worker: with no broker this runs in the deploy, and a record stays stale
    for the next changed sync or ``backfill_patient_records``, as after any
    other re-point. A derivation that runs before its re-point finished is
    stale in the same way and costs nothing else. Best effort: a queue outage
    never fails the seed.
    """
    if not person_ids or not getattr(settings, 'CELERY_BROKER_URL', ''):
        return
    try:
        from omop_core.tasks import refresh_patient_record_task
        for person_id in person_ids:
            refresh_patient_record_task.apply_async(args=[person_id], countdown=DERIVE_AFTER_SECONDS)
    except Exception:  # noqa: BLE001 - the mappings are saved; the records catch up at the next sync
        logger.warning('Could not queue the derivations after adopting wearable mappings.')


def seeded_status(source_vocab, src_code, seed_status):
    """The status this seed gives a row it creates: its set's, unless the row is listed."""
    if (source_vocab, src_code) in APPROVED_ROWS:
        return 'approved'
    return 'proposed' if (source_vocab, src_code) in PROPOSED_ROWS else seed_status


def device_seed_sets():
    """Each device vocabulary this command seeds.

    ``(source_vocabulary, metrics, origin_system, categories, measure_classes,
    metric_keys, seed_status)`` for each set, in the order a run reports them.
    The one list ``handle`` seeds from and ``ensure_wearable_mappings`` reads to
    find what a database is missing (#3317).
    """
    return [
        ('Apple', APPLE_METRICS, 'phrame-wearables-apple',
         APPLE_CATEGORIES, APPLE_MEASURE_CLASSES, APPLE_METRIC_KEYS, 'approved'),
        ('Apple', APPLE_PHONE_PROPOSED_METRICS, 'phrame-wearables-apple-watch',
         APPLE_PHONE_CATEGORIES, APPLE_PHONE_MEASURE_CLASSES, APPLE_PHONE_METRIC_KEYS, 'proposed'),
        # Approved from the start. A legacy row the HL7 PHR seed queued for the same
        # code is approved too, when nobody has touched it (the phone's approved set).
        ('Apple', APPLE_PHONE_APPROVED_METRICS, 'phrame-wearables-apple-watch',
         APPLE_PHONE_CATEGORIES, APPLE_PHONE_MEASURE_CLASSES, APPLE_PHONE_METRIC_KEYS, 'approved'),
        ('Apple', APPLE_RMSSD_METRICS, 'phrame-wearables-apple-watch',
         APPLE_RMSSD_CATEGORIES, APPLE_RMSSD_MEASURE_CLASSES, APPLE_RMSSD_METRIC_KEYS, 'proposed'),
        ('Apple', APPLE_NIGHT_METRICS, 'phrame-wearables-apple-watch',
         APPLE_NIGHT_CATEGORIES, APPLE_NIGHT_MEASURE_CLASSES, APPLE_NIGHT_METRIC_KEYS, 'proposed'),
        # The watch's own records, each row with its Apple twin's status (#3390).
        ('AppleWatch', WATCH_APPROVED_METRICS, 'phrame-wearables-watch',
         WATCH_CATEGORIES, WATCH_MEASURE_CLASSES, WATCH_METRIC_KEYS, 'approved'),
        ('AppleWatch', WATCH_PROPOSED_METRICS, 'phrame-wearables-watch',
         WATCH_CATEGORIES, WATCH_MEASURE_CLASSES, WATCH_METRIC_KEYS, 'proposed'),
        ('Garmin', GARMIN_METRICS, 'phrame-wearables-garmin',
         GARMIN_CATEGORIES, GARMIN_MEASURE_CLASSES, GARMIN_METRIC_KEYS, 'approved'),
        # Not yet reviewed by a curator: proposed, so an Oura reading is
        # provisional until someone approves the mapping.
        ('Oura', OURA_METRICS, 'phrame-wearables-oura',
         OURA_CATEGORIES, OURA_MEASURE_CLASSES, OURA_METRIC_KEYS, 'proposed'),
        # WHOOP's likewise: every row proposed.
        ('Whoop', WHOOP_METRICS, 'phrame-wearables-whoop',
         WHOOP_CATEGORIES, WHOOP_MEASURE_CLASSES, WHOOP_METRIC_KEYS, 'proposed'),
        ('HealthConnect', HEALTH_CONNECT_DERIVED_METRICS, 'phrame-wearables-health-connect',
         HEALTH_CONNECT_DERIVED_CATEGORIES, HEALTH_CONNECT_DERIVED_MEASURE_CLASSES,
         HEALTH_CONNECT_DERIVED_METRIC_KEYS, 'proposed'),
        ('HealthConnect', HEALTH_CONNECT_RMSSD_METRICS, 'phrame-wearables-health-connect',
         HEALTH_CONNECT_RMSSD_CATEGORIES, HEALTH_CONNECT_RMSSD_MEASURE_CLASSES,
         HEALTH_CONNECT_RMSSD_METRIC_KEYS, 'proposed'),
        ('HealthConnect', HEALTH_CONNECT_NIGHT_METRICS, 'phrame-wearables-health-connect',
         HEALTH_CONNECT_NIGHT_CATEGORIES, HEALTH_CONNECT_NIGHT_MEASURE_CLASSES,
         HEALTH_CONNECT_NIGHT_METRIC_KEYS, 'proposed'),
    ]


class Command(BaseCommand):
    help = 'Seed SourceCodeConceptMapping rows for Apple HealthKit, Garmin FIT, Oura Ring and WHOOP metrics.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Report what would be created without writing.',
        )
        parser.add_argument(
            '--create-only', action='store_true',
            help='Create the rows that are missing and touch nothing a person or a seed '
                 'wrote: no moved destination, no filled unit, category, measure class '
                 'or metric key. A code a device import queued before its seed row '
                 'existed, which nobody has touched, is still given the seed\'s '
                 'destination (#3373). What ensure_wearable_mappings runs at deploy (#3317).',
        )

    def _adopt_import_queued(self, source_vocab, src_code, *, target, d_vocab, omop_table, domain,
                             description, unit, described, origin_system, approve):
        """Give a code a device import queued the destination its seed row would have had (#3373).

        A sync can store a metric before the deploy step has created its seed
        row. The import then queues the code itself (``wearable_rows.queue_unmapped``:
        proposed, no destination, ``origin_system`` ``wearable-import``), and the
        row "exists" from then on, so a run that only creates missing rows left
        it without a destination for good and every reading of the metric
        unresolved. Nothing in such a row is anybody's decision, so it becomes
        the seed row here, in every mode: the seed's destination, unit,
        category, measure class and status, and its description in place of the
        import's placeholder.

        Only a row nobody has touched: still proposed, no proposer, no reviewer,
        no curator's save of any kind (``updated_by``: a re-filed table or an
        edited description is a save), no curator's note, and its destination
        either empty or already this one
        (a full seed run filled it, still proposed, before the seed listed the
        code as approved). A row a curator proposed, reviewed, annotated,
        rejected or cleared (clearing drops the import's stamp) stays as it is.

        An approved row's stored readings follow it: the approval's own re-point
        (unresolved rows to the destination, provisional ones made real), after
        commit, and first a relocation where the import filed them in the other
        table, and afterwards a derivation of each holder's record where there
        is a worker (``_derive_holders_later``). A proposed row's readings
        become provisional at the patient's next import, as for any proposal a
        seed fills (sooner where the provisional sweep runs).

        Returns how many rows were adopted (0 or 1).
        """
        queued = SourceCodeConceptMapping.objects.filter(
            organization=None, source_vocabulary_id=source_vocab, source_code=src_code,
            status='proposed', origin_system=IMPORT_ORIGIN_SYSTEM,
            proposed_by__isnull=True, reviewer__isnull=True, updated_by__isnull=True,
            curator_note_at__isnull=True)
        queued = queued.filter(
            Q(target_concept__isnull=True) | Q(target_concept=target) if approve
            else Q(target_concept__isnull=True))
        adopted = 0
        for mapping in queued.select_for_update():
            filed_in = mapping.omop_table
            mapping.status = 'approved' if approve else 'proposed'
            mapping.target_concept = target
            mapping.destination_vocabulary_id = d_vocab
            mapping.domain_id = domain
            mapping.omop_table = omop_table or filed_in
            # The import's own description is the metric key spelled out; one
            # somebody wrote instead is kept.
            placeholder = (mapping.metric_key or '').replace('_', ' ')
            if mapping.source_code_description in ('', placeholder):
                mapping.source_code_description = description
            mapping.origin_system = origin_system
            if not mapping.source_unit_evidence:
                mapping.source_unit_evidence = unit_evidence(unit)
            for field, value in described.items():
                if value and not getattr(mapping, field):
                    setattr(mapping, field, value)
            mapping.updated_at = timezone.now()
            mapping.save(update_fields=[
                'status', 'target_concept', 'destination_vocabulary_id', 'domain_id', 'omop_table',
                'source_code_description', 'origin_system', 'source_unit_evidence',
                'category', 'measure_class', 'metric_key', 'updated_at'])
            if approve:
                moved_table = (filed_in != mapping.omop_table
                               and {filed_in, mapping.omop_table} == {'measurement', 'observation'})
                if moved_table:
                    relocation_jobs.queue_relocation(mapping, filed_in, mapping.omop_table)
                repoint_jobs.queue_repoint(mapping, [0])
                self._holders.update(
                    PatientSourceCode.objects
                    .filter(source_vocabulary_id=source_vocab, source_value=src_code)
                    .values_list('person_id', flat=True)[:DERIVE_MAX_HOLDERS])
            adopted += 1
        return adopted

    def handle(self, **options):
        dry_run = options['dry_run']
        create_only = options.get('create_only', False)

        # Collect all target codes that need concept lookup.
        lookup_keys = set()
        for metrics in (APPLE_METRICS, APPLE_PHONE_METRICS, APPLE_RMSSD_METRICS, WATCH_METRICS,
                        GARMIN_METRICS, OURA_METRICS, WHOOP_METRICS, HEALTH_CONNECT_DERIVED_METRICS,
                        APPLE_NIGHT_METRICS, HEALTH_CONNECT_NIGHT_METRICS):
            for _code, _name, _unit, _domain, d_vocab, d_code, _mkey in metrics:
                lookup_keys.add((d_vocab, d_code))

        # Batch-resolve OMOP concepts from the concept table.
        concepts = {}
        vocab_codes = {}
        for vocab, code in lookup_keys:
            vocab_codes.setdefault(vocab, set()).add(code)

        for vocab, codes in vocab_codes.items():
            for c in Concept.objects.filter(
                vocabulary_id=vocab,
                concept_code__in=codes,
            ).only('concept_id', 'concept_code', 'vocabulary_id'):
                concepts[(vocab, c.concept_code)] = c

        device_sets = device_seed_sets()

        total_created = total_existed = total_unresolved = source_units_filled = adopted = 0
        described_filled = {'category': 0, 'measure_class': 0, 'metric_key': 0}

        self._holders = set()
        with transaction.atomic():
            for (source_vocab, metrics, origin_system,
                 categories, measure_classes, metric_keys, seed_status) in device_sets:
                created = existed = unresolved = 0
                for src_code, display, unit, domain, d_vocab, d_code, _mkey in metrics:
                    target = concepts.get((d_vocab, d_code))
                    # What the proposal says about the metric itself.
                    described = {'category': categories.get(src_code, ''),
                                 'measure_class': measure_classes.get(src_code, ''),
                                 'metric_key': metric_keys.get(src_code, '')}
                    desc = f'{display} ({unit})' if unit else display
                    omop_table = DOMAIN_TO_TABLE.get(domain, '')

                    if not target:
                        logger.warning(
                            'Concept not found: %s %s for %s metric %s — '
                            'skipping (run load_athena_vocabularies first)',
                            d_vocab, d_code, source_vocab, src_code,
                        )
                        unresolved += 1
                        if dry_run:
                            self.stdout.write(
                                f'  [UNMAPPED] {source_vocab}:{src_code} -> '
                                f'{d_vocab}:{d_code}'
                            )
                        continue

                    if dry_run:
                        self.stdout.write(
                            f'  [MAPPED] {source_vocab}:{src_code} -> '
                            f'{d_vocab}:{d_code}'
                        )
                        continue

                    row_status = seeded_status(source_vocab, src_code, seed_status)
                    _, was_created = SourceCodeConceptMapping.objects.get_or_create(
                        organization=None,
                        source_vocabulary_id=source_vocab,
                        source_code=src_code,
                        defaults={
                            'domain_id': domain,
                            'source_code_description': desc[:255],
                            'target_concept': target,
                            'destination_vocabulary_id': d_vocab,
                            'omop_table': omop_table,
                            'source_unit_evidence': unit_evidence(unit),
                            **described,
                            'status': row_status,
                            'origin': 'import',
                            'origin_system': origin_system,
                            'source': 'HealthKey',
                            'occurrence_count': 0,
                        },
                    )
                    if was_created:
                        created += 1
                    else:
                        existed += 1
                        adopted += self._adopt_import_queued(
                            source_vocab, src_code, target=target, d_vocab=d_vocab,
                            omop_table=omop_table, domain=domain, description=desc[:255],
                            unit=unit, described=described, origin_system=origin_system,
                            approve=row_status == 'approved')
                        if create_only:
                            continue
                        if metrics is APPLE_PHONE_APPROVED_METRICS:
                            # Seeded as a proposal by the HL7 PHR seed and never reviewed:
                            # no proposer, no reviewer, and the destination is this one.
                            SourceCodeConceptMapping.objects.filter(
                                organization=None, source_vocabulary_id=source_vocab,
                                source_code=src_code, status='proposed',
                                proposed_by__isnull=True, reviewer__isnull=True,
                            ).filter(Q(target_concept__isnull=True) | Q(target_concept=target)).update(
                                status='approved', target_concept=target,
                                destination_vocabulary_id=d_vocab, omop_table=omop_table,
                                domain_id=domain, updated_at=timezone.now())
                        old = SUPERSEDED_DESTINATIONS.get((source_vocab, src_code))
                        if old and row_status == 'approved':
                            moved = list(SourceCodeConceptMapping.objects.filter(
                                organization=None, source_vocabulary_id=source_vocab,
                                source_code=src_code, status='proposed',
                                proposed_by__isnull=True, reviewer__isnull=True, curator_note_at__isnull=True,
                                target_concept__vocabulary_id=old[0], target_concept__concept_code=old[1]))
                            SourceCodeConceptMapping.objects.filter(pk__in=[m.pk for m in moved]).filter(
                                organization=None, source_vocabulary_id=source_vocab,
                                source_code=src_code, status='proposed',
                                proposed_by__isnull=True, reviewer__isnull=True,
                                target_concept__vocabulary_id=old[0], target_concept__concept_code=old[1],
                            ).update(
                                status='approved', target_concept=target, metric_key=described['metric_key'],
                                source_code_description=desc[:255],
                                destination_vocabulary_id=d_vocab, omop_table=omop_table,
                                domain_id=domain, updated_at=timezone.now())
                            # Rows already stored at the old destination, or unresolved,
                            # follow the mapping: the approval's own re-point, after commit.
                            left = SourceCodeConceptMapping.objects.filter(
                                organization=None, source_vocabulary_id=source_vocab, source_code=src_code,
                                target_concept__vocabulary_id=old[0], target_concept__concept_code=old[1],
                            ).exclude(pk__in=[m.pk for m in moved]).count()
                            if left:
                                self.stdout.write(self.style.WARNING(
                                    f'{source_vocab}:{src_code} is still mapped to {old[0]}:{old[1]} by a '
                                    f'curator\'s decision; its 30-day field stays empty until it is '
                                    f're-pointed to {d_vocab}:{d_code}.'))
                            for mapping in moved:
                                old_concept_id = mapping.target_concept_id
                                mapping.refresh_from_db()
                                repoint_jobs.queue_repoint(mapping, [0, old_concept_id])
                        if row_status == 'approved':
                            # A code a sync or push queued before this seed ran (a
                            # webhook can arrive first): approved here only while it
                            # has no destination and nobody has touched it.
                            SourceCodeConceptMapping.objects.filter(
                                organization=None, source_vocabulary_id=source_vocab,
                                source_code=src_code, status='proposed', target_concept__isnull=True,
                                # updated_by: a curator's save, "Remove destination" included.
                                proposed_by__isnull=True, reviewer__isnull=True, updated_by__isnull=True,
                            ).update(
                                status='approved', target_concept=target,
                                destination_vocabulary_id=d_vocab, omop_table=omop_table,
                                domain_id=domain, updated_at=timezone.now())
                        if row_status == 'proposed':
                            # A code an upload queued before this seed ran has no
                            # destination and never would: fill it, still proposed,
                            # and only where nobody has chosen one.
                            queued = SourceCodeConceptMapping.objects.filter(
                                organization=None, source_vocabulary_id=source_vocab,
                                source_code=src_code, status='proposed', target_concept__isnull=True,
                                # Not a destination a curator removed (their save stamps this).
                                updated_by__isnull=True)
                            queued.update(
                                target_concept=target, destination_vocabulary_id=d_vocab,
                                omop_table=omop_table, domain_id=domain, updated_at=timezone.now())
                            queued.filter(source_code_description='').update(
                                source_code_description=desc[:255])
                        # The unit the adapter reports in, on a row seeded before
                        # units were recorded. Fills a blank and nothing else.
                        source_units_filled += SourceCodeConceptMapping.objects.filter(
                            organization=None, source_vocabulary_id=source_vocab,
                            source_code=src_code, source_unit_evidence=[],
                        ).update(source_unit_evidence=unit_evidence(unit))
                        # The metric's category, measure class and key, on a
                        # row seeded before they were recorded. The list API
                        # returns them, so updated_at is stamped for a reader
                        # following the delta.
                        for field, value in described.items():
                            if value:
                                described_filled[field] += SourceCodeConceptMapping.objects.filter(
                                    organization=None, source_vocabulary_id=source_vocab,
                                    source_code=src_code, **{field: ''},
                                ).update(**{field: value, 'updated_at': timezone.now()})

                total_created += created
                total_existed += existed
                total_unresolved += unresolved

            if self._holders and not dry_run:
                holders = sorted(self._holders)
                # Registered after the re-points' own dispatches, so queued after them.
                transaction.on_commit(lambda: _derive_holders_later(holders), robust=True)

                count = len(metrics)
                if dry_run:
                    self.stdout.write(self.style.WARNING(
                        f'DRY RUN [{source_vocab}]: {count} metrics, '
                        f'{count - unresolved} mapped, {unresolved} unmapped.'
                    ))
                else:
                    self.stdout.write(self.style.SUCCESS(
                        f'{source_vocab}: {created} created, {existed} already existed, '
                        f'{unresolved} without target concept (of {count} total).'
                    ))

        total = (len(APPLE_METRICS) + len(APPLE_PHONE_METRICS) + len(APPLE_RMSSD_METRICS)
                 + len(GARMIN_METRICS) + len(OURA_METRICS) + len(WHOOP_METRICS)
                 + len(HEALTH_CONNECT_DERIVED_METRICS) + len(APPLE_NIGHT_METRICS)
                 + len(HEALTH_CONNECT_NIGHT_METRICS) + len(WATCH_METRICS))
        if dry_run:
            self.stdout.write(self.style.WARNING(
                f'\nDRY RUN total: {total} metrics, '
                f'{total - total_unresolved} mapped, {total_unresolved} unmapped.'
            ))
        else:
            self.stdout.write(self.style.SUCCESS(
                f'\nDone: {total_created} created, {total_existed} already existed, '
                f'{total_unresolved} without target concept (of {total} total).'
            ))
            if adopted:
                self.stdout.write(
                    f'Given the seed\'s destination: {adopted} codes an import had queued.')
            if source_units_filled:
                self.stdout.write(
                    f'Source units filled on {source_units_filled} existing rows.')
            if described_filled['category']:
                self.stdout.write(
                    f"Categories filled on {described_filled['category']} existing rows.")
            if described_filled['measure_class']:
                self.stdout.write(
                    f"Measure classes filled on {described_filled['measure_class']} existing rows.")
            if described_filled['metric_key']:
                self.stdout.write(
                    f"Metric keys filled on {described_filled['metric_key']} existing rows.")
