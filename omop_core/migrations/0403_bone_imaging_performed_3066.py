"""``bone_imaging_result`` asks whether bone imaging was performed (#3066).

The SME decision (#3066, cancerbot#5924) is that the field means "bone imaging
performed", whatever the imaging found, mapped to SNOMED 1343575007 "Imaging
of skeletal system" (a Procedure-domain concept). The seeded proposal pointed
at LOINC 24646-7 "Bone lesion XR study", which is a lesion code and is already
read as ``bone_lesion_presence``.

Three changes:

* The field's mapping is re-pointed and approved: a Yes is written as a
  ProcedureOccurrence under 1343575007, and derivation (DERIVATION_VERSION 50)
  reads the field as True from any performed procedure in that concept's
  hierarchy, so imported imaging procedures populate it too. No procedure
  leaves the field unknown; only the patient's own answer can make it No.
  The row follows 0396's rules: a curator's other concept or a rejection is
  left alone and logged, and a missing row is created.
* The field becomes derived, so it gains a confidence column.
* Stored answers. The SME carries the True answers forward, because a "yes" to
  the older question (abnormal imaging) implies imaging was performed, and does
  not carry False, which was the column's default and never said "no imaging
  was done". So a False is cleared to unknown (with its pending marker, if it
  had one), and a True is marked as a pending patient answer: it has no OMOP
  fact behind it, and without the marker the next refresh would clear it like
  any derived value with no evidence. A False the patient had entered is
  cleared too (it carries the marker, or the field history records it when a
  successful projection had already cleared the marker): "No" to the old
  question did not say no imaging was done, and an abnormal result even implies
  it was. The migration logs the two kinds of False separately. Known limit: a
  dated No against a value that was already False changes nothing, so it leaves
  neither a marker nor a revision, and is still read as the default; the OMOP
  row it projected cannot tell it apart from an imported result under the same
  concept. The carried True is not projected here; it becomes a procedure when
  the answer is saved again.

There is no reverse for the data: the old meaning was wrong for the field, and
a cleared default cannot be told apart from a cleared answer. Rather than
silently no-op, the reverse refuses once answers exist (as 0347 does): a
reverse followed by a forward run would clear every pending False and mark
every procedure-derived True as pending.
"""
import logging

from django.db import migrations, models
from django.db.models import OuterRef, Q, Subquery

logger = logging.getLogger(__name__)

ACTOR = 'migration:0403'

FIELD = 'bone_imaging_result'
OLD_PAIR = ('LOINC', '24646-7')
# dev's 0385 cleared that seed (24646-7 is in no LOINC release); a blank recipe
# names nothing a curator chose.
CLEARED_PAIR = ('', '')
NEW_PAIR = ('SNOMED', '1343575007')
SPEC = {
    'omop_table': 'Procedure',
    'unit': '',
    'value_kind': 'boolean',
    # The answer's own key (write_descriptor.pinned_projection_source_value):
    # a No retracts only the rows a Yes wrote, never an imported procedure.
    'source_value': 'patient-record:bone_imaging_result',
    'type_concept_id': None,
    'value_vocabulary': '',
    'multiple': False,
    'status': 'approved',
    'provenance': 'migration 0403',
    'notes': (
        'Corrected per SME review (#3066, CancerBot #5924): SNOMED 1343575007 '
        '"Imaging of skeletal system" (procedure) replaces LOINC 24646-7 "Bone '
        'lesion XR study". The field asks whether bone imaging was performed, '
        'irrespective of the findings; any procedure in the concept\'s '
        'hierarchy answers Yes, and no procedure leaves it unknown.'
    ),
}


def correct_mapping(apps, schema_editor):
    Concept = apps.get_model('omop_core', 'Concept')
    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')

    vocabulary_id, concept_code = NEW_PAIR
    concept = Concept.objects.filter(
        vocabulary_id=vocabulary_id, concept_code=concept_code,
    ).order_by('concept_id').first()
    if concept is None and Concept.objects.filter(vocabulary_id=vocabulary_id).exists():
        logger.warning(
            'field mapping %s: %s:%s is not in the loaded %s vocabulary; the row '
            'is approved but inert until the concept is loaded',
            FIELD, vocabulary_id, concept_code, vocabulary_id,
        )
    mapping = FieldConceptMapping.objects.filter(field_name=FIELD).first()
    if mapping is None:
        FieldConceptMapping.objects.create(
            field_name=FIELD, concept=concept,
            vocabulary_id=vocabulary_id, concept_code=concept_code, **SPEC,
        )
        return
    if mapping.status == 'rejected':
        logger.warning('field mapping %s is rejected; the #3066 correction left it alone', FIELD)
        return
    text_pair = (mapping.vocabulary_id, mapping.concept_code)
    fk_pair = (
        (mapping.concept.vocabulary_id, mapping.concept.concept_code)
        if mapping.concept_id and mapping.concept is not None else None
    )
    known = {OLD_PAIR, CLEARED_PAIR, NEW_PAIR}
    # The FK is authoritative: a curator may PATCH `concept` without the text.
    foreign = next((pair for pair in (text_pair, fk_pair)
                    if pair is not None and pair not in known), None)
    if foreign is not None:
        logger.warning(
            'field mapping %s names %s:%s, which is neither the stale proposal '
            'nor the #3066 target; left unchanged', FIELD, *foreign,
        )
        return

    already_target = NEW_PAIR in {text_pair, fk_pair}
    mapping.concept = concept
    mapping.vocabulary_id = vocabulary_id
    mapping.concept_code = concept_code
    for name in ('unit', 'omop_table', 'value_kind', 'type_concept_id',
                 'value_vocabulary', 'multiple'):
        setattr(mapping, name, SPEC[name])
    if already_target:
        # A curator's source key, note and review attribution on this very
        # concept are theirs; only the recipe shape is ours.
        mapping.status = SPEC['status']
        mapping.notes = mapping.notes or SPEC['notes']
        mapping.provenance = mapping.provenance or SPEC['provenance']
    else:
        mapping.status = SPEC['status']
        mapping.source_value = SPEC['source_value']
        mapping.provenance = SPEC['provenance']
        mapping.notes = SPEC['notes']
        # Whoever reviewed the lesion code did not approve this one.
        mapping.reviewer = None
        mapping.reviewed_at = None
    mapping.save()


def carry_answers(apps, schema_editor):
    alias = schema_editor.connection.alias
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    RecordRevision = apps.get_model('omop_core', 'RecordRevision')

    cleared_default = cleared_answer = carried = 0
    revisions = []
    # A No is not always pending: a successful projection through the old
    # Observation mapping cleared its marker at write time. The field history
    # is then the only trace of an authored No, and it tells it apart from the
    # column's old default, which was never an answer (#3205). Only the latest
    # revision counts: a No the patient later corrected to Yes says nothing
    # about a False that an import brought back afterwards. Ordered by time,
    # not id: a copied patient keeps the original ``changed_at`` but gets new
    # ids newest-first.
    latest_answer = (RecordRevision.objects.using(alias)
                     .filter(patient_record_id=OuterRef('pk'), field=FIELD)
                     .order_by('-changed_at', '-pk').values('new_value')[:1])
    # Locked: the pending list is rewritten whole, so a concurrent PATCH that
    # adds another field's marker between the read and the save must wait.
    rows = (PatientRecord.objects.using(alias).select_for_update()
            .filter(**{f'{FIELD}__isnull': False})
            .annotate(latest_answer=Subquery(latest_answer))
            .only('pk', FIELD, 'user_edited_fields'))
    for record in rows.iterator(chunk_size=500):
        edited = list(record.user_edited_fields or [])
        if getattr(record, FIELD) is True:
            if FIELD in edited:
                continue
            edited.append(FIELD)
            carried += 1
        else:
            old_value = getattr(record, FIELD)
            setattr(record, FIELD, None)
            if FIELD in edited or record.latest_answer == 'False':
                # An explicit "No" to the old question: it did not say no
                # imaging was done either (an abnormal result implies imaging).
                cleared_answer += 1
                # The cleared answer leaves no trace in the record, so keep it
                # in the field history like 0321, 0346 and 0388 do. The column's
                # old default False was never an answer and is not history.
                revisions.append(RecordRevision(
                    patient_record_id=record.pk, field=FIELD, changed_by=ACTOR,
                    old_value=str(old_value), new_value=None,
                ))
            else:
                cleared_default += 1
            edited = [name for name in edited if name != FIELD]
        record.user_edited_fields = edited
        # Historical models: no save() override, no refresh signal.
        record.save(update_fields=[FIELD, 'user_edited_fields'])
        if len(revisions) >= 500:
            RecordRevision.objects.using(alias).bulk_create(revisions, batch_size=500)
            revisions = []
    if revisions:
        RecordRevision.objects.using(alias).bulk_create(revisions, batch_size=500)
    if cleared_default or cleared_answer or carried:
        logger.info(
            '%s: cleared to unknown %d default False value(s) and %d authored '
            'False answer(s); kept %d True answer(s) as '
            'pending patient answers (#3066)',
            FIELD, cleared_default, cleared_answer, carried,
        )


def refuse_reverse(apps, schema_editor):
    """Refuse to reverse once an answer exists.

    The forward pass cannot be undone: it cleared answers and added markers it
    did not record. A reverse that no-ops would let the next forward run apply
    the legacy rule again, clearing every pending False (now a real "no imaging
    performed") and marking every procedure-derived True as pending. Mirrors
    0347.refuse_if_nulls: stop instead of rewriting answers silently.
    """
    alias = schema_editor.connection.alias
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    with schema_editor.connection.cursor() as cursor:
        cursor.execute('LOCK TABLE public.patient_record IN ACCESS EXCLUSIVE MODE')
    answered = PatientRecord.objects.using(alias).filter(
        Q(**{f'{FIELD}__isnull': False}) | Q(user_edited_fields__contains=[FIELD])
    )
    if answered.exists():
        raise RuntimeError(
            f'Refusing to reverse {FIELD}: answers exist, and the next forward '
            'run would clear them or mark them pending.')


class Migration(migrations.Migration):

    dependencies = [
        ('omop_core', '0402_bone_only_metastasis_concept_3068'),
    ]

    operations = [
        migrations.AddField(
            model_name='patientrecordconfidence',
            name='bone_imaging_result',
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.RunPython(correct_mapping, migrations.RunPython.noop),
        migrations.RunPython(carry_answers, refuse_reverse),
    ]
