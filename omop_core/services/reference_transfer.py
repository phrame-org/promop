"""Copy reference data (see instance_data) from another PRomop instance into this one.

Rows are matched on a natural key, never on the source pk, because instances
number rows independently. Foreign keys travel as the related row's natural
key and concepts as (vocabulary_id, concept_code), then resolve on arrival.
Links to system data, like the Identity that created a row, are cleared: the
same id is a different person on another instance.

The field-mapping and code-mapping tables go through field_curation_transfer,
whose payload is also a fixture format. Everything here wraps it.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any, TypedDict

from django.db import transaction
from django.db.models import Field, Model, Q
from django.utils import timezone

from omop_core.models import (
    Concept,
    ConceptClass,
    ChronicConditionOverride,
    ConceptMappingDone,
    ConceptMappingNote,
    ConceptMappingPriority,
    DiseaseAlias,
    DiseaseCategoryChoice,
    DiseaseCategoryMapping,
    DiseaseTherapyRegimen,
    Domain,
    MappingDestinationCandidate,
    SourceCodeAxisVariant,
    SourceCodeConceptMapping,
    TherapyComponentClassLink,
    TherapyOutcome,
    TherapyRegimenComponent,
    ToxicityGrade,
    Vocabulary,
)
from omop_core.services.field_curation_transfer import (
    TABLES as CURATION_TABLES,
    TransferStats,
    apply_payload,
    iter_code_mappings,
    read_payload,
)
from omop_core.services.instance_copy import (
    CHUNK,
    ConceptRef,
    chunked,
    concept_refs,
    local_concept_ids,
)
from omop_core.mapping.therapy import SOURCE_HEALTHKEY
from omop_core.services import hkl_duplicates
from omop_core.services.instance_data import lookup_models
from omop_core.services.pk import next_pk_batch
from omop_core.services.source_vocabularies import WEARABLE_SOURCE_VOCABULARIES

Columns = dict[str, Any]
Key = tuple[Any, ...]


class ReferenceRow(TypedDict):
    """One row, with links as natural keys so it means the same on any instance."""
    values: Columns
    links: dict[str, Key | None]
    concepts: dict[str, ConceptRef | None]
    m2m: dict[str, list[Key]]


class LocalConcepts(TypedDict):
    """HealthKey-minted concepts and the vocabulary rows they need."""
    vocabularies: list[Columns]
    domains: list[Columns]
    classes: list[Columns]
    concepts: list[Columns]


class WearablePayload(TypedDict):
    """What read_wearable_mappings reads, ready for apply_wearable_mappings."""
    local_concepts: LocalConcepts
    release_concepts: LocalConcepts
    code_mappings: list[dict[str, Any]]
    # Destination unit of each global mapping, by (source vocabulary, source code).
    units: dict[tuple[str, str], ConceptRef | None]
    candidates: list[ReferenceRow]
    axis_variants: list[ReferenceRow]


class ReferencePayload(TypedDict):
    """Everything read_reference reads, ready for apply_reference."""
    local_concepts: LocalConcepts
    tables: dict[str, Iterable[ReferenceRow]]
    curation: dict[str, Any]
    candidates: Iterable[ReferenceRow]
    axis_variants: Iterable[ReferenceRow]


@dataclass(frozen=True)
class ReferenceTable:
    """A copied reference model and the columns that identify a row on any instance."""
    model: type[Model]
    key: tuple[str, ...]

    @property
    def label(self) -> str:
        return self.model._meta.object_name


class _Rollback(Exception):
    """Unwinds the transaction after a dry run."""


@cache
def copied_tables() -> list[ReferenceTable]:
    """Tables in write order: a row comes after every table its keys point at."""
    models = {*lookup_models(), ToxicityGrade}
    # MutationCode points at MutationGene, so lookups without such links go first.
    lookups = sorted(models, key=lambda m: (
        any(f.related_model in models for f in m._meta.concrete_fields), m._meta.label,
    ))
    tables = [
        # Disease.category points at a category choice, so copy categories
        # before Disease and the rest of the lookup vocabulary.
        ReferenceTable(DiseaseCategoryChoice, ('code',)),
        *(ReferenceTable(m, ('code',)) for m in lookups),
        ReferenceTable(DiseaseAlias, ('namespace', 'normalized_name')),
        ReferenceTable(TherapyRegimenComponent, ('regimen', 'component')),
        ReferenceTable(TherapyComponentClassLink, ('component', 'therapy_class')),
        ReferenceTable(DiseaseTherapyRegimen, ('disease', 'round', 'regimen')),
        ReferenceTable(TherapyOutcome, ('code',)),
    ]
    marker = _lab_marker()
    if marker is not None:
        tables.append(ReferenceTable(marker, ('loinc_code',)))
    tables += [
        # Curator priority (#1914), matched on the concept's natural key. A
        # concept not loaded here is skipped with a warning.
        ReferenceTable(ConceptMappingPriority, ('concept',)),
        ReferenceTable(ConceptMappingDone, ('concept',)),
        ReferenceTable(ConceptMappingNote, ('concept',)),
        ReferenceTable(DiseaseCategoryMapping, ('disease_name',)),
        ReferenceTable(ChronicConditionOverride, ('code',)),
    ]
    return tables


def _lab_marker() -> type[Model] | None:
    # Imported here: patient_portal's models import omop_core's at load time.
    # A host that does not install patient_portal (CB ADR 0001) has no such
    # table; its reference data is the rest of the set, not a failed copy.
    from django.apps import apps

    if not apps.is_installed('patient_portal'):
        return None
    from patient_portal.models import LabMarker

    return LabMarker


def unavailable_tables() -> list[str]:
    """Reference tables this host cannot carry because their app is not installed.

    Reported by the command so a skipped table reads as a decision, never as a
    copy that quietly covered less than the source.
    """
    return [] if _lab_marker() is not None else ['LabMarker']


# Named subsets for a host that needs one part of the reference set, not all of
# it. ``selected_tables`` closes each over the copied tables its foreign keys
# name, so a link cannot be cleared because the table it points at stayed behind.
GROUPS: dict[str, tuple[str, ...]] = {
    'therapy': (
        'Disease', 'TherapyRound', 'TherapyRegimen', 'TherapyComponent',
        'TherapyClass', 'TherapyRegimenComponent', 'TherapyComponentClassLink',
        'DiseaseTherapyRegimen', 'TherapyOutcome',
    ),
}


def selected_tables(labels: Sequence[str] | None = None) -> list[ReferenceTable]:
    """The copied tables named by labels, plus those their foreign keys need.

    None means the whole set. A label is a model's object name
    (``TherapyRegimen``) or its model label (``omop_core.TherapyRegimen``),
    case-insensitively.
    """
    tables = copied_tables()
    if labels is None:
        return tables
    by_label = {t.label.lower(): t for t in tables}
    by_model = {t.model._meta.label_lower: t for t in tables}
    chosen: set[type[Model]] = set()
    unknown: list[str] = []
    for label in labels:
        name = str(label).strip()
        table = by_label.get(name.lower()) or by_model.get(name.lower())
        if table is None:
            unknown.append(name)
        else:
            chosen.add(table.model)
    if unknown:
        known = ', '.join(sorted(t.label for t in tables))
        raise ValueError(
            f'Unknown reference table(s): {", ".join(sorted(unknown))}. Known: {known}.')
    # Close over the copied tables a chosen row points at. Links to tables that
    # are not copied are cleared on arrival by design, so they are not added.
    # Many-to-many links count too: _apply_m2m replaces the whole set, so a
    # target table left behind would clear the links it should have kept.
    copied_models = {t.model for t in tables}
    pending = True
    while pending:
        pending = False
        for model in tuple(chosen):
            related_models = [
                field.related_model
                for field in (*model._meta.concrete_fields, *model._meta.many_to_many)
                if field.is_relation
            ]
            for related in related_models:
                if related in copied_models and related not in chosen:
                    chosen.add(related)
                    pending = True
    return [t for t in tables if t.model in chosen]


# After the code mappings, because each candidate belongs to one.
CANDIDATES = ReferenceTable(
    MappingDestinationCandidate, ('mapping', 'target_vocabulary_id', 'target_concept_code'),
)
# After the code mappings too: each variant belongs to one.
AXIS_VARIANTS = ReferenceTable(SourceCodeAxisVariant, ('mapping', 'axis_key'))


@cache
def _related_keys() -> dict[type[Model], tuple[str, ...]]:
    """Natural key of every model a copied row may point at."""
    keys = {t.model: t.key for t in copied_tables() if len(t.key) == 1}
    # Organization slugs are stable across instances; organization PKs are not.
    # Relation traversal keeps candidate links unambiguous when hospitals reuse
    # the same Epic or Cerner source code.
    keys[SourceCodeConceptMapping] = (
        'organization__slug', 'source_vocabulary_id', 'source_code',
    )
    return keys


def read_reference(
    using: str, stream: bool = False, tables: Sequence[str] | None = None,
) -> ReferencePayload:
    """Read every copied reference table from using. Nothing is written there.

    With stream the large tables are generators, so the source connection must
    stay open until apply_reference has consumed them. ``tables`` narrows the
    set to the named tables and their foreign-key closure (see
    ``selected_tables``); field/code-mapping curation and their candidates
    travel only with the unfiltered call.
    """
    chosen = selected_tables(tables)

    def rows(table: ReferenceTable) -> Iterable[ReferenceRow]:
        read = _read_table(table, using)
        return read if stream else list(read)

    return {
        'local_concepts': _read_local_concepts(using),
        'tables': {t.label: rows(t) for t in chosen},
        'curation': read_payload(using, tables=CURATION_TABLES, stream=stream) if tables is None else {},
        'candidates': [] if tables is not None else rows(CANDIDATES),
        'axis_variants': [] if tables is not None else rows(AXIS_VARIANTS),
    }


def apply_reference(
    payload: ReferencePayload, prune: bool = False, dry_run: bool = False,
    tables: Sequence[str] | None = None,
) -> TransferStats:
    """Write a read_reference payload into this database in one transaction.

    prune deletes curation rows the source lacks. It never deletes lookups or
    therapy reference rows, because patient data may point at them. ``tables``
    must name the same selection the payload was read with.
    """
    chosen = selected_tables(tables)
    missing = [t.label for t in chosen if t.label not in payload['tables']]
    if missing:
        if tables is None:
            raise ValueError(
                'The payload carries only part of the reference set, but the apply '
                f'is unfiltered (missing: {", ".join(missing)}). Apply it with the '
                'same tables it was read with.')
        raise ValueError(
            'The payload does not carry the selected table(s): '
            f'{", ".join(missing)}. Read it with the same tables.')
    if tables is not None and payload.get('curation'):
        raise ValueError(
            'The payload was read unfiltered; applying part of it would drop its '
            'field and code mappings. Read it with the same tables.')
    stats = TransferStats()
    try:
        with transaction.atomic():
            _apply_local_concepts(payload['local_concepts'], stats)
            for table in chosen:
                _apply_table(table, payload['tables'][table.label], stats)
            if tables is None:
                _merge(stats, apply_payload(payload['curation'], tables=CURATION_TABLES, prune=prune))
                _apply_table(CANDIDATES, payload['candidates'], stats)
                _apply_table(AXIS_VARIANTS, payload.get('axis_variants') or [], stats)
            if dry_run:
                raise _Rollback
    except _Rollback:
        pass
    return stats


def read_wearable_mappings(using: str) -> WearablePayload:
    """Read the Wearables tab's code mappings from using, and the concepts they name.

    The narrow counterpart of read_reference: only the source vocabularies in
    WEARABLE_SOURCE_VOCABULARIES. Besides the locally minted concepts it carries
    the release concepts (LOINC, SNOMED, UCUM) the mappings point at, for an
    instance that has not loaded a vocabulary release: without them every
    destination would be cleared on arrival.
    """
    vocabularies = sorted(WEARABLE_SOURCE_VOCABULARIES)
    mappings = SourceCodeConceptMapping.objects.using(using).filter(source_vocabulary_id__in=vocabularies)
    of_mapping = Q(mapping__source_vocabulary_id__in=vocabularies)
    candidates = list(_read_table(CANDIDATES, using, of_mapping))
    axis_variants = list(_read_table(AXIS_VARIANTS, using, of_mapping))

    concept_ids: set[int] = set()
    concept_columns = [f.attname for f in _foreign_keys(SourceCodeConceptMapping) if f.related_model is Concept]
    for row in mappings.values_list(*concept_columns):
        concept_ids.update(i for i in row if i)
    refs = {ref for rows in (candidates, axis_variants) for row in rows for ref in row['concepts'].values() if ref}
    concepts = list(Concept.objects.using(using).filter(concept_id__in=concept_ids).values())
    known = {(c['vocabulary_id'], c['concept_code']) for c in concepts}
    for vocabulary_id, code in refs - known:
        concepts.extend(Concept.objects.using(using).filter(
            vocabulary_id=vocabulary_id, concept_code=code).values())
    local = [c for c in concepts if c['source'] == SOURCE_HEALTHKEY]
    release = [c for c in concepts if c['source'] != SOURCE_HEALTHKEY]

    unit_ids = {
        (vocabulary_id, code): unit_id for vocabulary_id, code, unit_id in mappings.filter(
            organization__isnull=True,
        ).values_list('source_vocabulary_id', 'source_code', 'destination_unit_concept_id')
    }
    unit_refs = concept_refs(using, unit_ids.values())
    return {
        'local_concepts': _with_concept_parents(using, local),
        'release_concepts': _with_concept_parents(using, release),
        'code_mappings': list(iter_code_mappings(using, vocabularies)),
        'units': {key: unit_refs.get(unit_id) for key, unit_id in unit_ids.items()},
        'candidates': candidates,
        'axis_variants': axis_variants,
    }


def apply_wearable_mappings(payload: WearablePayload, dry_run: bool = False) -> TransferStats:
    """Write a read_wearable_mappings payload into this database in one transaction.

    Nothing outside the wearable source vocabularies is written, and nothing is
    deleted but an extra spelling of a code the payload carries.
    """
    stats = TransferStats()
    try:
        with transaction.atomic():
            _apply_local_concepts(payload['local_concepts'], stats)
            _apply_release_concepts(payload['release_concepts'], stats)
            _merge(stats, apply_payload(
                {'code_mappings': payload['code_mappings']}, tables=('code_mappings',),
            ))
            _apply_units(payload['units'], stats)
            _apply_table(CANDIDATES, payload['candidates'], stats)
            _apply_table(AXIS_VARIANTS, payload['axis_variants'], stats)
            if dry_run:
                raise _Rollback
    except _Rollback:
        pass
    return stats


def _apply_units(units: dict[tuple[str, str], ConceptRef | None], stats: TransferStats) -> None:
    """Set each global mapping's destination unit, which the curation payload does not carry."""
    here = local_concept_ids(ref for ref in units.values() if ref is not None)
    for (vocabulary_id, code), ref in units.items():
        unit_id = here.get(ref) if ref is not None else None
        if ref is not None and unit_id is None:
            stats.warn(f'{vocabulary_id}:{code}: unit {ref[0]}:{ref[1]} is not loaded on this instance.')
        SourceCodeConceptMapping.objects.filter(
            organization__isnull=True, source_vocabulary_id=vocabulary_id, source_code=code,
        ).exclude(destination_unit_concept_id=unit_id).update(
            destination_unit_concept_id=unit_id, updated_at=timezone.now(),
        )


def _foreign_keys(model: type[Model]) -> list[Field]:
    """Concrete many-to-one and one-to-one fields of model: every link a row carries."""
    return [f for f in model._meta.concrete_fields if f.many_to_one or f.one_to_one]


def _read_table(table: ReferenceTable, using: str, where: Q | None = None) -> Iterator[ReferenceRow]:
    """Yield rows with links replaced by natural keys and concept refs. where narrows them."""
    model = table.model
    related_keys = _related_keys()
    plain = [f for f in model._meta.concrete_fields if not f.is_relation and not f.primary_key]
    fks = _foreign_keys(model)
    m2m = list(model._meta.many_to_many)
    queryset = model.objects.using(using).order_by('pk').prefetch_related(*(f.name for f in m2m))
    if where is not None:
        queryset = queryset.filter(where)
    for chunk in chunked(queryset.iterator(chunk_size=CHUNK)):
        concepts = concept_refs(
            using, (getattr(o, f.attname) for o in chunk for f in fks if f.related_model is Concept),
        )
        keys = {
            f.name: _pk_to_key(f.related_model, using, {getattr(o, f.attname) for o in chunk})
            for f in fks if f.related_model in related_keys
        }
        for obj in chunk:
            yield {
                'values': {f.attname: getattr(obj, f.attname) for f in plain},
                'links': {name: by_pk.get(getattr(obj, f'{name}_id')) for name, by_pk in keys.items()},
                'concepts': {
                    f.name: concepts.get(getattr(obj, f.attname))
                    for f in fks if f.related_model is Concept
                },
                'm2m': {
                    f.name: sorted(tuple(getattr(r, k) for k in related_keys[f.related_model])
                                   for r in getattr(obj, f.name).all())
                    for f in m2m
                },
            }


def _pk_to_key(model: type[Model], using: str, pks: Iterable[Any]) -> dict[Any, Key]:
    """Natural key of each pk on the given database."""
    wanted = {pk for pk in pks if pk is not None}
    if not wanted:
        return {}
    fields = _related_keys()[model]
    return {
        pk: tuple(rest)
        for pk, *rest in model.objects.using(using).filter(pk__in=wanted).values_list('pk', *fields)
    }


def _key_to_pk(model: type[Model], keys: Iterable[Key | None]) -> dict[Key, Any]:
    """Pk here of each natural key that exists here."""
    wanted = {k for k in keys if k is not None}
    if not wanted:
        return {}
    fields = _related_keys()[model]
    lookup = Q()
    for i, name in enumerate(fields):
        values = {key[i] for key in wanted}
        present = values - {None}
        dimension = Q(**{f'{name}__in': present}) if present else Q(pk__in=[])
        if None in values:
            dimension |= Q(**{f'{name}__isnull': True})
        lookup &= dimension
    return {
        tuple(rest): pk
        for pk, *rest in model.objects.filter(lookup).values_list('pk', *fields)
        if tuple(rest) in wanted
    }


def _apply_table(table: ReferenceTable, rows: Iterable[ReferenceRow], stats: TransferStats) -> None:
    """Create or overwrite rows by natural key, a chunk at a time."""
    model, label = table.model, table.label
    fks = {f.name: f for f in _foreign_keys(model)}
    cleared = [f for f in fks.values() if f.related_model is not Concept and f.related_model not in _related_keys()]
    key_attnames = [model._meta.get_field(name).attname for name in table.key]
    copied = [f.attname for f in model._meta.concrete_fields if not f.primary_key]
    # The row changes *here* now, whatever the source's clock said: a reader
    # of this instance's updated_since delta must see it (#2451).
    stamped = [f.attname for f in model._meta.concrete_fields if getattr(f, 'auto_now', False)]

    now = timezone.now()
    for chunk in chunked(rows):
        link_pks = {
            name: _key_to_pk(fks[name].related_model, (row['links'][name] for row in chunk))
            for name in chunk[0]['links']
        }
        concept_ids = local_concept_ids(
            ref for row in chunk for ref in row['concepts'].values() if ref is not None
        )
        wanted: list[tuple[ReferenceRow, Columns]] = []
        for row in chunk:
            values = _resolve_row(row, fks, link_pks, concept_ids, label, stats)
            if values is None:
                stats._bump(stats.skipped, label)
                continue
            values.update({f.attname: None for f in cleared})
            values.update({attname: now for attname in stamped})
            wanted.append((row, values))

        existing = _existing_by_key(model, key_attnames, [v for _, v in wanted])
        creates, updates = [], []
        for row, values in wanted:
            obj = existing.get(tuple(values[a] for a in key_attnames))
            if obj is None:
                creates.append((row, model(**values)))
                continue
            for attname, value in values.items():
                setattr(obj, attname, value)
            updates.append((row, obj))
        model.objects.bulk_create([obj for _, obj in creates])
        if updates:
            model.objects.bulk_update([obj for _, obj in updates], copied)
        _apply_m2m(model, creates + updates, stats)
        stats._bump(stats.created, label, len(creates))
        stats._bump(stats.updated, label, len(updates))


def _resolve_row(
    row: ReferenceRow, fks: dict[str, Field], link_pks: dict[str, dict[Key, Any]],
    concept_ids: dict[ConceptRef, int], label: str, stats: TransferStats,
) -> Columns | None:
    """Target column values for a row, or None when a required link is missing here."""
    values = dict(row['values'])
    for name, key in row['links'].items():
        pk = link_pks[name].get(key) if key is not None else None
        if key is not None and pk is None:
            stats.warn(f'{label}: {fks[name].related_model._meta.object_name} {key} is not on this instance.')
            if not fks[name].null:
                return None
        values[fks[name].attname] = pk
    for name, ref in row['concepts'].items():
        concept_id = concept_ids.get(ref) if ref is not None else None
        if ref is not None and concept_id is None:
            stats.warn(f'{label}: concept {ref[0]}:{ref[1]} is not loaded on this instance.')
            if not fks[name].null:
                # The row is dropped, not written without its concept; the skip
                # counter already reports it.
                return None
            stats.cleared_concepts += 1
        values[fks[name].attname] = concept_id
        # A removed phrame-labs duplicate resolved to the standard concept: its text
        # twins say so too (hkl_duplicates.TWIN_COLUMNS), not 'phrame-labs' / 'hkl:psa'.
        alias = hkl_duplicates.alias_for(*ref) if ref is not None else None
        twin = hkl_duplicates.TWIN_COLUMNS.get((fks[name].model._meta.label, name))
        if alias and twin and concept_id is not None and Concept.objects.filter(
                pk=concept_id, vocabulary_id=alias[0]).exists():
            values[twin[0]] = alias[0]
            if twin[1]:
                values[twin[1]] = alias[1]
    return values


def _existing_by_key(
    model: type[Model], key_attnames: list[str], wanted: list[Columns],
) -> dict[Key, Model]:
    """Rows here that match the natural keys of wanted."""
    if not wanted:
        return {}
    lookup = {f'{a}__in': {v[a] for v in wanted} for a in key_attnames}
    return {tuple(getattr(obj, a) for a in key_attnames): obj for obj in model.objects.filter(**lookup)}


def _apply_m2m(model: type[Model], saved: list[tuple[ReferenceRow, Model]], stats: TransferStats) -> None:
    """Set many-to-many links of saved rows by the related natural keys."""
    for field in model._meta.many_to_many:
        related = field.related_model
        pks = _key_to_pk(related, (tuple(k) for row, _ in saved for k in row['m2m'][field.name]))
        for row, obj in saved:
            keys = [tuple(k) for k in row['m2m'][field.name]]
            for key in (k for k in keys if k not in pks):
                stats.warn(f'{model._meta.object_name}: {related._meta.object_name} {key} is not on this instance.')
            getattr(obj, field.name).set([pks[k] for k in keys if k in pks])


def _read_local_concepts(using: str) -> LocalConcepts:
    """Concepts no release has, with the vocabulary, domain and class rows they need."""
    concepts = list(Concept.objects.using(using).filter(source=SOURCE_HEALTHKEY).values())
    return _with_concept_parents(using, concepts)


def _with_concept_parents(using: str, concepts: list[Columns]) -> LocalConcepts:
    """Concept rows with the vocabulary, domain and class rows they need."""
    return {
        'vocabularies': list(Vocabulary.objects.using(using).filter(
            vocabulary_id__in={c['vocabulary_id'] for c in concepts}).values()),
        'domains': list(Domain.objects.using(using).filter(
            domain_id__in={c['domain_id'] for c in concepts}).values()),
        'classes': list(ConceptClass.objects.using(using).filter(
            concept_class_id__in={c['concept_class_id'] for c in concepts}).values()),
        'concepts': concepts,
    }


def _apply_concept_parents(data: LocalConcepts) -> None:
    """Add the vocabulary, domain and class rows that are missing here."""
    # Only missing rows: the release loader owns the ones already here.
    for model, part in ((Vocabulary, 'vocabularies'), (Domain, 'domains'), (ConceptClass, 'classes')):
        pk = model._meta.pk.attname
        present = set(model.objects.filter(pk__in=[r[pk] for r in data[part]]).values_list('pk', flat=True))
        model.objects.bulk_create([model(**r) for r in data[part] if r[pk] not in present])


def _apply_release_concepts(data: LocalConcepts, stats: TransferStats) -> None:
    """Add release concepts that are missing here, under the release's own ids.

    Athena ids agree across instances, so the id is kept: a later vocabulary
    load then finds the row it would have written. A concept already here by
    code is the release loader's and is left as it is. One whose id is taken
    here by another concept is not copied, and reported.
    """
    _apply_concept_parents(data)
    rows = data['concepts']
    here = local_concept_ids((r['vocabulary_id'], r['concept_code']) for r in rows)
    missing = [r for r in rows if (r['vocabulary_id'], r['concept_code']) not in here]
    taken = set(Concept.objects.filter(
        concept_id__in=[r['concept_id'] for r in missing]).values_list('concept_id', flat=True))
    for row in missing:
        if row['concept_id'] in taken:
            stats.warn(f"concept {row['vocabulary_id']}:{row['concept_code']} was not copied: "
                       f"its id {row['concept_id']} is another concept here.")
            stats._bump(stats.skipped, 'Concept (release)')
    Concept.objects.bulk_create([Concept(**r) for r in missing if r['concept_id'] not in taken])
    stats._bump(stats.created, 'Concept (release)', len([r for r in missing if r['concept_id'] not in taken]))


def _apply_local_concepts(data: LocalConcepts, stats: TransferStats) -> None:
    """Add missing HealthKey concepts under this instance's own ids, update the rest."""
    _apply_concept_parents(data)

    # Never re-create an auto-created phrame-labs concept (hkl_duplicates, #2922): a
    # curator mints a local concept through the mint endpoint. A reference to a
    # removed duplicate of a standard test resolves to that test (local_concept_ids).
    rows = [r for r in data['concepts']
            if not hkl_duplicates.is_removed_hkl_concept(r['vocabulary_id'], r['concept_code'])]
    if len(rows) < len(data['concepts']):
        stats.warn(f'{len(data["concepts"]) - len(rows)} auto-created phrame-labs (hkl:) concept(s) were '
                   'not copied; a curator mints a local concept, and a duplicate of a standard '
                   'test resolves to that test.')
    refs = [(r['vocabulary_id'], r['concept_code']) for r in rows]
    existing = local_concept_ids(refs)
    missing = [r for r, ref in zip(rows, refs) if ref not in existing]
    Concept.objects.bulk_create([
        Concept(**{**row, 'concept_id': concept_id})
        for row, concept_id in zip(missing, next_pk_batch(Concept, 'concept_id', len(missing)))
    ])
    for row, ref in zip(rows, refs):
        if ref in existing:
            Concept.objects.filter(concept_id=existing[ref]).update(
                **{k: v for k, v in row.items() if k != 'concept_id'},
            )
    stats._bump(stats.created, 'Concept (HealthKey)', len(missing))
    stats._bump(stats.updated, 'Concept (HealthKey)', len(rows) - len(missing))


def _merge(into: TransferStats, other: TransferStats) -> None:
    """Add other's counts and warnings to into."""
    for bucket in ('created', 'updated', 'deleted', 'skipped'):
        for table, n in getattr(other, bucket).items():
            into._bump(getattr(into, bucket), table, n)
    for message in other.warnings:
        into.warn(message)
    into.suppressed_warnings += other.suppressed_warnings
    into.cleared_concepts += other.cleared_concepts
