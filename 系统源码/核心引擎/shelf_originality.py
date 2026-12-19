"""Compare new fiction with the user's current bookshelf."""
import re


PLANNING_GUIDANCE = (
    "新取的主要人物名避开书架名单，已经由作者确认或写入正文的人名保持原样。"
)

CHECK = "shelf_plan"
REWRITE = "shelf_replan"
CHECK_MARKER = "【立项书架剧情核对】"
REWRITE_MARKER = "【立项大纲重写】"
AUDIT_DIMENSIONS = ("冲突起因", "人物选择", "反转依据", "结局成果")
AUDIT_GUIDANCE = (
    "比较待查作品和所列书架作品的冲突起因、人物选择、反转依据、结局成果。"
    "同一作品至少三项具体机制和发展顺序高度相似时，给顶层 shelf_similarity；同题材、重名、常见桥段不算。"
    "结构为 {\"book\":\"书架作品编号\",\"evidence\":[{\"dimension\":\"四项之一\","
    "\"current\":\"待查作品中的逐字原文\",\"older\":\"该书架作品中的逐字原文\"}]}。没有充分证据填 null。"
)


def _normalize(value):
    return re.sub(r"[^\w]|_", "", str(value or "").casefold())


def _grams(value):
    return {value[i:i+3] for i in range(len(value)-2)}


def _similarity(left, right):
    if min(len(left), len(right)) < 32:
        return 0.0
    a, b = _grams(left), _grams(right)
    return 2 * len(a & b) / (len(a) + len(b))


def _names(project):
    names = {row.get("name", "").strip() for row in project.get("role_cards", [])
             if isinstance(row, dict) and isinstance(row.get("name"), str)}
    people = (project.get("bible") or {}).get("characters") or ""
    names.update(re.findall(r"(?m)^\s*(?:[-*•]\s*)?([\u3400-\u9fff]{2,5})\s*[：:]", people))
    lead = (project.get("idea_source") or {}).get("protagonist") or ""
    if match := re.match(r"^([\u3400-\u9fff]{2,5})(?:[，,（(、]|$)", lead.strip()):
        names.add(match[1])
    return names - {""}


def _plan(project):
    bible = project.get("bible") or {}
    master = project.get("master_outline") or {}
    return (
        bible.get("premise") or project.get("seed") or "",
        master.get("throughline") or bible.get("arc") or "",
        master.get("ending") or bible.get("ending") or "",
        "。".join(c.get("outline") or "" for c in project.get("chapters", [])[:3]),
    )


def pending_step(project):
    if any(chapter["body"].strip() for chapter in project["chapters"]):
        return None
    review = project.get("shelf_plan_review") or {}
    status = review.get("status")
    return REWRITE if status == "needs_rewrite" else CHECK if not status else None


class ShelfCheck:
    def __init__(self, library, exclude=None):
        self.books = []
        for card in library.summaries():
            if card["id"] != exclude:
                book = library.read(card["id"])
                self.books.append((card, _plan(book), _names(book)))

    def names_context(self):
        names = sorted({name for _, _, names in self.books for name in names})
        return {"书架已有主要人物名字": names[:200]} if names else {}

    def planning_context(self, project):
        target = [_normalize(field[:1200]) for field in _plan(project)]
        genre = project.get("genre")
        ranked = sorted(self.books, key=lambda row: (
            max(_similarity(a, _normalize(b[:1200])) for a, b in zip(target, row[1])),
            bool(genre and row[0].get("genre") == genre)), reverse=True)
        if not ranked:
            return {}
        return {
            "书架相关作品（仅作去重）": [
                {"编号": f"S{i}", "作品": book["title"], "梗概": plan[0][:300], "主线": plan[1][:300],
                 "结局与所得": plan[2][:220], "开篇章纲": plan[3][:380]}
                for i, (book, plan, _) in enumerate(ranked[:6],1)
            ],
        }

    @staticmethod
    def audit_material(project):
        premise, throughline, ending, opening = _plan(project)
        return {"梗概":premise[:500], "主线":throughline[:1200],
                "结局与所得":ending[:500], "开篇章纲":opening[:1200]}

    @staticmethod
    def validated_evidence(value, material):
        match = value.get("shelf_similarity")
        if not isinstance(match,dict) or not isinstance(match.get("evidence"),list):
            return None
        references = material.get("书架相关作品（仅作去重）", [])
        book = next((row for row in references if row["编号"] == match.get("book")),None)
        if book is None:
            return None
        current = tuple(map(_normalize,material["待查作品剧情"].values()))
        older = tuple(_normalize(book[key]) for key in ("梗概","主线","结局与所得","开篇章纲"))
        valid = {}
        for row in match["evidence"]:
            if not isinstance(row,dict) or row.get("dimension") not in AUDIT_DIMENSIONS:
                continue
            a, b = _normalize(row.get("current")), _normalize(row.get("older"))
            if min(len(a),len(b)) >= 8 and any(a in f for f in current) and any(b in f for f in older):
                valid[row["dimension"]] = (a,b)
        if len(valid) >= 3 and len({a for a,b in valid.values()}) >= 3 and len({b for a,b in valid.values()}) >= 3:
            return {"title":book["作品"], "evidence":valid}
        return None

    def name_overlap(self, project):
        used = _names(project)
        return [(book["title"], sorted(used & names)) for book, _, names in self.books if used & names]
