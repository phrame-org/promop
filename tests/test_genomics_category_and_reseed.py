"""An explicit finding category wins, and re-seeding keeps curator state (#2489, #1311)."""
import pytest
from django.core.management import call_command

from omop_core.models import FieldConceptMapping
from omop_core.services.genomics_features import is_gene_level


@pytest.mark.parametrize('variant', ['exon 19 deletion', 'EGFR exon 20 insertion/duplication +2',
                                     'BRCA1 rearrangement'])
def test_an_explicit_sequence_variant_category_wins_over_the_text_heuristic(variant):
    """The docstring says explicit type and category win; only a structural
    category did, so a categorised sequence variant whose text reads
    structural lost its gene identity (#2489)."""
    finding = {'gene': 'EGFR', 'feature_type': 'Gene', 'variant': variant}
    assert is_gene_level({**finding, 'finding_category': 'Sequence variant'}) is True
    # Without a category the heuristic still decides, as before.
    assert is_gene_level(finding) is False
    # A non-gene catalog marker still wins over the category.
    assert is_gene_level({**finding, 'finding_category': 'Sequence variant'},
                         marker={'kind': 'structural'}) is False


@pytest.mark.django_db
def test_priority_parent_seeding_preserves_curator_state():
    """#1311: re-seeding never overwrites a reviewed priority parent recipe."""
    call_command('seed_genomics_catalog')
    row = FieldConceptMapping.objects.get(field_name='genomics_brca1')
    FieldConceptMapping.objects.filter(pk=row.pk).update(
        status='rejected', source_value='curated:brca1', notes='Reviewed by curator')
    before = FieldConceptMapping.objects.filter(pk=row.pk).values().get()

    call_command('seed_genomics_catalog')

    assert FieldConceptMapping.objects.filter(pk=row.pk).values().get() == before
