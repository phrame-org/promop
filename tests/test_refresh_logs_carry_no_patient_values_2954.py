"""The refresh path's log lines carry no patient value (#2954).

CancerBot installs omop_core, so these records reach its server logs and, as
breadcrumbs, its Sentry events. A log says which field, which person and what
kind of failure; the value, the source text and the exception's message stay
in the record, under its access controls.
"""
import ast
import logging
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from omop_core import signals
from omop_core.models import FieldConceptMapping
from omop_core.services import provisional_record
from omop_core.services.lot_regimens import _best_subset_match
from omop_core.services.patient_record_service import refresh_patient_record
from tests.factories import ConceptFactory, MeasurementFactory, PersonFactory, VocabularyFactory

SENTINEL = 'QZX2954'


def _everything(records):
    # What any handler could print or ship: the message, its raw arguments and
    # an attached exception.
    return '\n'.join(
        f'{r.getMessage()} {r.args!r} {r.exc_info!r} {r.exc_text!r}' for r in records
    )


@pytest.mark.django_db
@pytest.mark.parametrize('code, field', [
    ('777-3', 'platelet_count_thousand_per_ul'),
    ('6690-2', 'wbc_count_thousand_per_ul'),
])
def test_an_unreadable_count_unit_is_logged_as_present_not_spelled(code, field, caplog):
    person = PersonFactory()
    concept = ConceptFactory(concept_code=code, vocabulary=VocabularyFactory(vocabulary_id='LOINC'))
    FieldConceptMapping.objects.create(
        field_name=field, concept=concept, vocabulary_id='LOINC', concept_code=code,
        status='approved', omop_table='measurement', source_value=code, value_kind='number',
    )
    MeasurementFactory(
        person=person, measurement_concept=concept, measurement_source_value=code,
        measurement_date=date(2024, 1, 1), value_as_number=4.2,
        unit_source_value=f'{SENTINEL}/uL',
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refresh_patient_record(person)

    skipped = [r for r in caplog.records if 'skipped' in r.getMessage()]
    assert skipped, 'the diagnostic still fires'
    assert any('present' in r.getMessage() for r in skipped)
    assert SENTINEL not in _everything(caplog.records)


@pytest.mark.django_db
def test_an_unreadable_creatinine_unit_is_logged_as_present_not_spelled(caplog):
    person = PersonFactory()
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(
            concept_code='2160-0', concept_name='Creatinine',
            vocabulary=VocabularyFactory(vocabulary_id='LOINC')),
        measurement_source_value='Lab 2160-0', measurement_date='2024-01-15',
        value_as_number=3.4, unit_source_value=SENTINEL,
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refresh_patient_record(person)

    [skipped] = [r for r in caplog.records if r.getMessage().startswith('serum_creatinine_mg_dl skipped')]
    assert '(present)' in skipped.getMessage()
    assert SENTINEL not in _everything(caplog.records)


def test_a_failed_signal_refresh_is_logged_by_type_not_message(monkeypatch, caplog):
    def fail(_person):
        raise RuntimeError(f'Failing row contains ({SENTINEL}, 1985-08-01)')

    monkeypatch.setattr(
        'omop_core.services.patient_record_service.refresh_patient_record', fail)
    with caplog.at_level(logging.WARNING, logger='omop_core.signals'):
        signals._refresh_for_instance(SimpleNamespace(person=object(), person_id=42))

    [record] = [r for r in caplog.records if r.name == 'omop_core.signals']
    assert 'person_id=42' in record.getMessage()
    assert 'error=RuntimeError' in record.getMessage()
    assert SENTINEL not in _everything(caplog.records)


@pytest.mark.django_db
def test_a_failed_provisional_pass_is_an_error_without_its_message(monkeypatch, caplog):
    def fail(*_args, **_kwargs):
        raise RuntimeError(f'Failing row contains ({SENTINEL})')

    monkeypatch.setattr(provisional_record, 'provisional_values', fail)
    person = PersonFactory()
    with caplog.at_level(logging.ERROR, logger=provisional_record.__name__):
        provisional_record.write_provisional_pair(person, snapshot=None, record=None)

    [record] = [r for r in caplog.records if r.name == provisional_record.__name__]
    # Still an ERROR, so a host that reports ERROR records still reports it once.
    assert record.levelno == logging.ERROR
    assert record.exc_info is None
    assert 'error=RuntimeError' in record.getMessage()
    assert SENTINEL not in _everything(caplog.records)


def test_no_provisional_or_signal_failure_is_logged_with_its_traceback():
    # The seven provisional catches and the signal's: a traceback carries the
    # exception's message. Each logs by type through describe_failure instead.
    root = Path(__file__).resolve().parent.parent / 'omop_core'
    offenders = []
    for path in (root / 'services' / 'provisional_record.py', root / 'signals.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr == 'exception' or any(k.arg == 'exc_info' for k in node.keywords):
                offenders.append(f'{path.name}:{node.lineno}')
    assert offenders == []


def test_an_ambiguous_regimen_is_audited_without_the_drugs():
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    audit = logging.getLogger('audit')  # propagate=False in settings: caplog would miss it
    audit.addHandler(handler)
    previous = audit.level
    audit.setLevel(logging.INFO)
    try:
        drugs = frozenset({f'{SENTINEL}a', f'{SENTINEL}b', f'{SENTINEL}c'})
        table = {frozenset({f'{SENTINEL}a', f'{SENTINEL}b'}): 'X',
                 frozenset({f'{SENTINEL}b', f'{SENTINEL}c'}): 'Y'}
        assert _best_subset_match(drugs, table) is None
    finally:
        audit.removeHandler(handler)
        audit.setLevel(previous)

    [record] = records
    assert '"regimen_match_ambiguous"' in record.getMessage()
    assert '"drug_count": 3' in record.getMessage()
    assert SENTINEL not in _everything(records)
