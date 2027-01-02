"""
Management command: import_org_patients

Imports patients from a JSON file produced by export_org_patients into a
target organization. Designed for reproducing published benchmark results
from a Zenodo data bundle.

Usage:
    DATABASE_URL="..." python manage.py import_org_patients synthea-bc.json --org synthea-bc
    DATABASE_URL="..." python manage.py import_org_patients synthea-bc.json --org synthea-bc --dry-run
    DATABASE_URL="..." python manage.py import_org_patients synthea-bc.json --org synthea-bc --replace
    DATABASE_URL="..." python manage.py import_org_patients synthea-bc.json --org synthea-bc --create-org

The importer:
  - Resolves (or creates) the target organization
  - For each patient in the export file:
      * Creates a Person record using the original person_id if it is free;
        skips if taken and --replace is not set; deletes and reimports if
        --replace is set
      * Creates all OMOP CDM rows with fresh sequence-backed PKs
      * Derives PatientRecord from those rows via refresh_patient_record,
        the same path every other write obeys. With --snapshot-patient-record
        the exported projection is written verbatim instead, preserving
        enriched values that have no OMOP row behind them and therefore
        cannot be re-derived — required to reproduce published benchmark
        numbers exactly.
      * Export keys that no longer exist on PatientRecord are dropped with a
        warning rather than raising, since an export outlives schema changes.
  - A concept id is kept when the target has that concept. An export that
    carries concept definitions ("concepts", written since episodes were
    added) is checked by vocabulary and code: a concept the target holds under
    another id is followed there, and with --create-missing-concepts one the
    target does not hold at all is created from the export's definition (a
    concept the source instance created itself is in nobody's vocabulary
    download). Anything still unresolved is remapped to concept_id=0 ("No
    matching concept" per OMOP CDM v5.4). The source_value fields that
    benchmark queries use as fallback are always preserved intact.
  - Cross-table OMOP FKs (e.g. visit_occurrence_id inside ConditionOccurrence)
    are set to NULL to avoid FK violations caused by re-sequenced PKs.
  - Episodes (lines of therapy) get new ids, and each episode event follows
    its episode and its clinical row to theirs. An event whose row is not in
    the export, or whose table is named by a concept the target lacks, is left
    out and counted. Only the episode, its events and whether its start date is
    a placeholder ("start_date_unknown") travel: a line's
    assertion and patient-reported detail (TherapyLineAssertion,
    TherapyLineDetail) are not in an export, so a line asserted with no drug
    exposures arrives as a header the derivation does not count.
  - PersonLanguageSkill rows whose language_concept is absent from the target
    Concept table are skipped (not critical for benchmarks).
  - Each patient is imported inside its own transaction; a failure for one
    patient does not abort the rest.

Typical run time: ~1–3 s per patient on a local PostgreSQL instance.
"""
import json
import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from omop_core.models import (
    Concept,
    ConceptClass,
    ConditionEra,
    ConditionOccurrence,
    Death,
    Domain,
    DoseEra,
    DrugEra,
    DrugExposure,
    Measurement,
    Note,
    NoteNlp,
    Observation,
    Organization,
    PatientDocument,
    PatientRecord,
    PatientTrialEnrollment,
    Person,
    PersonLanguageSkill,
    SKILL_LEVEL_CHOICES,
    ProcedureOccurrence,
    Specimen,
    VisitDetail,
    VisitOccurrence,
    Vocabulary,
)
from omop_core.management.commands.export_org_patients import referenced_concept_ids
from omop_core.services.pk import LOCAL_CONCEPT_MIN_ID, next_pk, next_pk_batch
from omop_core.services.prolog_cleanup import delete_prolog_data_for_persons
from omop_core.services.patient_record_service import refresh_patient_record
from omop_oncology.models import Episode, EpisodeEvent, TherapyLineDetail
from prolog_surveys.models import (
    SurveyAnswer as PrologSurveyAnswer,
    SurveyResponse as PrologSurveyResponse,
    SurveyVersion as PrologSurveyVersion,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# OMOP table registry
# (export_key, Model, pk_field, cross_table_fk_fields_to_null)
#
# cross_table_fk_fields_to_null: fields that reference other OMOP rows by the
# *original* PK values, which are no longer valid after re-sequencing.  Setting
# them to NULL is safe for benchmarking — the benchmark does not join through
# these links.
# ---------------------------------------------------------------------------
_OMOP_TABLES = [
    ('visit_occurrences',     VisitOccurrence,     'visit_occurrence_id',    []),
    ('condition_occurrences', ConditionOccurrence, 'condition_occurrence_id', ['visit_occurrence_id', 'visit_detail_id']),
    ('drug_exposures',        DrugExposure,        'drug_exposure_id',        ['visit_occurrence_id', 'visit_detail_id']),
    ('procedure_occurrences', ProcedureOccurrence, 'procedure_occurrence_id', ['visit_occurrence_id', 'visit_detail_id']),
    ('measurements',          Measurement,         'measurement_id',          ['visit_occurrence_id', 'visit_detail_id']),
    ('observations',          Observation,         'observation_id',          ['visit_occurrence_id', 'visit_detail_id']),
    ('visit_details',         VisitDetail,         'visit_detail_id',         ['visit_occurrence_id']),
    ('specimens',             Specimen,            'specimen_id',             ['visit_occurrence_id']),
    ('notes',                 Note,                'note_id',                 ['visit_occurrence_id', 'visit_detail_id']),
    ('note_nlp',              NoteNlp,             'note_nlp_id',             ['note_id']),
    ('condition_eras',        ConditionEra,        'condition_era_id',        []),
    ('drug_eras',             DrugEra,             'drug_era_id',             []),
    ('dose_eras',             DoseEra,             'dose_era_id',             []),
]

# PatientRecord fields that are auto-managed by Django and must not be set
# on import.  person_id / organization_id are overridden explicitly instead.
_PR_SKIP_FIELDS = frozenset(['id', 'created_at', 'updated_at', 'person_id', 'organization_id'])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ensure_zero_concept():
    """Ensure concept_id=0 ('No matching concept') exists.

    OMOP CDM v5.4 mandates concept_id=0 as the universal sentinel for
    unmapped codes.  A freshly migrated PROMOP DB may not have the full
    Athena vocabulary bundle loaded, so we create the minimal row here.
    The supporting lookup rows (Vocabulary, Domain, ConceptClass) use 0 as
    their own *_concept_id FK, which mirrors the convention used by the
    existing enrich_breast_cancer_omop_data command.
    """
    if Concept.objects.filter(concept_id=0).exists():
        return
    Vocabulary.objects.get_or_create(
        vocabulary_id='None',
        defaults={
            'vocabulary_name': 'OMOP Standardized Vocabularies',
            'vocabulary_reference': 'http://www.ohdsi.org',
            'vocabulary_version': '5.0',
            'vocabulary_concept_id': 0,
        },
    )
    Domain.objects.get_or_create(
        domain_id='Metadata',
        defaults={'domain_name': 'Metadata', 'domain_concept_id': 0},
    )
    ConceptClass.objects.get_or_create(
        concept_class_id='Undefined',
        defaults={'concept_class_name': 'Undefined', 'concept_class_concept_id': 0},
    )
    Concept.objects.create(
        concept_id=0,
        concept_name='No matching concept',
        domain_id='Metadata',
        vocabulary_id='None',
        concept_class_id='Undefined',
        standard_concept=None,
        concept_code='No matching concept',
        valid_start_date='1970-01-01',
        valid_end_date='2099-12-31',
    )


def _lookup_row(model, pk_name, pk, name_field, concept_field):
    model.objects.get_or_create(**{pk_name: pk}, defaults={name_field: pk, concept_field: 0})


def _create_concept(concept_id, definition):
    """Create a concept the target lacks from an export's definition of it."""
    _lookup_row(Vocabulary, 'vocabulary_id', definition['vocabulary_id'], 'vocabulary_name', 'vocabulary_concept_id')
    _lookup_row(Domain, 'domain_id', definition['domain_id'], 'domain_name', 'domain_concept_id')
    _lookup_row(ConceptClass, 'concept_class_id', definition['concept_class_id'],
                'concept_class_name', 'concept_class_concept_id')
    return Concept.objects.create(
        concept_id=concept_id,
        concept_name=definition['concept_name'],
        domain_id=definition['domain_id'],
        vocabulary_id=definition['vocabulary_id'],
        concept_class_id=definition['concept_class_id'],
        standard_concept=definition.get('standard_concept'),
        concept_code=definition['concept_code'],
        valid_start_date='1970-01-01',
        valid_end_date='2099-12-31',
        # A local mint is marked as one. A concept of a released vocabulary is
        # left unmarked, as a vocabulary load leaves it, so a later load still
        # treats it as its own.
        source='HealthKey' if _is_local_mint(concept_id, definition['vocabulary_id']) else None,
    )


def _is_local_mint(concept_id, vocabulary_id):
    return concept_id >= LOCAL_CONCEPT_MIN_ID or str(vocabulary_id).lower().startswith('phrame-')


_DEFINITION_KEYS = ('vocabulary_id', 'concept_code', 'concept_name', 'domain_id', 'concept_class_id')


def resolve_concepts(concept_ids, definitions, create_missing=False, write=True):
    """Map each exported concept id to the id of the same concept here.

    Returns ``(concept_map, report)``. ``concept_map`` holds only the ids that
    change: to this instance's id for the concept, or to 0 when it has none.
    ``definitions`` is the export's ``concepts`` object; an export without one
    is resolved by id alone, as every export was before it existed.
    """
    here = {
        row[0]: (row[1], row[2])
        for row in Concept.objects.filter(concept_id__in=concept_ids)
        .values_list('concept_id', 'vocabulary_id', 'concept_code')
    }
    unresolved = {}
    for concept_id in concept_ids:
        definition = definitions.get(str(concept_id))
        complete = isinstance(definition, dict) and all(definition.get(key) for key in _DEFINITION_KEYS)
        if concept_id in here and (
                not complete or here[concept_id] == (definition['vocabulary_id'], definition['concept_code'])):
            continue
        unresolved[concept_id] = definition if complete else None

    by_identity = {}
    wanted = {(d['vocabulary_id'], d['concept_code']) for d in unresolved.values() if d}
    if wanted:
        candidates = Concept.objects.filter(
            vocabulary_id__in={vocabulary for vocabulary, _code in wanted},
            concept_code__in={code for _vocabulary, code in wanted},
        ).values_list('concept_id', 'vocabulary_id', 'concept_code', 'standard_concept', 'invalid_reason')
        # A code can have a retired twin: prefer the standard, valid row, then the lowest id.
        for concept_id, vocabulary, code, standard, invalid in sorted(
                candidates, key=lambda row: (row[3] != 'S', bool(row[4]), row[0])):
            if (vocabulary, code) in wanted:
                by_identity.setdefault((vocabulary, code), concept_id)

    concept_map = {}
    report = {'followed': 0, 'created': 0, 'unmatched': 0}
    to_create = []
    for concept_id, definition in unresolved.items():
        local = by_identity.get((definition['vocabulary_id'], definition['concept_code'])) if definition else None
        if local is not None:
            concept_map[concept_id] = local
            report['followed'] += 1
        elif definition and create_missing:
            to_create.append((concept_id, definition))
        else:
            concept_map[concept_id] = 0
            report['unmatched'] += 1

    # A concept is created under its exported id when that id is free here, so
    # a reference by id (a benchmark's constant) still finds it. Those go
    # first: an id drawn for a concept whose exported id is taken is then above
    # every id this export names.
    for concept_id, definition in sorted(to_create, key=lambda item: (item[0] in here, item[0])):
        identity = (definition['vocabulary_id'], definition['concept_code'])
        if identity in by_identity:   # a second exported id for a concept just created
            concept_map[concept_id] = by_identity[identity]
            report['followed'] += 1
            continue
        report['created'] += 1
        new_id = concept_id
        if write:
            if concept_id in here:
                new_id = next_pk(Concept, 'concept_id')
            _create_concept(new_id, definition)
        by_identity[identity] = new_id
        if new_id != concept_id:
            concept_map[concept_id] = new_id
    return concept_map, report


def _normalize_race_fields(person_data, concept_map):
    """Validate an imported Person's race pair, dropping an unrestorable detail.

    The exported concept may be missing from the target vocabulary; in that
    case the source text is the category when it establishes one, and an
    orphaned detail is warned about and omitted rather than failing the whole
    patient.
    """
    from omop_core.services.demographics import (
        is_other_race, normalize_race_detail, normalize_race_source,
    )
    race_source = normalize_race_source(person_data.get('race_source_value'))
    race_detail = normalize_race_detail(person_data.get('race_other_detail'))
    if race_detail is None:
        return race_source, race_detail
    race_concept_id = person_data.get('race_concept_id')
    race_category = None
    if (isinstance(race_concept_id, int) and race_concept_id > 0
            and race_concept_id not in concept_map):
        race_concept = Concept.objects.filter(concept_id=race_concept_id).first()
        if race_concept is not None:
            race_category = race_concept.concept_name
    if race_category is None:
        source_value = person_data.get('race_source_value')
        if source_value and source_value != 'unknown':
            race_category = race_source
    if not is_other_race(race_category):
        logger.warning(
            'Dropping race_other_detail for imported person %s: race category %r is not Other Race',
            person_data.get('person_id'), race_category,
        )
        race_detail = None
    return race_source, race_detail


def _remap_concepts(row_dict, concept_map):
    """Return a copy of row_dict with each concept id as this instance holds it (0 when it does not)."""
    out = {}
    for k, v in row_dict.items():
        if k.endswith('_concept_id') and isinstance(v, int) and v in concept_map:
            out[k] = concept_map[v]
        else:
            out[k] = v
    return out


def _build_omop_row(row, pk_field, new_pk, new_person_id, concept_map, null_fields):
    """Build a cleaned field dict for one OMOP row, ready for Model(**cleaned)."""
    cleaned = {}
    for k, v in row.items():
        if k == pk_field:
            cleaned[k] = new_pk
        elif k == 'person_id':
            cleaned[k] = new_person_id
        elif k in null_fields:
            cleaned[k] = None
        elif k.endswith('_concept_id') and isinstance(v, int) and v in concept_map:
            cleaned[k] = concept_map[v]
        else:
            cleaned[k] = v
    return cleaned


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------

class Command(BaseCommand):
    help = (
        'Import patients from an export_org_patients JSON file into a '
        'target organization. Designed for reproducing benchmark results '
        'from a Zenodo data bundle.'
    )

    # Set once per run by _filter_patient_record_fields so the warning about
    # retired columns prints once, not once per patient.
    _warned_dropped_fields = False

    def add_arguments(self, parser):
        parser.add_argument(
            'input',
            nargs='?',
            default=None,
            help='Path to JSON export file (e.g. synthea-bc.json)',
        )
        # The published Zenodo record for the benchmark cohort documents the
        # flag spelling, so accept both rather than invalidating that citation.
        parser.add_argument(
            '--input',
            dest='input_flag',
            default=None,
            help='Same as the positional argument.',
        )
        parser.add_argument(
            '--org',
            default=None,
            help=(
                'Target organization slug (e.g. synthea-bc). Defaults to the slug '
                'the export was taken from, which is recorded in the file. '
                'Pass --create-org to create it if it does not exist.'
            ),
        )
        parser.add_argument(
            '--create-org',
            action='store_true',
            help='Create the target organization if it does not already exist.',
        )
        parser.add_argument(
            '--replace',
            action='store_true',
            help=(
                'If a Person with the same person_id already exists, delete it '
                '(cascading to all OMOP rows and PatientRecord) and reimport. '
                'Without this flag, existing patients are skipped.'
            ),
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Parse and validate without writing anything to the database.',
        )
        parser.add_argument(
            '--create-missing-concepts',
            action='store_true',
            help=(
                'Create a concept this database lacks from the definition the export '
                'carries, instead of remapping its rows to concept 0. For a cohort that '
                'uses concepts its source instance created itself, which no vocabulary '
                'download supplies. Needs an export that carries "concepts".'
            ),
        )
        parser.add_argument(
            '--snapshot-patient-record',
            action='store_true',
            help=(
                'Write the exported PatientRecord projection verbatim instead of '
                'deriving it from the imported OMOP rows. Needed to reproduce '
                'published benchmark numbers exactly, because an export may carry '
                'enriched values that have no OMOP row behind them and so cannot '
                'be re-derived. Off by default: deriving is the contract every '
                'other write path obeys.'
            ),
        )

    def handle(self, *args, **options):

        # Instruments this deployment does not have; reported once at the end.

        self._survey_versions_missing = set()
        # Responses that would not restore; reported rather than swallowed.
        self._survey_responses_failed = []
        input_path = options['input'] or options['input_flag']
        if not input_path:
            raise CommandError(
                'Give the export file as a positional argument or with --input.'
            )
        org_slug = options['org']
        dry_run = options['dry_run']
        create_org = options['create_org']
        replace = options['replace']

        # ------------------------------------------------------------------
        # 1. Load the export file
        # ------------------------------------------------------------------
        self.stdout.write(f'Loading {input_path!r}...')
        try:
            with open(input_path) as fh:
                export = json.load(fh)
        except FileNotFoundError:
            raise CommandError(f'File not found: {input_path!r}')
        except json.JSONDecodeError as exc:
            raise CommandError(f'JSON parse error in {input_path!r}: {exc}')

        if 'patients' not in export:
            raise CommandError(
                "Invalid export file: missing 'patients' key. "
                "Expected a JSON file produced by export_org_patients."
            )

        patients = export['patients']
        total = len(patients)
        meta = export.get('export_metadata') or {}

        self.stdout.write(f'Found {total:,} patient record(s).')
        if meta:
            self.stdout.write(
                f'  Source org : {meta.get("org_slug")!r}\n'
                f'  Exported at: {meta.get("exported_at")!r}'
            )
        self.stdout.write('')

        # An export records the org it came from, so --org is a re-targeting
        # option rather than a required one. Defaulting to it lets the import
        # line published alongside a dataset stand on its own.
        if not org_slug:
            org_slug = (meta.get('org_slug') or '').strip()
            if not org_slug:
                raise CommandError(
                    'No --org given and the export records no org_slug to fall back on.'
                )
            self.stdout.write(f'No --org given; using the export\'s own slug {org_slug!r}.')
            create_org = True

        # ------------------------------------------------------------------
        # 2. Resolve (or create) organization
        # ------------------------------------------------------------------
        org = None
        try:
            org = Organization.objects.get(slug=org_slug)
            self.stdout.write(f'Target org: {org.name!r}  (id={org.pk})')
        except Organization.DoesNotExist:
            if not create_org:
                raise CommandError(
                    f'Organization {org_slug!r} not found. '
                    'Pass --create-org to create it automatically.'
                )
            if not dry_run:
                org = Organization.objects.create(
                    slug=org_slug, name=org_slug, is_active=True,
                )
                self.stdout.write(
                    self.style.SUCCESS(f'Created organization {org_slug!r}  (id={org.pk})')
                )
            else:
                self.stdout.write(f'[dry-run] Would create organization {org_slug!r}')

        # ------------------------------------------------------------------
        # 3. Ensure concept_id=0 exists (OMOP unmapped-concept sentinel)
        # ------------------------------------------------------------------
        if not dry_run:
            _ensure_zero_concept()

        # ------------------------------------------------------------------
        # 4. Pre-check concept references
        # ------------------------------------------------------------------
        self.stdout.write('Scanning concept references...')
        all_concept_ids = referenced_concept_ids(patients)
        definitions = export.get('concepts') or {}
        self.stdout.write(f'  {len(all_concept_ids):,} distinct concept_id(s) referenced')
        if options['create_missing_concepts'] and not definitions:
            raise CommandError(
                '--create-missing-concepts needs an export that carries concept definitions '
                '("concepts"); this file has none. Export it again with the current export_org_patients.'
            )

        # concept_map: exported id -> this database's id for the concept, or 0
        # when it has none. Ids that are the same here are not in it.
        self._events_dropped = 0
        self._events_unresolved = 0
        concept_map, resolved = resolve_concepts(
            all_concept_ids, definitions,
            create_missing=options['create_missing_concepts'], write=not dry_run,
        )
        if resolved['followed']:
            self.stdout.write(f'  {resolved["followed"]:,} concept(s) held here under another id; rows follow them')
        if resolved['created']:
            verb = 'would be created' if dry_run else 'created'
            self.stdout.write(self.style.WARNING(
                f'  {resolved["created"]:,} concept(s) absent from target DB {verb} from the export\'s definitions'))
        if resolved['unmatched']:
            hint = (' (pass --create-missing-concepts to create them from the export instead)'
                    if definitions and not options['create_missing_concepts'] else '')
            self.stdout.write(self.style.WARNING(
                f'  {resolved["unmatched"]:,} concept(s) absent from target DB '
                f'— will be remapped to concept_id=0{hint}'))
        self.stdout.write('')

        # ------------------------------------------------------------------
        # 5. Import loop
        # ------------------------------------------------------------------
        counts = {'imported': 0, 'replaced': 0, 'skipped': 0, 'errors': 0}

        for i, patient in enumerate(patients, start=1):
            person_data = patient.get('person') or {}
            old_pid = person_data.get('person_id')

            label = f'[{i:>{len(str(total))}}/{total}] person_id={old_pid}'
            self.stdout.write(label, ending='')
            self.stdout.flush()

            if dry_run:
                try:
                    _normalize_race_fields(person_data, concept_map)
                except ValueError as exc:
                    self.stdout.write(self.style.ERROR(f' — ERROR: {exc}'))
                    counts['errors'] += 1
                    continue
                already_exists = Person.objects.filter(person_id=old_pid).exists()
                if already_exists and not replace:
                    self.stdout.write(self.style.WARNING(' — would skip (person_id exists)'))
                    counts['skipped'] += 1
                else:
                    if options['snapshot_patient_record']:
                        try:
                            pr_snapshot = patient.get('patient_record')
                            if pr_snapshot is None:
                                pr_snapshot = {}
                            self._filter_patient_record_fields(pr_snapshot)
                        except ValueError as exc:
                            self.stdout.write(self.style.ERROR(f' — ERROR: {exc}'))
                            counts['errors'] += 1
                            continue
                    if already_exists:
                        self.stdout.write(f' — would replace')
                        counts['replaced'] += 1
                    else:
                        self.stdout.write(' — would import')
                        counts['imported'] += 1
                continue

            try:
                new_pid, was_replaced = self._import_patient(
                    patient=patient,
                    org=org,
                    concept_map=concept_map,
                    replace=replace,
                    snapshot=options['snapshot_patient_record'],
                )
                if new_pid is None:
                    self.stdout.write(self.style.WARNING(' — skipped (person_id exists)'))
                    counts['skipped'] += 1
                else:
                    remap = f' → new person_id={new_pid}' if new_pid != old_pid else ''
                    if was_replaced:
                        self.stdout.write(self.style.SUCCESS(f' — replaced{remap}'))
                        counts['replaced'] += 1
                    else:
                        self.stdout.write(self.style.SUCCESS(f' — imported{remap}'))
                        counts['imported'] += 1
            except Exception as exc:
                self.stdout.write(self.style.ERROR(f' — ERROR: {exc}'))
                counts['errors'] += 1

        # ------------------------------------------------------------------
        # 6. Summary
        # ------------------------------------------------------------------
        self.stdout.write('')
        prefix = '[DRY RUN] ' if dry_run else ''
        self.stdout.write(self.style.SUCCESS(f'{prefix}Import complete'))
        self.stdout.write(f'  Patients in file  : {total:>8,}')
        self.stdout.write(f'  Imported          : {counts["imported"]:>8,}')
        self.stdout.write(f'  Replaced          : {counts["replaced"]:>8,}')
        self.stdout.write(f'  Skipped (exists)  : {counts["skipped"]:>8,}')
        self.stdout.write(f'  Errors            : {counts["errors"]:>8,}')
        if self._events_dropped:
            self.stdout.write(self.style.WARNING(
                f'  Episode events left out: {self._events_dropped:,} name a row that is not in the export.'
            ))
        if self._events_unresolved:
            self.stdout.write(self.style.WARNING(
                f'  Episode events left out: {self._events_unresolved:,} name their table by a concept this '
                'database does not hold, so their lines of therapy have no composition. Load the vocabulary, '
                'or pass --create-missing-concepts, and import again with --replace.'
            ))
        if self._survey_versions_missing:
            self.stdout.write(self.style.WARNING(
                '  Survey responses skipped: this deployment has no '
                + ', '.join(sorted(self._survey_versions_missing))
                + '. Load those instruments and re-run to restore them.'
            ))
        if self._survey_responses_failed:
            self.stdout.write(self.style.WARNING(
                f'  Survey responses that would not restore: '
                f'{len(self._survey_responses_failed)}'
            ))
            for failure in self._survey_responses_failed:
                self.stdout.write(f'    {failure}')

    # ------------------------------------------------------------------
    # Per-patient import (runs inside its own transaction)
    # ------------------------------------------------------------------

    @transaction.atomic
    def _import_patient(self, patient, org, concept_map, replace, snapshot=False):
        """Import one patient.  Returns (new_person_id, was_replaced) or
        (None, False) if the patient was skipped."""
        person_data = patient.get('person') or {}
        pr_data = patient.get('patient_record')
        if pr_data is None:
            pr_data = {}
        omop_data = patient.get('omop') or {}
        old_pid = person_data.get('person_id')

        race_source, race_detail = _normalize_race_fields(person_data, concept_map)

        # ---- Collision check ----
        was_replaced = False
        existing = Person.objects.filter(person_id=old_pid).first()
        if existing is not None:
            if not replace:
                return None, False
            # PROlog responses PROTECT their participant, so they have to go
            # before the Person does — see omop_core.services.prolog_cleanup.
            delete_prolog_data_for_persons([old_pid])
            # An episode event holds its episode's id as a bare number, so the
            # cascade below would leave it behind.
            EpisodeEvent.objects.filter(
                episode_id__in=Episode.objects.filter(person_id=old_pid).values('episode_id')).delete()
            existing.delete()   # cascade: OMOP rows + PatientRecord
            was_replaced = True

        new_pid = old_pid  # reuse original person_id (it's free now)

        # ---- Person ----
        person_fields = {
            k: v for k, v in person_data.items() if k != 'person_id'
        }
        person_fields = _remap_concepts(person_fields, concept_map)
        if 'race_source_value' in person_fields:
            person_fields['race_source_value'] = race_source
        if 'race_other_detail' in person_fields:
            person_fields['race_other_detail'] = race_detail
        person = Person(person_id=new_pid, **person_fields)
        person.save()

        # ---- OMOP tables ----
        new_ids = {}   # export list -> {exported pk: pk here}, for the episode events below
        for export_key, Model, pk_field, null_fields in _OMOP_TABLES:
            rows = omop_data.get(export_key)
            if not rows:
                continue
            if isinstance(rows, dict):
                rows = [rows]

            new_pks = next_pk_batch(Model, pk_field, len(rows))
            instances = [
                Model(**_build_omop_row(row, pk_field, new_pk, new_pid, concept_map, null_fields))
                for row, new_pk in zip(rows, new_pks)
            ]
            Model.objects.bulk_create(instances, batch_size=500)
            new_ids[export_key] = {row.get(pk_field): new_pk for row, new_pk in zip(rows, new_pks)}

        # ---- Episodes and their events ----
        # An episode's id changes here, and so does the id of every row an
        # event names, so both ends of an event are followed to their new ids.
        episodes = [row for row in (omop_data.get('episodes') or []) if isinstance(row, dict)]
        if episodes:
            episode_ids = dict(zip(
                (row.get('episode_id') for row in episodes),
                next_pk_batch(Episode, 'episode_id', len(episodes)),
            ))
            Episode.objects.bulk_create([
                Episode(**{
                    **_build_omop_row({k: v for k, v in row.items() if k != 'start_date_unknown'},
                                      'episode_id', episode_ids[row.get('episode_id')],
                                      new_pid, concept_map, ()),
                    'episode_parent_id': episode_ids.get(row.get('episode_parent_id')),
                })
                for row in episodes
            ], batch_size=500)
            TherapyLineDetail.objects.bulk_create([
                TherapyLineDetail(episode_id=episode_ids[row.get('episode_id')], start_date_unknown=True)
                for row in episodes if row.get('start_date_unknown')
            ], batch_size=500)
            events = []
            for event in omop_data.get('episode_events') or []:
                if not isinstance(event, dict):
                    continue
                episode_id = episode_ids.get(event.get('episode_id'))
                event_id = new_ids.get(event.get('event_table'), {}).get(event.get('event_id'))
                field = event.get('episode_event_field_concept_id')
                field = concept_map.get(field, field)
                if episode_id is None or event_id is None:
                    self._events_dropped += 1
                    continue
                if not field:
                    self._events_unresolved += 1
                    continue
                events.append(EpisodeEvent(
                    episode_id=episode_id, event_id=event_id, episode_event_field_concept_id=field))
            EpisodeEvent.objects.bulk_create(events, batch_size=500)

        # ---- Death (person_id is the PK — no sequence needed) ----
        death_data = omop_data.get('death')
        if isinstance(death_data, dict):
            cleaned = {
                k: (concept_map[v] if k.endswith('_concept_id') and isinstance(v, int) and v in concept_map else v)
                for k, v in death_data.items()
                if k != 'person_id'
            }
            Death.objects.create(person=person, **cleaned)

        # ---- PersonLanguageSkill ----
        for ls in patient.get('language_skills') or []:
            if not isinstance(ls, dict):
                continue
            exported_cid = ls.get('language_concept_id')
            lang_cid = concept_map.get(exported_cid, exported_cid)
            if exported_cid and (not lang_cid or not Concept.objects.filter(concept_id=lang_cid).exists()):
                continue  # skip unknown language concepts
            # skill_level is part of the identity now -- a person holds one row
            # per capability -- and the column is CHECK-constrained, so an
            # absent or retired value cannot be defaulted into place. The old
            # default here was 'both', which the constraint rejects.
            skill_level = ls.get('skill_level')
            if skill_level not in {v for v, _label in SKILL_LEVEL_CHOICES}:
                logger.warning(
                    'Skipping language skill for person %s: skill_level %r is '
                    'not one of %s',
                    person.person_id, skill_level,
                    [v for v, _label in SKILL_LEVEL_CHOICES],
                )
                continue
            try:
                PersonLanguageSkill.objects.get_or_create(
                    person=person,
                    language_concept_id=lang_cid,
                    skill_level=skill_level,
                    defaults={
                        'is_primary': ls.get('is_primary', False),
                    },
                )
            except Exception:
                pass  # non-critical; skip silently

        # ---- PatientDocument ----
        for doc in patient.get('documents') or []:
            if not isinstance(doc, dict):
                continue
            fields = {
                k: v for k, v in doc.items()
                if k not in ('id', 'person_id', 'uploaded_at')
            }
            try:
                PatientDocument.objects.create(person=person, **fields)
            except Exception:
                pass

        # ---- PatientTrialEnrollment ----
        for enr in patient.get('trial_enrollments') or []:
            if not isinstance(enr, dict):
                continue
            fields = {
                k: v for k, v in enr.items()
                if k not in ('id', 'person_id')
            }
            try:
                PatientTrialEnrollment.objects.create(person=person, **fields)
            except Exception:
                pass

        # ---- PROlog survey responses ----
        # A response belongs to an immutable version, so it is restored only
        # where this deployment has the same instrument at the same version.
        # Anything else is skipped rather than attached to a different set of
        # questions — which is the whole reason versions exist.
        for resp in patient.get('survey_responses') or []:
            if not isinstance(resp, dict):
                continue
            slug, version_label = resp.get('survey_slug'), resp.get('survey_version')
            if not slug or not version_label:
                continue  # an export written before survey_responses carried them
            version = PrologSurveyVersion.objects.filter(
                survey__slug=slug, version=version_label
            ).first()
            if version is None:
                self._survey_versions_missing.add(f'{slug}@{version_label}')
                continue
            # Dedupe on the response's own id. `started_at` is auto_now_add,
            # so a restored row never carries the exported value at insert
            # time and a key built from it never matches — which made every
            # re-import duplicate every response.
            response_id = resp.get('id')
            if response_id:
                # Scoped to this person: an id that belongs to somebody else is
                # not a reason to drop these answers, and the insert below will
                # say so rather than this passing over it in silence.
                duplicate = PrologSurveyResponse.objects.filter(
                    pk=response_id, participant_id=person.person_id
                ).exists()
            elif resp.get('submitted_at'):
                # An export from before the id was carried. A finished response
                # is identified by when it was finished; an unfinished one has
                # nothing stable to match on, so it is restored rather than
                # matched against a row that may not be it.
                duplicate = PrologSurveyResponse.objects.filter(
                    survey_version=version,
                    participant_id=person.person_id,
                    submitted_at=resp['submitted_at'],
                ).exists()
            else:
                duplicate = False
            if duplicate:
                continue  # re-running an import must not duplicate a response
            try:
                # A savepoint: a response that will not restore must not take
                # the rest of the patient down with it, and without one the
                # failed statement poisons the enclosing transaction.
                with transaction.atomic():
                    fields = {
                        'survey_version': version,
                        'participant_id': person.person_id,
                        'language': resp.get('language') or version.definition.get(
                            'default_language', 'en'
                        ),
                        'status': resp.get('status') or 'in_progress',
                        'submitted_at': resp.get('submitted_at'),
                        'last_question_key': resp.get('last_question_key') or '',
                    }
                    if response_id:
                        fields['id'] = response_id
                    restored = PrologSurveyResponse.objects.create(**fields)
                    # auto_now_add ignores a supplied value, so the real start
                    # time goes back on with an UPDATE.
                    started_at = resp.get('started_at')
                    if started_at:
                        PrologSurveyResponse.objects.filter(pk=restored.pk).update(
                            started_at=started_at
                        )
                    PrologSurveyAnswer.objects.bulk_create([
                        PrologSurveyAnswer(
                            response=restored,
                            question_key=a['question_key'],
                            value=a['value'],
                            option_keys=a.get('option_keys') or [],
                        )
                        for a in (resp.get('answers') or [])
                        if isinstance(a, dict) and a.get('question_key')
                    ])
            except Exception as exc:
                self._survey_responses_failed.append(
                    f'{slug}@{version_label} for person {person.person_id}: {exc}'
                )

        # ---- PatientRecord ----
        # Derived by default: the OMOP rows above are the facts, and every other
        # write path in the system rebuilds the projection from them. Importing
        # the exported projection verbatim is the exception, not the rule — see
        # --snapshot-patient-record.
        if snapshot:
            pr_fields = self._filter_patient_record_fields(pr_data)
            PatientRecord.objects.create(
                person=person,
                organization=org,
                **pr_fields,
            )
        else:
            # Create the row first so it carries the target org: refresh_patient_record
            # builds a bare PatientRecord(person=person) when none exists, which would
            # leave organization unset and drop the patient out of every org-scoped query.
            PatientRecord.objects.get_or_create(person=person, organization=org)
            refresh_patient_record(person)

        return new_pid, was_replaced

    def _filter_patient_record_fields(self, pr_data):
        """Drop export keys that no longer exist on PatientRecord.

        An export is a point-in-time artifact; the model moves on. The published
        benchmark cohort predates several hundred commits of schema drift, so
        passing its keys straight into objects.create() raises TypeError on the
        first column that has since been renamed or dropped. Unknown keys are
        dropped with a warning — losing a retired column is recoverable, failing
        the whole import is not.
        """
        if not isinstance(pr_data, dict):
            raise ValueError('patient_record must be an object.')
        valid = {
            f.name for f in PatientRecord._meta.get_fields() if hasattr(f, 'column')
        }
        kept, dropped = {}, []
        for key, value in pr_data.items():
            if key in _PR_SKIP_FIELDS:
                continue
            if key in valid:
                kept[key] = value
            else:
                dropped.append(key)
        if 'race_other_detail' in kept:
            from omop_core.services.demographics import (
                is_other_race, normalize_race_detail,
            )
            detail = normalize_race_detail(kept['race_other_detail'])
            if detail is not None and not is_other_race(kept.get('race')):
                logger.warning(
                    'Dropping exported PatientRecord race_other_detail: race is not Other Race')
                detail = None
            kept['race_other_detail'] = detail
        if dropped and not self._warned_dropped_fields:
            # Once per run, not once per patient — the set is identical for every
            # row in a single export.
            self._warned_dropped_fields = True
            self.stdout.write(self.style.WARNING(
                f'  Export carries {len(dropped)} field(s) absent from the current '
                f'PatientRecord model; dropping them: {", ".join(sorted(dropped))}'
            ))
        return kept
