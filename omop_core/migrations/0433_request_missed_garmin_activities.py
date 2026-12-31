"""Ask Garmin to send again the activities of already-connected accounts (#3440).

A pushed activity was not listed as a workout before #3440, and Garmin does not
resend one by itself, so those rides and runs stayed off the Workouts list. This
queues one backfill request of ``activities`` per connected account, once: from
when the account connected (at least the last week), 85 days at most, in spans of
30 days, newest first, a minute apart. The sessions arrive at the webhook as any
push does. With no broker nothing is asked; ``POST /api/v1/garmin/backfill/``
remains.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import migrations, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_DAYS, MIN_DAYS, SPAN_DAYS = 85, 7, 30
END_LAG = timedelta(seconds=60)
SPACING_SECONDS = 70


def spans(connected_at, now):
    """(start, end) epoch seconds to ask for, newest first."""
    end = now - END_LAG
    start = max(end - timedelta(days=MAX_DAYS),
                min(connected_at - timedelta(days=1), end - timedelta(days=MIN_DAYS)))
    while end > start:
        begin = max(start, end - timedelta(days=SPAN_DAYS))
        yield int(begin.timestamp()), int(end.timestamp())
        end = begin


def request_missed_activities(apps, schema_editor):
    if not getattr(settings, 'CELERY_BROKER_URL', ''):
        return
    GarminConnection = apps.get_model('omop_core', 'GarminConnection')
    now = timezone.now()
    asks = [
        (row.person_id, start, end)
        for row in GarminConnection.objects.order_by('pk')
        if 'ACTIVITY_EXPORT' in (row.permissions or [])
        for start, end in spans(row.connected_at, now)
    ]
    if not asks:
        return

    def queue():
        from patient_portal.tasks import garmin_backfill_type_task

        try:
            for i, (person_id, start, end) in enumerate(asks):
                garmin_backfill_type_task.apply_async(
                    args=[person_id, 'activities', start, end], countdown=i * SPACING_SECONDS)
        except Exception as exc:     # a broker outage must not fail the deploy
            logger.warning('garmin_activity_backfill_not_queued error=%s', type(exc).__name__)
        else:
            logger.info('garmin_activity_backfill_queued requests=%s', len(asks))

    transaction.on_commit(queue, using=schema_editor.connection.alias)


class Migration(migrations.Migration):
    dependencies = [('omop_core', '0407_sccm_upper_source_code_index')]

    operations = [migrations.RunPython(request_missed_activities, migrations.RunPython.noop)]
