"""Optional AI help for one selected template.

The AI can fill the same fields as the form. It cannot change the template,
add a field or a command, or skip a check. The key lives in the macOS
Keychain or an environment variable, never in the settings file or the log.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from urllib import error as urlerror
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .servers import TEMPLATE_BY_ID, _live_url

SETTINGS_PATH = os.path.join(os.path.expanduser("~"), ".sitegrab", "ai.json")
KEYCHAIN_SERVICE = "SiteGrab AI"
KEYCHAIN_ACCOUNT = "sitegrab"
KEY_ENV_NAMES = ("SITEGRAB_AI_KEY", "OPENAI_API_KEY", "BASETEN_API_KEY")
MAX_REPLY_BYTES = 300_000
MAX_PROMPT = 4000

DEFAULT_SETTINGS = {
    "enabled": False,
    "provider": "local",
    "base_url": "http://127.0.0.1:11434/v1",
    "model": "llama3.1",
}

# The AI may fill only these form values. A type, folder, command or
# cookies file is never its choice.
ALLOWED_FIELDS = ("name", "port", "target", "start", "spa", "read_only", "note")


def _truth(value):
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "yes", "true", "on")


def _clean_text(value, limit):
    text = str(value if value is not None else "")
    text = text.replace("\x00", "").strip()
    return text[:limit]


def _check_url(value):
    text = _clean_text(value, 500)
    if not text:
        return ""
    if any(ch.isspace() for ch in text):
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    if parts.username or parts.password:
        return ""
    try:
        parts.port
    except ValueError:
        return ""
    return text.rstrip("/")


def load_settings(path=SETTINGS_PATH):
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(os.path.abspath(os.path.expanduser(path)), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    settings["enabled"] = _truth(data.get("enabled"))
    provider = str(data.get("provider") or "local").strip().lower()
    settings["provider"] = provider if provider in ("local", "cloud") else "local"
    base = _check_url(data.get("base_url"))
    if base:
        settings["base_url"] = base
    model = _clean_text(data.get("model"), 120)
    if model:
        settings["model"] = model
    return settings


def save_settings(values, path=SETTINGS_PATH):
    if not isinstance(values, dict):
        raise ValueError("The AI settings are missing.")
    settings = load_settings(path)
    if "enabled" in values:
        settings["enabled"] = _truth(values.get("enabled"))
    if "provider" in values:
        provider = str(values.get("provider") or "").strip().lower()
        if provider not in ("local", "cloud"):
            raise ValueError("AI service must be local or cloud.")
        settings["provider"] = provider
    if "base_url" in values:
        base = _check_url(values.get("base_url"))
        if not base:
            raise ValueError("AI address must start with http:// or https:// and have no name or password in it.")
        settings["base_url"] = base
    if "model" in values:
        model = _clean_text(values.get("model"), 120)
        if not model:
            raise ValueError("AI model is needed.")
        if any(ord(ch) < 32 for ch in model):
            raise ValueError("AI model has a bad character.")
        settings["model"] = model
    path = os.path.abspath(os.path.expanduser(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".part"
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(settings, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except OSError as exc:
        raise ValueError("Cannot save the AI settings: %s" % exc) from exc
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except OSError:
                pass
    return settings


def _security_binary():
    for path in ("/usr/bin/security", "/bin/security"):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def key_from_environment():
    for name in KEY_ENV_NAMES:
        value = os.environ.get(name, "")
        if value.strip():
            return value.strip()
    return ""


def key_from_keychain():
    security = _security_binary()
    if not security:
        return ""
    try:
        completed = subprocess.run(
            [security, "find-generic-password", "-s", KEYCHAIN_SERVICE,
             "-a", KEYCHAIN_ACCOUNT, "-w"],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if completed.returncode != 0:
        return ""
    return completed.stdout.rstrip("\n")


def key_available():
    return bool(key_from_environment() or key_from_keychain())


def set_key(key):
    key = str(key or "").strip()
    if not key:
        raise ValueError("The AI key is empty.")
    security = _security_binary()
    if not security:
        raise ValueError("This system has no macOS Keychain. Set SITEGRAB_AI_KEY in the environment instead.")
    try:
        completed = subprocess.run(
            [security, "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE,
             "-a", KEYCHAIN_ACCOUNT, "-w", key],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Cannot save the key in the Keychain: %s" % exc) from exc
    if completed.returncode != 0:
        message = (completed.stderr or "the Keychain refused it").strip()
        message = message.replace(key, "[key]")[:300]
        raise ValueError("Cannot save the key: %s" % message)
    return True


def delete_key():
    security = _security_binary()
    if not security:
        return False
    try:
        completed = subprocess.run(
            [security, "delete-generic-password", "-s", KEYCHAIN_SERVICE,
             "-a", KEYCHAIN_ACCOUNT],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def _current_for_prompt(template, fields):
    values = {
        "template": template["id"],
        "mode": template["mode"],
        "folder": _clean_text(fields.get("folder"), 500),
        "port": _clean_text(fields.get("port"), 20),
        "start": _clean_text(fields.get("start"), 300),
        "spa": _clean_text(fields.get("spa"), 10),
        "read_only": _clean_text(fields.get("read_only"), 10),
        "target": _clean_text(fields.get("target"), 500),
    }
    return "\n".join("%s: %s" % (key, values[key]) for key in values)


def _system_prompt(template):
    return (
        "You fill one SiteGrab server form. The server type is already chosen.\n"
        "Reply with one JSON object only. Do not write anything before or after it.\n"
        "Allowed keys: name, port, target, start, spa, read_only, note.\n"
        "Do not add any other key. Do not change the template or the mode. "
        "Do not add a folder, a cookies file or a command. "
        "The current folder and cookies are chosen by the person.\n"
        "Rules:\n"
        "- name: a short plain name, 1 to 80 letters.\n"
        "- port: a whole number from 0 to 65535. 0 means any free port.\n"
        "- target: an http or https address, only for Live relay or Live site only.\n"
        "- start: a relative file name inside the folder, with no .., only for Files or Live relay, or a .py file for Custom code.\n"
        "- spa and read_only: true or false, only for Files or Live relay.\n"
        "- note: one short sentence for the person.\n"
        "Leave a key out when you are not sure. Do not include secrets.\n"
        "The chosen template is '%s' with mode '%s'.\n"
        % (template["title"], template["mode"])
    )


def _message_text(data):
    try:
        choice = data["choices"][0]
        message = choice.get("message") or {}
        content = message.get("content")
    except (KeyError, IndexError, TypeError):
        content = data.get("response") if isinstance(data, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return ""


def _json_object(text):
    text = str(text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("The AI did not send a JSON object.")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as exc:
        raise ValueError("The AI reply was not valid JSON: %s" % exc) from exc
    if not isinstance(data, dict):
        raise ValueError("The AI reply must be one JSON object.")
    return data


def _valid_field(template, folder, key, value):
    mode = template["mode"]
    if key == "name":
        if not isinstance(value, str):
            raise ValueError("The AI name must be text.")
        value = _clean_text(value, 80)
        if not value:
            raise ValueError("The AI name is empty.")
        if any(ord(ch) < 32 for ch in value):
            raise ValueError("The AI name has a bad character.")
        return value
    if key == "port":
        if isinstance(value, bool):
            raise ValueError("The AI port must be a number.")
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError("The AI port must be a number.")
        if number < 0 or number > 65535:
            raise ValueError("The AI port must be from 0 to 65535.")
        return number
    if key == "target":
        if mode not in ("relay", "open"):
            raise ValueError("The AI may not add a live address to this template.")
        if not isinstance(value, str):
            raise ValueError("The AI live address must be text.")
        clean = _live_url(value)
        if not clean:
            raise ValueError("The AI live address must start with http:// or https://.")
        return clean
    if key == "start":
        if mode not in ("files", "relay", "code"):
            raise ValueError("The AI may not add a start file to this template.")
        if not isinstance(value, str):
            raise ValueError("The AI start file must be text.")
        text = value.strip().replace("\\", "/")
        parts = [part for part in text.split("/") if part not in ("", ".")]
        if not text or any(part == ".." for part in parts):
            raise ValueError("The AI start file must stay inside the folder.")
        text = "/".join(parts)
        if mode == "code" and not text.lower().endswith(".py"):
            raise ValueError("The AI Python file must end in .py.")
        if folder and not os.path.isfile(os.path.join(folder, *parts)):
            raise ValueError("The AI picked a start file that is not in the folder.")
        return text
    if key in ("spa", "read_only"):
        if mode not in ("files", "relay"):
            raise ValueError("The AI may not add clean URLs or read-only forms to this template.")
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("yes", "true", "1", "on"):
            return True
        if text in ("no", "false", "0", "off"):
            return False
        raise ValueError("The AI %s value must be true or false." % key)
    if key == "note":
        return _clean_text(value, 300)
    raise ValueError("The AI may not fill '%s'." % key)


def fill(template_id, fields, prompt="", settings=None, key=None, path=SETTINGS_PATH):
    """Ask the AI for the allowed fields. Returns ``{"fields": ..., "note": ...}``."""
    template = TEMPLATE_BY_ID.get(str(template_id or "").strip().lower())
    if template is None:
        raise ValueError("Choose a template first.")
    if not isinstance(fields, dict):
        fields = {}
    settings = settings or load_settings(path)
    if not settings.get("enabled"):
        raise ValueError("AI is off. The form works without it.")
    if settings.get("provider") == "cloud" and not key:
        key = key_from_environment() or key_from_keychain()
        if not key:
            raise ValueError("Add an AI key first, or set SITEGRAB_AI_KEY.")
    if not key:
        key = key_from_environment() if settings.get("provider") == "local" else ""
    prompt = _clean_text(prompt, MAX_PROMPT)
    if not prompt:
        prompt = "Fill the fields from the folder and the template."
    base = _check_url(settings.get("base_url"))
    if not base:
        raise ValueError("Add the AI address first.")
    endpoint = base + "/chat/completions"
    folder = _clean_text(fields.get("folder"), 500)
    body = {
        "model": settings.get("model") or DEFAULT_SETTINGS["model"],
        "temperature": 0.2,
        "max_tokens": 500,
        "stream": False,
        "messages": [
            {"role": "system", "content": _system_prompt(template)},
            {"role": "user", "content": (
                "Current fields:\n%s\n\nPerson's request:\n%s\n\n"
                "Reply with one JSON object. Use only the allowed keys."
                % (_current_for_prompt(template, fields), prompt)
            )},
        ],
    }
    data = json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    request = Request(endpoint, data=data, headers=headers, method="POST")
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read(MAX_REPLY_BYTES + 1)
    except urlerror.HTTPError as exc:
        code = exc.code
        if code in (401, 403):
            raise ValueError("The AI service refused the key. Check the key or the model.") from exc
        if code == 404:
            raise ValueError("That address is not an OpenAI-compatible AI server.") from exc
        if code == 429:
            raise ValueError("The AI service is busy. Try again.") from exc
        raise ValueError("The AI service returned HTTP %d." % code) from exc
    except (urlerror.URLError, socket.timeout, TimeoutError, OSError) as exc:
        raise ValueError("Could not reach the AI service. Check the address and the local model.") from exc
    if len(raw) > MAX_REPLY_BYTES:
        raise ValueError("The AI reply is too large.")
    try:
        reply = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise ValueError("The AI service did not send JSON.") from exc
    content = _message_text(reply)
    if not content:
        raise ValueError("The AI sent no text.")
    data = _json_object(content)
    if "mode" in data or "template" in data:
        raise ValueError("The AI tried to change the server type. It is not allowed.")
    extra = [key for key in data if key not in ALLOWED_FIELDS]
    if extra:
        names = ", ".join(sorted(str(name) for name in extra)[:5])
        raise ValueError("The AI tried to use a field that is not allowed: %s." % names)
    cleaned = {}
    for name in ALLOWED_FIELDS:
        if name not in data:
            continue
        if name == "note":
            continue
        cleaned[name] = _valid_field(template, folder, name, data[name])
    note = ""
    if "note" in data:
        note = _valid_field(template, folder, "note", data["note"])
    return {"fields": cleaned, "note": note}
