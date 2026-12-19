"""Deterministic manuscript editing and platform packaging."""
import csv
import io
from functools import partial
from itertools import accumulate
import re
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from editorial_profiles import canonical_blurb

PUBLICATION_STATES = {"pending": "未传", "uploaded": "已上传草稿", "review": "审核中",
                      "published": "已发", "rejected": "打回"}
DOCX_LIMIT = 5_000_000
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
ET.register_namespace("w", W)
_CHAPTER_PREFIX = re.compile(r"^第\s*[0-9〇零一二三四五六七八九十百千万两]+\s*[章节回]\s*[.、:：-]?\s*")
_ENDING_SUFFIX = re.compile(r"\(\s*(?:大结局|终章|结局|全文完|完)\s*\)$")


def length_band(target):
    return (target * 4 + 4) // 5, target * 6 // 5


def split_points(body, target, measure):
    """Choose from actual scene/paragraph boundaries first, then sentence endings."""
    total = measure(body)
    if total < 2:
        return []
    desired = min(target, total // 2)
    offsets = [m.end() for m in re.finditer(r"\S(?:[^\S\n]*\n)+", body)]
    sentences = [m.end() for m in re.finditer(r'[。！？!?](?:[”’」』])?', body)]
    prefix = list(accumulate((not c.isspace() for c in body),initial=0))
    suitable = [x for x in offsets if 0 < prefix[x] < total]
    closeness = lambda x: abs(prefix[x] - desired)
    if not suitable or min(map(closeness,suitable)) > max(40, desired // 4):
        suitable = sorted(set(suitable + [x for x in sentences if 0 < prefix[x] < total]))
    return sorted(suitable, key=closeness)[:8]


def _norm(line):
    return re.sub(r"[\W_]+", "", line or "")


def chapter_title_key(title):
    """Compare titles independently of chapter numbering and completion labels."""
    clean = unicodedata.normalize("NFKC", title or "").strip().casefold()
    clean = _CHAPTER_PREFIX.sub("", clean)
    return _norm(_ENDING_SUFFIX.sub("", clean).strip() or clean)


def ending_title(title):
    clean = (title or "").strip()
    visible = unicodedata.normalize("NFKC", clean)
    if (visible in {"大结局", "终章", "结局", "全文完", "完"} or
            _ENDING_SUFFIX.search(visible) or re.match(r"^(?:大结局|终章)\s*[:：]", visible)):
        return clean
    return f"{clean or '终章'}（大结局）"


def chapter_locked(chapter):
    """Shared publication/final lock for deterministic edits."""
    return (chapter.get("status") == "final"
            or (chapter.get("publication") or {}).get("state") == "published")


def _duplicate_group(kind, rows):
    # Keep locked copies first, even if a draft occurred earlier. The full
    # conflict must remain visible to submission checks when every copy is locked.
    locked, editable = [], []
    for number, (ch, _) in rows.items():
        (locked if chapter_locked(ch) else editable).append(number)
    keep = locked[0] if locked else editable[0]
    drop = editable + locked[1:] if locked else editable[1:]
    return {"kind": kind, "chapters": list(rows), "keep": keep,
            "drop": drop, "text": rows[keep][1], "skipped_locked": locked}


def chapter_title_conflicts(chapters):
    groups = {}
    for ch in chapters:
        key = chapter_title_key(ch.get("title", ""))
        if key:
            groups.setdefault(key, {})[ch["number"]] = (ch, ch["title"])
    return [_duplicate_group("title", rows) for rows in groups.values() if len(rows) > 1]


def fix_duplicate_titles(chapters, suggestions=None):
    """One-click report. Only actual changes belong in the desktop change list."""
    conflicts = chapter_title_conflicts(chapters)
    targets = [n for group in conflicts for n in group["drop"]]
    skipped = sorted(n for group in conflicts for n in group["skipped_locked"])
    return {"changes": retitle_generated_chapters(chapters, targets, suggestions),
            "skipped_locked": skipped}


def generated_title_collisions(chapters, generated):
    """Prefer existing titles and then the earliest new title for a duplicate."""
    numbers = set(generated).difference(ch["number"] for ch in chapters if chapter_locked(ch))
    used = {chapter_title_key(ch.get("title")) for ch in chapters if ch["number"] not in numbers}
    collisions = []
    for ch in chapters:
        if ch["number"] not in numbers:
            continue
        key = chapter_title_key(ch.get("title"))
        if not key or key in used:
            collisions.append(ch)
        else:
            used.add(key)
    return collisions


def _scene_names(ch):
    for text in (ch.get("outline", ""), ch.get("body", "")):
        for phrase in re.split(r"[。！？!?；;，,：:\n]", (text or "")[:1800]):
            phrase = re.sub(r"^[\s【】\[\]《》“”「」*\-]+", "", phrase).strip()
            phrase = _CHAPTER_PREFIX.sub("", phrase)
            if len(phrase) >= 4 and phrase not in {"本章章纲", "核心冲突", "本章目标", "实际兑现", "主要人物"}:
                yield phrase[:14].rstrip(" 】」”》")


def retitle_generated_chapters(chapters, generated, suggestions=None):
    """Fix selected generated names without touching any preexisting author titles."""
    generated = set(generated)
    if not generated:
        return []
    collisions = generated_title_collisions(chapters, generated)
    change = {ch["number"] for ch in collisions}
    used = {chapter_title_key(ch.get("title")) for ch in chapters if ch["number"] not in change}
    changes = []
    for ch in collisions:
        number = ch["number"]
        suggestion = (suggestions or {}).get(number)
        proposed = suggestion.strip() if isinstance(suggestion,str) else ""
        if not (2 <= len(proposed) <= 22 and not re.search(r"[\r\n]", proposed)
                and not _CHAPTER_PREFIX.match(proposed)):
            proposed = ""
        previous = ch.get("title", "")
        for candidate in [proposed, *_scene_names(ch)]:
            if (key := chapter_title_key(candidate)) and key not in used:
                break
        else:
            base = _CHAPTER_PREFIX.sub("", unicodedata.normalize("NFKC", previous).strip())
            base = (_ENDING_SUFFIX.sub("",base).strip() or "故事推进")[:82]
            candidate = f"{base} · 第{number}章"
            serial = 2
            while chapter_title_key(candidate) in used:
                candidate = f"{base} · 第{number}章-{serial}"
                serial += 1
        if ending_title(previous) == previous and previous:
            candidate = ending_title(candidate)
        if ch.get("generated_title") == previous:
            ch["generated_title"] = candidate
        ch["title"] = candidate
        used.add(chapter_title_key(candidate))
        changes.append({"number": number, "previous_title": previous, "title": candidate})
    # The engine also passes a one-shot generator after a partial outline commit.
    # Snapshot the assigned title even if no collision needed a rename.
    for ch in chapters:
        if ch["number"] in generated and ch.get("pacing_auto_outline") and not chapter_locked(ch):
            import serial_pacing
            serial_pacing.remember_auto_title(ch)
    return changes


def _paragraphs(text):
    for row in (text or "").splitlines():
        row = row.strip()
        if row:
            yield row


def duplicate_findings(chapters, minimum=28):
    """Repeated chapter titles and repeated paragraphs, with the exact text to fix."""
    findings = chapter_title_conflicts(chapters)
    index = {}
    for c in chapters:
        for row in _paragraphs(c.get("body", "")):
            key = _norm(row)
            if len(key) >= minimum:
                index.setdefault(key, []).append((c, row))
    for matches in index.values():
        if len(matches) < 2:
            continue
        rows = {}
        for c, row in matches:
            rows.setdefault(c["number"], (c, row[:120]))
        if len(rows) > 1:
            findings.append(_duplicate_group("para", dict(sorted(rows.items()))))
    findings.sort(key=lambda f: (f["kind"] != "title", f["chapters"][0]))
    return findings


def drop_paragraph(body, text):
    """Remove every paragraph whose normalised form equals the given text."""
    target = _norm(text)
    kept, removed = [], 0
    for row in (body or "").splitlines():
        if _norm(row) == target:
            removed += 1
            continue
        kept.append(row)
    return "\n".join(kept).strip("\n"), removed


def chapter_number_notes(chapters, selected):
    """Evidence-only local checks; narrative order and knowledge need author review."""
    def samples(text):
        for row in text.splitlines():
            row = row.strip()
            key = re.sub(r"[\W_]+", "", row)
            if len(key) >= 28:
                yield key, row

    found = []
    for i, c in enumerate(chapters):
        if selected and c["number"] not in selected:
            continue
        body = c["body"]
        issues = []
        for match in list(re.finditer(r"(?m)^\s*第[ \u3000]*[0-9０-９]{1,4}[ \u3000]*[日天](?!下)", body))[:3]:
            issues.append("流水日序：「" + body[match.start():match.start()+27].strip().split("\n")[0] + "」")
        for match in list(re.finditer(r"(?m)^\s*第\s*[0-9]+\s*章[ \t]+[^\n]+$", body))[:3]:
            issues.append("正文夹带旧章号：「" + match.group().strip()[:55] + "」")
        own = dict(samples(body))
        if i + 1 < len(chapters):
            other = chapters[i+1]
            same = [raw for key, raw in samples(other["body"]) if key in own]
            if same:
                issues.append(f"和第 {other['number']} 章有 {len(same)} 段相同：「{same[0][:65]}」")
        if issues:
            found.append(f"第 {c['number']} 章 {c['title']}\n" + "\n".join("• "+x for x in issues))
    return "\n\n".join(found)


def _w(tag):
    return f"{{{W}}}{tag}"


def _docx_paragraph(body, value, heading=False, page_break_before=False):
    p = ET.SubElement(body, _w("p"))
    if heading or page_break_before:
        props = ET.SubElement(p, _w("pPr"))
        if heading:
            ET.SubElement(props, _w("pStyle"), {_w("val"): "Heading1"})
            ET.SubElement(props, _w("outlineLvl"), {_w("val"): "0"})
        if page_break_before:
            ET.SubElement(props, _w("pageBreakBefore"))
    r = ET.SubElement(p, _w("r"))
    t = ET.SubElement(r, _w("t"), {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
    t.text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", value)


def _package_docx(document):
    styles = ET.Element(_w("styles"))
    normal = ET.SubElement(styles, _w("style"), {_w("type"): "paragraph", _w("default"): "1", _w("styleId"): "Normal"})
    ET.SubElement(normal, _w("name"), {_w("val"): "Normal"})
    h = ET.SubElement(styles, _w("style"), {_w("type"): "paragraph", _w("styleId"): "Heading1"})
    for tag, value in (("name", "heading 1"), ("basedOn", "Normal"), ("next", "Normal")):
        ET.SubElement(h, _w(tag), {_w("val"): value})
    hp = ET.SubElement(h, _w("pPr"))
    ET.SubElement(hp, _w("keepNext"))
    ET.SubElement(hp, _w("outlineLvl"), {_w("val"): "0"})
    rb = ET.SubElement(h, _w("rPr"))
    ET.SubElement(rb, _w("b"))
    ET.SubElement(rb, _w("sz"), {_w("val"): "30"})
    types = ("<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'>"
             "<Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/>"
             "<Default Extension='xml' ContentType='application/xml'/>"
             "<Override PartName='/word/document.xml' ContentType='application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'/>"
             "<Override PartName='/word/styles.xml' ContentType='application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml'/></Types>")
    def relationship(target, kind):
        root = "http://schemas.openxmlformats.org"
        return (f"<Relationships xmlns='{root}/package/2006/relationships'>"
                f"<Relationship Id='rId1' Type='{root}/officeDocument/2006/relationships/{kind}' Target='{target}'/>"
                "</Relationships>")
    buf = io.BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", relationship("word/document.xml", "officeDocument"))
        z.writestr("word/_rels/document.xml.rels", relationship("styles.xml", "styles"))
        z.writestr("word/document.xml", ET.tostring(document, encoding="utf-8", xml_declaration=True))
        z.writestr("word/styles.xml", ET.tostring(styles, encoding="utf-8", xml_declaration=True))
    return buf.getvalue()


def upload_docx(rows, *, article_title=None):
    document = ET.Element(_w("document"))
    body = ET.SubElement(document, _w("body"))
    paragraph = partial(_docx_paragraph, body)
    if article_title is not None:
        paragraph(article_title, True)
    for row in rows:
        prefix = f"第{row['number']}章"
        title = str(row.get("title") or "").strip()
        heading = prefix if (not title or title == prefix) else f"{prefix} {title}"
        if article_title is None:
            paragraph(heading, True)
        for line in row["body"].splitlines():
            paragraph(line)
    return _package_docx(document)


def upload_documents(rows):
    if not rows:
        return
    data = upload_docx(rows)
    if len(data) <= DOCX_LIMIT:
        yield rows[0]["number"], rows[-1]["number"], data
    else:
        center = len(rows) // 2
        if not center:
            raise ValueError("有一章单独超过 5 MB，建议先拆章。")
        yield from upload_documents(rows[:center])
        yield from upload_documents(rows[center:])


def qimao_trial_docx(project, rows, *, pure_body=False):
    """Build Qimao 20k internal submission combined DOCX (Info Card + Character Bios + 4-Stage Outline + Page Break + Opening 20k Prose) or pure body DOCX."""
    if pure_body:
        return upload_docx(rows)
    document = ET.Element(_w("document"))
    body = ET.SubElement(document, _w("body"))

    def paragraph(value, heading=False, page_break_before=False):
        _docx_paragraph(body, str(value or ""), heading, page_break_before)

    title = str(project.get("title") or "未命名作品").strip()
    channel = str(project.get("channel") or "女频").strip()
    genre = str(project.get("genre") or "原创小说").strip()
    goal = int(project.get("goal") or (800000 if channel == "女频" else 1000000))
    launch = project.get("launch") or {}
    blurb = canonical_blurb(project)
    hook = str(launch.get("hook") or (project.get("bible") or {}).get("premise") or "").strip()
    bible = project.get("bible") or {}
    master = project.get("master_outline") or {}
    volumes = list(master.get("volumes") or [])
    total_words = sum(sum(not c.isspace() for c in (r.get("body") or "")) for r in rows)

    paragraph(f"《{title}》内投送审稿（开篇 {len(rows)} 章 / {total_words:,} 字）", heading=True)
    paragraph("一、作品基本信息", heading=True)
    paragraph(f"【作品名称】《{title}》")
    paragraph(f"【目标频道与题材】{channel} · {genre}")
    paragraph(f"【预计连载篇幅】约 {goal:,} 字（长篇连载商业结构）")
    if hook:
        paragraph(f"【一句话核心卖点】{hook}")
    if blurb:
        paragraph("【作品简介】")
        for line in blurb.splitlines():
            if line.strip():
                paragraph(line.strip())

    paragraph("二、核心人物小传与动力设定", heading=True)
    role_cards = list(project.get("role_cards") or [])
    if role_cards:
        for rc in role_cards[:6]:
            if isinstance(rc, dict) and rc.get("name"):
                paragraph(f"• {rc.get('name')}：{rc.get('identity', '')}｜目标：{rc.get('goal', '')}｜性格与底牌：{rc.get('traits', '')}")
    elif bible.get("characters"):
        for line in str(bible["characters"]).splitlines():
            if line.strip():
                paragraph(line.strip())
    else:
        paragraph(f"主角与核心设定：{str(bible.get('premise') or project.get('seed') or '详见开篇正文').strip()[:800]}")

    paragraph("三、全书主线大纲与分卷爽点规划", heading=True)
    if master.get("throughline"):
        paragraph(f"【全书核心主线】{master['throughline']}")
    if master.get("threads"):
        paragraph(f"【长线伏笔与暗线】{master['threads']}")
    if master.get("ending"):
        paragraph(f"【终局规划】{master['ending']}")
    for idx, vol in enumerate(volumes[:12], 1):
        paragraph(f"• 第{idx}阶段《{vol.get('title', f'第{idx}卷')}》（预计第 {vol.get('start', 1)}–{vol.get('end', 30)} 章）：{vol.get('arc', '')} → 阶段兑现：{vol.get('outcome', '')}")

    for idx, row in enumerate(rows):
        prefix = f"第{row['number']}章"
        c_title = str(row.get("title") or "").strip()
        heading = prefix if (not c_title or c_title == prefix) else f"{prefix} {c_title}"
        paragraph(heading, heading=True, page_break_before=(idx == 0))
        for line in (row.get("body") or "").splitlines():
            paragraph(line)

    return _package_docx(document)


def publication_csv(project, volumes, measure):
    out = io.StringIO(newline="")
    write = csv.writer(out)
    write.writerow(("章号", "分卷", "章名", "字数", "发布状态", "状态备注", "更新时间"))
    for c in project["chapters"]:
        volume = next((v["title"] for v in volumes if v["start"] <= c["number"] <= v["end"]), "")
        entry = c.get("publication", {})
        write.writerow((c["number"], volume, c["title"], measure(c["body"]),
                        PUBLICATION_STATES.get(entry.get("state"), "未传"), entry.get("note",""), entry.get("at","")))
    return out.getvalue().encode("utf-8-sig")
