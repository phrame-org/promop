"""Two LOT resolver ids pointed at the wrong concepts (#2764).

35101486 is the HemOnc Brand Name "Biomox" (amoxicillin), not AC; 35806066 is a
"Pd" regimen retired in 2022, whose 'Maps to' target is 42542407. Both were
found by ``audit_regimen_vocabulary`` against the promop-staging vocabulary.
"""
from omop_core.services.lot_regimens import get_regimen_concept_id, get_regimen_concept_id_by_name
from omop_core.services.regimen_vocabulary_audit import declared_regimen_targets

AC = 35804199   # Cyclophosphamide and Doxorubicin (AC)
PD = 42542407   # Pomalidomide and Dexamethasone (Pd)
WRONG = {35101486, 35806066}


def test_cyclophosphamide_and_doxorubicin_resolve_to_ac():
    assert get_regimen_concept_id({'doxorubicin', 'cyclophosphamide'}) == AC


def test_pomalidomide_and_dexamethasone_resolve_to_the_live_pd():
    assert get_regimen_concept_id({'pomalidomide', 'dexamethasone'}) == PD
    assert get_regimen_concept_id_by_name('Pd') == PD
    assert get_regimen_concept_id_by_name('PomDex') == PD


def test_no_resolver_returns_either_wrong_id():
    assert not WRONG & declared_regimen_targets().keys()
