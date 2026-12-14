"""One OMOP fact per reviewed answer of a comma-joined field (#3103).

``breast_tumor_location`` holds several breast sites in one comma-joined text.
Writing that text under a single concept would assert one fact whose value is a
list; this recipe writes one Observation per selected site instead, at the
site's own reviewed concept and keyed ``breast-location:<choice code>``. A
deselected site is cleared the way a scalar answer is, so history is kept, and
a later derivation reads the set back from those rows.

Two rules hold the recipe to reviewed data:

* only an **approved** ``FieldConceptMapping`` with a resolved concept and
  ``multiple=True`` switches it on; a proposed mapping changes nothing, so the
  field stays record-only until a curator (and, by the two-person rule, an
  approver) signs it off;
* an answer's concept is its **approved** ``value_as_concept`` decision. A
  primary ``FieldChoiceCode`` is not used as a fallback here (#3103 asks for a
  reviewed destination per answer), so a code a curator attaches later cannot
  make an unreviewed site project. A selected answer with no decision writes
  **nothing at all** rather than part of the set; the record keeps the answer
  and a projection is retried when the decision lands.

The field's concept is the recipe's gate and the place a curator reviews the
question; each selected answer is stored at its own concept, because that is
what an OMOP reader looks a site up by.

A site's row is written with the author the caller passes (a patient's answer
keeps the self-report type and its provenance, as every other edit does) and
read back from the field's own key, before the cleared-history filter, so a
clear this recipe wrote is seen.
"""
from __future__ import annotations

from django.db import transaction

#: The fields this recipe owns. A field here keeps its PatientRecord-first
#: write and gains a per-answer projection only while its mapping is approved.
FIELDS = frozenset({'breast_tumor_location', 'distant_metastasis_sites'})

#: The fields whose answers project only from an approved decision, never from
#: a primary code. Laterality uses the scalar recipe but obeys the same rule.
DECISION_ONLY_FIELDS = FIELDS | {'breast_tumor_laterality'}

#: Key prefix of one answer's row, per field. The suffix is the choice's stable
#: code, which a label rename leaves alone; a retired choice still resolves.
SOURCE_PREFIXES = {
    'breast_tumor_location': 'breast-location:',
    'distant_metastasis_sites': 'distant-metastasis:',
}

#: The original single-field constant, kept for callers and older tests (#3103).
SOURCE_PREFIX = SOURCE_PREFIXES['breast_tumor_location']


def source_prefix(field):
    """The key prefix of the field's per-answer rows."""
    return SOURCE_PREFIXES[field]


def _fold(text):
    return ' '.join(str(text or '').split()).casefold()


def _gate(mapping):
    """Whether *mapping* switches this recipe on, for the writer and reader.

    The curated row may spell its table ``Observation``; the writer and the
    reader are the Observation table, so anything else is not this recipe. One
    predicate for both, so a row the descriptor accepts is one the derivation
    also reads and clears.
    """
    from omop_core.services.write_descriptor import mapping_target_for

    return bool(
        mapping is not None
        and mapping.status == 'approved'
        and mapping.multiple
        and mapping.concept_id
        and mapping_target_for(mapping.omop_table) == 'observation'
    )


def _mapping(field):
    """The approved, resolved set mapping of *field*, or None."""
    from omop_core.models import FieldConceptMapping

    for mapping in FieldConceptMapping.objects.filter(
            field_name=field, status='approved', multiple=True,
            concept__isnull=False):
        if _gate(mapping):
            return mapping
    return None


def _choices(field):
    """Every choice of *field*, in the order the picker offers it.

    Retired choices are included: stored data still carries their spelling.
    Aliases are prefetched because resolution reads them for every answer.
    """
    from omop_core.models import FieldChoice

    return list(
        FieldChoice.objects.filter(field_name=field)
        .exclude(context_key__startswith='lookup:')
        .prefetch_related('aliases')
        .order_by('sort_order', 'display')
    )


def _spellings(choices):
    """``{folded spelling: choice}`` for every label, code, value and alias.

    Scope is not consulted: a choice scoped to Breast Cancer is still the
    answer a breast record saved, and the write that saved it already passed
    the descriptor's offered set. A retired choice yields to the live one that
    replaced it; two **live** choices that share a spelling (a display and a
    code are unique per field and context, a stored value is not) name neither,
    because a guess there would be worse than a pending edit.
    """
    found = {}
    live = {}
    ambiguous = set()
    for choice in sorted(choices, key=lambda c: c.retired_at is not None):
        for text in (
            choice.display, choice.code, choice.stored_value,
            *(alias.alias_key for alias in choice.aliases.all()),
        ):
            key = _fold(text)
            if not key:
                continue
            if key in found and found[key].pk != choice.pk:
                if live.get(key) and choice.retired_at is None:
                    # Two live choices answer to one spelling: neither wins.
                    ambiguous.add(key)
                # A retired choice never speaks over the live one.
                continue
            found[key] = choice
            live[key] = choice.retired_at is None
    for key in ambiguous:
        found.pop(key, None)
    return found


def _recipes(field, mapping=None):
    """``(mapping, choices, {choice code: recipe})``, or None.

    A choice with no approved decision, or whose source key would not fit the
    column, has no recipe. The projector refuses a set that names one, so a
    partial set never stands for the answer the record holds.
    """
    from omop_core.models import Observation
    from omop_core.services.field_value_mappings import answer_concepts_by_choice
    from omop_core.services.mappings import CONCEPT_EHR_TYPE

    mapping = mapping or _mapping(field)
    if mapping is None:
        return None
    concepts = answer_concepts_by_choice([field], decisions_only=True).get(field, {})
    width = Observation._meta.get_field('observation_source_value').max_length
    choices = _choices(field)
    recipes = {}
    # A mapping with ``value_kind='concept'`` stores the question itself as the
    # row's concept and the reviewed answer as its value (``value_as_concept_id``),
    # which is what a LOINC answer-list question expects: selecting LA137-2
    # "None" must not make a qualifier value the observation concept (#3069).
    # The earlier ``string`` recipe (breast tumor location) keeps one concept per
    # answer and the answer text as the value.
    concept_mode = mapping.value_kind == 'concept'
    for choice in choices:
        # The concept of *this* choice: two answers can share a stored value,
        # and a spelling map would give the live answer a retired one's concept.
        concept_id = concepts.get(choice.pk)
        if concept_id is None:
            continue
        source_value = source_prefix(field) + choice.code
        if width is not None and len(source_value) > width:
            continue
        if concept_mode:
            recipes[choice.code] = {
                'omop_table': 'observation',
                'concept_id': mapping.concept_id,
                'source_value': source_value,
                'type_concept_id': mapping.type_concept_id or CONCEPT_EHR_TYPE,
                'value_kind': 'concept',
                'value_concept_map': {choice.display: concept_id},
            }
        else:
            recipes[choice.code] = {
                'omop_table': 'observation',
                'concept_id': concept_id,
                'source_value': source_value,
                'type_concept_id': mapping.type_concept_id or CONCEPT_EHR_TYPE,
                'value_kind': 'string',
            }
    return mapping, choices, recipes


_UNSET = object()


def descriptor_entry(field, options=None, mapping=_UNSET):
    """The writable-field entry for a projectable set field, or None.

    None keeps the record-only entry ``write_descriptor`` emits for a
    comma-joined field, which is the state while the mapping is proposed.
    *mapping* is the approved row ``_curated_writes`` already read; ``None``
    there means it fetched none, so no second lookup is made. ``_UNSET`` (a
    caller that has not read the rows) looks the row up.
    """
    if field not in FIELDS:
        return None
    if mapping is None:
        return None
    if mapping is not _UNSET and not _gate(mapping):
        # The row `_curated_writes` read is approved but not yet a recipe: no
        # concept, not a set, or another table. Keep the record-only entry,
        # as the reader would have nothing to read back.
        return None
    built = _recipes(field) if mapping is _UNSET else _recipes(field, mapping=mapping)
    if built is None:
        return None
    mapping, choices, recipes = built
    if not recipes:
        return None
    entry = {
        'kind': 'direct',
        'writable': True,
        'target': 'patient_record',
        'value_kind': 'string',
        'multiple': True,
        'curated': True,
        'reason': (
            'Written to PatientRecord as a comma-joined set; each selected '
            'site is projected as its own Observation.'),
        'projection': {
            'omop_table': 'observation',
            'choice_projections': recipes,
        },
    }
    if options:
        entry['options'] = options
    return entry


def _answer_list(value, field=None):
    """The trimmed answers of a record value, or [] for a clear."""
    from omop_core.services.multi_answer import normalise

    text = normalise(value, field=field)
    if not text:
        return []
    return [part.strip() for part in text.split(',') if part.strip()]


def _selection_pairs(value, spellings, field=None):
    """``[(written text, choice)]``, or None when one names no choice."""
    pairs = []
    for part in _answer_list(value, field):
        choice = spellings.get(_fold(part))
        if choice is None:
            return None
        pairs.append((part, choice))
    return pairs


def _latest_rows(rows, prefix):
    """``{choice code: newest row}`` for the field's own keyed rows."""
    latest = {}
    for row in sorted(rows, key=lambda r: (r.observation_date, r.observation_id)):
        source = row.observation_source_value or ''
        if source.startswith(prefix):
            latest[source[len(prefix):]] = row
    return latest


def _row_recipe(row):
    """A clear recipe built from a row this field already wrote.

    Used to deselect an answer whose decision was withdrawn after it was
    written: the row still names the site, its concept and its key, so the
    clear goes to the same fact instead of leaving the old answer to be read
    back as if it had never been removed.
    """
    if not row.observation_concept_id or not row.observation_source_value:
        return None
    return {
        'omop_table': 'observation',
        'concept_id': row.observation_concept_id,
        'source_value': row.observation_source_value,
        'type_concept_id': row.observation_type_concept_id,
        'value_kind': 'string',
    }


def project_selections(person, field, value, projection, *,
                       type_concept_id=None, patient_user_id=None,
                       fact_date=None, as_of=None, as_of_datetime=None, fresh=False):
    """Write, update or clear one row per selected site; True when acknowledged.

    All rows are written in one transaction: a failed write rolls the whole set
    back and the record keeps its answer pending, rather than leaving a set
    that is neither the old answer nor the new one. ``fresh`` rebuilds the
    recipes inside the transaction, which the mapping-approval backfill uses so
    a decision withdrawn while it runs cannot authorize a later patient.
    """
    from omop_core.models import Observation, Person
    from omop_core.services.omop_projection import CLEAR_VALUE, project_single_value

    with transaction.atomic():
        Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        if fresh:
            built = _recipes(field)
            if built is None:
                return False
            _mapping_row, choices, recipes = built
        else:
            recipes = projection.get('choice_projections') or {}
            choices = _choices(field)
        spellings = _spellings(choices)
        pairs = _selection_pairs(value, spellings, field)
        if pairs is None:
            return False
        selected = list(dict.fromkeys(choice.code for _text, choice in pairs))
        if any(code not in recipes for code in selected):
            # A selected site with no approved decision: write nothing rather
            # than part of the set, and leave the answer pending on the record.
            return False
        rows = list(Observation.objects.filter(
            person=person, is_erroneous=False, confidence__isnull=True,
            observation_source_value__startswith=source_prefix(field),
        ))
        latest = _latest_rows(rows, source_prefix(field))
        removed = []
        for code, row in latest.items():
            if row.value_source_value == CLEAR_VALUE:
                continue
            # The row's key names the site it was written for, so a concept
            # whose decision has since been withdrawn still identifies the
            # answer to clear.
            if code not in selected:
                removed.append(code)
        author = {
            'type_concept_id': type_concept_id,
            'patient_user_id': patient_user_id,
            'fact_date': fact_date,
            'as_of': as_of,
            'as_of_datetime': as_of_datetime,
        }
        for text, choice in pairs:
            recipe = recipes[choice.code]
            value = choice.display if recipe.get('value_kind') == 'concept' else text
            if not project_single_value(
                    person, field, value, recipe, acknowledge_existing=True,
                    **author):
                raise ValueError('Answer-set projection failed')
        for code in removed:
            row = latest[code]
            # Clear the fact the row actually is. A retired answer's stored
            # value can match a live one's, in which case a recipe looked up by
            # value would write the clear under the live key and leave the old
            # row affirmative and readable.
            recipe = _row_recipe(row) or recipes.get(code)
            if recipe is None:
                raise ValueError('Answer-set projection failed')
            if not project_single_value(
                    person, field, None, recipe, acknowledge_existing=True,
                    type_concept_id=type_concept_id, patient_user_id=patient_user_id):
                raise ValueError('Answer-set projection failed')
    return True


def read_value(field, snapshot):
    """The comma-joined set the field's own facts hold, or None.

    None means the reader has no opinion: no approved set mapping, no row
    under the field's key and no imported fact at the approved question. The
    record's own value then stands. An empty string is a **confirmed empty**
    set (every site's newest row is a clear), which a derivation writes, so a
    final imported clear removes the last site from the record.

    Rows are read before the cleared-history filter. The newest row per site
    answers it: its text when it names the site its key names, else its value
    concept when that is the site's approved concept. A fact imported at the
    approved question itself (no private key) also answers a choice its value
    concept or text names, unless keyed history exists for that choice. A
    contradictory set (the exclusive answer beside a site) is not an answer
    any write path accepts, so the reader has no opinion rather than publish
    it (#3069).
    """
    from omop_core.services.multi_answer import EXCLUSIVE_ANSWER, is_exclusive
    from omop_core.services.omop_projection import CLEAR_VALUE

    mapping = _mapping(field)
    if mapping is None:
        return None
    prefix = source_prefix(field)
    rows = getattr(snapshot, 'answer_set_observations', None)
    if rows is None:
        rows = [
            row for row in getattr(snapshot, 'observations', None) or []
            if (row.observation_source_value or '').startswith(prefix)
        ]
    choices = _choices(field)
    spellings = _spellings(choices)
    concepts = _concepts(field)
    by_code = {choice.code: choice for choice in choices}
    latest = _latest_rows(rows, prefix)
    decoded, saw_known, saw_clear = {}, False, False
    for code, row in latest.items():
        choice = by_code.get(code)
        if choice is None:
            continue
        saw_known = True
        if row.value_source_value == CLEAR_VALUE or _is_clear_row(row):
            saw_clear = True
            continue
        text = _row_answer(row, choice, spellings, concepts)
        if text is not None:
            decoded[choice.code] = text

    # Imported facts filed under the approved question itself: their value
    # concept or text names a reviewed answer. A choice with keyed history is
    # decided by that history, including a clear.
    by_concept = {}
    for choice in choices:
        concept_id = concepts.get(choice.pk)
        if concept_id is not None:
            by_concept.setdefault(concept_id, choice)
    imported = {}
    for row in getattr(snapshot, 'observations', None) or []:
        if mapping.concept_id is None or row.observation_concept_id != mapping.concept_id:
            continue
        if (row.observation_source_value or '').startswith(prefix):
            continue
        if getattr(row, 'is_erroneous', False) or getattr(row, 'confidence', None) is not None:
            continue
        choice = by_concept.get(row.value_as_concept_id)
        if choice is None and row.value_as_string:
            choice = spellings.get(_fold(row.value_as_string))
        if choice is None or choice.code in latest:
            continue
        text = _row_answer(row, choice, spellings, concepts)
        if text is None:
            continue
        key = (getattr(row, 'observation_date', None), getattr(row, 'observation_id', 0) or 0)
        if choice.code not in imported or key >= imported[choice.code][0]:
            imported[choice.code] = (key, text)
    for code, (_key, text) in sorted(imported.items()):
        decoded[code] = text
        saw_known = True

    if not saw_known:
        return None
    if not decoded:
        return '' if saw_clear else None
    chosen = [by_code[code] for code in decoded if code in by_code]
    exclusive = EXCLUSIVE_ANSWER.get(field)
    if exclusive and len(chosen) > 1 and any(
            is_exclusive(choice, exclusive) for choice in chosen):
        return None
    answered = [
        (choice.sort_order, choice.display, decoded[choice.code])
        for choice in choices
        if decoded.get(choice.code)
    ]
    return ', '.join(text for _order, _display, text in sorted(answered))


def _row_answer(row, choice, spellings, concepts):
    """The answer text a row names for *choice*, or None."""
    if row.value_as_string:
        # The fact keeps the text the record held, including a legacy spelling;
        # it answers this site when it names the keyed choice.
        named = spellings.get(_fold(row.value_as_string))
        if named is not None and named.pk == choice.pk:
            return row.value_as_string
    if row.value_as_concept_id:
        expected = concepts.get(choice.pk)
        if expected is not None and row.value_as_concept_id == expected:
            return choice.stored_value
    return None


def _is_clear_row(row):
    return not row.value_as_string and not row.value_as_concept_id


def _concepts(field):
    """``{choice pk: approved concept id}``, decisions only (#3103).

    Kept per choice rather than inverted or keyed by a spelling: two choices
    may share a concept or a stored value, and a row's key already says which
    choice it was written for.
    """
    from omop_core.services.field_value_mappings import answer_concepts_by_choice

    return answer_concepts_by_choice([field], decisions_only=True).get(field, {})
