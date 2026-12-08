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

Nothing is recorded about a batch that is lost (a broker flushed, a worker on
an older release that does not know the task). Both passes recompute from the
rows as stored, so the next upload that names the code, or the bulk walk
(``manage.py refresh_axis_variants --rebuild-evidence``), puts it right.
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.db import transaction

from omop_core.mapping import axis_variants
from omop_core.services.source_vocabularies import canonical_source_vocabulary

logger = logging.getLogger(__name__)

#: Keys per task, and so per statement: the size the bulk walk bounds its own
#: OR with.
BATCH = axis_variants.REFRESH_BATCH


def _clean(keys):
    return {(vocab or '', code) for vocab, code in keys if code}


def batches(written, removed=()):
    """``[(seen_keys, refresh_keys), ...]`` for an upload, as JSON-ready lists.

    ``written`` and ``removed`` are ``(source_vocabulary_id, source_code)``
    keys. Seen counts are rebuilt for both, and for each under its vocabulary's
    canonical id, where a mapping may be stored; variants are refreshed for the
    codes written, as before the passes moved here. Sorted, so the same upload
    always makes the same batches.
    """
    written = _clean(written)
    touched = written | _clean(removed)
    touched |= {(canonical_source_vocabulary(vocab), code) for vocab, code in touched}
    ordered = sorted(touched)
    result = []
    for start in range(0, len(ordered), BATCH):
        batch = ordered[start:start + BATCH]
        result.append(([list(key) for key in batch],
                       [list(key) for key in batch if key in written]))
    return result


def queue_passes(written, removed=()):
    """Arrange for the passes to run once the upload's rows are committed.

    Returns the number of batches. Call it after the rows are written: outside
    a transaction the dispatch happens at once, inside one on its commit, so a
    worker never reads the state from before the upload.
    """
    queued = batches(written, removed)
    if not queued:
        return 0
    # robust: the rows are committed and the passes are evidence, so a failed
    # dispatch must not turn the upload into a 500.
    transaction.on_commit(lambda: dispatch(queued), robust=True)
    return len(queued)


def dispatch(queued):
    """Queue each batch on a worker, or run it here when there is no broker."""
    use_queue = bool(getattr(settings, 'CELERY_BROKER_URL', ''))
    sent = 0
    for seen_keys, refresh_keys in queued:
        if use_queue:
            try:
                from omop_core.tasks import source_code_upload_passes_task
                source_code_upload_passes_task.delay(seen_keys, refresh_keys)
                sent += 1
                continue
            except Exception:  # noqa: BLE001 - a queue outage must not lose the passes
                logger.warning('Could not queue the source-code upload passes; running them inline.')
                # Not asked again for the rest: each refused send waits on the broker.
                use_queue = False
        run_passes(seen_keys, refresh_keys)
    if sent:
        logger.info('source-codes upload: queued %d of %d pass batches (%d codes)',
                    sent, len(queued), sum(len(seen_keys) for seen_keys, _ in queued))


def run_passes(seen_keys, refresh_keys, reraise=False):
    """Both passes for one batch of keys.

    Each pass is tried whatever the other did, and a failure is logged: this is
    curation evidence, and inline it must not fail the upload it follows. With
    ``reraise`` the first failure is raised once both have run, which is what
    lets a task be retried.
    """
    result = {'variants_refreshed': 0, 'seen_counts_updated': 0}
    failure = None
    # A code that now arrives in two units may imply two LOINC tests; the
    # queue flags it.
    try:
        result['variants_refreshed'] = axis_variants.refresh_multi_unit_codes(
            [tuple(key) for key in refresh_keys])
    except Exception as exc:  # noqa: BLE001
        logger.warning('Axis variant refresh after source-code upload failed.', exc_info=True)
        failure = exc
    # The codes' Seen counts become what their per-patient rows now say,
    # replacing the provisional count a lookup kept while no rows existed
    # (#2123).
    try:
        result['seen_counts_updated'] = axis_variants.rebuild_seen_counts(
            [tuple(key) for key in seen_keys])
    except Exception as exc:  # noqa: BLE001
        logger.warning('Seen count rebuild after source-code upload failed.', exc_info=True)
        failure = failure or exc
    if reraise and failure is not None:
        raise failure
    return result
