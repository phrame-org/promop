"""Each 30-day wearable metric can be traced to its rows and charted (#2887).

``GET /api/v1/patient-records/<id>/wearable-metric/?field=`` returns the daily
values behind one 30-day aggregate and, for the administrators who see the OMOP
tab, the concept groups holding the rows.
"""
from datetime import date, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from omop_core.models import PatientRecord
from omop_core.services import wearable_metric_series as series
from omop_core.services.mappings import WEARABLE_CONCEPT_CODE, WEARABLE_FIELD_CODES, WEARABLE_METRIC_FIELDS
from tests.factories import ConceptFactory, DomainFactory, VocabularyFactory
from tests.test_omop_rows_by_concept import (  # noqa: F401  (world is a fixture)
    HOSPITAL_TYPE_ID, client_as, measurement, observation, world,
)

pytestmark = pytest.mark.django_db

DAY = date(2026, 11, 20)


def url(w, field):
    return f"/api/v1/patient-records/{w['person'].person_id}/wearable-metric/?field={field}"


def get(w, who, field):
    return client_as(w[who]).get(url(w, field))


def anchor(w, day=DAY):
    from django.utils import timezone
    PatientRecord.objects.filter(person=w['person']).update(
        wearable_last_sync_at=timezone.make_aware(
            timezone.datetime.combine(day, timezone.datetime.min.time())))


def test_every_30_day_field_has_a_metric():
    """A field the Wearables tab shows is a field the series can read."""
    declared = {name for entries in WEARABLE_METRIC_FIELDS.values() for name, _ in entries}
    assert set(series.FIELD_METRICS) == declared
    assert all(metric in WEARABLE_FIELD_CODES for metric, _ in series.FIELD_METRICS.values())


def test_steps_are_a_days_total_with_the_window_marked(world):
    w = world
    for offset, values in ((0, (3000, 2500)), (1, (4000,)), (45, (9000,))):
        for value in values:
            observation(w, w['steps'].concept_id, DAY - timedelta(days=offset), value=value,
                        type_id=HOSPITAL_TYPE_ID)
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    assert body['statistic'] == 'sum'
    assert body['window'] == {'start': '2026-10-22', 'end': '2026-11-20'}
    days = {d['date']: d for d in body['days']}
    assert days['2026-11-20']['value'] == 5500 and days['2026-11-20']['rows'] == 2
    assert days['2026-11-19']['value'] == 4000
    assert days['2026-11-20']['in_window'] and days['2026-11-19']['in_window']
    assert days['2026-10-06']['in_window'] is False
    # oldest first, so the chart reads left to right
    assert [d['date'] for d in body['days']] == sorted(days)


def test_a_days_value_is_a_mean_for_a_rate_and_a_minimum_for_min_spo2(world):
    w = world
    rest = w['rest_hr']
    spo2 = ConceptFactory(concept_name='SpO2', concept_code=WEARABLE_CONCEPT_CODE['spo2'],
                          vocabulary=VocabularyFactory(vocabulary_id='LOINC'),
                          domain=DomainFactory(domain_id='Measurement'))
    for value in (60, 70):
        measurement(w, rest.concept_id, DAY, value=value)
    for value in (96, 91, 94):
        measurement(w, spo2.concept_id, DAY, value=value)
    anchor(w)
    assert get(w, 'staff', 'resting_heart_rate_avg_30d').json()['days'][0]['value'] == 65
    mean = get(w, 'staff', 'oxygen_saturation_avg_30d').json()
    low = get(w, 'staff', 'oxygen_saturation_min_30d').json()
    assert mean['statistic'] == 'mean' and mean['days'][0]['value'] == 93.67
    assert low['statistic'] == 'min' and low['days'][0]['value'] == 91


def test_the_derivations_own_exclusions_apply(world):
    """Out-of-bounds readings, entered-in-error rows and other concepts are not behind the metric."""
    w = world
    measurement(w, w['rest_hr'].concept_id, DAY, value=62)
    measurement(w, w['rest_hr'].concept_id, DAY, value=900)                 # outside 20..300
    measurement(w, w['rest_hr'].concept_id, DAY, value=70, erroneous=True)  # entered in error
    measurement(w, w['glucose'].concept_id, DAY, value=100)                 # another concept
    anchor(w)
    day, = get(w, 'staff', 'resting_heart_rate_avg_30d').json()['days']
    assert (day['value'], day['rows']) == (62, 1)


def test_a_day_takes_its_value_from_accepted_rows_and_provisional_ones_stand_alone(world):
    """The plotted days reproduce the stored aggregate, which reads accepted rows only."""
    w = world
    rest = w['rest_hr'].concept_id
    measurement(w, rest, DAY, value=60)                                         # accepted only
    measurement(w, rest, DAY - timedelta(days=1), value=61, confidence=55)      # provisional only
    measurement(w, rest, DAY - timedelta(days=2), value=62, confidence=55)      # both: accepted wins
    measurement(w, rest, DAY - timedelta(days=2), value=64)
    anchor(w)
    days = {d['date']: d for d in get(w, 'staff', 'resting_heart_rate_avg_30d').json()['days']}
    assert (days['2026-11-20']['status'], days['2026-11-20']['value']) == ('accepted', 60)
    assert (days['2026-11-19']['status'], days['2026-11-19']['value']) == ('provisional', 61)
    both = days['2026-11-18']
    assert (both['status'], both['value'], both['rows']) == ('accepted', 64, 1)
    assert both['provisional_rows_excluded'] == 1 and days['2026-11-20']['provisional_rows_excluded'] == 0


def test_a_total_does_not_add_a_provisional_reading_to_an_accepted_one(world):
    w = world
    observation(w, w['steps'].concept_id, DAY, value=5000)
    observation(w, w['steps'].concept_id, DAY, value=3000, confidence=55)
    anchor(w)
    day, = get(w, 'staff', 'median_daily_steps_30d').json()['days']
    assert day['value'] == 5000


def test_rows_in_both_tables_are_one_days_value(world):
    """A metric's rows may sit in measurements and in observations; the day is one."""
    w = world
    measurement(w, w['steps'].concept_id, DAY, value=1000, source='steps')
    observation(w, w['steps'].concept_id, DAY, value=2500)
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    day, = body['days']
    assert (day['value'], day['rows']) == (3500, 2)
    assert {g['table'] for g in body['groups']} == {'measurements', 'observations'}


def test_the_series_keeps_the_newest_365_days(world):
    w = world
    for offset in range(370):
        measurement(w, w['rest_hr'].concept_id, DAY - timedelta(days=offset), value=60)
    anchor(w)
    body = get(w, 'staff', 'resting_heart_rate_avg_30d').json()
    assert body['truncated'] is True and len(body['days']) == 365
    assert body['days'][-1]['date'] == DAY.isoformat()


def test_a_devices_unresolved_rows_and_a_hospitals_of_one_spelling_are_two_groups(world):
    """As the OMOP tab lists them, so the link opens the group it names."""
    from omop_core.models import PatientSourceCode
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    w = world
    code = WEARABLE_CONCEPT_CODE['resting_hr']
    PatientSourceCode.objects.create(person=w['person'], source_vocabulary_id='Garmin',
                                     omop_table='measurement', source_value=code)
    measurement(w, 0, DAY, value=61, source=code, type_id=WEARABLE_TYPE_CONCEPT_ID)
    measurement(w, 0, DAY - timedelta(days=1), value=62, source=code)   # a hospital's
    anchor(w)
    groups = get(w, 'org_admin', 'resting_heart_rate_avg_30d').json()['groups']
    unresolved = sorted((g['wearable'], g['rows']) for g in groups if g['concept_id'] == 0)
    assert unresolved == [(False, 1), (True, 1)]


def test_a_row_whose_concept_is_unrelated_is_found_by_its_wearable_source_value(world):
    """The derivation falls back to the source value when the concept is not a wearable code."""
    w = world
    measurement(w, w['glucose'].concept_id, DAY, value=66, source=WEARABLE_CONCEPT_CODE['resting_hr'])
    anchor(w)
    day, = get(w, 'staff', 'resting_heart_rate_avg_30d').json()['days']
    assert day['value'] == 66


def test_groups_name_where_the_rows_are_for_an_administrator_only(world):
    w = world
    observation(w, w['steps'].concept_id, DAY, value=100)
    observation(w, w['steps'].concept_id, DAY - timedelta(days=1), value=200)
    anchor(w)
    groups = get(w, 'org_admin', 'median_daily_steps_30d').json()['groups']
    assert len(groups) == 1
    assert groups[0]['table'] == 'observations'
    assert groups[0]['concept_id'] == w['steps'].concept_id
    assert groups[0]['rows'] == 2 and groups[0]['concept_name'] == 'Steps'
    assert groups[0]['source_value'] is None
    # The patient reads their own chart and is shown no row-level link.
    own = get(w, 'patient', 'median_daily_steps_30d')
    assert own.status_code == 200
    assert own.json()['groups'] is None and len(own.json()['days']) == 2


def test_no_rows_is_an_empty_series_not_an_error(world):
    body = get(world, 'staff', 'median_daily_steps_30d').json()
    assert body['days'] == [] and body['window'] is None and body['groups'] == []


def test_without_a_stored_sync_the_window_ends_on_the_newest_day(world):
    w = world
    measurement(w, w['rest_hr'].concept_id, DAY, value=60)
    body = get(w, 'staff', 'resting_heart_rate_avg_30d').json()
    assert body['window']['end'] == DAY.isoformat()


def test_who_may_read_it(world):
    w = world
    field = 'median_daily_steps_30d'
    assert get(w, 'doctor', field).status_code == 200
    assert get(w, 'outsider', field).status_code == 404
    assert get(w, 'analyst', field).status_code == 404   # an analyst reads no patient
    from rest_framework.test import APIClient
    assert APIClient().get(url(w, field)).status_code in (401, 403)


def test_a_field_that_is_not_a_30_day_metric_is_refused(world):
    assert get(world, 'staff', 'date_of_birth').status_code == 400
    assert get(world, 'staff', '').status_code == 400


def test_the_query_count_does_not_grow_with_the_rows(world):
    w = world

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert get(w, 'staff', 'resting_heart_rate_avg_30d').status_code == 200
        return len(queries)

    measurement(w, w['rest_hr'].concept_id, DAY, value=60)
    few = count()
    for offset in range(1, 25):
        measurement(w, w['rest_hr'].concept_id, DAY - timedelta(days=offset), value=60 + offset)
    assert count() == few


def test_days_the_aggregate_does_not_count_are_said(world):
    """The derivation reads only the last 90 days while any wearable reading is that recent."""
    from django.utils import timezone
    w = world
    today = timezone.now().date()
    rest = w['rest_hr'].concept_id
    measurement(w, rest, today, value=60)                         # recent: counted
    measurement(w, rest, today - timedelta(days=20), value=61)    # inside the 90 days: counted
    measurement(w, rest, today - timedelta(days=100), value=62)   # older than the cutoff: not read
    anchor(w, today)
    body = get(w, 'staff', 'resting_heart_rate_avg_30d').json()
    counted = {d['date']: d['counted'] for d in body['days']}
    assert counted[today.isoformat()] and counted[(today - timedelta(days=20)).isoformat()]
    assert counted[(today - timedelta(days=100)).isoformat()] is False
    assert body['recency_cutoff'] == (today - timedelta(days=90)).isoformat()


def test_with_nothing_recent_the_derivation_reads_every_day(world):
    w = world
    from django.utils import timezone
    old = timezone.now().date() - timedelta(days=200)
    measurement(w, w['rest_hr'].concept_id, old, value=60)
    anchor(w, old)
    body = get(w, 'staff', 'resting_heart_rate_avg_30d').json()
    assert body['recency_cutoff'] is None
    assert [d['counted'] for d in body['days']] == [True]


def test_a_provisional_only_day_is_not_counted_while_accepted_readings_are(world):
    w = world
    rest = w['rest_hr'].concept_id
    measurement(w, rest, DAY, value=60)
    measurement(w, rest, DAY - timedelta(days=1), value=61, confidence=55)
    anchor(w)
    counted = {d['date']: d['counted']
               for d in get(w, 'staff', 'resting_heart_rate_avg_30d').json()['days']}
    assert counted == {'2026-11-20': True, '2026-11-19': False}


def test_with_no_accepted_reading_the_provisional_days_are_the_value(world):
    w = world
    measurement(w, w['rest_hr'].concept_id, DAY, value=61, confidence=55)
    anchor(w)
    day, = get(w, 'staff', 'resting_heart_rate_avg_30d').json()['days']
    assert day['status'] == 'provisional' and day['counted'] is True


# ── Two devices, one concept: each device's own series and value ─────────────────────

def hold(w, vocabulary, code, table='observation'):
    from omop_core.models import PatientSourceCode
    PatientSourceCode.objects.create(
        person=w['person'], source_vocabulary_id=vocabulary, source_value=code, omop_table=table)


def device_obs(w, concept, day, *, value, source):
    """An importer's row, as a device sync writes it (the wearable type concept)."""
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    return observation(w, concept, day, value=value, source=source, type_id=WEARABLE_TYPE_CONCEPT_ID)


def test_two_devices_at_one_concept_are_two_series_with_their_own_values(world):
    w = world
    hold(w, 'Garmin', 'steps')
    hold(w, 'Oura', 'oura_steps')
    for offset, (garmin, oura) in enumerate(((8000, 7000), (9000, 7600))):
        day = DAY - timedelta(days=offset)
        device_obs(w, w['steps'].concept_id, day, value=garmin, source='steps')
        device_obs(w, w['steps'].concept_id, day, value=oura, source='oura_steps')
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()

    assert [s['source'] for s in body['sources']] == ['Garmin', 'Oura']
    by = {s['source']: s for s in body['sources']}
    assert by['Garmin']['label'] == 'Garmin' and by['Oura']['label'] == 'Oura Ring'
    assert [d['value'] for d in by['Garmin']['days']] == [9000, 8000]
    assert [d['value'] for d in by['Oura']['days']] == [7600, 7000]
    # the stored field's own aggregate (a median) over each device's counted days
    assert by['Garmin']['value'] == 8500 and by['Oura']['value'] == 7300
    # the combined series is one device's day, never both added (#3023): the larger stands
    assert [d['value'] for d in body['days']] == [9000, 8000]


def test_the_stored_steps_do_not_add_two_devices(world):
    """The derivation counts a day once however many devices reported it (#3023)."""
    from omop_core.services.patient_record_service import refresh_patient_record
    w = world
    hold(w, 'Garmin', 'steps')
    hold(w, 'Oura', 'oura_steps')
    device_obs(w, w['steps'].concept_id, DAY, value=8000, source='steps')
    device_obs(w, w['steps'].concept_id, DAY, value=7000, source='oura_steps')
    refresh_patient_record(w['person'])
    record = PatientRecord.objects.get(person=w['person'])
    assert record.median_daily_steps_30d == 8000


def test_one_device_is_named_as_the_source(world):
    w = world
    hold(w, 'Garmin', 'steps')
    device_obs(w, w['steps'].concept_id, DAY, value=8000, source='steps')
    anchor(w)
    listed = get(w, 'staff', 'median_daily_steps_30d').json()['sources']
    assert [(s['source'], s['label'], s['value']) for s in listed] == [('Garmin', 'Garmin', 8000)]


def test_rows_no_device_holds_are_not_a_source_on_their_own(world):
    w = world
    observation(w, w['steps'].concept_id, DAY, value=100, source='hospital-steps')
    anchor(w)
    assert get(w, 'staff', 'median_daily_steps_30d').json()['sources'] == []


def test_a_row_no_device_holds_is_another_source(world):
    w = world
    hold(w, 'Garmin', 'steps')
    device_obs(w, w['steps'].concept_id, DAY, value=8000, source='steps')
    observation(w, w['steps'].concept_id, DAY, value=100, source='hospital-steps')
    anchor(w)
    listed = get(w, 'staff', 'median_daily_steps_30d').json()['sources']
    assert [(s['source'], s['label']) for s in listed] == [
        ('Garmin', 'Garmin'), ('other', 'Other sources')]


def test_a_hospital_row_spelled_like_a_device_code_is_not_the_devices(world):
    """Only an importer's row (the wearable type concept) can be a device's."""
    w = world
    hold(w, 'Garmin', 'steps')
    device_obs(w, w['steps'].concept_id, DAY, value=8000, source='steps')
    observation(w, w['steps'].concept_id, DAY, value=100, source='steps', type_id=HOSPITAL_TYPE_ID)
    anchor(w)
    by = {s['source']: s for s in get(w, 'staff', 'median_daily_steps_30d').json()['sources']}
    assert by['Garmin']['days'][0]['value'] == 8000
    assert by['other']['days'][0]['value'] == 100


def test_the_query_count_does_not_grow_with_the_devices_rows(world):
    w = world
    hold(w, 'Garmin', 'steps')
    hold(w, 'Oura', 'oura_steps')

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert get(w, 'staff', 'median_daily_steps_30d').status_code == 200
        return len(queries)

    device_obs(w, w['steps'].concept_id, DAY, value=8000, source='steps')
    device_obs(w, w['steps'].concept_id, DAY, value=7000, source='oura_steps')
    few = count()
    for offset in range(1, 20):
        day = DAY - timedelta(days=offset)
        device_obs(w, w['steps'].concept_id, day, value=8000, source='steps')
        device_obs(w, w['steps'].concept_id, day, value=7000, source='oura_steps')
    assert count() == few


# ── Total energy: the days the derivation adds up from active + basal (#3363) ─────────

FIELD = 'total_energy_per_day_30d'


def energy(w):
    """The three energy concepts, and a writer of a device's row at one of them."""
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    loinc = VocabularyFactory(vocabulary_id='LOINC')
    local = VocabularyFactory(vocabulary_id='phrame-wearable')
    domain = DomainFactory(domain_id='Measurement')
    concepts = {
        metric: ConceptFactory(concept_name=metric, concept_code=WEARABLE_FIELD_CODES[metric],
                               vocabulary=local if metric == 'basal_energy' else loinc, domain=domain)
        for metric in ('active_energy', 'basal_energy', 'total_energy')}

    def row(metric, day, value, source, type_id=WEARABLE_TYPE_CONCEPT_ID, **more):
        return measurement(w, concepts[metric].concept_id, day, value=value, source=source,
                           type_id=type_id, unit='kcal', **more)
    return row


def stored_total(w):
    from omop_core.services.patient_record_service import refresh_patient_record
    refresh_patient_record(w['person'])
    return float(PatientRecord.objects.get(person=w['person']).total_energy_per_day_30d)


def counted_mean(days):
    values = [d['value'] for d in days if d['counted']]
    return round(sum(values) / len(values))


def close(row, code, day=DAY, **more):
    """A later reading from the device that files *code*, so *day* is no longer its
    newest day: a device's newest day is still in progress and is not derived (#3365)."""
    return row('active_energy', day + timedelta(days=1), 1, code, **more)


def test_total_energy_days_are_active_plus_basal_where_no_total_is_reported(world):
    """A patient whose devices report no total still has the days behind the number."""
    w = world
    row = energy(w)
    hold(w, 'Apple', 'hk_active', table='measurement')
    hold(w, 'Apple', 'hk_basal', table='measurement')
    for offset, (active, basal) in enumerate(((500, 1700), (700, 1700))):
        day = DAY - timedelta(days=offset)
        row('active_energy', day, active, 'hk_active')
        row('basal_energy', day, basal, 'hk_basal')
    row('active_energy', DAY - timedelta(days=2), 600, 'hk_active')   # no basal: not a day
    close(row, 'hk_active')
    stored = stored_total(w)
    body = get(w, 'staff', FIELD).json()

    assert [(d['date'], d['value'], d['status'], d['rows']) for d in body['days']] == [
        ('2026-11-19', 2400, 'accepted', 2), ('2026-11-20', 2200, 'accepted', 2)]
    # the days are Apple's own sums, so the line is Apple's (#3373)
    assert [(s['source'], s['label'], s['value'], s['derived_days']) for s in body['sources']] == [
        ('Apple', 'Apple Health (active + basal)', 2300, 2)]
    assert 'active plus basal' in body['aggregate']
    # the plotted days reproduce the stored aggregate
    assert counted_mean(body['days']) == stored == 2300


def test_a_reported_total_stands_and_the_other_days_are_derived(world):
    w = world
    row = energy(w)
    for code in ('oura_active_energy', 'oura_basal_energy', 'oura_total_energy'):
        hold(w, 'Oura', code, table='measurement')
    for offset in (0, 1):
        day = DAY - timedelta(days=offset)
        row('active_energy', day, 500, 'oura_active_energy')
        row('basal_energy', day, 1700, 'oura_basal_energy')
    row('total_energy', DAY, 2500, 'oura_total_energy')
    stored = stored_total(w)
    body = get(w, 'staff', FIELD).json()

    assert [(d['date'], d['value']) for d in body['days']] == [('2026-11-19', 2200), ('2026-11-20', 2500)]
    # one line: Oura's reported total, and its own active + basal for the day it sent none
    oura, = body['sources']
    assert (oura['source'], oura['label'], oura['derived_days']) == ('Oura', 'Oura Ring', 1)
    assert [(d['value'], d['derived']) for d in oura['days']] == [(2200, True), (2500, False)]
    assert counted_mean(body['days']) == stored == 2350


def test_each_device_has_its_own_total_energy_line(world):
    """Garmin reports active and basal energy and no total; Oura and WHOOP report one.
    Each is a line of the chart, Garmin's made of its own sums (#3373)."""
    w = world
    row = energy(w)
    devices(w, Garmin=GARMIN, Oura=('oura_total_energy', 'oura_active_energy', 'oura_basal_energy'),
            Whoop=('whoop_total_energy',))
    for offset in (1, 2):
        day = DAY - timedelta(days=offset)
        pair(row, day, 400, 1800, GARMIN)
        pair(row, day, 500, 1700, ('oura_active_energy', 'oura_basal_energy'))
        row('total_energy', day, 2600, 'oura_total_energy')
        row('total_energy', day, 2900, 'whoop_total_energy')
    close(row, GARMIN[0], day=DAY - timedelta(days=1))
    close(row, 'oura_active_energy', day=DAY - timedelta(days=1))
    stored = stored_total(w)
    body = get(w, 'staff', FIELD).json()

    assert [(s['source'], s['label'], s['value'], s['derived_days']) for s in body['sources']] == [
        ('Garmin', 'Garmin (active + basal)', 2200, 2),
        ('Oura', 'Oura Ring', 2600, 0),          # its reported total, not its 2200 of halves
        ('Whoop', 'WHOOP', 2900, 0)]
    # the stored value is one device's day, Oura's ahead of the others
    assert [d['value'] for d in body['days']] == [2600, 2600]
    assert counted_mean(body['days']) == stored == 2600
    # the rows behind Garmin's line are listed, though no merged day is derived
    codes = {group['concept_code'] for group in body['groups']}
    assert {WEARABLE_FIELD_CODES['active_energy'], WEARABLE_FIELD_CODES['basal_energy']} <= codes


def test_a_devices_derived_days_are_provisional_where_its_halves_are(world):
    w = world
    row = energy(w)
    devices(w, Oura=('oura_active_energy', 'oura_basal_energy'))
    pair(row, DAY, 500, 1700, ('oura_active_energy', 'oura_basal_energy'), confidence=70)
    close(row, 'oura_active_energy', confidence=70)
    oura, = get(w, 'staff', FIELD).json()['sources']
    assert (oura['label'], oura['derived_days']) == ('Oura Ring (active + basal)', 1)
    assert [(d['value'], d['status'], d['derived']) for d in oura['days']] == [(2200, 'provisional', True)]


def test_sums_of_rows_no_device_holds_are_the_active_plus_basal_line(world):
    w = world
    row = energy(w)
    hold(w, 'Oura', 'oura_total_energy', table='measurement')
    row('total_energy', DAY, 2500, 'oura_total_energy')
    pair(row, DAY - timedelta(days=1), 500, 1700, ('hk_active', 'hk_basal'))   # no inventory names them
    close(row, 'hk_active', day=DAY - timedelta(days=1))
    listed = get(w, 'staff', FIELD).json()['sources']
    assert [(s['source'], s['label'], s['derived_days']) for s in listed] == [
        ('Oura', 'Oura Ring', 0), ('derived', 'Active + basal', 1)]


# The codes a device files its two halves of a day's energy under.
APPLE = ('HKQuantityTypeIdentifierActiveEnergyBurned', 'HKQuantityTypeIdentifierBasalEnergyBurned')
GARMIN = ('active_energy', 'basal_energy')
OURA = ('oura_active_energy', 'oura_basal_energy')


def devices(w, **held):
    for vocabulary, codes in held.items():
        for code in codes:
            hold(w, vocabulary, code, table='measurement')


def pair(row, day, active, basal, codes, **more):
    row('active_energy', day, active, codes[0], **more)
    row('basal_energy', day, basal, codes[1], **more)


def test_a_derived_day_is_one_devices_own_active_plus_basal(world):
    """Never one device's active energy on another's basal: a total nobody measured (#3365)."""
    w = world
    row = energy(w)
    devices(w, Oura=OURA, Garmin=GARMIN)
    pair(row, DAY, 900, 1500, OURA)
    pair(row, DAY, 400, 1800, GARMIN)
    close(row, OURA[0])
    close(row, GARMIN[0])
    stored = stored_total(w)
    day, = get(w, 'staff', FIELD).json()['days']
    assert day['value'] == stored == 2400          # Oura's 900 + 1500, not 900 + 1800
    assert day['rows'] == 2


def test_the_preferred_device_stands_whichever_sum_is_larger(world):
    w = world
    row = energy(w)
    devices(w, Oura=OURA, Garmin=GARMIN)
    pair(row, DAY, 700, 1700, OURA)
    pair(row, DAY, 400, 1800, GARMIN)
    before = DAY - timedelta(days=1)
    pair(row, before, 300, 1700, OURA)
    pair(row, before, 800, 1800, GARMIN)
    close(row, OURA[0])
    close(row, GARMIN[0])
    stored = stored_total(w)
    body = get(w, 'staff', FIELD).json()
    assert [d['value'] for d in body['days']] == [2000, 2400]        # Oura's both days
    assert counted_mean(body['days']) == stored == 2200


def test_two_devices_with_one_half_each_are_not_a_day(world):
    from omop_core.services.patient_record_service import refresh_patient_record
    w = world
    row = energy(w)
    devices(w, Apple=APPLE, Garmin=GARMIN)
    row('active_energy', DAY, 900, APPLE[0])
    row('basal_energy', DAY, 1800, GARMIN[1])
    close(row, APPLE[0])
    close(row, GARMIN[0])
    refresh_patient_record(w['person'])
    assert PatientRecord.objects.get(person=w['person']).total_energy_per_day_30d is None
    assert get(w, 'staff', FIELD).json()['days'] == []


def test_a_device_with_one_half_does_not_borrow_the_others(world):
    """A phone that sends active energy alone has no day; the watch beside it has its own."""
    w = world
    row = energy(w)
    devices(w, Apple=APPLE, Garmin=GARMIN)
    row('active_energy', DAY, 2500, APPLE[0])
    pair(row, DAY, 400, 1800, GARMIN)
    close(row, APPLE[0])
    close(row, GARMIN[0])
    stored = stored_total(w)
    day, = get(w, 'staff', FIELD).json()['days']
    assert day['value'] == stored == 2200


@pytest.mark.parametrize('codes', [
    ('93819-1', 'HK-WEAR-BASAL-ENERGY'),      # rows from before #2835: the concept's code of the time
    ('energy', 'basal_energy'),               # another producer's codes, one spelled like Garmin's
])
def test_rows_no_device_holds_are_one_devices_halves(world, codes):
    """A device is named by the patient's inventory, never by how a code is spelled (#3365)."""
    w = world
    row = energy(w)
    pair(row, DAY, 500, 1700, codes)
    close(row, codes[0])
    stored = stored_total(w)
    day, = get(w, 'staff', FIELD).json()['days']
    assert day['value'] == stored == 2200


def test_a_hospital_row_spelled_like_a_devices_code_is_not_its_half(world):
    """Only an importer's row is a device's, here as in the chart's own split."""
    from omop_core.services.patient_record_service import refresh_patient_record
    w = world
    row = energy(w)
    devices(w, Garmin=GARMIN)
    row('active_energy', DAY, 400, GARMIN[0], type_id=HOSPITAL_TYPE_ID)
    row('basal_energy', DAY, 1800, GARMIN[1])
    close(row, GARMIN[0])
    close(row, GARMIN[0], type_id=HOSPITAL_TYPE_ID)
    refresh_patient_record(w['person'])
    assert PatientRecord.objects.get(person=w['person']).total_energy_per_day_30d is None
    assert get(w, 'staff', FIELD).json()['days'] == []


def test_a_devices_newest_day_is_not_a_derived_day(world):
    """Synced part way through, a day's energy so far is not the day's (#3365)."""
    w = world
    row = energy(w)
    devices(w, Apple=APPLE)
    pair(row, DAY, 100, 600, APPLE)
    pair(row, DAY - timedelta(days=1), 600, 1700, APPLE)
    pair(row, DAY - timedelta(days=2), 500, 1700, APPLE)
    stored = stored_total(w)
    body = get(w, 'staff', FIELD).json()
    assert [(d['date'], d['value']) for d in body['days']] == [('2026-11-18', 2200), ('2026-11-19', 2300)]
    assert counted_mean(body['days']) == stored == 2250


@pytest.mark.parametrize('half', [0, 1])
def test_a_day_is_whole_once_its_device_has_sent_a_later_one(world, half):
    """Either half of a later day closes it: the later day itself needs both to be one."""
    w = world
    row = energy(w)
    devices(w, Apple=APPLE)
    pair(row, DAY, 600, 1700, APPLE)
    row(('active_energy', 'basal_energy')[half], DAY + timedelta(days=1), 700, APPLE[half])
    stored = stored_total(w)
    day, = get(w, 'staff', FIELD).json()['days']
    assert (day['date'], day['value']) == ('2026-11-20', 2300) and stored == 2300


def test_another_devices_later_day_does_not_close_a_devices_newest(world):
    """A watch that stopped part way through a day has not finished it because a phone carried on."""
    w = world
    row = energy(w)
    devices(w, Apple=APPLE, Garmin=GARMIN)
    pair(row, DAY - timedelta(days=1), 400, 1800, GARMIN)
    pair(row, DAY, 50, 900, GARMIN)
    for offset in (1, 2):
        row('active_energy', DAY + timedelta(days=offset), 300, APPLE[0])
    stored = stored_total(w)
    day, = get(w, 'staff', FIELD).json()['days']
    assert (day['date'], day['value']) == ('2026-11-19', 2200) and stored == 2200


def test_proposed_halves_have_their_own_newest_day(world):
    w = world
    row = energy(w)
    devices(w, Apple=APPLE)
    pair(row, DAY - timedelta(days=5), 500, 1700, APPLE)
    pair(row, DAY - timedelta(days=4), 700, 1700, APPLE)
    close(row, APPLE[0], day=DAY - timedelta(days=4))
    pair(row, DAY, 100, 600, APPLE, confidence=70)
    stored = stored_total(w)
    body = get(w, 'staff', FIELD).json()
    assert [(d['value'], d['status']) for d in body['days']] == [(2200, 'accepted'), (2400, 'accepted')]
    assert counted_mean(body['days']) == stored == 2300


def test_a_proposed_total_does_not_hide_the_day_accepted_rows_add_up_to(world):
    """The stored aggregate reads accepted rows alone, so a proposed total is beside the day, not it."""
    w = world
    row = energy(w)
    row('active_energy', DAY, 500, 'hk_active')
    row('basal_energy', DAY, 1700, 'hk_basal')
    close(row, 'hk_active')
    row('total_energy', DAY, 2600, 'oura_total_energy', confidence=70)
    day, = get(w, 'staff', FIELD).json()['days']
    assert (day['value'], day['status'], day['provisional_rows_excluded']) == (2200, 'accepted', 1)


def test_proposed_active_and_basal_alone_are_a_provisional_day(world):
    w = world
    row = energy(w)
    row('active_energy', DAY, 500, 'hk_active', confidence=70)
    row('basal_energy', DAY, 1700, 'hk_basal', confidence=70)
    close(row, 'hk_active', confidence=70)
    day, = get(w, 'staff', FIELD).json()['days']
    assert (day['value'], day['status']) == (2200, 'provisional')


def test_an_accepted_and_a_proposed_half_are_not_added_together(world):
    w = world
    row = energy(w)
    row('active_energy', DAY, 500, 'hk_active')
    row('basal_energy', DAY, 1700, 'hk_basal', confidence=70)
    close(row, 'hk_active')
    close(row, 'hk_active', confidence=70)
    assert get(w, 'staff', FIELD).json()['days'] == []


def test_a_derived_days_rows_are_the_active_and_basal_ones(world):
    w = world
    row = energy(w)
    active = row('active_energy', DAY, 500, 'hk_active')
    basal = row('basal_energy', DAY, 1700, 'hk_basal')
    close(row, 'hk_active')
    groups = get(w, 'staff', FIELD).json()['groups']
    assert {(g['concept_id'], g['rows']) for g in groups} == {
        (active.measurement_concept_id, 2), (basal.measurement_concept_id, 1)}
    assert get(w, 'staff', 'active_energy_per_day_30d').json()['sources'] == []


def test_with_a_total_reported_every_day_the_rows_are_the_totals_alone(world):
    w = world
    row = energy(w)
    row('active_energy', DAY, 500, 'oura_active_energy')
    row('basal_energy', DAY, 1700, 'oura_basal_energy')
    total = row('total_energy', DAY, 2500, 'oura_total_energy')
    body = get(w, 'staff', FIELD).json()
    assert [g['concept_id'] for g in body['groups']] == [total.measurement_concept_id]
    assert body['sources'] == []          # no inventory names the row's device, and no day is derived


def test_a_day_with_no_active_energy_burned_is_still_a_day(world):
    """A device's 0 is a reading: the stored total counts the day as its basal energy."""
    w = world
    row = energy(w)
    hold(w, 'Apple', 'hk_active', table='measurement')
    hold(w, 'Apple', 'hk_basal', table='measurement')
    row('active_energy', DAY, 0, 'hk_active')
    row('basal_energy', DAY, 1700, 'hk_basal')
    close(row, 'hk_active')
    stored = stored_total(w)
    day, = get(w, 'staff', FIELD).json()['days']
    assert day['value'] == stored == 1700
    zero = get(w, 'staff', 'active_energy_per_day_30d').json()['days'][0]
    assert (zero['date'], zero['value'], zero['rows']) == (DAY.isoformat(), 0, 1)


def test_proposed_halves_beside_an_accepted_total_are_not_a_day_of_their_own(world):
    w = world
    row = energy(w)
    row('total_energy', DAY, 2500, 'oura_total_energy')
    row('active_energy', DAY, 500, 'hk_active', confidence=70)
    row('basal_energy', DAY, 1700, 'hk_basal', confidence=70)
    close(row, 'hk_active', confidence=70)
    body = get(w, 'staff', FIELD).json()
    day, = body['days']
    assert (day['value'], day['status'], day['provisional_rows_excluded']) == (2500, 'accepted', 0)


def test_derived_days_are_listed_after_the_devices_and_before_other_rows(world):
    w = world
    row = energy(w)
    hold(w, 'Oura', 'oura_total_energy', table='measurement')
    row('total_energy', DAY, 2500, 'oura_total_energy')
    measurement(w, row('total_energy', DAY - timedelta(days=1), 2400, 'hospital').measurement_concept_id,
                DAY - timedelta(days=2), value=2300, source='hospital-total')
    row('active_energy', DAY - timedelta(days=3), 500, 'hk_active')
    row('basal_energy', DAY - timedelta(days=3), 1700, 'hk_basal')
    close(row, 'hk_active', day=DAY - timedelta(days=3))
    listed = get(w, 'staff', FIELD).json()['sources']
    assert [s['source'] for s in listed] == ['Oura', 'derived', 'other']


def test_the_total_energy_query_count_does_not_grow_with_the_rows(world):
    w = world
    row = energy(w)
    hold(w, 'Apple', 'hk_active', table='measurement')
    hold(w, 'Apple', 'hk_basal', table='measurement')

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert get(w, 'staff', FIELD).status_code == 200
        return len(queries)

    row('active_energy', DAY, 500, 'hk_active')
    row('basal_energy', DAY, 1700, 'hk_basal')
    close(row, 'hk_active')
    few = count()
    for offset in range(1, 20):
        row('active_energy', DAY - timedelta(days=offset), 500, 'hk_active')
        row('basal_energy', DAY - timedelta(days=offset), 1700, 'hk_basal')
    assert count() == few
    # Three metrics are read where another field reads one: two tables, accepted
    # and provisional, for the days (8 more) and two tables for the groups (4 more).
    with CaptureQueriesContext(connection) as queries:
        assert get(w, 'staff', 'active_energy_per_day_30d').status_code == 200
    assert few - len(queries) == 12


# ── A phone's health store is not a device (#3388) ────────────────────────────────────
# Apple Health and Health Connect hold what the other devices wrote into the phone, so a
# day a connected device reported is not read from the store, however large its figure.

HK_STEPS = 'HKQuantityTypeIdentifierStepCount'


def stored_steps(w):
    from omop_core.services.patient_record_service import refresh_patient_record
    refresh_patient_record(w['person'])
    return PatientRecord.objects.get(person=w['person']).median_daily_steps_30d


def test_a_health_stores_day_gives_way_to_a_connected_devices(world):
    """Garmin 13,554 and Oura 14,159, with 44,278 in Apple Health: the day is a device's."""
    w = world
    hold(w, 'Garmin', 'steps')
    hold(w, 'Oura', 'oura_steps')
    hold(w, 'Apple', HK_STEPS)
    steps = w['steps'].concept_id
    device_obs(w, steps, DAY, value=13554, source='steps')
    device_obs(w, steps, DAY, value=14159, source='oura_steps')
    device_obs(w, steps, DAY, value=44278, source=HK_STEPS)
    assert stored_steps(w) == 14159
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    assert [d['value'] for d in body['days']] == [14159]
    assert [s['source'] for s in body['sources']] == ['Garmin', 'Oura']
    assert body['superseded'] == [{'source': 'Apple', 'label': 'Apple Health', 'days': 1}]


def test_a_health_store_stands_for_the_days_no_connected_device_reported(world):
    """The weeks before the ring was connected are still the phone's own."""
    w = world
    hold(w, 'Oura', 'oura_steps')
    hold(w, 'Apple', HK_STEPS)
    steps = w['steps'].concept_id
    device_obs(w, steps, DAY, value=11000, source='oura_steps')
    device_obs(w, steps, DAY, value=31000, source=HK_STEPS)
    before = DAY - timedelta(days=1)
    device_obs(w, steps, before, value=7000, source=HK_STEPS)
    assert stored_steps(w) == 9000                      # the median of 11,000 and 7,000
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    assert [(d['date'], d['value']) for d in body['days']] == [('2026-11-19', 7000), ('2026-11-20', 11000)]
    by = {s['source']: s for s in body['sources']}
    assert [(d['date'], d['value']) for d in by['Apple']['days']] == [('2026-11-19', 7000)]
    assert body['superseded'] == [{'source': 'Apple', 'label': 'Apple Health', 'days': 1}]


def test_a_health_store_alone_is_read_as_before(world):
    """With no connected device the store is the source: an iPhone's own count, say."""
    w = world
    hold(w, 'Apple', HK_STEPS)
    device_obs(w, w['steps'].concept_id, DAY, value=9000, source=HK_STEPS)
    assert stored_steps(w) == 9000
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    assert [(s['source'], s['value']) for s in body['sources']] == [('Apple', 9000)]
    assert body['superseded'] == []


def test_health_connect_gives_way_like_apple_health(world):
    w = world
    hold(w, 'Whoop', 'whoop_steps')
    hold(w, 'HealthConnect', 'StepsRecord')
    steps = w['steps'].concept_id
    device_obs(w, steps, DAY, value=8000, source='whoop_steps')
    device_obs(w, steps, DAY, value=21000, source='StepsRecord')
    assert stored_steps(w) == 8000
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    assert [s['source'] for s in body['sources']] == ['Whoop']
    assert body['superseded'] == [{'source': 'HealthConnect', 'label': 'Health Connect', 'days': 1}]


def test_a_health_stores_readings_are_not_averaged_into_a_connected_devices(world):
    """A mean is a device's own too: the store's copy would count its readings twice."""
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    from omop_core.services.patient_record_service import refresh_patient_record
    w = world
    hold(w, 'Garmin', 'resting_hr', table='measurement')
    hold(w, 'Apple', 'HKQuantityTypeIdentifierRestingHeartRate', table='measurement')
    rest = w['rest_hr'].concept_id
    measurement(w, rest, DAY, value=58, source='resting_hr', type_id=WEARABLE_TYPE_CONCEPT_ID)
    measurement(w, rest, DAY, value=70, source='HKQuantityTypeIdentifierRestingHeartRate',
                type_id=WEARABLE_TYPE_CONCEPT_ID)
    refresh_patient_record(w['person'])
    assert PatientRecord.objects.get(person=w['person']).resting_heart_rate_avg_30d == 58
    anchor(w)
    day, = get(w, 'staff', 'resting_heart_rate_avg_30d').json()['days']
    assert (day['value'], day['rows']) == (58, 1)


def test_a_row_no_device_holds_does_not_displace_a_health_store(world):
    """Only a connected device's own report does: a hospital's row is not one."""
    w = world
    hold(w, 'Apple', HK_STEPS)
    steps = w['steps'].concept_id
    device_obs(w, steps, DAY, value=9000, source=HK_STEPS)
    observation(w, steps, DAY, value=100, source='hospital-steps', type_id=HOSPITAL_TYPE_ID)
    assert stored_steps(w) == 9000
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    assert [d['value'] for d in body['days']] == [9000] and body['superseded'] == []


def test_a_hospital_row_spelled_like_a_connected_devices_code_does_not_displace_it(world):
    """Garmin holds ``steps``, but this row is a hospital's: only an importer's row is a device's."""
    w = world
    hold(w, 'Garmin', 'steps')
    hold(w, 'Apple', HK_STEPS)
    steps = w['steps'].concept_id
    device_obs(w, steps, DAY, value=9000, source=HK_STEPS)
    observation(w, steps, DAY, value=100, source='steps', type_id=HOSPITAL_TYPE_ID)
    assert stored_steps(w) == 9000
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    assert [d['value'] for d in body['days']] == [9000] and body['superseded'] == []


def test_a_health_store_is_known_by_the_inventory_not_by_how_its_code_is_spelled(world):
    """An approved Health Connect mapping's own code is the store's code, whatever it looks like."""
    w = world
    hold(w, 'Garmin', 'steps')
    hold(w, 'HealthConnect', 'phone_step_total')
    steps = w['steps'].concept_id
    device_obs(w, steps, DAY, value=6000, source='steps')
    device_obs(w, steps, DAY, value=20000, source='phone_step_total')
    assert stored_steps(w) == 6000
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    assert [d['value'] for d in body['days']] == [6000]
    assert body['superseded'] == [{'source': 'HealthConnect', 'label': 'Health Connect', 'days': 1}]


def test_a_health_stores_proposed_reading_gives_way_to_a_connected_devices(world):
    """On the proposed side a connected device's day covers the store's, accepted or proposed."""
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    w = world
    hold(w, 'Garmin', 'steps')
    hold(w, 'Oura', 'oura_steps')
    hold(w, 'HealthConnect', 'StepsRecord')
    steps = w['steps'].concept_id
    earlier = DAY - timedelta(days=1)
    device_obs(w, steps, DAY, value=6000, source='steps')                       # accepted
    observation(w, steps, earlier, value=5000, source='oura_steps',
                type_id=WEARABLE_TYPE_CONCEPT_ID, confidence=70)                 # proposed
    for day in (DAY, earlier):
        observation(w, steps, day, value=20000, source='StepsRecord',
                    type_id=WEARABLE_TYPE_CONCEPT_ID, confidence=70)
    assert stored_steps(w) == 6000
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    assert [(d['date'], d['value'], d['status']) for d in body['days']] == [
        ('2026-11-19', 5000, 'provisional'), ('2026-11-20', 6000, 'accepted')]
    assert 'HealthConnect' not in [s['source'] for s in body['sources']]


def test_the_inventory_is_read_once_for_a_refresh_and_the_views_made_of_it(world):
    """The provisional pass derives the wearable fields per group of proposed codes, over
    views of one snapshot: they share the one read of which device holds which code."""
    import dataclasses

    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from omop_core.services.patient_record_service import _build_snapshot, _get_wearable_data
    w = world
    hold(w, 'Garmin', 'steps')
    hold(w, 'Apple', HK_STEPS)
    steps = w['steps'].concept_id
    device_obs(w, steps, DAY, value=6000, source='steps')
    device_obs(w, steps, DAY, value=20000, source=HK_STEPS)
    snapshot = _build_snapshot(w['person'])
    view = dataclasses.replace(snapshot, genomics_cache={})
    with CaptureQueriesContext(connection) as queries:
        first = _get_wearable_data(w['person'], snapshot)
        again = _get_wearable_data(w['person'], view)
    inventory = [q for q in queries.captured_queries if 'patient_source_code' in q['sql']]
    assert len(inventory) == 1
    assert first['median_daily_steps_30d'] == again['median_daily_steps_30d'] == 6000


def test_no_inventory_is_read_for_wearable_codes_no_importer_wrote(world):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from omop_core.services.patient_record_service import _build_snapshot, _get_wearable_data
    w = world
    observation(w, w['steps'].concept_id, DAY, value=4000, source='hospital-steps', type_id=HOSPITAL_TYPE_ID)
    snapshot = _build_snapshot(w['person'])
    with CaptureQueriesContext(connection) as queries:
        data = _get_wearable_data(w['person'], snapshot)
    assert not [q for q in queries.captured_queries if 'patient_source_code' in q['sql']]
    assert data['median_daily_steps_30d'] == 4000


def test_a_proposed_reading_does_not_displace_a_health_stores_accepted_one(world):
    """The stored value reads accepted rows alone, so a device whose mapping is still a
    proposal has not reported the day as far as it is concerned."""
    w = world
    hold(w, 'Oura', 'oura_steps')
    hold(w, 'Apple', HK_STEPS)
    steps = w['steps'].concept_id
    device_obs(w, steps, DAY, value=9000, source=HK_STEPS)
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    observation(w, steps, DAY, value=7000, source='oura_steps', type_id=WEARABLE_TYPE_CONCEPT_ID,
                confidence=70)
    assert stored_steps(w) == 9000
    anchor(w)
    body = get(w, 'staff', 'median_daily_steps_30d').json()
    day, = body['days']
    assert (day['value'], day['status']) == (9000, 'accepted') and body['superseded'] == []


def test_a_health_stores_active_plus_basal_gives_way_to_a_connected_devices(world):
    """Where the larger sum stood (#3365), the connected device's does, whichever is larger."""
    w = world
    row = energy(w)
    devices(w, Apple=APPLE, Garmin=GARMIN)
    pair(row, DAY, 900, 1500, APPLE)
    pair(row, DAY, 400, 1800, GARMIN)
    before = DAY - timedelta(days=1)
    pair(row, before, 600, 1700, APPLE)                 # a day the watch was not worn
    close(row, APPLE[0])
    close(row, GARMIN[0])
    stored = stored_total(w)
    body = get(w, 'staff', FIELD).json()
    assert [(d['date'], d['value']) for d in body['days']] == [('2026-11-19', 2300), ('2026-11-20', 2200)]
    assert counted_mean(body['days']) == stored == 2250
    by = {s['source']: s for s in body['sources']}
    assert [d['date'] for d in by['Apple']['days']] == ['2026-11-19']
    assert body['superseded'] == [{'source': 'Apple', 'label': 'Apple Health', 'days': 1}]


def test_a_health_stores_sum_is_no_day_beside_a_connected_devices_total(world):
    w = world
    row = energy(w)
    devices(w, Apple=APPLE, Whoop=('whoop_total_energy',))
    pair(row, DAY, 900, 1900, APPLE)
    row('total_energy', DAY, 2500, 'whoop_total_energy')
    close(row, APPLE[0])
    stored = stored_total(w)
    body = get(w, 'staff', FIELD).json()
    assert [d['value'] for d in body['days']] == [2500] and stored == 2500
    assert [s['source'] for s in body['sources']] == ['Whoop']
    assert body['superseded'] == [{'source': 'Apple', 'label': 'Apple Health', 'days': 1}]


# -- one device a day for sleep and for energy -------------------------------

@pytest.mark.parametrize('held, expected', [
    (('Oura', 'AppleWatch', 'Whoop', 'Garmin'), 'Oura'),
    (('AppleWatch', 'Whoop', 'Garmin'), 'AppleWatch'),
    (('Whoop', 'Garmin'), 'Whoop'),
    (('Garmin', 'Apple'), 'Garmin'),
])
def test_a_days_energy_is_the_first_device_in_the_priority_order(world, held, expected):
    w = world
    row = energy(w)
    # The later in the order, the larger: the order decides, not the size.
    totals = {'Oura': 2000, 'AppleWatch': 2100, 'Whoop': 2200, 'Garmin': 2300, 'Apple': 2400}
    for vocabulary in held:
        code = f'{vocabulary}_total'
        devices(w, **{vocabulary: (code,)})
        row('total_energy', DAY, totals[vocabulary], code)
    stored = stored_total(w)
    day, = get(w, 'staff', FIELD).json()['days']
    assert day['value'] == stored == totals[expected]


def test_a_preferred_device_with_no_total_that_day_gives_way_to_one_with(world):
    """Oura sent active energy alone: the day's energy, all of it, is Garmin's."""
    w = world
    row = energy(w)
    devices(w, Oura=('oura_active_energy',), Garmin=GARMIN)
    row('active_energy', DAY, 900, 'oura_active_energy')
    pair(row, DAY, 400, 1800, GARMIN)
    close(row, GARMIN[0])
    close(row, 'oura_active_energy')
    stored = stored_total(w)
    record = PatientRecord.objects.get(person=w['person'])

    assert stored == 2200
    day, = get(w, 'staff', FIELD).json()['days']
    assert day['value'] == 2200
    # the newest day has no total from anyone and is Oura's; the one before is Garmin's
    assert float(record.active_energy_per_day_30d) == pytest.approx((400 + 1) / 2)


def test_a_nights_sleep_figures_all_come_from_one_device(world):
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    from omop_core.services.patient_record_service import refresh_patient_record
    w = world
    domain = DomainFactory(domain_id='Measurement')
    local = VocabularyFactory(vocabulary_id='phrame-wearable')
    nights = {'oura_': (6.0, 0.4, 7.5), 'whoop_': (8.0, 1.4, 9.0)}
    metrics = ('sleep_duration', 'sleep_deep_duration', 'sleep_time_in_bed')
    for n, metric in enumerate(metrics):
        concept = ConceptFactory(concept_name=metric, concept_code=WEARABLE_FIELD_CODES[metric],
                                 vocabulary=local, domain=domain)
        for prefix, values in nights.items():
            source = prefix + metric
            hold(w, {'oura_': 'Oura', 'whoop_': 'Whoop'}[prefix], source, table='measurement')
            measurement(w, concept.concept_id, DAY, value=values[n], source=source,
                        type_id=WEARABLE_TYPE_CONCEPT_ID)
    refresh_patient_record(w['person'])
    record = PatientRecord.objects.get(person=w['person'])

    assert [float(record.sleep_duration_hours_avg_30d), float(record.deep_sleep_hours_avg_30d),
            float(record.time_in_bed_hours_avg_30d)] == [6.0, 0.4, 7.5]
    for field, value in (('sleep_duration_hours_avg_30d', 6.0), ('deep_sleep_hours_avg_30d', 0.4),
                         ('time_in_bed_hours_avg_30d', 7.5)):
        day, = get(w, 'staff', field).json()['days']
        assert day['value'] == value


@pytest.mark.parametrize('oura_hours, other, expected', [
    (2.9, True, 8.0),        # too short: the next device has the night
    (3.0, True, 3.0),        # long enough: Oura's
    (2.9, False, None),      # too short and no other device: no night at all
])
def test_a_short_oura_night_is_treated_as_missing(world, oura_hours, other, expected):
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    from omop_core.services.patient_record_service import refresh_patient_record
    w = world
    domain = DomainFactory(domain_id='Measurement')
    local = VocabularyFactory(vocabulary_id='phrame-wearable')
    nights = {'Oura': (oura_hours, 0.5)}
    if other:
        nights['Whoop'] = (8.0, 1.4)
    for n, metric in enumerate(('sleep_duration', 'sleep_deep_duration')):
        concept = ConceptFactory(concept_name=metric, concept_code=WEARABLE_FIELD_CODES[metric],
                                 vocabulary=local, domain=domain)
        for vocabulary, values in nights.items():
            source = f'{vocabulary.lower()}_{metric}'
            hold(w, vocabulary, source, table='measurement')
            measurement(w, concept.concept_id, DAY, value=values[n], source=source,
                        type_id=WEARABLE_TYPE_CONCEPT_ID)
    refresh_patient_record(w['person'])
    record = PatientRecord.objects.get(person=w['person'])

    stored = record.sleep_duration_hours_avg_30d
    days = get(w, 'staff', 'sleep_duration_hours_avg_30d').json()['days']
    assert (None if stored is None else float(stored)) == expected
    assert [d['value'] for d in days] == ([] if expected is None else [expected])
    if expected is None:
        assert record.deep_sleep_hours_avg_30d is None


def test_a_health_store_has_the_night_an_oura_ring_barely_saw(world):
    from omop_core.services.mappings import WEARABLE_TYPE_CONCEPT_ID
    from omop_core.services.patient_record_service import refresh_patient_record
    w = world
    concept = ConceptFactory(concept_name='sleep_duration', concept_code=WEARABLE_FIELD_CODES['sleep_duration'],
                             vocabulary=VocabularyFactory(vocabulary_id='phrame-wearable'),
                             domain=DomainFactory(domain_id='Measurement'))
    for vocabulary, source, hours in (('Oura', 'oura_sleep', 0.5), ('Apple', 'hk_sleep', 8.0)):
        hold(w, vocabulary, source, table='measurement')
        measurement(w, concept.concept_id, DAY, value=hours, source=source, type_id=WEARABLE_TYPE_CONCEPT_ID)
    refresh_patient_record(w['person'])
    record = PatientRecord.objects.get(person=w['person'])

    assert float(record.sleep_duration_hours_avg_30d) == 8.0
    day, = get(w, 'staff', 'sleep_duration_hours_avg_30d').json()['days']
    assert day['value'] == 8.0
