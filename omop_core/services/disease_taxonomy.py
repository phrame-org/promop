"""The reviewed per-name targets behind the exact disease resolvers (#3098).

The Phase 1 crosswalk (``docs/disease_taxonomy_crosswalk.csv``, #3064, with the
dispositions in ``docs/disease_taxonomy_code_dispositions.md``, #3133) gives
every seeded spelling a disposition. Until Phase 2 seeds ``DiseaseAlias`` rows,
a legacy ``DiseaseCategoryMapping`` row may promote a name only when the
crosswalk names an explicit target for it:

* therapy and outcomes resolve a reviewed diagnosis target (``dx-*``) to its
  proposed ``Disease.code``;
* relevance and explicit ``writable-fields/?disease=`` reads resolve a
  reviewed category target: the legacy category for the six existing diseases,
  the taxonomy category for a new diagnosis, or an installation category
  (``PC``, ``LEU``) from the crosswalk.

Context-only history/risk names, ``needs_review`` names and unreviewed
spellings have no target and never promote. This table records the reviewed
Phase 1 disposition; it is not a clinical sign-off (#3097 owns approval of the
crosswalk rows), and Phase 2 replaces it with the seeded aliases.
"""
from __future__ import annotations


def normalise_name(value) -> str:
    return ' '.join(str(value or '').strip().casefold().split())


#: Reviewed source spelling (normalised) -> diagnosis target (dx-*).
DIAGNOSIS_TARGETS = {
    'al amyloidosis': 'dx-al',
    'asymptomatic multiple myeloma': 'dx-smm',
    'b-cell chronic lymphocytic leukemia variant': 'dx-cll',
    'b-cell lymphoma (clinical)': 'dx-bcl-nos',
    'b-cell lymphoma, unspecified': 'dx-bcl-nos',
    'bc': 'dx-breast',
    'bl': 'dx-bl',
    'breast cancer': 'dx-breast',
    'breast cancer (disorder)': 'dx-breast',
    'burkitt lymphoma': 'dx-bl',
    'carcinoma of breast': 'dx-breast',
    'carcinoma of breast (disorder)': 'dx-breast',
    'chronic lymphocytic leukemia': 'dx-cll',
    'chronic lymphocytic leukemia (disorder)': 'dx-cll',
    'chronic lymphocytic leukemia of b-cell type not having achieved remission': 'dx-cll',
    'chronic lymphoid leukemia in remission': 'dx-cll',
    'chronic lymphoid leukemia, disease': 'dx-cll',
    'cll': 'dx-cll',
    'diffuse large b-cell lymphoma': 'dx-dlbcl',
    'dlbcl': 'dx-dlbcl',
    'ductal carcinoma in situ of breast': 'dx-breast',
    'ductal carcinoma in situ of left breast': 'dx-breast',
    'ductal carcinoma in situ of right breast': 'dx-breast',
    'dx-al': 'dx-al',
    'dx-bcl-nos': 'dx-bcl-nos',
    'dx-bcl-oth': 'dx-bcl-oth',
    'dx-bl': 'dx-bl',
    'dx-breast': 'dx-breast',
    'dx-cll': 'dx-cll',
    'dx-dlbcl': 'dx-dlbcl',
    'dx-emp': 'dx-emp',
    'dx-fl': 'dx-fl',
    'dx-flbcl': 'dx-flbcl',
    'dx-hgbl': 'dx-hgbl',
    'dx-lbcl': 'dx-lbcl',
    'dx-lpl': 'dx-lpl',
    'dx-mbl': 'dx-mbl',
    'dx-mcl': 'dx-mcl',
    'dx-mgus': 'dx-mgus',
    'dx-mm': 'dx-mm',
    'dx-mzl': 'dx-mzl',
    'dx-pcl': 'dx-pcl',
    'dx-pcn': 'dx-pcn',
    'dx-pmbcl': 'dx-pmbcl',
    'dx-poems': 'dx-poems',
    'dx-sbp': 'dx-sbp',
    'dx-sll': 'dx-sll',
    'dx-smm': 'dx-smm',
    'er|erbb2 breast cancer': 'dx-breast',
    'er|erbb2 breast cancer (disorder)': 'dx-breast',
    'extramedullary plasmacytoma': 'dx-emp',
    'extranodal marginal zone b-cell lymphoma of mucosa-associated lymphoid tissue (malt-lymphoma)': 'dx-mzl',
    'extranodal marginal zone b-cell lymphoma of mucosa-associated lymphoid tissue [malt-lymphoma] not having achieved remission': 'dx-mzl',
    'fl': 'dx-fl',
    'flbcl': 'dx-flbcl',
    'follicular large b-cell lymphoma': 'dx-flbcl',
    'follicular lymphoma': 'dx-fl',
    'follicular lymphoma (disorder)': 'dx-fl',
    'follicular lymphoma grade 3a': 'dx-fl',
    'follicular lymphoma grade i, extranodal and solid organ sites': 'dx-fl',
    'follicular lymphoma grade i, lymph nodes of head, face, and neck': 'dx-fl',
    'follicular lymphoma grade iiia, lymph nodes of head, face, and neck': 'dx-fl',
    'follicular lymphoma, unspecified, lymph nodes of inguinal region and lower limb': 'dx-fl',
    "follicular non-hodgkin's lymphoma diffuse follicle center sub-type grade 1": 'dx-fl',
    "follicular non-hodgkin's lymphoma of lymph nodes of multiple sites": 'dx-fl',
    "follicular non-hodgkin's lymphoma, mixed small cleaved cell and large cell (clinical)": 'dx-fl',
    "follicular non-hodgkin's lymphoma, small cleaved cell (clinical)": 'dx-fl',
    'hgbl': 'dx-hgbl',
    'high-grade b-cell lymphoma': 'dx-hgbl',
    'iga myeloma': 'dx-mm',
    'igg myeloma': 'dx-mm',
    'immunoglobulin d myeloma': 'dx-mm',
    'indolent multiple myeloma': 'dx-mm',
    'infiltrating duct carcinoma of breast': 'dx-breast',
    'infiltrating duct carcinoma of right breast': 'dx-breast',
    'infiltrating lobular carcinoma of breast': 'dx-breast',
    'inflammatory carcinoma of breast': 'dx-breast',
    'kappa light chain myeloma': 'dx-mm',
    'lambda light chain myeloma': 'dx-mm',
    'large b-cell lymphoma, unspecified': 'dx-lbcl',
    'lbcl': 'dx-lbcl',
    'light chain myeloma': 'dx-mm',
    'lobular carcinoma in situ of breast': 'dx-breast',
    'lobular carcinoma in situ of left breast': 'dx-breast',
    'lobular carcinoma in situ of right breast': 'dx-breast',
    'lpl': 'dx-lpl',
    'lymphoplasmacytic lymphoma': 'dx-lpl',
    'malignant lymphoma - lymphoplasmacytic': 'dx-lpl',
    'malignant lymphoma - small lymphocytic': 'dx-sll',
    'malignant neoplasm of breast': 'dx-breast',
    'malignant neoplasm of breast (disorder)': 'dx-breast',
    'malignant neoplasm of female breast': 'dx-breast',
    'malignant neoplasm of lower outer quadrant of breast': 'dx-breast',
    'malignant neoplasm of overlapping sites of breast': 'dx-breast',
    'malignant neoplasm of upper outer quadrant of breast': 'dx-breast',
    'malignant tumor of breast': 'dx-breast',
    'mantle cell lymphoma': 'dx-mcl',
    'mantle cell lymphoma (disorder)': 'dx-mcl',
    'mantle cell lymphoma of lymph nodes of multiple sites': 'dx-mcl',
    'marginal zone lymphoma': 'dx-mzl',
    'mbl': 'dx-mbl',
    'mcl': 'dx-mcl',
    'mgus': 'dx-mgus',
    'mm': 'dx-mm',
    'monoclonal b-cell lymphocytosis chronic lymphocytic leukemia-type': 'dx-mbl',
    'monoclonal b-cell lymphocytosis, cll-type': 'dx-mbl',
    'monoclonal gammopathy of undetermined significance': 'dx-mgus',
    'multiple myeloma': 'dx-mm',
    'multiple myeloma (disorder)': 'dx-mm',
    'multiple myeloma in relapse': 'dx-mm',
    'multiple myeloma in remission': 'dx-mm',
    'multiple myeloma not having achieved remission': 'dx-mm',
    'myeloma': 'dx-mm',
    'myeloma (disorder)': 'dx-mm',
    'myeloma-associated amyloidosis': 'dx-al',
    'mzl': 'dx-mzl',
    'non-secretory myeloma': 'dx-mm',
    'osteosclerotic myeloma': 'dx-poems',
    'other specified b-cell lymphoma': 'dx-bcl-oth',
    'pcl': 'dx-pcl',
    'pediatric follicular lymphoma': 'dx-fl',
    'plasma cell leukemia': 'dx-pcl',
    'plasma cell leukemia in remission': 'dx-pcl',
    'plasma cell myeloma': 'dx-mm',
    'plasma cell myeloma/plasmacytoma': 'dx-mm',
    'plasma cell neoplasm': 'dx-pcn',
    'plasma cell neoplasm, unspecified': 'dx-pcn',
    'pmbcl': 'dx-pmbcl',
    'poems syndrome': 'dx-poems',
    'primary malignant neoplasm of breast': 'dx-breast',
    'primary malignant neoplasm of female left breast': 'dx-breast',
    'primary malignant neoplasm of lower inner quadrant of breast': 'dx-breast',
    'primary malignant neoplasm of upper inner quadrant of breast': 'dx-breast',
    'primary malignant neoplasm of upper outer quadrant of breast': 'dx-breast',
    'primary mediastinal large b-cell lymphoma': 'dx-pmbcl',
    'relapse multiple myeloma': 'dx-mm',
    'sll': 'dx-sll',
    'small lymphocytic lymphoma': 'dx-sll',
    'smm': 'dx-smm',
    'smoldering multiple myeloma': 'dx-smm',
    'smoldering myeloma': 'dx-smm',
    'solitary bone plasmacytoma': 'dx-sbp',
    'solitary osseous myeloma': 'dx-sbp',
    'waldenstrom macroglobulinemia': 'dx-lpl',
}

#: Proposed Disease.code for each taxonomy diagnosis target (docs/disease_taxonomy_codes.csv).
TAXONOMY_DISEASE_CODES = {
    'dx-al': 'C158963',
    'dx-bcl-nos': 'LOCAL-BCL-NOS',
    'dx-bcl-oth': 'LOCAL-BCL-OTHER',
    'dx-bl': 'C2912',
    'dx-breast': 'C9335',
    'dx-cll': 'C2987',
    'dx-dlbcl': 'DLBCL',
    'dx-emp': 'C4002',
    'dx-fl': 'C3209',
    'dx-flbcl': 'C7192',
    'dx-hgbl': 'C138211',
    'dx-lbcl': 'LOCAL-LBCL-NOS',
    'dx-lpl': 'C3212',
    'dx-mbl': 'C199373',
    'dx-mcl': 'MCL',
    'dx-mgus': 'C3996',
    'dx-mm': 'C3242',
    'dx-mzl': 'C4341',
    'dx-pcl': 'C3180',
    'dx-pcn': 'LOCAL-PCN-NOS',
    'dx-pmbcl': 'C9280',
    'dx-poems': 'C80303',
    'dx-sbp': 'C7812',
    'dx-sll': 'C7540',
    'dx-smm': 'C7149',
}

#: Relevance category target for each diagnosis target.
TAXONOMY_CATEGORY_TARGETS = {
    'dx-al': 'PCD',
    'dx-bcl-nos': 'BCL',
    'dx-bcl-oth': 'BCL',
    'dx-bl': 'BCL',
    'dx-breast': 'BC',
    'dx-cll': 'CLL',
    'dx-dlbcl': 'DLBCL',
    'dx-emp': 'PCD',
    'dx-fl': 'FL',
    'dx-flbcl': 'BCL',
    'dx-hgbl': 'BCL',
    'dx-lbcl': 'BCL',
    'dx-lpl': 'BCL',
    'dx-mbl': 'CLLR',
    'dx-mcl': 'MCL',
    'dx-mgus': 'PCD',
    'dx-mm': 'MM',
    'dx-mzl': 'BCL',
    'dx-pcl': 'PCD',
    'dx-pcn': 'PCD',
    'dx-pmbcl': 'BCL',
    'dx-poems': 'PCD',
    'dx-sbp': 'PCD',
    'dx-sll': 'CLLR',
    'dx-smm': 'PCD',
}

#: Reviewed installation-category names: relevance supports the category, no dx-* catalog.
INSTALLATION_CATEGORY_TARGETS = {
    'acute lymphoid leukemia': 'LEU',
    'acute myeloid leukemia in remission': 'LEU',
    'acute myeloid leukemia, disease': 'LEU',
    'malignant neoplasm of prostate': 'PC',
    'prostate cancer': 'PC',
}

#: The six category codes that existed before the taxonomy split.
LEGACY_CATEGORY_TARGETS = frozenset({'BC', 'MM', 'FL', 'CLL', 'MCL', 'DLBCL'})


def diagnosis_target(value) -> str | None:
    """The reviewed ``dx-*`` target for a spelling, or ``None``."""
    return DIAGNOSIS_TARGETS.get(normalise_name(value))


def target_disease_code(value) -> str | None:
    """The proposed catalog code for a reviewed diagnosis spelling, or ``None``."""
    target = diagnosis_target(value)
    return TAXONOMY_DISEASE_CODES.get(target) if target else None


def category_target(value) -> str | None:
    """The reviewed relevance/writable-fields category target for a spelling.

    Diagnosis spellings use their diagnosis target's category; installation
    categories from the crosswalk (``PC``, ``LEU``) name their own category
    without a ``dx-*``. Context-only, ``needs_review`` and unreviewed names
    return ``None``.
    """
    target = diagnosis_target(value)
    if target:
        return TAXONOMY_CATEGORY_TARGETS.get(target)
    return INSTALLATION_CATEGORY_TARGETS.get(normalise_name(value))
