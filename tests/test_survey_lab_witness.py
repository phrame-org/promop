"""The lab witness is the row each reader selects (#3030 part b).

Part (a) (#3040) witnessed a lab fact by the codes derivation routes to the
field. That misses every path where a reader picks a row by another rule:
blood counts (which take the newest row they meet, unusable unit included), the
FLC pass, the QTcF re-read by concept code, a result found by display name or
historical concept name, and a result whose unit cannot be converted. Each test
here pins one of those rules, and the reader's own value.
"""
import datetime as dt

import pytest
from django.utils import timezone

from omop_core.models import FieldConceptMapping, Measurement
from omop_core.services.patient_record_service import (
    _get_cll_data, _get_laboratory_data,
)
from omop_core.services.omop_projection import projection_for_descriptor
from omop_core.services.write_descriptor import build_writable_field_descriptor
from patient_portal import survey_record_mapping as srm
from tests.factories import (
    ConceptFactory, DomainFactory, VocabularyFactory,
)
from tests.test_survey_record_mapping import patient, response_at  # noqa: F401

pytestmark = pytest.mark.django_db

TYPE_CONCEPT = 32817


@pytest.fixture(autouse=True)
def _type_concept():
    ConceptFactory(concept_id=TYPE_CONCEPT, concept_name='EHR', concept_code=str(TYPE_CONCEPT))


def _approved(field, code, concept_id, name):
    """An approved Measurement mapping, so the field has a projection to write."""
    concept = ConceptFactory(
        concept_id=concept_id, concept_code=code, concept_name=name,
        vocabulary=VocabularyFactory(vocabulary_id='LOINC', vocabulary_name='LOINC'),
        domain=DomainFactory(domain_id='Measurement', domain_name='Measurement'))
    FieldConceptMapping.objects.create(
        field_name=field, concept=concept, vocabulary_id='LOINC', concept_code=code,
        omop_table='Measurement', status='approved', value_kind='number')
    return concept


def _concept(code, name):
    """A concept the vocabulary does not resolve as LOINC: a display or name match."""
    return ConceptFactory(
        concept_id=int(code.replace('-', '')) if code.isdigit() else 900001,
        concept_code=code, concept_name=name,
        vocabulary=VocabularyFactory(vocabulary_id='Local', vocabulary_name='Local'),
        domain=DomainFactory(domain_id='Measurement', domain_name='Measurement'))


def _measurement(record, mid, day, value, *, concept=None, source=None, unit=None,
                 text=None):
    return Measurement.objects.create(
        measurement_id=mid, person=record.person,
        measurement_concept=concept, measurement_concept_id=concept.concept_id if concept else 0,
        measurement_date=day.date(), measurement_datetime=day,
        measurement_type_concept_id=TYPE_CONCEPT, value_as_number=value,
        value_as_string=text, measurement_source_value=source, unit_source_value=unit)


def _projections(*fields):
    descriptors = build_writable_field_descriptor()
    return {field: projection_for_descriptor(descriptors[field]) for field in fields}


def _dropped(record, patch, field, answered):
    return srm._newer_fields(
        patch, _projections(field), srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)


def test_a_newer_result_found_by_display_name_holds_the_answer_back(patient):  # noqa: F811
    """The scalar pass reads the generator's display names, not only routed codes."""
    record, _ = patient
    _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9801, newer, 11.0,
                 source='Hemoglobin [Mass/volume] in Blood', unit='g/dL')

    assert 'hemoglobin_g_dl' in _dropped(
        record, {'hemoglobin_g_dl': 12.0}, 'hemoglobin_g_dl', answered)


def test_a_newer_result_found_by_historical_concept_name_holds_the_answer_back(patient):  # noqa: F811
    """The legacy concept-name allowlist is a read path of the scalar pass too."""
    record, _ = patient
    _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9802, newer, 11.0,
                 concept=_concept('900002', 'hemoglobin'), unit='g/dL')

    assert 'hemoglobin_g_dl' in _dropped(
        record, {'hemoglobin_g_dl': 12.0}, 'hemoglobin_g_dl', answered)
    # The reader agrees: the legacy name is its own pass over the same field.
    assert _get_laboratory_data(record.person)['hemoglobin_g_dl'] == 11.0


def test_a_newer_unusable_count_by_display_name_holds_the_answer_back(patient):  # noqa: F811
    """The count reader takes the newest row it meets even when its unit cannot convert."""
    record, _ = patient
    _approved('anc_thousand_per_ul', '751-8', 751, 'Neutrophils')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9803, newer, 1.2,
                 source='Absolute Neutrophil Count', unit='furlongs')

    assert 'anc_thousand_per_ul' in _dropped(
        record, {'anc_thousand_per_ul': 1.5}, 'anc_thousand_per_ul', answered)
    # The record shows an explicit unknown, not the older answer and not an older row.
    assert _get_laboratory_data(record.person)['anc_thousand_per_ul'] is None


def test_a_newer_count_found_by_concept_name_holds_the_answer_back(patient):  # noqa: F811
    """The count selection's third route is the concept name (#2282)."""
    record, _ = patient
    _approved('anc_thousand_per_ul', '751-8', 751, 'Neutrophils')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9804, newer, 1.2,
                 concept=_concept('900003', 'Absolute Neutrophil Count'), unit='10*3/uL')

    assert 'anc_thousand_per_ul' in _dropped(
        record, {'anc_thousand_per_ul': 1.5}, 'anc_thousand_per_ul', answered)


def test_a_newer_text_only_count_holds_the_answer_back(patient):  # noqa: F811
    """The count reader takes a row with no number as an explicit unknown."""
    record, _ = patient
    _approved('anc_thousand_per_ul', '751-8', 751, 'Neutrophils')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9810, newer, None,
                 source='Absolute Neutrophil Count', text='<0.1')

    assert 'anc_thousand_per_ul' in _dropped(
        record, {'anc_thousand_per_ul': 1.5}, 'anc_thousand_per_ul', answered)
    assert _get_laboratory_data(record.person)['anc_thousand_per_ul'] is None


def test_a_newer_unconvertible_flc_row_holds_the_answer_back(patient):  # noqa: F811
    """The FLC pass keeps the newest row's number even when it cannot convert the unit."""
    record, _ = patient
    _approved('kappa_flc', '36916-5', 36916, 'Kappa light chains')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9805, newer, 2.5,
                 source='Kappa free light chains', unit='furlongs')

    assert 'kappa_flc' in _dropped(record, {'kappa_flc': 3.0}, 'kappa_flc', answered)
    # The reader shows the lab's own number for an unconvertible FLC row (#640).
    assert float(_get_laboratory_data(record.person)['kappa_flc']) == 2.5


def test_a_newer_unusable_chemistry_result_holds_the_answer_back(patient):  # noqa: F811
    """A pair the reader cannot convert is an explicit unknown, not an invitation."""
    record, _ = patient
    _approved('serum_calcium_mg_dl', '17861-6', 17861, 'Calcium')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9806, newer, 9.1,
                 concept=_concept('900004', 'calcium'), unit='furlongs')

    assert 'serum_calcium_mg_dl' in _dropped(
        record, {'serum_calcium_mg_dl': 8.9}, 'serum_calcium_mg_dl', answered)
    assert _get_laboratory_data(record.person)['serum_calcium_mg_dl'] is None


def test_qtcf_is_witnessed_by_its_concept_code(patient):  # noqa: F811
    """`_get_cll_data` re-reads concept 8632-1, which the mapped code does not name."""
    record, _ = patient
    # The curator's code is not 8632-1, so only the reader's own re-read finds it.
    _approved('qtcf_value', 'HK-QTCF', 900010, 'QTcF (local)')
    exact = _concept('8632-1', 'QTcF')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9807, newer, 4.2, concept=exact, source='8632-1')

    assert 'qtcf_value' in _dropped(record, {'qtcf_value': 4.5}, 'qtcf_value', answered)
    assert _get_cll_data(record.person)['qtcf_value'] == 4.2


def test_an_alias_coded_qtcf_row_is_a_witness(patient):  # noqa: F811
    """The lab pass writes QTcF through an approved alias when no 8632-1 row exists."""
    from omop_core.models import SourceCodeConceptMapping

    record, _ = patient
    concept = _approved('qtcf_value', '8632-1', 8632, 'QTcF')
    SourceCodeConceptMapping.objects.create(
        organization=None, source_vocabulary_id='LOINC', source_code='7777-7',
        target_concept=concept, status='approved', omop_table='Measurement')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9808, newer, 4.2, source='7777-7')

    assert 'qtcf_value' in _dropped(record, {'qtcf_value': 4.5}, 'qtcf_value', answered)
    assert _get_laboratory_data(record.person)['qtcf_value'] == 4.2
    assert 'qtcf_value' not in _get_cll_data(record.person)


def test_a_concept_coded_qtcf_row_wins_over_a_newer_alias_row(patient):  # noqa: F811
    """`_get_cll_data` runs after the lab pass and overwrites it, whatever the date."""
    from omop_core.models import SourceCodeConceptMapping

    record, _ = patient
    concept = _approved('qtcf_value', '8632-1', 8632, 'QTcF')
    SourceCodeConceptMapping.objects.create(
        organization=None, source_vocabulary_id='LOINC', source_code='7777-7',
        target_concept=concept, status='approved', omop_table='Measurement')
    answered = timezone.now() - dt.timedelta(days=2)
    _measurement(record, 9811, timezone.now() - dt.timedelta(days=3), 4.1,
                 concept=concept, source='8632-1')
    _measurement(record, 9812, timezone.now() - dt.timedelta(days=1), 4.2,
                 source='7777-7')

    # The record shows the older concept-coded value, so the later alias row is
    # not what answers the field: the answer between them stands.
    assert _dropped(record, {'qtcf_value': 4.5}, 'qtcf_value', answered) == set()
    assert _get_cll_data(record.person)['qtcf_value'] == 4.1


def test_an_older_display_name_result_holds_nothing_back(patient):  # noqa: F811
    record, _ = patient
    _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    answered = timezone.now() - dt.timedelta(days=1)
    older = timezone.now() - dt.timedelta(days=3)
    _measurement(record, 9809, older, 11.0,
                 source='Hemoglobin [Mass/volume] in Blood', unit='g/dL')

    assert _dropped(record, {'hemoglobin_g_dl': 12.0}, 'hemoglobin_g_dl', answered) == set()


def test_a_text_only_platelet_row_by_concept_name_holds_the_answer_back(patient):  # noqa: F811
    """The count reader's concept-name route wins over the legacy tables, number or not."""
    record, _ = patient
    _approved('platelet_count_thousand_per_ul', '777-3', 777, 'Platelets')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9813, newer, None,
                 concept=_concept('900005', 'platelet count'), text='<5')

    assert 'platelet_count_thousand_per_ul' in _dropped(
        record, {'platelet_count_thousand_per_ul': 120.0}, 'platelet_count_thousand_per_ul', answered)
    assert _get_laboratory_data(record.person)['platelet_count_thousand_per_ul'] is None


def test_a_routed_wbc_alias_does_not_witness_the_legacy_column(patient):  # noqa: F811
    """Only the 6690-2 and display-name paths write the legacy whole-blood count."""
    from omop_core.models import SourceCodeConceptMapping

    record, _ = patient
    concept = _approved('wbc_count_thousand_per_ul', '6690-2', 6690, 'Leukocytes')
    SourceCodeConceptMapping.objects.create(
        organization=None, source_vocabulary_id='LOINC', source_code='8888-8',
        target_concept=concept, status='approved', omop_table='Measurement')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9814, newer, 5.0, source='8888-8', unit='10*3/uL')

    dropped = srm._newer_fields(
        {'wbc_count_thousand_per_ul': 5.0, 'white_blood_cell_count': 5000}, {},
        srm._answer_groups({'record': []}), record.person, record, answered.date(), answered)

    assert 'wbc_count_thousand_per_ul' in dropped
    assert 'white_blood_cell_count' not in dropped


def test_an_flc_row_routed_to_one_chain_does_not_witness_the_other(patient):  # noqa: F811
    """The FLC pass keeps the routed field; the display name is only its fallback."""
    record, _ = patient
    kappa = _approved('kappa_flc', '36916-5', 36916, 'Kappa light chains')
    _approved('lambda_flc', '33944-0', 33944, 'Lambda light chains')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9815, newer, 3.0, concept=kappa,
                 source='Lambda free light chains', unit='mg/L')

    dropped = srm._newer_fields(
        {'kappa_flc': 3.5, 'lambda_flc': 2.0}, {}, srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)

    assert 'kappa_flc' in dropped
    assert 'lambda_flc' not in dropped


@pytest.mark.parametrize('extra', [{'confidence': 80}, {'is_erroneous': True}])
def test_a_newer_provisional_or_erroneous_row_holds_nothing_back(patient, extra):  # noqa: F811
    """Only a real row is a fact: a proposal and an entered-in-error row are not."""
    record, _ = patient
    _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    Measurement.objects.create(
        measurement_id=9816, person=record.person, measurement_concept_id=718,
        measurement_date=newer.date(), measurement_datetime=newer,
        measurement_type_concept_id=TYPE_CONCEPT, value_as_number=11.0,
        measurement_source_value='718-7', **extra)

    assert _dropped(record, {'hemoglobin_g_dl': 12.0}, 'hemoglobin_g_dl', answered) == set()


def test_a_beta2_microglobulin_measurement_is_witnessed_by_concept_code(patient):  # noqa: F811
    """`_get_cll_data` also answers this field from a Measurement at 48094-6."""
    record, _ = patient
    exact = _concept('48094-6', 'Beta-2-Microglobulin')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9817, newer, 2.4, concept=exact, source='48094-6')

    dropped = srm._newer_fields(
        {'serum_beta2_microglobulin_level': 2.0}, {}, srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)

    assert 'serum_beta2_microglobulin_level' in dropped


def test_every_reader_field_is_in_the_witness():
    """A new reader route that is not added here would reopen the hole silently."""
    from omop_core.services import patient_record_service as prs

    reader_fields = (
        set(prs.LAB_FIELDS)
        | set(prs._SOURCE_VALUE_LAB_FIELDS.values())
        | set(prs._LEGACY_LAB_CONCEPT_FIELDS.values())
        | set(prs.BLOOD_COUNT_CONCEPT_NAMES.values())
        | set(prs._CONCEPT_CODE_LAB_FIELDS.values())
        | set(prs._LEGACY_RESULT_SIBLINGS['wbc_count_thousand_per_ul'])
    )
    for field in reader_fields:
        assert field in prs._LAB_WITNESS_FIELDS, field
        assert prs._lab_field_family(field) <= prs._LAB_WITNESS_FIELDS, field


def test_a_newer_row_the_unit_proof_rejects_owns_a_crab_lab(patient):  # noqa: F811
    """`_read_values_in_source_units` removes a number that cannot be proved
    (#2249); for a CRAB lab its row still says a newer result exists (#3423)."""
    record, _ = patient
    concept = _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    ucum = VocabularyFactory(vocabulary_id='UCUM', vocabulary_name='UCUM')
    unit = ConceptFactory(concept_id=8713, concept_code='g/dL', concept_name='g/dL',
                          vocabulary=ucum, domain=DomainFactory(domain_id='Unit', domain_name='Unit'))
    answered = timezone.now() - dt.timedelta(days=3)
    _measurement(record, 9818, timezone.now() - dt.timedelta(days=5), 12.0,
                 concept=concept, source='718-7', unit='g/dL')
    Measurement.objects.create(
        measurement_id=9819, person=record.person, measurement_concept_id=0,
        measurement_date=(timezone.now() - dt.timedelta(days=1)).date(),
        measurement_datetime=timezone.now() - dt.timedelta(days=1),
        measurement_type_concept_id=TYPE_CONCEPT, value_as_number=110,
        measurement_source_value='Hemoglobin [Mass/volume] in Blood',
        unit_source_value='g/L', unit_concept=unit)

    # The older coded result does not come back, and neither does the answer:
    # the same as for a newer row in a unit the reader does not know.
    assert _dropped(record, {'hemoglobin_g_dl': 11.5}, 'hemoglobin_g_dl', answered) == {
        'hemoglobin_g_dl', 'hemoglobin_level', 'hemoglobin_level_units'}
    assert _get_laboratory_data(record.person)['hemoglobin_g_dl'] is None


def test_a_pair_unit_answer_alone_is_withheld_with_its_field(patient):  # noqa: F811
    """A patch naming only the pair's unit is still ordered by the canonical's row."""
    record, _ = patient
    _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    answered = timezone.now() - dt.timedelta(days=2)
    _measurement(record, 9820, timezone.now() - dt.timedelta(days=1), 11.0,
                 source='Hemoglobin [Mass/volume] in Blood', unit='g/dL')

    dropped = srm._newer_fields(
        {'hemoglobin_level_units': 'g/dL'}, {}, srm._answer_groups({'record': []}),
        record.person, record, answered.date(), answered)

    assert 'hemoglobin_level_units' in dropped


def test_a_historical_name_with_trailing_space_is_still_matched(patient):  # noqa: F811
    """The readers strip the concept name, so the candidate filter must too."""
    record, _ = patient
    _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    answered = timezone.now() - dt.timedelta(days=2)
    _measurement(record, 9821, timezone.now() - dt.timedelta(days=1), 11.0,
                 concept=_concept('900006', 'hemoglobin '), unit='g/dL')

    assert 'hemoglobin_g_dl' in _dropped(
        record, {'hemoglobin_g_dl': 12.0}, 'hemoglobin_g_dl', answered)


def test_a_routed_wbc_alias_with_the_display_name_keeps_the_legacy_column_alone(patient):  # noqa: F811
    """The coded pass claims the row, so the display pass never writes the legacy value."""
    from omop_core.models import SourceCodeConceptMapping

    record, _ = patient
    alias = ConceptFactory(
        concept_id=900007, concept_code='8888-8', concept_name='Leukocytes (alias)',
        vocabulary=VocabularyFactory(vocabulary_id='LOINC', vocabulary_name='LOINC'),
        domain=DomainFactory(domain_id='Measurement', domain_name='Measurement'))
    mapping = _approved('wbc_count_thousand_per_ul', '6690-2', 6690, 'Leukocytes')
    SourceCodeConceptMapping.objects.create(
        organization=None, source_vocabulary_id='LOINC', source_code='8888-8',
        target_concept=mapping, status='approved', omop_table='Measurement')
    answered = timezone.now() - dt.timedelta(days=2)
    _measurement(record, 9822, timezone.now() - dt.timedelta(days=1), 5.0,
                 concept=alias, source='White blood cell count', unit='10*3/uL')

    dropped = srm._newer_fields(
        {'wbc_count_thousand_per_ul': 5.0, 'white_blood_cell_count': 5000}, {},
        srm._answer_groups({'record': []}), record.person, record, answered.date(), answered)

    assert 'wbc_count_thousand_per_ul' in dropped
    assert 'white_blood_cell_count' not in dropped


def test_a_row_the_unit_proof_rejects_leaves_the_field_unknown(patient):  # noqa: F811
    """The exact mapping match must not answer from a number the readers reject,
    nor an older answer stand in for it (#3423)."""
    record, _ = patient
    concept = _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    ucum = VocabularyFactory(vocabulary_id='UCUM', vocabulary_name='UCUM')
    unit = ConceptFactory(concept_id=8713, concept_code='g/dL', concept_name='g/dL',
                          vocabulary=ucum, domain=DomainFactory(domain_id='Unit', domain_name='Unit'))
    answered = timezone.now() - dt.timedelta(days=2)
    Measurement.objects.create(
        measurement_id=9823, person=record.person, measurement_concept=concept,
        measurement_date=(timezone.now() - dt.timedelta(days=1)).date(),
        measurement_datetime=timezone.now() - dt.timedelta(days=1),
        measurement_type_concept_id=TYPE_CONCEPT, value_as_number=110,
        measurement_source_value='718-7',
        unit_source_value='g/L', unit_concept=unit)

    assert _dropped(record, {'hemoglobin_g_dl': 12.0}, 'hemoglobin_g_dl', answered) == {
        'hemoglobin_g_dl', 'hemoglobin_level', 'hemoglobin_level_units'}
    assert _get_laboratory_data(record.person).get('hemoglobin_g_dl') is None


def test_a_blocking_row_outside_the_candidates_is_still_read(patient):  # noqa: F811
    """The unit proof removes a whole test, so the blocker comes with the candidates."""
    record, _ = patient
    _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    shared = _concept('900008', 'Local hemoglobin')
    ucum = VocabularyFactory(vocabulary_id='UCUM', vocabulary_name='UCUM')
    unit = ConceptFactory(concept_id=8713, concept_code='g/dL', concept_name='g/dL',
                          vocabulary=ucum, domain=DomainFactory(domain_id='Unit', domain_name='Unit'))
    answered = timezone.now() - dt.timedelta(days=3)
    _measurement(record, 9824, timezone.now() - dt.timedelta(days=2), 12.0,
                 concept=shared, source='Hemoglobin [Mass/volume] in Blood', unit='g/dL')
    Measurement.objects.create(
        measurement_id=9825, person=record.person, measurement_concept=shared,
        measurement_date=(timezone.now() - dt.timedelta(days=1)).date(),
        measurement_datetime=timezone.now() - dt.timedelta(days=1),
        measurement_type_concept_id=TYPE_CONCEPT, value_as_number=110,
        measurement_source_value='LOCAL-HB', unit_source_value='g/L', unit_concept=unit)

    # The blocker shares the older row's test (the local concept code), so the
    # proof removes both; the record shows nothing for hemoglobin.
    assert _dropped(record, {'hemoglobin_g_dl': 11.5}, 'hemoglobin_g_dl', answered) == set()
    assert _get_laboratory_data(record.person).get('hemoglobin_g_dl') is None
