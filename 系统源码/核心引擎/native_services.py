"""Local writing workflows."""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path

from editor_tools import chapter_number_notes, drop_paragraph, duplicate_findings

from creative_direction import (BY_CHANNEL, CHAPTER_TITLE_GUIDANCE, GUIDED_COUNT, HE_ENDING_RULE, OPENING_DIRECTION, STAGES, TAGS, TITLE_DIRECTION,
                                channel_writing, story_setting, style_instructions, tag_brief)
from llm_gateway import ProviderConfigError, request_key, validate_base_url
from desktop_state import WindowsVault, atomic_bytes
from story_state import locked_names
import editorial_profiles as profiles
import plot_integrity as plot
import retention
from proposal import PROPOSAL_FIELDS, SYSTEM, strings, validate_proposal, normalize_creation_plan
from workbench import (BIBLE, MODELS, DeepSeek, Desk, Library, Problem, book_context, check_prose_rules,
                       boxed, chapter, check_master, clip, compact_prose, count, field, integer, line,
                       master_outline, novel, outline_issue, plan_coverage, planned_count, prose_rules, range_steps, required_str,
                       require_chapter_writable, shorten_outlines, text_export, valid_model_id)

DIMENSIONS = ("题材和受众", "核心卖点", "开篇抓力", "主角驱动", "人物关系", "冲突层级",
              "情绪与节奏", "设定机制", "伏笔与结构")
ROLE_FIELDS = {"name": "姓名", "identity": "身份和目标", "personality": "性格与行动原则",
               "voice": "口吻与常用表达", "relations": "关系与知情边界", "growth": "成长变化及禁改设定"}
_NUMERAL = r"[〇零一二三四五六七八九十百千万两0-9]+"
# A compact CJK chapter title has no space after 章. Keep the title short
# and reject sentence punctuation so ordinary prose stays inside its chapter.
_SPACED_TITLE = r"(?:(?:\s+|[:：.、·—\-]\s*)[^\r\n]{0,42})?"
_COMPACT_TITLE = r"[\u3400-\u9fff][^\s，。！？；：、:“”‘’「」『』]{0,27}"
_NUMBERED = rf"第\s*{_NUMERAL}\s*"
_ENGLISH = r"chapter\s+\d+"
_SPECIAL = rf"(?:序章|楔子|尾声|番外(?:\s*{_NUMERAL})?){_SPACED_TITLE}"
_CHAPTER = rf"(?:{_NUMBERED}章(?:{_COMPACT_TITLE}|{_SPACED_TITLE})|{_ENGLISH}{_SPACED_TITLE})"
HEAD = re.compile(rf"^\s*(?:#{{1,6}}\s+)?({_CHAPTER}|{_NUMBERED}[节回]{_SPACED_TITLE}|{_SPECIAL})\s*$", re.I)
HEAD_CHAPTER_ONLY = re.compile(rf"^\s*(?:#{{1,6}}\s+)?({_CHAPTER})\s*$", re.I)
_SPECIAL_HEAD = re.compile(rf"^\s*(?:#{{1,6}}\s+)?({_SPECIAL})\s*$")
HEADING_PREFIX = re.compile(r"^第\s*[〇零一二三四五六七八九十百千万两0-9]+\s*(?:章|节|回)\s*[:：.、·—\-]?\s*")
EXPORTED_BOOK = re.compile(r"\A([^\n]+)\n\n\n(?=第 1 章(?:  |\n))")
MAX_FILE = 20_000_000


def read_text(path):
    f = Path(path)
    if f.suffix.lower() not in {".txt", ".md"} or not f.is_file():
        raise Problem("请选择本机 TXT 或 Markdown 文件。")
    if f.stat().st_size > MAX_FILE:
        raise Problem("文件超过 20 MB，请先分卷。")
    return decode_manuscript_bytes(f.read_bytes())


def decode_manuscript_bytes(data):
    if len(data) > MAX_FILE:
        raise Problem("文件超过 20 MB，请先分卷。")
    encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except UnicodeError:
            pass
    raise Problem("无法识别文件编码。请另存为 UTF-8 后重试。")


def _is_valid_heading_line(row, pattern):
    stripped = row.strip()
    if not stripped or stripped[0] in "“\"'「『（(":
        return None
    if stripped.endswith(("。", ".”", "。」", "！』", "？”")):
        return None
    m = pattern.fullmatch(row)
    if not m:
        return None
    heading = m.group(1).strip()
    suffix = HEADING_PREFIX.sub("", heading).strip()
    if suffix.count("，") > 1 or "。" in suffix or "；" in suffix:
        return None
    return heading


_FALLBACK_HEAD = re.compile(r"^\s*((?:\d{3}(?:\s+.{1,42})?|\d{1,3}[.、]\s*.{1,42}|【[一二三四五六七八九十百]+】.{0,42}))\s*$")
_EXTRA = re.compile(r"^(?:番外|完本感言|完结感言|新书(?:推荐|预告))")
_NUMBERED_EXTRA = re.compile(rf"^(?:番外(?=$|篇|{_NUMERAL}|[\s:：·—（(\-])|完本感言|完结感言|新书(?:推荐|预告))")
_META_LABELS = r"书名|作品名|作者|简介|文案|内容简介|题材|分类|标签|频道|主角|作品类型|作品状态|连载状态"
_META = re.compile(rf"^(?:【({_META_LABELS})】\s*[:：]?|({_META_LABELS})\s*[:：])\s*(.*)$")
_NOTE = re.compile(r"(?im)^[ \t]*(?:【作者(?:有话说|的话)】|作者有话说(?:[ \t]|[:：]|$)|作者的话[:：]|PS\s*[:：]|求(?:催更|打赏|五星好评)[！!。 \t]*$)")


def strip_author_notes(body):
    lines = body.strip().splitlines()
    # A prefatory one-line notice must never discard the body beneath it.
    start = 0
    while start < len(lines) and (not lines[start].strip() or _NOTE.match(lines[start])):
        start += 1
    return _NOTE.split("\n".join(lines[start:]), maxsplit=1)[0].strip()


def extract_manuscript_preamble(text):
    lines = text.lstrip("\ufeff").splitlines()
    header_end = next((i for i, row in enumerate(lines) if row.strip() == "【正文】"
                       or _is_valid_heading_line(row, HEAD) or _is_valid_heading_line(row, _FALLBACK_HEAD)), None)
    if header_end is None:
        # A one-piece article often has no chapter heading. Peel only explicit
        # metadata; its first narrative line must stay in the 300-character lead.
        header_end = 0
        pending_value = False
        for row in lines:
            trimmed = row.strip()
            label = _META.match(trimmed)
            if label:
                pending_value = not label[3].strip()
            elif trimmed and not re.fullmatch(r"《[^》]{1,80}》", trimmed):
                if not pending_value:
                    break
                pending_value = False
            header_end += 1
    header = "\n".join(lines[:header_end]).strip()
    meta = {}
    if len(header) > 3500:
        return meta, text
    key = ""
    for row in header.splitlines():
        row = row.strip()
        match = _META.match(row)
        if match:
            key = match[1] or match[2]
            value = match[3]
            meta[key] = value
        elif re.fullmatch(r"《[^》]{1,80}》", row):
            meta["书名"] = row[1:-1]
        elif row and key and (not meta[key] or key in ("简介", "内容简介", "文案")):
            meta[key] = (meta[key] + "\n" + row).strip()
    has_boundary = header_end < len(lines) and lines[header_end].strip() == "【正文】"
    if meta or header in ("目录", "正文", "作品正文") or has_boundary and not header:
        if has_boundary:
            header_end += 1
        return meta, "\n".join(lines[header_end:])
    return meta, text


def split_manuscript(text):
    norm_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # Adaptive style lock: if the manuscript has >=2 standard "第X章" headings, ignore "回/节" in body prose.
    chapter_hits = sum(1 for r in norm_lines if _is_valid_heading_line(r, HEAD_CHAPTER_ONLY))
    active_pat = HEAD_CHAPTER_ONLY if chapter_hits >= 2 else HEAD
    if not chapter_hits and not any(
            _is_valid_heading_line(row, HEAD) and not _is_valid_heading_line(row, _SPECIAL_HEAD)
            for row in norm_lines):
        active_pat = _FALLBACK_HEAD
    chunks, lines, title = [], [], "正文"
    for row in norm_lines:
        heading = _is_valid_heading_line(row, active_pat) or _is_valid_heading_line(row, _SPECIAL_HEAD)
        if not heading and len(row.strip()) <= 45 and _EXTRA.match(row.strip()) and not re.search(r"[。，！？]", row):
            heading = row.strip()
        if heading:
            if "\n".join(lines).strip():
                chunks.append((title, "\n".join(lines).strip()))
            title, lines = heading, []
        else:
            lines.append(row)
    if "\n".join(lines).strip():
        chunks.append((title, "\n".join(lines).strip()))
    return chunks


SAMPLE_MODES = {"开篇三章":"opening", "前十章":"first", "开篇＋中段＋结尾":"spread", "指定章范围":"range"}
CHECKLIST_DEFAULT = ("确定主线与结局","补齐分卷与章纲","写完全部正文","核对人物和伏笔","导出交付稿")


def project_checklist(project):
    return project.get("checklist", [{"title":title,"done":False} for title in CHECKLIST_DEFAULT])


def reference_excerpt(text, mode="first", start=1, end=None):
    chunks = split_manuscript(text)
    if not chunks:
        raise Problem("没有可读取的参考正文。")
    total = len(chunks)
    if mode == "spread":
        mid = total // 2
        indices = sorted(set(range(min(3,total))) | {max(0,mid-1),mid,max(0,total-2),total-1})
    elif mode == "range":
        a = integer(start,"参考起始段",1,total)-1
        b = integer(end,"参考结束段",a+1,total)-1
        n = min(10,b-a+1)
        indices = [a if n==1 else a+(b-a)*i//(n-1) for i in range(n)]
    elif mode in {"opening","first"}:
        indices = list(range(min(3 if mode=="opening" else 10,total)))
    else:
        raise Problem("未知正文取样范围。")
    per = min(12000,18000//len(indices))
    parts = [{"段次":i+1,"章":chunks[i][0],"摘录":clip(chunks[i][1],per)} for i in indices]
    return f"已附正文：共 {total} 段，取样第 " + "、".join(str(i+1) for i in indices) + " 段", parts


def format_text(text):
    """Normalize layout only; do not replace words, quotes, or sentence punctuation."""
    return compact_prose(text)


def public_source(item, source, weight=50):
    summary = (item.get("summary") or "")[:1800]
    return {"title": item["title"], "source": source, "tags": item["tags"], "excerpt": [],
            "summary":summary, "scope": "有简介，未附正文" if summary else "仅榜单公开资料，未附正文",
            "url": item["url"], "weight": weight}


def document_source(title, raw, weight=50, mode="first", start=1, end=None):
    scope, parts = reference_excerpt(raw,mode,start,end)
    return {"title": title, "source": "用户提供", "tags": [], "excerpt": parts,
            "scope": scope, "url": "", "weight": weight}


_KEEP_BACKUP = object()


def _validated_preferences(prefs):
    """Ignore obsolete R2 task limits without changing the user’s original file on load."""
    if not isinstance(prefs, dict) or "model" not in prefs:
        raise Problem("模型设置格式无效。")
    model = prefs.get("model", MODELS[0])
    if not valid_model_id(model):
        raise Problem("未知模型。")
    full = prefs.get("full_submission", False)
    if type(full) is not bool or type(prefs.get("thinking", False)) is not bool:
        raise Problem("全书审读和思考选项须为布尔值。")
    mode = prefs.get("thinking_mode", "smart" if prefs.get("thinking") else "off")
    if mode not in ("smart", "off", "on"):
        raise Problem("模型思考模式无效。")
    base_url = prefs.get("base_url", "")
    if not isinstance(base_url, str):
        raise Problem("模型接口地址无效。")
    return {"model": model, "thinking": mode != "off", "thinking_mode": mode,
            "full_submission": full, "base_url": validate_base_url(base_url)}


class NativeServices:
    def __init__(self, home, provider=None, retry_delays=None, *, plot_checks=True,
                 library=None, durable_steps=False, parallel_books=False, submission_checks=False, diagnostics=None,
                 serial_length=False):
        self.home = Path(home).resolve()
        self.vault = WindowsVault(self.home / "data" / "settings" / "deepseek.dpapi", "deepseek-key-v1")
        from api_usage import UsageProvider
        if provider is None:
            from model_routing import RoutedProvider
            primary=DeepSeek(vault=self.vault)
            provider=RoutedProvider(primary,self.home/"data"/"settings",diagnostics) if durable_steps else primary
        self.provider = UsageProvider(provider,
                                      self.home/"data"/"settings"/"api-usage.jsonl",Problem,diagnostics)
        self.library = library if library is not None else Library(self.home / "data" / "projects")
        extra = {} if retry_delays is None else {"retry_delays": retry_delays}
        if durable_steps:
            extra["durable_steps"] = True
        self.desk = Desk(self.library, self.provider, track_usage=False,
                         strict_length=True, plot_checks=plot_checks, parallel_books=parallel_books,
                         submission_checks=submission_checks, diagnostics=diagnostics, serial_length=serial_length, **extra)
        self._prefs_file = self.home / "data" / "settings" / "desktop.json"
        defaults = _validated_preferences({"model": MODELS[0]})
        self.settings_warning = ""
        try:
            prefs = _validated_preferences(json.loads(self._prefs_file.read_text(encoding="utf8")))
            if prefs["base_url"] and hasattr(self.provider, "set_base_url"):
                self.provider.set_base_url(prefs["base_url"])
        except FileNotFoundError:
            prefs = defaults  # First launch.
        except (OSError, ValueError, RecursionError, Problem) as exc:
            prefs = defaults
            self.settings_warning = ("模型设置文件损坏或无法读取，已暂停 API 请求。"
                                     "请在模型中心恢复默认模型设置。")
            logging.getLogger(__name__).warning("desktop.json (%s) %s", type(exc).__name__, self.settings_warning)
            if diagnostics is not None:
                diagnostics.record("operation_failed", operation="读取模型设置", code="storage",
                                   detail=self.settings_warning)
        self._apply_preferences(prefs, self.settings_warning)
        self.ai_lock = threading.Lock()
        from ideation import DraftStore
        self.ideation_store=DraftStore(self.home/"data"/"ideation")

    def _apply_preferences(self, prefs, warning=""):
        with self.provider.lock:
            self.model = prefs["model"]
            self.thinking_mode, self.thinking = prefs["thinking_mode"], prefs["thinking"]
            self.desk.full_submission_checks = prefs["full_submission"]
            self.settings_warning = warning
            self.provider.settings_invalid = bool(warning)

    def new_ideation(self,brief=None):
        return self.ideation_store.create(brief)

    def _resolve_model(self, model=None):
        target = self.model if not model else str(model).strip()
        if not valid_model_id(target):
            raise ProviderConfigError("未知模型。")
        return target

    def ideation_send(self,sid,message,request_id=None,*,retry=False,model=None):
        from ideation import Conversation
        chosen = self._resolve_model(model)
        if not self.ai_lock.acquire(blocking=False):
            raise Problem("当前已有AI请求在处理，请完成后再发送。")
        try:
            explicit_override = bool(model and str(model).strip())
            chat=Conversation(self.ideation_store,self.provider,model=chosen,thinking=self.thinking,
                              explicit_model=explicit_override)
            return chat.retry(sid) if retry else chat.send(sid,message,request_id)
        finally:
            self.ai_lock.release()

    def ideation_proposal(self,sid,*,force=False,model=None):
        from ideation import can_propose,text,digest_slots,author_constraints,SLOTS
        from workbench import project_lock
        d=self.ideation_store.read(sid)
        if not can_propose(d):
            raise Problem("先发一句故事想法，再生成立项书。")
        if (d.get("pending") or {}).get("status") in {"sending","failed"}:
            raise Problem("本轮尚未整理成功，请重试或发新消息继续讨论后，再生成立项书。")
        fingerprint=digest_slots(d)
        cached=d.get("proposal") or {}
        if not force and cached.get("source_hash")==fingerprint:
            return cached["plan"]
        authors=[m for m in d["messages"] if m["role"]=="user"]
        details={"基本信息":d["brief"],"作者确认的三格":{v["label"]:text(d,k) for k,v in SLOTS.items()},
                 "当前框架草案（请补齐空白，作者原话优先）":d.get("framework") or {},
                 "作者原话摘录":[m["text"] if i>=len(authors)-10 else m["text"][:220] for i,m in enumerate(authors)],
                 "作者明确偏好原句":author_constraints(d)}
        goal=integer(d["brief"].get("goal",300000),"目标字数",1000,2_000_000)
        plan=self.proposal("chat",details,goal,model=model)
        with self.ideation_store.lock,project_lock(self.ideation_store.path(sid)):
            latest=self.ideation_store.read(sid)
            if digest_slots(latest)!=fingerprint:
                raise Problem("对话构思已更新，本次立项书未覆盖新内容，请重新生成。")
            latest["proposal"]={"source_hash":fingerprint,"plan":plan}
            self.ideation_store.write(latest)
        return plan

    def adopt_ideation(self,sid,title,genre,*,writing_style=""):
        from ideation import digest_slots
        from workbench import project_lock
        with self.ideation_store.lock,project_lock(self.ideation_store.path(sid)):
            d=self.ideation_store.read(sid)
            if d.get("project_id"):
                return self.library.read(d["project_id"])
            saved=d.get("proposal") or {}
            if not saved or saved.get("source_hash")!=digest_slots(d):
                raise Problem("请先根据当前对话生成立项书。")
            pid=d.get("creating_project_id")
            if not pid:
                import uuid
                pid=uuid.uuid4().hex
                d["creating_project_id"]=pid
                self.ideation_store.write(d)
            exists = getattr(self.library, "exists", None)
            project_exists = exists(pid) if exists else self.library.file(pid).exists()
            if project_exists:
                p=self.library.read(pid)
                if p.get("ideation_source",{}).get("id")!=sid:
                    raise Problem("构思草稿与作品编号冲突，未覆盖任何作品。")
            else:
                plan=normalize_creation_plan(saved["plan"],d.get("brief"))
                title,genre=line(title,"作品名",80),line(genre,"题材",80)
                if not title or not genre:
                    raise Problem("作品名和题材不能为空。")
                try:
                    inferred_ch = profiles.validate_book_spec(
                        title, genre, plan["goal"], plan["chapter_size"],
                        channel=d.get("brief",{}).get("channel",""),
                        tags=plan.get("tags"), seed=plan.get("synopsis",""),
                    )
                except ValueError as exc:
                    raise Problem(str(exc)) from None
                p=novel(title,genre,plan["goal"],plan["chapter_size"],plan["synopsis"],ending_policy="he",flexible=True)
                p["channel"]=inferred_ch
                if writing_style:
                    p["writing_style"]=writing_style
                p["id"]=pid
                p["bible"]=plan["bible"].copy()
                p["chapters"]=[chapter(i,c["title"],c["outline"]) for i,c in enumerate(plan["opening"],1)]
                p["launch"]={k:plan[k] for k in ("tags","pitch","position","risk","hook")}
                if "master_outline" in plan:
                    p["master_outline"]=plan["master_outline"]
                if "prose_rules" in plan:
                    p["prose_rules"]=plan["prose_rules"]
                p["ideation_source"]={"id":sid,"rounds":d["rounds"]}
                p=self.library.save(p)
            d["project_id"]=p["id"]
            self.ideation_store.write(d)
            return p

    def books(self):
        return self.library.summaries()

    def load(self, pid):
        return self.library.read(pid)

    def model_settings(self):
        return self.provider.settings()

    def configure(self, key, remember, model, thinking, clear=False, full_submission=None,
                  base_url=None, thinking_mode=None, backup=_KEEP_BACKUP, repair_settings=False):
        if not self.ai_lock.acquire(blocking=False):
            raise Problem("当前有聊天或创作请求在处理，完成后再更改模型设置。")
        try:
            if self.settings_warning and not repair_settings:
                raise Problem(self.settings_warning)
            if thinking_mode is None:
                thinking_mode = "on" if thinking else "off"
            prefs = _validated_preferences({
                "model": model, "thinking": thinking, "thinking_mode": thinking_mode,
                "full_submission": self.desk.full_submission_checks if full_submission is None else full_submission,
                "base_url": getattr(self.provider, "base_url", "") if base_url is None else base_url,
            })
            if base_url is not None and hasattr(self.provider, "configure_connection"):
                self.provider.configure_connection(prefs["base_url"], key="" if clear else key or None, remember=remember)
            else:
                if key or clear:
                    self.provider.configure("" if clear else key, remember)
                if base_url is not None and hasattr(self.provider, "set_base_url"):
                    self.provider.set_base_url(prefs["base_url"])
            # A rejected backup route must not lift the settings block.
            if backup is not _KEEP_BACKUP:
                self.provider.configure_backup(backup, remember)
            atomic_bytes(self._prefs_file, boxed(prefs).encode("utf8"))
            self._apply_preferences(prefs)
        finally:
            self.ai_lock.release()

    def test_provider(self, pid, model=""):
        """Test exactly the selected provider, metering every physical connection attempt."""
        self.provider.context(action="connection")
        try:
            return self.provider.hub.test_provider(pid, model=model, _observer=self.provider)
        finally:
            self.provider.context()

    def test_connection(self):
        self.provider.context(action="connection")
        _, reason, _ = self.provider.complete(key=request_key(self.provider), model=self.model,
             system="只回复 OK。", user="来确认连通。", structured=False, max_tokens=10)
        if reason not in {"stop", "length"}:
            raise Problem("模型已响应，但测试未完成。")

    def ask(self, task, data, schema, limit=6500,*,operation="向导或创作工具",model=None,op_id=None):
        from llm_gateway import GEMINI_FORCE_THINKING_PREFIXES, GEMINI_NO_THINKING_PREFIXES, bind_op, is_op_cancelled
        chosen = self._resolve_model(model)
        # ISS-056 & ISS-067: thinking is deterministically controlled by llm_gateway._payload();
        # clamp truncation retry_max cleanly per model family (avoid DeepSeek/custom HTTP 400).
        bare_low = str(chosen or "").split(":", 1)[-1].rsplit("/", 1)[-1].lower()
        if bare_low.startswith("deepseek"):
            model_cap, retry_floor = 8192, 8192
        elif bare_low.startswith(GEMINI_FORCE_THINKING_PREFIXES):
            model_cap, retry_floor = 65536, 32768
        elif bare_low.startswith(GEMINI_NO_THINKING_PREFIXES):
            model_cap, retry_floor = 32768, 16384
        else:
            model_cap, retry_floor = 16384, 8192
        if not self.ai_lock.acquire(blocking=False):
            raise Problem("已有 AI 任务在进行。")
        try:
            with bind_op(op_id):
                self.provider.context(action=operation)
                sys_prompt = SYSTEM.replace("只能引用给定的 S 编号", "只有给定的资料能当成证据，注明推断")
                user_prompt = task + "\n按这个 json 形状返回：" + boxed(schema) + "\n资料：" + boxed(data)
                first_max = min(model_cap, max(64, int(limit or 6500)))
                retry_max = min(model_cap, max(first_max * 2, retry_floor))
                attempts = [first_max]
                if retry_max > first_max and not getattr(self.provider, "handles_output_retry", False):
                    attempts.append(retry_max)
                raw, reason, last_max = "", "", first_max
                for idx, try_max in enumerate(attempts):
                    if is_op_cancelled(op_id):
                        raise Problem("操作已取消。")
                    last_max = try_max
                    explicit_kw = (
                        {"explicit_model": True}
                        if (bool(model and str(model).strip()) and getattr(self.provider, "supports_explicit_model", False))
                        else {}
                    )
                    raw, reason, _ = self.provider.complete(
                        key=request_key(self.provider), model=chosen,
                        system=sys_prompt, thinking=False, max_tokens=try_max, user=user_prompt,
                        **explicit_kw,
                    )
                    if raw and reason == "stop":
                        break
                    if reason == "length" and idx == 0:
                        continue
                    break
                if is_op_cancelled(op_id):
                    raise Problem("操作已取消。")
                if not raw or reason != "stop":
                    if reason == "length":
                        raise Problem(f"模型输出达到上限被截断（max_tokens={last_max}），未写入作品。请重试。")
                    raise Problem("模型输出未完成，未写入作品。请重试或缩减材料。")
                try:
                    val = json.loads(raw)
                except ValueError:
                    raise Problem("模型返回的内容无法解析，请重试。") from None
                if not isinstance(val, dict):
                    raise Problem("模型返回的内容格式不正确。")
                return retention.model_response(val, schema)
        finally:
            self.ai_lock.release()

    def spark(self, audience, idea, trend=""):
        dims = {"world": ["原创世界规则"], "hero": ["角色身份、欲求和所得"], "power": ["冲突发动机或金手指"]}
        result = self.ask("为三个维度各出三个互不相同的选择，共九张卡。可以跨维度组合。"
                          "给出能推动行动的约束，不要使用参考作品专名。题材未指定时自由创作。",
                          {"频道": audience, "灵感":idea, "可选真实榜单样本":trend}, dims)
        return {k: strings(result, k, 3, 3, 350) for k in dims}

    def guided_options(self, stage, brief, picked, notes="", *, model=None):
        order=list(STAGES)
        if stage not in order or any(not picked.get(k,"").strip() for k in order[:order.index(stage)]):
            raise Problem("请先确认上一步的设定。")
        try:
            setting=story_setting(brief.get("genre",""),brief.get("subgenre",""),brief.get("tags") or [])
        except ValueError as exc:
            raise Problem(str(exc)) from None
        guidance = {
            "world":("回答故事发生在哪儿、涉及哪些人，以及两方为何长期争同一样东西。"
                      "交代具体时代、地点、关系和利益；把第一章可用的场地写出来。"
                      "只有题材、标签或灵感需要时才写超常机制。交代它的实际作用；现实题材可用制度、利益或关系约束。"
                      "给出后续冲突如何升级的方向，让它支撑目标篇幅。"),
            "hero":("回答第一章当场出什么事。交代主角现在的身份，对手眼下要夺走什么，"
                     "主角必须在什么时候前做出哪项决定。写清楚失败的具体损失和这次变故为什么值得追读。"
                     "悬疑用异常或可查的证据，关系线用立刻改变两人处境的行动，事业或升级线用可见的机会和阻力。"),
            "power":("回答主角第一次怎么扳回来。给一件读者能验证的证据、本领、资源或信息，"
                      "写主角亲自采取的行动和当场能拿回什么。"
                      "题材明确要求系统或重生时，写出机制的能力与用法；现实题材保留现实办法。"
                      "交代这个办法解决不了的更大问题，以及它如何引出下一阶段。"),
        }
        prior={STAGES[k]:picked[k] for k in order[:order.index(stage)]}
        tags="、".join(brief.get("tags") or []) or "（未选）"
        anchor=(f"本书已定：频道 {brief.get('channel','未定')}；主类型 {brief.get('genre','未定')}；"
                f"细分 {brief.get('subgenre','未定')}；标签 {tags}；作者灵感 {brief.get('idea','（空）').strip() or '（空）'}。")
        extra=("\n作者本步补充要求："+notes.strip()) if notes.strip() else ""
        reference_rule=("在每条候选末尾单列「承接：词一、词二」，逐项从当前提供的每一个前序设定中"
                        "分别原样摘取一个 1 至 12 字的词，按前序顺序列出，候选正文中要体现这些内容。")
        base_task=(f"为「{STAGES[stage]}」一次生成 {GUIDED_COUNT} 个差异明确的原创候选。"
                   + "\n" + anchor
                   + "\n" + guidance[stage]
                   + "\n" + style_instructions(brief.get("writing_style"))
                    + "\n遵守资料中的「时空与场景」。主时空固定时，所有候选统一采用；场景偏好按当时的制度和称谓改写。"
                      "其余标签用于表现主线看点，可以分阶段使用。作者另外设定副时空时，交代切换规则。"
                   + ("\n本步是后续步骤的地基，必须被下一步直接使用。" if stage=="world" else
                      "\n把资料中每一项「已确定设定」视为作者锁定的条件，使用全文。"
                      "每项候选必须同时延续所有已经确认的步骤，故事规则、人物目标和行动结果不能被后一步覆盖。"
                      + reference_rule)
                   + "\n每项 150–300 字，写具体的人、物、数字和动作，不要空泛概括；必须正好 "
                   + str(GUIDED_COUNT) + " 条，编号 1 到 "
                   + str(GUIDED_COUNT) + "，每条独立成段、不得合并、不得重复。"
                     "九个方案至少覆盖三种不同冲突方向，避免重复设定、只换名词或同一思路换皮。" + extra)
        def continuity_ok(items):
            if not prior:
                return True
            for item in items:
                evidence=re.findall(r"承接[：:][ \t]*([^\r\n]+)", item)
                fragments=[part.strip(" \t。『』「」“”") for row in evidence
                           for part in re.split(r"[、，,；;|｜/]", row)]
                if not all(any(1<=len(part)<=12 and part in text for part in fragments) for text in prior.values()):
                    return False
            return True

        instructions=base_task
        for attempt in range(2):
            result=self.ask(instructions,{"基本信息":brief,"时空与场景":setting,
                                         "读者期待":channel_writing(brief.get("channel"),brief.get("genre","")),
                                         "已确定设定":prior,"作者补充要求":notes},
                            {"options":[f"正好{GUIDED_COUNT}条，每项一段"]},limit=9000,model=model)
            try:
                items=strings(result,"options",GUIDED_COUNT,GUIDED_COUNT,1200)
                if not continuity_ok(items):
                    raise Problem("部分候选未明确承接每项已选设定")
            except Problem as exc:
                if attempt==1:
                    raise
                instructions=base_task+f"\n上一版不合格（{exc}）。请重发正好 {GUIDED_COUNT} 条。"
            else:
                return items

    def suggest_direction(self, brief):
        channel=brief.get("channel","AI 推荐")
        val=self.ask("给作者推荐一个长篇连载小说创作方向。主类型必须从可选类型中选一项；"
                     "再给一个具体细分题材和 3–5 个简短标签。没有灵感时从有冲突的设定切入。",
                     {"作者信息":brief,"可选类型":BY_CHANNEL.get(channel,BY_CHANNEL["AI 推荐"])},
                     {"genre":"主类型","subgenre":"细分类型","tags":["标签"]},limit=1200)
        return {"genre":required_str(val,"genre",45),"subgenre":required_str(val,"subgenre",45),
                "tags":strings(val,"tags",3,5,18)}

    def study(self, sources):
        if not 1 <= len(sources) <= 3:
            raise Problem("请添加 1–3 份参考素材。")
        shape = {"analysis": [{"title": "参考名称", "coverage": "实际材料范围",
                   "points": {d: "观察与可复用的抽象写法" for d in DIMENSIONS}}],
                 "recipe": "各来源可以组合的抽象结构与应避开的相似处"}
        val = self.ask("按每份参考分别做九维拆解。标题和简介只用来判断卖点与读者期待；"
                       "正文样本才用于分析场景、对白、叙事节奏、伏笔和卷尾，不外推未取样章节。"
                       "实际没有材料的维度明确标注未知。一个来源的写法不能说成全市场趋势。"
                       "融合建议只抽象方法，拒绝保留情节顺序、专名、台词或复制段落。", sources, shape)
        seq = val.get("analysis")
        if not isinstance(seq, list) or len(seq) != len(sources):
            raise Problem("模型返回的拆解未覆盖全部参考作品。")
        reports = []
        for i, part in enumerate(seq):
            pts = part.get("points") if isinstance(part, dict) else None
            has_text = bool(sources[i].get("excerpt"))
            reports.append({"title": sources[i]["title"], "scope": sources[i]["scope"],
                            "points": {k: required_str(pts, k, 1000) if has_text or k in DIMENSIONS[:2]
                                       else "没有正文样本，无法判断。" for k in DIMENSIONS}})
        return {"analysis": reports, "recipe": required_str(val, "recipe", 3000)}

    def proposal(self, mode, details, goal, *, model=None):
        task = ("给出原创网文立项书，包括 9 个不同的备选名、3–6 个标签、含结局的完整梗概、"
                "读者简介、六栏全书设定和黄金三章章纲。每个章纲给目标、选择和结果。"
                "遵循提供的总字数，较长的作品分阶段给主线。不要生成正文。"
                + TITLE_DIRECTION+"默认书名从九个候选中选与前三章兑现最贴合的一项。"+OPENING_DIRECTION)
        if goal >= 600000 or (isinstance(details, dict) and details.get("platform_mode") == "qimao_serial"):
            task += (
                "【长篇连载与 2 万字开篇试水模式】本书按 80W–100W 字长篇连载架构设计："
                "黄金三章与前 2 万字（前 8–10 章）必须正面引爆开局危机并完成首轮爽点反杀，适合直投编辑内投试水；"
                "全书梗概按「破局立威→地图/势力扩张→中高层博弈→终局决战」四阶段层层递进，严禁过早透支终极底牌。"
            )
        if mode == "spark":
            task += ("根据频道、题材、时空和已选设定生成。保留故事背景、开篇变故和第一次反击。"
                     "长篇梗概要分别交代开篇兑现、中段升级、最终选择与结局，写清各阶段怎样因果相接。")
        task += "频道写法按题材调整。男频优先写出行动与阶段收益，女频优先写出主角选择与情绪因果。"
        if mode == "smart":
            task += "整理作者已有想法，保留明确指定的设定，只补齐没有提供的部分。"
        schema=PROPOSAL_FIELDS
        task += "根据目标篇幅完整规划总纲、各卷目标与阻力、破局兑现、伏笔埋收及卷末承接；前三章逐章写清场景、行动、结果和下一章追问。"
        if mode == "chat":
            task += ("沿用当前框架草案，补齐缺项。严格保留作者确认的三格及原话约束，最新明确修正优先。"
                     "明确给过的章均字数填入chapter_size。填写完整master_outline，"
                     "逐项保留卷名、起止章、卷内目标和卷末结果；未指定处根据因果转折补齐。")
        if mode in {"chat","spark"}:
            task += "把作者明确要求的全书正文限制原意写入prose_rules，禁用词只抄作者明确列出的词。"
            schema=PROPOSAL_FIELDS | {
                "prose_rules":{"guidance":"作者明确要求的全书正文限制，可为空","blocked":[]} }
        if mode in {"classic", "fusion"}:
            task += "仅根据拆解出的抽象机制启发全新故事，结合权重，独立创作人物、时空、冲突和结局。"
        from shelf_originality import PLANNING_GUIDANCE, ShelfCheck

        material = {"立项方式":mode, "目标字数":goal, "创作资料":details}
        references = ShelfCheck(self.library).names_context()
        if references:
            task += "\n" + PLANNING_GUIDANCE
            material.update(references)
        brief = details.get("基本信息",{}) if mode=="chat" else details if mode=="spark" else {}
        plan=validate_proposal(self.ask(task+"\n"+HE_ENDING_RULE, material,
                                       schema, limit=16000,
                                       operation="对话立项书" if mode=="chat" else "向导或创作工具",
                                       model=model), goal, brief=brief)
        self._shorten_opening_outlines(plan["opening"], model=model)
        if mode=="spark":
            main,sub=details.get("genre",""),details.get("subgenre","")
            if main:
                plan["genre"]=f"{main} · {sub}" if sub and len(main)+len(sub)+3<=80 else main
            era=(details.get("时空与场景") or {}).get("主时空")
            generated=[tag for tag in plan["tags"] if era not in TAGS["主时空"] or tag not in TAGS["主时空"] or tag==era]
            plan["tags"]=list(dict.fromkeys(details.get("tags",[])+generated))
        return plan

    def title_options(self, plan, direction, attempt=""):
        import editorial_profiles as profiles

        result=self.ask("只重新生成 9 个彼此不同、与原候选不同的书名，每条严格 ≤15 字（含标点）。" + TITLE_DIRECTION,
                        {"创作方向":direction,"偏好":attempt,"题材":plan["genre"],"标签":plan["tags"],
                         "梗概":plan["synopsis"],"钩子":plan["hook"],"前三章实际计划":plan["opening"],
                         "旧候选":plan["titles"]},
                        {"titles":["严格≤15字的番茄爆款新书名"]},limit=1700)
        titles=[profiles.clean_fanqie_title(t) for t in strings(result,"titles",9,9,80)]
        valid=[t for t in titles if not profiles.title_issues(t)]
        if len(valid) < 5:
            raise Problem("新生成的书名超过番茄 15 字硬上限或含违禁符号，请重试。")
        def title_key(text):
            return "".join(c for c in text.casefold() if c.isalnum())
        previous={title_key(t) for t in plan["titles"]+[plan["title"]]}
        keys=set(map(title_key,valid))
        if len(keys)!=len(valid) or keys & previous or "" in keys:
            raise Problem("新书名有重复。请补一句想强调的冲突，再试一次。")
        return valid

    def _shorten_opening_outlines(self, opening, *, model=None):
        rows=[{"number":n, **row} for n,row in enumerate(opening,1)]

        def request(task, data, shape, limit):
            return self.ask(task, data, shape, limit=limit, operation="精简开篇章纲", model=model)

        def warn(**details):
            if self.desk.diagnostics is not None:
                self.desk.diagnostics.record("outline_length_warning", operation="精简开篇章纲", **details)

        shorten_outlines(rows, request, warn)
        for original, revised in zip(opening, rows):
            original["outline"]=revised["outline"]

    def opening_options(self,plan,title,genre,notes=""):
        value=self.ask("只重新策划黄金三章，不改既定因果、人物关系和结局。用新的强场景开局与承接。"+OPENING_DIRECTION,
                       {"书名":title,"题材":genre,"简介":plan["pitch"],"梗概":plan["synopsis"],"设定":plan["bible"],
                        "全书规划":plan.get("master",{}),"后续衔接":plan.get("following",[]),
                        "作者正文限制":plan.get("writing_limits",{}),
                        "开篇承诺":plan.get("hook",""),"旧章纲":plan["opening"],"本轮要求":notes},
                       {"opening":[{"title":"章名","outline":"章纲"}]},limit=5400)
        rows=value.get("opening")
        if not isinstance(rows,list) or len(rows)!=3:
            raise Problem("模型没有给出三章完整章纲，原章纲已保留。")
        opening=[{"title":required_str(v,"title",120),"outline":required_str(v,"outline",5000)} for v in rows]
        self._shorten_opening_outlines(opening)
        return opening

    @staticmethod
    def project_pitch(p):
        launch=p.get("launch",{})
        return {"pitch":launch.get("pitch",""),"synopsis":p["seed"],"bible":p["bible"],
                "hook":launch.get("hook",""),"title":p["title"],"titles":[],"genre":p["genre"] or "随设定",
                "tags":launch.get("tags",[]),"master":master_outline(p),
                "following":[{"标题":c["title"],"章纲":clip(c["outline"],1250),"开头":c["body"][:850]}
                             for c in p["chapters"][3:5]],
                "writing_limits":{"全书":prose_rules(p),"前三章":[prose_rules(c) for c in p["chapters"][:3]]},
                "opening":[{"title":c["title"],"outline":c["outline"] or c["body"][:900]} for c in p["chapters"][:3]]}

    def project_opening(self,p,notes=""):
        plan=self.project_pitch(p)
        return self.opening_options(plan,p["title"],p["genre"] or "随设定",notes)

    def project_titles(self,p,notes=""):
        plan=self.project_pitch(p)
        return self.title_options(plan,{"频道与题材":plan["genre"]},notes)

    def adopt(self, plan, title, genre, copy_note=""):
        title, genre = line(title, "作品名", 80), line(genre, "题材", 80)
        if not title or not genre:
            raise Problem("作品名和题材不能为空。")
        w_brief = (plan.get("wizard_spec") or {}).get("brief") or {}
        plan = normalize_creation_plan(plan,w_brief)
        try:
            inferred_ch = profiles.validate_book_spec(
                title, genre, plan["goal"], plan["chapter_size"],
                channel=w_brief.get("channel",""),
                tags=plan.get("tags"), seed=plan.get("synopsis",""),
            )
        except ValueError as exc:
            raise Problem(str(exc)) from None
        p = novel(title, genre, plan["goal"], plan["chapter_size"], plan["synopsis"],ending_policy="he",flexible=True)
        p["channel"] = inferred_ch
        if plan.get("writing_style"):
            p["writing_style"]=plan["writing_style"]
        if plan.get("master_outline"):
            p["master_outline"] = check_master(plan["master_outline"])
        p["bible"] = plan["bible"].copy()
        p["chapters"] = [chapter(i,c["title"],c["outline"]) for i,c in enumerate(plan["opening"][:planned_count(p)],1)]
        p["launch"] = {k: plan[k] for k in ("tags", "pitch", "position", "risk", "hook")}
        if "prose_rules" in plan:
            p["prose_rules"]=check_prose_rules(plan["prose_rules"])
        if plan.get("wizard_spec"):
            p["wizard_spec"]=plan["wizard_spec"]
            for key,bible_key in (("world","world"),("hero","characters"),("power","premise")):
                locked=plan["wizard_spec"]["selected"][key]
                p["bible"][bible_key]="【作者已选 · "+STAGES[key]+"】\n"+locked+"\n\n"+p["bible"][bible_key]
        p["notes"] = copy_note
        return self.library.save(p)

    def manual(self, title, genre, goal):
        return self.desk.create({"title":title, "genre":genre, "goal":goal, "chapter_size":2000, "seed":""})

    def quick_book(self,title,genre,goal,brief,picked):
        p = self.manual(title,genre,goal)
        p["seed"] = str(brief.get("idea",""))[:16000]
        for stage, key in (("world","world"),("hero","characters"),("power","premise")):
            p["bible"][key] = picked.get(stage,"")
        p["chapters"].append(chapter(1))
        return self.library.save(p)

    def import_book(self, path, goal=20000):
        text = read_text(path).replace("\r\n","\n").replace("\r","\n")
        own_export=EXPORTED_BOOK.match(text)
        title=own_export[1] if own_export else Path(path).stem
        if own_export:
            text=text[own_export.end():]
        return self.import_manuscript(text, title)

    def import_manuscript(self, text, title, genre="", *, work_type="auto", is_completed=None):
        if work_type not in ("auto", "novel", "short_story") or (is_completed is not None and type(is_completed) is not bool):
            raise Problem("请选择有效的作品类型与连载状态。")
        if len(text) > 2_000_000:
            raise Problem("单项目导入上限为 200 万字符。")
        meta, text = extract_manuscript_preamble(text)
        chapters, extras = [], []
        for heading, body in split_manuscript(text):
            label = HEADING_PREFIX.sub("", heading) or heading
            if _EXTRA.match(heading) or _NUMBERED_EXTRA.match(label):
                extras.append({"chapter_kind":"extra", "title":label, "body":body})
                continue
            body = strip_author_notes(body)
            if body:
                chapters.append(chapter(len(chapters)+1, label[:120]) | {"body":body})
        if not chapters or len(chapters) > 1000:
            raise Problem("正文为空或超过 1,000 章。")
        words = sum(count(c["body"]) for c in chapters)
        seed = meta.get("简介") or meta.get("内容简介") or meta.get("文案") or ""
        p = novel((meta.get("书名") or meta.get("作品名") or title or "未命名")[:80],
                  genre or meta.get("分类") or meta.get("题材") or "", words, 2100, seed, ending_policy="he")
        end = chapters[-1]
        completed = bool(re.match(r"^(?:大结局|终章|全文完|全书完)(?:$|[\s:：·—（(【\-])", end["title"])
                         or re.search(r"(?:^|\n)\s*[（(【]?(?:全文完|全书完|完结)[）)】。！]?\s*$", end["body"])
                         or any(e["title"].startswith(("完本感言","完结感言")) for e in extras))
        tags = [t for t in re.split(r"[,，、/|\s]+", meta.get("标签","")) if t]
        declared_state = meta.get("作品状态") or meta.get("连载状态")
        if is_completed is not None:
            completed = is_completed
        elif declared_state in ("已完结", "完结", "已完本", "完本", "连载", "连载中", "未完结"):
            completed = declared_state in ("已完结", "完结", "已完本", "完本")
        if work_type == "auto":
            named_type = meta.get("作品类型", "")
            if named_type in ("长篇", "长篇小说", "短篇", "短故事", "短篇小说"):
                work_type = "novel" if named_type.startswith("长") else "short_story"
            else:
                short_label = any(tag in {"短篇","短故事","短篇小说"} for tag in [p["genre"], *tags])
                work_type = "short_story" if words <= 35000 and (short_label or len(chapters)==1
                             or completed and len(chapters)<=15) else "novel"
        declared = {"genre":p["genre"], "channel":meta.get("频道",""), "tags":tags}
        p.update(chapters=chapters, imported_extras=extras, imported_origin=True, is_completed=completed,
                 chapter_count_override=len(chapters), platform_mode="serial", launch={"tags":tags, "pitch":seed},
                 work_type=work_type, import_profile_hints=declared)
        p.update(profiles.infer_profile_from_prose(p, meta.get("频道","")))
        plot.freeze_legacy_chapters(p)
        return self.library.save(p)

    def prepare_continuation(self, project, target, model=None):
        from workbench import MASTER_FIELDS, VOLUME_FIELDS
        from review_scope import written_prefix_chapters

        chapters = written_prefix_chapters(project)
        trailing = project["chapters"][len(chapters):]
        if (not project.get("imported_origin") or project.get("is_completed") or not chapters
                or any(c.get("body", "").strip() for c in trailing)):
            raise Problem("逆向续写需要连续的外部未完结正文。")
        target = integer(target,"续写至第几章",len(chapters)+1,1000)
        if project.get("continuation_target")==target and not outline_issue(project):
            return project
        if trailing:
            raise Problem("已保存后续章纲，请先继续当前写作任务，再调整完结章。")
        sample = [c for c in chapters if c["number"] <= 3 or c["number"] > len(chapters)-2]
        material = {"书名":project["title"],"现有简介":project["seed"],"既有设定":project["bible"],
                    "已有角色":project.get("role_cards",[]),"既有主线":master_outline(project),
                    "接写起点":len(chapters)+1,"计划完结章":target,
                    "全书微摘要":[[c["number"],plot.effective_chapter_summary(c)] for c in chapters],
                    "首三章及最近两章":[[c["number"],c["body"]] for c in sample]}
        shape = {"seed":"已发生的核心故事","launch":{"pitch":profiles.BLURB_GUIDANCE},"bible":BIBLE,
                 "role_cards":[ROLE_FIELDS],"master_outline":MASTER_FIELDS | {"volumes":[VOLUME_FIELDS | {"start":1,"end":target}]}}
        value=self.ask("【从现稿提取续写档案】从原文提取事实与角色卡，区分既成事件和续写计划。"
                       "已有设定和作者锁定优先。分卷连续覆盖第一章至计划完结章，从接写起点承接未决冲突。",
                       material,shape,limit=9500,operation="逆向续写建档",model=model)
        if not isinstance(value,dict) or not isinstance(value.get("launch"),dict) or not isinstance(value.get("bible"),dict):
            raise Problem("逆向建档缺少简介或设定，原稿已保留。")
        roles=value.get("role_cards")
        if not isinstance(roles,list) or not 1<=len(roles)<=20 or not all(isinstance(r,dict) for r in roles):
            raise Problem("逆向建档缺少有效角色卡。")
        cards=[{key:required_str(r,key,600) for key in ROLE_FIELDS} for r in roles]
        existing=project.get("role_cards") or []
        names={r["name"] for r in existing}
        new_cards=[]
        for card in cards:
            if card["name"] not in names:
                new_cards.append(card)
                names.add(card["name"])
        bible={key:project["bible"].get(key) or required_str(value["bible"],key,16000) for key in BIBLE}
        changes={"seed":project.get("seed") or required_str(value,"seed",16000),"bible":bible,
                 "launch":dict(value["launch"], **{k:v for k,v in (project.get("launch") or {}).items() if v}),
                 "role_cards":existing+new_cards[:max(0,20-len(existing))],
                 "master_outline":check_master(value.get("master_outline")),"chapter_count_override":target,
                 "goal":sum(count(c["body"]) for c in chapters)+(target-len(chapters))*2100,
                 "work_type":"novel","continuation_target":target,"chapter_size":2100}
        pitch=required_str(changes["launch"],"pitch",3000)
        if not (project.get("launch") or {}).get("pitch"):
            changes["launch"]["pitch"] = profiles.limit_generated_blurb(pitch, project)
            changes["launch"]["inferred_pitch"] = changes["launch"]["pitch"]
        if issue:=plan_coverage(project | changes):
            raise Problem(issue)
        with self.desk.lock:
            self.desk.assert_idle(project["id"])
            current=self.load(project["id"])
            if current["revision"]!=project["revision"]:
                raise Problem("建档期间稿件已更新，请按现稿重试。")
            self.library.checkpoint(project["id"],"逆向续写建档前")
            current.update(changes)
            return self.library.save(current,expected_revision=project["revision"])

    def calibrate_import(self, project, model=None):
        from llm_gateway import is_op_cancelled
        if project.get("profile_source") != "prose_inferred":
            return project
        try:
            changes = profiles.classify_profile_with_llm(project, self.ask, model)
        except (Problem, ValueError, OSError):
            if is_op_cancelled():
                raise Problem("操作已取消。") from None
            return project
        with self.desk.lock:
            if is_op_cancelled():
                raise Problem("操作已取消。")
            current = self.load(project["id"])
            if current["revision"] != project["revision"]:
                raise Problem("画像校准期间稿件已修改，请重试。")
            current.update(changes)
            return self.library.save(current, expected_revision=project["revision"])

    def save(self, pid, revision, section, values, number=1, *, base=None, uid=None):
        if section in {"chapter", "new_chapter", "book", "adopt_opening", "rename_chapter", "delete_chapter", "delete_chapters", "restore_chapter",
                       "revert_revision", "revert_outline", "use_ai_review", "split_chapter", "merge_chapters",
                       "publication", "anchors", "adopt_edit", "cast_edit"}:
            return self.desk.edit(pid, {"revision":revision,"section":section,"patch":values,"chapter":number,
                                       "base":base,"uid":uid})
        with self.desk.lock:
            self.desk.assert_idle(pid)
            p = self.library.read(pid)
            self.desk.check_revision(p, {"revision":revision})
            if section == "notes":
                p[section] = field(values, "笔记", 40000)
            elif section == "prose_rules":
                rules=check_prose_rules(values)
                if rules!=prose_rules(p):
                    for c in p["chapters"]:
                        c["review_hash"]=""
                p[section]=rules
            elif section == "master_outline":
                from workbench import invalidate_volume_reviews
                p[section] = check_master(values)
                invalidate_volume_reviews(p, 1)
            elif section == "confirm_master":
                issue = plan_coverage(p)
                if issue:
                    raise Problem(issue)
                p["master_outline_review"] = False
            elif section == "checklist":
                if not isinstance(values,list) or len(values)>40:
                    raise Problem("完稿清单最多 40 项。")
                if any(not isinstance(item,dict) or type(item.get("done")) is not bool for item in values):
                    raise Problem("完稿清单格式无效。")
                rows=[{"title":line(item.get("title"),"步骤名",80),"done":item["done"]} for item in values]
                if any(not item["title"] for item in rows):
                    raise Problem("步骤名不能为空。")
                p[section]=rows
            elif section == "role_cards":
                if not isinstance(values, list) or len(values) > 20:
                    raise Problem("角色档案最多 20 张。")
                checked = [{k: field(item.get(k, ""), label, 600).strip() for k,label in ROLE_FIELDS.items()}
                           for item in values]
                if any(not x["name"] for x in checked) or len({x["name"] for x in checked}) != len(checked):
                    raise Problem("角色必须有姓名，且姓名不能重复。")
                previous = {card["name"]: card for card in p.get(section, [])}
                for card, item in zip(checked, values):
                    prior = previous.get(card["name"], {})
                    if item.get("author_locked", prior.get("author_locked")) is True:
                        card.update({k: v for k, v in prior.items() if k not in ROLE_FIELDS})
                        card["author_locked"] = True
                p[section] = checked
            else:
                raise Problem("这个区域不能编辑。")
            return self.library.save(p)

    def roles(self, p):
        shape = {"roles": [{k:v for k,v in ROLE_FIELDS.items()}]}
        result = self.ask("从作者资料提取最多 12 个关键角色，保留原设定。没写明的字段标成待确认。",
                          book_context(p), shape, operation="人物卡扫描")
        rows = result.get("roles")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 12:
            raise Problem("AI 没有返回有效角色档案。")
        locked = [row for row in p.get("role_cards", []) if row.get("author_locked")]
        names = locked_names(p, collections=("role_cards",))
        extracted = [{k: required_str(row,k,600) for k in ROLE_FIELDS}
                     for row in rows if required_str(row, "name", 600) not in names]
        return locked + extracted[:20-len(locked)]

    def diagnose(self, p):
        data = book_context(p) | {"章纲": [clip(c["outline"],400) for c in p["chapters"][:10]],
                                  "开篇正文": [clip(c["body"],2000) for c in p["chapters"][:3]]}
        profile = profiles.review_context(p)
        data.pop("标签使用要求", None)
        data["作品标签"] = profile["tags"]
        data["读者期待与写法"] = profiles.review_matrix(p)
        data["作品简介与开篇承诺"]["简介"] = profiles.submission_blurb(p)[:1400]
        val = self.ask("给出可核对的编辑评估：题材卖点、开篇冲突、角色动机、节奏和爽点。"
                       "每项说明依据、缺口和改法，区分已写正文与章纲。最后列优先调整的三项，"
                       "材料少时不得给签约概率、热度预测或无依据的分数。", data, {"report":"中文评估"},
                       operation="优化审阅")
        return required_str(val, "report")

    def job(self, p, action, value, notes="", replace=False, deep=False, preview=False, *, model=None):
        chosen = self._resolve_model(model)
        if action == "adapt":
            raise Problem("桌面版不提供改编。")
        if self.ai_lock.locked() and not self.desk.parallel_books:
            raise Problem("先等待当前选题或审阅任务。")
        writes = range_steps(p,action,value) if action=="batch_write" else []
        if action in {"outline", "batch_outline"} or (action in {"write","redraft","redraft_outline"} and value > 3) or any(n>3 for _,n in writes):
            issue = outline_issue(p)
            if issue:
                raise Problem("请先完成【全书总纲】。" + issue)
        if action == "outline" and value > planned_count(p) - len(p["chapters"]):
            raise Problem("将超出全书总纲的章数；如需扩写，请先调整目标和分卷。")
        return self.desk.start(p["id"], {"revision":p["revision"], "action":action, "model":chosen,
                          "thinking":self.thinking_mode, "notes":notes, "value":value, "deep":bool(deep),
                          "replace":replace or action == "bible", "preview":bool(preview)})

    def retry(self,pid,*,model=None,to_finish=False,accept_oversize=False,candidate_hash=None,notes="",
              expected_checkpoint=None,plot_decision=None):
        chosen = self._resolve_model(model)
        if self.ai_lock.locked() and not self.desk.parallel_books:
            raise Problem("请先等待当前选题或审阅任务。")
        return self.desk.retry(pid,chosen,self.thinking_mode,to_finish=to_finish,notes=notes,
                               accept_oversize=accept_oversize,candidate_hash=candidate_hash,
                               expected_checkpoint=expected_checkpoint,plot_decision=plot_decision)

    def saved_task(self,pid):
        return self.desk.saved_task(pid)

    def split_titles(self, first, second):
        reply = self.ask("分别为两个正文片段拟一个独立、有实质钩子的网文章名。"
                         "不加章序、不写上下或续，不承诺原文没发生的事件。",
                         {"前半":clip(first,3400),"后半":clip(second,3400)},{"first":"章名","second":"章名"},
                         operation="重写独立章名")
        return required_str(reply,"first",60),required_str(reply,"second",60)

    def scan(self,pid):
        return chapter_number_notes(self.load(pid)["chapters"],None)

    def topic_prompt(self,pid,revision,notes=""):
        """One short, per-book topic brief that later goes into every chapter prompt."""
        p=self.load(pid)
        tags=(p.get("launch") or {}).get("tags",[])
        val=self.ask(
            "给这本书写一段 150–250 字的「选题约束」。要写清：目标读者是谁、读者点开第一章想看到什么、"
            "本书独有的卖点和兑现方式、必须避开的套路、主角可用的筹码与升级路线。"
            "写成给作者看的执行约束，不要书名列表、不要空泛形容词、不要承诺数据或榜单成绩。"
            +("作者补充："+notes if notes.strip() else ""),
            {"书名":p["title"],"题材":p["genre"],"目标字数":p["goal"],"章均字数":p["chapter_size"],
             "作品标签":tags,"标签使用要求":tag_brief(tags),
             "现有梗概":clip(p["seed"],2000),"已有设定":{BIBLE[k]:clip(p["bible"][k],1200) for k in BIBLE}},
            {"topic":"选题约束正文"})
        text=required_str(val,"topic",2000)
        with self.desk.lock:
            current=self.library.read(pid)
            self.desk.check_revision(current,{"revision":revision})
            current["topic_prompt"]=text
            return self.library.save(current)

    def duplicates(self,pid):
        return duplicate_findings(self.load(pid)["chapters"])

    def fix_duplicates(self,pid,revision,fixes):
        """Remove a repeated paragraph or rename a repeated chapter; each fix is explicit."""
        if not isinstance(fixes,list) or not fixes:
            raise Problem("没有要修正的项目。")
        with self.desk.lock:
            self.desk.assert_idle(pid)
            p=self.library.read(pid)
            self.desk.check_revision(p,{"revision":revision})
            changed=0
            for fix in fixes[:200]:
                if not isinstance(fix,dict):
                    raise Problem("修正项格式无效。")
                c=p["chapters"][integer(fix.get("chapter"),"章节",1,len(p["chapters"]))-1]
                require_chapter_writable(c)
                if fix.get("kind")=="title":
                    title=line(fix.get("title"),"章名",120)
                    if title and title!=c["title"]:
                        import chapter_titles
                        chapter_titles.mark_manual(c)
                        c["title"]=title
                        changed+=1
                elif fix.get("kind")=="para":
                    text=field(fix.get("text"),"段落",2000)
                    body,removed=drop_paragraph(c["body"],text)
                    if removed:
                        plot.revoke_legacy_freeze(c)
                        c["body"]=body
                        c["memory_hash"]=""
                        changed+=1
                else:
                    raise Problem("未知的修正类型。")
            if not changed:
                raise Problem("这些项目已经处理过，没有需要改的内容。")
            return self.library.save(p, expected_revision=revision)

    def rename_titles(self,pid,revision,numbers):
        """Ask the model for distinct titles for chapters that share a name."""
        p=self.load(pid)
        self.desk.check_revision(p, {"revision":revision})
        rows=[]
        for n in numbers[:12]:
            c=p["chapters"][integer(n,"章节",1,len(p["chapters"]))-1]
            require_chapter_writable(c)
            rows.append({"章":c["number"],"现章名":c["title"],"正文开头":clip(c["body"],600),
                         "章纲":clip(c["outline"],400)})
        import chapter_titles
        reply=self.ask("这些章节重名了。请为每章重拟章名。"+CHAPTER_TITLE_GUIDANCE+"按章节号返回。",
                       {"章名风格":chapter_titles.style_context(p),"重名章节":rows,"全书已有章名":[c["title"] for c in p["chapters"]]},
                       {"titles":[{"number":0,"title":"新章名"}]}, operation="重取章名")
        seq=reply.get("titles")
        if not isinstance(seq,list):
            raise Problem("AI 没有返回可用的章名。")
        pairs={}
        for item in seq[:12]:
            if isinstance(item,dict) and type(item.get("number")) is int:
                pairs[item["number"]]=line(item.get("title"),"章名",120)
        if len(pairs)<1:
            raise Problem("AI 没有返回可用的章名。")
        return self.fix_duplicates(pid,revision,[{"kind":"title","chapter":n,"title":t}
                                                 for n,t in pairs.items() if t])

    def versions(self,pid):
        self.load(pid)
        return self.library.versions(pid)

    def backup(self,pid):
        with self.desk.lock:
            return self.library.checkpoint(pid,"手动备份")

    def restore_version(self,pid,revision,name):
        with self.desk.lock:
            self.desk.assert_idle(pid)
            current = self.library.read(pid)
            self.desk.check_revision(current,{"revision":revision})
            for c in current["chapters"]:
                require_chapter_writable(c)
            if name not in self.library.versions(pid):
                raise Problem("没有找到这个整书备份。")
            restore = getattr(self.library, "restore_version", None)
            if restore:
                return restore(pid, name, expected_revision=revision)
            from project_privacy import load_record
            folder = self.library.versions_path(pid).resolve()
            path = (folder/name).resolve()
            if path.parent != folder or path.suffix != ".json":
                raise Problem("备份须位于当前作品的备份目录。")
            saved = load_record(path.read_text(encoding="utf-8-sig"))
            if saved["id"]!=pid:
                raise Problem("这份备份不属于当前作品。")
            self.library.checkpoint(pid,"恢复前")
            saved["revision"] = current["revision"]
            saved.pop("task_checkpoint",None)
            return self.library.save(saved, expected_revision=revision)

    def export(self, pid, path, for_submission=False, *, pending_only=False):
        from assessment_scores import review_passed
        import commercial_review
        from delivery_v2 import require_exportable_text
        from editor_tools import upload_docx
        import short_story

        p = self.load(pid)
        dest = Path(path)
        fmt = dest.suffix.lower()
        if pending_only or fmt not in {".txt", ".docx"}:
            raise Problem("请选择分章正文 TXT、Word 或已通过预审的申签稿，短故事支持完整 TXT。")
        short = short_story.is_story(p)
        if short and (fmt != ".txt" or for_submission):
            raise Problem("短故事只支持完整 TXT 导出。")
        limit = None
        if for_submission:
            report = commercial_review.current(p, "signing")
            if fmt != ".docx" or not review_passed(report) or report.get("material_status") != "ready":
                raise Problem("请先通过当前申签预审并补齐材料，再导出申签稿 Word。")
            limit = len(commercial_review.snapshot(p, "signing")["chapters"])
        rows = [c for c in p["chapters"][:limit] if c.get("body", "").strip()]
        if not rows:
            raise Problem("需要有已保存正文才能导出。")
        require_exportable_text(dest.name, p["title"], *(c[k] for c in rows for k in ("title","body")))
        content = text_export(p, compact=True, limit=limit).encode("utf-8-sig") if fmt == ".txt" else upload_docx(rows)
        atomic_bytes(dest, content)
