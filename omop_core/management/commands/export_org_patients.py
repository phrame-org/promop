"""
Management command: export_org_patients

Downloads all PatientRecord rows for a specified organization along with their
associated Person and OMOP CDM table rows to a JSON or JSONL file.

Usage:
    DATABASE_URL="..." python manage.py export_org_patients --org <slug-or-id>
    DATABASE_URL="..." python manage.py export_org_patients --org <slug-or-id> --output /path/to/file.json
    DATABASE_URL="..." python manage.py export_org_patients --org <slug-or-id> --format jsonl

Output structure (JSON mode):
    {
        "export_metadata": { org_slug, org_name, exported_at, total_patients },
        "patients": [
            {
                "patient_record": { ... },
                "person": { ... },
                "omop": {
                    "visit_occurrences": [...],
                    "condition_occurrences": [...],
                    "drug_exposures": [...],
                    "procedure_occurrences": [...],
                    "measurements": [...],
                    "observations": [...],
                    "visit_details": [...],
                    "deaths": [...],
                    "specimens": [...],
                    "notes": [...],
                    "note_nlp": [...],
                    "condition_eras": [...],
                    "drug_eras": [...],
                    "dose_eras": [...],
                    "episodes": [...],
                    "episode_events": [{episode_id, event_id, episode_event_field_concept_id, event_table}]
                },
                "documents": [...],
                "trial_enrollments": [...],
                "survey_responses": [{"survey_slug": ..., "answers": [...]}],
                "language_skills": [...],
            }
        ]
    }

The document also carries "concepts": for every concept id a row refers to,
its vocabulary, code, name, domain, class and standing. Concept ids are not the
same on every instance (a concept created locally has an id of its own), so an
import resolves a concept the target lacks by vocabulary and code, and can
create it from this entry (import_org_patients --create-missing-concepts).

Lines of therapy travel as their episode and its events only. A line whose
assertion was retracted (TherapyLineAssertion) is left out, and no line's
assertion or patient-reported detail (TherapyLineDetail) is exported. A line
recorded without a start date carries "start_date_unknown": true, because its
episode_start_date is only a placeholder.

Episodes (lines of therapy) are exported with the events that tie them to drug
exposures and other rows. An event names its row by id alone; "event_table"
says which exported list that id belongs to, read from the event's field
concept, so an import can follow the row to its new id.

JSONL mode writes one patient JSON object per line (no metadata wrapper, and
so no "concepts").

Note: all OMOP data for the org is fetched in bulk (one query per table) to avoid
N+1 queries, then grouped by person_id in Python before writing.
"""
import json
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError

from omop_core.models import (
    Concept,
    ConditionEra,
    ConditionOccurrence,
    Death,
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
    ProcedureOccurrence,
    Specimen,
    VisitDetail,
    VisitOccurrence,
)
from omop_oncology.models import Episode, EpisodeEvent, TherapyLineAssertion, TherapyLineDetail

# An episode event names a clinical row by id and says which table through its
# field concept, whose name is "<table>.<column>". Table -> the export list
# that table's rows are written under.
EVENT_TABLE_KEYS = {
    'drug_exposure': 'drug_exposures',
    'procedure_occurrence': 'procedure_occurrences',
    'condition_occurrence': 'condition_occurrences',
    'measurement': 'measurements',
    'observation': 'observations',
    'visit_occurrence': 'visit_occurrences',
    'visit_detail': 'visit_details',
    'specimen': 'specimens',
    'note': 'notes',
}


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

def _serialize(instance):
    """Convert a model instance to a JSON-serializable dict."""
    if instance is None:
        return None
    out = {}
    for field in instance._meta.get_fields():
        if not hasattr(field, 'column'):
            continue  # skip reverse relations / M2M descriptors
        val = getattr(instance, field.attname, None)
        if isinstance(val, (date, datetime)):
            val = val.isoformat()
        elif isinstance(val, Decimal):
            val = float(val)
        out[field.attname] = val
    return out


def _prolog_survey_responses(person_ids):
    """PROlog survey responses for these people, keyed by person.

    Not built through the generic serializer: a response is a row plus its
    answers plus the instrument it answered, and it is keyed to the version
    rather than to a mutable template. The instrument is identified by slug and
    version so an import can attach to the same one, and skip when the target
    does not have it.
    """
    from prolog_surveys.models import SurveyAnswer, SurveyResponse

    responses = (
        SurveyResponse.objects.filter(participant_id__in=person_ids)
        .select_related('survey_version__survey')
        .order_by('started_at')
    )
    answers = defaultdict(list)
    for answer in SurveyAnswer.objects.filter(response__participant_id__in=person_ids):
        answers[answer.response_id].append({
            'question_key': answer.question_key,
            'value': answer.value,
            'option_keys': answer.option_keys,
        })

    groups = defaultdict(list)
    for response in responses:
        groups[response.participant_id].append({
            # The response's own id: stable, non-null, and what an import
            # dedupes on. `started_at` cannot serve — it is auto_now_add, so a
            # restore cannot reproduce it through create().
            'id': str(response.id),
            'survey_slug': response.survey_version.survey.slug,
            'survey_version': response.survey_version.version,
            'language': response.language,
            'status': response.status,
            'started_at': response.started_at,
            'submitted_at': response.submitted_at,
            'last_question_key': response.last_question_key,
            'answers': answers.get(response.id, []),
        })
    return groups


def _episode_events(episodes_by_person):
    """Each person's episode events, with the list each event's row is exported under."""
    owner = {episode.episode_id: person_id
             for person_id, episodes in episodes_by_person.items() for episode in episodes}
    events = list(EpisodeEvent.objects.filter(episode_id__in=owner).order_by('episode_id', 'event_id'))
    field_names = dict(
        Concept.objects
        .filter(concept_id__in={event.episode_event_field_concept_id for event in events})
        .values_list('concept_id', 'concept_name'))
    groups = defaultdict(list)
    for event in events:
        table = (field_names.get(event.episode_event_field_concept_id) or '').partition('.')[0]
        groups[owner[event.episode_id]].append({
            'episode_id': event.episode_id,
            'event_id': event.event_id,
            'episode_event_field_concept_id': event.episode_event_field_concept_id,
            'event_table': EVENT_TABLE_KEYS.get(table),
        })
    return groups


def referenced_concept_ids(patients):
    """Every non-zero concept id the exported rows refer to."""
    ids = set()

    def scan(row):
        if isinstance(row, dict):
            ids.update(value for key, value in row.items()
                       if key.endswith('_concept_id') and isinstance(value, int) and value > 0)

    for patient in patients:
        scan(patient.get('person'))
        for rows in (patient.get('omop') or {}).values():
            for row in (rows if isinstance(rows, list) else [rows]):
                scan(row)
        for skill in patient.get('language_skills') or []:
            scan(skill)
    return ids


def _concept_definitions(concept_ids):
    """What an import needs to find, or create, each concept on another instance."""
    return {
        str(row['concept_id']): {key: row[key] for key in (
            'vocabulary_id', 'concept_code', 'concept_name', 'domain_id', 'concept_class_id',
            'standard_concept')}
        for row in Concept.objects.filter(concept_id__in=concept_ids).values(
            'concept_id', 'vocabulary_id', 'concept_code', 'concept_name', 'domain_id',
            'concept_class_id', 'standard_concept')
    }


def _group_by_person(qs):
    """Evaluate a queryset and return a dict mapping person_id → list of rows."""
    groups = defaultdict(list)
    for obj in qs:
        groups[obj.person_id].append(obj)
    return groups


def _group_by_person_singular(qs):
    """Like _group_by_person but stores one row per person (e.g. Death)."""
    groups = {}
    for obj in qs:
        groups[obj.person_id] = obj
    return groups


def _group_note_nlp_by_person(qs):
    """Group NoteNlp rows by the patient on the parent Note."""
    groups = defaultdict(list)
    for obj in qs.select_related('note'):
        if obj.note_id and obj.note and obj.note.person_id:
            groups[obj.note.person_id].append(obj)
    return groups


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------

class Command(BaseCommand):
    help = 'Export all PatientRecord rows and associated OMOP data for a given organization'

    def add_arguments(self, parser):
        parser.add_argument(
            '--org',
            required=True,
            help='Organization slug (e.g. "utah-rhtp") or integer primary key',
        )
        parser.add_argument(
            '--output',
            default=None,
            help='Output file path (default: <org-slug>_patients_export.<format>)',
        )
        parser.add_argument(
            '--format',
            choices=['json', 'jsonl'],
            default='json',
            dest='fmt',
            help='Output format: json (single document) or jsonl (one object per line). Default: json',
        )

    def handle(self, *args, **options):
        org_key = options['org']
        fmt = options['fmt']

        # ------------------------------------------------------------------
        # 1. Resolve organization
        # ------------------------------------------------------------------
        try:
            if org_key.isdigit():
                org = Organization.objects.get(pk=int(org_key))
            else:
                org = Organization.objects.get(slug=org_key)
        except Organization.DoesNotExist:
            raise CommandError(f"Organization not found: {org_key!r}")

        output_path = options['output'] or f"{org.slug}_patients_export.{fmt}"

        self.stdout.write(f"Org:    {org.name!r}  (slug={org.slug!r}, id={org.pk})")
        self.stdout.write(f"Output: {output_path}  (format={fmt})")
        self.stdout.write('')

        # ------------------------------------------------------------------
        # 2. Load PatientRecords for this org
        # ------------------------------------------------------------------
        patient_records = list(
            PatientRecord.objects.filter(organization=org).select_related('person')
        )
        total = len(patient_records)
        if total == 0:
            self.stdout.write(self.style.WARNING('No patients found for this organization — nothing to export.'))
            return

        self.stdout.write(f"Found {total} PatientRecord row{'s' if total != 1 else ''}.")
        self.stdout.write('')

        person_ids = [pr.person_id for pr in patient_records]

        # ------------------------------------------------------------------
        # 3. Bulk-fetch all OMOP / related tables (one query per table)
        # ------------------------------------------------------------------
        omop_tables = [
            ('visit_occurrences',      VisitOccurrence,         _group_by_person,          {'person_id__in': person_ids}),
            ('condition_occurrences',  ConditionOccurrence,     _group_by_person,          {'person_id__in': person_ids}),
            ('drug_exposures',         DrugExposure,            _group_by_person,          {'person_id__in': person_ids}),
            ('procedure_occurrences',  ProcedureOccurrence,     _group_by_person,          {'person_id__in': person_ids}),
            ('measurements',           Measurement,             _group_by_person,          {'person_id__in': person_ids}),
            ('observations',           Observation,             _group_by_person,          {'person_id__in': person_ids}),
            ('visit_details',          VisitDetail,             _group_by_person,          {'person_id__in': person_ids}),
            ('deaths',                 Death,                   _group_by_person_singular, {'person_id__in': person_ids}),
            ('specimens',              Specimen,                _group_by_person,          {'person_id__in': person_ids}),
            ('notes',                  Note,                    _group_by_person,          {'person_id__in': person_ids}),
            ('note_nlp',               NoteNlp,                 _group_note_nlp_by_person, {'note__person_id__in': person_ids}),
            ('condition_eras',         ConditionEra,            _group_by_person,          {'person_id__in': person_ids}),
            ('drug_eras',              DrugEra,                 _group_by_person,          {'person_id__in': person_ids}),
            ('dose_eras',              DoseEra,                 _group_by_person,          {'person_id__in': person_ids}),
            ('episodes',               Episode,                 _group_by_person,          {'person_id__in': person_ids}),
        ]
        related_tables = [
            ('documents',         PatientDocument,        _group_by_person),
            ('trial_enrollments', PatientTrialEnrollment, _group_by_person),
            ('language_skills',   PersonLanguageSkill,    _group_by_person),
        ]

        fetched_omop = {}
        fetched_related = {}
        # PROlog's own tables, fetched directly: they are nested rather than
        # flat, so the generic grouper cannot shape them.
        survey_responses = _prolog_survey_responses(person_ids)

        self.stdout.write('Fetching OMOP tables:')
        total_omop_rows = 0
        for key, Model, grouper, filters in omop_tables:
            qs = Model.objects.filter(**filters)
            grouped = grouper(qs)
            row_count = (
                sum(len(v) for v in grouped.values())
                if isinstance(grouped, defaultdict)
                else len(grouped)
            )
            total_omop_rows += row_count
            fetched_omop[key] = grouped
            label = f'  {key}'
            self.stdout.write(f'{label:<30} {row_count:>8,} rows')

        # A retracted line was entered in error. Its assertion does not travel,
        # so the episode would arrive as a live line: leave it out.
        retracted = set(
            TherapyLineAssertion.objects
            .filter(episode__person_id__in=person_ids, state=TherapyLineAssertion.RETRACTED)
            .values_list('episode_id', flat=True))
        if retracted:
            for person_id, episodes in fetched_omop['episodes'].items():
                fetched_omop['episodes'][person_id] = [
                    episode for episode in episodes if episode.episode_id not in retracted]
            total_omop_rows -= len(retracted)
            self.stdout.write(f'  (left out {len(retracted):,} retracted line(s) of therapy)')
        start_unknown = set(
            TherapyLineDetail.objects
            .filter(episode__person_id__in=person_ids, start_date_unknown=True)
            .values_list('episode_id', flat=True))
        episode_events = _episode_events(fetched_omop['episodes'])
        event_count = sum(len(rows) for rows in episode_events.values())
        total_omop_rows += event_count
        label = '  episode_events'
        self.stdout.write(f'{label:<30} {event_count:>8,} rows')

        self.stdout.write('')
        self.stdout.write('Fetching related tables:')
        total_related_rows = 0
        for key, Model, grouper in related_tables:
            qs = Model.objects.filter(person_id__in=person_ids)
            grouped = grouper(qs)
            row_count = (
                sum(len(v) for v in grouped.values())
                if isinstance(grouped, defaultdict)
                else len(grouped)
            )
            total_related_rows += row_count
            fetched_related[key] = grouped
            label = f'  {key}'
            self.stdout.write(f'{label:<30} {row_count:>8,} rows')

        # ------------------------------------------------------------------
        # 4. Assemble per-patient records
        # ------------------------------------------------------------------
        self.stdout.write('')
        self.stdout.write('Assembling patient records...')

        def _rows(store, pid):
            """Return serialized list or single dict depending on grouper type."""
            data = store.get(pid)
            if data is None:
                return []
            if isinstance(data, list):
                return [_serialize(obj) for obj in data]
            # singular (e.g. Death)
            return _serialize(data)

        patient_docs = []
        report_interval = max(1, total // 10)  # report ~10 times

        for i, pr in enumerate(patient_records, start=1):
            pid = pr.person_id

            row = {
                'patient_record': _serialize(pr),
                'person': _serialize(pr.person),
                'omop': {
                    'visit_occurrences':     _rows(fetched_omop['visit_occurrences'], pid),
                    'condition_occurrences': _rows(fetched_omop['condition_occurrences'], pid),
                    'drug_exposures':        _rows(fetched_omop['drug_exposures'], pid),
                    'procedure_occurrences': _rows(fetched_omop['procedure_occurrences'], pid),
                    'measurements':          _rows(fetched_omop['measurements'], pid),
                    'observations':          _rows(fetched_omop['observations'], pid),
                    'visit_details':         _rows(fetched_omop['visit_details'], pid),
                    'death':                 _rows(fetched_omop['deaths'], pid),
                    'specimens':             _rows(fetched_omop['specimens'], pid),
                    'notes':                 _rows(fetched_omop['notes'], pid),
                    'note_nlp':              _rows(fetched_omop['note_nlp'], pid),
                    'condition_eras':        _rows(fetched_omop['condition_eras'], pid),
                    'drug_eras':             _rows(fetched_omop['drug_eras'], pid),
                    'dose_eras':             _rows(fetched_omop['dose_eras'], pid),
                    'episodes':              [
                        {**episode, 'start_date_unknown': True} if episode['episode_id'] in start_unknown else episode
                        for episode in _rows(fetched_omop['episodes'], pid)],
                    'episode_events':        episode_events.get(pid, []),
                },
                'documents':         _rows(fetched_related['documents'], pid),
                'trial_enrollments': _rows(fetched_related['trial_enrollments'], pid),
                'language_skills':   _rows(fetched_related['language_skills'], pid),
                'survey_responses':  survey_responses.get(pid, []),
            }
            patient_docs.append(row)

            if i % report_interval == 0 or i == total:
                self.stdout.write(f'  [{i:>{len(str(total))}}/{total}] assembled')

        # ------------------------------------------------------------------
        # 5. Write output file
        # ------------------------------------------------------------------
        self.stdout.write('')
        self.stdout.write(f'Writing {output_path} ...')

        if fmt == 'jsonl':
            with open(output_path, 'w') as fh:
                for row in patient_docs:
                    fh.write(json.dumps(row, default=str) + '\n')
        else:
            export_doc = {
                'export_metadata': {
                    'org_slug': org.slug,
                    'org_name': org.name,
                    'exported_at': datetime.now(tz=timezone.utc).isoformat(),
                    'total_patients': total,
                    'total_omop_rows': total_omop_rows,
                    'total_related_rows': total_related_rows,
                },
                'concepts': _concept_definitions(referenced_concept_ids(patient_docs)),
                'patients': patient_docs,
            }
            with open(output_path, 'w') as fh:
                json.dump(export_doc, fh, indent=2, default=str)

        # ------------------------------------------------------------------
        # 6. Summary
        # ------------------------------------------------------------------
        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(f'Export complete → {output_path}'))
        self.stdout.write(f'  Patients:          {total:>8,}')
        self.stdout.write(f'  OMOP rows:         {total_omop_rows:>8,}')
        self.stdout.write(f'  Related rows:      {total_related_rows:>8,}')
        self.stdout.write(f'  Total rows:        {total_omop_rows + total_related_rows:>8,}')
