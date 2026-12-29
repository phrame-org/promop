"""The combined pregnancy/lactation answer is computed, and stays uncompounded (#2343, #3065).

It used to be an authored boolean with an inactive formula
``@not(pregnancy_test_result)``. Since #3065 it is computed from the two
independent self-assessments; a stored formula must still never be allowed to
turn an unasked question into a negative answer.
"""
import pytest
from django.db import IntegrityError, transaction

from omop_core.models import FieldFormula
from omop_core.services import pregnancy_status
from omop_core.services.write_descriptor import build_writable_field_descriptor

pytestmark = pytest.mark.django_db

FIELD = pregnancy_status.COMBINED_FIELD


def test_the_seeded_formula_is_inactive():
    row = FieldFormula.objects.filter(field_name=FIELD).first()
    if row is None:
        # pytest.ini runs with --no-migrations, so data migrations (0167/0168)
        # do not seed this row; the Django runner applies them and runs this.
        pytest.skip('seed data migrations do not run under --no-migrations')
    assert row.is_active is False


def test_an_active_formula_for_the_field_is_refused():
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            FieldFormula.objects.create(
                field_name=FIELD,
                formula='@not(pregnancy_test_result)',
                is_active=True,
            )


def test_the_descriptor_reports_the_answer_as_computed():
    entry = build_writable_field_descriptor()[FIELD]

    assert entry['kind'] == 'computed'
    assert entry['writable'] is False
    assert entry['inputs'] == [
        pregnancy_status.PREGNANCY_STATUS_FIELD,
        pregnancy_status.BREASTFEEDING_STATUS_FIELD,
    ]
    assert entry['value_kind'] == 'boolean'
    assert entry['tri_state'] is True
