"""
Management command: benchmark_eligibility_search

Times a 20-criterion eligibility search over every patient in the database:
which patients meet all 20 criteria. This is the cohort search the join-count
comparison describes, where benchmark_trial_eligibility times a narrower thing,
the fetch of 20 fields for one patient at a time.

The same search is run three ways, and each must return the same patients:

    projection       one statement on patient_record, 20 column predicates
    raw_correlated   one statement on the OMOP tables, each criterion a
                     correlated subquery (the newest row per patient and code)
    raw_set_based    the OMOP tables again, each source table read once for
                     every patient and the newest row per patient kept, then
                     joined: what a tuned analyst query looks like

The criteria are those of a relapsed multiple myeloma screen. Sixteen are the
fields benchmark_trial_eligibility reads that a myeloma cohort populates; four
come from the tables that benchmark does not reach: lines of therapy (episode,
episode_event, drug_exposure), a prior drug (the same tables and
concept_relationship), a prior procedure (procedure_occurrence) and a composite
indicator (the stated CRAB observation).

The raw statements follow the derivation's rules as far as this cohort reaches
them. They leave out: the choice of a primary cancer among several, the IMWG
fallback for CRAB when no answer is stated, a regimen named by concept rather
than by its drugs, and lines filed under a second cancer. A patient who needs
one of those shows as a difference between the result sets, which the command
reports and exits non-zero on. Conditions and procedures are read whether or
not they are flagged entered in error, as the derivation reads them; rows a
proposed mapping produced (a confidence on the row) are read by neither path.

Four more places where the raw statements are simpler than the derivation: a
lab is read from its mass codes as stored, with no unit conversion and without
the molar codes (2000-8, 14682-9, 59260-0);
ECOG and Karnofsky are read from observation alone (the derivation also reads
a measurement row); a blood count's unit is read from unit_source_value, not
from a UCUM unit_concept; and age is computed from current_date, where the
projection holds the age as of its last derivation, so a birthday since then
moves a patient at the limit.

The command stops with an error, and prints no figure, when the statements
disagree, when no patient meets the criteria (statements that return nobody
agree without being compared), or when the database lacks the two concept ids
the prior-treatment criteria name. It refuses a database that is not a
benchmark or test database on this machine unless --allow-remote is given.

Timing is of execute plus fetch, through one database cursor, with the three
statements in a new random order on every pass and one untimed pass first.
Nothing is written.

Usage:
    python manage.py benchmark_eligibility_search --repeat 7 --output search.json
    python manage.py benchmark_eligibility_search --pg-set jit=off --explain
"""
import json
import random
import re
import statistics
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from omop_core.management.commands.benchmark_trial_eligibility import environment, is_benchmark_database

# Concepts the criteria name.
DARATUMUMAB = 35605744            # RxNorm ingredient
AUTOLOGOUS_TRANSPLANT = 58336002  # the cohort's autologous transplant procedure concept
TREATMENT_REGIMEN = 32531         # episode concept of a line of therapy
DISEASE_EPISODE = 32528           # episode concept of the cancer a line treats
DRUG_EXPOSURE_FIELD = 1147094     # episode_event field concept: drug_exposure_id

# (name, what it asks, predicate on patient_record, OMOP tables the raw search reads)
CRITERIA = [
    ('age', 'Age at least 18', 'pr.patient_age >= 18', ['person']),
    ('sex', 'Sex recorded', "pr.gender IN ('M', 'F')", ['person', 'concept']),
    ('disease', 'Multiple myeloma', "pr.disease = 'Multiple Myeloma'", ['condition_occurrence', 'concept']),
    ('stage', 'R-ISS stage I or II', "pr.stage IN ('R-ISS I', 'R-ISS II')", ['observation', 'measurement', 'concept']),
    ('ecog', 'ECOG 0 to 2', 'pr.ecog_performance_status <= 2', ['observation', 'concept']),
    ('karnofsky', 'Karnofsky at least 60', 'pr.karnofsky_performance_score >= 60', ['observation', 'concept']),
    ('hemoglobin', 'Hemoglobin at least 8.0 g/dL', 'pr.hemoglobin_g_dl >= 8.0', ['measurement', 'concept']),
    ('platelets', 'Platelets at least 75 x10^3/uL', 'pr.platelet_count_thousand_per_ul >= 75', ['measurement', 'concept']),
    ('wbc', 'White cells at least 2.0 x10^3/uL', 'pr.wbc_count_thousand_per_ul >= 2.0', ['measurement', 'concept']),
    ('creatinine', 'Creatinine at most 2.0 mg/dL', 'pr.serum_creatinine_mg_dl <= 2.0', ['measurement', 'concept']),
    ('creatinine_clearance', 'Creatinine clearance at least 30 mL/min', 'pr.creatinine_clearance_ml_min >= 30', ['measurement', 'concept']),
    ('calcium', 'Calcium at most 11.5 mg/dL', 'pr.serum_calcium_mg_dl <= 11.5', ['measurement', 'concept']),
    ('bilirubin', 'Total bilirubin at most 1.5 mg/dL', 'pr.bilirubin_total_mg_dl <= 1.5', ['measurement', 'concept']),
    ('ast', 'AST at most 100 U/L', 'pr.ast_u_l <= 100', ['measurement', 'concept']),
    ('alt', 'ALT at most 100 U/L', 'pr.alt_u_l <= 100', ['measurement', 'concept']),
    ('albumin', 'Albumin at least 3.0 g/dL', 'pr.albumin_g_dl >= 3.0', ['measurement', 'concept']),
    ('prior_lines', 'One to three prior lines of therapy', 'pr.therapy_lines_count BETWEEN 1 AND 3',
     ['episode', 'episode_event', 'drug_exposure', 'therapy_line_assertion']),
    ('prior_daratumumab', 'Prior daratumumab', f"pr.therapy_component_ids @> '[{DARATUMUMAB}]'",
     ['episode', 'episode_event', 'drug_exposure', 'therapy_line_assertion', 'concept_relationship']),
    ('prior_transplant', 'Prior autologous transplant',
     f"""pr.prior_procedures @> '[{{"concept_id": {AUTOLOGOUS_TRANSPLANT}}}]'""", ['procedure_occurrence']),
    ('crab', 'CRAB criteria met', 'pr.meets_crab', ['observation', 'measurement', 'concept']),
]

# Every statement below is assembled from this module's own constants (codes,
# concept ids, column names); no value comes from a caller. Hence `nosec B608`.
PROJECTION_SQL = (
    'SELECT pr.person_id\nFROM patient_record pr\nWHERE '
    + '\n  AND '.join(predicate for _name, _text, predicate, _tables in CRITERIA)  # nosec B608
    + '\nORDER BY pr.person_id'
)

# code -> (short name, decimal places the projection column keeps). A numeric
# lab is the newest row with a number; the projection stores it rounded, or
# for a whole-number column (0 places: AST, ALT) cut with int().
_LABS = {
    'hgb': (('718-7',), 1),
    'creat': (('2160-0', '38483-4'), 2),
    'crcl': (('2164-2',), 1),
    'calcium': (('17861-6', '49765-1'), 1),
    'bili': (('1975-2',), 1),
    'ast': (('1920-8',), 0),
    'alt': (('1742-6',), 0),
    'albumin': (('1751-7',), 1),
}
# A count is the newest row, with or without a number, read in a unit promop knows.
_COUNTS = {'plt': '777-3', 'wbc': '6690-2'}
_ECOG, _KARNOFSKY = '89247-1', '89243-0'
_R_ISS, _ISS, _CRAB = 'hko:r-iss-stage', '21908-9', 'hko:meets-crab-criteria'

# A count in 10^3/uL, from the unit text (clinical_units.blood_count_to_canonical).
_COUNT_UNIT = "lower(replace(replace(replace(btrim(coalesce({unit}, '')), ' ', ''), 'μ', 'u'), 'µ', 'u'))"
_COUNT_VALUE = (
    "CASE WHEN {u} IN ('10*3/ul', '10^3/ul', 'k/ul', '10*9/l', '10^9/l', 'g/l') THEN {value} "
    "WHEN {u} IN ('cells/ul', 'cell/ul', '/ul', '{{cells}}/ul', '#/ul') THEN {value} * 0.001 "
    "WHEN {u} IN ('cells/l', 'cell/l', '/l', '{{cells}}/l', '#/l') THEN {value} * 0.000000001 END"
)

# A row's text value: what it says, else the name of the concept it points at.
_TEXT_VALUE = "coalesce(nullif(btrim({t}.value_as_string), ''), vc.concept_name)"
_TRUE_VALUE = (
    "CASE WHEN {t}.value_as_number IS NOT NULL THEN {t}.value_as_number <> 0 "
    "WHEN lower(btrim({t}.value_as_string)) IN ('true', '1', 'yes', 'present') THEN TRUE "
    "WHEN lower(btrim({t}.value_as_string)) IN ('false', '0', 'no', 'absent') THEN FALSE END"
)

# A counted line of therapy: an episode that is not a Disease Episode, numbered,
# unparented, not retracted, and either backed by an accepted drug exposure of
# the same patient or asserted.
_LINE = f"""e.episode_concept_id <> {DISEASE_EPISODE}
          AND e.episode_number IS NOT NULL
          AND e.episode_parent_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM therapy_line_assertion a
                          WHERE a.episode_id = e.episode_id AND a.state = 'retracted')"""  # nosec B608
_LINE_EXPOSURE = f"""ee.episode_event_field_concept_id = {DRUG_EXPOSURE_FIELD}
              AND de.is_erroneous = FALSE AND de.confidence IS NULL"""
# The drug itself and every concept that maps to it or has it as ingredient, in
# one hop or two (the derivation's leveling), resolved once for the statement.
_DARATUMUMAB_IDS = f"""daratumumab_ids AS MATERIALIZED (
  SELECT {DARATUMUMAB} AS concept_id
  UNION
  SELECT r.concept_id_1 FROM concept_relationship r
  WHERE r.relationship_id IN ('Maps to', 'Has ingredient') AND r.concept_id_2 = {DARATUMUMAB}
  UNION
  SELECT r.concept_id_1 FROM concept_relationship r
  JOIN concept_relationship r2 ON r2.concept_id_1 = r.concept_id_2
   AND r2.relationship_id = 'Has ingredient' AND r2.concept_id_2 = {DARATUMUMAB}
  WHERE r.relationship_id IN ('Maps to', 'Has ingredient')
)"""  # nosec B608
_IS_DARATUMUMAB = 'de.drug_concept_id IN (SELECT concept_id FROM daratumumab_ids)'


def _codes(codes):
    return ', '.join(f"'{code}'" for code in codes)


def _latest(table, codes, value, extra=''):
    """Correlated subquery: ``value`` of the patient's newest accepted row with one of ``codes``."""
    t = 'm' if table == 'measurement' else 'o'
    return f"""(SELECT {value.replace('{t}', t)}
       FROM {table} {t}
       LEFT JOIN concept c ON c.concept_id = {t}.{table}_concept_id
       LEFT JOIN concept vc ON vc.concept_id = {t}.value_as_concept_id
       WHERE {t}.person_id = p.person_id AND {t}.is_erroneous = FALSE AND {t}.confidence IS NULL
         AND (c.concept_code IN ({_codes(codes)}) OR {t}.{table}_source_value IN ({_codes(codes)})){extra}
       ORDER BY {t}.{table}_date DESC, {t}.{table}_id DESC
       LIMIT 1)"""  # nosec B608


def _kept(expression, decimals):
    """``expression`` as the projection column keeps it: int() cuts, the rest round."""
    return f'trunc({expression})' if decimals == 0 else f'round({expression}, {decimals})'


def _latest_number(table, codes, decimals):
    t = 'm' if table == 'measurement' else 'o'
    return _latest(table, codes, _kept('{t}.value_as_number', decimals), f'\n         AND {t}.value_as_number IS NOT NULL')


def _latest_text(table, codes):
    t = 'm' if table == 'measurement' else 'o'
    return _latest(table, codes, _TEXT_VALUE, f'\n         AND {_TEXT_VALUE.format(t=t)} IS NOT NULL')


def _latest_count(code):
    unit = _COUNT_UNIT.format(unit='m.unit_source_value')
    return _latest('measurement', (code,), _COUNT_VALUE.format(u=unit, value='m.value_as_number'))


def _either_table(build, codes):
    """Measurement first, then observation, as the derivation reads them."""
    return f"coalesce({build('measurement', codes)},\n    {build('observation', codes)})"


def _correlated_sql():
    lab = {name: _latest_number('measurement', codes, decimals) for name, (codes, decimals) in _LABS.items()}
    stage = (
        f"coalesce({_latest_text('measurement', (_R_ISS,))},\n    {_latest_text('observation', (_R_ISS,))},\n"
        f"    {_latest_text('measurement', (_ISS,))},\n    {_latest_text('observation', (_ISS,))})"
    )
    crab = _either_table(lambda table, codes: _latest(table, codes, _TRUE_VALUE), (_CRAB,))
    lines = f"""(SELECT count(DISTINCT e.episode_number)
       FROM episode e
       WHERE e.person_id = p.person_id AND {_LINE}
         AND (EXISTS (SELECT 1 FROM episode_event ee
                      JOIN drug_exposure de ON de.drug_exposure_id = ee.event_id
                      WHERE ee.episode_id = e.episode_id AND de.person_id = p.person_id AND {_LINE_EXPOSURE})
              OR EXISTS (SELECT 1 FROM therapy_line_assertion a
                         WHERE a.episode_id = e.episode_id AND a.state = 'asserted')))"""  # nosec B608
    daratumumab = f"""EXISTS (SELECT 1 FROM episode e
       JOIN episode_event ee ON ee.episode_id = e.episode_id
       JOIN drug_exposure de ON de.drug_exposure_id = ee.event_id
       WHERE e.person_id = p.person_id AND de.person_id = p.person_id AND {_LINE}
         AND {_LINE_EXPOSURE}
         AND {_IS_DARATUMUMAB})"""  # nosec B608
    predicates = [
        # Completed years from the birth components; a placeholder year has no age.
        "p.year_of_birth NOT IN (0, 1900) AND date_part('year', age(current_date, "
        "make_date(p.year_of_birth, coalesce(p.month_of_birth, 1), coalesce(p.day_of_birth, 1)))) >= 18",
        "(SELECT lower(coalesce(gc.concept_name, p.gender_source_value)) FROM (SELECT 1) one "
        "LEFT JOIN concept gc ON gc.concept_id = p.gender_concept_id) LIKE '%male%'",
        "EXISTS (SELECT 1 FROM condition_occurrence co\n"
        "       LEFT JOIN concept c ON c.concept_id = co.condition_concept_id\n"
        "       WHERE co.person_id = p.person_id AND co.confidence IS NULL\n"
        "         AND (c.concept_name ILIKE '%myeloma%' OR co.condition_source_value ILIKE '%myeloma%'))",
        f"{stage} IN ('R-ISS I', 'R-ISS II')",
        f"{_latest_number('observation', (_ECOG,), 0)} <= 2",
        f"{_latest_number('observation', (_KARNOFSKY,), 0)} >= 60",
        f"{lab['hgb']} >= 8.0",
        f"{_latest_count(_COUNTS['plt'])} >= 75",
        f"{_latest_count(_COUNTS['wbc'])} >= 2.0",
        f"{lab['creat']} <= 2.0",
        f"{lab['crcl']} >= 30",
        f"{lab['calcium']} <= 11.5",
        f"{lab['bili']} <= 1.5",
        f"{lab['ast']} <= 100",
        f"{lab['alt']} <= 100",
        f"{lab['albumin']} >= 3.0",
        f"{lines} BETWEEN 1 AND 3",
        daratumumab,
        "EXISTS (SELECT 1 FROM procedure_occurrence po\n"
        f"       WHERE po.person_id = p.person_id AND po.procedure_concept_id = {AUTOLOGOUS_TRANSPLANT}\n"
        "         AND po.confidence IS NULL)",  # nosec B608
        f"{crab}",
    ]
    assert len(predicates) == len(CRITERIA)
    return (f'WITH {_DARATUMUMAB_IDS}\nSELECT p.person_id\nFROM person p\nWHERE '  # nosec B608
            + '\n  AND '.join(predicates) + '\nORDER BY p.person_id')


def _set_based_sql():
    """Each source table read once for every patient; the newest row per patient and item kept."""
    lab_codes = [(code, name) for name, (codes, _d) in _LABS.items() for code in codes]
    lab_codes += [(code, name) for name, code in _COUNTS.items()]
    lab_codes += [(_R_ISS, 'riss'), (_ISS, 'iss'), (_CRAB, 'crab')]
    obs_codes = [(_ECOG, 'ecog'), (_KARNOFSKY, 'karnofsky'), (_R_ISS, 'riss'), (_ISS, 'iss'), (_CRAB, 'crab')]

    def items(pairs):
        return ', '.join(f"('{code}', '{name}')" for code, name in pairs)

    def code_lists(prefix, pairs):
        """The codes as a list, and the concepts that carry them, found once."""
        return f"""{prefix}codes(code, item) AS (VALUES {items(pairs)}),
{prefix}ids AS MATERIALIZED (
  SELECT c.concept_id, k.item FROM concept c
  JOIN {prefix}codes k ON upper(c.concept_code) = upper(k.code) AND c.concept_code = k.code
)"""  # nosec B608

    def newest(table, prefix, numeric_only):
        """The patient's newest accepted row per item, matched by concept or by source value."""
        unit = 't.unit_source_value' if table == 'measurement' else 'NULL::text'
        needs_number = ', '.join(f"'{name}'" for name in numeric_only)
        columns = (f't.person_id, k.item, t.{table}_date AS on_date, t.{table}_id AS row_id, '
                   f't.value_as_number, {unit} AS unit, t.value_as_string, t.value_as_concept_id')
        accepted = 't.is_erroneous = FALSE AND t.confidence IS NULL'
        return f"""SELECT DISTINCT ON (x.person_id, x.item)
           x.person_id, x.item, x.value_as_number AS num, x.unit,
           {_TEXT_VALUE.format(t='x')} AS txt, {_TRUE_VALUE.format(t='x')} AS flag
    FROM (
      SELECT {columns}
      FROM {table} t JOIN {prefix}ids k ON k.concept_id = t.{table}_concept_id
      WHERE {accepted}
      UNION ALL
      SELECT {columns}
      FROM {table} t JOIN {prefix}codes k ON k.code = t.{table}_source_value
      WHERE {accepted}
    ) x
    LEFT JOIN concept vc ON vc.concept_id = x.value_as_concept_id
    WHERE (x.item NOT IN ({needs_number}) OR x.value_as_number IS NOT NULL)
      AND (x.item NOT IN ('riss', 'iss') OR {_TEXT_VALUE.format(t='x')} IS NOT NULL)
    ORDER BY x.person_id, x.item, x.on_date DESC, x.row_id DESC"""  # nosec B608

    def pick(column, item, source='x'):
        return f"max({source}.{column}) FILTER (WHERE {source}.item = '{item}')"

    count = lambda item: _COUNT_VALUE.format(  # noqa: E731
        u=f"max({_COUNT_UNIT.format(unit='x.unit')}) FILTER (WHERE x.item = '{item}')", value=pick('num', item))
    lab_columns = ',\n         '.join(
        f"{_kept(pick('num', name), decimals)} AS {name}" for name, (_codes_, decimals) in _LABS.items())
    return f"""WITH {_DARATUMUMAB_IDS},
{code_lists('m', lab_codes)},
{code_lists('o', obs_codes)},
m AS (
    {newest('measurement', 'm', list(_LABS))}
), labs AS (
  SELECT x.person_id,
         {lab_columns},
         {count('plt')} AS plt,
         {count('wbc')} AS wbc,
         {pick('txt', 'riss')} AS riss, {pick('txt', 'iss')} AS iss, bool_or(x.flag) FILTER (WHERE x.item = 'crab') AS crab
  FROM m x GROUP BY x.person_id
), o AS (
    {newest('observation', 'o', ['ecog', 'karnofsky'])}
), obs AS (
  SELECT x.person_id, {_kept(pick('num', 'ecog'), 0)} AS ecog, {_kept(pick('num', 'karnofsky'), 0)} AS karnofsky,
         {pick('txt', 'riss')} AS riss, {pick('txt', 'iss')} AS iss, bool_or(x.flag) FILTER (WHERE x.item = 'crab') AS crab
  FROM o x GROUP BY x.person_id
), lines AS (
  SELECT e.person_id, count(DISTINCT e.episode_number) AS n, bool_or(l.daratumumab) AS daratumumab
  FROM episode e
  LEFT JOIN (
    SELECT ee.episode_id, de.person_id, bool_or({_IS_DARATUMUMAB}) AS daratumumab
    FROM episode_event ee
    JOIN drug_exposure de ON de.drug_exposure_id = ee.event_id
    WHERE {_LINE_EXPOSURE}
    GROUP BY ee.episode_id, de.person_id
  ) l ON l.episode_id = e.episode_id AND l.person_id = e.person_id
  WHERE {_LINE}
    AND (l.episode_id IS NOT NULL
         OR EXISTS (SELECT 1 FROM therapy_line_assertion a
                    WHERE a.episode_id = e.episode_id AND a.state = 'asserted'))
  GROUP BY e.person_id
), myeloma AS (
  SELECT DISTINCT co.person_id
  FROM condition_occurrence co
  LEFT JOIN concept c ON c.concept_id = co.condition_concept_id
  WHERE co.confidence IS NULL
    AND (c.concept_name ILIKE '%myeloma%' OR co.condition_source_value ILIKE '%myeloma%')
), transplant AS (
  SELECT DISTINCT po.person_id
  FROM procedure_occurrence po
  WHERE po.procedure_concept_id = {AUTOLOGOUS_TRANSPLANT} AND po.confidence IS NULL
)
SELECT p.person_id
FROM person p
LEFT JOIN concept gc ON gc.concept_id = p.gender_concept_id
JOIN myeloma USING (person_id)
JOIN transplant USING (person_id)
JOIN lines USING (person_id)
JOIN labs USING (person_id)
JOIN obs USING (person_id)
WHERE p.year_of_birth NOT IN (0, 1900)
  AND date_part('year', age(current_date, make_date(p.year_of_birth, coalesce(p.month_of_birth, 1), coalesce(p.day_of_birth, 1)))) >= 18
  AND lower(coalesce(gc.concept_name, p.gender_source_value)) LIKE '%male%'
  AND coalesce(labs.riss, obs.riss, labs.iss, obs.iss) IN ('R-ISS I', 'R-ISS II')
  AND obs.ecog <= 2 AND obs.karnofsky >= 60
  AND labs.hgb >= 8.0 AND labs.plt >= 75 AND labs.wbc >= 2.0
  AND labs.creat <= 2.0 AND labs.crcl >= 30 AND labs.calcium <= 11.5
  AND labs.bili <= 1.5 AND labs.ast <= 100 AND labs.alt <= 100 AND labs.albumin >= 3.0
  AND lines.n BETWEEN 1 AND 3 AND lines.daratumumab
  AND coalesce(labs.crab, obs.crab)
ORDER BY p.person_id"""  # nosec B608


STATEMENTS = {
    'projection': PROJECTION_SQL,
    'raw_correlated': _correlated_sql(),
    'raw_set_based': _set_based_sql(),
}

_TABLE_REFERENCE = re.compile(r'\b(?:FROM|JOIN)\s+([a-z_]+)\b')
_CTE_NAMES = {'m', 'o', 'labs', 'obs', 'lines', 'myeloma', 'transplant', 'daratumumab_ids',
              'mcodes', 'mids', 'ocodes', 'oids'}


def table_references(sql):
    """How many times the statement names a table, and which tables."""
    names = [name for name in _TABLE_REFERENCE.findall(sql) if name not in _CTE_NAMES]
    return len(names), sorted(set(names))


def _run(cursor, sql):
    started = time.perf_counter()
    cursor.execute(sql)
    rows = cursor.fetchall()
    return time.perf_counter() - started, [row[0] for row in rows]


def _stats(samples):
    return {
        'n': len(samples),
        'median_ms': round(statistics.median(samples) * 1000, 3),
        'mean_ms': round(statistics.mean(samples) * 1000, 3),
        'min_ms': round(min(samples) * 1000, 3),
        'max_ms': round(max(samples) * 1000, 3),
    }


def _plan_summary(cursor, sql):
    """Planner and executor figures for one run of the statement."""
    cursor.execute('EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ' + sql)
    plan = cursor.fetchone()[0]
    if isinstance(plan, str):
        plan = json.loads(plan)
    top = plan[0]
    scans = {'nodes': 0, 'rows_read': 0}

    def walk(node):
        if 'Relation Name' in node:
            loops = node.get('Actual Loops', 1)
            scans['nodes'] += 1
            scans['rows_read'] += round(loops * (
                node.get('Actual Rows', 0)
                + node.get('Rows Removed by Filter', 0)
                + node.get('Rows Removed by Index Recheck', 0)
            ))
        for child in node.get('Plans', ()):
            walk(child)

    walk(top['Plan'])
    root = top['Plan']
    return {
        'planning_ms': round(top.get('Planning Time', 0), 3),
        'execution_ms': round(top.get('Execution Time', 0), 3),
        'jit_ms': round((top.get('JIT') or {}).get('Timing', {}).get('Total', 0), 3),
        'buffers': root.get('Shared Hit Blocks', 0) + root.get('Shared Read Blocks', 0),
        'buffers_read_from_disk': root.get('Shared Read Blocks', 0),
        'scan_nodes': scans['nodes'],
        'rows_read_by_scans': scans['rows_read'],
    }


class Command(BaseCommand):
    help = 'Time a 20-criterion eligibility search on PatientRecord and on the raw OMOP tables.'

    def add_arguments(self, parser):
        parser.add_argument('--repeat', type=int, default=5, help='Timed passes (default 5).')
        parser.add_argument('--seed', type=int, default=None, help='Seed for the run order.')
        parser.add_argument('--skip', default='', help='Comma-separated statements to leave out, e.g. raw_correlated.')
        parser.add_argument('--pg-set', action='append', default=[], metavar='NAME=VALUE',
                            help='A PostgreSQL setting for this session, e.g. jit=off. Repeatable.')
        parser.add_argument('--explain', action='store_true', help='Add planner and executor figures per statement.')
        parser.add_argument('--print-sql', action='store_true', help='Print the three statements and stop.')
        parser.add_argument('--output', default=None, help='Write the results as JSON to this path.')
        parser.add_argument('--allow-remote', action='store_true',
                            help='Run against a database that is not a local benchmark or test database.')

    def handle(self, *args, **options):
        if options['print_sql']:
            for name, sql in STATEMENTS.items():
                self.stdout.write(f'-- {name}\n{sql};\n\n')
            return
        if not is_benchmark_database() and not options.get('allow_remote'):
            raise CommandError(
                'This command runs whole-cohort statements many times over. The configured database is '
                'not a benchmark or test database on this machine; pass --allow-remote if that is intended.'
            )
        if options['repeat'] < 1:
            raise CommandError('--repeat must be at least 1')
        skip = {name.strip() for name in options['skip'].split(',') if name.strip()}
        unknown = skip - set(STATEMENTS)
        if unknown or 'projection' in skip:
            raise CommandError('--skip takes raw_correlated and raw_set_based')
        names = [name for name in STATEMENTS if name not in skip]
        seed = options['seed'] if options['seed'] is not None else random.SystemRandom().randrange(2 ** 31)
        order = random.Random(seed)
        settings_applied = {}

        with connection.cursor() as cursor:
            for item in options['pg_set']:
                name, _eq, value = item.partition('=')
                if not re.fullmatch(r'[a-z_.]+', name.strip()) or not re.fullmatch(r'[A-Za-z0-9_.]+', value.strip()):
                    raise CommandError(f'--pg-set takes name=value, got {item!r}')
                cursor.execute('SELECT set_config(%s, %s, false)', [name.strip(), value.strip()])
                settings_applied[name.strip()] = value.strip()
            cursor.execute('SELECT (SELECT count(*) FROM person), (SELECT count(*) FROM patient_record)')
            persons, records = cursor.fetchone()
            cursor.execute('SELECT concept_id FROM concept WHERE concept_id = ANY(%s)',
                           [[DARATUMUMAB, AUTOLOGOUS_TRANSPLANT]])
            absent = {DARATUMUMAB, AUTOLOGOUS_TRANSPLANT} - {row[0] for row in cursor.fetchall()}
            if absent:
                raise CommandError(
                    f'Concept id(s) {sorted(absent)} are not in this database. The prior-treatment criteria '
                    'name daratumumab and the cohort\'s autologous transplant by concept id, so no patient '
                    'here can meet them.'
                )

            results = {name: _run(cursor, STATEMENTS[name])[1] for name in names}   # untimed pass
            samples = {name: [] for name in names}
            for _pass in range(options['repeat']):
                for name in order.sample(names, len(names)):
                    elapsed, ids = _run(cursor, STATEMENTS[name])
                    samples[name].append(elapsed)
                    if ids != results[name]:
                        raise CommandError(f'{name} returned a different result on a later pass')
            plans = {name: _plan_summary(cursor, STATEMENTS[name]) for name in names} if options['explain'] else {}

        projection = set(results['projection'])
        # Only when every statement returns nobody: a raw statement that finds
        # patients the projection does not is a disagreement, reported below.
        if not any(results.values()):
            raise CommandError(
                f'No patient meets all {len(CRITERIA)} criteria, so the comparison shows nothing: three '
                'statements that return nobody agree without having been compared. Use a cohort with '
                'lines of therapy, daratumumab exposures and transplants under the concept ids this '
                'command names.'
            )
        report = {
            'patients': persons,
            'patient_records': records,
            'criteria': [{'name': name, 'criterion': text, 'omop_tables': tables}
                         for name, text, _predicate, tables in CRITERIA],
            'matching_patients': len(projection),
            'repeat': options['repeat'],
            'seed': seed,
            'pg_settings': settings_applied,
            'statements': {},
            'environment': environment(),
        }
        agree = True
        for name in names:
            found = set(results[name])
            references, tables = table_references(STATEMENTS[name])
            entry = {
                **_stats(samples[name]),
                'returned': len(found),
                'only_here': len(found - projection),
                'missing_here': len(projection - found),
                'table_references': references,
                'tables': tables,
                'statement_bytes': len(STATEMENTS[name].encode()),
            }
            if name != 'projection':
                entry['speedup_median'] = round(
                    statistics.median(samples[name]) / statistics.median(samples['projection']), 1)
                agree = agree and found == projection
            if plans:
                entry['plan'] = plans[name]
            report['statements'][name] = entry
        report['same_patients'] = agree

        self.stdout.write(f"{persons} patients, {len(projection)} meet all {len(CRITERIA)} criteria")
        for name in names:
            entry = report['statements'][name]
            line = (f"  {name:15s} median {entry['median_ms']:>10.3f} ms  (min {entry['min_ms']:.3f}, max {entry['max_ms']:.3f})"
                    f"  returned {entry['returned']}  tables named {entry['table_references']}")
            if 'speedup_median' in entry:
                line += f"  {entry['speedup_median']}x"
            self.stdout.write(line)
            if plans:
                self.stdout.write(f"  {'':15s} {json.dumps(entry['plan'])}")
        if options['output']:
            with open(options['output'], 'w') as handle:
                json.dump(report, handle, indent=2, default=str)
        if not agree:
            raise CommandError('The raw statements did not return the same patients as the projection.')
