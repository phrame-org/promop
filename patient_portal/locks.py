"""The row locks a patient's writers share, in one order (#3027).

A writer that needs both the ``PatientRecord`` row and the ``Person`` row takes
them through ``lock_patient_rows``: the record first, the person second. Taking
the person first forms AB-BA with the record PATCH (which holds the record while
its projection takes the person) and with derivation (which holds the record
while its writes take a key-share lock on the person).
"""
from __future__ import annotations

from omop_core.models import PatientRecord, Person


def lock_patient_rows(person):
    """Lock a patient's record, then the person, and return the locked person.

    The person is locked with ``NO KEY UPDATE``: it serialises every writer that
    takes both (they all go through here), and leaves a clinical insert's
    key-share lock on the row unblocked — a bulk write inserts first and derives
    after, so a stronger lock here would form the same AB-BA in the other
    direction.

    Returns ``None`` when the person was erased since the caller read it, so a
    writer that spent seconds at a device can answer that the record is gone
    instead of failing on a foreign key. The record row may be absent
    legitimately (a person without one) and is not reported.
    """
    PatientRecord.objects.select_for_update().filter(person=person).first()
    return Person.objects.select_for_update(no_key=True).filter(pk=person.pk).first()
