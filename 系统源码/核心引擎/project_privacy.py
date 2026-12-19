"""Keep credentials out of serialized project records, including historical snapshots."""
import hashlib
import json
from threading import Lock

from secret_redaction import may_contain_secret, redact_payload, redaction_generation


_clean = set()
_lock = Lock()


def protect_json(raw):
    """Return the original string for unchanged records. Cache only safe digests."""
    generation = redaction_generation()
    key = (generation, hashlib.sha256(raw.encode("utf-8")).digest())
    with _lock:
        if key in _clean:
            return raw
    if may_contain_secret(raw) or "\\" in raw:
        value = json.loads(raw)
        clean = redact_payload(value)
        if clean != value:
            return json.dumps(clean, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    with _lock:
        if len(_clean) >= 4096:
            _clean.clear()
        _clean.add(key)
    return raw


def load_record(raw):
    return json.loads(protect_json(raw))


def dump_record(value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    safe = protect_json(raw)
    return safe, value if safe is raw else json.loads(safe)
