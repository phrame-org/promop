"""Which values of a record the patient contributed (#3009).

A value the patient typed, or one they changed away from what came from the
source codes through a field's concepts, is marked with a small "P" beside it.
Nothing new is stored: ``RecordRevision`` already keeps who changed each field
and when, and the record read answers from it. A field is the patient's when

* its latest revision was written by the patient's own linked account
  (``PatientUser``), not by a professional or a system pass, and was a plain
  edit rather than a professional confirming a proposal, and
* the record still holds that value. A later source-derived value, or one a
  clinician typed, no longer matches and the mark goes (a clinician's edit
  also has a newer revision). A cleared field has no value to mark.

Two queries, and only on a record read.
"""
from __future__ import annotations

from omop_core.models import PatientRecord, RecordRevision

CUSTOM_PREFIX = 'custom_fields.'


def _same(stored: str | None, current) -> bool:
    if stored is None or current is None:
        return False
    text = str(current)
    if stored == text:
        return True
    try:
        return float(stored) == float(text)
    except (TypeError, ValueError):
        return False


def _current(record: PatientRecord, field: str):
    if field.startswith(CUSTOM_PREFIX):
        return (record.custom_fields or {}).get(field[len(CUSTOM_PREFIX):])
    fk_id = f'{field}_id'
    if hasattr(record, fk_id):
        return getattr(record, fk_id)
    return getattr(record, field, None)


def patient_contributed_fields(record: PatientRecord) -> list[str]:
    """Sorted names of the fields the patient's own entry is the record's value for."""
    from patient_portal.models import PatientUser

    identity_id = PatientUser.objects.filter(person_id=record.person_id).values_list(
        'identity_id', flat=True).first()
    if identity_id is None:
        return []
    latest = (RecordRevision.objects.filter(patient_record=record)
              .exclude(changed_by='system')
              .order_by('field', '-changed_at', '-pk').distinct('field')
              .values_list('field', 'changed_by', 'source', 'new_value'))
    mine = str(identity_id)
    return sorted(
        field for field, changed_by, source, new_value in latest
        if changed_by == mine and not source and _same(new_value, _current(record, field))
    )
