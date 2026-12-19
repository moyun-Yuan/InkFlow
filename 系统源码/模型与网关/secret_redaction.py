"""Redact provider credentials at storage and presentation boundaries."""
import re
import threading
from urllib.parse import unquote_plus
from weakref import WeakKeyDictionary

MASK = "[KEY]"
_lock = threading.Lock()
_owners = WeakKeyDictionary()
_extra = set()
_known = ()
_generation = 0
_names = frozenset(("apikey", "apikeys", "xapikey", "xgoogapikey", "accesstoken", "refreshtoken", "idtoken",
                    "authtoken", "token", "authorization", "proxyauthorization", "cookie", "setcookie",
                    "password", "clientsecret", "secret", "secretkey", "subscriptionkey",
                    "ocpapimsubscriptionkey", "signature", "xamzsignature"))
_label = r"(?:[\w-]*(?:api[_-]?key|access[_-]?token|refresh[_-]?token)|id[_-]?token|auth[_-]?token|token|(?:client[_-]?)?secret(?:[_-]?key)?|password|subscription[_-]?key)"
_secret_value = re.compile(
    rf"""(?ix)(\b{_label}\b["']?\s*[:=]\s*)("[^"\r\n]*"|'[^'\r\n]*'|\[KEY\]|[^\s&,;，；}}\]"']+)""")
_headers = re.compile(
    r"""(?ix)(\b(?:set-cookie|cookie|proxy-authorization|authorization)\b["']?\s*[:=]\s*)("[^"\r\n]*"|'[^'\r\n]*'|[^\r\n}"']+)""")
_bearer = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]+")
_prefix = re.compile(r"(?:AIza|sk-|AQ\.)[A-Za-z0-9_.\-]{6,}")
_jwt = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]+")
_userinfo = re.compile(r"(?i)(https?://)[^/\s?#@]+@")
_param = re.compile(r"""([?&#;])([^\s&=#;?"'<>]+)=([^\s&#;"'<>]*)""")
_markers = ("apikey", "api_key", "api-key", "api.key", "api key", "token", "authorization",
            "cookie", "password", "secret", "signature", "subscription")
_credential_sections = {"credentials", "credential", "auth", "authentication", "headers", "requestheaders",
                        "providerconfig", "apisettings", "apiconfig", "provider", "providers"}


def _normalized(name):
    return re.sub(r"[-_.\s]", "", name.casefold())


def credential_name(name):
    if not isinstance(name, str):
        return False
    lower = name.casefold()
    if not any(marker in lower for marker in _markers):
        return False
    canonical = _normalized(lower)
    return canonical in _names or canonical.endswith(("apikey", "authtoken", "accesstoken", "apitoken", "refreshtoken"))


def may_contain_secret(text, *, secrets=()):
    """Conservative scan for serialized JSON or prose before recursive sanitization."""
    if not isinstance(text, str) or not text:
        return False
    extra = (secrets,) if isinstance(secrets, str) else secrets
    if any(isinstance(key,str) and key and key in text for key in (*extra, *_known)):
        return True
    if any(marker in text for marker in ("sk-", "AIza", "AQ.", "eyJ", "://", "%", "\\u00")):
        return True
    lower = text.lower()
    if any(marker in lower for marker in (*_markers,"bearer","basic")):
        return True
    if ('"key"' in lower or '"keys"' in lower) and any(name in lower for name in _credential_sections):
        return True
    # Rare encoded key spellings and raw query strings require the complete matcher.
    return "=" in text and any(c in text for c in "?&#;")


def _refresh():
    global _known, _generation
    updated = tuple(sorted(_extra.union(*_owners.values()), key=lambda k: (-len(k), k)))
    if _known != updated:
        _known = updated
        _generation += 1


def redaction_generation():
    return _generation


def set_client_secrets(owner, values):
    values = frozenset(value for value in values if isinstance(value, str) and value)
    with _lock:
        if values != _owners.get(owner, frozenset()):
            _owners[owner] = values
            _refresh()


def register_secret(value):
    """Register credentials owned by the application rather than an individual client."""
    if isinstance(value, str) and value:
        with _lock:
            if value not in _extra:
                _extra.add(value)
                _refresh()


def _query(match):
    name = unquote_plus(match[2])
    if credential_name(name) or name.casefold() in ("key", "sig", "auth"):
        return match[1] + match[2] + "=" + MASK
    return match[0]


def _replace_value(match):
    value = match[2]
    quote = value[0] if value.startswith(('"', "'")) else ""
    return match[1] + quote + MASK + quote


def redact_text(text, *, secrets=()):
    if not isinstance(text, str) or not text:
        return text
    extra = (secrets,) if isinstance(secrets, str) else secrets
    for key in (*extra, *_known):
        if isinstance(key, str) and key and key in text:
            if len(key) >= 6:
                text = text.replace(key, MASK)
            elif text == key:
                text = MASK
            else:
                text = re.sub(r"(?<![\w.-])" + re.escape(key) + r"(?![\w.-])", lambda _: MASK, text)
    if "://" in text:
        text = _userinfo.sub(r"\1[KEY]@", text)
    if "=" in text:
        text = _param.sub(_query, text)
    if ":" in text or "=" in text:
        text = _headers.sub(_replace_value, text)
        text = _secret_value.sub(_replace_value, text)
    if " " in text or "\t" in text:
        text = _bearer.sub(r"\1 [KEY]", text)
    if "eyJ" in text:
        text = _jwt.sub(MASK, text)
    return _prefix.sub(MASK, text)


def redact_payload(value, *, secrets=()):
    """Return a clean copy. A generic 'key' can also be a catalog or story field ID."""
    def clean(item, credential_section=False):
        if isinstance(item, dict):
            result = {}
            for key, child in item.items():
                field = key.casefold() if isinstance(key, str) else ""
                sensitive = credential_name(key) or credential_section and field in ("key","keys")
                public_key = key if field in ("key","token") else redact_text(key, secrets=secrets)
                if sensitive and child not in (None, "", False):
                    result[public_key] = MASK
                else:
                    section = credential_section or field in _credential_sections
                    result[public_key] = clean(child, section)
            return result
        if isinstance(item, (list, tuple)):
            return [clean(child, credential_section) for child in item]
        return redact_text(item, secrets=secrets)
    return clean(value)
