"""Explicitly configured alternate provider, multi-model fallback pool, and role-based utility routing."""
import json
from dataclasses import replace
from pathlib import Path
import re
import threading
import time

from desktop_state import WindowsVault, atomic_bytes
from diagnostics import ACTION_IDS, reason_code
from llm_gateway import ENDPOINT_CIRCUIT_BREAKER, DeepSeek, MODEL_RATES, MODELS, Problem, _chat_endpoint, valid_model_id
from provider_hub import ProviderHub
from llm_gateway import ProviderConfigError, cooldown_error, is_op_cancelled, long_rate_limit, validate_base_url, migrated_base_url
from secret_redaction import redact_payload

POOL_COOLDOWN_SECONDS = 3600.0
TRANSIENT_COOLDOWN_SECONDS = 20
STREAM_FAILURES = {"stream_error", "stream_interrupted"}
POOL_FALLBACK_CODES = STREAM_FAILURES | {"endpoint_cooldown", "credential_cooldown", "http_402", "http_429", "http_500", "http_502", "http_503", "http_504", "network", "content_blocked"}
GATEWAY_BREAKER_CODES = {"http_502", "http_503", "http_504", "network"}


def _audit_price_tier(primary, alternate):
    current = MODEL_RATES.get(primary.split(":", 1)[-1].rsplit("/", 1)[-1].lower())
    target = MODEL_RATES.get(alternate.split(":", 1)[-1].rsplit("/", 1)[-1].lower())
    if not current or not target:
        return 2
    return int(target[1] > current[1] or target[2] > current[2])


# Use the same canonical IDs as the usage ledger. ACTION_IDS includes localized
# operation names as well as workflow aliases (e.g. serial_pacing_review).
PLAN_ACTIONS = {
    "wizard", "ideation", "framework_chat", "inspiration", "inspiration_launch",
    "book_proposal", "chat_proposal", "short_story_proposal", "short_story_launch",
    "short_story_card", "book_card_polish", "fanqie_card_polish", "profile_calibration",
    "revision_assistant", "revision_plan", "revision_volumes", "project_editor",
    "shelf_plan", "shelf_replan", "bible", "master_outline", "complete_master",
    "outline", "fill_outline", "redraft_outline", "shorten_outline", "reverse_outline",
    "plan_audit", "stage_review", "length_replan", "adapt", "plan_only",
}
REVIEW_ACTIONS = {
    "opening_check", "ending_audit", "submission_audit", "review", "signing_review", "debut_review",
    "full_submission_scan", "short_story_review", "macro_submission_outline", "macro_submission_sample",
    "macro_submission_report", "macro_submission_scan", "macro_submission_confirm",
    "independent_review", "opening_reader_test", "opening_blind", "opening_assessment",
    "opening_first_three", "opening_first_ten", "opening_missing_scores", "opening_quote_check",
    "submission_check", "submission_missing_scores", "full_review", "ending_check",
    "submission_preflight", "full_submission_finish",
}
UTILITY_ACTIONS = {
    "chapter_acceptance", "continuity_check", "continuity_recheck", "internal_recheck",
    "cast_scan", "refresh", "retitle", "rewrite_title", "locate_quote",
    "compress", "oversize_compression", "expand_body", "adjust_body",
}
WRITE_ACTIONS = {"write", "redraft", "revise", "polish", "plot_repair", "local_rewrite"}


def _observer_context(observer):
    local = getattr(observer,"local",None)
    read_context = getattr(observer,"diagnostic_context",None)
    context = read_context() if callable(read_context) else None
    return dict(project_id=getattr(local,"diagnostic_project",getattr(local,"project",None)),
                task_id=getattr(local,"task",None),
                step=getattr(local,"action",None),**(context if isinstance(context,dict) else {}))


class OpenAI(DeepSeek):
    provider_name="OpenAI"
    # Only a key intentionally configured in this app can enable another service.
    environment_key=""

    def __init__(self,vault):
        super().__init__(_chat_endpoint("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions", add_v1=True), vault=vault)

    def _payload(self,model,system,user,thinking,max_tokens):
        if str(model or "").split(":", 1)[-1].rsplit("/", 1)[-1].lower().startswith(("deepseek", "gemini-")):
            return super()._payload(model, system, user, thinking, max_tokens)
        return {"model":model,"messages":[{"role":"system","content":system},{"role":"user","content":user}],
                "max_completion_tokens":max_tokens,"stream":True,"stream_options":{"include_usage":True}}


class RoutedProvider:
    supports_request_observer=True
    resolves_credentials=True

    def __init__(self,primary,folder,diagnostics=None,*,secondary=None):
        self.primary=primary
        self.config=Path(folder)/"backup-model.json"
        self.secondary=secondary or OpenAI(WindowsVault(Path(folder)/"openai-backup.dpapi","openai-backup-key-v1"))
        if self.secondary is primary:
            raise ProviderConfigError("备用客户端必须与主供应商隔离。")
        self.secondary.provider_id = "secondary"
        self.secondary.environment_key = ""
        self.secondary.credential_cooldowns = primary.credential_cooldowns
        self.diagnostics=diagnostics
        self.routing=threading.local()
        self._secondary_lock=threading.Lock()
        self._secondary_failures=0
        self._secondary_disabled=""
        self._pool_cooldowns={}
        self._last_used_model=""
        self.hub=ProviderHub(folder, primary_client=primary)
        try:
            prefs=json.loads(self.config.read_text(encoding="utf-8"))
            if not isinstance(prefs, dict):
                raise ProviderConfigError("备用模型设置格式不正确。")
            safe_prefs=redact_payload(dict(prefs,base_url=migrated_base_url(prefs.get("base_url"))))
            for field in ("model","utility_model"):
                if safe_prefs.get(field) and not valid_model_id(safe_prefs[field]):
                    safe_prefs[field]=""
            if isinstance(safe_prefs.get("fallback_pool"),list):
                safe_prefs["fallback_pool"]=[m for m in safe_prefs["fallback_pool"] if valid_model_id(m)]
            self.options=self._options(safe_prefs)
            if prefs != self.options:
                atomic_bytes(self.config,json.dumps(self.options,ensure_ascii=False).encode("utf-8"))
        except (OSError,ValueError,Problem):
            self.options={"model":"","base_url":"","fallback":False,"review":False,"full_review":False,
                          "fallback_pool":[],"utility_model":""}
        self.secondary.set_base_url(self.options["base_url"])

    def __getattr__(self,name):
        return getattr(self.primary,name)

    def _secondary_ready(self):
        with self._secondary_lock:
            return not self._secondary_disabled

    def _record_secondary_failure(self,exc):
        code=reason_code(exc) or ""
        with self._secondary_lock:
            if code in {"http_401","http_402","http_403"}:
                self._secondary_disabled=code
            elif code in {"network","http_429","http_500","http_502","http_503","http_504"} or "安全策略" in str(exc):
                self._secondary_failures+=1
                if self._secondary_failures>=3:
                    self._secondary_disabled=code or "network"

    def _record_secondary_success(self):
        with self._secondary_lock:
            self._secondary_failures=0
            self._secondary_disabled=""

    @staticmethod
    def _parse_pool(raw):
        if isinstance(raw, str):
            items = [x.strip() for x in re.split(r"[\s,;，、\n]+", raw) if x.strip()]
        elif isinstance(raw, list):
            items = [str(x).strip() for x in raw if str(x).strip()]
        else:
            items = []
        clean = []
        for item in items:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,119}", item):
                raise ProviderConfigError(f"备用模型池中的模型 ID 无效：{item}")
            if item not in clean:
                clean.append(item)
        return clean[:8]

    @staticmethod
    def _options(data):
        if not isinstance(data,dict):
            raise ProviderConfigError("备用模型设置格式不正确。")
        model=data.get("model","")
        if not isinstance(model,str) or model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,119}",model):
            raise ProviderConfigError("请输入有效的 Gemini / OpenAI 模型 ID。")
        base_url=validate_base_url(data.get("base_url",""))
        utility_model=str(data.get("utility_model","") or "").strip()
        if utility_model and not valid_model_id(utility_model):
            raise ProviderConfigError("轻量验收/压缩模型 ID 无效。")
        fallback_pool=RoutedProvider._parse_pool(data.get("fallback_pool", []))
        return {"model":model,"base_url":base_url,"fallback":data.get("fallback") is True,
                "review":data.get("review") is True,"full_review":data.get("full_review") is True,
                "fallback_pool":fallback_pool,"utility_model":utility_model}

    def configure_backup(self,data,remember):
        options=self._options(data)
        key=data.get("key","")
        clear=data.get("clear") is True
        if not isinstance(key,str):
            raise ProviderConfigError("备用 API Key 格式不正确。")
        if "base_url" not in data:
            options["base_url"] = self.options.get("base_url", "")
        if options["fallback"] or options["review"] or options["full_review"]:
            if not options["model"] or clear or not (key or self.secondary.settings()["configured"]):
                raise ProviderConfigError("启用备用或复审，请填写备用 API Key（Gemini / OpenAI）和模型 ID。")
        self.secondary.configure_connection(options["base_url"], key="" if clear else key or None, remember=remember)
        options=redact_payload(options)
        atomic_bytes(self.config,json.dumps(options,ensure_ascii=False).encode("utf-8"))
        self.options=options
        with self._secondary_lock:
            self._secondary_failures=0
            self._secondary_disabled=""

    def backup_settings(self):
        with self._secondary_lock:
            disabled=self._secondary_disabled
            active_model=self._last_used_model
        return redact_payload(self.options | {"configured":self.secondary.settings()["configured"],
                               "disabled":disabled,"active_model":active_model})

    def has_fallback_pool(self):
        return bool(self.options.get("fallback_pool") or self.hub.resolve_pool())

    def hub_snapshot(self):
        snap = self.hub.snapshot()
        snap["cooldowns"] = self.cooldown_status()
        return snap

    def cooldown_status(self):
        """Return currently cooling models with remaining seconds for UI visibility (ISS-056)."""
        now_ts = time.monotonic()
        active = []
        with self._secondary_lock:
            expired = []
            for label, until in self._pool_cooldowns.items():
                rem = until - now_ts
                if rem > 0:
                    active.append({"model": label, "remaining_seconds": max(1, round(rem))})
                else:
                    expired.append(label)
            for label in expired:
                self._pool_cooldowns.pop(label, None)
        active.sort(key=lambda x: -x["remaining_seconds"])
        return active

    def clear_cooldowns(self):
        """Immediately clear all model cooldowns and secondary-circuit flags (ISS-056)."""
        with self._secondary_lock:
            cleared = len(self._pool_cooldowns)
            self._pool_cooldowns.clear()
            self._secondary_failures = 0
            self._secondary_disabled = ""
            ENDPOINT_CIRCUIT_BREAKER.reset()
        return cleared

    def all_models(self):
        return self.hub.all_models()

    def save_provider(self, pid, **kwargs):
        return self.hub.save_provider(pid, **kwargs)

    def add_provider(self, **kwargs):
        return self.hub.add_provider(**kwargs)

    def delete_provider(self, pid):
        return self.hub.delete_provider(pid)

    def sync_provider_models(self, pid):
        return self.hub.sync_models(pid)

    def discover_provider_models(self, pid="", *, base_url="", temp_key=""):
        return self.hub.discover_models(pid, base_url=base_url, temp_key=temp_key)

    def update_provider_models(self, pid, **kwargs):
        return self.hub.update_provider_models(pid, **kwargs)

    def test_provider(self, pid, model=""):
        return self.hub.test_provider(pid, model=model)

    def save_routes(self, routes_payload=None, fallback_pool=None):
        return self.hub.save_routes(routes_payload=routes_payload, fallback_pool=fallback_pool)

    @staticmethod
    def _infer_role(action, prefer_utility=False, prefer_secondary=False, prefer_full_review=False):
        action = ACTION_IDS.get(action, action)
        if prefer_secondary or prefer_full_review or action in REVIEW_ACTIONS:
            return "review"
        if prefer_utility or action in UTILITY_ACTIONS:
            return "utility"
        if action in PLAN_ACTIONS:
            return "plan"
        if action in WRITE_ACTIONS:
            return "write"
        return ""

    def review_window_spec(self, model):
        from llm_gateway import resolve_model_window_spec
        hit = self.hub.resolve_role("review", strict=True)
        if hit:
            client, active = hit.client, hit.model_id
        elif self.full_review_requested():
            client, active = self.secondary, self.options.get("model") or model
        else:
            client, active = self.primary, model
        return resolve_model_window_spec(client, active)

    def planned_model_name(self, action, fallback_model="", *, prefer_utility=False,
                           prefer_secondary=False, prefer_full_review=False):
        role = self._infer_role(action, prefer_utility, prefer_secondary, prefer_full_review)
        configured=self.hub.route_label(role or "write")
        if configured and self.hub.resolve_role(role or "write") is None:
            return configured
        target = self._resolve_action(role, fallback_model, prefer_utility, strict=False)
        if target is None:
            return fallback_model or self.active_model_name()
        chapter_audit = action in ("剧情验收", "chapter_acceptance")
        ready, _ = self._ordered_targets(target, chapter_audit=chapter_audit)
        return ready[0].label if ready else ""

    def _resolve_action(self, role, model, prefer_utility, *, strict, thinking=False):
        target = self.hub.resolve_role(role or "write", strict=strict)
        if not role and not target:
            target = self.hub.resolve_role("plan", strict=strict)
        if target is not None:
            return replace(target, thinking_policy=False) if prefer_utility or thinking is False else target
        if prefer_utility and self.options.get("utility_model"):
            model = self.options["utility_model"]
        if ":" in str(model):
            return self.hub.resolve_model(model, strict=strict)
        return self.hub.resolve_primary(model, thinking, strict=strict)

    def active_model_name(self):
        if local := getattr(self.routing, "model", ""):
            return local
        with self._secondary_lock:
            return self._last_used_model

    def _ordered_targets(self, primary, *, chapter_audit):
        pool = self.hub.resolve_pool()
        if not pool and primary.client is self.primary:
            pool = [self.hub.resolve_model(name) if ":" in name else self.hub.resolve_primary(name)
                    for name in self.options.get("fallback_pool", ())]
        # Hub resolution can acquire vault locks. Never do that under the cooldown lock.
        cooling = self._cooldown_snapshot()
        seen = set()
        targets = []
        deadlines = []
        for target in (primary, *pool):
            sig = (target.endpoint, target.model_id, target.credential)
            if sig in seen:
                continue
            seen.add(sig)
            if target.label in cooling:
                deadlines.append(cooling[target.label])
            else:
                targets.append(target)
        if chapter_audit:
            targets.sort(key=lambda t: -1 if t is primary else _audit_price_tier(primary.model_id, t.model_id))
        return targets, min(deadlines, default=None)

    def settings(self):
        base = dict(self.primary.settings())
        if self.hub.legacy_primary_disconnected():
            base.update(configured=False, source=None)
        if not base.get("configured") and self.hub.has_any_configured():
            base["configured"] = True
            base["source"] = "model_hub"
        return base

    def snapshot_key(self):
        """Legacy API only. A hub credential must never escape its resolved destination."""
        if self.hub.legacy_primary_disconnected():
            raise ProviderConfigError("主供应商已断开，请在模型中心配置角色模型。")
        return self.primary.snapshot_key()

    def independent_review(self):
        rev = self.hub.resolve_role("review")
        if rev is not None:
            wr = self.hub.resolve_role("write")
            # Skip redundant independent review when review and write point to the exact same (gateway, model).
            if wr is not None and rev.endpoint == wr.endpoint and rev.model_id == wr.model_id:
                return False
            return True
        return bool(self.options["review"] and self.options["model"] and self.secondary.settings()["configured"])

    def full_review_requested(self):
        if self.hub.resolve_role("review") is not None:
            return True
        return bool(self.options["full_review"] and self.options["model"] and self.secondary.settings()["configured"])

    def _cooldown_snapshot(self):
        now_ts = time.monotonic()
        with self._secondary_lock:
            return {key: until for key, until in self._pool_cooldowns.items() if until > now_ts}

    def _mark_pool_cooldown(self, model_name, seconds=POOL_COOLDOWN_SECONDS, *, retry_not_before=None):
        until = retry_not_before if retry_not_before is not None else time.monotonic() + seconds
        with self._secondary_lock:
            self._pool_cooldowns[model_name] = max(self._pool_cooldowns.get(model_name, 0), until)

    def _send(self, target, observer, options, *, retry_stream=False):
        until = self._cooldown_snapshot().get(target.label)
        if until is not None:
            raise cooldown_error(until)
        try:
            result = target.send(_observer=observer, **options)
        except Problem as exc:
            until = getattr(exc, "retry_not_before", None)
            if until is not None:
                self._mark_pool_cooldown(target.label, retry_not_before=until)
            elif (retry_stream and getattr(exc, "error_code", None) in STREAM_FAILURES
                  and not is_op_cancelled() and not getattr(exc, "retry_after", None)):
                # A single clean retry on the first choice. Re-enter admission so
                # cancellation, cooldowns, budgets and physical receipts still apply.
                return self._send(target, observer, options)
            raise
        self._record_used_model(target.label)
        return result

    def _record_used_model(self, model_name):
        self.routing.model = model_name
        with self._secondary_lock:
            self._last_used_model = model_name

    supports_explicit_model = True

    def complete(self, *, _observer=None, prefer_secondary=False, prefer_full_review=False,
                 prefer_utility=False, explicit_model=False, **kwargs):
        model = kwargs.pop("model", "")
        supplied_key = kwargs.pop("key", None)
        thinking = kwargs.pop("thinking", None)
        review=None
        if prefer_full_review or prefer_secondary:
            review = self.hub.resolve_role("review", strict=True)
            if review is not None:
                # Independent cross-checks keep the explicit reviewer. A full review
                # sharing the writer's model may use the configured fallback pool.
                if prefer_secondary or self.independent_review():
                    return self._send(review, _observer, kwargs)
            elif not (self.full_review_requested() if prefer_full_review else self.independent_review()):
                raise ProviderConfigError("独立终审待配置：请前往「模型中心」为「独立终审」指定模型。")
            elif not self._secondary_ready():
                raise Problem("备用复审模型暂不可用，已跳过以防阻塞主流程。")
            else:
                return self._alternate(kwargs, _observer, None if prefer_full_review else "secondary_review")

        action_name = getattr(getattr(_observer, "local", None), "action", "")
        role = self._infer_role(action_name, prefer_utility=prefer_utility)
        if review is not None:
            target = review
        elif explicit_model:
            target = self.hub.resolve_model(model, strict=True)
        else:
            target = self._resolve_action(role, model, prefer_utility, strict=True, thinking=thinking)
        if target.client is self.primary and supplied_key is not None and supplied_key != target.credential:
            raise ProviderConfigError("传入凭据与主供应商不匹配。")
        task = getattr(getattr(_observer, "local", None), "task", None)
        chapter_audit = action_name in ("剧情验收","chapter_acceptance")
        enabled=bool(review is None and self.options["fallback"] and self.options["model"] and self.secondary.settings()["configured"]
                     and self._secondary_ready())
        if enabled and task and not chapter_audit and getattr(self.routing,"balance_task",None)==task:
            return self._alternate(kwargs,_observer,None)

        ordered_targets, earliest = self._ordered_targets(target, chapter_audit=chapter_audit)
        if not ordered_targets:
            if enabled:
                return self._alternate(kwargs, _observer, "provider_fallback", from_model=target.label)
            raise cooldown_error(earliest)

        if self.diagnostics and ordered_targets[0] is not target:
            remaining=self._cooldown_snapshot().get(target.label,0)-time.monotonic()
            self.diagnostics.record("provider_fallback",**_observer_context(_observer),
                                    phase="pool_cooldown",code="endpoint_cooldown",
                                    from_model=target.label,to_model=ordered_targets[0].label,
                                    cooldown_seconds=max(1,int(remaining+0.999)),
                                    detail="跳过冷却中的首选模型，使用已启用的备用模型。")
        last_exc = None
        last_label = None
        first_failure = None
        gw_failures = {}
        tripped_gateways = set()
        for idx, candidate in enumerate(ordered_targets):
            t_label, gw = candidate.label, candidate.endpoint
            if gw in tripped_gateways:
                continue
            try:
                return self._send(candidate, _observer, kwargs,
                                  retry_stream=idx == 0 and (len(ordered_targets) > 1 or enabled))
            except Problem as exc:
                code = getattr(exc, "error_code", None)
                # A local circuit breaker may still have a healthy alternate endpoint.
                if is_op_cancelled() or (code != "endpoint_cooldown" and long_rate_limit(exc)):
                    raise
                if code in (None, "gateway_error"):
                    code = reason_code(exc)
                if code not in POOL_FALLBACK_CODES:
                    raise
                last_exc = exc
                last_label = t_label
                if first_failure is None:
                    first_failure = (exc, code)
                if len(ordered_targets) > 1 or enabled or earliest is not None:
                    # Single-chapter content_blocked is content-specific, not model exhaustion;
                    # fall back for this call only without banishing the locked primary model for 1h.
                    seconds = None
                    if code not in {"content_blocked", "endpoint_cooldown", "credential_cooldown"}:
                        default=(TRANSIENT_COOLDOWN_SECONDS if code in GATEWAY_BREAKER_CODES or code in STREAM_FAILURES or code=="http_500"
                                 else POOL_COOLDOWN_SECONDS)
                        seconds = getattr(exc, "retry_after", None) or default
                        if not getattr(exc, "retry_not_before", None):
                            self._mark_pool_cooldown(t_label, seconds)
                    if code in GATEWAY_BREAKER_CODES:
                        gw_failures[gw] = gw_failures.get(gw, 0) + 1
                        if gw_failures[gw] >= 2:
                            tripped_gateways.add(gw)
                    next_target = next(
                        (cand for cand in ordered_targets[idx + 1:] if cand.endpoint not in tripped_gateways),
                        None,
                    )
                    if self.diagnostics and next_target is not None:
                        self.diagnostics.record(
                            "provider_fallback",
                            **_observer_context(_observer),
                            phase=f"pool:{t_label}->{next_target.label}",
                            model=t_label,
                            from_model=t_label,
                            to_model=next_target.label,
                            cooldown_seconds=int(seconds) if seconds else None,
                            code=code,
                            error=exc,
                        )
                    continue
                break

        exc, code = first_failure
        if not enabled:
            raise exc
        if task and code == "http_402":
            self.routing.balance_task = task
        try:
            return self._alternate(kwargs, _observer, "provider_fallback", cause=last_exc, from_model=last_label)
        except Problem as backup_exc:
            # Avoid duplicate api_failed row when _observer already recorded it inside secondary.complete() (ISS-041)
            if self.diagnostics and _observer is None:
                self.diagnostics.record("api_failed", phase="provider_fallback", error=backup_exc)
            if long_rate_limit(backup_exc):
                raise
            backup_code = getattr(backup_exc, "error_code", None) or reason_code(backup_exc)
            if code != "http_402" and backup_code in POOL_FALLBACK_CODES | {"http_401","http_403"}:
                raise exc from None
            raise

    def _alternate(self,settings,observer,event,*,cause=None,from_model=None):
        if self.diagnostics and event:
            self.diagnostics.record(event,**_observer_context(observer),error=cause,
                                    from_model=from_model,
                                    to_model=self.options["model"] if cause else None)
        target = self.secondary.bind_model(self.options["model"])
        expected = DeepSeek._openai_chat_url(self.options["base_url"], self.secondary.endpoint)
        if target.provider_id != "secondary" or target.endpoint != expected:
            raise ProviderConfigError("备用供应商身份或服务地址不匹配。")
        try:
            result = self._send(target, observer, settings)
        except Problem as exc:
            self._record_secondary_failure(exc)
            raise
        self._record_secondary_success()
        return result
