"""
Celery tasks for payout processing.

Tasks are designed with idempotency in mind — each task can safely
run multiple times because the payout state machine prevents
backward transitions. Acks are late so a worker crash re-queues the
task rather than silently dropping it.
"""
import logging
from celery import shared_task
from django.db import transaction

from payout.services import process_payout, retry_stuck_payouts

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=5,  # 5s base, becomes 5, 25, 125 with backoff
    autoretry_for=(Exception,),
    acks_late=True,
    reject_on_worker_lost=True,
)
def process_payout_task(self, payout_id: int):
    """
    Process a single payout.

    Idempotency: if this task runs twice for the same payout, the
    state machine guards prevent double-processing. A COMPLETED or
    FAILED payout is skipped.

    Retry: Celery's autoretry_for with exponential backoff handles
    transient failures. The payout remains in PROCESSING and the
    retry_stuck_payouts periodic task reaps stuck ones.
    """
    try:
        result = process_payout(payout_id)
        return {"payout_id": payout_id, "status": result}
    except Exception as exc:
        logger.exception("Error processing payout %s", payout_id)
        raise self.retry(exc=exc, countdown=5 ** self.request.retries)


@shared_task(
    acks_late=True,
    reject_on_worker_lost=True,
)
def process_pending_payouts():
    """
    Pick up all PENDING payouts and enqueue them for processing.

    This is the main entry point — typically run on a schedule
    (every 5-10 seconds) to drain the pending queue.
    """
    from payout.models import Payout

    pending = Payout.objects.filter(status=Payout.Status.PENDING).order_by("created_at")

    count = 0
    for payout in pending:
        process_payout_task.delay(payout.id)
        count += 1

    return {"enqueued": count}


@shared_task(
    acks_late=True,
    reject_on_worker_lost=True,
)
def retry_stuck_payouts_task():
    """
    Find payouts stuck in PROCESSING and retry them.

    This is the safety net for the 10% hang case. Run periodically
    (every 15-30 seconds) to keep the pipeline moving.
    """
    retry_stuck_payouts()
    return {"retried": True}
