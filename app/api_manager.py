#!/usr/bin/env python3
"""AI Content Platform — centralized API management with quota tracking.

Tracks daily usage per key, enforces FREE_ONLY_MODE, detects quota exhaustion,
and auto-resumes after reset times.
"""
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from db import execute, fetch_all_no_commit, insert_and_return_id
from models import APIKey, AutomationSetting, Log

logger = logging.getLogger(__name__)

# Known free providers/models
FREE_PROVIDERS = {
    "pollinations",  # completely free, no key needed
    "groq",  # free tier
    "openrouter",  # has free models
}

FREE_MODELS = {
    # OpenRouter free models
    "meta-llama/llama-3-8b-instruct:free",
    "microsoft/phi-3-mini-128k-instruct:free",
    "mistralai/mistral-7b-instruct:free",
    # Groq free models
    "llama-3.1-8b-instant",
    "llama3-8b-8192",
    "llama3-70b-8192",
    "mixtral-8x7b-32768",
    "gemma-7b-it",
}


def is_free_provider(provider: str, model: str = "") -> bool:
    """Check if a provider/model combination is free.

    Args:
        provider: Provider name
        model: Model name (optional)

    Returns:
        True if the provider/model is free
    """
    if provider in FREE_PROVIDERS:
        return True
    if model in FREE_MODELS:
        return True
    return False


def is_free_only_mode() -> bool:
    """Check if FREE_ONLY_MODE is enabled.

    Returns:
        True if only free APIs should be used
    """
    return AutomationSetting.is_enabled("free_only_mode", default=True)


def can_use_provider(provider: str, model: str = "") -> tuple:
    """Check if a provider can be used given current settings.

    Args:
        provider: Provider name
        model: Model name (optional)

    Returns:
        Tuple of (can_use: bool, reason: str)
    """
    free_only = is_free_only_mode()
    if free_only and not is_free_provider(provider, model):
        return False, f"Paid provider '{provider}' blocked by FREE_ONLY_MODE"
    return True, "OK"


def get_available_keys(provider: str) -> List[Dict[str, Any]]:
    """Get available API keys for a provider.

    Args:
        provider: Provider name

    Returns:
        List of API key dicts that are available (not rate-limited)
    """
    keys = APIKey.list_by_provider(provider)
    available = []
    now = datetime.now()

    for key in keys:
        # Check if key is within daily limit
        if key.daily_limit > 0 and key.daily_used >= key.daily_limit:
            # Check if reset time has passed
            if key.reset_time:
                try:
                    reset = datetime.fromisoformat(key.reset_time)
                    if reset > now:
                        continue  # Still waiting for reset
                    else:
                        # Reset has passed, reset the counter
                        execute(
                            "UPDATE api_keys SET daily_used = 0, failed_requests = 0, reset_time = NULL WHERE id = :id",
                            {"id": key.id}
                        )
                except ValueError:
                    pass

        # Check if key is rate-limited
        if key.reset_time:
            try:
                reset = datetime.fromisoformat(key.reset_time)
                if reset > now:
                    continue  # Still rate-limited
            except ValueError:
                pass

        available.append(key.to_dict())

    return available


def record_api_usage(
    provider: str,
    model: str = "",
    key_id: Optional[int] = None,
    success: bool = True,
    tokens_used: int = 0,
    cost: float = 0.0,
) -> None:
    """Record an API call in the usage log.

    Args:
        provider: Provider name
        model: Model name
        key_id: API key ID (optional)
        success: Whether the call succeeded
        tokens_used: Number of tokens used
        cost: Estimated cost
    """
    today = datetime.now().strftime("%Y-%m-%d")

    # Update daily usage for the key
    if key_id:
        if success:
            execute(
                """
                UPDATE api_keys SET daily_used = daily_used + 1, last_used = datetime('now')
                WHERE id = :id
                """,
                {"id": key_id}
            )
        else:
            execute(
                """
                UPDATE api_keys SET failed_requests = failed_requests + 1, last_used = datetime('now')
                WHERE id = :id
                """,
                {"id": key_id}
            )

    # Record in usage log
    execute(
        """
        INSERT INTO api_usage (date, provider, model, key_id, ok, error, tokens_used, cost_estimate)
        VALUES (:date, :provider, :model, :key_id, :ok, :error, :tokens_used, :cost)
        """,
        {
            "date": today,
            "provider": provider,
            "model": model,
            "key_id": key_id,
            "ok": 1 if success else 0,
            "error": 0 if success else 1,
            "tokens_used": tokens_used,
            "cost": cost,
        }
    )


def handle_rate_limit(
    provider: str,
    key_id: Optional[int] = None,
    reset_time: Optional[datetime] = None,
) -> None:
    """Handle a rate limit response by marking the key as rate-limited.

    Args:
        provider: Provider name
        key_id: API key ID
        reset_time: When the rate limit resets (optional)
    """
    if key_id:
        reset_iso = reset_time.isoformat() if reset_time else (
            datetime.now() + timedelta(hours=1)
        ).isoformat()
        execute(
            """
            UPDATE api_keys SET reset_time = :reset_time
            WHERE id = :id
            """,
            {"id": key_id, "reset_time": reset_iso}
        )
        logger.info(f"API key {key_id} for {provider} rate-limited until {reset_iso}")
        Log.add("WARNING", "api_manager", f"API key {key_id} rate-limited until {reset_iso}")

    # Pause jobs waiting for this provider
    execute(
        """
        UPDATE jobs SET status = 'waiting_for_reset', next_retry = :reset_time
        WHERE status = 'processing' AND metadata LIKE :provider_pattern
        """,
        {
            "reset_time": reset_iso,
            "provider_pattern": f'"%{provider}%"'
        }
    )


def get_api_usage_stats(days: int = 7) -> Dict[str, Any]:
    """Get API usage statistics for the last N days.

    Args:
        days: Number of days to look back

    Returns:
        Dictionary with usage stats
    """
    stats = {}
    providers = fetch_all_no_commit(
        """
        SELECT DISTINCT provider FROM api_usage
        ORDER BY provider
        """
    )

    for prov in providers:
        provider_name = prov["provider"]
        usage = fetch_all_no_commit(
            """
            SELECT date, SUM(ok) as ok, SUM(error) as error,
                   SUM(tokens_used) as tokens, SUM(cost_estimate) as cost
            FROM api_usage
            WHERE provider = :provider
            GROUP BY date
            ORDER BY date DESC
            LIMIT :days
            """,
            {"provider": provider_name, "days": days}
        )
        stats[provider_name] = {
            "daily_usage": [
                {
                    "date": u["date"],
                    "ok": u["ok"] or 0,
                    "error": u["error"] or 0,
                    "tokens": u["tokens"] or 0,
                    "cost": u["cost"] or 0.0,
                }
                for u in usage
            ],
            "total_ok": sum(u["ok"] or 0 for u in usage),
            "total_error": sum(u["error"] or 0 for u in usage),
            "total_tokens": sum(u["tokens"] or 0 for u in usage),
            "total_cost": sum(u["cost"] or 0.0 for u in usage),
        }

    return stats


def get_provider_status() -> Dict[str, Any]:
    """Get current status of all API providers.

    Returns:
        Dictionary with provider statuses
    """
    status = {}
    keys = APIKey.list_all()

    for key in keys:
        provider = key.provider
        if provider not in status:
            status[provider] = {
                "provider": provider,
                "keys": [],
                "free": is_free_provider(provider),
                "can_use": can_use_provider(provider)[0],
            }
        status[provider]["keys"].append({
            "id": key.id,
            "label": key.label,
            "daily_used": key.daily_used,
            "daily_limit": key.daily_limit,
            "failed_requests": key.failed_requests,
            "rate_limited": key.reset_time is not None,
            "reset_time": key.reset_time,
        })

    return status


def add_api_key(
    provider: str,
    key: str,
    model: str = "",
    label: str = "default",
    free_only: bool = True,
    daily_limit: int = 0,
) -> int:
    """Add a new API key.

    Args:
        provider: Provider name
        key: API key value
        model: Model name (optional)
        label: Human-readable label
        free_only: Whether this key is for free usage only
        daily_limit: Daily request limit (0 = unlimited)

    Returns:
        The new key ID
    """
    api_key = APIKey(
        provider=provider,
        model=model,
        key=key,
        label=label,
        free_only=free_only,
        daily_limit=daily_limit,
    )
    return api_key.save()


def remove_api_key(key_id: int) -> bool:
    """Remove an API key.

    Args:
        key_id: The key ID to remove

    Returns:
        True if the key was removed
    """
    key = APIKey.get(key_id)
    if key:
        execute("DELETE FROM api_keys WHERE id = :id", {"id": key_id})
        return True
    return False


def reset_daily_counters() -> int:
    """Reset daily usage counters for all keys.

    Returns:
        Number of keys reset
    """
    result = execute(
        "UPDATE api_keys SET daily_used = 0, failed_requests = 0 WHERE 1=1"
    )
    # SQLite doesn't return rowcount for UPDATE, so count manually
    keys = fetch_all_no_commit("SELECT COUNT(*) as count FROM api_keys")
    count = keys[0]["count"] if keys else 0
    logger.info(f"Reset daily counters for {count} API keys")
    return count
