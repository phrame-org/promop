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
import signal
import sys
import threading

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
    """Take Sentry out of the master, now that the application is loaded.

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

    So the client is closed, which sends anything the load itself reported;
    its sender thread is joined and its connections dropped, since a fork
    would copy both; and the SDK is left with no client at all, so that a
    line the master logs costs it nothing. What the master logs
    (``WORKER TIMEOUT``, a worker killed) goes to the instance's log only, as
    it did before the application was loaded here. ``post_fork`` gives each
    worker its own client.

    The close and the join each give up after two seconds: a Sentry that
    does not answer can leave the sender finishing in the background, which
    no worker depends on. A load that fails is reported before this runs,
    except where gunicorn handles the error itself (it prints a
    ``RuntimeError`` and exits). gunicorn's master exits on an error in
    ``on_starting``, so a failure here is logged and the start goes ahead.
    """
    sentry_sdk = sys.modules.get('sentry_sdk')
    if sentry_sdk is None:
        return
    try:
        client = sentry_sdk.get_client()
        transport = getattr(client, 'transport', None)
        # Sends what is queued, then tells the sender thread to stop. It
        # starts that thread to do so, even with nothing to send.
        client.close(timeout=2)
        sentry_sdk.get_global_scope().set_client(None)
        for thread in threading.enumerate():
            if thread.name.startswith('sentry-sdk.') and thread is not threading.current_thread():
                thread.join(2)
        drop = getattr(getattr(transport, '_pool', None), 'clear', None)
        if callable(drop):
            drop()
    except Exception as error:  # noqa: BLE001
        _warn(server, 'on_starting: Sentry not fully closed in the master (%s)', error)


def post_fork(server, worker):
    """Start the worker's own Sentry client.

    The worker is a copy of the master, which has no client. Initialising
    here gives the worker what it had when it imported settings itself: a
    client created in the process that uses it, with its own queue, sender
    thread and connection. The integrations were installed when the master
    loaded and are not installed twice.

    gunicorn calls this before the worker has replaced the master's signal
    handlers, and the SDK runs ``git`` to name the release when no variable
    does. The master's SIGCHLD handler would reap that process here and log
    it as a worker that died, so the handler is reset first, as the worker
    itself does a moment later.

    An error here would stop the worker from booting, and gunicorn then stops
    the master, so a failure is logged and the worker serves without Sentry.
    """
    try:
        from django.conf import settings

        if getattr(settings, 'SENTRY_ENABLED', False):
            from promop.sentry import init_sentry

            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            init_sentry(settings.DEBUG)
    except Exception as error:  # noqa: BLE001
        _warn(server, 'post_fork: worker has no Sentry client (%s)', error)


def _warn(server, message, error):
    log = getattr(server, 'log', None)
    if log is not None:
        # The class only: an SDK error can quote the address it sends to.
        log.warning(message, type(error).__name__)
