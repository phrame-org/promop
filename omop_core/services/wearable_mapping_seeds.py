"""What the wearable mapping seeders own, what a database is missing, and what ingest can emit (#3317).

The wearable mapping rows (``SourceCodeConceptMapping`` with no organization,
under a device or wearable vocabulary) come from three seeders, and only from
them: ``seed_wearable_device_mappings`` (Apple, Apple Watch, Garmin, Oura, WHOOP,
Health Connect), ``seed_openwearables_mappings`` (OpenWearables) and
``seed_hl7_phr_mappings`` (HL7-PHR, and the HealthKit and Health Connect codes
its table maps). A migration never loads them. Their lists are the single
source: this module reads them, it does not copy them.

``ensure_wearable_mappings`` uses ``missing_rows`` to say which rows a database
lacks and to load them; ``emitted_codes`` and ``uncovered_codes`` hold the codes
the ingest paths can write to the seeds, so a code added without a seed row is
found by that command's ``--check`` and by a test.
"""

import ast
import functools
import importlib
from dataclasses import dataclass
from pathlib import Path

from omop_core.models import Concept, SourceCodeConceptMapping

SERVICES_DIR = Path(__file__).resolve().parent

# The seeders that own wearable rows, in the order they run. Others
# (seed_hklabs_mappings: lab codes) are not wearable and are not run here.
SEEDERS = ('seed_wearable_device_mappings', 'seed_openwearables_mappings', 'seed_hl7_phr_mappings')


@dataclass(frozen=True)
class SeedRow:
    """One row a seeder holds: where it lives and the concept it is proposed at."""

    vocabulary: str
    code: str
    seeder: str
    target: tuple | None   # (vocabulary_id, concept_code), None where the seed names none

    @property
    def key(self):
        return (self.vocabulary, self.code)


def overlapping_codes() -> dict:
    """``(vocabulary, code)`` held by more than one seeder -> the seeders that hold it. Should be empty.

    The seeders each own distinct source codes (#3338). A code in two would be seeded by whichever
    runs first, with that seeder's destination, category and status.
    """
    holders = {}
    for seeder, rows in _rows_by_seeder():
        for row in rows:
            holders.setdefault(row.key, []).append(seeder)
    return {key: seeders for key, seeders in holders.items() if len(set(seeders)) > 1}


def seed_rows() -> list[SeedRow]:
    """Every wearable mapping row the seeders hold, once each.

    The seeders own distinct codes (``overlapping_codes`` is empty, and a test says so). Were one
    ever held twice, the first seeder to hold it wins here rather than the deploy-time load failing.
    """
    rows = {}
    for _seeder, seeder_rows in _rows_by_seeder():
        for row in seeder_rows:
            rows.setdefault(row.key, row)
    return list(rows.values())


def _rows_by_seeder() -> list:
    """``[(seeder, [SeedRow, ...]), ...]``: what each seeder holds, in the order they run."""
    command = 'omop_core.management.commands.'
    device = importlib.import_module(command + 'seed_wearable_device_mappings')
    openwearables = importlib.import_module(command + 'seed_openwearables_mappings')
    hl7 = importlib.import_module(command + 'seed_hl7_phr_mappings')

    device_rows, ow_rows, hl7_rows = [], [], []
    for vocabulary, metrics, *_rest in device.device_seed_sets():
        for code, _name, _unit, _domain, t_vocab, t_code, _key in metrics:
            device_rows.append(SeedRow(vocabulary, code, SEEDERS[0], (t_vocab, t_code)))
    for code, _name, _unit, _domain, t_vocab, t_code in openwearables.OPENWEARABLES_METRICS:
        ow_rows.append(SeedRow(openwearables.VOCABULARY_ID, code, SEEDERS[1],
                               (t_vocab, t_code) if t_vocab and t_code else None))
    for vocabulary, metrics, *_rest in hl7.SEED_SETS:
        for code, _name, _unit, _domain, t_vocab, t_code in metrics:
            hl7_rows.append(SeedRow(vocabulary, code, SEEDERS[2],
                                    (t_vocab, t_code) if t_vocab and t_code else None))
    return [(SEEDERS[0], device_rows), (SEEDERS[1], ow_rows), (SEEDERS[2], hl7_rows)]


def present_keys(rows=None) -> set:
    """``(vocabulary, code)`` of the seed rows a database already holds (a global row, any status)."""
    rows = seed_rows() if rows is None else rows
    vocabularies = {row.vocabulary for row in rows}
    return set(
        SourceCodeConceptMapping.objects
        .filter(organization__isnull=True, source_vocabulary_id__in=vocabularies)
        .values_list('source_vocabulary_id', 'source_code'))


def missing_rows():
    """``(loadable, waiting)``: the seed rows the database lacks.

    *waiting* are those whose proposed concept is not loaded; the seeders skip
    them and add them once it is. *loadable* are the rest.
    """
    rows = seed_rows()
    present = present_keys(rows)
    missing = [row for row in rows if row.key not in present]
    targets = {row.target for row in missing if row.target}
    loaded = set()
    for vocabulary in {vocab for vocab, _code in targets}:
        codes = {code for vocab, code in targets if vocab == vocabulary}
        loaded.update(
            (vocabulary, code) for code in Concept.objects
            .filter(vocabulary_id=vocabulary, concept_code__in=codes)
            .values_list('concept_code', flat=True))
    loadable = [row for row in missing if not row.target or row.target in loaded]
    waiting = [row for row in missing if row.target and row.target not in loaded]
    return loadable, waiting


def import_queued() -> list[SeedRow]:
    """The device seeder's rows that a device import queued first and a run would adopt (#3373).

    A sync can store a metric before the deploy step has created its seed row;
    the import then queues the code itself (``wearable_rows.queue_unmapped``),
    and the row is no longer missing. The device seeder gives such a row the
    seed's destination while nobody has touched it
    (``seed_wearable_device_mappings._adopt_import_queued``, whose rule this
    repeats to report it): still proposed, the import's stamp, no proposer,
    reviewer, curator's save or note, and a destination that is empty, or is
    already the seed's where the seed approves the row. Rows whose concept is not
    loaded are left out: the seeder skips them.
    """
    from omop_core.services.wearable_rows import ORIGIN_SYSTEM

    device = importlib.import_module('omop_core.management.commands.seed_wearable_device_mappings')
    wanted = {}
    for vocabulary, metrics, _origin, _categories, _classes, _keys, seed_status in device.device_seed_sets():
        for code, _name, _unit, _domain, t_vocab, t_code, _key in metrics:
            wanted.setdefault((vocabulary, code),
                              ((t_vocab, t_code), device.seeded_status(vocabulary, code, seed_status)))
    held = list(
        SourceCodeConceptMapping.objects
        .filter(organization__isnull=True, status='proposed', origin_system=ORIGIN_SYSTEM,
                proposed_by__isnull=True, reviewer__isnull=True, updated_by__isnull=True,
                curator_note_at__isnull=True,
                source_vocabulary_id__in={vocabulary for vocabulary, _code in wanted})
        .values_list('source_vocabulary_id', 'source_code', 'target_concept_id'))
    candidates = [(vocabulary, code, held_id, *wanted[(vocabulary, code)])
                  for vocabulary, code, held_id in held if (vocabulary, code) in wanted]
    # The seed's concepts that are loaded, by (vocabulary, code): a row whose
    # concept is not loaded is skipped by the seeder, so it is not reported.
    loaded = {}
    for vocabulary in {target[0] for *_row, target, _status in candidates}:
        loaded.update(
            ((vocabulary, concept_code), concept_id) for concept_code, concept_id in Concept.objects
            .filter(vocabulary_id=vocabulary,
                    concept_code__in={target[1] for *_row, target, _status in candidates
                                      if target[0] == vocabulary})
            .values_list('concept_code', 'concept_id'))
    found = []
    for vocabulary, code, held_id, target, status in candidates:
        concept_id = loaded.get(target)
        if concept_id is None:
            continue
        # As the seeder asks it: no destination, or already the seed's where it approves.
        if held_id is None or (status == 'approved' and held_id == concept_id):
            found.append(SeedRow(vocabulary, code, SEEDERS[0], target))
    return sorted(found, key=lambda row: row.key)


# ── What the ingest paths can emit ──────────────────────────────────────────

# Modules (under omop_core/services) whose string literals name the metrics a
# device's reader writes. A device's source code is its metric key behind the
# device's prefix (wearable_rows.device_codes), so a metric literal in the
# reader is a code the seed must hold.
DEVICE_READERS = {
    'Garmin': ('garmin_oauth', 'garmin_connect'),
    'Oura': ('oura_parser', 'oura_oauth'),
    'Whoop': ('whoop_parser',),
}

# Literals in those readers that are a metric's name by coincidence: an
# intermediate key, not a reading written under that metric. Add one here only
# after checking the reader never writes it as ``metric_key``.
NOT_EMITTED = {
    ('Oura', 'heart_rate'),   # the key of the heart-rate series, summarised to hr_24h_*
}

# Codes a reader emits that no seeder holds yet. ``test_wearable_mapping_seeds``
# asserts each is still missing, so an entry goes when its row is added.
KNOWN_UNSEEDED = {
    # Health Connect's HRV is RMSSD (wearable_rows.HEALTH_CONNECT_CODES); only
    # the HL7 PHR table's own Health Connect names are seeded.
    ('HealthConnect', 'HeartRateVariabilityRmssdRecord'),
}


def _string_literals(module):
    tree = ast.parse((SERVICES_DIR / f'{module}.py').read_text())
    return {node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)}


@functools.lru_cache(maxsize=1)
def emitted_codes() -> set:
    """``(vocabulary, source_code)`` for every code the ingest paths can write.

    - Apple: every code of ``apple_metric_codes()`` (the export parser's types,
      the phone sync's, sleep and the derived metrics).
    - Apple Watch: ``watch_<metric>`` for each of ``APPLE_WATCH_METRICS``, the
      metrics the phone sync counts again for the watch (#3390).
    - Health Connect: ``HEALTH_CONNECT_CODES`` and the metrics the Open
      Wearables Android reader maps, each under its Health Connect code.
    - Garmin, Oura, WHOOP: the metric names that appear as literals in the
      device's reader, behind the device's prefix.
    """
    from omop_core.services import mappings, open_wearables, wearable_rows
    from omop_core.services.wearable_parsers import apple_metric_codes

    codes = {('Apple', code) for code in apple_metric_codes().values()}
    codes |= {('AppleWatch', wearable_rows.WATCH_CODE_PREFIX + metric) for metric in mappings.APPLE_WATCH_METRICS}
    codes |= {('HealthConnect', code) for code in wearable_rows.HEALTH_CONNECT_CODES.values()}
    codes |= {('HealthConnect', wearable_rows.HEALTH_CONNECT_CODES.get(metric, metric))
              for metric in open_wearables._ANDROID_TYPE_MAP.values()}

    metrics = (set(mappings.WEARABLE_FIELD_CODES) | set(mappings.WEARABLE_DEVICE_ONLY_METRICS)
               | set(mappings.WEARABLE_PHONE_METRICS))
    prefixes = {'Garmin': '', 'Oura': wearable_rows.OURA_CODE_PREFIX, 'Whoop': wearable_rows.WHOOP_CODE_PREFIX}
    for vocabulary, modules in DEVICE_READERS.items():
        literals = set().union(*(_string_literals(module) for module in modules))
        codes |= {(vocabulary, prefixes[vocabulary] + metric)
                  for metric in literals & metrics if (vocabulary, metric) not in NOT_EMITTED}
    return codes


def uncovered_codes() -> list:
    """The emitted ``(vocabulary, code)`` no seeder holds, less ``KNOWN_UNSEEDED``, sorted."""
    held = {row.key for row in seed_rows()}
    return sorted(emitted_codes() - held - KNOWN_UNSEEDED)
