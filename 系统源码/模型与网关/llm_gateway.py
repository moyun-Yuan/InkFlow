"""Provider transport, credentials, and response handling for writing tasks."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
import math
import os
import re
import threading
import time
from http.client import HTTPException
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, getproxies, proxy_bypass
from urllib.parse import unquote
from secret_redaction import may_contain_secret, redact_payload, redact_text, set_client_secrets

MODELS = (
    # DeepSeek 2026 官方主力模型
    "deepseek-flash",
    "deepseek-v4-pro",
    # Gemini 3 代与 4 代主力对话/长文模型（支持反代 /v1beta 与 /v1 协议）
    "gemini-3.8-flash",
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-4-carbon",
    "gemini-4-argon",
    "gemini-pro-latest",
    "gemini-flash-latest",
    "gemini-3.1-pro-preview",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
    # Gemini 搜索增强变体（适合立项调研、题材灵感与设定考据）
    "gemini-3.8-flash-search",
    "gemini-4-neon-search",
    "gemini-4-hydrogen-search",
    "gemini-pro-latest-search",
    # 经典兼容模型
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
)
LEGACY_DEEPSEEK_ALIASES = {
    "deepseek-chat": "deepseek-flash",
    "deepseek-reasoner": "deepseek-v4-pro",
}
# CNY per million tokens: (cached_hit, input_miss, output).
MODEL_RATES = {
    "deepseek-chat": (.02, 1.0, 4.0),
    "deepseek-reasoner": (.15, 4.5, 13.5),
    "deepseek-flash": (.02, 1.0, 4.0),
    "deepseek-v4-pro": (.15, 4.5, 13.5),
    "gemini-3.8-flash": (.55, 2.2, 18.0),
    "gemini-4-neon": (3.6, 14.4, 86.4),
    "gemini-4-hydrogen": (1.8, 7.2, 43.2),
    "gemini-4-carbon": (1.8, 7.2, 43.2),
    "gemini-4-argon": (1.8, 7.2, 43.2),
    "gemini-pro-latest": (2.25, 9.0, 72.0),
    "gemini-flash-latest": (.55, 2.2, 18.0),
    "gemini-3.1-pro-preview": (3.6, 14.4, 86.4),
    "gemini-3.6-flash": (.55, 2.2, 18.0),
    "gemini-3.5-flash-lite": (.18, .72, 2.9),
    "gemini-3.1-flash-lite": (.18, .72, 2.9),
    "gemini-flash-lite-latest": (.18, .72, 2.9),
    "gemini-3-flash-preview": (.9, 3.6, 21.6),
    "gemini-3.8-flash-search": (.55, 2.2, 18.0),
    "gemini-4-neon-search": (3.6, 14.4, 86.4),
    "gemini-4-hydrogen-search": (1.8, 7.2, 43.2),
    "gemini-pro-latest-search": (2.25, 9.0, 72.0),
    "gemini-2.5-flash": (.55, 2.2, 18.0),
    "gemini-2.5-pro": (2.25, 9.0, 72.0),
    "gemini-2.5-flash-lite": (.18, .72, 2.9),
    "gemini-2.0-flash": (.18, .72, 2.9),
}


def valid_model_id(model):
    return isinstance(model, str) and (
        model in MODELS or bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}", model))
    ) and redact_text(model) == model


def model_rates(model):
    """Return the configured rates, or None when no reliable quote is available."""
    model_id = str(model or "").split(":", 1)[-1].rsplit("/", 1)[-1].lower()
    return MODEL_RATES.get(model_id)


def usage_token_counts(usage):
    """Use identical input, output and cache-hit counts for pricing and receipts."""
    usage=usage if isinstance(usage,dict) else {}
    def tokens(k):
        x = usage.get(k)
        return x if type(x) is int and x >= 0 else 0
    prompt, output = tokens("prompt_tokens"), tokens("completion_tokens")
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens",0) if isinstance(details,dict) else 0
    hit = min(tokens("prompt_cache_hit_tokens") or (max(0,cached) if type(cached) is int else 0), prompt)
    return prompt,output,hit


def estimate_cost_cny(model, usage):
    """Numeric contribution to known-cost totals. Unpriced calls contribute nothing."""
    rates = model_rates(model)
    if rates is None or not isinstance(usage, dict):
        return 0.0
    prompt,output,hit=usage_token_counts(usage)
    a, b, c = rates
    return (hit * a + (prompt - hit) * b + output * c) / 1_000_000


GEMINI_FORCE_THINKING_PREFIXES = ("gemini-4-", "gemini-pro-latest")
GEMINI_NO_THINKING_PREFIXES = ("gemini-3", "gemini-2.5", "gemini-2.0", "gemini-flash")

_OPS_LOCK = threading.Lock()
_ACTIVE_OPS = {}
_EARLY_CANCELS = {}  # Handles cancel arriving just before the corresponding request.
_OP_TLS = threading.local()


class _BoundOp:
    """Context manager binding an interactive op_id to the current thread for immediate HTTP stream cancellation (ISS-058)."""

    def __init__(self, op_id):
        self.op_id = str(op_id or "").strip()
        self.prev = None

    def __enter__(self):
        self.prev = getattr(_OP_TLS, "op_id", None)
        if self.op_id:
            with _OPS_LOCK:
                entry = _ACTIVE_OPS.get(self.op_id)
                if entry is None:
                    entry = {"event": threading.Event(), "responses": set(), "users": 0}
                    if _EARLY_CANCELS.pop(self.op_id, 0) > time.monotonic():
                        entry["event"].set()
                    _ACTIVE_OPS[self.op_id] = entry
                entry["users"] += 1
            _OP_TLS.op_id = self.op_id
        return self

    def __exit__(self, *_exc):
        _OP_TLS.op_id = self.prev
        if self.op_id:
            with _OPS_LOCK:
                entry = _ACTIVE_OPS[self.op_id]
                entry["users"] -= 1
                if not entry["users"]:
                    del _ACTIVE_OPS[self.op_id]
        return False


def bind_op(op_id):
    return _BoundOp(op_id)


def is_op_cancelled(op_id=None):
    oid = str(op_id or getattr(_OP_TLS, "op_id", "") or "").strip()
    if not oid:
        return False
    with _OPS_LOCK:
        entry = _ACTIVE_OPS.get(oid)
        return bool(entry and entry["event"].is_set()) or _EARLY_CANCELS.get(oid, 0) > time.monotonic()


def _attach_op_response(response):
    oid = getattr(_OP_TLS, "op_id", None)
    if not oid:
        return
    to_close = None
    with _OPS_LOCK:
        entry = _ACTIVE_OPS.get(oid)
        if entry is not None:
            previous = getattr(_OP_TLS, "response", None)
            entry["responses"].discard(previous)
            if response is not None:
                entry["responses"].add(response)
            _OP_TLS.response = response
            if response is not None and entry["event"].is_set():
                to_close = response
    if to_close is not None:
        _force_close_response(to_close)


def _response_socket(response):
    return getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)


def _force_close_response(response):
    try:
        sock = _response_socket(response)
        if sock is not None:
            try:
                sock.shutdown(2)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
    except Exception:
        pass
    try:
        response.close()
    except Exception:
        pass


def cancel_op(op_id=None):
    """Cancel one active interactive op_id (or all active ops if omitted) and abort its live HTTP socket."""
    oid = str(op_id or "").strip()
    responses = []
    with _OPS_LOCK:
        if oid:
            entry = _ACTIVE_OPS.get(oid)
            if entry is None:
                now = time.monotonic()
                for old, until in tuple(_EARLY_CANCELS.items()):
                    if until <= now:
                        del _EARLY_CANCELS[old]
                _EARLY_CANCELS.pop(oid, None)
                if len(_EARLY_CANCELS) >= 1024:
                    del _EARLY_CANCELS[next(iter(_EARLY_CANCELS))]
                _EARLY_CANCELS[oid] = now + 120
                return True
            entry["event"].set()
            responses.extend(entry["responses"])
        else:
            for entry in _ACTIVE_OPS.values():
                entry["event"].set()
                responses.extend(entry["responses"])
    for resp in responses:
        _force_close_response(resp)
    return True


def _parse_retry_after(headers):
    if not headers:
        return None
    raw = headers.get("Retry-After") if hasattr(headers, "get") else None
    if raw is None and isinstance(headers, dict):
        raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(str(raw).strip())
    except (TypeError, ValueError):
        try:
            seconds = parsedate_to_datetime(str(raw)).timestamp() - time.time()
        except (TypeError, ValueError, OSError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) and seconds < 2**31 else None


def _classify_http_error(status, body):
    """Classify the bounded upstream body without echoing keys, prompts or manuscript text."""
    if status == 400:
        if re.search(r"(?:location|region|country).{0,60}(?:not supported|unsupported|not available)|unsupported_country|地区不支持", body, re.I):
            return "region_unsupported", "服务不支持当前地区"
        if re.search(r"context_length_exceeded|maximum context length|context window|input.{0,20}too long", body, re.I):
            return "context_limit", "输入上下文超过限制（context_length_exceeded）"
        if re.search(r"max(?:imum)?[_ ](?:completion[_ ])?(?:output[_ ])?tokens", body, re.I) and re.search(
                r"exceed|too (?:high|large|many)|range|at most|upper bound|less than|maximum|between|<=|超[出限]", body, re.I):
            return "max_tokens_exceeded", "输出参数 max_tokens 超限"
    label = {400: "请求参数不被接受", 401: "API Key 无效或已失效", 402: "模型账户余额不足",
             403: "当前账号无权调用该模型，请在模型中心更换该模型或从备用顺序移除", 413: "请求体超过网关限制", 429: "请求被限速",
             502: "上游网关未返回有效响应", 524: "反向代理等待上游超时"}.get(status, "服务暂时无法完成请求")
    return f"http_{status}", label


def _http_error_label(status, body):
    return _classify_http_error(status, body)[1]


def _chat_endpoint(env_name, default_url, add_v1=False):
    raw = os.environ.get(env_name, "").strip().rstrip("/")
    if not raw:
        return default_url
    raw = validate_base_url(raw)
    if raw.endswith("/chat/completions"):
        return raw
    if add_v1 and not urlsplit(raw).path.rstrip("/").endswith("/v1"):
        return f"{raw}/v1/chat/completions"
    return f"{raw}/chat/completions"


def is_private_or_local_host(url_or_host):
    raw = str(url_or_host or "").strip()
    host = (urlsplit(raw).hostname if "://" in raw else raw).lower().strip("[]")
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1"} or host.startswith("127.") or host.endswith(".local"):
        return True
    m = re.fullmatch(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})", host)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a == 10 or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31):
            return True
    return False


def sanitize_api_key_input(raw_key):
    """Strip common copy-paste noise (quotes, Bearer prefix, env assignment) from API key input."""
    text = str(raw_key or "").strip()
    if not text:
        return ""
    cleaned_lines = []
    for token in re.split(r"[\r\n]+", text):
        t = token.strip().strip("\"'“”‘’")
        t = re.sub(r"^(?:export\s+)?(?:[A-Z0-9_]*API_KEY|APIKEY|TOKEN)\s*=\s*", "", t, flags=re.I).strip().strip("\"'“”‘’")
        t = re.sub(r"^Bearer\s+", "", t, flags=re.I).strip().strip("\"'“”‘’")
        if t:
            cleaned_lines.append(t)
    return "\n".join(cleaned_lines)


class Problem(Exception):
    def __init__(self, *args, retry_after=None, retry_not_before=None):
        super().__init__(*(redact_text(arg) for arg in args))
        self.retry_after = retry_after
        self.retry_not_before = retry_not_before  # monotonic seconds, never persisted


class ProviderConfigError(Problem):
    error_layer = "gateway"
    error_code = "provider_config_error"


class OperationCancelled(Problem):
    error_layer = "gateway"
    error_code = "cancelled"


MAX_RETRY_WAIT = 60


def long_rate_limit(error):
    delay = getattr(error, "retry_after", None)
    until = getattr(error, "retry_not_before", None)
    if isinstance(delay, (int, float)) and delay > MAX_RETRY_WAIT:
        return True
    return isinstance(until, (int, float)) and until - time.monotonic() > MAX_RETRY_WAIT


def _gateway_problem(layer, code, message, *fields, retry_after=None):
    """Only controlled codes and literal schema paths cross the observer boundary."""
    exc = Problem(message, retry_after=retry_after)
    exc.error_layer, exc.error_code, exc.bad_fields = layer, code, list(fields)
    return exc


def _http_problem(status, body, *, stream=False, retry_after=None):
    code, label = _classify_http_error(status, body)
    fields = ("max_tokens",) if code == "max_tokens_exceeded" else ()
    source = "模型响应流" if stream else "模型接口"
    return _gateway_problem("stream" if stream else "http", code, f"{source} HTTP {status}：{label}。",
                            *fields, retry_after=retry_after)


def cooldown_error(until, *, code="endpoint_cooldown"):
    seconds = max(1, math.ceil(until - time.monotonic()))
    error = _gateway_problem("gateway", code, f"模型仍在冷却期，{seconds} 秒后可重试。", retry_after=seconds)
    error.retry_not_before = until
    return error


@dataclass(frozen=True)
class ResolvedModel:
    """One provider-owned destination. Never serialize this object to task state or logs."""
    provider_id: str
    client: DeepSeek = field(repr=False)
    endpoint: str
    credential: str = field(repr=False)
    model_id: str
    thinking_policy: bool

    @property
    def label(self):
        return self.model_id if self.provider_id == "primary" else f"{self.provider_id}:{self.model_id}"

    def send(self, *, _observer=None, **options):
        self.client.validate_target(self)
        options.update(key=self.credential, model=self.model_id, thinking=self.thinking_policy)
        return self.client.complete(**options, _observer=_observer, _target=self)


def request_key(provider):
    """A routed job carries no credential. Its action selects a bound target at dispatch."""
    return None if getattr(provider, "resolves_credentials", False) is True else provider.snapshot_key()


class _AttemptMetrics:
    """One admitted attempt, including retries. Times never depend on the wall clock."""
    def __init__(self):
        self.start = time.monotonic()
        self.headers = self.first = self.done = None
        self.streaming = None
        self.sent = False
        self.activity = None
        self.last_stream_update = None

    def finish(self, observer, error=None):
        end = time.monotonic()
        def elapsed(mark):
            return None if mark is None else max(0, round((mark - self.start) * 1000))
        stream_ms = 0 if self.streaming is False else None
        if self.streaming and self.first is not None:
            stop = end if self.done is None else self.done
            stream_ms = max(0, round((stop - self.first) * 1000))
        metrics = dict(response_headers_ms=elapsed(self.headers), first_content_ms=elapsed(self.first),
                       stream_ms=stream_ms, total_ms=elapsed(end))
        if error is not None:
            if not hasattr(error, "error_code") or not hasattr(error, "error_layer"):
                status = re.search(r"HTTP\s+(\d{3})\b", str(error))
                error.error_layer = "http" if status else "gateway"
                error.error_code = ("http_" + status[1] if status else
                                    "cancelled" if str(error).rstrip("。") == "操作已取消" else "gateway_error")
            if not hasattr(error, "bad_fields"):
                error.bad_fields = []
            metrics.update(error_layer=error.error_layer, error_code=error.error_code,
                           bad_fields=error.bad_fields)
        try:
            record = getattr(observer, "record_metrics", None)
            if callable(record):
                record(**metrics)
        except Exception:
            # Optional telemetry must never prevent after() from settling the attempt.
            pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_base_url(raw):
    cleaned = str(raw or "").strip().rstrip("/")
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ProviderConfigError("模型接口地址或端口无效。") from None
    if (len(cleaned) > 300 or any(ch.isspace() or ord(ch)<32 for ch in cleaned)
            or parsed.scheme not in {"http","https"} or not host or port == 0 or "\\" in cleaned):
        raise ProviderConfigError("自定义接口地址必须包含有效的 HTTP(S) 主机名和可选路径。")
    if parsed.username is not None or parsed.query or parsed.fragment or redact_text(unquote(cleaned)) != unquote(cleaned):
        raise ProviderConfigError("接口地址只填写服务根地址及路径；请在专用密钥栏填写认证信息。")
    return cleaned


def migrated_base_url(raw):
    """Older releases persisted query strings; keep only the validated service origin and path."""
    try:
        parsed = urlsplit(str(raw or "").strip())
        cleaned = parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()
        return validate_base_url(cleaned)
    except (ValueError, Problem):
        return ""


_THOUGHT_TAG_RE = re.compile(r"<(?:thought|think)>[\s\S]*?</(?:thought|think)>\s*", re.IGNORECASE)


def _strip_thought_blocks(text: str) -> str:
    """Remove leaked reasoning-model <thought>/<think> blocks without touching real prose."""
    if not text or ("<think" not in text.lower() and "<thought" not in text.lower()):
        return text
    cleaned = _THOUGHT_TAG_RE.sub("", text).strip()
    return cleaned if cleaned else text


PROBE_TIMEOUT_SECONDS = 180.0
SSE_STREAM_SECONDS = 480.0
SSE_LARGE_STREAM_SECONDS = 600.0
PROBE_WAIT_SECONDS = 10.0
PROBE_WAIT_ROUNDS = 3


class EndpointCircuitBreaker:
    """Three-state per-endpoint circuit breaker (CLOSED -> OPEN -> HALF_OPEN).

    - Trips OPEN after `failure_threshold` consecutive 5xx / timeout / transport failures.
    - After `cooldown_seconds`, transitions to HALF_OPEN and admits exactly ONE probe request;
      concurrent callers wait for the probe result rather than stampeding or failing fast.
    - Monotonic `epoch` prevents stale in-flight responses from closing a newly opened breaker.
    """

    def __init__(self, failure_threshold: int = 3, cooldown_seconds: float = 60.0,
                 probe_timeout_seconds: float = PROBE_TIMEOUT_SECONDS):
        self.probe_timeout_seconds = float(probe_timeout_seconds)
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_seconds = float(cooldown_seconds)
        self._lock = threading.Lock()
        self._buckets: dict[str, dict] = {}
        self._next_epoch = 0

    def _bucket(self, endpoint: str) -> dict:
        key = str(endpoint or "").strip().lower()
        b = self._buckets.get(key)
        if b is None:
            b = {
                "state": "closed",
                "failures": 0,
                "opened_at": 0.0,
                "probe_started_at": 0.0,
                "epoch": self._next_epoch,
                "probe_event": None,
            }
            self._buckets[key] = b
            self._next_epoch += 1
        return b

    def before_call(self, endpoint: str) -> int:
        """Return current epoch if admitted, or raise Problem when circuit is OPEN."""
        for attempt in range(PROBE_WAIT_ROUNDS + 1):
            with self._lock:
                b = self._bucket(endpoint)
                now_ts = time.monotonic()
                if b["state"] == "closed":
                    return b["epoch"]
                if b["state"] == "open":
                    rem = self.cooldown_seconds - (now_ts - b["opened_at"])
                    if rem > 0:
                        remaining = math.ceil(rem)
                        raise _gateway_problem("gateway", "endpoint_cooldown",
                            f"该模型端点连续故障已触发熔断保护，{remaining} 秒后自动恢复探测。",
                            retry_after=remaining,
                        )
                    b["state"] = "half_open"
                    b["probe_started_at"] = now_ts
                    b["probe_event"] = threading.Event()
                    return b["epoch"]
                elapsed = now_ts - b["probe_started_at"]
                if elapsed > self.probe_timeout_seconds:
                    b["epoch"] = self._next_epoch
                    self._next_epoch += 1
                    b["probe_started_at"] = now_ts
                    ev = b.get("probe_event")
                    if ev is not None:
                        ev.set()
                    b["probe_event"] = threading.Event()
                    return b["epoch"]
                if attempt == PROBE_WAIT_ROUNDS:
                    raise _gateway_problem("gateway", "endpoint_cooldown", "该模型端点仍在恢复探测，请稍后再试。",
                                           retry_after=max(1, int(self.probe_timeout_seconds - elapsed) + 1))
                wait_event = b["probe_event"]
            wait_event.wait(timeout=PROBE_WAIT_SECONDS)

    def release_probe(self, endpoint: str, epoch: int) -> None:
        """Release a HALF_OPEN probe slot on neutral errors (e.g. 4xx / cancel) so waiters never hang."""
        with self._lock:
            b = self._bucket(endpoint)
            if epoch != b["epoch"] or b["state"] != "half_open":
                return
            b["state"] = "closed"
            b["failures"] = max(0, b["failures"] - 1)
            ev = b.get("probe_event")
            b["probe_event"] = None
            if ev is not None:
                ev.set()

    def record_success(self, endpoint: str, epoch: int) -> None:
        with self._lock:
            b = self._bucket(endpoint)
            if epoch != b["epoch"]:
                return
            b["state"] = "closed"
            b["failures"] = 0
            ev = b.get("probe_event")
            b["probe_event"] = None
            if ev is not None:
                ev.set()

    def record_failure(self, endpoint: str, epoch: int) -> None:
        with self._lock:
            b = self._bucket(endpoint)
            if epoch != b["epoch"]:
                return
            b["failures"] += 1
            if b["state"] == "half_open" or b["failures"] >= self.failure_threshold:
                b["state"] = "open"
                b["opened_at"] = time.monotonic()
                b["epoch"] = self._next_epoch
                self._next_epoch += 1
                ev = b.get("probe_event")
                b["probe_event"] = None
                if ev is not None:
                    ev.set()

    def reset(self, endpoint: str | None = None) -> None:
        with self._lock:
            keys = list(self._buckets) if endpoint is None else [str(endpoint).strip().lower()]
            for key in keys:
                bucket = self._buckets.pop(key, None)
                if bucket and bucket["probe_event"] is not None:
                    bucket["probe_event"].set()


ENDPOINT_CIRCUIT_BREAKER = EndpointCircuitBreaker()


class CredentialCooldowns:
    """Shared within a model center, including aliases of the same physical account."""
    def __init__(self):
        self._lock = threading.Lock()
        self._until = {}

    def defer(self, key, seconds):
        with self._lock:
            until = max(time.monotonic() + seconds, self._until.get(key, 0))
            self._until[key] = until
            return until

    def check(self, key):
        with self._lock:
            until = self._until.get(key)
            if until is not None:
                if until > time.monotonic():
                    raise cooldown_error(until, code="credential_cooldown")
                self._until.pop(key)


class DeepSeek:
    provider_name = "DeepSeek"
    environment_key = "DEEPSEEK_API_KEY"
    def __init__(self, endpoint="https://api.deepseek.com/chat/completions", vault=None, *,
                 provider_id="primary", key_optional=False):
        self.provider_id = provider_id
        self.key_optional = key_optional
        self.credential_cooldowns = CredentialCooldowns()
        if endpoint == "https://api.deepseek.com/chat/completions":
            endpoint = _chat_endpoint("DEEPSEEK_BASE_URL", endpoint)
        self.endpoint = validate_base_url(endpoint)
        self.opener = build_opener(NoRedirect())
        url=urlsplit(endpoint)
        self.direct_opener=(build_opener(ProxyHandler({}),NoRedirect())
                            if url.hostname=="api.deepseek.com" and getproxies().get("https")
                            and not proxy_bypass(url.hostname) else None)
        self.transport=threading.local()
        self.lock = threading.RLock()
        self.session_key = ""
        self.session_keys = []
        self.key_index = 0
        self.base_url = ""
        self.protocol = "openai"
        self.thinking_style = "auto"
        self.verified = False
        self.vault = vault
        self.remembered = False
        self.vault_error = False
        if vault is not None:
            try:
                stored = vault.load()
                if stored:
                    raw = stored.decode("utf-8", "ignore")
                    keys = [k.strip() for k in raw.replace("\r", "").split("\n") if k.strip()]
                    if not keys or any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,512}", k) for k in keys):
                        raise ValueError("invalid key format")
                    self.session_keys = keys
                    self.key_index = 0
                    self.session_key = keys[0]
                    set_client_secrets(self, keys)
                    self.remembered = True
            except (OSError, ValueError):
                self.vault_error = True

    def set_base_url(self, base_url):
        cleaned = validate_base_url(base_url)
        with self.lock:
            self.base_url = cleaned.rstrip("/")
        return self.base_url

    def configure_connection(self, base_url, *, key=None, remember=False):
        """Validate both fields before switching an existing credential to a new service."""
        cleaned = validate_base_url(base_url)
        with self.lock:
            previous = self._openai_chat_url(self.base_url, self.endpoint)
            target = self._openai_chat_url(cleaned, self.endpoint)
            if previous != target and self.session_keys and key is None:
                raise ProviderConfigError("更换服务地址时，请重新填写用于该接口的凭据。")
            if key is not None:
                self.configure(key, remember)
            self.set_base_url(cleaned)

    def set_protocol(self, protocol="openai", thinking_style="auto"):
        # Unified OpenAI-compatible protocol (/v1/chat/completions) across all providers.
        t = str(thinking_style or "auto").strip().lower()
        if t not in {"auto", "none", "low", "high", "deepseek"}:
            # Map legacy values cleanly
            t = {"budget": "auto", "level": "auto", "off": "none"}.get(t, "auto")
        with self.lock:
            self.protocol = "openai"
            self.thinking_style = t
        return "openai", t

    def settings(self):
        with self.lock:
            return {"configured": bool(self.key()), "verified": self.verified,
                    "source": ("remembered" if self.remembered else "session") if self.session_key else
                    "environment" if self.key() else None, "models": MODELS,
                    "base_url": self.base_url,
                    "can_remember": self.vault is not None, "vault_error": self.vault_error}

    def key(self):
        if self.session_key:
            return self.session_key
        keys = self.all_keys()
        return keys[0] if keys else ""

    def all_keys(self):
        if self.session_keys:
            return list(self.session_keys)
        if self.environment_key:
            active = urlsplit(self.base_url or self.endpoint)
            configured = urlsplit(self.endpoint)
            same_origin = (active.scheme, active.hostname, active.port) == (
                configured.scheme, configured.hostname, configured.port)
            if self.environment_key == "GEMINI_API_KEY":
                allowed = active.scheme == "https" and active.hostname == "generativelanguage.googleapis.com" and active.port in (None,443)
            else:
                allowed = same_origin
            one = os.environ.get(self.environment_key, "").strip() if allowed else ""
            if one:
                set_client_secrets(self, (one,))
                return [one]
        return ["ollama"] if self.key_optional else []

    def rotate_key(self):
        """换下一把 Key；没有更多 Key 时返回空串。"""
        keys = self.all_keys()
        if len(keys) <= 1:
            return ""
        self.key_index = (self.key_index + 1) % len(keys)
        self.session_key = keys[self.key_index]
        self.verified = False
        return self.session_key

    def configure(self, key, remember=False):
        raw = sanitize_api_key_input(key)
        parts = [x for x in re.split(r"[\s,;，、]+", raw) if x]
        parts=list(dict.fromkeys(parts))
        if len(raw) > 4096 or len(parts)>8:
            raise ProviderConfigError("Key 填得太长，最多 8 把。")
        if any(not k.isascii() or not re.fullmatch(r"[A-Za-z0-9_.-]{1,512}", k) for k in parts):
            raise ProviderConfigError(f"API Key 格式不正确，请直接粘贴 {self.provider_name} 的密钥（多把用空格或逗号隔开）。")
        key = "\n".join(parts)
        with self.lock:
            keep = bool(parts and remember and self.vault is not None)
            if self.vault is not None:
                try:
                    if keep:
                        self.vault.save(key.encode("utf-8"))
                    else:
                        self.vault.clear()
                except OSError:
                    raise Problem("无法更改本机密钥。检查软件所在目录的写入权限后再试。") from None
            self.remembered, self.vault_error = keep, False
            self.session_keys = parts
            self.key_index = 0
            set_client_secrets(self, parts)
            self.session_key, self.verified = parts[0] if parts else "", False
        return self.settings()

    def snapshot_key(self):
        with self.lock:
            key = self.key()
        if not key:
            raise ProviderConfigError("先在右上角「模型设置」填入 API Key（DeepSeek / Gemini）。")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,512}",key):
            raise ProviderConfigError("API Key 格式无效，请重新保存密钥；每次请求只允许使用一把 Key。")
        if not self.key_optional or self.session_keys:
            set_client_secrets(self, self.all_keys())
        return key

    def bind_model(self, model, thinking=False, *, key=None):
        with self.lock:
            target = ResolvedModel(self.provider_id, self, self._openai_chat_url(self.base_url, self.endpoint),
                                   self.snapshot_key() if key is None else key, model, bool(thinking))
            self.validate_target(target)
            return target

    def validate_target(self, target):
        with self.lock:
            if (not isinstance(target, ResolvedModel) or target.client is not self
                    or not self.provider_id or target.provider_id != self.provider_id
                    or not target.endpoint or target.endpoint != self._openai_chat_url(self.base_url, self.endpoint)
                    or not valid_model_id(target.model_id) or type(target.thinking_policy) is not bool
                    or not target.credential or target.credential not in self.all_keys()):
                raise ProviderConfigError("模型绑定无效：供应商、客户端、接口、模型或凭据不匹配，请重新配置。")

    supports_request_observer=True
    handles_output_retry = True

    def complete(self, *, key, model, system, user, structured=True, thinking=False, max_tokens=4500, _observer=None,
                 allow_key_rotation=True, _target=None):
        with self.lock:
            target = self.bind_model(model, thinking, key=key) if _target is None else _target
            self.validate_target(target)
            if (key, model, bool(thinking)) != (target.credential, target.model_id, target.thinking_policy):
                raise ProviderConfigError("请求参数与已绑定的供应商凭据或模型不匹配。")
            configured=list(dict.fromkeys(self.all_keys()))
            first=self.session_key if self.session_key in configured else key
            keys=[first]+[k for k in configured if k!=first] if allow_key_rotation else [first]
        sent_keys = 0
        deadlines = []
        last=None
        for candidate in keys:
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,512}",candidate):
                raise ProviderConfigError("API Key 格式无效，请重新保存密钥。")
            cur_max = max(256, int(max_tokens or 4500))
            # Per credential and logical call. Only a physical response can register
            # a failure here, and an equivalent retry must surface that same failure.
            tried_requests = {}
            while True:
                metrics = _AttemptMetrics()
                try:
                    result=self._send_attempt(target=replace(target, credential=candidate), observer=_observer,
                                              model=model,system=system,user=user,
                                              structured=structured,thinking=thinking,max_tokens=cur_max,
                                              metrics=metrics, tried_requests=tried_requests)
                except Problem as exc:
                    if not metrics.sent:
                        if getattr(exc, "error_code", None) == "credential_cooldown":
                            deadlines.append(exc.retry_not_before)
                            break
                        raise
                    metrics.finish(_observer, exc)
                    if getattr(exc, "error_code", None) == "http_429":
                        deadlines.append(self.credential_cooldowns.defer(metrics.rate_key, exc.retry_after or 3.0))
                    if _observer is not None:
                        _observer.after(model, getattr(exc, "usage", None), exc)
                    if getattr(exc, "error_code", None) == "max_tokens_exceeded" and cur_max > 2048:
                        tried_requests[metrics.fingerprint] = exc
                        cur_max = max(2048, cur_max // 2)
                        continue
                    last=exc
                    sent_keys += 1
                    if exc.error_code not in {"http_401", "http_402", "http_403", "http_429"}:
                        raise
                    break
                else:
                    if model_rates(model) is None:
                        result = (result[0], result[1], dict(result[2] or {}, pricing_unknown=True))
                    if _observer is not None:
                        metrics.finish(_observer)
                        obs_usage = result[2]
                        if result[0] and (not isinstance(obs_usage,dict) or not any(
                                type(obs_usage.get(field)) is int for field in ("prompt_tokens","completion_tokens"))):
                            # Conservative fallback estimate when proxy omits usage on truncated/streamed reply (ISS-039)
                            obs_usage = {
                                "prompt_tokens": max(1, (len(system or "") + len(user or "")) // 2),
                                "completion_tokens": max(1, len(result[0])),
                                "estimated": True,
                            }
                            if model_rates(model) is None:
                                obs_usage["pricing_unknown"] = True
                        _observer.after(model, obs_usage, None)
                    # Charge this response before retrying with a larger output budget.
                    fin = str(result[1] or "").lower()
                    if fin in {"length", "max_tokens"}:
                        truncated = _gateway_problem(
                            "response", "output_truncated",
                            f"模型输出被截断（实际输出上限 {metrics.output_limit} token），请缩减材料或更换模型。",
                            "choices.finish_reason")
                        if not tried_requests and cur_max < 65536:
                            tried_requests[metrics.fingerprint] = truncated
                            cur_max = min(65536, cur_max * 2)
                            continue
                        raise truncated
                    with self.lock:
                        if candidate in self.session_keys:
                            self.key_index=self.session_keys.index(candidate)
                            self.session_key=candidate
                        self.verified = (self.key() == candidate and
                                         self._openai_chat_url(self.base_url, self.endpoint) == target.endpoint)
                    return result
        if not allow_key_rotation and len(configured)>1:
            with self.lock:
                if self.session_keys == configured:
                    self.key_index=(configured.index(first)+1)%len(configured)
                    self.session_key=configured[self.key_index]
                    self.verified=False
        if last is None:
            raise cooldown_error(min(deadlines), code="credential_cooldown")
        error = _gateway_problem(
            last.error_layer, last.error_code,
            f"本次已尝试{sent_keys}把密钥，全部失败；{last}",
            *last.bad_fields,
            retry_after=getattr(last, "retry_after", None),
        )
        if deadlines and len(deadlines) == len(configured):
            error.retry_not_before = min(deadlines)
            if len(configured) > 1 or not error.retry_after:
                error.retry_after = max(0, error.retry_not_before - time.monotonic())
        raise error from None

    @staticmethod
    def _openai_chat_url(base_url, default_endpoint):
        cleaned = str(base_url or "").strip().rstrip("/")
        if not cleaned:
            return default_endpoint
        if cleaned.endswith("/chat/completions"):
            return cleaned
        if cleaned.endswith("/openai") or re.search(r"/v\d+[a-z0-9-]*$", cleaned, re.I):
            return f"{cleaned}/chat/completions"
        return f"{cleaned}/v1/chat/completions"

    def _payload(self,model,system,user,thinking,max_tokens):
        if not valid_model_id(model):
            raise ProviderConfigError("请选择支持的模型。")
        with self.lock:
            base_url = self.base_url
        target_endpoint = self._openai_chat_url(base_url, self.endpoint)
        is_deepseek_host = urlsplit(target_endpoint).hostname == "api.deepseek.com"
        target_model = LEGACY_DEEPSEEK_ALIASES.get(model, model) if is_deepseek_host else model
        bare_low = target_model.split(":", 1)[-1].rsplit("/", 1)[-1].lower()
        out_tokens = max(64, int(max_tokens or 4500))
        payload = {"model": target_model, "messages": [{"role": "system", "content": system},
                                                       {"role": "user", "content": user}],
                   "max_tokens": out_tokens, "stream": True, "stream_options":{"include_usage":True}}
        # ISS-056 Final Spec: Deterministic per-family thinking policy (zero silent-pass traps, zero Gemini-4 truncation):
        # 1. Gemini 4 force-thinking family: cannot zero out thinking -> low effort + 32K/64K floor max_tokens (clamped <=65536).
        if bare_low.startswith(GEMINI_FORCE_THINKING_PREFIXES):
            payload["reasoning_effort"] = "low"
            floor_cap = 65536 if out_tokens >= 8000 else 32768
            payload["max_tokens"] = min(65536, max(floor_cap, out_tokens + 24576))
        # 2. Gemini 3.x / 2.x no-thinking-capable family: ALWAYS top-level reasoning_effort="none" (0 reasoning tokens).
        elif bare_low.startswith(GEMINI_NO_THINKING_PREFIXES):
            payload["reasoning_effort"] = "none"
        # 3. DeepSeek family: ALWAYS explicitly disable thinking.
        elif is_deepseek_host or bare_low.startswith("deepseek"):
            payload["thinking"] = {"type": "disabled"}
        return payload

    def _send_attempt(self, *, target, observer, model, system, user, structured, thinking, max_tokens,
                      metrics, tried_requests):
        with self.lock:
            self.validate_target(target)
            target_endpoint = target.endpoint
            body = self._payload(model, system, user, thinking, max_tokens)
        if structured:
            body["response_format"] = {"type": "json_object"}
        # Compare the final wire parameters after model aliases, thinking policy,
        # output floors/caps and response format. The retry signature excludes credentials.
        payload_bytes = json.dumps(body, ensure_ascii=False, sort_keys=True).encode()
        metrics.output_limit = body.get("max_tokens", body.get("max_completion_tokens"))
        metrics.fingerprint = (target_endpoint, hashlib.sha256(payload_bytes).digest())
        if tried_requests and metrics.fingerprint in tried_requests:
            raise tried_requests[metrics.fingerprint]
        key = target.credential
        metrics.rate_key = (target_endpoint, body["model"], hashlib.sha256(key.encode()).digest())
        cb_key = f"{target_endpoint}|{body['model'].strip().lower()}"
        request = Request(target_endpoint, payload_bytes,
                          {"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                           "Accept":"text/event-stream"})
        is_deepseek_host = urlsplit(target_endpoint).hostname == "api.deepseek.com"
        is_lan_host = is_private_or_local_host(target_endpoint)
        direct=bool(is_lan_host or (is_deepseek_host and self.direct_opener and getattr(self.transport,"direct",False)))
        opener=(build_opener(ProxyHandler({}),NoRedirect()) if (is_lan_host and self.opener.__class__.__module__.startswith("urllib"))
                else (self.direct_opener if direct and self.direct_opener else self.opener))
        cb_epoch = ENDPOINT_CIRCUIT_BREAKER.before_call(cb_key)
        try:
            if is_op_cancelled():
                raise OperationCancelled("操作已取消。")
            with self.lock:
                self.validate_target(target)
                self.credential_cooldowns.check(metrics.rate_key)
            # Last local gate. No attempt ID, budget charge or ledger entry before admission.
            if observer is not None:
                if getattr(observer, "supports_budget_reservation", False) is True:
                    # Use the final wire limits (including thinking floors and retry adjustments).
                    observer.before(model, prompt_bytes=len(payload_bytes), max_tokens=metrics.output_limit)
                else:
                    observer.before(model)
                metrics.activity = getattr(observer, "activity", None)
            metrics.sent = True
            metrics.start = time.monotonic()
            result = self._complete_one(key=key, model=model, request=request, opener=opener,
                                        structured=structured, metrics=metrics, direct=direct)
        except Problem as exc:
            code = getattr(exc, "error_code", "")
            if metrics.sent and (code in {"network", "timeout", "stream_interrupted"} or code.startswith("http_5")):
                ENDPOINT_CIRCUIT_BREAKER.record_failure(cb_key, cb_epoch)
            raise
        else:
            ENDPOINT_CIRCUIT_BREAKER.record_success(cb_key, cb_epoch)
            return result
        finally:
            ENDPOINT_CIRCUIT_BREAKER.release_probe(cb_key, cb_epoch)

    def _complete_one(self, *, key, model, request, opener, structured, metrics, direct):
        try:
            with opener.open(request, timeout=360) as response:
                metrics.headers = time.monotonic()
                if metrics.activity:
                    metrics.activity("model_headers")
                _attach_op_response(response)
                try:
                    result = self._read_completion(response, long_context=len(request.data or b"")>200000,
                                                   metrics=metrics)
                finally:
                    _attach_op_response(None)
        except HTTPError as exc:
            metrics.headers = time.monotonic()
            status = exc.code
            retry_after = _parse_retry_after(getattr(exc, "headers", None)) if status == 429 else None
            try:
                upstream_error = exc.read(8192).decode("utf-8", "replace") if status == 400 else ""
            except (HTTPException, OSError, ValueError, AttributeError):
                upstream_error = ""
            finally:
                exc.close()
            if is_op_cancelled():
                raise OperationCancelled("操作已取消。") from None
            raise _http_problem(status, upstream_error, retry_after=retry_after) from None
        except Problem:
            if not is_op_cancelled():
                self.transport.direct=not direct
            raise
        except (URLError, OSError, HTTPException) as exc:
            if is_op_cancelled():
                raise OperationCancelled("操作已取消。") from None
            self.transport.direct=not direct
            timeout = isinstance(getattr(exc, "reason", exc), TimeoutError)
            code = "timeout" if timeout else "stream_interrupted" if metrics.streaming else "network"
            raise _gateway_problem("stream" if metrics.streaming else "transport", code,
                                   "连接模型接口超时或失败。请检查网络后重试。") from None
        except (ValueError, UnicodeError):
            if is_op_cancelled():
                raise OperationCancelled("操作已取消。") from None
            raise _gateway_problem("stream" if metrics.streaming else "response", "invalid_json",
                                   "模型接口返回了无法读取的响应。") from None
        try:
            if not isinstance(result, dict):
                raise _gateway_problem("response", "output_shape", "模型返回 JSON 顶层格式无效，需要对象。")
            raw_usage = redact_payload(result["usage"], secrets=(key,)) if isinstance(result.get("usage"), dict) else None
            choices = result.get("choices")
            if not isinstance(choices, list) or not choices:
                err = _gateway_problem("response", "output_shape",
                                       "响应缺少候选内容（可能触发上游内容安全策略拦截）。", "choices")
                err.usage = raw_usage
                raise err
            choice = choices[0]
            if not isinstance(choice, dict):
                raise _gateway_problem("response", "output_shape", "模型返回 JSON 字段无效：choices。", "choices")
            reason = choice.get("finish_reason")
            if str(reason or "").lower() in {"content_filter", "safety", "prohibited_content"}:
                err = _gateway_problem("response", "content_blocked",
                                       f"内容安全策略拦截了该请求（{reason}），请切换模型或调整措辞。", "choices.finish_reason")
                err.usage = raw_usage
                raise err
            message = choice.get("message")
            if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                err = _gateway_problem("response", "output_shape",
                                       "模型返回 JSON 字段无效：choices.message.content。", "choices.message.content")
                err.usage = raw_usage
                raise err
            if not metrics.streaming and message["content"].strip():
                metrics.first = time.monotonic()
            content = _strip_thought_blocks(message["content"].strip())
            usage = raw_usage
        except Problem:
            raise
        except (IndexError, KeyError, TypeError, AttributeError):
            raise _gateway_problem("response", "output_shape", "模型响应缺少预期内容。") from None
        with self.lock:
            if self.key() == key:
                self.verified = True
        if may_contain_secret(content, secrets=(key,)):
            if structured:
                try:
                    parsed = json.loads(content)
                except ValueError:
                    parsed = None
                if isinstance(parsed, (dict,list)):
                    sanitized = redact_payload(parsed, secrets=(key,))
                    if sanitized != parsed:
                        content = json.dumps(sanitized, ensure_ascii=False)
                else:
                    content = redact_text(content, secrets=(key,))
            else:
                content = redact_text(content, secrets=(key,))
        return content, redact_text(reason, secrets=(key,)), usage

    @staticmethod
    def _drain_stream_tail(response):
        """Give the HTTP terminator a short window after the final SSE event."""
        read_tail = getattr(response, "read1", None)
        if read_tail is None:
            return
        sock = _response_socket(response)
        original_timeout = None
        timeout_changed = False
        deadline = time.monotonic() + 0.5
        remaining = 256
        try:
            if sock is not None:
                original_timeout = sock.gettimeout()
            while remaining > 0 and not is_op_cancelled():
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                if sock is not None:
                    sock.settimeout(min(left, original_timeout) if original_timeout is not None else left)
                    timeout_changed = True
                chunk = read_tail(remaining)
                if not chunk:
                    break
                remaining -= len(chunk)
        except (HTTPException, OSError, ValueError):
            # The SSE result is complete even if the transport fails during shutdown.
            pass
        finally:
            if timeout_changed:
                try:
                    sock.settimeout(original_timeout)
                except OSError:
                    pass  # Explicit cancellation may already have closed the socket.

    @staticmethod
    def _read_completion(response, *, long_context=False, metrics=None):
        headers=getattr(response,"headers",{})
        streaming = headers.get("Content-Type","").split(";")[0].strip().lower()=="text/event-stream"
        if metrics is not None:
            metrics.streaming = streaming
        timeout = SSE_LARGE_STREAM_SECONDS if long_context else SSE_STREAM_SECONDS
        deadline = time.monotonic() + timeout
        # An iterator waiting for a newline can otherwise run past its absolute deadline.
        expired = threading.Event()
        def abort_read():
            expired.set()
            _force_close_response(response)
        timer = threading.Timer(timeout, abort_read)
        timer.daemon = True
        timer.start()
        try:
            return DeepSeek._read_sse(response, deadline, metrics=metrics) if streaming else json.load(response)
        finally:
            timer.cancel()
            if is_op_cancelled():
                raise OperationCancelled("操作已取消。") from None
            if expired.is_set():
                raise _gateway_problem("stream" if streaming else "transport", "timeout",
                                       "模型响应流超过总超时，已中止当前连接。") from None

    @staticmethod
    def _read_sse(response, stream_deadline, *, metrics=None):
        chunks=[]
        reason=None
        usage=None
        content_deadline = time.monotonic() + 360.0
        for line in response:
            if is_op_cancelled():
                raise OperationCancelled("操作已取消。")
            now_mono = time.monotonic()
            if now_mono > stream_deadline or now_mono > content_deadline:
                _force_close_response(response)
                raise _gateway_problem("stream", "timeout", "模型响应流长时间未完成（已超过超时上限），已自动中止以便重试。")
            line=line.strip()
            if line.startswith(b":"):
                content_deadline = now_mono + 360.0
                continue
            if not line.startswith(b"data:"):
                continue
            data=line[5:].strip()
            if not data:  # Some proxies send an empty SSE data line as a heartbeat.
                continue
            if data==b"[DONE]":
                if metrics is not None:
                    metrics.done = now_mono
                DeepSeek._drain_stream_tail(response)
                if is_op_cancelled():
                    raise OperationCancelled("操作已取消。")
                if reason is not None or chunks:
                    return {"choices":[{"message":{"content":"".join(chunks)},"finish_reason":reason or "stop"}],"usage":usage}
                break
            event=json.loads(data)
            if not isinstance(event,dict):
                raise _gateway_problem("stream", "output_shape", "模型接口返回了无法读取的响应。")
            if event.get("error"):
                error = event["error"]
                if isinstance(error, dict):
                    status = str(error.get("status") or error.get("status_code") or error.get("code") or "")
                    code = str(error.get("code") or "").lower()
                    if code in {"unsupported_country", "context_length_exceeded"}:
                        status = "400"
                    elif code in {"invalid_api_key", "authentication_error"}:
                        status = "401"
                    elif code in {"rate_limit_exceeded", "rate_limit_error"}:
                        status = "429"
                    if status in {"400","401","402","403","413","429","500","502","503","504","524"}:
                        retry_after = None
                        if status == "429":
                            retry_after = _parse_retry_after(getattr(response, "headers", None))
                            if retry_after is None:
                                delay = error.get("retry_after", error.get("retry_after_seconds"))
                                retry_after = _parse_retry_after({"Retry-After": delay})
                        raise _http_problem(int(status), code + " " + str(error.get("message",""))[:2000],
                                            stream=True, retry_after=retry_after)
                raise _gateway_problem("stream", "stream_error", "模型在响应流中返回错误，数据流中断。")
            if isinstance(event.get("usage"),dict):
                usage=event["usage"]
            choices=event.get("choices") or []
            if choices:
                content_deadline = time.monotonic() + 360.0
            if not isinstance(choices,list):
                raise _gateway_problem("stream", "output_shape", "模型接口返回了无法读取的响应。", "choices")
            for index,item in enumerate(choices):
                if not isinstance(item,dict) or item.get("index",index)!=0:
                    continue
                delta=item.get("delta") or {}
                if not isinstance(delta,dict):
                    raise _gateway_problem("stream", "output_shape", "模型接口返回了无法读取的响应。", "choices.delta")
                part=delta.get("content")
                # Relay keep-alives are not evidence of model progress.
                if (metrics is not None and metrics.activity
                        and (part or delta.get("reasoning_content"))
                        and (metrics.last_stream_update is None or now_mono - metrics.last_stream_update >= 1)):
                    metrics.last_stream_update = now_mono
                    metrics.activity("model_streaming")
                if isinstance(part,str):
                    if metrics is not None and metrics.first is None and part.strip():
                        metrics.first = now_mono
                    chunks.append(part)
                elif "content" in delta:
                    raise _gateway_problem("stream", "output_shape",
                                           "模型响应结构错误：choices.delta.content 必须是字符串。",
                                           "choices.delta.content")
                if item.get("finish_reason") is not None:
                    reason=item["finish_reason"]
        raise _gateway_problem("stream", "stream_interrupted", "DeepSeek 数据流中断，未收到完整结果。")

WINDOW_TIERS = {
    "1M_DIRECT": (155000, 215000, 110, 2), "1M_PROXY": (85000, 120000, 55, 1),
    "256K_STD": (85000, 120000, 55, 1), "128K_STD": (45000, 65000, 30, 1),
    "32K_LOCAL": (15000, 22000, 10, 1),
}


def resolve_model_window_spec(provider_client, model_id):
    model = str(model_id).lower().split(":")[-1].rsplit("/",1)[-1]
    endpoint = getattr(provider_client,"base_url","") or getattr(provider_client,"endpoint","")
    host = (urlsplit(endpoint).hostname or "").lower()
    official = any(host == h or host.endswith("."+h) for h in ("googleapis.com","aliyuncs.com"))
    if model.startswith(("gemini-4","gemini-3","gemini-2.5","gemini-pro-latest","qwen-long")):
        tier = "1M_DIRECT" if official else "1M_PROXY"
    elif "ollama" in str(model_id).lower() or ":11434" in endpoint or "32k" in model:
        tier = "32K_LOCAL"
    elif model.startswith(("kimi-k2","qwen-max","qwen-plus","glm-4-long")):
        tier = "256K_STD"
    else:
        tier = "128K_STD"
    tokens, chars, chapters, workers = WINDOW_TIERS[tier]
    return dict(tier=tier,safe_input_tokens=tokens,max_chars=chars,max_chapters=chapters,concurrency=workers)
