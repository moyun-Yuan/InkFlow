"""Chapter-sourced character state; author corrections are kept separately."""
from __future__ import annotations

from hashlib import sha256
import re
from unicodedata import normalize
from story_state import name_relevance

CAST_FIELDS = {
    "rank":"境界／等级", "condition":"生死／伤势", "location":"所在位置",
    "knowledge":"已知信息", "items":"物品／能力", "relations":"关系／阵营",
}
CAST_SHAPE = {"character_events":[{"name":"角色规范姓名", "field":"rank / condition / location / knowledge / items / relations",
                                 "value":"章末状态", "quote":"本章原文依据"}]}
CAST_RULES = (
    "character_events 是本章首次确认或发生变化的关键人物章末状态，未变且已记录的不重复。"
    "优先记录修为突破或跌落、生死与伤势、去向、关键物品、阵营关系和新获知的秘密。"
    "name 用正文姓名和作者角色卡的规范称呼；field 只允许 rank、condition、location、knowledge、items、relations。"
    "每项 value 写章末状态；knowledge 要累积仍重要的旧知情及本章新增，不把读者所知当成角色所知。"
    "quote 必须逐字摘录本章正文中能支持该状态的连续一段，至少四字，不引用章纲、旧章、传闻或梦境推测。"
    "遇到倒叙要分清当前与过去。同一角色同一字段只填一次，合计最多 32 项，没有可确认的变化就给空数组。"
)


def signature(body):
    return sha256(body.encode()).hexdigest()


def normalized(text):
    return re.sub(r"\s+","",normalize("NFC",text))


def clean_event(raw):
    if not isinstance(raw,dict):
        return None
    name, kind, value = (raw.get(key) for key in ("name","field","value"))
    if not all(isinstance(v,str) for v in (name,kind,value)):
        return None
    name, kind, value = name.strip(),kind.strip(),value.strip()
    if (not 1 <= len(name) <= 36 or kind not in CAST_FIELDS or
            not 1 <= len(value) <= 280 or "\n" in name or "\r" in name):
        return None
    return {"name":name,"field":kind,"value":value}


def read_model_events(rows, body):
    if not isinstance(rows,list):
        return None
    evidence_body = normalized(body)
    result = {}
    for raw in rows[:32]:
        row = clean_event(raw)
        if not row:
            continue
        quote = raw.get("quote")
        if not isinstance(quote,str) or not 4 <= len(normalized(quote)) <= 180 or normalized(quote) not in evidence_body:
            continue
        result[row["name"],row["field"]] = row | {"quote":quote.strip()}
    # A malformed nonempty reply is pending, unlike a genuine "no change" reply.
    if rows and not result:
        return None
    return list(result.values())


def indexed(chapter):
    return bool(chapter["body"].strip() and "cast_events" in chapter and
                chapter.get("cast_body") == signature(chapter["body"]))


def cast_history(project, through):
    """Flatten visible events, keeping chapter order and author priority per field."""
    for c in project["chapters"][:max(through,0)]:
        stored = c.get("cast_events", []) if indexed(c) else []
        manual = c.get("cast_manual", [])
        keys = {(row["name"],row["field"]) for row in manual}
        for row in stored:
            if (row["name"],row["field"]) not in keys:
                yield row | {"chapter":c["number"],"source":"正文提取"}
        for row in manual:
            yield row | {"chapter":c["number"],"source":"作者修正","quote":""}


def cast_snapshot(project, through):
    result = {}
    for row in cast_history(project,through):
        result.setdefault(row["name"],{})[row["field"]] = row
    return result


def cast_prompt_context(project, through, mentions="", cap=18):
    state = cast_snapshot(project,through)
    known = {r.get("name") for r in project.get("role_cards", [])}
    score = name_relevance(project, mentions)
    priority = sorted(state, key=lambda n:(score(n),n in known,
                       max(r["chapter"] for r in state[n].values())),reverse=True)
    return [{"姓名":n,"章末状态":{CAST_FIELDS[k]:f"{row['value'][:155]}（第{row['chapter']}章）"
            for k,row in state[n].items()}} for n in priority[:cap]]


STANCE_LABELS = {-2: "敌对", -1: "抵触", 0: "中立", 1: "支持", 2: "同盟"}


def dynamic_cast_cards(project, through=None, *, mentions="", limit=10):
    chapters = project.get("chapters", [])
    through = max((c["number"] for c in chapters if c.get("body", "").strip()), default=0) if through is None else through
    snapshot = cast_snapshot(project, through)
    from serial_guards import replay_fact_events
    facts = replay_fact_events(project, through)
    locks = facts.get("character_locks") or {}
    cards = {row["name"]: row for row in project.get("role_cards", []) if row.get("name")}
    score = name_relevance(project, mentions)

    last_update = {}
    last_knowledge = {}
    for event in project.get("fact_events") or []:
        chapter = int(event.get("chapter_no") or 0)
        if chapter <= through:
            for name, update in ((event.get("delta") or {}).get("character_updates") or {}).items():
                last_update[name] = max(chapter, last_update.get(name, 0))
                if isinstance(update, dict) and update.get("add_known_facts"):
                    last_knowledge[name] = max(chapter, last_knowledge.get(name, 0))

    rows = []
    for name in dict.fromkeys([*snapshot, *cards, *locks]):
        fields = snapshot.get(name, {})
        base = cards.get(name, {})
        last = max((r["chapter"] for r in fields.values()), default=0)
        last = max(last, last_update.get(name, 0))
        stance = (locks.get(name) or {}).get("stance_tier")
        knowledge = fields.get("knowledge") or {}
        known = knowledge.get("value", "")
        if last_knowledge.get(name, 0) > knowledge.get("chapter", 0):
            known = "；".join((locks.get(name) or {}).get("known_facts") or []) or known
        rows.append({
            "name": name,
            "role": base.get("identity", "") or (fields.get("relations") or {}).get("value", ""),
            "identity": (fields.get("rank") or {}).get("value") or base.get("identity", ""),
            "location": (fields.get("location") or {}).get("value", ""),
            "condition": (fields.get("condition") or {}).get("value", ""),
            "assets": (fields.get("items") or {}).get("value", ""),
            "relation": (fields.get("relations") or {}).get("value", ""),
            "stance": STANCE_LABELS.get(stance, ""),
            "stance_tier": stance,
            "last_chapter": last,
            "last_summary": (chapters[last - 1].get("summary", "")[:120] if 0 < last <= len(chapters) else ""),
            "locked": bool(base.get("author_locked")),
            "known": known,
        })
    rows.sort(key=lambda r: (score(r["name"]), r["locked"], r["last_chapter"]), reverse=True)
    return rows[:limit]
