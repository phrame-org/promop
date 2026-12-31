"""Condition-code write path (#3216)."""
from datetime import date
from types import SimpleNamespace

import pytest
from django.db import connection
from rest_framework.test import APIClient

from omop_core.models import (
    Concept, ConditionOccurrence, ConditionProjection, FieldConceptMapping,
    PatientRecord, ProvenanceRecord, SourceCodeConceptMapping,
)
from omop_core.services.condition_codes import (
    project_condition_codes, resolve_condition_code,
)
from omop_core.services.mappings import (
    CONCEPT_EHR_TYPE, CONCEPT_PATIENT_REPORTED_TYPE,
)
from omop_core.services.omop_write_service import _sync_condition, sync_to_omop
from omop_core.services.patient_form import apply_patient_form_patch
from patient_portal.models import Identity, PatientUser
from tests.factories import (
    ConceptClassFactory, ConceptFactory, DomainFactory, OrganizationFactory,
    PatientRecordFactory, PersonFactory, VocabularyFactory,
)

pytestmark = pytest.mark.django_db


def _concept(concept_id, name, code, *, vocabulary_id='SNOMED', domain_id='Condition'):
    vocabulary = VocabularyFactory(vocabulary_id=vocabulary_id)
    domain = DomainFactory(domain_id=domain_id, domain_name=domain_id)
    concept_class = ConceptClassFactory()
    return ConceptFactory(
        concept_id=concept_id,
        concept_name=name,
        concept_code=code,
        vocabulary=vocabulary,
        domain=domain,
        concept_class=concept_class,
        standard_concept='S',
        invalid_reason=None,
    )


@pytest.fixture
def type_concept(db):
    return _concept(
        CONCEPT_EHR_TYPE, 'EHR', str(CONCEPT_EHR_TYPE),
        vocabulary_id='Type Concept', domain_id='Type Concept',
    )


def _pi(disease=None, icd10=None, snomed=None):
    return SimpleNamespace(
        disease=disease,
        condition_code_icd_10=icd10,
        condition_code_snomed_ct=snomed,
    )


def _approved_icd10(code, target):
    return SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='ICD10CM', source_code=code,
        source_code_description=target.concept_name,
        target_concept=target, domain_id='Condition',
        omop_table='condition', status='approved',
    )


def _approved_snomed(code, target):
    return SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='SNOMED', source_code=code,
        source_code_description=target.concept_name,
        target_concept=target, domain_id='Condition',
        omop_table='condition', status='approved',
    )


def test_same_concept_two_codes_one_row_second_code_stored_as_note(type_concept):
    diabetes = _concept(9100001, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()

    unresolved = _sync_condition(
        person, _pi(icd10='E11.9', snomed='44054006'), date(2024, 1, 2))

    assert unresolved == []
    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_source_value == 'E11.9'
    assert row.condition_start_date == date(2024, 1, 2)
    assert row.condition_role == 'secondary'
    codings = list(row.codings.order_by('pk'))
    assert [(c.source_vocabulary_id, c.source_code, c.is_primary) for c in codings] == [
        ('ICD10CM', 'E11.9', True),
        ('SNOMED', '44054006', False),
    ]


def test_two_cancers_are_two_main_rows(type_concept):
    breast = _concept(9100010, 'Breast cancer', '254837009')
    melanoma = _concept(9100011, 'Malignant melanoma', '372244006')
    _approved_icd10('C50.9', breast)
    person = PersonFactory()

    _sync_condition(
        person, _pi(icd10='C50.9', snomed='372244006'), date(2024, 2, 1))

    rows = list(ConditionOccurrence.objects.filter(person=person).order_by('pk'))
    assert {r.condition_concept_id for r in rows} == {
        breast.concept_id, melanoma.concept_id}
    assert {r.condition_role for r in rows} == {'main'}


def test_cancer_plus_non_cancer_keeps_cancer_main_and_demotes_other(type_concept):
    breast = _concept(9100020, 'Breast cancer', '254837009')
    diabetes = _concept(9100021, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('C50.9', breast)
    person = PersonFactory()

    _sync_condition(
        person, _pi(icd10='C50.9', snomed='44054006'), date(2024, 3, 1))

    rows = {
        r.condition_concept_id: r for r in
        ConditionOccurrence.objects.filter(person=person)
    }
    assert set(rows) == {breast.concept_id, diabetes.concept_id}
    assert rows[breast.concept_id].condition_role == 'main'
    assert rows[diabetes.concept_id].condition_role == 'preexisting'


def test_editing_second_code_does_not_duplicate_or_move_date(type_concept):
    diabetes = _concept(9100030, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()

    _sync_condition(person, _pi(icd10='E11.9'), date(2024, 1, 1))
    _sync_condition(
        person, _pi(icd10='E11.9', snomed='44054006'), date(2024, 4, 1))

    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_start_date == date(2024, 1, 1)
    assert row.condition_source_value == 'E11.9'
    assert row.codings.count() == 2
    assert row.codings.filter(is_primary=True).get().source_code == 'E11.9'


def test_unresolvable_code_writes_nothing_and_reports(type_concept):
    person = PersonFactory()

    unresolved = _sync_condition(
        person, _pi(snomed='123456'), date(2024, 5, 1))

    assert not ConditionOccurrence.objects.filter(person=person).exists()
    assert len(unresolved) == 1
    assert unresolved[0].source_code == '123456'
    assert unresolved[0].field == 'condition_code_snomed_ct'


def test_approved_mapping_is_the_only_icd10_tie_break(type_concept):
    target = _concept(9100040, 'Type 2 diabetes mellitus', '44054006')
    person = PersonFactory()

    good, bad = resolve_condition_code('condition_code_icd_10', 'E11.9')
    assert good is None and bad is not None and 'no approved mapping' in bad.reason

    mapping = _approved_icd10('E11.9', target)
    resolved, failed = resolve_condition_code('condition_code_icd_10', 'E11.9')
    assert failed is None
    assert resolved.concept.concept_id == target.concept_id

    mapping.status = 'proposed'
    mapping.save(update_fields=['status'])
    resolved, failed = resolve_condition_code('condition_code_icd_10', 'E11.9')
    assert resolved is None and failed is not None


def test_sync_to_omop_routes_condition_code_fields(type_concept):
    diabetes = _concept(9100050, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    patient_info = SimpleNamespace(
        person=person, disease=None, condition_code_icd_10='E11.9',
        condition_code_snomed_ct=None, stage=None,
    )

    sync_to_omop(patient_info, {'condition_code_icd_10'}, today=date(2024, 6, 1))

    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_concept_id == diabetes.concept_id


@pytest.mark.parametrize('url,extra', [
    ('/api/patient-info/{}/', {}),
    ('/api/v1/patient-records/{}/', {'HTTP_X_PATIENT_FORM': '1'}),
])
def test_active_patch_paths_project_condition_codes(type_concept, url, extra):
    diabetes = _concept(9100070, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(), disease=None)
    api = APIClient()
    api.force_authenticate(Identity.objects.create_user(
        email='condition-patch@example.test', is_staff=True))

    response = api.patch(
        url.format(person.pk), {'condition_code_icd_10': 'E11.9'},
        format='json', **extra)

    assert response.status_code == 200, response.data
    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_concept_id == diabetes.concept_id
    assert row.codings.filter(source_code='E11.9', is_primary=True).exists()


def test_current_state_answer_is_not_adopted_by_same_day_matching(type_concept):
    from omop_core.services.write_descriptor import pinned_projection_source_value

    diabetes = _concept(9100080, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    ConditionOccurrence.objects.create(
        condition_occurrence_id=9910001, person=person,
        condition_concept=diabetes, condition_start_date=date(2024, 7, 1),
        condition_type_concept=type_concept,
        condition_source_value=pinned_projection_source_value(
            'smoldering_multiple_myeloma'),
    )

    _sync_condition(person, _pi(icd10='E11.9'), date(2024, 7, 1))

    rows = ConditionOccurrence.objects.filter(person=person)
    assert rows.count() == 2
    diagnosis = rows.exclude(
        condition_source_value__startswith='patient-record:').get()
    assert diagnosis.condition_concept_id == diabetes.concept_id
    assert diagnosis.condition_source_value == 'E11.9'


def test_distinct_unresolved_disease_titles_stay_separate(type_concept):
    person = PersonFactory()
    _sync_condition(person, _pi(disease='alpha syndrome'), date(2024, 8, 1))
    _sync_condition(person, _pi(disease='beta syndrome'), date(2024, 8, 1))

    rows = list(ConditionOccurrence.objects.filter(person=person))
    assert {row.condition_source_value for row in rows} == {
        'alpha syndrome', 'beta syndrome'}


def test_legacy_sentinel_row_is_upgraded_without_moving_its_date(type_concept):
    diabetes = _concept(9100090, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    legacy = ConditionOccurrence.objects.create(
        condition_occurrence_id=9910002, person=person,
        condition_concept=type_concept, condition_start_date=date(2020, 1, 2),
        condition_type_concept=type_concept, condition_source_value='E11.9',
    )

    _sync_condition(person, _pi(icd10='E11.9'), date(2024, 9, 1))

    legacy.refresh_from_db()
    assert ConditionOccurrence.objects.filter(person=person).count() == 1
    assert legacy.condition_concept_id == diabetes.concept_id
    assert legacy.condition_start_date == date(2020, 1, 2)
    assert legacy.codings.filter(source_code='E11.9', is_primary=True).exists()


def test_primary_source_concept_does_not_follow_secondary_coding(type_concept):
    diabetes = _concept(9100100, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()

    _sync_condition(person, _pi(icd10='E11.9'), date(2024, 10, 1))
    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_source_concept_id is None

    _sync_condition(
        person, _pi(icd10='E11.9', snomed='44054006'), date(2024, 10, 2))

    row.refresh_from_db()
    assert row.condition_source_value == 'E11.9'
    assert row.condition_source_concept_id is None


def test_editing_primary_code_same_concept_updates_source_and_provenance(type_concept):
    diabetes = _concept(9100120, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    _approved_icd10('E11.65', diabetes)
    person = PersonFactory()

    _sync_condition(
        person, _pi(icd10='E11.9', snomed='44054006'), date(2024, 1, 1))
    _sync_condition(
        person, _pi(icd10='E11.65', snomed='44054006'), date(2024, 2, 1))

    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_source_value == 'E11.65'
    assert row.condition_start_date == date(2024, 1, 1)
    assert set(row.codings.values_list('source_code', 'is_primary')) == {
        ('E11.65', True), ('44054006', False)}


def test_editing_code_to_different_concept_retires_old_diagnosis():
    breast = _concept(9100130, 'Breast cancer', '254837009')
    hypertension = _concept(9100131, 'Hypertension', '38341003')
    diabetes = _concept(9100132, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('C50.9', breast)
    _approved_icd10('I10', hypertension)
    person = PersonFactory()

    _sync_condition(
        person, _pi(icd10='C50.9', snomed='44054006'), date(2024, 1, 1))
    _sync_condition(
        person, _pi(icd10='I10', snomed='44054006'), date(2024, 2, 1))

    active = ConditionOccurrence.objects.filter(person=person, is_erroneous=False)
    assert {row.condition_concept_id for row in active} == {
        hypertension.concept_id, diabetes.concept_id}
    old = ConditionOccurrence.objects.get(
        person=person, condition_concept_id=breast.concept_id)
    assert old.is_erroneous is True


def test_resolver_source_vocabulary_comes_from_accepted_mapping():
    invalid_target = _concept(
        9100110, 'Not a condition', 'NOTCOND', domain_id='Observation')
    target = _concept(9100111, 'Type 2 diabetes mellitus', '44054006')
    SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='ICD10', source_code='E11.9',
        target_concept=invalid_target, domain_id='Condition',
        omop_table='condition', status='approved',
    )
    SourceCodeConceptMapping.objects.create(
        source_vocabulary_id='ICD10CM', source_code='E11.9',
        target_concept=target, domain_id='Condition',
        omop_table='condition', status='approved',
    )

    resolved, failed = resolve_condition_code('condition_code_icd_10', 'E11.9')

    assert failed is None
    assert resolved.concept.concept_id == target.concept_id
    assert resolved.source_vocabulary_id == 'ICD10CM'


def test_imported_diagnosis_is_not_adopted_or_retired_by_code_clear(type_concept):
    diabetes = _concept(9100140, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    imported = ConditionOccurrence.objects.create(
        condition_occurrence_id=9910003, person=person,
        condition_concept=diabetes, condition_start_date=date(2019, 1, 1),
        condition_type_concept=type_concept, condition_source_value='E11.9',
    )

    _sync_condition(person, _pi(icd10='E11.9'), date(2024, 11, 1))
    assert ConditionOccurrence.objects.filter(person=person).count() == 2
    _sync_condition(person, _pi(icd10=''), date(2024, 11, 2))

    imported.refresh_from_db()
    assert imported.is_erroneous is False
    assert not imported.codings.exists()
    active = ConditionOccurrence.objects.filter(person=person, is_erroneous=False)
    assert list(active) == [imported]


def test_unresolved_code_does_not_retire_previous_diagnosis(type_concept):
    diabetes = _concept(9100150, 'Type 2 diabetes mellitus', '44054006')
    mapping = _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    _sync_condition(person, _pi(icd10='E11.9'), date(2024, 12, 1))
    row = ConditionOccurrence.objects.get(person=person)

    mapping.status = 'proposed'
    mapping.save(update_fields=['status'])
    _sync_condition(
        person, _pi(icd10='E11.9', snomed='999999'), date(2024, 12, 2))

    row.refresh_from_db()
    assert row.is_erroneous is False
    assert ConditionOccurrence.objects.filter(person=person, is_erroneous=False).count() == 1


def test_patient_author_condition_uses_self_report_type_and_provenance():
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    diabetes = _concept(9100160, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        condition_code_icd_10='E11.9', disease=None)

    project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        authorship={'type_concept_id': reported.concept_id,
                    'patient_user_id': 'issuer|subject'})

    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_type_concept_id == reported.concept_id
    assert ProvenanceRecord.objects.filter(
        content_type__model='conditionoccurrence', object_id=row.pk,
        source='PATIENT_SELF', source_user_id='issuer|subject').exists()


def test_derived_disease_label_is_not_reasserted_when_code_is_cleared(type_concept):
    breast = _concept(9100170, 'Breast cancer', '254837009')
    _approved_icd10('C50.9', breast)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        condition_code_icd_10='C50.9', disease=None)

    project_condition_codes(person, {'condition_code_icd_10': 'C50.9'})
    PatientRecord.objects.filter(person=person).update(
        disease='Breast Cancer', condition_code_icd_10='')
    project_condition_codes(person, {'condition_code_icd_10': ''})

    assert not ConditionOccurrence.objects.filter(
        person=person, is_erroneous=False).exists()


def test_shared_form_ignores_unchanged_condition_code_echo(type_concept):
    diabetes = _concept(9100180, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        condition_code_icd_10='E11.9', disease=None)

    apply_patient_form_patch(person, {'condition_code_icd_10': 'E11.9'})

    assert not ConditionOccurrence.objects.filter(person=person).exists()


def test_native_projection_honors_questionnaire_as_of_date(type_concept):
    from patient_portal.api.views import PatientRecordViewSet

    diabetes = _concept(9100190, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        condition_code_icd_10='E11.9', disease=None)

    PatientRecordViewSet()._project_mapped_fields(
        person, {'condition_code_icd_10'},
        {'condition_code_icd_10': 'E11.9'},
        as_of={'condition_code_icd_10': (date(2024, 5, 1), None)},
    )

    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_start_date == date(2024, 5, 1)


def test_condition_code_legacy_mapping_is_never_read_back(type_concept):
    from omop_core.services.omop_projection import project_field_to_omop

    diabetes = _concept(9100200, 'Type 2 diabetes mellitus', '44054006')
    observation = _concept(
        9100201, 'Diagnosis', '29308-4',
        vocabulary_id='LOINC', domain_id='Observation')
    mapping = FieldConceptMapping.objects.create(
        field_name='condition_code_icd_10', concept=observation,
        vocabulary_id='LOINC', concept_code='29308-4',
        omop_table='Observation', status='approved',
    )
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        condition_code_icd_10='E11.9', disease=None,
        user_edited_fields=['condition_code_icd_10'])

    assert project_field_to_omop(mapping) == 0
    assert mapping.pk  # approved alternate row did not project/read back the code


def test_shared_form_disease_echo_does_not_keep_cleared_code_diagnosis(type_concept):
    breast = _concept(9100210, 'Breast cancer', '254837009')
    _approved_icd10('C50.9', breast)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        condition_code_icd_10='C50.9', disease=None)
    project_condition_codes(person, {'condition_code_icd_10': 'C50.9'})
    PatientRecord.objects.filter(pk=record.pk).update(disease='Breast Cancer')

    apply_patient_form_patch(
        person, {'disease': 'Breast Cancer', 'condition_code_icd_10': ''})

    assert not ConditionOccurrence.objects.filter(
        person=person, is_erroneous=False).exists()


def test_legacy_sentinel_row_is_retired_on_verified_code_replacement(type_concept):
    hypertension = _concept(9100220, 'Hypertension', '38341003')
    _approved_icd10('I10', hypertension)
    person = PersonFactory()
    legacy = ConditionOccurrence.objects.create(
        condition_occurrence_id=9910004, person=person,
        condition_concept=type_concept, condition_start_date=date(2020, 1, 1),
        condition_type_concept=type_concept, condition_source_value='E11.9',
    )

    _sync_condition(
        person, _pi(icd10='I10'), date(2024, 12, 3),
        previous_values={'condition_code_icd_10': 'E11.9'})

    legacy.refresh_from_db()
    assert legacy.is_erroneous is True
    active = ConditionOccurrence.objects.filter(person=person, is_erroneous=False)
    assert active.get().condition_concept_id == hypertension.concept_id


def test_legacy_sentinel_free_text_title_is_not_retired_by_code_edit(type_concept):
    hypertension = _concept(9100221, 'Hypertension', '38341003')
    _approved_icd10('I10', hypertension)
    person = PersonFactory()
    legacy = ConditionOccurrence.objects.create(
        condition_occurrence_id=9910005, person=person,
        condition_concept=type_concept, condition_start_date=date(2020, 1, 1),
        condition_type_concept=type_concept,
        condition_source_value='alpha syndrome',
    )

    _sync_condition(
        person, _pi(icd10='I10'), date(2024, 12, 3),
        previous_values={'condition_code_icd_10': 'E11.9'})

    legacy.refresh_from_db()
    assert legacy.is_erroneous is False
    assert ConditionOccurrence.objects.filter(
        person=person, is_erroneous=False, condition_concept_id=hypertension.concept_id
    ).exists()


def test_imported_title_diagnosis_stays_separate_from_code_add_and_clear(type_concept):
    diabetes = _concept(9100222, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    from omop_core.signals import suppress_patient_record_refresh

    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10='E11.9')
    with suppress_patient_record_refresh():
        imported = ConditionOccurrence.objects.create(
            condition_occurrence_id=9910006, person=person,
            condition_concept=diabetes, condition_start_date=date(2019, 1, 1),
            condition_type_concept=type_concept,
            condition_source_value='Type 2 diabetes mellitus',
        )

    project_condition_codes(person, {'condition_code_icd_10': 'E11.9'})

    imported.refresh_from_db()
    assert imported.is_erroneous is False
    assert imported.condition_source_value == 'Type 2 diabetes mellitus'
    assert not imported.codings.exists()
    code_row = ConditionOccurrence.objects.exclude(pk=imported.pk).get(
        person=person, is_erroneous=False)
    assert code_row.condition_source_value == 'E11.9'
    assert code_row.codings.get().source_code == 'E11.9'

    PatientRecord.objects.filter(pk=record.pk).update(condition_code_icd_10='')
    project_condition_codes(
        person, {'condition_code_icd_10': ''},
        previous_values={'condition_code_icd_10': 'E11.9'})

    imported.refresh_from_db()
    code_row.refresh_from_db()
    assert imported.is_erroneous is False
    assert code_row.is_erroneous is True


def test_failed_replacement_rolls_back_diagnosis_retirement(type_concept):
    diabetes = _concept(9100223, 'Type 2 diabetes mellitus', '44054006')
    hypertension = _concept(9100224, 'Hypertension', '38341003')
    _approved_icd10('E11.9', diabetes)
    _approved_icd10('I10', hypertension)
    person = PersonFactory()
    _sync_condition(person, _pi(icd10='E11.9'), date(2024, 1, 1))
    old = ConditionOccurrence.objects.get(person=person)

    unresolved = _sync_condition(
        person, _pi(icd10='I10'), date(2024, 2, 1),
        patient_user_id='x' * 300)

    old.refresh_from_db()
    assert old.is_erroneous is False
    assert not ConditionOccurrence.objects.filter(
        person=person, condition_concept_id=hypertension.concept_id).exists()
    assert old.projections.get().projected_value == 'E11.9'
    assert ConditionProjection.objects.filter(
        person=person,
        condition__condition_concept_id=hypertension.concept_id).count() == 0
    assert {item.field for item in unresolved} == {'condition_code_icd_10'}


def test_clearing_second_code_reconciles_existing_row_codings(type_concept):
    diabetes = _concept(9100225, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='',
        condition_code_snomed_ct='44054006')
    _sync_condition(
        person, _pi(icd10='E11.9', snomed='44054006'), date(2024, 1, 1))
    row = ConditionOccurrence.objects.get(person=person)

    project_condition_codes(
        person, {'condition_code_icd_10': ''},
        previous_values={'condition_code_icd_10': 'E11.9'})

    row.refresh_from_db()
    assert row.is_erroneous is False
    assert row.condition_source_value == '44054006'
    assert set(row.codings.values_list('source_code', 'is_primary')) == {
        ('44054006', True)}


def test_adding_cancer_reconciles_context_only_diagnosis_role(type_concept):
    breast = _concept(9100226, 'Breast cancer', '254837009')
    hypertension = _concept(9100227, 'Hypertension', '38341003')
    _approved_icd10('C50.9', breast)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='C50.9',
        condition_code_snomed_ct='38341003')
    _sync_condition(person, _pi(snomed='38341003'), date(2024, 1, 1))
    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_role == 'secondary'

    project_condition_codes(
        person, {'condition_code_icd_10': 'C50.9'},
        previous_values={'condition_code_icd_10': None})

    row.refresh_from_db()
    assert row.condition_role == 'preexisting'
    assert ConditionOccurrence.objects.get(
        person=person, condition_concept_id=breast.concept_id,
    ).condition_role == 'main'


def test_disease_and_code_same_concept_keep_code_as_primary(type_concept):
    diabetes = _concept(9100230, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()

    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus', icd10='E11.9'),
        date(2024, 12, 4))

    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_source_value == 'E11.9'
    assert row.codings.get().source_code == 'E11.9'
    assert row.codings.get().is_primary is True


def test_unchanged_code_from_another_author_is_context_only():
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    diabetes = _concept(9100240, 'Type 2 diabetes mellitus', '44054006')
    hypertension = _concept(9100241, 'Hypertension', '38341003')
    _approved_icd10('I10', hypertension)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        condition_code_snomed_ct='44054006', disease=None)
    project_condition_codes(
        person, {'condition_code_snomed_ct': '44054006'},
        authorship={'type_concept_id': reported.concept_id})
    PatientRecord.objects.filter(person=person).update(
        condition_code_icd_10='I10')

    project_condition_codes(
        person, {'condition_code_icd_10': 'I10'})

    active = list(ConditionOccurrence.objects.filter(
        person=person, is_erroneous=False))
    by_concept = {row.condition_concept_id: row for row in active}
    assert set(by_concept) == {diabetes.concept_id, hypertension.concept_id}
    assert by_concept[diabetes.concept_id].condition_type_concept_id == (
        reported.concept_id)
    assert by_concept[hypertension.concept_id].condition_type_concept_id == (
        CONCEPT_EHR_TYPE)
    assert by_concept[diabetes.concept_id].codings.get().source_code == (
        '44054006')


def test_provenance_failure_rolls_back_condition_projection_only():
    from omop_core.services.condition_codes import project_condition_codes

    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    diabetes = _concept(9100250, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        condition_code_icd_10='E11.9', disease=None)

    acknowledged = project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        authorship={'type_concept_id': reported.concept_id,
                    'patient_user_id': 'x' * 300})

    assert acknowledged == set()
    assert not ConditionOccurrence.objects.filter(person=person).exists()


def test_historical_disease_revision_is_context_only_for_authoring(type_concept):
    from omop_core.models import RecordRevision

    breast = _concept(9100260, 'Breast cancer', '254837009')
    diabetes = _concept(9100261, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer', condition_code_icd_10='E11.9')
    RecordRevision.objects.create(
        patient_record=record, field='disease', new_value='Breast cancer',
        changed_by='patient')

    project_condition_codes(person, {'condition_code_icd_10': 'E11.9'})

    rows = {
        row.condition_concept_id: row
        for row in ConditionOccurrence.objects.filter(person=person)
    }
    assert set(rows) == {diabetes.concept_id}
    assert rows[diabetes.concept_id].condition_role == 'preexisting'
    assert rows[diabetes.concept_id].condition_type_concept_id == (
        CONCEPT_EHR_TYPE)


def test_shared_form_changed_code_with_disease_echo_retires_old_diagnosis(type_concept):
    breast = _concept(9100231, 'Breast cancer', '254837009')
    hypertension = _concept(9100232, 'Hypertension', '38341003')
    _approved_icd10('C50.9', breast)
    _approved_icd10('I10', hypertension)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='C50.9')
    project_condition_codes(person, {'condition_code_icd_10': 'C50.9'})
    PatientRecord.objects.filter(pk=record.pk).update(disease='Breast Cancer')

    apply_patient_form_patch(
        person, {'disease': 'Breast Cancer', 'condition_code_icd_10': 'I10'})

    old = ConditionOccurrence.objects.get(
        person=person, condition_concept_id=breast.concept_id)
    assert old.is_erroneous is True
    active = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert active.condition_concept_id == hypertension.concept_id
    assert active.condition_role == 'secondary'


def test_patient_condition_code_stays_pending_without_self_report_type(type_concept):
    diabetes = _concept(9100233, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='E11.9')

    acknowledged = project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        patient_author=True, authorship={})

    assert acknowledged == set()
    assert not ConditionOccurrence.objects.filter(person=person).exists()


def test_missing_condition_type_concept_leaves_code_unacknowledged(type_concept):
    diabetes = _concept(9100234, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='E11.9')
    Concept.objects.filter(pk=CONCEPT_EHR_TYPE).delete()

    acknowledged = project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'})

    assert acknowledged == set()
    assert not ConditionOccurrence.objects.filter(person=person).exists()


def test_snomed_direct_fallback_accepts_empty_invalid_reason(type_concept):
    asthma = _concept(9100235, 'Asthma', '195967001')
    Concept.objects.filter(pk=asthma.pk).update(invalid_reason='')

    resolved, failed = resolve_condition_code(
        'condition_code_snomed_ct', '195967001')

    assert failed is None
    assert resolved.concept.concept_id == asthma.concept_id


def test_explicit_disease_title_survives_clear_and_code_readd(type_concept):
    diabetes = _concept(9100236, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10='E11.9')
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        write_fields={'disease'})
    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    original_id = row.pk
    original_date = row.condition_start_date
    assert row.condition_source_value == 'Type 2 diabetes mellitus'

    project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        previous_values={'condition_code_icd_10': 'E11.9'})
    row.refresh_from_db()
    assert row.condition_source_value == 'E11.9'
    assert row.codings.get().source_code == 'E11.9'

    PatientRecord.objects.filter(pk=record.pk).update(condition_code_icd_10='')
    project_condition_codes(
        person, {'condition_code_icd_10': ''},
        previous_values={'condition_code_icd_10': 'E11.9'})
    row.refresh_from_db()
    assert row.pk == original_id
    assert row.is_erroneous is False
    assert row.condition_source_value == 'Type 2 diabetes mellitus'
    assert not row.codings.exists()

    PatientRecord.objects.filter(pk=record.pk).update(
        condition_code_icd_10='E11.9')
    project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        previous_values={'condition_code_icd_10': ''})
    row.refresh_from_db()
    assert row.pk == original_id
    assert row.condition_start_date == original_date
    assert row.is_erroneous is False
    assert row.codings.get().source_code == 'E11.9'
    assert ConditionOccurrence.objects.filter(person=person).count() == 1


def test_cleared_code_is_removed_while_other_replacement_is_unresolved(type_concept):
    diabetes = _concept(9100244, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='',
        condition_code_snomed_ct='999999')
    _sync_condition(
        person, _pi(icd10='E11.9', snomed='44054006'), date(2024, 1, 1))
    row = ConditionOccurrence.objects.get(person=person)

    project_condition_codes(
        person, {'condition_code_snomed_ct': '999999'},
        previous_values={'condition_code_snomed_ct': '44054006'})
    project_condition_codes(
        person, {'condition_code_icd_10': ''},
        previous_values={'condition_code_icd_10': 'E11.9'})

    row.refresh_from_db()
    assert row.is_erroneous is False
    assert row.condition_source_value == '44054006'
    assert set(row.codings.values_list('source_code', 'is_primary')) == {
        ('44054006', True)}


def test_imported_ended_title_row_is_not_reused(type_concept):
    from omop_core.signals import suppress_patient_record_refresh

    diabetes = _concept(9100245, 'Type 2 diabetes mellitus', '44054006')
    person = PersonFactory()
    with suppress_patient_record_refresh():
        imported = ConditionOccurrence.objects.create(
            condition_occurrence_id=9910009, person=person,
            condition_concept=diabetes, condition_start_date=date(2015, 1, 1),
            condition_end_date=date(2016, 1, 1),
            condition_type_concept=type_concept,
            condition_source_value='Type 2 diabetes mellitus',
        )

    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1))

    imported.refresh_from_db()
    assert imported.is_erroneous is False
    assert imported.condition_end_date == date(2016, 1, 1)
    assert not imported.projections.exists()
    active = ConditionOccurrence.objects.exclude(pk=imported.pk).get(
        person=person, is_erroneous=False)
    assert active.condition_start_date == date(2024, 1, 1)
    assert active.projections.get().field_name == 'disease'


def test_context_only_code_does_not_reconcile_imported_blank_row(type_concept):
    diabetes = _concept(9100237, 'Type 2 diabetes mellitus', '44054006')
    hypertension = _concept(9100238, 'Hypertension', '38341003')
    _approved_icd10('I10', hypertension)
    person = PersonFactory()
    from django.utils import timezone
    from omop_core.signals import suppress_patient_record_refresh

    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='I10',
        condition_code_snomed_ct='44054006')
    with suppress_patient_record_refresh():
        imported = ConditionOccurrence.objects.create(
            condition_occurrence_id=9910007, person=person,
            condition_concept=diabetes,
            condition_start_date=timezone.localdate(),
            condition_type_concept=type_concept, condition_source_value='',
        )

    project_condition_codes(
        person, {'condition_code_icd_10': 'I10'},
        previous_values={'condition_code_icd_10': None})

    imported.refresh_from_db()
    assert imported.is_erroneous is False
    assert imported.condition_source_value == ''
    assert not imported.codings.exists()
    assert ConditionOccurrence.objects.filter(
        person=person, condition_concept_id=hypertension.concept_id,
        is_erroneous=False).exists()


def test_legacy_sentinel_survives_ambiguous_revision_retry(type_concept):
    from django.utils import timezone

    hypertension = _concept(9100239, 'Hypertension', '38341003')
    _approved_icd10('I10', hypertension)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='I10')
    from omop_core.models import RecordRevision

    RecordRevision.objects.create(
        patient_record=record, field='condition_code_icd_10',
        old_value='E11.9', new_value='I10', changed_by='clinician')
    legacy = ConditionOccurrence.objects.create(
        condition_occurrence_id=9910008, person=person,
        condition_concept=type_concept, condition_start_date=date(2020, 1, 1),
        condition_type_concept=type_concept, condition_source_value='E11.9',
    )

    _sync_condition(
        person, _pi(icd10='I10'), timezone.localdate(),
        previous_values={'condition_code_icd_10': 'I10'},
        write_fields={'condition_code_icd_10'})

    legacy.refresh_from_db()
    assert legacy.is_erroneous is False
    active = ConditionOccurrence.objects.get(
        person=person, condition_concept_id=hypertension.concept_id,
        is_erroneous=False)
    assert active.condition_source_value == 'I10'


def test_repeated_title_only_projection_reuses_occurrence(type_concept):
    _concept(9100240, 'Breast cancer', '254837009')
    person = PersonFactory()

    _sync_condition(person, _pi(disease='Breast cancer'), date(2024, 1, 1))
    _sync_condition(person, _pi(disease='Breast cancer'), date(2024, 1, 2))

    assert ConditionOccurrence.objects.filter(person=person).count() == 1


def test_context_only_diagnosis_is_not_attributed_to_current_patient():
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    breast = _concept(9100241, 'Breast cancer', '254837009')
    _concept(9100243, 'Hypertension', '38341003')
    _approved_icd10('C50.9', breast)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='C50.9',
        condition_code_snomed_ct='38341003')
    project_condition_codes(
        person, {'condition_code_snomed_ct': '38341003'},
        authorship={'type_concept_id': reported.concept_id,
                    'patient_user_id': 'rep|1'})
    hypertension_row = ConditionOccurrence.objects.get(
        person=person, condition_source_value='38341003')

    project_condition_codes(
        person, {'condition_code_icd_10': 'C50.9'},
        authorship={'type_concept_id': reported.concept_id,
                    'patient_user_id': 'patient|1'})

    assert not ProvenanceRecord.objects.filter(
        object_id=hypertension_row.pk, source='PATIENT_SELF',
        source_user_id='patient|1').exists()
    assert ProvenanceRecord.objects.filter(
        object_id=hypertension_row.pk, source='PATIENT_SELF',
        source_user_id='rep|1').exists()


def test_unresolved_replacement_keeps_previous_primary_coding(type_concept):
    diabetes = _concept(9100242, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='999999',
        condition_code_snomed_ct='44054006')
    _sync_condition(
        person, _pi(icd10='E11.9', snomed='44054006'), date(2024, 1, 1))
    row = ConditionOccurrence.objects.get(person=person)

    acknowledged = project_condition_codes(
        person, {'condition_code_icd_10': '999999'},
        previous_values={'condition_code_icd_10': 'E11.9'})

    row.refresh_from_db()
    assert acknowledged == set()
    assert row.is_erroneous is False
    assert row.condition_source_value == 'E11.9'
    assert set(row.codings.values_list('source_code', 'is_primary')) == {
        ('E11.9', True), ('44054006', False)}


def test_unresolved_replacement_keeps_binding_until_retry_resolves(type_concept):
    diabetes = _concept(9100246, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='E11.9')
    project_condition_codes(person, {'condition_code_icd_10': 'E11.9'})
    row = ConditionOccurrence.objects.get(person=person)
    original_id = row.pk
    original_date = row.condition_start_date
    assert row.projections.get().projected_value == 'E11.9'

    PatientRecord.objects.filter(pk=record.pk).update(
        condition_code_icd_10='E11.65')
    acknowledged = project_condition_codes(
        person, {'condition_code_icd_10': 'E11.65'},
        previous_values={'condition_code_icd_10': 'E11.9'})
    row.refresh_from_db()
    assert acknowledged == set()
    assert row.codings.get().source_code == 'E11.9'
    assert row.projections.get().condition_id == row.pk

    _approved_icd10('E11.65', diabetes)
    acknowledged = project_condition_codes(
        person, {'condition_code_icd_10': 'E11.65'},
        previous_values={'condition_code_icd_10': 'E11.65'})
    row.refresh_from_db()
    assert acknowledged == {'condition_code_icd_10'}
    assert row.pk == original_id
    assert row.condition_start_date == original_date
    assert row.condition_source_value == 'E11.65'
    assert row.projections.get().projected_value == 'E11.65'
    assert ConditionOccurrence.objects.filter(person=person).count() == 1


def test_repeated_dated_code_submission_keeps_single_occurrence(type_concept):
    diabetes = _concept(9100247, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='E11.9')
    project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        dates={'condition_code_icd_10': date(2024, 1, 1)})
    row = ConditionOccurrence.objects.get(person=person)

    project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        dates={'condition_code_icd_10': date(2024, 6, 1)})

    row.refresh_from_db()
    assert ConditionOccurrence.objects.filter(person=person).count() == 1
    assert row.condition_start_date == date(2024, 1, 1)


def test_clinician_title_stays_on_ehr_row_when_patient_code_cleared():
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    diabetes = _concept(9100248, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10='E11.9')
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        write_fields={'disease'})
    clinician_row = ConditionOccurrence.objects.get(
        person=person, is_erroneous=False)
    project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        authorship={'type_concept_id': reported.concept_id,
                    'patient_user_id': 'patient|1'})
    patient_row = ConditionOccurrence.objects.exclude(
        pk=clinician_row.pk).get(
            person=person, condition_type_concept_id=reported.concept_id)

    PatientRecord.objects.filter(pk=record.pk).update(condition_code_icd_10='')
    project_condition_codes(
        person, {'condition_code_icd_10': ''},
        authorship={'type_concept_id': reported.concept_id,
                    'patient_user_id': 'patient|1'},
        previous_values={'condition_code_icd_10': 'E11.9'})

    clinician_row.refresh_from_db()
    patient_row.refresh_from_db()
    assert clinician_row.is_erroneous is False
    assert clinician_row.condition_source_value == 'Type 2 diabetes mellitus'
    assert clinician_row.condition_type_concept_id == CONCEPT_EHR_TYPE
    assert not clinician_row.codings.exists()
    assert patient_row.is_erroneous is True


def test_disease_projection_failure_is_reported_and_rolled_back(type_concept):
    breast = _concept(9100251, 'Breast cancer', '254837009')
    person = PersonFactory()

    unresolved = _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        write_fields={'disease'}, patient_user_id='x' * 300)

    assert {item.field for item in unresolved} == {'disease'}
    assert not ConditionOccurrence.objects.filter(person=person).exists()
    assert not ConditionProjection.objects.filter(person=person).exists()
    assert breast.pk


def test_switching_coding_system_keeps_occurrence_identity(type_concept):
    diabetes = _concept(9100252, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='',
        condition_code_snomed_ct='44054006')
    _sync_condition(person, _pi(icd10='E11.9'), date(2024, 1, 1))
    row = ConditionOccurrence.objects.get(person=person)

    acknowledged = project_condition_codes(
        person,
        {'condition_code_icd_10': '', 'condition_code_snomed_ct': '44054006'},
        previous_values={'condition_code_icd_10': 'E11.9'})

    row.refresh_from_db()
    assert {'condition_code_icd_10', 'condition_code_snomed_ct'} <= acknowledged
    assert ConditionOccurrence.objects.filter(person=person).count() == 1
    assert row.condition_start_date == date(2024, 1, 1)
    assert row.is_erroneous is False
    assert row.condition_source_value == '44054006'
    assert set(row.codings.values_list('source_code', 'is_primary')) == {
        ('44054006', True)}


def test_retired_diagnosis_excluded_from_derivation_and_fhir_export(type_concept):
    from omop_core.services.fhir_export import build_fhir_bundle
    from omop_core.services.patient_record_service import (
        _build_snapshot, refresh_patient_record,
    )

    breast = _concept(9100253, 'Breast cancer', '254837009')
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='254837009')
    project_condition_codes(
        person, {'condition_code_snomed_ct': '254837009'})
    row = ConditionOccurrence.objects.get(person=person)
    ConditionOccurrence.objects.filter(pk=row.pk).update(is_erroneous=True)

    assert not any(
        condition.pk == row.pk for condition in _build_snapshot(person).conditions)
    refreshed = refresh_patient_record(person)
    assert not refreshed.disease
    bundle = build_fhir_bundle(person)
    assert not any(
        entry['resource']['resourceType'] == 'Condition'
        for entry in bundle['entry'])
    assert breast.pk


def test_unchanged_pending_code_echo_is_not_retried_under_new_author(type_concept):
    diabetes = _concept(9100254, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('999999', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='999999',
        user_edited_fields=['condition_code_icd_10'])

    apply_patient_form_patch(person, {'condition_code_icd_10': '999999'})

    assert not ConditionOccurrence.objects.filter(person=person).exists()
    record = PatientRecord.objects.get(person=person)
    assert 'condition_code_icd_10' in record.user_edited_fields


def test_same_author_can_retry_pending_code_from_shared_form(type_concept):
    from omop_core.models import RecordRevision

    diabetes = _concept(9100257, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('999999', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='999999',
        user_edited_fields=['condition_code_icd_10'])
    RecordRevision.objects.create(
        patient_record=record, field='condition_code_icd_10',
        changed_by='editor-1', new_value='999999')

    apply_patient_form_patch(
        person, {'condition_code_icd_10': '999999'}, changed_by='editor-1')

    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_concept_id == diabetes.concept_id
    assert 'condition_code_icd_10' not in (
        PatientRecord.objects.get(person=person).user_edited_fields or [])


def test_generic_curated_disease_mapping_cannot_backfill(type_concept):
    from omop_core.services.omop_projection import project_field_to_omop

    observation = _concept(
        9100255, 'Diagnosis', '29308-4',
        vocabulary_id='LOINC', domain_id='Observation')
    mapping = FieldConceptMapping.objects.create(
        field_name='disease', concept=observation,
        vocabulary_id='LOINC', concept_code='29308-4',
        omop_table='Observation', status='approved',
    )
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer', user_edited_fields=['disease'])

    assert project_field_to_omop(mapping) == 0
    assert not ConditionOccurrence.objects.filter(person=person).exists()


def test_shared_form_code_echo_cannot_use_generic_alternate_mapping(type_concept):
    from omop_core.models import Observation

    observation = _concept(
        9100256, 'Diagnosis', '29308-4',
        vocabulary_id='LOINC', domain_id='Observation')
    FieldConceptMapping.objects.create(
        field_name='condition_code_icd_10', concept=observation,
        vocabulary_id='LOINC', concept_code='29308-4',
        omop_table='Observation', status='approved',
    )
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='E11.9')

    apply_patient_form_patch(person, {'condition_code_icd_10': 'E11.9'})

    assert not Observation.objects.filter(person=person).exists()


def test_disease_match_keeps_clinically_distinct_titles_apart():
    from omop_core.services.patient_record_service import disease_values_match

    assert disease_values_match('Breast Cancer', 'breast cancer') is True
    assert disease_values_match('Myeloma', 'Multiple Myeloma') is False
    assert disease_values_match('Hodgkin lymphoma', 'Burkitt lymphoma') is False


def test_shared_form_retry_uses_latest_revision_author(type_concept):
    from omop_core.models import RecordRevision

    diabetes = _concept(9100258, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('999999', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='999999',
        user_edited_fields=['condition_code_icd_10'])
    RecordRevision.objects.create(
        patient_record=record, field='condition_code_icd_10',
        changed_by='editor-old', new_value='999999')
    RecordRevision.objects.create(
        patient_record=record, field='condition_code_icd_10',
        changed_by='editor-new', new_value='999999')

    apply_patient_form_patch(
        person, {'condition_code_icd_10': '999999'}, changed_by='editor-old')
    assert not ConditionOccurrence.objects.filter(person=person).exists()

    apply_patient_form_patch(
        person, {'condition_code_icd_10': '999999'}, changed_by='editor-new')
    row = ConditionOccurrence.objects.get(person=person)
    assert row.condition_concept_id == diabetes.concept_id


def test_shared_form_retry_handles_null_clear_revision(type_concept):
    from omop_core.models import RecordRevision

    diabetes = _concept(9100259, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='E11.9')
    project_condition_codes(person, {'condition_code_icd_10': 'E11.9'})
    row = ConditionOccurrence.objects.get(person=person)
    PatientRecord.objects.filter(pk=record.pk).update(
        condition_code_icd_10=None,
        user_edited_fields=['condition_code_icd_10'])
    RecordRevision.objects.create(
        patient_record=record, field='condition_code_icd_10',
        old_value='E11.9', new_value=None, changed_by='editor-1')

    apply_patient_form_patch(
        person, {'condition_code_icd_10': None}, changed_by='editor-1')

    row.refresh_from_db()
    assert row.is_erroneous is True
    assert 'condition_code_icd_10' not in (
        PatientRecord.objects.get(person=person).user_edited_fields or [])


def test_shared_form_retry_carries_old_code_for_legacy_retirement(type_concept):
    from omop_core.models import RecordRevision

    hypertension = _concept(9100260, 'Hypertension', '38341003')
    _approved_icd10('I10', hypertension)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='I10',
        user_edited_fields=['condition_code_icd_10'])
    RecordRevision.objects.create(
        patient_record=record, field='condition_code_icd_10',
        old_value='E11.9', new_value='I10', changed_by='editor-1')
    legacy = ConditionOccurrence.objects.create(
        condition_occurrence_id=9910011, person=person,
        condition_concept=type_concept, condition_start_date=date(2020, 1, 1),
        condition_type_concept=type_concept, condition_source_value='E11.9',
    )

    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'I10'}, changed_by='editor-1')

    legacy.refresh_from_db()
    assert legacy.is_erroneous is True
    assert ConditionOccurrence.objects.filter(
        person=person, condition_concept_id=hypertension.concept_id,
        is_erroneous=False).exists()


def test_shared_form_disease_edit_withdraws_existing_title_binding(type_concept):
    breast = _concept(9100261, 'Breast cancer', '254837009')
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        write_fields={'disease'})
    row = ConditionOccurrence.objects.get(person=person)
    assert row.projections.get().field_name == 'disease'

    apply_patient_form_patch(person, {'disease': ''})

    row.refresh_from_db()
    assert row.is_erroneous is True
    assert not row.projections.exists()
    assert breast.pk


def test_native_disease_as_of_echo_keeps_binding_but_real_edit_clears(type_concept):
    breast = _concept(9100262, 'Breast cancer', '254837009')
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        write_fields={'disease'})
    row = ConditionOccurrence.objects.get(person=person)
    from patient_portal.api.views import PatientRecordViewSet

    PatientRecordViewSet()._project_mapped_fields(
        person, {'disease'}, {'disease': 'Breast cancer'},
        as_of={'disease': (date(2024, 1, 2), None)},
        previous_values={'disease': 'Breast cancer'})

    row.refresh_from_db()
    assert row.is_erroneous is False
    assert row.projections.filter(field_name='disease').exists()

    PatientRecordViewSet()._project_mapped_fields(
        person, {'disease'}, {'disease': ''},
        previous_values={'disease': 'Breast cancer'})

    row.refresh_from_db()
    assert row.is_erroneous is True
    assert not row.projections.exists()
    assert breast.pk


def test_retirement_migration_retires_seeded_29308_4_observation_only():
    import importlib
    from django.apps import apps

    observation = _concept(
        9100060, 'Diagnosis', '29308-4',
        vocabulary_id='LOINC', domain_id='Observation',
    )
    other = _concept(9100061, 'Other diagnosis', 'OTHER', vocabulary_id='LOINC',
                     domain_id='Observation')
    retired = FieldConceptMapping.objects.create(
        field_name='condition_code_icd_10', concept=observation,
        vocabulary_id='LOINC', concept_code='29308-4',
        omop_table='Observation', status='proposed',
        notes='Auto-proposed from field suggestion.',
    )
    disease_mapping = FieldConceptMapping.objects.create(
        field_name='disease', concept=observation,
        vocabulary_id='LOINC', concept_code='29308-4',
        omop_table='ConditionOccurrence', status='approved',
        notes='Auto-proposed from field suggestion.',
    )
    untouched = FieldConceptMapping.objects.create(
        field_name='condition_code_snomed_ct', concept=other,
        vocabulary_id='LOINC', concept_code='OTHER',
        omop_table='Observation', status='approved',
    )
    migration = importlib.import_module(
        'omop_core.migrations.0415_retire_condition_code_observation_mapping')
    migration.retire(apps, SimpleNamespace(connection=connection))

    retired.refresh_from_db()
    disease_mapping.refresh_from_db()
    untouched.refresh_from_db()
    assert retired.status == 'rejected'
    assert retired.omop_table == ''
    assert 'Retired in #3216' in retired.notes
    assert disease_mapping.status == 'rejected'
    assert disease_mapping.omop_table == ''
    assert 'Retired in #3216' in disease_mapping.notes
    assert untouched.status == 'approved'
    assert untouched.omop_table == 'Observation'


# ---------------------------------------------------------------------------
# #3272 follow-up: condition binding edge cases
# ---------------------------------------------------------------------------

def _staff_condition_client(email='condition-followup-staff@example.test'):
    api = APIClient()
    api.force_authenticate(Identity.objects.create_user(email=email, is_staff=True))
    return api


def _patient_condition_client(person, email='condition-followup-patient@example.test'):
    identity = Identity.objects.create_user(email=email)
    PatientUser.objects.create(identity=identity, person=person)
    api = APIClient()
    api.force_authenticate(identity)
    return api, identity


def _code_value(field, value):
    return (
        {'condition_code_icd_10': value}
        if field == 'condition_code_icd_10'
        else {'condition_code_snomed_ct': value}
    )


def _approved_code(field, code, target):
    return (
        _approved_icd10(code, target)
        if field == 'condition_code_icd_10'
        else _approved_snomed(code, target)
    )


def _code_fields(field, value):
    return {'icd10': value} if field == 'condition_code_icd_10' else {'snomed': value}


def _apply_condition_edit(path, person, payload):
    if path == 'native':
        response = _staff_condition_client().patch(
            f'/api/patient-info/{person.pk}/', payload, format='json')
        assert response.status_code == 200, response.data
    else:
        apply_patient_form_patch(person, payload)


@pytest.mark.parametrize('field,code', [
    ('condition_code_icd_10', 'E11.9'),
    ('condition_code_snomed_ct', '44054006'),
])
def test_direct_sync_clearing_title_and_adding_code_keeps_onset(type_concept, field, code):
    diabetes = _concept(9200100, 'Type 2 diabetes mellitus', '44054006')
    _approved_code(field, code, diabetes)
    person = PersonFactory()
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        write_fields={'disease'})
    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)

    unresolved = _sync_condition(
        person, _pi(disease='', **_code_fields(field, code)), date(2024, 6, 1),
        write_fields={'disease', field})

    assert unresolved == []
    row.refresh_from_db()
    assert row.is_erroneous is False
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_start_date == date(2024, 1, 1)
    assert row.condition_source_value == code
    assert row.projections.get().field_name == field
    assert not row.projections.filter(field_name='disease').exists()


@pytest.mark.parametrize('path', ['native', 'shared'])
@pytest.mark.parametrize('field,code', [
    ('condition_code_icd_10', 'E11.9'),
    ('condition_code_snomed_ct', '44054006'),
])
def test_active_paths_clear_title_and_add_code_keep_onset(
        type_concept, path, field, code):
    diabetes = _concept(9200110, 'Type 2 diabetes mellitus', '44054006')
    _approved_code(field, code, diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus')
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        write_fields={'disease'})
    original = ConditionOccurrence.objects.get(person=person, is_erroneous=False)

    _apply_condition_edit(
        path, person, {'disease': '', **_code_value(field, code)})

    rows = list(ConditionOccurrence.objects.filter(person=person, is_erroneous=False))
    assert len(rows) == 1
    row = rows[0]
    assert row.pk == original.pk
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_start_date == date(2024, 1, 1)
    assert row.condition_source_value == code
    assert set(row.projections.values_list('field_name', flat=True)) == {field}


@pytest.mark.parametrize('path', ['native', 'shared'])
@pytest.mark.parametrize('field,old_code,new_code', [
    ('condition_code_icd_10', 'E11.9', 'E11.65'),
    ('condition_code_snomed_ct', '44054006', '44054007'),
])
def test_active_paths_clear_title_and_update_code_keep_onset(
        type_concept, path, field, old_code, new_code):
    diabetes = _concept(9200120, 'Type 2 diabetes mellitus', '44054006')
    _approved_code(field, old_code, diabetes)
    _approved_code(field, new_code, diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus')
    PatientRecord.objects.filter(pk=record.pk).update(
        **{field: old_code})
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus', **_code_fields(field, old_code)),
        date(2024, 1, 1), write_fields={'disease', field})
    original = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert set(original.projections.values_list('field_name', flat=True)) == {
        'disease', field}

    _apply_condition_edit(
        path, person, {'disease': '', **_code_value(field, new_code)})

    original.refresh_from_db()
    assert original.is_erroneous is False
    assert original.condition_start_date == date(2024, 1, 1)
    assert original.condition_source_value == new_code
    assert set(original.projections.values_list('field_name', flat=True)) == {field}
    assert original.projections.get().projected_value == new_code
    assert not ConditionOccurrence.objects.filter(
        person=person, is_erroneous=False).exclude(pk=original.pk).exists()
    assert ConditionOccurrence.objects.filter(person=person).count() == 1


@pytest.mark.parametrize('path', ['native', 'shared'])
def test_active_paths_combined_title_and_code_clear_withdraw_bindings(
        type_concept, path):
    breast = _concept(9200130, 'Breast cancer', '254837009')
    diabetes = _concept(9200131, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer', condition_code_icd_10='E11.9')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        write_fields={'disease'})
    _sync_condition(
        person, _pi(icd10='E11.9'), date(2024, 1, 2),
        write_fields={'condition_code_icd_10'})
    title_row = ConditionOccurrence.objects.get(
        person=person, condition_concept_id=breast.concept_id)
    code_row = ConditionOccurrence.objects.get(
        person=person, condition_concept_id=diabetes.concept_id)

    _apply_condition_edit(path, person, {'disease': '', 'condition_code_icd_10': ''})

    title_row.refresh_from_db()
    code_row.refresh_from_db()
    assert title_row.is_erroneous is True
    assert code_row.is_erroneous is True
    assert not ConditionProjection.objects.filter(person=person).exists()
    record.refresh_from_db()
    assert not record.disease
    assert not record.condition_code_icd_10


@pytest.mark.parametrize('path', ['native', 'shared'])
def test_active_paths_combined_title_and_code_edit_withdraws_only_title_binding(
        type_concept, path):
    breast = _concept(9200140, 'Breast cancer', '254837009')
    diabetes = _concept(9200141, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    _approved_icd10('E11.65', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer', condition_code_icd_10='E11.9')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        write_fields={'disease'})
    _sync_condition(
        person, _pi(icd10='E11.9'), date(2024, 1, 2),
        write_fields={'condition_code_icd_10'})
    title_row = ConditionOccurrence.objects.get(
        person=person, condition_concept_id=breast.concept_id)
    code_row = ConditionOccurrence.objects.get(
        person=person, condition_concept_id=diabetes.concept_id)

    _apply_condition_edit(
        path, person, {'disease': 'New title', 'condition_code_icd_10': 'E11.65'})

    title_row.refresh_from_db()
    code_row.refresh_from_db()
    assert title_row.is_erroneous is True
    assert code_row.is_erroneous is False
    assert code_row.condition_start_date == date(2024, 1, 2)
    assert code_row.condition_source_value == 'E11.65'
    assert set(code_row.projections.values_list('field_name', flat=True)) == {
        'condition_code_icd_10'}
    record.refresh_from_db()
    assert record.disease == 'New title'
    assert record.condition_code_icd_10 == 'E11.65'
    assert ConditionOccurrence.objects.filter(person=person, is_erroneous=False).count() == 1


@pytest.mark.parametrize('path', ['native', 'shared'])
def test_active_paths_combined_title_replacement_keeps_role_context(
        type_concept, path):
    breast = _concept(9200195, 'Breast cancer', '254837009')
    diabetes = _concept(9200196, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Old title')
    _sync_condition(
        person, _pi(disease='Old title'), date(2024, 1, 1),
        write_fields={'disease'})
    old_title_row = ConditionOccurrence.objects.get(
        person=person, is_erroneous=False)

    _apply_condition_edit(
        path, person, {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'})

    old_title_row.refresh_from_db()
    assert old_title_row.is_erroneous is True
    code_row = ConditionOccurrence.objects.get(
        person=person, is_erroneous=False)
    assert code_row.condition_concept_id == diabetes.concept_id
    assert code_row.condition_role == 'preexisting'
    assert code_row.condition_source_value == 'E11.9'
    assert set(code_row.projections.values_list('field_name', flat=True)) == {
        'condition_code_icd_10'}
    record.refresh_from_db()
    assert record.disease == 'Breast cancer'
    assert breast.pk


def _fail_patient_provenance(monkeypatch, failures=1):
    from omop_core.services import omop_projection

    original = omop_projection._record_patient_provenance
    calls = []

    def flaky(condition, patient_user_id, **kwargs):
        calls.append(patient_user_id)
        if len(calls) <= failures:
            raise RuntimeError('simulated condition projection failure')
        return original(condition, patient_user_id, **kwargs)

    monkeypatch.setattr(
        omop_projection, '_record_patient_provenance', flaky)
    return calls


def test_failed_combined_write_withdraws_title_and_retry_keeps_context(
        type_concept, monkeypatch):
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200200, 'Breast cancer', '254837009')
    diabetes = _concept(9200201, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Old title', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Old title'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    old_title_row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=reported.concept_id)
    assert old_title_row.projections.get().field_name == 'disease'

    calls = _fail_patient_provenance(monkeypatch, failures=1)
    payload = {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'}
    authorship = {
        'type_concept_id': reported.concept_id,
        'patient_user_id': 'patient|1',
    }

    apply_patient_form_patch(
        person, payload, authorship=authorship, patient_author=True,
        changed_by='editor-1')

    old_title_row.refresh_from_db()
    assert old_title_row.is_erroneous is True
    assert not old_title_row.projections.exists()
    assert not ConditionOccurrence.objects.filter(
        person=person, is_erroneous=False).exists()
    record.refresh_from_db()
    assert record.disease == 'Breast cancer'
    assert record.condition_code_icd_10 == 'E11.9'

    apply_patient_form_patch(
        person, payload, authorship=authorship, patient_author=True,
        changed_by='editor-1')

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_role == 'preexisting'
    assert row.condition_source_value == 'E11.9'
    assert len(calls) >= 2


def test_failed_combined_same_concept_retry_preserves_title_onset(
        type_concept, monkeypatch):
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200202, 'Breast cancer', '254837009')
    diabetes = _concept(9200203, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _fail_patient_provenance(monkeypatch, failures=1)
    authorship = {
        'type_concept_id': reported.concept_id,
        'patient_user_id': 'patient|1',
    }

    apply_patient_form_patch(
        person,
        {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'},
        authorship=authorship, patient_author=True, changed_by='editor-1')

    record.refresh_from_db()
    assert record.pending_condition_onsets == {
        'condition_code_icd_10': {
            'onset': '2024-01-01',
            'type_concept_id': reported.concept_id,
            'concept_id': diabetes.concept_id,
            'revision_id': record.revisions.get(
                field='condition_code_icd_10').pk,
            'source_code': 'E11.9',
        },
    }
    from patient_portal.api.serializers import PatientRecordSerializer
    assert 'pending_condition_onsets' not in PatientRecordSerializer(record).data

    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'E11.9'}, authorship=authorship,
        patient_author=True, changed_by='editor-1')

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_role == 'preexisting'
    assert row.condition_start_date == date(2024, 1, 1)
    record.refresh_from_db()
    assert not record.pending_condition_onsets




def test_dated_retry_uses_supplied_date_not_preserved_onset(
        type_concept, monkeypatch):
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200212, 'Breast cancer', '254837009')
    diabetes = _concept(9200213, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _fail_patient_provenance(monkeypatch, failures=1)
    authorship = {
        'type_concept_id': reported.concept_id,
        'patient_user_id': 'patient|1',
    }
    apply_patient_form_patch(
        person, {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'},
        authorship=authorship, patient_author=True, changed_by='editor-1')
    record.refresh_from_db()
    assert record.pending_condition_onsets[
        'condition_code_icd_10']['onset'] == '2024-01-01'

    project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        dates={'condition_code_icd_10': date(2025, 2, 3)},
        authorship=authorship, patient_author=True)

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_start_date == date(2025, 2, 3)
    record.refresh_from_db()
    assert not record.pending_condition_onsets


def test_unresolved_combined_code_retry_preserves_title_onset(
        type_concept, monkeypatch):
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200208, 'Breast cancer', '254837009')
    diabetes = _concept(9200209, 'Type 2 diabetes mellitus', '44054006')
    mapping = _approved_icd10('E11.9', diabetes)
    mapping.status = 'proposed'
    mapping.save(update_fields=['status'])
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _fail_patient_provenance(monkeypatch, failures=0)
    authorship = {
        'type_concept_id': reported.concept_id,
        'patient_user_id': 'patient|1',
    }

    apply_patient_form_patch(
        person,
        {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'},
        authorship=authorship, patient_author=True, changed_by='editor-1')
    record.refresh_from_db()
    assert record.pending_condition_onsets[
        'condition_code_icd_10']['onset'] == '2024-01-01'
    assert not ConditionOccurrence.objects.filter(
        person=person, is_erroneous=False).exists()

    mapping.status = 'approved'
    mapping.save(update_fields=['status'])
    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'E11.9'}, authorship=authorship,
        patient_author=True, changed_by='editor-1')

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_start_date == date(2024, 1, 1)
    record.refresh_from_db()
    assert not record.pending_condition_onsets


def test_failed_combined_retry_does_not_transfer_other_concept_onset(
        type_concept, monkeypatch):
    from django.utils import timezone

    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    breast = _concept(9200204, 'Breast cancer', '254837009')
    diabetes = _concept(9200205, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    assert breast.pk
    _fail_patient_provenance(monkeypatch, failures=1)
    authorship = {
        'type_concept_id': reported.concept_id,
        'patient_user_id': 'patient|1',
    }

    apply_patient_form_patch(
        person,
        {'disease': '', 'condition_code_icd_10': 'E11.9'},
        authorship=authorship, patient_author=True, changed_by='editor-1')
    record.refresh_from_db()
    assert not record.pending_condition_onsets

    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'E11.9'}, authorship=authorship,
        patient_author=True, changed_by='editor-1')

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_start_date == timezone.localdate()
    assert row.condition_start_date != date(2024, 1, 1)


def test_failed_combined_retry_survives_a_second_failure(
        type_concept, monkeypatch):
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200206, 'Breast cancer', '254837009')
    diabetes = _concept(9200207, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _fail_patient_provenance(monkeypatch, failures=2)
    payload = {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'}
    authorship = {
        'type_concept_id': reported.concept_id,
        'patient_user_id': 'patient|1',
    }

    apply_patient_form_patch(
        person, payload, authorship=authorship, patient_author=True,
        changed_by='editor-1')
    record.refresh_from_db()
    first_metadata = record.pending_condition_onsets
    assert first_metadata['condition_code_icd_10']['onset'] == '2024-01-01'

    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'E11.9'}, authorship=authorship,
        patient_author=True, changed_by='editor-1')
    record.refresh_from_db()
    assert record.pending_condition_onsets == first_metadata
    assert not ConditionOccurrence.objects.filter(
        person=person, is_erroneous=False).exists()

    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'E11.9'}, authorship=authorship,
        patient_author=True, changed_by='editor-1')

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_start_date == date(2024, 1, 1)
    record.refresh_from_db()
    assert not record.pending_condition_onsets


def test_superseding_code_clear_expires_preserved_onset(
        type_concept, monkeypatch):
    from django.utils import timezone

    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200210, 'Breast cancer', '254837009')
    diabetes = _concept(9200211, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _fail_patient_provenance(monkeypatch, failures=1)
    authorship = {
        'type_concept_id': reported.concept_id,
        'patient_user_id': 'patient|1',
    }
    apply_patient_form_patch(
        person, {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'},
        authorship=authorship, patient_author=True, changed_by='editor-1')
    record.refresh_from_db()
    assert 'condition_code_icd_10' in record.pending_condition_onsets

    apply_patient_form_patch(
        person, {'condition_code_icd_10': ''}, authorship=authorship,
        patient_author=True, changed_by='editor-1')
    record.refresh_from_db()
    assert not record.pending_condition_onsets

    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'E11.9'}, authorship=authorship,
        patient_author=True, changed_by='editor-1')

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_start_date == timezone.localdate()
    assert row.condition_start_date != date(2024, 1, 1)


def test_retry_under_other_author_type_expires_preserved_onset(
        type_concept, monkeypatch):
    from django.utils import timezone

    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200215, 'Breast cancer', '254837009')
    diabetes = _concept(9200216, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _fail_patient_provenance(monkeypatch, failures=1)
    apply_patient_form_patch(
        person, {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'},
        authorship={
            'type_concept_id': reported.concept_id,
            'patient_user_id': 'patient|1',
        },
        patient_author=True, changed_by='editor-1')
    record.refresh_from_db()
    assert record.pending_condition_onsets[
        'condition_code_icd_10']['type_concept_id'] == reported.concept_id

    project_condition_codes(person, {'condition_code_icd_10': 'E11.9'})

    row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=CONCEPT_EHR_TYPE,
        is_erroneous=False)
    assert row.condition_start_date == timezone.localdate()
    assert row.condition_start_date != date(2024, 1, 1)
    record.refresh_from_db()
    assert not record.pending_condition_onsets


def test_retry_after_target_concept_changes_expires_preserved_onset(
        type_concept, monkeypatch):
    from django.utils import timezone

    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200225, 'Breast cancer', '254837009')
    diabetes = _concept(9200226, 'Type 2 diabetes mellitus', '44054006')
    hypertension = _concept(9200227, 'Hypertension', '38341003')
    mapping = _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _fail_patient_provenance(monkeypatch, failures=1)
    authorship = {
        'type_concept_id': reported.concept_id,
        'patient_user_id': 'patient|1',
    }
    apply_patient_form_patch(
        person, {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'},
        authorship=authorship, patient_author=True, changed_by='editor-1')

    mapping.target_concept = hypertension
    mapping.save(update_fields=['target_concept'])
    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'E11.9'}, authorship=authorship,
        patient_author=True, changed_by='editor-1')

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_concept_id == hypertension.concept_id
    assert row.condition_start_date == timezone.localdate()
    assert row.condition_start_date != date(2024, 1, 1)
    record.refresh_from_db()
    assert not record.pending_condition_onsets


def test_unresolved_retry_keeps_preserved_onset_until_resolved(
        type_concept, monkeypatch):
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200228, 'Breast cancer', '254837009')
    diabetes = _concept(9200229, 'Type 2 diabetes mellitus', '44054006')
    mapping = _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _fail_patient_provenance(monkeypatch, failures=1)
    authorship = {
        'type_concept_id': reported.concept_id,
        'patient_user_id': 'patient|1',
    }
    apply_patient_form_patch(
        person, {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'},
        authorship=authorship, patient_author=True, changed_by='editor-1')

    mapping.status = 'proposed'
    mapping.save(update_fields=['status'])
    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'E11.9'}, authorship=authorship,
        patient_author=True, changed_by='editor-1')
    record.refresh_from_db()
    assert record.pending_condition_onsets[
        'condition_code_icd_10']['onset'] == '2024-01-01'
    assert not ConditionOccurrence.objects.filter(
        person=person, is_erroneous=False).exists()

    mapping.status = 'approved'
    mapping.save(update_fields=['status'])
    apply_patient_form_patch(
        person, {'condition_code_icd_10': 'E11.9'}, authorship=authorship,
        patient_author=True, changed_by='editor-1')

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_start_date == date(2024, 1, 1)
    record.refresh_from_db()
    assert not record.pending_condition_onsets


def test_native_patch_keeps_preserved_onset_through_recompute(
        type_concept, monkeypatch):
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200235, 'Breast cancer', '254837009')
    diabetes = _concept(9200236, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus', condition_code_icd_10=None)
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    calls = _fail_patient_provenance(monkeypatch, failures=1)
    patient_api, _identity = _patient_condition_client(person)

    response = patient_api.patch(
        f'/api/patient-info/{person.pk}/',
        {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'},
        format='json')

    assert response.status_code == 200, response.data
    assert calls
    record.refresh_from_db()
    assert record.pending_condition_onsets[
        'condition_code_icd_10']['onset'] == '2024-01-01'

    retry = patient_api.patch(
        f'/api/patient-info/{person.pk}/',
        {'disease': 'Breast cancer', 'condition_code_icd_10': 'E11.9'},
        format='json')
    assert retry.status_code == 200, retry.data

    row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=reported.concept_id,
        is_erroneous=False)
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_start_date == date(2024, 1, 1)
    record.refresh_from_db()
    assert not record.pending_condition_onsets


def test_failed_combined_title_replacement_keeps_code_role_context(
        type_concept, monkeypatch):
    from omop_core.services import omop_projection

    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200220, 'Breast cancer', '254837009')
    diabetes = _concept(9200221, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    _approved_icd10('E11.65', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer', condition_code_icd_10='E11.9')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _sync_condition(
        person, _pi(disease='Breast cancer', icd10='E11.9'), date(2024, 1, 2),
        type_concept_id=reported.concept_id,
        write_fields={'condition_code_icd_10'})
    code_row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=reported.concept_id,
        condition_concept_id=diabetes.concept_id)
    assert code_row.condition_role == 'preexisting'
    title_row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=reported.concept_id,
        projections__field_name='disease')

    def fail_once(condition, patient_user_id, **kwargs):
        raise RuntimeError('simulated condition projection failure')

    monkeypatch.setattr(
        omop_projection, '_record_patient_provenance', fail_once)
    apply_patient_form_patch(
        person, {'disease': 'breast cancer', 'condition_code_icd_10': 'E11.65'},
        authorship={
            'type_concept_id': reported.concept_id,
            'patient_user_id': 'patient|1',
        },
        patient_author=True, changed_by='editor-1')

    title_row.refresh_from_db()
    code_row.refresh_from_db()
    assert title_row.is_erroneous is True
    assert code_row.is_erroneous is False
    assert code_row.condition_role == 'preexisting'
    assert code_row.condition_source_value == 'E11.9'


def test_failed_combined_title_clear_keeps_shared_code_binding_active(
        type_concept, monkeypatch):
    from omop_core.services import omop_projection

    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    diabetes = _concept(9200230, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    _approved_snomed('44054006', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus',
        condition_code_snomed_ct='44054006')
    _sync_condition(
        person,
        _pi(disease='Type 2 diabetes mellitus', snomed='44054006'),
        date(2024, 1, 1), type_concept_id=reported.concept_id,
        write_fields={'disease', 'condition_code_snomed_ct'})
    row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=reported.concept_id,
        is_erroneous=False)
    assert set(row.projections.values_list('field_name', flat=True)) == {
        'disease', 'condition_code_snomed_ct'}

    def fail_once(condition, patient_user_id, **kwargs):
        raise RuntimeError('simulated condition projection failure')

    monkeypatch.setattr(
        omop_projection, '_record_patient_provenance', fail_once)
    apply_patient_form_patch(
        person, {'disease': '', 'condition_code_icd_10': 'E11.9'},
        authorship={
            'type_concept_id': reported.concept_id,
            'patient_user_id': 'patient|1',
        },
        patient_author=True, changed_by='editor-1')

    row.refresh_from_db()
    assert row.is_erroneous is False
    assert set(row.projections.values_list('field_name', flat=True)) == {
        'condition_code_snomed_ct'}
    assert row.codings.get().source_code == '44054006'


def test_raised_condition_projection_failure_still_withdraws_title(
        type_concept, monkeypatch):
    from omop_core.services import omop_write_service

    _concept(9200240, 'Breast cancer', '254837009')
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        write_fields={'disease'})
    title_row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)

    original = omop_write_service._sync_condition
    calls = []

    def raise_once(*args, **kwargs):
        if not calls:
            calls.append(1)
            raise RuntimeError('pre-savepoint condition failure')
        return original(*args, **kwargs)

    monkeypatch.setattr(
        omop_write_service, '_sync_condition', raise_once)
    apply_patient_form_patch(
        person, {'disease': 'Other title', 'condition_code_icd_10': 'E11.9'},
        changed_by='editor-1')

    title_row.refresh_from_db()
    assert title_row.is_erroneous is True
    assert not title_row.projections.exists()
    record.refresh_from_db()
    assert record.disease == 'Other title'
    assert record.condition_code_icd_10 == 'E11.9'


def test_failed_compensation_retries_without_context_when_title_lookup_fails(
        type_concept, monkeypatch):
    from omop_core.services import omop_write_service

    _concept(9200260, 'Breast cancer', '254837009')
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        write_fields={'disease'})
    title_row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    original_resolve = omop_write_service._resolve_disease_concept

    def fail_resolve(disease, type_concept):
        if disease:
            raise RuntimeError('concept lookup unavailable')
        return original_resolve(disease, type_concept)

    monkeypatch.setattr(
        omop_write_service, '_resolve_disease_concept', fail_resolve)
    apply_patient_form_patch(
        person, {'disease': 'Other title', 'condition_code_icd_10': 'E11.9'},
        changed_by='editor-1')

    title_row.refresh_from_db()
    assert title_row.is_erroneous is True
    assert not title_row.projections.exists()
    record.refresh_from_db()
    assert record.disease == 'Other title'
    assert record.condition_code_icd_10 == 'E11.9'


def test_failed_combined_title_replacement_keeps_unchanged_code_context(
        type_concept, monkeypatch):
    from omop_core.services import omop_projection

    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200270, 'Breast cancer', '254837009')
    diabetes = _concept(9200271, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    _approved_icd10('E11.65', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer', condition_code_icd_10='E11.9',
        condition_code_snomed_ct='254837009')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    _sync_condition(
        person, _pi(disease='', icd10='E11.9', snomed='254837009'),
        date(2024, 1, 2), type_concept_id=reported.concept_id,
        write_fields={'condition_code_icd_10'})
    code_row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=reported.concept_id,
        condition_concept_id=diabetes.concept_id)
    assert code_row.condition_role == 'preexisting'
    title_row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=reported.concept_id,
        projections__field_name='disease')

    def fail_once(condition, patient_user_id, **kwargs):
        raise RuntimeError('simulated condition projection failure')

    monkeypatch.setattr(
        omop_projection, '_record_patient_provenance', fail_once)
    apply_patient_form_patch(
        person, {'disease': 'Other title', 'condition_code_icd_10': 'E11.65'},
        authorship={
            'type_concept_id': reported.concept_id,
            'patient_user_id': 'patient|1',
        },
        patient_author=True, changed_by='editor-1')

    title_row.refresh_from_db()
    code_row.refresh_from_db()
    assert title_row.is_erroneous is True
    assert code_row.is_erroneous is False
    assert code_row.condition_role == 'preexisting'
    assert code_row.condition_source_value == 'E11.9'


def test_failed_compensation_does_not_roll_back_patient_record_edit(
        type_concept, monkeypatch):
    from omop_core.services import condition_codes, omop_write_service

    _concept(9200250, 'Breast cancer', '254837009')
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        write_fields={'disease'})

    def fail_projection(*args, **kwargs):
        raise RuntimeError('condition writer unavailable')

    def broken_withdrawal(*args, **kwargs):
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1 / 0')

    monkeypatch.setattr(
        omop_write_service, '_sync_condition', fail_projection)
    monkeypatch.setattr(
        condition_codes, 'withdraw_disease_projection', broken_withdrawal)
    apply_patient_form_patch(
        person, {'disease': 'Other title', 'condition_code_icd_10': 'E11.9'},
        changed_by='editor-1')

    record.refresh_from_db()
    assert record.disease == 'Other title'
    assert record.condition_code_icd_10 == 'E11.9'


@pytest.mark.parametrize('path', ['native', 'shared'])
def test_title_binding_withdrawal_is_author_scoped(type_concept, path):
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    _concept(9200150, 'Breast cancer', '254837009')
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast cancer')
    _sync_condition(
        person, _pi(disease='Breast cancer'), date(2024, 1, 1),
        write_fields={'disease'})
    ehr_row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)

    if path == 'native':
        patient_api, _identity = _patient_condition_client(person)
        response = patient_api.patch(
            f'/api/patient-info/{person.pk}/', {'disease': 'Patient title'},
            format='json')
        assert response.status_code == 200, response.data
    else:
        apply_patient_form_patch(
            person, {'disease': 'Patient title'},
            authorship={'type_concept_id': reported.concept_id}, patient_author=True)

    ehr_row.refresh_from_db()
    assert ehr_row.is_erroneous is False
    assert ehr_row.projections.get(field_name='disease').type_concept_id == CONCEPT_EHR_TYPE
    PatientRecord.objects.filter(pk=record.pk).update(disease='Patient title')

    _sync_condition(
        person, _pi(disease='Patient title'), date(2024, 1, 2),
        type_concept_id=reported.concept_id, write_fields={'disease'})
    patient_row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=reported.concept_id,
        is_erroneous=False)

    if path == 'native':
        staff_api = _staff_condition_client(email='condition-followup-staff-author@example.test')
        response = staff_api.patch(
            f'/api/patient-info/{person.pk}/', {'disease': ''}, format='json')
        assert response.status_code == 200, response.data
    else:
        apply_patient_form_patch(person, {'disease': ''})

    patient_row.refresh_from_db()
    assert patient_row.is_erroneous is False
    assert patient_row.projections.filter(
        field_name='disease', type_concept_id=reported.concept_id).exists()
    ehr_row.refresh_from_db()
    assert ehr_row.is_erroneous is True
    assert not ehr_row.projections.filter(field_name='disease').exists()


@pytest.mark.parametrize('path', ['native', 'shared'])
def test_code_binding_withdrawal_is_author_scoped(type_concept, path):
    reported = _concept(
        CONCEPT_PATIENT_REPORTED_TYPE, 'Patient self-report', '32865',
        vocabulary_id='Type Concept', domain_id='Type Concept')
    diabetes = _concept(9200190, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    _approved_icd10('E11.65', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease=None, condition_code_icd_10='E11.9')
    project_condition_codes(
        person, {'condition_code_icd_10': 'E11.9'},
        authorship={'type_concept_id': reported.concept_id})
    patient_row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=reported.concept_id)

    _apply_condition_edit(path, person, {'condition_code_icd_10': ''})

    patient_row.refresh_from_db()
    assert patient_row.is_erroneous is False
    assert patient_row.projections.filter(
        field_name='condition_code_icd_10', type_concept_id=reported.concept_id).exists()

    PatientRecord.objects.filter(pk=record.pk).update(
        condition_code_icd_10='E11.9')
    project_condition_codes(person, {'condition_code_icd_10': 'E11.9'})
    ehr_row = ConditionOccurrence.objects.get(
        person=person, condition_type_concept_id=CONCEPT_EHR_TYPE)

    if path == 'native':
        patient_api, _identity = _patient_condition_client(
            person, email='condition-followup-patient-code@example.test')
        response = patient_api.patch(
            f'/api/patient-info/{person.pk}/',
            {'condition_code_icd_10': 'E11.65'}, format='json')
        assert response.status_code == 200, response.data
    else:
        apply_patient_form_patch(
            person, {'condition_code_icd_10': 'E11.65'},
            authorship={'type_concept_id': reported.concept_id}, patient_author=True)

    ehr_row.refresh_from_db()
    assert ehr_row.is_erroneous is False
    assert ehr_row.condition_source_value == 'E11.9'
    assert ehr_row.projections.filter(
        field_name='condition_code_icd_10', type_concept_id=CONCEPT_EHR_TYPE).exists()
    patient_row.refresh_from_db()
    assert patient_row.is_erroneous is False
    assert patient_row.condition_source_value == 'E11.65'
    assert patient_row.projections.get().projected_value == 'E11.65'


@pytest.mark.parametrize('path', ['native', 'shared'])
def test_combined_edit_does_not_adopt_imported_title_row(type_concept, path):
    from omop_core.signals import suppress_patient_record_refresh

    diabetes = _concept(9200160, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus')
    with suppress_patient_record_refresh():
        imported = ConditionOccurrence.objects.create(
            condition_occurrence_id=9920001, person=person,
            condition_concept=diabetes, condition_start_date=date(2019, 1, 1),
            condition_type_concept=type_concept,
            condition_source_value='Type 2 diabetes mellitus',
        )

    _apply_condition_edit(path, person, {'disease': '', 'condition_code_icd_10': 'E11.9'})

    imported.refresh_from_db()
    assert imported.is_erroneous is False
    assert imported.condition_source_value == 'Type 2 diabetes mellitus'
    assert not imported.projections.exists()
    assert not imported.codings.exists()
    code_row = ConditionOccurrence.objects.exclude(pk=imported.pk).get(
        person=person, is_erroneous=False)
    assert code_row.condition_concept_id == diabetes.concept_id
    assert code_row.condition_source_value == 'E11.9'
    assert code_row.projections.get().field_name == 'condition_code_icd_10'


@pytest.mark.parametrize('path', ['native', 'shared'])
def test_retired_title_row_is_not_reused_by_later_code_add(type_concept, path):
    diabetes = _concept(9200170, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Type 2 diabetes mellitus')
    _sync_condition(
        person, _pi(disease='Type 2 diabetes mellitus'), date(2024, 1, 1),
        write_fields={'disease'})
    old = ConditionOccurrence.objects.get(person=person, is_erroneous=False)

    _apply_condition_edit(path, person, {'disease': ''})
    old.refresh_from_db()
    assert old.is_erroneous is True

    _apply_condition_edit(path, person, {'condition_code_icd_10': 'E11.9'})

    old.refresh_from_db()
    assert old.is_erroneous is True
    new = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert new.pk != old.pk
    assert new.condition_concept_id == diabetes.concept_id
    assert new.projections.get().field_name == 'condition_code_icd_10'


def test_recorded_title_context_uses_canonical_synonym(type_concept):
    from omop_core.models import RecordRevision

    diabetes = _concept(9200180, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast Cancer', condition_code_icd_10='E11.9')
    RecordRevision.objects.create(
        patient_record=record, field='disease',
        new_value='  Carcinoma of breast  ', changed_by='patient')

    project_condition_codes(person, {'condition_code_icd_10': 'E11.9'})

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_concept_id == diabetes.concept_id
    assert row.condition_role == 'preexisting'


def test_recorded_title_context_keeps_unrelated_revision_historical(type_concept):
    from omop_core.models import RecordRevision

    diabetes = _concept(9200181, 'Type 2 diabetes mellitus', '44054006')
    _approved_icd10('E11.9', diabetes)
    person = PersonFactory()
    record = PatientRecordFactory(
        person=person, organization=OrganizationFactory(),
        disease='Breast Cancer', condition_code_icd_10='E11.9')
    RecordRevision.objects.create(
        patient_record=record, field='disease',
        new_value='Multiple Myeloma', changed_by='patient')

    project_condition_codes(person, {'condition_code_icd_10': 'E11.9'})

    row = ConditionOccurrence.objects.get(person=person, is_erroneous=False)
    assert row.condition_role == 'secondary'
