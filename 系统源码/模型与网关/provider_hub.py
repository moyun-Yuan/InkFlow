"""Multi-provider registry, live /v1/models sync, per-provider DPAPI vaults, and role-based routing."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from desktop_state import WindowsVault, atomic_bytes
from llm_gateway import CredentialCooldowns, DeepSeek, MODELS, Problem, is_private_or_local_host, sanitize_api_key_input, valid_model_id
from llm_gateway import NoRedirect, ProviderConfigError, migrated_base_url, validate_base_url
from secret_redaction import redact_payload, redact_text

MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")
NON_CHAT_MODEL_RE = re.compile(
    r"(?:^|[/:_-])(?:text-embedding|embedding|embeddings|rerank|reranker|bge|whisper|tts|speech|audio|transcribe|realtime|dall-e|image|moderation|omni-moderation|imagen|veo|sora|flux|stable-diffusion)(?:$|[/:._0-9-])",
    re.I,
)

PROVIDER_PRESETS = [
    {
        "id": "gemini",
        "name": "Google Gemini",
        "desc": "OpenAI 兼容接口（支持 Google 官方 /v1beta/openai 或自建 Gemini 代理地址）",
        "protocol": "openai",
        "default_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_models": [],
    },
    {
        "id": "openai",
        "name": "OpenAI（GPT）",
        "desc": "OpenAI 官方接口或兼容的代理地址",
        "protocol": "openai",
        "default_base_url": "https://api.openai.com/v1",
        "default_models": [],
    },
    {
        "id": "claude",
        "name": "Anthropic（Claude）",
        "desc": "Anthropic 的 OpenAI 兼容接口或代理地址",
        "protocol": "openai",
        "default_base_url": "https://api.anthropic.com/v1",
        "default_models": [],
    },
    {
        "id": "deepseek",
        "name": "DeepSeek 官方",
        "desc": "DeepSeek 2026 官方直连（OpenAI 兼容，deepseek-flash / deepseek-v4-pro）",
        "protocol": "openai",
        "default_base_url": "https://api.deepseek.com/v1",
        "default_models": [],
    },
    {
        "id": "qwen",
        "name": "阿里云百炼（通义千问）",
        "desc": "DashScope OpenAI 兼容模式，国内直连稳定",
        "protocol": "openai",
        "default_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_models": [],
    },
    {
        "id": "kimi",
        "name": "月之暗面（Kimi）",
        "desc": "超长上下文中文网文友好（OpenAI 兼容）",
        "protocol": "openai",
        "default_base_url": "https://api.moonshot.cn/v1",
        "default_models": [],
    },
    {
        "id": "glm",
        "name": "智谱清言（GLM）",
        "desc": "智谱开放平台 OpenAI 兼容接口",
        "protocol": "openai",
        "default_base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_models": [],
    },
]

PRESET_MAP = {p["id"]: p for p in PROVIDER_PRESETS}
ROLES = ("plan", "write", "utility", "review")
ROLE_DEFAULTS = {
    "plan": {"provider": "", "model": "", "thinking": False},
    "write": {"provider": "", "model": "", "thinking": False},
    "utility": {"provider": "", "model": "", "thinking": False},
    "review": {"provider": "", "model": "", "thinking": False},
}


def _now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_model_list(items, limit=200):
    if isinstance(items, str):
        raw = [x.strip() for x in re.split(r"[\s,;，、\n]+", items) if x.strip()]
    elif isinstance(items, list):
        raw = [str(x).strip() for x in items if str(x).strip()]
    else:
        raw = []
    out = []
    for item in raw:
        if valid_model_id(item) and item not in out:
            out.append(item)
        if len(out) >= limit:
            break
    return out


class ProviderHub:
    """Stores per-provider endpoints, encrypted keys, synced model catalogs, and role routing."""

    def __init__(self, settings_dir, primary_client=None):
        self.folder = Path(settings_dir)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.config_file = self.folder / "providers.json"
        self.primary_client = primary_client
        self.credential_cooldowns = (primary_client.credential_cooldowns if primary_client is not None
                                     else CredentialCooldowns())
        self.lock = threading.RLock()
        self._clients = {}
        self._vaults = {}
        self._opener = build_opener(NoRedirect())
        self._data = self._load_or_seed()

    def _vault(self, pid):
        with self.lock:
            if pid not in self._vaults:
                self._vaults[pid] = WindowsVault(self.folder / f"provider-{pid}.dpapi", f"provider-{pid}-key-v1")
            return self._vaults[pid]

    def _has_provider(self, pid):
        return bool(pid and (pid in self._data["providers"] or pid in PRESET_MAP))

    def _provider_meta(self, pid):
        preset = PRESET_MAP.get(pid)
        cfg = self._data["providers"].get(pid) or {}
        if preset:
            return {
                "id": pid,
                "name": cfg.get("name") or preset["name"],
                "desc": cfg.get("desc") or preset["desc"],
                "protocol": cfg.get("protocol") or preset["protocol"],
                "thinking_style": cfg.get("thinking_style") or "auto",
                "default_base_url": preset["default_base_url"],
                "key_optional": bool(preset.get("key_optional")),
                "custom": False,
            }
        return {
            "id": pid,
            "name": cfg.get("name") or pid,
            "desc": cfg.get("desc") or "自定义协议供应商",
            "protocol": cfg.get("protocol") or "openai",
            "thinking_style": cfg.get("thinking_style") or "auto",
            "default_base_url": cfg.get("base_url") or "",
            "key_optional": bool(cfg.get("key_optional")),
            "custom": True,
        }

    def _client(self, pid):
        with self.lock:
            if pid not in self._clients:
                client = DeepSeek(vault=self._vault(pid), provider_id=pid,
                                  key_optional=self._provider_meta(pid).get("key_optional", False))
                client.credential_cooldowns = self.credential_cooldowns
                # A newly added relay must never inherit a different provider's environment key.
                client.environment_key = {"deepseek":"DEEPSEEK_API_KEY", "gemini":"GEMINI_API_KEY"}.get(pid, "")
                cfg = self._data["providers"].get(pid) or {}
                meta = self._provider_meta(pid)
                base_url = cfg.get("base_url") or meta["default_base_url"]
                try:
                    client.set_base_url(base_url)
                except Problem:
                    raise ProviderConfigError("供应商接口地址无效，请先重新保存服务地址。") from None
                client.set_protocol(meta["protocol"], meta["thinking_style"])
                self._clients[pid] = client
            return self._clients[pid]

    def _default_state(self):
        providers = {}
        for p in PROVIDER_PRESETS:
            providers[p["id"]] = {
                "base_url": p["default_base_url"],
                "protocol": p["protocol"],
                "thinking_style": "auto",
                "models": list(p["default_models"]),
                "custom_models": [],
                "synced_at": "",
            }
        return {
            "version": 1,
            "providers": providers,
            "routes": {k: dict(v) for k, v in ROLE_DEFAULTS.items()},
            "fallback_pool": [],
        }

    def _load_or_seed(self):
        state = self._default_state()
        loaded = False
        if self.config_file.exists():
            try:
                raw = json.loads(self.config_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    loaded = True
                    raw_providers = raw.get("providers") or {}
                    for pid, pcfg in raw_providers.items():
                        if not isinstance(pcfg, dict) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", str(pid)):
                            continue
                        if pid in state["providers"]:
                            target = state["providers"][pid]
                        elif pcfg.get("custom"):
                            target = {
                                "custom": True,
                                "name": str(pcfg.get("name") or pid)[:60],
                                "desc": str(pcfg.get("desc") or "自定义 OpenAI 兼容供应商")[:140],
                                "protocol": "openai",
                                "thinking_style": "auto",
                                "key_optional": bool(pcfg.get("key_optional")),
                                "base_url": "",
                                "models": [],
                                "custom_models": [],
                                "synced_at": "",
                            }
                            state["providers"][pid] = target
                        else:
                            continue
                        if isinstance(pcfg.get("base_url"), str) and pcfg["base_url"].strip():
                            clean_u = migrated_base_url(pcfg["base_url"])
                            if pid == "gemini" and clean_u == "https://generativelanguage.googleapis.com":
                                clean_u = "https://generativelanguage.googleapis.com/v1beta/openai"
                            target["base_url"] = clean_u
                        target["protocol"] = "openai"
                        raw_ts = str(pcfg.get("thinking_style") or "auto").lower()
                        target["thinking_style"] = raw_ts if raw_ts in {"auto", "none", "low", "high", "deepseek"} else "auto"
                        if isinstance(pcfg.get("models"), list):
                            target["models"] = _clean_model_list(pcfg["models"])
                        if isinstance(pcfg.get("custom_models"), list):
                            target["custom_models"] = _clean_model_list(pcfg["custom_models"], 60)
                        if isinstance(pcfg.get("synced_at"), str) and not target.get("synced_at"):
                            target["synced_at"] = pcfg["synced_at"]
                        if pcfg.get("disconnected") is True:
                            target["disconnected"] = True
                        if (pcfg.get("base_url") or target.get("custom")) and not target.get("base_url"):
                            target["disconnected"] = True
                    known_pids = set(state["providers"].keys())
                    for role in ROLES:
                        rcfg = (raw.get("routes") or {}).get(role)
                        if isinstance(rcfg, dict):
                            r_pid = str(rcfg.get("provider") or "").strip()
                            state["routes"][role] = {
                                "provider": r_pid,
                                "model": str(rcfg.get("model") or "").strip(),
                                "thinking": bool(rcfg.get("thinking", ROLE_DEFAULTS[role]["thinking"])),
                            }
                    pool = raw.get("fallback_pool")
                    if isinstance(pool, list):
                        state["fallback_pool"] = self._normalize_pool(pool, known_pids)
                    state = redact_payload(state)
                    if state != raw:
                        self._persist(state)
            except (OSError, ValueError):
                loaded = False

        if not loaded:
            # Legacy credentials stay with their own clients, never seed hub routes from them.
            self._persist(state)
        return state

    def _persist(self, state=None):
        target = state if state is not None else self._data
        atomic_bytes(self.config_file, json.dumps(redact_payload(target), ensure_ascii=False, indent=2).encode("utf-8"))

    @staticmethod
    def _normalize_pool(items, known_pids=None):
        valid_pids = set(known_pids) if known_pids is not None else set(PRESET_MAP)
        out = []
        seen = set()
        if isinstance(items, str):
            raw_list = [x.strip() for x in re.split(r"[\s,;，、\n]+", items) if x.strip()]
        elif isinstance(items, list):
            raw_list = items
        else:
            raw_list = []
        for item in raw_list:
            if isinstance(item, dict):
                pid = str(item.get("provider") or "").strip()
                model = str(item.get("model") or "").strip()
            elif isinstance(item, str):
                text = item.strip()
                if ":" in text and text.split(":", 1)[0] in valid_pids:
                    pid, model = text.split(":", 1)
                else:
                    pid, model = "", text
            else:
                continue
            if pid not in valid_pids:
                continue
            if not valid_model_id(model):
                continue
            sig = (pid, model)
            if sig not in seen:
                seen.add(sig)
                out.append({"provider": pid, "model": model})
            if len(out) >= 8:
                break
        return out

    def _provider_key(self, pid):
        """A shared service URL never establishes credential ownership."""
        if not self._has_provider(pid) or self._data["providers"][pid].get("disconnected"):
            return ""
        client = self._client(pid)
        base = self._data["providers"][pid].get("base_url") or self._provider_meta(pid)["default_base_url"]
        if client.provider_id != pid or not base or client.base_url != base.rstrip("/"):
            raise ProviderConfigError("供应商与目标客户端或服务地址不匹配。")
        try:
            return client.snapshot_key()
        except Problem:
            return ""

    def _is_configured(self, pid):
        return bool(self._provider_key(pid))

    def legacy_primary_disconnected(self):
        url = (getattr(self.primary_client, "base_url", "") or "").strip().rstrip("/")
        with self.lock:
            ds_cfg = self._data["providers"].get("deepseek") or {}
            if ds_cfg.get("disconnected") and (not url or "deepseek.com" in url.lower()):
                return True
            return bool(url and any(cfg.get("disconnected") and cfg.get("base_url", "").rstrip("/") == url
                                    for cfg in self._data["providers"].values()))

    def _ordered_pids(self):
        preset_ids = [p["id"] for p in PROVIDER_PRESETS]
        custom_ids = [pid for pid in self._data["providers"] if pid not in PRESET_MAP]
        return preset_ids + custom_ids

    def snapshot(self):
        with self.lock:
            providers = []
            for pid in self._ordered_pids():
                meta = self._provider_meta(pid)
                cfg = self._data["providers"][pid]
                configured = self._is_configured(pid)
                custom = list(cfg["custom_models"]) if configured else []
                merged_models = list(dict.fromkeys([*custom, *cfg["models"]])) if configured else []
                providers.append({
                    "id": pid,
                    "name": meta["name"],
                    "desc": meta["desc"],
                    "protocol": meta["protocol"],
                    "thinking_style": meta["thinking_style"],
                    "custom": meta["custom"],
                    "key_optional": bool(meta.get("key_optional")),
                    "default_base_url": meta["default_base_url"],
                    "base_url": cfg.get("base_url") or meta["default_base_url"],
                    "models": merged_models,
                    "custom_models": custom,
                    "synced_at": cfg.get("synced_at", ""),
                    "configured": configured,
                })
            return redact_payload({
                "providers": providers,
                "routes": {k: dict(v) for k, v in self._data["routes"].items()},
                "fallback_pool": [dict(x) for x in self._data["fallback_pool"]],
            })

    def all_models(self):
        with self.lock:
            out = []
            for pid in self._ordered_pids():
                cfg = self._data["providers"][pid]
                if cfg.get("disconnected"):
                    continue
                if self._is_configured(pid):
                    for m in [*cfg.get("custom_models", []), *cfg.get("models", [])]:
                        if m not in out:
                            out.append(m)
            if not out and self.primary_client is not None and not self.legacy_primary_disconnected():
                try:
                    if self.primary_client.snapshot_key():
                        out = list(MODELS)
                except Problem:
                    pass
            return out

    def save_provider(self, pid, *, base_url="", key="", clear_key=False, custom_models=None,
                      protocol=None, thinking_style=None, name=None, remember=True):
        if not self._has_provider(pid):
            raise ProviderConfigError("未知供应商。")
        with self.lock:
            cfg = self._data["providers"][pid]
            if clear_key:
                if self._provider_meta(pid).get("key_optional"):
                    raise ProviderConfigError("此服务商无需 API Key。")
                self._client(pid).configure("")
                cfg["disconnected"] = True
                for rname, rcfg in self._data["routes"].items():
                    if isinstance(rcfg, dict) and rcfg.get("provider") == pid:
                        rcfg["provider"] = ""
                        rcfg["model"] = ""
                self._data["fallback_pool"] = [
                    row for row in self._data["fallback_pool"]
                    if not (isinstance(row, dict) and row.get("provider") == pid)
                ]
                self._persist()
                return self.snapshot()
            meta = self._provider_meta(pid)
            clean_url = validate_base_url(base_url or cfg.get("base_url") or meta["default_base_url"])
            if not clean_url.startswith(("http://", "https://")):
                raise ProviderConfigError("接口地址必须以 http:// 或 https:// 开头。")
            client = self._client(pid)
            client.configure_connection(clean_url, key=key.strip() or None, remember=remember)
            if key.strip():
                cfg.pop("disconnected", None)
            cfg["base_url"] = clean_url
            cfg["protocol"] = "openai"
            if thinking_style is not None and str(thinking_style).strip().lower() in {"auto", "none", "low", "high", "deepseek"}:
                cfg["thinking_style"] = str(thinking_style).strip().lower()
            if name and cfg.get("custom"):
                cfg["name"] = str(name).strip()[:60]
            if custom_models is not None:
                cfg["custom_models"] = _clean_model_list(custom_models, 60)
            client.set_protocol("openai", cfg.get("thinking_style") or "auto")
            self._persist()
            return self.snapshot()

    def add_provider(self, *, name, protocol="openai", base_url="", key="", custom_models=None,
                     thinking_style="auto", key_optional=False, remember=True):
        clean_name = str(name or "").strip()[:60]
        if not clean_name:
            raise ProviderConfigError("请填写供应商名称。")
        tstyle = str(thinking_style or "auto").strip().lower()
        if tstyle not in {"auto", "none", "low", "high", "deepseek"}:
            tstyle = "auto"
        clean_url = validate_base_url(base_url)
        if not clean_url.startswith(("http://", "https://")):
            raise ProviderConfigError("接口地址必须以 http:// 或 https:// 开头。")
        with self.lock:
            idx = 1
            while f"custom_{idx}" in self._data["providers"]:
                idx += 1
            pid = f"custom_{idx}"
            self._data["providers"][pid] = {
                "custom": True,
                "name": clean_name,
                "desc": "自定义 OpenAI 兼容供应商（/v1）",
                "protocol": "openai",
                "thinking_style": tstyle,
                "key_optional": bool(key_optional),
                "base_url": clean_url,
                "models": [],
                "custom_models": _clean_model_list(custom_models or [], 60),
                "synced_at": "",
            }
            client = self._client(pid)
            client.set_base_url(clean_url)
            client.set_protocol("openai", tstyle)
            if key and str(key).strip():
                try:
                    client.configure(str(key).strip(), remember)
                except Problem:
                    self._data["providers"].pop(pid, None)
                    self._clients.pop(pid, None)
                    raise
            self._persist()
            return {"id": pid, "hub": self.snapshot()}

    def delete_provider(self, pid):
        with self.lock:
            cfg = self._data["providers"].get(pid)
            if not cfg or not cfg.get("custom"):
                raise ProviderConfigError("仅支持删除自定义添加的供应商。")
            # IDs are reused. Clear the vault before the ID becomes available for a new endpoint.
            self._client(pid).configure("")
            self._data["providers"].pop(pid, None)
            self._clients.pop(pid, None)
            self._vaults.pop(pid, None)
            for role in ROLES:
                if (self._data["routes"].get(role) or {}).get("provider") == pid:
                    self._data["routes"][role]["provider"] = ""
                    self._data["routes"][role]["model"] = ""
            self._data["fallback_pool"] = [
                x for x in self._data.get("fallback_pool", []) if x.get("provider") != pid
            ]
            self._persist()
            return self.snapshot()

    def _fetch_remote_catalog(self, base_url, key="", *, key_optional=False):
        clean_url = validate_base_url(base_url)
        if not clean_url.startswith(("http://", "https://")):
            raise ProviderConfigError("接口地址必须以 http:// 或 https:// 开头。")
        clean_key = sanitize_api_key_input(key).split("\n")[0].strip() if key else ""
        if not clean_key and not key_optional:
            raise ProviderConfigError("请先填写或保存 API Key，再获取模型目录。")
        oai_base = DeepSeek._openai_chat_url(clean_url, "").removesuffix("/chat/completions")
        headers = {"Accept": "application/json", "User-Agent": "OneClickBook/2.0"}
        if clean_key:
            headers["Authorization"] = f"Bearer {clean_key}"
        candidates = [f"{oai_base}/models"]
        if not clean_url.endswith("/chat/completions") and f"{clean_url}/models" not in candidates:
            candidates.append(f"{clean_url}/models")

        opener = (
            build_opener(ProxyHandler({}), NoRedirect())
            if (is_private_or_local_host(clean_url) and self._opener.__class__.__module__.startswith("urllib"))
            else self._opener
        )
        catalog = []
        seen = set()
        last_err = ""
        for url in candidates:
            req = Request(url, headers=headers)
            try:
                with opener.open(req, timeout=15) as resp:
                    payload = json.loads(resp.read().decode("utf-8", "ignore"))
            except HTTPError as exc:
                last_err = f"HTTP {exc.code}"
                exc.close()
                continue
            except (URLError, OSError, TimeoutError, ValueError) as exc:
                last_err = "连接失败或模型目录格式无效"
                continue
            raw_items = []
            if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                raw_items = payload["data"]
            elif isinstance(payload, dict) and isinstance(payload.get("models"), list):
                raw_items = payload["models"]
            elif isinstance(payload, list):
                raw_items = payload
            for item in raw_items:
                if isinstance(item, str):
                    mid = item.strip().removeprefix("models/")
                    name, owned_by = mid, ""
                elif isinstance(item, dict):
                    mid = str(item.get("id") or item.get("name") or item.get("model") or "").strip().removeprefix("models/")
                    name = str(item.get("display_name") or item.get("name") or mid).strip().removeprefix("models/")
                    owned_by = str(item.get("owned_by") or item.get("provider") or "").strip()
                else:
                    continue
                if not valid_model_id(mid) or redact_text(mid, secrets=(clean_key,)) != mid or mid in seen:
                    continue
                seen.add(mid)
                likely_chat = not bool(NON_CHAT_MODEL_RE.search(mid))
                catalog.append({
                    "id": mid,
                    "name": redact_text(name or mid, secrets=(clean_key,)),
                    "owned_by": redact_text(owned_by, secrets=(clean_key,)),
                    "likely_chat": likely_chat,
                })
            if catalog:
                break
        if not catalog:
            raise Problem(f"拉取模型目录失败（{last_err or '返回为空'}），请检查接口地址与 API Key，或手动填写模型 ID。")
        catalog.sort(key=lambda r: (0 if r["likely_chat"] else 1, r["id"].lower()))
        return catalog

    def discover_models(self, pid="", *, base_url="", temp_key=""):
        """Probe remote /v1/models catalog WITHOUT overwriting saved provider models (DSH-style discovery)."""
        meta = {}
        cfg = {}
        saved_key = ""
        with self.lock:
            if pid and self._has_provider(pid):
                cfg = dict(self._data["providers"].get(pid) or {})
                meta = self._provider_meta(pid)
                saved_key = self._provider_key(pid)
                enabled = list(dict.fromkeys(cfg["custom_models"] + cfg["models"])) if saved_key else []
            else:
                enabled = []
        previous_url = cfg.get("base_url") or meta.get("default_base_url") or ""
        effective_url = validate_base_url(base_url or previous_url)
        same_service = (DeepSeek._openai_chat_url(previous_url, "") ==
                        DeepSeek._openai_chat_url(effective_url, ""))
        effective_key = sanitize_api_key_input(temp_key) if str(temp_key or "").strip() else (saved_key if same_service else "")
        key_opt = bool(meta.get("key_optional")) or is_private_or_local_host(effective_url)
        catalog = self._fetch_remote_catalog(effective_url, effective_key, key_optional=key_opt)
        existing_set = set(enabled)
        for row in catalog:
            row["already_added"] = row["id"] in existing_set
        chat_count = sum(1 for r in catalog if r["likely_chat"])
        return {
            "provider": pid,
            "base_url": effective_url,
            "count": len(catalog),
            "chat_count": chat_count,
            "enabled_models": enabled,
            "catalog": catalog,
        }

    def update_provider_models(self, pid, *, add_models=None, remove_model="", replace_models=None):
        """Apply an explicit selection or an incremental edit to the enabled models."""
        if not self._has_provider(pid):
            raise ProviderConfigError("未知供应商。")
        with self.lock:
            cfg = self._data["providers"][pid]
            current = list(dict.fromkeys([*cfg.get("custom_models", []), *cfg.get("models", [])]))
            previous = set(current)
            if replace_models is not None:
                if not isinstance(replace_models, list) or len(replace_models) > 200:
                    raise ProviderConfigError("请提交模型列表，最多可保留 200 个模型。")
                updated = _clean_model_list(replace_models, 200)
                if len(updated) != len(replace_models):
                    raise ProviderConfigError("所选模型 ID 无效或重复，请重新勾选。")
                cfg["models"] = updated
                cfg["custom_models"] = [m for m in cfg.get("custom_models", []) if m in updated]
            else:
                if add_models:
                    to_add = _clean_model_list(add_models, 200)
                    for m in to_add:
                        if m not in current:
                            current.append(m)
                if remove_model:
                    rm = str(remove_model).strip()
                    current = [m for m in current if m != rm]
                    cfg["custom_models"] = [m for m in cfg.get("custom_models", []) if m != rm]
                cfg["models"] = current[:200]
            if replace_models is not None or remove_model:
                removed = previous - set(cfg["models"])
                for route in self._data["routes"].values():
                    if route["provider"] == pid and route["model"] in removed:
                        route.update(provider="", model="")
                self._data["fallback_pool"] = [
                    row for row in self._data["fallback_pool"]
                    if row["provider"] != pid or row["model"] not in removed
                ]
            cfg["synced_at"] = _now_iso()
            self._persist()
            return {"count": len(cfg["models"]), "models": list(cfg["models"]), "hub": self.snapshot()}

    def sync_models(self, pid):
        """Legacy refresh is read-only. Only an explicit selection enables models."""
        if not self._has_provider(pid):
            raise ProviderConfigError("未知供应商。")
        return self.discover_models(pid) | {"hub": self.snapshot()}

    def test_provider(self, pid, model="", *, _observer=None):
        if not self._has_provider(pid):
            raise ProviderConfigError("未知供应商。")
        with self.lock:
            cfg = self._data["providers"][pid]
            chosen = str(model or "").strip() or (cfg.get("custom_models") or cfg.get("models") or [""])[0]
            if chosen:
                target = self._resolve_provider(pid, chosen, False, strict=True)
            elif not self._is_configured(pid):
                raise ProviderConfigError("请先填写并保存 API Key。")
        started = time.monotonic()
        if not chosen:
            # Test the catalog endpoint without sending a prompt to an unselected model.
            discovery = self.discover_models(pid)
            return {"ok": True, "provider": pid, "model": "", "discovery": discovery,
                    "latency_ms": int((time.monotonic() - started) * 1000)}
        _, reason, _ = target.send(system="只回复 OK。", user="测试连通。",
                                   structured=False, max_tokens=128, _observer=_observer)
        ms = int((time.monotonic() - started) * 1000)
        if reason not in {"stop", "length"}:
            raise Problem("模型已响应，但未正常结束。")
        result = {"ok": True, "provider": pid, "model": chosen, "latency_ms": ms}
        if not str(model or "").strip():
            # A working chat endpoint may not expose a catalog. Keep the user's selection.
            try:
                result["chat_count"] = self.discover_models(pid)["chat_count"]
            except Problem as exc:
                result["discovery_error"] = str(exc)
        return result

    def save_routes(self, routes_payload=None, fallback_pool=None):
        with self.lock:
            known_pids = set(self._data["providers"].keys())
            if isinstance(routes_payload, dict):
                for role in ROLES:
                    if role in routes_payload and isinstance(routes_payload[role], dict):
                        rcfg = routes_payload[role]
                        pid = str(rcfg.get("provider") or "").strip()
                        model = str(rcfg.get("model") or "").strip()
                        if pid and pid not in known_pids:
                            raise ProviderConfigError(f"路由「{role}」的供应商无效：{pid}")
                        if model and not valid_model_id(model):
                            raise ProviderConfigError(f"路由「{role}」的模型 ID 无效：{model}")
                        self._data["routes"][role] = {
                            "provider": pid,
                            "model": model,
                            "thinking": bool(rcfg.get("thinking", ROLE_DEFAULTS[role]["thinking"])),
                        }
            if fallback_pool is not None:
                self._data["fallback_pool"] = self._normalize_pool(fallback_pool, known_pids)
            self._persist()
            return self.snapshot()

    def has_any_configured(self):
        with self.lock:
            return any(
                self._is_configured(pid)
                for pid in self._ordered_pids()
                if not self._provider_meta(pid).get("key_optional")
            )

    def _resolve_provider(self, pid, model, thinking, *, strict):
        """Resolve while holding the hub lock so a settings edit cannot split a binding."""
        if not self._has_provider(pid) or not valid_model_id(model):
            if strict:
                raise ProviderConfigError("模型路由不完整，请同时选择有效的供应商和模型。")
            return None
        key = self._provider_key(pid)
        if not key:
            if strict:
                raise ProviderConfigError(f"供应商「{self._provider_meta(pid)['name']}」尚未配置 API Key，请前往模型中心补填。")
            return None
        client = self._client(pid)
        target = client.bind_model(model, thinking, key=key)
        base = self._data["providers"][pid].get("base_url") or self._provider_meta(pid)["default_base_url"]
        if (target.provider_id != pid or target.client is not client or not base
                or target.endpoint != DeepSeek._openai_chat_url(base, "")):
            raise ProviderConfigError("模型路由与供应商客户端或接口地址不匹配。")
        return target

    def resolve_primary(self, model, thinking=False, *, strict=True):
        with self.lock:
            if self.primary_client is not None and not self.legacy_primary_disconnected():
                try:
                    target = self.primary_client.bind_model(model, thinking)
                    if target.provider_id != "primary":
                        raise ProviderConfigError("主供应商身份不匹配。")
                    return target
                except Problem:
                    if strict:
                        raise
            if strict:
                raise ProviderConfigError("主供应商不可用，请在模型中心为当前角色选择供应商和模型。")
            return None

    def route_label(self,role):
        """Configured destination for display, even before its credential is set."""
        with self.lock:
            route=self._data["routes"].get(role) or {}
            pid,model=route.get("provider"),route.get("model")
            return f"{pid}:{model}" if pid and model else ""

    def resolve_role(self, role, *, strict=False):
        with self.lock:
            route = self._data["routes"].get(role) or {}
            pid, model = route.get("provider"), route.get("model")
            if not pid and not model:
                return None
            return self._resolve_provider(pid, model, bool(route.get("thinking")), strict=strict)

    def resolve_model(self, spec, *, strict=True):
        """Explicit selections resolve to one complete destination, never a loose key."""
        raw = str(spec or "").strip()
        with self.lock:
            if not valid_model_id(raw):
                if strict:
                    raise ProviderConfigError("请选择有效的模型。")
                return None
            prefix, sep, name = raw.partition(":")
            if sep and self._has_provider(prefix):
                return self._resolve_provider(prefix, name, False, strict=strict)

            # Some model IDs contain a colon (e.g. local model tags). Require an exact
            # catalog match before treating an unknown prefix as part of a bare ID.
            listed = [pid for pid in self._ordered_pids()
                      if any(raw in self._data["providers"][pid].get(k, ()) for k in ("custom_models", "models"))]
            for pid in listed:
                target = self._resolve_provider(pid, raw, False, strict=False)
                if target is not None:
                    return target
            if listed:
                return self._resolve_provider(listed[0], raw, False, strict=strict)
            if sep:
                if strict:
                    raise ProviderConfigError("所选模型的供应商未知，请重新选择。")
                return None
            family = raw.rsplit("/", 1)[-1].lower()
            for prefix, pid in (("deepseek", "deepseek"), ("gemini", "gemini"), ("claude", "anthropic")):
                if family.startswith(prefix) and self._has_provider(pid):
                    return self._resolve_provider(pid, raw, False, strict=strict)
            return self.resolve_primary(raw, strict=strict)

    def resolve_pool(self):
        """Unavailable pool entries are skipped, never rebound to the primary."""
        with self.lock:
            return [target for row in self._data.get("fallback_pool", ())
                    if (target := self._resolve_provider(row.get("provider"), row.get("model"),
                                                         False, strict=False)) is not None]
