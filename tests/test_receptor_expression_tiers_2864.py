"""ER/PR expression tiers and HER2-low choices, round trips and HR/TNBC (#2864).

Covers the new vocabulary/FieldChoice rows from migration 0417, preservation
through entry, OMOP projection and refresh (including HER2-low distinct from
Equivocal), legacy values from migrations 0196/0197, and the HR/TNBC tables.
"""
from datetime import date

import pytest
from rest_framework.test import APIClient

from omop_core.models import (
    EstrogenReceptorStatus, FieldChoice, FieldChoiceAlias,
    FieldConceptMapping, Her2Status, Measurement, Observation, PatientRecord,
    ProgesteroneReceptorStatus,
)
from omop_core.services.patient_record_service import (
    _compute_derived_fields, refresh_patient_record,
)
from omop_core.services.receptor_status import (
    EQUIVOCAL, HER2_LOW, NEGATIVE, POSITIVE, POSITIVE_HIGH, POSITIVE_LOW,
    UNKNOWN, derive_hr_status, derive_tnbc_status, normalize_receptor_status,
)
from omop_core.services.write_descriptor import answer_options
from omop_core.signals import suppress_patient_record_refresh
from patient_portal.models import Identity
from tests.factories import (
    ConceptFactory, MeasurementFactory, ObservationFactory, PatientRecordFactory,
    PersonFactory,
)
from tests.migration_utils import run_data_migration

pytestmark = pytest.mark.django_db

RECEPTORS = {
    'estrogen_receptor_status': ('16112-5', 'EstrogenReceptorStatus'),
    'progesterone_receptor_status': ('16113-3', 'ProgesteroneReceptorStatus'),
    'her2_status': ('48676-1', 'Her2Status'),
}


def seed_receptor_choices():
    """Run the new data migration against the test database."""
    run_data_migration(
        '0417_receptor_expression_choices_2864', 'add_receptor_choices')


def seed_loinc_choices_and_mappings():
    """The state after 0196/0197 plus 0417, with write mappings loaded."""
    EstrogenReceptorStatus.objects.bulk_create([
        EstrogenReceptorStatus(code='LA6576-8', title='Positive'),
        EstrogenReceptorStatus(code='LA6577-6', title='Negative'),
        EstrogenReceptorStatus(code='LA11884-6', title='Equivocal'),
    ])
    ProgesteroneReceptorStatus.objects.bulk_create([
        ProgesteroneReceptorStatus(code='LA6576-8', title='Positive'),
        ProgesteroneReceptorStatus(code='LA6577-6', title='Negative'),
        ProgesteroneReceptorStatus(code='LA11884-6', title='Equivocal'),
    ])
    Her2Status.objects.bulk_create([
        Her2Status(code='LA6576-8', title='Positive'),
        Her2Status(code='LA6577-6', title='Negative'),
        Her2Status(code='LA11884-6', title='Equivocal'),
    ])
    seed_receptor_choices()
    ConceptFactory(
        concept_id=32856, concept_code='type-32856',
        concept_name='Lab result',
    )
    for field_name, (code, vocabulary) in RECEPTORS.items():
        concept = ConceptFactory(
            concept_code=code, vocabulary_id='LOINC',
            concept_name=f'Concept {code}', domain_id='Measurement',
        )
        FieldConceptMapping.objects.update_or_create(
            field_name=field_name,
            defaults=dict(
                concept=concept, vocabulary_id='LOINC', concept_code=code,
                omop_table='measurement', source_value=code,
                value_kind='string', type_concept_id=32856,
                value_vocabulary=vocabulary, multiple=False, status='approved',
            ),
        )


def unit_concept(code, concept_id=None, name=None):
    return ConceptFactory(
        concept_code=code, vocabulary_id='LOINC',
        concept_name=name or f'Concept {code}', domain_id='Measurement',
        **({'concept_id': concept_id} if concept_id else {}),
    )


# ── Migration and choices ───────────────────────────────────────────────────

def test_migration_adds_vocab_choices_aliases_and_normalises_legacy_records():
    person = PersonFactory()
    record = PatientRecord.objects.create(
        person=person,
        estrogen_receptor_status='ER+ with low expression',
        progesterone_receptor_status='PR+ with high expression',
        her2_status='HER2 low',
    )
    # The old reader title-cased unrecognized values before storing them.
    title_cased = PatientRecord.objects.create(
        person=PersonFactory(),
        estrogen_receptor_status='Er+ With Low Expression',
        progesterone_receptor_status='Pr+ With High Expression',
        her2_status='Her2 Low',
    )
    seed_loinc_choices_and_mappings()

    assert set(EstrogenReceptorStatus.objects.filter(
        code__in=['er_plus_with_low_exp', 'er_plus_with_hi_exp', 'unknown'],
    ).values_list('title', flat=True)) == {
        POSITIVE_LOW, POSITIVE_HIGH, UNKNOWN,
    }
    assert set(ProgesteroneReceptorStatus.objects.filter(
        code__in=['pr_plus_with_low_exp', 'pr_plus_with_hi_exp', 'unknown'],
    ).values_list('title', flat=True)) == {
        POSITIVE_LOW, POSITIVE_HIGH, UNKNOWN,
    }
    assert Her2Status.objects.get(code='her2_low').title == HER2_LOW
    assert Her2Status.objects.get(code='unknown').title == UNKNOWN

    er_choice = FieldChoice.objects.get(
        field_name='estrogen_receptor_status',
        display=POSITIVE_LOW,
    )
    assert er_choice.code == 'positive_with_low_expression'
    assert FieldChoiceAlias.objects.filter(
        choice=er_choice, alias='ER+ with low expression',
    ).exists()
    pr_choice = FieldChoice.objects.get(
        field_name='progesterone_receptor_status',
        display=POSITIVE_HIGH,
    )
    assert FieldChoiceAlias.objects.filter(
        choice=pr_choice, alias='PR+ with high expression',
    ).exists()
    her2_choice = FieldChoice.objects.get(field_name='her2_status', display=HER2_LOW)
    assert FieldChoiceAlias.objects.filter(
        choice=her2_choice, alias='HER2 low',
    ).exists()

    record.refresh_from_db()
    assert record.estrogen_receptor_status == POSITIVE_LOW
    assert record.progesterone_receptor_status == POSITIVE_HIGH
    assert record.her2_status == HER2_LOW
    title_cased.refresh_from_db()
    assert title_cased.estrogen_receptor_status == POSITIVE_LOW
    assert title_cased.progesterone_receptor_status == POSITIVE_HIGH
    assert title_cased.her2_status == HER2_LOW

    # Replaying the data migration is idempotent.
    before = (
        FieldChoice.objects.filter(field_name__in=RECEPTORS).count(),
        FieldChoiceAlias.objects.count(),
    )
    seed_receptor_choices()
    assert (
        FieldChoice.objects.filter(field_name__in=RECEPTORS).count(),
        FieldChoiceAlias.objects.count(),
    ) == before


def test_remap_records_does_not_overwrite_a_concurrent_patient_edit():
    import importlib

    from django.db.models import Count

    migration = importlib.import_module(
        'omop_core.migrations.0417_receptor_expression_choices_2864')
    legacy = PatientRecord.objects.create(
        person=PersonFactory(),
        estrogen_receptor_status='ER+ with high expression',
    )
    edited = PatientRecord.objects.create(
        person=PersonFactory(),
        estrogen_receptor_status='ER+ with high expression',
    )
    real_manager = PatientRecord.objects

    class ScanProxy:
        def __init__(self):
            self.exclude_kwargs = {}
            self.field = None

        def exclude(self, **kwargs):
            self.exclude_kwargs.update(kwargs)
            return self

        def values(self, field):
            self.field = field
            return self

        def annotate(self, *args, **kwargs):
            rows = list(
                real_manager.exclude(**self.exclude_kwargs)
                .values(self.field).annotate(count=Count('pk'))
            )
            # A patient edit lands after the migration scanned the old value
            # and before it performs the conditional update.
            PatientRecord.objects.filter(pk=edited.pk).update(
                estrogen_receptor_status='Unknown')
            return rows

        def filter(self, **kwargs):
            return real_manager.filter(**kwargs)

    class ProxyModel:
        objects = ScanProxy()

    class Apps:
        def get_model(self, app_label, model_name):
            assert (app_label, model_name) == ('omop_core', 'PatientRecord')
            return ProxyModel

    migration._remap_records(
        Apps(), 'estrogen_receptor_status', migration._ER_VALUE_REMAP)

    legacy.refresh_from_db()
    edited.refresh_from_db()
    assert legacy.estrogen_receptor_status == POSITIVE_HIGH
    assert edited.estrogen_receptor_status == 'Unknown'


def test_enforced_descriptor_options_offer_every_new_choice():
    seed_loinc_choices_and_mappings()

    er = [option['value'] for option in answer_options(
        {'estrogen_receptor_status'})['estrogen_receptor_status']]
    pr = [option['value'] for option in answer_options(
        {'progesterone_receptor_status'})['progesterone_receptor_status']]
    her2 = [option['value'] for option in answer_options(
        {'her2_status'})['her2_status']]

    expected_er_pr = {POSITIVE, POSITIVE_LOW, POSITIVE_HIGH, NEGATIVE, EQUIVOCAL, UNKNOWN}
    assert set(er) == expected_er_pr
    assert set(pr) == expected_er_pr
    assert set(her2) == {POSITIVE, NEGATIVE, HER2_LOW, EQUIVOCAL, UNKNOWN}
    assert HER2_LOW in her2 and 'Equivocal' in her2


# ── Legacy values from migrations 0196/0197 ─────────────────────────────────

@pytest.mark.parametrize('raw,kind,expected', [
    ('ER+', 'er', POSITIVE),
    ('ER-', 'er', NEGATIVE),
    ('ER+ with low expression', 'er', POSITIVE_LOW),
    ('ER+ with high expression', 'er', POSITIVE_HIGH),
    ('er_plus_with_low_exp', 'er', POSITIVE_LOW),
    ('er_plus_with_hi_exp', 'er', POSITIVE_HIGH),
    ('POSITIVE', 'er', POSITIVE),
    ('NEGATIVE', 'er', NEGATIVE),
    ('EQUIVOCAL', 'er', EQUIVOCAL),
    ('PR+', 'pr', POSITIVE),
    ('PR-', 'pr', NEGATIVE),
    ('PR+ with low expression', 'pr', POSITIVE_LOW),
    ('PR+ with high expression', 'pr', POSITIVE_HIGH),
    ('pr_plus_with_low_exp', 'pr', POSITIVE_LOW),
    ('pr_plus_with_hi_exp', 'pr', POSITIVE_HIGH),
    ('HER2+', 'her2', POSITIVE),
    ('HER2-', 'her2', NEGATIVE),
    ('HER2 low', 'her2', HER2_LOW),
    ('HER2-low', 'her2', HER2_LOW),
    ('her2_low', 'her2', HER2_LOW),
    ('INDETERMINATE', 'her2', EQUIVOCAL),
    ('Indeterminate', 'her2', EQUIVOCAL),
])
def test_legacy_migration_values_normalise_without_collapsing(raw, kind, expected):
    assert normalize_receptor_status(raw, kind) == expected


@pytest.mark.parametrize('raw,kind,expected', [
    ('HER2 (low)', 'her2', HER2_LOW),
    ('HER2: low', 'her2', HER2_LOW),
    ('(HER2-low)', 'her2', HER2_LOW),
    ('HER2-low', 'her2', HER2_LOW),
    ('ER low positive', 'er', POSITIVE_LOW),
    ('PR+ with high-expression', 'pr', POSITIVE_HIGH),
    ('Positive with high expression', 'er', POSITIVE_HIGH),
    ('ER+ with low expression', 'er', POSITIVE_LOW),
    ('ER+ with high expression', 'er', POSITIVE_HIGH),
    ('HER2-low.', 'her2', HER2_LOW),
    ('HER2\u2011low', 'her2', HER2_LOW),
    ('HER2\u2013low', 'her2', HER2_LOW),
    ('HER-2 positive', 'her2', POSITIVE),
    ('HER2/neu negative', 'her2', NEGATIVE),
    ('PgR positive', 'pr', POSITIVE),
    ('Low positive', 'er', POSITIVE_LOW),
    ('Low positive', 'pr', POSITIVE_LOW),
    ('High positive', 'er', POSITIVE_HIGH),
    ('Negative for ER', 'er', NEGATIVE),
    ('Positive for ER', 'er', POSITIVE),
    ('Low positive for PR', 'pr', POSITIVE_LOW),
    ('Positive with low expression for ER', 'er', POSITIVE_LOW),
    ('Positive with high expression for PR', 'pr', POSITIVE_HIGH),
    ('Indeterminate for HER2', 'her2', EQUIVOCAL),
    ('Negative for HER2', 'her2', NEGATIVE),
    ('ER-positive', 'er', POSITIVE),
    ('PR-positive', 'pr', POSITIVE),
    ('HER2-positive', 'her2', POSITIVE),
    ('ER negative', 'er', NEGATIVE),
    ('ER positive', 'er', POSITIVE),
    ('PR positive', 'pr', POSITIVE),
    ('PR negative', 'pr', NEGATIVE),
    ('HER2 positive', 'her2', POSITIVE),
    ('ER +', 'er', POSITIVE),
    ('ER + with low expression', 'er', POSITIVE_LOW),
    ('ER  +  low expression', 'er', POSITIVE_LOW),
    ('ER - unknown', 'er', UNKNOWN),
    ('ER- unknown', 'er', UNKNOWN),
    ('HER2 - equivocal', 'her2', EQUIVOCAL),
    ('HER2- equivocal', 'her2', EQUIVOCAL),
    ('Estrogen receptor positive', 'er', POSITIVE),
    ('Estrogen receptor negative', 'er', NEGATIVE),
    ('Progesterone receptor positive', 'pr', POSITIVE),
    ('Human epidermal growth factor 2 positive', 'her2', POSITIVE),
])
def test_closed_vocabulary_labels_normalize(raw, kind, expected):
    assert normalize_receptor_status(raw, kind) == expected


@pytest.mark.parametrize('raw,kind', [
    # Free-text prose from the issue body is outside the closed vocabulary.
    ('Estrogen receptor positive tumor', 'er'),
    ('Estrogen receptor negative neoplasm', 'er'),
    ('Progesterone receptor positive tumor', 'pr'),
    ('Progesterone receptor negative neoplasm', 'pr'),
    ('Human epidermal growth factor 2 positive carcinoma of breast', 'her2'),
    ('Estrogen_receptor_positive_tumor', 'er'),
    ('ER+ (5%) with low expression', 'er'),
    ('ER (IHC) low positive', 'er'),
    ('ER positive with low expression (H-score 200)', 'er'),
    ('ER positive, low expression (SP1)', 'er'),
    ('ER positive with low expression seen in tumor', 'er'),
    ('ER-low positive (5% of nuclei)', 'er'),
    ('ER weakly positive', 'er'),
    ('ER report positive', 'er'),
    ('ER (SP1) positive', 'er'),
    ('Estrogen receptor positive tumor with low expression', 'er'),
    ('ER positive invasive carcinoma with high expression', 'er'),
    ('ER+, Ki-67 high expression', 'er'),
    ('Positive for ER, PD-L1 negative', 'er'),
    ('Low positive for PR, Ki-67 high expression', 'pr'),
    ('PD-L1 negative, equivocal for estrogen receptor', 'er'),
    # Foreign-biomarker qualifiers and clauses.
    ('ER positive, Ki-67 high expression', 'er'),
    ('ER positive, high expression of Ki-67', 'er'),
    ('ER positive, Ki-67 positive and high expression', 'er'),
    ('ER+ with low expression of Ki-67', 'er'),
    ('ER+ with low-expression of Ki-67', 'er'),
    ('ER positive, Ki-67 +/-', 'er'),
    ('ER positive, PD-L1 +/-', 'er'),
    ('ER negative, TTF-1 positive', 'er'),
    ('ER positive, TTF-1 negative', 'er'),
    ('ER negative, PAX-8 positive', 'er'),
    ('ER negative, GCDFP-15 positive', 'er'),
    ('ER negative, CA-125 positive', 'er'),
    # Not tested, conflicting and mixed-sign reports.
    ('Estrogen receptor not tested, PD-L1 negative', 'er'),
    ('Estrogen receptor not tested, PD-L1: TPS 10%, positive', 'er'),
    ('ER not tested with positive staining for PD-L1', 'er'),
    ('ER positive in primary, negative in metastasis', 'er'),
    ('ER negative vs. positive', 'er'),
    ('ER +/-', 'er'),
    ('ER+/-', 'er'),
    ('ER+-', 'er'),
    ('ER+ -', 'er'),
    ('HER2+-', 'her2'),
    ('ER--positive', 'er'),
    ('ER -- positive', 'er'),
    ('HER2- -', 'her2'),
    ('Node-positive breast cancer (ER unknown)', 'er'),
    ('Negative margins (ER not tested)', 'er'),
    ('ER clone SP1 positive', 'er'),
    ('ER positive in block A1, negative in block B1', 'er'),
    ('ER + in primary, negative in metastasis', 'er'),
    ('ER (IHC, SP1) positive', 'er'),
    ('ER (SP1/SP2) positive', 'er'),
    # Mutation/fusion statements are not receptor expression.
    ('ESR1 mutation positive', 'er'),
    ('ESR1 mutant positive', 'er'),
    ('ERBB2 mutation negative', 'her2'),
    ('ERBB2 fused positive', 'her2'),
    # Negated / absent staining reports.
    ('No positive staining for ER', 'er'),
    ('Not positive for ER', 'er'),
    ('ER not positive', 'er'),
    ('ER (not positive)', 'er'),
    ('ER: (no positive staining)', 'er'),
    ('ER no positive staining', 'er'),
    ('ER positive staining absent', 'er'),
    ('ER positive staining is absent', 'er'),
    ('ER positive staining not detected', 'er'),
    ('Absent positive staining for ER', 'er'),
    ('Positive control only, no staining for ER', 'er'),
    # Confirming qualifier prose.
    ('PR negative (no nuclear staining)', 'pr'),
    ('PR negative, no nuclear staining', 'pr'),
    ('ER negative with no staining', 'er'),
    ('ER positive, no stromal staining', 'er'),
    ('Negative (no staining) for ER', 'er'),
    # Unrelated negations in the report.
    ('No lymphovascular invasion ER positive', 'er'),
    ('No lymphovascular invasion, ER positive', 'er'),
    ('Invasive carcinoma of no special type ER positive', 'er'),
    ('No residual disease ER positive', 'er'),
    # Assay controls / pending reports.
    ('Negative control for HER2', 'her2'),
    ('HER2 amplification pending (negative control passed)', 'her2'),
    ('Strongly positive (control only) for ER', 'er'),
    # Free-text or qualifier-bearing variants outside the exact vocabulary.
    ('HER2 positive (see below)', 'her2'),
    ('HER2 positive, low grade tumor', 'her2'),
    ('HER2 (low-grade tumor) positive', 'her2'),
    ('HER2 positive (low confidence)', 'her2'),
    ('HER2 low-grade tumor positive', 'her2'),
    ('HER2 low (1+)', 'her2'),
    ('HER2-low (IHC 1+)', 'her2'),
    ('ER positive, low-grade tumor', 'er'),
    ('ER positive low grade tumor', 'er'),
    ('ER positive high grade tumor', 'er'),
    ('Positive with low expression (IHC 10%)', 'er'),
    ('ER positive, low expression', 'er'),
    ('ER positive (IHC 90%, +/- background staining)', 'er'),
    ('HER2/neu \u2014 positive (IHC 3+)', 'her2'),
    ('ER: No positive staining for ER', 'er'),
    ('ER- / ER+ with high expression', 'er'),
    ('ER unknown, HER-2 negative', 'er'),
    ('ER negative, PgR positive', 'er'),
    ('ER- (positive control present)', 'er'),
    ('ER +\u2212 (low expression)', 'er'),
    ('HER2/neu+ negative', 'her2'),
    ('HER2/neu- positive', 'her2'),
    # Question-marked results state uncertainty instead of a definite answer.
    ('Estrogen receptor negative?', 'er'),
    ('ER -?', 'er'),
    ('HER2 -?', 'her2'),
    ('ER positive?', 'er'),
    ('ER positive?!', 'er'),
    ('ER positive?.', 'er'),
    ('(ER positive)?!', 'er'),
    ('ER2positive', 'er'),
])
def test_text_outside_closed_vocabulary_is_preserved_title_cased(raw, kind):
    assert normalize_receptor_status(raw, kind) == raw.title()
    assert normalize_receptor_status(raw, kind) not in {
        POSITIVE, POSITIVE_LOW, POSITIVE_HIGH, NEGATIVE, HER2_LOW, EQUIVOCAL,
        UNKNOWN,
    }


def test_negated_and_mutation_reports_do_not_derive_hr_or_tnbc():
    assert derive_hr_status('No positive staining for ER', NEGATIVE) is None
    assert derive_tnbc_status(
        'No positive staining for ER',
        'No positive staining for PR',
        'Negative control for HER2',
    ) is None
    assert derive_tnbc_status(
        'ESR1 mutation positive', NEGATIVE, 'ERBB2 mutation negative',
    ) is None
    assert derive_hr_status('ER+-', NEGATIVE) is None
    assert derive_tnbc_status('ER+-', NEGATIVE, NEGATIVE) is None
    assert derive_tnbc_status(NEGATIVE, NEGATIVE, 'HER2+-') is None
    assert derive_tnbc_status('ER -?', NEGATIVE, NEGATIVE) is None
    assert derive_tnbc_status(NEGATIVE, NEGATIVE, 'HER2 -?') is None


@pytest.mark.parametrize('raw,kind', [
    ('ER/PR negative', 'er'),
    ('ER/PR negative', 'pr'),
    ('ER/PR negative, HER2 positive', 'er'),
    ('ER/PR negative, HER2 positive', 'her2'),
    ('ER/PR/HER2 negative', 'er'),
    ('ER, PR and HER2 negative', 'er'),
    ('ER negative; PR/HER2 positive', 'pr'),
    ('ER/PR-, HER2 negative', 'er'),
    ('ER/PR+, HER2 positive', 'er'),
    ('ER positive, PR negative', 'er'),
    ('HER2 positive, ER negative', 'er'),
    ('HER2-low (2+) / ER negative', 'her2'),
    ('Positive (ER/PR not reported)', 'her2'),
    ('ER not tested; PR-; HER2-', 'er'),
    ('ER+ with low expression / ER-', 'er'),
    ('ER- positive', 'er'),
    ('ER- / ER+ with high expression', 'er'),
    ('ER unknown, HER-2 negative', 'er'),
    ('ER negative, PgR positive', 'er'),
    ('ER positive, HER2/neu negative', 'pr'),
    ('HER2/ER/PR positive with low expression', 'er'),
    ('ER/PR/HER2 low', 'er'),
    ('Positive, HER2 negative', 'er'),
    ('Positive for malignancy; HER2 negative', 'er'),
])
def test_mixed_receptor_reports_are_preserved_not_guessed(raw, kind):
    assert normalize_receptor_status(raw, kind) not in {
        POSITIVE, POSITIVE_LOW, POSITIVE_HIGH, NEGATIVE, HER2_LOW,
    }


def test_ambiguous_her2_text_does_not_become_her2_low():
    assert normalize_receptor_status('HER2 ultra-low', 'her2') == 'Her2 Ultra-Low'
    assert derive_tnbc_status(NEGATIVE, NEGATIVE, 'HER2 ultra-low') is None


@pytest.mark.parametrize('raw,kind', [
    ('er_plus', 'her2'),
    ('er+', 'her2'),
    ('PR+ with high expression', 'er'),
    ('her2_low', 'er'),
    ('HER2-', 'er'),
    ('her2_minus', 'pr'),
    ('HER2-low', 'pr'),
])
def test_receptor_specific_aliases_stay_on_their_axis(raw, kind):
    assert normalize_receptor_status(raw, kind) not in {
        POSITIVE, POSITIVE_LOW, POSITIVE_HIGH, NEGATIVE, HER2_LOW,
    }


@pytest.mark.parametrize('raw,kind', [
    ('ER, HER2 positive', 'er'),
    ('ER, HER2 negative', 'er'),
    ('PR, HER2 positive', 'pr'),
])
def test_comma_join_with_her2_alone_does_not_borrow_its_answer(raw, kind):
    assert normalize_receptor_status(raw, kind) not in {
        POSITIVE, POSITIVE_LOW, POSITIVE_HIGH, NEGATIVE, HER2_LOW,
    }


@pytest.mark.parametrize('field,raw,expected', [
    ('estrogen_receptor_status', 'ER+ with low expression', POSITIVE_LOW),
    ('estrogen_receptor_status', 'ER+ with high expression', POSITIVE_HIGH),
    ('progesterone_receptor_status', 'PR+ with low expression', POSITIVE_LOW),
    ('progesterone_receptor_status', 'PR+ with high expression', POSITIVE_HIGH),
    ('her2_status', 'HER2 low', HER2_LOW),
    ('her2_status', 'Indeterminate', EQUIVOCAL),
])
def test_refresh_reads_legacy_raw_values_as_the_new_choices(field, raw, expected):
    person = PersonFactory()
    code, _vocab = RECEPTORS[field]
    MeasurementFactory(
        person=person, measurement_concept=unit_concept(code),
        measurement_source_value=code, value_as_string=raw,
    )
    record = refresh_patient_record(person)
    assert getattr(record, field) == expected


# ── Reader / projection / refresh round trips ───────────────────────────────

@pytest.mark.parametrize('field,values', [
    ('estrogen_receptor_status', [
        POSITIVE, POSITIVE_LOW, POSITIVE_HIGH, NEGATIVE, EQUIVOCAL, UNKNOWN,
    ]),
    ('progesterone_receptor_status', [
        POSITIVE, POSITIVE_LOW, POSITIVE_HIGH, NEGATIVE, EQUIVOCAL, UNKNOWN,
    ]),
    ('her2_status', [POSITIVE, NEGATIVE, HER2_LOW, EQUIVOCAL, UNKNOWN]),
])
def test_each_choice_round_trips_through_omop_refresh(field, values):
    code, _vocab = RECEPTORS[field]
    for index, value in enumerate(values):
        person = PersonFactory(person_id=880000 + index)
        MeasurementFactory(
            person=person, measurement_concept=unit_concept(code),
            measurement_source_value=code, value_as_string=value,
        )
        record = refresh_patient_record(person)
        assert getattr(record, field) == value


def test_her2_low_is_distinct_from_equivocal_through_refresh():
    person = PersonFactory()
    concept = unit_concept('48676-1')
    MeasurementFactory(
        person=person, measurement_concept=concept,
        measurement_source_value='48676-1', value_as_string=HER2_LOW,
    )
    assert refresh_patient_record(person).her2_status == HER2_LOW
    assert refresh_patient_record(person).her2_status != EQUIVOCAL

    Measurement.objects.filter(person=person).update(value_as_string=EQUIVOCAL)
    assert refresh_patient_record(person).her2_status == EQUIVOCAL

    Measurement.objects.filter(person=person).update(value_as_string=HER2_LOW)
    assert refresh_patient_record(person).her2_status == HER2_LOW


@pytest.mark.parametrize('field,value', [
    ('estrogen_receptor_status', POSITIVE_LOW),
    ('estrogen_receptor_status', POSITIVE_HIGH),
    ('progesterone_receptor_status', POSITIVE_LOW),
    ('progesterone_receptor_status', POSITIVE_HIGH),
    ('her2_status', HER2_LOW),
])
def test_entry_projects_value_to_omop_and_refresh_reads_it_back(settings, field, value):
    settings.CELERY_BROKER_URL = ''
    seed_loinc_choices_and_mappings()
    record = PatientRecordFactory()
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(
        email=f'entry-{field}-{value.replace(" ", "-")}@example.org', is_staff=True))

    response = client.patch(
        f'/api/patient-info/{record.person_id}/', {field: value}, format='json')
    assert response.status_code == 200, response.data
    record.refresh_from_db()
    assert getattr(record, field) == value
    assert field not in (record.user_edited_fields or [])

    code, _vocab = RECEPTORS[field]
    fact = Measurement.objects.get(
        person=record.person,
        measurement_concept__concept_code=code,
        measurement_source_value=code,
    )
    assert fact.value_as_string == value
    assert fact.value_as_concept_id is None

    refreshed = refresh_patient_record(record.person)
    assert getattr(refreshed, field) == value


# ── HR / TNBC derivation matrix ─────────────────────────────────────────────

@pytest.mark.parametrize('er,pr,expected', [
    (POSITIVE, NEGATIVE, 'HR+'),
    (POSITIVE, POSITIVE, 'HR+'),
    (POSITIVE, EQUIVOCAL, 'HR+'),
    (POSITIVE, UNKNOWN, 'HR+'),
    (POSITIVE_LOW, NEGATIVE, 'HR+ with low expression'),
    (POSITIVE_LOW, POSITIVE_LOW, 'HR+ with low expression'),
    (NEGATIVE, POSITIVE_LOW, 'HR+ with low expression'),
    (POSITIVE_LOW, POSITIVE, 'HR+'),
    (POSITIVE_LOW, UNKNOWN, 'HR+'),
    (POSITIVE_LOW, None, 'HR+'),
    (POSITIVE_HIGH, NEGATIVE, 'HR+ with high expression'),
    (POSITIVE_HIGH, POSITIVE_LOW, 'HR+ with high expression'),
    (POSITIVE_HIGH, UNKNOWN, 'HR+ with high expression'),
    (POSITIVE_HIGH, EQUIVOCAL, 'HR+ with high expression'),
    (NEGATIVE, NEGATIVE, 'HR-'),
    (UNKNOWN, NEGATIVE, UNKNOWN),
    (EQUIVOCAL, NEGATIVE, UNKNOWN),
    (EQUIVOCAL, UNKNOWN, UNKNOWN),
    (None, NEGATIVE, None),
    (None, None, None),
    # Legacy spellings also derive correctly.
    ('ER+ with low expression', 'PR-', 'HR+ with low expression'),
    ('ER+ with high expression', 'PR+ with low expression', 'HR+ with high expression'),
])
def test_hr_status_matrix(er, pr, expected):
    assert derive_hr_status(er, pr) == expected


@pytest.mark.parametrize('er,pr,her2,expected', [
    (NEGATIVE, NEGATIVE, NEGATIVE, True),
    (NEGATIVE, NEGATIVE, HER2_LOW, True),
    (NEGATIVE, NEGATIVE, 'HER2 low', True),
    (NEGATIVE, NEGATIVE, POSITIVE, False),
    (POSITIVE, NEGATIVE, NEGATIVE, False),
    (POSITIVE_LOW, NEGATIVE, HER2_LOW, False),
    (NEGATIVE, POSITIVE_HIGH, NEGATIVE, False),
    (POSITIVE, None, None, False),
    (UNKNOWN, UNKNOWN, POSITIVE, False),
    (NEGATIVE, NEGATIVE, EQUIVOCAL, None),
    (NEGATIVE, NEGATIVE, UNKNOWN, None),
    (NEGATIVE, NEGATIVE, None, None),
    (EQUIVOCAL, NEGATIVE, NEGATIVE, None),
    (UNKNOWN, NEGATIVE, NEGATIVE, None),
    (None, NEGATIVE, NEGATIVE, None),
    (None, None, HER2_LOW, None),
])
def test_tnbc_status_matrix(er, pr, her2, expected):
    assert derive_tnbc_status(er, pr, her2) is expected


@pytest.mark.parametrize('er,pr,her2,expected_hr,expected_tnbc', [
    (NEGATIVE, NEGATIVE, HER2_LOW, 'HR-', True),
    (POSITIVE_LOW, NEGATIVE, NEGATIVE, 'HR+ with low expression', False),
    (POSITIVE_HIGH, UNKNOWN, EQUIVOCAL, 'HR+ with high expression', False),
    (EQUIVOCAL, UNKNOWN, NEGATIVE, UNKNOWN, None),
    (UNKNOWN, NEGATIVE, EQUIVOCAL, UNKNOWN, None),
])
def test_derived_hr_and_tnbc_are_written_on_record(
        er, pr, her2, expected_hr, expected_tnbc):
    person = PersonFactory()
    record = PatientRecord.objects.create(
        person=person, estrogen_receptor_status=er,
        progesterone_receptor_status=pr, her2_status=her2,
    )
    _compute_derived_fields(record)
    assert record.hr_status == expected_hr
    assert record.tnbc_status is expected_tnbc


def test_refresh_preserves_explicit_hr_assessment_without_receptors():
    person = PersonFactory()
    record = PatientRecord.objects.create(person=person, disease='Breast cancer')
    breast = ConceptFactory(
        concept_code='C50.9', concept_name='Breast cancer',
        vocabulary__vocabulary_id='ICD10CM',
    )
    from tests.test_phr_read_model import condition
    diagnosis = condition(record, breast, '2024-01-01')
    event = ConceptFactory(
        vocabulary__vocabulary_id='CDM', domain__domain_id='Metadata',
        concept_code='CDM183', concept_name='condition_occurrence.condition_occurrence_id',
    )
    concept = ConceptFactory(
        concept_code='310871000000100', vocabulary__vocabulary_id='SNOMED',
        domain__domain_id='Observation', concept_name='Hormone receptor status',
    )
    with suppress_patient_record_refresh():
        ObservationFactory(
            person=person, observation_concept=concept,
            observation_source_value='310871000000100',
            observation_date=date(2024, 1, 1), value_as_string='HR+',
            observation_event_id=diagnosis.pk,
            obs_event_field_concept=event,
        )
    for code, value in (('16112-5', EQUIVOCAL), ('16113-3', UNKNOWN)):
        MeasurementFactory(
            person=person, measurement_concept=unit_concept(code),
            measurement_source_value=code, value_as_string=value,
        )

    record = refresh_patient_record(person)
    assert record.estrogen_receptor_status == EQUIVOCAL
    assert record.progesterone_receptor_status == UNKNOWN
    assert record.hr_status == 'HR+'


@pytest.mark.parametrize('shared_form', [False, True])
def test_direct_edit_keeps_explicit_hr_when_receptors_become_inconclusive(
        settings, shared_form):
    settings.CELERY_BROKER_URL = ''
    record = PatientRecordFactory(
        estrogen_receptor_status=EQUIVOCAL,
        progesterone_receptor_status=UNKNOWN,
        hr_status='HR+',
    )
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(
        email=f'explicit-hr-edit-{shared_form}@example.org', is_staff=True))

    url = (f'/api/v1/patient-records/{record.person_id}/' if shared_form
           else f'/api/patient-info/{record.person_id}/')
    response = client.patch(
        url,
        {'estrogen_receptor_status': UNKNOWN}, format='json',
        **({'HTTP_X_PATIENT_FORM': '1'} if shared_form else {}))

    assert response.status_code == 200, response.data
    if shared_form:
        assert response.data['write']['applied'] == ['estrogen_receptor_status']
    record.refresh_from_db()
    assert record.estrogen_receptor_status == UNKNOWN
    assert record.hr_status == 'HR+'


def test_direct_edit_keeps_imported_hr_the_old_derivation_could_not_produce(
        settings):
    settings.CELERY_BROKER_URL = ''
    record = PatientRecordFactory(
        estrogen_receptor_status=POSITIVE_HIGH,
        progesterone_receptor_status=NEGATIVE,
        hr_status='HR-',
        derivation_version=61,
    )
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(
        email='imported-hr-edit@example.org', is_staff=True))

    response = client.patch(
        f'/api/patient-info/{record.person_id}/',
        {'estrogen_receptor_status': UNKNOWN}, format='json')

    assert response.status_code == 200, response.data
    record.refresh_from_db()
    assert record.estrogen_receptor_status == UNKNOWN
    assert record.hr_status == 'HR-'


@pytest.mark.parametrize('shared_form', [False, True])
def test_direct_edit_clears_stale_generic_hr_before_rederivation(
        settings, shared_form):
    settings.CELERY_BROKER_URL = ''
    record = PatientRecordFactory(
        estrogen_receptor_status=POSITIVE_HIGH,
        progesterone_receptor_status=NEGATIVE,
        hr_status='HR+',
        derivation_version=61,
    )
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(
        email=f'stale-hr-edit-{shared_form}@example.org', is_staff=True))

    url = (f'/api/v1/patient-records/{record.person_id}/' if shared_form
           else f'/api/patient-info/{record.person_id}/')
    response = client.patch(
        url,
        {'estrogen_receptor_status': UNKNOWN}, format='json',
        **({'HTTP_X_PATIENT_FORM': '1'} if shared_form else {}))

    assert response.status_code == 200, response.data
    if shared_form:
        assert response.data['write']['applied'] == ['estrogen_receptor_status']
    record.refresh_from_db()
    assert record.estrogen_receptor_status == UNKNOWN
    assert record.hr_status == UNKNOWN


def test_direct_edit_clears_hr_derived_before_closed_vocabulary_contract():
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )

    record = PatientRecordFactory(
        estrogen_receptor_status='ER positive?',
        progesterone_receptor_status=NEGATIVE,
        her2_status=NEGATIVE,
        hr_status='HR+',
        derivation_version=68,
    )
    previous = {
        'estrogen_receptor_status': 'ER positive?',
        'progesterone_receptor_status': NEGATIVE,
    }
    record.estrogen_receptor_status = None
    record.save(update_fields=['estrogen_receptor_status'])
    recompute_patient_record_fields(
        record,
        changed_fields={'estrogen_receptor_status'},
        previous_values=previous,
    )
    assert record.hr_status is None


def test_direct_edit_keeps_explicit_hr_beside_pre_contract_raw_label():
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )

    record = PatientRecordFactory(
        estrogen_receptor_status='Estrogen receptor positive tumor',
        progesterone_receptor_status=NEGATIVE,
        her2_status=NEGATIVE,
        hr_status='HR+',
        derivation_version=68,
    )
    previous = {
        'estrogen_receptor_status': 'Estrogen receptor positive tumor',
        'progesterone_receptor_status': NEGATIVE,
    }
    record.estrogen_receptor_status = None
    record.save(update_fields=['estrogen_receptor_status'])
    recompute_patient_record_fields(
        record,
        changed_fields={'estrogen_receptor_status'},
        previous_values=previous,
    )
    assert record.hr_status == 'HR+'


def test_direct_edit_keeps_explicit_hr_at_version_71_pre_contract_label():
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )

    # Version 71 already used the closed vocabulary, so it could not have
    # derived HR+ from the raw label; the stored answer is an explicit
    # assessment and must survive a later DERIVATION_VERSION bump.
    record = PatientRecordFactory(
        estrogen_receptor_status='ER positive?',
        progesterone_receptor_status=NEGATIVE,
        her2_status=NEGATIVE,
        hr_status='HR+',
        derivation_version=71,
    )
    previous = {
        'estrogen_receptor_status': 'ER positive?',
        'progesterone_receptor_status': NEGATIVE,
    }
    record.estrogen_receptor_status = None
    record.save(update_fields=['estrogen_receptor_status'])
    recompute_patient_record_fields(
        record,
        changed_fields={'estrogen_receptor_status'},
        previous_values=previous,
    )
    assert record.hr_status == 'HR+'


def test_clearing_last_inconclusive_receptor_clears_derived_unknown_hr():
    from omop_core.services.patient_record_service import (
        recompute_patient_record_fields,
    )

    record = PatientRecordFactory(
        estrogen_receptor_status=UNKNOWN,
        progesterone_receptor_status=None,
        hr_status=UNKNOWN,
    )
    record.estrogen_receptor_status = None
    record.save(update_fields=['estrogen_receptor_status'])
    recompute_patient_record_fields(
        record,
        changed_fields={'estrogen_receptor_status'},
        previous_values={
            'estrogen_receptor_status': UNKNOWN,
            'progesterone_receptor_status': None,
        },
    )
    assert record.hr_status is None


def test_single_receptor_patch_derives_old_hr_from_full_pair(settings):
    settings.CELERY_BROKER_URL = ''
    record = PatientRecordFactory(
        estrogen_receptor_status=NEGATIVE,
        progesterone_receptor_status=NEGATIVE,
        hr_status='HR-',
    )
    client = APIClient()
    client.force_authenticate(Identity.objects.create_user(
        email='old-hr-pair@example.org', is_staff=True))

    response = client.patch(
        f'/api/patient-info/{record.person_id}/',
        {'estrogen_receptor_status': EQUIVOCAL}, format='json')

    assert response.status_code == 200, response.data
    record.refresh_from_db()
    assert record.hr_status == UNKNOWN


def test_refresh_applies_hr_and_tnbc_rules_to_tiered_and_her2_low_results():
    person = PersonFactory()
    for code, value in (
        ('16112-5', POSITIVE_LOW),
        ('16113-3', NEGATIVE),
        ('48676-1', NEGATIVE),
    ):
        MeasurementFactory(
            person=person, measurement_concept=unit_concept(code),
            measurement_source_value=code, value_as_string=value,
        )
    record = refresh_patient_record(person)
    assert record.estrogen_receptor_status == POSITIVE_LOW
    assert record.hr_status == 'HR+ with low expression'
    assert record.tnbc_status is False

    Measurement.objects.filter(
        person=person, measurement_concept__concept_code='16112-5',
    ).update(value_as_string=NEGATIVE)
    Measurement.objects.filter(
        person=person, measurement_concept__concept_code='48676-1',
    ).update(value_as_string=HER2_LOW)
    record = refresh_patient_record(person)
    assert record.hr_status == 'HR-'
    assert record.tnbc_status is True
