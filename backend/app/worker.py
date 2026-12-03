"""Celery worker.

Run a worker with:  celery -A app.worker.celery_app worker --loglevel=info
The API falls back to synchronous processing when CELERY_ENABLED is not true
or the broker is unreachable, so the app works fully without Redis/Celery.

TRACEN Topic 15: a failed task is retried with exponential backoff +
jitter (Celery retry_backoff + retry_jitter) up to the job's max_attempts;
when attempts are exhausted run_processing() moves the job to the
dead-letter queue ("dead_letter") instead of retrying forever.
"""
import os

from celery import Celery

from app.config import settings
from app.resilience import backoff_delay

celery_app = Celery("meetscribe", broker=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
                    backend=os.environ.get("REDIS_URL", "redis://localhost:6379/0"))


@celery_app.task(bind=True, name="meetscribe.process_meeting", max_retries=3)
def process_meeting_task(self, meeting_id: str, job_id: str):
    from app.database import SessionLocal
    from app.models import Job, Meeting
    from app.services.jobs import run_processing
    db = SessionLocal()
    try:
        meeting = db.query(Meeting).filter(Meeting.id == meeting_id).first()
        job = db.query(Job).filter(Job.id == job_id).first()
        if not meeting or not job:
            return
        run_processing(db, meeting, job)
        db.refresh(job)
        # Retryable failure with attempts left: re-queue with backoff + jitter.
        if job.status == "failed" and (job.attempts or 0) < (job.max_attempts or settings.job_max_attempts):
            raise self.retry(
                countdown=backoff_delay(job.attempts or 1,
                                        base=settings.job_retry_base_seconds),
                max_retries=settings.job_max_attempts)
    finally:
        db.close()
