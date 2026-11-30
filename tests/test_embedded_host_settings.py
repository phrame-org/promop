"""omop_core must import under a host that does not define PROMOP's settings.

CancerBot embeds omop_core and its Celery worker imports ``omop_core.tasks``
at task discovery. CancerBot sets no ``CELERY_TASK_TIME_LIMIT``; a direct
``settings.CELERY_TASK_TIME_LIMIT`` read at module level stopped its worker.

Each case imports the module in a fresh interpreter: re-importing it in the
test process would register its Celery tasks a second time.
"""
import os
import subprocess
import sys
import textwrap

import pytest

_MISSING = 'missing'

_PROBE = textwrap.dedent('''
    import sys
    import django
    from django.conf import settings
    django.setup()
    value = sys.argv[1]
    if value == 'missing':
        del settings.CELERY_TASK_TIME_LIMIT
    else:
        settings.CELERY_TASK_TIME_LIMIT = None if value == 'None' else int(value)
    import omop_core.tasks
    print(omop_core.tasks._SOFT_TIME_LIMIT)
''')


def _soft_limit_under(time_limit):
    env = {**os.environ, 'DJANGO_SETTINGS_MODULE': 'promop.settings'}
    done = subprocess.run(
        [sys.executable, '-c', _PROBE, str(time_limit)],
        capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return int(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize('time_limit, soft_limit', [
    (_MISSING, 840),
    (None, 840),
    (0, 60),
    (3600, 3540),
], ids=['missing', 'none', 'zero', 'configured'])
def test_tasks_import_under_any_host_time_limit(time_limit, soft_limit):
    assert _soft_limit_under(time_limit) == soft_limit
