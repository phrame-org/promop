"""Gender, race and ethnicity are correctable, and write a coded answer.

`Person.gender_concept` / `race_concept` / `ethnicity_concept` are standard OMOP
FKs, and derivation reads the concept **before** falling back to `*_source_value`.
Two consequences drive every test here:

  - a correction must write both, or the stale concept keeps winning and the edit
    silently appears not to have taken;
  - when the new value is not a curated answer the concept must be **cleared**,
    not left pointing at the value that was just corrected.

The pickers are curated. OMOP's `Race` holds 1,409 concepts and `Ethnicity` 150
nationality-style entries (`Afghan`, `Albanian`), which is not the question a
clinical form asks. Whatever is sent is still preserved verbatim in the source
value, so curation narrows the coded answer without discarding what was recorded.
"""
from datetime import date, timedelta

import pytest
from rest_framework.test import APIClient

from omop_core.models import Concept, ConceptAncestor, PatientRecord, Person
from omop_core.services.demographics import (
    ETHNICITY_CHOICES, GENDER_CHOICES, RACE_CHOICES, resolve_concept,
    resolve_concept_code,
)
from omop_core.services.patient_record_service import refresh_patient_record
from tests.factories import (
    ConceptFactory, OrganizationFactory, PatientRecordFactory, PersonFactory,
    VocabularyFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def demographic_vocabularies():
    """The three vocabularies, curated members only — enough to resolve against."""
    for vocab, pairs in (
        ('Gender', GENDER_CHOICES),
        ('Race', RACE_CHOICES),
        ('Ethnicity', ETHNICITY_CHOICES),
    ):
        VocabularyFactory(vocabulary_id=vocab, vocabulary_name=vocab)
        for code, display in pairs:
            if code is None:
                # `Concept.concept_code` is non-nullable, and an uncoded answer
                # is exactly the case with no row to seed.
                continue
            ConceptFactory(
                vocabulary_id=vocab, concept_code=code, concept_name=display,
                standard_concept='S',
            )


@pytest.fixture
def staff_client():
    from patient_portal.models import Identity

    user = Identity.objects.create_user(email='demo-staff@test.com', password='x')
    user.is_staff = True
    user.save(update_fields=['is_staff'])
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.fixture
def person():
    p = PersonFactory()
    PatientRecordFactory(person=p, organization=OrganizationFactory())
    return p


def _patch(client, person, payload):
    return client.patch(
        f'/api/patient-info/{person.person_id}/', payload, format='json'
    )


class TestResolver:
    @pytest.mark.parametrize('value,expected', [
        ('White', '5'), ('white', '5'), ('caucasian', '5'), ('5', '5'),
        ('Black or African American', '3'), ('african american', '3'),
        ('Asian', '2'), ('American Indian or Alaska Native', '1'),
        ('Middle Eastern or North African', '5.02'),
        ('middle eastern or north african', '5.02'), ('MENA', '5.02'),
        ('Middle Eastern', '5.02'), ('North African', '5.02'), ('5.02', '5.02'),
    ])
    def test_race_spellings_resolve(self, value, expected):
        assert resolve_concept_code('race', value) == expected

    def test_mena_is_coded_and_the_other_race_codes_are_unchanged(self):
        """#2718: MENA is its own standard concept, not White's code 5."""
        assert RACE_CHOICES == (
            ('1', 'American Indian or Alaska Native'),
            ('2', 'Asian'),
            ('3', 'Black or African American'),
            ('5.02', 'Middle Eastern or North African'),
            ('4', 'Native Hawaiian or Other Pacific Islander'),
            ('5', 'White'),
            (None, 'Other Race'),
            (None, 'Prefer not to answer'),
        )
        mena = resolve_concept('race', 'Middle Eastern or North African')
        white = resolve_concept('race', 'White')
        assert (mena.vocabulary_id, mena.concept_code) == ('Race', '5.02')
        assert mena.standard_concept == 'S'
        assert mena.concept_id != white.concept_id

    @pytest.mark.parametrize('value,expected', [
        ('Hispanic or Latino', 'Hispanic'), ('latino', 'Hispanic'),
        ('Not Hispanic or Latino', 'Not Hispanic'), ('non-hispanic', 'Not Hispanic'),
    ])
    def test_ethnicity_spellings_resolve(self, value, expected):
        assert resolve_concept_code('ethnicity', value) == expected

    @pytest.mark.parametrize('value,expected', [
        ('F', 'F'), ('female', 'F'), ('Male', 'M'), ('m', 'M'), ('unknown', 'U'),
    ])
    def test_gender_spellings_resolve(self, value, expected):
        assert resolve_concept_code('gender', value) == expected

    def test_an_uncurated_value_resolves_to_nothing(self):
        """Not an error — it means 'recorded, but not one of the coded options'."""
        assert resolve_concept_code('race', 'Anyvak') is None
        assert resolve_concept('race', 'Anyvak') is None

    @pytest.mark.parametrize('value', ['Other Race', 'other race', 'Prefer not to answer'])
    def test_an_uncoded_race_answer_is_offered_but_codes_nothing(self, value):
        """#2718: the picker offers answers no concept stands for, and they are
        recorded as text. 'Prefer not to answer' is an answer, not a blank."""
        assert resolve_concept_code('race', value) is None
        assert resolve_concept('race', value) is None

    def test_the_uncoded_answers_are_offered(self):
        assert 'Other Race' in [display for _code, display in RACE_CHOICES]
        assert 'Prefer not to answer' in [display for _code, display in RACE_CHOICES]

    def test_the_ethnicity_picker_offers_a_non_response_answer(self):
        assert resolve_concept_code('ethnicity', 'Prefer not to answer') is None
        assert 'Prefer not to answer' in [display for _code, display in ETHNICITY_CHOICES]

    def test_resolution_is_by_natural_key_not_a_hardcoded_id(self):
        """A concept_id belongs to a vocabulary release; the code is what endures."""
        concept = resolve_concept('race', 'White')
        assert concept.vocabulary_id == 'Race'
        assert concept.concept_code == '5'

    def test_missing_vocabulary_resolves_to_nothing_rather_than_raising(self):
        Concept.objects.filter(vocabulary_id='Race').delete()
        assert resolve_concept('race', 'White') is None


class TestWriting:
    def test_an_existing_date_of_birth_is_replaced_everywhere(self, staff_client, person):
        person.year_of_birth = 1970
        person.month_of_birth = 1
        person.day_of_birth = 2
        person.save(update_fields=['year_of_birth', 'month_of_birth', 'day_of_birth'])
        record = PatientRecord.objects.get(person=person)
        record.date_of_birth = date(1970, 1, 2)
        record.save(update_fields=['date_of_birth'])

        resp = _patch(staff_client, person, {'date_of_birth': '1985-03-15'})

        assert resp.status_code == 200
        person.refresh_from_db()
        record.refresh_from_db()
        assert record.date_of_birth == date(1985, 3, 15)
        assert record.patient_age == (
            date.today().year - 1985
            - ((date.today().month, date.today().day) < (3, 15))
        )
        assert (person.year_of_birth, person.month_of_birth, person.day_of_birth) == (
            1985, 3, 15,
        )
        assert person.birth_datetime.date() == date(1985, 3, 15)

    def test_date_of_birth_can_be_cleared_everywhere(self, staff_client, person):
        _patch(staff_client, person, {'date_of_birth': '1985-03-15'})

        resp = _patch(staff_client, person, {'date_of_birth': None})

        assert resp.status_code == 200
        person.refresh_from_db()
        record = PatientRecord.objects.get(person=person)
        assert record.date_of_birth is None
        assert record.patient_age is None
        assert person.year_of_birth is None
        assert person.month_of_birth is None
        assert person.day_of_birth is None
        assert person.birth_datetime is None

    def test_date_of_birth_cannot_be_in_the_future(self, staff_client, person):
        future = date.today() + timedelta(days=1)

        resp = _patch(staff_client, person, {'date_of_birth': future.isoformat()})

        assert resp.status_code == 400
        assert 'future' in str(resp.data['date_of_birth'][0]).lower()

    def test_date_of_birth_cannot_move_after_death_date(self, staff_client, person):
        record = PatientRecord.objects.get(person=person)
        record.date_of_birth = date(1970, 1, 1)
        record.death_date = date(2020, 1, 1)
        record.save(update_fields=['date_of_birth', 'death_date'])

        resp = _patch(staff_client, person, {'date_of_birth': '2021-01-01'})

        assert resp.status_code == 400
        assert 'precede date of birth' in str(resp.data['death_date'][0]).lower()

    def test_a_correction_writes_both_concept_and_source_value(self, staff_client, person):
        resp = _patch(staff_client, person, {'race': 'White'})

        assert resp.status_code == 200
        person.refresh_from_db()
        assert person.race_source_value == 'White'
        assert person.race_concept.concept_code == '5'

    def test_mena_is_written_as_its_own_coded_concept(self, staff_client, person):
        resp = _patch(staff_client, person, {'race': 'Middle Eastern or North African'})

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        assert person.race_source_value == 'Middle Eastern or North African'
        assert person.race_concept.concept_code == '5.02'
        assert person.race_concept_id != resolve_concept('race', 'White').concept_id

    def test_mena_is_not_rolled_up_to_white(self, staff_client, person):
        """#2718: OMOP models 5.02 as a child of White (5) in concept_ancestor.
        PROMOP resolves and reads race by its own concept/code, so the OMOP
        hierarchy must not group MENA under White in writes or derivation."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        mena = resolve_concept('race', 'Middle Eastern or North African')
        white = resolve_concept('race', 'White')
        ConceptAncestor.objects.create(
            ancestor_concept=white,
            descendant_concept=mena,
            min_levels_of_separation=1,
            max_levels_of_separation=1,
        )

        with CaptureQueriesContext(connection) as queries:
            resp = _patch(
                staff_client, person, {'race': 'Middle Eastern or North African'}
            )
            person.refresh_from_db()
            refresh_patient_record(person)

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        assert person.race_concept_id == mena.concept_id
        assert person.race_concept_id != white.concept_id
        assert PatientRecord.objects.get(person=person).race == (
            'Middle Eastern or North African'
        )
        assert not any(
            'concept_ancestor' in query['sql'] for query in queries.captured_queries
        )

    def test_an_existing_value_is_replaced_not_preserved(self, staff_client, person):
        """The whole point: unlike the fill-if-empty fields, a wrong value must be
        correctable."""
        _patch(staff_client, person, {'gender': 'Male'})

        _patch(staff_client, person, {'gender': 'Female'})

        person.refresh_from_db()
        assert person.gender_source_value == 'Female'
        assert person.gender_concept.concept_code == 'F'

    def test_an_uncurated_value_is_kept_as_text_and_clears_the_concept(self, staff_client, person):
        """Leaving the old concept would let derivation keep reporting the value
        that was just corrected."""
        _patch(staff_client, person, {'race': 'White'})

        _patch(staff_client, person, {'race': 'Anyvak'})

        person.refresh_from_db()
        assert person.race_source_value == 'Anyvak'
        assert person.race_concept_id is None

    @pytest.mark.parametrize('field,value', [
        ('race', 'Other Race'),
        ('race', 'Prefer not to answer'),
        ('ethnicity', 'Prefer not to answer'),
    ])
    def test_an_offered_uncoded_answer_is_recorded_as_text(
        self, staff_client, person, field, value,
    ):
        """The picker offers it, so it must save — and it must replace the
        coded answer it follows, or the stale concept keeps winning."""
        _patch(staff_client, person, {field: 'White' if field == 'race' else 'Hispanic or Latino'})

        resp = _patch(staff_client, person, {field: value})

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        assert getattr(person, f'{field}_source_value') == value
        assert getattr(person, f'{field}_concept_id') is None

    def test_the_shared_form_saves_an_uncoded_answer(self, staff_client, person):
        """The federated form PATCHes v1 with X-Patient-Form, not the legacy
        path; its profile projection can keep the record value on its own. The
        coded answer first proves the stale concept is cleared, which is the
        half a blank fixture would not test."""
        record = PatientRecord.objects.get(person=person)
        _patch(staff_client, person, {'race': 'White'})

        resp = staff_client.patch(
            f'/api/v1/patient-records/{person.person_id}/',
            {'race': 'Prefer not to answer'}, format='json',
            HTTP_X_PATIENT_FORM='1',
        )

        assert resp.status_code == 200, resp.data
        assert 'race' in resp.data['write']['applied']
        assert not resp.data['write']['rejected']
        person.refresh_from_db()
        assert person.race_source_value == 'Prefer not to answer'
        assert person.race_concept_id is None
        record.refresh_from_db()
        assert record.race == 'Prefer not to answer'

    def test_clearing_a_value_clears_both(self, staff_client, person):
        _patch(staff_client, person, {'ethnicity': 'Hispanic or Latino'})

        _patch(staff_client, person, {'ethnicity': None})

        person.refresh_from_db()
        assert person.ethnicity_source_value is None
        assert person.ethnicity_concept_id is None

    def test_a_field_not_sent_is_left_alone(self, staff_client, person):
        _patch(staff_client, person, {'race': 'Asian', 'gender': 'Female'})

        _patch(staff_client, person, {'race': 'White'})

        person.refresh_from_db()
        assert person.gender_source_value == 'Female'


class TestProjection:
    def test_the_correction_reaches_the_projection(self, staff_client, person):
        _patch(staff_client, person, {'gender': 'Female', 'race': 'Asian'})

        # refresh_patient_record derives from the instance it is given, so a stale
        # one would report pre-PATCH values. The API path loads Person fresh.
        person.refresh_from_db()
        refresh_patient_record(person)

        pr = PatientRecord.objects.get(person=person)
        assert pr.gender == 'F'
        assert pr.race == 'Asian'

    def test_correcting_a_wrong_gender_actually_changes_the_projection(
        self, staff_client, person
    ):
        """The failure this fixes: derivation reads the concept first, so a
        text-only write left the projection reporting the old value."""
        _patch(staff_client, person, {'gender': 'Male'})
        person.refresh_from_db()
        refresh_patient_record(person)
        assert PatientRecord.objects.get(person=person).gender == 'M'

        _patch(staff_client, person, {'gender': 'Female'})
        person.refresh_from_db()
        refresh_patient_record(person)

        assert PatientRecord.objects.get(person=person).gender == 'F'


class TestDerivation:
    """Read the answer from `Person` on a blank record: a refresh keeps a
    `PatientRecord.race` it does not clear, so a test over the API response
    alone can pass on a stale record value."""

    def test_an_uncoded_answer_is_read_back_from_person(self):
        person = PersonFactory(race_concept=None, race_source_value='Other Race')
        PatientRecordFactory(person=person)

        refresh_patient_record(person)

        assert PatientRecord.objects.get(person=person).race == 'Other Race'

    def test_the_signup_sentinel_is_not_an_answer(self):
        """New persons are seeded with 'unknown'; derivation must not turn that
        into a selected answer."""
        person = PersonFactory(race_concept=None, race_source_value='unknown')
        PatientRecordFactory(person=person)

        refresh_patient_record(person)

        assert PatientRecord.objects.get(person=person).race is None


class TestDescriptor:
    def test_the_three_fields_are_writable_with_curated_options(self):
        from omop_core.services.write_descriptor import build_writable_field_descriptor

        d = build_writable_field_descriptor()
        for field, count in (('gender', 3), ('race', 8), ('ethnicity', 3)):
            assert d[field]['kind'] == 'direct', field
            assert d[field]['writable'] is True, field
            assert d[field]['target'] == 'patient_record', field
            assert d[field]['projection_target'] == 'person', field
            assert len(d[field]['options']) == count, field
            assert 'fill_if_empty' not in d[field], field

    def test_race_other_detail_is_a_writable_profile_field(self):
        from omop_core.services.write_descriptor import build_writable_field_descriptor

        entry = build_writable_field_descriptor()['race_other_detail']
        assert entry['kind'] == 'direct'
        assert entry['writable'] is True
        assert entry['target'] == 'patient_record'
        assert entry['projection_target'] == 'person'
        assert entry['person_field'] == 'race_other_detail'
        assert entry['value_kind'] == 'string'

    def test_the_race_options_are_the_categories_in_order(self):
        from omop_core.services.write_descriptor import build_writable_field_descriptor

        options = build_writable_field_descriptor()['race']['options']
        assert [o['value'] for o in options] == [
            'American Indian or Alaska Native', 'Asian', 'Black or African American',
            'Middle Eastern or North African',
            'Native Hawaiian or Other Pacific Islander', 'White',
            'Other Race', 'Prefer not to answer',
        ]

    def test_an_uncoded_option_carries_no_code(self):
        """The TS option type says `code?: string`; a null would be a second
        shape for the same absence."""
        from omop_core.services.write_descriptor import build_writable_field_descriptor

        d = build_writable_field_descriptor()
        race = {o['value']: o for o in d['race']['options']}
        assert race['Other Race'] == {'value': 'Other Race'}
        assert race['Prefer not to answer'] == {'value': 'Prefer not to answer'}
        assert d['ethnicity']['options'][-1] == {'value': 'Prefer not to answer'}
        assert race['Middle Eastern or North African'] == {
            'value': 'Middle Eastern or North African', 'code': '5.02',
        }
        assert race['White'] == {'value': 'White', 'code': '5'}

    def test_the_options_are_curated_not_the_whole_vocabulary(self):
        """Race has 1,409 concepts and Ethnicity 150; a picker offers neither."""
        from omop_core.services.write_descriptor import build_writable_field_descriptor

        d = build_writable_field_descriptor()
        assert [o['value'] for o in d['ethnicity']['options']] == [
            'Hispanic or Latino', 'Not Hispanic or Latino', 'Prefer not to answer',
        ]

    def test_date_of_birth_is_replaceable(self):
        from omop_core.services.write_descriptor import build_writable_field_descriptor

        entry = build_writable_field_descriptor()['date_of_birth']
        assert entry['kind'] == 'direct'
        assert entry['writable'] is True
        assert entry['target'] == 'patient_record'
        assert entry['projection_target'] == 'person'
        assert 'fill_if_empty' not in entry


class TestRaceOtherDetail:
    def test_native_patch_stores_category_and_detail_separately(
        self, staff_client, person,
    ):
        resp = _patch(
            staff_client, person,
            {'race': 'Other Race', 'race_other_detail': '  Anyvak  '},
        )

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        record = PatientRecord.objects.get(person=person)
        assert person.race_source_value == 'Other Race'
        assert person.race_concept_id is None
        assert person.race_other_detail == 'Anyvak'
        assert record.race == 'Other Race'
        assert record.race_other_detail == 'Anyvak'

    def test_native_patch_accepts_detail_and_race_over_50_up_to_255(
        self, staff_client, person,
    ):
        detail = 'A' * 255
        resp = _patch(
            staff_client, person,
            {'race': 'Other Race', 'race_other_detail': detail},
        )

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        assert person.race_other_detail == detail
        assert PatientRecord.objects.get(person=person).race_other_detail == detail

    def test_native_patch_rejects_detail_over_255_atomically(
        self, staff_client, person,
    ):
        resp = _patch(
            staff_client, person,
            {'race': 'Other Race', 'race_other_detail': 'A' * 256},
        )

        assert resp.status_code == 400, resp.data
        assert 'race_other_detail' in resp.data
        person.refresh_from_db()
        assert person.race_source_value != 'Other Race'
        assert person.race_other_detail is None

    def test_native_patch_rejects_race_over_255_atomically(
        self, staff_client, person,
    ):
        resp = _patch(staff_client, person, {'race': 'A' * 256})

        assert resp.status_code == 400, resp.data
        assert 'race' in resp.data
        person.refresh_from_db()
        assert person.race_source_value != 'A' * 256

    def test_switching_away_from_other_race_clears_detail(
        self, staff_client, person,
    ):
        _patch(staff_client, person,
               {'race': 'Other Race', 'race_other_detail': 'Anyvak'})

        resp = _patch(staff_client, person, {'race': 'White'})

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        record = PatientRecord.objects.get(person=person)
        assert person.race_source_value == 'White'
        assert person.race_other_detail is None
        assert record.race_other_detail is None

    def test_echoed_detail_is_cleared_when_race_leaves_other(
        self, staff_client, person,
    ):
        _patch(staff_client, person,
               {'race': 'Other Race', 'race_other_detail': 'Anyvak'})

        resp = _patch(
            staff_client, person,
            {'race': 'Asian', 'race_other_detail': 'Anyvak'},
        )

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        assert person.race_other_detail is None

    def test_new_detail_beside_another_category_is_refused_atomically(
        self, staff_client, person,
    ):
        _patch(staff_client, person, {'race': 'White'})

        resp = _patch(
            staff_client, person,
            {'race': 'White', 'race_other_detail': 'New detail'},
        )

        assert resp.status_code == 400, resp.data
        assert 'race_other_detail' in resp.data
        person.refresh_from_db()
        record = PatientRecord.objects.get(person=person)
        assert person.race_other_detail is None
        assert record.race_other_detail is None

    def test_shared_form_saves_and_clears_detail(self, staff_client, person):
        resp = staff_client.patch(
            f'/api/v1/patient-records/{person.person_id}/',
            {'race': 'Other Race', 'race_other_detail': 'A' * 200},
            format='json', HTTP_X_PATIENT_FORM='1',
        )

        assert resp.status_code == 200, resp.data
        assert {'race', 'race_other_detail'} <= set(resp.data['write']['applied'])
        person.refresh_from_db()
        assert person.race_other_detail == 'A' * 200
        assert PatientRecord.objects.get(person=person).race_other_detail == 'A' * 200

        resp = staff_client.patch(
            f'/api/v1/patient-records/{person.person_id}/',
            {'race': 'White'},
            format='json', HTTP_X_PATIENT_FORM='1',
        )
        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        assert person.race_other_detail is None
        assert PatientRecord.objects.get(person=person).race_other_detail is None

    def test_shared_form_rejects_over_255_without_partial_write(
        self, staff_client, person,
    ):
        resp = staff_client.patch(
            f'/api/v1/patient-records/{person.person_id}/',
            {'race': 'Other Race', 'race_other_detail': 'A' * 256},
            format='json', HTTP_X_PATIENT_FORM='1',
        )

        assert resp.status_code == 400, resp.data
        person.refresh_from_db()
        record = PatientRecord.objects.get(person=person)
        assert person.race_source_value != 'Other Race'
        assert person.race_other_detail is None
        assert record.race_other_detail is None

    def test_shared_form_rejects_structured_detail(self, staff_client, person):
        resp = staff_client.patch(
            f'/api/v1/patient-records/{person.person_id}/',
            {'race': 'Other Race', 'race_other_detail': ['Anyvak']},
            format='json', HTTP_X_PATIENT_FORM='1',
        )

        assert resp.status_code == 400, resp.data
        person.refresh_from_db()
        assert person.race_other_detail is None

    def test_shared_form_refuses_race_change_when_detail_not_allowed(
        self, staff_client, person,
    ):
        from django.core.exceptions import ValidationError as DjangoValidationError
        from omop_core.services.patient_form import apply_patient_form_patch

        _patch(staff_client, person,
               {'race': 'Other Race', 'race_other_detail': 'Anyvak'})
        person.refresh_from_db()
        with pytest.raises(DjangoValidationError, match='cannot be cleared'):
            apply_patient_form_patch(
                person, {'race': 'White'}, allowed_fields={'race'},
            )
        person.refresh_from_db()
        record = PatientRecord.objects.get(person=person)
        assert person.race_source_value == 'Other Race'
        assert person.race_other_detail == 'Anyvak'
        assert record.race == 'Other Race'
        assert record.race_other_detail == 'Anyvak'

    def test_shared_form_echo_does_not_rewrite_person_source(
        self, staff_client, person,
    ):
        person.race_concept = resolve_concept('race', 'White')
        person.race_source_value = 'Caucasian'
        person.save(update_fields=['race_concept', 'race_source_value'])
        record = PatientRecord.objects.get(person=person)
        record.race = 'White'
        record.save(update_fields=['race'])

        resp = staff_client.patch(
            f'/api/v1/patient-records/{person.person_id}/',
            {'race': 'White', 'race_other_detail': None, 'email': 'echo@test.com'},
            format='json', HTTP_X_PATIENT_FORM='1',
        )

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        assert person.race_source_value == 'Caucasian'
        assert person.race_concept.concept_name == 'White'

    def test_derivation_reads_detail_and_clears_it_for_other_categories(self):
        person = PersonFactory(
            race_concept=None, race_source_value='Other Race',
            race_other_detail='Anyvak',
        )
        record = PatientRecordFactory(person=person)

        refresh_patient_record(person)
        record.refresh_from_db()
        assert record.race == 'Other Race'
        assert record.race_other_detail == 'Anyvak'

        person.race_source_value = 'White'
        person.race_concept = resolve_concept('race', 'White')
        person.save(update_fields=['race_source_value', 'race_concept'])
        refresh_patient_record(person)
        record.refresh_from_db()
        assert record.race == 'White'
        assert record.race_other_detail is None

    def test_canonical_other_race_keeps_detail_on_lowercase_category(
        self, staff_client, person,
    ):
        _patch(
            staff_client, person,
            {'race': 'other race', 'race_other_detail': 'Anyvak'},
        )
        person.refresh_from_db()

        resp = _patch(staff_client, person, {'race': 'Other Race'})

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        record = PatientRecord.objects.get(person=person)
        assert person.race_other_detail == 'Anyvak'
        assert record.race_other_detail == 'Anyvak'

    def test_native_detail_projection_rejects_diverged_person_category(
        self, staff_client, person,
    ):
        person.race_source_value = 'White'
        person.race_concept = resolve_concept('race', 'White')
        person.save(update_fields=['race_source_value', 'race_concept'])
        record = PatientRecord.objects.get(person=person)
        record.race = 'Other Race'
        record.race_other_detail = None
        record.save(update_fields=['race', 'race_other_detail'])

        resp = _patch(staff_client, person, {'race_other_detail': 'Anyvak'})

        assert resp.status_code == 400, resp.data
        record.refresh_from_db()
        person.refresh_from_db()
        assert record.race_other_detail is None
        assert person.race_other_detail is None

    def test_native_explicit_race_pair_repairs_diverged_person(
        self, staff_client, person,
    ):
        person.race_source_value = 'White'
        person.race_concept = resolve_concept('race', 'White')
        person.save(update_fields=['race_source_value', 'race_concept'])
        record = PatientRecord.objects.get(person=person)
        record.race = 'Other Race'
        record.race_other_detail = None
        record.save(update_fields=['race', 'race_other_detail'])

        resp = _patch(
            staff_client, person,
            {'race': 'Other Race', 'race_other_detail': 'Anyvak'},
        )

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        record.refresh_from_db()
        assert person.race_source_value == 'Other Race'
        assert person.race_concept_id is None
        assert person.race_other_detail == 'Anyvak'
        assert record.race_other_detail == 'Anyvak'

    def test_native_explicit_race_without_detail_repairs_diverged_person(
        self, staff_client, person,
    ):
        person.race_source_value = 'White'
        person.race_concept = resolve_concept('race', 'White')
        person.save(update_fields=['race_source_value', 'race_concept'])
        record = PatientRecord.objects.get(person=person)
        record.race = 'Other Race'
        record.race_other_detail = None
        record.save(update_fields=['race', 'race_other_detail'])

        resp = _patch(staff_client, person, {'race': 'Other Race'})

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        assert person.race_source_value == 'Other Race'
        assert person.race_concept_id is None

    def test_lowercase_other_race_accepts_detail(self, staff_client, person):
        resp = _patch(
            staff_client, person,
            {'race': 'other race', 'race_other_detail': 'Anyvak'},
        )

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        record = PatientRecord.objects.get(person=person)
        assert person.race_other_detail == 'Anyvak'
        assert record.race_other_detail == 'Anyvak'

    def test_legacy_uncoded_race_over_50_is_preserved(self, staff_client, person):
        value = 'X' * 120
        resp = _patch(staff_client, person, {'race': value})

        assert resp.status_code == 200, resp.data
        person.refresh_from_db()
        assert person.race_source_value == value
        assert person.race_concept_id is None


class TestGetGenderConceptDelegation:
    """get_gender_concept resolves by natural key, with unchanged behaviour.

    It used to carry its own table of concept_ids — 8507, 8532, 8551, 8570. Those
    were correct, which is what makes the pattern dangerous: an id belongs to a
    vocabulary release, and the same assumption applied to 3000963 turned every
    unmapped lab into a haemoglobin result once Athena was loaded.

    Four callers depend on it (FHIR upload twice, bulk import twice), so the
    mapping had to be preserved exactly rather than improved.
    """

    # The table this replaced, verbatim.
    LEGACY_IDS = {
        'male': 8507, 'm': 8507,
        'female': 8532, 'f': 8532,
        'unknown': 8551, 'other': 8551, 'ambiguous': 8570,
    }

    @pytest.fixture(autouse=True)
    def full_gender_vocabulary(self):
        """All five OMOP Gender concepts, including the two non-standard ones."""
        for code, name, cid in (
            ('M', 'MALE', 8507), ('F', 'FEMALE', 8532), ('U', 'UNKNOWN', 8551),
            ('O', 'OTHER', 8521), ('A', 'AMBIGUOUS', 8570),
        ):
            Concept.objects.filter(vocabulary_id='Gender', concept_code=code).delete()
            ConceptFactory(
                concept_id=cid, vocabulary_id='Gender', concept_code=code,
                concept_name=name,
            )

    @pytest.mark.parametrize('value,concept_id', sorted(LEGACY_IDS.items()))
    def test_every_legacy_input_resolves_to_the_same_concept(self, value, concept_id):
        from omop_core.services.mappings import get_gender_concept

        assert get_gender_concept(value).concept_id == concept_id

    def test_other_still_means_unknown_not_the_other_concept(self):
        """OMOP has an OTHER concept (8521) whose display name 'other' would match.
        The legacy table sent 'other' to UNKNOWN, and repointing it would change the
        meaning of every FHIR import — a separate decision, not a refactor."""
        from omop_core.services.mappings import get_gender_concept

        assert get_gender_concept('other').concept_id == 8551

    def test_ambiguous_is_resolvable_but_not_offered_in_a_picker(self):
        """Ingest sees it; a clinician choosing from a list should not."""
        from omop_core.services.demographics import choices
        from omop_core.services.mappings import get_gender_concept

        assert get_gender_concept('ambiguous').concept_id == 8570
        assert 'A' not in [code for code, _display in choices('gender')]

    @pytest.mark.parametrize('value', ['', None, '   ', 'zzz'])
    def test_unresolvable_input_returns_none(self, value):
        from omop_core.services.mappings import get_gender_concept

        assert get_gender_concept(value) is None

    def test_no_concept_id_is_hardcoded_in_the_resolver(self):
        """The guard that keeps this from regressing to an id table.

        Checks numeric literals in the parsed source, so prose about 3000963 in a
        docstring does not count — only a number the code would actually use.
        """
        import ast
        from pathlib import Path

        tree = ast.parse(
            (Path(__file__).resolve().parents[1]
             / 'omop_core/services/demographics.py').read_text()
        )
        offenders = [
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, int)
            and not isinstance(node.value, bool)
            and node.value >= 1000
        ]
        assert not offenders, f'concept ids hardcoded in the resolver: {offenders}'
