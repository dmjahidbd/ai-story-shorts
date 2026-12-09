"""Purpose-aware helpers for the shared provider API-key store."""


KEY_PURPOSES = {
    "general": "General / compatible roles",
    "script": "Script and text generation",
    "image": "Image generation",
    "video": "AI video generation",
    "render": "Video rendering",
    "social": "Social publishing",
}

PROVIDER_ROLES = {
    "gemini": {"script", "image"},
    "openai": {"script", "image"},
    "anthropic": {"script"},
    "pexels": {"image"},
    "rendi": {"render"},
    "groq": {"script"},
    "openrouter": {"script", "video"},
    "nvidia": {"script", "image"},
    "freemodel": {"script"},
    "pollinations": {"script", "image"},
    "meta": {"social"},
}


def purpose_supported(provider, purpose):
    """Return whether the provider can be used for a purpose."""
    return purpose == "general" or purpose in PROVIDER_ROLES.get(provider, set())


def compatible_purposes(provider):
    """Return the supported purpose IDs for a provider, including general use."""
    return ["general", *sorted(PROVIDER_ROLES.get(provider, set()))]


def key_matches_role(entry, provider, role):
    """A general-purpose key may serve any supported role; dedicated keys may not."""
    if not isinstance(entry, dict) or entry.get("provider", "gemini") != provider:
        return False
    stored_purpose = entry.get("purpose") or "general"
    return (purpose_supported(provider, role)
            and purpose_supported(provider, stored_purpose)
            and stored_purpose in {"general", role})


def resolve_key(entries, key_id, provider, role):
    """Resolve one stored key, rejecting missing IDs and provider/purpose mismatches."""
    if not key_id:
        raise ValueError("select a saved API key")
    entry = next((item for item in entries if isinstance(item, dict)
                  and str(item.get("id") or "") == str(key_id)), None)
    if not entry or not entry.get("key") or not key_matches_role(entry, provider, role):
        raise ValueError(f"selected API key is missing or not compatible with {role}")
    return entry


def public_key_view(entry):
    """Expose key metadata to the UI without ever including the secret."""
    secret = str(entry.get("key") or "")
    masked = secret[:6] + "..." + secret[-4:] if len(secret) > 12 else "***"
    return {
        "id": str(entry.get("id") or ""),
        "label": str(entry.get("label") or "API key"),
        "provider": str(entry.get("provider") or "gemini"),
        "purpose": str(entry.get("purpose") or "general"),
        "masked": masked,
    }