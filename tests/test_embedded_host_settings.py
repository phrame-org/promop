"""omop_core must import under a host that does not define PROMOP's settings.

CancerBot embeds omop_core and its Celery worker imports ``omop_core.tasks``
at task discovery. CancerBot sets no ``CELERY_TASK_TIME_LIMIT``; a direct
``settings.CELERY_TASK_TIME_LIMIT`` read at module level stopped its worker.
"""
import contextlib
import importlib

import pytest
from django.conf import settings
from django.test import override_settings

import omop_core.tasks

_MISSING = object()


@contextlib.contextmanager
def _tasks_reloaded_with(time_limit):
    """Re-import omop_core.tasks under a given limit, then again under the real one.

    Only module-level values are re-read: Celery keeps the task objects it
    already registered under the same names.
    """
    try:
        with override_settings():
            if time_limit is _MISSING:
                del settings.CELERY_TASK_TIME_LIMIT
            else:
                settings.CELERY_TASK_TIME_LIMIT = time_limit
            yield importlib.reload(omop_core.tasks)
    finally:
        importlib.reload(omop_core.tasks)


@pytest.mark.parametrize('time_limit', [_MISSING, None], ids=['missing', 'none'])
def test_tasks_import_without_a_host_time_limit(time_limit):
    with _tasks_reloaded_with(time_limit) as module:
        assert module._SOFT_TIME_LIMIT == 840


def test_the_soft_limit_follows_the_host_hard_limit():
    with _tasks_reloaded_with(3600) as module:
        assert module._SOFT_TIME_LIMIT == 3540

    assert omop_core.tasks._SOFT_TIME_LIMIT == max(60, settings.CELERY_TASK_TIME_LIMIT - 60)
