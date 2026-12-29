"""Overall refractory status, aligned with CancerBot (cancerbot-org/cancerbot#5650).

The clinical owner confirmed on 2026-12-08: MRD, a received line without an
outcome, or no line at all leaves the status Unknown; an explicit "no prior
therapy" is Not Refractory.

Multi-Refractory is retired as an exclusive overall status (#6152): three or
more SD/PD lines clamp to Secondary Refractory, while legacy stored values stay
readable through explicit overrides.

The invariants iterate over every input combination inside a few tests (not as
parametrized items, which would add thousands of CI items).
"""
import itertools
from datetime import date

import pytest

from omop_core.services.mrd_status import LEGACY_MRD_OUTCOMES
from omop_core.services.refractory_status import (
    LEVELS,
    NO_RESPONSE_OUTCOMES,
    REFRACTORY_OUTCOMES,
    UNKNOWN,
    refractory_status_from_lines,
)
from omop_core.services.treatment_catalog import OUTCOMES as CATALOG
from omop_core.services.episode_service import retract_therapy_line, upsert_therapy_line_episode
from omop_core.services.patient_record_service import refresh_patient_record
from omop_oncology.models import Episode, TherapyLineAssertion
from tests.factories import ObservationFactory, OrganizationFactory, PatientRecordFactory, PersonFactory
from tests.test_episode_service import _seed_episode_writer_concepts

# Every code, plus the stored value of the outcomes the rule names: the full
# spelling cross-product would be ~2M inputs per test. Spellings themselves are
# covered by test_catalog_spellings_are_all_recognised.
OUTCOME_VALUES = [None, '', *(code for code, _, _ in CATALOG),
                  *(value for code, value, _ in CATALOG if code in {'SD', 'PD', 'CR'}),
                  *sorted(LEGACY_MRD_OUTCOMES)]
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
    # SD and PD must be recognised in every catalog spelling, and the retired
    # MRD outcome spellings must remain non-response markers. MRD is no longer
    # a catalog outcome.
    by_code = {code: {code, value, label} for code, value, label in CATALOG}
    assert 'MRD' not in by_code
    assert by_code['SD'] | by_code['PD'] <= REFRACTORY_OUTCOMES
    assert LEGACY_MRD_OUTCOMES <= NO_RESPONSE_OUTCOMES


def test_levels_drop_multi_refractory():
    assert LEVELS == ('Not Refractory', 'Primary Refractory', 'Secondary Refractory')
    assert 'Multi-Refractory' not in LEVELS


def test_minimal_response_is_a_conventional_non_refractory_response():
    # CancerBot #6150: MR is a response, not a refractory outcome and not an
    # ambiguous no-response marker like MRD.
    assert 'MR' not in REFRACTORY_OUTCOMES
    assert 'MR' not in NO_RESPONSE_OUTCOMES
    assert refractory_status_from_lines(
        1, (('VRd', 'MR'), (None, None), (None, None))) == 'Not Refractory'
    assert refractory_status_from_lines(
        2, (('VRd', 'SD'), ('KRd', 'MR'), (None, None))) == 'Primary Refractory'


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
        if status != LEVELS[min(negatives, len(LEVELS) - 1)]:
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


def _named(slots, indices):
    return tuple(('Named', o) if i in indices and _blank(t) else (t, o) for i, (t, o) in enumerate(slots))


def test_the_line_count_is_the_same_as_naming_the_lines():
    # Stated without `_received`: a count of k says the first k slots were
    # received, exactly as a therapy named in each of them would.
    failures = []
    for count, slots in _all_inputs():
        if not count:
            continue
        named = _named(slots, range(min(count, 3)))
        if refractory_status_from_lines(count, slots) != refractory_status_from_lines(None, named):
            failures.append((count, slots))
    assert failures == []


def test_a_recorded_later_line_is_the_same_as_naming_the_earlier_ones():
    # Stated without `_received`: lines are sequential, so naming a line before
    # one that records anything adds nothing.
    failures = []
    for count, slots in _all_inputs():
        if count == 0:
            continue
        recorded = [not _blank(t) or not _blank(o) for t, o in slots]
        last = max((i for i, flag in enumerate(recorded) if flag), default=-1)
        named = _named(slots, range(last))
        if refractory_status_from_lines(count, slots) != refractory_status_from_lines(count, named):
            failures.append((count, slots))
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
    # Multi-Refractory is retired (#6152): 3+ refractory lines clamp to Secondary.
    (3, (('VRd', 'SD'), ('KRd', 'PD'), ('DRd', 'Progressive Disease')), 'Secondary Refractory'),
    (5, (('VRd', 'SD'), ('KRd', 'PD'), ('DRd', 'Progressive Disease')), 'Secondary Refractory'),
    # A whitespace-only value is blank: not an outcome, and not a line.
    (None, (('VRd', '  '), (None, None), (None, None)), UNKNOWN),
    (None, (('VRd', 'PD'), (' ', '\t'), (None, None)), 'Primary Refractory'),
    # An explicit zero wins over anything in the slots, as in CancerBot.
    (0, (('VRd', 'PD'), (None, None), (None, None)), 'Not Refractory'),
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

    def test_three_refractory_lines_derive_secondary(self):
        record = self._record(first_line_therapy='VRd', first_line_outcome='SD',
                              second_line_therapy='KRd', second_line_outcome='PD',
                              later_therapy='DRd', later_outcome='PD')
        record.refresh_from_db()
        assert record.treatment_refractory_status == 'Secondary Refractory'

    def test_a_legacy_multi_refractory_override_is_kept(self):
        record = self._record(first_line_therapy='VRd', first_line_outcome='SD',
                              second_line_therapy='KRd', second_line_outcome='PD',
                              later_therapy='DRd', later_outcome='PD',
                              therapy_overrides={'treatment_refractory_status': 'Multi-Refractory'})
        record.refresh_from_db()
        assert record.treatment_refractory_status == 'Multi-Refractory'
        assert record.therapy_overrides['treatment_refractory_status'] == 'Multi-Refractory'


@pytest.mark.django_db
class TestRefreshFromLines:
    """Through `refresh_patient_record`: an outcome counts only for a line that counts.

    A retracted line, or a dangling Episode header (#1924), keeps its
    `LOT-N-outcome` / `LOT-N-progression` rows; they must not make the line
    received.
    """

    START = date(2025, 1, 15)

    @pytest.fixture
    def person(self):
        _seed_episode_writer_concepts()
        return PatientRecordFactory().person

    def _line(self, person, n, **kwargs):
        return upsert_therapy_line_episode(
            person, line_number=n, start_date=self.START.replace(year=2024 + n),
            source_value=f'line {n}', **kwargs,
        )

    def test_a_retracted_only_line_with_pd_is_unknown(self, person):
        line = self._line(person, 1, outcome='Progressive Disease', progression_date=date(2025, 6, 1))
        assert refresh_patient_record(person).treatment_refractory_status == 'Primary Refractory'

        retract_therapy_line(person, line.episode)
        record = refresh_patient_record(person)
        assert not record.therapy_lines_count
        assert record.first_line_outcome is None
        assert record.first_line_progression_date is None
        assert record.treatment_refractory_status == UNKNOWN

    def test_a_retracted_second_line_does_not_count_its_outcome(self, person):
        self._line(person, 1, outcome='Complete Response')
        second = self._line(person, 2, outcome='Progressive Disease')
        assert refresh_patient_record(person).treatment_refractory_status == 'Primary Refractory'

        retract_therapy_line(person, second.episode)
        record = refresh_patient_record(person)
        assert record.therapy_lines_count == 1
        assert record.second_line_outcome is None
        assert record.treatment_refractory_status == 'Not Refractory'

    def test_a_dangling_header_does_not_count_its_outcome(self, person):
        self._line(person, 1, outcome='Complete Response')
        second = self._line(person, 2, outcome='Progressive Disease')
        # No assertion and no events: the header #1924 chose not to count.
        TherapyLineAssertion.objects.filter(episode=second.episode).delete()
        record = refresh_patient_record(person)
        assert record.therapy_lines_count == 1
        assert record.second_line_outcome is None
        assert record.treatment_refractory_status == 'Not Refractory'

    def test_a_retracted_third_line_does_not_supply_the_later_outcome(self, person):
        # The later slot reads the lowest line >= 3; a retracted line 3 must
        # not stand in for line 4. The old formula counted it, because line 4
        # filled the later slot's therapy: this one moves down a level.
        self._line(person, 1, outcome='Complete Response')
        self._line(person, 2, outcome='Complete Response')
        third = self._line(person, 3, outcome='Progressive Disease')
        self._line(person, 4, outcome='Complete Response')
        assert refresh_patient_record(person).treatment_refractory_status == 'Primary Refractory'

        retract_therapy_line(person, third.episode)
        record = refresh_patient_record(person)
        assert record.therapy_lines_count == 3
        assert record.later_outcome == 'Complete Response'
        assert record.treatment_refractory_status == 'Not Refractory'

    def test_a_retracted_episode_sharing_a_counted_line_number_does_not_count(self, person):
        line = self._line(person, 1, outcome='Complete Response')
        twin = Episode.objects.get(pk=line.episode.pk)
        twin.episode_id = Episode.objects.order_by('-episode_id').first().episode_id + 1000
        twin.save(force_insert=True)
        TherapyLineAssertion.objects.create(episode=twin, state=TherapyLineAssertion.RETRACTED)
        ObservationFactory(person=person, value_as_string='Progressive Disease',
                           observation_source_value='LOT-1-outcome', observation_date=date(2026, 1, 1),
                           observation_event_id=twin.episode_id)
        record = refresh_patient_record(person)
        assert record.therapy_lines_count == 1
        assert record.first_line_outcome == 'Complete Response'
        assert record.treatment_refractory_status == 'Not Refractory'

    def test_a_retracted_first_line_before_a_counted_one_is_unknown(self, person):
        # Slots are keyed by line number: line 2 still says a line 1 was
        # received, and with its outcome withdrawn, that line's response is
        # unknown. (dev read Not Refractory from line 2 alone.)
        first = self._line(person, 1, outcome='Complete Response')
        self._line(person, 2, outcome='Partial Response')
        retract_therapy_line(person, first.episode)
        record = refresh_patient_record(person)
        assert record.therapy_lines_count == 1
        assert record.first_line_outcome is None
        assert record.treatment_refractory_status == UNKNOWN

    def _unlinked_outcome(self, person, n, value):
        ObservationFactory(person=person, value_as_string=value, observation_source_value=f'LOT-{n}-outcome',
                           observation_date=date(2026, 1, 1), observation_event_id=None)

    def test_an_unlinked_outcome_of_a_retracted_line_is_not_read(self, person):
        self._line(person, 1, outcome='Complete Response')
        second = self._line(person, 2)
        retract_therapy_line(person, second.episode)
        self._unlinked_outcome(person, 2, 'Progressive Disease')
        ObservationFactory(person=person, value_as_string='Progressive Disease',
                           observation_source_value='LOT-2-progression', observation_date=date(2026, 1, 1),
                           observation_event_id=None)
        record = refresh_patient_record(person)
        assert record.second_line_outcome is None
        assert record.second_line_progression_date is None
        assert record.treatment_refractory_status == 'Not Refractory'

    def test_an_unlinked_outcome_of_a_line_without_an_episode_is_read(self, person):
        self._line(person, 1, outcome='Complete Response')
        self._unlinked_outcome(person, 2, 'Progressive Disease')
        record = refresh_patient_record(person)
        assert record.second_line_outcome == 'Progressive Disease'
        assert record.treatment_refractory_status == 'Primary Refractory'

    def test_three_refractory_lines_refresh_to_secondary_and_replace_a_legacy_display(self, person):
        self._line(person, 1, outcome='Stable Disease')
        self._line(person, 2, outcome='Progressive Disease')
        self._line(person, 3, outcome='Progressive Disease')
        record = refresh_patient_record(person)
        assert record.treatment_refractory_status == 'Secondary Refractory'

        # A legacy derived display value (no explicit override) moves on refresh
        # to the current formula's Secondary level.
        from omop_core.models import PatientRecord
        PatientRecord.objects.filter(pk=record.pk).update(
            treatment_refractory_status='Multi-Refractory',
        )
        refreshed = refresh_patient_record(person)
        assert refreshed.treatment_refractory_status == 'Secondary Refractory'
        assert 'treatment_refractory_status' not in (refreshed.therapy_overrides or {})
