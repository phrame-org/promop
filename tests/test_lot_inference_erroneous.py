"""Rows marked entered-in-error never make a therapy line (#3182)."""
from datetime import date

import pytest

from omop_core.models import DrugExposure, ProcedureOccurrence
from omop_core.services.disease_episodes import regimen_episodes
from omop_core.services.lot_inference_service import _build_procedure_events, infer_lot_for_person
from omop_core.signals import suppress_patient_record_refresh
from tests.factories import (
    ConceptFactory, DrugExposureFactory, PersonFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db

TRANSPLANT_CODE = '425983008'


def _exposure(person, drug, start, **kwargs):
    with suppress_patient_record_refresh():
        exposure = DrugExposureFactory(
            person=person, drug_source_value=drug,
            drug_exposure_start_date=start, drug_exposure_end_date=start, **kwargs)
    exposure.refresh_from_db()
    return exposure


def _transplant(person, is_erroneous):
    VocabularyFactory(vocabulary_id='SNOMED')
    concept = ConceptFactory(concept_code=TRANSPLANT_CODE, vocabulary_id='SNOMED')
    with suppress_patient_record_refresh():
        return ProcedureOccurrence.objects.create(
            procedure_occurrence_id=3182, person=person, procedure_concept=concept,
            procedure_date=date(2024, 6, 1), procedure_type_concept=ConceptFactory(),
            procedure_source_value=TRANSPLANT_CODE, is_erroneous=is_erroneous)


def test_erroneous_exposures_alone_persist_no_line():
    person = PersonFactory()
    _exposure(person, 'bortezomib', date(2024, 1, 1), is_erroneous=True)

    assert infer_lot_for_person(person) == []
    assert not regimen_episodes(person).exists()


@pytest.mark.parametrize('passed_in', [False, True])
def test_an_erroneous_exposure_joins_no_line(passed_in):
    person = PersonFactory()
    real = _exposure(person, 'bortezomib', date(2024, 1, 1))
    _exposure(person, 'lenalidomide', date(2024, 1, 1), is_erroneous=True)
    kwargs = {'exposures': DrugExposure.objects.filter(person=person)} if passed_in else {}

    lots = infer_lot_for_person(person, dry_run=True, **kwargs)

    assert [lot.exposure_ids for lot in lots] == [[real.drug_exposure_id]]


@pytest.mark.parametrize('passed_in', [False, True])
@pytest.mark.parametrize('is_erroneous, expected', [(True, 0), (False, 1)])
def test_procedure_events_skip_erroneous_rows(passed_in, is_erroneous, expected):
    person = PersonFactory()
    procedure = _transplant(person, is_erroneous)
    kwargs = {'procedures': [procedure]} if passed_in else {}

    assert len(_build_procedure_events(person, **kwargs)) == expected
