"""Give ``pd_l1_assay`` its own clone/version concept (#3125).

The field stores which PD-L1 antibody clone or assay version was used
(SP142, 22C3, SP263, 28-8, Other). LOINC 105302-4, the mapping proposed for
it, is "Immune stain PD-L1 scoring method" — the scoring method, not the
assay. No standard concept for the assay itself was identified, so the field
gets a local phrame-observation concept and its five CancerBot answers.

Existing patient answers are left exactly as they are: the answers below use
the same stored values ("SP142", "22C3", ...), so a record written before this
migration still resolves. The migration writes no OMOP fact. Before
this mapping the field was written to the record only, so a user's answer is a
pending edit (``user_edited_fields``) and keeps protecting itself through a
refresh. The migration saves historical models, so the approval signal does not
fire and such an edit is not projected; an operator runs
``omop_core.project_field_to_omop`` on the approved mapping after deploy, as for
0396 and 0402, and the projected answer then competes with imports by date. A
stored value without the marker is not a user's answer (stale derived text, a
demo-profile fallback, or text the old reader copied from a linked 83052-1 row)
and re-derives on the next refresh.

Imported records are read from clone-specific LOINC questions where the LOINC
name identifies the clone; the explicit list lives in
``patient_record_service._PDL1_ASSAY_BY_LOINC``. Nothing is inferred from a
generic PD-L1 code or from the value under it.

The write path stores the answer as ``value_as_string`` and the approved
mapping reads it back. The mapping and concept stay on rollback: deleting
them would leave stored patient facts pointing at a concept that no longer
exists.
"""
import logging
import re
from datetime import date

from django.db import migrations
from django.db.models import Max

logger = logging.getLogger(__name__)


def _slug(text):
    return re.sub(r'[^a-z0-9]+', '_', str(text or '').casefold()).strip('_')


def _fold(text):
    return ' '.join(str(text or '').split()).casefold()


LOCAL_CONCEPT_ID_MIN = 2_000_000_000

CONCEPT_ID = 2_100_007_902
CONCEPT_CODE = 'hko:pd-l1-assay-clone-version'
VOCABULARY_ID = 'phrame-observation'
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

#: The clone-specific LOINC questions the reader recognises
#: (``patient_record_service._PDL1_ASSAY_BY_LOINC``).
CLONE_CODES = (
    '83052-1', '83054-7', '85147-7',
    '83055-4', '83056-2', '85148-5',
    '83057-0', '85149-3', '99064-8',
)


#: Clone questions that also carry the CPS/IC score projection
#: (``patient_record_service._PDL1_NUMERIC_SCORE_CODES``).
SCORE_CODES = ('83054-7', '83055-4')


def _recipe_rows(apps, recipe, code):
    """How many fact rows under *recipe*'s concept/source key could be answers.

    A numeric row under a score code is another field's CPS/IC score, which
    the assay reader ignores, so it does not hold the recipe back.
    """
    source = recipe.source_value or code
    count = 0
    for model_name, concept_field, source_field in (
            ('Measurement', 'measurement_concept_id', 'measurement_source_value'),
            ('Observation', 'observation_concept_id', 'observation_source_value')):
        model = apps.get_model('omop_core', model_name)
        rows = model.objects.filter(**{
            concept_field: recipe.concept_id, source_field: source})
        if code in SCORE_CODES:
            rows = rows.filter(value_as_number__isnull=True)
        count += rows.count()
    return count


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

    # Replace the auto-proposed scoring-method recipe and an approved recipe on
    # a clone question with no fact rows, but not another independently
    # curated recipe: its
    # concept/source key is where that curator's projected answers already
    # point.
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
        and existing.status == 'proposed'
    )
    # A clone question's code, not the value under it, names the clone: an
    # answer written under it would read back as that code's clone (SP142
    # saved under 85147-7 reads as 22C3). Only an approved recipe was used for
    # writes; a rejected or curator-proposed one is a curator's decision. The
    # concept itself is read, as the write descriptor and reader do; a row
    # whose concept is not loaded falls back to its stored vocabulary/code.
    if existing is not None and existing.concept_id is not None:
        recipe_vocabulary = existing.concept.vocabulary_id
        recipe_code = existing.concept.concept_code
    elif existing is not None:
        recipe_vocabulary, recipe_code = existing.vocabulary_id, existing.concept_code
    else:
        recipe_vocabulary = recipe_code = None
    is_clone_question = (
        existing is not None
        and existing.status == 'approved'
        and recipe_vocabulary == 'LOINC'
        and recipe_code in CLONE_CODES
    )
    if is_clone_question and existing.concept_id is not None:
        rows = _recipe_rows(apps, existing, recipe_code)
        if rows:
            # Rows under the recipe may be answers it wrote or imported
            # reports, and they cannot be told apart safely here. Re-pointing
            # would leave its answers and clears behind, so the recipe stays
            # (#3199). It is no longer used for writes, and its rows read as
            # imports, so an answer it wrote reads as the code's clone.
            message = (
                f'pd_l1_assay: the approved recipe on clone question '
                f'{recipe_code} has {rows} fact row(s); it is not re-pointed. '
                f'Audit them before moving answers (#3199).'
            )
            logger.warning(message)
            print(message)
            is_clone_question = False
    is_seed_proposal = (
        existing is not None and existing.status == 'proposed'
        and (not existing.provenance
             or existing.provenance == 'system_generated')
    )
    if (existing is None or is_local_mint or is_scoring_method
            or is_clone_question or is_seed_proposal):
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
            if choice.value != value and _spelling_owner(
                    _fold(value), choice.pk) is None:
                if choice.value:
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
                # resolvable. A spelling another choice already answers to is
                # left with it rather than made ambiguous.
                if choice.value != value and _spelling_owner(
                        _fold(value), choice.pk) is None:
                    if choice.value:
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


class Migration(migrations.Migration):

    dependencies = [('omop_core', '0412_preserve_legacy_concomitant_answer_3070')]

    operations = [
        migrations.RunPython(seed_pdl1_assay_concept, migrations.RunPython.noop),
    ]
