"""gunicorn settings for the Cloud Run image (``Dockerfile.gcp``), #3135.

Cloud Run sends an instance traffic once its startup probe passes, and the
probe is a TCP connect to the port. gunicorn's master binds the port before
its workers import the application, so without this file the probe passes
about a second after the container starts, while the import that follows takes
22 s on a typical fresh instance and has taken 242 s. Every request sent in
that time waits on an instance that cannot answer, and a rollout moves traffic
off the old revision that could.

With ``preload_app`` the master imports the application before it creates the
listening socket, so "listening" means "can answer". The import also runs once
instead of once per worker, during startup, which is the one time Cloud Run
gives an instance CPU with no request in flight.

The deploy workflows give the startup probe 600 s, Cloud Run's maximum. Keep
the two together: the default probe gives up at 240 s and would kill an
instance whose import ran longer.

Nothing the import does may open a database connection or start a thread: the
workers are forked from this process and would share it.
``tests/test_gunicorn_cloud_run.py`` holds the import to that.
"""
import sys

preload_app = True


def on_starting(server):
    """Import the URLconf, and with it every view module, before the bind.

    ``preload_app`` imports ``promop.wsgi``, which sets Django up and builds
    the middleware. Django imports the URLconf on the first request, which on
    a fresh instance is several more seconds of the same file reads, paid by
    whoever sends that request, once per worker.
    """
    import promop.wsgi  # noqa: F401  (already imported by preload_app)
    from django.urls import get_resolver

    get_resolver().url_patterns

    # The cache behind the throttles and the Celery transport import redis when
    # they are first used, which is the first request (#3150). The Sentry SDK
    # used to import it here as a side effect of patching it.
    import redis  # noqa: F401


def pre_fork(server, worker):
    """Let Sentry finish sending before a worker is forked.

    Settings are now imported in the master, so Sentry is initialised there
    and reports what the master logs: a worker it killed, for one. The
    replacement is forked a moment later. Forked while Sentry's sender thread
    is mid-send, the child would inherit its queue and could send the event a
    second time.

    Only when that thread is already running: ``flush`` starts it otherwise,
    and the first workers must be forked from a process with one thread. The
    thread is reached through the SDK's internals, so an SDK that moves them
    means no flush here, never an error.
    """
    sentry_sdk = sys.modules.get('sentry_sdk')
    if sentry_sdk is None:
        return
    transport = getattr(sentry_sdk.get_client(), 'transport', None)
    sender = getattr(transport, '_worker', None)
    if getattr(sender, 'is_alive', False) is True:
        sentry_sdk.flush(timeout=2)
