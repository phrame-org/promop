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

# What the master holds after loading, printed by a fresh interpreter. Attempts
# to connect are recorded, not only connections left open: one made inside a
# try/except would fail quietly against the unreachable database used here and
# succeed in production.
_LOAD = """
import importlib.util, json, os, stat, sys, threading
from django.db.backends.base.base import BaseDatabaseWrapper

attempts = []
connect = BaseDatabaseWrapper.connect
def recording_connect(self):
    attempts.append(self.alias)
    return connect(self)
BaseDatabaseWrapper.connect = recording_connect

def sockets():
    found = []
    for fd in range(256):
        try:
            if stat.S_ISSOCK(os.fstat(fd).st_mode):
                found.append(fd)
        except OSError:
            pass
    return found

before = sockets()
spec = importlib.util.spec_from_file_location('gunicorn_cloud_run', sys.argv[1])
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)
config.on_starting(None)
config.pre_fork(None, None)
from django.conf import settings
# Python threads, and on Linux every thread of the process.
tasks = '/proc/self/task'
print(json.dumps({
    'os_threads': len(os.listdir(tasks)) if os.path.isdir(tasks) else None,
    'views': 'patient_portal.api.views' in sys.modules,
    'sentry': settings.SENTRY_ENABLED,
    'threads': [t.name for t in threading.enumerate()],
    'connection_attempts': attempts,
    'new_sockets': [fd for fd in sockets() if fd not in before],
}))

# Once the master has reported something, its sender thread is running:
# pre_fork has to wait for it and then stop it.
import sentry_sdk, time
flushes = []
flush = sentry_sdk.flush
sentry_sdk.flush = lambda *args, **kwargs: (flushes.append(kwargs), flush(*args, **kwargs))[1]
sentry_sdk.capture_message('a worker was killed')
running = [t.name for t in threading.enumerate()]
config.pre_fork(None, None)
stopped = [t.name for t in threading.enumerate()]

# What a worker forked now can do with its first event. Sent or refused, it
# leaves the queue; held behind a waiter copied from the master, it stays.
read, write = os.pipe()
child = os.fork()
if child == 0:
    held = -1
    try:
        sentry_sdk.capture_message('the first event of a worker')
        queue = sentry_sdk.get_client().transport._worker._queue
        deadline = time.monotonic() + 5
        while queue.qsize() and time.monotonic() < deadline:
            time.sleep(0.05)
        held = queue.qsize()
    finally:
        os.write(write, str(held).encode())
        os._exit(0)
os.waitpid(child, 0)
print(json.dumps({
    'flushes': len(flushes),
    'running': running,
    'stopped': stopped,
    'held_by_worker': int(os.read(read, 8)),
}))
"""


def _deploy_step(workflow):
    """The "Deploy new revision" step of a workflow, without its comments."""
    text = (ROOT / '.github' / 'workflows' / workflow).read_text()
    lines = [line for line in text.splitlines() if not line.lstrip().startswith('#')]
    start = next(i for i, line in enumerate(lines) if '- name: Deploy new revision' in line)
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith('- name:')),
        len(lines),
    )
    step = '\n'.join(lines[start:end])
    # The flags below belong on the service's own update, no other command.
    assert step.count('gcloud ') == 1 and 'gcloud run services update ' in step
    return step


def _config():
    spec = importlib.util.spec_from_file_location('gunicorn_cloud_run', CONFIG)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_image_starts_gunicorn_with_the_config():
    lines = (ROOT / 'Dockerfile.gcp').read_text().splitlines()
    text = '\n'.join(line for line in lines if not line.lstrip().startswith('#'))
    command = text[text.rindex('CMD ['):]
    # One config, and this one: a second --config later in the CMD would win.
    assert re.findall(r'"--config",\s*"([^"]+)"', command) == ['ops/gunicorn_cloud_run.py'], (
        'Dockerfile.gcp no longer starts gunicorn with ops/gunicorn_cloud_run.py: '
        'the port would open before the application is loaded'
    )


def test_config_preloads_and_hooks_on_starting():
    config = _config()
    # The order is gunicorn's: with preload_app the master imports the
    # application in Arbiter.setup(), then calls on_starting, then creates the
    # listening socket. Read and run against the pinned 23.0.0; check it again
    # when the pin moves.
    assert config.preload_app is True
    assert callable(config.on_starting)


def test_load_imports_the_views_and_is_safe_to_fork_from():
    env = dict(os.environ)
    env.update({
        # Unreachable, so nothing here can touch the database the test run uses.
        'DATABASE_URL': 'postgresql://nobody@127.0.0.1:1/unreachable',
        'DEBUG': 'True',
        'PYTHONPATH': str(ROOT),
        # Sentry is on in the deployed service; nothing is sent to this address.
        'SENTRY_DSN': 'http://key@127.0.0.1:1/1',
        # A developer's .env must not decide the outcome.
        'PYTHON_DOTENV_DISABLED': '1',
    })
    done = subprocess.run(
        [sys.executable, '-c', _LOAD, str(CONFIG)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    lines = done.stdout.strip().splitlines()
    state, later = json.loads(lines[-2]), json.loads(lines[-1])
    # The URLconf, and so every view module, is imported before the fork.
    assert state['views'] is True
    assert state['sentry'] is True
    # The workers are forked from this process: a connection or socket opened
    # here would be shared by all of them, and a thread started here exists in
    # none.
    assert state['connection_attempts'] == []
    assert state['new_sockets'] == []
    assert state['threads'] == ['MainThread']
    assert state['os_threads'] in (None, 1)
    # pre_fork ran once before that state was read, with nothing to send, and
    # left the process single-threaded; with an event in flight it flushes.
    assert later['flushes'] == 1
    # Reporting started the sender; pre_fork stopped it again (#3173), and a
    # worker forked then gets its first event off its queue.
    assert len(later['running']) == 2
    assert later['stopped'] == ['MainThread']
    assert later['held_by_worker'] == 0


def test_pre_fork_never_stops_the_master(monkeypatch):
    # gunicorn's master exits on an error in this hook, and the hook reaches
    # into the SDK's internals.
    class Broken:
        def get_client(self):
            raise RuntimeError('http://key@sentry.example/1 refused')

    class Log:
        lines = []

        def warning(self, message, *args):
            self.lines.append(message % args)

    class Server:
        log = Log()

    monkeypatch.setitem(sys.modules, 'sentry_sdk', Broken())
    _config().pre_fork(Server(), None)
    # The kind of error, never its text.
    assert Server.log.lines == ['pre_fork: Sentry sender not stopped (RuntimeError)']


@pytest.mark.parametrize('workflow', WORKFLOWS)
def test_deploy_gives_the_load_longer_than_the_default_probe(workflow):
    probes = re.findall(r'--startup-probe[ =](\S+)', _deploy_step(workflow))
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


def test_production_keeps_one_instance():
    # With the load in front of the bind, a request that arrives at a service
    # scaled to zero waits in Cloud Run, which fails it after a limited time.
    # Production keeps one loaded instance so that wait does not happen.
    step = _deploy_step('deploy-prod.yml')
    # The service's minimum (--min), not a revision's (--min-instances): the
    # two are not meant to be combined.
    assert re.findall(r'--min[ =](\S+)', step) == ['1']
    text = (ROOT / '.github' / 'workflows' / 'deploy-prod.yml').read_text()
    assert '--min-instances' not in text


def test_terraform_example_starts_the_same_way():
    # A service that sets its own args replaces the image's CMD, so the example
    # has to pass the config and the probe itself.
    text = (ROOT / 'docs' / 'terraform' / 'promop.tf').read_text()
    service = text[text.index('resource "google_cloud_run_v2_service" "promop"'):]
    service = service[:service.index('resource "google_cloud_run_v2_service_iam_member"')]
    assert re.search(r'"--config",\s*"ops/gunicorn_cloud_run\.py"', service)
    probe = re.search(r'startup_probe\s*\{(.*?)\n      \}', service, re.DOTALL)
    assert probe, 'the example service sets no startup probe'
    period = int(re.search(r'period_seconds\s*=\s*(\d+)', probe.group(1)).group(1))
    threshold = int(re.search(r'failure_threshold\s*=\s*(\d+)', probe.group(1)).group(1))
    assert 240 < period * threshold <= 600
