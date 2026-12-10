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
    """Leave the master with one thread before a worker is forked.

    Settings are imported in the master, so Sentry is initialised there and
    reports what the master logs: a worker it killed, for one. Reporting
    starts the SDK's sender thread, and the replacement worker is forked a
    moment later. A fork copies that thread's state without the thread:

    - forked while it is mid-send, the worker inherits the queued event and
      could send it a second time, so the queue is flushed first;
    - forked while it waits on its queue, the worker inherits a waiter that
      nothing there will ever wake. Its own sender queues behind it, and the
      worker's first event stays queued until it submits a second (#3173).
      So the sender is stopped and joined; the master's next event starts it
      again.

    Only when that thread is already running: ``flush`` starts it otherwise.
    The flush and the join each give up after two seconds, so a Sentry that
    does not answer delays a fork by four at most and can leave the thread
    running. The thread is reached through the SDK's internals: an SDK that
    moves them means nothing is done here. Nothing here may stop the master,
    which exits on an error in this hook, so a failure is logged and the
    fork goes ahead.
    """
    sentry_sdk = sys.modules.get('sentry_sdk')
    if sentry_sdk is None:
        return
    try:
        transport = getattr(sentry_sdk.get_client(), 'transport', None)
        sender = getattr(transport, '_worker', None)
        if getattr(sender, 'is_alive', False) is not True:
            return
        sentry_sdk.flush(timeout=2)
        thread = getattr(sender, '_thread', None)
        stop = getattr(sender, 'kill', None)
        if thread is not None and callable(stop):
            stop()
            thread.join(2)
    except Exception as error:  # noqa: BLE001
        log = getattr(server, 'log', None)
        if log is not None:
            # The class only: a transport error can quote the address it sent to.
            log.warning('pre_fork: Sentry sender not stopped (%s)', type(error).__name__)
