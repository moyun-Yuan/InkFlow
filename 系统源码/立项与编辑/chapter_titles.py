"""Title advice rides on the existing story audit. No model calls or plot decisions here."""
import re
import unicodedata

from creative_direction import CHAPTER_TITLE_GUIDANCE


def eligible(chapter):
    """A saved manuscript, a manual name or unknown provenance always wins."""
    title = chapter.get("title")
    seed = chapter.get("generated_title", chapter.get("pacing_auto_title"))
    return bool(title and seed == title and not (chapter.get("body") or "").strip()
                and chapter.get("status", "draft") == "draft"
                and not any(chapter.get(k) for k in (
                    "title_locked", "author_locked", "outline_locked", "author_review",
                    "manual_title", "split_outline", "title_edited", "manually_edited"))
                and (chapter.get("publication") or {}).get("state") != "published")


def mark_manual(chapter):
    chapter.pop("generated_title", None)
    chapter["manual_title"] = True


def style_context(project, chapter=None):
    from chapter_length import chapter_length_notes
    result = {k:project[k] for k in ("genre", "channel", "writing_style") if project.get(k)}
    hints = []
    for source in (project, chapter or {}):
        guidance = (source.get("prose_rules") or {}).get("guidance", "")
        hints.extend(chapter_length_notes(s.strip(), target=None)[:180] for s in re.split(r"[。\n]", str(guidance))
                     if re.search(r"章名|章节名|章节标题|起名|取名", s))
    if hints:
        result["作者章名偏好"] = hints[-4:]
    return result


def review_instructions(project, chapter, material, shape):
    if not eligible(chapter):
        return ""
    number = chapter["number"]
    previous = project["chapters"][max(0, number - 11):number - 1]
    material["近期章名（仅参考风格）"] = [c.get("title", "") for c in previous]
    material["章名风格"] = style_context(project, chapter)
    shape.update(suggested_title="通常留空，确需改名才填新章名",
                 title_reason="留空或 mismatch / spoiler / template / vague",
                 title_ref="建议所依据的本章原文编号 B…，保留原名时留空")
    return ("\n【暂定章名复核】先独立完成全部剧情验收。以实际正文复核暂定章名，合适就保留，"
            "只有明显不符(mismatch)、剧透(spoiler)、机械套用近期模板(template)或过于空泛(vague)时，"
            "才同时填写 suggested_title、title_reason、title_ref。引用台词必须是原话。"
            "章名问题单独给建议，不列为剧情缺陷，不改正文迎合章名，不影响任何剧情检查。" + CHAPTER_TITLE_GUIDANCE)


def _valid(project, chapter, title):
    from editor_tools import chapter_title_key
    if not isinstance(title, str) or not 1 <= len(title) <= 24:
        return False
    normalized = unicodedata.normalize("NFKC", title)
    if not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9!?、,.:·“”‘’「」『』 ]+", normalized):
        return False
    if re.search(r"第\s*[〇零一二三四五六七八九十百千万两\d]+\s*[章节回卷]|^[0-9]+[\s、:]|"
                 r"[上中下][篇部集]$|^(?:不改|保留|原名|原标题|无|暂无|无需|不变|建议|章名|同上|null|none|大结局|终章|全文完)$|"
                 r"^(?:保留|沿用|不改|无需|建议改|标题[:：]|章名[:：])", normalized, re.I):
        return False
    key = chapter_title_key(title)
    return bool(key and not key.isdigit()
                and all(key != chapter_title_key(c.get("title", "")) for c in project["chapters"]))


def advice(project, chapter, value, spans):
    if not eligible(chapter):
        return None
    reason, ref = value.get("title_reason"), value.get("title_ref")
    name = value.get("suggested_title")
    if reason not in ("mismatch", "spoiler", "template", "vague") or not isinstance(ref, str):
        return None
    quote = spans.get(ref.strip())
    if not quote or not isinstance(name, str) or not _valid(project, chapter, name.strip()):
        return None
    return {"previous": chapter["title"], "title": name.strip(), "reason": reason, "quote": quote}


def apply_after_pass(project, chapter, result):
    """Recheck against the current catalogue, not the snapshot used for the request."""
    import plot_integrity as plot
    receipt = result.get("plot_audit") or {}
    proposal = receipt.get("title_advice")
    body = result.get("body") or ""
    if (not isinstance(proposal, dict) or not eligible(chapter) or not body or "title" in result
            or receipt.get("passed") is not True or receipt.get("body_hash") != plot.sig(body)
            or chapter["title"] != proposal.get("previous")
            or not isinstance(proposal.get("quote"), str) or not proposal["quote"] or proposal["quote"] not in body
            or not _valid(project, chapter, proposal.get("title"))):
        return False
    chapter["title_before_review"] = chapter["title"]
    chapter["title"] = proposal["title"]
    chapter["generated_title"] = chapter["title"]
    return True
