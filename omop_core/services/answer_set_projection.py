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
* an answer no curator has decided has no recipe, and the projector then
  writes **nothing at all** rather than part of the set. The record keeps the
  answer, and a projection is retried when the decision lands.

The field's concept is the recipe's gate and the place a curator reviews the
question; each selected answer is stored at its own concept, because that is
what an OMOP reader looks a site up by. ``answer_concept_ids`` supplies the
approved ``value_as_concept`` decision of every answer, so the answers and the
concepts they write cannot disagree with the answer editor.
"""
from __future__ import annotations

from django.db import transaction

#: The fields this recipe owns. A field here keeps its PatientRecord-first
#: write and gains a per-answer projection only while its mapping is approved.
FIELDS = frozenset({'breast_tumor_location'})

#: Key prefix of one answer's row. The suffix is the choice's stable code,
#: which a label rename leaves alone; a retired choice still resolves.
SOURCE_PREFIX = 'breast-location:'


def _mapping(field):
    """The approved, resolved set mapping of *field*, or None."""
    from omop_core.models import FieldConceptMapping

    return (
        FieldConceptMapping.objects
        .filter(
            field_name=field, status='approved', multiple=True,
            concept__isnull=False, omop_table__in=('measurement', 'observation'),
        )
        .first()
    )


def _choices(field):
    """Every choice of *field*, in the order the picker offers it.

    Retired choices are included: stored data still carries their spelling.
    """
    from omop_core.models import FieldChoice

    return list(
        FieldChoice.objects.filter(field_name=field)
        .exclude(context_key__startswith='lookup:')
        .order_by('sort_order', 'display')
    )


def _recipes(field):
    """``(mapping, choices, {stored answer: recipe})``, or None.

    A choice with no reviewed concept, or whose source key would not fit the
    column, has no recipe. The projector refuses a set that names one, so a
    partial set never stands for the answer the record holds.
    """
    from omop_core.models import Observation
    from omop_core.services.field_value_mappings import answer_concept_ids
    from omop_core.services.mappings import CONCEPT_EHR_TYPE

    mapping = _mapping(field)
    if mapping is None:
        return None
    concepts = answer_concept_ids([field]).get(field, {})
    width = Observation._meta.get_field('observation_source_value').max_length
    choices = _choices(field)
    recipes = {}
    for choice in choices:
        concept_id = concepts.get(choice.stored_value)
        if concept_id is None:
            continue
        source_value = SOURCE_PREFIX + choice.code
        if width is not None and len(source_value) > width:
            continue
        recipes[choice.stored_value] = {
            'omop_table': mapping.omop_table,
            'concept_id': concept_id,
            'source_value': source_value,
            'type_concept_id': mapping.type_concept_id or CONCEPT_EHR_TYPE,
            'value_kind': 'string',
        }
    return mapping, choices, recipes


def descriptor_entry(field, options=None):
    """The writable-field entry for a projectable set field, or None.

    None keeps the record-only entry ``write_descriptor`` emits for a
    comma-joined field, which is the state while the mapping is proposed.
    """
    if field not in FIELDS:
        return None
    built = _recipes(field)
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
            'omop_table': mapping.omop_table,
            'choice_projections': recipes,
            'choice_values': [choice.stored_value for choice in choices],
        },
    }
    if options:
        entry['options'] = options
    return entry


def _answer_list(value):
    """The trimmed answers of a record value, or [] for a clear."""
    from omop_core.services.multi_answer import normalise

    text = normalise(value)
    if not text:
        return []
    return [part.strip() for part in text.split(',') if part.strip()]


def _selection_pairs(field, value):
    """``[(written text, stored answer)]``, or None when one names no choice.

    The written text is the token the record holds, so a legacy spelling that
    a curator's alias resolves still reaches the fact as it was typed; ordering
    and clearing work on the stored answer.
    """
    from omop_core.services import field_choices

    pairs = []
    for part in _answer_list(value):
        try:
            choice = field_choices.resolve(field, part)
        except field_choices.ChoiceError:
            return None
        if choice is None:
            return None
        pairs.append((part, choice.stored_value))
    return pairs


def values_from_rows(field, rows):
    """The answers the newest row per site currently says are selected."""
    from omop_core.services.omop_projection import CLEAR_VALUE

    by_code = {choice.code: choice for choice in _choices(field)}
    current = {}
    for row in sorted(rows, key=lambda r: (r.observation_date, r.observation_id), reverse=True):
        source = row.observation_source_value or ''
        if not source.startswith(SOURCE_PREFIX):
            continue
        code = source[len(SOURCE_PREFIX):]
        choice = by_code.get(code)
        if choice is None or code in current:
            continue
        present = (
            row.value_source_value != CLEAR_VALUE
            and bool(row.value_as_string or row.value_as_concept_id)
        )
        current[code] = choice.stored_value if present else None
    return [answer for answer in current.values() if answer]


def project_selections(person, field, value, projection):
    """Write, update or clear one row per selected site; True when acknowledged.

    All rows are written in one transaction: a failed write rolls the whole set
    back and the record keeps its answer pending, rather than leaving a set
    that is neither the old answer nor the new one.
    """
    from omop_core.models import Observation, Person
    from omop_core.services.omop_projection import project_single_value

    pairs = _selection_pairs(field, value)
    if pairs is None:
        return False
    selected = list(dict.fromkeys(stored for _text, stored in pairs))
    recipes = projection.get('choice_projections') or {}
    known = set(projection.get('choice_values') or recipes)
    if any(stored not in known for _text, stored in pairs):
        return False
    if any(stored not in recipes for _text, stored in pairs):
        # A selected site with no reviewed concept: write nothing rather than
        # part of the set, and leave the answer pending on the record.
        return False
    with transaction.atomic():
        Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        rows = list(Observation.objects.filter(
            person=person, is_erroneous=False, confidence__isnull=True,
            observation_source_value__startswith=SOURCE_PREFIX,
        ))
        previous = values_from_rows(field, rows)
        removed = [answer for answer in previous if answer not in selected]
        for text, stored in pairs:
            if not project_single_value(
                    person, field, text, recipes[stored], acknowledge_existing=True):
                raise ValueError('Answer-set projection failed')
        for answer in removed:
            recipe = recipes.get(answer)
            if recipe is None:
                continue
            if not project_single_value(
                    person, field, None, recipe, acknowledge_existing=True):
                raise ValueError('Answer-set projection failed')
    return True


def read_value(field, snapshot):
    """The comma-joined set the field's own facts hold, or None.

    None means this reader has nothing to say: no approved set mapping, or no
    row under the field's key. The record's own value then stands, which keeps
    a proposed mapping and an untouched record from changing anything. The
    rows are read before the cleared-history filter, so a clear this recipe
    wrote is seen and the site it removed stays removed.

    Rows are matched by the key's choice code first; a row carrying only a
    value concept (an import using the same key) reads through the same
    approved answer decisions the projection writes from.
    """
    from omop_core.services import field_choices
    from omop_core.services.omop_projection import CLEAR_VALUE

    rows = getattr(snapshot, 'answer_set_observations', None)
    if rows is None:
        rows = snapshot.observations
    rows = [
        row for row in rows
        if (row.observation_source_value or '').startswith(SOURCE_PREFIX)
    ]
    if not rows:
        return None
    if _mapping(field) is None:
        return None
    choices = _choices(field)
    by_code = {choice.code: choice for choice in choices}
    by_value = None
    latest = {}
    for row in sorted(rows, key=lambda r: (r.observation_date, r.observation_id)):
        code = (row.observation_source_value or '')[len(SOURCE_PREFIX):]
        choice = by_code.get(code)
        if choice is None:
            continue
        text = None
        if row.value_source_value == CLEAR_VALUE:
            latest[code] = None
            continue
        if row.value_as_string:
            try:
                named = field_choices.resolve(field, row.value_as_string)
            except field_choices.ChoiceError:
                named = None
            if named is None or named.pk != choice.pk:
                continue
            text = row.value_as_string
        elif row.value_as_concept_id:
            if by_value is None:
                from omop_core.services.field_value_mappings import answer_values_by_concept
                by_value = answer_values_by_concept([field]).get(field, {})
            text = by_value.get(row.value_as_concept_id)
            if text != choice.stored_value:
                continue
        latest[code] = text
    answers = [
        (choice.sort_order, latest[choice.code])
        for choice in choices
        if latest.get(choice.code)
    ]
    if not answers:
        return None
    return ', '.join(text for _order, text in sorted(answers))
