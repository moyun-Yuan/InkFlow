"""Soft volume ranges and evidence-based boundaries for newly created serials."""

from review_scope import written_prefix_chapters

MODE = "flexible"
REVIEW = "serial_pacing_review"
MAX_CHAPTERS = 1000


def enabled(project):
    return project.get("pacing_mode") == MODE and project.get("work_type") != "short_story"


def running(project):
    return enabled(project) and not project.get("pacing_final_chapter")


def _initial_chapters(project):
    # Closing a volume changes chapter_count_override, never the word budget.
    size = project["chapter_size"]
    return (project["goal"] + size - 1) // size


def estimate(project):
    # Spec previews and saves both go through this function before rescaling volumes.
    override = project.get("chapter_count_override")
    if override and not running(project):
        return override
    initial = _initial_chapters(project)
    if running(project) and project.get("pacing_initial_chapters") != initial:
        recalculate_limits(project)
    return override or initial


def word_floor(project):
    import editorial_profiles as profiles

    channel_floor = profiles.CHANNEL_PROFILES[profiles.infer_channel(project)]["min_goal"]
    return max(channel_floor, project["goal"])


def written_words(chapters):
    from workbench import count

    return sum(count(c["body"]) for c in chapters)


def reachability(project, max_chapters):
    """Check a proposed cap against the normal serial band, without assuming oversize drafts."""
    from editorial_profiles import SERIAL_CHAPTER_BAND

    ceiling = SERIAL_CHAPTER_BAND[1]
    floor = word_floor(project)
    # Count occupied slots even after a gap. A queued outline is still writable.
    written = [c for c in project.get("chapters", ())
               if c.get("chapter_kind") != "extra" and (c.get("body") or "").strip()]
    words = written_words(written)
    last = max((c["number"] for c in written), default=0)
    remaining = max(0, max_chapters - len(written))
    possible = words + remaining * ceiling
    needed = (max(0, floor - words) + ceiling - 1) // ceiling
    return {"written_words": words, "remaining_chapters": remaining, "chapter_ceiling": ceiling,
            "max_reachable_words": possible, "word_floor": floor,
            "minimum_chapters": max(last, len(written) + needed),
            "reachable": last <= max_chapters and possible >= floor}


def recalculate_limits(project):
    """Refresh the spec baseline and allow only the extra slots needed to reach the floor."""
    from editorial_profiles import SERIAL_CHAPTER_BAND

    initial = _initial_chapters(project)
    cap = min(MAX_CHAPTERS, initial * 5 // 4)
    # If the unplanned slots alone suffice, avoid rescanning the manuscript.
    if (cap - len(project.get("chapters", ()))) * SERIAL_CHAPTER_BAND[1] < word_floor(project):
        check = reachability(project, cap)
        if not check["reachable"]:
            cap = check["minimum_chapters"]
            if cap > MAX_CHAPTERS:
                from llm_gateway import Problem

                raise Problem(f"按每章最多 {check['chapter_ceiling']:,} 字，达到自然完结最低字数"
                              f" {check['word_floor']:,} 字至少需要 {cap:,} 章，"
                              f"超过安全上限 {MAX_CHAPTERS:,} 章，请调整目标字数或已写篇幅。")
    if project.get("pacing_initial_chapters") != initial:
        project["pacing_initial_chapters"] = initial
    return cap


def limit(project):
    if "goal" in project and "chapter_size" in project:
        return recalculate_limits(project)
    return min(MAX_CHAPTERS, project["pacing_initial_chapters"] * 5 // 4)


def story_total(project, reference):
    # Before settlement, chapter QA must not treat the reference end as a finale.
    return limit(project) + 1 if running(project) else reference


def volumes(project):
    return (project.get("master_outline") or {}).get("volumes") or []


def active_index(project):
    return len(project.get("pacing_boundaries", ()))


def terminal_volume(project):
    return running(project) and active_index(project) == len(volumes(project)) - 1


def volume_at(project, number):
    rows = volumes(project)
    if running(project) and active_index(project) < len(rows):
        active = rows[active_index(project)]
        if number >= active["start"]:
            return active
    return next((v for v in rows if v["start"] <= number <= v["end"]), {})


def settled_end(project, number):
    if running(project):
        return any(row["end"] == number for row in volumes(project)[:active_index(project)])
    return any(row["end"] == number for row in volumes(project))


def minimum_span(volume):
    span = volume["end"] - volume["start"] + 1
    return min(20, (span * 7 + 9) // 10)


def remember_auto_title(chapter):
    """Snapshot the generated title after collision resolution, before any author edits."""
    if chapter.get("pacing_auto_outline"):
        chapter.setdefault("pacing_auto_title", chapter["title"])


def _disposable(chapter):
    import plot_integrity as plot

    return (not chapter["body"].strip() and chapter.get("status") == "draft"
            and not any(chapter.get(key) for key in (
                "publication", "prose_rules", "cast_manual", "proposed_edit", "plot_rejected",
                "split_outline", "author_locked", "outline_locked", "title_locked", "author_review",
                "manual_edit", "manually_edited", "author_edited", "title_edited", "outline_edited"))
            and "pacing_auto_title" in chapter and chapter["pacing_auto_title"] == chapter.get("title")
            and chapter.get("pacing_auto_outline") == plot.sig(chapter["outline"]))


def _shifted_ranges(rows, index, number):
    delta = number - rows[index]["end"]
    shifted = []
    cursor = number + 1
    for i, row in enumerate(rows[index + 1:], index + 1):
        # Keep the full shifted span where possible and reserve one chapter per later volume.
        end = min(row["end"] + delta, MAX_CHAPTERS - (len(rows) - i - 1))
        shifted.append((cursor, end))
        cursor = end + 1
    return shifted


def locked_milestone(node):
    from narrative_gate import chapter_windows

    return any(list(chapter_windows(node.get(key) or "")) for key in ("global_quote", "volume_quote"))


def _hard_nodes_fit(project, index, number, ranges):
    import narrative_gate as narrative
    from context_builder import VOLUME_DETAILS

    layout = project["master_outline"]
    if index == len(ranges) - 1 and any(
            last > number for key in ("throughline", "threads", "ending")
            for _, last in narrative.chapter_windows(layout.get(key, ""))):
        return False
    for row, (_, end) in zip(volumes(project)[index:], ranges[index:]):
        if any(last > end for key in ("arc", "outcome", *VOLUME_DETAILS)
               for _, last in narrative.chapter_windows(row.get(key, ""))):
            return False
    for milestone in narrative.contract(project).get("milestones", ()):
        if not locked_milestone(milestone):
            continue
        start, end = ranges[milestone["volume"] - 1]
        if not start <= milestone["chapter"] <= end:
            return False
    return True


def eligibility(project, number):
    rows = volumes(project)
    index = active_index(project)
    if not running(project) or index >= len(rows) or number < 1:
        return "", 0
    row = rows[index]
    chapters = written_prefix_chapters(project)
    if len(chapters) != number or number < row["start"]:
        return "", 0
    terminal = index == len(rows) - 1
    if not terminal and number < row["start"] + minimum_span(row) - 1:
        return "", 0
    # Reserve at least one slot per later volume, including when the cap was adjusted.
    if number + len(rows) - index - 1 > limit(project):
        return "", 0
    words = written_words(chapters)
    if terminal:
        anchored = {row.get("uid") for row in project.get("anchors", ())}
        if words < word_floor(project) or any(
                not _disposable(c) or c["uid"] in anchored for c in project["chapters"][number:]):
            return "", words
    ranges = [(v["start"], v["end"]) for v in rows[:index]] + [(row["start"], number)]
    ranges.extend(_shifted_ranges(rows, index, number))
    if _hard_nodes_fit(project, index, number, ranges):
        return ("finish" if terminal else "close_volume"), words
    return "", words


def apply_boundary(project, number, decision):
    """Settle the actual close, preserving the plan and chapter receipts already verified."""
    import narrative_gate as narrative
    import plot_integrity as plot

    if not decision or decision != eligibility(project, number)[0]:
        return False
    plan_current = narrative.current_plan(project)
    stale = set(plot.stale_chapters(project, number))
    index = active_index(project)
    rows = volumes(project)
    ranges = _shifted_ranges(rows, index, number)
    rows[index]["end"] = number
    for row, (start, end) in zip(rows[index + 1:], ranges):
        row.update(start=start, end=end)
    project.setdefault("pacing_boundaries", []).append(project["chapters"][number - 1]["uid"])
    project["chapter_count_override"] = rows[-1]["end"]
    if decision == "finish":
        del project["chapters"][number:]
        project.update(pacing_final_chapter=number, is_completed=True)
    if plan_current:
        audit = project["plan_audit"]
        for node in audit["contract"].get("milestones", ()):
            if node["chapter"] > number and not locked_milestone(node):
                row = rows[node["volume"] - 1]
                node["chapter"] = min(row["end"], max(row["start"], node["chapter"]))
        audit["fingerprint"] = narrative.source_hash(project)
    for chapter, dependency in zip(project["chapters"][:number], plot.iter_dependency_hashes(project, number)):
        n = chapter["number"]
        receipt = plot.body_receipt(chapter)
        if receipt and n not in stale:
            receipt.update(plan_hash=plot.plan_hash(project, n), plan_content_hash=plot.plan_content_hash(project, n),
                           dependency_hash=dependency)
    return True


def clear_next_auto_outline(project, number):
    """The other outline in the rolling pair must be planned for the new volume."""
    pending = project["chapters"][number:]
    if not pending or not _disposable(pending[0]) or any(
            row.get("uid")==pending[0]["uid"] for row in project.get("anchors", ())):
        return False
    chapter = pending[0]
    for key in ("serial_generated_outline", "serial_capacity_overload", "serial_capacity_checked",
                "serial_pair_previous", "pacing_auto_outline", "pacing_auto_title", "pacing_close_candidate"):
        chapter.pop(key, None)
    chapter.update(outline="", pacing_replan=True, pacing_replan_title=chapter["title"])
    return True


def needs_new_title(project, chapter):
    """An author rename between clearing and refilling the outline takes priority."""
    return (running(project) and chapter.get("pacing_replan") and not chapter.get("title_locked")
            and chapter.get("pacing_replan_title", chapter.get("title")) == chapter.get("title"))


def prompt_tail(project, action, number):
    if not running(project):
        return ""
    if action in {"master_outline", "complete_master"}:
        return (f"\n【弹性连载】全书正文至少 {word_floor(project):,} 个非空白字符，按此安排体量和卷数。start/end 为连续的参考章次。"
                "每卷按约 20–35 章的体量安排，实际随情节调整。outcome 写出本卷必须兑现的目标及可确认的结果。"
                "未获作者锁定的节点用事件先后、卷次或卷内阶段表达。")
    if action not in {"outline", "fill_outline", "redraft_outline", "write", "redraft", "serial_stage_review"}:
        return ""
    if action == "outline":
        number = len(project["chapters"]) + 1
    elif action == "serial_stage_review":
        number = len(written_prefix_chapters(project)) + 1
    row = volume_at(project, number)
    if not row:
        return ""
    terminal = terminal_volume(project)
    limit_text = f"全书正文至少 {word_floor(project):,} 个非空白字符，最多 {limit(project)} 章。"
    tail = (f"\n【弹性连载 · 本批节奏】当前为「{row['title']}」，参考第 {row['start']}–{row['end']} 章。"
            f"本卷核心兑现目标：{row['outcome']}。{limit_text}"
                 "前述卷终章、节拍位置和预计终章均按本段的软性章次解释。冲突具备兑现条件就写完整结果，"
            "高潮未写完就自然顺延，避免重复事件和过场凑章。已明确锁定的节点仍按作者安排。")
    if terminal:
        from editorial_profiles import SERIAL_CHAPTER_BAND

        written = written_words(written_prefix_chapters(project))
        missing = max(0, word_floor(project) - written)
        ceiling = SERIAL_CHAPTER_BAND[1]
        tail += (f"本卷是终卷，现有连续正文 {written:,} 字，距完结字数线还差 {missing:,} 字。"
                 "根据已写篇幅及余下因果安排最后的对抗和人物去向。"
                 "字数线和核心结局均可兑现时，用已发生的结果收场，避免另开危机或强留追读钩子。")
        if missing > ceiling:
            tail += (f"至少还需 {(missing + ceiling - 1) // ceiling} 章。本章不可写大结局，"
                     "把未兑现的选择、代价、交接和回报分步写实，保留最终落点。")
        elif missing:
            tail += "只有累计正文满足字数线才能落终局。单章篇幅不足时把必要的兑现顺延到下一章。"
    else:
        tail += (f"卷末复核最早在本卷写满 {minimum_span(row)} 章后进行。"
                 "本卷冲突完成后由阶段复核确认切卷，终局保留给终卷。")
    if action == "outline":
        tail += ("切卷或完结预计能在本批自然收束时，在 JSON 顶层加 pacing_close_chapter，"
                 "填写完成收束的那一章的章号，无法确定则填 null。先完成当前卷的兑现，阶段复核会用实际正文判断。")
    if action == "fill_outline" and project["chapters"][number - 1].get("pacing_replan"):
        tail += "本章是切卷后的第一章。按新卷章纲填写 JSON 的 title 字段，给出与当章事件对应的章名。"
    return tail
