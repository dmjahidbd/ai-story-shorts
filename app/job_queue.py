#!/usr/bin/env python3
"""AI Content Platform — SQLite-based job queue with background worker.

Manages background jobs for scene generation, video rendering, uploads, etc.
Supports retry with exponential backoff, per-scene regeneration, and resume
after interruption.
"""
import json
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Optional

from db import execute, fetch_all_no_commit, insert_and_return_id
from models import Job, Log

logger = logging.getLogger(__name__)

# Job type handlers registry
_job_handlers: Dict[str, Callable] = {}


def register_handler(job_type: str, handler: Callable) -> None:
    """Register a handler function for a job type.

    Args:
        job_type: The job type string (e.g., 'generate_scene', 'render_video')
        handler: Callable that takes a Job dict and returns True on success
    """
    _job_handlers[job_type] = handler


def get_handler(job_type: str) -> Optional[Callable]:
    """Get the handler for a job type."""
    return _job_handlers.get(job_type)


def queue_job(
    job_type: str,
    project_id: Optional[int] = None,
    scene_id: Optional[int] = None,
    metadata: Optional[Dict[str, Any]] = None,
    max_retries: int = 3,
) -> int:
    """Add a new job to the queue.

    Args:
        job_type: Type of job (e.g., 'generate_scene', 'render_video')
        project_id: Optional project ID
        scene_id: Optional scene ID
        metadata: Optional job-specific data
        max_retries: Maximum retry attempts

    Returns:
        The job ID
    """
    return insert_and_return_id(
        """
        INSERT INTO jobs (project_id, job_type, scene_id, status, max_retries, metadata)
        VALUES (:project_id, :job_type, :scene_id, 'pending', :max_retries, :metadata)
        """,
        {
            "project_id": project_id,
            "job_type": job_type,
            "scene_id": scene_id,
            "max_retries": max_retries,
            "metadata": json.dumps(metadata or {}),
        }
    )


def queue_scene_generation(story_id: int, scene_ids: list) -> list:
    """Queue generation jobs for multiple scenes.

    Args:
        story_id: The story ID
        scene_ids: List of scene IDs to generate

    Returns:
        List of job IDs created
    """
    job_ids = []
    for scene_id in scene_ids:
        job_id = queue_job(
            job_type="generate_scene",
            scene_id=scene_id,
            metadata={"story_id": story_id},
        )
        job_ids.append(job_id)
    return job_ids


def retry_failed_jobs() -> int:
    """Re-queue failed jobs that haven't exceeded max retries.

    Returns:
        Number of jobs re-queued
    """
    jobs = fetch_all_no_commit(
        """
        SELECT * FROM jobs
        WHERE status = 'failed' AND retry_count < max_retries
        """
    )
    count = 0
    for job in jobs:
        retry_count = job["retry_count"] + 1
        # Exponential backoff: 1min, 2min, 4min, 8min, etc.
        backoff_minutes = 2 ** (retry_count - 1)
        next_retry = (datetime.now() + timedelta(minutes=backoff_minutes)).isoformat()

        execute(
            """
            UPDATE jobs SET status = 'pending', retry_count = :retry_count,
                next_retry = :next_retry, error = NULL
            WHERE id = :id
            """,
            {
                "id": job["id"],
                "retry_count": retry_count,
                "next_retry": next_retry,
            }
        )
        count += 1
    return count


def reset_stale_processing_jobs() -> int:
    """Reset jobs stuck in 'processing' state (server crashed).

    Returns:
        Number of jobs reset
    """
    # Jobs stuck in processing for more than 1 hour
    cutoff = (datetime.now() - timedelta(hours=1)).isoformat()
    jobs = fetch_all_no_commit(
        """
        SELECT * FROM jobs
        WHERE status = 'processing' AND started_at < :cutoff
        """,
        {"cutoff": cutoff}
    )
    count = 0
    for job in jobs:
        execute(
            "UPDATE jobs SET status = 'pending', started_at = NULL WHERE id = :id",
            {"id": job["id"]}
        )
        count += 1
    return count


class JobWorker:
    """Background thread that processes jobs from the queue."""

    def __init__(self, poll_interval: float = 5.0):
        """Initialize the job worker.

        Args:
            poll_interval: Seconds between queue polls
        """
        self.poll_interval = poll_interval
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._current_job: Optional[Job] = None

    def start(self) -> None:
        """Start the background worker thread."""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        logger.info("Job worker started")
        Log.add("INFO", "job_queue", "Job worker started")

    def stop(self) -> None:
        """Stop the background worker thread."""
        self._running = False
        if self._thread:
            self._thread.join(timeout=10)
        logger.info("Job worker stopped")
        Log.add("INFO", "job_queue", "Job worker stopped")

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def current_job(self) -> Optional[Job]:
        return self._current_job

    def _run(self) -> None:
        """Main loop for the worker thread."""
        while self._running:
            try:
                # Reset stale jobs on first iteration
                if not self._current_job:
                    stale = reset_stale_processing_jobs()
                    if stale:
                        logger.info(f"Reset {stale} stale processing jobs")

                # Get next pending job
                jobs = Job.get_pending(limit=1)
                if not jobs:
                    time.sleep(self.poll_interval)
                    continue

                job = jobs[0]
                self._process_job(job)
            except Exception as e:
                logger.error(f"Job worker error: {e}")
                Log.add("ERROR", "job_queue", f"Worker error: {e}", str(e))
                time.sleep(self.poll_interval)

    def _process_job(self, job: Job) -> None:
        """Process a single job.

        Args:
            job: The job to process
        """
        self._current_job = job
        handler = get_handler(job.job_type)

        if handler is None:
            logger.warning(f"No handler for job type: {job.job_type}")
            job.status = "failed"
            job.error = f"No handler for job type: {job.job_type}"
            job.completed_at = datetime.now().isoformat()
            job.save()
            Log.add("WARNING", "job_queue", f"No handler for job type: {job.job_type}")
            self._current_job = None
            return

        # Mark as processing
        job.status = "processing"
        job.started_at = datetime.now().isoformat()
        job.save()

        logger.info(f"Processing job {job.id} ({job.job_type})")
        Log.add("INFO", "job_queue", f"Processing job {job.id} ({job.job_type})")

        try:
            success = handler(job.to_dict())
            if success:
                job.status = "completed"
                job.progress = 100.0
                job.completed_at = datetime.now().isoformat()
                job.save()
                logger.info(f"Job {job.id} completed")
                Log.add("INFO", "job_queue", f"Job {job.id} completed")
            else:
                self._handle_failure(job, "Handler returned False")
        except Exception as e:
            logger.error(f"Job {job.id} failed: {e}")
            self._handle_failure(job, str(e))

        self._current_job = None

    def _handle_failure(self, job: Job, error: str) -> None:
        """Handle a job failure.

        Args:
            job: The failed job
            error: Error message
        """
        job.error = error
        job.completed_at = datetime.now().isoformat()

        if job.retry_count < job.max_retries:
            # Schedule retry with exponential backoff
            job.retry_count += 1
            backoff_minutes = 2 ** (job.retry_count - 1)
            job.next_retry = (datetime.now() + timedelta(minutes=backoff_minutes)).isoformat()
            job.status = "pending"
            logger.info(f"Job {job.id} will retry in {backoff_minutes} minutes")
        else:
            job.status = "failed"
            logger.error(f"Job {job.id} failed after {job.retry_count} retries")
            Log.add("ERROR", "job_queue", f"Job {job.id} failed after {job.retry_count} retries: {error}", error)

        job.save()


# Global job worker instance
_worker: Optional[JobWorker] = None


def get_worker() -> JobWorker:
    """Get or create the global job worker."""
    global _worker
    if _worker is None:
        _worker = JobWorker()
    return _worker


def start_worker(poll_interval: float = 5.0) -> JobWorker:
    """Start the global job worker.

    Args:
        poll_interval: Seconds between queue polls

    Returns:
        The job worker instance
    """
    global _worker
    _worker = JobWorker(poll_interval)
    _worker.start()
    return _worker


def stop_worker() -> None:
    """Stop the global job worker."""
    global _worker
    if _worker:
        _worker.stop()
        _worker = None
