"""Optional failure alerts for email, Telegram, and WhatsApp via Twilio."""
import base64
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


DEFAULT_SETTINGS = {
    "email": {"enabled": False, "smtp_host": "", "smtp_port": 587, "username": "",
              "password": "", "sender": "", "recipient": "", "use_ssl": False},
    "telegram": {"enabled": False, "bot_token": "", "chat_id": ""},
    "whatsapp": {"enabled": False, "account_sid": "", "auth_token": "",
                  "from_number": "", "to_number": ""},
}


def load_settings(path):
    try:
        value = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError):
        value = {}
    settings = {name: dict(fields) for name, fields in DEFAULT_SETTINGS.items()}
    if isinstance(value, dict):
        for name, fields in value.items():
            if name in settings and isinstance(fields, dict):
                settings[name].update(fields)
    return settings


def save_settings(path, settings):
    path = Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as settings_file:
        json.dump(settings, settings_file, indent=2)
    os.chmod(path, 0o600)


def public_status(settings):
    email = settings.get("email", {})
    telegram = settings.get("telegram", {})
    whatsapp = settings.get("whatsapp", {})
    return {
        "email": {
            "enabled": bool(email.get("enabled")),
            "configured": bool(email.get("smtp_host") and email.get("sender") and email.get("recipient")),
            "smtp_host": email.get("smtp_host", ""),
            "smtp_port": email.get("smtp_port", 587),
            "username": email.get("username", ""),
            "sender": email.get("sender", ""),
            "recipient": email.get("recipient", ""),
            "use_ssl": bool(email.get("use_ssl")),
            "password_saved": bool(email.get("password")),
        },
        "telegram": {
            "enabled": bool(telegram.get("enabled")),
            "configured": bool(telegram.get("bot_token") and telegram.get("chat_id")),
            "chat_id": telegram.get("chat_id", ""),
            "bot_token_saved": bool(telegram.get("bot_token")),
        },
        "whatsapp": {
            "enabled": bool(whatsapp.get("enabled")),
            "configured": bool(whatsapp.get("account_sid") and whatsapp.get("auth_token")
                              and whatsapp.get("from_number") and whatsapp.get("to_number")),
            "from_number": whatsapp.get("from_number", ""),
            "to_number": whatsapp.get("to_number", ""),
            "credentials_saved": bool(whatsapp.get("account_sid") and whatsapp.get("auth_token")),
        },
    }


def _send_email(settings, subject, body):
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings["sender"]
    message["To"] = settings["recipient"]
    message.set_content(body)
    host = settings["smtp_host"]
    port = int(settings.get("smtp_port") or 587)
    if settings.get("use_ssl"):
        with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=20) as smtp:
            if settings.get("username"):
                smtp.login(settings["username"], settings.get("password", ""))
            smtp.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
            if settings.get("username"):
                smtp.login(settings["username"], settings.get("password", ""))
            smtp.send_message(message)


def _post_form(url, data, authorization=None):
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if authorization:
        headers["Authorization"] = authorization
    request = Request(url, data=urlencode(data).encode("utf-8"), headers=headers, method="POST")
    try:
        with urlopen(request, timeout=20) as response:
            body = response.read()
        if body:
            try:
                result = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                result = None
            if isinstance(result, dict) and result.get("ok") is False:
                raise RuntimeError(f"notification provider rejected request: {result.get('description', 'request failed')[:120]}")
    except HTTPError as exc:
        raise RuntimeError(f"notification provider returned HTTP {exc.code}") from exc
    except URLError as exc:
        raise RuntimeError(f"notification request failed: {exc.reason}") from exc


def _send_telegram(settings, body):
    token = settings["bot_token"]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    _post_form(url, {"chat_id": settings["chat_id"], "text": body})


def _send_whatsapp(settings, body):
    sid = settings["account_sid"]
    auth = base64.b64encode(f"{sid}:{settings['auth_token']}".encode("utf-8")).decode("ascii")
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    from_number = settings["from_number"]
    to_number = settings["to_number"]
    if not from_number.startswith("whatsapp:"):
        from_number = f"whatsapp:{from_number}"
    if not to_number.startswith("whatsapp:"):
        to_number = f"whatsapp:{to_number}"
    _post_form(url, {
        "From": from_number,
        "To": to_number,
        "Body": body,
    }, authorization=f"Basic {auth}")


def send_alert(settings, subject, body):
    """Send to every enabled, configured destination; return safe per-channel results."""
    senders = (
        ("email", _send_email, settings.get("email", {}), (subject, body)),
        ("telegram", _send_telegram, settings.get("telegram", {}), (body,)),
        ("whatsapp", _send_whatsapp, settings.get("whatsapp", {}), (body,)),
    )
    results = []
    for name, sender, config, args in senders:
        if not config.get("enabled"):
            continue
        try:
            sender(config, *args)
        except Exception as exc:
            results.append({"channel": name, "ok": False, "error": str(exc)[:160]})
        else:
            results.append({"channel": name, "ok": True})
    return results