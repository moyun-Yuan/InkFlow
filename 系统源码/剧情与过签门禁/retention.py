"""Source-grounded reader retention estimates and actionable revision findings."""
from __future__ import annotations

from math import ceil, isfinite
import re

VERSION = 2
DROP_TYPES = ("poison", "cost", "pacifier", "confusion", "slow", "logic", "cringe", "other")
SKIM_KINDS = ("dragging", "filler", "lecture", "repeat", "recap")
FIX_ACTIONS = ("cut", "merge", "move_up", "amplify", "rehook", "rewrite", "reorder")
URGES = ("unknown", "none", "mild", "moderate", "strong")
SHAPE = {
    "read_on": {"verdict": "continue / hesitate / stop", "score": "0–100，可缺省",
                "reader_voice": "用我开头，10–160字，逐字沿用所引段落中的人名、物名或动作，说明翻页原因",
                "chapter": 1, "quote_ref": "B1",
                "hook": "下一页要看到哪个人物解决哪件事", "reward": "本段已经兑现的具体结果",
                "gap": "本段欠火候处及对期待的影响，充分兑现时说明原因"},
    "drop_reasons": [{"type": "poison / cost / pacifier / confusion / slow / logic / cringe / other",
                      "reason": "何处失去阅读动力，为什么", "chapter": 1, "quote_ref": "B1",
                      "severity": "blocking / warning"}],
    "skim": {"urge": "none / mild / moderate / strong", "score": "0–100，越高越想跳，可缺省",
             "spots": [{"chapter": 1, "quote_ref": "B3", "end_ref": "同章结束段编号，单段重复起点", "kind": "dragging / filler / lecture / repeat / recap",
                        "why": "为什么想跳过", "keep": "应留下的动作、信息或情绪"}]},
    "fixes": [{"priority": 1, "chapter": 1, "quote_ref": "B1",
               "action": "cut / merge / move_up / amplify / rehook / rewrite / reorder",
               "detail": "在原文哪处如何修改，保留什么", "expected_gain": "读者将更早看到、理解或期待什么"}],
}
TASK = (
    "【番茄读者留存视角】只依据本次提供的原文和作品定位，进行编辑模拟。\n"
    "分别用read_on.hook、reward、gap拆解期待、当场回报与落差，引用能支撑判断的原文段。"
    "read_on.reader_voice 须有‘我’，10–160字，至少连续两个字取自同一 quote_ref 的人名、物名或动作。"
    "hook、reward、gap 每项至少五字，三项各不相同。完结时写结局对前文期待的回应。禁止只说节奏好或期待后续。"
    "跳读区间给同章有序起止编号、发闷原因和删后必须保留的信息。"
    "给1–2条能直接动笔的改法，每条写出改哪句话、换什么动作、预期读者看到什么。"
    "不同位置分别评判，不机械判strong，不复制上一章的理由。"
    "① 给出愿不愿意继续读的0–100分和第一人称原因；80以上愿追，50–79犹豫，低于50放弃。"
    "从已读内容中引用决定这一选择的章号、编号或原句。无法判断就省略分数。\n"
    "② 有具体劝退点才列drop_reasons，解释哪段的什么变化让哪类读者失去兴趣。"
    "个人口味和短暂受挫通常是提醒；重大问题须有原文可复核。\n"
    "③ 跳读单独给urge和0–100分，越高越想跳；缺测省略。强烈跳读必须列出具体位置、原因和要保留的信息。\n"
    "④ 对每个优先修订点给出章号、原文编号或原句、具体编辑动作及可观察的预期改善。"
    "相同问题只提一次，不按问题数量扣分。遵从原文定位，避免凭空加冲突；没有问题返回空数组。"
)


def model_response(value, shape):
    """Tag fresh reader feedback at ingestion. Saved reports keep their original scoring contract."""
    if isinstance(value, dict) and "retention" in shape and isinstance(value.get("retention"), dict):
        return value | {"retention": value["retention"] | {"requires_detail": True}}
    return value


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _score(value):
    if type(value) not in (int, float, str):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if isfinite(number) and 0 <= number <= 100 else None


def _rows(value):
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def verdict_for(score):
    if score is None:
        return "unverified"
    return "continue" if score >= 80 else "hesitate" if score >= 50 else "stop"


def canonical_ref(value, chapter=None):
    if not isinstance(value, str) or len(value) > 60:
        return ""
    token = value.strip().strip("<>【】[]`").strip()
    match = re.fullmatch(r"(?:C([1-9][0-9]*)\s*[.\-]\s*)?B([1-9][0-9]*)", token, re.I)
    if not match:
        return ""
    number = int(match[1]) if match[1] else chapter
    return f"C{number}.B{match[2]}" if type(number) is int and number > 0 else ""


def source_quote(row, spans):
    """Resolve evidence only within the declared chapter and block."""
    chapter = row.get("chapter")
    if type(chapter) is not int or chapter < 1 or not isinstance(spans, dict):
        return ""
    blocks = spans.get(chapter)
    if not isinstance(blocks, dict):
        return ""
    ref = row.get("quote_ref")
    literal = row.get("quote")
    if literal is not None and not isinstance(literal, str):
        return ""
    literal = (literal or "").strip()
    if not ref and canonical_ref(literal, chapter):
        ref, literal = literal, ""
    if ref:
        canonical = canonical_ref(ref, chapter)
        if not canonical.startswith(f"C{chapter}."):
            return ""
        candidates = [blocks.get(k) for k in (canonical, canonical.replace(".", "-"), canonical.split(".")[1])]
        block = next((v for v in candidates if isinstance(v, str) and v.strip()), "")
        if not literal:
            return block
        return literal if len(literal) >= 4 and literal in block else ""
    return literal if len(literal) >= 4 and any(isinstance(v, str) and literal in v for v in blocks.values()) else ""


def _location(row, spans):
    chapter = row.get("chapter")
    quote = source_quote(row, spans) if spans is not None else _text(row.get("quote"), 300)
    return {"chapter": chapter if type(chapter) is int and chapter > 0 else None,
            "quote": quote[:300], "quote_ref": _text(row.get("quote_ref"), 60),
            "quote_verified": bool(quote and spans is not None)}


def _unique(rows, fields):
    seen, result = set(), []
    for row in rows:
        identity = tuple(row.get(k) for k in fields)
        if identity not in seen:
            seen.add(identity)
            result.append(row)
    return result


def _skim_fix(spot):
    keep = spot.get("keep") or "推动剧情的动作或信息"
    return {"priority": 1, "chapter": spot["chapter"], "quote": spot["quote"], "quote_ref": spot["quote_ref"],
            "quote_verified": spot["quote_verified"], "action": "cut",
            "detail": f"压缩此处引起跳读的段落（{spot['why']}），保留{keep}。",
            "expected_gain": f"让读者更早读到{keep}。"}


def clean(value, *, scope="opening3", spans=None, commercial=False):
    if not isinstance(value, dict):
        return {}
    read = value.get("read_on") if isinstance(value.get("read_on"), dict) else {}
    skim = value.get("skim") if isinstance(value.get("skim"), dict) else {}
    reasons, spots, fixes = [], [], []
    for row in _rows(value.get("drop_reasons")):
        loc, reason = _location(row, spans), _text(row.get("reason"), 160)
        if reason and (spans is None or loc["quote"]):
            reasons.append(loc | {"type": row.get("type") if row.get("type") in DROP_TYPES else "other",
                                  "reason": reason, "severity": "blocking" if row.get("severity") == "blocking" else "warning"})
    reasons.sort(key=lambda r: (r["severity"] != "blocking", r["chapter"] or 0))
    reasons = _unique(reasons, ("chapter", "quote", "reason"))[:8]
    for row in _rows(skim.get("spots")):
        loc, why = _location(row, spans), _text(row.get("why"), 160)
        if value.get("requires_detail") and (not _text(row.get("keep"), 100) or
                not (row.get("end_ref") or (scope == "short_story" and row.get("quote")))):
            continue
        if row.get("end_ref"):
            start = canonical_ref(row.get("quote_ref"), loc["chapter"])
            end = canonical_ref(row["end_ref"], loc["chapter"])
            end_quote = source_quote({"chapter": loc["chapter"], "quote_ref": end}, spans)
            if (not start or not end_quote or int(end.split(".B")[1]) < int(start.split(".B")[1])
                    or not _text(row.get("keep"), 100)):
                continue
            loc.update(end_ref=end, end_quote=end_quote[:300])
        if why and (spans is None or loc["quote"]):
            spots.append(loc | {"kind": row.get("kind") if row.get("kind") in SKIM_KINDS else "dragging",
                                "why": why, "keep": _text(row.get("keep"), 100)})
    spots = _unique(spots, ("chapter", "quote", "why"))[:10]
    for row in _rows(value.get("fixes")):
        loc = _location(row, spans)
        action, detail, gain = row.get("action"), _text(row.get("detail"), 240), _text(row.get("expected_gain"), 120)
        if not loc["chapter"] or action not in FIX_ACTIONS or not detail or not gain or not loc["quote"]:
            continue
        priority = row.get("priority")
        fixes.append(loc | {"priority": priority if type(priority) is int and priority > 0 else 1,
                            "action": action, "detail": detail, "expected_gain": gain})
    urge = skim.get("urge") if skim.get("urge") in URGES else "unknown"
    if commercial and urge == "strong":
        covered = {(f["chapter"], f["quote"]) for f in fixes}
        for spot in spots:
            if spot["quote_verified"] and (spot["chapter"], spot["quote"]) not in covered:
                fixes.append(_skim_fix(spot))
                covered.add((spot["chapter"], spot["quote"]))
    if not (read or reasons or spots or fixes or skim):
        return {}
    score, voice = _score(read.get("score")), _text(read.get("reader_voice"), 160)
    dimensions = {k: _text(read.get(k), 220) for k in ("hook", "reward", "gap")}
    loc = _location(read, spans)
    # Ask for a name, object or action from the cited passage in the reader's own explanation.
    source_terms = {part[i:i+2] for part in re.findall(r"[\w]+", loc["quote"]) for i in range(len(part)-1)}
    grounded = any(term in voice for term in source_terms)
    detailed = (grounded and loc["quote_verified"] and "我" in voice and len(voice) >= 10 and
                score is not None and all(len(text) >= 5 for text in dimensions.values()) and
                len(set(dimensions.values())) == 3)
    generic = re.fullmatch(r"(?:我觉得|我感觉)?(?:节奏不错|节奏很好|挺好看|期待后续|非常精彩|想继续读)[。！! ]*", voice)
    if generic:
        detailed = False
    has_dimensions = any(k in read for k in dimensions)
    gaps=[]
    if score is None:
        gaps.append("追读数值")
    if not loc["quote_verified"]:
        gaps.append("章号与引文")
    elif not grounded:
        gaps.append("理由未对应所引原文")
    if "我" not in voice or len(voice)<10 or generic:
        gaps.append("第一人称追读理由")
    if any(len(text)<5 for text in dimensions.values()) or len(set(dimensions.values()))<3:
        gaps.append("期待、回报和落差")
    # Older providers can supply a verified scalar score without a payoff breakdown.
    legacy_evidence = not has_dimensions and loc["quote_verified"] and grounded
    explicit_stop = read.get("verdict") == "stop"
    is_negative = explicit_stop or (score is not None and score < 50)
    if generic or (not detailed and not (is_negative and loc["quote_verified"] and len(voice) >= 8)
                   and (has_dimensions or value.get("requires_detail") and not legacy_evidence)):
        score, voice = None, ""
    stop = explicit_stop or score is not None and score < 50
    stop_evidence = {}
    if stop:
        if loc["quote_verified"] and voice:
            stop_evidence = loc | {"reason": voice}
        else:
            stop_evidence = next((r for r in reasons if r["quote_verified"]), {})
    read_on = loc | (dimensions if detailed else {}) | {"detail_verified": bool(detailed), "verdict": "stop" if explicit_stop else verdict_for(score), "score": score, "reader_voice": voice}
    return {"version": VERSION, "scope": scope, "score_unverified": score is None,
            "verification_gaps":gaps if score is None else [],
            "skim_unverified": urge == "strong" and not spots,
            "explicit_stop": explicit_stop, "stop_evidence": stop_evidence,
            "stop_unverified": bool(stop and not stop_evidence), "read_on": read_on,
            "drop_reasons": reasons, "skim": {"urge": urge, "score": _score(skim.get("score")), "spots": spots},
            "fixes": _unique(sorted(fixes, key=lambda r: r["priority"]), ("chapter", "quote", "action", "detail"))[:6]}


CATEGORY_TO_TYPE = {"continuity": "confusion", "hook": "slow", "payoff": "pacifier",
                    "rules": "cringe", "progression": "slow", "opening": "slow"}


def fallback(report, issues, *, scope):
    drops, fixes = [], []
    for issue in _rows(issues):
        loc = _location(issue, None)
        reason = _text(issue.get("reason"), 160)
        if reason:
            drops.append(loc | {"type": CATEGORY_TO_TYPE.get(issue.get("category"), "other"), "reason": reason,
                                "severity": "blocking" if issue.get("severity") == "blocking" else "warning"})
        if loc["chapter"] and loc["quote"] and issue.get("fix") and issue.get("impact"):
            fixes.append(loc | {"priority": len(fixes) + 1, "action": "rewrite",
                                "detail": _text(issue.get("fix"), 240), "expected_gain": _text(issue.get("impact"), 120)})
    return {"version": VERSION, "scope": scope, "score_unverified": True, "explicit_stop": False, "stop_evidence": {}, "stop_unverified": False,
            "skim_unverified": False, "read_on": {"verdict": "unverified", "score": None, "reader_voice": ""},
            "drop_reasons": _unique(drops, ("chapter", "quote", "reason"))[:8],
            "skim": {"urge": "unknown", "score": None, "spots": []}, "fixes": fixes[:6]}


def merge(items, *, scope="full_book"):
    items = list(items or ())
    rows = [r if isinstance(r, dict) and r.get("version") in (1, VERSION) else {} for r in items]
    if not any(rows):
        return {}
    def measured(row):
        if row.get("score_unverified") or row.get("version") == 1 and "score_unverified" not in row:
            return None
        return _score((row.get("read_on") or {}).get("score"))
    curve = [measured(r) for r in rows]
    complete = all(v is not None for v in curve)
    lead = sorted(rows, key=measured)[ceil(.2 * len(rows)) - 1] if complete else {}
    read = {"score": None, "reader_voice": "", "verdict": "unverified"} | (lead.get("read_on") or {})
    cliffs = [[i, i + 1] for i in range(1, len(curve)) if all(v is not None and v < 55 for v in curve[i-1:i+1])]
    drop = [d for r in rows for d in _rows(r.get("drop_reasons"))]
    spots = [s for r in rows for s in _rows((r.get("skim") or {}).get("spots"))]
    fixes = [f for r in rows for f in _rows(r.get("fixes"))]
    skim = [r.get("skim") or {} for r in rows]
    urge = max((s.get("urge") for s in skim if s.get("urge") in URGES), key=URGES.index, default="unknown")
    skim_scores = [_score(s.get("score")) for r, s in zip(rows, skim)
                   if not (r.get("version") == 1 and (r.get("score_unverified") or s.get("score") == 0))]
    explicit = [r for r in rows if r.get("explicit_stop")]
    low = complete and measured(lead) < 50
    stop_evidence = next((r["stop_evidence"] for r in explicit if r.get("stop_evidence")), {})
    if low and not stop_evidence:
        stop_evidence = lead.get("stop_evidence") or {}
    return {"version": VERSION, "scope": scope, "score_unverified": not complete,
            "verification_gaps":[f"第{i}窗"+"、".join(r.get("verification_gaps") or ["追读依据"])
                                 for i,r in enumerate(rows,1) if measured(r) is None][:8],
            "read_on": read, "curve": curve, "cliffs": cliffs,
            "explicit_stop": bool(explicit), "stop_evidence": stop_evidence,
            "stop_unverified": bool((explicit or low) and not stop_evidence),
            "skim_unverified": any(r.get("skim_unverified") for r in rows),
            "drop_reasons": _unique(sorted(drop, key=lambda d: (d.get("severity") != "blocking", d.get("chapter") or 0)),
                                    ("chapter", "quote", "reason"))[:6],
            "skim": {"urge": urge, "score": max((v for v in skim_scores if v is not None), default=None),
                     "spots": _unique(spots, ("chapter", "quote", "why"))[:8]},
            "fixes": _unique(sorted(fixes, key=lambda f: f.get("priority", 1)), ("chapter", "quote", "action", "detail"))[:6]}


def request_material(subject):
    return {"评价对象": subject, "读者画像": "喜爱本书题材的番茄免费频道读者",
            "输出要求": "只依据本次原文与编号，不引用计划、摘要或后续章节"}


def edit_findings(lens):
    """Match UI card order. Link a remedy only to the same cited passage."""
    drops, spots, fixes = (_rows(lens.get("drop_reasons")), _rows((lens.get("skim") or {}).get("spots")), _rows(lens.get("fixes")))
    rows = []
    for row in drops + spots:
        matching = next((f for f in fixes if row.get("quote") and f.get("quote") == row["quote"]
                         and f.get("chapter") == row.get("chapter")), {})
        rows.append(row | {"reason": row.get("reason") or row.get("why", ""), "fix": matching.get("detail", ""),
                           "category": "retention", "severity": row.get("severity", "warning")})
    for row in fixes:
        quote = row.get("quote")
        if not quote and lens.get("version") in (None, 1):
            locations = {d["quote"] for d in drops + spots if d.get("chapter") == row.get("chapter") and d.get("quote")}
            quote = locations.pop() if len(locations) == 1 else ""
        rows.append(row | {"quote": quote or "", "reason": row.get("expected_gain") or row.get("detail", ""),
                           "fix": row.get("detail", ""), "category": "retention", "severity": "warning"})
    return rows
