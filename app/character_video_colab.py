"""Narrowly scoped, token-authenticated handoff for a temporary Colab worker."""

import hashlib
import hmac
import re
import secrets
import time


TASK_LEASE_SECONDS = 6 * 60 * 60


def create_worker_token():
    return secrets.token_urlsafe(32)


def token_hash(token):
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def verify_worker_token(token, expected_hash):
    if not isinstance(expected_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_hash):
        return False
    return hmac.compare_digest(token_hash(token), expected_hash)


def verify_job_token(job_id, token, job_tokens, now=None):
    now = float(now if now is not None else time.time())
    entry = (job_tokens or {}).get(str(job_id))
    if not isinstance(entry, dict) or float(entry.get("expires_at") or 0) <= now:
        return False
    return verify_worker_token(token, entry.get("token_hash"))


def claim_next_job(jobs, job_tokens, now=None):
    """Claim the oldest queued task, or reclaim a worker lease that expired."""
    now = float(now if now is not None else time.time())
    candidates = []
    for job_id, job in (jobs or {}).items():
        if not isinstance(job, dict) or not re.fullmatch(r"[a-f0-9]{32}", str(job_id)):
            continue
        status = job.get("status")
        if status == "lipsync_queued":
            candidates.append((float(job.get("created_at") or 0), str(job_id), job))
        elif status == "lipsync_processing":
            old_claim = (job_tokens or {}).get(str(job_id), {})
            if not isinstance(old_claim, dict) or float(old_claim.get("expires_at") or 0) <= now:
                candidates.append((float(job.get("created_at") or 0), str(job_id), job))
    if not candidates:
        return None

    _, job_id, job = min(candidates, key=lambda item: (item[0], item[1]))
    task_token = create_worker_token()
    job_tokens[job_id] = {
        "token_hash": token_hash(task_token),
        "expires_at": now + TASK_LEASE_SECONDS,
    }
    job.update({
        "status": "lipsync_processing",
        "lipsync_status": "processing",
        "lipsync_claimed_at": now,
        "updated_at": now,
        "error": "",
    })
    return {"job": job, "task_token": task_token}