"""The Cloud Run image loads the application before gunicorn listens (#3135).

Cloud Run sends an instance traffic once a TCP connect to its port succeeds.
gunicorn binds the port before its workers import the application, so an
instance used to take traffic about a second after it started and answer none
of it until the import finished: 22 s on a typical fresh instance, 241 s after
the 2026-12-07 rollout. ``ops/gunicorn_cloud_run.py`` moves the import in front
of the bind. These tests hold the pieces together: the image uses the file, the
file preloads, what it loads is safe to fork from, and the deploys give the
load the time it can take.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / 'ops' / 'gunicorn_cloud_run.py'
WORKFLOWS = ['deploy-prod.yml', 'deploy-staging.yml']

# What the master holds after loading, printed by a fresh interpreter. The
# database is one that cannot be reached, so a load that tried would fail here
# and not connect to whatever DATABASE_URL the test run was given.
_LOAD = """
import importlib.util, json, sys, threading
spec = importlib.util.spec_from_file_location('gunicorn_cloud_run', sys.argv[1])
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)
config.on_starting(None)
from django.db import connections
print(json.dumps({
    'views': 'patient_portal.api.views' in sys.modules,
    'threads': [t.name for t in threading.enumerate()],
    'open_connections': [a for a in connections if connections[a].connection is not None],
}))
"""


def _config():
    spec = importlib.util.spec_from_file_location('gunicorn_cloud_run', CONFIG)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_image_starts_gunicorn_with_the_config():
    text = (ROOT / 'Dockerfile.gcp').read_text()
    command = text[text.rindex('CMD ['):]
    assert re.search(r'"--config",\s*"ops/gunicorn_cloud_run\.py"', command), (
        'Dockerfile.gcp no longer starts gunicorn with ops/gunicorn_cloud_run.py: '
        'the port would open before the application is loaded'
    )


def test_config_loads_the_application_before_the_bind():
    config = _config()
    # preload_app imports the application in the master before it creates the
    # listening socket; on_starting runs after that import and before the bind.
    assert config.preload_app is True
    assert callable(config.on_starting)


def test_load_imports_the_views_and_is_safe_to_fork_from():
    env = dict(os.environ)
    env.update({
        'DATABASE_URL': 'postgresql://nobody@127.0.0.1:1/unreachable',
        'DEBUG': 'True',
        'PYTHONPATH': str(ROOT),
    })
    done = subprocess.run(
        [sys.executable, '-c', _LOAD, str(CONFIG)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    state = json.loads(done.stdout.strip().splitlines()[-1])
    # The URLconf, and so every view module, is imported before the fork.
    assert state['views'] is True
    # The workers are forked from this process: a connection opened here would
    # be shared by all of them, and a thread started here exists in none.
    assert state['open_connections'] == []
    assert state['threads'] == ['MainThread']


@pytest.mark.parametrize('workflow', WORKFLOWS)
def test_deploy_gives_the_load_longer_than_the_default_probe(workflow):
    text = (ROOT / '.github' / 'workflows' / workflow).read_text()
    probes = re.findall(r'--startup-probe[ =](\S+)', text)
    assert len(probes) == 1, f'{workflow} should set one startup probe on the service'
    probe = dict(pair.split('=', 1) for pair in probes[0].split(','))
    # Still a TCP connect to the port the image listens on.
    assert probe['tcpSocket.port'] == '8080'
    window = int(probe['periodSeconds']) * int(probe['failureThreshold'])
    # Cloud Run's default gives up at 240 s and a load has taken 242 s; with
    # the load in front of the bind that instance would be killed. 600 s is
    # the most Cloud Run allows.
    assert 240 < window <= 600
    assert int(probe['timeoutSeconds']) <= int(probe['periodSeconds'])
