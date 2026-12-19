"""Commercial gates operate on a bounded, consecutive manuscript snapshot."""
from review_scope import written_prefix_chapters, is_complete
import editorial_profiles as profiles
from llm_gateway import Problem

STAGES = {"signing": (20000, 10), "debut": (80000, 50)}


def eligibility(project):
    from workbench import count
    chapters = written_prefix_chapters(project)
    words = sum(count(c["body"]) for c in chapters)
    serial = project.get("work_type") != "short_story"
    return {"chapters": len(chapters), "words": words, "final": serial and is_complete(project),
            **{stage: serial and words >= floor for stage, (floor, _) in STAGES.items()}}


def snapshot(project, stage):
    from workbench import count
    if stage not in STAGES or project.get("work_type") == "short_story":
        raise Problem("请选择长篇申签或首秀预审。")
    floor, preferred = STAGES[stage]
    prefix = written_prefix_chapters(project)
    end, words = 0, 0
    for end, chapter in enumerate(prefix, 1):
        words += count(chapter["body"])
        if end >= preferred and words >= floor:
            break
    if words < floor:
        raise Problem(f"本阶段预审需连续正文至少 {floor:,} 字，当前 {words:,} 字。")
    return dict(project, chapters=prefix[:end], is_completed=False, review_stage=stage)


def basis(project):
    from book_editor import manuscript_basis
    import plot_integrity as plot
    import assessment_scores
    return plot.sig(plot.packed([assessment_scores.VERSION, project["review_stage"], manuscript_basis(project),
                                 profiles.review_context(project), profiles.submission_blurb(project)]))


def current(project, stage):
    report = project.get(stage+"_review") or {}
    if report and eligibility(project)[stage] and report.get("stage_basis") == basis(snapshot(project,stage)):
        return _apply_signing_preflight(dict(report)) if stage == "signing" else report
    return {}


def signing_prompt(project):
    import opening_review
    p = snapshot(project, "signing")
    task, material, shape, limit = opening_review.prompt(p, sample_size=len(p["chapters"]))
    # Leave the chapter text at the end, as in the normal opening request.
    chapters=material.pop("开篇")
    material["申签专项"]=(f"2万字申签内评。读完所给{len(chapters)}章，说明第三章后留下读者的期待，"
        "哪次小兑现能支撑继续追读，哪段等待已超出当前吸引力。申签材料另核简介篇幅和前50字的卖点原句，"
        "可体现人物愿望、情感关系、生活处境、谜面或危机。缺项只列材料备忘，不计入正文评分。")
    material["开篇"]=chapters
    return task, material, shape | {"blurb_hook":{"present":True, "quote":"简介前50字的逐字原句","reason":"这句话提出了怎样的读者期待"}},limit


def validate_signing(project, value):
    import opening_review
    import submission_review
    p = snapshot(project,"signing")
    report = opening_review.validate(p,value,signing_prompt(project)[1],sample_size=len(p["chapters"]))
    hook = value.get("blurb_hook")
    hook = hook if isinstance(hook,dict) else {}
    blurb = profiles.blurb_hook(p)
    quote = str(hook.get("quote") or "").strip()
    present = hook.get("present") is True and bool(quote and quote in blurb["前50字"])
    preflight = submission_review.preflight(p)
    gaps=[]
    if not blurb["长度"]:
        status="missing"
        gaps.append("补一份50–500字投稿简介。先写开篇里的人物处境与愿望，再用实际出现的变化点明读者可期待什么。")
    elif not blurb["篇幅达标"]:
        status="needs_revision"
        gaps.append(f"当前简介{blurb['长度']}字，调整至项目的50–500字申签材料范围。")
    elif not present:
        status="needs_verification"
        gaps.append("核对简介前50字能否让目标读者看出作品卖点，或补一处逐字原句。")
    else:
        status="ready"
    title_issues=[row for row in preflight["issues"] if row.get("health_code")=="title_length"]
    if title_issues:
        gaps.extend(row["reason"] for row in title_issues)
        if status!="missing":
            status="needs_revision"
    report.update(stage_basis=basis(p), stage="signing", preflight=preflight,
                  material_status=status,material_gaps=gaps,
                  blurb_hook=blurb | {"verified":present, "quote":quote if present else ""})
    return _apply_signing_preflight(report)


def _apply_signing_preflight(report):
    preflight = report.get("preflight") or {}
    title_blocking = sum(row.get("severity") == "blocking" and row.get("health_code") == "title_length"
                         for row in preflight.get("issues") or [])
    if (preflight.get("blocking") or 0) > title_blocking:
        report["status"]="needs_revision"
    return report


def merge_signing_ratings(report, supplement, material):
    import opening_review

    return _apply_signing_preflight(opening_review.merge_ratings(report, supplement, material))


SCOPE_LABELS = {"opening3":"前 3 章", "opening10":"前 10 章", "signing":"2 万字申签",
                "debut":"8 万字首秀", "progress":"连载现稿通读", "final":"完本终审"}


def assessment_options(project):
    gates = eligibility(project)
    levels = {"opening3":gates["chapters"] >= 3, "opening10":gates["chapters"] >= 10,
              "progress":bool(gates["chapters"]), **gates}
    return [{"scope":scope, "label":label, "available":bool(levels[scope])}
            for scope,label in SCOPE_LABELS.items()]


def assessment_route(project, scope):
    if (project.get("work_type") == "short_story" or
            not any(r["scope"] == scope and r["available"] for r in assessment_options(project))):
        raise Problem("当前连续正文尚不满足所选评估范围。")
    if scope in ("opening3", "opening10"):
        return "opening_check", int(scope[7:])
    if scope in STAGES:
        return scope+"_review", 0
    return ("full_submission" if scope == "progress" else "final_assessment"), 0


def coverage_note(project, scope, report):
    if not report:
        return ""
    from workbench import planned_count
    planned = planned_count(project)
    if scope in ("submission","macro_submission") and report.get("score_kind") != "deep_read":
        sampled = report.get("sampled") or []
        return "正文抽检章号 " + ("、".join(map(str,sampled)) or "旧报告未记录") + "。其余正文未纳入此次抽检。"
    n = report.get("sample_chapters") or report.get("chapters")
    if not n:
        return "旧报告未记录已读范围。"
    return f"已读连续正文第 1–{n} 章。" + (f"第 {n+1}–{planned} 章未覆盖。" if planned > n else "") + (
        "连载终局尚未评估。" if not is_complete(project) else "")
