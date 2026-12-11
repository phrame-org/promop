"""Give ``pd_l1_assay`` its own clone/version concept (#3125).

The field stores which PD-L1 antibody clone or assay version was used
(SP142, 22C3, SP263, 28-8, Other). LOINC 105302-4, the mapping proposed for
it, is "Immune stain PD-L1 scoring method" — the scoring method, not the
assay. No standard concept for the assay itself was identified, so the field
gets a local HK-Observation concept and its five CancerBot answers.

Existing patient answers are left exactly as they are: the answers below use
the same stored values ("SP142", "22C3", ...), so a record written before this
migration still resolves. Where no clone-specific question explains a stored
answer, the migration writes an undated local fact for it, so a refresh keeps
it and a later clone question replaces it by date. A record the clone
questions or the active recipe already explain is left alone and re-derives
from them.

Imported records are read from clone-specific LOINC questions where the LOINC
name identifies the clone; the explicit list lives in
``patient_record_service._PDL1_ASSAY_BY_LOINC``. Nothing is inferred from a
generic PD-L1 code or from the value under it.

The write path stores the answer as ``value_as_string`` and the approved
mapping reads it back. The mapping and concept stay on rollback: deleting
them would leave stored patient facts pointing at a concept that no longer
exists.
"""
import re
from datetime import date

from django.db import migrations
from django.db.models import Max, Q


def _slug(text):
    return re.sub(r'[^a-z0-9]+', '_', str(text or '').casefold()).strip('_')


def _fold(text):
    return ' '.join(str(text or '').split()).casefold()


def _db_connection(schema_editor):
    if schema_editor is not None:
        return schema_editor.connection
    from django.db import connection
    return connection

LOCAL_CONCEPT_ID_MIN = 2_000_000_000

#: A cleared OMOP row, as ``patient_record_service`` reads it.
CLEAR_VALUE = 'PatientRecord:cleared'


CONCEPT_ID = 2_100_007_902
CONCEPT_CODE = 'hko:pd-l1-assay-clone-version'
VOCABULARY_ID = 'HK-Observation'
CONCEPT_NAME = 'PD-L1 Assay (Clone/Version)'

#: Curated, human-entered clinical assertion.
_EHR_TYPE_CONCEPT_ID = 32817

#: (display, stored value, stable code, aliases). The stored value is the
#: short label existing records carry, so they need no rewrite. The code is
#: CancerBot's provider key, and the provider's label is kept as an alias.
ANSWERS = (
    ('SP142', 'SP142', 'ventana_sp142', ('VENTANA SP142',)),
    ('22C3', '22C3', 'dako_22c3_pharm_dx', ('Dako 22C3 pharmDx',)),
    ('SP263', 'SP263', 'sp263', ()),
    ('28-8', '28-8', '28_8', ()),
    ('Other', 'Other', 'other', ()),
)

#: The clone-specific LOINC questions the reader recognises. Kept here so the
#: migration can tell an unbacked record value from one an import explains.
CLONE_CODES = (
    '83052-1', '83054-7', '85147-7',
    '83055-4', '83056-2', '85148-5',
    '83057-0', '85149-3', '99064-8',
)


def seed_pdl1_assay_concept(apps, schema_editor):
    # 0240 / 0327 / 0391 keep their seed out of Django-runner test databases,
    # where a test may create its own row; this one does the same.
    if schema_editor is not None:
        name = str(schema_editor.connection.settings_dict.get('NAME') or '')
        if name.startswith('test_'):
            return

    Vocabulary = apps.get_model('omop_core', 'Vocabulary')
    Domain = apps.get_model('omop_core', 'Domain')
    ConceptClass = apps.get_model('omop_core', 'ConceptClass')
    Concept = apps.get_model('omop_core', 'Concept')
    FieldConceptMapping = apps.get_model('omop_core', 'FieldConceptMapping')
    FieldChoice = apps.get_model('omop_core', 'FieldChoice')
    FieldChoiceAlias = apps.get_model('omop_core', 'FieldChoiceAlias')
    PatientRecord = apps.get_model('omop_core', 'PatientRecord')
    Measurement = apps.get_model('omop_core', 'Measurement')
    Observation = apps.get_model('omop_core', 'Observation')

    def _spelling_owner(key, except_pk):
        """Another choice in this field/context that already answers to *key*."""
        for candidate in FieldChoice.objects.filter(
                field_name='pd_l1_assay', context_key=''):
            if candidate.pk == except_pk:
                continue
            if key in {_fold(candidate.display), _fold(candidate.code),
                       _fold(candidate.value)}:
                return candidate.pk
        return (
            FieldChoiceAlias.objects
            .filter(field_name='pd_l1_assay', context_key='', alias_key=key)
            .exclude(choice_id=except_pk)
            .values_list('choice_id', flat=True)
            .first()
        )

    Vocabulary.objects.get_or_create(
        vocabulary_id=VOCABULARY_ID,
        defaults={
            'vocabulary_name': 'HealthKey local observation source concepts',
            'vocabulary_reference': 'https://healthkey.ai',
            'vocabulary_version': '1.0',
            'vocabulary_concept_id': 0,
        },
    )
    Domain.objects.get_or_create(
        domain_id='Observation',
        defaults={'domain_name': 'Observation', 'domain_concept_id': 0},
    )
    ConceptClass.objects.get_or_create(
        concept_class_id='Clinical Observation',
        defaults={
            'concept_class_name': 'Clinical Observation',
            'concept_class_concept_id': 0,
        },
    )

    concept = Concept.objects.filter(
        vocabulary_id=VOCABULARY_ID, concept_code=CONCEPT_CODE,
    ).order_by('concept_id').first()
    if concept is not None:
        if not concept.source:
            Concept.objects.filter(pk=concept.pk).update(source='HealthKey')
    else:
        concept_id = CONCEPT_ID
        if Concept.objects.filter(concept_id=concept_id).exists():
            # Another concept sits at the id on this instance. Mint above the
            # highest local id; the code is what callers resolve by.
            highest = Concept.objects.aggregate(top=Max('concept_id'))['top'] or 0
            if highest >= 2_147_483_647:
                # concept_id is int4. Stop the deploy deliberately rather than
                # leave the field on the wrong mapping with no signal.
                raise RuntimeError(
                    'Cannot mint hko:pd-l1-assay-clone-version: concept_id is '
                    'at the int4 ceiling. Re-run this migration after the id '
                    'space is freed; check MAX(concept_id) beforehand.'
                )
            concept_id = max(highest, LOCAL_CONCEPT_ID_MIN) + 1
        concept = Concept.objects.create(
            concept_id=concept_id,
            vocabulary_id=VOCABULARY_ID,
            concept_code=CONCEPT_CODE,
            concept_name=CONCEPT_NAME,
            domain_id='Observation',
            concept_class_id='Clinical Observation',
            standard_concept=None,
            source='HealthKey',
            valid_start_date=date(1970, 1, 1),
            valid_end_date=date(2099, 12, 31),
            invalid_reason=None,
        )

    # Replace the auto-proposed scoring-method recipe, but not an independently
    # approved clone recipe: its concept/source key is where that curator's
    # projected answers already point.
    existing = FieldConceptMapping.objects.filter(field_name='pd_l1_assay').first()
    is_local_mint = (
        existing is not None
        and existing.vocabulary_id == VOCABULARY_ID
        and existing.concept_code == CONCEPT_CODE
    )
    is_scoring_method = (
        existing is not None
        and existing.vocabulary_id == 'LOINC'
        and existing.concept_code == '105302-4'
    )
    is_seed_proposal = (
        existing is not None and existing.status == 'proposed'
        and (not existing.provenance
             or existing.provenance == 'system_generated')
    )
    if existing is None or is_local_mint or is_scoring_method or is_seed_proposal:
        FieldConceptMapping.objects.update_or_create(
            field_name='pd_l1_assay',
            defaults=dict(
                concept=concept,
                vocabulary_id=VOCABULARY_ID,
                concept_code=CONCEPT_CODE,
                omop_table='observation',
                source_value=CONCEPT_CODE,
                value_kind='string',
                type_concept_id=_EHR_TYPE_CONCEPT_ID,
                status='approved',
                # Reset the proposed LOINC recipe's shape and attribution rather
                # than inheriting what update_or_create leaves out.
                unit='',
                value_vocabulary='',
                multiple=False,
                provenance='curator',
                reviewer=None,
                reviewed_at=None,
                notes=(
                    'Local mint (#3125): the assay clone/version, not the PD-L1 '
                    'scoring method.'
                ),
            ),
        )

    # The field was free text, so an instance may have no answer rows at all.
    # 0240 seeds the fixture's display-only rows; give those their stable code
    # and value. Keep the unscoped answers only: a scoped or retired row is a
    # curator decision, and a scoped row may legitimately reuse a display.
    base = FieldChoice.objects.filter(field_name='pd_l1_assay', context_key='')
    for order, (display, value, code, aliases) in enumerate(ANSWERS):
        aliases = list(aliases)
        choice = base.filter(code=code).order_by('pk').first()
        if choice is not None:
            # The stable code already names this answer; keep its display,
            # scope and retirement, canonicalise the stored value to the short
            # clone label the reader emits, and keep an earlier value as an
            # alias so old data still resolves.
            if choice.value and choice.value != value:
                aliases.append(choice.value)
            FieldChoice.objects.filter(pk=choice.pk).update(
                value=value, value_type='text')
            choice.value = value
        else:
            choice = base.filter(display=display).order_by('pk').first()
            if choice is not None and (
                    not choice.code
                    or (choice.code == _slug(display) and not choice.value)):
                # 0240 seeds a display-only row and 0365 backfills its slug;
                # both are defaults, not a curator identity. Give the answer
                # the provider code and the short stored value.
                FieldChoice.objects.filter(pk=choice.pk).update(
                    code=code, value=value, value_type='text')
                choice.code = code
                choice.value = value
            elif choice is not None:
                # A curator's identity wins; the provider key and the short
                # stored spelling become aliases, and the old value stays
                # resolvable.
                if choice.value and choice.value != value:
                    aliases.append(choice.value)
                FieldChoice.objects.filter(pk=choice.pk).update(
                    value=value, value_type='text')
                choice.value = value
                aliases.extend([code, value])
            else:
                owner_pk = None
                for spelling in (display, value, code, *aliases):
                    owner_pk = _spelling_owner(_fold(spelling), None)
                    if owner_pk is not None:
                        break
                if owner_pk is not None:
                    # Another choice already answers to one of these
                    # spellings; use it instead of creating an ambiguous twin.
                    choice = FieldChoice.objects.get(pk=owner_pk)
                    aliases.extend([display, value, code])
                else:
                    choice = FieldChoice.objects.create(
                        field_name='pd_l1_assay', display=display,
                        sort_order=order, code=code, value=value,
                        value_type='text',
                    )
        for alias in aliases:
            alias_key = ' '.join(alias.split()).casefold()
            own = {choice.code.casefold(), choice.display.casefold(),
                   (choice.value or '').casefold()}
            if alias_key in own:
                continue
            if FieldChoiceAlias.objects.filter(
                    choice=choice, alias_key=alias_key).exists():
                continue
            if _spelling_owner(alias_key, choice.pk) is not None:
                continue
            FieldChoiceAlias.objects.create(
                choice=choice, field_name='pd_l1_assay', context_key='',
                alias=alias, alias_key=alias_key, source='migration',
            )

    # The field was not writable before this mapping, and an existing answer
    # may have no fact under the new concept. Project it as an undated local
    # fact so a refresh keeps it and a later clone question replaces it by
    # date. A record the clone questions or the active recipe already explain
    # is left alone; the reader derives it.
    def _clone_evidence(model, table, person_id):
        """Whether a row the reader would accept as a clone question exists."""
        event_field = (
            'meas_event_field_concept_id' if table == 'measurement'
            else 'obs_event_field_concept_id'
        )
        rows = model.objects.filter(
            person_id=person_id, is_erroneous=False, confidence__isnull=True,
        ).filter(
            Q(**{f'{table}_source_value__in': CLONE_CODES})
            | Q(**{f'{table}_concept__concept_code__in': CLONE_CODES})
        ).select_related(f'{table}_concept').order_by(
            f'-{table}_date', f'-{table}_id')
        # The refresh hides a clear and everything it clears for the same
        # concept/source/event key; a row it hides is not evidence.
        cleared_keys = set()
        for row in rows.iterator():
            event = getattr(row, f'{table}_event_id', None)
            kind = getattr(row, event_field, None)
            key = (getattr(row, f'{table}_concept_id'),
                   getattr(row, f'{table}_source_value'), event, kind)
            if getattr(row, 'value_source_value', None) == CLEAR_VALUE:
                cleared_keys.add(key)
                continue
            if key in cleared_keys:
                continue
            if event is not None or kind is not None:
                # A diagnosis-linked fact is not read by this change; keep the
                # legacy answer pending rather than lose it.
                continue
            concept = getattr(row, f'{table}_concept')
            resolved = getattr(concept, 'concept_code', None)
            if getattr(concept, 'vocabulary_id', None) == 'LOINC' and resolved:
                code = resolved if resolved in CLONE_CODES else None
            else:
                code = getattr(row, f'{table}_source_value')
                code = code if code in CLONE_CODES else None
            if code is None:
                continue
            if code in ('83054-7', '83055-4'):
                has_text = bool(
                    getattr(row, 'value_as_string', None)
                    or getattr(row, 'value_as_concept_id', None))
                if (getattr(row, 'value_as_number', None) is not None
                        or not has_text):
                    continue
            return True
        return False

    active_mapping = (
        FieldConceptMapping.objects.filter(field_name='pd_l1_assay')
        .select_related('concept').first()
    )

    def _mapping_backed(model, table, person_id):
        """An answer or clear already exists under the active recipe's key."""
        if active_mapping is None or not active_mapping.concept_id:
            return False
        if (active_mapping.omop_table or '').lower() != table:
            return False
        source = (
            active_mapping.source_value
            or (active_mapping.concept.concept_code
                if active_mapping.concept_id else '')
        )
        if not source:
            return False
        event_field = (
            'meas_event_field_concept_id' if table == 'measurement'
            else 'obs_event_field_concept_id'
        )
        return model.objects.filter(
            person_id=person_id, is_erroneous=False, confidence__isnull=True,
            **{
                f'{table}_concept_id': active_mapping.concept_id,
                f'{table}_source_value': source,
                f'{table}_event_id__isnull': True,
                f'{event_field}__isnull': True,
            },
        ).exists()

    connection = _db_connection(schema_editor)

    def _undated_fact(concept, person_id, value):
        """Project an undated legacy answer as the local mint's own fact.

        The reader treats an undated local answer as older than any dated
        import, so a later clone question replaces it; the fact also keeps the
        answer through a refresh without a pending marker.
        """
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT setval('observation_observation_id_seq', GREATEST("
                "(SELECT last_value FROM observation_observation_id_seq), "
                "(SELECT COALESCE(MAX(observation_id), 0) FROM observation)), true)"
            )
            cursor.execute("SELECT nextval('observation_observation_id_seq')")
            observation_id = cursor.fetchone()[0]
        Observation.objects.create(
            observation_id=observation_id,
            person_id=person_id,
            observation_concept_id=concept.concept_id,
            observation_date=date(1970, 1, 1),
            observation_type_concept_id=_EHR_TYPE_CONCEPT_ID,
            value_as_string=str(value)[:60],
            observation_source_value=CONCEPT_CODE,
        )

    if PatientRecord.objects.exclude(
            pd_l1_assay__isnull=True).exclude(pd_l1_assay='').exists():
        if not Concept.objects.filter(pk=_EHR_TYPE_CONCEPT_ID).exists():
            raise RuntimeError(
                'Cannot preserve existing pd_l1_assay answers: type concept '
                f'{_EHR_TYPE_CONCEPT_ID} is not loaded.'
            )
        for record in PatientRecord.objects.exclude(
                pd_l1_assay__isnull=True).exclude(pd_l1_assay='').iterator():
            person_id = record.person_id
            if (_clone_evidence(Measurement, 'measurement', person_id)
                    or _clone_evidence(Observation, 'observation', person_id)
                    or _mapping_backed(Measurement, 'measurement', person_id)
                    or _mapping_backed(Observation, 'observation', person_id)):
                continue
            _undated_fact(concept, person_id, record.pd_l1_assay)


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0404_affirmative_answer_retraction_3030')]

    operations = [
        migrations.RunPython(seed_pdl1_assay_concept, migrations.RunPython.noop),
    ]
