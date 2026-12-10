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

# What the master holds when it forks, printed by a fresh interpreter. Attempts
# to connect are recorded, not only connections left open: one made inside a
# try/except would fail quietly against the unreachable database used here and
# succeed in production.
_LOAD = """
import importlib.util, json, logging, os, stat, sys, threading, time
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

# What gunicorn's master does between forks: it logs a worker it killed, at a
# level Sentry reports, from its main loop and from its SIGCHLD handler.
import sentry_sdk
from django.conf import settings
logging.getLogger('gunicorn.error').critical('WORKER TIMEOUT (pid:%s)', 7)
logging.getLogger('gunicorn.error').error('Worker (pid:%s) was sent SIGKILL!', 7)
reported = sentry_sdk.capture_message('from the master')

tasks = '/proc/self/task'
state = {
    'views': 'patient_portal.api.views' in sys.modules,
    'sentry': settings.SENTRY_ENABLED,
    'master_transport': repr(sentry_sdk.get_client().transport),
    'master_reported': reported,
    # Python threads, and on Linux every thread of the process.
    'threads': [t.name for t in threading.enumerate()],
    'os_threads': len(os.listdir(tasks)) if os.path.isdir(tasks) else None,
    'connection_attempts': attempts,
    'new_sockets': [fd for fd in sockets() if fd not in before],
}

# A worker: forked from that state, it starts its own client. Its first event
# has to leave its queue, sent or refused; held, it stays.
read, write = os.pipe()
child = os.fork()
if child == 0:
    worker = {}
    try:
        os.close(read)
        config.post_fork(None, None)
        client = sentry_sdk.get_client()
        worker['has_transport'] = client.transport is not None
        sentry_sdk.capture_message('the first event of a worker')
        queue = client.transport._worker._queue
        deadline = time.monotonic() + 5
        while queue.qsize() and time.monotonic() < deadline:
            time.sleep(0.05)
        worker['held'] = queue.qsize()
        worker['sender'] = client.transport._worker.is_alive
    finally:
        os.write(write, json.dumps(worker).encode())
        os._exit(0)
os.close(write)
os.waitpid(child, 0)
state['worker'] = json.loads(os.read(read, 4096) or b'null')
# The master's own client is as it was.
state['master_transport_after'] = repr(sentry_sdk.get_client().transport)
print(json.dumps(state))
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
    # gunicorn calls it in each worker, straight after the fork.
    assert callable(config.post_fork)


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
    state = json.loads(done.stdout.strip().splitlines()[-1])
    # The URLconf, and so every view module, is imported before the fork.
    assert state['views'] is True
    assert state['sentry'] is True
    # The master reports nothing once it has loaded, whatever it logs (#3173).
    assert state['master_transport'] == 'None'
    assert state['master_reported'] is None
    assert state['master_transport_after'] == 'None'
    # The workers are forked from this process: a connection or socket opened
    # here would be shared by all of them, and a thread started here exists in
    # none. This is the state after the master has logged a worker's death,
    # so it holds for a replacement worker as for the first ones.
    assert state['connection_attempts'] == []
    assert state['new_sockets'] == []
    assert state['threads'] == ['MainThread']
    assert state['os_threads'] in (None, 1)
    # A worker has a client of its own, and its first event is not held.
    assert state['worker'] == {'has_transport': True, 'held': 0, 'sender': True}


@pytest.mark.parametrize('hook', ['on_starting', 'post_fork'])
def test_a_sentry_failure_stops_neither_the_master_nor_a_worker(hook, monkeypatch, settings):
    # gunicorn's master exits on an error in on_starting, and a worker that
    # fails in post_fork takes the master with it.
    class Log:
        def __init__(self):
            self.lines = []

        def warning(self, message, *args):
            self.lines.append(message % args)

    class Server:
        log = Log()

    def broken(*args, **kwargs):
        raise RuntimeError('http://key@sentry.example/1 refused')

    config = _config()
    if hook == 'on_starting':
        monkeypatch.setitem(sys.modules, 'sentry_sdk', type('Sdk', (), {'get_client': broken})())
        config._stop_reporting(Server)
    else:
        import promop.sentry

        monkeypatch.setattr(promop.sentry, 'init_sentry', broken)
        settings.SENTRY_ENABLED = True
        config.post_fork(Server, None)
    # One line, naming the kind of error and never its text.
    assert len(Server.log.lines) == 1
    assert Server.log.lines[0].endswith('(RuntimeError)')
    assert 'sentry.example' not in Server.log.lines[0]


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
