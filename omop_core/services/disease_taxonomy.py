"""What the 25-disease list changes about the legacy category aliases (#3098).

``MM``, ``FL`` and ``CLL`` are split into finer diagnoses (SMM, MGUS, PCL,
FLBCL, MBL, ...). A name the legacy ``DiseaseCategoryMapping`` files under one
of them is therefore a subtype, not evidence for the parent: it gets no parent
catalog or relevance set until Phase 2 gives it its own
``Disease``/``DiseaseAlias`` row. The Disease tab's field profile still follows
the legacy category until Phase 4 rewrites the scopes.
"""

UNSAFE_CATEGORY_PROMOTIONS = frozenset({'MM', 'FL', 'CLL'})
