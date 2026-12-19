"""Plan and preview an atomic chapter insertion for an oversized draft."""
from __future__ import annotations

from copy import deepcopy
import re

import narrative_gate as narrative
import plot_integrity as plot
from editor_tools import chapter_title_key


VERSION = 2
CHAPTER_NUMBER = r"[\d〇零一二两三四五六七八九十百千]+"
CHAPTER_SEPARATOR = r"(?:至|到|[-－–—~～])"
CHAPTER_REF = re.compile(
    rf"第\s*(?P<single>{CHAPTER_NUMBER})\s*章(?!\s*{CHAPTER_SEPARATOR}\s*(?:第\s*)?{CHAPTER_NUMBER}\s*章)"
    rf"|(?P<first>第\s*{CHAPTER_NUMBER}|(?<!\d)\d+)\s*章?\s*(?P<dash>{CHAPTER_SEPARATOR})"
    rf"\s*(?:第\s*)?(?P<last>{CHAPTER_NUMBER})\s*章"
)
BARE_CHAPTER_TARGET = re.compile(r"(?<![第\d])(\d+)\s*章(?=\s*[：:=为写到约\s]*\d[\d,，]+\s*字)")
CHINESE_DIGITS = {digit: value for value, digit in enumerate("零一二三四五六七八九")} | {"〇":0,"两":2}
CHINESE_UNITS = {"十":10,"百":100,"千":1000}


def scene_boundary(body, minimums, maximum, target, *, threshold=None):
    """Return two complete pieces of the original body, if both fit."""
    words = sum(not char.isspace() for char in body)
    if words <= (maximum if threshold is None else threshold) or not sum(minimums) <= words <= 2 * maximum:
        return None
    candidates = []
    left_words = 0
    open_quotes = 0
    previous_end = 0
    for boundary in re.finditer(r"\r?\n", body):
        line = body[previous_end:boundary.start()].rstrip()
        previous_end = boundary.end()
        left_words += sum(not char.isspace() for char in line)
        open_quotes += line.count("“") + line.count("「") + line.count("『")
        open_quotes -= line.count("”") + line.count("」") + line.count("』")
        if not (minimums[0] <= left_words <= maximum and minimums[1] <= words - left_words <= maximum):
            continue
        if open_quotes or not re.search(r"[。！？!?…][’”」』】）)]*$", line):
            continue
        balanced = abs(2 * left_words - words) <= words / 5
        candidates.append((not balanced, abs(left_words - target), boundary.start(), boundary.end()))
    if not candidates:
        return None
    _, _, start, end = min(candidates)
    return body[:start].rstrip(), body[end:].lstrip()


def slot_basis(project, number, *, serial=False):
    """Fingerprint all inputs needed to insert a new chapter safely."""
    chapters = project["chapters"]
    # Never mechanically split the Golden Three opening chapters into （上）/（下）.
    if (number <= 3 and not serial) or not 1 <= number <= len(chapters) or narrative.total(project) >= 1000:
        return None
    splits=project.get("chapter_splits", [])
    if not serial and len(splits)>=max(1,(narrative.total(project)-len(splits))//40):
        return None
    inserted={row.get("new_uid") for row in splits}
    for volume in (project.get("master_outline") or {}).get("volumes", []):
        if volume["start"]<=number<=volume["end"]:
            used=sum(row["uid"] in inserted for row in chapters[volume["start"]-1:volume["end"]])
            if not serial and used>=max(1,(volume["end"]-volume["start"]+1-used)//30):
                return None
            break
    current = chapters[number - 1]
    if current.get("status") == "final" or (current.get("proposed_edit") or {}).get("action") not in {None, "oversize"}:
        return None
    if current["body"].strip() or not current["outline"].strip() or project.get("master_outline_review"):
        return None
    # Published chapter numbers may already be used outside this book.
    if any((chapter.get("publication") or {}).get("state", "pending") != "pending"
           for chapter in chapters[number-1:]):
        return None
    if serial and any(chapter.get("status")=="final" for chapter in chapters[number:]):
        return None
    if (not narrative.current_plan(project) or plot.stale_chapters(project, number-1)
            or not all(chapter["body"].strip() for chapter in chapters[:number-1])):
        return None
    return plot.sig(plot.packed({
        "version": VERSION,
        "plan": plot.plan_hash(project, number),
        "prefix": plot.dependency_hash(project, number),
        "chapters": [{key: chapter.get(key) for key in ("uid", "number", "title", "status",
            "outline", "publication")} | {"body": plot.sig(chapter["body"])} for chapter in chapters],
        "foreshadow": project.get("foreshadow", []),
    }))


def _after(value, number, *, include=False):
    return value + 1 if type(value) is int and (value > number or include and value == number) else value


def _number(text):
    if text.isdecimal():
        return int(text)
    if not any(char in CHINESE_UNITS for char in text):
        return int("".join(str(CHINESE_DIGITS.get(char, char)) for char in text))
    place, value = 0, 0
    for char in text:
        if char in CHINESE_UNITS:
            value += (place or 1) * CHINESE_UNITS[char]
            place = 0
        else:
            place = 10*place + int(CHINESE_DIGITS.get(char, char))
    return value + place


def shift_references(text, number, *, spread=False):
    """Shift explicit chapter references without changing the scene's text."""
    def new_reference(match):
        if match["single"]:
            old = _number(match["single"])
            if old > number:
                return f"第{old+1}章"
            if old == number and spread:
                return f"第{old}–{old+1}章"
            return match[0]
        first = _number(match["first"].removeprefix("第").strip())
        last = _number(match["last"])
        if last < number or first > last:
            return match[0]
        label = "第" if match["first"].startswith("第") else ""
        return f"{label}{_after(first, number)}{match['dash']}{_after(last, number, include=True)}章"

    return CHAPTER_REF.sub(new_reference, text)


def shift_task_notes(notes, number):
    # An explicit word target may use a bare chapter number such as "7章约2000字".
    notes = re.sub(r"第\s+(?=\d+\s*章)", "第", notes)
    notes = BARE_CHAPTER_TARGET.sub(lambda m: f"{_after(int(m[1]), number)}章", notes)
    return shift_references(notes, number)


def _renumber(row, number, *, after=(), including=(), text=()):
    result = dict(row)
    for key in after + including:
        if key in result:
            result[key] = _after(row[key], number, include=key in including)
    for key in text:
        if isinstance(result.get(key), str):
            result[key] = shift_references(row[key], number, spread=True)
    return result


def _shift_plan(project, trial, number):
    original = project["master_outline"]
    trial["master_outline"] = _renumber(original, number, text=("throughline", "threads", "ending"))
    trial["master_outline"]["volumes"] = [
        _renumber(volume, number, after=("start",), including=("end",), text=("arc", "outcome", "budget"))
        for volume in original["volumes"]
    ]
    original_audit = project["plan_audit"]
    original_contract = original_audit["contract"]
    milestones = []
    for old in original_contract["milestones"]:
        row = _renumber(old, number, including=("chapter", "chapter_adjusted_from"),
                        text=("description", "global_quote", "volume_quote", "volume_excerpt"))
        milestones.append(row)
    contract = original_contract | {"milestones": milestones, "promises": [
        _renumber(promise, number, including=("due",), text=("description",))
        for promise in original_contract["promises"]
    ]}
    trial["plan_audit"] = narrative.validate_plan(trial,
        _renumber(original_audit, number, text=("report",)) | {"contract": contract})
    if not narrative.current_plan(trial):
        raise ValueError("调整后的总纲章次与原有剧情节点未能对齐。")
    if original_audit.get("scheduling_notes"):
        trial["plan_audit"]["scheduling_notes"] = [
            _renumber(row, number, including=("chapter",), text=("reason",))
            for row in original_audit["scheduling_notes"]
        ]


def _rebase_prefix(trial, number):
    for previous in trial["chapters"][:number-1]:
        position = previous["number"]
        audit = plot.body_receipt(previous)
        if previous.get("legacy_frozen") and not audit:
            continue
        threads = [_renumber(row, number, including=("due",), text=("desc",)) for row in audit.get("threads", [])]
        previous["plot_audit"] = audit | {
            "threads": threads,
            "plan_hash": plot.plan_hash(trial, position),
            "plan_content_hash": plot.plan_content_hash(trial, position),
            "semantic_dependency_hash": plot.semantic_dependency_hash(trial, position),
            "dependency_hash": plot.dependency_hash(trial, position),
        }
        if "facts" in audit:
            previous["continuity"] = plot.memory_text(previous["plot_audit"])


def effective_outline(chapter):
    """Use shifted references during writing and retain the original outline on disk."""
    original = chapter.get("outline", "")
    remapped = chapter.get("split_outline")
    if (isinstance(remapped, dict) and isinstance(remapped.get("text"), str)
            and remapped.get("source") == plot.sig(original) and remapped.get("number") == chapter["number"]):
        return remapped["text"]
    return original


def _paired_title(base, suffix, used):
    clean = re.sub(r"[（(]\s*[上中下]\d*\s*[）)]\s*$", "", (base or "").strip())[:100] or "剧情转折"
    # Never output mechanical （上）/（下） suffixes on Fanqie chapters.
    if suffix == "上":
        title = clean
        extras = ("起势", "初锋", "开局", "暗涌")
    else:
        extras = ("变局", "余波", "破局", "收网", "续锋")
        title = f"{clean}·{extras[0]}"
    idx = 0
    while chapter_title_key(title) in used:
        tag = extras[idx] if idx < len(extras) else f"新章{idx + 1}"
        title = f"{clean}·{tag}"
        idx += 1
    used.add(chapter_title_key(title))
    return title


def insert(project, number, uid):
    """Make a provisional project with two chapter slots; persistence is the caller's job."""
    from workbench import chapter, outline_issue

    trial = project | {"chapters": deepcopy(project["chapters"]),
                       "chapter_count_override": narrative.total(project) + 1}
    first = trial["chapters"][number-1]
    following = trial["chapters"][number:]
    original_title = first["title"]
    original_outline = shift_references(effective_outline(first), number, spread=True)
    used = {chapter_title_key(row["title"]) for row in trial["chapters"] if row is not first}
    first["title"] = _paired_title(original_title, "上", used)
    first["outline"] = "原章纲的前半场。按正文呈现冲突的起点、行动与下一步压力，将原定结果留给续章。\n" + original_outline
    first.pop("split_outline", None)
    second = chapter(number+1, _paired_title(original_title, "下", used),
                     "承接上章行动，在本章完成原章纲尚未兑现的冲突、选择和结果。\n" + original_outline)
    second["uid"] = uid
    if first.get("scene_type"):
        second["scene_type"] = first["scene_type"]
    if "prose_rules" in first:
        second["prose_rules"] = first["prose_rules"]
    if "cast_manual" in first:
        second["cast_manual"] = first.pop("cast_manual")
    for row in following:
        shifted = shift_references(effective_outline(row), number, spread=True)
        row["number"] += 1
        if shifted != row["outline"]:
            row["split_outline"] = {"source":plot.sig(row["outline"]),"number":row["number"],"text":shifted}
        else:
            row.pop("split_outline",None)
    trial["chapters"].insert(number, second)
    _shift_plan(project, trial, number)
    if issue := outline_issue(trial):
        raise ValueError(issue)
    trial["foreshadow"] = [_renumber(row, number, after=("planted",), including=("due",), text=("desc",))
                          for row in project.get("foreshadow", [])]
    _rebase_prefix(trial, number)
    trial["chapter_splits"] = [*project.get("chapter_splits", []),
                               {"source_uid": first["uid"], "new_uid": uid, "split_at": number}]
    return trial


def shift_queue(steps, number, total, chapter_actions, full_batch_size):
    full_batches = iter(range(1, total+1, full_batch_size) if full_batch_size else ())
    shifted = []
    for step in steps:
        if step["kind"] == "full_submission_scan":
            if start := next(full_batches, None):
                shifted.append({"kind": "full_submission_scan", "value": start})
        elif step["kind"] == "full_submission_finish":
            shifted.extend({"kind": "full_submission_scan", "value": start} for start in full_batches)
            shifted.append(step)
        elif step["kind"] == "outline":
            shifted.append(step | {"start": _after(step["start"], number)})
        elif step["kind"] in chapter_actions or step["kind"]=="serial_stage_review":
            shifted.append(step | {"value": _after(step["value"], number,
                                                   include=step["kind"] == "ending_audit")})
        else:
            shifted.append(step)
    return shifted


def describe_piece(project, number, result):
    """Record a split scene's metadata using its accepted audit and original prose."""
    from editorial_profiles import clean_fanqie_title, title_issues

    current=project["chapters"][number-1]
    audit=result["plot_audit"]
    occupied={chapter_title_key(row["title"]) for row in project["chapters"] if row is not current}
    candidates=[audit.get("suggested_title", "")]
    for sentence in plot.evidence_spans(result["body"]).values():
        phrase=re.sub(r"[^\w\u4e00-\u9fff]", "", sentence)
        candidates.extend([phrase[:12],phrase[-12:]])
    for raw in candidates:
        title=clean_fanqie_title(raw)
        if 4<=len(title)<=15 and not title_issues(title) and chapter_title_key(title) not in occupied:
            current["title"]=title
            break
    current["outline"]=(audit["summary"]+"\n"+audit["progress"])[:1000]
    audit.update(plan_hash=plot.plan_hash(project,number),plan_content_hash=plot.plan_content_hash(project,number),
                 dependency_hash=plot.dependency_hash(project,number),
                 semantic_dependency_hash=plot.semantic_dependency_hash(project,number))
