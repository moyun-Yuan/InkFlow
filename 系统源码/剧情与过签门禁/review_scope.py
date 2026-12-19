"""Manuscript scope shared by native and imported projects."""

TAIL_SUGGESTION = ("若读完某章仍少一个可补的行动、互动或回应，可在该章实际末尾提出可选补位，"
                   "kind 填 missing_ending_beat、quote 与 quote_ref 留空，写明阅读影响和具体新增动作。")


def optional_tail_issue(row, full_chapters):
    """An author-selectable place to add missing material, never a prose citation."""
    number = row.get("chapter")
    if (row.get("kind") != "missing_ending_beat" or type(number) is not int or number not in full_chapters
            or row.get("quote") not in ("", None) or row.get("quote_ref") not in ("", None)):
        return None
    reason, fix = row.get("reason"), row.get("fix")
    if not all(isinstance(value, str) and value.strip() for value in (reason, fix)):
        return None
    return {"chapter":number, "severity":"warning", "kind":"missing_ending_beat", "edit_anchor":"chapter_end",
            "quote":"", "quote_verified":False, "reason":reason.strip()[:800], "fix":fix.strip()[:400]}


def written_prefix_chapters(project):
    chapters = []
    for number, chapter in enumerate(project.get("chapters", ()), 1):
        if chapter.get("chapter_kind") == "extra":
            break
        if chapter.get("number") != number or not (chapter.get("body") or "").strip():
            break
        chapters.append(chapter)
    return chapters


def is_complete(project):
    if "is_completed" in project:
        return project["is_completed"] is True
    from workbench import manuscript_complete
    return manuscript_complete(project)


def editorial_scope(project):
    """Record which comparisons the supplied manuscript actually supports."""
    import editorial_profiles as profiles

    blurb = profiles.submission_blurb(project)
    layout = project.get("master_outline") or {}
    has_plan = any(str(layout.get(key) or "").strip() for key in ("throughline", "ending", "threads")) or any(
        any(str(volume.get(key) or "").strip() for key in ("arc", "outcome"))
        for volume in layout.get("volumes", []) if isinstance(volume, dict))
    complete = is_complete(project)
    return {"complete": complete, "blurb": blurb, "has_outline": has_plan,
            "position_basis": "书名、投稿简介与开篇的兑现" if blurb else "书名与开篇实际展示的卖点；简介对照不适用",
            "promise_basis": "原定承诺与正文行动、结果对照" if has_plan else "追踪正文首次提出的承诺；总纲对照不适用",
            "ending_basis": "核实主线选择、结果与人物去向" if complete else "连载现稿只核对截至本阶段的兑现；终局评价不适用"}


def material_disclosure(scope):
    gaps = []
    if not scope["blurb"]:
        gaps.append("未提供投稿简介，定位按书名和开篇核对，正文分不因缺简介而扣分。")
    if not scope["has_outline"]:
        gaps.append("未提供总纲，按正文中已建立的承诺及其兑现评分，正文分不因缺总纲而扣分。")
    return {"material_scope": "manuscript_context", "material_status": "missing" if gaps else "available", "material_gaps": gaps,
            "applicability": {key: scope[key] for key in ("complete", "has_outline", "position_basis", "promise_basis", "ending_basis")}}
