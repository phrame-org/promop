"""Text scans that replaced slow patterns keep the old answers (#3421).

Staging, receptor and multi-answer values come from uploads and typed edits. The
patterns they were read with backtracked over runs of spaces, openers or
punctuation, so the time grew with the square of the length (CodeQL py/polynomial-
redos; `_TEXT_NUMBER` in #3473). Each scan is compared here with what it replaced,
over every short string of the characters that matter, and then timed.
"""
import itertools
import re
import time

import pytest
from django.db import connection

from omop_core.services import (
    multi_answer, receptor_status, receptor_status_legacy, stage_labels,
)
from omop_core.services.patient_record_service import _TEXT_NUMBER

OLD_TEXT_NUMBER = re.compile(r'^\s*=?\s*[+-]?[.,]?[0-9][0-9.,]*([eE][+-]?[0-9]+)?\s*$')


def strings(alphabet, longest):
    for length in range(longest + 1):
        for parts in itertools.product(alphabet, repeat=length):
            yield ''.join(parts)


def old_without_semantic_tags(text):
    while True:
        match = re.search(r'\s*\(([^()]*)\)\s*$', text)
        if not match or match.group(1).strip().lower() not in stage_labels.SEMANTIC_TAGS:
            return text
        text = text[:match.start()].strip()


def old_without_unclosed_tail(text):
    return re.sub(r'\s*\([^)]*$', '', text).strip()


def old_strip_outer_parens(text):
    result = text.strip()
    while result.startswith('(') and result.endswith(')'):
        depth = 0
        wraps_all = True
        for index, char in enumerate(result):
            if char == '(':
                depth += 1
            elif char == ')':
                depth -= 1
                if depth == 0 and index != len(result) - 1:
                    wraps_all = False
                    break
        if not wraps_all or depth != 0:
            break
        result = result[1:-1].strip()
    return result


def old_answer(text):
    match = re.match(r'^(?P<label>[^:]+):\s*(?P<answer>.+)$', text)
    if match:
        token = match.group('answer').strip().casefold()
        if token in multi_answer._POLARITY:
            return f"{match.group('label').strip()} {multi_answer._POLARITY[token]}"
    return text


def test_stage_scans_answer_what_the_patterns_did():
    for raw in strings(['(', ')', ' ', '\n', 'x', 'finding', 'Event'], 6):
        # `normalise_stage_label` strips the value before either scan.
        text = raw.strip()
        assert stage_labels._without_semantic_tags(text) == old_without_semantic_tags(text), repr(raw)
        assert stage_labels._without_unclosed_tail(text) == old_without_unclosed_tail(text), repr(raw)


def test_outer_parentheses_are_stripped_as_before():
    for raw in strings(['(', ')', ' ', 'a'], 8):
        assert receptor_status._strip_outer_parens(raw) == old_strip_outer_parens(raw), repr(raw)


def test_terminal_punctuation_is_dropped_as_before():
    for raw in strings(['.', '!', '?', ' ', 'a', '\n'], 6):
        text = raw.strip()
        assert text.rstrip(receptor_status._TERMINAL_PUNCT) == re.sub(r'[.!?]+$', '', text), repr(raw)


def test_the_legacy_qualifier_is_stripped_as_before():
    trailing_paren = receptor_status_legacy._TRAILING_PAREN_RE
    for raw in strings(['.', '?', ' ', '\n', 'a', '(', ')'], 6):
        cleaned = trailing_paren.sub('', raw.strip())
        expected = re.sub(r'[.!?]+$', '', cleaned).strip()
        assert receptor_status_legacy._strip_qualifier(raw) == expected, repr(raw)


def test_an_imported_answer_is_read_as_before():
    for raw in strings([':', ' ', '\n', 'CD5', 'positive', 'NEG'], 6):
        # An empty answer is None before the imported form is looked at.
        text = raw.strip()
        if text:
            assert multi_answer._answer(raw) == old_answer(text), repr(raw)


def test_a_text_number_is_recognised_as_before():
    for raw in strings([' ', '\n', '=', '+', '-', '.', ',', '5', 'e'], 6):
        assert bool(_TEXT_NUMBER.match(raw)) == bool(OLD_TEXT_NUMBER.match(raw)), repr(raw)


@pytest.mark.django_db
def test_postgres_reads_the_text_number_pattern_the_same_way():
    # The projection also sends it to the database (`value_as_string__regex`).
    texts = [raw for raw in strings([' ', '\n', '=', '+', '-', '.', ',', '5', 'e'], 4)]
    with connection.cursor() as cursor:
        cursor.execute('SELECT t FROM unnest(%s::text[]) AS t WHERE t ~ %s',
                       [texts, _TEXT_NUMBER.pattern])
        found = {row[0] for row in cursor.fetchall()}
    assert found == {text for text in texts if _TEXT_NUMBER.match(text)}


@pytest.mark.parametrize('read, crafted', [
    (stage_labels.normalise_stage_label, 'x' + ' ' * 100_000 + 'x'),
    (stage_labels.normalise_stage_label, 'x' + '(' * 100_000 + ')x'),
    (stage_labels.normalise_stage_label, 'x' + '(event)' * 15_000),
    (receptor_status.normalize_receptor_status, 'x' + '!' * 100_000 + 'x'),
    (receptor_status.normalize_receptor_status, '(' * 50_000 + 'x' + ')' * 50_000),
    (receptor_status_legacy.normalize_receptor_status, 'x' + '!' * 100_000 + 'x'),
    (multi_answer._answer, '9:' + ' ' * 100_000 + 'a\nb'),
    (_TEXT_NUMBER.match, ' ' * 20_000 + 'x'),
], ids=['stage-spaces', 'stage-openers', 'stage-tags', 'receptor-marks', 'receptor-nesting',
        'legacy-receptor-marks', 'answer-spaces', 'text-number-spaces'])
def test_a_crafted_value_is_read_quickly(read, crafted):
    # The replaced versions took 0.1 to 1.3 s for 8,000 characters, and four
    # times that for each doubling.
    started = time.perf_counter()
    read(crafted)
    assert time.perf_counter() - started < 1
