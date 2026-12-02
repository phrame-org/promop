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
    """`_get_cll_data` re-reads 8632-1 by concept code, whatever the mapping says."""
    record, _ = patient
    concept = _approved('qtcf_value', '8632-1', 8632, 'QTcF')
    # The mapping names another source, so the projection alone would not match.
    FieldConceptMapping.objects.filter(field_name='qtcf_value').update(source_value='QTcF')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9807, newer, 4.2, concept=concept, source='8632-1')

    assert 'qtcf_value' in _dropped(record, {'qtcf_value': 4.5}, 'qtcf_value', answered)
    assert _get_cll_data(record.person)['qtcf_value'] == 4.2


def test_an_alias_coded_qtcf_row_is_not_a_witness(patient):  # noqa: F811
    """The QTcF reader never sees an alias-coded row, so withholding would be wrong."""
    from omop_core.models import SourceCodeConceptMapping

    record, _ = patient
    concept = _approved('qtcf_value', '8632-1', 8632, 'QTcF')
    SourceCodeConceptMapping.objects.create(
        organization=None, source_vocabulary_id='LOINC', source_code='7777-7',
        target_concept=concept, status='approved', omop_table='Measurement')
    answered = timezone.now() - dt.timedelta(days=2)
    newer = timezone.now() - dt.timedelta(days=1)
    _measurement(record, 9808, newer, 4.2, source='7777-7')

    assert _dropped(record, {'qtcf_value': 4.5}, 'qtcf_value', answered) == set()
    assert 'qtcf_value' not in _get_cll_data(record.person)


def test_an_older_display_name_result_holds_nothing_back(patient):  # noqa: F811
    record, _ = patient
    _approved('hemoglobin_g_dl', '718-7', 718, 'Hemoglobin')
    answered = timezone.now() - dt.timedelta(days=1)
    older = timezone.now() - dt.timedelta(days=3)
    _measurement(record, 9809, older, 11.0,
                 source='Hemoglobin [Mass/volume] in Blood', unit='g/dL')

    assert _dropped(record, {'hemoglobin_g_dl': 12.0}, 'hemoglobin_g_dl', answered) == set()
