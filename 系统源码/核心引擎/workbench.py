"""Storage, DeepSeek integration, and writing actions for the local workbench."""
from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from math import ceil
from pathlib import Path

from channel_style import is_male, ending_rule, required_ending_rule
from creative_direction import (MALE_OPENING_BEATS, ABILITY_DESIGN_RULE, CHAPTER_OUTLINE_DETAILS, CHAPTER_TITLE_GUIDANCE,
                                HE_ENDING_RULE, OPENING_BEATS, SERIAL_OUTLINE_LENGTH,
                                SERIAL_OUTLINE_REWRITE_BAND, SERIAL_OUTLINE_REWRITE_THRESHOLD,
                                book_writing, editorial_direction, tag_brief)
from context_builder import (BIBLE_FIELDS as BIBLE, OUTLINE_FIELDS as MASTER_FIELDS, VOLUME_DETAILS,
                             NARRATIVE_RULES, chapter_message, fit_prompt_budget, volume_material, writing_context)
from editor_tools import (PUBLICATION_STATES, chapter_title_key, ending_title, generated_title_collisions,
                          length_band, retitle_generated_chapters, split_points)
from story_tracking import (CAST_FIELDS, CAST_RULES, CAST_SHAPE, dynamic_cast_cards, cast_prompt_context, clean_event, indexed,
                             read_model_events, cast_snapshot)
import plot_integrity as plot
import prose_evidence
import candidate_split
import submission_review
import commercial_review
import opening_review
import retention
import assessment_scores as scoring
import full_book_review
import macro_book_review
import reader_response
import serial_pacing
import serial_stage_review
import short_story
import shelf_originality
import revision_lessons as lessons
from story_state import canon_context, name_relevance, sync_serial_state
from copy import deepcopy
from diagnostics import reason_code
from secret_redaction import redact_text
import editorial_profiles as profiles
import narrative_gate as narrative
from api_usage import PROVIDER_STOPS, UsageProvider, error_info, task_error_info
from llm_gateway import (MAX_RETRY_WAIT, ProviderConfigError, DeepSeek, MODELS, Problem, request_key,
                         valid_model_id, estimate_cost_cny, model_rates)
VOLUME_FIELDS = {"title": "卷名", "arc": "卷内目标、主要事件和转折", "outcome": "卷末结果与承接"}
VOLUME_OPTIONAL = {"budget": "本卷主线进度上限"} | VOLUME_DETAILS
# Temporary failures worth retrying automatically: network, throttling, upstream 5xx, truncation.
# Deterministic validation errors ("格式不完整") are excluded so they never waste 3+8+20s network backoff.
TRANSIENT = re.compile(r"超时|连接|限速|HTTP 429|HTTP 50\d|没写完|无法读取|数据流中断")
# Auth, permission, and balance problems never fix themselves.
HARD_STOP = re.compile(r"HTTP (401|402|403)\b")
RETRY_DELAYS = (3, 8, 20, 35, 55, 90)
MAX_GENERATED_CHAPTER_WORDS = 3500
MACRO_REVIEW_STEPS = ("macro_submission_scan", "macro_submission_confirm")
SERIAL_JOBS = {"daily_serial", "finish_work"}
CHAPTER_TITLE_VARIETY_GUIDANCE = (
    "章名禁止连续 3 章使用逗号两段式。连同已有章名检查任意相邻 10 章，同一核心动词或意象词最多出现 2 次。"
    "用本章特有的行动、物件、地点或抉择取名。"
)


def _retry_wait_seconds(error):
    until = getattr(error, "retry_not_before", None)
    return max(0, ceil(until - time.monotonic() if until is not None else getattr(error, "retry_after", None) or 0))


def _retry_wait_message(error):
    seconds = _retry_wait_seconds(error)
    if seconds > MAX_RETRY_WAIT:
        if getattr(error,"error_code",None) in {"endpoint_cooldown","credential_cooldown"} or "仍在冷却期" in str(error):
            return f"{error} 当前模型或连接在本地冷却中，请稍后继续或在模型中心选择其他可用模型。"
        return f"{error} 上游要求等待 {seconds:,} 秒，任务已中断，可在限流解除后继续。"
    return None


def clean_chapter_draft(body, title="", number=0, previous_ending=""):
    """Strip leaked leading heading lines and verbatim duplicate opening sentences (inspired by NovelForge)."""
    text = compact_prose(body or "")
    if not text:
        return text
    lines = text.splitlines()
    # 1) Strip up to 2 leading lines that merely echo the chapter heading/title
    removed = 0
    while removed < 2 and len(lines) > 1:
        head = re.sub(r"^#{1,6}\s*", "", lines[0]).strip()
        is_num_head = bool(re.fullmatch(r"第\s*[0-9一二三四五六七八九十百千万]+\s*章(?:\s*[:：.、-]?\s*[^\n]{0,40})?", head))
        is_same_title = bool(title and head == title.strip())
        if is_num_head or is_same_title:
            lines.pop(0)
            removed += 1
        else:
            break
    cleaned = "\n".join(lines).strip()
    # 2) Strip verbatim duplicate opening sentence copied from end of previous chapter
    if previous_ending and len(cleaned) >= 400:
        tail_sents = [s.strip() for s in re.split(r"(?<=[。！？!?])|\n+", previous_ending[-420:]) if len(s.strip()) >= 16]
        if tail_sents:
            last_sent = tail_sents[-1]
            if cleaned.startswith(last_sent) and "“" not in last_sent and '"' not in last_sent:
                candidate = cleaned[len(last_sent):].lstrip()
                if len(candidate) >= 300:
                    cleaned = candidate
    return cleaned or text


THINKING_PLAN_ACTIONS = {
    "master_outline", "complete_master", "outline", "fill_outline", "plan_audit",
    "opening_check", "ending_audit", "submission_audit", "review",
    "full_submission_scan", "macro_submission_outline", "macro_submission_sample", "macro_submission_report",
}
NO_THINKING_ACTIONS = {"cast_scan", "refresh"}


def _normalize_thinking_mode(value):
    if value in {"smart", "off", "on"}:
        return value
    return "on" if value is True else "off"


def step_uses_thinking(action, thinking_setting):
    mode = _normalize_thinking_mode(thinking_setting)
    if mode == "off" or action in NO_THINKING_ACTIONS:
        return False
    if mode == "smart":
        return action in THINKING_PLAN_ACTIONS
    return True


def _wf_node_for(action, phase=None):
    if phase in {"compression", "split"}:
        return "compress"
    if phase == "repair":
        return "repair"
    if phase == "audit":
        return "audit"
    if phase == "commit":
        return "commit"
    if phase == "draft":
        return "draft"
    return {
        "bible": "plan", "master_outline": "plan", "complete_master": "plan", "plan_audit": "plan",
        shelf_originality.CHECK: "plan", shelf_originality.REWRITE: "plan",
        "outline": "outline", "fill_outline": "outline", "redraft_outline": "outline",
        serial_stage_review.ACTION: "stage_review", serial_pacing.REVIEW: "stage_review",
        "write": "draft", "redraft": "draft",
        "review": "audit", "plot_recheck": "audit", "cast_scan": "audit", "continuity_check": "audit",
        "revise": "repair", "polish": "repair", "compress": "compress",
        "ending_audit": "ending",
        short_story.ACTION: "ending",
        "opening_check": "submission", "submission_preflight": "submission",
        "submission_audit": "submission", "macro_submission_scan": "submission",
        "macro_submission_confirm": "submission", "full_submission_scan": "submission",
        "full_submission_finish": "submission",
    }.get(action, "draft")


def _wf_enter(job, node, chapter=None, *, active_model=None):
    trace = job.setdefault("workflow_trace", {
        "active_node": None, "last_node": None, "error_node": None,
        "active_chapter": None, "node_visits": {}, "edge_visits": {}, "active_model": "",
    })
    prev = trace.get("active_node") or trace.get("last_node")
    if prev and prev != node:
        edge_key = f"{prev}:{node}"
        trace["edge_visits"][edge_key] = trace["edge_visits"].get(edge_key, 0) + 1
    if node:
        trace["node_visits"][node] = trace["node_visits"].get(node, 0) + 1
    trace["last_node"] = prev or node
    trace["active_node"] = node
    trace["error_node"] = None
    if chapter is not None:
        trace["active_chapter"] = chapter
    if active_model is not None:
        trace["active_model"] = active_model


def _wf_finish(job, *, failed=False):
    trace = job.get("workflow_trace")
    if not isinstance(trace, dict):
        return
    if failed:
        trace["error_node"] = trace.get("active_node") or trace.get("last_node")
    trace["last_node"] = trace.get("active_node") or trace.get("last_node")
    trace["active_node"] = None


class StepFailure(Problem):
    def __init__(self, message, usage=None, partial=None, model_feedback=False, retry_after=None):
        super().__init__(redact_text(str(message)))
        self.usage = usage
        self.partial = partial
        self.model_feedback = model_feedback
        self.retry_after = retry_after


class LengthFailure(Problem):
    def __init__(self,message,body=None):
        super().__init__(message)
        self.body = body


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CountedChapterBody(str):
    """An immutable chapter string that carries its persisted non-whitespace count."""
    __slots__ = ("_words", "_stored")

    def __new__(cls, value, words=None, *, stored=False):
        obj = super().__new__(cls, value)
        object.__setattr__(obj, "_words", count(value) if words is None else words)
        object.__setattr__(obj, "_stored", stored)
        return obj

    def __setattr__(self, name, value):
        raise AttributeError("chapter body count is immutable")

    def __deepcopy__(self, memo):
        return self


def count(s):
    if isinstance(s, CountedChapterBody):
        return s._words
    return sum(not c.isspace() for c in s)


def expansion_gap(current_words, high):
    return max(0, min(profiles.SERIAL_EXPANSION_TARGET, high) - current_words)


LOCAL_SHORTFALL = LOCAL_EXCESS = 300


def _insertion_point(body):
    """Prefer the gap before the final paragraph, leaving the existing hook in place."""
    paragraphs = _length_paragraphs(body)
    if len(paragraphs) >= 2:
        return paragraphs[-1].start()
    # A single-paragraph draft may still have a separate ending sentence.
    ends = list(re.finditer(r"[。！？][”」』]*(?=\s*[^”」』\s])", body))
    return ends[-1].end() if ends else len(body)


def _length_paragraphs(body):
    return list(re.finditer(r"(?m)^[^\S\r\n]*\S[^\r\n]*", body))


def _insert_prose(body, addition):
    if not isinstance(addition, str) or not addition.strip() or "\x00" in addition:
        raise ValueError("补写须返回非空的 addition 正文。")
    addition = prose_evidence.readable_paragraphs(addition.strip())
    if re.sub(r"\s+", "", addition) in re.sub(r"\s+", "", body):
        raise ValueError("补写重复了原文。")
    pivot = _insertion_point(body)
    return body[:pivot] + ("" if body[:pivot].endswith("\n") else "\n") + addition + (
        "\n" if pivot < len(body) else "") + body[pivot:]


def merge_length_patches(body, patches, band, *, expanding):
    """Resolve every anchor against the same original before changing any text."""
    operation = "扩写" if expanding else "删减"
    if not isinstance(patches, list) or not 1 <= len(patches) <= max(3, len(_length_paragraphs(body))):
        raise ValueError(f"{operation}调整数量无效。")
    if len(patches) > 3 and (expanding or not all(isinstance(r, dict) and "paragraph" in r for r in patches)):
        raise ValueError(f"{operation}须给出一至三处锚点。")
    edits = []
    paragraphs = _length_paragraphs(body)
    for row in patches:
        anchor = row.get("anchor") if isinstance(row, dict) else None
        after = row.get("replacement") if isinstance(row, dict) else None
        if isinstance(row, dict) and "paragraph" in row:
            index = row["paragraph"]
            if type(index) is not int or not 1 <= index <= len(paragraphs):
                raise ValueError(f"{operation}段号无效。")
            paragraph = paragraphs[index - 1]
            if anchor is not None and anchor != paragraph.group():
                raise ValueError(f"{operation}段号与原文不符。")
            start, anchor = paragraph.start(), paragraph.group()
        else:
            if not isinstance(anchor, str) or not anchor.strip() or anchor.splitlines() != [anchor]:
                raise ValueError(f"{operation}锚点须为原文中的连续句段。")
            start = body.find(anchor)
            if start < 0 or body.find(anchor, start + 1) >= 0:
                raise ValueError(f"{operation}锚点未唯一命中原文。")
        if not isinstance(after, str) or "\x00" in after:
            raise ValueError("锚点替换片段须为有效文本。")
        if expanding and count(after) <= count(anchor):
            raise ValueError("锚点替换片段未有效扩充。")
        if not expanding and (count(after) >= count(anchor) or (after and after.splitlines() != [after])):
            raise ValueError("局部删减须缩短原句段并保留段落边界。")
        edits.append((start, start + len(anchor), after))
    if any("paragraph" not in row for row in patches) and sum(count(body[start:stop]) for start, stop, _ in edits) > count(body) / 2:
        raise ValueError(f"锚点覆盖超过半章，须改用整章{operation}。")
    end = len(body)
    merged = body
    for start, stop, after in sorted(edits, reverse=True):
        if stop > end:
            raise ValueError(f"{operation}锚点重叠。")
        merged = merged[:start] + after + merged[stop:]
        end = start
    lo, hi = band
    words = count(merged)
    if expanding and words > hi:
        raise ValueError("局部扩写超过本章上限。")
    if not expanding and words < lo:
        raise ValueError("局部删减后正文偏短。")
    return merged


def compact_prose(text):
    return "\n".join(row.strip() for row in text.splitlines() if row.strip())


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def line(v, name, maximum=160):
    return field(v, name, maximum).strip()


def field(v, name, maximum=16000):
    if not isinstance(v, str) or len(v) > maximum:
        raise Problem(f"{name}须为不超过 {maximum:,} 字符的文字。")
    return v


def integer(v, name, low, high):
    if type(v) is not int or not low <= v <= high:
        raise Problem(f"{name}须为 {low}–{high} 的整数。")
    return v


def memory_valid(ch):
    return bool(ch["body"] and ch.get("memory_hash") == digest(ch["body"]))


def review_text(ch):
    return ch.get("author_review",ch.get("review",""))


def ai_review_valid(ch):
    return bool(ch["body"].strip() and ch.get("review","").strip() and ch.get("review_hash")==digest(ch["body"]))


def review_valid(ch):
    if "author_review" not in ch:
        return ai_review_valid(ch)
    return bool(ch["body"].strip() and review_text(ch).strip() and ch.get("author_review_hash")==digest(ch["body"]))


def invalidate_reviews(ch):
    ch["review_hash"] = ""
    if "author_review" in ch:
        ch["author_review_hash"] = ""


def prose_rules(record):
    saved=record.get("prose_rules") or {}
    return {"guidance":saved.get("guidance",""),"blocked":saved.get("blocked",[])}


def check_prose_rules(value):
    if not isinstance(value,dict) or not isinstance(value.get("blocked"),list) or len(value["blocked"])>100:
        raise Problem("正文规则格式无效，最多可填 100 个禁用词。")
    blocked=list(dict.fromkeys(line(word,"禁用词",80) for word in value["blocked"]))
    return {"guidance":field(value.get("guidance",""),"写作要求",6000).strip(),
            "blocked":[word for word in blocked if word]}


def forbidden_matches(p,ch,text):
    return [word for word in dict.fromkeys(prose_rules(p)["blocked"]+prose_rules(ch)["blocked"]) if word in text]


def chapter(number, title="", outline="", scene_type=""):
    row = {"uid": uuid.uuid4().hex, "number": number, "title": title, "outline": outline, "body": "",
           "status": "draft", "summary": "", "continuity": "", "memory_hash": "",
           "review": "", "review_hash": ""}
    norm_scene = profiles.normalize_scene_type(scene_type)
    if norm_scene:
        row["scene_type"] = norm_scene
    return row


def novel(title, genre, goal, size, seed="", *, ending_policy=None, flexible=False):
    pacing = ({"pacing_mode":serial_pacing.MODE, "pacing_initial_chapters":(goal + size - 1) // size}
              if flexible and goal >= 10000 else {})
    return {"schema": 1, "id": uuid.uuid4().hex, "revision": 0, "title": title,
            "genre": genre, "goal": goal, "chapter_size": size, "seed": seed,
            "bible": dict.fromkeys(BIBLE, ""), "chapters": [], "usage": [], "updated": now()} | (
                {"ending_policy":ending_policy} if ending_policy else {}) | pacing


def stats(p):
    cs = p["chapters"]
    return {"chapters": len(cs), "written": sum(bool(c["body"].strip()) for c in cs),
            "final": sum(c["status"] == "final" for c in cs),
            "words": sum(count(c["body"]) for c in cs), "target": p["goal"]}


def planned_count(p):
    total = serial_pacing.estimate(p)
    if serial_pacing.running(p):
        next_chapter = len(written_prefix_chapters(p)) + 1
        total = max(total, min(serial_pacing.limit(p), next_chapter))
    return max(len(p["chapters"]), total)


def serial_band(p, number):
    return profiles.SERIAL_CHAPTER_BAND


def patch_acceptance_band(project, number):
    return serial_band(project, number)


def revises_novel(p, action):
    return action in {"revise", "redraft"} and not short_story.is_story(p)


def chapter_layout(p):
    return [c["uid"] for c in p["chapters"]]


def chapter_fields(c):
    return {k: c[k] for k in ("title","outline","body","status")} | {
        "review":review_text(c), "prose_rules":prose_rules(c)}


def invalidate_volume_reviews(p, from_chapter=1):
    """Drop stored volume reviews affected by prose or outline changes at or after from_chapter (ISS-049)."""
    if not isinstance(p, dict):
        return
    threshold = max(1, int(from_chapter or 1))
    reviews = p.get("volume_reviews")
    if isinstance(reviews, dict):
        kept = {k: v for k, v in reviews.items()
                if isinstance(v, dict) and int(v.get("end") or 0) < threshold}
        if kept:
            p["volume_reviews"] = kept
            latest_key = max(kept.keys(), key=lambda k: int(k) if str(k).isdigit() else 0)
            p["volume_review"] = kept[latest_key]
        else:
            p.pop("volume_reviews", None)
            p.pop("volume_review", None)
    elif isinstance(p.get("volume_review"), dict):
        if int(p["volume_review"].get("end") or 0) >= threshold:
            p.pop("volume_review", None)


def remap_volumes(p, number, delta, old_plan):
    m = p.get("master_outline", {})
    for vol in m.get("volumes", []):
        if vol["start"] > number:
            vol["start"] += delta
        if vol["end"] >= number:
            vol["end"] += delta
    p["chapter_count_override"] = max(1, old_plan + delta)
    invalidate_volume_reviews(p, number)
    # Unstructured notes can contain explicit chapter numbers; surface the review.
    if m.get("volumes") and re.search(r"第\s*[0-9一二三四五六七八九十百零]+\s*章", m.get("threads", "")):
        p["master_outline_review"] = True


def anchors_context(p, start, end):
    numbers = {c["uid"]:c["number"] for c in p["chapters"]}
    return [{"章":numbers[a["uid"]],"伏笔":a["text"]} for a in p.get("anchors", [])
            if start <= numbers.get(a["uid"], 0) <= end]


def master_outline(p):
    saved = p.get("master_outline") or {}
    return {k: saved.get(k, "") for k in MASTER_FIELDS} | {"volumes": saved.get("volumes", [])}


def optional_volume_fields(row):
    return {k: field(row.get(k, ""), label, 40 if k == "budget" else 2400).strip()
            for k, label in VOLUME_OPTIONAL.items() if k == "budget" or k in row}


def check_master(value):
    if not isinstance(value, dict) or not isinstance(value.get("volumes"), list) or len(value["volumes"]) > 24:
        raise Problem("全书总纲或分卷格式无效，最多规划 24 卷。")
    cleaned = {k: field(value.get(k, ""), label, 16000).strip() for k, label in MASTER_FIELDS.items()}
    cleaned["volumes"] = []
    for v in value["volumes"]:
        if not isinstance(v, dict):
            raise Problem("分卷格式无效。")
        start = integer(v.get("start"), "起始章", 1, 1000)
        end = integer(v.get("end"), "结束章", start, 1000)
        detail = {k: field(v.get(k, ""), label, 4000 if k != "title" else 120).strip()
                  for k, label in VOLUME_FIELDS.items()}
        detail |= optional_volume_fields(v)
        if not detail["title"]:
            raise Problem("卷名不能为空。")
        cleaned["volumes"].append({"start": start, "end": end} | detail)
    cleaned["volumes"].sort(key=lambda v: (v["start"], v["end"]))
    return cleaned


def plan_last_chapter(outline):
    fields = [outline[k] for k in MASTER_FIELDS]
    fields.extend(v.get(k, "") for v in outline["volumes"] for k in ("arc", "outcome", *VOLUME_DETAILS))
    return max((last for text in fields for _, last in narrative.chapter_windows(text)), default=0)


def plan_coverage(p, value=None):
    m = master_outline(p) if value is None else value
    if not m["throughline"].strip() or not m["ending"].strip():
        return "请填写全书主线和结局。"
    goal = serial_pacing.estimate(p) if serial_pacing.enabled(p) else planned_count(p)
    if goal > 1000:
        return "超过 1,000 章，请调整目标总字数或章均字数。"
    marker = 1
    for vol in m["volumes"]:
        if vol["start"] != marker:
            return f"分卷在第 {marker} 章处重叠或断开，请调整章次。"
        if not vol["arc"].strip() or not vol["outcome"].strip():
            return f"请补全「{vol['title']}」的卷内情节和卷末结果。"
        marker = vol["end"] + 1
    if marker != goal + 1:
        end = marker - 1
        return f"分卷须覆盖第 1–{goal} 章；" + (f"目前规划到第 {end} 章。" if end else "目前还没有分卷。")
    return ""


def outline_issue(p):
    return plan_coverage(p) or ("章节顺序有调整，请先在全书总纲确认分卷和伏笔章次。"
                                if p.get("master_outline_review") else "")


def volume_bounds(p, n):
    """分卷章数不必等分：作者/模型给了合法起止就照它的，没有才按章数均分。"""
    total = serial_pacing.estimate(p) if serial_pacing.enabled(p) else planned_count(p)
    integer(n, "分卷数", 1, min(24, total))
    if total > 1000:
        raise Problem("超过 1,000 章，请先调整目标总字数或章均字数。")
    saved = (p.get("master_outline") or {}).get("volumes") or []
    if len(saved) == n:
        cursor, ok = 1, True
        for v in saved:
            if v.get("start") != cursor or not isinstance(v.get("end"), int) or v["end"] < cursor:
                ok = False
                break
            cursor = v["end"] + 1
        if ok and cursor == total + 1:
            return [(v["start"], v["end"]) for v in saved]
    weights = [0.85] + [1.15] * max(0, n - 2) + [1.0] if n >= 2 else [1.0]
    weights = weights[:n]
    span = sum(weights)
    spans = [max(6, int(total * w / span)) for w in weights]
    while sum(spans) > total:
        spans[spans.index(max(spans))] -= 1
    while sum(spans) < total:
        spans[spans.index(min(spans))] += 1
    bounds, cursor = [], 1
    for size in spans:
        bounds.append((cursor, cursor + size - 1))
        cursor += size
    return bounds


def master_repair_reason(p):
    """Distinguish filling a partial plan from reconciling an obsolete plan."""
    if p.get("master_outline_review"):
        return "章节曾增删或调序，需要按现有正文重新协调分卷和伏笔章次。"
    audit=p.get("plan_audit",{})
    if rejected_current_plan(p):
        return "总纲交叉验收发现里程碑或核心承诺冲突："+audit.get("report","")+"；"+"；".join(
            i["reason"] for i in audit.get("issues",[]))
    total, cursor = (serial_pacing.estimate(p) if serial_pacing.enabled(p) else planned_count(p)), 1
    saved=master_outline(p)
    for v in saved["volumes"]:
        a, b = v.get("start"), v.get("end")
        if type(a) is not int or type(b) is not int or a!=cursor or b<a:
            return f"旧分卷在第{cursor}章处断开、重叠或章次无效。"
        if b>total:
            return f"当前第{total}章完结，旧分卷规划到了第{b}章，需要合并后续剧情并重新安排收尾。"
        cursor=b+1
    if len(saved["volumes"])>=24 and cursor<=total:
        return "已有24卷，需延长并协调末卷以覆盖当前完结章。"
    overflow=plan_last_chapter(saved)
    if overflow>total:
        return f"当前第{total}章完结，旧总纲或分卷的剧情节点仍引用第{overflow}章。"
    return ""


def rejected_current_plan(p):
    audit=p.get("plan_audit") or {}
    return (audit.get("status")=="needs_revision" and audit.get("fingerprint")==narrative.source_hash(p)
            and not narrative.plan_coverage_only(audit))


def timing_patch_only(p):
    return bool(p.get("editor_approved_outline") and rejected_current_plan(p) and not outline_issue(p))


def completion_bounds(p):
    """Plan safe ranges without mutating prose or rejecting repairable old state.

    These are only bounds for the AI planning step. Clipping ranges alone is
    not a semantic repair: complete_master must reconcile the affected arcs.
    """
    total = serial_pacing.estimate(p) if serial_pacing.enabled(p) else planned_count(p)
    if short_story.is_story(p):
        return [(1,total)]
    if not 1<=total<=1000:
        raise Problem("预计超过 1,000 章，请设置完结章或提高章均字数。")
    existing = master_outline(p)["volumes"]
    bounds, start = [], 1
    for v in existing:
        if start>total or len(bounds)>=24:
            break
        a,b=v.get("start"),v.get("end")
        if type(a) is not int or type(b) is not int or a!=start or b<start:
            break
        end=min(b,total)
        bounds.append((start,end))
        start=end+1
    if start<=total:
        room=24-len(bounds)
        if room<=0:
            bounds[-1]=(bounds[-1][0],total)
            return bounds
        gap=total-start+1
        new_count=min(room,max(1,(gap+24)//25))
        bounds.extend((start+i*gap//new_count,start+(i+1)*gap//new_count-1) for i in range(new_count))
    return bounds


def book_plan_steps(p, *, guarded=True):
    total = planned_count(p)
    if total>1000:
        raise Problem("预计超过 1,000 章，请设置完结章或提高章均字数。")
    if not (p["seed"].strip() or any(p["bible"].values()) or
            any(c["body"].strip() or c["outline"].strip() for c in p["chapters"]) or
            master_outline(p)["throughline"].strip()):
        raise Problem("先在「作品规格」保存一句梗概，或填一段正文／章纲，再开始规划。")
    work=[]
    complete=master_completion_needed(p)
    if complete:
        work.insert(0,("complete_master", 0))
    plan_check=guarded and (complete or not narrative.current_plan(p))
    if plan_check:
        work.append(("plan_audit",0))
    return work


def master_completion_needed(p):
    if outline_issue(p):
        return True
    if narrative.current_plan(p):
        return False
    return bool(master_repair_reason(p) or needs_master_expansion(p))


AUTO_PATCH_FLAGS = ("auto_opening_patch", "auto_ending_patch", "auto_serial_patch")


def auto_patch_kind(revision):
    return next((flag for flag in AUTO_PATCH_FLAGS if revision.get(flag)), "")


def locked_local_patch(revision, edits):
    from book_editor import is_style_health_patch

    return bool(edits.get("local_patch") and not auto_patch_kind(revision)
                and (revision.get("review_before_commit") or edits.get("lock_local_patch", revision.get("lock_local_patch"))
                     or is_style_health_patch(revision)))


def pending_revision(p):
    return (p.get("edit_revision") or {}).get("status")=="pending"


def bound_auto_patch(project):
    """A stopped queue owns its uncommitted anchors until resumed or replaced."""
    edit=project.get("edit_revision") or {}
    task=project.get("task_checkpoint") or {}
    return bool(auto_patch_kind(edit) and pending_revision(project) and resumable_checkpoint(task)
                and edit.get("id") and edit.get("id")==task.get("edit_revision_id")
                and task.get("id") and task.get("id")==edit.get("task_id"))


def local_edit_revision(revision):
    changes = (revision or {}).get("changes") or {}
    return (bool(changes) and not revision.get("plan_structure_changed")
            and (revision.get("assessment_patch") or all(locked_local_patch(revision, row) for row in changes.values())))


_PATCH_OUTSIDE = r"(?:锚(?:点|定段)?(?:以|之)?外|(?:范围|窗口)(?:以|之)?外|(?:锁定|当前|选中|限定)段落(?:以|之)?外|(?:相邻|其他|其余|未选中(?:的)?)段落)"
_PATCH_SCOPE_LIMIT = re.compile(
    r"超(?:出|过)[^。；，\n]{0,10}(?:范围|限定|锚点|锁定|选中|段落|窗口)|范围(?:太窄|过窄|太小|过小|不足|不够|受限|无法覆盖)"
    rf"|(?<![不无])(?:需要?|必须|应当|还得|只有)[^。；\n]{{0,32}}(?:{_PATCH_OUTSIDE}|放开|扩大(?:修补|修改|编辑)?范围)"
    rf"|{_PATCH_OUTSIDE}[^。；\n]{{0,22}}(?<![不无])(?:需要?|必须|仍有|还需|未改|未删|残留)"
    r"|(?:仅|只)(?:能|改|有|锁定)[^。；\n]{0,18}(?:一段|单段|这段|该段|锚点)[^。；\n]{0,12}(?:不足|不够|无法|不能)"
    r"|(?:衔接|上下文|前后文)[^。；\n]{0,18}(?<!无需|无须|不用|不必|不应|不要|不能)(?<!不需要)(?:放开|解锁|扩大(?:修补|修改|编辑)?范围)"
)
_PATCH_REVIEW_HARD_FAILURE = re.compile(r"本章已(?:定稿|发布|锁定)|已经(?:定稿|发布)|超时|正文(?:被改坏|严重损坏|缺失)|(?:字数|篇幅)[^。；\n]{0,16}(?:异常|越界|超限|严重不符|不足|超长)|违反作者硬规则|禁用词")


def scope_limited_patch_review(receipt, local_patch=None, candidate=None, number=None):
    blockers = [i for i in receipt.get("issues", ()) if i.get("severity") == "blocking"]
    reasons = [str(i.get("reason") or "").rsplit("。复核：", 1)[-1] for i in blockers]
    if not blockers or any(issue.get("origin") == "code" or _PATCH_REVIEW_HARD_FAILURE.search(reason)
                           for issue, reason in zip(blockers, reasons)):
        return False
    if all(_PATCH_SCOPE_LIMIT.search(reason) for reason in reasons):
        return True
    spans = (local_patch or {}).get("spans")
    if not spans or not candidate:
        return False

    from book_editor import _chapter_reference_regions

    # Review references index the candidate, while locked offsets index the original.
    body = candidate["body"]
    replacements = {diff["id"]:diff["after"] for diff in candidate.get("local_patch_diff", ())}
    locked_regions = []
    offset = 0
    for span in spans:
        after = replacements.get(span["id"], span["text"])
        start = span["start"] + offset
        end = start + len(after)
        offset = end - span["end"]
        if locked_regions and not body[locked_regions[-1][1]:start].strip():
            locked_regions[-1] = (locked_regions[-1][0], end)
        else:
            locked_regions.append((start, end))
    return any(not any(left <= start < end <= right for left, right in locked_regions)
               for reason in reasons for start, end in _chapter_reference_regions(body, reason, number))


def can_escalate_audit_patch(revision, edit):
    from book_editor import expression_audit_finding, is_style_health_patch

    findings = edit.get("audit_findings") or []
    return (locked_local_patch(revision, edit) and not revision.get("plan_structure_changed")
            and not revision.get("review_before_commit") and not is_style_health_patch(revision)
            and bool(revision.get("assessment_patch") or revision.get("lock_local_patch"))
            and bool(findings) and not all(expression_audit_finding(issue) for issue in findings)
            and len(edit.get("patch_escalations", ())) < 2)


def scoped_dependencies(revision):
    return bool(revision and revision.get("status") != "done" and not revision.get("plan_structure_changed") and (
        local_edit_revision(revision) or auto_patch_kind(revision) or revision.get("impact_tier") == "T1"))


def _dependency_quote(body, quote):
    """Permit layout changes only when they still identify one literal passage."""
    if not isinstance(quote, str) or not quote.strip():
        return False
    if quote in body:
        return True
    text, needle = plot.normalized(body), plot.normalized(quote)
    start = text.find(needle)
    return start >= 0 and text.find(needle, start + 1) < 0


def merge_rechecks(steps, numbers=()):
    """Merge the pending queue, preserving hints and the order of non-review steps."""
    checks = {}
    for step in steps:
        if step["kind"] == "plot_recheck":
            checks.setdefault(step["value"], step)
    revisions = {s["value"] for s in steps if s["kind"] in {"revise", "redraft"}}
    for n in set(numbers) - revisions:
        checks.setdefault(n, {"kind":"plot_recheck", "value":n})
    if not checks:
        return list(steps)
    # Keep ordered chapter work interleaved. A newly discovered chapter 81
    # cannot run before an existing revision of chapter 2, or after the ending.
    pending = sorted(checks, reverse=True)
    queued = []
    for step in steps:
        kind = step["kind"]
        if kind == "plot_recheck":
            continue
        if kind not in {"complete_master", "plan_audit", "master_outline", "bible"}:
            boundary = step["value"] if kind in CHAPTER_ACTIONS and kind != "ending_audit" else float("inf")
            while pending and pending[-1] <= boundary:
                queued.append(checks[pending.pop()])
        queued.append(step)
    queued.extend(checks[n] for n in reversed(pending))
    return queued


def _merge_pending_reviews(job, work, start, numbers=()):
    tail = merge_rechecks(work[start:], numbers)
    job["total"] += len(tail) - (len(work) - start)
    work[start:] = tail


def dependency_pause(p, steps):
    revision = p.get("edit_revision") or {}
    if not scoped_dependencies(revision):
        return ""
    reasons = revision.get("dependency_reasons", {})
    direct = set(revision.get("changes", {})) - set(revision.get("completed", [])) - set(revision.get("skipped", {}))
    pending = {n for n in revision_rechecks(p) if p["chapters"][n-1]["uid"] not in direct}
    pending.update(s["value"] for s in steps if s["kind"] == "plot_recheck")
    unproven = []
    for n in sorted(pending):
        chapter = require_chapter(p, n)
        evidence = reasons.get(chapter["uid"], [])
        if not evidence or any(not _dependency_quote(chapter["body"], row.get("quote"))
                or not 1 <= row.get("source", 0) < n or row.get("source_hash") != digest(
                    p["chapters"][row["source"]-1]["body"]) for row in evidence):
            unproven.append(n)
    if unproven:
        return f"后文复核预计 {len(pending)} 章，其中 {len(unproven)} 章缺少当前原文证据或证据基线过期。请重新核定依赖后继续。"
    for step in steps[:1]:
        if step["kind"] == "revise":
            n = step["value"]
            c = require_chapter(p, n)
            entry = revision.get("changes", {}).get(c["uid"], {})
            basis = entry.get("body_basis") or (entry.get("local_patch") or {}).get("basis")
            if (basis and basis != digest(c["body"])) or (not basis and c.get("plot_audit")
                    and not plot.body_receipt(c)):
                estimate = sum(bool(later["body"].strip()) for later in p["chapters"][n:])
                return f"第 {n} 章修订基线过期，最多涉及后文 {estimate} 章。请核对基线后继续。"
    return ""


def revision_rechecks(p):
    revision = p.get("edit_revision") or {}
    allowed = set(revision.get("dependency_rechecks", [])) if scoped_dependencies(revision) else None
    return {c["number"] for c in p["chapters"] if c["body"].strip() and c.get("fact_recheck_required")
            and (allowed is None or c["uid"] in allowed)}


def revision_progress(project, task=None):
    revision = project.get("edit_revision") or {}
    if not revision:
        return {}
    chapters = project["chapters"]
    changes = set(revision.get("changes", {}))
    completed = changes.intersection(revision.get("completed", []))
    direct = changes - completed - set(revision.get("skipped", {}))
    task = task if task is not None else project.get("task_checkpoint") or {}
    reasons = revision.get("dependency_reasons", {})
    pending = revision_rechecks(project) - {c["number"] for c in chapters if c["uid"] in direct}
    done = len(set(revision.get("completed_rechecks", [])))
    if task.get("action") == "edit_book" and task.get("remaining"):
        pending = {s["value"] for s in task["remaining"] if s["kind"] == "plot_recheck"}
        # Earlier opening-only checkpoints counted exactly one step per revision or recheck.
        if ("completed_rechecks" not in revision and revision.get("assessment_patch")
                and revision.get("audit_scope") in {"opening3","opening10","opening","full_submission"}
                and not revision.get("finish_after_revision") and not revision.get("skipped")):
            done = max(0, task.get("done", 0) - len(completed))
    return {"planned":len(changes), "revised":len(completed),
            "remaining_targets":[c["number"] for c in chapters if c["uid"] in direct],
            "completed_rechecks":done,
            "pending_rechecks":[{"chapter":n, "reasons":reasons.get(chapters[n-1]["uid"], [])}
                                for n in sorted(pending) if 1 <= n <= len(chapters)]}

def book_edit_steps(p):
    if not pending_revision(p):
        raise Problem("没有待执行的已确认修订。")
    revision=p["edit_revision"]
    if revision.get("review"):
        raise Problem("请先在修订助手里确认当前章节的修订对照。")
    pending=set(revision["changes"])-set(revision["completed"])-set(revision.get("skipped", {}))
    written=[c for c in p["chapters"] if c["body"].strip()]
    if not pending.issubset({c["uid"] for c in written}):
        raise Problem("修订范围内的正文章节已改变，请根据当前稿件重新拟定方案。")
    tier=revision.get("impact_tier") or ("T0" if not revision.get("changes") else "T1")
    if tier=="T0" and not pending:
        return []
    work=[("revise", c["number"]) for c in written if c["uid"] in pending]
    checks = [("plot_recheck", n) for n in sorted(revision_rechecks(p) - {n for _, n in work})]
    if revision.get("review_before_commit") and work:
        # A candidate needs the verified prefix, even when only one draft may be staged.
        return [step for step in checks if step[1] < work[0][1]] + work[:1]
    work = sorted(work + checks, key=lambda step: step[1])
    if revision.get("finish_after_revision"):
        work.extend((kind,value) for kind,value in completion_steps(p)
                    if kind in {"plan_audit","fill_outline","outline","write","ending_audit"})
    elif revision.get("purpose")!="prose_polish" and short_story.is_story(p):
        if short_story.needs_batches(p):
            work.append(("full_submission_finish", 0))
        work.append((short_story.ACTION, 0))
    elif revision.get("audit_scope") == "submission":
        work.extend([("submission_preflight", 0), ("submission_audit", 0)])
    elif revision.get("audit_scope") in {"signing","debut"}:
        work.append((revision["audit_scope"]+"_review", 0))
    elif local_edit_revision(revision) and revision.get("audit_scope") in {"opening", "opening3", "opening10", "full_submission"}:
        return work
    elif revision.get("audit_scope") in {"opening", "opening3", "opening10"}:
        work.append(("opening_check", {"opening3": 3, "opening10": 10}.get(revision["audit_scope"], 0)))
    elif revision.get("audit_scope") == "full_submission":
        work.append(("full_submission_finish", 0))
    elif revision.get("audit_scope") == "macro_submission":
        work.extend((kind, 0) for kind in MACRO_REVIEW_STEPS)
    elif revision.get("purpose")!="prose_polish" and manuscript_complete(p):
        # Close verification loop right after targeted repairs on complete manuscripts: preflight + ending_audit.
        work.append(("submission_preflight", 0))
        if pending or not ending_accepted(p):
            work.append(("ending_audit", planned_count(p)))
    return work


def completion_steps(p, *, guarded=True):
    if serial_pacing.running(p):
        return daily_serial_steps(p, serial_pacing.limit(p), guarded=guarded)
    work=book_plan_steps(p,guarded=guarded)
    total=planned_count(p)
    bounds=completion_bounds(p)
    plan_check=any(kind=="plan_audit" for kind,_ in work)
    if not guarded:
        work.extend([("cast_scan",c["number"]) for c in p["chapters"]
                     if c["body"].strip() and not c.get("cast_events")][-12:])
    if plan_check and p.get("plan_content_dirty"):
        frozen = plot.frozen_numbers(p, p["chapters"])
        stale = {c["number"] for c in p["chapters"] if c["body"].strip() and c["number"] not in frozen}
    else:
        stale = set(plot.stale_chapters(p)) if guarded else set()
    for c in p["chapters"]:
        if c["number"] in stale:
            work.append(("plot_recheck", c["number"]))
        if not c["body"].strip():
            if not c["outline"].strip():
                work.append(("fill_outline", c["number"]))
            work.append(("write",c["number"]))
    next_ch=len(p["chapters"])+1
    for _, end in bounds:
        while next_ch<=end:
            stop=min(next_ch+4,end)
            work.append(("outline",stop-next_ch+1))
            work.extend(("write",n) for n in range(next_ch,stop+1))
            next_ch=stop+1
    if work or not ending_accepted(p):
        work.append(("ending_audit",total))
    return work


def is_published_chapter(c):
    if not isinstance(c, dict):
        return False
    return c.get("status") == "final" or (c.get("publication") or {}).get("state") == "published"


def require_chapter_writable(chapter, changes=None):
    """Check the stored chapter, never a client-supplied replacement or status."""
    protected = ("title", "body", "status", "publication")
    if is_published_chapter(chapter) and (
            changes is None or any(k in changes and changes[k] != chapter.get(k) for k in protected)):
        raise Problem(f"第 {chapter['number']} 章已发布或已定稿，请先解除发布锁再修改。")


def set_published_through(project, upto):
    """Validate the entire prefix before changing any lock, including when shrinking it."""
    integer(upto, "截止发布章号", 0, 1000)
    chapters = project["chapters"]
    for number in range(1, upto + 1):
        if number > len(chapters) or chapters[number - 1].get("number") != number:
            raise Problem(f"缺少第 {number} 章，发布章号必须从第 1 章开始连续。")
        if not (chapters[number - 1].get("body") or "").strip():
            raise Problem(f"第 {number} 章没有正文，不能跳过空章锁定前 {upto} 章。")
    timestamp = now()
    for index, c in enumerate(chapters):
        if index < upto:
            c["status"] = "final"
            c["publication"] = {"state":"published", "note":"已发布冻结锁定", "at":timestamp}
        elif is_published_chapter(c):
            c["status"] = "draft"
            # A final-only chapter can have a separate upload/review record.
            if (c.get("publication") or {}).get("state") == "published":
                c["publication"] = {"state":"pending", "note":"", "at":timestamp}


def trial_20k_steps(p, *, guarded=True):
    """Prepare the contiguous opening manuscript for the long-form trial."""
    if short_story.is_story(p):
        raise Problem("短故事请使用整篇审核。")
    written_chs = written_prefix_chapters(p)
    actual_words = sum(count(c["body"]) for c in written_chs)
    if len(written_chs) >= 8 and actual_words >= 20000:
        size = min(10, len(written_chs))
        if not opening_review.has_current_assessment(p, sample_size=size):
            return [("opening_check", size)]
        raise Problem(f"前 {len(written_chs)} 章已有 {actual_words:,} 字，开篇试水已完成。请在作品评估页查看当前申签预审和材料状态。")
    work = book_plan_steps(p, guarded=guarded)
    total = planned_count(p)
    size = max(1800, int(p.get("chapter_size") or 2200))
    needed_words = max(0, 20400 - actual_words)
    needed_more_chs = max(0, (needed_words + size - 1) // size)
    target_ch = min(total, max(8, len(written_chs) + max(1, needed_more_chs), int((20800 + size - 1) // size)))
    if serial_pacing.running(p) and target_ch > len(written_chs):
        work = daily_serial_steps(p, target_ch - len(written_chs), guarded=guarded)
        check = ("opening_check", min(10, target_ch))
        return work if check in work else work + [check]
    stale = set(plot.stale_chapters(p, target_ch)) if guarded else set()
    for c in p["chapters"][:target_ch]:
        if c["number"] in stale:
            work.append(("plot_recheck", c["number"]))
        if not c["body"].strip():
            if not c["outline"].strip():
                work.append(("fill_outline", c["number"]))
            work.append(("write", c["number"]))
    next_ch = len(p["chapters"]) + 1
    while next_ch <= target_ch:
        stop = min(next_ch + 4, target_ch)
        work.append(("outline", stop - next_ch + 1))
        work.extend(("write", n) for n in range(next_ch, stop + 1))
        next_ch = stop + 1
    work.append(("opening_check", min(10,target_ch)))
    return work


def serial_batch_range(p, count_chs):
    total = serial_pacing.limit(p) if serial_pacing.running(p) else planned_count(p)
    start = len(written_prefix_chapters(p)) + 1 if serial_pacing.enabled(p) else next(
        (c["number"] for c in p["chapters"] if not (c.get("body") or "").strip()), len(p["chapters"]) + 1)
    end = min(total, start + max(1, int(count_chs or 2)) - 1)
    # Already written chapters after a gap do not consume the new batch quota.
    for chapter in p["chapters"][start - 1:total]:
        if end == total or chapter["number"] > end:
            break
        if chapter["body"].strip():
            end += 1
    return start, end


def daily_serial_steps(p, count_chs=2, *, guarded=True):
    """Prepare and write each pair before planning the next pair."""
    work = book_plan_steps(p, guarded=guarded)
    flex = serial_pacing.running(p)
    first_unwritten, end_ch = serial_batch_range(p, count_chs)
    if first_unwritten > end_ch:
        if flex:
            if serial_pacing.eligibility(p, end_ch)[0]:
                return work + [(serial_pacing.REVIEW, end_ch)]
            raise Problem(f"已达到弹性连载安全上限 {end_ch} 章，尚未满足自然完结条件。")
        raise Problem("已达到当前计划总章数，如需继续连载请在「作品规格」调高目标字数。")
    if flex and serial_pacing.eligibility(p, first_unwritten - 1)[0] and (
            (p.get("pacing_last_review") or {}).get("chapter") != first_unwritten - 1):
        work.append((serial_pacing.REVIEW, first_unwritten - 1))
    stale = set(plot.stale_chapters(p, min(end_ch, len(p["chapters"])))) if guarded else set()
    work.extend(("plot_recheck", n) for n in sorted(stale) if n < first_unwritten)
    existing = len(p["chapters"])
    loop_start = first_unwritten
    pending_art = p.get("chapter_artifact") or {}
    if (pending_art.get("chapter_number") == first_unwritten
            and pending_art.get("candidate")
            and pending_art.get("status") in {"pending", "rejected"}
            and first_unwritten <= existing
            and p["chapters"][first_unwritten - 1]["outline"].strip()
            and not p["chapters"][first_unwritten - 1]["body"].strip()):
        if first_unwritten in stale:
            work.append(("plot_recheck", first_unwritten))
        work.append(("write", first_unwritten))
        if first_unwritten in (3, 10) and not short_story.is_story(p):
            work.append(("opening_check", first_unwritten))
        loop_start = first_unwritten + 1
    for start in range(loop_start, end_ch + 1, 2):
        stop = min(start + 1, end_ch)
        for n in range(start, min(stop, existing) + 1):
            chapter = p["chapters"][n - 1]
            if not chapter["body"].strip() and not chapter["outline"].strip():
                work.append(("fill_outline", n))
        first_new = max(start, existing + 1)
        if first_new <= stop:
            work.append(("outline", stop - first_new + 1))
        if guarded:
            work.append((serial_stage_review.ACTION, stop))
        for n in range(start, stop + 1):
            if n in stale:
                work.append(("plot_recheck", n))
            if n > existing or not p["chapters"][n - 1]["body"].strip():
                work.append(("write", n))
                if n in (3,10) and not short_story.is_story(p):
                    work.append(("opening_check", n))
    if guarded and not flex and end_ch == planned_count(p):
        work.extend(serial_final_steps(p))
    return work


def serial_final_steps(p):
    return [("ending_audit",planned_count(p)),
            (short_story.ACTION if short_story.is_story(p) else MACRO_REVIEW_STEPS[0],0)]


from review_scope import written_prefix_chapters


def manuscript_complete(p):
    if serial_pacing.running(p):
        return False
    if p.get("is_completed") is False:
        return False
    return len(p["chapters"])==planned_count(p) and bool(p["chapters"]) and all(
        c["body"].strip() for c in p["chapters"])


def manuscript_audit_steps(p):
    if not manuscript_complete(p):
        raise Problem("现稿完本核对需要所有计划章节已有正文。")
    # Re-establish changed facts before judging the ending. A standalone check
    # never authorizes rewriting the saved manuscript or inventing a missing plan.
    stale=plot.stale_chapters(p) if narrative.current_plan(p) else []
    return [("plot_recheck",n) for n in sorted(set(stale))]+[("ending_audit",planned_count(p))]


def finalize_steps(p, deep=False):
    """Review then revise every written chapter; optionally check continuity. Stops at author's call."""
    work = []
    for c in p["chapters"]:
        if not c["body"].strip() or is_published_chapter(c):
            continue
        work.append(("review", c["number"]))
        work.append(("revise", c["number"]))
        if deep:
            work.append(("continuity_check", c["number"]))
    if not work:
        raise Problem("没有可审的正文：章节还是空的，或者都已经定稿。")
    if (not serial_pacing.running(p) and p["chapters"] and len(p["chapters"]) == planned_count(p)
            and all(c["body"].strip() for c in p["chapters"])):
        work.append(("ending_audit", len(p["chapters"])))
    return work


def ending_fingerprint(p):
    # Hash outline + actual chapter prose only (decoupled from plan_audit/status metadata so
    # metadata changes never spuriously invalidate a live ending_audit report).
    policy=required_ending_rule(p)
    return digest((policy+"\\0" if policy else "") + boxed(master_outline(p)) + "\\0" + "\\0".join(
        digest(c["body"]) for c in p["chapters"]))


def ending_report_state(p):
    """Single source of truth for ending_audit state: none / stale / passed / needs_revision / needs_verification."""
    a = p.get("ending_audit") or {}
    status = str(a.get("status") or "").strip()
    if not status:
        return "none"
    if a.get("fingerprint") != ending_fingerprint(p):
        return "stale"
    return status


def ending_accepted(p):
    if ending_report_state(p) != "passed":
        return False
    a = p.get("ending_audit") or {}
    try:
        return narrative.validate_ending(p,a)["status"]=="passed"
    except ValueError:
        return False


def legacy_manuscript_scope(p):
    audit = p.get("ending_audit") or {}
    revision = p.get("edit_revision") or {}
    return (not audit.get("scope") and revision.get("status") == "done"
            and revision.get("impact_tier") == "T1" and not revision.get("finish_after_revision")
            and not revision.get("plan_structure_changed")
            and bool(revision.get("approved_at") and revision.get("finished_at") and audit.get("at"))
            and revision["approved_at"] <= audit["at"] <= revision["finished_at"])


def preserve_legacy_manuscript_scope(p):
    if legacy_manuscript_scope(p) and ending_accepted(p):
        p["ending_audit"]["scope"] = "saved_manuscript"
        return True
    return False


def completion_status(p):
    if sum(bool(c["body"].strip()) for c in p["chapters"])<planned_count(p):
        return "正文未齐"
    state = ending_report_state(p)
    a = p.get("ending_audit") or {}
    if state == "needs_revision":
        return "正文已齐 · 待修订"
    if state == "needs_verification":
        return "正文已齐 · 待核实"
    if state == "stale":
        return "正文已齐 · 终审待复核"
    accepted = state == "passed" and ending_accepted(p)
    if accepted and (a.get("scope") == "saved_manuscript" or legacy_manuscript_scope(p)):
        return "验收完成（按现稿核对完本，逐章验收另计）"
    if not accepted or not narrative.current_plan(p) or plot.stale_chapters(p):
        return "正文已齐 · 待复核"
    return "验收完成（模型判断，仍可能漏检）"


def relevant_volumes(p, start, end, *, details=True):
    active = serial_pacing.volume_at(p, start) if serial_pacing.running(p) else {}
    if active:
        return [volume_material(active, clip, 3500, 2600, details=details)]
    return [volume_material(v, clip, 3500, 2600, details=details and v["start"] <= start <= v["end"])
            for v in master_outline(p)["volumes"] if v["start"] <= end and v["end"] >= start]


def outline_steps(p, add):
    start, stop = len(p["chapters"]) + 1, len(p["chapters"]) + add
    work = []
    while start <= stop:
        if serial_pacing.running(p):
            end = min(start + 1, stop)
            work.append(("outline", end - start + 1))
            start = end + 1
            continue
        vols = relevant_volumes(p, start, start)
        end = min(start + 9, stop, min((v["end"] for v in vols), default=stop))
        work.append(("outline", end - start + 1))
        start = end + 1
    return work


RANGE_JOBS = {"batch_outline", "batch_write", "batch_review", "batch_revise", "batch_cast"}
BODY_ACTIONS = {"write", "redraft", "revise", "polish", "compress"}
DURABLE_DRAFT_ACTIONS = {"write", "redraft", "revise"}
BOOK_ACTIONS = {"autobook","plan_only","edit_book","trial_20k",*SERIAL_JOBS}
DRAFT_REPAIR_LIMIT = 2
CHAPTER_WRITE_ACTIONS = BODY_ACTIONS | {"refresh","fill_outline","redraft_outline","plot_recheck"}
CHAPTER_ACTIONS = CHAPTER_WRITE_ACTIONS | {"review","continuity_check","cast_scan","ending_audit"}


def range_steps(p, action, value):
    cs = p["chapters"]
    if not cs and action != "batch_outline":
        raise Problem("目录里还没有章节。")
    limit = planned_count(p) if action == "batch_outline" else len(cs)
    if not isinstance(value, dict):
        raise Problem("请输入要处理的起止章。")
    a = integer(value.get("start"), "起始章", 1, min(limit, 1000))
    b = integer(value.get("end"), "结束章", a, min(limit, 1000))
    if action in {"batch_outline","batch_write"} and b-a+1>10:
        raise Problem("批量写章纲和正文每次最多处理 10 章，请缩小范围。")
    if action == "batch_outline":
        if a > len(cs) + 1:
            raise Problem(f"请先规划第 {len(cs)+1} 章，不能跳过目录中不存在的章节。")
        return ([("fill_outline", c["number"]) for c in cs[a-1:b] if not c["outline"].strip()] +
                outline_steps(p, max(0,b-len(cs))))
    if action == "batch_write":
        if any(not c["body"].strip() for c in cs[:a-1]):
            raise Problem("起始章之前还有空白正文，请从第一处空白章开始。")
        targets = [c for c in cs[a-1:b] if not c["body"].strip() and not is_published_chapter(c)]
        if any(not c["outline"].strip() for c in targets):
            raise Problem("待写章节缺章纲，请先用「批量写章纲」补齐。")
        return [("write", c["number"]) for c in targets]
    if action == "batch_review":
        return [("review", c["number"]) for c in cs[a-1:b]
                if c["body"].strip() and not ai_review_valid(c)]
    if action == "batch_cast":
        return [("cast_scan", c["number"]) for c in cs[a-1:b]
                if c["body"].strip() and (not indexed(c) or value.get("rescan") is True)]
    return [("revise", c["number"]) for c in cs[a-1:b] if not is_published_chapter(c) and review_valid(c)]


def reorder_after_edit(p, start):
    for number, ch in enumerate(p["chapters"], 1):
        ch["number"] = number
        if number >= start:
            ch["memory_hash"] = ""
            invalidate_reviews(ch)
    invalidate_volume_reviews(p, start)


def latest_deleted_chapters(p):
    trash=p.get("chapter_trash",[])
    if not trash:
        return []
    batch=trash[-1].get("batch")
    start=len(trash)-1
    if batch:
        while start>0 and trash[start-1].get("batch")==batch:
            start-=1
    return [entry["chapter"] for entry in trash[start:]]


ACTIVE_TASK_STATES = {"running", "stopping", "finalizing"}


def interrupted_step(task):
    """Use the next uncommitted step after a crash, including a just-saved chapter."""
    pending = task.get("remaining") or []
    if pending and task.get("state") != "finalizing":
        head = pending[0]
        task.update(step_kind=head["kind"], step_value=head["value"])
        if head["kind"] in CHAPTER_ACTIONS:
            task["chapter_number"] = head["value"]
        else:
            task.pop("chapter_number", None)
    kind = task.get("step_kind")
    n = task.get("step_value") if kind in CHAPTER_ACTIONS else None
    label = {"plot_recheck":"剧情复核", "ending_audit":"完结核对", "submission_audit":"完本签约预审",
             "submission_preflight":"投稿预检", "full_submission_finish":"全书通读",
             "macro_submission_scan":"全书骨架预审", "macro_submission_confirm":"跨章原文核对",
             "revise":"改稿", "write":"写作", "redraft":"另写正文"}.get(kind, "任务")
    where = f"第 {n} 章" if n else ""
    return f"上次任务因程序关闭或重启中断，已保存断点。下一步为{where}{label}。"


def resumable_checkpoint(task):
    return bool(task and task.get("state") != "done" and
                (task.get("remaining") or task.get("finalization_pending") or task.get("state") == "finalizing"))


def sync_checkpoint_revision(project):
    """Storage version follows every commit. Preserve the baseline for queue rebuild checks."""
    task = project.get("task_checkpoint")
    if isinstance(task, dict) and ("id" in task or "revision" in task or "action" in task):
        task = project["task_checkpoint"] = dict(task)
        if "revision" in task:
            task.setdefault("basis_revision", task["revision"])
        task["revision"] = project["revision"]


class Library:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()

    def file(self, pid):
        if not isinstance(pid, str) or not re.fullmatch("[a-f0-9]{32}", pid):
            raise Problem("项目编号无效。")
        return self.path / (pid + ".json")

    def read(self, pid):
        from project_privacy import load_record
        with self.lock:
            try:
                p = load_record(self.file(pid).read_text(encoding="utf-8-sig"))
                for c in p.get("chapters", []):
                    c.setdefault("uid", uuid.uuid5(uuid.UUID(pid), f"legacy-chapter-{c['number']}").hex)
                for index, row in enumerate(p.get("chapter_trash", [])):
                    row["chapter"].setdefault("uid", uuid.uuid5(uuid.UUID(pid), f"legacy-trash-{index}").hex)
                return p
            except FileNotFoundError:
                raise Problem("没有找到这个项目。") from None

    def save(self, p, *, expected_revision=None):
        from project_privacy import dump_record
        with self.lock, project_lock(self.file(p["id"])):
            path = self.file(p["id"])
            self.path.mkdir(parents=True, exist_ok=True)
            if expected_revision is not None and path.exists():
                on_disk=json.loads(path.read_text(encoding="utf-8"))
                if on_disk["revision"]!=expected_revision:
                    raise Problem("保存期间作品被另一个窗口修改，本次候选未覆盖新内容，请从断点继续。")
            if "chapters" in p and path.is_file():
                backup = self.versions_path(p["id"]) / (now()[:10] + "-自动.json")
                if not backup.exists():
                    self.checkpoint(p["id"], "自动", filename=backup)
            sync_serial_state(p)
            p["revision"] += 1
            sync_checkpoint_revision(p)
            p["updated"] = now()
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                                 dir=self.path, delete=False) as f:
                    tmp = Path(f.name)
                    serialized, clean = dump_record(p)
                    f.write(serialized)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
                if clean is not p:
                    p.clear()
                    p.update(clean)
            finally:
                if tmp is not None:
                    tmp.unlink(missing_ok=True)
            return p

    def versions_path(self, pid):
        return self.path.parent / "versions" / self.file(pid).stem

    def checkpoint(self, pid, label, *, filename=None):
        from project_privacy import protect_json
        from secret_redaction import redact_text
        with self.lock:
            path = self.versions_path(pid)
            path.mkdir(parents=True, exist_ok=True)
            safe_label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", redact_text(str(label)))[:60]
            dest = Path(filename or path / (now().replace(":", "-") + "-" + uuid.uuid4().hex[:6] + "-" + safe_label + ".json")).resolve()
            if dest.parent != path.resolve() or dest.suffix != ".json":
                raise Problem("作品备份须写入当前作品的备份目录。")
            original = protect_json(self.file(pid).read_text(encoding="utf-8-sig")).encode("utf-8")
            from desktop_state import atomic_bytes
            atomic_bytes(dest, original)
            for old in self.versions(pid)[24:]:
                (path / old).unlink(missing_ok=True)
            return dest.name

    def versions(self, pid):
        with self.lock:
            return [f.name for f in sorted(self.versions_path(pid).glob("*.json"),
                                           key=lambda f: f.stat().st_mtime_ns, reverse=True)]

    def summaries(self):
        with self.lock:
            out = []
            for path in self.path.glob("*.json"):
                if not re.fullmatch("[a-f0-9]{32}", path.stem):
                    continue
                p = self.read(path.stem)
                out.append({k: p[k] for k in ("id", "title", "genre", "updated")} | stats(p) |
                           {"work_type":p.get("work_type","novel")})
            return sorted(out, key=lambda item: item["updated"], reverse=True)


def meter(model, action, result_usage):
    unpriced = model_rates(model) is None
    known = isinstance(result_usage, dict) and any(k in result_usage for k in ("prompt_tokens", "completion_tokens"))
    row = {"model": model, "action": action, "at": now(), "known": known,
           "pricing_unknown": unpriced, "cost_unknown": unpriced or not known}
    if not row["known"]:
        return row

    def tokens(k):
        x = result_usage.get(k)
        return x if type(x) is int and x >= 0 else 0

    prompt, output = tokens("prompt_tokens"), tokens("completion_tokens")
    details = result_usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    hit = min(tokens("prompt_cache_hit_tokens") or (max(0, cached) if type(cached) is int else 0), prompt)
    cost = None if unpriced else estimate_cost_cny(model, result_usage)
    return row | {"input": prompt, "output": output, "cached": hit, "cost": cost,
                  "low": cost, "high": None if unpriced else cost * 2}


# Body output is plain text between markers: no JSON escaping on the largest field.
MARKER_ACTIONS = {"write", "redraft", "revise"}
BODY_MARKERS = ("【正文】", "【摘要】", "【连续性账本】", "【人物状态】")
MARKER_RULES = NARRATIVE_RULES.replace("只输出有效 json 对象；值内的换行应正确转义，不要加 Markdown 围栏。",
                                       "按标记分段输出，正文写成纯文本，不要 JSON、不要 Markdown 围栏。")
MARKER_INSTRUCTION = (
    "\n输出格式（必须严格遵守，四个标记都要出现，顺序不变）：\n"
    "【正文】\n（本章完整正文，纯文本；段与段只换一行，不要转义、不要加引号）\n"
    "【摘要】\n（120–220 字，只写本章已经发生的事实）\n"
    "【连续性账本】\n（1,500 字内，保留未回收伏笔、时间锚、人物位置与知情差异）\n"
    "【人物状态】\n（JSON 数组，没有变化就写 []）")
BODY_ONLY_MARKER_INSTRUCTION = (
    "\n输出格式（纯正文模式：只需输出【正文】标记与完整正文，无需输出摘要、连续性账本或人物状态）：\n"
    "【正文】\n（本章完整正文，纯文本；段与段只换一行，不要转义、不要加引号）")


_MARKER_PATTERNS = (
    ("【正文】", re.compile(r"(?m)^\s*(?:#{1,6}\s*|\*{1,2})?(?:【正文】|\[正文\]|正文\s*[:：]?)(?:\*{1,2})?\s*$")),
    ("【摘要】", re.compile(r"(?m)^\s*(?:#{1,6}\s*|\*{1,2})?(?:【摘要】|\[摘要\]|本章摘要\s*[:：]?|摘要\s*[:：]?)(?:\*{1,2})?\s*$")),
    ("【连续性账本】", re.compile(r"(?m)^\s*(?:#{1,6}\s*|\*{1,2})?(?:【连续性账本】|\[连续性账本\]|连续性账本\s*[:：]?)(?:\*{1,2})?\s*$")),
    ("【人物状态】", re.compile(r"(?m)^\s*(?:#{1,6}\s*|\*{1,2})?(?:【人物状态】|\[人物状态\]|人物状态\s*[:：]?)(?:\*{1,2})?\s*$")),
)


def parse_marked(raw):
    """Read the marker layout tolerantly (handles Markdown/omitted 【正文】/pure prose/fenced JSON)."""
    text = (raw or "").replace("\r\n", "\n").strip()
    if not text:
        return None
    # Strip outer markdown code fence if the entire reply was wrapped in ```text / ```markdown
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3:
            text = "\n".join(lines[1:-1]).strip()

    # 1. Locate markers (exact inline 【...】 OR flexible line-header variants like ### 正文 / **【正文】**)
    hits = {}
    for canonical, pat in _MARKER_PATTERNS:
        m = pat.search(text)
        if m:
            hits[canonical] = (m.start(), m.end())
        else:
            idx = text.find(canonical)
            if idx >= 0:
                hits[canonical] = (idx, idx + len(canonical))

    if hits:
        ordered = sorted(hits.items(), key=lambda kv: kv[1][0])
        parts = {}
        # If 【正文】 was omitted but substantial prose precedes the first marker (e.g. 【摘要】), recover it as body!
        first_start = ordered[0][1][0]
        if "【正文】" not in hits and first_start > 200:
            leading = text[:first_start].strip()
            if count(leading) >= 300:
                parts["【正文】"] = leading
        for index, (marker, (_, content_start)) in enumerate(ordered):
            end = ordered[index + 1][1][0] if index + 1 < len(ordered) else len(text)
            parts[marker] = text[content_start:end].strip()
        body = parts.get("【正文】", "").strip()
        if body:
            events = []
            raw_events = parts.get("【人物状态】", "").strip()
            if raw_events:
                try:
                    parsed_ev = narrative.structured_json(raw_events)
                    events = parsed_ev if isinstance(parsed_ev, list) else []
                except (TypeError, ValueError):
                    events = []
            return {
                "body": body,
                "summary": parts.get("【摘要】", "").strip(),
                "continuity": parts.get("【连续性账本】", "").strip(),
                "character_events": events,
            }

    # 2. Try structured JSON (handles ```json ... ``` fences too)
    try:
        val = narrative.structured_json(text)
        if isinstance(val, dict) and val.get("body"):
            return val
    except (TypeError, ValueError):
        pass

    # 3. Pure prose fallback: if the model wrote a complete chapter (>= 600 chars) without any markers,
    # accept it directly — plot_audit will build the verified summary/facts/threads right after!
    if not text.startswith(("{", "[")) and count(text) >= 600:
        return {"body": text, "summary": "", "continuity": "", "character_events": []}
    return None


def boxed(data):
    return json.dumps(data, ensure_ascii=False)


def clip(s, n):
    # Retain both ends of long notes.
    return s if len(s) <= n else s[: n // 2] + "\n〔中段省略〕\n" + s[-n // 2 :]


def book_context(p):
    launch = p.get("launch", {})
    m = master_outline(p)
    tags = launch.get("tags", [])
    wizard=p.get("wizard_spec") or {}
    replanned=(p.get("shelf_plan_review") or {}).get("status")=="rewritten"
    return {"书名": p["title"], "题材": p["genre"], "预计正文字数": p["goal"],
            "作品标签": tags, "标签使用要求": tag_brief(tags),
            "读者期待与写法":book_writing(p), "作者确认的主时空与场景":wizard.get("setting") or {},
            "作者全书正文限制":prose_rules(p),
            **({"已确认的后续修订方向":p["revision_direction"]} if p.get("revision_direction") else {}),
            "选题约束": clip(p.get("topic_prompt",""), 1200),
            "读者与卖点": clip(launch.get("position", ""), 1300),
            "作品简介与开篇承诺": {"简介":clip(launch.get("pitch",""),1400),"钩子":clip(launch.get("hook",""),850)},
            "锁定角色档案": p.get("role_cards", [])[:20],
            "约计章节数": planned_count(p),
            "全书总纲": {label: clip(m[k], 4600) for k, label in MASTER_FIELDS.items()},
            "原始灵感": clip(p["seed"], 4000),
            **({"立项调整":"按新版梗概、开篇和总纲推进，原始灵感用于保留作者指定的题材、人物和约束。"}
               if replanned else {}),
            "设定": {BIBLE[k]: clip(p["bible"][k], 5800) for k in BIBLE}} | canon_context(p)


def role_cards_for(p, mentions, limit=8):
    """Only send the cards this chapter actually touches, sparing context budget."""
    cards = [c for c in p.get("role_cards", []) if isinstance(c, dict) and c.get("name")]
    score = name_relevance(p, mentions)
    picked = sorted((c for c in cards if score(c["name"])), key=lambda c:score(c["name"]), reverse=True)
    return (picked or cards[:4])[:limit]


def volume_progress(p, no):
    total_ch = planned_count(p)
    active = serial_pacing.volume_at(p, no) if serial_pacing.running(p) else {}
    for v in [active] if active else master_outline(p)["volumes"]:
        if active or v["start"] <= no <= v["end"]:
            done = sum(1 for c in p["chapters"][v["start"] - 1:v["end"]] if c["body"].strip())
            span = max(1, v["end"] - v["start"] + 1)
            pos = no - v["start"] + 1
            ratio = pos / span
            beat = profiles.volume_arc_guidance(p, ratio)
            result = {"卷": v["title"], "本卷章范围": f"{v['start']}-{v['end']}",
                      "本卷进度上限": v.get("budget", ""), "本卷已写章数": done,
                      "本章是卷内第几章": pos, "卷内四幕节拍": beat}
            genre = p.get("genre") or ""
            if (total_ch >= 30 and no / total_ch <= 0.40
                    and any(word in genre for word in ("末世", "末日", "极寒", "天灾", "废土"))
                    and profiles.match_genre_overlay(p)["key"] == "scifi_apocalypse"):
                result["前中段战力与场面天花板"] = (
                    "当前尚处全书前40%进度。保留最终灾变与终局冲突，优先推进生存选择、资源所得、队伍关系和阶段性的安全改善。"
                )
            return result
    return {}


def state_table(p, upto=None, limit=12):
    """Overwrite-style setting table: latest confirmed value per character field wins."""
    upto = len(p["chapters"]) if upto is None else upto
    rows = [{"角色": name, "最后更新章": max(r["chapter"] for r in fields.values())}
            | {CAST_FIELDS[key]: row["value"] for key,row in fields.items()}
            for name,fields in cast_snapshot(p,upto).items()]
    rows.sort(key=lambda r: -r["最后更新章"])
    return rows[:limit]


def chapter_context(p, no, action=None):
    cs = p["chapters"]
    prior = [c for c in cs[:no - 1] if c["body"].strip()]
    pending=set(plot.stale_chapters(p,no-1))
    valid = [c for c in prior if memory_valid(c) and c["number"] not in pending]
    recent = prior[-4:]
    last = prior[-1] if prior else None
    older = [c for c in valid if c not in recent]
    wanted = cs[no - 1]
    mentions=" ".join([candidate_split.effective_outline(wanted),wanted["title"]]+[c["body"][-900:] for c in recent[-2:]])
    ctx = book_context(p) | {
        "锁定角色档案": role_cards_for(p, mentions),
        "本章所属卷": relevant_volumes(p, no, no),
        "本卷进度上限与已写进度": volume_progress(p, no),
        "下章所属卷（仅用于衔接）": relevant_volumes(p, no + 1, no + 1, details=False),
        "全局最近有效连续性账本": clip(valid[-1]["continuity"], 1600) if valid else "",
        "人物状态表（覆盖式，最新一次为准）": state_table(p, no - 1, 12),
        "近期发展": [{"章": c["number"], "标题": c["title"],
                    "摘要": clip(c["summary"], 450) if c in valid
                    else "该章记忆待更新，以下为正文摘录：" + clip(c["body"], 500)} for c in recent],
        "较早剧情摘要": [{"章": c["number"], "摘要": clip(c["summary"], 250)} for c in older[-12:]],
        "上一已写章末尾": last["body"][-2200:] if last else "",
        "本章": {k: wanted[k] for k in ("number", "title")} | {"outline":candidate_split.effective_outline(wanted)},
        "后续章纲，仅用于铺垫": [{k: c[k] for k in ("number", "title")} | {"outline":candidate_split.effective_outline(c)}
                                for c in cs[no:no + 2]],
        "附近的伏笔锚点": anchors_context(p, max(1, no-1), no+2),
        "本章之前已确认的人物状态":cast_prompt_context(p,no-1,mentions),
        "目标正文字符": profiles.SERIAL_CHAPTER_TARGET,
        "预计终章": not serial_pacing.running(p) and no == planned_count(p),
    }
    ctx["已验收剧情证据"] = plot.context(p,no,mentions)
    if action in {"polish", "compress"}:
        # Editing an existing draft only needs the draft and the author's rules.
        keep = ("书名", "本章", "目标正文字符")
        return {k: ctx.get(k) for k in keep}
    ctx["主要角色动态人设卡"] = dynamic_cast_cards(p, no - 1, mentions=mentions, limit=6)
    return ctx


MEMORY_RULES = (
    "summary 用约 120–220 字记录本章已经发生的事实。"
    "continuity 输出截至本章末尾的滚动账本，保留仍有用的旧事实和未回收伏笔，"
    "注明人物位置、动机和知情差异、时间锚、重要物品、伏笔埋下或回收状态。"
    "控制在 1,500 字内，不要把未来计划当作已发生事实。"
)

# Retained in existing candidate signatures; live requests use genre pacing.
LEGACY_HOOK_TASK = (
    "按写作风格和本章追读钩子任务写事件。先安排任务里每个到期旧问题和卷末伏笔的实际结果。"
    "在场景里把旧问题与新行动、新证据或结果直接连起来。只重提旧问题或另外埋一个悬念不算推进。"
    "如果是双钩子章，在场景中另安排一处伏笔的新线索、"
    "行动后果或人物选择，让它和章尾留下两个不同的问题。普通章节只突出一个章尾追问。"
)

def sections(role, rules, inputs=None):
    """Character / input / requirement skeleton; the caller appends the JSON output shape."""
    lines = ["【角色】" + role]
    if inputs:
        lines.append("【输入】" + "、".join(inputs))
    lines.append("【要求】" + rules)
    return "\n".join(lines)


def require_chapter(p, number):
    return p["chapters"][integer(number, "章节", 1, len(p["chapters"])) - 1]


def build_prompt(p, action, count_or_chapter, notes="", *, include_memory=True, serial_length=False):
    male = is_male(p)
    opening_beats = MALE_OPENING_BEATS if male else OPENING_BEATS
    outline_details = (CHAPTER_OUTLINE_DETAILS.replace("付出什么代价", "拿到什么成果")
                       if male else CHAPTER_OUTLINE_DETAILS)
    if action==shelf_originality.CHECK:
        return (shelf_originality.CHECK_MARKER+shelf_originality.AUDIT_GUIDANCE,
                {"待查作品剧情":shelf_originality.ShelfCheck.audit_material(p)},
                {"shelf_similarity":None},2400)
    if action==shelf_originality.REWRITE:
        task,data,shape,limit=build_prompt(p,"master_outline",len(master_outline(p)["volumes"]),
                                           notes,serial_length=serial_length)
        data.update({"待重写的剧情与章纲":shelf_originality.ShelfCheck.audit_material(p),
                     "已核实的相似点":p["shelf_plan_review"]["match"],
                     "已有开篇章号":[c["number"] for c in p["chapters"][:3] if c["outline"].strip()]})
        task=(shelf_originality.REWRITE_MARKER+task
              +"\n按书架对照依据重做同质的冲突起因、人物选择、破局和所得，给出完整新总纲和分卷，不能只换词或改名。"
              "固定既有分卷范围，保留作者要求、书名、主要人物姓名和基本题材。"
              "给出与新结构一致的 premise 梗概和 hook 开篇钩子，并为列出的开篇章号逐章改写章纲；未列章号不输出。"
              "已规划的后续节点保留，只调整与它们的衔接。"+SERIAL_OUTLINE_LENGTH)
        return task,data,shape | {"premise":"符合新剧情的梗概","pitch":profiles.BLURB_GUIDANCE,"hook":"开篇实际发生的冲突或动作",
                                  "opening":[{"number":1,"outline":"完整新章纲"}]},limit+2200
    if action==short_story.ACTION:
        if not (manuscript_complete(p) or p.get("imported_origin") and written_prefix_chapters(p)):
            raise Problem("短故事正文写齐后可进行整篇审核。")
        return short_story.prompt(p)
    if action==serial_stage_review.ACTION:
        return serial_stage_review.prompt(p,count_or_chapter)
    if action==serial_pacing.REVIEW:
        return serial_stage_review.pacing_prompt(p,count_or_chapter)
    if action=="signing_review":
        return commercial_review.signing_prompt(p)
    if action=="opening_check":
        return opening_review.prompt(p, sample_size=count_or_chapter or None)
    if action in MACRO_REVIEW_STEPS:
        return (macro_book_review.prompt(p) if action==MACRO_REVIEW_STEPS[0]
                else macro_book_review.confirm_prompt(p))
    if action=="full_submission_scan":
        return full_book_review.prompt(p,count_or_chapter)
    if action=="submission_audit":
        return submission_review.prompt(p)
    if action=="plan_audit":
        user=narrative.plan_prompt(p)
        task,data=user.split("\n作品资料：\n",1)
        return task,json.loads(data),{},6500
    if action=="complete_master" and timing_patch_only(p):
        return ("只修复交叉验收指出的总纲章次、事件归属或表述冲突。保持已确认的结局、分卷边界、人物和情节。"
                "对照主线和卷内原文，区分相邻事件；同一事件明确写在同一章或范围。"
                "未定的章次可以改成所属卷和先后顺序。按原文字段给出最小的连续文字替换，"
                "每处before必须逐字匹配且在该字段只出现一次，不改其他文字。"
                "若对照原文无法确认章次矛盾，返回空 edits，让交叉验收重新核对原文。 ",
                {"总纲":master_outline(p),"待修订报告":p["plan_audit"],"已写内容":book_context(p).get("锁定角色档案",[]),
                 "可修订卷内字段":["arc","outcome",*VOLUME_DETAILS]} | canon_context(p),
                {"edits":[{"volume":0,"field":"throughline / threads / ending；卷内用arc / outcome",
                           "before":"实际原文","after":"修正后的文字"}]},5000)
    if action in {"master_outline","complete_master"}:
        if not (p["seed"].strip() or any(p["bible"].values()) or p["chapters"] or master_outline(p)["throughline"]):
            raise Problem("请先保存一句梗概、作品设定或已有章节。")
        bounds = completion_bounds(p) if action=="complete_master" else volume_bounds(p, count_or_chapter)
        old = p["chapters"]
        written = [c for c in old if c["body"].strip()]
        picked = {c["number"]: c for c in old[:3] + old[-9:] + written[:2] + written[-9:]}
        has_volumes = bool((master_outline(p).get("volumes") or []))
        ranges = [{"卷": i, "开始章": a, "结束章": b} for i, (a, b) in enumerate(bounds, 1)]
        data = book_context(p) | {
            "固定分卷范围": ranges,
            "已有内容基线": [{
                "章": c["number"], "章名": c["title"], "章纲": clip(c["outline"], 550),
                "已写正文的事实或摘录": clip(plot.effective_chapter_summary(c) if plot.current(p,c["number"]) else c["body"], 550),
            } for c in sorted(picked.values(), key=lambda x: x["number"])],
        }
        if not has_volumes and (lead := (p.get("idea_source") or {}).get("protagonist")):
            data["灵感卡主角（以作者修改后的梗概为准）"]=lead
        task = (f"生成一本书的全书总纲。交代起因、递进、关键转折、{'结局的选择与所得' if male else '结局的选择与代价'}；"
                "必须在 throughline 中明确声明「唯一核心主线（占全书 70% 以上篇幅，严禁双主线五五开摇摆成四不像）」"
                "与「不可替代的核心底牌/信息差/金手指（在前三卷每卷至少兑现 2–3 次，严禁第 1 章提完就沦为背景板）」；"
                "为主要伏笔指出埋设、推进和按卷阶梯式回收的分卷（第 1 卷清开局近忧、中卷清中层暗线、终卷只收核心总账与最终大 BOSS，严禁把 5–6 条暗线全压在最后 1/3 集中爆破），支线要服务并回到唯一主线。")
        task += (f"volumes 必须按上面的固定范围顺序给出正好 {len(bounds)} 项；" if has_volumes else
                 f"volumes 要给正好 {len(bounds)} 项，但各卷章数不必相等：按情节体量自己决定 start 和 end，"
                 "要求从第 1 章开始、后一卷的 start 等于前一卷 end 加一、末卷 end 等于总章数、每卷 8–60 章；")
        task += (f"\n全书总纲各字段分行写。throughline 按故事阶段列出触发事件、主角行动与关键选择、{'所得和可见结果' if male else '代价和可见结果'}，"
                 "说明上一阶段的结果怎样逼出下一阶段。threads 为每条重要支线或伏笔写清对应人物或物件、"
                 "最初线索、如何推进、揭晓条件、回收后的影响和仍须保密的信息。"
                 "ending 写清终局的行动顺序、主角选择与所得、人物及主要关系的最终状态。"
                 "\n每卷的 arc 分行写清承接、卷内目标、加压过程和关键转折，逐个交代事件触发、人物行动和造成的变化。"
                 "outcome 写清本卷兑现了哪件事、卷末人物或局面实际变成什么、哪件事交给下一卷以及哪些秘密仍未揭开。"
                 "章次有正文或作者安排支撑时写明，否则用卷初、中段、转折或卷末和事件先后定位。"
                 "每卷的 budget 写“本卷结束时主线推进到全书的百分之几”，按卷次递增，末卷为 100%；"
                 "前面的卷必须给后面留空间，不许提前打完终局或揭完最大秘密；"
                 + profiles.endgame_guidance(p) +
                 f"最后一卷解决主冲突，说明{'主角做了什么、赢下什么' if male else '主角做了什么、付出什么'}、最后得到什么；"
                 "把题材承诺里的关键关系、对象和伏笔结果写清楚，留出正文篇幅完成收尾。不另开新坑。"
                 "规划中的行动、能力和结果必须符合作者全书正文限制；通用文风偏好与作者硬性规则冲突时以硬性规则为准。"
                 "已写正文是事实，不规划改写或挪动既有章节。")
        if action=="complete_master":
            repair=master_repair_reason(p)
            data["已保存的总纲与分卷（旧计划，不是已发生事实）"]=master_outline(p)
            if repair:
                data["旧规划需要修复的原因"]=repair
                data["逐章已写正文基线"]=[{
                    "章":c["number"],"章名":c["title"],
                    "事实摘要或正文片段":(clip(plot.effective_chapter_summary(c),350) if plot.current(p,c["number"])
                                              else c["body"][:180]+"\n……\n"+c["body"][-180:])}
                    for c in written]
                task += ("这次是修复过时的续写规划，不是只补空白。固定采用提供的分卷范围；"
                         "以当前完结章和固定分卷为准，梗概、作者资料与旧计划里遗留的预测章号不是现行章次。"
                         "未写部分的具体节点只在有明确依据时填章号，否则写所在卷与先后顺序，避免同一事件在主线和分卷各出现一个章号。"
                         "保留作者已定的核心主线、结局意图与全部现有正文，不挪动章节，不重写正文。"
                         "按已有正文的实际进度重排后续卷的情节、卷末结果、进度上限和伏笔章次。"
                         "超出完结章的旧卷情节需合理合并或取舍，把必要的终局兑现移到当前末卷，"
                         "不能只删掉超范围分卷而丢失收尾，也不能把终局又拖到当前完结章之后。"
                         "对已经发生的剧情，只概括实际内容；旧章纲里的计划不等于事实。"
                         "每卷必须重新提供title、arc、outcome、budget，threads写修复后的伏笔计划。"
                         "throughline和ending给出协调后的完整文本，保留核心主线和结局，只调整冲突与失效章次。")
                if rejected_current_plan(p):
                    task += ("以核对报告中点名的事件去比对主线和分卷，优先局部修复。"
                             "不能把同一段里的相邻事件当成一个里程碑。"
                             "卷内事件只写了先后顺序时，明确它与已编号节点的真实关系，清理旁边容易混淆的章号。")
            elif needs_master_expansion(p):
                task += ("\n以已保存的简纲为种子丰满全书总纲与卷纲。锁定书名、核心主线、分卷标题和章次、"
                         "已有伏笔及结局方向。throughline、threads、ending、arc、outcome 只写需追加的细节，"
                         "已有原文会保留，无需复述；已有且足够具体的字段可填空，原来空白的字段直接补齐。"
                         "沿原情节补出各卷的新地图或新圈层、核心对手、爽点玩法、伏笔埋收及卷末跃迁。"
                         "字数目标按原文与新细节合计。")
            else:
                task += "仅补空白的总纲字段、已有卷的空白说明，以及尚未规划的后续卷；不得改写已有内容。"
                if not written and not has_volumes:
                    task += ("这轮只排到分卷与事件先后。主线、卷内叙述和伏笔用所在卷、开端或卷末表达，"
                             "作者未指定的具体章号留到章纲阶段确定。")
        first_start, first_end = bounds[0]
        volume_shape = VOLUME_FIELDS | {"start": first_start, "end": first_end, "budget": "本卷主线进度上限，如 ≤15%"}
        if short_story.is_story(p):
            task=("规划一篇完结的短故事。按已经提供的固定范围返回一个内部结构单元；卷名只是内部索引。"
                  "throughline 按冲突、行动、转折和结果写清因果；threads 写需要回收的线索，ending 写实际结局。"
                  "保留作者已有安排与已写正文，情节规模适应目标字数。"+short_story.GUIDANCE)
            data["叙事视角与形式"] = short_story.guidance(p)
        else:
            task += "\n" + profiles.prompt_profile_brief(p, stage="master_outline")
            task += "\n" + profiles.LONG_MASTER_OUTLINE_GUIDANCE
            volume_shape.update(VOLUME_DETAILS)
            if male:
                volume_shape["beats"] = "四幕推进与爽点节点（起局立威→首次小高潮→中段全面碾压爆点→卷末高潮兑现）"
            task += ("\n长篇每卷逐项填实 preconditions、antagonists、beats、trump_card_uses、thread_ops。"
                     "各字段用分行文字。前置状态承接上卷结果，阻力交代退场条件，四幕各写具体节点。"
                     f"每个节点写谁在什么条件下{'采取行动、赢下什么' if male else '采取行动、付出什么'}、局面怎样改变。"
                     "列出底牌或情感的具体兑现时机，以及伏笔的新埋、推进、最迟回收卷次或章次。")
        data["目标正文字符"] = profiles.SERIAL_CHAPTER_TARGET
        return task, data, dict(MASTER_FIELDS, volumes=[volume_shape]), max(12000, 4000 + 1400 * len(bounds))
    if action == "bible":
        if not p["seed"].strip():
            raise Problem("请先保存一句灵感或故事梗概。")
        shape = dict.fromkeys(BIBLE, "文字")
        task = (f"输出可执行的全书设定。{'给主角必须抓住的机会' if male else '给主角不可兼得的选择'}、推动到结局的因果链，"
                "按预计篇幅划分冲突阶段；人物应有目标、行动成果、知情范围。设定字段全用中文文字。")
        return task, book_context(p), shape, 5200
    if action == "outline":
        n = integer(count_or_chapter, "本批章数", 1, 10)
        start = len(p["chapters"]) + 1
        if serial_pacing.running(p) and start + n - 1 > serial_pacing.limit(p):
            raise Problem("本批章纲超出弹性连载安全上限。")
        if start + n - 1 > 1000:
            raise Problem("单项目最多规划 1,000 章。")
        if not (p["bible"]["arc"].strip() or master_outline(p)["throughline"].strip()):
            raise Problem("请先填写全书总纲或作品设定里的主线。")
        task = (f"仅规划第 {start}–{start+n-1} 章，正好 {n} 章。"
                "按各章所属卷和卷内节拍推进，达到卷终章时兑现卷末结果。"
                "每项 number 必须写真实章号，按升序且连续。安排必要伏笔，避免重复冲突。达到总纲终章时完成结局。"
                "严禁输出范围外的章节，不要提前写下一批；也不要复述上一批已经写过的章纲。"
                + CHAPTER_TITLE_GUIDANCE + CHAPTER_TITLE_VARIETY_GUIDANCE)
        task += ("核对已有章名，避免沿用长前缀或只替换交易物的同一标题句式。"
                 "对照最近正文，已完成的行动不得当成首次发生。重返旧场景须有新的选择、代价或结果。"
                 + outline_details + "\n" + "".join(opening_beats[start-1:min(3,start+n-1)]))
        if serial_length:
            task += SERIAL_OUTLINE_LENGTH + f"按正文目标约 {profiles.SERIAL_CHAPTER_TARGET} 字规划。"
            task += "为每章在 required_events 和 essential_scenes 中逐项列出实际必写内容，和章纲正文一致。"
        previous_outlines = p["chapters"][-10:]
        recent_start = start - 2
        if frequent:=serial_stage_review.repeated_title_actions(previous_outlines):
            task += "近章反复使用了“"+"、".join(frequent)+"”，本批改用本章独有的物件、抉择或其他动作取名。"
        data = book_context(p) | {"上批章纲": [{"章": c["number"], "标题": c["title"],
                "章纲": clip(c["outline"], 1400 if c["number"] >= recent_start else 650)} for c in previous_outlines],
                "已有章名（不可重复）": [clip(c["title"],80) for c in p["chapters"] if c["title"]][-80:],
                "本批所属分卷": relevant_volumes(p, start, start + n - 1)}
        if serial_length and previous_outlines and (handoff:=serial_stage_review.outline_handoff(previous_outlines[-1]["outline"])):
            data["上章留给本章的承接"]=handoff
            task += "先核对「上章留给本章的承接」，满足本批锁定节点后再安排，不重复已经写出的部分。"
        data["作者全书正文限制"]=prose_rules(p)
        data["实际写到的最近正文"]= [{"章":c["number"],"摘录":c["body"][-700:]}
                                     for c in [x for x in p["chapters"] if x["body"].strip()][-3:]]
        if recent := prose_evidence.recent_actions([x for x in p["chapters"] if x.get("body","").strip()]):
            data["近章已发生的行动与结果"] = recent
            task += ("逐项对读最近的结果原句。获胜、交割、接管和初选分别记清发生于哪一场赛事，"
                     "原比赛已完结时，只写后果，新一场须交代不同的名称、资格与目标。")
        data["已确认的人物状态"]=cast_prompt_context(p,start-1,cap=12)
        chapter_paces = [volume_progress(p, number) for number in range(start, start + n)]
        data["各章卷内节拍"] = [{"章": number, **pace} for number, pace in enumerate(chapter_paces, start) if pace]
        pace = chapter_paces[0]
        if pace.get("本卷进度上限") or pace.get("卷内四幕节拍"):
            task += (f"本卷代号「{pace.get('卷','')}」，主线推进上限 {pace.get('本卷进度上限','按分卷')}，"
                     f"本章是卷内第 {pace.get('本章是卷内第几章',1)} 章"
                     + (f"，当前所处节拍：【{pace['卷内四幕节拍']}】" if pace.get("卷内四幕节拍") else "")
                     + "。各章按所列卷内节拍和约束各自推进，卷末结果和终局留在对应阶段兑现。")
        if pace.get("前中段战力与场面天花板"):
            task += "【战力天花板约束】" + pace["前中段战力与场面天花板"]
        if not (p.get("bible") or {}).get("characters", "").strip() and not (p.get("role_cards") or []):
            task += "【配角班底约束】当前常驻配角较少，每批章纲必须安排至少 2–3 名性格鲜明的常驻配角（对手/盟友/技术或情感搭档）与主角产生直接对话与利益拉扯，严禁写单人独角戏。"
        task += "按作者全书正文限制规划能写进正文的场景。\n" + profiles.prompt_profile_brief(p, stage="outline", include_length=not serial_length)
        return task, data, {"chapters": [{"number":start,"title": "标题，无数字章序",
                                          "scene_type": "action/build/clash/emotion/reveal/payoff",
                                          "outline": "分行章纲，包含接入与知情、场景推进、关键选择与结果、伏笔与章尾"}
                                         | (serial_stage_review.CAPACITY_SHAPE if serial_length else {})]}, max(4800, 1200 * n)
    if action == "adapt":
        data = book_context(p) | {"开篇正文摘录": [clip(c["body"], 1800) for c in p["chapters"][:4] if c["body"]],
                                  "前几章章纲": [clip(c["outline"], 700) for c in p["chapters"][:8]]}
        task = ("用现有故事试拆真人竖屏短剧前三集。每集写冲突、分场动作、关键对白、集尾钩子。"
                "指出难拍的桥段和改法。不编造已写事实，不输出剧本全本。")
        return task, data, {"report": "三集试拆与拍摄难点"}, 4500
    ch = require_chapter(p, count_or_chapter)
    if action in BODY_ACTIONS or action == "redraft_outline":
        require_chapter_writable(ch)
    if action=="cast_scan":
        if not ch["body"].strip():
            raise Problem("本章没有正文，不能提取人物状态。")
        chars=p.get("role_cards", [])
        return ("只做人物状态提取，不重写正文。"+CAST_RULES),{
            "本章":{"number":ch["number"],"title":ch["title"]},"本章正文":ch["body"],
            "作者人物名":[x.get("name","") for x in chars],
            "前章已确认人物状态":cast_prompt_context(p,ch["number"]-1,ch["body"]),
        },CAST_SHAPE,4600
    if action=="ending_audit":
        end=planned_count(p)
        if serial_pacing.running(p) or ch["number"]!=end or any(not c["body"].strip() for c in p["chapters"][:end]):
            raise Problem("还有正文未写，不能检查完结。")
        previous=p.get("ending_audit") or {}
        if (ending_report_state(p)!="needs_verification"
                or previous.get("promises_hash")!=digest(narrative.packed(narrative.contract(p)["promises"]))):
            previous=None
        user=narrative.ending_prompt(p,previous=previous)
        task,data=user.split("\n作品资料：\n",1)
        return task,json.loads(data),{},6500
    if action=="revise" and pending_revision(p):
        edit=p["edit_revision"]["changes"].get(ch["uid"],{})
        if edit.get("local_patch"):
            from book_editor import local_patch_prompt

            return local_patch_prompt(p,ch,edit)
    data = chapter_context(p, ch["number"], action)
    if action in {"fill_outline","redraft_outline","review"} | BODY_ACTIONS:
        data.update({"作者全书正文限制":prose_rules(p),"作者本章正文限制":prose_rules(ch)})
    rules_prompt=("按「作者全书正文限制」和「作者本章正文限制」工作。全书和本章禁用词都不可写进正文。"
                  "叙事偏好有冲突时优先本章要求，保持既定故事事实。")
    if action=="length_replan":
        data["目标正文字符"]=profiles.SERIAL_CHAPTER_TARGET
        data["作者全书正文限制"]=prose_rules(p)
        data["作者本章正文限制"]=prose_rules(ch)
        long_form_rules = (profiles.LONG_CHAPTER_OUTLINE_MIN_GUIDANCE + "\n" + profiles.fanqie_serial_beats(p)
                           if not short_story.is_story(p) else "")
        return ("【超长章临时提纲】只给本章一份供重写使用的临时提纲。"+SERIAL_OUTLINE_LENGTH+long_form_rules+
                f"依次列明本章必须发生的事件、{'主角的选择与战果' if male else '主角的选择与代价'}、关键证据和章尾的接续点。"
                "把同一目的下的动作合并，略去重复铺垫与不影响因果的细节。"
                "以已验收事实为准，后续章纲只用于衔接。不要改变已有章号、终局、角色和物件的已知状态。"
                "不要写正文，也不要把需要在本章兑现的情节移到后面。",data,{"outline":"临时写作提纲"},3200)
    if action in {"fill_outline","redraft_outline"}:
        task = ("只补本章的章纲，并衔接前后章节。"
                "若已有正文，只按正文中的实际场景、事实和先后顺序提炼。正文没有交代的细节保持待定，"
                "后续章纲里的事件只用来校对承接。未写的终章按总纲收束故事。")
        if action=="redraft_outline":
            task += "从头拟出本章章纲，避免重复旧章纲的表达；已有正文中的事实以正文为准。"
        if ch["number"] <= 3:
            task += opening_beats[ch["number"]-1]
        if not short_story.is_story(p):
            task += "\n" + profiles.LONG_CHAPTER_OUTLINE_MIN_GUIDANCE
            if not ch["body"].strip():
                task += "\n" + profiles.fanqie_serial_beats(p)
                if recent := prose_evidence.recent_actions(p["chapters"][:ch["number"]-1]):
                    data["近章已发生的行动与结果"] = recent
                    task += "逐项核对结果原句，已完结的比赛、交接和转场不可重来。更换赛事须说明新资格和目标。"
        data["本章已有正文"] = clip(ch["body"], 7500)
        shape={"outline":"分行章纲"}
        if action == "fill_outline" and serial_pacing.needs_new_title(p, ch):
            task += "本章已换卷，旧章名已失效。按新章纲另拟章名，在 outline 同级填写 title。"
            shape["title"] = "新的独立章名，不加章序"
            data["旧名和近十章标题（勿重复）"] = [row["title"] for row in p["chapters"][max(0, ch["number"]-11):ch["number"]]]
            if frequent:=serial_stage_review.repeated_title_actions(p["chapters"][:ch["number"]-1]):
                data["近章重复动词及章次（新章名请避开）"]=frequent
        if serial_length:
            task += SERIAL_OUTLINE_LENGTH + f"按正文目标约 {profiles.SERIAL_CHAPTER_TARGET} 字规划。"
        if serial_length and not ch["body"].strip():
            task += "逐项填写 required_events 和 essential_scenes，和章纲正文一致。"
            shape |= serial_stage_review.CAPACITY_SHAPE
            if ch["number"]>1 and (handoff:=serial_stage_review.outline_handoff(p["chapters"][ch["number"]-2]["outline"])):
                data["上章留给本章的承接"]=handoff
                task += "先核对「上章留给本章的承接」，满足总纲锁定节点后再安排，不重复已经写出的部分。"
        return task+outline_details+"\n"+rules_prompt, data, shape, 2200
    if action in {"write","redraft"}:
        if action=="write" and serial_pacing.running(p) and ch["number"] > serial_pacing.limit(p):
            raise Problem("本章超出弹性连载安全上限。")
        if action=="write" and ch["body"].strip():
            raise Problem("本章已有稿件，自动写作不会覆盖。")
        if action=="redraft" and not ch["body"].strip():
            raise Problem("本章没有旧稿，请先写一版。")
        if not ch["outline"].strip():
            raise Problem(f"第 {ch['number']} 章缺少章纲。")
        if any(not c["body"].strip() for c in p["chapters"][:ch["number"] - 1]):
            raise Problem("请先写完前面的空白章节，避免正文跳章。")
        target=profiles.SERIAL_CHAPTER_TARGET
        data["目标正文字符"]=target
        data.pop("预计正文字数", None)
        novel_serial = serial_length
        prof = profiles.resolve_book_profile(p)
        ch_scene = profiles.infer_scene_type(ch, prof)
        data["本章章型"] = f"{profiles.SCENE_TYPES.get(ch_scene, ch_scene)}({ch_scene})"
        task = sections("你是本书的代笔作者，只对这一章负责，不写全书梗概。",
                        "只写本章的完整正文，不输出章名和分析。用场景推进，展现实际对话和动作，"
                        "结尾落在人物行动的后果。若本章是终章，解决核心冲突，不硬留悬念。"
                        "「人物状态表」优先于连续性账本；表里没有的人物立场和伤势不要臆造。",
                        ["本章章纲", "人物状态表（覆盖式，最新一次为准）", "全局最近有效连续性账本",
                         "本卷进度上限与已写进度", "锁定角色档案", "近期发展", "上一已写章末尾"])
        length = f"正文目标约 {target} 字（标点计入、空白不计）。"
        scope = "动笔前在内部为主冲突、关键对白和章尾分配篇幅，接近目标时自然收束，不输出篇幅规划或字数统计。"
        task += (length +
             "内容必须完整：该写的场景、因果、对白和章尾钩子一个都不能少，结尾不得截断、不得含糊收场。"
              + scope + "避免用重复解释、空洞说教或无意义水字凑篇幅。\n"
              + profiles.prompt_profile_brief(p, ch["number"], ch_scene, stage="write",
                                              include_length=not novel_serial) + "\n")
        if not short_story.is_story(p):
            from serial_guards import variation_instruction
            task += ("按章纲和前文原句核对物件、规格层数、天气和供电状态，转场交代动身与抵达，已发生的事不重演。"
                     "交易先明确谁卖给谁、谁付款、谁收款，交接前后归属须一致。报价、出示卡片、签约与实际扣款分开写。"
                     "逐句区分旁白、心声和对白，冒号后的直接台词也要用成对的中文引号，避免英文残词和半句收尾。"
                     "章名数字与正文事实冲突时沿用已验收的金额、时点和结果，百亿与十亿不可混同，禁止为迁就标题虚构交易。"
                     "采购或升级只选改变决策的代表物，压缩重复清单。让人物用行动和现场回应收尾，"
                     "删去旁白总结、替读者说教和空泛感悟。")
            if ch["number"] <= 3:
                task += ("第一屏让读者看清谁遇上什么麻烦、眼下会失去什么，紧接一个主动选择。"
                         "首章给可见回报，第三章兑现核心卖点，留下由结果引出的新问题。")
            if variation := variation_instruction(p, ch["number"]):
                data["连续阅读纠偏"] = variation
                task += variation
            if recent := prose_evidence.recent_actions(p["chapters"][:ch["number"]-1]):
                data["近章已发生的行动与结果"] = recent
                task += ("逐条对照近章原句。已胜赛事、已交割产业只写后果，新赛事先交代名称和资格差别。"
                         "不要把同一场攻防、传讯或赶路换人重演。改用新的选择、代价和可见结果。"
                         "核对每个人从哪里出发、何时到场，不让在场者无故从远方再次抵达。已损毁物件、"
                         "已耗尽库存不可直接复用。按旧名、既有物主和能力边界写，不添近音替名或未设定的系统。")
            task += ("按动作和说话人分短段，问答各自成段，称呼、命令和没有自称的直接台词也加引号。"
                     "不写章节编号、卷次总结、章尾标签或其他章节标题。")
        if ch["number"] >= 2:
            prev_audit = p["chapters"][ch["number"] - 2].get("plot_audit") or {}
            prev_issues = prev_audit.get("issues") or []
            prev_flags = set(prev_audit.get("texture_flags") or []) | {
                flag for row in prev_issues for flag in (row.get("texture_flags") or [])
            }
            texture_tips = {
                "narration_wall": "【文风纠偏】上章对白占比过低，本章必须写出至少 4 轮角色当场直接对话（使用中文双引号“”），禁止纯旁白武器/设定说明书。",
                "dialogue_starved": "【文风纠偏】上章对白率低于当前章型底线，本章必须安排至少 2 名角色正面交锋或对话拉扯，提高现场对话占比。",
                "opening_dialogue_low": "【开篇纠偏】前章未达到黄金三章对白底线，本章必须以当场交锋对话和动作冲突开场，禁止大段背景独白。",
                "tech_manual_bloat": "【去说明书纠偏】上章技术/参数词汇过密且缺少对话，本章严禁堆砌参数规格，须通过人物争执与实战后果推进。",
                "genre_jargon": "【题材氛围纠偏】上章混入了与本题材/时空违和的现代公文或黑话，本章须严格贴合本书时代语境与人设口吻。",
            }
            for flag in texture_tips:
                if flag in prev_flags:
                    task += texture_tips[flag]
        if not (p.get("bible") or {}).get("characters", "").strip() and not (p.get("role_cards") or []):
            task += "【互动要求】本章必须通过角色当场对话、表情博弈和情绪碰撞推进剧情，严禁写成无人对话的武器/系统说明书。"
        task += ("按「本卷进度上限与已写进度」控制推进：本卷高潮和最终答案只在卷终章兑现，"
                 "本章不要提前解决本卷的主要矛盾，也不要提前点破总纲里的终局。"
                 + profiles.endgame_guidance(p) +
                 "已落入终局状态的人物严禁无故恢复原状。动笔前先内部核对本章目标、行动、结果和行动所需前提。"
                 "以「已验收剧情证据」的当前状态及原句为准，区分角色信念、传闻和客观事实；"
                 f"若人物转移物品、跨地行动、恢复伤势或突破境界，正文必须写出{'成立的过程与依据' if male else '成立的过程与代价'}。"
                 "吸收近期审核中与本章仍相关的节奏、兑现和追读建议，用本章的新事件处理，保持已验收前文的事实。")
        if action=="redraft":
            task += "按章纲另写一稿，改变本章场景切入和叙事表达，保留要接住的事实与伏笔。"
            data["旧稿事实参考"] = clip(ch["body"],6500)
            if ch["number"] < len(p["chapters"]):
                data["下一章开头"] = p["chapters"][ch["number"]]["body"][:1300]
        if ch["number"] <= 3:
            task += ("按书名、简介和章纲兑现本章承诺。正文直接写对话和动作，在场景里交代必要背景。"
                     "本段仅说明本章任务，不要把后续章的情节挤进来。"+opening_beats[ch["number"]-1])
        if "本章追读钩子任务" in data["已验收剧情证据"]:
            task += LEGACY_HOOK_TASK
        if data["预计终章"]:
            task += ("这是全书终章。给最后一次选择留出完整场景，让读者看见主冲突怎么解决、"
                     f"{'主角得到了什么、赢下了什么' if male else '主角得到了什么并承担了什么'}、题材所承诺的关键关系是什么结果。"
                     "写清必要伏笔的结果，以一个已经发生的事实或人物动作收尾，不用待续、新任务或新危机吊住结局。")
        if male:
            task += "\n【男频代价豁免】行动所需前提仅指合理准备与资源消耗，严禁写成主角受伤、失忆、破财、亲友被夺、被俘或被辱。"
            if data["预计终章"]:
                task += "\n" + ending_rule(p)
        fores = active_foreshadow(p, ch["number"])
        if fores:
            data["活跃伏笔（本章若能推进就推进，不要凭空回收）"] = [
                {"描述": f["desc"][:90], "埋于": f.get("planted"), "计划回收": f.get("due")} for f in fores]
        prose_rules_str = profiles.prose_rules_text(p)
        if include_memory:
            task += rules_prompt + prose_rules_str + MEMORY_RULES + CAST_RULES
            return task, data, {"body": "完整正文", "summary": "本章记忆", "continuity": "更新后的连续性账本"} | CAST_SHAPE, 10200
        task += rules_prompt + prose_rules_str
        return task, data, {"body": "完整正文"}, 10200
    if not ch["body"].strip():
        raise Problem("本章还没有正文。")
    data["本章当前正文"] = ch["body"]
    if action in {"polish","compress"}:
        if serial_length and action=="compress":
            raise Problem("连载超长初稿由写作任务基于原稿局部压缩。")
        size = profiles.SERIAL_CHAPTER_BAND[1] if serial_length else p["chapter_size"]
        if action == "compress" and count(ch["body"]) <= size:
            raise Problem(f"本章已经不超过目标 {size:,} 字，无需压缩。")
        now = count(ch["body"])
        instructions = ("只按作者本次要求作局部润色，没点到的段落尽量原样保留。" if action=="polish" else
                        f"当前正文 {now:,} 字。"
                        "做法：先把重复说明、无推进的铺垫、重复对白、可删的比喻和形容词列成删减清单，再按清单改写。")
        prof = profiles.resolve_book_profile(p)
        ch_scene = profiles.infer_scene_type(ch, prof)
        task = ("仅改文字表达，保留剧情事件、证据、角色动机、关系、视角、时间顺序、伏笔和结尾。"
                "内容必须完整：所有场景、关键对白、章尾钩子都要保留，结尾不许删。"
                f"输出完整正文，目标约 {profiles.SERIAL_CHAPTER_TARGET} 字。" + instructions + "\n"
                + profiles.prompt_profile_brief(p, ch["number"], ch_scene, stage="repair", include_length=False) + "\n"
                + rules_prompt + profiles.prose_rules_text(p))
        return task, data, {"body":"编辑后的完整正文"}, min(28000,max(2500,count(ch["body"])*2))
    if action == "continuity_check":
        cs = p["chapters"]
        data = {"本章正文":ch["body"], "当前摘要（可能过时）":ch["summary"],
                "邻章正文": [{"章":c["number"],"正文":clip(c["body"],4500)}
                              for c in cs[max(0,ch["number"]-2):ch["number"]+1] if c is not ch],
                "人物档案":p.get("role_cards", []), "世界与时间线":clip(p["bible"]["world"],3500)}
        return ("只查本章与相邻章节的重复剧情、摘要提前剧透、时间倒退和人物越权知情。"
                "逐项引用具体原句和章号，保留合理倒叙；证据不足标为待核对。不要改写正文或摘要。"), data, {"report":"检查结果"}, 4400
    if action in {"review","revise"} and ch["number"] < len(p["chapters"]):
        data["下一章已写开头（仅核对衔接）"] = p["chapters"][ch["number"]]["body"][:1000]
    if action == "revise":
        edit=(p.get("edit_revision") or {}).get("changes",{}).get(ch["uid"],{}) if pending_revision(p) else {}
        if not edit and not review_valid(ch):
            raise Problem("本章没有与当前正文对应的审阅意见，请先审阅。")
        data["本章审阅意见"] = edit.get("instruction") or review_text(ch)
        prof = profiles.resolve_book_profile(p)
        ch_scene = profiles.infer_scene_type(ch, prof)
        prose_rules_str = profiles.prose_rules_text(p)
        task = ("根据审阅意见作最小必要改动，优先修必须改项。保留未被指出的问题以外的原句、"
                "人物语气、情节事实、伏笔和章尾。复核意见与正文是否相符，可拒绝无依据建议。"
                "已经合适的段落直接保留。输出修订后的完整正文，不能省略未改段落。\n"
                 + profiles.prompt_profile_brief(p, ch["number"], ch_scene, stage="revise",
                                                 include_length=False) + "\n"
                + f"本章目标 {profiles.SERIAL_CHAPTER_TARGET} 字。" + rules_prompt + prose_rules_str
                + (MEMORY_RULES + CAST_RULES if include_memory else ""))
        if "author_review" in ch or edit:
            task += "本章审阅意见已由作者亲自确认，以此为本轮改稿清单，别自行扩大改稿范围。"
        if edit:
            task += ("以上为确认后的全书修订的一部分。本章现有正文可能包含待替换情节。"
                     "执行本章确认的改法，以当前修订总纲为准，保留改动范围之外的已有故事。")
        if edit.get("edit_scope") == "chapter" and edit.get("audit_findings"):
            from book_editor import writing_findings

            data["本章审核意见"] = writing_findings(edit["audit_findings"])
            if edit.get("patch_review_feedback"):
                data["定点修补复核反馈"] = writing_findings(edit["patch_review_feedback"])
        out_shape = ({"body":"修订后完整正文", "summary":"本章记忆", "continuity":"更新后的连续性账本"} | CAST_SHAPE
                     if include_memory else {"body":"修订后完整正文"})
        return task, data, out_shape, 28000
    if action == "refresh":
        return "只根据实际正文更新本章记忆。" + MEMORY_RULES + CAST_RULES, data, {
            "summary": "本章记忆", "continuity": "更新后的账本"} | CAST_SHAPE, 5700
    if action == "review":
        task = sections("你是这本书的责任编辑，只评不改，不重写正文。",
                        "审阅这一章。检查人物是否越权知道信息、时间和物品是否矛盾、是否推动章纲、"
                        "有没有重复或凭空反转；检查空行、套话、人物对白同质、同类动作反复和解释过多。"
                        "每个严重问题引用一小段正文证据并给一个改法。"
                        "按「必须改」「可优化」「检查通过」组织，不假找问题，不重写正文。",
                        ["本章当前正文", "本章", "锁定角色档案", "人物状态表（覆盖式，最新一次为准）", "设定"])
        if ch["number"] <= 3:
            task += "额外检查本章有没有兑现书名与简介所吸引的读者期待，引用具体动作和结果：" + opening_beats[ch["number"]-1]
        task += "对照作者正文限制检查现稿是否违反文风、视角、禁词或内容禁区。"
        return task, data, {"report": "按优先级列出编辑意见"}, 4200
    raise Problem("不支持这个操作。")


def required_str(value, key, limit=18000):
    text = value.get(key) if isinstance(value, dict) else None
    if not isinstance(text, str) or not text.strip() or len(text) > limit:
        label = {"body":"正文","summary":"剧情摘要","continuity":"连续性记录","outline":"章纲",
                 "title":"章名","report":"审阅意见"}.get(key,key)
        raise Problem(f"AI 没有给出可用的{label}。原稿保留，可重试。")
    return text.strip()


def partial_outline(p, parameter, value):
    start = len(p["chapters"]) + 1
    rows = value.get("chapters")
    if not isinstance(rows,list) or len(rows) > parameter:
        return None
    result = []
    for n, row in enumerate(rows,start):
        if not isinstance(row,dict) or type(row.get("number")) is not int or row["number"]!=n:
            break
        try:
            result.append(chapter(n,required_str(row,"title",120),required_str(row,"outline",5000)))
        except Problem:
            break
    return result if 0 < len(result) < parameter else None


def shorten_outlines(rows, request, warn):
    oversized = {row["number"]: row for row in rows
                 if count(row["outline"]) > SERIAL_OUTLINE_REWRITE_THRESHOLD}
    if not oversized:
        return
    lo, hi = SERIAL_OUTLINE_REWRITE_BAND
    task = (f"【精简超长章纲】每份章纲压至 {lo}–{hi} 字。每章保留 1 个核心冲突、1 个当章爽点或结果和 1 个章尾钩子。"
            "保留既定主线、卷内节拍、行动因果、必须兑现的事件、证据和前后章承接。"
            "每章只写一段约 300 字的因果梗概，不列分镜，不复制台词。"
            "合并同一冲突的场次，省去重复铺垫、走位和逐句对白，不新增剧情或调整揭晓顺序。"
            "保留「后续承接（本章不展开）」标记。按章号输出精简后的章纲。")
    shape = {"chapters": [{"number": 1, "outline": "精简后的完整章纲"}]}
    material = {"待精简章纲": [{"number": n, "outline": row["outline"]} for n, row in oversized.items()]}
    try:
        value = request(task, material, shape, max(2400, 800 * len(oversized)))
    except (Problem, ValueError, TypeError):
        value = None  # One refinement attempt. Retain the initial outline if the response is unusable.
    replacements = {}
    if isinstance(value, dict) and isinstance(value.get("chapters"), list):
        for item in value["chapters"]:
            if isinstance(item, dict) and type(item.get("number")) is int and isinstance(item.get("outline"), str):
                replacements[item["number"]] = item["outline"].strip()
    for number, row in oversized.items():
        original = row["outline"]
        shorter = replacements.get(number, "")
        if shorter and not serial_stage_review.outline_handoff(shorter):
            if handoff := serial_stage_review.outline_handoff(original):
                shorter += "\n" + serial_stage_review.HANDOFF_LABEL + handoff
        if lo <= count(shorter) < count(original):
            row["outline"] = shorter
            if row.get("serial_capacity_overload"):
                row["serial_capacity_overload"] = plot.sig(shorter)
        if count(row["outline"]) > hi:
            warn(chapter=number, result_words=count(row["outline"]), max_words=hi)


def master_outline_lengths(plan):
    master_words = sum(count(plan[key]) for key in MASTER_FIELDS)
    volumes = plan["volumes"]
    volume_words = sum(count(volume.get(key, "")) for volume in volumes
                       for key in ("arc", "outcome", *VOLUME_DETAILS))
    return master_words, volume_words / len(volumes) if volumes else 0


def master_outline_too_short(words, volume_avg):
    return words < 600 or volume_avg < 140


def master_needs_detail(plan):
    return (not plan["threads"].strip() or master_outline_too_short(*master_outline_lengths(plan))
            or any(sum(count(v.get(k, "")) for k in ("arc", "outcome", *VOLUME_DETAILS)) < 140
                   for v in plan["volumes"]))


def needs_master_expansion(p):
    if (p.get("master_outline_expanded") or short_story.is_story(p) or planned_count(p) < 20
            or any((c.get("body") or "").strip() for c in p.get("chapters") or [])):
        return False
    plan = master_outline(p)
    return (bool(plan["volumes"] or any(plan[key].strip() for key in MASTER_FIELDS))
            and master_needs_detail(plan))


def append_master_detail(original, extra, limit):
    if not isinstance(extra, str):
        raise Problem("总纲扩写字段格式无效。")
    return field("\n".join(part for part in (original, extra.strip()) if part), "扩写字段", limit)


def merge_master_expansion(p, plan, additions):
    if not isinstance(additions, dict) or not isinstance(additions.get("volumes"), list):
        raise Problem("总纲扩写缺少分卷。")
    rows = additions["volumes"]
    if len(rows) != len(plan["volumes"]) or any(not isinstance(row, dict) for row in rows):
        raise Problem("总纲扩写未按原有卷序逐卷返回。")
    expanded = {key: append_master_detail(plan[key], additions.get(key, ""), 16000) for key in MASTER_FIELDS}
    expanded["volumes"] = []
    for i, (volume, extra) in enumerate(zip(plan["volumes"], rows), 1):
        if extra.get("volume") != i:
            raise Problem("总纲扩写的卷序不匹配。")
        expanded["volumes"].append(volume | {
            key: append_master_detail(volume[key], extra.get(key, ""), 4000) for key in ("arc", "outcome")
        } | {k: append_master_detail(volume.get(k,""), extra[k], 2400) for k in VOLUME_DETAILS if extra.get(k)})
    if plan_last_chapter(expanded) > plan["volumes"][-1]["end"]:
        raise Problem("扩写引用了完结范围以外的章次。")
    if issue := plan_coverage(p, expanded):
        raise Problem(issue)
    return expanded


_CHAPTER_LENGTH_DIRECTIVE = re.compile(
    r"(第\s*\d+\s*章|本章|每章|单章|章均)(?:正文)?"
    r"(?:目标|篇幅|字数|控制|扩写|写到|写至|写|约|为|在|至少|不超过|以内|[：:=\s])*"
    r"\d[\d,，]*(?:\s*[-–—~～至到]\s*\d[\d,，]*)?\s*字"
)
_AUDIT_BAND_IN_NOTE = re.compile(
    r"(?:要求|验收范围|目标区间|成稿须在|需在|目标字数)[\s：:]*"
    r"(?:1[,，]?800\s*[-–—~～至到]\s*3[,，]?600|1[,，]?850\s*[-–—~～至到]\s*2[,，]?(?:550|700))\s*字"
)


def chapter_length_notes(notes, *, target=profiles.SERIAL_CHAPTER_TARGET):
    """Keep legacy chapter instructions from passing a second length target to the writer."""
    length = f"正文目标约 {target} 字"
    single = _CHAPTER_LENGTH_DIRECTIVE.sub(lambda m: f"{m[1]}{length}", notes)
    return _SERIAL_LIMIT_NOTE.sub(length, _AUDIT_BAND_IN_NOTE.sub(length, single))


# Remove length directives in legacy author instructions. Do not alter story facts.
_SERIAL_LIMIT_NOTE = re.compile(
    r"(?:正文|篇幅|字数|成稿|本章|每章|单章|验收|合格|允许|要求|控制|目标|限定|限制|范围|区间|上下限|在|为|须|应|需|约|[：: ])*"
    r"(?:(?:1[,，]?800\s*字?\s*[-–—~～至到]\s*2[,，]?700)|"
    r"(?:上限|下限|最多|最少|最低|最高|不超过|不少于|不得超过|不得低于|至少)\s*[为：: ]*\s*(?:1[,，]?800|2[,，]?700))"
    r"\s*字"
)


def _writer_instructions(data, target):
    """Clean only instructions, never rewrite the manuscript or serialized JSON."""
    clean = dict(data)
    for key in ("作者全书正文限制", "作者本章正文限制", "本章大纲", "本章章纲", "本次补充要求", "选题约束"):
        value = clean.get(key)
        if isinstance(value, dict) and isinstance(value.get("guidance"), str):
            clean[key] = value | {"guidance": chapter_length_notes(value["guidance"], target=target)}
        elif isinstance(value, str):
            clean[key] = chapter_length_notes(value, target=target)
    return clean


def requested_chapter_words(notes, number):
    matches=re.findall(r"(?:第\s*)?(\d{1,4})\s*章\s*[：:=为写到约\s]*(\d[\d,，]{1,7}\d)\s*字",notes)
    for chapter_number, target in reversed(matches):
        if int(chapter_number)==number:
            return min(integer(int(target.replace(",","").replace("，","")),"单章目标字数",500,6000),
                       MAX_GENERATED_CHAPTER_WORDS)
    return None


def chapter_target_words(p, number, notes=""):
    """Compensate per-chapter target upward when cumulative word progress lags behind goal."""
    explicit=requested_chapter_words(notes,number)
    if explicit is not None:
        return explicit
    prof=profiles.resolve_book_profile(p)
    size=min(prof["effective_target"],MAX_GENERATED_CHAPTER_WORDS)
    goal=int(p.get("goal") or 0)
    total=planned_count(p)
    ch_floor=profiles.CHANNEL_PROFILES.get(prof["channel"],{}).get("min_goal",150000) if goal>=100000 else 0
    effective_goal=max(goal,ch_floor) if goal>0 else total*size
    target=min(MAX_GENERATED_CHAPTER_WORDS,int(size*1.04)) if effective_goal>=50000 and size<2500 else size
    written_before=[c for c in p.get("chapters",[])[:max(0,number-1)] if (c.get("body") or "").strip()]
    if total>=6 and written_before:
        actual_so_far=sum(count(c["body"]) for c in written_before)
        expected_so_far=len(written_before)*max(p["chapter_size"],prof["hard_floor"])
        remaining=max(1,total-len(written_before))
        needed_per_ch=(effective_goal-actual_so_far+remaining-1)//remaining
        if needed_per_ch>size:
            if effective_goal>=50000 and actual_so_far<expected_so_far:
                safe_target=max(size,min(MAX_GENERATED_CHAPTER_WORDS,int(needed_per_ch*1.05)))
                target=max(target,safe_target)
            else:
                cushion=40 if effective_goal>=50000 else 0
                target=min(MAX_GENERATED_CHAPTER_WORDS,max(target,needed_per_ch+cushion))
    return min(MAX_GENERATED_CHAPTER_WORDS, max(prof["hard_floor"], profiles.SERIAL_CHAPTER_PLANNING_SIZE, target))


def chapter_word_band(p, number, notes):
    """Preferred band for prose generation; all real books follow unified [0.85x, 1.25x] >= 2000."""
    explicit=requested_chapter_words(notes,number)
    if explicit is not None:
        return (explicit*9+9)//10,min(explicit*11//10,MAX_GENERATED_CHAPTER_WORDS)
    prof=profiles.resolve_book_profile(p)
    base_lo, base_hi = prof["preferred_band"]
    target=chapter_target_words(p,number,notes)
    goal=int(p.get("goal") or 0)
    total=planned_count(p)
    base=min(prof["effective_target"],MAX_GENERATED_CHAPTER_WORDS)
    effective_goal=min(goal,total*max(p["chapter_size"],base)) if p.get("chapter_count_override") and goal>0 else (goal or total*base)
    written_before=[c for c in p.get("chapters",[])[:max(0,number-1)] if (c.get("body") or "").strip()]
    actual_so_far=sum(count(c["body"]) for c in written_before)
    lagging=bool(effective_goal>=50000 and len(written_before)>=1 and actual_so_far<len(written_before)*max(p["chapter_size"],prof["hard_floor"]))
    if lagging:
        remaining=max(1,total-len(written_before))
        needed_per_ch=(effective_goal-actual_so_far+remaining-1)//remaining
        lo=min(target-100,MAX_GENERATED_CHAPTER_WORDS-200,(needed_per_ch*96+99)//100)
        lo=max(base_lo,lo)
    else:
        lo=max(base_lo,prof["hard_floor"])
    hi=min(MAX_GENERATED_CHAPTER_WORDS, base_hi if (base_hi <= 2500 and not lagging) else max(base_hi, target+150))
    return lo,hi


def chapter_acceptance_band(p, number, notes, *, for_repair=False):
    explicit=requested_chapter_words(notes,number)
    if explicit is not None:
        lo,_=chapter_word_band(p,number,notes)
        return lo,MAX_GENERATED_CHAPTER_WORDS
    prof=profiles.resolve_book_profile(p)
    floor=prof["repair_floor"] if for_repair else prof["hard_floor"]
    ceiling=max(MAX_GENERATED_CHAPTER_WORDS, int(prof.get("light_oversize_cap") or MAX_GENERATED_CHAPTER_WORDS))
    return floor,ceiling


def save_assessment(project, action, report):
    """Share evidence and report storage without touching job or interactive state."""
    if action == "opening_check":
        from book_editor import save_opening_review
        save_opening_review(project, report)
    elif action == "submission_audit":
        from review_evidence import record_sources
        record_sources(project, "submission", report)
        project["submission_review"] = dict(report, at=now())
    else:
        raise ValueError(action)


def apply_result(p, action, parameter, value, strict_length=False, *, notes="", for_repair=False, allow_oversize=False,
                 serial_length=False, assessment_material=None):
    if action==short_story.ACTION:
        try:
            return short_story.validate(p,value)
        except ValueError as exc:
            raise Problem(str(exc)) from None
    if action==serial_stage_review.ACTION:
        try:
            return serial_stage_review.validate(serial_stage_review.material(p,parameter),value)
        except ValueError as exc:
            raise Problem(str(exc)) from None
    if action==serial_pacing.REVIEW:
        try:
            return serial_stage_review.validate_pacing(p,parameter,value)
        except ValueError as exc:
            raise Problem(str(exc)) from None
    if action=="signing_review":
        return commercial_review.validate_signing(p,value)
    if action in {"opening_check", "submission_audit"}:
        if assessment_material is None:
            assessment_material = build_prompt(p, action, parameter)[1]
        if action == "opening_check":
            return opening_review.validate(p, value, assessment_material, sample_size=parameter or None)
        return submission_review.validate(p, value, assessment_material)
    if action in MACRO_REVIEW_STEPS:
        try:
            if action==MACRO_REVIEW_STEPS[0]:
                return macro_book_review.validate(p,value,macro_book_review.prompt(p)[1])
            return macro_book_review.validate_confirmation(p,value,macro_book_review.confirm_prompt(p)[1])
        except (ValueError, TypeError) as exc:
            raise Problem(str(exc)) from None
    if action=="full_submission_scan":
        return full_book_review.validate(p,parameter,value,full_book_review.prompt(p,parameter)[1])
    if action in {"plan_audit","ending_audit"}:
        try:
            if action=="plan_audit":
                return narrative.validate_plan(p,value)
            previous=p.get("ending_audit") or {}
            promises=digest(narrative.packed(narrative.contract(p)["promises"]))
            if (previous.get("promises_hash")!=promises or previous.get("fingerprint")!=ending_fingerprint(p)
                    or previous.get("version")!=narrative.VERSION or previous.get("status")=="needs_revision"):
                previous=None
            return narrative.validate_ending(p,value,previous=previous) | {"promises_hash":promises}
        except ValueError as exc:
            raise Problem(str(exc)) from None
    if action in {"master_outline","complete_master"}:
        if action=="complete_master" and timing_patch_only(p):
            result=check_master(master_outline(p))
            edits=value.get("edits")
            if not isinstance(edits,list) or len(edits)>20 or any(not isinstance(row,dict) for row in edits):
                raise Problem("总纲章次补丁缺少有效修改项。")
            for row in edits:
                volume,key=row.get("volume"),row.get("field")
                if isinstance(volume,str) and re.fullmatch(r"\s*\d{1,2}\s*",volume):
                    volume=int(volume)
                if type(volume) is not int or not 0<=volume<=len(result["volumes"]):
                    raise Problem("总纲章次补丁引用了不存在的分卷。")
                target=result["volumes"][volume-1] if volume else result
                if key not in (("arc","outcome",*VOLUME_DETAILS) if volume else ("throughline","threads","ending")):
                    raise Problem("总纲章次补丁字段不正确。")
                before=required_str(row,"before",2400)
                after=required_str(row,"after",2400)
                if key not in target:
                    raise Problem("总纲章次补丁未匹配已有字段。")
                if before==after and before in target[key]:
                    continue
                if target[key].count(before)!=1:
                    raise Problem("总纲章次补丁必须引用唯一的原文位置。")
                target[key]=target[key].replace(before,after,1)
            if issue:=plan_coverage(p,result):
                raise Problem(issue)
            if plan_last_chapter(result) > planned_count(p):
                raise Problem("章次补丁仍引用当前完结章以外的章节。")
            return result
        bounds = completion_bounds(p) if action=="complete_master" else volume_bounds(p, parameter)
        saved=master_outline(p) if action=="complete_master" else dict.fromkeys(MASTER_FIELDS, "") | {"volumes":[]}
        repairing=action=="complete_master" and bool(master_repair_reason(p))
        expanding=action=="complete_master" and not repairing and needs_master_expansion(p)
        seq = value.get("volumes")
        if not isinstance(seq, list) or len(seq) != len(bounds):
            raise Problem(f"总纲需要 {len(bounds)} 卷，AI 实际返回 {len(seq) if isinstance(seq,list) else 0} 卷，原总纲保留。")
        total = serial_pacing.estimate(p) if serial_pacing.enabled(p) else planned_count(p)
        custom = []
        cursor, ok = 1, True
        for v in seq:
            if not isinstance(v, dict):
                ok = False
                break
            a, b = v.get("start"), v.get("end")
            if not isinstance(a, int) or not isinstance(b, int) or a != cursor or b < a or b > total:
                ok = False
                break
            custom.append((a, b))
            cursor = b + 1
        if ok and cursor == total + 1 and not saved["volumes"]:
            bounds = custom
        volumes=[]
        for i,((a,b),v) in enumerate(zip(bounds,seq)):
            old=saved["volumes"][i] if not repairing and i<len(saved["volumes"]) else {}
            if not isinstance(v, dict):
                raise Problem(f"第{i + 1}卷格式无效。")
            volume = {"start": a, "end": b} | {
                k: old.get(k) or required_str(v, k, 120 if k == "title" else 4000) for k in VOLUME_FIELDS}
            if expanding:
                for k in ("arc", "outcome"):
                    if old.get(k):
                        volume[k]=append_master_detail(old[k], v.get(k, ""), 4000)
            volume.update(optional_volume_fields(v | {k: old[k] for k in VOLUME_OPTIONAL if old.get(k)}))
            # Old providers may return only arc/outcome. Reject empty placeholders even in that format.
            if not short_story.is_story(p) and all(volume[k].strip("。 .") in {"待补", "待定", "略", "无", "待完善", ""}
                                                  for k in ("arc", "outcome")):
                raise Problem(f"第{i + 1}卷缺少具体的卷内事件和卷末结果。")
            if not short_story.is_story(p) and any(k in volume for k in VOLUME_DETAILS):
                details = [volume.get(k, "").strip() for k in VOLUME_DETAILS]
                if (any(len(item) < 6 or item in VOLUME_DETAILS.values() for item in details)
                        or sum(map(len, details)) < 60 or len(set(details)) < 3):
                    raise Problem(f"第{i + 1}卷结构化卷纲过简，请填实前置状态、阻力、四幕节点、兑现点和伏笔期限。")
            volumes.append(volume)
        semantic_conflict=repairing and rejected_current_plan(p)
        result={}
        for k in MASTER_FIELDS:
            outdated=any(last>total for _,last in narrative.chapter_windows(saved[k]))
            replace=repairing and (k=="threads" or outdated or semantic_conflict)
            result[k]=required_str(value,k,16000) if replace or not saved[k] else saved[k]
            if expanding and saved[k]:
                result[k]=append_master_detail(saved[k], value.get(k, ""), 16000)
        result["volumes"]=volumes
        if (repairing or expanding) and plan_last_chapter(result) > total:
            raise Problem(f"修复后的伏笔或卷内情节仍引用第{total}章以外的章次，请在当前完结范围内重新安排。")
        issue=plan_coverage(p,result)
        if issue:
            raise Problem("新总纲尚未覆盖当前完结范围，原规划保留："+issue)
        return result
    if action == "bible":
        return {k: required_str(value, k, 16000) for k in BIBLE}
    if action == "outline":
        seq = value.get("chapters")
        if not isinstance(seq, list) or not seq or len(seq) > parameter:
            raise Problem(f"期望 {parameter} 章，AI 实际给出 {len(seq) if isinstance(seq,list) else 0} 章。")
        if len(seq) < parameter:
            # 少给了：先收下这几章，剩下的由任务队列自动补，不让整批作废。
            kept=[chapter(len(p["chapters"]) + i, required_str(x, "title", 120),
                          required_str(x, "outline", 5000),
                          scene_type=(x.get("scene_type", "") if isinstance(x, dict) else ""))
                  for i, x in enumerate(seq, 1)]
            raise LengthFailure(
                f"本次请求 {parameter} 章章纲，AI 只给出 {len(seq)} 章；已收下这 {len(seq)} 章，"
                "剩余章纲自动改为小批量继续补。", kept)
        if any(isinstance(x,dict) and "number" in x and
               (type(x["number"]) is not int or x["number"] != len(p["chapters"])+i)
               for i,x in enumerate(seq,1)):
            raise Problem("AI 给出的章号不连续或与请求不符。已有章纲保留。")
        rows = [chapter(len(p["chapters"]) + i, required_str(x, "title", 120),
                        required_str(x, "outline", 5000),
                        scene_type=(x.get("scene_type", "") if isinstance(x, dict) else ""))
                for i, x in enumerate(seq, 1)]
        signal = value.get("pacing_close_chapter")
        if serial_pacing.running(p) and type(signal) is int:
            for row in rows:
                if row["number"] == signal:
                    row["pacing_close_candidate"] = True
        return rows
    if action in ("adapt", "review", "continuity_check"):
        report=required_str(value,"report")
        if action=="review":
            ch=require_chapter(p,parameter)
            matches=forbidden_matches(p,ch,ch["body"])
            if matches:
                report += "\n\n程序查到的禁用词："+"、".join("「"+x+"」" for x in matches[:12])
        return report
    if action=="cast_scan":
        events=read_model_events(value.get("character_events"),require_chapter(p,parameter)["body"])
        if events is None:
            raise Problem("AI 没有给出带正文原句的角色状态，原记录保留，可重试。")
        return events
    if action in {"fill_outline","redraft_outline","length_replan"}:
        result = {"outline": required_str(value, "outline", 5000)}
        if action=="fill_outline" and serial_pacing.needs_new_title(p, require_chapter(p,parameter)):
            result["title"] = required_str(value, "title", 120)
        return result
    if action=="revise" and pending_revision(p):
        ch=require_chapter(p,parameter)
        edit=p["edit_revision"]["changes"].get(ch["uid"],{})
        if edit.get("local_patch"):
            from book_editor import apply_local_patch

            maximum = patch_acceptance_band(p,parameter)[1] if serial_length and locked_local_patch(p["edit_revision"],edit) else None
            return apply_local_patch(p,ch,edit,value,maximum_words=maximum)
    result = ({} if action in {"polish","compress"} else
              {k: field(value.get(k,""), k, 5000).strip() for k in ("summary", "continuity")})
    if action in BODY_ACTIONS:
        ch=require_chapter(p,parameter)
        prev_ending = p["chapters"][parameter-2]["body"] if parameter >= 2 and parameter - 2 < len(p["chapters"]) else ""
        raw_body = required_str(value, "body", 24000)
        if action in {"write", "redraft", "revise"}:
            from serial_guards import sanitize_chapter_prose
            cleaned_base = clean_chapter_draft(raw_body, ch.get("title", ""), parameter, prev_ending)
            cleaned_base, _ = sanitize_chapter_prose(
                cleaned_base,
                prev_body=prev_ending,
                chapter_no=parameter,
                title=ch.get("title", ""),
                min_words=max(1200, int(p.get("chapter_size", 2200) * 0.72)),
            )
            result["body"] = cleaned_base
        else:
            result["body"] = compact_prose(raw_body)
        matches=forbidden_matches(p,ch,result["body"])
        if matches:
            raise Problem(f"第 {parameter} 章生成稿含禁用词："+ "、".join("「"+x+"」" for x in matches[:6])+"。本次未写入，可重试。")
        old_size = count(ch["body"])
        actual = count(result["body"])
        minimum = (old_size * 65 + 99) // 100 if action=="revise" else max(180, p["chapter_size"]//3)
        maximum = (max(MAX_GENERATED_CHAPTER_WORDS + 2500, 6000) if allow_oversize
                   else MAX_GENERATED_CHAPTER_WORDS if action in {"write","redraft","revise"} else 24000)
        if action=="revise" and not serial_length and old_size>maximum:
            minimum=min(minimum,chapter_word_band(p,parameter,notes)[0])
        if strict_length and not serial_length and not allow_oversize and (action in {"write","redraft","compress"}
                              or action=="revise" and requested_chapter_words(notes,parameter)):
            minimum, maximum = (chapter_word_band(p,parameter,notes) if action=="compress"
                                else chapter_acceptance_band(p,parameter,notes,for_repair=for_repair))
        if action=="polish":
            minimum = max(1, old_size * 85 // 100)
            maximum = max(old_size+150, old_size*115//100)
        if serial_length and action in {"write","redraft","revise","polish","compress"}:
            minimum, maximum = serial_band(p,parameter)
        if actual < minimum or actual > maximum:
            candidate = result["body"] if action in {"write","redraft","revise"} and (
                serial_length or strict_length and actual>maximum) else None
            raise LengthFailure(f"第 {parameter} 章返回 {actual:,} 字；要求 {minimum:,}–{maximum:,} 字。"
                                +("候选稿已保留，可继续处理。" if candidate else "原稿保留，可重试。"),candidate)
    if action in {"write","redraft","revise"} and not (result.get("summary") or "").strip():
        # Only quote actual prose. A plan is never a source of confirmed facts.
        body_now = result.get("body") or require_chapter(p, parameter)["body"]
        head = re.split(r"(?<=[。！？])", body_now.strip(), maxsplit=2)
        brief = (head[0] if head and head[0] else "").strip()
        result["summary"] = ("（正文摘录，待验收）" + brief)[:400]
        result["summary_auto"] = True
    if action in {"write","redraft","revise","refresh"}:
        events=read_model_events(value.get("character_events"),result.get("body",require_chapter(p,parameter)["body"]))
        if events is not None:
            result["cast_events"]=events
            result["cast_body"]=digest(result.get("body",require_chapter(p,parameter)["body"]))
    return result


class Desk:
    def __init__(self, library, provider, *, authorize=None, track_usage=True, strict_length=False,
                 retry_delays=RETRY_DELAYS, plot_checks=True, durable_steps=False, parallel_books=False,
                 submission_checks=False, diagnostics=None, serial_length=False):
        self.library, self.provider = library, provider
        if not isinstance(self.provider,UsageProvider):
            self.provider=UsageProvider(self.provider,library.path.parent/"settings"/"api-usage.jsonl",Problem,diagnostics)
        elif diagnostics is not None and getattr(self.provider,"diagnostics",None) is None:
            self.provider.diagnostics=diagnostics
        self.lock = threading.RLock()
        self._task_state = threading.Condition(self.lock)
        self.finalize_delivery = None
        self._active_review_ops = set()
        self._jobs = {}
        self._latest_project = None
        self.parallel_books = parallel_books
        self.authorize = authorize or (lambda: None)
        self.track_usage = track_usage
        self.strict_length = strict_length
        self.serial_length = serial_length
        self.plot_checks = plot_checks
        self.durable_steps = durable_steps
        self.submission_checks = submission_checks
        self.full_submission_checks = False
        self.diagnostics = diagnostics
        self.retry_delays = tuple(retry_delays)
        if durable_steps:
            self._recover_orphan_tasks()

    def _recover_orphan_tasks(self):
        """Mark leftover 'running' checkpoints from a previous process restart as cleanly interrupted."""
        try:
            books = self.library.summaries()
        except Exception:
            return
        for row in books:
            try:
                read = getattr(self.library, "read_metadata", self.library.read)
                p = read(row["id"])
                cp = p.get("task_checkpoint")
                if not isinstance(cp, dict) or cp.get("state") not in ACTIVE_TASK_STATES:
                    continue
                resume_message = interrupted_step(cp)
                step = cp.get("step_kind")
                ch = cp.get("step_value") if step in CHAPTER_ACTIONS else (cp.get("chapter_step") or {}).get("chapter_number")
                if cp["state"] == "finalizing":
                    cp["finalization_pending"] = True
                stopped = cp["state"] == "stopping"
                cp["state"] = "stopped" if stopped else "interrupted"
                cp["message"] = ("已按暂停请求保留断点。" if stopped else
                                 "最终结算中断，可继续结算。" if cp.get("finalization_pending") else
                                 resume_message)
                cp.setdefault("error_info", task_error_info("user_stopped" if stopped else "interrupted"))
                self._record_job(p, cp, recovering=True)
                if self.diagnostics is not None:
                    self.diagnostics.record(
                        "task_interrupted",
                        project_id=p["id"],
                        task_id=cp.get("id"),
                        job_id=cp.get("id"),trace_id=cp.get("trace_id"),run_id=cp.get("run_id"),
                        step_id=cp.get("step_id"),
                        step=step,
                        chapter=ch if isinstance(ch, int) else None,
                        operation=cp.get("action"),
                        done=cp.get("done"),
                        total=cp.get("total"),
                        code="interrupted",
                        can_resume=resumable_checkpoint(cp),
                    )
            except Exception:
                continue

    @staticmethod
    def _activity(job, phase):
        # Stream events never write SQLite or advance the checkpoint version.
        job.update(heartbeat_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   activity_phase=phase)

    def _bind_step(self,job,pid,action):
        # Also used in review worker threads, which cannot inherit the parent thread's observer.
        self._activity(job, "step_started")
        self.provider.context(job["id"],pid,action,trace_id=job.get("trace_id"),
                              activity=lambda phase: self._activity(job, phase),
                              run_id=job.get("run_id"),step_id=job.get("step_id"))

    def _diagnostic_ids(self,job):
        context = self.provider.diagnostic_context()
        if (isinstance(context,dict) and context.get("step_id") and context["step_id"]==job.get("step_id")
                and context.get("job_id")==job["id"]):
            return context
        return dict(job_id=job["id"],trace_id=job.get("trace_id"),run_id=job.get("run_id"),
                    step_id=job.get("step_id"))

    def _diag(self, job, event, **details):
        if self.diagnostics is None:
            return
        step=job.get("step_kind")
        details.setdefault("step",step)
        details.setdefault("chapter",job.get("step_value") if step in CHAPTER_ACTIONS else None)
        self.diagnostics.record(event,project_id=job["project"],task_id=job["id"],operation=job["action"],
                                done=job["done"],total=job["total"],**(self._diagnostic_ids(job)|details))

    def active(self, pid=None):
        with self.lock:
            jobs = self._jobs.values() if pid is None else (self._jobs.get(pid),)
            return any(job and job["state"] in ACTIVE_TASK_STATES for job in jobs)

    def wait_until_idle(self, pid):
        with self._task_state:
            self._task_state.wait_for(lambda: not self.active(pid))

    def _settle_orphan_auto_patch(self, pid, *, resuming=False):
        """Return the exact revision transition so the caller can retain optimistic locking."""
        with self.lock:
            if self.active(pid):
                return None
            project = self.library.read(pid)
            revision = project.get("edit_revision") or {}
            kind = auto_patch_kind(revision)
            if resuming and bound_auto_patch(project):
                return None
            if not kind or not pending_revision(project) or (project.get("task_checkpoint") or {}).get("finalization_pending"):
                return None
            outstanding = set(revision.get("changes") or {}) - set(revision.get("completed") or [])
            before = project["revision"]
            project.pop("edit_revision")
            try:
                saved = self.library.save(project, expected_revision=before)
            except Problem:
                return None
        if self.diagnostics is not None:
            self.diagnostics.record("auto_patch_settled", project_id=pid, operation=kind, total=len(outstanding))
        return before, saved["revision"]

    def can_edit_chapter(self, pid, number):
        with self.lock:
            if not self.active(pid):
                return True
            job=self._jobs[pid]
            review_steps={*MACRO_REVIEW_STEPS,"submission_audit","submission_preflight","opening_check",
                          "full_submission_scan","full_submission_finish","signing_review","debut_review",short_story.ACTION}
            return (job["action"] not in {"full_submission","macro_submission"}
                    and job.get("step_kind") not in review_steps and not any(
                step["value"]==number and step["kind"] in CHAPTER_ACTIONS for step in job["remaining"])
                    )

    def snapshot_job(self, pid=None):
        with self.lock:
            job=self._jobs.get(pid if pid is not None else self._latest_project)
            return dict(job) if job else None

    @staticmethod
    def current_task(live, checkpoint):
        """A later project commit may have updated an idle task's persisted revision."""
        if live and (live.get("state") in ACTIVE_TASK_STATES or not checkpoint or
                     (live.get("revision") or 0) >= (checkpoint.get("revision") or 0)):
            return live
        return checkpoint

    def active_jobs(self):
        with self.lock:
            return [{"pid":pid,"state":job["state"],"done":job["done"],"total":job["total"],
                     "chapter_number":((job.get("chapter_step") or {}).get("chapter_number") or
                                       (job.get("step_value") if job.get("step_kind") in CHAPTER_ACTIONS else None)),
                      "work_type":job.get("work_type","novel"), "action":job.get("action",""),
                      "step_kind":job.get("step_kind",""), "message":job.get("message","")}
                    for pid,job in self._jobs.items() if job["state"] in ACTIVE_TASK_STATES]

    def assert_idle(self, pid):
        if self.active(pid):
            raise Problem("任务运行时不能修改本书的总纲、设定或章节顺序。可编辑队列外的章节。")

    def check_revision(self, p, body):
        if body.get("revision") != p["revision"]:
            raise Problem("这个项目已经更新。请重新载入，再提交你的修改。")

    def create(self, body):
        if body.get("demo") is True:
            p = novel("凌晨三点的退货单", "都市 · 女性成长", 20000, 2000,
                      "被裁的夜班仓管发现一张签着自己名字的退货单。要找出谁在借她的名义销账，她必须先承认：第一张单子的印章是她借出去的。")
            p["bible"].update({"premise": "一家濒临关停的社区电器仓库，异常退货把夜班仓管卷进旧同事间的债务。",
                               "characters": "姜禾：夜班仓管，记得每一笔货，却不擅长当众开口。\n罗琴：售后组长，曾替姜禾担责。\n卢策：区域主管，急着在月底把亏损平到仓库。",
                               "world": "故事发生在关仓前的七天。仓库只留纸质离线签收单；结算记录保存在售后组。",
                               "arc": "异常退货 → 核对实物与签字 → 当众承认出借印章 → 和罗琴找到原始票据 → 听证现场分开承担责任。",
                               "ending": "姜禾主动放弃以沉默保住调岗的机会，凭退货单水印和旧班表指出真实签收时间。她保住同事的赔偿，却仍要为借章承担责任。",
                               "style": "第三人称限知。对话短，动作有后果。冲突围绕熟人间的债和边界。"})
            p["chapters"] = [chapter(1, "离职单背面", "交接夜，姜禾清点废纸时找到三点十七分的退货单。她拿实物序列号核对，发现这台机器根本不在仓。"),
                             chapter(2, "借出去的章", "罗琴催她交钥匙。姜禾发现印章不配套，想起自己曾在某晚把备用章借给了卢策。两人都无法立即说服对方。"),
                             chapter(3, "剪断封条的人", "姜禾当面要求调取结算联，发现自己的旧同事也被写进了异常记录。她决定暂不签字离职。")]
            return self.library.save(p)
        title = line(body.get("title", ""), "作品名", 80)
        if not title:
            raise Problem("请填写作品名。")
        return self.library.save(novel(title, line(body.get("genre", ""), "题材", 80),
            integer(body.get("goal"), "目标字数", 1000, 2000000),
            integer(body.get("chapter_size"), "章均字数", 500, 6000),
            field(body.get("seed", ""), "故事灵感"),ending_policy="he",flexible=True))

    def edit(self, pid, body):
        settled = self._settle_orphan_auto_patch(pid)
        if settled and body.get("revision") == settled[0]:
            body = body | {"revision": settled[1]}
        with self.lock:
            p = self.library.read(pid)
            section = body.get("section")
            concurrent = section == "chapter" and self.can_edit_chapter(pid,body.get("chapter"))
            if not concurrent and section != "publication":
                self.assert_idle(pid)
            if body.get("revision") != p["revision"]:
                if (not concurrent or not isinstance(body.get("base"),dict) or
                        body.get("uid") != require_chapter(p,body.get("chapter"))["uid"] or
                        body["base"] != chapter_fields(require_chapter(p,body.get("chapter")))):
                    self.check_revision(p,body)
            patch = body.get("patch")
            if not isinstance(patch, dict):
                raise Problem("没有有效的修改。")
            if section == "book":
                p["title"] = line(patch.get("title"), "作品名", 80)
                if not p["title"]:
                    raise Problem("作品名不能为空。")
                p["genre"] = line(patch.get("genre"), "题材", 80)
                p["seed"] = field(patch.get("seed"), "灵感")
                goal = integer(patch.get("goal"), "目标字数", 1000, 2000000)
                size = integer(patch.get("chapter_size"), "章均字数", 500, 6000)
                if (goal,size) != (p["goal"],p["chapter_size"]):
                    p.pop("chapter_count_override",None)
                p["goal"],p["chapter_size"] = goal,size
                if "finish_chapter" in patch:
                    end=patch["finish_chapter"]
                    if end in (None,""):
                        p.pop("chapter_count_override",None)
                    else:
                        end=integer(end,"完结章",1,1000)
                        if end<len(p["chapters"]):
                            raise Problem("完结章不能小于目录已有章数；请先调整目录，不会自动删章。")
                        try:
                            profiles.validate_book_spec(
                                p["title"], p["genre"], p["goal"], p["chapter_size"],
                                channel=p.get("channel",""), seed=p.get("seed",""),
                                chapter_count_override=end, strict_title=False,
                            )
                        except ValueError as exc:
                            raise Problem(str(exc)) from None
                        p["chapter_count_override"]=end
                if "topic_prompt" in patch:
                    p["topic_prompt"] = field(patch.get("topic_prompt"), "选题提示词", 3000)
                bib = patch.get("bible")
                if not isinstance(bib, dict):
                    raise Problem("设定格式无效。")
                p["bible"] = {k: field(bib.get(k), name) for k, name in BIBLE.items()}
            elif section == "new_chapter":
                if len(p["chapters"]) >= 1000:
                    raise Problem("单项目最多 1,000 章。")
                p["chapters"].append(chapter(len(p["chapters"]) + 1, line(patch.get("title", ""), "章名", 120),
                                             field(patch.get("outline", ""), "章纲", 5000)))
            elif section == "adopt_opening":
                if any(c["body"].strip() or is_published_chapter(c) for c in p["chapters"][:3]):
                    raise Problem("前三章已有正文或定稿，请单独另拟本章章纲。")
                if planned_count(p)<3:
                    raise Problem("当前字数规划不足三章，可在分章写作里单独拟章纲。")
                rows=patch.get("opening")
                if not isinstance(rows,list) or len(rows)!=3:
                    raise Problem("前三章章纲必须完整。")
                for i,row in enumerate(rows):
                    title=required_str(row,"title",120)
                    outline=required_str(row,"outline",5000)
                    if i<len(p["chapters"]):
                        c=p["chapters"][i]
                        c.update(previous_outline=c["outline"],outline=outline,title=c["title"] or title)
                    else:
                        p["chapters"].append(chapter(i+1,title,outline))
            elif section == "chapter":
                c = require_chapter(p, body.get("chapter"))
                title = line(patch.get("title"), "章名", 120)
                text = field(patch.get("body"), "正文", 24000)
                status = patch.get("status")
                require_chapter_writable(c, {"title":title, "body":text, "status":status})
                if status not in {"draft", "final"} or (status == "final" and not text.strip()):
                    raise Problem("有正文的章节才能标记为定稿。")
                outline=field(patch.get("outline"), "章纲", 5000)
                current_review=review_text(c)
                fresh_review=field(patch["review"],"审阅意见",24000) if "review" in patch else current_review
                if c["body"] != text:
                    plot.revoke_legacy_freeze(c)
                    c["memory_hash"] = ""
                    c.pop("proposed_edit",None)
                    c.pop("continuity_report",None)
                    invalidate_reviews(c)
                    invalidate_volume_reviews(p, c["number"])
                if c["outline"] != outline:
                    invalidate_reviews(c)
                if "prose_rules" in patch:
                    rules=check_prose_rules(patch["prose_rules"])
                    if prose_rules(c)!=rules:
                        c["review_hash"] = ""
                        c["prose_rules"]=rules
                c.update(title=title,outline=outline,body=text,status=status)
                if fresh_review!=current_review or patch.get("confirm_review") is True:
                    if patch.get("confirm_review") is True and not (fresh_review.strip() and text.strip()):
                        raise Problem("需要填写审阅意见并保存正文，才能确认用于当前稿。")
                    c.update(author_review=fresh_review,author_review_hash=digest(text) if text.strip() else "")
            elif section == "cast_edit":
                c=require_chapter(p,body.get("chapter"))
                row=clean_event(patch | {"value":patch.get("value") or "—"})
                if not row:
                    raise Problem("请填角色、状态类型和 280 字以内的状态。")
                rows=[r for r in c.get("cast_manual",[])
                      if (r["name"],r["field"])!=(row["name"],row["field"])]
                if patch.get("value"):
                    if not c["body"].strip():
                        raise Problem("先写本章正文，再记录这一章末尾的人物状态。")
                    rows.append(row)
                if len(rows)>80:
                    raise Problem("一章最多保留 80 条手动状态。")
                if rows != c.get("cast_manual", []):
                    from book_editor import patch_dependencies, rebase_following_evidence
                    # Manual corrections also participate in the semantic prefix.
                    # Project just those slots for comparison; never write them
                    # into the chapter's independently verified receipts.
                    def manual_export(records):
                        facts = [{"kind":"fact", "holder":"", "subject":r["name"],
                                  "field":CAST_FIELDS[r["field"]], "value":r["value"]} for r in records]
                        return {"body":c["body"],"plot_audit":{"passed":True,"facts":facts}}
                    rebase, affected = patch_dependencies(
                        p, c | manual_export(c.get("cast_manual", [])), manual_export(rows))
                    c["cast_manual"]=rows
                    for n in affected:
                        p["chapters"][n-1]["fact_recheck_required"]=True
                    rebase_following_evidence(p, rebase)
            elif section == "publication":
                numbers = patch.get("numbers")
                status = patch.get("state")
                if not isinstance(numbers,list) or not numbers or status not in PUBLICATION_STATES:
                    raise Problem("请选择章节和有效的发布状态。")
                note = line(patch.get("note",""), "状态备注", 500)
                for n in set(numbers):
                    c = require_chapter(p,n)
                    if status != "pending" and not c["body"].strip():
                        raise Problem(f"第 {n} 章还没有正文。")
                    c["publication"] = {"state":status,"note":note,"at":now()}
            elif section == "anchors":
                rows = patch.get("items")
                if not isinstance(rows,list) or len(rows)>250:
                    raise Problem("一本书最多可维护 250 个伏笔锚点。")
                ids = set(chapter_layout(p)) | {a["uid"] for a in p.get("anchors", [])}
                if any(not isinstance(a,dict) or a.get("uid") not in ids for a in rows):
                    raise Problem("没有找到伏笔对应的章节。")
                checked = [{"uid":a["uid"],"text":line(a.get("text"),"伏笔说明",500)} for a in rows]
                if any(not a["text"] for a in checked):
                    raise Problem("请填写伏笔说明。")
                p["anchors"] = checked
            elif section == "adopt_edit":
                c = require_chapter(p,body.get("chapter"))
                require_chapter_writable(c)
                proposal = c.get("proposed_edit", {})
                if proposal.get("hash")!=digest(c["body"]):
                    raise Problem("审阅稿已失效，请重新生成。")
                text = proposal["body"]
                if forbidden_matches(p,c,text):
                    raise Problem("编辑稿含当前禁用词，请核对要求后重试。")
                if c["body"] != text:
                    plot.revoke_legacy_freeze(c)
                c.update(previous_draft=c["body"],body=text)
                if proposal.get("summary"):
                    c["summary"]=proposal["summary"]
                if proposal.get("continuity"):
                    c["continuity"]=proposal["continuity"]
                c["memory_hash"]=digest(text) if proposal.get("summary") else ""
                c.pop("proposed_edit",None)
                c.pop("continuity_report",None)
                invalidate_reviews(c)
                invalidate_volume_reviews(p, c["number"])
            elif section in {"split_chapter","merge_chapters"}:
                n = body.get("chapter")
                c = require_chapter(p,n)
                old_plan = planned_count(p)
                title = line(patch.get("title"),"章名",120)
                if not title:
                    raise Problem("请填写章名。")
                # Splitting/merging also renumbers all subsequent chapters.
                for affected in p["chapters"][n-1:]:
                    require_chapter_writable(affected)
                if c.get("publication",{}).get("state","pending")!="pending":
                    raise Problem("定稿或已上传的章节须先取消定稿，并核对平台状态后再拆合。")
                if section=="split_chapter":
                    if old_plan >= 1000:
                        raise Problem("拆章后会超过 1,000 章上限。")
                    target = line(patch.get("new_title"),"新章名",120)
                    if not target or title == target:
                        raise Problem("请填写两个不同的章名。")
                    at = patch.get("offset")
                    if at not in split_points(c["body"],p["chapter_size"],count):
                        raise Problem("拆分位置已失效，请重新选择。")
                    self.library.checkpoint(pid, "拆章前")
                    new = chapter(n+1,target) | {"body":c["body"][at:]}
                    plot.revoke_legacy_freeze(c)
                    if c.get("fact_recheck_required"):
                        new["fact_recheck_required"] = True
                    if "prose_rules" in c:
                        new["prose_rules"] = c["prose_rules"].copy()
                    c.update(title=title,body=c["body"][:at])
                    p["chapters"].insert(n,new)
                    remap_volumes(p,n,1,old_plan)
                else:
                    other = require_chapter(p,n+1)
                    if other.get("publication",{}).get("state","pending")!="pending":
                        raise Problem("下一章已定稿或已上传，不能直接合并。")
                    if any(v["end"]==n for v in master_outline(p)["volumes"]):
                        raise Problem("两章处在不同卷。请先在路线总图调整卷边界。")
                    if not c["body"].strip() or not other["body"].strip():
                        raise Problem("两章都要有正文才能合并。")
                    joined = field(c["body"].rstrip()+"\n"+other["body"].lstrip(),"合并后的正文",24000)
                    joined_outline = field("\n".join(filter(None,(c["outline"],other["outline"]))),"合并后的章纲",5000)
                    merged_rules = check_prose_rules({
                        "guidance":"\n".join(dict.fromkeys(filter(None,(prose_rules(c)["guidance"],prose_rules(other)["guidance"])))),
                        "blocked":list(dict.fromkeys(prose_rules(c)["blocked"]+prose_rules(other)["blocked"]))})
                    self.library.checkpoint(pid, "合章前")
                    plot.revoke_legacy_freeze(c)
                    if other.get("legacy_frozen") or other.get("fact_recheck_required"):
                        c["fact_recheck_required"] = True
                    c.update(title=title,body=joined,outline=joined_outline,prose_rules=merged_rules)
                    for a in p.get("anchors", []):
                        if a["uid"]==other["uid"]:
                            a["uid"]=c["uid"]
                    del p["chapters"][n]
                    remap_volumes(p, n+1, -1, old_plan)
                for key in ("previous_draft","proposed_edit","continuity_report","previous_outline"):
                    c.pop(key,None)
                reorder_after_edit(p,n)
            elif section == "use_ai_review":
                c=require_chapter(p,body.get("chapter"))
                if not c.get("review","").strip():
                    raise Problem("本章还没有 AI 审阅原稿。")
                c.pop("author_review",None)
                c.pop("author_review_hash",None)
            elif section == "rename_chapter":
                title = line(patch.get("title"), "章名", 120)
                if not title:
                    raise Problem("章名不能为空。")
                c = require_chapter(p, body.get("chapter"))
                require_chapter_writable(c, {"title":title})
                c["title"] = title
            elif section == "revert_revision":
                c = require_chapter(p, body.get("chapter"))
                require_chapter_writable(c)
                prior = c.pop("previous_draft", None)
                if prior is None:
                    raise Problem("本章没有可恢复的 AI 修改前正文。")
                if c["body"] != prior:
                    plot.revoke_legacy_freeze(c)
                c.update(body=prior, memory_hash="", review_hash="")
                c.pop("proposed_edit",None)
                c.pop("continuity_report",None)
                invalidate_reviews(c)
                invalidate_volume_reviews(p, c["number"])
            elif section == "revert_outline":
                c = require_chapter(p,body.get("chapter"))
                require_chapter_writable(c)
                if "previous_outline" not in c:
                    raise Problem("本章没有可恢复的章纲。")
                c["outline"] = c.pop("previous_outline")
                invalidate_reviews(c)
            elif section in {"delete_chapter", "delete_chapters", "restore_chapter"}:
                trash = p.setdefault("chapter_trash", [])
                if section != "restore_chapter":
                    numbers=[body.get("chapter")] if section=="delete_chapter" else patch.get("numbers")
                    if not isinstance(numbers,list) or not numbers or len(numbers)>len(p["chapters"]):
                        raise Problem("请选择要删除的章节。")
                    picked={integer(n,"章节",1,len(p["chapters"])) for n in numbers}
                    if len(picked)!=len(numbers):
                        raise Problem("删除名单里有重复的章节。")
                    removed=[c for c in p["chapters"] if c["number"] in picked]
                    remaining=[c for c in p["chapters"] if c["number"] not in picked]
                    old_number=min(picked)
                    for affected in p["chapters"][old_number-1:]:
                        require_chapter_writable(affected)
                    changed_order=any(c["number"]>old_number for c in remaining)
                    batch={"batch":uuid.uuid4().hex} if len(removed)>1 else {}
                    self.library.checkpoint(pid, "删章前")
                    deleted_at=now()
                    trash.extend({"chapter":c,"at":deleted_at} | batch for c in removed)
                    p["chapters"]=remaining
                else:
                    removed=latest_deleted_chapters(p)
                    if not removed:
                        raise Problem("没有可恢复的章节。")
                    if len(p["chapters"])+len(removed)>1000:
                        raise Problem("整批恢复会超过单项目 1,000 章的上限。")
                    old_number=min(c["number"] for c in removed)
                    for affected in p["chapters"][old_number-1:]:
                        require_chapter_writable(affected)
                    changed_order = old_number <= len(p["chapters"])
                    for c in sorted(removed,key=lambda ch:ch["number"]):
                        p["chapters"].insert(c["number"]-1,c)
                    del trash[-len(removed):]
                reorder_after_edit(p, old_number)
                if changed_order and p.get("master_outline", {}).get("volumes"):
                    p["master_outline_review"] = True
            else:
                raise Problem("未知的编辑区域。")
            return self.library.save(p, expected_revision=p["revision"])

    def start(self, pid, body):
        self.authorize()
        settled = self._settle_orphan_auto_patch(pid)
        if settled and body.get("revision") == settled[0]:
            body = body | {"revision": settled[1]}
        action = body.get("action")
        if action not in {"bible", "master_outline", "outline", "review", "refresh", "adapt",
                          "batch", "golden", "autobook", "manuscript_audit", "finalize", "redraft_outline", "continuity_check",
                          "cast_scan","ending_audit","final_assessment","full_submission","macro_submission","signing_review","debut_review",
                          "submission_audit","opening_check","submission_preflight",short_story.ACTION} | RANGE_JOBS | BODY_ACTIONS | BOOK_ACTIONS:
            raise Problem("无法识别写作任务。")
        model = body.get("model")
        if not valid_model_id(model):
            raise ProviderConfigError("请选择支持的模型（DeepSeek / Gemini）。")
        thinking = _normalize_thinking_mode(body.get("thinking"))
        notes = field(body.get("notes", ""), "本次补充要求", 3000)
        key = request_key(self.provider)
        with self.lock:
            if self.active(pid if self.parallel_books else None):
                raise Problem("此作品已有 AI 任务在进行。" if self.parallel_books else "已有 AI 任务在进行。")
            p = self.library.read(pid)
            self.check_revision(p, body)
            if pending_revision(p) and not auto_patch_kind(p["edit_revision"]) and action!="edit_book":
                raise Problem("这本修订版还有待执行的改稿，请先完成当前修订。")
            parameter = body.get("value")
            if self.durable_steps and action=="autobook" and manuscript_complete(p) and not narrative.current_plan(p):
                action="manuscript_audit"
            if action == "bible" and any(p["bible"].values()) and body.get("replace") is not True:
                raise Problem("已有设定。请确认是否替换。")
            if action == "master_outline" and any(master_outline(p).values()) and body.get("replace") is not True:
                raise Problem("已有总纲。请确认是否替换。")
            if action in RANGE_JOBS:
                work = range_steps(p,action,parameter)
                if not work:
                    raise Problem({"batch_outline":"所选范围没有缺失的章纲。",
                                   "batch_write":"所选范围没有待写的空白章。",
                                   "batch_review":"所选范围没有需要审阅的正文。",
                                   "batch_revise":"所选范围没有审阅意见可用的草稿，请先批量审阅。",
                                   "batch_cast":"该范围没有待追踪的正文。要重新提取，可勾选「也重新追踪已提取章」。"}[action])
                build_prompt(p,*work[0],notes)
            elif action == "autobook":
                work=completion_steps(p,guarded=self.plot_checks)
                if not work:
                    raise Problem("已写到完结章，终章也已核对。可在「校稿与交付」查看报告。")
            elif action == "trial_20k":
                work=trial_20k_steps(p,guarded=self.plot_checks)
            elif action == "daily_serial":
                work=daily_serial_steps(p,integer(parameter or 2,"日更连载章数",1,20),guarded=self.plot_checks)
            elif action == "finish_work":
                work=(serial_final_steps(p) if manuscript_complete(p) else
                      daily_serial_steps(p,serial_pacing.limit(p) if serial_pacing.running(p) else planned_count(p),
                                         guarded=self.plot_checks))
            elif action == short_story.ACTION and not short_story.is_story(p):
                raise Problem("整篇审核适用于短故事。")
            elif action == "plan_only":
                work=book_plan_steps(p,guarded=self.plot_checks)
            elif action == "edit_book":
                work=book_edit_steps(p)
            elif action == "manuscript_audit":
                work=manuscript_audit_steps(p)
            elif action == "final_assessment":
                if not manuscript_complete(p) or short_story.is_story(p):
                    raise Problem("长篇正文写齐后可运行完本终审。")
                work = [] if ending_accepted(p) else manuscript_audit_steps(p)
                work += [("submission_preflight",0), ("submission_audit",0), ("full_submission_finish",0),
                         *((kind,0) for kind in MACRO_REVIEW_STEPS)]
            elif action == "macro_submission":
                if not written_prefix_chapters(p):
                    raise Problem("请先写完第一章正文。")
                work=[(kind,0) for kind in MACRO_REVIEW_STEPS]
            elif action in {"signing_review","debut_review"}:
                commercial_review.snapshot(p,action.split("_")[0])
                work=[(action,0)]
            elif action == "full_submission":
                if not written_prefix_chapters(p):
                    raise Problem("请先写完第一章正文。")
                work=[("full_submission_finish",0)]
            elif action == "finalize":
                work=finalize_steps(p, body.get("deep") is True)
            elif action in {"batch", "golden"}:
                if action == "golden" and len(p["chapters"]) < 3:
                    raise Problem("先规划前三章章纲，再生成黄金三章。")
                limit = 3 if action == "golden" else integer(parameter, "批次上限", 1, 150)
                pool = p["chapters"][:3] if action == "golden" else p["chapters"]
                numbers = [c["number"] for c in pool if not c["body"].strip()][:limit]
                if not numbers:
                    raise Problem("没有待写的章节，请先添加章纲。")
                for n in numbers:
                    if not p["chapters"][n - 1]["outline"].strip():
                        raise Problem(f"第 {n} 章还没有章纲。")
                work = [("write", n) for n in numbers]
            elif action == "outline":
                limit = integer(parameter, "规划章数", 1, 1000 - len(p["chapters"]))
                work = outline_steps(p, limit)
                build_prompt(p, *work[0], notes)
            else:
                build_prompt(p, action, parameter, notes)
                work = [(action, parameter)]
            return self._launch(p,action,key,model,thinking,notes,work,
                                preview=body.get("preview") is True)

    def _launch(self,p,action,key,model,thinking,notes,work,done=0,preview=False,resume_steps=False):
        if self.serial_length and action=="plan_only" and not preview:
            if pending := shelf_originality.pending_step(p):
                work = [*work,(pending,0)]
        if action=="manuscript_audit":
            notes=("按各章已有摘要或正文摘录、原文证据和最后三章正文核对完本。"
                   "旧总纲及分卷里的计划章次只用来理解题材和原定承诺；预测章次与现稿有别不等于正文矛盾。"
                   "正文没有兑现核心承诺或收束不清时要明确列出章号和原因，证据不足则标待核实。")
        if self.plot_checks and action not in BOOK_ACTIONS:
            # Old drafts are checked in chronological order before becoming
            # authoritative context for any newly generated chapter.
            future=[n for a,n in work if a in {"write","redraft","revise","refresh"}]
            if future:
                checks=[("plot_recheck",n) for n in plot.stale_chapters(p,max(future)-1)]
                work=checks+work
        steps=self._queue_steps(p,work)
        return self._activate_job(p,action,key,model,thinking,notes,steps,done,preview=preview,resume_steps=resume_steps)

    @staticmethod
    def _queue_steps(p,work):
        start=len(p["chapters"])+1
        steps=[]
        pair_end = None
        for name, value in work:
            if name == serial_stage_review.ACTION:
                pair_end = value
                continue
            step = {"kind":name,"value":value}
            if pair_end is not None and name == "write":
                step["prepare_pair"] = pair_end
                pair_end = None
            if name=="outline":
                step["start"] = start
                start += value
            steps.append(step)
        return steps

    def _activate_job(self,p,action,key,model,thinking,notes,steps,done,preview=False,resume_steps=False):
        if steps:
            missing = (plot.stale_chapters(p) if action in {"manuscript_audit","final_assessment"}
                       and narrative.current_plan(p) else ())
            steps = merge_rechecks(steps, missing)
        short = short_story.is_story(p)
        if short and action in {"autobook", "edit_book"}:
            long_reviews = {"submission_preflight", "opening_check", "submission_audit", *MACRO_REVIEW_STEPS}
            if any(s["kind"] in long_reviews for s in steps):
                steps = [s for s in steps if s["kind"] not in long_reviews]
                if not any(s["kind"] == short_story.ACTION for s in steps):
                    steps.append({"kind": short_story.ACTION, "value": 0})
        if (self.submission_checks and not short and action in {"autobook", "trial_20k"} and planned_count(p) > 3
                and not any(step["kind"] == "opening_check" for step in steps)):
            for idx, step in enumerate(steps):
                if step["kind"] == "write" and step["value"] == 3:
                    steps = [*steps[:idx + 1], {"kind": "opening_check", "value": 0}, *steps[idx + 1:]]
                    break
        auto_review=(
            (action=="autobook" or (action=="edit_book" and bool((p.get("edit_revision") or {}).get("finish_after_revision"))))
            and any(step["kind"]=="ending_audit" for step in steps)
        )
        if short and auto_review and not any(step["kind"] == short_story.ACTION for step in steps):
            steps = [*steps, {"kind":short_story.ACTION, "value":0}]
        if self.submission_checks and auto_review and not short and not any(
                step["kind"] in {"submission_audit","submission_preflight",*MACRO_REVIEW_STEPS}
                for step in steps):
            total_planned=planned_count(p)
            if total_planned>=20:
                review_steps=("submission_preflight","opening_check","submission_audit",*MACRO_REVIEW_STEPS)
            else:
                review_steps=("submission_preflight","opening_check","submission_audit")
            steps=[*steps,*({"kind":kind,"value":0} for kind in review_steps)]
        if (self.full_submission_checks and not short and action in {"autobook","edit_book"}
                and (auto_review or any(step["kind"]=="submission_audit" or step["kind"] in MACRO_REVIEW_STEPS
                                        for step in steps))
                and not any(step["kind"]=="full_submission_finish" for step in steps)):
            steps=[*steps,{"kind":"full_submission_finish","value":0}]
        if (not short and auto_review and self.submission_checks and
                any(step["kind"] == "submission_audit" for step in steps)):
            # Formal delivery needs the windows. Run the ledger audit after them.
            steps = [step for step in steps if step["kind"] not in {"full_submission_finish", *MACRO_REVIEW_STEPS}]
            steps.extend({"kind":kind,"value":0} for kind in ("full_submission_finish", *MACRO_REVIEW_STEPS))
        old=p.get("task_checkpoint") or {}
        if not resume_steps:
            if old.get("finalization_pending"):
                raise Problem("请先继续原任务的最终结算。")
            self._resolve_length_stop(p, old, accept_oversize=False, candidate_hash=None)
        upgrading=resume_steps and action=="finish_work" and old.get("action")=="daily_serial"
        same_task=resume_steps and bool(old.get("id")) and (old.get("action")==action or upgrading)
        job = {"id":old["id"] if same_task else uuid.uuid4().hex,"project":p["id"],"action":action,"state":"running",
               "trace_id":(old.get("trace_id") if same_task else None) or uuid.uuid4().hex,
               "run_id":uuid.uuid4().hex,"step_id":uuid.uuid4().hex,
               "done":done,"total":done+len(steps),"revision":p["revision"],"message":"正在准备请求…",
               "work_type":p.get("work_type","novel"),"step_kind":steps[0]["kind"] if steps else "",
               "remaining":steps.copy(),"problems":[],"notes":redact_text(notes),"layout":chapter_layout(p),
               "planned_end":planned_count(p),"retries":0,"preview":bool(preview),
               "saved_at":p["updated"],"progress":stats(p) | {"planned":planned_count(p)}}
        if same_task and old.get("finalization_pending"):
            # No planning, model request, or replay of already committed chapter steps.
            job.update(state="finalizing", finalization_pending=True, message="正在补完最终结算…")
            if "deferred_commercial_stage" in old:
                job["deferred_commercial_stage"] = old["deferred_commercial_stage"]
        if same_task:
            self.provider.restore_task(job["id"],old.get("api_requests",0),old.get("api_cost_cny",0.0))
            if old.get("workflow_trace"):
                job["workflow_trace"]=deepcopy(old["workflow_trace"])
            if upgrading or old.get("finish_after_batch"):
                job["finish_after_batch"]=True
            for counter in ("retries","format_retries","serial_completion_repairs","ending_evidence_retry",
                            "opening_repair_rounds","ending_local_patch_rounds","submission_repair_rounds"):
                if counter in old:
                    job[counter]=old[counter]
        protected=old.get("protected_existing") if same_task else None
        job["protected_existing"]=(protected if isinstance(protected,list) else
                                   [c["uid"] for c in p["chapters"] if c["body"].strip()])
        self._record_job(p,job)
        self._jobs={pid:current for pid,current in self._jobs.items() if current["state"] in ACTIVE_TASK_STATES}
        self._jobs[p["id"]]=job
        self._latest_project=p["id"]
        self._diag(job,"task_resumed" if resume_steps else "task_started",
                   step=steps[0]["kind"] if steps else None,
                   chapter=steps[0]["value"] if steps and steps[0]["kind"] in CHAPTER_ACTIONS else None)
        threading.Thread(target=self._run_bound,args=(job,key,model,thinking,steps,resume_steps),daemon=True).start()
        return dict(job)

    def _run_bound(self,job,*args):
        from llm_gateway import bind_op
        with bind_op(job["run_id"]):
            self.run(job,*args)

    def _record_job(self,p,job,*,recovering=False):
        job.update(revision=p["revision"]+1,saved_at=now())
        if not recovering:
            job["basis_revision"] = job["revision"]
            job.update(api_requests=self.provider.requests_for(job["id"]),
                       api_cost_cny=self.provider.cost_for(job["id"]))
        elif job.get("basis_revision") == p["revision"]:
            job["basis_revision"] = job["revision"]
        self._activity(job, "checkpoint_saved" if job["state"]=="running" else job["state"])
        edit = p.get("edit_revision")
        if edit and (job.get("action") == "edit_book" or auto_patch_kind(edit)) and not recovering:
            job["edit_revision_id"] = edit.setdefault("id", uuid.uuid4().hex)
            edit["task_id"] = job["id"]
        if "chapters" not in p:
            self.library.save_checkpoint(p["id"],p["revision"],job,fields=p)
            return
        job.update(layout=chapter_layout(p),progress=stats(p) | {"planned":planned_count(p)})
        if p.get("edit_revision") and (job["action"] == "edit_book" or auto_patch_kind(p["edit_revision"])):
            job["revision_progress"] = revision_progress(p, job)
        p["task_checkpoint"] = job.copy()
        self.library.save(p,expected_revision=p["revision"])

    def abandon_revision(self, project, args):
        """Caller holds desk.lock. Clear only records bound to both identities."""
        pid = project["id"]
        self.assert_idle(pid)
        edit = project.get("edit_revision") or {}
        edit_id, task_id = args.get("edit_revision_id"), args.get("task_id")
        if (type(args.get("project_revision")) is not int or args["project_revision"] != project["revision"]
                or not pending_revision(project) or not isinstance(edit_id,str) or not edit_id
                or edit.get("id") != edit_id or not isinstance(task_id,str) or not task_id):
            raise Problem("修订身份或作品版本已变动，请刷新后再退出。")
        checkpoint = project.get("task_checkpoint") or {}
        bound = checkpoint.get("edit_revision_id") == edit_id
        if ((edit.get("task_id") or (checkpoint.get("id") if bound else None)) != task_id
                or bound != (checkpoint.get("id") == task_id)):
            raise Problem("修订任务归属不匹配，请刷新后再退出。")
        if bound:
            project.pop("task_checkpoint")
        artifact = project.get("chapter_artifact") or {}
        if artifact.get("edit_revision_id") == edit_id and artifact.get("task_id") == task_id:
            project.setdefault("chapter_artifact_history", []).append(
                artifact | {"archived_at":now(), "status":"superseded", "reason":"已退出当前修订。"})
            project.pop("chapter_artifact")
        edit.update(status="done", abandoned_at=now())
        edit.pop("review",None)
        saved = self.library.save(project, expected_revision=args["project_revision"])
        live = self._jobs.get(pid) or {}
        if live.get("id") == task_id and live.get("edit_revision_id") == edit_id:
            self._jobs.pop(pid)
        return saved

    def saved_task(self,pid):
        with self.lock:
            read = getattr(self.library, "read_metadata", self.library.read)
            saved = self.current_task(self.snapshot_job(pid), read(pid).get("task_checkpoint"))
            if not resumable_checkpoint(saved):
                return None
            return saved

    def retry(self,pid,model,thinking,*,to_finish=False,accept_oversize=False,candidate_hash=None,notes="",
              expected_checkpoint=None,plot_decision=None):
        self.authorize()
        if expected_checkpoint is None:
            self._settle_orphan_auto_patch(pid,resuming=True)
        if not valid_model_id(model):
            raise ProviderConfigError("请选择支持的模型（DeepSeek / Gemini）。")
        with self.lock:
            if self.active(pid if self.parallel_books else None):
                raise Problem("此作品已有 AI 任务在进行。" if self.parallel_books else "已有 AI 任务在进行。")
            p = self.library.read(pid)
            old = p.get("task_checkpoint")
            if expected_checkpoint is not None:
                if not old or expected_checkpoint != (old.get("id"),old.get("action"),p["revision"]):
                    raise Problem("断点已在恢复前变动，未更改原队列。")
                if (not old.get("finalization_pending") and pending_revision(p)
                        and auto_patch_kind(p["edit_revision"]) and not bound_auto_patch(p)):
                    # Apply orphan cleanup only if starting the bound queue commits successfully.
                    p.pop("edit_revision")
            if not resumable_checkpoint(old):
                raise Problem("没有可重试的生成任务。")
            if plot_decision:
                decision, token = plot_decision
                pending = self.pending_plot_candidate(p,old)
                if not pending or token != pending["hash"] or decision not in ("accept","repair"):
                    raise Problem("候选稿或剧情验收意见已变动，请刷新后再选择。")
                artifact = p["chapter_artifact"]
                rejected = require_chapter(p,pending["chapter"])["plot_rejected"]
                artifact.update(status="pending",receipt=rejected["receipt"])
                if decision == "accept":
                    artifact["phase"]="commit"
                    artifact["manual_release"]={"at":now(),"task_id":old["id"],"candidate_hash":token,
                                                "body_hash":digest(rejected["body"]),"reason":rejected.get("reason","")}
                else:
                    artifact.pop("manual_release",None)
                    artifact.update(phase="repair",repair_limit=artifact["repair_rounds"]+DRAFT_REPAIR_LIMIT)
            if old.get("finalization_pending") or old.get("state") == "finalizing":
                if old.get("remaining") or not old.get("id"):
                    raise Problem("最终结算断点不完整，请检查任务队列。")
                if old["action"] == "edit_book" and (not old.get("edit_revision_id") or
                        old["edit_revision_id"] != (p.get("edit_revision") or {}).get("id")):
                    raise Problem("当前修订与结算断点不匹配，请刷新后重试。")
                old["finalization_pending"] = True
                return self._activate_job(p, old["action"], None, model, thinking,
                                          old.get("notes",""), [], old["done"],
                                          preview=old.get("preview",False), resume_steps=True)
            if (p.get("edit_revision") or {}).get("review"):
                raise Problem("请先在修订助手里确认当前章节的修订对照。")
            if to_finish and old["action"] not in SERIAL_JOBS:
                raise Problem("请先继续完成当前任务，再开始一键完本。")
            if to_finish and pending_revision(p) and not auto_patch_kind(p["edit_revision"]):
                raise Problem("请先完成当前修订，再开始一键完本。")
            resume_notes = notes or old.get("notes","")
            self._resolve_length_stop(p,old,accept_oversize=accept_oversize,candidate_hash=candidate_hash,
                                      resume_local=resume_notes == old.get("notes",""))
            if old["action"]=="full_submission":
                if not written_prefix_chapters(p):
                    raise Problem("请先写完第一章正文。")
                cached=full_book_review.progress(p)["batches"]
                return self._launch(p,"full_submission",request_key(self.provider),model,thinking,"",
                                    [("full_submission_finish",0)],done=cached,resume_steps=True)
            if old["action"] == "edit_book" and scoped_dependencies(p.get("edit_revision")):
                # Rebuild an older saved queue from the still-pending targets and
                # explicit dependencies. Legacy all-chapter steps are disposable.
                edit = p["edit_revision"]
                if "dependency_rechecks" not in edit and old.get("basis_revision", old.get("revision")) == p["revision"]:
                    from book_editor import recover_legacy_patch_queue, revision_snapshots

                    baseline = next((snapshot for snapshot in revision_snapshots(self.library, pid)
                                     if snapshot["revision"] == edit.get("source_revision")), None)
                    if baseline:
                        recover_legacy_patch_queue(p, baseline)
                if old.get("layout", chapter_layout(p)) != chapter_layout(p):
                    raise Problem(f"修订断点基线过期，原队列剩余 {len(old['remaining'])} 步。请重新核定修订范围。")
                if (not edit.get("dependency_reasons") and any(s["kind"] == "plot_recheck" for s in old["remaining"])
                        and ("dependency_rechecks" not in edit or edit["dependency_rechecks"])):
                    raise Problem(f"修订已暂停，原队列剩余 {len(old['remaining'])} 步，缺少可验证的入队引文或基线。请重新核定。")
                work = book_edit_steps(p)
                return self._launch(p,"edit_book",request_key(self.provider),model,thinking,"",work,
                                    done=old["done"],resume_steps=True)
            if old["action"] in {"plan_only","edit_book"} and (
                    old.get("basis_revision", old.get("revision"))!=p["revision"] or old.get("layout")!=chapter_layout(p)
                    or old.get("chapter_step",{}).get("status")=="invalidated"):
                kind=old["action"]
                work=book_edit_steps(p) if kind=="edit_book" else book_plan_steps(p,guarded=self.plot_checks)
                return self._launch(p,kind,request_key(self.provider),model,thinking,"",work,resume_steps=True)
            if (self.durable_steps and old["action"]=="autobook" and manuscript_complete(p)
                    and not narrative.current_plan(p)):
                return self._launch(p,"manuscript_audit",request_key(self.provider),model,thinking,"",
                                    manuscript_audit_steps(p))
            if old["action"]=="autobook" and not (
                    self.durable_steps and old.get("basis_revision", old.get("revision"))==p["revision"]
                    and old.get("layout")==chapter_layout(p)
                    and (not self.plot_checks or narrative.current_plan(p))
                    and old.get("chapter_step",{}).get("status")!="invalidated"):
                # Rebuild from durable chapter contents, not stale chapter
                # numbers/volume boundaries captured before a split or edit.
                work=completion_steps(p,guarded=self.plot_checks)
                if not work:
                    raise Problem("现有正文和完结检查已经齐全，无需恢复旧任务。")
                return self._launch(p,"autobook",request_key(self.provider),model,thinking,
                                    resume_notes,work,resume_steps=True)
            if chapter_layout(p) != old.get("layout"):
                raise Problem("章节顺序已改变，请重新选择任务范围，以免写到别章。")
            steps = []
            reuse_plan = old["action"] in BOOK_ACTIONS and narrative.current_plan(p) and not outline_issue(p)
            for step in old["remaining"]:
                if reuse_plan and step["kind"] in {"plan_audit", "complete_master"}:
                    continue
                if (old["action"] in SERIAL_JOBS and step["kind"] == "revise" and not pending_revision(p)):
                    # Auto-patch anchors are gone. Re-audit this chapter before continuing.
                    steps.append({"kind":"plot_recheck", "value":step["value"]})
                    continue
                if step["kind"]=="outline" and step.get("failed") and step["value"]>1:
                    steps.extend({"kind":"outline","value":1,"start":n}
                                 for n in range(step["start"],step["start"]+step["value"]))
                else:
                    steps.append({k:v for k,v in step.items() if k not in {"failed","failure"}})
            if not steps:
                # A plan-only checkpoint may consist entirely of satisfied gates.
                steps = [{"kind":"plan_audit","value":0}]
            if (old["action"] in BOOK_ACTIONS and steps[0]["kind"]=="plan_audit"
                    and rejected_current_plan(p)):
                steps.insert(0,{"kind":"complete_master","value":0})
            if (self.plot_checks and old["action"] in {"autobook", *SERIAL_JOBS} and steps
                    and steps[0]["kind"] in {"write","revise","redraft","plot_recheck"}
                    and not pending_revision(p)):
                stale_before=plot.stale_chapters(p,steps[0]["value"]-1)
                if stale_before:
                    # A later queued recheck is no help to the first blocked chapter.
                    prior = {s["value"]: s for s in steps if s["kind"]=="plot_recheck" and s["value"] in stale_before}
                    steps = [prior.get(n, {"kind":"plot_recheck","value":n}) for n in stale_before] + [
                        s for s in steps if s["kind"]!="plot_recheck" or s["value"] not in prior]
            action="finish_work" if to_finish else old["action"]
            return self._activate_job(p,action,request_key(self.provider),model,thinking,
                                      resume_notes,steps,old["done"],preview=old.get("preview",False),
                                      resume_steps=True)

    def stop(self, pid, *, cancel_request=False):
        with self.lock:
            job=self._jobs.get(pid)
            if job and job["state"] == "running":
                from llm_gateway import cancel_op
                message = "正在取消当前请求，等待断点保存。" if cancel_request else "正在停止：本次请求完成后不再发下一章。"
                if self.durable_steps and job.get("run_id"):
                    latest = self._current_step_project(job, metadata_only=True)
                    stopping = latest["task_checkpoint"] | {"state":"stopping", "message":message}
                    self._record_job(latest, stopping)
                    job.update(revision=stopping["revision"], saved_at=stopping["saved_at"])
                job.update(state="stopping", message=message)
                self._activity(job,"stopping")
                self._task_state.notify_all()
                if job["id"] in self._active_review_ops:
                    cancel_op(job["id"])
                if cancel_request and job.get("run_id"):
                    cancel_op(job["run_id"])
            return self.snapshot_job(pid)

    @staticmethod
    def _chapter_input(p, action, number, notes, preview):
        chapter = require_chapter(p, number)
        return plot.sig(plot.packed({
            "version": 1, "project": p["id"], "uid": chapter["uid"], "number": number,
            "action": action, "status": chapter["status"], "body": plot.sig(chapter["body"]),
            "plan": plot.plan_hash(p, number), "dependencies": plot.dependency_hash(p, number),
            "prompt": build_prompt(p, action, number, notes), "notes": notes,
            "preview": preview, "audit_version": plot.VERSION,
        }))

    @staticmethod
    def _show_chapter_step(job, artifact):
        job["chapter_step"] = {k: artifact[k] for k in
                               ("chapter_uid", "chapter_number", "phase", "status", "repair_rounds")}
        job["chapter_step"].update(candidate_saved=bool(artifact.get("candidate")),
                                   review_saved=bool(artifact.get("receipt")))

    def _current_step_project(self, job, *, metadata_only=False):
        read = getattr(self.library, "read_checkpoint_metadata", self.library.read) if metadata_only else self.library.read
        latest = read(job["project"])
        saved = latest.get("task_checkpoint") or {}
        if saved.get("id") != job["id"] or (job.get("run_id") and saved.get("run_id") != job["run_id"]):
            raise Problem("这本书已有其他任务接管，本次生成未覆盖项目。")
        return latest

    def _widen_failed_patch(self, job, latest, source, number, edits, rejected, artifact, notes):
        from book_editor import PATCH_LABELS, escalate_audit_patch, patch_edit_scope

        chapter = require_chapter(latest, number)
        original = require_chapter(source, number)
        revision = latest.get("edit_revision") or {}
        if (is_published_chapter(chapter) or chapter["uid"] != original["uid"] or chapter["body"] != original["body"]
                or not pending_revision(latest) or (revision.get("changes") or {}).get(chapter["uid"]) != edits
                or not can_escalate_audit_patch(revision, edits)
                or (not self._matches_chapter_step(latest, artifact, notes, job["preview"]) if artifact is not None
                    else latest["revision"] != source["revision"])):
            return None
        widened = escalate_audit_patch(chapter, edits, rejected)
        if widened is None:
            return None
        before, after = patch_edit_scope(edits), patch_edit_scope(widened)
        detail = f"第 {number} 章修补范围不足，已从{PATCH_LABELS[before]}自动升档到{PATCH_LABELS.get(after, '整章轻修')}。"
        if not revision.get("patch_escalation_snapshot"):
            revision["patch_escalation_snapshot"] = self.library.checkpoint(latest["id"], "定点修补自动升档前")
        widened["patch_escalations"] = [*edits.get("patch_escalations", ()), {"from":before, "to":after, "detail":detail}]
        revision["assessment_patch"] = True
        revision["changes"][chapter["uid"]] = widened
        chapter["plot_rejected"] = rejected
        if artifact is not None:
            artifact.update(status="superseded", reason=detail, archived_at=now())
            latest.setdefault("chapter_artifact_history", []).append(dict(artifact))
            latest.pop("chapter_artifact", None)
            job.pop("chapter_step", None)
        return detail

    def _matches_chapter_step(self, p, artifact, notes, preview):
        if p["revision"]==artifact.get("context_revision"):
            return True
        try:
            return self._chapter_input(p,artifact["action"],artifact["chapter_number"],
                                       notes,preview)==artifact["based_on"]
        except Problem:
            return False

    def _save_chapter_step(self, job, artifact, notes, charges=None):
        """Persist paid work before any later model call or formal commit."""
        with self.lock:
            self.authorize()
            save_checkpoint = getattr(self.library, "save_checkpoint", None)
            latest = self._current_step_project(job, metadata_only=bool(save_checkpoint))
            if save_checkpoint and latest["revision"] != artifact.get("context_revision"):
                latest = self._current_step_project(job)
            matched = self._matches_chapter_step(latest,artifact,notes,job["preview"])
            old = latest.get("chapter_artifact")
            archived = None
            if (old and old.get("id") != artifact["id"] and old.get("candidate")
                    and (old.get("status") != "committed" or old.get("previous"))):
                archived = old | {"archived_at": now()}
                if old.get("status")!="committed":
                    stale=old.get("chapter_uid")==artifact["chapter_uid"] and old.get("based_on")!=artifact["based_on"]
                    archived.update(status="invalidated" if stale else "superseded",
                                    reason="写作上下文已变动。" if stale else "已转到新的写作任务。")
            if not matched:
                artifact.update(status="invalidated", reason="期间的正文、设定或写作上下文已变动。")
            else:
                artifact["context_revision"]=latest["revision"]+1
            artifact["saved_at"] = now()
            checkpoint = dict(job)
            self._show_chapter_step(checkpoint, artifact)
            if save_checkpoint and "chapters" not in latest:
                dirty = {"id":latest["id"],"revision":latest["revision"],"chapter_artifact":dict(artifact)}
                if archived is not None:
                    dirty["chapter_artifact_archive"] = archived
                if charges:
                    dirty["usage"] = [*latest.get("usage",()),*charges]
                self._record_job(dirty,checkpoint)
            else:
                if archived is not None:
                    latest.setdefault("chapter_artifact_history", []).append(archived)
                latest["chapter_artifact"] = dict(artifact)
                if charges:
                    latest["usage"].extend(charges)
                self._record_job(latest, checkpoint)
            job.update(checkpoint)
            self._diag(job,"checkpoint_saved",chapter=artifact["chapter_number"],phase=artifact["phase"],
                       attempt=artifact["repair_rounds"],code=None if matched else "stale_context")
            if charges:
                charges.clear()
            if not matched:
                raise Problem("本章上下文已变动，候选已保留，可按新设定重试。")

    def _prepare_chapter_step(self, job, p, action, number, notes, resume):
        signature = self._chapter_input(p, action, number, notes, job["preview"])
        existing = p.get("chapter_artifact") or {}
        if (resume and existing.get("based_on") == signature and existing.get("candidate")
                and (existing.get("length_redraft") or {}).get("state") not in {"failed","oversize"}
                and existing.get("status") in {"pending", "rejected"}):
            artifact = dict(existing)
            redraft_state = (artifact.get("length_redraft") or {}).get("state")
            extraction_gap=any(i.get("resource_incomplete") for i in (artifact.get("receipt") or {}).get("issues",[]))
            if (artifact["status"] == "rejected" and redraft_state == "ready" and not extraction_gap
                    and not (artifact.get("repair_length_failure") or "").startswith("局改方案")):
                # The length repair already produced a complete draft. A manual retry grants
                # bounded local repairs while retaining its paid audit and the failed evidence.
                artifact.update(status="pending", phase="repair",
                                repair_limit=artifact["repair_rounds"] + DRAFT_REPAIR_LIMIT)
            elif artifact["status"] == "rejected":
                refreshed=None
                if action=="write" and artifact.get("receipt"):
                    refreshed=plot.refresh_dialogue_rejection(
                        p,number,artifact["candidate"]["body"],artifact["receipt"])
                revision = p.get("edit_revision") or {}
                edit = (revision.get("changes") or {}).get(artifact["chapter_uid"]) or {}
                if refreshed:
                    artifact.update(status="pending",phase="commit",receipt=refreshed)
                elif (action == "revise" and job["action"] == "edit_book" and can_escalate_audit_patch(revision, edit)
                      and scope_limited_patch_review(artifact.get("receipt") or {}, edit.get("local_patch"),
                                                     artifact["candidate"], number)):
                    # Reuse the saved blockers so the regular escalation path can widen this patch.
                    artifact.update(status="pending", phase="repair", repair_limit=artifact["repair_rounds"])
                else:
                    prior_review={"candidate":artifact["candidate"],"receipt":artifact.get("receipt")}
                    artifact.pop("base_review",None)
                    artifact.pop("checked_before_followup",None)
                    artifact.pop("repair_length_failure",None)
                    artifact.update(status="pending", phase="audit", receipt=None,
                                    repair_limit=artifact["repair_rounds"]+DRAFT_REPAIR_LIMIT,
                                    previous=artifact["previous"]+[prior_review])
            job["message"] = f"第{number}章：继续已保存的{('审核结果' if artifact.get('receipt') else '草稿')}…"
            self._diag(job,"candidate_reused",chapter=number,phase=artifact["phase"])
        else:
            artifact = {"id": uuid.uuid4().hex, "based_on": signature, "action": action,
                        "chapter_number": number, "chapter_uid": require_chapter(p, number)["uid"],
                        "phase": "draft", "status": "pending", "repair_rounds": 0,
                        "candidate": None, "receipt": None, "previous": []}
        artifact["task_id"] = job["id"]
        if job.get("edit_revision_id"):
            artifact["edit_revision_id"] = job["edit_revision_id"]
        artifact["context_revision"]=p["revision"]
        self._save_chapter_step(job, artifact, notes)
        return artifact

    @staticmethod
    def _saved_oversize_candidate(p, artifact, number):
        chapter=require_chapter(p,number)
        proposal=chapter.get("proposed_edit") or {}
        draft=proposal.get("body")
        if (proposal.get("action")!="oversize" or proposal.get("hash")!=digest(chapter["body"])
                or not isinstance(draft,str) or not draft.strip()):
            return None
        if "based_on" in proposal:
            source=proposal
        else:
            # Older checkpoints recorded the candidate and its input fingerprint in separate rows.
            source=p.get("chapter_artifact") or {}
            if (source.get("status")!="pending" or source.get("phase")!="draft"
                    or source.get("candidate") or source.get("action")!=artifact["action"]):
                return None
        if source.get("chapter_uid")==chapter["uid"] and source.get("based_on")==artifact["based_on"]:
            return draft
        return None

    def _length_stopped_candidate(self, p, checkpoint):
        if not self.serial_length or checkpoint.get("state") not in {"error","stopped","paused","interrupted"}:
            return None
        remaining = checkpoint.get("remaining") or []
        artifact = p.get("chapter_artifact") or {}
        if not remaining or artifact.get("status") not in {"pending","rejected"}:
            return None
        action, number = remaining[0]["kind"], remaining[0]["value"]
        if (action not in DURABLE_DRAFT_ACTIONS or not 1 <= number <= len(p["chapters"])
                or artifact.get("action") != action or artifact.get("chapter_number") != number
                or artifact.get("chapter_uid") != p["chapters"][number-1]["uid"]):
            return None
        failure = checkpoint.get("last_failure") or {}
        redo = artifact.get("length_redraft") or {}
        if (failure.get("code") != "length_out_of_range" and redo.get("state") not in {"failed","oversize"}
                and not (redo and failure.get("phase") == "compression" and failure.get("candidate_saved"))):
            return None
        candidate = artifact.get("candidate") or {}
        if "local_patch_diff" in candidate:
            return None
        body = candidate.get("body") or self._saved_oversize_candidate(p,artifact,number)
        if body:
            minimum,maximum=serial_band(p,number)
            if minimum <= count(body) <= maximum:
                return None  # The proposed patch failed, not the retained chapter.
        return (artifact, body) if body else None

    def pending_plot_candidate(self,p,checkpoint):
        """Only offer the next unwritten draft bound to this exact queue and context."""
        steps=checkpoint.get("remaining") or []
        a=p.get("chapter_artifact") or {}
        if (not steps or checkpoint.get("state") not in {"error","stopped","paused","interrupted"}
                or checkpoint.get("preview") or checkpoint.get("finalization_pending") or pending_revision(p)
                or a.get("task_id")!=checkpoint.get("id") or a.get("status") not in {"pending","rejected"}
                or steps[0].get("kind")!="write" or a.get("action")!="write"
                or self._length_stopped_candidate(p,checkpoint)):
            return None
        n=steps[0].get("value")
        if not isinstance(n,int) or not 1<=n<=len(p["chapters"]) or a.get("chapter_number")!=n:
            return None
        c=p["chapters"][n-1]
        rejected=c.get("plot_rejected") or {}
        body=rejected.get("body") or ""
        receipt=rejected.get("receipt") or {}
        if (not body.strip() or c["body"].strip() or is_published_chapter(c) or a.get("chapter_uid")!=c["uid"]
                or body!=(a.get("candidate") or {}).get("body") or receipt.get("passed") is not False
                or receipt.get("body_hash")!=digest(body) or receipt.get("version")!=plot.VERSION
                or not receipt.get("issues") or plot.stale_chapters(p,n-1)):
            return None
        notes=checkpoint.get("notes","")
        if steps[0].get("hint"):
            notes+="\n上次执行反馈："+steps[0]["hint"]
        if (a.get("based_on")!=self._chapter_input(p,"write",n,notes,False)
                or receipt.get("plan_hash")!=plot.plan_hash(p,n)
                or receipt.get("dependency_hash")!=plot.dependency_hash(p,n)):
            return None
        token=plot.sig(plot.packed([a["id"],a["based_on"],checkpoint["id"],rejected]))
        return {"chapter":n,"hash":token,"words":count(body)}

    def pending_oversize_candidate(self, p, checkpoint):
        stopped = self._length_stopped_candidate(p,checkpoint)
        if not stopped or checkpoint.get("preview"):
            return None
        artifact, body = stopped
        number = artifact["chapter_number"]
        actual = count(body)
        maximum = serial_band(p,number)[1]
        if actual > maximum:
            return {"chapter":number, "words":actual, "max_words":maximum, "hash":digest(body)}
        return None

    def _resolve_length_stop(self, p, checkpoint, *, accept_oversize, candidate_hash, resume_local=False):
        stopped = self._length_stopped_candidate(p,checkpoint)
        if not stopped:
            if accept_oversize or candidate_hash is not None:
                raise Problem("当前断点没有可采用的超长候选稿。")
            return
        artifact, body = stopped
        number = artifact["chapter_number"]
        chapter = require_chapter(p,number)
        if accept_oversize or candidate_hash is not None:
            body_hash = digest(body)
            if checkpoint.get("preview") or count(body) <= serial_band(p,number)[1]:
                raise Problem("当前断点没有可采用的超长候选稿。")
            if candidate_hash is not None and candidate_hash != body_hash:
                raise Problem("超长候选稿已更新，请刷新后再采用。")
            notes = checkpoint.get("notes","")
            if hint := checkpoint["remaining"][0].get("hint"):
                notes += "\n上次执行反馈："+hint
            revision = p.get("edit_revision") or {}
            edits = (revision.get("changes") or {}).get(chapter["uid"]) or {}
            if (chapter_layout(p) != checkpoint.get("layout")
                    or locked_local_patch(revision,edits)
                    or not self._matches_chapter_step(p,artifact,notes,False)
                    or forbidden_matches(p,chapter,body)):
                raise Problem("候选稿的写作依据已变动，请继续写作以重新起草。")
            if not accept_oversize:
                if not resume_local or short_story.is_story(p):
                    raise Problem("当前断点不能按原稿继续精简，请刷新后重新选择。")
                previous = artifact.get("length_redraft") or {}
                artifact.update(candidate={"body":body},status="pending",phase="draft",receipt=None,
                                length_redraft={"state":"waiting","original_words":previous.get("original_words",count(body)),
                                                "trace":previous.get("trace",[]),"trim_saved":True})
                return
            artifact.update(candidate=(artifact.get("candidate") or {}) | {"body":body,"oversize_accepted":True},
                            oversize_accepted_hash=body_hash, status="pending", phase="audit", receipt=None,
                            repair_rounds=0)
            artifact.pop("repair_limit",None)
            artifact.pop("independent_checked",None)
            if artifact.get("length_redraft"):
                artifact["length_redraft"] = artifact["length_redraft"] | {"state":"ready"}
            return
        previous_fit = artifact.get("length_redraft") or {}
        if (resume_local and previous_fit.get("resume_local")
                and 0 < serial_band(p,number)[0] - count(body) <= LOCAL_SHORTFALL):
            # Only the explicit continue action renews the bounded adjustment budget.
            # _prepare_chapter_step still checks the chapter signature before reuse.
            artifact.update(status="pending", phase="draft", receipt=None,
                            length_redraft={"state":"waiting", "original_words":previous_fit["original_words"],
                                            "trace":previous_fit.get("trace", [])})
            return
        # Resolve the stop in the same save that starts the resumed task.
        p.setdefault("chapter_artifact_history", []).append(artifact | {
            "candidate":artifact.get("candidate") or {"body":body}, "archived_at":now(),
            "status":"superseded", "reason":"字数停机后重新起草。"})
        p.pop("chapter_artifact",None)
        proposal = chapter.get("proposed_edit") or {}
        if (proposal.get("action") == "oversize" and proposal.get("body") == body
                and proposal.get("based_on", artifact.get("based_on")) == artifact.get("based_on")):
            chapter.pop("proposed_edit")

    def _recover_serial_length(self, job, p, number, body, artifact, notes, key, model, charges):
        # Keep the checkpoint key and states used by existing ISS-094 breakpoints.
        mark = artifact.get("length_redraft")
        if not mark:
            artifact.update(candidate={"body":body}, phase="draft", receipt=None,
                            length_redraft={"state":"waiting", "original_words":count(body)},
                            previous=artifact["previous"]+[{"candidate":{"body":body}, "receipt":None,
                                                            "reason":"length_redraft"}])
        job["message"] = f"第{number}章篇幅待调整，正在保存候选稿。"
        self._save_chapter_step(job, artifact, notes, charges)
        settled = self._fit_serial_draft(p, artifact["action"], number, body, key, model, notes,
                                         job=job, charges=charges, artifact=artifact)
        if settled and not settled[1]:
            return settled[0], None, None
        if job["state"] == "running":
            state = "oversize" if count(artifact["candidate"]["body"]) > serial_band(p,number)[1] else "failed"
            mark = artifact["length_redraft"] | {"state":state}
            shortfall = serial_band(p,number)[0] - count(artifact["candidate"]["body"])
            mark["resume_local"] = not short_story.is_story(p) and 0 < shortfall <= LOCAL_SHORTFALL
            mark.pop("expansion_body", None)
            mark.pop("working_body", None)
            artifact["length_redraft"] = mark
            self._save_chapter_step(job, artifact, notes, charges)
        lo,hi=serial_band(p,number)
        size=count(artifact["candidate"]["body"])
        delta=f"距下限还差 {lo-size:,} 字" if size<lo else f"超出上限 {size-hi:,} 字"
        error = (f"篇幅调整未能使候选稿达标。已保留最接近目标的 {size:,} 字，{delta}。" if job["state"] == "running"
                 else "任务已暂停，候选稿已保存。")
        if artifact["length_redraft"].get("resume_local"):
            error += "点击继续将按原稿定点补写。"
        elif size>hi and not short_story.is_story(p):
            error += "可按原候选继续精简，达标后再复核剧情。"
        # The caller records the length failure and keeps the existing resume choices.
        return None, error, artifact["candidate"]["body"]

    def run(self, job, key, model, thinking, work, resume_steps=False):
        from book_editor import current_submission_review
        pid = job["project"]
        deferred = []
        # A new serial batch has its own queue, but can carry forward a matching paid draft.
        reuse_saved_draft = resume_steps or job["action"] == "daily_serial"
        try:
            for offset, step in enumerate(work):
                action, param = step["kind"],step["value"]
                step_started=time.monotonic()
                with self.lock:
                    if job["state"] == "stopping":
                        break
                    if offset:
                        job["step_id"]=uuid.uuid4().hex
                    self._bind_step(job,pid,job["action"])
                    self.authorize()
                    p = self.library.read(pid)
                    if (action==short_story.ACTION and short_story.needs_batches(p)
                            and not full_book_review.current_report(p)):
                        scans=[{"kind":"full_submission_finish","value":0}]
                        work[offset:offset+1]=scans+[step]
                        step=work[offset]
                        action,param=step["kind"],step["value"]
                        job["total"]+=len(scans)
                        job["remaining"]=deferred+work[offset:]
                    pause = dependency_pause(p, work[offset:]) if pending_revision(p) else ""
                    if pause:
                        job.update(state="stopping", dependency_pause=pause, remaining=deferred+work[offset:])
                        break
                    is_local_book_edit = (
                        job["action"] == "edit_book"
                        and bool(p.get("edit_revision"))
                    )
                    needs_plan_check=(self.durable_steps and self.plot_checks and not is_local_book_edit
                                      and not narrative.current_plan(p))
                    if (needs_plan_check and job["action"] in BOOK_ACTIONS
                            and action not in {"complete_master", "plan_audit"}
                            and not outline_issue(p)):
                        # ISS-060 / ISS-077: self-heal missing plan_audit on resume cleanly via work list + kind schema.
                        work.insert(offset + 1, step)
                        step = {"kind": "plan_audit", "value": 0}
                        work[offset] = step
                        action, param = "plan_audit", 0
                        job["total"] += 1
                        job["remaining"] = deferred + work[offset:]
                        needs_plan_check = False
                    if (self.serial_length and action=="write" and param==1
                            and not job["preview"] and not outline_issue(p)):
                        if pending := shelf_originality.pending_step(p):
                            work[offset:offset] = [{"kind":pending,"value":0}]
                            step = work[offset]
                            action,param = pending,0
                            job["total"]+=1
                            job["remaining"]=deferred+work[offset:]
                    if action == "write" and step.get("prepare_pair") and not job["preview"]:
                        end = step.pop("prepare_pair")
                        pair_data = serial_stage_review.material(p, end)
                        if pair_data["检查线索"]:
                            step = {"kind":serial_stage_review.ACTION,"value":end}
                            work.insert(offset, step)
                            action, param = step["kind"], end
                            job["total"] += 1
                            job["remaining"] = deferred + work[offset:]
                        else:
                            self._commit_step(p, serial_stage_review.ACTION, end,
                                              serial_stage_review.validate(pair_data, {}))
                            self._record_job(p, job)
                    if (self.serial_length and action=="write" and not job["preview"] and param<=len(p["chapters"])
                            and serial_stage_review.needs_capacity_review(p,p["chapters"][param-1])):
                        following=work[offset+1] if offset+1<len(work) else {}
                        end=param+int(following.get("kind")=="write" and following.get("value")==param+1
                                      and param<len(p["chapters"]) and bool(p["chapters"][param]["outline"].strip()))
                        step = {"kind":serial_stage_review.ACTION,"value":end}
                        work.insert(offset,step)
                        action,param=step["kind"],end
                        job["total"]+=1
                        job["remaining"]=deferred+work[offset:]
                    rev_meta_run = p.get("edit_revision") or {}
                    review_revision = (job["action"]=="edit_book" and action=="revise"
                                       and rev_meta_run.get("review_before_commit"))
                    edits = ((rev_meta_run.get("changes") or {}).get(require_chapter(p,param)["uid"]) or {}
                             if action == "revise" else {})
                    locked_patch = locked_local_patch(rev_meta_run, edits)
                    auto_patch_active = bool(auto_patch_kind(rev_meta_run))
                    if (self.durable_steps and self.plot_checks and job["action"] in {"autobook","manuscript_audit","final_assessment",*SERIAL_JOBS}
                            and action in {"write","revise","redraft","plot_recheck","ending_audit"}
                            and not is_local_book_edit and not auto_patch_active
                            and narrative.current_plan(p) and param > 1):
                        stale_before = plot.stale_chapters(p, param if action=="ending_audit" else param-1)
                        if stale_before:
                            # History for diagnostics only. A later edit can legitimately
                            # invalidate a chapter that was already healed in this job.
                            job["recheck_healed"] = sorted(set(job.get("recheck_healed", ())) | set(stale_before))
                            _merge_pending_reviews(job, work, offset, stale_before)
                            step = work[offset]
                            action, param = step["kind"], step["value"]
                            job["remaining"] = deferred + work[offset:]
                    label = (f"第 {step['start']} 章章纲" if action=="outline" and param==1 else
                             f"第 {step['start']}–{step['start']+param-1} 章章纲" if action=="outline" else
                             f"第 {param} 章"+({"fill_outline":"章纲","redraft_outline":"章纲","review":"审阅",
                             "revise":"改稿","redraft":"另写正文","write":"正文","polish":"润色","compress":"压缩",
                             "refresh":"剧情档案","continuity_check":"连续性检查","cast_scan":"人物追踪",
                              "ending_audit":"完结核对","plot_recheck":"剧情复核"}.get(action,""))
                             if action in CHAPTER_ACTIONS
                             else {"master_outline":"路线总图","complete_master":"补齐总纲和分卷",
                                    "bible":"故事资料","adapt":"作品分析","plan_audit":"总纲交叉验收",
                                    shelf_originality.CHECK:"立项书架核对",shelf_originality.REWRITE:"重写相似大纲",
                                    "signing_review":"2万字申签预审","debut_review":"首秀读完率预审",
                                    "submission_audit":"番茄完本签约预审",
                                    "submission_preflight":"投稿前本地检查",
                                    "opening_check":"书名、简介与开篇评估",
                                    serial_stage_review.ACTION:f"续写至第 {param} 章前的阶段检查",
                                    serial_pacing.REVIEW:f"第 {param} 章后的卷末与完结复核",
                                    short_story.ACTION:"短故事整篇审核",
                                    "macro_submission_scan":"全书骨架预审",
                                    "macro_submission_confirm":"跨章原文定向复核",
                                    "full_submission_scan":f"全书通读，第 {param} 章起",
                                    "full_submission_finish":("采集短故事各段原文证据" if short_story.is_story(p) else "汇总全书通读评分")}[action])
                    job["message"] = "正在处理："+label
                    job.update(step_kind=action,step_value=param)
                    # Queue repairs may have replaced the original step since _bind_step.
                    set_context = getattr(self.provider, "set_chapter_context", None)
                    if callable(set_context):
                        set_context(param if action in CHAPTER_ACTIONS else None, action)
                    if self.durable_steps:
                        prior=job.get("chapter_step")
                        if prior and prior["chapter_number"] != param:
                            job.pop("chapter_step")
                    planned_fn = getattr(self.provider, "planned_model_name", None)
                    active_m = (planned_fn(action, model) if callable(planned_fn)
                                else getattr(self.provider, "active_model_name", lambda: "")() or model)
                    _wf_enter(job, _wf_node_for(action), param if action in CHAPTER_ACTIONS else None, active_model=active_m)
                self._diag(job,"step_started",step=action,chapter=param if action in CHAPTER_ACTIONS else None)
                blocked = ((job["action"] in BOOK_ACTIONS and action not in {"complete_master","plan_audit"}
                            and not is_local_book_edit
                            and (bool(outline_issue(p)) or needs_plan_check)) or
                           (action=="outline" and len(p["chapters"])+1 < step["start"]) or
                           (action=="write" and (param>len(p["chapters"]) or
                            any(not c["body"].strip() for c in p["chapters"][:param-1]) or
                            not p["chapters"][param-1]["outline"].strip())) or
                           (action=="ending_audit" and (param>len(p["chapters"]) or
                            any(not c["body"].strip() for c in p["chapters"][:param]))))
                skip = ((action=="plan_audit" and narrative.current_plan(p)) or
                        (action=="complete_master" and not master_completion_needed(p)) or
                        (action=="redraft_outline" and step.get("capacity_basis") and
                         (not serial_stage_review.editable_outline(p,require_chapter(p,param)) or
                          plot.sig(require_chapter(p,param)["outline"])!=step["capacity_basis"])) or
                        (action in {shelf_originality.CHECK,shelf_originality.REWRITE}
                         and action!=shelf_originality.pending_step(p)) or
                        (action=="submission_audit" and job["action"]=="final_assessment"
                         and scoring.review_passed(current_submission_review(p))) or
                        (action=="macro_submission_confirm" and not macro_book_review.needs_confirmation(p)) or
                        (action=="full_submission_scan" and job["action"]!="full_submission"
                         and bool(full_book_review.receipt(p,param))) or
                        (action=="write" and param<=len(p["chapters"]) and p["chapters"][param-1]["body"].strip()) or
                        (action=="fill_outline" and p["chapters"][param-1]["outline"].strip()) or
                        (action=="review" and job["action"]=="batch_review" and ai_review_valid(p["chapters"][param-1])) or
                        (action=="plot_recheck" and plot.current(p,param)))
                if job["action"] == "edit_book" and action in {"signing_review", "debut_review"}:
                    stage = action.split("_")[0]
                    if not commercial_review.eligibility(p)[stage]:
                        skip = True
                        job["deferred_commercial_stage"] = stage
                charged, error, partial, fallback, soft = None, None, None, False, False
                retry_charges, guard_charges, rejected = [], [], None
                artifact, artifact_notes, data = None, None, None
                volume_review = None
                recover = False
                accepted_body = None
                failure_data={}
                if skip:
                    blocked = False
                elif blocked:
                    error = "等前面的章纲或正文补齐后再继续，未发出 AI 请求。"
                elif action in BODY_ACTIONS and is_published_chapter(require_chapter(p,param)):
                    error = "本章已定稿或标记为公开发布，已保留原稿。"
                elif (action=="full_submission_finish" and job["action"]!="full_submission"
                      and not short_story.is_story(p)
                      and (evidence := full_book_review.complete_evidence(p))
                      and evidence.get("status") in {"passed","needs_revision"}
                      and not evidence.get("unverified_count")):
                    # A verified defect is still a completed read. Never promote
                    # its verdict or re-plan the windows for another model.
                    result = evidence
                    failure_data["detail"] = f"复用同稿 {evidence['chapters']} 章全书通读证据，保留原评审结论。"
                    if evidence["status"] == "needs_revision":
                        job["assessment_notice"] = "同稿全书通读已完成，仍有待修订问题，正式交付保持阻断。"
                elif action in {"full_submission_finish","debut_review"}:
                    try:
                        result=self._adaptive_review(job,p,key,model, debut=action=="debut_review")
                    except (Problem,ValueError,OSError) as exc:
                        error=str(exc)
                        job["error_info"]=error_info(exc)
                        failure_data.update(getattr(exc,"review_request_context",{}))
                elif action=="macro_submission_scan" and (reused := macro_book_review.from_deep_read(p)):
                    result = reused
                elif action=="submission_preflight":
                    result=submission_review.preflight(p)
                elif (action in {"submission_audit","macro_submission_scan"} and job["action"] in {"autobook","edit_book"}
                      and submission_review.current_preflight(p).get("blocking")
                      and not (job["action"] == "edit_book" and rev_meta_run.get("audit_scope") == "macro_submission")):
                    skip=True
                elif action=="opening_check" and job["action"] != "opening_check" and (opening_review.has_current_assessment(p, sample_size=param or None)
                        or (submission_review.current_preflight(p).get("blocking")
                            and not (job["action"] == "edit_book" and rev_meta_run.get("audit_scope") in {"opening","opening3","opening10"}))):
                    skip=True
                elif action=="plot_recheck":
                    result={k:p["chapters"][param-1].get(k,"") for k in ("body","summary","continuity")}
                    data=None
                    notes=job["notes"]
                else:
                    notes=job["notes"]
                    if step.get("hint"):
                        notes += "\n上次执行反馈："+step["hint"]
                    if self.durable_steps and self.plot_checks and action in DURABLE_DRAFT_ACTIONS:
                        artifact_notes=notes
                        artifact=self._prepare_chapter_step(job,p,action,param,notes,reuse_saved_draft)
                    lo, hi = serial_band(p,param) if self.serial_length else profiles.SERIAL_CHAPTER_BAND
                    if artifact and artifact["candidate"]:
                        result=dict(artifact["candidate"])
                        if artifact.get("oversize_accepted_hash") == digest(result["body"]):
                            accepted_body = result["body"]
                        elif self.serial_length:
                            result.pop("oversize_accepted", None)
                        feedback=False
                        actual = count(result["body"])
                        if "local_patch_diff" not in result and (
                                self.serial_length and (actual < lo or actual > hi and not accepted_body)
                                or not self.serial_length and not result.get("oversize_accepted")
                                and actual > MAX_GENERATED_CHAPTER_WORDS):
                            partial=result["body"]
                            error=f"已保存候选有 {actual:,} 字，正在复核篇幅。"
                    elif artifact and job["state"]!="running":
                        error,feedback="任务已暂停，候选将在继续时生成。",False
                    elif (artifact and reuse_saved_draft
                            and (partial:=self._saved_oversize_candidate(p,artifact,param))):
                        try:
                            result=apply_result(p,action,param,{"body":partial},self.strict_length,notes=notes,
                                                serial_length=self.serial_length)
                            self._diag(job,"candidate_reused",chapter=param,phase="audit",result_words=count(partial))
                            partial,feedback=None,False
                        except LengthFailure as exc:
                            error,partial,feedback=str(exc),exc.body,False
                            self._diag(job,"candidate_reused",chapter=param,phase="compression")
                        except Problem:
                            result,data,charged,error,partial,feedback=self._request_with_retry(
                                job,label,p,action,param,notes,key,model,thinking,retry_charges)
                    else:
                        result,data,charged,error,partial,feedback=self._request_with_retry(
                            job,label,p,action,param,notes,key,model,thinking,retry_charges)
                    saved_oversize=self.durable_steps and action in {"write","redraft","revise"} and bool(partial)
                    target_words=(requested_chapter_words(notes,param) if not self.serial_length and action in {"write","redraft","revise"} else None)
                    serial_outline = job["action"] in SERIAL_JOBS and action == "outline" and param > 1
                    legacy_repair = self.strict_length and (job["action"]=="autobook" or target_words)
                    if error and feedback and (serial_outline or legacy_repair) and not saved_oversize:
                        with self.lock:
                            still_running=job["state"]=="running"
                            if still_running:
                                job["message"]="正在自动补救："+label
                        if still_running and action=="outline" and param>1:
                            fallback=True
                        elif still_running:
                            first_partial=partial
                            if charged is not None:
                                retry_charges.append(charged | {"failed":True})
                            fmt_hint = (
                                "按【正文】纯正文格式重新输出完整正文。"
                                if (action in MARKER_ACTIONS and self.plot_checks) else
                                "按【正文】【摘要】【连续性账本】【人物状态】四段标记格式重新输出完整内容。"
                                if action in MARKER_ACTIONS else "按原 JSON 字段再输出一次。"
                            )
                            notes += f"\n上次这一小步没有通过：{error[:330]}。修正这个问题后{fmt_hint}"
                            try:
                                result,data,charged=self._request_step(p,action,param,notes,key,model,thinking)
                                error,partial=None,None
                            except StepFailure as second:
                                job["error_info"]=error_info(second)
                                error,charged,partial=str(second),second.usage,second.partial or first_partial
                    if self.serial_length and artifact and partial and not locked_patch and not accepted_body:
                        redo = artifact.get("length_redraft") or {}
                        if redo.get("state") not in {"ready","oversize","failed"}:
                            _wf_enter(job,"compress",param)
                            source_charges=retry_charges+([charged] if charged else [])
                            result,error,partial=self._recover_serial_length(
                                job,p,param,partial,artifact,artifact_notes,key,model,source_charges)
                            retry_charges,charged,data=[],None,None
                            if not error and job["state"]!="running":
                                error = "任务已暂停，候选稿已保存。"
                            elif error and job["state"]=="running":
                                failure_data.update(code="length_out_of_range", phase="compression",
                                                    min_words=lo,max_words=hi,result_words=count(partial))
                        else:
                            error = redo.get("error") or error

                    if (error and partial and not locked_patch and action in DURABLE_DRAFT_ACTIONS and self.strict_length
                            and job["state"]=="running" and not (artifact and artifact.get("length_redraft"))):
                        with self.lock:
                            job["message"]="正在调整候选稿篇幅："+label
                            _wf_enter(job, "compress", param)
                        def keep_length_candidate(candidate):
                            if artifact:
                                artifact.update(candidate=candidate,receipt=None,phase="draft")
                                self._save_chapter_step(job,artifact,artifact_notes,retry_charges)

                        if artifact:
                            if charged is not None:
                                retry_charges.append(charged)
                                charged = None
                            keep_length_candidate({"body":partial})
                        settled=self._settle_oversize(p,action,param,partial,key,model,thinking,notes,job=job,
                                                      charges=retry_charges,on_candidate=keep_length_candidate if artifact else None)
                        if settled is not None and not settled[1]:
                            result,error,data=settled[0],None,None
                            if artifact:
                                artifact.update(candidate=None,receipt=None,phase="draft")
                        else:
                            if settled is not None:
                                partial=settled[0]["body"]
                            lo,hi=(serial_band(p,param) if self.serial_length else
                                   chapter_acceptance_band(p,param,notes))
                            if (not self.serial_length and isinstance(partial, str)
                                    and lo <= count(partial) <= max(hi + 1000, 4500)
                                    and job["action"] == "autobook" and not job.get("preview")):
                                result = dict(settled[0]) if settled is not None else {"body": partial}
                                result["oversize_accepted"] = True
                                error,data=None,None
                                self._diag(job, "compression_attempt", chapter=param, phase="oversize_accepted",
                                           result_words=count(partial), max_words=hi)
                            else:
                                failure_data={"code":"length_out_of_range","phase":"compression",
                                              "result_words":count(partial),"min_words":lo,"max_words":hi}
                                error=f"第 {param} 章候选正文 {count(partial):,} 字，目标字数 {lo:,}–{hi:,}。已保留候选稿。"
                # Standalone polish/compression and desks without a semantic reviewer
                # must not bypass the same local gate used by audited drafts.
                if (not skip and not error and action in BODY_ACTIONS
                        and (not self.plot_checks or action not in DURABLE_DRAFT_ACTIONS)):
                    defects=plot.prose_blockers(p,result["body"],param)
                    if defects:
                        error=f"第{param}章未写入，"+defects[0]["reason"]
                if (not skip and not error and self.plot_checks
                        and action in {"write","redraft","revise","refresh","plot_recheck"}):
                    if action=="refresh":
                        result=result | {"body":require_chapter(p,param)["body"]}
                    if artifact is not None and not artifact["candidate"]:
                        artifact.update(phase="audit",candidate=result)
                        self._save_chapter_step(job,artifact,artifact_notes,retry_charges+([charged] if charged else []))
                        retry_charges=[]
                        charged=None
                    _wf_audit_m = (getattr(self.provider, "planned_model_name", None) or (lambda *a, **k: ""))(
                        "剧情验收", model, prefer_utility=True
                    )
                    _wf_enter(job, "audit", param, active_model=_wf_audit_m or None)
                    result,error,rejected,guard_charges=self._guard_candidate(
                        job,p,param,result,key,model,thinking,
                        allow_repair=(action != "refresh" and (action != "plot_recheck" or (
                            not scoped_dependencies(p.get("edit_revision")) and
                            job.get("action") in {"autobook","edit_book",*SERIAL_JOBS}))),
                        notes=artifact_notes if artifact else notes,
                        artifact=artifact, action=action)
                    if error and (artifact or {}).get("repair_length_failure") == error and error.startswith("局改方案"):
                        failure_data.update(code="local_patch_out_of_range",phase="chapter_repair",
                                            candidate_saved=True,result_words=count(result["body"]))
                        job["error_info"] = task_error_info("local_patch_out_of_range")
                    skip = "skipped_patch" in result
                if self.serial_length and not skip and not error and action in {"write","redraft","revise","polish","compress"}:
                    actual=count(result["body"])
                    lo,hi=patch_acceptance_band(p,param) if locked_patch else serial_band(p,param)
                    accepted = actual > hi and accepted_body == result["body"]
                    if not (lo <= actual <= hi or accepted):
                        partial=result["body"]
                        error=f"验收稿有 {actual:,} 字，需在 {lo:,}–{hi:,} 字之间。已保留候选稿。"
                        failure_data.update(code="length_out_of_range",min_words=lo,max_words=hi,result_words=actual)
                    if accepted or revises_novel(p, action) or "oversize_accepted" in result:
                        result["oversize_accepted"] = accepted
                if (self.serial_length and error and partial and not locked_patch
                        and action in DURABLE_DRAFT_ACTIONS and count(partial) > hi):
                    if job["state"] == "stopping":
                        error = "任务已暂停，超长候选稿已保存。"
                    else:
                        failure_data.update(code="length_out_of_range", phase="compression",
                                            min_words=lo,max_words=hi,result_words=count(partial))
                        error=f"第 {param} 章候选稿 {count(partial):,} 字，超过 {hi:,} 字上限。已保留候选稿。{error}"
                if locked_patch and not skip and error is None:
                    from book_editor import apply_local_patch

                    chapter_for_patch=require_chapter(p,param)
                    try:
                        if not edits:
                            raise Problem("局部改稿依据已失效，请重新生成体检修补方案。")
                        diff = result.get("local_patch_diff")
                        if not isinstance(diff, list) or any(not isinstance(row, dict) or
                                not {"id","after"} <= row.keys() for row in diff):
                            raise Problem("局部改稿缺少有效段落对照，已保留原稿。")
                        patches=[{"id":row["id"],"replacement":row["after"]} for row in diff]
                        maximum = patch_acceptance_band(p,param)[1] if self.serial_length else None
                        verified=apply_local_patch(p,chapter_for_patch,edits,{"patches":patches},maximum_words=maximum)
                        if verified["body"]!=result["body"]:
                            raise Problem("候选稿超出已确认的段落范围，已保留原稿。可在修订助手里授权按章修订。")
                    except Problem as exc:
                        error, partial, recover = str(exc), result["body"], True
                        job.setdefault("patch_apply_failures", []).append(param)
                if error:
                    error=redact_text(str(error))
                # Some optional reviews convert exceptions to display messages. A provider
                # stop still takes precedence over every fallback and subsequent step.
                hard = self.provider.hard_error(job["id"], job["run_id"])
                if hard:
                    job["error_info"] = error_info(hard)
                    error = _retry_wait_message(hard) or str(hard)
                    fallback = recover = False
                if error and job.get("independent_failure"):
                    failure_data["phase"] = "independent_review"
                    error = "独立复审未完成，已保留候选稿。请在模型中心检查「独立审读」角色。"+error
                if error and not hard and action=="opening_check" and job["state"]=="running":
                    from book_editor import opening_failure

                    result=opening_failure(p,param or None)
                    result["failure_code"]=reason_code(error) or "step_failure"
                    from diagnostics import error_metadata
                    fields=error_metadata(error).get("bad_fields", [])
                    result["bad_fields"]=fields
                    result["report"]+=(" 模型返回字段无效，请核对 "+"、".join(fields)+"。" if fields else
                                       " 模型返回的格式或字段不完整。" if result["failure_code"]=="output_shape"
                                       else " 请查看诊断记录核对失败原因。")
                    # An explicit opening check is the task. Keep the failed step
                    # resumable. An optional check during writing may be skipped.
                    if job["action"]!="opening_check":
                        self._diag(job,"step_failed",step=action,error=error)
                        if charged is not None:
                            retry_charges.append(charged | {"failed":True})
                        job["assessment_notice"]=result["report"]
                        error,charged,data=None,None,None
                        job.pop("error_info",None)
                if self.serial_length and not hard and not skip and job["state"]=="running":
                    if action=="outline" and (rows:=partial if error else result):
                        self._shorten_generated_outlines(job, rows, key, model, retry_charges)
                    elif error is None and action in {"fill_outline","redraft_outline"}:
                        row={"number":param, **result}
                        self._shorten_generated_outlines(job, [row], key, model, retry_charges)
                        result.update((k,v) for k,v in row.items() if k!="number")
                    elif error is None and action in {serial_stage_review.ACTION,shelf_originality.REWRITE}:
                        edits=result["edits" if action==serial_stage_review.ACTION else "opening"]
                        rows=[{"number":n,"outline":outline} for n,outline in edits.items()]
                        self._shorten_generated_outlines(job, rows, key, model, retry_charges)
                        edits.update((row["number"],row["outline"]) for row in rows)
                title_suggestions={}
                if (not skip and error is None and action=="outline" and not job.get("preview")
                        and job["state"]=="running"):
                    title_suggestions=self._suggest_duplicate_titles(p["chapters"]+result,result,key,model,thinking)
                with self.lock:
                    self.authorize()
                    latest=self._current_step_project(job) if self.durable_steps else self.library.read(pid)
                    if not hard and (hard := self.provider.hard_error(job["id"], job["run_id"])):
                        job["error_info"] = error_info(hard)
                        error = _retry_wait_message(hard) or str(hard)
                        fallback = recover = False
                    if (action=="revise" and job["action"]=="edit_book" and job["state"]=="running"
                            and error and reason_code(error)=="local_patch_review" and rejected
                            and scope_limited_patch_review(rejected["receipt"], edits.get("local_patch"), result, param)):
                        detail=self._widen_failed_patch(job,latest,p,param,edits,rejected,artifact,artifact_notes)
                        if detail:
                            latest["usage"].extend(retry_charges+([charged | {"failed":True}] if charged else [])+guard_charges)
                            work.insert(offset+1,{"kind":"revise","value":param})
                            job.update(message=detail,remaining=deferred+work[offset+1:])
                            self._record_job(latest,job)
                            self._diag(job,"repair_scheduled",step=action,chapter=param,
                                       phase="local_patch_escalation",code="local_patch_review",detail=detail)
                            continue
                    if action in {"full_submission_finish", "debut_review"} and job["state"]!="running":
                        error="评审已停止，已完成的窗口可从断点复用。"
                    if artifact and error is None:
                        if job["state"]!="running":
                            error="已暂停。已保存的草稿和审核结果可从断点继续。"
                        elif not self._matches_chapter_step(latest,artifact,artifact_notes,job["preview"]):
                            artifact.update(status="invalidated",reason="提交前，正文、设定或写作上下文已变动。")
                            latest["chapter_artifact"]=dict(artifact)
                            self._show_chapter_step(job,artifact)
                            error="提交前的写作上下文已变动，候选已保留。"
                    if (not skip and error is None and isinstance(result,dict) and result.get("plot_audit")
                            and (plot.dependency_hash(latest,param)!=plot.dependency_hash(p,param)
                                 or plot.plan_hash(latest,param)!=plot.plan_hash(p,param)
                                 or latest["chapters"][param-1]["body"]!=p["chapters"][param-1]["body"])):
                        error="剧情验收期间相关正文、设定或事实记录有改动，候选未提交，请从断点重试。"
                    if action in CHAPTER_WRITE_ACTIONS and not skip and not error and isinstance(result, dict):
                        try:
                            require_chapter_writable(require_chapter(latest,param), result)
                        except Problem as exc:
                            error = str(exc)
                    if not skip and error is None and data is not None and latest["revision"] != p["revision"]:
                        try:
                            current_data = build_prompt(
                                latest, action, param, notes,
                                include_memory=not (self.plot_checks and action in MARKER_ACTIONS),
                                serial_length=self.serial_length,
                            )[1]
                            if current_data != data:
                                error = "生成期间相关章节有改动。保留原稿，请重试以使用新上下文。"
                        except Problem as exc:
                            error = redact_text(str(exc))
                    paused_step = bool(error and job["state"] == "stopping" and error.startswith(
                        ("任务已暂停", "已暂停。", "评审已停止", "操作已取消。")))
                    if error is None:
                        if skip and action == "revise":
                            from book_editor import record_skipped
                            uid = require_chapter(latest,param)["uid"]
                            record_skipped(latest["edit_revision"], uid, result["skipped_patch"])
                            if param in revision_rechecks(latest):
                                _merge_pending_reviews(job, work, offset+1, [param])
                            if artifact:
                                artifact.update(status="skipped", phase="audit", saved_at=now())
                                latest["chapter_artifact"] = dict(artifact)
                                self._show_chapter_step(job,artifact)
                        if not skip:
                            if action=="complete_master" and result!=master_outline(latest) and master_repair_reason(latest):
                                self.library.checkpoint(pid,"续写规划修复前")
                            if action==shelf_originality.REWRITE:
                                self.library.checkpoint(pid,"立项大纲重写前")
                            if review_revision:
                                from book_editor import manuscript_basis

                                c=require_chapter(latest,param)
                                latest["edit_revision"]["review"]={"id":job["id"],"uid":c["uid"],"chapter":param,
                                    "basis":manuscript_basis(latest),"result":result}
                            else:
                                self._commit_step(latest, action, param, result, stage=bool(job.get("preview")))
                                if action in {"write","redraft","revise"} and not skip and not job.get("preview"):
                                    _wf_enter(job,"commit",param)
                                if action in {"revise","redraft","refresh","plot_recheck"} and not job.get("preview"):
                                    affected=revision_rechecks(latest)
                                    if (job["action"] in {"manuscript_audit","final_assessment"}
                                            and not scoped_dependencies(latest.get("edit_revision"))):
                                        affected.update(plot.stale_chapters(latest))
                                    _merge_pending_reviews(job, work, offset+1, affected)
                            if action=="write" and latest.get("continuation_target") and len(written_prefix_chapters(latest)) == planned_count(latest):
                                latest["is_completed"]=True
                            if action=="write" and self.plot_checks and not job.get("preview"):
                                if job["action"] in SERIAL_JOBS:
                                    c = require_chapter(latest,param)
                                    c["serial_generated_body"]=digest(c["body"])
                                if (job["action"] in SERIAL_JOBS and manuscript_complete(latest)
                                        and not any(s["kind"]=="ending_audit" for s in work[offset+1:])):
                                    queued=self._queue_steps(latest,serial_final_steps(latest))
                                    work.extend(queued)
                                    job["total"]+=len(queued)
                            boundary_decision = result if action == serial_pacing.REVIEW else {}
                            if action=="write" and serial_pacing.running(latest) and not job.get("preview"):
                                through = param
                                saved = require_chapter(latest,param)
                                audit = saved.get("plot_audit") or {}
                                allowed = serial_pacing.eligibility(latest,through)[0]
                                if (allowed and audit.get("passed") and audit.get("body_hash") == digest(saved["body"])
                                        and audit.get("pacing_candidate")):
                                    try:
                                        boundary_decision = serial_stage_review.validate_pacing(
                                            latest, param, audit["pacing_candidate"])
                                    except ValueError:
                                        pass
                                    else:
                                        self._commit_step(latest,serial_pacing.REVIEW,param,boundary_decision)
                                if allowed and not boundary_decision and not any(
                                        s["kind"]==serial_pacing.REVIEW and s["value"]==through for s in work[offset+1:]):
                                    work.insert(offset+1,{"kind":serial_pacing.REVIEW,"value":through})
                                    job["total"]+=1
                            pacing_closed = False
                            if boundary_decision and boundary_decision["decision"]!="continue":
                                pacing_closed=serial_pacing.apply_boundary(latest,param,boundary_decision["decision"])
                                if pacing_closed:
                                    job["planned_end"]=planned_count(latest)
                                    if boundary_decision["decision"]=="finish":
                                        guard_chapter(latest,require_chapter(latest,param))
                                        tail=self._queue_steps(latest,serial_final_steps(latest))
                                        job["total"]+=len(tail)-len(work[offset+1:])
                                        work[offset+1:]=tail
                                    elif serial_pacing.clear_next_auto_outline(latest,param):
                                        for i in range(offset+1,len(work)):
                                            if work[i]["kind"]=="write" and work[i]["value"]==param+1:
                                                if not any(s["kind"]=="fill_outline" and s["value"]==param+1
                                                           for s in work[offset+1:i]):
                                                    work.insert(i,{"kind":"fill_outline","value":param+1})
                                                    job["total"]+=1
                                                break
                            if (action in {"write", "plot_recheck"} or pacing_closed) and self.plot_checks and not job.get("preview"):
                                boundary = param
                                if not serial_pacing.enabled(latest) or serial_pacing.settled_end(latest,boundary):
                                    volume_review = macro_book_review.volume_progress_review(latest, boundary)
                                if volume_review and action == "plot_recheck" and plot.stale_chapters(latest, boundary):
                                    volume_review = None
                                if volume_review:
                                    history = latest.setdefault("volume_reviews", {})
                                    previous = latest.get("volume_review") or {}
                                    if previous.get("end"):
                                        history.setdefault(str(previous["end"]), previous)
                                    latest["volume_review"] = volume_review | {"at": now()}
                                    history[str(boundary)] = latest["volume_review"]
                                    while len(history) > 24:
                                        history.pop(min(history, key=int))
                            if job["action"]=="edit_book" and action=="revise" and not review_revision:
                                revision=latest["edit_revision"]
                                uid=latest["chapters"][param-1]["uid"]
                                if uid in revision["changes"] and uid not in revision["completed"]:
                                    revision["completed"].append(uid)
                            if action=="ending_audit":
                                revision = latest.get("edit_revision") or {}
                                editing_saved = (job["action"]=="edit_book" and not revision.get("finish_after_revision")
                                                 and not revision.get("plan_structure_changed"))
                                if job["action"]=="manuscript_audit" or editing_saved:
                                    latest["ending_audit"]["scope"]="saved_manuscript"
                            if artifact:
                                artifact.update(status="awaiting_review" if review_revision else "committed",
                                                phase="commit" if review_revision else "committed",saved_at=now())
                                latest["chapter_artifact"]=dict(artifact)
                                self._show_chapter_step(job,artifact)
                            if action == "outline" and not job.get("preview") and isinstance(result, list):
                                retitle_generated_chapters(latest["chapters"],[c["number"] for c in result],
                                                           title_suggestions)
                            elif (action=="fill_outline" and "title" in result and not job.get("preview")
                                  and not is_published_chapter(require_chapter(latest,param))):
                                retitle_generated_chapters(latest["chapters"],[param])
                            if action==shelf_originality.CHECK:
                                for title, names in result["name_overlaps"]:
                                    self._diag(job,"shelf_name_overlap",detail=f"与《{title}》有同名人物：{'、'.join(names)}。")
                                if result["status"]=="needs_rewrite":
                                    self._diag(job,"repair_scheduled",code="shelf_similarity",
                                               detail=f"与《{result['match']['title']}》的立项大纲高度相似，已安排重写。")
                                    work[offset+1:offset+1]=[{"kind":shelf_originality.REWRITE,"value":0}]
                                    job["total"]+=1
                            if action==shelf_originality.REWRITE and self.plot_checks:
                                work[offset+1:offset+1]=[{"kind":"plan_audit","value":0}]
                                job["total"]+=1
                            if job["action"] == "trial_20k" and action == "write" and not job.get("preview"):
                                remaining_writes = [s for s in work[offset+1:] if s.get("kind") == "write"]
                                if not remaining_writes:
                                    written_now = [c for c in latest["chapters"] if (c.get("body") or "").strip()]
                                    words_now = sum(count(c["body"]) for c in written_now)
                                    if (words_now < 20000 or len(written_now) < 8) and len(written_now) < planned_count(latest) and job.get("trial_extensions", 0) < 4:
                                        next_n = len(written_now) + 1
                                        ext = []
                                        if next_n > len(latest["chapters"]):
                                            ext.append({"kind": "outline", "value": 1, "start": next_n})
                                        elif not latest["chapters"][next_n - 1]["outline"].strip():
                                            ext.append({"kind": "fill_outline", "value": next_n})
                                        ext.append({"kind": "write", "value": next_n})
                                        work[offset+1:offset+1] = ext
                                        job["total"] += len(ext)
                                        job["trial_extensions"] = job.get("trial_extensions", 0) + 1
                            if action in MACRO_REVIEW_STEPS:
                                extra=[]
                                if result.get("pending"):
                                    if offset+1==len(work) or work[offset+1]["kind"]!="macro_submission_confirm":
                                        extra=[{"kind":"macro_submission_confirm","value":0}]
                                elif job["action"] in SERIAL_JOBS:
                                    extra=self._serial_completion_repair(latest,result,job)
                                    if extra:
                                        extra.append({"kind":MACRO_REVIEW_STEPS[0],"value":0})
                                work[offset+1:offset+1]=extra
                                job["total"]+=len(extra)
                        if (not skip and action in {"signing_review","debut_review","full_submission_finish","opening_check","submission_audit"}
                                and isinstance(result,dict) and result.get("status")=="needs_verification"):
                            if note:=scoring.verification_note(result):
                                job["assessment_notice"]=f"{label}已保存，{note}。请在作品评估中复核。"
                        negative=(action in {"plan_audit","ending_audit","submission_audit"}
                                  and not skip and result.get("status")!="passed")
                        low_opening=(action=="opening_check" and not skip and job["action"]=="autobook"
                                     and result.get("status")!="unavailable"
                                     and self._needs_opening_repair(result)
                                     and job.get("opening_repair_rounds",0)<1)
                        if negative or low_opening:
                            extra=self._acceptance_repair_steps(latest,action,result,job)
                            if extra:
                                review_code={"plan_audit":"plan_review","ending_audit":"ending_review",
                                             "submission_audit":"submission_review",
                                             "opening_check":"opening_review"}[action]
                                self._diag(job,"repair_scheduled",code=review_code)
                                work[offset+1:offset+1]=extra
                                job["total"]+=len(extra)
                                _merge_pending_reviews(job, work, offset+1)
                                job["done"]+=1
                            elif low_opening:
                                job["done"]+=1
                            else:
                                issues=result.get("issues",[])
                                evidence=scoring.verification_note(result) if action=="submission_audit" else ""
                                if evidence:
                                    issues=[i for i in issues if i.get("severity")=="blocking"]
                                details=redact_text("\n".join(([evidence] if evidence else [])+[issue["reason"] for issue in issues[:8]]))
                                report=redact_text(result.get("report",""))
                                error={"plan_audit":"总纲交叉验收","ending_audit":"正文已齐，但完结验收",
                                       "submission_audit":"番茄完本签约预审"}[action]+(
                                    "待核实" if result["status"]=="needs_verification" else "待修订")
                                error+="："+(details or report)
                                deferred.append(step | ({"hint":details[:1400]} if details else {}))
                                job["problems"].append({"label":label,"reason":error,"blocked":False})
                        else:
                            job["done"] += 1
                    else:
                        remainder=step.copy()
                        if (action=="opening_check" and job["action"]=="opening_check"
                                and not paused_step and isinstance(result,dict)
                                and result.get("status")=="unavailable" and latest["revision"]==p["revision"]):
                            save_assessment(latest,action,result)
                        if (rejected and param<=len(latest["chapters"])
                                and (artifact is None or latest["chapters"][param-1]["uid"]==artifact["chapter_uid"])):
                            latest["chapters"][param-1]["plot_rejected"]=rejected
                        if partial and action=="outline" and chapter_layout(latest)==chapter_layout(p):
                            self._commit_step(latest,action,param,partial)
                            retitle_generated_chapters(latest["chapters"], (c["number"] for c in partial))
                            remainder.update(value=param-len(partial),start=step["start"]+len(partial))
                            error += f" 已保存章号明确且连续的前 {len(partial)} 章，只需补齐其余章。"
                            recover = True
                        elif partial and action in {"write","redraft","revise"} and (
                                self._matches_chapter_step(latest,artifact,artifact_notes,job["preview"])
                                if artifact else latest["revision"]==p["revision"]):
                            c=require_chapter(latest,param)
                            c["proposed_edit"] = {"hash":digest(c["body"]),"body":partial,"action":"oversize"}
                            failure_data["candidate_saved"]=True
                            if artifact:
                                c["proposed_edit"].update(based_on=artifact["based_on"],chapter_uid=c["uid"])
                                if failure_data.get("code") == "length_out_of_range":
                                    if (artifact.get("candidate") or {}).get("body") != partial:
                                        artifact.update(candidate={"body":partial},receipt=None,phase="draft")
                                    artifact.update(context_revision=latest["revision"]+1,saved_at=now())
                                    latest["chapter_artifact"]=dict(artifact)
                                    self._show_chapter_step(job,artifact)
                        if fallback:
                            count_left=remainder["value"]
                            repl=[{"kind":"outline","value":1,"start":i} for i in
                                  range(remainder["start"],remainder["start"]+count_left)]
                            work[offset+1:offset+1]=repl
                            job["total"]+=count_left-1
                            error+=" 接下来改为逐章补纲。"
                        elif action=="cast_scan" and not paused_step and not hard:
                            soft = True
                            error += " 这一章的人物状态先留空，写作继续；可稍后单独追一次。"
                        else:
                            if not blocked and not paused_step:
                                remainder.update(failed=True)
                                remainder["failure" if artifact else "hint"]=error[:300]
                            deferred.append(remainder)
                        if not paused_step:
                            job["problems"] = job["problems"] + [{"label":label,"reason":error,"blocked":blocked,
                                                                 "rerouted":fallback or soft}]
                    latest["usage"].extend(retry_charges)
                    if charged is not None:
                        if error:
                            charged["failed"] = True
                        latest["usage"].append(charged)
                    latest["usage"].extend(guard_charges)
                    if job.get("finish_after_batch") and not error and not deferred and offset+1==len(work):
                        if not manuscript_complete(latest):
                            tail=daily_serial_steps(latest,serial_pacing.limit(latest) if serial_pacing.running(latest)
                                                    else planned_count(latest),guarded=self.plot_checks)
                            queued=self._queue_steps(latest,tail)
                            work.extend(queued)
                            job["total"]+=len(queued)
                        job.pop("finish_after_batch",None)
                    job["remaining"] = deferred + work[offset+1:]
                    if not error and not deferred and job["state"]=="running" and not hard:
                        job.pop("error_info",None)
                        job.pop("last_failure",None)
                    if error and not paused_step:
                        if hard:
                            failure_data["code"] = job["error_info"]["code"]
                        failure_data.setdefault("code",reason_code(error) or "step_failure")
                        info_code = (job.get("error_info") or {}).get("code")
                        if info_code in {None, "task_error"}:
                            job["error_info"] = task_error_info(failure_data["code"])
                        elif info_code in PROVIDER_STOPS:
                            failure_data["code"] = info_code
                        failure_data["can_resume"]=bool(job["remaining"])
                        if not blocked and not fallback and not recover and not soft:
                            # Later blocked steps must not displace the request that caused the stop.
                            job["last_failure"]=self._diagnostic_ids(job) | failure_data | {
                                "step":action,"chapter":param if action in CHAPTER_ACTIONS else None}
                    if not job["remaining"]:
                        # The last result and the obligation to settle it are a single commit.
                        job.update(state="finalizing", finalization_pending=True, message="正在进行最终结算…")
                    self._record_job(latest,job)
                    if volume_review and volume_review["warnings"]:
                        self._diag(job,"volume_review_warning",chapter=volume_review["end"],
                                   detail=volume_review["warnings"][0])
                    saved_words = (
                        count(result["body"])
                        if not error and action in {"write","redraft","revise","polish","compress"}
                           and isinstance(result, dict) and isinstance(result.get("body"), str)
                        else None
                    )
                    used_m = getattr(self.provider, "active_model_name", lambda: "")()
                    if used_m and isinstance(job.get("workflow_trace"), dict):
                        job["workflow_trace"]["active_model"] = used_m
                    diag_extra = dict(failure_data)
                    if error and reason_code(error)=="local_patch_review":
                        diag_extra["detail"]=error.partition("\n")[2] or error
                    if saved_words is not None:
                        diag_extra["result_words"] = saved_words
                    if not error and "detail" not in diag_extra:
                        if action == "outline":
                            diag_extra["detail"] = f"{label}已生成"
                        elif action in {"write", "redraft"}:
                            audit = (result or {}).get("plot_audit") or {}
                            rounds = audit.get("repair_rounds", 0)
                            diag_extra["detail"] = (f"第 {param} 章经 {rounds} 轮返修后重新验收通过，正文已保存"
                                                    if rounds and audit.get("passed") else f"第 {param} 章初稿已完成")
                        elif action == "review":
                            diag_extra["detail"] = f"第 {param} 章优化审阅已完成"
                        elif action == "revise" and skip:
                            diag_extra["detail"] = f"第 {param} 章定点修补跳过，原稿保留。"
                        elif action == "revise":
                            diag_extra["detail"] = (f"第 {param} 章修订对照待确认" if review_revision else
                                                    f"第 {param} 章优化改稿已保存")
                        elif action == "plot_recheck":
                            diag_extra["detail"] = f"第 {param} 章前后衔接复核已通过"
                        elif action=="opening_check" and not skip and result.get("status")=="unavailable":
                            diag_extra["detail"]=result["report"]
                        elif action in {serial_stage_review.ACTION,serial_pacing.REVIEW}:
                            diag_extra["detail"]=result["reason"] or "未发现需要调整本批章纲的线索。"
                        else:
                            diag_extra["detail"] = f"{label}已完成"
                    if not paused_step and (action!="opening_check" or skip or error or result.get("status")!="unavailable"):
                        self._diag(job,"step_failed" if error else "step_saved",step=action,
                                   chapter=param if action in CHAPTER_ACTIONS else None,
                                   error=error,elapsed_ms=int((time.monotonic()-step_started)*1000),**diag_extra)
                    if job["state"] == "finalizing":
                        # No other command may interleave between these two durable commits.
                        self._finish_job(job)
                        return
                    if error and self.serial_length and failure_data.get("candidate_saved") and (
                            failure_data.get("code") == "length_out_of_range" or artifact and artifact.get("length_redraft")):
                        break
                    if (error and not fallback and not recover and (job["action"] in BOOK_ACTIONS or rejected or action in {"plan_audit","ending_audit","full_submission_scan",shelf_originality.CHECK,shelf_originality.REWRITE,*MACRO_REVIEW_STEPS})
                            and action!="cast_scan"):
                        break  # Everything after this checkpoint depends on the missing planning or prose.
                    if (job["action"] in SERIAL_JOBS and action=="ending_audit" and deferred):
                        break
                    if hard or (error and HARD_STOP.search(error)):
                        break  # Bad key, no permission, or empty balance: retrying cannot help.
            with self.lock:
                self._finish_job(job)
        except Problem as exc:
            self._fail_run(job,str(exc),exc)
        except Exception as exc:
            self._fail_run(job,"任务异常停止，已保存的内容仍然保留。",exc,unexpected=True)
        finally:
            with self._task_state:
                self._task_state.notify_all()
            self.provider.clear_hard_error(job["id"],job.get("run_id"))
            self.provider.context()

    def _finish_job(self, job):
        """Re-enterable from finalizing, without the previous process's work list."""
        pid = job["project"]
        latest = self._current_step_project(job) if self.durable_steps else self.library.read(pid)
        stopped = job["state"]=="stopping" and bool(job["remaining"])
        failed = next((x for x in reversed(job["problems"]) if not x["blocked"] and not x.get("rerouted")),None)
        if stopped:
            state, message = "stopped", job.get("dependency_pause") or f"已暂停，完成 {job['done']}/{job['total']} 步，可继续。"
        elif job["remaining"]:
            state, message = ("error", f"已保存 {job['done']}/{job['total']} 步，"
                              f"余 {len(job['remaining'])} 步；"+(failed["label"]+"："+failed["reason"] if failed else "等待前置章节。"))
        else:
            state, message = "done","任务完成，结果已保存。"
            finished = latest
            if (serial_pacing.running(finished) and
                    len(written_prefix_chapters(finished)) >= serial_pacing.limit(finished)):
                state, message = ("error", f"已达弹性连载安全上限 {serial_pacing.limit(finished)} 章，"
                                  "已写正文已保存，卷末或完结条件仍未满足。")
            elif job["action"]=="autobook":
                if self.plot_checks and (plot.stale_chapters(finished) or
                        sum(bool(c["body"].strip()) for c in finished["chapters"])!=planned_count(finished)):
                    raise Problem("正文或剧情验收记录不完整，未标记成书成功；请重新点击一键写到完结补齐。")
                if not ending_accepted(finished):
                    raise Problem("正文已齐，但完结核对尚未通过，不能标记成书完成。")
                pf=submission_review.current_preflight(finished) or (
                    submission_review.preflight(finished) if self.submission_checks else {})
                if self.submission_checks:
                    word_issue=next((i for i in pf.get("issues",[])
                                     if i.get("kind")=="word_count" and i.get("severity")=="blocking"),None)
                    if word_issue:
                        raise Problem(f"全书正文篇幅未达红线：{word_issue['reason']}")
                message=f"第 1–{planned_count(finished)} 章正文已齐，剧情验收和完结核对通过。"
                if pf.get("blocking"):
                    message+="投稿前本地检查有待处理项，可在作品评估中查看。"
            elif job["action"]=="manuscript_audit":
                message="现稿完本核对通过，结果已保存。已写正文保留；逐章验收另计。"
            elif job["action"]=="plan_only":
                message="总纲与分卷已准备好。可以查看、用修订助手调整，或开始写正文。"
            elif job["action"]=="trial_20k":
                w_chs=written_prefix_chapters(finished)
                w_words=sum(count(c["body"]) for c in w_chs)
                message=f"开篇试水稿已生成（共 {len(w_chs)} 章 / {w_words:,} 字）。作品评估页可查看申签条件和当前预审结果。"
            elif job["action"]==short_story.ACTION or (job["action"] in SERIAL_JOBS and short_story.is_story(finished)):
                report=short_story.current(finished)
                if report.get("status")=="needs_revision":
                    state,message="error","短故事正文已齐，整篇审核发现待修问题，请在评估页查看。"
                elif report.get("status")=="needs_verification":
                    message="短故事正文已齐，整篇审核仍有问题待核实，请在评估页查看。"
                elif report.get("status")=="passed":
                    message="短故事已通过整篇审核，可以导出完整稿。"
                else:
                    message="本批短故事正文已保存。"
            elif job["action"] in SERIAL_JOBS:
                w_chs=[c for c in finished["chapters"] if (c.get("body") or "").strip()]
                w_words=sum(count(c["body"]) for c in w_chs)
                message=f"已完成本次连载更新（当前累计 {len(w_chs)} 章 / {w_words:,} 字）。"
                if self.plot_checks and manuscript_complete(finished):
                    macro=macro_book_review.current_report(finished)
                    if ending_accepted(finished) and macro.get("status")=="passed":
                        message+="完结验收和全书骨架预审已通过。"
                    elif macro.get("status")=="needs_revision":
                        state="error"
                        message="正文已齐，但全书骨架预审仍有阻断项。两处原文和问题已保存到评估页。"
                    else:
                        message+="正文已齐，完结或全书预审仍待核实，可在评估页查看。"
            elif job["action"]=="edit_book":
                message="修订版的已写章节已完成复审。"
                if stage := job.get("deferred_commercial_stage"):
                    threshold = commercial_review.STAGES[stage][0]
                    name = "申签" if stage == "signing" else "首秀"
                    message=f"修订已保存。当前连续正文未满 {threshold:,} 字，达到门槛后可重新进行{name}预审。"
        if state=="done" and job["action"]=="edit_book" and (latest.get("edit_revision") or {}).get("review"):
            message="候选稿已通过复核，请在修订助手里对照并决定是否采用。"
        elif state=="done" and job["action"]=="edit_book":
            revision=latest["edit_revision"]
            unrevised=set(revision["changes"])-set(revision["completed"])-set(revision.get("skipped", {}))
            if unrevised:
                raise Problem("仍有局部修订章节未完成，请从已保存记录继续。")
            if skipped := revision.get("skipped"):
                message += f"其中 {len(skipped)} 章定点修补跳过，原稿与复核原因已保留。"
            revision.update(status="done",finished_at=now())
        if state=="done" and job.get("assessment_notice"):
            message=("" if message=="任务完成，结果已保存。" else message+" ")+job["assessment_notice"]
        retry_count=job.get("retries",0)+job.get("format_retries",0)
        if retry_count:
            message += f"（本任务累计自动重试 {retry_count} 次）"
        if job["action"]=="edit_book":
            edits=(latest.get("edit_revision") or {}).get("changes",{}).values()
            escalations=[record["detail"] for edit in edits for record in edit.get("patch_escalations",())]
            if escalations:
                message += " " + "".join(escalations)
        if state == "done" and self.finalize_delivery:
            self.finalize_delivery(latest, job)
        # Publish terminal state to memory only after the database has committed.
        terminal = job | {"state":state, "message":message, "finalization_pending":False}
        if state == "stopped":
            if (terminal.get("error_info") or {}).get("code") not in PROVIDER_STOPS:
                terminal["error_info"] = task_error_info("dependency_pause" if job.get("dependency_pause") else "user_stopped")
        elif state == "error":
            terminal.setdefault("error_info", task_error_info((job.get("last_failure") or {}).get("code") or "task_error"))
        else:
            terminal.pop("error_info", None)
        _wf_finish(terminal, failed=(state == "error"))
        self._record_job(latest,terminal)
        job.clear()
        job.update(terminal)
        event={"done":"task_finished","stopped":"task_paused","error":"task_failed"}[state]
        terminal=job.get("last_failure",{}) if state=="error" else {}
        self._diag(job,event,error=message if state=="error" else None,**terminal)

    def _fail_run(self, job, message, error, *, unexpected=False):
        hard = self.provider.hard_error(job["id"],job.get("run_id"))
        info = error_info(hard or error)
        if hard:
            message = _retry_wait_message(hard) or str(hard)
        message = redact_text(str(message))
        self._diag(job,"task_failed",error=error,code="unexpected" if unexpected else reason_code(error) or "step_failure",
                   include_trace=unexpected,can_resume=resumable_checkpoint(job))
        with self.lock:
            if self.durable_steps:
                try:
                    latest=self._current_step_project(job)
                    checkpoint = latest["task_checkpoint"]
                    if checkpoint.get("state") == "done":
                        job.update(checkpoint)
                        return
                    if checkpoint.get("finalization_pending") and getattr(error,"delivery_error",None):
                        latest["delivery"] = error.delivery_error
                    checkpoint = checkpoint | {"state":"error", "message":message, "error_info":info}
                    self._record_job(latest,checkpoint)
                    job.clear()
                    job.update(checkpoint)
                    return
                except (Problem,OSError):
                    pass
            job.update(state="error",message=message,error_info=info)

    @staticmethod
    def _opening_factual_flaw_issues(result):
        flaw_pat = re.compile(r"矛盾|穿帮|前后不一|时间|日期|称谓|错位|逻辑硬伤|不一致")
        return [
            i for i in (result.get("issues") or [])
            if isinstance(i, dict) and isinstance(i.get("chapter"), int) and 1 <= i["chapter"] <= 3
            and i.get("quote_verified") is not False and str(i.get("quote") or "").strip()
            and flaw_pat.search(str(i.get("reason") or "")) and str(i.get("fix") or "").strip()
        ]

    @staticmethod
    def _opening_factual_flaw_targets(result):
        return sorted({i["chapter"] for i in Desk._opening_factual_flaw_issues(result)})

    @staticmethod
    def _needs_opening_repair(result):
        score = result.get("score") or {}
        if result.get("status") in {"needs_verification", "unavailable"}:
            return False
        total_score = score.get("final_score", score.get("total"))
        if total_score is not None and total_score < 80:
            return True
        has_blocking = any(
            isinstance(i, dict) and isinstance(i.get("chapter"), int) and 1 <= i["chapter"] <= 3
            and i.get("severity") == "blocking"
            and str(i.get("quote") or "").strip() and str(i.get("fix") or "").strip()
            and i.get("kind") not in {"title", "safety", "originality"}
            for i in (result.get("issues") or [])
        )
        if has_blocking:
            return True
        flaw_issues = Desk._opening_factual_flaw_issues(result)
        if flaw_issues:
            # High-score openings (>=85) with only non-blocking detail warnings: only repair when verbatim quotes allow surgical local_patch.
            if total_score is not None and total_score >= 85:
                return any(str(i.get("quote") or "").strip() for i in flaw_issues)
            return True
        return False

    def _acceptance_repair_steps(self,p,action,result,job):
        if result.get("retention"):
            from retention import edit_findings
            result=dict(result,issues=list(result.get("issues",[]))+edit_findings(result["retention"]))
        if job["action"] in SERIAL_JOBS and action=="ending_audit" and result["status"]=="needs_revision":
            return self._serial_completion_repair(p,result,job)
        if action=="opening_check":
            if (job["action"]!="autobook" or job.get("opening_repair_rounds",0)>=1
                    or not Desk._needs_opening_repair(result)):
                return []
            score = result.get("score") or {}
            total_score = score.get("final_score", score.get("total"))
            has_blocking = any(
                isinstance(i, dict) and isinstance(i.get("chapter"), int) and 1 <= i["chapter"] <= 3
                and i.get("severity") == "blocking"
                and str(i.get("quote") or "").strip() and str(i.get("fix") or "").strip()
                and i.get("kind") not in {"title", "safety", "originality"}
                for i in (result.get("issues") or [])
            )
            flaw_issues = Desk._opening_factual_flaw_issues(result)
            flaw_targets = sorted({i["chapter"] for i in flaw_issues})
            protected = set(job.get("protected_existing", []))

            # High-score opening (>=85) with ONLY minor non-blocking factual warnings -> surgical paragraph local_patch (never bloat a 96-point opening!).
            if (total_score is not None and total_score >= 85
                    and not has_blocking and flaw_issues):
                from book_editor import build_chapter_local_patch

                by_ch = {}
                for issue in flaw_issues:
                    ch_num = issue.get("chapter")
                    q = str(issue.get("quote") or "").strip()
                    if isinstance(ch_num, int) and 1 <= ch_num <= min(3, len(p["chapters"])) and q:
                        by_ch.setdefault(ch_num, []).append({
                            "chapter": ch_num, "quote": q, "reason": issue.get("reason", ""),
                            "fix": issue.get("fix") or issue.get("reason", ""),
                            "severity": "warning", "category": "opening_detail",
                        })
                queued = {}
                t1_targets = []
                for n in sorted(by_ch):
                    ch_row = p["chapters"][n - 1]
                    if ch_row["uid"] in protected or is_published_chapter(ch_row) or not ch_row.get("body", "").strip():
                        continue
                    included, lp_spec = build_chapter_local_patch(ch_row["body"], by_ch[n], edit_scope="paragraph")
                    if included and lp_spec:
                        t1_targets.append(n)
                        queued[ch_row["uid"]] = {
                            "local_patch": lp_spec,
                            "audit_findings": included,
                            "instruction": "；".join(f"{x['reason']}（改法：{x['fix']}）" for x in included)[:2400],
                        }
                if t1_targets and len(t1_targets) == len(by_ch):
                    self.library.checkpoint(p["id"], "开篇细节局部自动修复前")
                    p["edit_revision"] = {
                        "source_id": p["id"], "source_title": p["title"], "source_revision": p["revision"],
                        "approved_at": now(), "impact_tier": "T1", "auto_opening_patch": True,
                        "dependency_rechecks": [], "dependency_reasons": {},
                        "summary": "开篇盲测细节自动局部精修（限 1 轮）",
                        "changes": queued, "completed": [], "status": "pending", "finish_after_revision": False,
                    }
                    job["opening_repair_rounds"] = job.get("opening_repair_rounds", 0) + 1
                    steps = [{"kind": "revise", "value": n} for n in t1_targets] + [{"kind": "opening_check", "value": 0}]
                    if manuscript_complete(p) and p.get("ending_audit"):
                        steps.extend([{"kind": "submission_preflight", "value": 0},
                                      {"kind": "ending_audit", "value": planned_count(p)}])
                    return steps
                # Never escalate un-anchored minor warnings on a >=85 opening into whole-chapter rewrites.
                return []

            targets=sorted({i["chapter"] for i in result.get("issues",[])
                            if type(i.get("chapter")) is int and 1<=i["chapter"]<=min(3,len(p["chapters"]))
                            and i.get("quote_verified") is not False
                            and str(i.get("quote") or "").strip() and str(i.get("fix") or "").strip()})
            if not targets:
                return []
            # If high score (>=72) and explicit factual/timeline flaw found, only rewrite those specific chapters;
            # STILL cover every skipped written chapter in [min(affected)..written_opening_end] via plot_recheck so dependency_hash never breaks!
            if flaw_targets and set(targets)==set(flaw_targets):
                affected = [n for n in flaw_targets if n <= len(p["chapters"]) and p["chapters"][n-1]["body"].strip()]
                targets = affected
            else:
                affected=[n for n in range(min(targets),4)
                          if n<=len(p["chapters"]) and p["chapters"][n-1]["body"].strip()]
            if not affected or any(p["chapters"][n-1]["uid"] in protected or is_published_chapter(p["chapters"][n-1]) for n in affected):
                return []
            job["opening_repair_rounds"]=job.get("opening_repair_rounds",0)+1
            hint=(result.get("report","")+"\n"+boxed(result.get("issues",[])))[:1500]
            sync_hint=(f"前置开篇第 {min(targets)} 章已按开篇盲测修订，请对照修订后的前文核对本章因果、"
                       "人物态度、物品与时间衔接；有断层必须顺畅修补，无冲突则保持最小改动。")
            written_opening_end = max(
                (n for n in range(1, min(3, len(p["chapters"])) + 1) if p["chapters"][n-1]["body"].strip()),
                default=max(affected),
            )
            affected_set = set(affected)
            steps=[]
            for n in range(min(affected), written_opening_end + 1):
                if n in affected_set:
                    if n in targets:
                        steps.extend([{"kind":"review","value":n,"hint":"核对本章原句与读者受阻的原因，按本书赛道判断："+hint},
                                      {"kind":"revise","value":n,"hint":"按已定位的改法修订，保留本章已经兑现的爽点、甜点或线索："+hint}])
                    else:
                        steps.extend([{"kind":"review","value":n,"hint":sync_hint},
                                      {"kind":"revise","value":n,"hint":sync_hint}])
                elif p["chapters"][n-1]["body"].strip():
                    steps.append({"kind":"plot_recheck","value":n})
            steps.append({"kind":"opening_check","value":0})
            if manuscript_complete(p) and p.get("ending_audit"):
                steps.extend([{"kind":"submission_preflight","value":0},
                              {"kind":"ending_audit","value":planned_count(p)}])
            return steps
        if action=="submission_audit":
            blockers=[issue for issue in result["issues"] if issue["severity"]=="blocking"]
            targets={issue["chapter"] for issue in blockers}
            protected=set(job.get("protected_existing",[]))
            if (job["action"]!="autobook" or job.get("submission_repair_rounds",0)>=2
                    or not targets or len(targets)>3
                    or any(type(n) is not int or not 1<=n<=len(p["chapters"]) for n in targets)
                    or any(issue.get("kind") in {"title","originality"} for issue in blockers)
                    or any(p["chapters"][n-1]["uid"] in protected or is_published_chapter(p["chapters"][n-1]) for n in targets)):
                return []
            job["submission_repair_rounds"]=job.get("submission_repair_rounds",0)+1
            steps=[]
            end=planned_count(p)
            for n in sorted(targets):
                reasons="；".join(i["reason"] for i in blockers if i["chapter"]==n)[:1500]
                hint="修复本章的投稿预审问题："+reasons
                steps.extend([{"kind":"review","value":n,"hint":hint},{"kind":"revise","value":n,"hint":hint}])
            return steps+[{"kind":"submission_preflight","value":0},{"kind":"ending_audit","value":end},{"kind":"submission_audit","value":0}]
        if (action=="plan_audit" and job["action"] in BOOK_ACTIONS and narrative.plan_coverage_only(result)
                and not job.get("plan_coverage_retry")):
            job["plan_coverage_retry"]=True
            missing="；".join(issue["reason"] for issue in result["issues"])
            return [{"kind":"plan_audit","value":0,"hint":"只补齐遗漏的原文节点评审。"+missing[:1300]}]
        if (action=="plan_audit" and job["action"] in BOOK_ACTIONS
                and result["status"]=="needs_verification" and not job.get("plan_evidence_retry")):
            job["plan_evidence_retry"]=True
            details="；".join(issue["reason"] for issue in result.get("issues",[])[:8]) or result["report"]
            return [{"kind":"plan_audit","value":0,
                     "hint":"重新区分已定位的矛盾与未标章次的事件；逐项核对原文后再定结论。"+details[:1300]}]
        if (action=="ending_audit" and job["action"] in {"autobook","edit_book","manuscript_audit",*SERIAL_JOBS} and result["status"]=="needs_verification"
                and not job.get("ending_evidence_retry")):
            job["ending_evidence_retry"]=True
            details="；".join(issue["reason"] for issue in result.get("issues",[])[:8])
            return [{"kind":"ending_audit","value":planned_count(p),
                     "hint":"复核上一轮待核实的承诺：promise_results 中每条必须显式包含 id、status（已兑现务必填 \"fulfilled\"，未兑现填 \"unfulfilled\"，绝不可省略 status 字段）、chapter 与提供的 E 编号（或逐字原句）。"+details[:1300]}]
        if job["action"] not in BOOK_ACTIONS or result["status"]!="needs_revision":
            return []
        key="plan_repair_rounds" if action=="plan_audit" else "ending_repair_rounds"
        if job.get(key,0)>=2:
            return []
        hint=result.get("report","")+"\n"+boxed(result.get("issues",[]))
        if action=="plan_audit":
            job[key]=job.get(key,0)+1
            return [{"kind":"complete_master","value":0,"hint":hint},{"kind":"plan_audit","value":0}]
        end=planned_count(p)
        # Bounded 1-round T1 surgical local_patch for ending_audit hard issues (allows fixing <=5 early chapters
        # in-place with pre-patch snapshot + hash rebase, WITHOUT cascading middle-chapter plot_rechecks).
        if (action=="ending_audit" and job["action"] in {"autobook","manuscript_audit"}
                and job.get("ending_local_patch_rounds",0)<1):
            from book_editor import build_chapter_local_patch

            hard_by_ch={}
            for issue in result.get("issues",[]):
                ch_num=issue.get("chapter")
                q=(issue.get("quote") or "").strip()
                if ((issue.get("severity") or "blocking")=="blocking" and isinstance(ch_num,int)
                        and 1<=ch_num<=len(p["chapters"]) and q):
                    hard_by_ch.setdefault(ch_num,[]).append({
                        "chapter":ch_num,"quote":q,"reason":issue.get("reason",""),
                        "fix":issue.get("fix") or issue.get("reason",""),
                        "severity":"blocking","category":"resolution",
                    })
            queued={}
            t1_targets=[]
            for n in sorted(hard_by_ch):
                ch_row=p["chapters"][n-1]
                if is_published_chapter(ch_row) or not ch_row.get("body","").strip():
                    continue
                included, lp_spec = build_chapter_local_patch(ch_row["body"], hard_by_ch[n], edit_scope="paragraph")
                if included and lp_spec:
                    t1_targets.append(n)
                    queued[ch_row["uid"]]={
                        "local_patch":lp_spec,
                        "audit_findings":included,
                        "instruction":"；".join(x["reason"] for x in included)[:2400],
                    }
            if 1<=len(t1_targets)<=5 and len(t1_targets)==len(hard_by_ch):
                self.library.checkpoint(p["id"],"终审局部自动修复前")
                p["edit_revision"]={
                    "source_id":p["id"],"source_title":p["title"],"source_revision":p["revision"],
                    "approved_at":now(),"impact_tier":"T1","auto_ending_patch":True,
                    "dependency_rechecks":[],"dependency_reasons":{},
                    "summary":"完本终审硬伤自动局部精修（限 1 轮）",
                    "changes":queued,"completed":[],"status":"pending","finish_after_revision":False,
                }
                job["ending_local_patch_rounds"]=job.get("ending_local_patch_rounds",0)+1
                return [{"kind":"revise","value":n} for n in t1_targets]+[{"kind":"ending_audit","value":end}]
        if job["action"]!="autobook":
            return []  # Revision authority is limited to the confirmed chapter list.
        targets=sorted({i["chapter"] for i in result.get("issues",[])}) or [planned_count(p)]
        if len(targets)>3 or min(targets)<max(1,end-4) or any(is_published_chapter(p["chapters"][n-1]) for n in targets):
            return []
        if any(p["chapters"][n-1]["uid"] in job.get("protected_existing",[]) for n in targets):
            return []  # A resume/verification action must not silently rewrite old manuscripts.
        steps=[]
        for n in range(min(targets),end+1):
            if n in targets:
                steps.extend([{"kind":"review","value":n,"hint":"必须处理终局验收问题："+hint},
                              {"kind":"revise","value":n,"hint":"按终局验收意见修复，不要重新开坑："+hint}])
            else:
                steps.append({"kind":"plot_recheck","value":n})
        steps.append({"kind":"ending_audit","value":end})
        job[key]=job.get(key,0)+1
        return steps

    def _serial_completion_repair(self, project, report, job):
        """Patch anchored issues only in unchanged, unpublished serial drafts."""
        from book_editor import build_chapter_local_patch

        if (report["status"]!="needs_revision" or job.get("serial_completion_repairs",0)>=2
                or pending_revision(project)):
            return []
        chapters=project["chapters"]
        findings={}
        for issue in report.get("issues", []):
            n=issue.get("chapter")
            if (issue.get("severity","blocking")!="blocking" or type(n) is not int or not 1<=n<=len(chapters)
                    or issue.get("kind") in {"safety","originality","title","word_count"}):
                continue
            chapter=chapters[n-1]
            if (chapter.get("serial_generated_body")!=digest(chapter["body"]) or is_published_chapter(chapter)
                    or not plot.has_quote(chapter["body"], issue.get("quote"))):
                continue
            findings.setdefault(n, []).append(issue)
        changes, targets = {}, []
        for n, issues in sorted(findings.items()):
            chapter=chapters[n-1]
            included, patch=build_chapter_local_patch(chapter["body"], issues)
            if not patch or len(included)!=len(issues):
                continue
            changes[chapter["uid"]]={"local_patch":patch,"audit_findings":included,
                "instruction":"\n".join(x.get("fix") or x["reason"] for x in included)[:2400]}
            targets.append(n)
        if not targets:
            return []
        # _commit_step records changed facts and their verbatim downstream
        # witnesses. Only those dependencies may enter a scoped recheck queue.
        steps=[{"kind":"revise","value":n} for n in targets]
        self.library.checkpoint(project["id"], "连载完结自动修复前")
        project["edit_revision"]={"status":"pending","auto_serial_patch":True,
            "dependency_rechecks":[],"dependency_reasons":{},
            "source_id":project["id"],"source_title":project["title"],"source_revision":project["revision"],
            "approved_at":now(),"completed":[],"changes":changes,"summary":"连载完结原文局部修复"}
        job["serial_completion_repairs"]=job.get("serial_completion_repairs",0)+1
        return steps+[{"kind":"ending_audit","value":planned_count(project)}]


    def _plot_json(self,job,user,key,model,thinking,charges,validator,*,checkpointing=False,independent=False,
                   retry_prompt=None,format_limit=3):
        """Bounded retries, cancellation checks, and usage for every audit call."""
        one_shot = independent or user.startswith("【局部改稿】"+reader_response.REPAIR_MARKER)
        delays=[] if one_shot else list(self.retry_delays)
        format_retry=0 if one_shot else format_limit
        while True:
            self.provider.operation("independent_review" if independent else
                                    "局部改稿" if user.startswith("【局部改稿】") else
                                    "剧情修订" if user.startswith(plot.REPAIR_MARKER) else
                                    "内部审稿修订复核" if user.startswith("【内部审稿修订复核】") else "剧情验收")
            if job.get("state")!="running":
                raise Problem("任务已暂停，未提交待验收正文。")
            try:
                is_repair = user.startswith((plot.REPAIR_MARKER, "【局部改稿】"))
                if is_repair:
                    rep_m = (getattr(self.provider, "planned_model_name", None) or (lambda *a, **k: ""))(
                        "局部改稿" if user.startswith("【局部改稿】") else "剧情修订", model
                    )
                    _wf_enter(job, "repair", job.get("chapter_step", {}).get("chapter_number"), active_model=rep_m or None)
                plot_thinking = (step_uses_thinking("revise", thinking) if is_repair
                                 else (_normalize_thinking_mode(thinking) != "off") if independent
                                 else False)
                raw,reason,usage=self.provider.complete(key=key,model=model,
                    system=NARRATIVE_RULES,user=user,structured=True,thinking=plot_thinking,
                    max_tokens=6500 if format_retry==format_limit else 9500,
                    **({"prefer_secondary":True} if independent else {"prefer_utility":True} if not is_repair else {}))
                if self.track_usage:
                    actual = getattr(self.provider, "active_model_name", lambda: "")() or model
                    charges.append(meter(actual,"plot_audit",usage))
                if not checkpointing and job.get("state")!="running":
                    raise Problem("任务已暂停，未提交待验收正文。")
                if reason!="stop" or not raw:
                    raise plot.AuditError("剧情验收输出未完成")
                value=narrative.structured_json(raw)
                return validator(value)
            except (plot.AuditError,ValueError,TypeError) as exc:
                if not format_retry:
                    raise Problem("剧情验收格式不完整："+str(exc)) from None
                format_retry-=1
                job["format_retries"]=job.get("format_retries",0)+1
                self._diag(job,"retry_scheduled",phase="audit",attempt=job["format_retries"],
                           code="output_shape" if isinstance(exc,json.JSONDecodeError) else reason_code(exc) or "output_shape",error=exc)
                job["message"]="正在重试剧情验收格式，不会写入未经核对的记忆。"
                if retry_prompt:
                    user=retry_prompt()
                user+="\n上次格式问题："+redact_text(str(exc))[:240]+"。请按本次操作指定的结构输出完整 JSON。"
            except LengthFailure:
                raise  # Parsed prose is handled by the chapter length recovery path.
            except Problem as exc:
                if message := _retry_wait_message(exc):
                    raise Problem(message, retry_after=exc.retry_after) from None
                if error_info(exc)["code"] in PROVIDER_STOPS:
                    raise
                if not TRANSIENT.search(str(exc)) or not delays or job.get("retries",0)>=self._retry_budget(job):
                    raise
                delay=min(MAX_RETRY_WAIT,max(delays.pop(0),_retry_wait_seconds(exc)))
                job["retries"]=job.get("retries",0)+1
                self._diag(job,"retry_scheduled",phase="audit",attempt=job["retries"],
                           delay_seconds=delay,error=exc)
                job["message"]=f"剧情验收临时失败，{delay}秒后重试。"
                with self._task_state:
                    self._task_state.wait_for(lambda: job.get("state") != "running", timeout=delay)
                    if job.get("state") == "running":
                        job["message"]="正在重试剧情验收。"

    def _review_continuity(self, job, project, number, body, receipt, previous,
                           key, model, thinking, charges, *, checkpointing, cases=None, hook_prompt="", total=None,
                           artifact=None, notes=""):
        if cases is None:
            cases=plot.continuity_cases(project,number,body,receipt,previous)
        if not cases:
            return receipt
        job["message"]=f"第{number}章：正在对照前后原文复核剧情…"
        updates={}
        hooked = None
        # Only replay previously verified, scoped evidence. Revalidate it on resume,
        # preserving the original ids even if only one case remains in a batch.
        scope=plot.sig(plot.packed([plot.REVIEW_RULE_VERSION, number, total, digest(body), cases, hook_prompt]))
        saved=(artifact or {}).get("continuity_partial") or {}
        if saved.get("scope")!=scope:
            saved={"scope":scope,"batches":{}}
        def persist():
            if checkpointing and artifact is not None:
                artifact["continuity_partial"]=saved
                self._save_chapter_step(job,artifact,notes,charges)
        for start in range(0,len(cases),6):
            pending = {i:case | {"request_id":i} for i,case in enumerate(cases[start:start+6],1)}
            accepted=saved["batches"].setdefault(str(start),[])
            if accepted:
                rows,_=plot.collect_continuity(body,pending,{"results":accepted},project=project)
                updates.update(rows)
                accepted[:]=[r for r in accepted if r.get("id") not in pending]
            if hook_prompt and hooked is None and saved.get("hooks"):
                try:
                    hooked=plot.reconcile_due_hooks(body,number,total,receipt,saved["hooks"],project=project)
                except (plot.AuditError, TypeError, ValueError):
                    saved.pop("hooks",None)
            if not pending and (not hook_prompt or hooked is not None):
                continue
            def next_prompt():
                if hook_prompt and hooked is None:
                    return plot.focused_hook_review(project,number,total,body,receipt,cases=list(pending.values()))
                return plot.continuity_prompt(number,body,list(pending.values()))
            def collect(value):
                nonlocal hooked
                before=set(pending)
                rows, errors = plot.collect_continuity(body,pending,value,project=project)
                updates.update(rows)
                for idx in sorted(before - pending.keys()):
                    row=next(r for r in value["results"] if isinstance(r,dict) and str(r.get("id"))==str(idx))
                    accepted.append({"id":idx, **{k:row[k] for k in ("quote","reason","status","source_id") if k in row}})
                hook_added=False
                if hook_prompt and hooked is None:
                    try:
                        hooked = plot.reconcile_due_hooks(body,number,total,receipt,value,project=project)
                        saved["hooks"]={k:value[k] for k in ("hooks","secondary") if k in value}
                        hook_added=True
                    except plot.AuditError as exc:
                        errors.append(str(exc))
                if pending:
                    errors.insert(0,"跨章原文复核仅补核 results 编号 "+plot.packed(list(pending)))
                if errors:
                    if hook_added or before!=pending.keys():
                        persist()
                    raise plot.AuditError("；".join(errors))
            self._plot_json(job,next_prompt(),key,model,thinking,charges,collect,
                            checkpointing=checkpointing,retry_prompt=next_prompt,format_limit=2)
            if start+6<len(cases):
                persist()
        if artifact is not None:
            artifact.pop("continuity_partial",None)
        kept = {id(row) for row in hooked["issues"]} if hook_prompt else None
        issues=[updates.get(i,row) for i,row in enumerate(receipt["issues"]) if kept is None or id(row) in kept]
        if hook_prompt:
            receipt = hooked
        issues.extend(row for i,row in updates.items() if i<0)
        issues=[row for row in issues if row is not None]
        return receipt | {"issues":issues,"revision_lessons":plot.review_lesson_categories(issues, body),
                          "passed":receipt["passed"] and
                          not any(i["severity"]=="blocking" for i in issues)}

    @staticmethod
    def _apply_plot_memory(draft,receipt):
        # Replace all model-written memories with the independently
        # checked receipt. No stale state survives a body rewrite.
        fields={"境界":"rank","等级":"rank","修为":"rank",
                "生死":"condition","伤势":"condition","状态":"condition",
                "位置":"location","地点":"location","所在位置":"location",
                "知情":"knowledge","已知":"knowledge","知识":"knowledge","已知信息":"knowledge",
                "物品":"items","能力":"items","物品／能力":"items",
                "关系":"relations","阵营":"relations","关系／阵营":"relations"}
        events=[]
        for f in receipt["facts"]:
            field=fields.get(f["field"],f["field"])
            if f["kind"]=="fact" and field in CAST_FIELDS:
                events.append({"name":f["subject"],"field":field,"value":f["value"],"quote":f["quote"]})
            if f["kind"]=="fact" and f["field"] in {"持有人","owner"} and f["value"] and f["value"]!="持有人不明":
                events.append({"name":f["value"],"field":"items","value":f"持有{f['subject']}"[:280],"quote":f["quote"]})
        draft.update(plot_audit=receipt,summary=receipt["summary"],summary_auto=False,
                     continuity=plot.memory_text(receipt),cast_events=events,cast_body=digest(draft["body"]))

    def _guard_candidate(self,job,p,number,candidate,key,model,thinking,allow_repair=True,notes="",artifact=None,
                         *,action="write"):
        """The formal project and its memories are untouched during this loop."""
        from book_editor import is_style_health_patch, scene_receipt_context

        charges=[]
        receipt={}
        draft=dict(candidate)
        checkpointing=artifact is not None
        serial_pair=(job["action"] in SERIAL_JOBS and allow_repair
                     and (not artifact or artifact["action"]=="write"))
        independent_checked=bool(artifact and artifact.get("independent_checked"))
        repair_limit=artifact.get("repair_limit",DRAFT_REPAIR_LIMIT) if checkpointing else DRAFT_REPAIR_LIMIT
        redraft=(artifact.get("length_redraft") or {}) if artifact else {}
        length_candidate=redraft.get("state")=="ready"
        can_revise=allow_repair and (not redraft or length_candidate)
        if not can_revise:
            repair_limit=artifact["repair_rounds"] if checkpointing else 0
        original=require_chapter(p,number)
        if action == "plot_recheck":
            can_revise = can_revise and not is_published_chapter(original)
            repair_limit = min(repair_limit, 1)
        revision=p.get("edit_revision") or {}
        edits=(revision.get("changes") or {}).get(original["uid"]) or {}
        followup=edits.get("audit_findings",[]) if action=="revise" else []
        patch_mode="local_patch_diff" in draft
        locked_patch=patch_mode and locked_local_patch(revision, edits)
        chapter_light_edit=edits.get("edit_scope")=="chapter" and revision.get("assessment_patch")
        wording_patch=patch_mode and locked_patch and is_style_health_patch(revision)
        iterative=bool(action != "plot_recheck" and self.serial_length and artifact and artifact["action"]=="write" and can_revise and not patch_mode)
        length_failure=artifact.get("repair_length_failure","") if artifact else ""
        latest_repair=artifact["previous"][-1] if artifact and artifact.get("previous") else {}
        followup_continuity=[row for row in (latest_repair.get("receipt") or {}).get("issues",[])
                             if row.get("origin")=="continuity_review"]
        try:
            stale=plot.stale_chapters(p,number-1)
            rev_meta = p.get("edit_revision") or {}
            local_edit_exempt = bool(
                patch_mode
                or edits.get("local_patch")
                or rev_meta.get("auto_ending_patch")
                or rev_meta.get("auto_opening_patch")
                or (job.get("action") == "edit_book" and bool(rev_meta))
            )
            if stale and not local_edit_exempt:
                if not p.get("plan_audit"):
                    raise Problem(f"第{stale[0]}章及其后文验收哈希失配（原因：总纲账本 plan_audit 缺失，非正文问题），请点「锁定基线」或从快照恢复。")
                raise Problem(f"第{stale[0]}章及其后文的剧情记录待复核（正文或设定已变动），不能作为已确认事实继续写。")
            release=(artifact or {}).get("manual_release")
            if release:
                receipt=artifact["receipt"]
                if (action!="write" or original["body"].strip() or is_published_chapter(original)
                        or release["body_hash"]!=digest(draft["body"]) or release["task_id"]!=job["id"]
                        or receipt.get("body_hash")!=release["body_hash"]):
                    raise Problem("人工放行凭据与当前草稿不符。")
                # Keep the failed checks and evidence. Only this manuscript is released.
                receipt=receipt | {"passed":True,"ai_passed":False,"manual_release":release,
                                   "review_complete":False,
                                   "summary":receipt.get("summary") or plot.deterministic_chapter_digest(draft)}
                artifact["receipt"]=receipt
                self._apply_plot_memory(draft,receipt)
                return draft,None,None,charges
            can_rebuild=(action != "plot_recheck" and checkpointing and can_revise and not length_candidate and not patch_mode and not chapter_light_edit
                         and job["action"] in {"autobook","edit_book",*SERIAL_JOBS}
                         and not artifact.get("replacement_attempted"))
            last_attempt=repair_limit+int(can_rebuild)
            def can_retry(attempt, review):
                if not can_revise or any(i.get("resource_incomplete") for i in review.get("issues",[])):
                    return False
                if attempt<last_attempt:
                    return True
                if not iterative or not artifact["previous"] or review.get("repair_rounds")!=attempt:
                    return False
                previous=artifact["previous"][-1].get("receipt")
                if not previous:
                    return False
                def blockers(receipt):
                    return sum(item["severity"]=="blocking" for item in receipt.get("issues",[]))
                return blockers(review)<blockers(previous)

            for attempt in itertools.count(artifact["repair_rounds"] if checkpointing else 0):
                if attempt>last_attempt and not iterative:
                    break
                scenes=scene_receipt_context(draft) if patch_mode else []
                total=serial_pacing.story_total(p,planned_count(p))
                # Full quality gates remain mandatory for drafts. Local plot-only
                # checks collect or reuse reader evidence separately in plot.validate.
                quality=action not in {"refresh","plot_recheck"} or allow_repair
                local_findings=plot.local_review_blockers(p,number,draft["body"],quality=quality,literal_only=True)
                if local_findings:
                    prompt=""
                else:
                    prompt=plot.review_prompt(p,number,draft["body"],total,quality=quality,
                                              guidance=self._revision_guidance(p),serial_pair=serial_pair)
                    if wording_patch:
                        prompt+=("\n本次只在已授权段落内调整表达。复核是否引入新矛盾、破坏原有意思或事实。"
                                 "此前已存在的全书伏笔时机保留为评估建议，不要求在这个补丁中新增情节。")
                    if scenes and (old_receipt:=original.get("plot_audit")):
                        prompt+=("\n本章改过场景。根据修后正文重新核对事实、事件和线索。"
                                 "若原摘要或进展描述仍然完全准确，沿用对应文本。"
                                 +boxed({field:old_receipt.get(field,"") for field in ("summary","progress")}))
                body_hash=digest(draft["body"])
                prior_continuity=followup_continuity
                if (latest_repair.get("candidate") or {}).get("body")==draft["body"]:
                    prior_continuity=[]
                review_key=plot.sig(plot.packed({
                    "rules":plot.REVIEW_RULE_VERSION,"version":plot.VERSION,"uid":original["uid"],
                    "action":action,"total":total,"quality":quality,"serial_pair":serial_pair,
                    "wording_patch":wording_patch,"durable":self.durable_steps,
                    "specialists":checkpointing,"body":body_hash,"plan":plot.plan_hash(p,number),
                    "dependencies":plot.dependency_hash(p,number),"prompt":plot.sig(prompt),
                    "notes":notes,"followup":followup,"scenes":scenes,
                    "previous_continuity":prior_continuity,"local":local_findings,
                }))

                def matching_receipt(row):
                    return bool(row and row.get("review_key")==review_key and row.get("version")==plot.VERSION
                                and row.get("body_hash")==body_hash)

                saved_reviews=[(artifact or {}).get("receipt"),original.get("plot_audit"),
                               (original.get("plot_rejected") or {}).get("receipt"),
                               (p.get("chapter_artifact") or {}).get("receipt")]
                if checkpointing:
                    saved_reviews.extend(row.get("receipt") for row in reversed(artifact["previous"]))
                saved_reviews.extend(row.get("receipt") for row in reversed(p.get("chapter_artifact_history") or ())
                                     if row.get("chapter_uid")==original["uid"])
                # A repair attempt may still need its own receipt when it runs out of
                # rounds. On an explicit re-audit _prepare_chapter_step clears it.
                current_review=(artifact or {}).get("receipt")
                receipt=next((row.copy() for row in saved_reviews if matching_receipt(row)
                              and (action!="plot_recheck" or row["passed"])
                              and (action!="write" or row["passed"] or row is current_review)
                              and row.get("review_complete") and (row["passed"] or not followup
                                  or locked_patch and scope_limited_patch_review(
                                      row,edits.get("local_patch"),draft,number))),{})
                if length_candidate and receipt and all((receipt.get("checks") or {}).get(name) is True for name in plot.CHECKS):
                    old_pov=[row for row in receipt["issues"] if row.get("origin")=="code"
                             and row["reason"].startswith("第三人称叙述层混入")]
                    if old_pov and not plot.pov_mismatch_issue(p,number,draft["body"]):
                        issues=[row for row in receipt["issues"] if row not in old_pov]
                        receipt.update(issues=issues,passed=not any(row["severity"]=="blocking" for row in issues))
                        artifact["receipt"]=receipt
                        self._save_chapter_step(job,artifact,notes)
                if not receipt:
                    job["message"]=f"第{number}章：正在{'复核修订稿' if attempt else '验收剧情与事实'}…"
                    checked_before_followup=(artifact or {}).get("checked_before_followup")
                    cached=matching_receipt(checked_before_followup) and checked_before_followup.get("passed")
                    base_review=(artifact or {}).get("base_review")
                    if cached:
                        receipt=checked_before_followup.copy()
                    elif local_findings:
                        receipt=plot.local_rejection(p,number,draft["body"],local_findings)
                    else:
                        reuse_base=(matching_receipt(base_review) and (action!="plot_recheck" or base_review["passed"])
                                    and not (action=="write" and any(i.get("resource_incomplete")
                                                                    for i in base_review.get("issues",[]))))
                        def validate_review(value):
                            return plot.validate(p,number,draft["body"],value,quality=quality,finale=number==total,
                                                 omit_unproven=self.durable_steps,serial_pair=serial_pair,
                                                 wording_patch=wording_patch,recheck=action=="plot_recheck")
                        if reuse_base:
                            receipt=base_review.copy()
                        else:
                            initial={}
                            def validate_initial(value):
                                review=validate_review(value)
                                initial.update(value)
                                return review
                            receipt=self._plot_json(job,prompt,key,model,thinking,charges,
                                validate_initial,checkpointing=checkpointing)
                        gaps = [i["reason"] for i in receipt["issues"] if i.get("resource_incomplete")]
                        if gaps and not reuse_base:
                            # Extraction errors get one evidence pass, never a prose rewrite.
                            audit = receipt
                            retry = plot.resource_recheck_prompt(p,number,draft["body"],audit)
                            checked = self._plot_json(job,retry,key,model,thinking,charges,
                                lambda v:validate_review(plot.merge_resource_recheck(p,draft["body"],audit,initial,v)),
                                checkpointing=checkpointing,format_limit=1)
                            def accounts(review):
                                return {(r.get("subject"),r.get("field")) for r in review["facts"]
                                        if r.get("kind")=="fact" and r.get("field") in plot.RESOURCE_FIELDS}
                            if (accounts(audit) <= accounts(checked) and
                                    plot.resource_chains(audit["events"]).keys() <= plot.resource_chains(checked["events"]).keys()):
                                receipt = checked
                        due_review=plot.focused_hook_review(p,number,total,draft["body"],receipt) if checkpointing else ""
                        continuity=(allow_repair and job["action"] in SERIAL_JOBS
                                    or any(i.get("irreversible") for i in receipt["issues"]))
                        cases=plot.continuity_cases(p,number,draft["body"],receipt,prior_continuity) if continuity else []
                        if checkpointing and (due_review or cases) and not matching_receipt(base_review):
                            artifact["base_review"]=receipt | {"review_key":review_key}
                            self._save_chapter_step(job,artifact,notes,charges)
                        if due_review and not cases:
                            job["message"]=f"第{number}章：正在专项核对追读钩子的正文证据…"
                            receipt=self._plot_json(job,due_review,key,model,thinking,charges,
                                lambda v:plot.reconcile_due_hooks(draft["body"],number,total,receipt,v,project=p),
                                checkpointing=checkpointing)
                        if cases:
                            receipt=self._review_continuity(job,p,number,draft["body"],receipt,prior_continuity,
                                key,model,thinking,charges,checkpointing=checkpointing,cases=cases,
                                hook_prompt=due_review,total=total,artifact=artifact,notes=notes)
                    receipt["review_key"]=review_key
                    blockers=[i for i in receipt["issues"] if i["severity"]=="blocking"]
                    second=getattr(self.provider,"independent_review",None)
                    if (checkpointing and attempt>0 and allow_repair and not independent_checked and blockers
                            and second and second() and all(i.get("origin") not in {"code","continuity_review"} and i["category"] in plot.CHECKS
                                                            for i in blockers)):
                        source_ids={s for i in blockers for s in i.get("source_ids",[])}
                        citations=[]
                        lookup=getattr(self.library,"story_records",None)
                        if lookup and source_ids:
                            try:
                                citations=[r["data"] for r in lookup(p["id"],fact_ids=sorted(source_ids)[:16])
                                           if r["from_chapter"]<number]
                            except Problem as exc:
                                self._diag(job,"step_failed",phase="evidence_lookup",error=exc)
                        if not citations and source_ids:
                            citations=[f for f in plot.ledger(p,number-1)[1] if f["id"] in source_ids][:16]
                        areas=[{k:i.get(k) for k in ("category","quote","source_ids")} for i in blockers[:10]]
                        prompt=plot.review_prompt(p,number,draft["body"],total,quality=True,serial_pair=serial_pair)
                        prompt+=("\n你在独立复审。以下仅给争议位置和原文事实，不预设结论。"
                                 "对照两侧证据核实是否构成冲突，仍需填写完整审核结构。\n"
                                 +boxed({"本章待核对位置":areas,"前文原句与事实":citations}))
                        try:
                            alternative=self._plot_json(job,prompt,key,model,thinking,charges,
                                lambda v:plot.validate(p,number,draft["body"],v,quality=True,finale=number==total,
                                                       omit_unproven=False,serial_pair=serial_pair,
                                                       wording_patch=wording_patch,recheck=action=="plot_recheck"),
                                checkpointing=True,independent=True)
                            if alternative["passed"]:
                                if job["action"] in SERIAL_JOBS:
                                    alternative=self._review_continuity(job,p,number,draft["body"],alternative,
                                        prior_continuity,key,model,thinking,charges,checkpointing=True)
                            receipt=alternative | {"independent_review":True,"review_key":review_key}
                            independent_checked=True
                            artifact["independent_checked"]=True
                        except Problem as exc:
                            job["independent_failure"]=True
                            self._diag(job,"step_failed",phase="independent_review",error=exc,
                                       code=error_info(exc)["code"])
                            raise
                    if wording_patch:
                        receipt["review_scope"]="wording_patch"
                    if receipt["passed"] and followup:
                        if checkpointing and not cached:
                            artifact["checked_before_followup"]=receipt.copy()
                            self._save_chapter_step(job,artifact,notes,charges)
                        job["message"]=f"第{number}章：正在逐项复核原审核意见…"
                        def check_followup(value):
                            confirmed,unresolved=lessons.validate_followup(draft["body"],followup,value)
                            unchanged=False
                            if scenes and not unresolved:
                                explicit=[scene for scene in scenes if "边界原文编号" not in scene]
                                unchanged,seam_issue=(lessons.scene_continuity(draft["body"],explicit,value)
                                                      if explicit else (True,None))
                                if seam_issue:
                                    unresolved.append(seam_issue)
                                windows_unchanged,window_issues=lessons.window_continuity(draft["body"],scenes,value)
                                unresolved.extend(window_issues)
                                unchanged=unchanged and windows_unchanged
                            return confirmed,unresolved,unchanged

                        patch_bounds=({s["id"]:s["text"] for s in edits["local_patch"]["spans"]}
                                      if locked_patch and can_escalate_audit_patch(revision, edits) else None)
                        followup_prompt=lessons.followup_prompt(original["body"],draft["body"],followup,scenes=scenes,
                                                                patch_bounds=patch_bounds)
                        verification=None
                        if scenes and getattr(self.provider,"independent_review",lambda:False)():
                            try:
                                verification=self._plot_json(job,followup_prompt,key,model,thinking,charges,
                                    check_followup,checkpointing=checkpointing,independent=True)
                            except Problem as exc:
                                self._diag(job,"step_failed",phase="scene_continuity_review",error=exc)
                                if error_info(exc)["code"] in PROVIDER_STOPS or _retry_wait_message(exc):
                                    job["independent_failure"]=True
                                    raise
                        if verification is None:
                            verification=self._plot_json(job,followup_prompt,key,model,thinking,charges,
                                check_followup,checkpointing=checkpointing)
                        confirmed,unresolved,unchanged=verification
                        if unresolved:
                            receipt.update(passed=False,issues=receipt["issues"]+unresolved)
                        elif draft["body"]!=original["body"]:
                            receipt["audit_lessons"]=sorted(lessons.categories(
                                [finding for i,finding in enumerate(followup,1) if i in confirmed],original["body"]))
                            if unchanged:
                                receipt["scene_impact_verified"]=True
                    if receipt["passed"]:
                        remaining={i["category"] for i in receipt["issues"]}
                        prior=original.get("plot_audit") or {}
                        if original["body"]==draft["body"]:
                            for field in ("repair_lessons","audit_lessons"):
                                if prior.get(field):
                                    receipt[field]=sorted(set(prior[field])-remaining)
                        previous=artifact.get("previous",[]) if artifact else []
                        resolved=set()
                        for item in previous:
                            old=item.get("candidate") or {}
                            bad=(item.get("receipt") or {}).get("issues",[])
                            if old.get("body") and old["body"]!=draft["body"]:
                                resolved.update(lessons.categories(
                                    [i for i in bad if i["severity"]=="blocking"],old["body"]))
                        if resolved-remaining:
                            receipt["repair_lessons"]=sorted((resolved|set(receipt.get("repair_lessons",[])))-remaining)
                    receipt["review_complete"]=True
                receipt["scope"]=("book" if number==total else "volume" if
                    serial_pacing.settled_end(p,number) else "chapter")
                receipt["repair_rounds"]=attempt
                if checkpointing:
                    can_repair=can_retry(attempt,receipt)
                    phase="commit" if receipt["passed"] else "repair" if can_repair else "audit"
                    status="pending" if receipt["passed"] or can_repair else "rejected"
                    if receipt["passed"]:
                        artifact.pop("checked_before_followup",None)
                        job["message"]=f"第{number}章：审核已保存，等待正式提交。"
                    artifact.pop("base_review",None)
                    if artifact.get("receipt") != receipt or artifact.get("phase") != phase or artifact.get("status") != status:
                        artifact.update(receipt=receipt,phase=phase,status=status)
                        self._save_chapter_step(job,artifact,notes,charges)
                if checkpointing and job["state"]!="running":
                    raise Problem("任务已暂停，草稿和已完成的审核已保留。")
                if receipt["passed"]:
                    if (checkpointing and action=="write" and can_revise and not length_candidate
                            and not patch_mode and not chapter_light_edit and not job.get("preview")
                            and not original["body"].strip() and not short_story.is_story(p)
                            and not artifact.get("payoff_revision")):
                        target=reader_response.revision_target(receipt,number,draft["body"])
                        if target:
                            self._prepare_reader_revision(job,p,number,draft,receipt,key,model,thinking,
                                                          notes,charges,artifact,target)
                    saved_payoff = (artifact.get("payoff_revision") or {}).get("candidate") if checkpointing else None
                    if (saved_payoff and action != "plot_recheck" and can_revise and not length_candidate
                            and not locked_patch and not chapter_light_edit):
                        draft,receipt=self._review_saved_reader_revision(
                            job,p,number,draft,receipt,key,model,thinking,notes,charges,artifact,saved_payoff,
                            followup_continuity=followup_continuity,serial_pair=serial_pair)
                    self._apply_plot_memory(draft,receipt)
                    return draft,None,None,charges
                if (can_revise and (chapter_light_edit or locked_patch)
                        and scope_limited_patch_review(receipt, edits.get("local_patch"), draft, number)):
                    details="\n".join(i["reason"] for i in receipt["issues"] if i["severity"]=="blocking")
                    if chapter_light_edit:
                        raise Problem(f"第{number}章整章轻修后仍有未解决的审核意见，已保留现稿和候选稿。\n{details}")
                    if not can_escalate_audit_patch(revision,edits):
                        raise Problem(f"第{number}章定点修补未通过限定段落复核。意见涉及授权范围外，已保留原稿。"
                                      f"请退出本次修订，在修订助手选择涉及的章节并逐章确认。\n{details}")
                    raise Problem(f"第{number}章定点修补未通过限定段落复核。已保留现稿和候选稿。\n{details}")
                if not can_retry(attempt,receipt):
                    break
                rebuilding=can_rebuild and attempt==repair_limit
                current_round=attempt+DRAFT_REPAIR_LIMIT-repair_limit+1
                self._diag(job,"repair_scheduled",chapter=number,phase="repair",attempt=attempt+1,code="chapter_review")
                job["message"]=(f"第{number}章：正在另拟一版通过验收的候选稿…" if rebuilding else
                                f"第{number}章：正在局部修正重写稿的剧情问题…" if length_candidate else
                                f"第{number}章：按证据自动修订（第 {attempt+1} 轮）…" if iterative else
                                f"第{number}章：按证据自动修订（{current_round}/{DRAFT_REPAIR_LIMIT}）…")
                if patch_mode:
                    # ISS-053: Detect if audit rejected due to inconsistent mentions OUTSIDE the locked patch spans
                    # (or after 1 failed local_patch round) -> auto-unlock to whole-chapter light revision so we never
                    # bang into the same locked single paragraph 3 times in a row!
                    locked_spans = (edits.get("local_patch") or {}).get("spans") or []
                    replacements = {row["id"]:row["after"] for row in draft.get("local_patch_diff",[])}
                    locked_texts = [replacements.get(s["id"],s["text"]) for s in locked_spans]
                    blocking_issues = [i for i in (receipt.get("issues") or []) if isinstance(i, dict) and i.get("severity") == "blocking"]
                    outside_hit = False
                    for bi in blocking_issues:
                        if bi.get("category") == "audit_followup":
                            # Seam/followup checks intentionally cite boundary anchors adjacent to the window;
                            # let local_patch repair the seam within the window first (attempt>=1 still unlocks).
                            continue
                        bq = str(bi.get("quote") or "").strip()
                        br = str(bi.get("reason") or "")
                        if bq and locked_texts and not any(bq in lt or lt in bq for lt in locked_texts):
                            outside_hit = True
                            break
                        if not locked_patch and re.search(r"其他段|其余|全章|多处|仍为|仍有|未统一|称谓|名字|自相矛盾|B\d+", br):
                            outside_hit = True
                            break
                    if outside_hit or attempt >= 1:
                        if locked_patch:
                            details="\n".join(i["reason"] for i in blocking_issues[:3])
                            if wording_patch and not revision.get("review_before_commit"):
                                job.setdefault("skipped_patch_chapters", []).append(number)
                                job["skipped_patch_detail"] = details
                                warnings = [issue | {"severity": "warning"} for issue in blocking_issues]
                                return {"body": original["body"], "skipped_patch": warnings}, None, "", charges
                            raise Problem(f"第{number}章定点修补未通过限定段落复核。已保留现稿和候选稿。"
                                          +(f"\n{details}" if details else ""))
                        patch_mode = False
                        unlock_note = (
                            "【局部单段补丁已自动脱锁升级为本章轻修】请严格保留本章其余无关剧情、场景与字数，"
                            "一次性统一修净全章内所有涉事段落的称谓/人物名/逻辑矛盾，切勿遗漏任何段落。\n"
                            + str(edits.get("instruction") or "")
                        )
                        notes = (notes + "\n" + unlock_note).strip() if notes else unlock_note
                        job["message"] = f"第{number}章：检测到锚定段外仍有残留矛盾，自动脱锁升级为本章轻修（{current_round}/{DRAFT_REPAIR_LIMIT}）…"
                if patch_mode:
                    from book_editor import apply_local_patch, local_patch_prompt

                    task, material, shape, _limit=local_patch_prompt(p,original,edits,
                        feedback=[issue for issue in receipt.get("issues",[]) if issue.get("severity")=="blocking"])
                    prompt=(task+"\n输出 JSON 结构："+boxed(shape)+"\n作品资料：\n"+boxed(material))
                    def validate_patch(value):
                        try:
                            maximum = patch_acceptance_band(p,number)[1] if self.serial_length and locked_patch else None
                            return apply_local_patch(p,original,edits,value,maximum_words=maximum)
                        except Problem as exc:
                            raise plot.AuditError(str(exc)) from None
                    repaired=self._plot_json(job,prompt,key,model,thinking,charges,validate_patch,
                                             checkpointing=checkpointing)
                else:
                    if length_candidate:
                        repaired,length_failure=self._repair_length_candidate(
                            job,p,number,draft,receipt,key,model,thinking,charges)
                        if (repaired is None and action=="write" and self.serial_length
                                and length_failure.startswith(("局部修订段落过多","局部修订范围超过半章"))):
                            # Only new drafts can widen beyond the local patch budget.
                            # Re-enter the same length and plot gates before committing.
                            job["message"]=f"第{number}章：问题跨越多段，正在按原候选核对全章。"
                            self._diag(job,"repair_scheduled",chapter=number,phase="chapter_repair",
                                       code="chapter_review",detail=length_failure)
                            repaired,length_failure=self._repair_chapter_prose(job,p,number,draft,receipt,key,model,
                                thinking,notes,charges,artifact,attempt,False,followup,"",action=action)
                    else:
                        repaired=None
                        if self.serial_length and action=="write" and not rebuilding:
                            ceiling=serial_band(p,number)[1]
                            repaired,_=self._repair_length_candidate(
                                job,p,number,draft,receipt,key,model,thinking,charges,focused=True,ceiling=ceiling)
                        if repaired is None:
                            repaired,length_failure=self._repair_chapter_prose(job,p,number,draft,receipt,key,model,thinking,
                                notes,charges,artifact,attempt,rebuilding,followup,length_failure,action=action)
                    if repaired is None:
                        if checkpointing:
                            artifact.update(phase="repair" if attempt+1<last_attempt else "audit",
                                            repair_rounds=attempt+1,
                                            status="pending" if attempt+1<last_attempt else "rejected",
                                            repair_length_failure=length_failure)
                            if rebuilding:
                                artifact["replacement_attempted"]=True
                            self._save_chapter_step(job,artifact,notes,charges)
                        continue
                if iterative and (repaired["body"]==draft["body"] or any(
                        (row.get("candidate") or {}).get("body")==repaired["body"] for row in artifact["previous"])):
                    length_failure=f"第{number}章修订返回了已有版本，候选稿已保留。"
                    artifact.update(status="rejected",phase="audit",repair_rounds=attempt+1,
                                    repair_length_failure=length_failure)
                    self._save_chapter_step(job,artifact,notes,charges)
                    break
                if checkpointing:
                    artifact.pop("repair_length",None)
                    artifact.pop("repair_length_failure",None)
                    artifact.update(phase="audit",candidate=repaired,receipt=None,repair_rounds=attempt+1,
                                    previous=artifact["previous"]+[{"candidate":draft,"receipt":receipt}])
                    if rebuilding:
                        artifact["replacement_attempted"]=True
                    job["message"]=f"第{number}章：修订稿已保存，等待复核。"
                    self._save_chapter_step(job,artifact,notes,charges)
                followup_continuity=[row for row in receipt["issues"] if row.get("origin")=="continuity_review"]
                latest_repair={"candidate":draft}
                draft,receipt=repaired,{}
            blockers=[issue["reason"] for issue in receipt.get("issues",[]) if issue["severity"]=="blocking"]
            rounds=artifact["repair_rounds"] if checkpointing else receipt.get("repair_rounds",0)
            status=f"已尝试自动修改 {rounds} 轮。" if rounds else "未自动修改正文。"
            if any(i.get("resource_incomplete") for i in receipt.get("issues",[])):
                status+="资源记录缺证，继续时将复核原稿。"
            message=(length_failure or (f"第{number}章剧情验收仍有问题，候选稿和意见已保留。"+status)
                     + (" "+ "；".join(blockers[:3]) if blockers else ""))
        except Problem as exc:
            job["error_info"]=error_info(exc)
            message=str(exc)
        rejected={"body":draft["body"],"receipt":receipt,"at":now(),"reason":message}
        return draft,message,rejected,charges

    def _prepare_reader_revision(self,job,p,number,draft,receipt,key,model,thinking,notes,charges,artifact,target):
        # Persist the single attempt before the paid call. Resume can verify a saved
        # patch, but never requests a second commercial rewrite for this draft.
        attempt = {"signal":target["signal"], "attempts":1, "target":target}
        artifact["payoff_revision"] = attempt
        self._save_chapter_step(job,artifact,notes,charges)
        try:
            edited, reason = self._repair_length_candidate(job,p,number,draft,receipt,key,model,thinking,charges,
                                                           focused=True,reader_target=target,notes=notes)
        except Problem as exc:
            if job["state"]!="running":
                raise
            self._diag(job,"step_failed",chapter=number,phase="reader_payoff",error=exc)
            edited,reason=None,"局部修订请求未完成。"
        if edited:
            attempt["candidate"]=edited
        else:
            attempt.update(finished=True, reason=reason)
            field="pair_pacing" if target["signal"]=="pair" else "reader_response"
            receipt[field]["revision_status"]="kept"
        self._save_chapter_step(job,artifact,notes,charges)
        if job["state"]!="running":
            raise Problem("任务已暂停，原稿与读者修订进度已保存。")

    def _review_saved_reader_revision(self,job,p,number,draft,receipt,key,model,thinking,notes,charges,artifact,edited,
                                      *,followup_continuity=(),serial_pair=False):
        pair_repair=(receipt.get("pair_pacing") or {}).get("grade")=="stalled"
        review_key="pair_pacing" if pair_repair else "reader_response"
        job["message"]=f"第{number}章：正在复核已保存的兑现修订稿…"
        try:
            if job["state"]!="running":
                raise Problem("任务已暂停，已保存的兑现修订稿可继续复核。")
            verified=None
            lo,hi=serial_band(p,number) if self.serial_length else chapter_acceptance_band(p,number,notes)
            fits=lo<=count(edited["body"])<=hi
            if edited["body"]!=draft["body"] and fits:
                total=serial_pacing.story_total(p,planned_count(p))
                prompt=plot.review_prompt(p,number,edited["body"],total,quality=True,serial_pair=serial_pair)
                verified=self._plot_json(job,prompt,key,model,thinking,charges,
                    lambda value:plot.validate(p,number,edited["body"],value,quality=True,finale=number==total,
                                              omit_unproven=self.durable_steps,serial_pair=serial_pair),checkpointing=True)
                if due := plot.focused_hook_review(p,number,total,edited["body"],verified):
                    verified=self._plot_json(job,due,key,model,thinking,charges,
                        lambda v:plot.reconcile_due_hooks(edited["body"],number,total,verified,v,project=p),
                        checkpointing=True)
                if job["action"] in SERIAL_JOBS:
                    verified=self._review_continuity(job,p,number,edited["body"],verified,followup_continuity,
                        key,model,thinking,charges,checkpointing=True)
        except Problem as exc:
            if job["state"]!="running":
                raise
            self._diag(job,"step_failed",chapter=number,phase="reader_payoff",error=exc)
            verified=None
        attempt = artifact["payoff_revision"]
        signal = attempt.get("signal","pair" if pair_repair else "payoff")
        if verified and reader_response.improved(receipt,verified,signal):
            artifact["previous"].append({"candidate":draft,"receipt":receipt})
            category = "progression" if pair_repair else "payoff"
            learned = set(verified.get("revision_lessons", []))
            learned.update(set(receipt.get("revision_lessons", [])) & {category})
            verified.update(scope=receipt["scope"],repair_rounds=receipt["repair_rounds"],revision_lessons=sorted(learned))
            draft,receipt=edited,verified
            receipt[review_key]["revision_status"]="adopted"
        else:
            receipt[review_key]["revision_status"]="kept"
        attempt.pop("candidate",None)
        attempt.update(finished=True, result=receipt[review_key]["revision_status"])
        artifact.update(candidate=draft,receipt=receipt,phase="commit")
        self._save_chapter_step(job,artifact,notes,charges)
        if job["state"]!="running":
            raise Problem("任务已暂停，读者修订核验结果已保存。")
        return draft,receipt

    def _repair_length_candidate(self, job, p, number, draft, receipt, key, model, thinking, charges,
                                 *, focused=False, ceiling=None, reader_target=None, notes=""):
        from book_editor import apply_local_patch, build_chapter_local_patch

        body = draft["body"]
        chapter = require_chapter(p,number) | {"body":body}
        lo,hi = (chapter_acceptance_band(p,number,notes) if reader_target and not self.serial_length
                 else serial_band(p,number))
        if ceiling is not None:
            hi=min(hi,ceiling)
        findings=[reader_target] if reader_target else plot.repair_findings(p,number,body,receipt)
        if focused:
            anchored,patch=build_chapter_local_patch(body,findings,allow_tail=False)
            if not patch or len(anchored)!=len(findings):
                return None,"本次审核问题需要整场戏重新安排。"
            spans=patch["spans"]
            if reader_target:
                spans=[span for span in spans if span["id"]==anchored[0]["patch_id"]]
            if len(spans)>6 or sum(count(row["text"]) for row in spans)>count(body)//3:
                return None,"本次审核问题超出可定点修订的范围。"
            findings=anchored
            job["message"]=f"第{number}章：先按原文定位修订相关段落…"
        else:
            spans = [{"id":f"P{i}","start":m.start(),"end":m.end(),"text":m[0],"scope":"paragraph"}
                     for i,m in enumerate(re.finditer(r"[^\n]+",body),1) if m[0].strip()]
        if not spans:
            return None,"重写候选缺少可修订的段落，候选已保留。"
        max_paragraphs = min(12,max(3,len(spans)//3))
        if any("引号" in row.get("reason","") for row in findings):
            max_paragraphs = min(12,max(max_paragraphs,len(findings)))
        prompt = (
            "【局部改稿】"+(reader_response.REPAIR_MARKER+"只修引文所在段的跳读、停滞或兑现缺口。保留已证实的事实和前后因果。"
                         if reader_target else "修复候选稿中有证据的审核问题。先对照审核列出的本章证据和前文事实，找出所有确实涉及同一矛盾的段落。")
            +"保持其他段落、叙事和章尾承接。若涉及人称或引号，逐处辨认说话人，"
            "对白保留原话和自称，补齐成对的中文引号。仅修正旁白中的视角错误。"
            f"最多编辑 {max_paragraphs} 段。需要补动作或因果时，删减同场重复交代腾出篇幅。"
            f"候选现有{count(body)}字，最多净增{max(0,hi-count(body))}字。只改人称和引号时保留所有姓名。"
            "一次处理全部漏标台词、误用人称，称呼或命令也要检查。不得改换原有姓名和物品名。"
            "把前文事实落实到行动，避免用新设定解释矛盾。只返回 JSON "
            '{"patches":[{"id":"P1","replacement":"该段替换后的完整正文"}]}。'
            "\n作品资料：\n"+boxed(_writer_instructions({
                "章号":number,"章节标题":chapter["title"],**canon_context(p),"目标正文字符":profiles.SERIAL_CHAPTER_TARGET,
                "选中段落":[{"id":span["id"],"原文":span["text"]} for span in spans],
                "审核意见":findings,
                **({"本次补充要求":notes,"保留事实":receipt["facts"]} if reader_target else {}),
                "作者全书正文限制":prose_rules(p),"作者本章正文限制":prose_rules(chapter),
            }, profiles.SERIAL_CHAPTER_TARGET))
        )
        value = self._plot_json(job,prompt,key,model,thinking,charges,lambda result:result,checkpointing=True)
        rows = value.get("patches") if isinstance(value,dict) else None
        if isinstance(rows,list) and len(rows)>max_paragraphs:
            return None,f"局部修订段落过多，返回 {len(rows)} 段，最多 {max_paragraphs} 段，已保留原候选。"
        if not isinstance(rows,list) or not rows:
            return None,"局部修订未给出适量的有效段落，重写候选已保留。"
        targets = {row.get("id") for row in rows if isinstance(row,dict) and isinstance(row.get("id"),str)}
        selected = [span for span in spans if span["id"] in targets]
        if sum(count(span["text"]) for span in selected)>count(body)//2:
            return None,"局部修订范围超过半章，重写候选已保留。"
        if (len(targets)==len(selected)==len(rows)
                and all(isinstance(row.get("replacement"),str) for row in rows)):
            net = sum(count(row["replacement"]) for row in rows) - sum(count(span["text"]) for span in selected)
            if not lo <= count(body)+net <= hi:
                return None,(f"局改方案净变化 {net:+,} 字，预计 {count(body)+net:,} 字，超出允许范围 "
                             f"{lo:,}–{hi:,} 字。原候选 {count(body):,} 字已保留，继续时复核原候选。")
        try:
            result=apply_local_patch(p,chapter,{"local_patch":{"basis":digest(body),"spans":selected}},
                                     value,maximum_words=hi)
        except Problem as exc:
            return None,str(exc)+" 重写候选已保留。"
        if not result["local_patch_diff"] or not lo<=count(result["body"])<=hi:
            return None,"局部修订没有有效改动或字数失衡，重写候选已保留。"
        if switched := prose_evidence.replaced_name(p,body,result["local_patch_diff"]):
            return None, f"局部修订疑似把「{switched[0]}」误写为「{switched[1]}」，已保留原候选。"
        return draft | {"body":result["body"]},""

    def _repair_chapter_prose(self,job,p,number,draft,receipt,key,model,thinking,notes,charges,
                              artifact,attempt,rebuilding,followup,length_failure,*,action):
        lo,hi=(serial_band(p,number) if self.serial_length else
               chapter_acceptance_band(p,number,notes,for_repair=True))
        novel_serial=self.serial_length
        cap_repair=novel_serial and action=="write"
        saved=(artifact.get("repair_length") or {}) if artifact else {}
        repair_body=saved.get("body") if saved.get("attempt")==attempt else None

        def keep_compression(result):
            nonlocal repair_body
            repair_body=result["body"]
            if artifact is not None:
                artifact["repair_length"]={"attempt":attempt,"body":repair_body}
                self._save_chapter_step(job,artifact,notes,charges)

        if not repair_body:
            chapter=require_chapter(p,number)
            target=profiles.SERIAL_CHAPTER_TARGET
            data=writing_context(p,chapter_context(p,number),number,candidate=draft["body"]) | {"待修完整正文":draft["body"],
                     "作者全书正文限制":prose_rules(p),"作者本章正文限制":prose_rules(chapter),
                     "本次补充要求":chapter_length_notes(notes),"目标正文字符":target,
                     "本书的场景写法":editorial_direction(p)}
            if followup:
                data["原审核必须逐项处理的意见"]=followup
            approach=("这次从本章章纲另拟一版完整正文。可以重新安排场景和行动顺序来解决反复不过的矛盾；"
                      "已提交的前文章节和已验收事实仍为约束。" if rebuilding else "")
            if length_failure:
                length_feedback = ("上一轮返修稿篇幅未通过复核。" if novel_serial
                                   else f"上一轮未达到字数要求：{length_failure}。")
                approach += length_feedback + "以原候选为底稿，只改冲突相关内容。"
            if cap_repair:
                approach += "确需补写因果或承接时，从同场景的重复介绍或反应腾出篇幅；不要新增独立冲突，不让正文越修越长。"
            if number==serial_pacing.story_total(p,planned_count(p)):
                approach+=("这是全书最后一章。本稿前半如果停在筹备、赴约或打算去查，压短这些段落。"
                           "优先写最后一次对抗实际发生，交代审核点名的每个必要结果、主角所得和人物去处。"
                           "必要时可以小幅跳时，用在场人物的行动和已发生的结果把主线收清。结尾无需留追更钩子。")
            prof = profiles.resolve_book_profile(p)
            ch_scene = profiles.infer_scene_type(chapter, prof)
            length = f"正文目标约 {target} 字。"
            data = _writer_instructions(data, target)
            user=(plot.repair_notes(receipt,findings=plot.repair_findings(p,number,draft["body"],receipt))+approach+"\n"
                  +profiles.prompt_profile_brief(p, number, ch_scene, stage="repair", include_length=not novel_serial)+"\n"
                  +profiles.prose_rules_text(p)+"\n"+ABILITY_DESIGN_RULE+"\n"+length
                  +"\n"+required_ending_rule(p)
                  +"\n只输出JSON：{\"body\":\"完整修订正文\"}\n作品资料：\n"+boxed(data))

            def cleaned(value):
                if not isinstance(value,dict) or not isinstance(value.get("body"),str) or not value["body"].strip():
                    raise plot.AuditError("修订结果缺少完整正文")
                revised=apply_result(p,"write",number,value,True,notes=notes,for_repair=True,
                                     serial_length=self.serial_length)
                if cap_repair and count(revised["body"])>hi:
                    raise LengthFailure("返修补写过多，超出本章返修篇幅。",revised["body"])
                return revised

            try:
                return self._plot_json(job,user,key,model,thinking,charges,cleaned,
                                       checkpointing=artifact is not None),""
            except LengthFailure as exc:
                if not exc.body:
                    return None,str(exc)
                keep_compression({"body":exc.body})

        if (count(repair_body)<=hi
                and (not self.serial_length or lo<=count(repair_body))):
            return apply_result(p,"write",number,{"body":repair_body},True,notes=notes,for_repair=True,
                                serial_length=self.serial_length),""
        if cap_repair and count(repair_body)>hi:
            return None,f"第 {number} 章返修稿有 {count(repair_body):,} 字，超出返修篇幅。候选稿已保留。"
        job["message"]=f"第{number}章：正在调整返修稿篇幅，调整后重新验收…"
        settled=self._settle_oversize(p,"revise",number,repair_body,key,model,thinking,notes,job=job,
                                      charges=charges,on_candidate=keep_compression)
        if job.get("state")!="running":
            raise Problem("任务已暂停，已保存返修稿可从断点继续。")
        if settled and not settled[1]:
            return settled[0],""
        final_body = settled[0]["body"] if settled else repair_body
        if (not self.serial_length and job.get("action") in {"autobook", "golden"}
                and not job.get("preview") and lo <= count(final_body) <= max(hi + 2500, 6000)):
            self._diag(job, "compression_attempt", chapter=number, phase="repair_oversize_accepted",
                       result_words=count(final_body), max_words=hi)
            accepted = apply_result(p, "write", number, {"body": final_body}, False, notes=notes, allow_oversize=True)
            accepted["oversize_accepted"] = True
            return accepted, ""
        if count(final_body)>hi:
            return None,f"第 {number} 章返修后有 {count(final_body):,} 字，仍超过 {hi:,} 字上限。已保留返修候选和上一版审核。"
        return None,(f"第 {number} 章返修后有 {count(final_body):,} 字，需在 {lo:,}–{hi:,} 字之间。"
                     "已保留返修候选和上一版审核。")

    def _shorten_generated_outlines(self, job, rows, key, model, charges):
        def request(task, material, shape, limit):
            user = task + "\n输出 json 结构：" + boxed(shape) + "\n作品资料：\n" + boxed(material)
            self.provider.operation("outline")
            raw, reason, usage = self.provider.complete(
                key=key, model=model, system=NARRATIVE_RULES, user=user,
                thinking=False, structured=True, max_tokens=limit)
            if self.track_usage:
                actual_model = getattr(self.provider, "active_model_name", lambda: "")() or model
                charges.append(meter(actual_model, "outline", usage))
            return narrative.structured_json(raw) if reason == "stop" and raw else None

        shorten_outlines(rows, request, lambda **details: self._diag(job, "outline_length_warning", **details))

    def _suggest_duplicate_titles(self, chapters, added, key, model, thinking):
        """Request optional titles before acquiring the lock used for chapter commits."""
        generated = [ch["number"] for ch in added]
        dup = generated_title_collisions(chapters, generated)
        if not dup:
            return {}
        ids = {ch["number"] for ch in dup}
        used = [c["title"] for c in chapters if c.get("title") and c["number"] not in ids]
        data = {"已有章名，不能复用": used[-80:],
                "要重取章名的章": [{"章": c["number"], "章纲": clip(c.get("outline", ""), 600),
                                "旧名": c["title"]} for c in dup]}
        task = ("给下面这些章重新取章名。"+CHAPTER_TITLE_GUIDANCE+CHAPTER_TITLE_VARIETY_GUIDANCE+
                "按章节顺序给出，只返回 json。")
        user = task + "\n输出 json 结构：" + boxed({"titles": ["新章名"]}) + "\n资料：\n" + boxed(data)
        suggestions = {}
        try:
            self.provider.operation("重取章名")
            raw, reason, _ = self.provider.complete(key=key, model=model, system=NARRATIVE_RULES,
                                                    user=user, thinking=False, max_tokens=600)
            val = json.loads(raw) if raw and reason == "stop" else None
            names = val.get("titles") if isinstance(val, dict) else None
            if isinstance(names, list) and len(names) == len(dup):
                suggestions = {ch["number"]: name for ch, name in zip(dup, names)}
        except Exception:
            # Title rescue is optional. A provider/format error cannot block an otherwise usable outline.
            suggestions = {}
        return suggestions

    def _fit_serial_draft(self,p,action,number,draft,key,model,notes,*,job,charges,on_candidate=None,artifact=None):
        lo,hi=serial_band(p,number)
        chapter=require_chapter(p,number)
        mark = dict(artifact["length_redraft"]) if artifact else {}
        current = mark.get("working_body") or mark.get("expansion_body") or draft
        best_body=draft
        def _dist(n):
            return max(lo - n, n - hi, 0)

        def fingerprint(body):
            return digest(re.sub(r"\s+", "", body))

        trace = list(mark.get("trace", ()))
        if not trace:
            trace.append({"fingerprint":fingerprint(current), "words":count(current), "distance":_dist(count(current))})
        seen = {row["fingerprint"] for row in trace} | {fingerprint(draft)}
        best_distance = _dist(count(best_body))

        while not mark.get("stop_reason") and (job is None or job["state"] == "running"):
            actual=count(current)
            if lo <= actual <= hi:
                res=apply_result(p,action,number,{"body":current},True,notes=notes,serial_length=True)
                if on_candidate:
                    on_candidate(res)
                return res,False
            expanding = actual < lo
            local_add = expanding and lo - actual <= LOCAL_SHORTFALL
            local_cut = not expanding and actual - hi <= LOCAL_EXCESS
            target = profiles.SERIAL_EXPANSION_TARGET if expanding else profiles.SERIAL_CHAPTER_FIT_TARGET
            limit = 3 if expanding else 2
            round_key = "expansion_attempts" if expanding else "compression_attempts"
            attempt = mark.get(round_key, 0) + 1
            if local_cut and attempt == limit + 1 and (actual-hi <= 40 or mark.get("indexed_progress")):
                # One bounded final polish for a near miss or productive patches.
                limit += 1
            if local_add and attempt == limit + 1 and not mark.get("local_add_tried"):
                # A large expansion may first reach the narrow gap on the last round.
                limit += 1
            if attempt > limit:
                break
            if local_add:
                mark["local_add_tried"] = True
            excess = max(0, actual - hi)
            local = local_add or local_cut
            mode = ("局部" if local else "整章") + ("扩写" if expanding else "精简")
            delta = expansion_gap(actual, hi) if expanding else actual - target
            if job is not None:
                job["message"] = (f"第{number}章 · {mode} · 第{attempt}/{limit}轮 · 当前 {actual:,} 字 · "
                                  f"验收 {lo:,}–{hi:,} 字 · 目标 {target:,} 字 · "
                                  f"预计{'补写' if expanding else '删减'} {delta:,} 字")
            extra = {}
            shape = {"body":"调整后的整章正文"}
            if expanding:
                event = "expansion_attempt"
                self.provider.operation("补足正文")
                guidance = (
                    f"当前实测 {actual:,} 字。本章目标约 {target:,} 字，请净增约 {delta:,} 字。"
                    "标点计入，空白不计。补写关键动作、人物交锋、决策动机、情绪变化或直接后果。"
                    "保留事实、顺序、人物视角和结尾钩子。不复述事件、不新增支线、不提前推进后续章节。"
                )
                if local_add:
                    pivot = _insertion_point(current)
                    extra = {"补写位置前文":current[:pivot][-180:], "补写位置后文":current[pivot:][:180]}
                    guidance += "只返回衔接指定位置前后的新增正文 addition，不抄前后文，不输出整章。由程序插入。"
                    shape = {"addition":"只填新增的正文"}
            else:
                event = "compression_attempt"
                self.provider.operation("调整正文")
                guidance = (
                    f"原稿共 {actual:,} 字。请在原稿基础上净删减约 {delta:,} 字，将成稿调整到约 {target:,} 字。"
                    "先删重复表达、赘词和拖沓过渡，再精简重复心理、环境和动作已体现的解释。"
                    "完整保留核心冲突、人物对白、爽点兑现与章尾钩子，保护伏笔、因果、关键数字和文风。"
                    "标点计入，空白不计。"
                )
                if local_cut:
                    paragraphs = _length_paragraphs(current)
                    extra = {"可删减段号与原文开头": {str(i):row.group()[:24] for i,row in enumerate(paragraphs,1)},
                             "各段当前字数": [count(row.group()) for row in paragraphs]}
                    guidance += ("只输出需精简的段落 patches。paragraph 为原稿段号整数，每段至多一次。"
                                 "replacement 填该段精简后的完整单段文字，仅完全冗余的段落可填空字符串。"
                                 "不抄原文，不重写整章，删足后即停。")
                    shape = {"patches":[{"paragraph":1, "replacement":"该段精简后的正文"}]}
            if not local:
                guidance += "返回调整后的完整章节正文，保留事件顺序和文风，不写摘要，不截断章尾。"
            if mark.get("correction"):
                guidance += "上轮调整未采用。" + ("调整过量，请控制本次净变化。" if "调整过量" in mark["correction"]
                                           else "避免连片重复。" if "连片重复" in mark["correction"]
                                           else "请严格按本轮结构返回有效正文。")
            task=f"【调整连载章节字数·第{attempt}/{limit}轮】{mode}。{guidance}"
            data={"章号":number,"本章大纲":chapter["outline"],"候选正文":current,"目标正文字符":target,
                  "作者全书正文限制":prose_rules(p),"作者本章正文限制":prose_rules(chapter),
                  "本次补充要求":chapter_length_notes(notes, target=target)} | extra | canon_context(p)
            user=task+"\n输出 json 结构："+boxed(shape)+"\n作品资料：\n"+boxed(_writer_instructions(data, target))
            result, cand_body, failure, merged = None, None, None, None
            try:
                raw,reason,usage=self.provider.complete(key=key,model=model,system=NARRATIVE_RULES,user=user,
                                                         thinking=False,structured=True,
                                                         max_tokens=1000 if local_add and delta<=400 else 1800 if local_add else 4800 if local_cut else 10000,
                                                         prefer_utility=True)
                if charges is not None and self.track_usage:
                    actual_model = getattr(self.provider, "active_model_name", lambda: "")() or model
                    charges.append(meter(actual_model,"compress",usage))
                if reason!="stop" or not raw:
                    raise Problem("篇幅调整输出未完成。")
                parsed=narrative.structured_json(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("篇幅调整须返回 JSON 对象。")
                if local_add and "addition" in parsed:
                    merged = _insert_prose(current, parsed["addition"])
                    parsed = {"body":merged}
                elif local_cut and "patches" in parsed:
                    patches = parsed["patches"]
                    if not isinstance(patches, list) or not all(isinstance(row,dict) and "paragraph" in row for row in patches):
                        raise ValueError("局部精简须按段号修改。")
                    merged = merge_length_patches(current, patches, (lo, hi), expanding=False)
                    parsed = {"body":compact_prose(merged)}
                elif "body" not in parsed:
                    raise ValueError(f"{mode}返回格式无效。")
                try:
                    result=apply_result(p,action,number,parsed,True,notes=notes,serial_length=True)
                    cand_body=result["body"]
                except LengthFailure as exc:
                    cand_body=exc.body
                if merged is not None:
                    if cand_body != compact_prose(merged):
                        result, cand_body = None, None
                        raise ValueError("局部调整未通过正文清理校验。")
                    cand_body = compact_prose(merged) if local_cut else merged
                    if result:
                        result["body"] = cand_body
                if cand_body and expanding:
                    new = prose_evidence.duplicate_runs(cand_body)
                    if new and len(new)>len(prose_evidence.duplicate_runs(current)):
                        result,cand_body=None,None
                        raise ValueError("补写引入了章内连片重复，请只写新的行动和结果。")
            except Problem as exc:
                if (error_info(exc)["code"] in PROVIDER_STOPS or TRANSIENT.search(str(exc)) or HARD_STOP.search(str(exc))
                        or getattr(exc, "error_code", "") in {"output_truncated", "credential_cooldown", "endpoint_cooldown"}
                        or reason_code(exc)=="request_limit"):
                    if artifact:
                        self._save_chapter_step(job, artifact, notes, charges)
                    if message := _retry_wait_message(exc):
                        raise Problem(message, retry_after=exc.retry_after) from None
                    raise
                failure = str(exc)
            except (ValueError,TypeError) as exc:
                failure = str(exc)
            mark[round_key] = attempt
            cand_words = count(cand_body) if cand_body else None
            # Never reject a valid 2,150-word cut because of the old 2,600 target.
            overshot = cand_words is not None and (
                (local_cut and cand_words < lo) or (local_add and cand_words > hi))
            if overshot:
                result = None
                failure = f"篇幅调整过量，实测 {cand_words:,} 字。请按指定位置和净变化字数微调。"
            mark["correction"] = (failure[:160]+"仅按指定结构返回有效的局部改动。" if failure and (local_add or local_cut)
                                  else "")
            if overshot:
                mark["correction"] = failure
            if job is not None:
                if result and job.get("state")=="running":
                    job.pop("error_info",None)
                if result:
                    job["message"] = (f"第{number}章 · {mode}通过 · {actual:,} → {cand_words:,} 字 · "
                                      f"实际{'补写' if expanding else '删减'} {abs(cand_words-actual):,} 字")
                reason=("output_shape" if failure and not overshot else "length_out_of_range" if not result else None)
                detail=(failure[:180] if failure else
                        f"调整后 {cand_words:,} 字，仍差 {_dist(cand_words):,} 字达到范围。" if cand_words and not result else None)
                self._diag(job,event,chapter=number,phase="length_fit",attempt=attempt,
                           code=reason,detail=detail,
                           source_words=actual,result_words=cand_words,min_words=lo,max_words=hi,
                           target_words=target, planned_words=delta, fit_mode=mode,
                           edited_paragraphs=len(patches) if local_cut and merged is not None else None,
                           excess_words=excess if not expanding else None,error=failure)
            improved = False
            moved_closer = False
            if cand_words:
                candidate_hash = fingerprint(cand_body)
                distance = _dist(cand_words)
                trace.append({"fingerprint":candidate_hash, "words":cand_words, "distance":distance,
                              "operation":event})
                if not overshot and distance < best_distance:
                    best_body, best_distance, improved = cand_body, distance, True
                if candidate_hash in seen:
                    mark["stop_reason"] = "repeated_candidate"
                seen.add(candidate_hash)
                # A rejected local overcorrection still counts as the second reversal.
                crossed = (not overshot or bool(mark.get("direction_changes"))) and (
                    cand_words > hi if expanding else cand_words < lo)
                if crossed:
                    mark["direction_changes"] = mark.get("direction_changes", 0) + 1
                    if mark["direction_changes"] >= 2:
                        mark.setdefault("stop_reason", "oscillation")
                moved_closer = not overshot and distance < _dist(actual)
                mark["indexed_progress"] = local_cut and merged is not None and moved_closer
                if not overshot and (crossed or moved_closer):
                    current = cand_body
            # One first crossing gets a chance in the other direction, even if
            # a malformed patch preceded it. A second crossing still stops.
            changed_direction=bool(cand_words and crossed and mark.get("direction_changes")==1)
            mark["no_improvement"] = 0 if improved or moved_closer or changed_direction else mark.get("no_improvement", 0) + 1
            if mark["no_improvement"] >= 2:
                mark.setdefault("stop_reason", "no_improvement")
            mark["trace"] = trace
            if artifact:
                mark.pop("expansion_body", None)
                if result:
                    mark.update(state="ready")
                    mark.pop("working_body", None)
                    artifact.update(candidate=result, receipt=None, phase="audit")
                else:
                    mark["working_body"] = current
                    artifact["candidate"] = {"body":best_body}
                artifact["length_redraft"] = dict(mark)
                self._save_chapter_step(job, artifact, notes, charges)
            if result:
                if on_candidate:
                    on_candidate(result)
                return result,False
            if improved and on_candidate:
                on_candidate({"body":best_body})
        if best_body != draft:
            return {"body":best_body},True
        return None

    def _settle_oversize(self, p, action, param, draft, key, model, thinking, notes="", *, job=None,
                         charges=None,on_candidate=None):
        """Keep a complete draft if the limited compression attempts cannot improve it."""
        if self.serial_length:
            return self._fit_serial_draft(p, action, param, draft, key, model, notes, job=job,
                                          charges=charges, on_candidate=on_candidate)
        self.provider.operation("超长压缩")
        ch = require_chapter(p, param)
        lo, hi = chapter_acceptance_band(p,param,notes)
        prof = profiles.resolve_book_profile(p)
        explicit = requested_chapter_words(notes,param)
        preferred = explicit or min(p["chapter_size"],hi)
        # Prevent over-compression from crushing a 3,700-word chapter down to 2,0xx (ISS-038).
        comp_floor = max(lo, prof["hard_floor"], int(max(preferred, prof["effective_target"]) * 0.90))
        lo = min(comp_floor, max(lo, hi - 220))
        ceiling = preferred if explicit else max(preferred,min(hi-120,preferred*7//5))
        best = None
        # Tier-2 moderate oversize on commercial books (<= 4,300 words): at most 1 lightweight dehydration round,
        # never grind 2-3 rounds that strip prose texture bare.
        max_attempts = 1 if (prof.get("commercial") and not explicit and count(draft) <= 4300) else 3
        for attempt in range(max_attempts):
            if job is not None and job.get("state")=="stopping":
                break
            source=best["body"] if best else draft
            source_words=count(source)
            def record(code=None, actual=None, error=None):
                if job is not None:
                    self._diag(job,"compression_attempt",chapter=param,phase="compression",attempt=attempt+1,
                               code=code,error=error,source_words=source_words,result_words=actual,
                               min_words=lo,max_words=hi)
            target = profiles.SERIAL_CHAPTER_TARGET
            need_memory = not self.plot_checks
            task = (f"这段正文实测 {source_words} 字。正文目标约 {target} 字（标点计入、空白不计），"
                    "逐场压缩说明和反复表达。"
                    "内容必须完整：所有场景、事件因果、人物动机、关系、伏笔、对白要点和章尾钩子都要保留，"
                    "保留情绪转折处的关键动作和对白，以及结尾的决定、结果和追读点。仍写成连贯正文。"
                    "只删这些：同一意思的重复说明、无推进的铺垫、重复的对白、可删的比喻和形容词堆砌。"
                    + ("最后一轮：合并同类描写、压缩对白长度，仍要以内容完整为先。" if attempt == 2 else "")
                    + ("同时给出本章记忆和截至本章末尾的连续性账本。" if need_memory else "只需输出改写后的完整正文，无需输出摘要或账本。"))
            data = {"本章大纲": ch["outline"], "目标正文字符": target, "超长正文": source,
                    "作者全书正文限制": prose_rules(p), "作者本章正文限制": prose_rules(ch)}
            shape = ({"body": "改写后的完整正文", "summary": "本章记忆", "continuity": "更新后的连续性账本"}
                     if need_memory else {"body": "改写后的完整正文"})
            user = task + "\n输出 json 结构：" + boxed(shape) + "\n作品资料：\n" + boxed(data)
            try:
                # Force thinking=False for mechanical compression: 2x faster, half cost, and avoids
                # Gemini 4 Neon burning the entire maxOutputTokens budget on internal thoughts.
                raw, reason, usage = self.provider.complete(
                    key=key, model=model, system=NARRATIVE_RULES, user=user, thinking=False, structured=True,
                    max_tokens=min(28000, max(6000, source_words * 3)), prefer_utility=True)
            except Problem as exc:
                record(error=exc)
                if error_info(exc)["code"] in PROVIDER_STOPS or on_candidate and HARD_STOP.search(str(exc)):
                    raise
                break
            if charges is not None and self.track_usage:
                charges.append(meter(model,"compress",usage))
            if reason != "stop" or not raw:
                record(code=f"output_shape:{reason or 'empty'}:{len(raw or '')}")
                continue
            try:
                val = narrative.structured_json(raw)
                body = compact_prose(required_str(val, "body", 24000))
                summary = required_str(val, "summary", 5000) if need_memory else field(val.get("summary", ""), "summary", 5000).strip()
                continuity = required_str(val, "continuity", 5000) if need_memory else field(val.get("continuity", ""), "continuity", 5000).strip()
            except (Problem, ValueError, TypeError):
                record(code="output_shape")
                continue
            actual=count(body)
            if forbidden_matches(p, ch, body):
                record(code="author_rules",actual=actual)
                continue
            record(code=None if lo<=actual<=hi else "length_out_of_range",actual=actual)
            if not lo <= actual < source_words:
                # If the model returned >= source_words (zero shrinkage) or crushed below floor, stop burning retries.
                if actual >= source_words:
                    break
                continue
            best = {"body": body, "summary": summary, "continuity": continuity,
                    "oversize": actual > hi}
            if on_candidate:
                on_candidate(best)
            if not best["oversize"]:
                return best, False
            # Diminishing-returns early stop: if this round shaved < 5% off source_words, stop retrying (ISS-038).
            if (source_words - actual) / max(1, source_words) < 0.05:
                break
        if best is None:
            return None
        return best, True

    @staticmethod
    def _retry_budget(job):
        return max(40,min(320,3*job.get("total",0)))

    def _expand_short_master(self, job, p, action, plan, key, model, charges):
        words, volume_avg = master_outline_lengths(plan)
        if not master_needs_detail(plan):
            return plan
        task = ("【丰满过短总纲】只返回需要追加的细节，按现有卷序填写 volume（从 1 开始）。"
                "足够具体的字段填空字符串。保留初稿的主线、分卷边界、已写事实、人物和既定结局。"
                "沿用初稿的事件与顺序，补出因果、主角破局及赢得的结果。禁止复述初稿或重复凑字。"
                "未确定的章次用卷内阶段表达。"
                + profiles.LONG_MASTER_OUTLINE_GUIDANCE)
        shape = dict.fromkeys(MASTER_FIELDS, "") | {"volumes": [{"volume": 1, "arc": "", "outcome": "", **VOLUME_DETAILS}]}
        material = {"待丰满的总纲原稿": plan, "总纲实测字数": words, "卷均实测字数": round(volume_avg)}
        user = task + "\n输出 json 结构：" + boxed(shape) + "\n作品资料：\n" + boxed(material)
        failure = ""
        try:
            self.provider.operation(action)
            raw, reason, usage = self.provider.complete(
                key=key, model=model, system=NARRATIVE_RULES, user=user,
                thinking=False, structured=True, max_tokens=max(12000, 4000 + 1000 * len(plan["volumes"])))
            if self.track_usage:
                actual = getattr(self.provider, "active_model_name", lambda: "")() or model
                charges.append(meter(actual, action, usage))
            if reason != "stop" or not raw:
                raise Problem("总纲扩写回复未完成。")
            plan = merge_master_expansion(p, plan, narrative.structured_json(raw))
            words, volume_avg = master_outline_lengths(plan)
        except (Problem, ValueError, TypeError) as exc:
            failure = str(exc)
        if failure or master_needs_detail(plan):
            self._diag(job, "master_outline_length_warning", step=action, result_words=words,
                       detail=f"卷均 {volume_avg:.1f} 字。", error=failure or "总纲或卷均字数仍低于下限。")
        return plan

    def _request_with_retry(self, job, label, p, action, param, notes, key, model, thinking, retry_charges):
        """Retry transient failures. A final output-limit failure is not transient."""
        has_pool = getattr(self.provider, "has_fallback_pool", lambda: False)()
        delays = [] if action=="opening_check" else ([2, 5, 10] if has_pool and self.retry_delays else list(self.retry_delays))
        attempt = 0
        audit_corrections = {"plan_audit":3,serial_stage_review.ACTION:1}.get(action,2)
        title_candidate = None
        while True:
            if job["state"]!="running":
                return None, None, None, "任务已暂停，可以从当前步骤继续。", None, False
            try:
                options = {"title_candidate":title_candidate} if title_candidate else {}
                result, data, charged = self._request_step(p, action, param, notes, key, model, thinking, **options)
                if (action in {"master_outline", "complete_master"} and job["state"] == "running"
                        and not short_story.is_story(p) and planned_count(p) >= 20
                        and not (action == "complete_master" and timing_patch_only(p))):
                    result = self._expand_short_master(job, p, action, result, key, model, retry_charges)
                if (action == "submission_audit" and job["action"] == "final_assessment"
                        and result["score"].get("missing_core") and job["state"] == "running"):
                    request = submission_review.missing_ratings_prompt(result, data, core_only=True)
                    if request:
                        try:
                            extra, _, cost = self._request_step(p, action, param, "", key, model, thinking,
                                                               rating_request=request)
                            if cost is not None:
                                retry_charges.append(cost)
                            result = submission_review.merge_ratings(result, extra, data)
                        except StepFailure as exc:
                            if exc.usage is not None:
                                retry_charges.append(exc.usage | {"failed": True})
                            self._diag(job, "step_failed", step=action, code="missing_core", error=exc)
                return result, data, charged, None, None, False
            except StepFailure as exc:
                error, charged, partial = str(exc), exc.usage, exc.partial
                if (action=="fill_outline" and exc.model_feedback and isinstance(partial,dict)
                        and partial.get("outline") and title_candidate is None and job["state"]=="running"
                        and job.get("retries",0)<self._retry_budget(job)):
                    # Keep every field from the completed outline. Request only the missing title once.
                    title_candidate=partial
                    if charged is not None:
                        retry_charges.append(charged)
                    with self.lock:
                        job["retries"]=job.get("retries",0)+1
                        job["message"]=f"第{param}章换卷章纲已生成，正在单独重取章名。"
                    self._diag(job,"retry_scheduled",step=action,chapter=param,attempt=1,
                               code="output_shape",error=exc)
                    continue
                corrective=exc.model_feedback and action in {"plan_audit","ending_audit","complete_master","opening_check","submission_audit","signing_review","full_submission_scan","length_replan",serial_stage_review.ACTION,serial_pacing.REVIEW,short_story.ACTION,shelf_originality.CHECK,shelf_originality.REWRITE,*MACRO_REVIEW_STEPS}
                if corrective:
                    if audit_corrections and job.get("state")=="running" and job.get("retries",0)<self._retry_budget(job):
                        audit_corrections-=1
                        attempt += 1
                        with self.lock:
                            job["retries"]=job.get("retries",0)+1
                            job["message"]=f"{label}：正在纠正验收格式与引用。"
                        self._diag(job,"retry_scheduled",step=action,attempt=attempt,
                                   code=reason_code(error) or "output_shape",error=exc)
                        correction={
                            "length_replan":"只提交本章临时提纲，填入 outline 字段。",
                            shelf_originality.CHECK:"填写 shelf_similarity，缺少充分的两边原文时填 null。",
                            shelf_originality.REWRITE:"重新提交完整分卷、梗概及所列开篇章号的新章纲。",
                            "submission_audit":"提供资料中列出的全部检查维度，问题仅使用相匹配的章号和原文编号。",
                            "opening_check":"只返回一个完整 JSON 对象。report 填文字，issues 和 ratings 必须为数组。保留 retention.read_on 的正文依据。",
                            "signing_review":"返回单个 JSON 对象。按结构填写 ratings、issues、retention 和 blurb_hook。评分与问题用对应章节的原文编号，blurb_hook 只引用简介前50字的逐字原句。",
                            "full_submission_scan":"coverage 中列出每个章号、对应原句和观察，ratings 和 issues 必须是数组。",
                            "macro_submission_scan":"给出 report 和 ratings；只使用资料里的原文编号。没有发现可填空数组。",
                            "macro_submission_confirm":"按给定线索 ID 回传 results；证据不足的填待核实。",
                            serial_stage_review.ACTION:"只列实质改动的可编辑章号。必须调整容量的章节不可省略。其余若无依据或原纲可用，返回 observe 或 keep，evidence 和 edits 都填 []。",
                            serial_pacing.REVIEW:"核实已保存正文。未收束时填 continue，收束时返回允许的信号和本章原句。",
                            short_story.ACTION:"按指定结构返回 report、issues 和可选 trial，引文要能在正文找到。",
                            "ending_audit":"请逐项使用「核心承诺」中给定的 ID，每项只输出一次，证据用对应章节正文原句。",
                            "plan_audit":"请返回包含 status、checks、contract、issues 的 JSON，里程碑填给定的原文编号。",
                            "complete_master":("请返回 edits 数组，before 逐字引用相应字段中只出现一次的原文。"
                                               if timing_patch_only(p) else
                                               "请按卷数及连续范围返回完整总纲，每卷填 start、end、title、arc、outcome。")
                        }[action]
                        notes+=f"\n上次验收解析失败：{error[:250]}。{correction}"
                        if charged is not None:
                            retry_charges.append(charged | {"failed":True})
                        continue
                    if action==serial_stage_review.ACTION and not audit_corrections and job.get("state")=="running":
                        data=serial_stage_review.material(p,param)
                        observation=serial_stage_review.observe_after_correction(data,error)
                        if observation:
                            return observation, data, charged, None, None, False
                    return None, None, charged, error, partial, False
                info = error_info(exc)
                if info["code"] in PROVIDER_STOPS:
                    job["error_info"] = info
                    return None, None, charged, _retry_wait_message(exc) or error, partial, False
                if not TRANSIENT.search(error) or not delays or job.get("state") != "running":
                    job["error_info"] = info
                    return None, None, charged, error, partial, exc.model_feedback
                if job.get("retries", 0) >= self._retry_budget(job):
                    job["error_info"] = info
                    return None, None, charged, error + " 本次任务重试次数已达上限，先停在这里，可稍后继续。", partial, exc.model_feedback
                delay = min(MAX_RETRY_WAIT, max(delays.pop(0), _retry_wait_seconds(exc)))
                attempt += 1
                if charged is not None:
                    retry_charges.append(charged | {"failed":True})
                with self.lock:
                    job["retries"] = job.get("retries", 0) + 1
                    job["message"] = f"{label}：临时失败，{delay} 秒后自动重试（第 {attempt} 次）"
                self._diag(job,"retry_scheduled",step=action,attempt=attempt,delay_seconds=delay,error=exc)
                with self._task_state:
                    self._task_state.wait_for(lambda: job.get("state") != "running", timeout=delay)
                    if job.get("state") == "running":
                        job["message"] = f"正在重试：{label}（第 {attempt} 次）"
                notes += "\n上次请求失败：" + error[:200] + "。请重新输出完整结果。"

    def _revision_guidance(self,p):
        guidance=getattr(self.library,"revision_guidance",None)
        if guidance:
            try:
                return guidance(p)
            except Problem:
                pass
        return []

    def _adaptive_review(self,job,p,key,model, *, debut=False):
        from llm_gateway import bind_op, resolve_model_window_spec
        from book_editor import manuscript_basis
        spec_fn=getattr(self.provider,"review_window_spec",None)
        spec=spec_fn(model) if spec_fn else resolve_model_window_spec(self.provider,model)
        if debut:
            p=commercial_review.snapshot(p,"debut")
            p.update(p.get("debut_windows") or {})
            if not p.get("debut_windows"):
                p.pop("review_window_basis",None)
        identity=manuscript_basis(p)
        review_identity=full_book_review.assessment_basis(p)
        def ask(request):
            with bind_op(job["id"]):
                if job["state"]!="running":
                    raise Problem("操作已取消。")
                self._bind_step(job,p["id"],short_story.ACTION if short_story.is_story(p) else "full_submission_scan")
                task,data,shape,limit=request
                user=task+"\n输出 json 结构："+boxed(shape)+"\n作品资料：\n"+boxed(data)
                separate=getattr(self.provider,"full_review_requested",lambda:False)()
                try:
                    raw,reason,_=self.provider.complete(key=key,model=model,system=NARRATIVE_RULES,user=user,
                        structured=True,thinking=False,max_tokens=limit,**({"prefer_full_review":True} if separate else {}))
                    if reason!="stop":
                        raise Problem("评审响应未完成。")
                    return retention.model_response(narrative.structured_json(raw), shape)
                except (Problem,ValueError,OSError) as exc:
                    # Future.result() rethrows on the coordinating thread, which has different local IDs.
                    exc.review_request_context = self._diagnostic_ids(job)
                    raise

        def checkpoint(project):
            with self.lock:
                current=self._current_step_project(job) if self.durable_steps else self.library.read(p["id"])
                if job["state"]!="running":
                    raise Problem("评审已停止，保留上一份已完成的窗口记录。")
                scope=commercial_review.snapshot(current,"debut") if debut else current
                if manuscript_basis(scope)!=identity or full_book_review.assessment_basis(scope)!=review_identity:
                    raise Problem("评审期间正文、简介或评审画像已变化，请按当前稿件重新评审。")
                cache = {name:project[name] for name in ("review_window_basis","review_windows","full_submission_batches")}
                if debut:
                    current["debut_windows"]=cache
                else:
                    current.update(cache)
                self._record_job(current,job)

        with bind_op(job["id"]):
            with self.lock:
                if job["state"]!="running":
                    raise Problem("评审已停止。")
                self._active_review_ops.add(job["id"])
            try:
                report=full_book_review.run_windows(p,spec,ask,checkpoint)
                if debut:
                    report.update(stage="debut",stage_basis=commercial_review.basis(p))
                return report
            finally:
                with self.lock:
                    self._active_review_ops.discard(job["id"])

    def _request_step(self,p,action,param,notes,key,model,thinking,*,rating_request=None,title_candidate=None):
        self.provider.operation(serial_stage_review.ACTION if action==serial_pacing.REVIEW else action)
        charged = None
        try:
            skip_writer_memory = bool(self.plot_checks and action in MARKER_ACTIONS)
            task,data,shape,limit = rating_request or build_prompt(p,action,param,notes,include_memory=not skip_writer_memory,
                                                                 serial_length=self.serial_length)
            if action==serial_stage_review.ACTION and not data["检查线索"]:
                return serial_stage_review.validate(data,{}),data,None
            shelf_check = None
            if action==shelf_originality.CHECK:
                shelf_check = shelf_originality.ShelfCheck(self.library,p["id"])
                references = shelf_check.planning_context(p)
                if not references:
                    return {"status":"clear","name_overlaps":[]},data,None
            marked=action in MARKER_ACTIONS and "patches" not in shape
            if action=="plan_audit" and "上次验收解析失败" in notes:
                limit=max(limit,10500)
            format_block = ("" if action in {"plan_audit","ending_audit"} else
                            (BODY_ONLY_MARKER_INSTRUCTION if skip_writer_memory else MARKER_INSTRUCTION) if marked
                            else "\n输出 json 结构："+boxed(shape))
            prompt_data=data
            if shelf_check is not None:
                prompt_data=data | references
            if action in {"write","redraft","revise","outline","fill_outline","complete_master","review","submission_audit"}:
                if guidance:=self._revision_guidance(p):
                    prompt_data=data | {"已验证的修订经验（仅参考，服从本书规格和作者要求）":
                                        [row["guidance"] for row in guidance]}
            if action in {"write","redraft","revise","outline","fill_outline","complete_master","length_replan"}:
                number=param if action in {"write","redraft","revise","fill_outline","length_replan"} else None
                writing = action in {"write","redraft","revise"}
                prompt_data=fit_prompt_budget(writing_context(p,prompt_data,number,writer=writing))
                if writing and "已验收剧情证据" in prompt_data:
                    task += ("动笔前核对本章连续性证据卡。章纲未要求重演旧事时，可简写“此前答应过”，"
                             "不得编造旧场合或在场人。突破境界、从途中抵达、过夜后倒计时递减均须写明过渡依据。"
                             "人物不可说出知情范围外的秘密。逐人核对已经入库的姓名、称谓和去向。"
                             "若章纲旧名与已发生的事实冲突，沿用已确认身份。同职务换人须交代交接，已死者不能无故再次行动。")
            elif action == "review":
                prompt_data=fit_prompt_budget(prompt_data, max_chars=30000)
            if (self.serial_length and action in {"bible","master_outline","complete_master","outline",
                                                  "fill_outline","redraft_outline"}
                    and not any(c["body"].strip() for c in p["chapters"])):
                references = shelf_originality.ShelfCheck(self.library,p["id"]).names_context()
                if references:
                    prompt_data = prompt_data | references
                    task += "\n" + shelf_originality.PLANNING_GUIDANCE
            if action in {"write","redraft"}:
                task=task.replace(LEGACY_HOOK_TASK, "")
                task += ("\n同场冲突尽量写出看得见的进展，章尾让读者知道接下来要等什么。"
                         "短线优先用本章的人物行动兑现，卷内和全书的重点按大纲推进。")
                if self.serial_length:
                    task=task.replace("内容必须完整：该写的场景、因果、对白和章尾钩子一个都不能少，结尾不得截断、不得含糊收场。",
                                      "正文只兑现本章主冲突所需的关键行动、实际结果和章尾承接。场景中的动作、对白和表情可取舍。")
                    task += ("\n动笔前按本章目标在内部划分篇幅。优先用一到两个连续场景写完本章主要冲突、"
                             "关键选择和结果。合并同一目的下的动作，用简短转场带过辅助细节。"
                             "标为「后续承接（本章不展开）」的情节由后续章节兑现，本章只留下引子。")
            if action in {"master_outline","complete_master","outline","fill_outline"} and not (
                    action=="complete_master" and timing_patch_only(p)):
                task += ("\n规划少量贯穿全书的承诺。章内优先安排读者看得见的短期得失，"
                         "较大高潮拆成数次有进展的选择和结果，避免用多条隐性线索替代主角行动。")
            if action in {"write","redraft","revise","polish","compress","outline","fill_outline","redraft_outline","length_replan"}:
                prompt_data = prompt_data | {"目标正文字符": profiles.SERIAL_CHAPTER_TARGET}
            if action=="revise" and "patches" in shape:
                task+="\n只处理已勾选的意见。若只涉及用词或语气，保留同一段其余句子的原文。"
            if short_story.is_story(p) and action in {"write","redraft","revise","outline","fill_outline"}:
                task+="\n"+short_story.GUIDANCE
                prompt_data["叙事视角与形式"] = short_story.guidance(p)
            if action in {"bible","master_outline","complete_master","outline","fill_outline","redraft_outline",
                          "length_replan","write","redraft","revise",shelf_originality.REWRITE}:
                task+="\n"+ABILITY_DESIGN_RULE
                if p.get("revision_direction"):
                    task+=("\n「已确认的后续修订方向」在指定章节起优先于旧总纲、旧章纲、原始灵感和前文中的历史设定。"
                           "已成文段落作为过去发生的事，用剧情承接设定变化。")
            if action in {
                    "bible","master_outline","complete_master","plan_audit","outline","fill_outline","redraft_outline",
                    "length_replan","write","redraft","revise",shelf_originality.REWRITE}:
                if rule := required_ending_rule(p):
                    task+="\n"+rule
            if "主要角色动态人设卡" in prompt_data:
                prompt_data["主要角色动态人设卡"] = prompt_data.pop("主要角色动态人设卡")
            writer_notes = (chapter_length_notes(notes) if action in BODY_ACTIONS or action in
                            {"outline","fill_outline","redraft_outline","length_replan"} else notes)
            tail = "\n作者补充要求："+writer_notes if writer_notes.strip() else ""
            if action == serial_pacing.REVIEW:
                tail += serial_stage_review.PACING_REVIEW_TAIL
            else:
                tail += serial_pacing.prompt_tail(p,action,param)
                if action=="fill_outline" and serial_pacing.needs_new_title(p, require_chapter(p,param)):
                    tail += CHAPTER_TITLE_GUIDANCE + CHAPTER_TITLE_VARIETY_GUIDANCE
            if self.serial_length and action in BODY_ACTIONS:
                prompt_data = _writer_instructions(prompt_data, profiles.SERIAL_CHAPTER_TARGET)
                task = _SERIAL_LIMIT_NOTE.sub(f"正文目标约 {profiles.SERIAL_CHAPTER_TARGET} 字", task)
            system = MARKER_RULES if marked else NARRATIVE_RULES
            if (action in MARKER_ACTIONS or action == "review") and "已验收剧情证据" in prompt_data:
                user = chapter_message(system, task+format_block, prompt_data, tail)
            else:
                user = task+format_block+"\n作品资料：\n"+boxed(prompt_data)+tail
            if title_candidate is not None:
                user=("换卷后只补章名，保留新章纲。"+CHAPTER_TITLE_GUIDANCE+CHAPTER_TITLE_VARIETY_GUIDANCE
                      +'\n输出 json 结构：{"title":"新章名"}\n作品资料：\n'
                      +boxed({"章号":param,"新章纲":title_candidate["outline"],
                              "不可沿用的章名":[c["title"] for c in p["chapters"][max(0,param-11):param]]}))
                limit=480
            review_route=getattr(self.provider,"full_review_requested",None)
            separate=bool(action in {"full_submission_scan",short_story.ACTION,*MACRO_REVIEW_STEPS} and review_route and review_route())
            request = dict(key=key, model=model, system=system, user=user, structured=not marked, thinking=False)
            if separate:
                request["prefer_full_review"] = True
            raw, reason, usage = self.provider.complete(**request, max_tokens=limit)
            # The gateway owns retries after adapting the routed model's limits.
            # Only plain providers returning a raw length reason use this fallback.
            if (reason in {"length", "max_tokens"} and limit < 65536
                    and not getattr(self.provider, "handles_output_retry", False)):
                boosted = min(65536, max(limit * 2, 32768))
                raw, reason, usage = self.provider.complete(**request, max_tokens=boosted)
            actual_model = (self.provider.active_model_name() if hasattr(self.provider, "active_model_name") else "") or model
            charged = meter(actual_model,action,usage) if self.track_usage else None
            if reason in {"length", "max_tokens"}:
                raise StepFailure("模型输出被截断。原稿保留，请缩减材料或更换模型。", charged)
            if reason!="stop" or not raw:
                raise StepFailure("AI 这次没写完。原稿保留，可重试。",charged,model_feedback=True)
            try:
                val = parse_marked(raw) if marked else narrative.structured_json(raw)
            except (TypeError,ValueError):
                if action in {"opening_check",serial_pacing.REVIEW}:
                    raise StepFailure("AI 回复格式不完整，json 解析失败，请返回一个完整对象。",
                                      charged,model_feedback=True) from None
                raise StepFailure("AI 回复格式不完整。原稿保留，可重试。",charged,model_feedback=True) from None
            if action in {"opening_check",serial_pacing.REVIEW} and not isinstance(val,dict):
                raise StepFailure("AI 回复格式不完整，json 顶层必须是单个对象。",charged,model_feedback=True)
            if val is None:
                raise StepFailure("AI 回复格式不完整。原稿保留，可重试。",charged,model_feedback=True)
            if not isinstance(val,dict):
                raise StepFailure("AI 回复不是可用的稿件。原稿保留，可重试。",charged,model_feedback=True)
            if rating_request is not None:
                return val, data, charged
            try:
                if action=="fill_outline" and serial_pacing.needs_new_title(p, require_chapter(p,param)):
                    if title_candidate is not None:
                        val=title_candidate | {"title":val.get("title")}
                    required_str(val,"outline",5000)
                    heading=val.get("title")
                    used={chapter_title_key(c["title"]) for c in p["chapters"]}
                    frequent=serial_stage_review.repeated_title_actions(p["chapters"][:param-1])
                    if (not isinstance(heading,str) or not 2<=len(heading.strip())<=22
                            or not chapter_title_key(heading) or chapter_title_key(heading) in used
                            or (title_candidate is None and any(word in heading for word in frequent))
                            or re.search(r"[\r\n]|^\s*第[\d零一二三四五六七八九十百千]+章",heading)):
                        raise StepFailure("换卷补纲 JSON 字段 title 缺失、重复或格式无效。",
                                          charged,val if title_candidate is None else None,True)
                if action==shelf_originality.CHECK:
                    if "shelf_similarity" not in val:
                        raise Problem("书架核对缺少 shelf_similarity 字段。")
                    match=shelf_check.validated_evidence(val,prompt_data)
                    return {"status":"needs_rewrite" if match else "clear","match":match,
                            "name_overlaps":shelf_check.name_overlap(p)},data,charged
                if action==shelf_originality.REWRITE:
                    n=len(master_outline(p)["volumes"])
                    revised=apply_result(p,"master_outline",n,val,self.strict_length,serial_length=self.serial_length)
                    if (issue:=plan_coverage(p,revised)):
                        raise Problem(issue)
                    if revised["throughline"]==master_outline(p)["throughline"]:
                        raise Problem("重写需要给出新的主线推进方式。")
                    rows=val.get("opening")
                    expected=data["已有开篇章号"]
                    if (not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows)
                            or [row.get("number") for row in rows]!=expected):
                        raise Problem("重写须给出所有指定开篇章号的新章纲。")
                    outlines={row["number"]:required_str(row,"outline",5000) for row in rows}
                    return {"master_outline":revised,"opening":outlines,
                            "pitch":profiles.limit_generated_blurb(val.get("pitch"), p),
                            "premise":required_str(val,"premise",3000),"hook":required_str(val,"hook",500)},data,charged
                val = retention.model_response(val, shape)
                result = apply_result(p,action,param,val,self.strict_length,notes=notes,
                                      serial_length=self.serial_length, assessment_material=data)
                if self.serial_length and action in {"outline","fill_outline"}:
                    pairs = zip(result,val["chapters"]) if action=="outline" else [(result,val)]
                    for outline,row in pairs:
                        if serial_stage_review.outline_overloaded(row):
                            outline["serial_capacity_overload"]=plot.sig(outline["outline"])
                return result,data,charged
            except LengthFailure as exc:
                raise StepFailure(str(exc),charged,exc.body,True) from None
            except StepFailure:
                raise
            except Problem as exc:
                incomplete=partial_outline(p,param,val) if action=="outline" else None
                raise StepFailure(str(exc),charged,incomplete,True) from None
        except StepFailure:
            raise
        except Problem as exc:
            raise StepFailure(str(exc),charged,retry_after=_retry_wait_seconds(exc)) from None
        except (ValueError,TypeError):
            raise StepFailure("AI 回复格式不完整。原稿保留，可重试。",charged) from None

    @staticmethod
    def _commit_step(p,action,param,result,stage=False):
        from review_evidence import record_sources
        if action=="bible":
            p["bible"] = result
        elif action==shelf_originality.CHECK:
            p["shelf_plan_review"]=dict(result,at=now())
        elif action==shelf_originality.REWRITE:
            p["master_outline_previous"]=master_outline(p)
            Desk._commit_step(p,"master_outline",0,result["master_outline"])
            p["bible"].update(premise=result["premise"],arc=result["master_outline"]["throughline"],
                              ending=result["master_outline"]["ending"])
            pitch=result.get("pitch") or profiles.default_blurb(p, result["premise"])
            p.setdefault("launch",{}).update(pitch=pitch,hook=result["hook"])
            for number,outline in result["opening"].items():
                c=require_chapter(p,number)
                c.update(previous_outline=c["outline"],outline=outline,serial_generated_outline=plot.sig(outline))
                invalidate_reviews(c)
            p["shelf_plan_review"].update(status="rewritten",rewritten_at=now())
        elif action in {"master_outline","complete_master"}:
            repaired=action=="complete_master" and bool(master_repair_reason(p))
            if action=="complete_master" and not timing_patch_only(p) and needs_master_expansion(p):
                p["master_outline_expanded"]=True
            changed=result!=master_outline(p)
            if repaired and changed:
                p["master_outline_previous"]=master_outline(p)
                p["master_plan_repair"]={"at":now(),"reason":master_repair_reason(p),
                    "before":[[v.get("start"),v.get("end")] for v in master_outline(p)["volumes"]],
                    "after":[[v["start"],v["end"]] for v in result["volumes"]]}
            p["master_outline"],p["master_outline_review"] = result,False
            if changed:
                invalidate_volume_reviews(p, 1)
            if changed and result.get("threads"):
                sync_foreshadow(p)
        elif action=="outline":
            for c in result:
                c["serial_generated_outline"]=plot.sig(c["outline"])
                if serial_pacing.running(p):
                    c["pacing_auto_outline"]=c["serial_generated_outline"]
            p["chapters"].extend(result)
        elif action==serial_stage_review.ACTION:
            batch=[require_chapter(p,n) for n in result["chapters"]]
            for c in batch:
                c.pop("serial_pair_previous",None)
                if new_outline:=result["edits"].get(c["number"]):
                    if not serial_stage_review.editable_outline(p,c):
                        raise Problem("章纲已写、已发布或由作者锁定，请重新核对本批。")
                    auto_outline = c.get("pacing_auto_outline") == plot.sig(c["outline"])
                    c["previous_outline"],c["outline"]=c["outline"],new_outline
                    c["serial_generated_outline"]=plot.sig(new_outline)
                    if auto_outline:
                        c["pacing_auto_outline"]=c["serial_generated_outline"]
                if new_outline or c["number"] in result.get("capacity_checked",[]):
                    c.pop("serial_capacity_overload",None)
                    c["serial_capacity_checked"]=plot.sig(c["outline"])
            if len(batch)==2:
                batch[1]["serial_pair_previous"]=batch[0]["uid"]
            p["serial_stage_review"]={k:v for k,v in result.items() if k!="edits"} | {
                    "adjusted":list(result["edits"]),"at":now()}
        elif action==serial_pacing.REVIEW:
            p["pacing_last_review"] = {"chapter":param,"at":now()} | result
        elif action=="adapt":
            p["adaptation"] = result
        elif action=="plan_audit":
            p["plan_audit"]=result
            if isinstance(result, dict) and result.get("status") == "passed":
                plot.rebase_plan_hashes(p)
                if not plot.stale_chapters(p):
                    p.pop("plan_content_dirty", None)
        elif action in {"signing_review","debut_review"}:
            stage=action.split("_")[0]
            if result["stage_basis"] != commercial_review.basis(commercial_review.snapshot(p,stage)):
                raise Problem("阶段评审期间稿件发生变化。")
            record_sources(p,stage,result)
            p[action]=result
        elif action in {"submission_audit", "opening_check"}:
            save_assessment(p, action, result)
            if action == "opening_check" and (p.get("edit_revision") or {}).get("auto_opening_patch"):
                p.pop("edit_revision", None)
        elif action=="submission_preflight":
            record_sources(p,"health",result)
            p["submission_preflight"]=result
        elif action in MACRO_REVIEW_STEPS:
            record_sources(p,"macro_submission",result)
            p["macro_submission_review"]=result
        elif action==short_story.ACTION:
            p["short_story_review"]=result
        elif action=="full_submission_scan":
            p.setdefault("full_submission_batches",{})[str(param)]=result
        elif action=="full_submission_finish":
            if not full_book_review.current_report(dict(p,full_submission_review=result)):
                raise Problem("提交全书评分前稿件或评审依据已变化，请按当前稿件重评。")
            record_sources(p,"full_submission",result)
            p["full_submission_review"]=result
        else:
            c = require_chapter(p,param)
            if action in CHAPTER_WRITE_ACTIONS:
                require_chapter_writable(c, result)
            if action=="cast_scan":
                c.update(cast_events=result,cast_body=digest(c["body"]))
            elif action=="ending_audit":
                p["ending_audit"]={"fingerprint":ending_fingerprint(p),"chapter":param,"at":now()}|result
                edit=p.get("edit_revision") or {}
                if edit.get("auto_ending_patch") or edit.get("auto_serial_patch"):
                    p.pop("edit_revision", None)
            elif action=="continuity_check":
                c["continuity_report"] = {"body":digest(c["body"]),"report":result}
            elif action in {"polish","compress"}:
                c["proposed_edit"] = {"hash":digest(c["body"]),"body":result["body"],"action":action}
            elif action=="review":
                c.update(review=result,review_hash=digest(c["body"]))
            elif action in {"fill_outline","redraft_outline"}:
                if action=="redraft_outline" and c["outline"] != result["outline"]:
                    c["previous_outline"] = c["outline"]
                    invalidate_reviews(c)
                c.update(result)
                if action=="fill_outline":
                    c["serial_generated_outline"]=plot.sig(c["outline"])
                    c.pop("pacing_replan_title",None)
                    if c.pop("pacing_replan", False) and "title" in result:
                        c["pacing_auto_outline"]=c["serial_generated_outline"]
            elif action in {"revise","redraft","plot_recheck","refresh"} and (action != "refresh" or result.get("plot_audit")):
                from book_editor import (actual_body_diff, reconcile_patch_exports, reusable_patch_evidence, rebase_following_evidence,
                                         patch_dependencies, preserve_review_bodies)

                edit=p.get("edit_revision") or {}
                scoped_recheck = action == "plot_recheck" and c["uid"] in edit.get("dependency_rechecks", [])
                if not stage and c["body"] != result["body"]:
                    preserve_review_bodies(p)
                revision_edit = action == "revise" and (scoped_dependencies(edit) or "local_patch_diff" in result)
                if not stage and revision_edit:
                    result = reconcile_patch_exports(c, result)
                elif not stage and action in {"plot_recheck", "refresh"}:
                    from book_editor import reconcile_transition_edit
                    result = reconcile_transition_edit(c, result)
                if revision_edit and not stage:
                    result["actual_diff"] = actual_body_diff(c["body"], result["body"])
                    method = "local_patch" if "local_patch_diff" in result else "chapter"
                    result["execution_method"] = method
                    entry = edit.get("changes", {}).get(c["uid"])
                    if entry is not None:
                        entry.setdefault("requested_scope", edit.get("edit_scope") or entry.get("edit_scope") or method)
                        entry["execution_method"] = method
                reuse=reusable_patch_evidence(p,c,result) if revision_edit and not stage else None
                if reuse is not None:
                    result,rebase=reuse
                else:
                    rebase=()
                recheck=()
                targeted = not stage and (result.get("plot_audit") or {}).get("passed")
                if targeted:
                    reasons = {}
                    rebase,recheck=patch_dependencies(p,c,result,reasons=reasons)
                    if scoped_dependencies(edit):
                        for uid, rows in reasons.items():
                            saved = edit.setdefault("dependency_reasons", {}).setdefault(uid, [])
                            saved.extend(row for row in rows if row not in saved)
                if c["body"] != result["body"]:
                    if stage:
                        c["proposed_edit"] = {"hash":digest(c["body"]),"body":result["body"],
                                              "action":action,"summary":result.get("summary",""),
                                              "continuity":result.get("continuity","")}
                        return
                    if action == "revise":
                        from review_evidence import settle_revision
                        settle_revision(p, c, result, (edit.get("changes", {}).get(c["uid"]) or {}).get("audit_findings", []))
                    c["previous_draft"] = c["body"]
                    plot.revoke_legacy_freeze(c)
                    c.pop("proposed_edit",None)
                    c.pop("continuity_report",None)
                    c.pop("local_patch_diff",None)
                    c.update(result)
                    c["memory_hash"] = digest(c["body"])
                    if reuse is None and not targeted:
                        for later in p["chapters"][c["number"]:]:
                            later["memory_hash"] = ""
                            if action=="redraft":
                                invalidate_reviews(later)
                invalidate_reviews(c)
                if result.get("oversize_accepted"):
                    c["oversize_accepted"]=True
                elif result.get("oversize_accepted") is False:
                    c.pop("oversize_accepted",None)
                if "cast_events" in result:
                    c.update(cast_events=result["cast_events"],cast_body=result["cast_body"])
                if "plot_audit" in result:
                    c["plot_audit"]=result["plot_audit"]
                    c.update(summary=result["summary"],continuity=result["continuity"],memory_hash=digest(c["body"]))
                    c.pop("plot_rejected",None)
                    _resolve_foreshadow(p,result["plot_audit"])
                if revision_edit and not stage:
                    c.update(actual_diff=result["actual_diff"], execution_method=result["execution_method"])
                if "local_patch_diff" in result:
                    c["local_patch_diff"]=result["local_patch_diff"]
                edit=p.get("edit_revision") or {}
                if edit.get("auto_serial_patch") and c["uid"] in edit.get("changes",{}):
                    c["serial_generated_body"]=digest(c["body"])
                if auto_patch_kind(edit):
                    rev = p["edit_revision"]
                    if c["uid"] in rev.get("changes", {}) and c["uid"] not in rev.get("completed", []):
                        rev.setdefault("completed", []).append(c["uid"])
                for n in recheck:
                    dependent = p["chapters"][n-1]
                    dependent["fact_recheck_required"]=True
                    dependent["memory_hash"] = ""
                    invalidate_reviews(dependent)
                if (result.get("plot_audit") or {}).get("passed"):
                    c.pop("fact_recheck_required",None)
                if scoped_dependencies(edit):
                    if scoped_recheck and (result.get("plot_audit") or {}).get("passed"):
                        finished = edit.setdefault("completed_rechecks", [])
                        if c["uid"] not in finished:
                            finished.append(c["uid"])
                    queued = set(edit.get("dependency_rechecks", []))
                    queued.discard(c["uid"])
                    queued.update(p["chapters"][n-1]["uid"] for n in recheck)
                    edit["dependency_rechecks"] = [ch["uid"] for ch in p["chapters"] if ch["uid"] in queued]
                rebase_following_evidence(p,rebase)
                invalidate_volume_reviews(p, c["number"])
            else:
                c.pop("proposed_edit",None)
                if "body" in result and c["body"] != result["body"]:
                    plot.revoke_legacy_freeze(c)
                if not result.get("oversize_accepted"):
                    c.pop("oversize_accepted", None)
                c.update(result)
                if "plot_audit" in result:
                    c.pop("plot_rejected",None)
                    if result["plot_audit"].get("passed"):
                        c.pop("fact_recheck_required", None)
                    _resolve_foreshadow(p,result["plot_audit"])
                fixed = guard_chapter(p, c)
                if fixed:
                    c["auto_fix"] = (c.get("auto_fix") or []) + fixed
                c["memory_hash"] = digest(c["body"])
                if action in {"plot_recheck", "refresh"}:
                    invalidate_volume_reviews(p, c["number"])


def guard_chapter(p, c):
    """Only adjust metadata; never mutate prose after its receipt was checked."""
    if is_published_chapter(c):
        return []
    notes = []
    total = 0
    try:
        total = planned_count(p)
    except Exception:
        total = len(p["chapters"])
    if total and not serial_pacing.running(p) and c.get("number") == total:
        title_now = (c.get("title") or "").strip()
        titled = ending_title(title_now)
        if titled != title_now:
            c["title"] = titled
            notes.append("末章已标注（大结局）")
    used = {chapter_title_key(x.get("title", "")) for x in p["chapters"]
            if x.get("number") != c.get("number") and x.get("title")}
    base = (c.get("title") or "").strip()
    if chapter_title_key(base) and chapter_title_key(base) in used:
        notes.append("章名重复，请用重取章名功能；正文和已验收事实保持一致。")
    return notes



def health_report(p, limit=12):
    """本地体检：近似重复段落、时间锚倒退、可疑人名。不调用模型。"""
    from difflib import SequenceMatcher
    findings = []
    rows = []
    for c in p["chapters"]:
        for line in (c.get("body") or "").splitlines():
            line = line.strip()
            if len(line) >= 40:
                rows.append((c["number"], line))
    seen = {}
    for idx, (num, text) in enumerate(rows):
        key = re.sub(r"\W+", "", text)[:24]
        bucket = seen.setdefault(key, [])
        for other_num, other in bucket:
            if other_num == num:
                continue
            ratio = SequenceMatcher(None, text, other).ratio()
            if ratio >= 0.8:
                findings.append({"kind": "近似重复", "chapters": [other_num, num],
                                 "detail": f"相似度 {ratio:.2f}：{text[:26]}…"})
                break
        bucket.append((num, text))
    order = ["当天", "当晚", "次日", "第二天", "三天后", "一周后", "半个月后", "一个月后"]
    marks = []
    for c in p["chapters"]:
        body = c.get("body") or ""
        for phrase in order:
            if phrase in body:
                marks.append((c["number"], order.index(phrase), phrase))
    for i in range(1, len(marks)):
        prev, cur = marks[i - 1], marks[i]
        if cur[0] != prev[0] and cur[1] < prev[1] - 1:
            findings.append({"kind": "时间倒退", "chapters": [prev[0], cur[0]],
                             "detail": f"第{prev[0]}章写“{prev[2]}”，第{cur[0]}章又写“{cur[2]}”"})
    names = {c.get("name", "") for c in (p.get("role_cards") or []) if c.get("name")}
    if names:
        for c in p["chapters"]:
            for m in re.finditer(r"([\u4e00-\u9fa5]{2,3})(?:说|道|问|笑|点头)", c.get("body") or ""):
                who = m.group(1)
                if who not in names and who not in {"他们", "她们", "众人", "有人", "对方", "自己"}:
                    if not any(who in n or n in who for n in names):
                        findings.append({"kind": "疑似新人名", "chapters": [c["number"]],
                                         "detail": f"第{c['number']}章出现“{who}”，不在角色档案里"})
                        break
    latest = p["chapters"][-1]["number"] if p["chapters"] else 0
    for item in (p.get("foreshadow") or []):
        if item.get("resolved"):
            continue
        due = item.get("due")
        planted = item.get("planted")
        if due and latest > due:
            gap = latest - due
            level = "红" if gap > 40 else ("黄" if gap > 20 else "提示")
            findings.append({"kind": f"伏笔超期({level})", "chapters": [planted or 1],
                             "detail": f"计划第{due}章回收，已过 {gap} 章未收：{item['desc'][:40]}"})
        elif not due and planted and latest - planted > 40:
            findings.append({"kind": "伏笔未回收", "chapters": [planted],
                             "detail": f"第{planted}章埋下，至今未定回收章：{item['desc'][:40]}"})
    snap = p.get("rules_snapshot") or {}
    if snap.get("at_chapter"):
        old_ones = [c["number"] for c in p["chapters"]
                    if c["body"].strip() and c["number"] <= snap["at_chapter"]]
        if old_ones:
            findings.append({"kind": "旧规则章节", "chapters": old_ones[:1],
                             "detail": f"第 1–{snap['at_chapter']} 章是改规则前写的，共 {len(old_ones)} 章"})
    pay = re.compile(
        r"到账|入账|现金|打款|签字|签下|当场|翻倍|赔偿|货款|转账|打脸|跪下|认了|落袋"
        r"|突破|晋升|斩杀|击败|破阵|夺下|炼化|凝丹|结丹"
        r"|拥抱|抱住|吻|握住|红了眼|吃醋|表白|心动|护短|低头亲"
        r"|真相|破绽|认罪|铁证|推翻"
        r"|系统|奖励|积分|商城|签到|物资|囤货|庇护所|晶核|空间|粮票|工分|掌家|中馈|嫁妆|赐婚|休书|和离"
    )
    dull = [c["number"] for c in p["chapters"] if c["body"].strip() and not pay.search(c["body"])]
    if dull:
        findings.append({"kind": "无兑现动作", "chapters": dull[:1],
                         "detail": f"这些章正文里没有出现明确的打脸/突破/情感推进/证据破局动作：{dull[:8]}"})
    keys = set()
    unique = []
    for f in findings:
        sig = (f["kind"], tuple(f["chapters"]), f["detail"][:18])
        if sig in keys:
            continue
        keys.add(sig)
        unique.append(f)
    return unique[:limit * 3]



def project_lock(project_file, timeout=3.0):
    """同一本书只允许一个写入者；不同书可以同时在两个窗口写。"""
    import contextlib
    import msvcrt

    @contextlib.contextmanager
    def guard():
        lock_path = Path(str(project_file) + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock_path, "a+b")
        deadline = time.time() + timeout
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.time() > deadline:
                    fh.close()
                    raise Problem("这本书正在被另一个窗口写入，请稍后再试。") from None
                time.sleep(0.2)
        try:
            yield
        finally:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            fh.close()

    return guard()



def _resolve_foreshadow(p, receipt):
    """Mark matching book foreshadow items resolved once chapter audit confirms payoff."""
    resolved = [t for t in (receipt or {}).get("threads", []) if t.get("status") == "resolved"]
    if not resolved or not p.get("foreshadow"):
        return
    for item in p["foreshadow"]:
        if item.get("resolved"):
            continue
        desc_key = re.sub(r"\W+", "", item.get("desc", ""))
        if not desc_key:
            continue
        for thread in resolved:
            tid = re.sub(r"\W+", "", thread.get("id", ""))
            tdesc = re.sub(r"\W+", "", thread.get("desc", ""))
            if (tid and thread.get("id") == item.get("id")) or (min(len(tdesc), len(desc_key)) >= 4 and (tdesc in desc_key or desc_key in tdesc)):
                item["resolved"] = True
                break


def sync_foreshadow(p):
    """把总纲里的伏笔计划拆成条，记录埋设章与应回收章，供每章生成与体检使用。"""
    text = master_outline(p).get("threads", "") or ""
    items, seen = [], set()
    previous={re.sub(r"\W+","",x.get("desc",""))[:24]:x for x in p.get("foreshadow",[])}
    for line in re.split(r"[\n；;]+", text):
        line = line.strip(" -·*\t")
        if len(line) < 6:
            continue
        chapters = [int(x) for x in re.findall(r"第\s*(\d+)\s*章", line)]
        key = re.sub(r"\W+", "", line)[:24]
        if not key or key in seen:
            continue
        seen.add(key)
        items.append({"desc": line[:160],
                      "planted": chapters[0] if chapters else None,
                      "due": chapters[-1] if len(chapters) > 1 else None,
                      "resolved": bool(previous.get(key,{}).get("resolved",False))})
    if items:
        p["foreshadow"] = items
    return p.get("foreshadow", [])


def active_foreshadow(p, upto):
    """到第 upto 章为止仍然活跃的伏笔（已埋、未回收）。"""
    rows = []
    for item in (p.get("foreshadow") or []):
        if item.get("resolved"):
            continue
        planted = item.get("planted")
        if planted and planted > upto:
            continue
        rows.append(item)
    return rows[:12]


def export_limit(value):
    if type(value) is int and value > 0:
        if value != 10:
            raise Problem("长篇正文可导出全书或前 10 章。")
        return value
    return None


def text_export(p, compact=False, limit=None):
    if short_story.is_story(p):
        return p["title"]+"\n\n"+short_story.article(p)+"\n"
    """Export chapters in Fanqie Writer Studio batch-import compatible TXT format (第1章 标题)."""
    blocks = []
    for c in p["chapters"][:export_limit(limit)]:
        if c["body"].strip():
            heading = f"第{c['number']}章" + (" " + c["title"].strip() if c.get("title", "").strip() else "")
            body = compact_prose(c["body"]) if compact else c["body"].strip()
            blocks.append(heading + ("\n" if compact else "\n\n") + body)
    return "\n\n".join(blocks) + "\n"
