from __future__ import absolute_import, unicode_literals
import os
from celery import Celery
from celery.schedules import crontab

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("playto")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

# Periodic task schedule
app.conf.beat_schedule = {
    "process-pending-payouts": {
        "task": "payout.tasks.process_pending_payouts",
        "schedule": 10.0,  # every 10 seconds
        "options": {"expires": 30},
    },
    "retry-stuck-payouts": {
        "task": "payout.tasks.retry_stuck_payouts_task",
        "schedule": 30.0,  # every 30 seconds
        "options": {"expires": 60},
    },
}
app.conf.timezone = "Asia/Kolkata"
