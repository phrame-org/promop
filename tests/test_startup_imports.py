"""What a web process imports before it can answer (#3150).

On a fresh Cloud Run instance the import waits on file reads from the image:
22 s at the median and four minutes at worst (#3135), so every module loaded at
startup that no request needs is time an instance cannot answer in. With a
``SENTRY_DSN`` the load was 3,641 modules, 1,745 of them there because the
Sentry SDK enables an integration for each library it finds installed and
imports the library to patch it. ``promop/sentry.py`` now names its
integrations, and the image is compiled to bytecode when it is built, the
standard library included. These tests hold both.
"""
import functools
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / 'ops' / 'gunicorn_cloud_run.py'

# Imported where the feature runs, never at startup. Each is large and is read
# from the image file by file: anthropic alone was 1,361 modules.
FEATURE_LIBRARIES = {
    'anthropic': 'the Anthropic ranker, search expansion and the wearable summaries',
    'httpx': "anthropic's and huggingface_hub's HTTP client",
    'httpx2': "anthropic's HTTP client",
    'pydantic': "anthropic's response models",
    'huggingface_hub': 'loading the embedding model and the reranker',
    'sentence_transformers': 'the embedding model and the reranker',
    'transformers': 'the embedding model and the reranker',
    'torch': 'the embedding model and the reranker',
    'docx': 'the Word export of the wearable mappings',
}

# 1,933 with a DSN and 1,870 without when this was written (macOS, Python
# 3.12); 3,641 before. Room for an ordinary dependency, not for another SDK.
MODULE_CEILING = 2300

# What the gunicorn master holds once it has loaded, from a fresh interpreter.
_LOAD = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location('gunicorn_cloud_run', sys.argv[1])
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)
config.on_starting(None)
loaded = {
    'packages': sorted({name.partition('.')[0] for name in sys.modules}),
    'modules': len(sys.modules),
}
# The master has no Sentry client once it has loaded (#3173); a worker starts
# its own, and that one is what reports.
config.post_fork(None, None)
from django.conf import settings
import sentry_sdk
print(json.dumps({
    'sentry': settings.SENTRY_ENABLED,
    'integrations': sorted(sentry_sdk.get_client().integrations),
    **loaded,
}))
"""


@functools.cache
def _loaded(dsn):
    env = dict(os.environ)
    env.update({
        # Unreachable, so nothing here can touch the database the test run uses.
        'DATABASE_URL': 'postgresql://nobody@127.0.0.1:1/unreachable',
        'DEBUG': 'True',
        'PYTHONPATH': str(ROOT),
        # A developer's .env must not decide the outcome.
        'PYTHON_DOTENV_DISABLED': '1',
    })
    env.pop('SENTRY_DSN', None)
    if dsn:
        # Nothing is sent to this address.
        env['SENTRY_DSN'] = 'http://key@127.0.0.1:1/1'
    done = subprocess.run(
        [sys.executable, '-c', _LOAD, str(CONFIG)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.fixture(scope='module', params=[True, False], ids=['sentry-on', 'sentry-off'])
def loaded(request):
    state = _loaded(request.param)
    assert state['sentry'] is request.param
    return state


def test_feature_libraries_are_not_imported_at_startup(loaded):
    found = {name: FEATURE_LIBRARIES[name] for name in FEATURE_LIBRARIES if name in loaded['packages']}
    assert not found, (
        f'imported at startup: {found}. Import it inside the function that uses it; if a '
        'Sentry integration brought it in, see auto_enabling_integrations in promop/sentry.py. '
        '`python -X importtime -c "import promop.wsgi"` shows what pulls it.'
    )


def test_startup_stays_under_the_module_ceiling(loaded):
    assert loaded['modules'] <= MODULE_CEILING, (
        f"{loaded['modules']} modules are loaded before the first request, over the "
        f'{MODULE_CEILING} this test allows. Find what was added with '
        '`python -X importtime -c "import promop.wsgi"` and import it where it is used.'
    )


def test_sentry_enables_only_the_integrations_the_project_names():
    active = set(_loaded(True)['integrations'])
    # The three promop/sentry.py passes, by the names the SDK registers them under.
    assert {'django', 'celery', 'logging'} <= active
    # Each of these imports the library it patches. They were on, unasked,
    # because the library is installed.
    assert not active & {'anthropic', 'httpx', 'httpx2', 'huggingface_hub', 'redis'}


def test_redis_is_still_imported_before_the_bind(loaded):
    # The Sentry SDK used to import it. Requests use it (the cache behind the
    # throttles, the Celery transport), so the master imports it by name.
    assert 'redis' in loaded['packages']


# What the image does not hold, or does not compile: .dockerignore, and the -x
# of the compileall step in Dockerfile.gcp.
_NOT_COMPILED = {'frontend', 'docs', 'node_modules', 'staticfiles', '__pycache__'}


def test_every_python_file_the_image_compiles_does_compile():
    # compileall fails the image build on a file that does not compile, tests
    # and scripts included, and the image is built only after a merge.
    failures = []
    for folder, folders, files in os.walk(ROOT):
        folders[:] = [name for name in folders if name not in _NOT_COMPILED and not name.startswith('.')]
        for name in files:
            if name.endswith('.py'):
                path = Path(folder) / name
                try:
                    compile(path.read_bytes(), str(path), 'exec', dont_inherit=True)
                except (SyntaxError, ValueError) as exc:
                    failures.append(f'{path.relative_to(ROOT)}: {exc}')
    assert not failures, failures


def _dockerfile_stages():
    lines = (ROOT / 'Dockerfile.gcp').read_text().splitlines()
    text = '\n'.join(line for line in lines if not line.lstrip().startswith('#'))
    text = text.replace('\\\n', ' ')
    stages = re.split(r'^(?=FROM )', text, flags=re.MULTILINE)[1:]
    return text, stages[0], stages[-1]


def test_image_compiles_the_project_to_bytecode():
    text, backend, final = _dockerfile_stages()
    runs = re.findall(r'^RUN (.*)$', backend, re.MULTILINE)
    # The last command of the stage the final image takes /app from: the
    # bytecode is used without a look at its source, so nothing may change a
    # .py under /app once it is written.
    assert re.fullmatch(r'python -m compileall\b.* /app', runs[-1]), (
        'Dockerfile.gcp no longer ends its backend stage by compiling /app: '
        'every fresh instance would compile the project at startup'
    )
    assert backend.index('COPY . .') < backend.index(runs[-1])
    assert '--invalidation-mode unchecked-hash' in runs[-1]
    assert 'COPY --from=backend /app /app' in final


def test_image_compiles_the_standard_library_to_bytecode():
    # The official Python image ships no bytecode for it.
    text, backend, final = _dockerfile_stages()
    compiled = re.search(r'^RUN python -m compileall\b.* /usr/local/lib/python3\.12$', final, re.MULTILINE)
    assert compiled, 'Dockerfile.gcp no longer compiles the standard library in its final stage'
    assert '--invalidation-mode unchecked-hash' in compiled.group(0)
    # site-packages arrives compiled by pip, after this step and outside it.
    assert "-x '/site-packages/'" in compiled.group(0)
    assert compiled.start() < final.index('COPY --from=backend /usr/local/lib/python3.12/site-packages')


def test_image_reads_the_bytecode_it_compiled():
    text, backend, final = _dockerfile_stages()
    # Bytecode is named for the interpreter that wrote it, so both stages run the same one.
    bases = re.findall(r'^FROM (python:\S+)', text, re.MULTILINE)
    assert len(bases) == 2 and bases[0] == bases[1]
    # Either of these makes the interpreter look for its bytecode somewhere else.
    assert not re.search(r'PYTHONOPTIMIZE|PYTHONPYCACHEPREFIX', text)
