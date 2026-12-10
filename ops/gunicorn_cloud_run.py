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
workers are forked from this process and would share it. For the same reason
the master stops reporting to Sentry once the application is loaded, and each
worker starts a Sentry client of its own (#3173).
``tests/test_gunicorn_cloud_run.py`` holds the master to that.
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

    _stop_reporting(server)


def _stop_reporting(server):
    """Close the master's Sentry client, now that the application is loaded.

    Importing settings initialised Sentry in this process. Left open, the
    master reports what gunicorn logs about its workers, and that cost more
    than the reports were worth:

    - gunicorn logs a worker's death from inside its SIGCHLD handler. The
      first report starts the SDK's sender thread while holding a lock, and a
      second worker dying in that moment runs the handler again, inside the
      first, where it waits for the same lock for good. The master then
      neither reaps nor replaces workers, with the port still open.
    - a fork copies the client without its sender thread. A worker forked
      after the master had reported inherited a queue whose waiter nothing
      there would wake, and held its own first event behind it; it also
      inherited the master's open connection to Sentry, which both processes
      then wrote on.

    Closed, the master has no queue, thread or connection to pass on, at the
    first fork or any later one. What it logs (``WORKER TIMEOUT``, a worker
    killed) goes to the instance's log only, as it did before the application
    was loaded here. An import that fails is still reported: this runs after
    the load. ``post_fork`` gives each worker its own client.

    gunicorn's master exits on an error in ``on_starting``, so a failure is
    logged and the start goes ahead.
    """
    sentry_sdk = sys.modules.get('sentry_sdk')
    if sentry_sdk is None:
        return
    try:
        sentry_sdk.get_client().close(timeout=2)
    except Exception as error:  # noqa: BLE001
        _warn(server, 'on_starting: Sentry left open in the master (%s)', error)


def post_fork(server, worker):
    """Start the worker's own Sentry client.

    The worker is a copy of the master, whose client is closed. Initialising
    here gives the worker what it had when it imported settings itself: a
    client created in the process that uses it, with its own queue, sender
    thread and connection. The integrations were installed when the master
    loaded and are not installed twice.

    An error here would stop the worker from booting, and gunicorn then stops
    the master, so a failure is logged and the worker serves without Sentry.
    """
    try:
        from django.conf import settings

        if getattr(settings, 'SENTRY_ENABLED', False):
            from promop.sentry import init_sentry

            init_sentry(settings.DEBUG)
    except Exception as error:  # noqa: BLE001
        _warn(server, 'post_fork: worker has no Sentry client (%s)', error)


def _warn(server, message, error):
    log = getattr(server, 'log', None)
    if log is not None:
        # The class only: an SDK error can quote the address it sends to.
        log.warning(message, type(error).__name__)
