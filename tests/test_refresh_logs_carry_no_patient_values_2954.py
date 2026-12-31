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
@pytest.mark.parametrize('code, field, reason', [
    ('777-3', 'platelet_count_thousand_per_ul', 'unsupported_unit'),
    ('6690-2', 'wbc_count_thousand_per_ul', None),
])
def test_an_unreadable_count_unit_is_logged_as_present_not_spelled(code, field, reason, caplog):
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
    if reason is not None:
        assert any(reason in r.getMessage() for r in skipped)
    assert all('present' in r.getMessage() for r in skipped)
    assert SENTINEL not in _everything(caplog.records)


@pytest.mark.django_db
def test_a_count_row_without_a_value_is_logged_as_unavailable_value(caplog):
    person = PersonFactory()
    concept = ConceptFactory(
        concept_code='777-3', vocabulary=VocabularyFactory(vocabulary_id='LOINC'))
    FieldConceptMapping.objects.create(
        field_name='platelet_count_thousand_per_ul', concept=concept,
        vocabulary_id='LOINC', concept_code='777-3', status='approved',
        omop_table='measurement', source_value='777-3', value_kind='number',
    )
    MeasurementFactory(
        person=person, measurement_concept=concept, measurement_source_value='777-3',
        measurement_date=date(2024, 1, 1), value_as_number=None,
        unit_source_value='10*3/uL',
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refresh_patient_record(person)

    skipped = [r for r in caplog.records
               if r.getMessage().startswith('platelet_count_thousand_per_ul projection skipped')]
    assert skipped
    assert all('unavailable_value' in r.getMessage() for r in skipped)
    assert all('(unit present)' in r.getMessage() for r in skipped)


@pytest.mark.django_db
@pytest.mark.parametrize('code, prefix', [
    ('718-7', 'Hemoglobin projection skipped'),
    ('2160-0', 'Serum creatinine projection skipped'),
    ('1968-7', 'Direct bilirubin projection skipped'),
    ('1751-7', 'Chemistry projection skipped'),
])
def test_an_unreadable_chemistry_unit_is_logged_as_present_not_spelled(code, prefix, caplog):
    person = PersonFactory()
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(
            concept_code=code, vocabulary=VocabularyFactory(vocabulary_id='LOINC')),
        measurement_source_value=f'Lab {code}', measurement_date=date(2024, 1, 15),
        value_as_number=3.4, unit_source_value=SENTINEL,
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refresh_patient_record(person)

    skipped = [r for r in caplog.records if r.getMessage().startswith(prefix)]
    assert skipped
    assert all('unusable_unit' in r.getMessage() for r in skipped)
    assert all('(unit present)' in r.getMessage() for r in skipped)
    assert SENTINEL not in _everything(caplog.records)


@pytest.mark.django_db
def test_a_readable_unit_with_an_out_of_range_value_is_not_blamed(caplog):
    person = PersonFactory()
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(
            concept_code='718-7', vocabulary=VocabularyFactory(vocabulary_id='LOINC')),
        measurement_source_value='Lab 718-7', measurement_date=date(2024, 1, 15),
        value_as_number=100000, unit_source_value='g/dL',
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refresh_patient_record(person)

    skipped = [r for r in caplog.records
               if r.getMessage().startswith('Hemoglobin projection skipped')]
    assert skipped
    assert all('out_of_range' in r.getMessage() for r in skipped)
    assert all('(unit present)' in r.getMessage() for r in skipped)


@pytest.mark.django_db
def test_a_value_the_converter_refuses_is_named_unusable_value(caplog):
    person = PersonFactory()
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(
            concept_code='1968-7', vocabulary=VocabularyFactory(vocabulary_id='LOINC')),
        measurement_source_value='Lab 1968-7', measurement_date=date(2024, 1, 15),
        value_as_number=100_000_000, unit_source_value='mg/dL',
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refresh_patient_record(person)

    skipped = [r for r in caplog.records
               if r.getMessage().startswith('Direct bilirubin projection skipped')]
    assert skipped
    assert all('unusable_value' in r.getMessage() for r in skipped)
    assert all('(unit present)' in r.getMessage() for r in skipped)


@pytest.mark.django_db
def test_an_absent_unit_is_named_without_its_text(caplog):
    person = PersonFactory()
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(
            concept_code='718-7', vocabulary=VocabularyFactory(vocabulary_id='LOINC')),
        measurement_source_value='Lab 718-7', measurement_date=date(2024, 1, 15),
        value_as_number=100000, unit_source_value=None,
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refresh_patient_record(person)

    skipped = [r for r in caplog.records
               if r.getMessage().startswith('Hemoglobin projection skipped')]
    assert skipped
    assert all('out_of_range' in r.getMessage() for r in skipped)
    assert all('(unit absent)' in r.getMessage() for r in skipped)


@pytest.mark.django_db
def test_an_unreadable_creatinine_legacy_unit_is_logged_as_present_not_spelled(caplog):
    person = PersonFactory()
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(
            concept_code='LOCAL', concept_name='Creatinine',
            vocabulary=VocabularyFactory(vocabulary_id='LOCAL')),
        measurement_source_value='CREAT', measurement_date=date(2024, 1, 15),
        value_as_number=3.4, unit_source_value=SENTINEL,
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refresh_patient_record(person)

    skipped = [r for r in caplog.records
               if r.getMessage().startswith('Serum creatinine legacy pair skipped')]
    assert skipped
    assert all('unusable_unit' in r.getMessage() for r in skipped)
    assert all('(unit present)' in r.getMessage() for r in skipped)
    assert SENTINEL not in _everything(caplog.records)


@pytest.mark.django_db
def test_an_unreadable_flc_unit_is_logged_as_present_not_spelled(caplog):
    person = PersonFactory()
    MeasurementFactory(
        person=person,
        measurement_concept=ConceptFactory(
            concept_code='36916-5', vocabulary=VocabularyFactory(vocabulary_id='LOINC')),
        measurement_source_value='36916-5', measurement_date=date(2024, 1, 1),
        value_as_number=12.5, unit_source_value=SENTINEL,
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        refresh_patient_record(person)

    flc = [r for r in caplog.records if r.getMessage().startswith('FLC projected without unit conversion')]
    assert flc and all('(present)' in r.getMessage() for r in flc)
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


def test_a_failed_signal_diagnostic_does_not_break_the_signal(monkeypatch, caplog):
    def fail(_person):
        raise RuntimeError(f'Failing row contains ({SENTINEL})')

    def broken(*_args, **_kwargs):
        raise RuntimeError('diagnostic failed')

    monkeypatch.setattr(
        'omop_core.services.patient_record_service.refresh_patient_record', fail)
    monkeypatch.setattr('omop_core.services.rederivation_preview.describe_failure', broken)
    with caplog.at_level(logging.WARNING, logger='omop_core.signals'):
        signals._refresh_for_instance(SimpleNamespace(person=object(), person_id=42))

    [record] = [r for r in caplog.records if r.name == 'omop_core.signals']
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


@pytest.mark.django_db
def test_a_failed_provisional_diagnostic_does_not_break_the_pass(monkeypatch, caplog):
    def fail(*_args, **_kwargs):
        raise RuntimeError(f'Failing row contains ({SENTINEL})')

    def broken(*_args, **_kwargs):
        raise RuntimeError('diagnostic failed')

    monkeypatch.setattr(provisional_record, 'provisional_values', fail)
    monkeypatch.setattr('omop_core.services.rederivation_preview.describe_failure', broken)
    person = PersonFactory()
    with caplog.at_level(logging.ERROR, logger=provisional_record.__name__):
        provisional_record.write_provisional_pair(person, snapshot=None, record=None)

    [record] = [r for r in caplog.records if r.name == provisional_record.__name__]
    assert 'error=RuntimeError' in record.getMessage()
    assert SENTINEL not in _everything(caplog.records)


def test_no_provisional_or_signal_failure_is_logged_with_its_traceback():
    # The seven provisional catches and the signal's: a traceback carries the
    # exception's message, and so does passing the exception object as a log
    # argument. Each logs by type through describe_failure instead.
    root = Path(__file__).resolve().parent.parent / 'omop_core'
    log_methods = {'debug', 'info', 'warning', 'error', 'exception', 'critical'}
    offenders = []
    for path in (root / 'services' / 'provisional_record.py', root / 'signals.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr not in log_methods:
                continue
            if node.func.attr == 'exception' or any(k.arg == 'exc_info' for k in node.keywords):
                offenders.append(f'{path.name}:{node.lineno}')
                continue
            for arg in node.args:
                if _renders_exception(arg):
                    offenders.append(f'{path.name}:{node.lineno}')
                    break
    assert offenders == []


def _renders_exception(node):
    """A log argument that would print the exception's message."""
    if isinstance(node, ast.Name):
        return node.id == 'exc'
    if isinstance(node, ast.Call):
        return (isinstance(node.func, ast.Name) and node.func.id in {'str', 'repr'}
                and bool(node.args) and isinstance(node.args[0], ast.Name)
                and node.args[0].id == 'exc')
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(part, ast.Name) and part.id == 'exc'
                   for part in ast.walk(node))
    return False


def _audit_records():
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    audit = logging.getLogger('audit')  # propagate=False in settings: caplog would miss it
    audit.addHandler(handler)
    return audit, handler, records


def test_an_ambiguous_regimen_is_audited_without_the_drugs():
    audit, handler, records = _audit_records()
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


def test_a_failure_in_an_installed_package_still_names_its_place(monkeypatch):
    # CancerBot installs omop_core under site-packages: its own frames must not
    # be skipped as a library's, or a failure is logged by type alone.
    import traceback

    from omop_core.services import rederivation_preview

    # The constant itself, not only the branch: a wrong dirname count or a
    # moved module would leave every own frame skipped as a library's.
    assert rederivation_preview._THIS_FILE.startswith(rederivation_preview._OWN_PACKAGES[0])

    installed = '/venv/lib/python3.12/site-packages/'
    monkeypatch.setattr(rederivation_preview, '_OWN_PACKAGES', (f'{installed}omop_core/',))
    frames = [
        traceback.FrameSummary(f'{installed}omop_core/services/patient_record_service.py',
                               1200, 'refresh_patient_record', lookup_line=False),
        traceback.FrameSummary(f'{installed}psycopg/cursor.py', 97, 'execute', lookup_line=False),
    ]

    assert rederivation_preview._app_location(frames) == (
        'patient_record_service.py:1200 in refresh_patient_record')


@pytest.mark.django_db
def test_a_skipped_episode_is_audited_without_its_line():
    from omop_core.services.episode_service import upsert_therapy_line_episode

    audit, handler, records = _audit_records()
    try:
        # No Treatment Regimen concept in the test vocabulary: the upsert skips.
        result = upsert_therapy_line_episode(PersonFactory(), line_number=7319)
    finally:
        audit.removeHandler(handler)

    assert result.episode is None
    [record] = [r for r in records if 'episode_upsert_skipped' in r.getMessage()]
    assert '7319' not in _everything([record])


@pytest.mark.django_db
def test_a_therapy_concept_missing_from_the_vocabulary_is_audited_without_it():
    from omop_core.services.mappings import CONCEPT_TREATMENT_REGIMEN
    from omop_core.services.omop_write_service import _sync_therapy_line

    ConceptFactory(concept_id=CONCEPT_TREATMENT_REGIMEN, concept_code=str(CONCEPT_TREATMENT_REGIMEN))
    patient_info = SimpleNamespace(
        first_line_therapy=f'{SENTINEL} regimen', first_line_start_date=None,
        first_line_end_date=None, first_line_outcome=None,
        first_line_therapy_concept_id=987602954)
    audit, handler, records = _audit_records()
    try:
        try:
            _sync_therapy_line(PersonFactory(), patient_info, 7319, 'first_line', date(2024, 1, 1))
        except Exception:  # noqa: BLE001 -- only the audit line before the write is under test
            pass
    finally:
        audit.removeHandler(handler)

    [record] = [r for r in records if 'therapy_concept_not_in_vocab' in r.getMessage()]
    for value in ('987602954', '7319', SENTINEL):
        assert value not in _everything([record])
