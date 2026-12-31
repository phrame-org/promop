"""Run a source-code upload's two evidence passes off the request (#3149).

A per-patient source-code upload writes that patient's rows and then has two
things to bring up to date for every code it wrote or removed: which codes now
arrive in two or more units (``axis_variants.refresh_multi_unit_codes``) and
each mapped code's Seen count (``axis_variants.rebuild_seen_counts``). Both
read every patient's rows for those codes, not this patient's alone, so on a
large instance they took most of the request: the upload's own transaction
committed in about two seconds and the request then ran for minutes, past the
platform's timeout on a ``final`` chunk.

The upload now returns once its rows are committed and a job runs the passes.
Celery when ``CELERY_BROKER_URL`` is set, inline after commit otherwise, the
rule ``derivation_jobs`` and ``repoint_jobs`` follow.

The keys travel as the task's arguments: they are vocabulary ids and source
codes, never a patient or a value. They go in batches of ``BATCH``, which
bounds two things. One is the task message. The other is the statement: both
passes match their keys with one OR of pairs, and PostgreSQL rechecks every row
it fetches against the whole OR, so one statement for 10,000 keys costs far
more than twenty for 500 each.

A code already waiting in the queue is not queued again (``_coalesce``). The
ETL uploads one patient after another and patients of one hospital share most
of their codes, so without it a burst would recompute the same counts once per
patient, on the queue derivations and re-points share. The marker is a cache
key per code, set when a task is sent and cleared when that task starts; a
later upload whose code is still marked is covered by the waiting task, which
reads the rows as they are when it runs.

Nothing is recorded about a batch that is lost (a broker flushed, a worker on
an older release that does not know the task). Both passes recompute from the
rows as stored, so the next upload that names the code, or the bulk walk
(``manage.py refresh_axis_variants --rebuild-evidence``), puts it right.
"""
from __future__ import annotations

import hashlib
import logging

from django.conf import settings
from django.core.cache import cache
from django.db import transaction

from omop_core.mapping import axis_variants
from omop_core.services.source_vocabularies import canonical_source_vocabulary

logger = logging.getLogger(__name__)

#: Keys per task, and so per statement: the size the bulk walk bounds its own
#: OR with.
BATCH = axis_variants.REFRESH_BATCH
#: How long a code stays marked as waiting when its task never starts. Past
#: it a later upload queues the code again, so a queue that is further behind
#: than this recomputes a code once per window rather than once per upload.
PENDING_TTL = 900
# What a waiting task will do for a code: its Seen count, or that and its variants.
_SEEN, _BOTH = 1, 2


def _clean(keys):
    return {(vocab or '', code) for vocab, code in keys if code}


def key_sets(written, removed=()):
    """``(written, others)``: the codes that get both passes, and those whose
    Seen count alone is rebuilt.

    ``written`` and ``removed`` are ``(source_vocabulary_id, source_code)``
    keys. Seen counts are rebuilt for both, and for each under its vocabulary's
    canonical id, where a mapping may be stored; variants are refreshed for the
    codes written, as before the passes moved here.
    """
    written = _clean(written)
    touched = written | _clean(removed)
    touched |= {(canonical_source_vocabulary(vocab), code) for vocab, code in touched}
    return written, touched - written


def batches(written, others=()):
    """``[(written_keys, other_keys), ...]`` as JSON-ready lists, ``BATCH`` keys each.

    Each key is in one batch and one list. Sorted, so the same sets always
    make the same batches.
    """
    written = set(written)
    ordered = sorted(written | set(others))
    result = []
    for start in range(0, len(ordered), BATCH):
        batch = ordered[start:start + BATCH]
        result.append(([list(key) for key in batch if key in written],
                       [list(key) for key in batch if key not in written]))
    return result


def queue_passes(written, removed=()):
    """Arrange for the passes to run once the upload's rows are committed.

    Returns the number of codes. Call it after the rows are written: outside a
    transaction the dispatch happens at once, inside one on its commit, so a
    worker never reads the state from before the upload.
    """
    written, others = key_sets(written, removed)
    if not written and not others:
        return 0
    # robust: the rows are committed and the passes are evidence, so a failed
    # dispatch must not turn the upload into a 500.
    transaction.on_commit(lambda: dispatch(written, others), robust=True)
    return len(written) + len(others)


def dispatch(written, others=()):
    """Queue the codes' passes on a worker, or run them here when there is no broker."""
    written, others = set(written), set(others)
    total = len(written) + len(others)
    use_queue = bool(getattr(settings, 'CELERY_BROKER_URL', ''))
    if use_queue:
        written, others = _coalesce(written, others)
    queued = batches(written, others)
    sent = 0
    for written_keys, other_keys in queued:
        if use_queue:
            try:
                from omop_core.tasks import source_code_upload_passes_task
                source_code_upload_passes_task.delay(written_keys, other_keys)
                sent += 1
                continue
            except Exception:  # noqa: BLE001 - a queue outage must not lose the passes
                logger.warning('Could not queue the source-code upload passes; running them inline.')
                # Not asked again for the rest: each refused send waits on the broker.
                use_queue = False
        # No task will clear these codes' markers, so they are cleared here.
        release(written_keys + other_keys)
        run_passes(written_keys, other_keys)
    if sent:
        logger.info('source-codes upload: queued %d pass batches for %d of %d codes',
                    sent, len(written) + len(others), total)


# ---- a code already waiting is not queued again --------------------------------

def _marker(key):
    # Hashed: a code is any text, and a cache key is not.
    digest = hashlib.sha256('\x00'.join(key).encode()).hexdigest()
    return f'source-code-upload-pass:{digest}'


def _shared_cache():
    """Whether the worker that runs a task sees the markers the web process set.
    A per-process cache would keep a marker no task could clear."""
    backend = settings.CACHES.get('default', {}).get('BACKEND', '')
    return not backend.endswith(('LocMemCache', 'DummyCache'))


def _coalesce(written, others):
    """Drop the codes a waiting task already covers, and mark the rest as waiting.

    Best effort, and it errs towards queueing: two uploads that check at the
    same moment both queue, and a cache that cannot be reached queues
    everything. A duplicate task costs time; a code wrongly held back keeps a
    stale count, which happens only when a marked task never starts, and then
    for ``PENDING_TTL`` at most.
    """
    if not _shared_cache():
        return written, others
    wanted = {**{key: _SEEN for key in others}, **{key: _BOTH for key in written}}
    keys = sorted(wanted)
    try:
        for start in range(0, len(keys), BATCH):
            chunk = keys[start:start + BATCH]
            waiting = cache.get_many([_marker(key) for key in chunk])
            fresh = {}
            for key in chunk:
                if (waiting.get(_marker(key)) or 0) >= wanted[key]:
                    del wanted[key]
                else:
                    fresh[_marker(key)] = wanted[key]
            if fresh:
                cache.set_many(fresh, PENDING_TTL)
    except Exception:  # noqa: BLE001
        logger.warning('Cache unavailable; queueing the source-code upload passes without coalescing.')
        return written, others
    return ({key for key in written if key in wanted},
            {key for key in others if key in wanted})


def release(keys):
    """Clear the codes' markers: their task has started (or will never be sent),
    so an upload from here on needs a task of its own."""
    if not keys or not _shared_cache():
        return
    try:
        cache.delete_many([_marker(tuple(key)) for key in keys])
    except Exception:  # noqa: BLE001
        logger.warning('Cache unavailable; source-code upload pass markers expire on their own.')


def run_passes(written_keys, other_keys=(), reraise=False):
    """Both passes for one batch of keys: variants for the codes written, Seen
    counts for those and the others.

    Each pass is tried whatever the other did, and a failure is logged: this is
    curation evidence, and inline it must not fail the upload it follows. With
    ``reraise`` the first failure is raised once both have run, which is what
    lets a task be retried.
    """
    written = [tuple(key) for key in written_keys]
    result = {'variants_refreshed': 0, 'seen_counts_updated': 0}
    failure = None
    # A code that now arrives in two units may imply two LOINC tests; the
    # queue flags it.
    try:
        result['variants_refreshed'] = axis_variants.refresh_multi_unit_codes(written)
    except Exception as exc:  # noqa: BLE001
        logger.warning('Axis variant refresh after source-code upload failed.', exc_info=True)
        failure = exc
    # The codes' Seen counts become what their per-patient rows now say,
    # replacing the provisional count a lookup kept while no rows existed
    # (#2123).
    try:
        result['seen_counts_updated'] = axis_variants.rebuild_seen_counts(
            written + [tuple(key) for key in other_keys])
    except Exception as exc:  # noqa: BLE001
        logger.warning('Seen count rebuild after source-code upload failed.', exc_info=True)
        failure = failure or exc
    if reraise and failure is not None:
        raise failure
    return result
