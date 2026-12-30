"""Enforce application suites only when the detected change scope needs them."""
import os
import sys


def _optional_job_passes(*, detected, required, result):
    """A job that runs only when its paths changed: success if required, else skipped."""
    if detected and required == 'false':
        return result == 'skipped'
    return result == 'success'


def application_ci_passes(*, changes, docs_only, backend_required, backend, frontend,
                          browser_required=None, browser=None,
                          fresh_migrate_required=None, fresh_migrate=None):
    detected = changes == 'success'
    if detected and docs_only == 'true':
        return True
    # Unknown scope or failed detection must retain full application coverage.
    backend_scope_skipped = detected and backend_required == 'false'
    backend_passes = backend == 'success' or (backend_scope_skipped and backend == 'skipped')
    if not (frontend == 'success' and backend_passes):
        return False
    # The Athena browser smoke test and the empty-database migrate are path
    # gated jobs that used to be judged by a separate "Backend tests" job.
    # None means "not reported" (older callers), which is not checked.
    if browser is not None and not backend_scope_skipped:
        if not _optional_job_passes(detected=detected, required=browser_required, result=browser):
            return False
    if fresh_migrate is not None and not backend_scope_skipped:
        if not _optional_job_passes(detected=detected, required=fresh_migrate_required,
                                    result=fresh_migrate):
            return False
    return True


if __name__ == '__main__':
    passed = application_ci_passes(
        changes=os.environ.get('CHANGES_RESULT', ''),
        docs_only=os.environ.get('DOCS_ONLY', ''),
        backend_required=os.environ.get('BACKEND_REQUIRED', ''),
        backend=os.environ.get('BACKEND_RESULT', ''),
        frontend=os.environ.get('FRONTEND_RESULT', ''),
        browser_required=os.environ.get('BROWSER_REQUIRED', ''),
        browser=os.environ.get('BROWSER_RESULT', ''),
        fresh_migrate_required=os.environ.get('FRESH_MIGRATE_REQUIRED', ''),
        fresh_migrate=os.environ.get('FRESH_MIGRATE_RESULT', ''),
    )
    print('Application CI passed.' if passed else 'Required application suites did not pass.')
    sys.exit(0 if passed else 1)
