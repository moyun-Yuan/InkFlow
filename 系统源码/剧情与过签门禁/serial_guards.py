"""Clean-room serial-novel writing guards, deterministic sanitizers, quote verification,
three-tier patch anchor resolution, elastic arc planning, and event-sourced continuity ledger.

Zero third-party dependencies; strictly never alters Prompt Caching static prefixes.
"""
from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import re
from typing import Any
from review_evidence import indexed_text


# ── 1. Deterministic post-write prose sanitization ────────────────────────────

_CHAPTER_HEADING_RE = re.compile(
    r"^\s*(?:第\s*[0-9零一二三四五六七八九十百千万两]+\s*[章节回卷][^\n]{0,40}|#+\s*[^\n]{1,40})\s*$"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?…])")
_CJK_OR_WORD_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_DIALOGUE_LINE_RE = re.compile(r'^\s*[「“"\'『].*[」”"\'』]\s*$')
_END_CARD = r"(?:[（(][ \t]*(?:本章完|未完待续|下章预告)[ \t]*[）)]|未完待续|下章预告)"
_END_CARD_LINE_RE = re.compile(rf"{_END_CARD}(?:[ \t]*[:：][^\n]*)?[。.!！…]*")
_END_CARD_SUFFIX_RE = re.compile(
    r"[ \t]*(?:[（(][ \t]*(?:本章完|未完待续|下章预告)[ \t]*[）)]"
    r"|(?<=[。！？…!?」』”\s])(?:未完待续|下章预告(?:[ \t]*[:：][^\n]*)?))[。.!！…]*\Z"
)
_LONE_PUNCTUATION_RE = re.compile(r"[。，！？；：、,.!?;:]")


def _strip_chapter_residue(text: str) -> tuple[str, dict[str, list[str]]]:
    found: dict[str, list[str]] = {}
    kept = []
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if _END_CARD_LINE_RE.fullmatch(stripped):
            found.setdefault("chapter_meta", []).append(stripped)
        elif _LONE_PUNCTUATION_RE.fullmatch(stripped):
            found.setdefault("isolated_punctuation", []).append(stripped)
        else:
            kept.append(line)
    cleaned = "".join(kept).strip()
    while match := _END_CARD_SUFFIX_RE.search(cleaned):
        found.setdefault("chapter_meta", []).append(match[0].strip())
        cleaned = cleaned[:match.start()].rstrip()
    return cleaned, found


def _effective_len(text: str) -> int:
    return len(_CJK_OR_WORD_RE.findall(text or ""))


def _norm_sentence(text: str) -> str:
    return "".join(_CJK_OR_WORD_RE.findall(text or "")).lower()


def sanitize_chapter_prose(
    body: str,
    prev_body: str = "",
    chapter_no: int = 0,
    title: str = "",
    min_words: int = 1200,
) -> tuple[str, list[str]]:
    """Deterministically clean generated prose before review (zero LLM calls).

    1. Strip chapter end cards, isolated punctuation, and duplicated headings.
    2. Detect cross-chapter opening echo: compare tail 480 chars of `prev_body`
       against head 240 chars of `body`. Only trim when >=2 consecutive
       non-dialogue sentences (>=40 effective chars) match verbatim and trimming
       keeps body >= `min_words` (or at least 75% of original when already short).
    """
    actions: list[str] = []
    text = str(body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return "", actions
    text, residue = _strip_chapter_residue(text)
    if "chapter_meta" in residue:
        actions.append("strip_chapter_meta")
    if "isolated_punctuation" in residue:
        actions.append("strip_isolated_punctuation")

    lines = text.split("\n")
    norm_title = _norm_sentence(title)
    stripped_heading = False
    while lines:
        first = lines[0].strip()
        if not first:
            lines.pop(0)
            continue
        is_heading = bool(_CHAPTER_HEADING_RE.match(first))
        is_title_echo = bool(norm_title and len(norm_title) >= 3 and _norm_sentence(first) == norm_title)
        if is_heading or is_title_echo:
            lines.pop(0)
            stripped_heading = True
            continue
        break
    if stripped_heading:
        text = "\n".join(lines).strip()
        actions.append("strip_duplicate_heading")

    if prev_body and text:
        prev_tail = str(prev_body).strip()[-480:]
        head_window = text[:240]
        prev_norm_tail = _norm_sentence(prev_tail)
        head_sents = [s for s in _SENTENCE_SPLIT_RE.split(head_window) if s.strip()]
        matched_chars = 0
        matched_sents = 0
        matched_eff = 0
        for sent in head_sents:
            s_strip = sent.strip()
            if _DIALOGUE_LINE_RE.match(s_strip):
                break
            s_norm = _norm_sentence(s_strip)
            if len(s_norm) < 8:
                break
            if s_norm in prev_norm_tail:
                matched_sents += 1
                matched_eff += len(s_norm)
                matched_chars += len(sent)
            else:
                break
        if matched_sents >= 2 and matched_eff >= 40:
            candidate = text[matched_chars:].lstrip(" \t\n\r")
            orig_eff = _effective_len(text)
            cand_eff = _effective_len(candidate)
            floor = min(min_words, int(orig_eff * 0.75))
            if cand_eff >= floor and cand_eff > 0:
                text = candidate
                actions.append(f"trim_cross_chapter_echo({matched_sents}sents/{matched_eff}chars)")

    return text, actions


# ── 2. Quote verification & three-tier patch anchor resolution ───────────────

_PUNCT_MAP = str.maketrans({
    "，": ",", "。": ".", "！": "!", "？": "?", "：": ":", "；": ";",
    "（": "(", "）": ")", "【": "[", "】": "]", "《": "<", "》": ">",
    "“": '"', "”": '"', "‘": "'", "’": "'", "「": '"', "」": '"',
    "『": '"', "』": '"', "—": "-", "–": "-", "…": "...", "　": " ",
})


def _normalize_with_index(text: str) -> tuple[str, list[int]]:
    return indexed_text(text, map_char=lambda char: char.translate(_PUNCT_MAP).lower())


def _location(tier, count=0, start=-1, end=-1, text="", nearest=""):
    return {
        "found": tier in ("exact", "normalized"),
        "tier": tier, "start": start, "end": end, "count": count,
        "matched_text": text, "nearest": nearest,
    }


def locate_quote(body: str, quote: str) -> dict[str, Any]:
    """Locate `quote` inside `body` with three-tier precision.

    Returns:
        {
          "found": bool,
          "tier": "exact" | "normalized" | "ambiguous" | "missing",
          "start": int,       # original slice start (when found)
          "end": int,         # original slice end (when found)
          "count": int,       # number of matches
          "matched_text": str,
          "nearest": str,     # closest snippet when missing (for retry feedback)
        }
    """
    src = str(body or "")
    needle = str(quote or "").strip()
    if not src or not needle:
        return _location("missing")

    # Tier 1: exact match
    exact_hits = [m.start() for m in re.finditer(re.escape(needle), src)]
    if exact_hits:
        start = exact_hits[0]
        tier = "exact" if len(exact_hits) == 1 else "ambiguous"
        return _location(tier, len(exact_hits), start, start + len(needle), needle)

    # Tier 2: whitespace-stripped + punctuation-normalized unique match
    norm_src, idx_map = _normalize_with_index(src)
    norm_needle, _ = _normalize_with_index(needle)
    if norm_needle and len(norm_needle) >= 4:
        norm_hits = [m.start() for m in re.finditer(re.escape(norm_needle), norm_src)]
        if len(norm_hits) == 1:
            ns = norm_hits[0]
            ne = ns + len(norm_needle) - 1
            orig_s = idx_map[ns]
            orig_e = idx_map[ne] + 1
            return _location("normalized", 1, orig_s, orig_e, src[orig_s:orig_e])
        if len(norm_hits) > 1:
            return _location("ambiguous", len(norm_hits))

    # Tier 3: recall closest snippet via core anchor substring (for diagnostic retry)
    nearest = ""
    if len(norm_needle) >= 8:
        win = max(6, min(14, len(norm_needle) // 2))
        step = max(2, win // 2)
        best_pos = -1
        for offset in range(0, max(1, len(norm_needle) - win + 1), step):
            sub = norm_needle[offset:offset + win]
            pos = norm_src.find(sub)
            if pos != -1:
                best_pos = pos
                break
        if best_pos != -1 and idx_map:
            orig_anchor = idx_map[best_pos]
            left = max(0, orig_anchor - 40)
            right = min(len(src), orig_anchor + len(needle) + 60)
            nearest = src[left:right].strip()

    return _location("missing", nearest=nearest)


def verify_review_issues(issues: list[dict[str, Any]], chapters_by_no: dict[int, str]) -> tuple[list[dict[str, Any]], int]:
    """Verify LLM review issues against real chapter text.

    Issues that cite a `chapter` and `quote` are verified via `locate_quote()`.
    Hallucinated quotes (not found in chapter) are marked `quote_verified=False`
    and downgraded from blocking severity so phantom nitpicks never trigger
    infinite rewrite loops.
    Returns `(verified_issues, unverified_count)`.
    """
    out: list[dict[str, Any]] = []
    unverified = 0
    for raw in issues or []:
        item = dict(raw) if isinstance(raw, dict) else {"reason": str(raw)}
        ch_no = item.get("chapter")
        quote = str(item.get("quote") or "").strip()
        if quote:
            loc = locate_quote(chapters_by_no.get(ch_no, "") if type(ch_no) is int else "", quote)
            if loc["found"] or loc["tier"] == "ambiguous":
                item["quote_verified"] = True
                if loc["found"] and loc["tier"] == "normalized":
                    item["quote"] = loc["matched_text"]
            else:
                item["quote_verified"] = False
                unverified += 1
                item.update(quote="", severity="advisory", downgraded_reason="引文未命中对应章节原文")
        out.append(item)
    return out, unverified


# ── 3. Four prose calibration zero-LLM rules ──────────────────────────────────

_NANNY_PAREN_RE = re.compile(r"[（(](?:即|也就是|换句话说|意思是|注：|备注：)[^）)]{4,}[）)]|[（(][^）)]{28,}[）)]")
_DIALOGUE_STRIP_RE = re.compile(r"[“\"「『][^”\"」』]{0,400}[”\"」』]")


def _strip_dialogue(text: str) -> str:
    return _DIALOGUE_STRIP_RE.sub(" ", text or "")


_ENGLISH_WORD_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]{2,}(?![A-Za-z0-9_])")
_DIRTY_TEXT_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff\ufffd]")
SYSTEM_MARKERS = re.compile(
    r"\[TODO\]|\[PLACEHOLDER\]|【(?:待补充|正文待写|占位|离线演示稿[^】\r\n]*)】|〔中段(?:略|省略)〕"
    r"|^[ \t]*(?:【正文】|【摘要】|【连续性账本】|【人物状态】|\x60\x60\x60[\w-]*)[ \t]*$",
    re.I|re.M,
)
META_LABELS = {"chapter_meta":"章末元文本", "isolated_punctuation":"孤立标点",
               "foreign_english":"非白名单英文", "truncated_ending":"疑似截断",
               "dirty_character":"乱码或不可见控制符"}
_ENGLISH_ALLOWLIST = frozenset(
    "DNA VIP IP APP CEO ICU LED SUV KTV CCTV WIFI GPS VR AR AI PK PDF PPT USB CPU GPU API MVP BOSS NPC "
    "COSPLAY T恤 KPI HTML HTTP HTTPS JSON HDMI LCD OLED NATO NASA ID QR OK PC TV CD DJ VCR QQ ATM ETC UV "
    "FM AM PM SIM VS UI IT PS MBA CV CT MRI CP RPG BGM UFO SOS IQ EQ DIY".split()
)
_SENTENCE_END_RE = re.compile(r"""[。！？…!?\.”』」"’'](?:[）】》])?\Z""")
_EARLIER_SENTENCE_RE = re.compile(r"[。！？…!?]|(?<=[\u4e00-\u9fffA-Za-z])\.(?![A-Za-z0-9])")
_DANGLING_END_RE = re.compile(r"[，、：；,;:]$|(?:因为|如果|为了|并且|但是|只要|直到|等到)$")
_PAIRED_DIALOGUE_RE = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"')
_ADVERB_IDIOM_RE = re.compile(r"一丝(?:不苟|不挂|不乱|不紊|一毫|半缕|两气)")
_AI_ADVERB_RE = re.compile(r"瞬间|骤然|彻底|死死|猛地|狠狠|一抹|一丝")
_GAME_LABEL_RE = re.compile(r"【[^【】\r\n]+】|「[\w·・ \t\-–—]{1,24}」")
_SPEECH_CUE_RE = re.compile(r"(?:说|道|问|答|喊|叫|喝|念|嘀咕|低语|反问|回了一句)[：:]?\s*\Z")


def chapter_meta_findings(text: str, *, allow_brackets: bool = False) -> dict[str, list[str]]:
    prose, findings = _strip_chapter_residue(text)
    if dirty := _DIRTY_TEXT_RE.findall(text):
        findings["dirty_character"] = list(dict.fromkeys(dirty))
    english = [m[0] for m in _ENGLISH_WORD_RE.finditer(prose) if m[0].upper() not in _ENGLISH_ALLOWLIST]
    if english:
        findings["foreign_english"] = list(dict.fromkeys(english))
    # Chapter fragments without a punctuation pattern need a clear hanging cue.
    if (prose and not _SENTENCE_END_RE.search(prose) and not (allow_brackets and prose.endswith("】"))
            and (_EARLIER_SENTENCE_RE.search(prose) or _DANGLING_END_RE.search(prose))):
        findings["truncated_ending"] = [prose.splitlines()[-1][-120:]]
    return findings


def _game_labels(text: str) -> list[str]:
    labels = []
    for line in text.splitlines():
        for match in _GAME_LABEL_RE.finditer(line):
            if match[0].startswith("「") and (line.strip() == match[0] or _SPEECH_CUE_RE.search(line[:match.start()])):
                continue
            # Narrative sentences and inner monologues use the same brackets as
            # short interface labels. Keep checking meta leaks independently.
            inner = match[0][1:-1]
            if (match[0].startswith("【") and len(inner) >= 10
                    and re.search(r"[。！？…]|，.{3,}，", inner)
                    and not re.match(r"(?:任务|技能|物品|状态|工单|提示|属性|系统)\s*[：:]", inner)):
                continue
            labels.append(match[0])
    return labels


def _adverb_narration(text: str) -> str:
    return _ADVERB_IDIOM_RE.sub(" ", _PAIRED_DIALOGUE_RE.sub(" ", text))


def health_signal_quotes(body, code, *, allow_brackets=False):
    """Return original paragraphs corresponding to a current prose signal."""
    if code == "meta_leak_or_truncation":
        return [quote for quotes in chapter_meta_findings(body, allow_brackets=allow_brackets).values() for quote in quotes]
    if code == "bracket_format_pollution":
        return [] if allow_brackets else list(dict.fromkeys(_game_labels(body)))[:8]
    if code=="hook_tail_overlap":
        return [line[:400] for line in body.splitlines()[-2:] if line.strip()]
    paragraphs=[line.strip() for line in body.splitlines() if line.strip()]
    if code == "ai_adverb_density":
        return [line for line in paragraphs if _AI_ADVERB_RE.search(_adverb_narration(line))][:8]
    if code == "ending_exclamation_flood":
        return paragraphs[-1:]
    cleaned=[_strip_dialogue(line) for line in paragraphs]
    if code=="nanny_parenthetical":
        return [line[:400] for line,raw in zip(paragraphs,cleaned) if _NANNY_PAREN_RE.search(raw)]
    return []


def extra_prose_signals(
    body: str, recent_bodies: list[str] | tuple[str, ...] = (), *, allow_brackets: bool = False,
) -> list[dict[str, Any]]:
    """Locate prose defects and report sub-threshold counts for book-wide aggregation."""
    signals: list[dict[str, Any]] = []
    text = str(body or "")
    if not text.strip():
        return signals

    if findings := chapter_meta_findings(text, allow_brackets=allow_brackets):
        signals.append({"code": "meta_leak_or_truncation",
                        "severity": "warn" if findings.keys() == {"truncated_ending"} else "blocking",
                        "message": "发现元文本、孤立标点、非白名单英文或疑似截断章尾。",
                        "evidence": findings})

    if adverbs := Counter(_AI_ADVERB_RE.findall(_adverb_narration(text))):
        density = sum(adverbs.values()) * 10000 / sum(not c.isspace() for c in text)
        top = "、".join(f"{word} {hits} 次" for word, hits in adverbs.most_common())
        signals.append({"code": "ai_adverb_density", "severity": "warn" if density > 55 else "info",
                        "message": f"叙述节奏副词 {density:.1f} 次/万字（{top}）。", "counts": dict(adverbs)})

    if not allow_brackets and (labels := _game_labels(text)):
        signals.append({"code": "bracket_format_pollution", "severity": "warn" if len(labels) >= 4 else "info",
                        "message": f"发现 {len(labels)} 处方括号式标签（如{labels[0][:30]}）。",
                        "count": len(labels), "sample": labels[0][:30]})

    narration = _strip_dialogue(text)
    # Rule 3: nanny-style parenthetical explanation
    nanny_hits = _NANNY_PAREN_RE.findall(narration)
    if nanny_hits:
        signals.append({
            "code": "nanny_parenthetical",
            "severity": "warn",
            "message": f"发现 {len(nanny_hits)} 处保姆级括号翻译或超长括号解释（如「{nanny_hits[0][:24]}…」），建议直接融入正文动作或删去。",
        })

    # Rule 4: recent 3-chapter ending hook overlap (dialogue masked first)
    cur_tail = _norm_sentence(_strip_dialogue(text)[-380:])
    if len(cur_tail) >= 40 and recent_bodies:
        cur_ngrams = {cur_tail[i:i + 6] for i in range(0, len(cur_tail) - 5, 2)}
        for idx, prev in enumerate(list(recent_bodies)[-3:], 1):
            prev_tail = _norm_sentence(_strip_dialogue(str(prev or ""))[-380:])
            if len(prev_tail) < 40:
                continue
            prev_ngrams = {prev_tail[i:i + 6] for i in range(0, len(prev_tail) - 5, 2)}
            if not cur_ngrams or not prev_ngrams:
                continue
            overlap = len(cur_ngrams & prev_ngrams) / max(1, min(len(cur_ngrams), len(prev_ngrams)))
            if overlap >= 0.22:
                signals.append({
                    "code": "hook_tail_overlap",
                    "severity": "warn",
                    "message": f"本章结尾断章钩子与近 {idx} 章结尾意象/句式重合度偏高（{int(overlap * 100)}%），建议更换收尾悬念类型。",
                })
                break

    return signals


_HOOK_ALARM_RE = re.compile(r"不好了|出大事|出了大事|紧急传讯|紧急消息|急报")
_HOOK_INTRUSION_RE = re.compile(
    r'(?:撞开|踹开|破门|冲进来|传讯|急报|来报信)[^。！？!?…“「『"\n]{0,40}$'
)
_HOOK_THREAT_RE = re.compile(
    r"(?:你(?:给我)?|给我)等着|绝杀令|(?:^|[，。！；：\s])限[^。！？!?\n]{0,10}(?:小时|时辰)"
)
_HOOK_SNEER_RE = re.compile(r'冷笑[^。！？!?…“「『"\n]{0,16}$')

_BEAT_MARKERS = (
    re.compile(r"喝问|厉声(?:问|喝|质问)|冷笑"),
    re.compile(r"(?:围观(?:者|群众|众人|人群)?|众人|人群|群众|满堂|全场|场下|旁观者)"
               r"[^。！？!?\n]{0,12}(?:惊呼|哗然|倒吸(?:一口)?凉气)"),
    re.compile(r"不好了|出大事|出了大事|紧急传讯|急报|来人报信|有人来报|"
               r"(?:突然|猛地)[^。！？!?\n]{0,16}(?:撞开门|冲进来|破门)"),
)


@lru_cache(maxsize=512)
def _mechanical_hook(body: str) -> str | None:
    tail = body.rstrip()[-220:].rstrip("。！？!?…")
    for quote in _PAIRED_DIALOGUE_RE.finditer(tail):
        if quote.end() != len(tail):
            continue
        dialogue = quote[0][1:-1]
        lead = tail[:quote.start()].rstrip()
        if _HOOK_THREAT_RE.search(dialogue) or ("等着" in dialogue and _HOOK_SNEER_RE.search(lead)):
            return "threat"
        if _HOOK_ALARM_RE.search(dialogue) or _HOOK_INTRUSION_RE.search(lead.rstrip("。！？!?")):
            return "alarm"
    return None


@lru_cache(maxsize=512)
def _beat_signature(body: str) -> tuple[int, ...] | None:
    positions = []
    for index, pattern in enumerate(_BEAT_MARKERS):
        match = pattern.search(body)
        if not match:
            return None
        positions.append((match.start(), index))
    return tuple(index for _, index in sorted(positions))


def _signature_runs(rows):
    """Keep matching chapter numbers and the longest contiguous run per signature."""
    hits, longest = {}, Counter()
    last_number, last_signature, run = 0, None, 0
    for number, signature in rows:
        if signature is not None:
            hits.setdefault(signature, []).append(number)
            run = run + 1 if number == last_number + 1 and signature == last_signature else 1
            longest[signature] = max(longest[signature], run)
        last_number, last_signature = number, signature
    return hits, longest


_COMFORT = re.compile(r"吃(?:着|喝|了|起|完|饭|肉|火锅|早餐|早饭|晚饭|面)|喝(?:着|了|茶|酒|水|咖啡|汤|口|一口)|抿了?一口|啃着|火锅|牛排|热茶|咖啡|涮肉|夹起")
_MONITOR = re.compile(r"监控|监视器|摄像头|警报|中控屏|屏幕上|预警")
_COUNTER = re.compile(r"一键|按下|按了|轻点|点了下|随手.{0,8}(?:点|按|开|关)|远程启动|启动.{0,8}(?:装置|系统|机关)|反制|反击|击退|轻松解决|赶跑|收拾")


@lru_cache(maxsize=512)
def _fatigue_signature(body):
    prefix = "".join(_CJK_OR_WORD_RE.findall(body[:120]))[:16]
    food = _COMFORT.search(body, 0, 420)
    alert = food and _MONITOR.search(body, food.end())
    return prefix, bool(alert and _COUNTER.search(body, alert.end()))


def reading_fatigue(written):
    """Compare openings and consecutive ordered scenes, including short opening samples."""
    prefixes, repeats, runs = {}, set(), set()
    streak = []
    for chapter in written:
        n = chapter["number"]
        prefix, counter = _fatigue_signature(chapter["body"])
        if len(prefix) == 16:
            if prefix in prefixes:
                repeats.update((prefixes[prefix], n))
            prefixes[prefix] = n
        if not counter or (streak and n != streak[-1]+1):
            streak = []
        if counter:
            streak.append(n)
            if len(streak) >= 3:
                runs.update(streak[-3:])
    flags = []
    if repeats:
        flags.append({"code":"opening_repeat","title":"开头复读","chapters":sorted(repeats),
                      "detail":"多章开头连续至少16字相同，改用新的行动或对白切入。"})
    if runs:
        flags.append({"code":"comfort_counter_loop","title":"连续吃喝、监控、轻松反制",
                      "chapters":sorted(runs),"detail":"连续至少三章复演同一场景，换对手策略、主角选择和兑现方式。"})
    return flags


def variation_instruction(project, number):
    start = 0 if number <= 11 else number-7
    recent = project["chapters"][start:number-1]
    reasons = [flag["title"] for flag in reading_fatigue(recent) if number-1 in flag["chapters"]]
    if len(recent) >= 2:
        def skim_kinds(ch):
            from review_evidence import body_hash
            audit = ch.get("plot_audit") or {}
            if not audit.get("body_hash") or audit["body_hash"] != body_hash(ch["body"]):
                return set()
            lens = (audit.get("reader_response") or {}).get("retention") or {}
            return {s["kind"] for s in (lens.get("skim") or {}).get("spots",[])
                    if s.get("quote_verified") and s.get("kind") and s.get("quote") and s["quote"] in ch["body"]}
        if skim_kinds(recent[-1]) & skim_kinds(recent[-2]):
            reasons.append("连续两章有同类跳读点")
    if not reasons:
        return ""
    return ("【连续阅读纠偏】"+"、".join(reasons)+"。下章必须变换开场、场景结构与爽点方式。"
            "从新的选择或阻力切入，让人物改变策略、立场或资源控制权。禁止只换食物、对手或数字。")


def serial_repetition_flags(written, *, project=None):
    """Whole-book yellow flags based on mechanical dialogue hooks and ordered beat signatures."""
    total = len(written)
    flags = reading_fatigue(written)
    if total < 15:
        return flags
    rows = [(chapter["number"], chapter["body"]) for chapter in written]
    hook_hits, hook_runs = _signature_runs((n, _mechanical_hook(body)) for n, body in rows)
    hooks = sorted(n for chapters in hook_hits.values() for n in chapters)
    hook_streak = max(hook_runs.values(), default=0)
    if len(hooks) * 100 >= 55 * total or hook_streak >= 5:
        advice = "回读章尾，轮换本书频道的钩子类型。"
        if project is not None:
            from editorial_profiles import FANQIE_HOOK_POOLS, infer_channel

            channel = infer_channel(project)
            advice = f"回读章尾，从{channel}钩子池轮换：" + "、".join(FANQIE_HOOK_POOLS[channel]) + "。"
        flags.append({"code": "ending_hook_monotony", "title": "章尾钩子单一化",
                      "detail": f"突发报信或放狠话式对白收尾占 {len(hooks) / total:.1%}，同类最长连续 {hook_streak} 章。"
                                + advice,
                      "chapters": hooks[:20]})

    beat_hits, beat_runs = _signature_runs((n, _beat_signature(body)) for n, body in rows)
    repeated = [signature for signature, chapters in beat_hits.items()
                if len(chapters) * 100 > 45 * total or beat_runs[signature] >= 6]
    if repeated:
        signature = max(repeated, key=lambda key: (len(beat_hits[key]), beat_runs[key]))
        chapters = beat_hits[signature]
        sequence = "→".join(("喝问或冷笑", "围观惊呼", "突发报信或危机")[index] for index in signature)
        flags.append({"code": "beat_template_repetition", "title": "章内节拍模板复读",
                      "detail": f"「{sequence}」同序特征占 {len(chapters) / total:.1%}，最长连续 {beat_runs[signature]} 章。"
                                "回读这些章节的实际冲突，轮换开场、出招和主角反制的推进顺序。",
                      "chapters": chapters[:20]})
    return flags


# ── 4. Dynamic tail token budgeter (strictly preserves static prefix cache) ──

def estimate_tokens(text: str) -> int:
    """Fast Chinese/English mixed token estimator (zero external tokenizer)."""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return max(1, int(non_ascii * 0.75 + ascii_chars * 0.28))


def _truncate_at_sentence(text: str, token_budget: int) -> str:
    if token_budget <= 0 or not text:
        return ""
    if estimate_tokens(text) <= token_budget:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= token_budget:
            lo = mid
        else:
            hi = mid - 1
    clipped = text[:lo]
    return sentence_prefix(text, len(clipped))


def sentence_prefix(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    matches = list(re.finditer(r'[。！？；!?…\n]+[”’」』]*', text[:limit]))
    return text[:matches[-1].end()].strip() if matches else ""


def budget_dynamic_tail(
    sections: list[dict[str, Any]],
    max_tokens: int = 2400,
) -> dict[str, str]:
    """Allocate `max_tokens` across dynamic tail context sections by priority,
    with leftover reclamation. NEVER touches static cached prefix blocks.

    Each item in `sections`: {"key": str, "text": str, "weight": float}
    """
    if not sections:
        return {}
    clean = [
        {"key": str(s["key"]), "text": str(s.get("text") or "").strip(), "weight": max(0.1, float(s.get("weight", 1.0)))}
        for s in sections
        if str(s.get("text") or "").strip()
    ]
    if not clean:
        return {}
    total_w = sum(s["weight"] for s in clean)
    budgets = {s["key"]: max(0, int(max_tokens * (s["weight"] / total_w))) for s in clean}
    used = {}
    leftover = 0
    needs_more = []
    for s in clean:
        tok = estimate_tokens(s["text"])
        if tok <= budgets[s["key"]]:
            used[s["key"]] = tok
            leftover += budgets[s["key"]] - tok
        else:
            used[s["key"]] = budgets[s["key"]]
            needs_more.append(s)

    if leftover > 0 and needs_more:
        extra_w = sum(s["weight"] for s in needs_more)
        for s in needs_more:
            budgets[s["key"]] += int(leftover * (s["weight"] / extra_w))

    return {s["key"]: _truncate_at_sentence(s["text"], budgets[s["key"]]) for s in clean}


# ── 5. Elastic story-arc planner & used_beats archive ────────────────────────

def plan_next_arc_span(start_ch: int, total_ch: int) -> tuple[int, int]:
    """Compute an elastic 3–6 chapter arc span that mathematically eliminates
    1–2 chapter orphan tail arcs.
    """
    start = max(1, int(start_ch))
    total = max(start, int(total_ch))
    remaining = total - start + 1
    if remaining <= 6:
        return start, total
    span = min(6, remaining - 3)
    span = max(3, span)
    return start, start + span - 1


def build_arc_archive_entry(
    arc_idx: int,
    start_ch: int,
    end_ch: int,
    chapters: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a compact anti-repetition arc archive record from finished chapters."""
    beats: list[str] = []
    hooks: list[str] = []
    villains: list[str] = []
    for ch in chapters:
        no = int(ch.get("number") or 0)
        if not (start_ch <= no <= end_ch):
            continue
        title = str(ch.get("title") or "").strip()
        summary = str(ch.get("summary") or "").strip()
        if title or summary:
            beats.append(f"第{no}章 {title}: {summary[:48]}".strip(": "))
        body = str(ch.get("body") or "").strip()
        if body:
            tail = body[-90:].replace("\n", " ").strip()
            if tail:
                hooks.append(f"第{no}章尾: {tail}")
        state_rec = ch.get("continuity") or {}
        if isinstance(state_rec, dict):
            for v in state_rec.get("resolved_antagonists") or []:
                vs = str(v).strip()
                if vs and vs not in villains:
                    villains.append(vs)
    return {
        "arc_idx": int(arc_idx),
        "start_ch": int(start_ch),
        "end_ch": int(end_ch),
        "used_beats": beats[:8],
        "used_hooks": hooks[:4],
        "villain_status": villains[:6],
    }


# ── 6. Event-sourced continuity ledger with Decimal balance checks ───────────

def _to_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        return None


def record_fact_event(project: dict[str, Any], chapter_no: int, delta: dict[str, Any]) -> dict[str, Any]:
    """Upsert an incremental fact event for `chapter_no` and rebuild materialized state."""
    events = [
        ev for ev in (project.get("fact_events") or [])
        if isinstance(ev, dict) and int(ev.get("chapter_no") or 0) != int(chapter_no)
    ]
    events.append({"chapter_no": int(chapter_no), "delta": dict(delta or {})})
    events.sort(key=lambda ev: int(ev.get("chapter_no") or 0))
    project["fact_events"] = events
    state_view = replay_fact_events(project, upto_chapter=None)
    project["fact_state"] = state_view
    return state_view


def rollback_fact_events(project: dict[str, Any], from_chapter: int) -> dict[str, Any]:
    """Delete all fact events at or after `from_chapter` and deterministically replay."""
    cutoff = int(from_chapter)
    events = [
        ev for ev in (project.get("fact_events") or [])
        if isinstance(ev, dict) and int(ev.get("chapter_no") or 0) < cutoff
    ]
    project["fact_events"] = events
    state_view = replay_fact_events(project, upto_chapter=cutoff - 1)
    project["fact_state"] = state_view
    return state_view


def replay_fact_events(project: dict[str, Any], upto_chapter: int | None = None) -> dict[str, Any]:
    """Deterministically replay `fact_events` up to `upto_chapter` (inclusive).

    Tracks:
    - `story_clock`: latest narrative timestamp / day label
    - `ledger_balances`: up to 6 key assets/currencies verified with `Decimal`
    - `character_locks`: up to 12 core characters with `stance_tier` (-2..+2) and <=3 `known_facts`
    - `promises`: active / fulfilled promises (restored cleanly on rollback!)
    - `warnings`: detected balance jumps or stance OOC jumps
    """
    events = sorted(
        (ev for ev in (project.get("fact_events") or []) if isinstance(ev, dict)),
        key=lambda ev: int(ev.get("chapter_no") or 0),
    )
    clock = ""
    balances: dict[str, Decimal] = {}
    char_locks: dict[str, dict[str, Any]] = {}
    promises: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    for ev in events:
        ch = int(ev.get("chapter_no") or 0)
        if upto_chapter is not None and ch > upto_chapter:
            break
        delta = ev.get("delta") or {}
        if not isinstance(delta, dict):
            continue

        if delta.get("story_clock"):
            clock = str(delta["story_clock"]).strip()[:60]

        for asset, change in (delta.get("balance_deltas") or {}).items():
            key = str(asset).strip()[:24]
            if not key or (key not in balances and len(balances) >= 6):
                continue
            dval = _to_decimal(change)
            if dval is None:
                continue
            prev = balances.get(key, Decimal("0"))
            nxt = prev + dval
            if prev > 0 and nxt < 0:
                warnings.append(f"第{ch}章资产「{key}」余额由 {prev} 跌至 {nxt}，疑似超支或账目错乱。")
            balances[key] = nxt

        for asset, exact in (delta.get("balance_set") or {}).items():
            key = str(asset).strip()[:24]
            if not key or (key not in balances and len(balances) >= 6):
                continue
            eval_d = _to_decimal(exact)
            if eval_d is None:
                continue
            if key in balances and balances[key] > 0:
                ratio = eval_d / balances[key] if balances[key] != 0 else Decimal("1")
                if ratio >= Decimal("10") or (eval_d > 0 and ratio <= Decimal("0.1")):
                    warnings.append(f"第{ch}章资产「{key}」从 {balances[key]} 跳变至 {eval_d}（超 10 倍量级变化），请核对数值口径。")
            balances[key] = eval_d

        for cname, cdata in (delta.get("character_updates") or {}).items():
            name = str(cname).strip()[:20]
            if not name or not isinstance(cdata, dict):
                continue
            if name not in char_locks and len(char_locks) >= 12:
                continue
            rec = char_locks.setdefault(name, {"stance_tier": 0, "known_facts": []})
            if "stance_tier" in cdata:
                try:
                    new_tier = max(-2, min(2, int(cdata["stance_tier"])))
                    old_tier = int(rec.get("stance_tier", 0))
                    if abs(new_tier - old_tier) >= 3:
                        warnings.append(f"第{ch}章人物「{name}」立场档位由 {old_tier} 突跳至 {new_tier}，注意防止 OOC。")
                    rec["stance_tier"] = new_tier
                except (TypeError, ValueError):
                    pass
            for fact in cdata.get("add_known_facts") or []:
                fs = str(fact).strip()[:60]
                if fs and fs not in rec["known_facts"]:
                    rec["known_facts"] = (rec["known_facts"] + [fs])[-3:]

        for pid, ptext in (delta.get("add_promises") or {}).items():
            promises[str(pid)] = {"text": str(ptext).strip()[:120], "status": "active", "chapter": ch}
        for pid in delta.get("fulfill_promises") or []:
            if str(pid) in promises:
                promises[str(pid)]["status"] = "fulfilled"
                promises[str(pid)]["fulfilled_chapter"] = ch
        for pid in delta.get("drop_promises") or []:
            if str(pid) in promises:
                promises[str(pid)].update(status="dropped", settled_chapter=ch)

    cutoff = upto_chapter if upto_chapter is not None else (int(events[-1]["chapter_no"]) if events else 0)
    for pid, override in (project.get("thread_overrides") or {}).items():
        entry = promises.get(pid)
        at = override.get("chapter", 0)
        if not entry or at > cutoff:
            continue
        settled = max(entry.get("fulfilled_chapter", 0), entry.get("settled_chapter", 0))
        if settled > at:
            continue
        manual = override.get("status")
        if manual in ("resolved", "dropped", "open"):
            entry["status"] = {"resolved":"fulfilled", "dropped":"dropped", "open":"active"}[manual]
            entry.pop("fulfilled_chapter", None)
            entry.pop("settled_chapter", None)
            if manual == "resolved":
                entry["fulfilled_chapter"] = at
            elif manual == "dropped":
                entry["settled_chapter"] = at

    def _fmt_dec(val: Decimal) -> str:
        s = format(val.normalize(), "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s or "0"

    return {
        "story_clock": clock,
        "ledger_balances": {k: _fmt_dec(v) for k, v in balances.items()},
        "character_locks": char_locks,
        "promises": promises,
        "warnings": warnings[-10:],
    }


# ── 7. Smart external TXT importer (UTF-8 / GB18030 / UTF-16, skips TOC) ────

_TXT_CHAPTER_RE = re.compile(
    r"^\s*(?:第\s*[0-9零一二三四五六七八九十百千万两]+\s*[章节回][^\n]{0,40}|Chapter\s+\d+[^\n]{0,40})\s*$",
    re.IGNORECASE,
)


def decode_text_bytes(raw: bytes) -> str:
    """Decode raw TXT bytes with UTF-8-sig -> UTF-16 -> GB18030 fallback."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_external_txt_chapters(raw_text: str, min_body_chars: int = 80) -> list[dict[str, Any]]:
    """Parse external serial novel TXT into chapters, automatically skipping
    empty table-of-contents lines before real chapter bodies."""
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    chapters: list[dict[str, Any]] = []
    cur_title = ""
    cur_lines: list[str] = []

    def _flush():
        nonlocal cur_title, cur_lines
        body = "\n".join(cur_lines).strip()
        if cur_title and _effective_len(body) >= min_body_chars:
            chapters.append({
                "number": len(chapters) + 1,
                "title": cur_title.strip()[:40],
                "body": body,
            })
        cur_title = ""
        cur_lines = []

    for line in lines:
        if _TXT_CHAPTER_RE.match(line):
            _flush()
            cur_title = line.strip()
        elif cur_title:
            cur_lines.append(line)
    _flush()
    return chapters
