"""Four LOT resolver ids pointed at the wrong concepts (#2764).

35101486 is the HemOnc Brand Name "Biomox" (amoxicillin), not AC; 35806066 is a
"Pd" regimen retired in 2022, whose 'Maps to' target is 42542407; 35803441 is
"HAM", not FCR; 35804254 is "Cyclophosphamide and Non-pegylated liposomal
doxorubicin (MC)", not docetaxel + pertuzumab + trastuzumab. Found against the
promop-staging vocabulary: the first two by ``audit_regimen_vocabulary``, the
last two by comparing each regimen's components with its table key.
"""
from omop_core.services.lot_regimens import get_regimen_concept_id, get_regimen_concept_id_by_name
from omop_core.services.regimen_vocabulary_audit import declared_regimen_targets

AC = 35804199   # Cyclophosphamide and Doxorubicin (AC)
PD = 42542407   # Pomalidomide and Dexamethasone (Pd)
FCR = 35803621
THP_DOCETAXEL = 35804217
WRONG = {35101486, 35806066, 35803441, 35804254}


def test_cyclophosphamide_and_doxorubicin_resolve_to_ac():
    assert get_regimen_concept_id({'doxorubicin', 'cyclophosphamide'}) == AC


def test_pomalidomide_and_dexamethasone_resolve_to_the_live_pd():
    assert get_regimen_concept_id({'pomalidomide', 'dexamethasone'}) == PD
    assert get_regimen_concept_id_by_name('Pd') == PD
    assert get_regimen_concept_id_by_name('PomDex') == PD


def test_no_resolver_returns_a_wrong_id():
    assert not WRONG & declared_regimen_targets().keys()


def test_fludarabine_cyclophosphamide_rituximab_resolve_to_fcr():
    assert get_regimen_concept_id({'fludarabine', 'cyclophosphamide', 'rituximab'}) == FCR


def test_docetaxel_pertuzumab_trastuzumab_resolve_to_thp():
    assert get_regimen_concept_id({'docetaxel', 'pertuzumab', 'trastuzumab'}) == THP_DOCETAXEL


def test_the_breast_cancer_generator_emits_no_wrong_id():
    from omop_core.management.commands.generate_synthea_bc import _BC_2L_PLANS, _BC_REGIMEN_PLANS

    plans = [p for stage in _BC_REGIMEN_PLANS.values() for p in stage] + list(_BC_2L_PLANS)
    assert not WRONG & {p['hemonc_id'] for p in plans}
