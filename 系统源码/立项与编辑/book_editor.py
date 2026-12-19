"""Plan author-directed changes and apply them to an isolated manuscript revision."""

import copy
from difflib import SequenceMatcher
import re
import uuid

import editorial_profiles as profiles
from story_state import canon_context
from workbench import (BIBLE, MASTER_FIELDS, VOLUME_FIELDS, VOLUME_DETAILS, Problem, boxed, check_master, clip, digest, ending_fingerprint, field,
                       is_published_chapter,
                       manuscript_complete, master_outline, memory_valid, now, plan_coverage, planned_count,
                       count, forbidden_matches, preserve_legacy_manuscript_scope, MAX_GENERATED_CHAPTER_WORDS)

# Existing pending revisions keep their narrow patch scope after upgrading.
STYLE_HEALTH_FLAGS={"starter_repetition","smirk_window_repeat","filler_density","nanny_parenthetical","hook_tail_overlap"}


def is_style_health_patch(revision):
    if revision.get("health_flag"):
        return revision["health_flag"] in STYLE_HEALTH_FLAGS
    summary=revision.get("summary","")
    prefix="投稿前基础体检定点修补："
    return summary.startswith(prefix) and summary[len(prefix):].startswith((
        "跨章段落起手句重复", "嘴角/冷笑微表情", "叙述填充词", "存在保姆级括号", "近章结尾断章钩子"))


SHAPE = {
    "intent": "answer / clarify / update",
    "reply": "直接回答本轮问题、询问待定选择，或简要说明刚更新的内容",
    "summary": "可确认的修改目标与影响范围",
    "title": "作者明确确认的新书名，未改填空",
    "chapter_count": "作者已确认的新总章数，用整数；未改填null",
    "layout": {"throughline": "", "threads": "", "ending": "", "volumes": []},
    "changes": [{"chapter": 1, "reason": "为什么必须改", "instruction": "本章具体怎么改",
                 "target_quotes": ["局部微调时填本章原句片段，整章大改填空数组"], "outline": ""}],
    "future": "尚未写作的部分如何承接，可空",
}


def answer_only(message):
    question = re.sub(r"[\s。？！?！]+$", "", message)
    return bool(re.fullmatch(r"(?:请问[，, ]*|告诉我[，, ]*)?(?:现在的|原来(?:的)?|目前的|现有的|方案里的)?"
                             r"(?:这个故事的|这本书的|这版的)?(?:结局|结尾|最终结局|最后的结局)"
                             r"(?:具体)?(?:是什么|是怎样的|是怎么样的|怎么样|怎么写的|怎么收尾的|怎么安排的|呢)",question))


def wants_plan(message):
    return bool(re.search(r"(?:给|出|生成|整理)(?:我|一份|一版|个|改稿|修订|最终|完整|可执行|具体|新)*方案"
                          r"|(?:^|[，。！、\s])(?:照上|照此|按这个来|按上面来|就这么改)"
                          r"|(?:我选|结局选|结婚选|选定|用)(?:甲|乙|丙|[A-Ca-c](?![A-Za-z]))"
                          r"|(?:新增|增加|加写|扩充)\s*(?:[0-9一二两三四五六七八九十百]+\s*)?(?:个)?章",
                          message))


def confirms_execution(message):
    return bool(re.fullmatch(r"(?:请\s*)?(?:确认执行|确认并执行|执行方案|执行这个方案|确认并保存方案)[。！!\s]*", message))


def mentioned_chapters(message):
    return list(dict.fromkeys(int(n) for n in re.findall(r"第\s*([0-9]{1,4})\s*章", message)))


PARAGRAPH_REQUEST = re.compile(r"(?:只|仅)(?:改|重写|调整|修改|动)[^。！？\n]{0,50}?(?:台词|对白|句|段)")
SINGLE_PARAGRAPH = re.compile(r"(?:一|1)\s*(?:个)?\s*(?:段|句)|单段|该段|这段")
AUTHOR_EDIT_QUOTE = re.compile(r'(?:原句(?:片段)?|原锚点|含有?)(?:是|包含|为)?[：:\s]*[“‘「"]([^”’」"\r\n]{4,480})[”’」"]')
EXPAND_EDIT_SCOPE = re.compile(r"(?:请)?(?:明确授权|授权|改为|允许|可以)\s*(?:按章修订|改整章|整章改|重写整章)[。！]?")


def _paragraph_constraints(message, previous):
    if EXPAND_EDIT_SCOPE.fullmatch(message):
        return {}
    inherited = previous.get("paragraph_constraints") or {}
    if not inherited and previous.get("paragraph_only"):
        legacy_scope = {"paragraph_constraints": {"chapters": previous.get("paragraph_chapters", [])}}
        inherited = _paragraph_constraints(previous.get("instruction", ""), legacy_scope)
    directives = PARAGRAPH_REQUEST.findall(message)
    if not directives:
        return inherited
    named = mentioned_chapters("。".join(directives))
    mentioned = mentioned_chapters(message)
    chapters = named or inherited.get("chapters") or (mentioned if len(mentioned) == 1 else [])
    quotes = list(dict.fromkeys(AUTHOR_EDIT_QUOTE.findall(message)))
    single = ((not named and inherited.get("single")) or
              any(SINGLE_PARAGRAPH.search(directive) for directive in directives))
    quote = quotes[0].strip() if single and len(quotes) == 1 else ""
    if single and not named and not quotes:
        quote = inherited.get("quote", "")
    ambiguous = single and (len(quotes) > 1 or (len(mentioned) > 1 and not chapters and not quote))
    return {"chapters": chapters, "single": bool(single), "quote": quote, "ambiguous": bool(ambiguous)}


def _paragraph_scope_matches(changes, constraints, written):
    chapters = constraints.get("chapters") or []
    if (constraints.get("ambiguous") or not changes or
            any(not row.get("local_patch") or row.get("outline") or (chapters and row["chapter"] not in chapters)
                for row in changes)):
        return False
    if not constraints.get("single"):
        return True
    spans = [span for row in changes for span in (row.get("local_patch") or {}).get("spans", [])]
    if len(spans) != 1:
        return False
    target = spans[0]
    if "\r" in target["text"] or "\n" in target["text"]:
        return False
    quote = constraints.get("quote")
    if not quote:
        return True
    locations = [(number, patch_anchor(row["body"], quote, exact=True))
                 for number, row in written.items() if not chapters or number in chapters]
    locations = [(number, bounds) for number, bounds in locations if bounds]
    return (len(locations) == 1 and locations[0][0] == changes[0]["chapter"] and
            target["start"] <= locations[0][1][0] < locations[0][1][1] <= target["end"])


def opening_sample(project, *, sample_size=None):
    from review_scope import written_prefix_chapters

    length=sample_size or min(3,planned_count(project))
    chapters = written_prefix_chapters(project)[:length]
    if len(chapters)!=length:
        return []
    return [{"章":c["number"],"章名":c["title"],"正文":c["body"]} for c in chapters]


def manuscript_basis(project):
    fields=("title","genre","seed","goal","chapter_size","chapter_count_override","master_outline",
            "bible","role_cards","prose_rules","writing_style")
    chapters=[{key:c.get(key) for key in ("uid","number","title","outline","body","prose_rules","cast_manual")}
              for c in project["chapters"]]
    source={key:project[key] for key in ("is_completed","channel","has_cp_romance","era_key") if key in project} | {key:project.get(key) for key in fields} | canon_context(project)
    if project.get("ending_policy"):
        source["ending_policy"]=project["ending_policy"]
    return digest(boxed([source,chapters]))


def opening_fingerprint(project, *, sample_size=None):
    import assessment_scores
    import editorial_profiles as profiles
    import plot_integrity as plot

    import retention
    sample = opening_sample(project, sample_size=sample_size)
    reading = dict(project, chapters=project["chapters"][:len(sample)], is_completed=False)
    source=[assessment_scores.VERSION, retention.VERSION, project["title"], sample,
            profiles.review_context(reading)]
    blurb=profiles.submission_blurb(project)
    if blurb:
        source.append(blurb)
    if locks := canon_context(project):
        source.append(locks)
    return plot.sig(plot.packed(source))


def stored_opening_review(project, sample_size):
    original=project.get("opening_review") or {}
    if sample_size==3:
        return project.get("opening_review_three") or (
            original if original.get("sample_chapters") in (None,3) else {})
    return original if original.get("sample_chapters")==sample_size else {}


def current_opening_review(project, *, sample_size=None):
    candidates=[stored_opening_review(project,sample_size)] if sample_size else [
        project.get("opening_review") or {},project.get("opening_review_three") or {}]
    for result in candidates:
        recorded=result.get("sample_chapters")
        if result.get("fingerprint") and (recorded is None or type(recorded) is int and 1<=recorded<=10):
            if result["fingerprint"]==opening_fingerprint(project,sample_size=recorded):
                return result
    return {}


def opening_failure(project, sample_size):
    size = sample_size or min(3,planned_count(project))
    return {"sample_chapters":size,"fingerprint":opening_fingerprint(project,sample_size=size),
            "status":"unavailable","issues":[],"report":f"前{size}章评估暂未生成，可单独重试。"}


def save_opening_review(project, report):
    scope = "opening" + str(report.get("sample_chapters") or 3)
    if report.get("status") == "unavailable":
        project.setdefault("review_attempts",{})[scope] = report
        return
    project.get("review_attempts",{}).pop(scope,None)
    from review_evidence import record_sources
    record_sources(project,"opening" + str(report.get("sample_chapters") or 3),report)
    original=project.get("opening_review") or {}
    if report.get("sample_chapters")==10:
        if original.get("fingerprint") and original.get("sample_chapters") in (None,3):
            project.setdefault("opening_review_three",original)
        project["opening_review"]=report
    elif original.get("sample_chapters")==10:
        if report.get("fingerprint"):
            project["opening_review_three"]=report
    elif report.get("fingerprint") or not original:
        project["opening_review"]=report


def review_chapter_bodies(chapters):
    return {str(c["number"]): [c["uid"], digest(c["body"])] for c in chapters if c["body"].strip()}


def patchable_review(project, current, stored, *, legacy_bodies=None):
    """Return report findings in their original order, with manuscript guards."""
    if current or not (stored or {}).get("report"):
        return current
    expected = stored.get("chapter_bodies") or legacy_bodies or {}
    actual = review_chapter_bodies(project["chapters"])
    def status(row):
        number = str(row.get("chapter"))
        if number not in expected:
            return "unverified"
        return "revised" if expected[number] != actual.get(number) else "current"

    def mark(row):
        return dict(row, patch_state=status(row))

    report = dict(stored, chapter_bodies=expected)
    lens = report.get("retention") or {}
    if lens:
        skim = lens.get("skim") or {}
        report["retention"] = dict(lens, drop_reasons=[mark(r) for r in lens.get("drop_reasons", [])],
                                   fixes=[mark(r) for r in lens.get("fixes", [])],
                                   skim=dict(skim, spots=[mark(r) for r in skim.get("spots", [])]))
    return dict(report, historical=True, issues=[mark(r) for r in report.get("issues", [])])


def preserve_review_bodies(project, repair_reports=None):
    """Stamp legacy reports only while their original material can be verified."""
    import full_book_review
    from review_scope import written_prefix_chapters

    repair_reports = repair_reports or {}
    def stamp(stored, view):
        if not stored.get("chapter_bodies") and view.get("chapter_bodies") and (
                stored.get("fingerprint") == view.get("fingerprint")):
            stored["chapter_bodies"] = view["chapter_bodies"]

    for n in (3, 10):
        report = current_opening_review(project, sample_size=n)
        if report and not report.get("chapter_bodies"):
            report["chapter_bodies"] = review_chapter_bodies(project["chapters"][:n])
        elif not report:
            stamp(stored_opening_review(project, n), repair_reports.get(f"opening{n}", {}))
    report = project.get("full_submission_review") or {}
    if report and not report.get("chapter_bodies"):
        if full_book_review.current_report(project):
            report["chapter_bodies"] = review_chapter_bodies(written_prefix_chapters(project))
        else:
            stamp(report, repair_reports.get("full_submission", {}))


def repair_report_views(project, versions=()):
    from full_book_review import current_report, receipt, starts, stored_report
    from review_scope import written_prefix_chapters

    rows = {f"opening{n}": (current_opening_review(project, sample_size=n), stored_opening_review(project, n), n)
            for n in (3, 10)}
    if project.get("work_type") != "short_story":
        rows["full_submission"] = (current_report(project), stored_report(project), None)
    missing = {scope for scope, (current, stored, _) in rows.items()
               if not current and stored.get("fingerprint") and not stored.get("chapter_bodies")}
    recovered = {}
    if missing:
        for snapshot in versions:
            for scope in tuple(missing):
                _, stored, n = rows[scope]
                old = (current_report(snapshot) if scope == "full_submission"
                       else current_opening_review(snapshot, sample_size=n))
                if (old and old.get("fingerprint") == stored.get("fingerprint")
                        and old.get("assessment_basis") == stored.get("assessment_basis")):
                    source = written_prefix_chapters(snapshot)
                    recovered[scope] = review_chapter_bodies(source if scope == "full_submission" else source[:n])
                    missing.remove(scope)
            if not missing:
                break
    # Even without a snapshot, a matching window proves its chapter texts if
    # the window set still belongs to the displayed report.
    if "full_submission" in missing:
        stored = rows["full_submission"][1]
        basis = project.get("review_window_basis") or []
        if len(basis) == 6 and basis[1] == stored["fingerprint"]:
            numbers = {n for start in starts(project) if (batch := receipt(project, start)) for n in batch["chapters"]}
            recovered["full_submission"] = review_chapter_bodies(
                c for c in project["chapters"] if c["number"] in numbers)
    return {scope: patchable_review(project, current, stored, legacy_bodies=recovered.get(scope))
            for scope, (current, stored, _) in rows.items()}


def revision_snapshots(library, project_id):
    from project_privacy import load_record

    folder = library.versions_path(project_id)
    for name in library.versions(project_id):
        try:
            previous = load_record((folder / name).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if previous.get("id") == project_id and isinstance(previous.get("chapters"), list):
            yield previous

def submission_fingerprint(project):
    import assessment_scores
    import editorial_profiles as profiles
    import retention

    return digest(boxed([manuscript_basis(project), assessment_scores.VERSION, retention.VERSION,
                         profiles.review_context(project), profiles.submission_blurb(project)]))


def current_submission_review(project):
    result=project.get("submission_review") or {}
    if isinstance(result, dict) and result.get("fingerprint"):
        if result["fingerprint"] == submission_fingerprint(project):
            from submission_review import recheck_saved_sample_boundaries

            return recheck_saved_sample_boundaries(project, result)
    return {}


def check_submission_draft(project, draft):
    audit = draft.get("audit") or {}
    if draft.get("audit_scope") == "submission" or audit.get("范围") == "番茄完本签约预审":
        current = current_submission_review(project)
        if not current or draft.get("audit_fingerprint") != current["fingerprint"]:
            raise Problem("编辑草稿引用的签约预审已过期，请引用当前报告或开启新对话。")


def audit_context(project, scope, number=None, *, limit=24, repair_reports=None):
    if not scope:
        return {}
    if scope == "book":
        import plot_integrity as plot

        stale=set(plot.stale_chapters(project))
        findings=[]
        for chapter in project["chapters"]:
            receipt=chapter.get("plot_audit") or {}
            if chapter["number"] in stale:
                continue
            for issue in receipt.get("issues",[]):
                findings.append(dict(issue,chapter=chapter["number"]))
        opening=current_opening_review(project)
        findings.extend(opening.get("issues",[]))
        ending=project.get("ending_audit") or {}
        if ending.get("fingerprint")==ending_fingerprint(project):
            if ending.get("status")=="needs_revision":
                findings.extend(dict(issue,category="resolution") for issue in ending.get("issues",[]))
        else:
            ending={}
        summary="\n".join(filter(None,(opening.get("report"),ending.get("report"))))
        audit={"report":summary or ("根据现有逐章验收意见评估整部作品。" if findings else ""),
               "issues":sorted(findings,key=lambda row:row.get("severity")!="blocking")}
    elif scope == "health":
        import submission_review

        audit=submission_review.preflight(project)
        if number:
            audit["issues"]=[row for row in audit["issues"] if row["chapter"]==number]
        audit["report"]="投稿前本地体检。先核对意见和当前原文，再拟定段落修补或全书调整方案。"
    elif scope in {"signing","debut"}:
        import commercial_review
        audit=commercial_review.current(project,scope)
    elif scope == "short_story":
        from short_story import fingerprint

        audit=project.get("short_story_review") or {}
        if audit.get("fingerprint")!=fingerprint(project):
            raise Problem("短故事审核已过期，请先按当前正文重新审核。")
    elif scope == "ending":
        audit = project.get("ending_audit") or {}
        if audit and audit.get("fingerprint") != ending_fingerprint(project):
            # If fingerprint drifted, accept any issue whose verbatim quote still exists in current prose.
            # Preserve report indices used by the UI. Expired items cannot be relocated.
            live_issues = []
            chapters_by_num = {c["number"]: c for c in project.get("chapters") or []}
            for issue in (audit.get("issues") or []):
                if not isinstance(issue, dict):
                    live_issues.append({"severity":"risk"})
                    continue
                ch_row = chapters_by_num.get(issue.get("chapter"))
                q = (issue.get("quote") or "").strip()
                verified = bool(ch_row and q and patch_anchor(ch_row.get("body", ""), q) is not None)
                live_issues.append(issue if verified else dict(issue, severity="risk", quote_verified=False))
            if any(i.get("severity") != "risk" for i in live_issues):
                audit = dict(audit, issues=live_issues)
            else:
                raise Problem("原终审硬伤引文已在正文中修改完成，当前终审报告已过期，请点击「重新复核完本」刷新终审状态。")
    elif scope in {"opening","opening3","opening10"}:
        reports = repair_reports if repair_reports is not None else repair_report_views(project)
        audit = (reports.get(scope) if scope != "opening" else
                 current_opening_review(project) or reports.get("opening10") or reports.get("opening3")) or {}
    elif scope == "macro_submission":
        from macro_book_review import current_report

        audit=current_report(project) or {}
    elif scope in {"submission","full_submission"}:
        if scope=="submission":
            audit=current_submission_review(project)
            if not audit and project.get("submission_review"):
                raise Problem("签约预审报告已过期。请按当前稿件重新预审后再定位修订。")
        else:
            from full_book_review import current_report
            reports = repair_reports if repair_reports is not None else repair_report_views(project)
            audit=reports.get(scope) or current_report(project)
    elif scope == "chapter":
        chapter = next((row for row in project["chapters"] if row["number"] == number), None)
        audit = (chapter or {}).get("plot_audit") or {}
        if not audit:
            artifact=project.get("chapter_artifact") or {}
            if artifact.get("chapter_number")==number:
                audit=artifact.get("receipt") or {}
        if not audit and chapter and chapter.get("review"):
            audit={"report":chapter["review"]}
    else:
        raise Problem("请选择完本报告或当前章节的审核意见。")
    from retention import edit_findings
    all_issues=list(audit.get("issues") or []) + edit_findings(audit.get("retention") or {})
    if audit.get("historical") and limit is not None:
        all_issues = [row for row in all_issues if row.get("patch_state") == "current"]
        if not all_issues:
            raise Problem("当前报告没有正文版本已确认的可引用意见。")
    report=audit.get("report") or audit.get("summary") or ""
    from review_evidence import identify
    all_issues = [row if row.get("issue_id") else identify(project, row) for row in all_issues if isinstance(row,dict)]
    issues=[{key:issue.get(key) for key in ("issue_id","issue_basis","chapter","severity","reason","quote","quote_verified","category","kind","fix","suggestion","edit_anchor","patch_state")}
            for issue in all_issues[:limit] if isinstance(issue,dict)]
    for issue in issues:
        if scope=="ending":
            issue["category"]="resolution"
        elif scope in {"submission","full_submission","macro_submission"} and not issue.get("category"):
            issue["category"]={"story":"progression","rules":"rules","body":"progression"}.get(issue.get("kind"))
        elif scope=="chapter":
            issue["chapter"]=number
    if not report and not issues:
        raise Problem("这个审核视图还没有可引用的报告。")
    label={"signing":"2万字申签预审","debut":"首秀读完率预审","book":"全书审核","health":"投稿前本地体检","short_story":"短故事整篇审核","opening":"开篇读者评估",
           "opening3":"前3章开篇评估","opening10":"前10章开篇评估","ending":"完本报告","submission":"番茄完本签约预审",
           "full_submission":"番茄逐章通读预审","macro_submission":"番茄全书骨架评估"}.get(scope,f"第 {number} 章")
    return {"范围":label,"audit_scope":scope,
            "报告":clip(report,3500),"问题及原文":issues}


def patch_anchor(body, quote, *, exact=False):
    """Use a unique literal quote (with whitespace/punctuation-normalized Layer-2 self-healing),
    extending to its paragraph when small enough."""
    if not isinstance(quote,str) or not 4<=count(quote)<=480:
        return None
    quote=quote.strip()
    start=body.find(quote)
    if start>=0 and start==body.rfind(quote):
        stop=start+len(quote)
    else:
        from serial_guards import locate_quote
        loc = locate_quote(body, quote)
        if not loc.get("found"):
            return None
        start, stop = loc["start"], loc["end"]
    if exact or "\n" in quote or "\r" in quote:
        return start,stop
    head=max(body.rfind("\n",0,start),body.rfind("\r",0,start))+1
    hit=re.search(r"[\r\n]",body[stop:])
    tail=stop+hit.start() if hit else len(body)
    return (head,tail) if count(body[head:tail])<=480 else (start,stop)


SCENE_BREAK = re.compile(
    r"^[^\S\r\n]*(?:[-*—－＊#]{3,}|[◇◆·•]{2,}|【(?:场景|转场)[^】\r\n]*】)[^\S\r\n]*(?=\r?$)"
    r"|(?:\r?\n[^\S\r\n]*){2,}\r?\n",
    re.MULTILINE,
)
PARAGRAPH = re.compile(r"[^\r\n]+")
PATCH_LABELS = {"scene":"场景","window":"连续段落","paragraph":"段落","quote":"引文"}
CONTINUOUS_PATCHES = {"scene","window"}
EXACT_AUDIT_KINDS = {"typo", "wording", "punctuation"}
EXPRESSION_AUDIT_KINDS = EXACT_AUDIT_KINDS | {"repeated_sentence", "duplicate_sentence", "redundancy", "repetition", "clarity"}
PLOT_AUDIT_KINDS = {"plot", "story", "character", "character_conflict", "character_presence", "timeline",
                    "setting", "continuity", "causality", "knowledge", "beats", "plot_conflict"}
_EXPRESSION_EDIT = re.compile(
    r"错别字|标点|措辞|用词|病句|局部表达|赘述|啰嗦|语句不通|重复(?:句[子式]?|说明|解释|表述|描写)"
    r"|(?:句子|起手句|台词|表述)[^。；，\n]{0,15}重复|去冗余|删减冗余|表达(?:冗余|重复|不顺)|删掉重复的?一句"
)
_PARAGRAPH_COUNT = r"(?:多|数|连续几|若干|十几|[两三四五六七八九十]+|[2-9]|[1-9][0-9])(?:个)?段(?:落)?"
_PLOT_EDIT = re.compile(
    r"(?:人物|角色|情节|剧情|设定|因果|时间|日期|时序|知情|在场|出场)[^。；，,\n]{0,18}"
    r"(?:矛盾|冲突|穿帮|硬伤|不一致|不成立|对不上|错位|不应|不该|遗漏)"
    r"|(?:不应|不该|不可能)[^。；\n]{0,14}(?:出场|登场|复活|现身|出现|在场)"
    r"|(?:删|去掉|取消|重写|改写|重构)[^。；，,\n]{0,32}(?:出场|登场|桥段|场戏|场景|情节)|整场(?:戏|对话)"
    rf"|(?<![第B\d]){_PARAGRAPH_COUNT}(?:都|的)?(?:删|改|重写|调整)"
    rf"|(?:删|改|重写|调整)[^。；，\n]{{0,8}}(?<![第B\d]){_PARAGRAPH_COUNT}"
)
_CHAPTER_EDIT = re.compile(
    r"跨(?:多个|数个|[两几三四五][个处]?)?场景|(?:重写|重构|轻修|统改|通改|重排)(?:本章|全章|整章)"
    r"|(?:本章|全章|整章)(?:[都需须要]+)?(?:重写|重构|轻修|统改|通改|重排)"
    r"|(?:多个|数个|[两几三四五]个)场景[^。；\n]{0,8}(?:都|均|一起|分别|删|改)"
)
_RANGE_SEPARATOR = r"[–—~～－\-至到]"
_B_REFERENCE = rf"(?<![A-Za-z0-9])B\s*(\d+)(?:\s*{_RANGE_SEPARATOR}\s*B?\s*(\d+))?(?![A-Za-z0-9])"
_NUMBERED_PARAGRAPH = rf"第\s*(\d+)\s*段?(?:\s*{_RANGE_SEPARATOR}\s*第?\s*(\d+)\s*)?段(?![一二三四五六七八九十\d])"
_PARAGRAPH_LIST = r"第\s*(\d+(?:\s*[/、,，及和]\s*\d+)+)\s*段"
_LARGE_AUDIT_EDIT = re.compile(r"整场(?:戏|对话)|整个(?:场景|桥段)|大段重构|(?<![第B\d])(?:十几|[二三四五六七八九]?十|[1-9][0-9])(?:个)?段(?:落)?")


def _scene_bounds(body, anchor):
    start, stop = anchor
    left, right = 0, len(body)
    for match in SCENE_BREAK.finditer(body):
        if match.end() <= start:
            left = match.end()
        elif match.start() >= stop:
            right = match.start()
            break
        else:
            return None
    while left < start and body[left] in "\r\n":
        left += 1
    while right > stop and body[right-1] in "\r\n":
        right -= 1
    return left, right


def scene_anchor(body, anchor):
    """Find a scene using breaks that leave other prose outside the editable range."""
    bounds=_scene_bounds(body,anchor)
    if bounds:
        left,right=bounds
        if SCENE_BREAK.sub("",body[:left]).strip() or SCENE_BREAK.sub("",body[right:]).strip():
            return bounds
    return None


def window_anchor(body, anchor):
    """Keep the target and up to two complete adjacent paragraphs on either side."""
    bounds=_scene_bounds(body,anchor)
    if bounds is None:
        return None
    start,stop=anchor
    paragraphs=[m for m in PARAGRAPH.finditer(body,*bounds) if m.group().strip()]
    touched=[i for i,row in enumerate(paragraphs) if row.end()>start and row.start()<stop]
    if not touched:
        return None
    return paragraphs[max(0,touched[0]-2)].start(), paragraphs[min(len(paragraphs)-1,touched[-1]+2)].end()


def _window_edges(body, start, stop):
    prior=next((m for m in reversed(list(PARAGRAPH.finditer(body,0,start))) if m.group().strip()),None)
    following=next((m for m in PARAGRAPH.finditer(body,stop) if m.group().strip()),None)
    return {"leading":body[prior.start():start] if prior else "",
            "trailing":body[stop:following.end()] if following else ""}


def _patch_span(body, identity, start, stop, scope):
    return ({"id":identity,"start":start,"end":stop,"text":body[start:stop],"scope":scope}
            | (_window_edges(body,start,stop) if scope=="window" else {}))


def missing_tail_window(body, issue):
    explicit = issue.get("kind") == "missing_ending_beat" and issue.get("edit_anchor") == "chapter_end" and bool(issue.get("fix"))
    if issue.get("quote") or (issue.get("quote_verified") is False and not explicit) or issue.get("severity") in {"risk","advisory"}:
        return None
    guidance = " ".join(str(issue.get(k) or "") for k in ("reason","fix"))
    if re.search(r"开篇|章首|章中|开头|前\s*(?:300|三百)\s*字", guidance):
        return None
    if not (explicit or re.search(r"章尾|章末|结尾|收尾|最后一段|临近完结", guidance)
            or issue.get("category") in {"resolution","hook","payoff"} and re.search(r"缺|未兑现|不够|不足",guidance)):
        return None
    paragraphs = [m for m in PARAGRAPH.finditer(body) if m.group().strip()]
    if paragraphs:
        stop = paragraphs[-1].end()
        start = paragraphs[max(0,len(paragraphs)-2)].start()
        if stop-start > 480:
            start = stop-480
            boundary = re.search(r"[。！？!?\r\n]", body[start:stop-120])
            if boundary:
                start += boundary.end()
        return start, stop


def audit_guidance(issue):
    return "\n".join(str(issue[k]) for k in ("reason", "fix", "suggestion", "instruction") if issue.get(k))


def expression_audit_finding(issue):
    guidance = audit_guidance(issue)
    kind, category = issue.get("kind"), issue.get("category")
    return (kind in EXACT_AUDIT_KINDS or not _PLOT_EDIT.search(guidance)
            and (bool(_EXPRESSION_EDIT.search(guidance)) or kind in EXPRESSION_AUDIT_KINDS
                 or category in EXPRESSION_AUDIT_KINDS and not _CHAPTER_EDIT.search(guidance)
                 and not re.search(r"B\s*\d|第\s*\d+.*?段", guidance, re.I)))


def _positioned_evidence(body):
    from plot_integrity import evidence_spans

    cursor = 0
    for ref, quote in evidence_spans(body).items():
        start = body.find(quote,cursor)
        if start >= 0:
            cursor = start + len(quote)
            yield ref, (start,cursor)


def _chapter_reference_regions(body, guidance, number):
    """Resolve original-text B indices and paragraph numbers, including ranges."""
    ref = rf"(?:{_B_REFERENCE}|{_NUMBERED_PARAGRAPH}|{_PARAGRAPH_LIST})"
    guidance = re.sub(rf"第\s*(\d+)\s*章\s*(?:的\s*)?{ref}(?:\s*[/、,，及和]\s*{ref})*",
                      lambda m: m.group(0) if int(m[1]) == number else " ", guidance, flags=re.I)
    refs = list(re.finditer(_B_REFERENCE, guidance, re.I))
    regions = []
    if refs:
        offsets = dict(_positioned_evidence(body))
        for m in refs:
            first,last = (f"B{i}" for i in sorted((int(m[1]), int(m[2] or m[1]))))
            if first in offsets and last in offsets:
                regions.append((offsets[first][0], offsets[last][1]))
    numbered = [(int(m[1]), int(m[2] or m[1])) for m in re.finditer(_NUMBERED_PARAGRAPH, guidance)]
    numbered.extend((int(n), int(n)) for m in re.finditer(_PARAGRAPH_LIST, guidance) for n in re.findall(r"\d+",m[1]))
    if numbered:
        paragraphs = [m for m in PARAGRAPH.finditer(body) if m.group().strip()]
        for first,last in map(sorted,numbered):
            if 1 <= first <= last <= len(paragraphs):
                regions.append((paragraphs[first-1].start(), paragraphs[last-1].end()))
    return regions


def _audit_scene_region(body, anchors):
    """Fit the required edits and their seams inside a single scene or continuous window."""
    if not anchors:
        return None
    combined = min(a[0] for a in anchors), max(a[1] for a in anchors)
    scene = scene_anchor(body, combined)
    region = scene or window_anchor(body, combined)
    if region is None:
        return None
    start, stop = region
    text = body[start:stop]
    if count(text) > 1800 or (not scene and (len(text.splitlines()) > 20 or
            len(text.splitlines()) > 5 and not (body[:start].strip() or body[stop:].strip()))):
        return None
    return region, "scene" if scene else "window"


def _write_regions(body, issue):
    direction = "\n".join(str(issue[k]) for k in ("fix", "suggestion", "instruction") if issue.get(k))
    clauses = re.split(r"[，,。；;\n]", direction or str(issue.get("reason", "")))
    regions = []
    for clause in clauses:
        if re.search(r"加|补|插入|删|改|替换|调整|重写|移至|移到|移动|前移|后移|扩写|精简", clause):
            regions.extend(_chapter_reference_regions(body, clause, issue.get("chapter")))
    return list(dict.fromkeys(regions))


def _audit_issue_region(body, issue, anchor):
    """Return the required original-text region and the smallest planned scope."""
    direction = "\n".join(str(issue[k]) for k in ("fix", "suggestion", "instruction") if issue.get(k))
    # A location in the proposed fix takes precedence over a diagnostic citation.
    targets = _write_regions(body, issue)
    if targets:
        anchor = min(t[0] for t in targets), max(t[1] for t in targets)
    if expression_audit_finding(issue):
        return anchor, "quote" if issue.get("kind") in EXACT_AUDIT_KINDS else "paragraph"
    guidance = direction or audit_guidance(issue)
    if _CHAPTER_EDIT.search(guidance):
        return anchor, "chapter"
    if not targets:
        targets = [anchor]
    pinpoint = bool(re.search(r"(?:前|后|处)\s*(?:补|加|插入|增添|添加|增加)(?:上|入)?一(?:句|段|处)", direction))
    if pinpoint and len(targets) == 1:
        return targets[0], "paragraph"
    for term in _extract_rename_terms([issue]):
        hits = [m.span() for m in PARAGRAPH.finditer(body) if term in m.group()]
        if len(hits) > 1:
            targets.extend(hits)
    start, stop = min(t[0] for t in targets), max(t[1] for t in targets)
    if (_LARGE_AUDIT_EDIT.search(guidance) and len(targets)==1 and not scene_anchor(body,anchor)
            and len(body[start:stop].splitlines())<=5<len(body.splitlines())):
        return (start, stop), "chapter"
    plot_issue = (any(issue.get(key) in PLOT_AUDIT_KINDS for key in ("kind", "category"))
                  or _PLOT_EDIT.search(guidance))
    return (start, stop), "scene" if plot_issue or re.search(r"[\r\n]", body[start:stop]) else "paragraph"


def audit_revision(project,audit,*,chapters=None,issue_indices=None,edit_scope="paragraph"):
    if edit_scope not in ("paragraph","scene"):
        raise Problem("请选择局部段落改稿或场景改稿。")
    written={c["number"]:c for c in project["chapters"] if c["body"].strip()}
    issues=audit["问题及原文"]
    for selection,valid in ((chapters,written),(issue_indices,range(len(issues)))):
        if selection is not None and (not isinstance(selection,(list,tuple,set)) or not selection
                or any(type(i) is not int or i not in valid for i in selection)):
            raise Problem("已选的修改章次或意见已失效，请按当前报告重新选择。")
    chosen_chapters=set(chapters) if chapters is not None else None
    chosen_issues=set(issue_indices) if issue_indices is not None else None
    findings={}
    skipped=0
    windows=0
    for index,issue in enumerate(issues):
        number=issue.get("chapter")
        if ((chosen_issues is not None and index not in chosen_issues)
                or (chosen_chapters is not None and (type(number) is not int or number not in chosen_chapters))):
            continue
        if (type(number) is not int or number not in written or not issue.get("reason")
                or issue.get("patch_state") not in (None, "current")
                or is_published_chapter(written[number])
                or issue.get("kind") in {"title","originality","safety"} or issue.get("severity") in {"risk","advisory"}):
            skipped+=1
            continue
        body=written[number]["body"]
        narrow=issue.get("kind") in EXACT_AUDIT_KINDS
        anchor=patch_anchor(body,issue.get("quote"),exact=narrow) if issue.get("quote_verified") is not False else None
        tail = missing_tail_window(body,issue) if anchor is None else None
        if anchor is None and not tail:
            skipped+=1
            continue
        if tail:
            region,scope=tail,"window"
        else:
            region,scope=_audit_issue_region(body,issue,anchor)
            if scope=="scene":
                scope="auto_scene"
            elif edit_scope=="scene" and scope=="paragraph" and not expression_audit_finding(issue):
                anchor=region
                region=scene_anchor(body,anchor)
                scope="window" if region is None else "scene"
                region=region or window_anchor(body,anchor)
                if region is None:
                    skipped+=1
                    continue
        rows=findings.setdefault(number,[])
        def coordinates(bounds):
            return [{"start":lo,"end":hi} for lo,hi in bounds]
        write_regions = _write_regions(body, issue) or [anchor or tail]
        background = _chapter_reference_regions(body, audit_guidance(issue), number)
        if anchor:
            background.append(anchor)
        issue = issue | {"edit_anchors":coordinates(write_regions),
                        "background_refs":coordinates((lo,hi) for lo,hi in dict.fromkeys(background)
                            if not any(lo < end and hi > start for start,end in write_regions))}
        if all(issue!=old for old,_,_ in rows):
            rows.append((issue,region,scope))
    changes=[]
    for number,rows in sorted(findings.items()):
        body=written[number]["body"]
        automatic=[anchor for _,anchor,scope in rows if scope=="auto_scene"]
        scene=_audit_scene_region(body,automatic)
        row={"chapter":number,"requested_scope":edit_scope,"instruction":"按原文定位逐项处理审核意见。"}
        if any(scope=="chapter" for _,_,scope in rows) or automatic and scene is None:
            changes.append(row | {"edit_scope":"chapter","lock_local_patch":False,
                                  "audit_findings":[issue for issue,_,_ in rows]})
            continue
        if scene:
            rows=[(issue,*scene) if scope=="auto_scene" else (issue,anchor,scope)
                  for issue,anchor,scope in rows]
        spans=[]
        for start,stop,scope in sorted({(*anchor,scope) for _,anchor,scope in rows}):
            if spans and (start<spans[-1][1]
                    or scope==spans[-1][2]=="window" and not body[spans[-1][1]:start].strip()):
                old_start,old_stop,old_scope=spans[-1]
                merged_scope=max((scope,old_scope),key=("quote","paragraph","window","scene").index)
                spans[-1]=(old_start,max(stop,old_stop),merged_scope)
            else:
                spans.append((start,stop,scope))
        spans=spans[:8]
        anchors=[_patch_span(body,f"{scope[0].upper()}{i}",start,stop,scope)
                 for i,(start,stop,scope) in enumerate(spans,1)
                 if scope in CONTINUOUS_PATCHES or count(body[start:stop])<=800]
        windows+=sum(a["scope"]=="window" for a in anchors)
        included=[]
        for issue,(start,stop),_ in rows:
            target=next((a["id"] for a in anchors if a["start"]<=start<stop<=a["end"]),None)
            if target:
                included.append(issue|{"patch_id":target})
            else:
                skipped+=1
        if included:
            scope=("scene" if any(a["scope"] in CONTINUOUS_PATCHES for a in anchors) else
                   "paragraph" if any(a["scope"]=="paragraph" for a in anchors) else "quote")
            changes.append(row | {"edit_scope":scope,"lock_local_patch":True,"audit_findings":included,
                                  "local_patch":{"basis":digest(body),"spans":anchors,"scope":scope}})
    if not changes:
        raise Problem("所选审核意见缺少可在未锁定正文中唯一定位的修改位置。请核对章次、原文和定稿状态。")
    return {"plan":{"can_apply":True,"audit_scope":audit.get("audit_scope"),"summary":audit["范围"]+"自动修订","layout":master_outline(project),
                    "future":project.get("revision_direction",""),"changes":changes,
                    "rewrite_all":False,"keep_outline":True,"edit_scope":edit_scope,"assessment_patch":True,
                    "lock_local_patch":all(row["lock_local_patch"] for row in changes),
                    "scene_windows":windows,"unlocated_findings":skipped}}


def patch_edit_scope(edit):
    if edit.get("edit_scope"):
        return edit["edit_scope"]
    scopes = {row.get("scope") for row in (edit.get("local_patch") or {}).get("spans", ())}
    if scopes & CONTINUOUS_PATCHES:
        return "scene"
    return "quote" if scopes == {"quote"} else "paragraph"


def escalate_audit_patch(chapter, edit, rejected):
    """Start a wider edit from the original body, retaining the original findings."""
    patch = edit["local_patch"]
    before = patch_edit_scope(edit)
    body = chapter["body"]
    if before not in {"quote", "paragraph", "scene"} or patch.get("basis") != digest(body):
        return None
    blockers = [i for i in rejected["receipt"]["issues"] if i.get("severity") == "blocking"]
    findings = edit["audit_findings"]
    widened = edit | {"patch_review_feedback": blockers}
    scene = None
    if before != "scene":
        ids = {i.get("patch_id") for i in findings if not expression_audit_finding(i)}
        required = [s for s in patch["spans"] if s["id"] in ids]
        anchors = [(s["start"], s["end"]) for s in required or patch["spans"]]
        candidate = rejected["body"]
        for issue in blockers:
            feedback = issue["reason"].rsplit("。复核：", 1)[-1]
            targets = _chapter_reference_regions(candidate, feedback, chapter["number"])
            quotes = [issue.get("quote"), *(candidate[start:stop] for start,stop in targets)]
            anchors.extend(region for quote in quotes if (region := patch_anchor(body, quote)))
        scene = _audit_scene_region(body, anchors)
    if scene:
        (start, stop), scope = scene
        absorbed = {s["id"] for s in patch["spans"] if start <= s["start"] < s["end"] <= stop}
        spans = [s for s in patch["spans"] if s["id"] not in absorbed]
        # Avoid repeating an identical window when older revisions used paragraph metadata.
        if (absorbed and not any(s["start"] == start and s["end"] == stop for s in patch["spans"])
                and not any(s["start"] < stop and start < s["end"] for s in spans)):
            reserved = {s["id"] for s in spans}
            ids = (f"{scope[0].upper()}{i}" for i in range(1,len(spans)+2))
            anchor_id = next(i for i in ids if i not in reserved)
            anchor = _patch_span(body,anchor_id,start,stop,scope)
            widened.update(edit_scope="scene", lock_local_patch=True,
                           local_patch=patch | {"scope":"scene", "spans":sorted([*spans, anchor], key=lambda s:s["start"])},
                           audit_findings=[i | {"patch_id":anchor_id} if i.get("patch_id") in absorbed else i for i in findings])
            return widened
    widened.pop("local_patch")
    widened.update(edit_scope="chapter", lock_local_patch=False,
                   audit_findings=[{k:v for k,v in i.items() if k != "patch_id"} for i in findings])
    return widened


_RENAME_STOP_TERMS = {
    "主角", "女主", "男主", "反派", "正文", "本章", "原文", "句子", "段落", "内容",
    "称谓", "名字", "名称", "说法", "措辞", "前文", "后文", "全章", "人物", "角色",
    "问题", "错误", "矛盾", "设定", "时间", "地点", "事件", "逻辑", "情节", "对白",
}
_RENAME_PATTERNS = (
    re.compile(r"[「“\"『]([\u4e00-\u9fff]{2,10})[」”\"』]\s*(?:统一|全部|全章|均)?(?:改|替换|修正|换|应为|改为|改成|变为|变成)"),
    re.compile(r"(?:将|把)[^。；\n]{0,20}?[「“\"『]([\u4e00-\u9fff]{2,10})[」”\"』]"),
    re.compile(r"(?:错叫|误叫|误称|错称|叫成|写成|变为|变成|自称|出现|冒出|称为|喊成|的是)\s*[「“\"『]([\u4e00-\u9fff]{2,8})[」”\"』]"),
)
_NAME_SUFFIX_RE = re.compile(r"([\u4e00-\u9fff]{1,2}(?:氏|老夫人|夫人|世子|王爷|侯爷|郡主|公主|太后|皇后|继母|亲娘|哀家|先世子))")


def _extract_rename_terms(issues):
    """Extract repeated old character/title terms mentioned in audit issues for chapter-wide span expansion (ISS-053)."""
    terms = []

    def push(t):
        t = str(t or "").strip()
        if 2 <= len(t) <= 6 and t not in _RENAME_STOP_TERMS and t not in terms:
            terms.append(t)

    for issue in (issues or []):
        if not isinstance(issue, dict) or issue.get("severity") in {"risk","advisory"}:
            continue
        blob = audit_guidance(issue)
        for pat in _RENAME_PATTERNS:
            for m in pat.finditer(blob):
                raw = m.group(1).strip()
                push(raw)
                # Extract core surname/role handles from phrases like "我那位好继母刘氏" -> "继母", "刘氏", "继母刘氏"
                for sm in _NAME_SUFFIX_RE.finditer(raw):
                    push(sm.group(1))
                    if len(sm.group(1)) >= 3 and sm.group(1).endswith("氏"):
                        push(sm.group(1)[-2:])
    return terms


def build_chapter_local_patch(body, issues, edit_scope="paragraph", *, allow_tail=True):
    """Build verified local_patch dict + linked audit_findings for a single chapter body, or (None, None)."""
    rows = []
    for issue in (issues or []):
        if not isinstance(issue, dict):
            continue
        narrow = issue.get("kind") in {"typo", "wording", "punctuation"}
        anchor = patch_anchor(body, issue.get("quote"), exact=narrow) if issue.get("quote_verified") is not False else None
        tail = missing_tail_window(body,issue) if allow_tail and anchor is None else None
        if anchor is None and not tail:
            continue
        if tail:
            region,scope=tail,"window"
        elif narrow:
            region, scope = anchor, "quote"
        elif edit_scope == "scene":
            region = scene_anchor(body, anchor)
            scope = "scene" if region else "window"
            region = region or window_anchor(body, anchor)
            if region is None:
                continue
        else:
            region, scope = anchor, "paragraph"
        if all(issue != old for old, _, _ in rows):
            rows.append((issue, region, scope))
    if not rows:
        return None, None

    # ISS-053: If issues involve character rename / title unification (e.g. "继母刘氏" -> "二婶周氏"),
    # automatically include EVERY paragraph in this chapter containing the old term so local_patch never
    # locks onto 1 paragraph and causes self-contradiction against the rest of the chapter.
    extra_spans = []
    para_ranges = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"[^\n]+", body)]
    located = [issue for issue, _, _ in rows]
    rename_terms = _extract_rename_terms(located)
    if rename_terms:
        for term in rename_terms:
            hits = [(s, e) for s, e, txt in para_ranges if term in txt]
            if len(hits) >= 2:
                for s, e in hits:
                    extra_spans.append((s, e, "paragraph"))
    # Also expand explicit same-chapter B<idx> references mentioned in issue reason/fix (e.g. "B12、B14、B16")
    import plot_integrity as plot
    b_spans = plot.evidence_spans(body)
    for issue in located:
        ch_num = issue.get("chapter")
        blob = " ".join(str(issue.get(k) or "") for k in ("reason", "fix", "instruction"))
        # Strip references explicitly belonging to OTHER chapters like "第4章B41" or "第5章B15/B43"
        cleaned_blob = re.sub(
            r"第\s*(\d+)\s*章\s*(?:B\d+(?:[/、,，—\-]\s*B?\d+)*)",
            lambda m: m.group(0) if (ch_num and int(m.group(1)) == ch_num) else " ",
            blob,
        )
        for bm in re.finditer(r"\b(B\d+)\b", cleaned_blob):
            snippet = b_spans.get(bm.group(1))
            if snippet:
                anc = patch_anchor(body, snippet, exact=False)
                if anc:
                    extra_spans.append((anc[0], anc[1], "paragraph"))
        # Also pull in any >=4-char verbatim quoted prose fragments from reason/fix that exist in this chapter
        for qm in re.finditer(r"[「“\"『]([^」”\"』\n]{4,32})[」”\"』]", cleaned_blob):
            frag = qm.group(1).strip()
            if frag and frag in body:
                anc = patch_anchor(body, frag, exact=False)
                if anc:
                    extra_spans.append((anc[0], anc[1], "paragraph"))

    raw_spans = sorted({*((*anchor, scope) for _, anchor, scope in rows), *extra_spans})
    spans = []
    for start, stop, scope in raw_spans:
        if spans and (start < spans[-1][1]
                or scope == spans[-1][2] == "window" and not body[spans[-1][1]:start].strip()):
            old_start, old_stop, old_scope = spans[-1]
            merged_scope = "scene" if "scene" in (scope, old_scope) else ("paragraph" if "paragraph" in (scope, old_scope) else scope)
            spans[-1] = (old_start, max(stop, old_stop), merged_scope)
        else:
            spans.append((start, stop, scope))
    # If chapter-wide rename hits >12 distinct paragraphs, fall back cleanly to whole-chapter light revision.
    if extra_spans and len(spans) > 12:
        return None, None
    span_cap = 16 if extra_spans else 8
    spans = spans[:span_cap]
    anchors = [{"id": f"{scope[0].upper()}{i}", "start": start, "end": stop,
                "text": body[start:stop], "scope": scope}
               | (_window_edges(body, start, stop) if scope == "window" else {})
               for i, (start, stop, scope) in enumerate(spans, 1)
               if scope in CONTINUOUS_PATCHES or count(body[start:stop]) <= 800]
    included = []
    for issue, (start, stop), _ in rows:
        target = next((a["id"] for a in anchors if a["start"] <= start < stop <= a["end"]), None)
        if target:
            included.append(issue | {"patch_id": target})
    if not included or not anchors:
        return None, None
    return included, {"basis": digest(body), "spans": anchors, "scope": edit_scope}


_AUDIT_LENGTH_BAND = re.compile(
    r"(?:1[,，]?800\s*(?:字\s*)?(?:[–—~～－\-]|至|到)\s*3[,，]?600"
    r"|1[,，]?850\s*(?:字\s*)?(?:[–—~～－\-]|至|到)\s*2[,，]?(?:550|700))\s*(?:字)?"
)


def writing_findings(findings):
    """Translate acceptance feedback into the author-facing writing target. Keep cited prose literal."""
    result = []
    for issue in findings:
        row = dict(issue)
        for key in ("reason", "fix"):
            value = row.get(key)
            if not isinstance(value, str):
                continue
            if row.get("kind") == "word_count" and _AUDIT_LENGTH_BAND.search(value):
                row[key] = f"本章篇幅需要调整。按 {profiles.SERIAL_CHAPTER_TARGET} 字目标修订并保留已成立的剧情。"
            elif re.search(r"字数|篇幅|单章验收|正文长度|目标区间", value):
                row[key] = _AUDIT_LENGTH_BAND.sub(f"约 {profiles.SERIAL_CHAPTER_TARGET} 字", value)
        result.append(row)
    return result


def local_patch_prompt(project, chapter, edit, *, feedback=None):
    patch=edit["local_patch"]
    if patch["basis"]!=digest(chapter["body"]):
        raise Problem("局部改稿依据已过期，请按当前作品重新生成修订版。")
    body=chapter["body"]
    has_window=any(span.get("scope")=="window" for span in patch["spans"])
    continuous=any(span.get("scope") in CONTINUOUS_PATCHES for span in patch["spans"])
    flank=450 if continuous else 250
    anchors=[{"id":span["id"],"原文":span["text"],
              "范围":PATCH_LABELS[span.get("scope","paragraph")],
              "前文":span.get("leading",body[max(0,span["start"]-flank):span["start"]]),
              "后文":span.get("trailing",body[span["end"]:span["end"]+flank])} for span in patch["spans"]]
    task=("【局部改稿】按选定范围连贯改写整场戏或整组连续段落。仅可使用已给的 id，replacement 是该范围替换后的完整正文。"
          "前文和后文仅用于衔接，保留进场时正在发生的动作、人物所知和谁在场，"
          "出场时将人物位置、行动结果、情绪和未完成动作接回后文。沿用已有因果与剧情事实，"
          "除非意见明确要求改变相应事实。用完整动作、对白和反应推进场景。"
          "标为连续段落的范围要整体承接动作和对话，保留没有问题的段落内容。"
          "不得把前文或后文的锚点重复写入替换稿。禁止自行添加转场标记。"
          "涉及连续数个场景时按原顺序各自填写。确认意见不适用时返回空 patches。"
          "省掉重复解释，避免把正文改写成梗概。按本章目标控制篇幅。"
          if has_window else
          "【局部改稿】按选定范围连贯改写整个场景。仅可使用已给的 id，replacement 是该场景替换后的全部正文。"
          "前文和后文仅用于衔接，保留进场时正在发生的动作、人物所知和谁在场，"
          "出场时将人物位置、行动结果、情绪和未完成动作接回后文。沿用已有因果与剧情事实，"
          "除非意见明确要求改变相应事实。用完整动作、对白和反应推进场景。"
          "仅使用系统提供的边界，标为段落的范围只改该段。禁止自行添加转场标记。"
          "涉及连续数个场景时按原顺序各自填写。确认意见不适用时返回空 patches。"
          "省掉重复解释，避免把正文改写成梗概。按本章目标控制篇幅。"
          if continuous else
          "【局部改稿】只输出为解决具体审读意见所需的段落替换。仅可使用已给的 id，"
          "replacement 是该段替换后的文字，保留段落内无关内容、人物动机、故事事实和叙述节奏。"
          "删除确有问题的整段填空字符串。确认意见不适用时返回空 patches。"
          "不要返回整章，不要添加标题、解释或未授权的场景。"
          "按本章目标控制篇幅。")
    from editorial_profiles import is_female_cp_romance
    feedback = feedback or edit.get("patch_review_feedback")
    if isinstance(feedback, str) and feedback:
        feedback = [{"reason": clip(feedback,2400)}]
    return task,{"章号":chapter["number"],"章节标题":chapter["title"],
                 "改稿范围":PATCH_LABELS["window"] if has_window else "场景" if continuous else "段落",
                 "选中段落":anchors,"审核意见":writing_findings(edit["audit_findings"]),
                 "正文实测字数":count(body),"本章目标字数":profiles.SERIAL_CHAPTER_TARGET,
                 "作者全书正文限制":project.get("prose_rules") or {},
                 "作者本章正文限制":chapter.get("prose_rules") or {},
                 **({"复核反馈":writing_findings(feedback)} if feedback else {}),
                 **({"亲密戏尺度":"鼓励氛围、脸红、肢体贴近与点到即止吻戏留白，脖子以下零露骨描写。"} if is_female_cp_romance(project) else {})}, \
           {"patches":[{"id":anchors[0]["id"],"replacement":"所选范围替换后的正文"}]}, 6500 if continuous else 4800


def apply_local_patch(project, chapter, edit, result, *, maximum_words=None):
    patch=edit["local_patch"]
    body=chapter["body"]
    if patch["basis"]!=digest(body):
        raise Problem("局部改稿依据已过期，请按当前作品重新生成修订版。")
    scope="场景或连续段落" if patch.get("scope")=="scene" else "段落"
    targets={span["id"]:span for span in patch["spans"]}
    rows=result.get("patches") if isinstance(result,dict) else None
    if not isinstance(rows,list) or len(rows)>len(targets) or "body" in result:
        raise Problem(f"局部改稿格式不完整，须返回 patches 数组并使用指定{scope}编号。")
    replacements={}
    for row in rows:
        identity=row.get("id") if isinstance(row,dict) else None
        if not isinstance(identity,str) or identity not in targets or identity in replacements:
            raise Problem(f"局部改稿格式不完整，发现未授权或重复的{scope}编号。")
        after=row.get("replacement")
        span=targets[identity]
        continuous=span.get("scope") in CONTINUOUS_PATCHES
        if (not isinstance(after,str) or "\x00" in after
                or (continuous and (not after.strip() or len(after)>max(10_000,len(span["text"])+2000)
                    or SCENE_BREAK.search(after)))
                or (not continuous and (len(after)>4000 or count(after)>min(1600,count(span["text"])+600)
                    or len(after.splitlines())>max(12,len(span["text"].splitlines())*3)))):
            raise Problem(f"局部改稿格式不完整，{scope}替换文本无效。")
        if span.get("scope")=="window":
            for edge,at_edge in (("leading",str.startswith),("trailing",str.endswith)):
                unchanged=span[edge].strip()
                if (unchanged and at_edge(after.strip(),unchanged)
                        and not at_edge(span["text"].strip(),unchanged)):
                    raise Problem("局部改稿重复写入了窗口外的衔接锚点。")
        replacements[identity]=after
    diffs=[]
    output=body
    for span in reversed(patch["spans"]):
        before=span["text"]
        start,stop=span["start"],span["end"]
        if body[start:stop]!=before:
            raise Problem("局部改稿依据已过期，请按当前作品重新生成修订版。")
        if span.get("scope")=="window" and any(
                span.get(edge)!=expected for edge,expected in _window_edges(body,start,stop).items()):
            raise Problem("连续段落的衔接锚点已经变化，请按当前作品重新生成修订版。")
        after=replacements.get(span["id"],before)
        if before!=after:
            output=output[:start]+after+output[stop:]
            diffs.append({"id":span["id"],"before":before,"after":after,"start":start,
                          "scope":span.get("scope","paragraph")}
                         | {k:span[k] for k in ("leading","trailing") if k in span})
    words=count(output)
    limit = max(MAX_GENERATED_CHAPTER_WORDS,count(body)) if maximum_words is None else maximum_words
    if words<=0 or words>limit:
        raise Problem("局部改稿会使正文超出允许字数或变成空章，请缩小替换文本。")
    if forbidden_matches(project,chapter,output):
        raise Problem("局部改稿后正文仍含作者禁用词，未应用替换。")
    return {"body":output,"summary":chapter.get("summary",""),"continuity":chapter.get("continuity",""),
            "local_patch_diff":list(reversed(diffs))}


def scene_receipt_context(candidate):
    """Summarize the portion that an independent revision reviewer should compare."""
    body=candidate["body"]
    positions=[(start,stop,ref) for ref,(start,stop) in _positioned_evidence(body)]
    scenes=[]
    offset=0
    for diff in candidate.get("local_patch_diff",[]):
        before,after=diff["before"],diff["after"]
        start=diff.get("start",0)+offset
        stop=start+len(after)
        offset+=len(after)-len(before)
        scope=diff.get("scope")
        if scope not in CONTINUOUS_PATCHES:
            continue
        scene={"id":diff["id"],"原稿入口":before[:220],"原稿出口":before[-220:],
               "改后入口":after[:220],"改后出口":after[-220:]}
        if scope=="window":
            prefix,suffix=diff["leading"],diff["trailing"]
            entry=[ref for lo,hi,ref in positions if start-len(prefix)<=lo and hi<=start][-2:]
            entry.extend([ref for lo,hi,ref in positions if start<=lo<min(stop,start+260) and hi<=stop][:4])
            exit=[ref for lo,hi,ref in positions if max(start,stop-260)<=lo and hi<=stop][-4:]
            exit.extend([ref for lo,hi,ref in positions if stop<=lo and hi<=stop+len(suffix)][:2])
            scene.update({"前侧锚点":prefix,"后侧锚点":suffix,
                          "边界原文编号":{"接入":entry,"接出":exit}})
        scenes.append(scene)
    return scenes


def _fact_key(row):
    return _export_key("facts", row)[:4]


def _event_key(row):
    return _export_key("events", row)[:2]


def _export_key(section, row):
    from plot_integrity import export_key
    return export_key(section, row)


# Keep exact offsets on both manuscripts while ignoring layout in sentence alignment.
_SENTENCE = re.compile(r"[^\s。！？!?；;][^。！？!?；;\r\n]*[。！？!?；;]*[”」’\"]*|[^\s]")


def actual_body_diff(before, after):
    def sentences(body):
        return [(m.start(), m.end(), re.sub(r"\s+", "", m[0])) for m in _SENTENCE.finditer(body)]

    def span(body, units, start, end):
        left = units[start][0] if start < len(units) else len(body)
        right = units[end-1][1] if end > start else left
        return {"start":left, "end":right, "text":body[left:right]}

    edits = []
    formatting = before != after and re.sub(r"\s+", "", before) == re.sub(r"\s+", "", after)
    if before != after and not formatting:
        old, new = sentences(before), sentences(after)
        matcher = SequenceMatcher(None, [s[2] for s in old], [s[2] for s in new], autojunk=False)
        for tag, lo, hi, start, end in matcher.get_opcodes():
            if tag != "equal":
                edits.append({"before":span(before, old, lo, hi), "after":span(after, new, start, end)})
    return {"before_hash":digest(before), "after_hash":digest(after), "formatting_only":formatting, "edits":edits}


def reconcile_patch_exports(chapter, result):
    """Commit evidence from edited sentences and carry forward still-supported exports."""
    import plot_integrity as plot

    old = plot.body_receipt(chapter)
    new = result.get("plot_audit") or {}
    if not old or not new.get("passed"):
        return result
    before, after = chapter["body"], result["body"]
    audit = dict(new)
    same_text = plot.normalized(before) == plot.normalized(after)
    witness_cache = {}

    def unchanged_witness(row):
        quote = row.get("quote", "")
        if quote not in witness_cache:
            witness_cache[quote] = (plot.has_quote(before, quote) if same_text else bool(
                plot.witness_contexts(before, quote) & plot.witness_contexts(after, quote)))
        return witness_cache[quote]

    for section in ("facts", "events", "threads"):
        previous = {_export_key(section, row): row for row in old.get(section, [])}
        retained = {key: row for key, row in previous.items() if unchanged_witness(row)}
        old_facts = {_fact_key(row): row for row in previous.values()} if section == "facts" else {}
        for row in new.get(section, []):
            prior = old_facts.get(_fact_key(row))
            if (prior and prior.get("entity_id") == row.get("entity_id")
                    and plot.normalized(prior["value"]) == plot.normalized(row["value"])):
                row = dict(row, value=prior["value"], id=prior.get("id") or row.get("id"))
            key = _export_key(section, row)
            if key in retained or (key not in previous and unchanged_witness(row)):
                continue
            if section == "facts":
                # A genuinely changed statement can supersede an earlier statement
                # about the same fact even when that earlier statement survives.
                retained = {k: v for k, v in retained.items() if _fact_key(v) != _fact_key(row)}
            elif section == "threads":
                retained = {k: v for k, v in retained.items() if v["id"] != row["id"]}
            retained[key] = row
        audit[section] = [dict(row, body_hash=new["body_hash"]) if section == "facts" else row
                          for row in retained.values()]
    return result | {"plot_audit": audit, "continuity": plot.memory_text(audit)}


_TRANSITION = re.compile(
    r"(?:^|(?<=[。！？\n]))\s*(?:天(?:刚|已|色渐)?(?:破晓|亮了|暗了|放晴)|"
    r"(?:已是|到了|转眼到了)?(?:次日|翌日|第二天|当天|当日)?(?:清晨|傍晚|黄昏|夜里|午后|拂晓)|"
    r"(?:夜幕|暮色)降临|(?:雨|雪|风)(?:停了|渐歇)|(?:片刻|一炷香|半个时辰)后)[。！]\s*")


def reconcile_transition_edit(chapter, result):
    """Recover an omitted witness only if removing a scene break proves the entire old text."""
    import plot_integrity as plot

    old = chapter.get("plot_audit") or {}
    new = result.get("plot_audit") or {}
    after = result["body"]
    if (not old.get("passed") or not new.get("passed") or old.get("body_hash") == plot.body_hash(after)
            or chapter["body"] != after or new.get("unproven_extractions")):
        return result
    # No guessing about negations, dream sequences or subsequent changes of state.
    # Preserve new states even when their source sentence already existed.
    for match in _TRANSITION.finditer(after):
        before = after[:match.start()] + after[match.end():]
        if plot.body_hash(before) != old.get("body_hash"):
            continue
        audit = dict(new)
        for section, width in (("facts", 4), ("events", 2), ("threads", 1)):
            rows = list(new.get(section, []))
            present = {_export_key(section, row)[:width] for row in rows}
            for row in old.get(section, []):
                if _export_key(section, row)[:width] in present:
                    continue
                quote = row.get("quote")
                if plot.witness_contexts(before, quote) & plot.witness_contexts(after, quote):
                    rows.append(dict(row, body_hash=new["body_hash"]) if section == "facts" else row)
            audit[section] = rows
        return result | {"plot_audit":audit, "continuity":plot.memory_text(audit)}
    return result


def same_plot_evidence(old, new, before, after):
    import plot_integrity as plot

    if not new.get("scene_impact_verified"):
        return False
    if old.get("unproven_extractions") or new.get("unproven_extractions"):
        return False
    for section in ("facts", "events", "threads"):
        prior, latest = old.get(section, []), new.get(section, [])
        if {_export_key(section, row) for row in prior} != {_export_key(section, row) for row in latest}:
            return False
        if any(not plot.has_quote(body, r.get("quote")) for rows, body in ((prior, before), (latest, after)) for r in rows):
            return False
    return True


def reusable_patch_evidence(project, chapter, result):
    """Reuse receipts when the byte change has no verified story impact."""
    if not (result.get("plot_audit") or {}).get("passed"):
        return None
    old=chapter.get("plot_audit") or {}
    new=result["plot_audit"]
    before,after=chapter["body"],result["body"]
    delta = result.get("actual_diff") or actual_body_diff(before, after)
    formatting_only = before == after or delta["formatting_only"]
    if not formatting_only and not same_plot_evidence(old,new,before,after):
        return None
    import plot_integrity as plot

    number=chapter["number"]
    stale=plot.stale_chapters(project)
    if number in stale:
        return None
    if not isinstance(old.get("facts"), list):
        return None
    audit=copy.deepcopy(old if formatting_only else new)
    for section in ("facts","events","threads","issues","quality"):
        rows=audit.get(section,[])
        if not isinstance(rows, (list, dict)):
            return None
        for row in rows.values() if isinstance(rows,dict) else rows:
            if not isinstance(row,dict):
                return None
            quote=row.get("quote")
            if quote and quote in before and quote not in after:
                return None
    body_hash=digest(after)
    audit["body_hash"]=body_hash
    for fact in audit.get("facts",[]):
        fact["body_hash"]=body_hash
    for key in ("repair_lessons","audit_lessons"):
        if old.get(key) or new.get(key):
            audit[key]=sorted(set(old.get(key,[])) | set(new.get(key,[])))
    result=result | {"plot_audit":audit,"summary":audit["summary"],"continuity":plot.memory_text(audit),
                     "cast_events":(chapter if formatting_only else result).get("cast_events",[]),"cast_body":body_hash}
    return result,[c["number"] for c in project["chapters"][number:]
                   if c["number"] not in stale and plot.body_receipt(c) and not c.get("legacy_frozen")]


# Signal families describe state changes. A later occurrence also needs a shared
# object/event in its sentence window (e.g. the same recording and ceremony).
_EVIDENCE_OBJECTS = (
    r"录音|音频|录下|录制", r"录像|视频|监控画面", r"账本|账簿", r"信件|信封|书信",
    r"合同|协议", r"暗门|密道|暗道", r"口令|暗号", r"仓库|库房", r"钥匙|密钥", r"玉佩|玉扣", r"签名|签字", r"照片|相片", r"密信|信函",
)
_CONDITION = re.compile(r"没有|并未|从未|并非|不曾|不能|不再|尚未|不知|不懂|未曾|根本没|没[有能]|"
                        r"来自|源自|录下|拍下|伪造|合成|亲耳|听说|得知|知道|知晓|知情|告诉|讲给|"
                        r"持有|保管|交给|交还|转交|归还|收回|拿走|藏在|"
                        r"之前|之后|当晚|当日|次日|今晚|明晚|截止|到期|限期|才[能可]|\d+[天日年月时分元万亿]")
_OCCASION = re.compile(r"[\u4e00-\u9fff]{1,3}(?:宴|仪式|典礼|会议|现场)|密谋|呼救|股权代持|休息室")
_TRANSFER = re.compile(r"持有|持有人|保管|交给|交还|转交|归还|收回|拿走|接过|递给|接手|交付|移交")


def _evidence_windows(body):
    # Never join an actor in one sentence with a different actor's state in
    # the next. Multi-sentence dependencies can be cited by receipt ID.
    for sentence in _SENTENCE.finditer(body):
        yield sentence[0]


def _change_queries(delta, project):
    names = {name for card in project.get("role_cards", []) if isinstance(card, dict)
             for name in [card.get("name"), *(card.get("aliases") or [])] if name}
    queries = []
    for edit in delta["edits"]:
        old, new = (edit[k]["text"] for k in ("before", "after"))
        for source, other in ((new, old), (old, new)):
            for m in _SENTENCE.finditer(source):
                sentence = m[0]
                if sentence in other or not _CONDITION.search(sentence):
                    continue
                # A new gesture or punctuation next to an unchanged assertion is not a new condition.
                clauses = [part.strip() for part in re.split(r"[。，；！？、,;!?“”\s]+", sentence)
                           if _CONDITION.search(part)]
                if clauses and all(part in other for part in clauses):
                    continue
                objects = [re.compile(pattern) for pattern in _EVIDENCE_OBJECTS if re.search(pattern, sentence)]
                occasions = {v[-3:] if v.endswith("宴") else v for v in _OCCASION.findall(sentence)}
                context = _CONDITION.sub(" ", sentence)
                for name in names:
                    context = context.replace(name, " ")
                for pattern in objects:
                    context = pattern.sub(" ", context)
                # Literal distinctive context is also usable for previously unseen objects.
                words = re.findall(r"[一-龥A-Za-z0-9]{3,}", context)
                fragments = {w[i:i+4] for w in words for i in range(len(w)-3)}
                actors = {name for name in names if name in sentence}
                actors.update(re.findall(r"(?:交给|归还|转交给|告诉)(?:了)?([一-龥]{2,4})(?=[。！？；，,]|$)", sentence))
                queries.append((sentence, objects, occasions, fragments, actors))
    return queries


def _cites_change(query, window):
    sentence, objects, occasions, fragments, actors = query
    if objects and not any(pattern.search(window) for pattern in objects):
        return False
    if occasions:
        return any(word in window for word in occasions) and (bool(objects) or bool(_CONDITION.search(window)))
    common = any(word in window for word in fragments)
    actor = any(name in window for name in actors)
    transfer = _TRANSFER.search(sentence) and re.search(r"持有|拿着|握着|保管|交给|归还|取出|掏出|接过", window)
    if objects and actor and transfer:
        return True
    knowledge = re.search(r"知道|不知|知晓|知情|得知|告诉|听说|讲给", sentence)
    if objects and actor and knowledge and re.search(r"知道|知晓|知情|告诉|得知|问起|打听|说出", window):
        return True
    return common and (bool(objects) or bool(_CONDITION.search(window)))


def patch_dependencies(project, chapter, result, *, stale=None, reasons=None):
    """Compare verified exports before mutating the chapter. Preserve unrelated stale receipts."""
    import plot_integrity as plot
    number=chapter["number"]
    before=chapter.get("plot_audit") or {}
    after=result.get("plot_audit") or {}
    if not after.get("passed"):
        return (), ()
    if stale is None:
        stale=set(plot.stale_chapters(project))
    # A manual save has already replaced chapter.body. Its last successful receipt
    # is the *old* interface, never evidence that the edited chapter is accepted.
    old = plot.core_exports(before if before.get("passed") else {})
    new = plot.core_exports(after)
    changes = {}
    for section, previous in old.items():
        updated = new[section]
        for key in previous.keys() & updated.keys():
            # The ID addresses a state, not the wording of a quote. Keep the
            # current quote and body hash, including when several facts changed.
            if previous[key].get("id"):
                updated[key]["id"] = previous[key]["id"]
        changes[section] = [rows[key] for rows, other in ((previous, updated), (updated, previous))
                            for key in rows if key not in other]
    following = [c for c in project["chapters"][number:] if c["body"].strip()]
    reusable = {c["number"] for c in following if c["number"] not in stale
                and not c.get("legacy_frozen") and plot.body_receipt(c)}
    # An unreviewed manuscript may still need its first evidence lookup. Never
    # infer a change from prose differences for already reviewed chapters.
    unreviewed = any(not c.get("plot_audit") and not c.get("legacy_frozen") for c in following)
    if not any(changes.values()) and not unreviewed:
        return sorted(reusable), []
    queries = ()
    if unreviewed:
        delta = result.get("actual_diff") or actual_body_diff(chapter["body"], result["body"])
        queries = _change_queries(delta, project)
    source_hash = digest(result["body"])
    ids = {row["id"] for rows in changes.values() for row in rows if row.get("id")}
    thread_ids = {r["id"] for r in changes["threads"] if r.get("id")}
    fact_rows = {}
    for row in changes["facts"]:
        fact_rows.setdefault(_fact_key(row), []).append(row)
    from narrative_gate import contract
    entities = [*contract(project).get("entities", []), *project.get("role_cards", [])]
    aliases = {}
    for entity in entities:
        if isinstance(entity,dict) and entity.get("name"):
            aliases.setdefault(entity["name"],set()).update(filter(None,entity.get("aliases") or ()))

    def mentions(name, text):
        return bool(name and (str(name) in text or any(a in text for a in aliases.get(name, ()))))

    def cites_state(row, corpus):
        name, field = row.get("subject"), row.get("field", "")
        if not mentions(name, corpus):
            return False
        holder = row.get("holder")
        if holder and not mentions(holder, corpus):
            return False
        if field in {"位置","地点","所在位置","境界","修为","境界／等级","立场","立场档位","生死","生命状态"}:
            corpus = "，".join(part for part in re.split(r"[，,：:；;]",corpus) if mentions(name,part))
            if re.search(r"看见|目睹|听说|记得|听闻|想起|梦见|传闻", corpus):
                return False
        if field in {"生死","生命状态","存活状态","生死／伤势","life","alive"}:
            for actor in (name, *aliases.get(name, ())):
                if actor in corpus and re.match(r"(?:仍然|亲自|正在|又|在[^，。]{1,12}?)?"
                                               r"(?:读|写|亲口|推开|起身|前往|走|迈|说|开口|现身|取出|下令|赶到|挥手)",
                                               corpus.partition(actor)[2]):
                    return True
        if field in {"持有人", "归属", "owner"}:
            # Knowing the recipe, price or legend does not require possession.
            if re.search(r"配方|图谱|药方|听说|传说|价格|用法", corpus) and not _TRANSFER.search(corpus):
                return False
            if re.search(r"握着|佩戴|取出|掏出|随身|腰间|拿着|归属|"+_TRANSFER.pattern, corpus):
                return True
        if field and field != name and len(field) > 1 and field in corpus:
            return True
        if field in {"境界", "修为", "境界／等级"} and re.search(r"境界|修为|突破|晋阶|破境|晋升|炼气|筑基|金丹|元婴|化神", corpus):
            return True
        if field in {"立场档位", "立场", "关系／阵营"} and re.search(r"敌对|同盟|反对|背叛|支持|投靠|中立|结盟", corpus):
            return True
        if re.search(r"库存|余额|数量|余量", field):
            asset = re.sub(r"库存|余额|数量|余量", "", field)
            return bool((not asset or asset in corpus) and re.search(
                r"余额|库存|剩余|仅剩|还剩|耗尽|用完|花费|支付|取出|实收|付出", corpus))
        values = [row.get(k, "") for k in ("value", "from", "to") if row.get(k) != name]
        return any(value and not str(value).lstrip("+-").isdecimal() and mentions(value, corpus) for value in values) or (
            field in {"生死", "life", "alive"} and bool(re.search(r"身亡|死亡|死讯|尸[体身骨]|活着|复活|幸存|葬礼", corpus)))

    rebase, recheck=[], []
    def match(c):
        audit = c.get("plot_audit") or {}
        body = c["body"]
        for row in audit.get("preconditions", []):
            # A key can be independently established several times. Only the
            # cited source ID identifies which version this receipt consumed.
            source = row.get("id") or row.get("fact_id")
            if source in ids:
                yield source, row.get("quote", ""), "本章行动前提明确引用已变化的旧事实"
        for row in audit.get("issues", []):
            cited = ids.intersection(row.get("source_ids", []))
            if cited:
                yield ", ".join(sorted(cited)), row.get("quote", ""), "本章审稿引文引用已变化的记录"
        for row in audit.get("threads", []):
            if row.get("id") in thread_ids:
                yield row["id"], row.get("quote", ""), "本章引文承接已变化的伏笔"
        for row in audit.get("facts", []):
            if _fact_key(row) in fact_rows and row.get("quote") and plot.has_quote(body, row["quote"]):
                yield " ".join(_fact_key(row)), row["quote"], "本章原文再次确认同一实体的同一属性"
        for row in audit.get("events", []):
            if any(_event_key(row) == _event_key(prior)
                   for group in (*fact_rows.values(), changes["events"]) for prior in group):
                yield row.get("subject", ""), row.get("quote", ""), "本章发生了同一实体同一属性的状态变更"
        if not (fact_rows or changes["events"] or changes["threads"] or (queries and not audit)):
            return
        for window in _evidence_windows(body):
            for query in queries if not audit else ():
                if _cites_change(query, window):
                    yield query[0], window, "实际改动句与本章原文指向同一对象及事件条件"
            for rows in [*fact_rows.values(), changes["events"]]:
                for row in rows:
                    if cites_state(row, window):
                        change = " ".join(str(row[k]) for k in ("subject","field","value","from","to") if row.get(k))
                        yield change, window, "本章原文涉及变化对象与对应状态或转移动作"
            for row in changes["threads"]:
                if row.get("desc") and row["desc"] in window:
                    yield row["desc"], window, "本章原文承接变化的伏笔描述"

    for c in following:
        audit=c.get("plot_audit") or {}
        # Imported originals can have no historical ledger to re-audit or rebase.
        if c.get("legacy_frozen") and not audit.get("passed"):
            continue
        affected = next(match(c), None)
        if affected and reasons is not None:
            change, quote, reason = affected
            reasons.setdefault(c["uid"], []).append({"source":number, "source_hash":source_hash, "change":change,
                "chapter":c["number"], "quote":quote, "reason":reason})
        if affected:
            recheck.append(c["number"])
        elif c["number"] in reusable:
            rebase.append(c["number"])
        # A later, independently established value ends the range of inferred
        # citations. Explicit citations to an older fact ID still count.
        if c["number"] in reusable:
            for row in audit.get("facts", []):
                fact_rows.pop(_fact_key(row), None)
            if changes["events"]:
                established = {_event_key(row) for row in audit.get("facts", [])}
                changes["events"] = [event for event in changes["events"] if _event_key(event) not in established]
    return rebase,recheck


def rebase_following_evidence(project, chapter_numbers):
    import plot_integrity as plot

    selected = set(chapter_numbers)
    if not selected:
        return
    through = max(selected) - 1
    sems = plot.semantic_dependency_hashes(project, through)
    for number, dependency in enumerate(plot.iter_dependency_hashes(project, through), 1):
        if number not in selected:
            continue
        audit=project["chapters"][number-1].get("plot_audit")
        if isinstance(audit, dict):
            audit["dependency_hash"]=dependency
            audit["semantic_dependency_hash"]=sems[number-1]


def recover_legacy_patch_queue(project, baseline):
    """Rebuild old blanket recheck flags against the saved pre-edit manuscript."""
    import plot_integrity as plot

    edit = project["edit_revision"]
    chapters = project["chapters"]
    previous = baseline["chapters"]
    if [c["uid"] for c in chapters] != [c["uid"] for c in previous]:
        return
    if any(plot.plan_hash(project, c["number"]) != plot.plan_hash(baseline, c["number"]) for c in chapters):
        return
    stale = set(plot.stale_chapters(baseline))
    changed = [(old, new) for old, new in zip(previous, chapters) if old["body"] != new["body"]]
    if not changed or any(old["number"] in stale or not plot.body_receipt(new) for old, new in changed):
        return
    affected = set()
    reasons = {}
    for old, new in changed:
        result = {"body": new["body"], "plot_audit": copy.deepcopy(new["plot_audit"])}
        result = reconcile_patch_exports(old, result)
        _, recheck = patch_dependencies(baseline, old, result, stale=stale, reasons=reasons)
        affected.update(recheck)
        new["plot_audit"] = result["plot_audit"]
        new.update(continuity=plot.memory_text(new["plot_audit"]))

    rebased, queued = [], []
    for old, new in zip(previous, chapters):
        n = new["number"]
        if n in stale or not plot.body_receipt(new) or new.get("legacy_frozen"):
            continue
        if n in affected:
            new["fact_recheck_required"] = True
            queued.append(new["uid"])
        else:
            new.pop("fact_recheck_required", None)
            rebased.append(n)
    rebase_following_evidence(project, rebased)
    edit["dependency_rechecks"] = queued
    edit["dependency_reasons"] = reasons
    preserve_review_bodies(project, repair_report_views(project, (baseline,)))


def request_material(project, preceding, message, audit, rewrite_all):
    chapters=project["chapters"]
    focus=set(mentioned_chapters(message)[:3])
    width=max(36,min(230,38000//max(1,len(chapters))))
    index=[{"章":c["number"],"标题":c["title"],"已有正文":bool(c["body"].strip()),
            "章纲":clip(c["outline"],width),
            "已写摘要或正文摘录":clip(c["summary"] if memory_valid(c) and c["summary"] else c["body"],width)}
           for c in chapters]
    return {"作品":project["title"],"题材":project["genre"],"梗概":clip(project["seed"],3200),
            "全书计划章数":planned_count(project),
            "总纲与分卷":master_outline(project),"正文规则":project.get("prose_rules",{}),
            "全书章节索引":index,"本轮作者要求":message,"选择的审核意见":audit,
            "点名章节正文": [{"章":c["number"],"正文":clip(c["body"],6500),
                              "为摘录":len(c["body"])>6500} for c in chapters if c["number"] in focus],
            "作者要求重写所有已写章节":rewrite_all,
            "前一版修订方案":preceding.get("plan") if preceding else None,
            "最近交流":preceding.get("turns",[])[-6:] if preceding else []}


def merge_volumes(saved, proposed, total):
    if not isinstance(proposed,list) or any(not isinstance(row,dict) for row in proposed):
        raise Problem("AI 返回的分卷格式不完整。")
    merged=[]
    used=set()
    new_rows=[]
    for row in proposed:
        keys=[i for i,old in enumerate(saved)
              if (row.get("start"),row.get("end"))==(old["start"],old["end"])]
        if not keys:
            keys=[i for i,old in enumerate(saved) if row.get("title")==old["title"]]
        match=keys[0] if len(keys)==1 else None
        if match is not None:
            if match in used:
                raise Problem("AI 重复修改了同一卷，请重新给出分卷方案。")
            used.add(match)
        current=saved[match] if match is not None else {}
        merged.append(current | {key:value for key,value in row.items()
                                 if value is not None and (not isinstance(value,str) or value.strip())})
        if match is None:
            new_rows.append(merged[-1])
    ordered=sorted(merged,key=lambda row:row.get("start") if type(row.get("start")) is int else 0)
    full=ordered and ordered[0].get("start")==1 and all(
        type(a.get("end")) is int and a["end"]+1==b.get("start") for a,b in zip(ordered,ordered[1:]))
    if full and ordered[-1].get("end")==total:
        return ordered
    if not new_rows or (saved and all(type(row.get("start")) is int and row["start"]>saved[-1]["end"]
                                     for row in new_rows)):
        return merged+[row for i,row in enumerate(saved) if i not in used]
    return merged


def read_plan(project, value, message, audit, rewrite_all, previous=None):
    previous=previous or {}
    layout=copy.deepcopy(previous["layout"]) if previous.get("layout") else master_outline(project)
    old_total=planned_count(project)
    total=value.get("chapter_count")
    if total is None:
        total=previous.get("chapter_count",old_total)
    if isinstance(total,str) and re.fullmatch(r"[0-9]{1,4}",total.strip()):
        total=int(total)
    if type(total) is not int or not old_total<=total<=1000:
        raise Problem(f"修订后的章数须为 {old_total}–1000 的整数，新增章节排在现有目录之后。")
    title=field(value.get("title") or previous.get("title") or project["title"],"作品名",80).strip()
    updates=value.get("layout") or {}
    if not isinstance(updates,dict):
        raise Problem("AI 返回的总纲修改格式不正确。")
    for key in MASTER_FIELDS:
        proposed=field(updates.get(key) or "",MASTER_FIELDS[key],16000).strip()
        if proposed:
            layout[key]=proposed
    if updates.get("volumes"):
        layout["volumes"]=merge_volumes(layout["volumes"],updates["volumes"],total)
    layout=check_master(layout)
    if (layout["volumes"] or total!=old_total) and (issue:=plan_coverage(project | {"chapter_count_override":total},layout)):
        raise Problem("修订方案中的分卷需要调整："+issue)
    written={c["number"]:c for c in project["chapters"] if c["body"].strip()}
    changes=value.get("changes") or []
    if not isinstance(changes,list) or len(changes)>len(written):
        raise Problem("AI 返回的已写章节修改范围不正确。")
    seen=set()
    planned=[]
    needs_anchor=[]
    paragraph_scope = _paragraph_constraints(message, previous)
    paragraph_only = bool(paragraph_scope)
    for row in changes:
        if not isinstance(row,dict) or type(row.get("chapter")) is not int or row["chapter"] not in written:
            raise Problem("修订方案只能选已有正文的实际章号。")
        number=row["chapter"]
        if number in seen:
            raise Problem(f"第 {number} 章在修订方案中重复出现。")
        seen.add(number)
        reason=field(row.get("reason",""),"章节修改理由",1200).strip()
        instruction=field(row.get("instruction",""),"章节改法",3000).strip()
        if not instruction:
            raise Problem(f"第 {number} 章缺少具体改法。")
        new_outline="" if paragraph_only else field(row.get("outline") or "","修订章纲",5000).strip()
        entry={"chapter":number,"title":written[number]["title"],"reason":reason,
               "instruction":instruction,"outline":new_outline}
        raw_quotes=row.get("target_quotes")
        if isinstance(raw_quotes, list) and not rewrite_all and not new_outline:
            cand_issues=[{
                "chapter":number,"quote":q.strip(),"reason":reason or instruction,
                "fix":instruction,"severity":"blocking","category":"continuity",
            } for q in raw_quotes if isinstance(q,str) and q.strip()][:6]
            included, lp_spec = build_chapter_local_patch(written[number]["body"], cand_issues, edit_scope="paragraph")
            if included and lp_spec:
                entry["local_patch"]=lp_spec
                entry["audit_findings"]=included
        if (paragraph_only or (raw_quotes and not rewrite_all)) and not entry.get("local_patch"):
            needs_anchor.append(number)
        planned.append(entry)
    reply=field(value.get("reply",""),"AI 回复",6000).strip()
    if not reply:
        raise Problem("AI 没有返回可阅读的修订意见。")
    complete=len(written)==total
    future=field(value.get("future") or "","待写章节要求",5000).strip()
    if total>old_total and not future:
        future=previous.get("future","")
        if not future:
            raise Problem("新增章节缺少待写安排，请补齐分卷和新增章的安排。")
    original=master_outline(project)
    keep_outline=(layout==original and total==old_total)
    plan={"summary":field(value.get("summary",""),"修订目标",3000).strip(),
          "title":title,"chapter_count":total,"keep_outline":keep_outline,
          "layout":layout,"changes":sorted(planned,key=lambda x:x["chapter"]),
          "future":"" if complete else future,
          "rewrite_all":False,"target_count":len(planned),
          "audit_source":audit.get("范围",""),"instruction":message}
    plan["can_apply"]=bool(plan["target_count"] or plan["future"] or layout!=original or title!=project["title"])
    if paragraph_only:
        plan.update(paragraph_only=True,paragraph_chapters=paragraph_scope["chapters"],paragraph_constraints=paragraph_scope)
    if complete and not plan["target_count"] and any(layout[key]!=original[key] for key in ("throughline","ending")):
        plan.update(can_apply=False,notice="现稿已经写完。请让 AI 补列需要改正文的章节，再确认主线或结局变更。")
    if needs_anchor:
        plan.update(can_apply=False,notice=f"第 {'、'.join(map(str, needs_anchor))} 章的改动未能定位到原文。请粘贴要改的原句，或回复「允许按章修订」。")
    elif paragraph_only and (not keep_outline or title!=project["title"] or future
                             or not _paragraph_scope_matches(planned, paragraph_scope, written)):
        plan.update(can_apply=False,notice="修订方案超出本轮指定章次、段落或原句，请按已指定的范围重新拟案。")
    return reply,plan


def classify_impact_tier(source, plan):
    """Simplified 2-tier revision architecture (ISS-052):
    - T0 (L0): metadata / future-direction only (0 chapter edits, instant)
    - T1 (L1): in-place targeted chapter patching (unlimited chapters, NEVER clones, NEVER cascades 80-step rechecks)
    """
    expanded = plan.get("chapter_count", planned_count(source)) > planned_count(source)
    keep_outline = bool(plan.get("keep_outline")) or (plan.get("layout") == master_outline(source) and not expanded)
    changes = list(plan.get("changes") or [])
    if not changes and keep_outline and not expanded:
        return "T0"
    return "T1"


def set_future_direction(project, direction):
    if not direction or direction==project.get("revision_direction"):
        return
    project["revision_direction"]=direction
    for chapter in project["chapters"]:
        if not chapter["body"].strip() and chapter["outline"].strip():
            chapter["previous_outline"]=chapter["outline"]
            chapter["outline"]=""
            chapter.pop("serial_generated_outline",None)
    checkpoint=project.get("task_checkpoint") or {}
    if any(step.get("kind") in {"write","outline","fill_outline","length_replan"}
           for step in checkpoint.get("remaining",[])):
        project.pop("task_checkpoint",None)
    candidate=project.get("chapter_artifact") or {}
    if candidate.get("action")=="write":
        project.pop("chapter_artifact",None)


def apply_plan(source, draft, *, review_before_commit=False):
    plan=draft["plan"]
    project=copy.deepcopy(source)
    preserve_review_bodies(project)
    check_submission_draft(source, draft)
    preserve_legacy_manuscript_scope(project)
    if not plan["can_apply"]:
        raise Problem("当前交流还没有可执行的修订方案。")
    if plan.get("paragraph_only"):
        constraints = plan.get("paragraph_constraints")
        if not constraints:
            constraints = plan
            for turn in draft.get("turns") or []:
                if turn.get("role") == "user":
                    scope = _paragraph_constraints(turn.get("text", ""), constraints)
                    constraints = {"paragraph_constraints": scope}
            constraints = _paragraph_constraints(plan.get("instruction", ""), constraints)
        written = {c["number"]: c for c in source["chapters"] if c["body"].strip()}
        if (plan.get("layout") != master_outline(source) or plan.get("title") != source["title"]
                or plan.get("future") or plan.get("chapter_count") != planned_count(source)
                or not _paragraph_scope_matches(plan.get("changes") or [], constraints, written)):
            raise Problem("修订方案超出指定章次、段落或原句，请按已指定的范围重新拟案。")
    tier=classify_impact_tier(source, plan)
    if tier=="T0":
        # L0 metadata-only edit (e.g. title / future direction): apply in-place, never clone or wipe audits!
        if plan.get("title"):
            project["title"]=plan["title"]
        set_future_direction(project,plan.get("future"))
        return project
    expanded=plan.get("chapter_count",planned_count(source))>planned_count(source)
    if expanded:
        project["chapter_count_override"]=plan["chapter_count"]
    if plan.get("title"):
        project["title"]=plan["title"]
    written=[c for c in project["chapters"] if c["body"].strip()]
    changes={row["chapter"]:row for row in plan["changes"]}
    published_hit=[c["number"] for c in written if c["number"] in changes and (c.get("publication") or {}).get("state")=="published"]
    if published_hit:
        raise Problem(f"第 {'、'.join(map(str, published_hit[:5]))} 章已标记为公开发布并锁定。修订助手只能改未发布的存稿。")
    finalized=[c["number"] for c in written if c["number"] in changes and c.get("status")=="final"]
    if finalized:
        raise Problem(f"第 {'、'.join(map(str, finalized[:5]))} 章已定稿。请先取消定稿，再执行修订。")
    keep_outline=bool(plan.get("keep_outline")) or (plan.get("layout")==master_outline(source) and not expanded)
    structure_changed = not keep_outline or expanded or any(
        row.get("outline") and row["outline"] != chapter["outline"]
        for chapter in written if (row := changes.get(chapter["number"]))
    )
    for key in ("task_checkpoint","chapter_artifact","chapter_artifact_history","plan_audit",
                "ending_audit","delivery","master_outline_previous","master_plan_repair","edit_revision",
                "volume_review","volume_reviews"):
        if review_before_commit and not structure_changed and key not in {"task_checkpoint","chapter_artifact","edit_revision"}:
            continue
        if keep_outline and key in {"plan_audit","master_outline_previous","master_plan_repair"}:
            continue
        if key == "ending_audit" and isinstance(project.get("ending_audit"), dict):
            # Keep previous ending_audit as historical context; ending_report_state() marks it 'stale' once prose changes.
            continue
        project.pop(key,None)
    if not keep_outline:
        project["master_outline"]=copy.deepcopy(plan["layout"])
        project["master_outline_review"]=False
        project["editor_approved_outline"]=not plan_coverage(project)
        project["plan_content_dirty"]=True
        project["bible"].update(arc=plan["layout"]["throughline"],ending=plan["layout"]["ending"])
    if plan["future"]:
        set_future_direction(project,plan["future"])
    for c in project["chapters"]:
        if not keep_outline and not c["body"].strip() and c["outline"].strip():
            c["previous_outline"],c["outline"]=c["outline"],""
    if not written:
        return project
    # ISS-052: Always execute in-place (caller automatically saves a rollback version snapshot first); never clone duplicate books!
    if not review_before_commit:
        for c in written:
            if c["number"] not in changes:
                continue
            for key in ("previous_draft","proposed_edit","plot_rejected","master_outline_review","local_patch_diff","actual_diff","execution_method"):
                c.pop(key,None)
    queued={}
    for c in written:
        row=changes.get(c["number"])
        if row:
            queued[c["uid"]]={"instruction":row.get("instruction") or plan["summary"] or plan["instruction"],
                              "body_basis":digest(c["body"])}
            for key in ("requested_scope", "edit_scope", "lock_local_patch"):
                if key in row:
                    queued[c["uid"]][key]=row[key]
            if row.get("audit_findings"):
                queued[c["uid"]]["audit_findings"]=row["audit_findings"]
                if row.get("local_patch"):
                    queued[c["uid"]]["local_patch"]=row["local_patch"]
            if row.get("outline"):
                c["previous_outline"],c["outline"]=c["outline"],row["outline"]
            if not review_before_commit:
                c["status"]="draft"
    if not queued and not manuscript_complete(project):
        return project
    project["edit_revision"]={"id":uuid.uuid4().hex,"task_id":uuid.uuid4().hex,
                              "source_id":source["id"],"source_title":source["title"],
                              "source_revision":source["revision"],"approved_at":now(),
                              "impact_tier":"T1","audit_scope":plan.get("audit_scope") or draft.get("audit_scope") or ("submission" if plan.get("audit_source")=="番茄完本签约预审" else None),
                              "summary":plan["summary"],"changes":queued,"completed":[],"status":"pending",
                              "plan_structure_changed":structure_changed,
                              "finish_after_revision":bool(plan.get("finish_after_revision")) or (expanded and manuscript_complete(source))}
    if not structure_changed and (plan.get("lock_local_patch") or plan.get("assessment_patch")):
        project["edit_revision"]["dependency_rechecks"] = []
    if plan.get("assessment_patch"):
        project["edit_revision"]["assessment_patch"] = True
    if review_before_commit and queued:
        project["edit_revision"]["review_before_commit"]=True
    if plan.get("unlocated_findings"):
        project["edit_revision"]["unlocated_findings"]=plan["unlocated_findings"]
    if plan.get("edit_scope"):
        project["edit_revision"]["edit_scope"]=plan["edit_scope"]
    if plan.get("lock_local_patch"):
        project["edit_revision"]["lock_local_patch"]=True
    if plan.get("health_flag"):
        project["edit_revision"]["health_flag"]=plan["health_flag"]
    if plan.get("scene_fallbacks"):
        project["edit_revision"]["scene_fallbacks"]=plan["scene_fallbacks"]
    if plan.get("scene_windows"):
        project["edit_revision"]["scene_windows"]=plan["scene_windows"]
    return project


def record_skipped(revision, uid, reason):
    skipped = revision.get("skipped") or {}
    if isinstance(skipped, list):
        skipped = dict.fromkeys(skipped, "已保留原稿")
    skipped[uid] = reason
    revision["skipped"] = skipped


def _replace_snippet(text, start, end, replace_text, radius=24):
    left = max(0, start - radius)
    right = min(len(text), end + radius)
    prefix = "…" if left > 0 else ""
    suffix = "…" if right < len(text) else ""
    before = (prefix + text[left:right] + suffix).replace("\n", " ")
    after = (prefix + text[left:start] + replace_text + text[end:right] + suffix).replace("\n", " ")
    return before, after


def _validate_batch_replace_args(project, find_text, replace_text, start_chapter=1, end_chapter=None):
    old = str(find_text or "")
    new = str(replace_text or "")
    if not old.strip() or len(old) > 80:
        raise Problem("请填写要查找的原文词组（1–80 字）。")
    if len(new) > 80:
        raise Problem("替换后的文本不能超过 80 字。")
    if old == new:
        raise Problem("查找内容与替换内容相同，无需替换。")
    chapters = project.get("chapters") or []
    if not chapters:
        raise Problem("当前作品还没有章节。")
    total = len(chapters)
    start = max(1, min(total, int(start_chapter or 1)))
    end = max(start, min(total, int(end_chapter or total)))
    return old, new, start, end


def _replace_locked(chapter):
    return is_published_chapter(chapter) or bool(chapter.get("legacy_frozen"))


def _name_fields(project):
    """Editable book-level text only. Receipt hashes, IDs and historical snapshots are never search targets."""
    from native_services import ROLE_FIELDS

    outline = project.get("master_outline") or {}
    groups = [
        ("核心口径", [project], ("canon_locks", "seed")),
        ("全书大纲", [outline], MASTER_FIELDS),
        ("分卷大纲", outline.get("volumes"), VOLUME_FIELDS | VOLUME_DETAILS),
        ("作品设定", [project.get("bible")], BIBLE),
        ("角色档案", project.get("role_cards"), ROLE_FIELDS),
        ("伏笔", project.get("foreshadow"), ("desc",)),
        ("伏笔锚点", project.get("anchors"), ("text",)),
    ]
    for label, rows, keys in groups:
        for row in rows or []:
            if isinstance(row, dict):
                for key in keys:
                    if isinstance(row.get(key), str):
                        yield label, row, key
    for row in project.get("role_cards") or []:
        aliases = row.get("aliases") if isinstance(row, dict) else None
        if isinstance(aliases, list):
            for index, alias in enumerate(aliases):
                if isinstance(alias, str):
                    yield "角色别名", aliases, index


def _unpaired(text, left, right):
    opened = stray = 0
    for char in text:
        if char == left:
            opened += 1
        elif char == right:
            if opened:
                opened -= 1
            else:
                stray += 1
    return stray, opened


def _pair_warnings(location, value, old, new):
    for left, right in ("“”", "‘’", "（）", "《》", "「」", "『』", "【】", "()", "[]"):
        if left in old + new or right in old + new:
            before = _unpaired(value, left, right)
            after = _unpaired(value.replace(old, new), left, right)
            if any(new_count > old_count for new_count, old_count in zip(after, before)):
                yield f"{location}替换后「{left}{right}」配对失衡。"


def _chapter_name_fields(ch, old, *, include_ledger=True):
    """Manual state and current ledger fields whose text is independent of the body diff."""
    for row in ch.get("cast_manual") or []:
        for key in ("name", "value"):
            if isinstance(row, dict) and isinstance(row.get(key), str):
                yield "人物状态", row, key
    # Body replacements already update their corresponding validated receipt and quotes.
    body = ch.get("body") or ""
    audit = ch.get("plot_audit") or {}
    if not include_ledger or old in body or not audit.get("passed") or audit.get("body_hash") != digest(body):
        return
    for group in ("facts", "events", "threads"):
        for row in audit.get(group) or []:
            for key in _LEDGER_TEXT_FIELDS[group]:
                if key != "quote" and isinstance(row, dict) and isinstance(row.get(key), str):
                    yield "章节账本", row, key


def preview_batch_replace(
    project,
    find_text,
    replace_text,
    *,
    start_chapter=1,
    end_chapter=None,
    include_titles=False,
    include_outlines=False,
    sync_names=False,
    max_entries=60,
):
    """0-Token deterministic find-and-replace diff preview across selected chapters (ISS-064)."""
    old, new, start, end = _validate_batch_replace_args(project, find_text, replace_text, start_chapter, end_chapter)
    chapters = project.get("chapters") or []
    entries = []
    affected = []
    skipped = []
    warnings = []
    total_matches = 0
    if sync_names:
        import plot_integrity as plot
        stale = set(plot.stale_chapters(project))
        rename = _verified_identity_rename(project, old, new, stale)

    for ch in chapters[start - 1 : end]:
        num = ch["number"]
        if _replace_locked(ch):
            skipped.append(num)
            continue
        ch_hits = 0
        fields = [("body", "正文", ch.get("body") or "")]
        if include_titles:
            fields.append(("title", "章名", ch.get("title") or ""))
        if include_outlines or sync_names:
            fields.append(("outline", "章纲", ch.get("outline") or ""))
        if sync_names:
            fields.extend((key, label, row[key]) for label, row, key in
                          _chapter_name_fields(ch, old, include_ledger=rename and num not in stale))
        for field_key, field_label, text in fields:
            if not text or old not in text:
                continue
            cnt = text.count(old)
            warnings.extend(_pair_warnings(f"第 {num} 章{field_label}", text, old, new))
            ch_hits += cnt
            total_matches += cnt
            if len(entries) < max_entries:
                pos = 0
                shown_in_field = 0
                while shown_in_field < 3 and len(entries) < max_entries:
                    idx = text.find(old, pos)
                    if idx < 0:
                        break
                    before, after = _replace_snippet(text, idx, idx + len(old), new)
                    entries.append({
                        "chapter": num,
                        "title": ch.get("title") or f"第{num}章",
                        "field": field_key,
                        "field_label": field_label,
                        "count": cnt,
                        "before": before,
                        "after": after,
                    })
                    pos = idx + len(old)
                    shown_in_field += 1
        if ch_hits:
            affected.append(num)

    metadata_matches = 0
    if sync_names:
        for label, row, key in _name_fields(project):
            value = row[key]
            hits = value.count(old)
            metadata_matches += hits
            if hits:
                warnings.extend(_pair_warnings(label, value, old, new))
            if hits and len(entries) < max_entries:
                index = value.index(old)
                before, after = _replace_snippet(value, index, index + len(old), new)
                entries.append({"chapter": None, "field_label": label, "count": hits, "before": before, "after": after})
    total_matches += metadata_matches

    invalidates = []
    if not new:
        warnings.append("替换为留空（删除模式）：请确认不会把整段或章名删空。")
    if affected or metadata_matches:
        if metadata_matches and any(ch.get("plot_audit") for ch in chapters):
            invalidates.append("全书设定参与验收指纹，未同步的章节账本可能需要重新核验")
        opening=current_opening_review(project)
        if opening and any(n <= (opening.get("sample_chapters") or 3) for n in affected):
            invalidates.append("开篇评估（样本章节有改动，建议重新评估）")
        if project.get("ending_audit"):
            invalidates.append("完本终审（正文变更后原终审将标为已过期，建议重新复核）")
        if current_submission_review(project):
            invalidates.append("签约预审（正文变更后原预审将标为已过期，建议重新预审）")

    return {
        "find_text": old,
        "replace_text": new,
        "start_chapter": start,
        "end_chapter": end,
        "include_titles": bool(include_titles),
        "include_outlines": bool(include_outlines),
        "total_matches": total_matches,
        "affected_chapters": affected,
        "final_chapters": [],
        "skipped_chapters": skipped,
        "skipped_count": len(skipped),
        "sync_names": bool(sync_names),
        "metadata_matches": metadata_matches,
        "entries": entries,
        "truncated": total_matches > len(entries),
        "invalidates": invalidates,
        "warnings": list(dict.fromkeys(warnings)),
    }


_LEDGER_TEXT_FIELDS = {
    "facts": ("subject", "field", "value", "quote", "holder"),
    "events": ("subject", "field", "from", "to", "quote"),
    "threads": ("desc", "quote"),
    "cast_events": ("name", "value"),
}


def _replace_ledger_rows(rows, fields, old, new, *, normalize_fn=None):
    """Replace text ONLY in whitelisted natural-language fields — never mutate kind/type/status/tier/id."""
    if not isinstance(rows, list):
        return rows
    out = []
    for item in rows:
        if not isinstance(item, dict):
            out.append(item)
            continue
        updated = dict(item)
        for key in fields:
            val = updated.get(key)
            if isinstance(val, str) and old in val:
                replaced = val.replace(old, new)
                if key == "quote" and normalize_fn is not None and len(normalize_fn(replaced)) < 4:
                    continue
                updated[key] = replaced
        out.append(updated)
    return out


def _verified_identity_rename(project, old, new, stale):
    """Require a whole, unambiguous identity in the original book. The sync switch is only a scope."""
    import narrative_gate as narrative
    import plot_integrity as plot

    if not all(2 <= len(name) <= 30 and re.fullmatch(r"[^\W\d_]+(?:·[^\W\d_]+)*", name)
               for name in (old, new)):
        return False
    if any(_CONDITION.search(name) or _TRANSFER.search(name)
           or re.search(r"烧毁|焚毁|销毁|毁掉|烧掉|撕毁|藏起|夺走|交出|卖掉|杀死|死亡|复活", name)
           for name in (old, new)):
        return False
    roles = project.get("role_cards") or []
    entities = narrative.contract(project).get("entities") or []
    known_role = same_identity = False
    for records, is_role in ((roles, True), (entities, False)):
        matches = 0
        for record in records:
            if not isinstance(record, dict):
                continue
            aliases = record.get("aliases")
            names = {record.get("name")}
            if isinstance(aliases, list):
                names.update(alias for alias in aliases if isinstance(alias, str))
            if old in names:
                matches += 1
                known_role = known_role or is_role
                same_identity = same_identity or new in names
            elif new in names or any(old in name for name in names if name):
                return False  # Collision with another identity, or part of a longer name.
        if matches > 1:
            return False
    if same_identity:
        return True
    if not new.isascii() and "·" not in new and not profiles._clean_person_name(new):
        return False

    # A cited actor or owner is usable even without a role card. An arbitrary
    # fact subject (e.g. the deed in a transfer) is not identity evidence.
    cited = set()
    for ch in project["chapters"]:
        if ch["number"] in stale or _replace_locked(ch):
            continue
        for row in plot.body_receipt(ch).get("facts", []):
            field, quote = row.get("field"), row.get("quote") or ""
            names = {row.get("holder")}
            if field in {"身份", "姓名", "称谓", "动作", "identity"}:
                names.add(row.get("subject"))
            if field in {"持有人", "owner"}:
                names.add(row.get("value"))
            for name in names.intersection((old, new)):
                if name in quote and plot.has_quote(ch["body"], quote):
                    cited.add(name)
    return new not in cited and (known_role or old in cited and bool(profiles._clean_person_name(old)))


def _rename_witnesses(prior, chapter, old, new):
    """Check that cited text survives a rename, including quotes cut mid-name."""
    import plot_integrity as plot

    before, after = prior["body"], chapter["body"]
    for section in ("facts", "events", "threads", "preconditions", "issues"):
        for original, updated in zip(prior["plot_audit"].get(section, []), chapter["plot_audit"].get(section, [])):
            quote = original.get("quote")
            if not quote:
                continue
            if not plot.has_quote(before, quote):
                return False
            replacement = quote.replace(old, new)
            if not plot.has_quote(after, replacement):
                # Only expand a uniquely located quote over the original name.
                left = before.find(quote)
                if left < 0 or before.find(quote, left + 1) >= 0:
                    return False
                right = left + len(quote)
                for match in re.finditer(re.escape(old), before):
                    if match.start() < left < match.end():
                        left = match.start()
                    if match.start() < right < match.end():
                        right = match.end()
                replacement = before[left:right].replace(old, new)
                if not plot.has_quote(after, replacement):
                    return False
            updated["quote"] = replacement
    return True


def apply_batch_replace(
    source,
    find_text,
    replace_text,
    *,
    start_chapter=1,
    end_chapter=None,
    include_titles=False,
    include_outlines=False,
    sync_names=False,
):
    """Apply a zero-token replacement on a copy. Only verified renames can inherit plot approval."""
    import plot_integrity as plot
    from workbench import invalidate_reviews, invalidate_volume_reviews

    old, new, start, end = _validate_batch_replace_args(source, find_text, replace_text, start_chapter, end_chapter)
    project = copy.deepcopy(source)
    preserve_legacy_manuscript_scope(project)
    chapters = project.get("chapters") or []
    affected = []
    edited_bodies = set()
    stale_before = set(plot.stale_chapters(source))
    known_rename = _verified_identity_rename(source, old, new, stale_before)
    total_matches = 0
    edited_content = set()
    skipped = []
    metadata_matches = 0
    if sync_names:
        for label, row, key in _name_fields(project):
            value = row[key]
            if old in value:
                replacement = value.replace(old, new)
                if not replacement.strip():
                    raise Problem(f"同步改名会清空{label}字段，请调整替换词。")
                row[key] = replacement
                metadata_matches += value.count(old)
        names = [r["name"] for r in project.get("role_cards", []) if r.get("name")]
        if len(names) != len(set(names)):
            raise Problem("同步改名后角色档案存在重名，请调整替换词。")
        total_matches += metadata_matches

    for ch in chapters[start - 1 : end]:
        num = ch["number"]
        if _replace_locked(ch):
            skipped.append(num)
            continue
        body_old = ch.get("body") or ""
        title_old = ch.get("title") or ""
        outline_old = ch.get("outline") or ""
        changing_outline = (include_outlines or sync_names) and old in outline_old
        ch_changed = False
        if sync_names:
            for label, row, key in _chapter_name_fields(ch, old, include_ledger=known_rename and num not in stale_before):
                value = row[key]
                if old in value:
                    row[key] = value.replace(old, new)
                    if not row[key].strip():
                        raise Problem(f"第 {num} 章{label}替换后为空。")
                    total_matches += value.count(old)
                    edited_content.add(num)
                    ch_changed = True

        if old in body_old:
            body_new = body_old.replace(old, new)
            if not body_new.strip():
                raise Problem(f"第 {num} 章替换后正文会变为空白，已阻止写入。")
            bad = forbidden_matches(project, ch, body_new)
            if bad:
                raise Problem(f"第 {num} 章替换后会触发作者禁用词：「{'、'.join(bad[:5])}」，本次未写入。")
            cnt = body_old.count(old)
            total_matches += cnt
            ch["previous_draft"] = body_old
            ch["body"] = body_new
            edited_bodies.add(num)
            edited_content.add(num)
            ch["memory_hash"] = digest(body_new)
            ch.pop("proposed_edit", None)
            ch.pop("continuity_report", None)
            ch.pop("local_patch_diff", None)
            invalidate_reviews(ch)
            if isinstance(ch.get("summary"), str) and old in ch["summary"]:
                ch["summary"] = ch["summary"].replace(old, new)
            if isinstance(ch.get("continuity"), str) and old in ch["continuity"]:
                ch["continuity"] = ch["continuity"].replace(old, new)
            if isinstance(ch.get("cast_events"), list):
                ch["cast_events"] = _replace_ledger_rows(ch["cast_events"], _LEDGER_TEXT_FIELDS["cast_events"], old, new)
                ch["cast_body"] = digest(body_new)
            audit = ch.get("plot_audit")
            # Keep the prior evidence intact when the plan itself is being revised.
            if known_rename and num not in stale_before and isinstance(audit, dict) and audit.get("passed"):
                for k in ("summary", "progress"):
                    if isinstance(audit.get(k), str) and old in audit[k]:
                        audit[k] = audit[k].replace(old, new)
                for k in ("facts", "events", "threads"):
                    if isinstance(audit.get(k), list):
                        audit[k] = _replace_ledger_rows(
                            audit[k], _LEDGER_TEXT_FIELDS[k], old, new, normalize_fn=plot.normalized
                        )
            ch_changed = True

        if include_titles and old in title_old:
            title_new = title_old.replace(old, new).strip()
            if len(title_new) > 120:
                raise Problem(f"第 {num} 章替换后章名超过 120 字。")
            if not title_new:
                raise Problem(f"第 {num} 章替换后章名会变为空白，已阻止写入。")
            total_matches += title_old.count(old)
            ch["title"] = title_new
            ch_changed = True

        if changing_outline:
            outline_new = outline_old.replace(old, new)
            if len(outline_new) > max(len(outline_old), 5000):
                raise Problem(f"第 {num} 章替换后章纲超过 5000 字。")
            if not outline_new.strip():
                raise Problem(f"第 {num} 章替换后章纲会变为空白，已阻止写入。")
            total_matches += outline_old.count(old)
            ch["outline"] = outline_new
            edited_content.add(num)
            ch_changed = True

        if ch_changed:
            affected.append(num)

    if not total_matches:
        raise Problem(f"选定范围内没有可替换的「{old}」，已跳过 {len(skipped)} 个已发布或冻结章节。")

    first_changed = 1 if metadata_matches else min(affected)
    if edited_content:
        # Determine validity before signing anything. An outline-only change
        # can invalidate a receipt even when its body and exports are identical.
        invalid = edited_content & stale_before if known_rename else edited_content.copy()
        for num in edited_content - invalid:
            ch = chapters[num - 1]
            audit = ch.get("plot_audit") or {}
            if not ch["body"].strip() or not audit.get("passed"):
                continue
            if not _rename_witnesses(source["chapters"][num - 1], ch, old, new):
                invalid.add(num)

        # A body edit alone supplies no new facts until acceptance. Never
        # mutate its old exports, even if the replacement occurs in a quote.
        plan_changes = {n for n in invalid if chapters[n-1]["outline"] != source["chapters"][n-1]["outline"]}
        affected_refs = plot.direct_dependents(source, plan_changes)
        for num in edited_content - invalid - affected_refs:
            ch = chapters[num - 1]
            audit = ch.get("plot_audit") or {}
            if not ch["body"].strip() or not audit.get("passed"):
                continue
            if num in edited_bodies:
                audit["body_hash"] = plot.sig(ch["body"])
                for row in audit.get("facts", []):
                    if "body_hash" in row:
                        row["body_hash"] = audit["body_hash"]
            if include_outlines or sync_names:
                audit["plan_hash"] = plot.plan_hash(project, num)
                audit["plan_content_hash"] = plot.plan_content_hash(project, num)

        # A bounded identity rename leaves explicit occurrences of the old identity outside its range.
        if known_rename:
            affected_refs.update(c["number"] for c in chapters[min(edited_content):]
                                 if c["number"] not in edited_content and old in c["body"]
                                 and any(r.get("subject") == old for r in (c.get("plot_audit") or {}).get("facts", [])))
        for number in sorted(edited_bodies - invalid):
            ch = chapters[number-1]
            prior = source["chapters"][number-1]
            if not (prior.get("plot_audit") or {}).get("passed"):
                continue
            _, dependent = patch_dependencies(source, prior, ch, stale=stale_before)
            affected_refs.update(set(dependent) - edited_content)
        for number in invalid | affected_refs:
            ch = chapters[number-1]
            if ch["body"].strip() and not _replace_locked(ch):
                ch["fact_recheck_required"] = True
        # A substantive edit cannot sign even a downstream dependency chain.
        # Unchanged exports already match the previous semantic fingerprint.
        if known_rename and not invalid:
            semantics = plot.semantic_dependency_hashes(project, len(chapters))
            rebase_following_evidence(project, (
                ch["number"] for ch in chapters[min(edited_content):]
                if ch["number"] not in stale_before and not _replace_locked(ch)
                and not ch.get("fact_recheck_required")
                and (ch.get("plot_audit") or {}).get("semantic_dependency_hash") != semantics[ch["number"] - 1]))
    invalidate_volume_reviews(project, first_changed)

    return project, {
        "find_text": old,
        "replace_text": new,
        "total_matches": total_matches,
        "affected_chapters": affected,
        "skipped_chapters": skipped,
        "skipped_count": len(skipped),
        "sync_names": bool(sync_names),
        "metadata_matches": metadata_matches,
    }
