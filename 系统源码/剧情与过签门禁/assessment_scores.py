"""Evidence-weighted editorial rubrics and commercial review decisions."""
import math

import retention

VERSION = 5
PASS_SCORE = 80
MIN_COVERAGE = 80
LEVELS = "0–3 严重失效 · 4–5 明显劝退 · 6–7 有待改善 · 8 达标 · 9–10 表现突出"
RUBRICS = {
    "opening": {
        "position": ("书名、简介与定位", 15, "书名与已有简介承诺什么体验，正文如何兑现？缺简介时只评书名与正文。"),
        "conflict": ("开篇冲突与选择", 20, "读者能否说出主角当下的目标、阻力，以及他为此做的第一件事？"),
        "payoff": ("前三章兑现", 25, "选择是否带来可见后果或回报？信息突破、局势变化、情绪和关系进展都可以成立。"),
        "hook": ("章尾追读", 20, "读者具体想知道什么，为什么此时在意？接受行动、情绪、信息等不同钩子。"),
        "clarity": ("阅读清晰度", 10, "第一次读时，人物、视角、现场和关键信息是否容易理解？"),
        "continuity": ("因果与设定", 10, "人物所知、行动前提和后果能否衔接？指认矛盾时说明相冲的两处事实。"),
    },
    "short_story": {
        "lead": ("前300字导语", 30, "读者如何迅速理解谁遇到了什么事，为什么关心接下来的选择？"),
        "twist": ("反转与情绪递进", 30, "参考每1500–2500字的阅读体验，检查行动、信息或情绪是否有实质推进，允许连续铺垫后集中兑现。"),
        "paywall": ("试读卡点", 20, "检查25%–45%区间的转折或段末追问如何承接前文，并让读者愿意继续。"),
        "payoff_end": ("结局清算与余味", 20, "核心矛盾与主角选择有何结果，开篇情绪或承诺如何回响？"),
    },
    "submission": {
        "promise": ("题材卖点与开篇", 20, "书名和开篇承诺明确，实际开篇能让读者见到核心看点。"),
        "momentum": ("主线与节奏", 25, "抽检章节出现哪些分阶段进展？区分有回报的铺垫和重复冲突。"),
        "character": ("人物选择与情绪", 20, "人物选择如何改变局势、关系、认知或所得？以本书承诺的体验衡量。"),
        "closure": ("伏笔与结局", 25, "终章能读出主冲突结果、选择和后果，以及关键人物去向。"),
        "readability": ("正文易读性", 10, "场景、对话和叙事视角是否清楚？指出理解实际受阻的位置。"),
    },
}
CORE_DIMENSIONS = {
    "opening": ("conflict", "payoff"),
    "submission": ("momentum", "character", "closure"),
    "short_story": ("lead", "twist", "payoff_end"),
}
EDITORIAL_PERCENT = {"opening": 65, "submission": 70, "full": 70, "short_story": 60}
WEIGHT_OVERRIDES = {
    "submission": {
        "romance": {"promise": 20, "momentum": 20, "character": 25, "closure": 25, "readability": 10},
        "mystery": {"promise": 20, "momentum": 25, "character": 15, "closure": 30, "readability": 10},
        "daily": {"promise": 20, "momentum": 20, "character": 25, "closure": 20, "readability": 15},
    },
}
SHAPE = {"dimension":"量表维度的英文ID","grade":8.5,"chapter":1,"quote_ref":"B1","reason":"说明这段原文怎样影响该维度"}
GRADE_RULE = ("ratings[].grade 只能是 0 到 10 的 JSON 数字，可有小数。所有维度均按十分制。"
              "量表的满分只用于程序加权，例如该维度占 20 分、表现八成时填 8，不能填 16 或 80。"
              "请按实际表现独立评分，不照抄结构示例。")
PROMPT = (
    "另按评分量表输出 ratings。"+GRADE_RULE+"每个适用维度仅给一条0–10分、证据章号、该章原文编号及理由。"
    "以正文中的行动、变化或读者实际受阻处解释得分。证据不足时省略维度，切勿以0代缺项。"
    "同一个根因选择最直接受影响的维度；其他维度只有独立的影响和证据才相应降分。"
    "低分要具体指出哪里失效；硬门禁结论另行核对。"
)


def _rubric_bucket(profile):
    overlay = profile.get("overlay_key")
    if overlay in ("modern_romance", "ancient_romance", "xianxia_romance", "suspense_romance"):
        if profile.get("relationship_mode") not in ("unspecified", "no_cp") and profile.get("has_cp_romance") is not False:
            return "romance"
    if overlay in ("mystery_suspense", "mystery_rules"):
        return "mystery"
    if overlay in ("modern_daily", "era_farming"):
        return "daily"
    return ""


def _effective_rubric(scope, profile=None):
    profile = profile if isinstance(profile, dict) else {}
    weights = WEIGHT_OVERRIDES.get(scope, {}).get(_rubric_bucket(profile), {})
    final_only = {"payoff_end", "paywall"} if scope == "short_story" else {"closure"}
    return {key: (label, weights.get(key, weight), rule)
            for key, (label, weight, rule) in RUBRICS[scope].items()
            if not (profile.get("is_completed") is False and key in final_only)}


def material(scope, profile=None):
    return {"等级": LEVELS, "评分规则": GRADE_RULE, "维度": {key: {"名称": label, "满分": weight, "grade上限":10, "标准": rule}
                                  for key, (label, weight, rule) in _effective_rubric(scope, profile).items()}}


def _number(value, maximum):
    return type(value) in (int, float) and 0 <= value <= maximum and math.isfinite(value)


def score(scope, values, samples, profile=None):
    rubric = _effective_rubric(scope, profile)
    rows, conflicts = {}, set()
    for value in values if isinstance(values, list) else ():
        if not isinstance(value, dict):
            continue
        key, grade = value.get("dimension"), value.get("grade")
        reason = value.get("reason")
        if not isinstance(key, str) or key not in rubric or not _number(grade, 10) or not isinstance(reason, str) or not reason.strip():
            continue
        quote = retention.source_quote(value, samples)
        if not quote:
            continue
        row = {"chapter": value["chapter"], "quote": quote, "grade": grade, "reason": reason.strip()[:500]}
        if key in rows and rows[key]["grade"] != grade:
            conflicts.add(key)
        else:
            rows.setdefault(key, row)
    dimensions = []
    for key, (label, weight, _) in rubric.items():
        row = rows.get(key) if key not in conflicts else None
        dimensions.append({"id": key, "label": label, "max": weight,
                           "points": round(weight * row["grade"] / 10, 4) if row else None} | (row or {}))
    return editorial_totals(dimensions, required_dimensions=CORE_DIMENSIONS[scope])


def editorial_totals(dimensions, required_dimensions=()):
    eligible = sum(row["max"] for row in dimensions)
    covered = [row for row in dimensions if _number(row.get("points"), row["max"])]
    weight = sum(row["max"] for row in covered)
    missing = [row["id"] for row in dimensions if row not in covered]
    core = [key for key in missing if key in required_dimensions]
    total = None
    if weight and 100 * weight >= MIN_COVERAGE * eligible and not core:
        total = round(100 * sum(row["points"] for row in covered) / weight, 2)
    return {"version": VERSION, "dimensions": dimensions, "covered": len(covered), "total": total, "max": 100,
            "covered_weight": weight, "eligible_weight": eligible,
            "coverage_percent": round(100 * weight / eligible, 2) if eligible else 0,
            "missing_dimensions": missing, "missing_core": core}


def rating_repair_material(material, missing, sample_key, metadata, sample_fields):
    rubric = material["评分量表"]
    projected = material | {"评分量表": rubric | {"维度": {key: rubric["维度"][key] for key in missing}}}
    return {key: projected[key] for key in metadata if key in projected} | {
        sample_key: [
            {key: row[key] if default is None else row.get(key, default) for key, default in sample_fields.items()}
            for row in material[sample_key]
        ],
    }


def merge_review_score(report, scope, supplement):
    original = report["score"]
    score = fill_missing_score(scope, original, supplement)
    if score is original:
        return report
    updated = dict(report, score=score)
    updated.pop("status", None)
    return finalize(updated, scope)


def fill_missing_score(scope, original, supplement):
    additions = {row["id"]: row for row in supplement["dimensions"] if row["points"] is not None}
    existing = original["dimensions"]
    merged = [additions.get(row["id"], row) if row["points"] is None else row for row in existing]
    return original if merged == existing else editorial_totals(merged, CORE_DIMENSIONS[scope])


def finalize(report, scope):
    score = report["score"]
    editorial = score.get("editorial_score", score.get("total"))
    editorial = editorial if _number(editorial, 100) else None
    lens = report.get("retention") or retention.fallback(report, report.get("issues", []), scope=scope)
    report["retention"] = lens
    read = lens.get("read_on") or {}
    reader = read.get("score")
    if lens.get("score_unverified") or not _number(reader, 100):
        reader = None
    percent = EDITORIAL_PERCENT[scope]
    raw = round((editorial * percent + reader * (100 - percent)) / 100, 2) if editorial is not None and reader is not None else None
    stop = lens.get("explicit_stop") or reader is not None and reader < 50
    stop_evidence = lens.get("stop_evidence") or {}
    caps = []
    if stop and stop_evidence.get("quote"):
        caps.append({"code": "reader_stop", "limit": 68, **stop_evidence})
    for row in score.get("dimensions", []):
        if (row["max"] >= 12 and _number(row.get("points"), row["max"])
                and row["points"] <= .3 * row["max"] and row.get("quote") and row.get("reason")):
            caps.append({"code": "editorial_low", "limit": 78, "dimension": row["id"],
                         "chapter": row.get("chapter"), "quote": row["quote"], "reason": row["reason"]})
    final = raw
    applied = []
    if raw is not None and caps:
        cap = min(caps, key=lambda item: item["limit"])
        if raw > cap["limit"]:
            related = [item["dimension"] for item in caps if item.get("dimension")
                       and item.get("chapter") == cap.get("chapter") and item.get("quote") == cap.get("quote")]
            applied = [dict(cap, related_dimensions=related)]
            final = cap["limit"]
    score.update(editorial_score=editorial, retention_score=reader, final_score=final, total=final,
                 uncapped_score=raw, cap_reasons=applied, mix_weights={"editorial": percent, "retention": 100 - percent})
    report.update(editorial_score=editorial, retention_score=reader, final_score=final)
    blocked = any(i.get("severity") == "blocking" for i in report.get("issues", []))
    blocked |= any(i.get("severity") == "blocking" and i.get("quote_verified") for i in lens.get("drop_reasons", []))
    missing = final is None or report.get("unverified_count") or lens.get("skim_unverified") or stop and not stop_evidence
    if blocked or stop and stop_evidence or (final is not None and final < PASS_SCORE and not missing):
        report["status"] = "needs_revision"
    elif missing:
        if report.get("status") != "needs_revision":
            report["status"] = "needs_verification"
    else:
        report.setdefault("status", "passed")
    return report


def verification_note(report):
    """Name the unmet scoring checks before surfacing optional revision advice."""
    score=report.get("score") or {}
    lens=report.get("retention") or {}
    gaps=[]
    if lens.get("score_unverified"):
        missing="、".join(lens.get("verification_gaps") or [])
        gaps.append("模拟读者追读分缺少有效证据"+(f"（{missing}）" if missing else ""))
    if lens.get("skim_unverified"):
        gaps.append("强烈跳读缺少可定位区间")
    if lens.get("stop_unverified"):
        gaps.append("弃读判断缺少可定位原句")
    if isinstance(score,dict) and score.get("missing_core"):
        labels={d["id"]:d.get("label",d["id"]) for d in score.get("dimensions",[]) if d.get("id")}
        gaps.append("核心评分缺项："+"、".join(labels.get(k,k) for k in score["missing_core"]))
    if report.get("unverified_count"):
        gaps.append(f"还有 {report['unverified_count']} 处引文待核实")
    return "。".join(gaps)


def review_passed(report):
    if not isinstance(report, dict):
        return False
    score = report.get("score")
    lens = report.get("retention") or {}
    if not isinstance(score, dict) or not isinstance(lens, dict):
        return False
    final = score.get("final_score")
    return (score.get("version") == VERSION and report.get("status") == "passed"
            and not report.get("unverified_count") and not score.get("missing_core")
            and not lens.get("score_unverified") and not lens.get("skim_unverified") and not lens.get("stop_unverified")
            and _number(score.get("editorial_score"), 100) and _number(score.get("retention_score"), 100)
            and _number(final, 100) and final >= PASS_SCORE)
