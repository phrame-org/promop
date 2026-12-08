"""Overall refractory status, aligned with CancerBot (cancerbot-org/cancerbot#5650).

The clinical owner confirmed on 2026-12-08: MRD, a received line without an
outcome, or no outcome at all leaves the status Unknown; an explicit "no prior
therapy" is Not Refractory.

The invariants iterate over every input combination inside a few tests (not as
parametrized items, which would add thousands of CI items).
"""
import itertools

import pytest

from omop_core.services.refractory_status import (
    LEVELS,
    NO_RESPONSE_OUTCOMES,
    REFRACTORY_OUTCOMES,
    UNKNOWN,
    refractory_status_from_lines,
)
from omop_core.services.treatment_catalog import OUTCOMES as CATALOG
from tests.factories import OrganizationFactory, PatientRecordFactory, PersonFactory

# Every code, plus the stored value of the outcomes the rule names: the full
# spelling cross-product would be ~2M inputs per test. Spellings themselves are
# covered by test_catalog_spellings_are_all_recognised.
OUTCOME_VALUES = [None, '', *(code for code, _, _ in CATALOG),
                  *(value for code, value, _ in CATALOG if code in {'SD', 'PD', 'MRD', 'CR'})]
THERAPIES = [None, 'VRd']
COUNTS = [None, 0, 1, 2, 3, 5]
SLOT = list(itertools.product(THERAPIES, OUTCOME_VALUES))


def _blank(value):
    return value in (None, '')


def _all_inputs():
    for count in COUNTS:
        for slots in itertools.product(SLOT, repeat=3):
            yield count, slots


def _received(count, slots):
    covered = min(count or 0, 3)
    evidenced = [i < covered or not _blank(t) or not _blank(o) for i, (t, o) in enumerate(slots)]
    return [any(evidenced[i:]) for i in range(3)]


def test_catalog_spellings_are_all_recognised():
    # The refractory and MRD sets must cover every catalog spelling of SD, PD
    # and MRD, or a stored value/label would silently count as a response.
    by_code = {code: {code, value, label} for code, value, label in CATALOG}
    assert by_code['SD'] | by_code['PD'] <= REFRACTORY_OUTCOMES
    assert by_code['MRD'] <= NO_RESPONSE_OUTCOMES


def test_explicit_no_prior_therapy_is_not_refractory():
    failures = [
        (count, slots) for count, slots in _all_inputs()
        if count == 0 and refractory_status_from_lines(count, slots) != 'Not Refractory'
    ]
    assert failures == []


def test_unknown_exactly_when_a_received_line_lacks_a_conventional_outcome():
    failures = []
    for count, slots in _all_inputs():
        if count == 0:
            continue
        received = _received(count, slots)
        outcomes = [o for r, (_, o) in zip(received, slots) if r]
        unknown = (
            not any(received)
            or any(_blank(o) for o in outcomes)
            or any(o in NO_RESPONSE_OUTCOMES for o in outcomes)
        )
        status = refractory_status_from_lines(count, slots)
        if unknown != (status == UNKNOWN) or (not unknown and status not in LEVELS):
            failures.append((count, slots, status))
    assert failures == []


def test_known_status_counts_sd_and_pd_lines():
    failures = []
    for count, slots in _all_inputs():
        status = refractory_status_from_lines(count, slots)
        if count == 0 or status == UNKNOWN:
            continue
        negatives = sum(1 for _, o in slots if o in REFRACTORY_OUTCOMES)
        if status != LEVELS[negatives]:
            failures.append((count, slots, status))
    assert failures == []


def test_a_gap_before_a_recorded_outcome_makes_the_status_unknown():
    # Stated without the rule's own notion of "received": an outcome on a later
    # slot means the earlier lines happened, so a blank outcome before it
    # leaves their response unknown.
    failures = []
    for count, slots in _all_inputs():
        if count == 0:
            continue
        outcomes = [o for _, o in slots]
        last = max((i for i, o in enumerate(outcomes) if not _blank(o)), default=-1)
        if any(_blank(o) for o in outcomes[:last]) and refractory_status_from_lines(count, slots) != UNKNOWN:
            failures.append((count, slots))
    assert failures == []


def test_adding_a_line_without_an_outcome_never_keeps_a_known_status():
    failures = []
    for count, slots in _all_inputs():
        if count == 0 or refractory_status_from_lines(count, slots) == UNKNOWN:
            continue
        for slot in range(3):
            therapy, outcome = slots[slot]
            if not _blank(therapy) or not _blank(outcome):
                continue
            more = tuple(('Added', None) if i == slot else pair for i, pair in enumerate(slots))
            if refractory_status_from_lines(count, more) != UNKNOWN:
                failures.append((count, slots, slot))
    assert failures == []


@pytest.mark.parametrize('count, slots, expected', [
    # The "Proposed" column the SME confirmed on 2026-12-08.
    (1, (('VRd', 'MRD'), (None, None), (None, None)), UNKNOWN),
    (2, (('VRd', 'Stable Disease'), ('KRd', 'Minimal Residual Disease Negativity'), (None, None)), UNKNOWN),
    (1, (('VRd', None), (None, None), (None, None)), UNKNOWN),
    (2, (('VRd', 'Complete Response'), ('KRd', None), (None, None)), UNKNOWN),
    (2, (('VRd', 'Progressive Disease'), ('KRd', None), (None, None)), UNKNOWN),
    # The count alone makes a line received.
    (2, (('VRd', 'Complete Response'), (None, None), (None, None)), UNKNOWN),
    # Explicit "no prior therapy" (was Unknown).
    (0, ((None, None), (None, None), (None, None)), 'Not Refractory'),
    # Nothing known.
    (None, ((None, None), (None, None), (None, None)), UNKNOWN),
    # Lines are sequential: an outcome on a later slot implies the earlier lines.
    (None, ((None, None), (None, 'PD'), (None, None)), UNKNOWN),
    (1, (('VRd', 'Complete Response'), (None, None), (None, 'PD')), UNKNOWN),
    # Every received line has an outcome: counted as before.
    (1, (('VRd', 'Complete Response'), (None, None), (None, None)), 'Not Refractory'),
    (2, (('VRd', 'Stable Disease (SD)'), ('KRd', 'PD'), (None, None)), 'Secondary Refractory'),
    (5, (('VRd', 'SD'), ('KRd', 'PD'), ('DRd', 'Progressive Disease')), 'Multi-Refractory'),
])
def test_examples(count, slots, expected):
    assert refractory_status_from_lines(count, slots) == expected


def test_three_slots_are_required():
    with pytest.raises(ValueError):
        refractory_status_from_lines(1, (('VRd', 'SD'),))


@pytest.mark.django_db
class TestPatientRecordSave:
    def _record(self, **fields):
        return PatientRecordFactory(person=PersonFactory(), organization=OrganizationFactory(), **fields)

    def test_a_second_line_without_an_outcome_is_unknown(self):
        record = self._record(first_line_therapy='VRd', first_line_outcome='Complete Response',
                              second_line_therapy='KRd')
        record.refresh_from_db()
        assert record.treatment_refractory_status == UNKNOWN

        record.second_line_outcome = 'Progressive Disease'
        record.save()
        record.refresh_from_db()
        assert record.treatment_refractory_status == 'Primary Refractory'

    def test_mrd_is_unknown(self):
        record = self._record(first_line_therapy='VRd',
                              first_line_outcome='Minimal Residual Disease Negativity')
        record.refresh_from_db()
        assert record.treatment_refractory_status == UNKNOWN

    def test_explicit_no_prior_therapy_is_not_refractory(self):
        record = self._record()
        record.therapy_lines_count = 0
        record.save()
        record.refresh_from_db()
        assert record.prior_therapy == 'None'
        assert record.treatment_refractory_status == 'Not Refractory'

    def test_an_override_still_wins(self):
        record = self._record(first_line_therapy='VRd', second_line_therapy='KRd',
                              therapy_overrides={'treatment_refractory_status': 'Secondary Refractory'})
        record.refresh_from_db()
        assert record.treatment_refractory_status == 'Secondary Refractory'
