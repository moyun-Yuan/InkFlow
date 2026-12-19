"""Evidence-backed acceptance records for long-form generation.

This module never writes a manuscript. The caller commits a candidate and its
receipt together, after validation. Semantic checks remain model judgements.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import OrderedDict
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import re
from threading import local
import narrative_gate as narrative
import continuity_evidence as evidence
from channel_style import is_male, ending_rule
import reader_response
import retention
import revision_lessons as lessons
import prose_evidence
from story_state import (RESOURCE_FIELDS, STONE_FIELDS, canon_context, name_relevance, resource_evidence_gap, complete_stock_event,
                         account_field, resource_chains, resource_problem, resource_value)
from serial_guards import verify_review_issues, replay_fact_events
from story_tracking import CAST_FIELDS, cast_snapshot
from review_evidence import body_hash, sig
from creative_direction import style_instructions

VERSION = 2
REVIEW_RULE_VERSION = 2
_prefix_cache = local()
CHECKS = ("continuity", "knowledge", "causality", "beats", "progression", "resolution")
EDITORIAL_WARNINGS = frozenset({"hook", "progression", "pacing"})
REVIEW_CATEGORIES = frozenset(CHECKS) | EDITORIAL_WARNINGS | {"rules"}
QUALITY_LABELS = {"payoff": "本章兑现", "hook": "章尾钩子", "rules": "正文限制"}
QUALITY_GRADES = {"strong": "有效", "weak": "偏弱", "missing": "缺失", "closure": "终章收束",
                  "compliant": "符合", "violation": "违反","unverified":"引文未核实"}
RULE_GRADE = {"grade":"compliant / violation","quote":"违反具体规则的原句编号，如 B1；符合时可为空",
              "reason":"必填。即使 compliant 也必须用一句话说明核对的限制和正文表现。若无明确限制，写明检查范围。"}
REVIEW_MARKER = "【成书剧情验收】"
CONTINUITY_REVIEW_MARKER = "【跨章原文复核】"
REPAIR_MARKER = "【按剧情证据修订】"
HOOK_REVIEW_MARKER = "【追读钩子专项复核】"

LEAK_CHAPTER_HEADING = re.compile(r"(?:^|\n)[ \t]*第\s*[0-9一二三四五六七八九十百千万]+\s*章[ \t]+[^\n]{1,30}(?=\n|$)")
LEAK_DAY_LOG = re.compile(r"第\s*\d{2,3}\s*日(?:清晨|早上|上午|午后|傍晚|夜里|深夜|子时|亥时|夜)")
DIALOGUE_SPAN = re.compile(r"“[^”\n]{1,300}”|「[^」\n]{1,300}」|\"[^\"\n]{1,300}\"")
NARRATION_QUOTE_SPAN = re.compile(
    r"“[^”\n]{1,300}”|「[^」\n]{1,300}」|『[^』\n]{1,300}』|‘[^’\n]{1,300}’|\"[^\"\n]{1,300}\"|'[^'\n]{1,300}'"
)
FIRST_PERSON_PRONOUN = re.compile(r"(?<![自忘无本真非大小故敌彼你卿])我(?:们)?(?![国家省市军行素见诈活])|咱们")
UNQUOTED_SPEECH = re.compile(r"(?:扯动嘴唇|动了动嘴唇|低声(?:说|道)|开口(?:说|道)|脱口而出)[：:]")
DIRECT_SPEECH = re.compile(
    r"(?:说|说完|说道|问|问道|答道|喊|喊道|吼道|叫道|回道|低语|嘀咕|脱口而出|开口|冷声道|低声道)"
    r"[：:]\s*(?=[我你咱您别快给听滚还谁])"
)
THOUGHT_CUE = re.compile(
    r"(?:内心|心里|心中|心底|脑子里|脑海里|脑海中)[^，。！？：:\n]{0,14}"
    r"(?:吐槽|嘀咕|咆哮|腹诽|暗想|想着|默念|编排|骂道|炸开了锅|叫苦|嘲讽|喊道|暗道)"
    r"[^，。！？：:\n]{0,6}[：:。！]$|(?:心声|暗忖|心想)[：:]$")
THOUGHT_REPLY = re.compile(r"(?:听(?:见|到)|传来|响起).{0,15}(?:心声|吐槽|腹诽)")
THOUGHT_SPAN = re.compile(r"【[^【】\n]+】")
THIRD_PERSON_PRONOUN = re.compile(r"(?<![其利排无])他(?![们人日乡处山])|她(?!们)")
PURE_INVESTIGATIVE_GENRES = ("悬疑", "刑侦", "推理", "探案")
NON_PROCEDURAL_CORE_GENRES = (
    "言情", "现言", "古言", "甜宠", "婚恋", "豪门", "总裁", "恋爱", "前男友", "先婚后爱",
    "仙侠", "玄幻", "修真", "高武", "都市脑洞", "系统", "爽文", "年代", "种田", "宫斗", "宅斗",
)
BUREAUCRACY_TERMS = re.compile(
    r"审计|报备(?:表|单|函)?|核销|复印件|收讫单|退约签|补契|编号规则|调阅(?:确认|申请|记录)?|"
    r"档案(?:查验|审核|室|编号|归档)|登记表|签字盖章|卷宗(?:审核|复核|编号)?|台账|凭证|回执|"
    r"问询函|质询函?|文号|封条|封筒|抄送|复核人|批文|审批(?:流|单|表|流程)|流转单|签收单|交接单|"
    r"盖公章|走流程|合规审查|账目核对|对账单|备查簿"
)
ROMANCE_CUES = re.compile(
    r"吻|抱|牵手|贴近|耳边|低声|心软|吃醋|吃味|告白|心动|发烫|委屈|偏爱|护着|失控|眼红|"
    r"别走|留下来|喜欢|爱|离婚|求婚|前男友|前妻|暧昧|试探|冷战|拉扯"
)
XIANXIA_CUES = re.compile(
    r"灵气|剑气|法宝|丹药|境界|筑基|金丹|元婴|渡劫|功法|宗门|剑意|灵力|突破|阵法|神识|妖兽|秘境|修为|血脉"
)
CAREER_CONFRONTATION_CUES = re.compile(
    r"当众|揭穿|反杀|打脸|撕毁|拍在桌上|变了脸色|哑口无言|全场寂静|热搜|撤资|解约|夺权|"
    r"董事局|停职|开除|胜诉|落马|竞标|拿下标|签约|收购|暴跌|危机|逼宫|摊牌|质问|冷笑|掀翻|彻底翻盘"
)
SYSTEM_CUES = re.compile(
    r"系统|面板|属性|奖励|积分|抽奖|商城|签到|任务完成|叮|宿主|新手礼包|技能点|返现|倍率|冷却"
)
APOCALYPSE_CUES = re.compile(
    r"物资|囤货|庇护所|安全屋|丧尸|极寒|高温|暴雨|异能|晶核|空间|防爆门|发电机|冷库|断粮|武装|车队"
)
ERA_CUES = re.compile(
    r"工分|粮票|布票|供销社|知青|大队长|公社|摆摊|个体户|分家|大院|军区|下乡|高考|万元户|车间|厂长"
)
FUTURE_SETTING_CUES = re.compile(r"未来|科幻|星际|赛博|机甲|深空|末世|末日|废土|天灾|极寒|丧尸|避难所|囤货")
FUTURE_ERA_DRIFT = re.compile(r"一炷香|本帅(?!哥|气)|短铳|银元(?!素)|粮票|终身事业共同体")
PALACE_CUES = re.compile(
    r"请安|禁足|掌家|中馈|嫁妆|嫡庶|姨娘|世子|侯府|祠堂|诰命|太后|后宫|杖责|赐婚|休书|和离|对牌"
)

CANONICAL_PLOT_FUNCTION_RULES = (
    ("程序手续", re.compile(r"程序|手续|报备|查账|审计|核对|公文|归档|审批|流程|文书")),
    ("案件查证", re.compile(r"查证|调查|线索|搜证|推理|勘验|审讯|取证|盘问|追踪")),
    ("身份冲突", re.compile(r"打脸|交锋|冲突|对峙|反击|拆穿|揭穿|压制|博弈|立威|翻脸|摊牌")),
    ("关系推进", re.compile(r"关系|感情|情感|拉扯|升温|试探|吃醋|和解|同盟|决裂|表白|心动|护短")),
    ("能力成长", re.compile(r"成长|升级|突破|觉醒|修炼|领悟|晋升|系统|加点|炼化")),
    ("资源获取", re.compile(r"资源|囤货|收益|赚钱|订单|夺宝|签约|入账|物资|交易|捡漏")),
    ("战斗博弈", re.compile(r"战斗|厮杀|比武|副本|闯关|围剿|突围|对决|反杀|防守")),
    ("危机降临", re.compile(r"危机|遇袭|设局|陷害|受阻|反扑|绝境|暴露|倒计时|变故")),
    ("布局蓄势", re.compile(r"铺垫|蓄势|布局|潜伏|筹备|整顿|结盟|谋划")),
    ("秘密揭晓", re.compile(r"揭秘|真相|掉马|身世|底牌|曝光|反转")),
    ("终局兑现", re.compile(r"终局|收束|大结局|决战|清算|完结|落幕")),
)


def canonical_plot_function(tag):
    text = str(tag or "").strip()
    for canonical_name, pattern in CANONICAL_PLOT_FUNCTION_RULES:
        if pattern.search(text):
            return canonical_name
    return text


def leak_matches(body, titles=()):
    """Detect leaked chapter headers, fourth-wall chapter references, and log-style day stamps."""
    hits = []
    for pattern in (LEAK_CHAPTER_HEADING, LEAK_DAY_LOG):
        for match in pattern.finditer(body or ""):
            if pattern is LEAK_CHAPTER_HEADING and not body[:match.start()].strip():
                continue
            text = match[0].strip()
            if text and text not in hits:
                hits.append(text)
    for hit in prose_evidence.meta_references(body or "",titles):
        if not any(hit in old for old in hits):
            hits.append(hit)
    return hits


def _clean_narration_lines(body, *, mind_reading=False):
    """Return non-dialogue narration lines after stripping paired quotes and skipping lines with unclosed quotes."""
    out = []
    lines = [line for line in (body or "").splitlines() if line.strip()]
    quoted = re.compile(r"“[^“”]*”|「[^「」]*」|『[^『』]*』|‘[^‘’]*’")
    # Keep line positions so a continuation of quoted speech cannot become narration.
    narration = quoted.sub(lambda m: "\n" * m[0].count("\n"), "\n".join(lines)).split("\n")
    for index,raw_ln in enumerate(lines):
        previous = lines[index-1].strip() if index else ""
        following = lines[index+1][:80] if index+1 < len(lines) else ""
        if THOUGHT_SPAN.fullmatch(raw_ln.strip()):
            lead_in = "\n".join(lines[max(0,index-3):index])
            if (re.search(r"发件人[：:]|发信人[：:]",lead_in)
                    or (re.search(r"短信|消息|留言|来信",lead_in)
                        and re.search(r"收到|发来|弹出|弹了出来|跳出|显示",lead_in))):
                continue
        stripped = NARRATION_QUOTE_SPAN.sub("", narration[index])
        # A bracket by itself does not identify a speaker. Use explicit narrative
        # cues or the book's established convention and keep the text outside it.
        if "【" in stripped and (mind_reading or THOUGHT_CUE.search(previous)
                or THOUGHT_REPLY.search(following) or re.search(r"心声|心里|内心|腹诽",stripped.split("【",1)[0])):
            stripped = THOUGHT_SPAN.sub("", stripped)
        if THOUGHT_CUE.search(previous) and THOUGHT_REPLY.search(following):
            continue
        for colon in re.finditer("[：:]",stripped):
            if THOUGHT_CUE.search(stripped[:colon.end()]):
                stripped = stripped[:colon.end()]
                break
        if speech := UNQUOTED_SPEECH.search(stripped):
            stripped = stripped[:speech.end()]
        if any(q in stripped for q in ("“", "”", "「", "」", "『", "』")):
            continue
        if stripped.strip():
            out.append((raw_ln.strip(), stripped))
    return out


def detect_pov(body, role_names=(), *, mind_reading=False):
    """Count narrative POV markers outside quoted dialogue."""
    clean_lines = _clean_narration_lines(body, mind_reading=mind_reading)
    narration = "\n".join(s for _, s in clean_lines)
    narration_len = len(normalized(narration))
    first_count = len(FIRST_PERSON_PRONOUN.findall(narration))
    third_count = len(THIRD_PERSON_PRONOUN.findall(narration))
    names = [n.strip() for n in role_names if isinstance(n, str) and len(n.strip()) >= 2]
    hero_name = names[0] if names else ""
    hero_count = narration.count(hero_name) if hero_name else 0
    slip_quote = next((orig[:120] for orig, s in clean_lines if FIRST_PERSON_PRONOUN.search(s)), "")
    return {"narration_len": narration_len, "first_count": first_count, "third_count": third_count,
            "hero_name": hero_name, "hero_count": hero_count, "slip_quote": slip_quote}


def pov_mismatch_issue(p, number, body):
    """Block abrupt mid-book POV switches AND third-person narration slipping into first-person '我' (#30)."""
    names = [r.get("name") for r in (p.get("role_cards") or []) if isinstance(r, dict)]
    names += [e.get("name") for e in (narrative.contract(p).get("entities") or []) if isinstance(e, dict)]
    mind_reading = any(word in str(p.get(k) or "") for k in ("title","seed","prose_rules")
                       for word in ("心声","读心","内心独白"))
    cur = detect_pov(body, names, mind_reading=mind_reading)
    if cur["narration_len"] < 200:
        return None
    rules_blob = f"{p.get('seed', '')} {p.get('prose_rules') or ''}"
    viewpoint = None
    if p.get("work_type") == "short_story":
        from short_story import resolve_viewpoint
        viewpoint = resolve_viewpoint(p)
    if 1 <= number <= len(p.get("chapters", [])):
        # An explicit chapter POV can legitimately differ from the opening chapters.
        guidance = (p["chapters"][number-1].get("prose_rules") or {}).get("guidance", "")
        choices = re.findall(r"(?:^|[，。；、：:\n])\s*(?:本章\s*)?(?:采用|切换为|使用|保持|以|用|限用|坚持)?\s*(第[一三]人称)", guidance)
        if len(set(choices)) == 1:
            viewpoint = "first" if choices[0] == "第一人称" else "third"
    explicit_first_person = viewpoint=="first" or (viewpoint!="third" and "第一人称" in rules_blob)

    baseline = []
    if number > 2:
        for ch in p.get("chapters", [])[:min(2, number - 1)]:
            if not (ch.get("body") or "").strip():
                continue
            stat = detect_pov(ch["body"], names, mind_reading=mind_reading)
            if stat["narration_len"] >= 200:
                baseline.append(stat)

    is_first_book = viewpoint!="third" and bool(baseline) and all(
        s["first_count"] >= 8 and (not s["hero_name"] or s["first_count"] > s["hero_count"])
        for s in baseline
    )
    is_third_book = viewpoint=="third" or (viewpoint!="first" and (
        (bool(baseline) and all(s["first_count"] == 0 for s in baseline))
        or (not explicit_first_person and not is_first_book
            and ((cur["third_count"] + cur["hero_count"]) >= 12
                 or (cur["third_count"] >= 4 and (cur["third_count"] + cur["hero_count"]) >= cur["first_count"])
                 or (cur["narration_len"] >= 300 and cur["first_count"] <= 3)))
    ))
    clearly_third=cur["hero_count"]+cur["third_count"]>=6
    if cur["first_count"]<=1 and (viewpoint=="first" and clearly_third or is_first_book and (
            cur["hero_count"]>=6 or (not cur["hero_name"] and cur["first_count"]==0))):
        quote = next((ln.strip()[:120] for ln in (body or "").splitlines() if ln.strip()), (body or "")[:120])
        return {"severity": "blocking", "category": "continuity", "origin": "code", "quote": quote,
                "source_ids": [], "reason": "作品要求第一人称叙事，本段出现了以第三人称跟随主角的旁白，请统一视角。"}
    if is_third_book and cur["first_count"] >= 1:
        quote = cur["slip_quote"] or next((ln.strip()[:120] for ln in (body or "").splitlines()
                                           if FIRST_PERSON_PRONOUN.search(NARRATION_QUOTE_SPAN.sub("", ln))), (body or "")[:120])
        reason = (f"第三人称叙述层混入第一人称代词「我/我们」（共 {cur['first_count']} 处）。"
                  "先查漏引号的台词、心声和通讯内容，保留说话人的自称并标明边界。仅把确属旁白的第一人称改回姓名或他/她。")
        return {"severity": "blocking", "category": "continuity", "origin": "code", "quote": quote,
                "source_ids": [], "reason": reason}
    return None


def worldview_drift_issue(project, number, body, *, profile=None):
    """Keep the legacy genre overlay from mistaking military or high-martial books for sci-fi."""
    import editorial_profiles as profiles

    if not (terms := list(dict.fromkeys(FUTURE_ERA_DRIFT.findall(body or "")))):
        return None
    project = project or {}
    profile = profile or profiles.resolve_book_profile(project)
    if profile["era_key"] != "future_scifi":
        return None
    genre_era = profiles.resolve_era_axis(project.get("genre") or "")["key"]
    if genre_era in {"ancient", "republic", "era_retro", "fantasy_world"}:
        return None
    if (profiles.resolve_era_axis(project)["key"] != "future_scifi"
            and not FUTURE_SETTING_CUES.search(profiles._lane_text(project))):
        return None
    return {
        "chapter": number, "severity": "blocking", "category": "rules", "origin": "code",
        "quote": terms[0], "source_ids": [], "code": "worldview_drift",
        "reason": f"科幻/末世时空混入违和用语（{'、'.join(terms)}），请换成符合本书设定的计时、称谓、器物或社会制度。",
    }


def bureaucracy_issue(p, number, body):
    """Detect paperwork/audit drift and genre-promise starvation without exempting workplace romance."""
    launch = p.get("launch") or {}
    tags = launch.get("tags") if isinstance(launch.get("tags"), list) else []
    genre_text = " ".join([
        str(p.get("genre") or ""),
        str(launch.get("position") or ""),
        " ".join(str(t) for t in tags),
    ])
    pure_investigative = (
        any(k in genre_text for k in PURE_INVESTIGATIVE_GENRES)
        and not any(k in genre_text for k in NON_PROCEDURAL_CORE_GENRES)
    )
    text = body or ""
    hits = len(BUREAUCRACY_TERMS.findall(text))
    chapters = p.get("chapters") or []
    prev_body = chapters[number - 2].get("body", "") if number >= 2 and number - 2 < len(chapters) else ""
    prev_hits = len(BUREAUCRACY_TERMS.findall(prev_body)) if prev_body else 0
    density = hits * 1000.0 / max(400, len(normalized(text)))

    is_romance = any(k in genre_text for k in ("言情", "现言", "古言", "甜宠", "婚恋", "豪门", "总裁", "恋爱", "前男友", "先婚后爱"))
    is_xianxia = any(k in genre_text for k in ("仙侠", "玄幻", "修真", "高武"))
    is_system = "系统" in genre_text and "无系统" not in genre_text
    is_apocalypse = any(k in genre_text for k in ("末世", "末日", "极寒", "囤货", "天灾", "废土", "丧尸"))
    is_era = any(k in genre_text for k in ("年代", "知青", "七零", "八零", "种田"))
    is_palace = any(k in genre_text for k in ("宫斗", "宅斗", "古言", "世家", "后宅"))
    has_career_tag = any(k in genre_text for k in ("职场", "商战", "事业", "律政", "金融", "投行", "法医", "权谋", "官场"))
    has_confrontation = bool(CAREER_CONFRONTATION_CUES.search(text))
    starved = (
        (is_romance and not ROMANCE_CUES.search(text) and not has_confrontation)
        or (is_xianxia and not XIANXIA_CUES.search(text) and not has_confrontation)
        or (is_system and not SYSTEM_CUES.search(text) and not has_confrontation)
        or (is_apocalypse and not APOCALYPSE_CUES.search(text) and not has_confrontation)
        or (is_era and not ERA_CUES.search(text) and not has_confrontation)
        or (is_palace and not PALACE_CUES.search(text) and not has_confrontation)
    )

    if pure_investigative:
        if hits < 14:
            return None
        blocking = prev_hits >= 14
        reason = (
            f"纯探案题材连续两章极高频出现公文查账词（上章{prev_hits}次、本章{hits}次），"
            "请减少流程文书堆砌，改为现场博弈与行动取证。"
            if blocking else
            f"单章高频出现公文查账词（{hits}次），下章请避免继续罗列卷宗与流程。"
        )
    elif has_career_tag and not starved:
        if hits < 10:
            return None
        blocking = hits >= 18 or (hits >= 10 and prev_hits >= 10)
        reason = (
            f"虽含职场/商战当众交锋，但公文流程词仍超高频（上章{prev_hits}次、本章{hits}次），"
            "请压缩手续条款罗列，把篇幅留给结果反转与情绪碰撞。"
            if blocking else
            f"商战/行业线单章公文术语偏多（{hits}次），下章注意控制表单描写比例。"
        )
    else:
        warn_hit = 5 if starved else 6
        if hits < warn_hit and not (hits >= 5 and density >= 3.5):
            return None
        blocking = hits >= 14 or (hits >= warn_hit and prev_hits >= warn_hit)
        starved_note = "且缺乏情感拉扯/核心爽点，" if starved else ""
        if blocking:
            reason = (
                f"本章高频出现公文查账词（上章{prev_hits}次、本章{hits}次），{starved_note}"
                "严重偏离题材主线，必须立刻切回人物情感互动、利益冲突或核心爽点。"
            )
        else:
            reason = (
                f"本章出现公文查账词偏多（{hits}次），{starved_note}"
                "下章严禁继续核对单据与档案流程。"
            )

    sample_line = next((ln.strip()[:120] for ln in text.splitlines() if BUREAUCRACY_TERMS.search(ln)), text[:120])
    return {
        "severity": "blocking" if blocking else "warning",
        "category": "progression",
        "origin": "code",
        "quote": sample_line,
        "source_ids": [],
        "reason": reason,
    }


GEMINI_CLICHE_TERMS = (
    "骤然", "一丝", "冰冷的", "死寂", "赫然",
    "瞳孔骤缩", "呼吸一滞", "空气仿佛凝固", "嘴角勾起一抹",
    "眼神微眯", "深吸一口气", "不由得", "心中暗道",
)
DASH_PATTERN = re.compile(r"—+|－{2,}")
DIALOGUE_ADVISORY_FLAGS = frozenset({"opening_dialogue_low", "dialogue_starved"})


def prose_texture_issue(body, p=None, number=None):
    """Turn 4-layer editorial profile + statistical AIGC/dialogue/genre signals into active chapter-level governance."""
    import editorial_profiles as profiles
    import submission_review

    text = body or ""
    m = submission_review.prose_texture_metrics(text)
    prof = profiles.resolve_book_profile(p)
    chapters = (p or {}).get("chapters") or []
    current_ch = chapters[number - 1] if (number and 1 <= number <= len(chapters)) else {"number": number or 0}
    scene_type = profiles.infer_scene_type(current_ch, prof)
    scene_label = profiles.SCENE_TYPES.get(scene_type, scene_type)
    _, _, scene_warn_floor = profiles.scene_dialogue_bounds(prof, scene_type)

    flags = []
    tips = []
    safety_blocking = False

    if m["chars"] >= 1200 and m["distinct_paragraphs"] >= 8:
        if m["distinct_paragraphs"] >= 10 and m["dialogue_ratio"] < 0.04:
            flags.append("narration_wall")
            tips.append(f"对白过少(仅{m['dialogue_ratio']*100:.1f}%)，须转为当场对话交锋")
        elif number and number <= 3 and m["dialogue_ratio"] < prof["opening_dialogue_floor"]:
            flags.append("opening_dialogue_low")
            tips.append(
                f"本章对白占比 {m['dialogue_ratio']:.1%}，低于{prof['channel']}开篇参考线 "
                f"{prof['opening_dialogue_floor']:.0%}，可视情节加强当面交锋"
            )
        elif m["dialogue_ratio"] < scene_warn_floor:
            flags.append("dialogue_starved")
            tips.append(
                f"「{scene_label}」章型对白偏低(仅{m['dialogue_ratio']*100:.1f}%，低于本型底线 "
                f"{int(scene_warn_floor*100)}%)，须安排角色当场对话拉扯"
            )

    # Point 3: Anti-"study meeting / ledger recap bloat" & flat chapter tail hook checks
    if m["chars"] >= 1200:
        if m.get("static_meeting_hits", 0) >= 5 and m.get("kinetic_conflict_hits", 0) <= 1:
            flags.append("static_meeting_flow")
            tips.append(
                f"静态「书房开会/盘账复盘」痕迹过重({m['static_meeting_hits']}处)且缺现场动作冲突，"
                "须把商议定计改为现场突发变故、试探对峙或即时行动后果"
            )
        planned_total = (
            (p.get("chapter_count_override") or max(len(chapters), (int(p.get("goal") or 0) + max(1, int(p.get("chapter_size") or 2500)) - 1) // max(1, int(p.get("chapter_size") or 2500))))
            if isinstance(p, dict) else 0
        )
        is_finale = bool(number and planned_total and number >= planned_total)
        if not is_finale and m.get("flat_tail_hook"):
            flags.append("flat_chapter_tail")
            tips.append("章尾落入「回房歇息/散会/静待明日」平淡收束，下一章用本频道的钩子把行动结果或局势变化写实")

    # L2 Genre overlay checks (safety redline / scifi tech-manual / era or xianxia jargon)
    for g_issue in profiles.check_genre_jargon(text, prof, m["dialogue_ratio"]):
        flags.append(g_issue["code"])
        tips.append(g_issue["detail"])
        if g_issue["severity"] == "blocking":
            safety_blocking = True

    # Flag consecutive low dialogue across the two scene types or below the channel threshold.
    if m["chars"] >= 1200 and p and number and number >= 2 and number - 2 < len(chapters):
        prev_ch = chapters[number - 2]
        prev_body = prev_ch.get("body", "")
        if len(normalized(prev_body)) >= 1200:
            prev_m = submission_review.prose_texture_metrics(prev_body)
            prev_scene = profiles.infer_scene_type(prev_ch, prof)
            _, _, prev_warn_floor = profiles.scene_dialogue_bounds(prof, prev_scene)
            both_below_scene = (m["dialogue_ratio"] < scene_warn_floor and prev_m["dialogue_ratio"] < prev_warn_floor)
            both_below_channel = (
                m["dialogue_ratio"] < prof["consec_dialogue_floor"]
                and prev_m["dialogue_ratio"] < prof["consec_dialogue_floor"]
            )
            if both_below_scene or both_below_channel:
                if not (DIALOGUE_ADVISORY_FLAGS | {"narration_wall"}).intersection(flags):
                    flags.append("dialogue_starved")
                tips.append(
                    f"连续两章对白偏低(上章{prev_m['dialogue_ratio']*100:.1f}%、本章{m['dialogue_ratio']*100:.1f}%，"
                    f"{prof['channel']}连章底线 {int(prof['consec_dialogue_floor']*100)}%)"
                )

    if not flags:
        return None
    paragraphs = [ln.strip() for ln in text.splitlines() if ln.strip()]
    quote = (paragraphs[0][:120] if paragraphs else text[:120])
    return {
        "severity": "blocking" if safety_blocking else "warning",
        "category": "clarity",
        "origin": "code",
        "quote": quote,
        "source_ids": [],
        "texture_flags": flags,
        "reason": ("触发四层门禁红线，必须处理：" if safety_blocking else "正文表达建议：")
                  + "；".join(tips) + "。",
    }


def refresh_dialogue_rejection(p, number, body, receipt):
    """Recheck a saved, same-text rejection that was caused only by the old dialogue rule."""
    if (receipt.get("version") != VERSION or receipt.get("body_hash") != sig(body)
            or receipt.get("plan_hash") != plan_hash(p, number)
            or receipt.get("dependency_hash") != dependency_hash(p, number)
            or not all((receipt.get("checks") or {}).get(key) is True for key in CHECKS)):
        return None
    issues = receipt.get("issues", [])
    blockers = [row for row in issues if row.get("severity") == "blocking"]
    if len(blockers) != 1:
        return None
    blocker = blockers[0]
    flags = set(blocker.get("texture_flags") or [])
    if (blocker.get("origin") != "code" or blocker.get("category") != "clarity"
            or not flags or not flags <= DIALOGUE_ADVISORY_FLAGS):
        return None
    current_issue = prose_texture_issue(body, p, number)
    if not current_issue or current_issue["severity"] != "warning":
        return None
    return receipt | {"issues": [current_issue if row is blocker else row for row in issues],
                      "texture_flags": current_issue["texture_flags"], "passed": True}


class AuditError(ValueError):
    pass


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def normalized(text):
    return "".join(text.split())


def has_quote(body, quote):
    if not isinstance(quote, str):
        return False
    norm_q = normalized(quote)
    if not (4 <= len(norm_q) <= 240):
        return False
    norm_b = normalized(body)
    if norm_q in norm_b:
        return True
    # Ellipsis-tolerant ordered segment match (handles quotes containing ... or ……)
    if "..." in quote or "……" in quote or "…" in quote:
        parts = [normalized(seg) for seg in re.split(r"\.{3,}|…+", quote) if len(normalized(seg)) >= 4]
        if len(parts) >= 2:
            pos = 0
            for idx_seg, part in enumerate(parts):
                idx = norm_b.find(part, pos)
                if idx < 0 or (idx_seg > 0 and idx - pos > 320):
                    return False
                pos = idx + len(part)
            return True
    return False


def _plan_basis(p, include_contract):
    material = {key: p.get(key) for key in (
        "seed", "bible", "master_outline", "role_cards", "prose_rules", "anchors",
        "chapter_count_override", "goal", "chapter_size",
    )}
    if include_contract:
        material["story_contract"] = narrative.contract(p)
    if p.get("work_type") == "short_story":
        material["viewpoint"] = p.get("viewpoint")
    return material | canon_context(p)


def _plan_fingerprint(p, number, *, include_contract, basis=None):
    c = p["chapters"][number - 1]
    outline = c.get("outline")
    if c.get("split_outline"):
        from candidate_split import effective_outline
        outline = effective_outline(c)
    material = _plan_basis(p, include_contract) if basis is None else basis
    return sig(packed(material | {"outline":outline, "rules":c.get("prose_rules"),
                                  "author_state":c.get("cast_manual", [])}))


def plan_content_hash(p, number):
    """Hash actual outline/rules/bible/seed content WITHOUT plan_audit metadata (story_contract)."""
    return _plan_fingerprint(p, number, include_contract=False)


def plan_hash(p, number):
    return _plan_fingerprint(p, number, include_contract=True)


def body_receipt(chapter):
    """Return the plotted evidence only when it still describes this exact manuscript."""
    audit = chapter.get("plot_audit") or {}
    return audit if audit.get("passed") and audit.get("body_hash") == body_hash(chapter.get("body", "")) else {}


def direct_dependents(p, changed_numbers):
    """Find explicit consumers of the original receipts, even for outline-only edits."""
    changed = set(changed_numbers)
    if not changed:
        return set()
    sources, threads, uids, affected = set(), set(), set(), set()
    for c in p["chapters"][min(changed) - 1:]:
        number = c["number"]
        audit = c.get("plot_audit") or {}
        if number in changed:
            if c.get("uid"):
                uids.add(c["uid"])
            for section in ("facts", "events", "threads"):
                ids = {row["id"] for row in audit.get(section, []) if row.get("id")}
                sources.update(ids)
                if section == "threads":
                    threads.update(ids)
            continue
        if not c.get("body", "").strip():
            continue
        if (any(row.get("id", row.get("fact_id")) in sources for row in audit.get("preconditions", []))
                or any(sources.intersection(row.get("source_ids", [])) for row in audit.get("issues", []))
                or any(ref.get("chapter") in changed and ref["chapter"] < number
                       for issue in audit.get("issues", []) for ref in issue.get("related", []))
                or any(row.get("id") in threads for row in audit.get("threads", []))
                or c.get("serial_pair_previous") in uids
                or number - 1 in changed and (audit.get("pair_pacing") or {}).get("previous_quote")):
            affected.add(number)
    return affected


_EXPORT_FIELDS = {
    "facts": ("kind", "holder", "subject", "field", "value", "entity_id"),
    "events": ("subject", "field", "from", "to", "type", "subject_role", "amount"),
    "threads": ("id", "status", "due", "resolution"),
}


def export_key(section, row):
    """The same typed interface drives prefix hashes, stable IDs and targeted invalidation."""
    values = []
    attr = row.get("field", "")
    for field in _EXPORT_FIELDS[section]:
        value = row.get(field, 0 if field == "due" else "")
        if isinstance(value, str):
            value = normalized(value)
            if attr in evidence.LOCATIONS or attr in evidence.RANKS:
                if field == "field":
                    value = "位置" if attr in evidence.LOCATIONS else "境界"
                elif field in {"value", "from", "to"}:
                    value = evidence.normalized_state(row.get("subject",""), attr, value) or value
        if field in {"due", "amount"} and str(value).isdecimal():
            value = int(value)
        values.append(value if isinstance(value, str) else packed(value))
    return tuple(values)


def core_exports(audit):
    # Quotes, summaries, explanatory labels and generated source IDs are not state.
    # A later stage of the same thread keeps its address but may change its status.
    return {section: {export_key(section, row): row for row in audit.get(section, [])
                      if isinstance(row, dict)} for section in _EXPORT_FIELDS}


def ledger_export_hash(audit):
    """Digest a set, independent of extraction order and repeated identical rows."""
    if not isinstance(audit, dict) or not audit.get("passed"):
        return ""
    return sig(packed({k: sorted(rows) for k, rows in core_exports(audit).items()}))


def witness_contexts(body, quote):
    """Find the sentences supporting a literal ledger citation, including its qualifiers."""
    text = normalized(body)
    needle = normalized(quote or "")
    if not needle:
        return set()
    # Keep paragraph boundaries even when prose has no terminal punctuation.
    boundaries = [0]
    for piece in re.finditer(r"[^。！？!?；;\r\n]+[。！？!?；;]*|[。！？!?；;]+", body):
        boundaries.append(boundaries[-1] + len(normalized(piece[0])))
    contexts = set()
    for match in re.finditer(re.escape(needle), text):
        left = bisect_right(boundaries, match.start()) - 1
        right = bisect_left(boundaries, match.end())
        contexts.add(text[boundaries[left]:boundaries[right]])
    return contexts


def _update_semantic_dependency(h, c):
    receipt = c.get("plot_audit") or {}
    # Frozen imports may have no receipt, so the body is their historical baseline.
    export = ("frozen-" + body_hash(c["body"]) if c.get("legacy_frozen") and not body_receipt(c)
              else ledger_export_hash(receipt))
    h.update(packed({"uid": c.get("uid"), "number": c["number"], "export": export,
                     "manual": c.get("cast_manual", [])}).encode("utf-8"))


def same_record(left, right):
    """Compare JSON values without conflating true, 1 and 1.0."""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_record(value, right[key]) for key, value in left.items())
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(same_record(a, b) for a,b in zip(left,right))
    if isinstance(left, float) and left == 0 == right:
        return str(left) == str(right)
    return left == right


def _dependency_prefix(p, through, *, semantic=False):
    """Reuse SHA-256 states while the actual chapter inputs still match."""
    cache = getattr(_prefix_cache, "projects", None)
    if cache is None:
        cache = _prefix_cache.projects = OrderedDict()
    key = (p.get("id", id(p)), semantic)
    entries = cache.setdefault(key, [])
    cache.move_to_end(key)
    if len(cache) > 4:
        cache.popitem(last=False)
    h = hashlib.sha256()
    hashes = [h.hexdigest()]
    update = _update_semantic_dependency if semantic else _update_dependency
    for index, c in enumerate(p["chapters"][:through]):
        fields = (c.get("uid"), c["number"], c["body"], c.get("plot_audit"), c.get("cast_manual", []))
        fields += (c.get("legacy_frozen"),) if semantic else (c.get("outline"), c.get("prose_rules"))
        if index < len(entries):
            original, state, digest = entries[index]
            if same_record(fields, original):
                h = state
                hashes.append(digest)
                continue
            del entries[index:]
        h = h.copy()
        update(h, c)
        digest = h.hexdigest()
        entries.append((deepcopy(fields), h, digest))
        hashes.append(digest)
    return hashes


def semantic_dependency_hashes(p, through):
    return _dependency_prefix(p, through, semantic=True)


def semantic_dependency_hash(p, number):
    return semantic_dependency_hashes(p, number - 1)[-1]


def dependency_hash(p, number):
    # Include receipts and author corrections: extracting a previously missed
    # fact must invalidate later receipts, even when the old prose is unchanged.
    return dependency_hashes(p, number - 1)[-1]


def dependency_hashes(p, through):
    return _dependency_prefix(p, through)


def iter_dependency_hashes(p, through):
    """Yield each prefix before consuming its next (possibly updated) receipt."""
    h = hashlib.sha256()
    yield h.hexdigest()
    for c in p["chapters"][:through]:
        _update_dependency(h, c)
        yield h.hexdigest()


def _update_dependency(h, c):
    h.update(packed({"uid": c.get("uid"), "number": c["number"], "body": body_hash(c["body"]),
                     "audit": sig(packed(c.get("plot_audit"))),
                     "outline": c.get("outline"), "rules": c.get("prose_rules"),
                     "manual": c.get("cast_manual", [])}).encode("utf-8"))


def frozen_current(p, number, *, plan_basis=None):
    """Only the exact, explicitly frozen manuscript and plan can bypass review."""
    c = p["chapters"][number - 1]
    body = c.get("body") or ""
    return bool(c.get("legacy_frozen") is True and not c.get("fact_recheck_required")
                and body.strip() and c.get("frozen_body_hash") == body_hash(body)
                and c.get("frozen_plan_hash")
                and c["frozen_plan_hash"] == _plan_fingerprint(
                    p, number, include_contract=True, basis=plan_basis))


def frozen_numbers(p, chapters):
    """Check a manuscript sample against the full book's plan, built once."""
    candidates = [c["number"] for c in chapters if c.get("legacy_frozen") is True
                  and c.get("frozen_body_hash") and c.get("frozen_plan_hash")]
    if not candidates:
        return set()
    basis = _plan_basis(p, True)
    return {n for n in candidates if frozen_current(p, n, plan_basis=basis)}


def current(p, number, dependencies=None, sem_dependencies=None, *, plan_basis=None):
    c = p["chapters"][number - 1]
    if c.get("fact_recheck_required"):
        return False
    if frozen_current(p, number, plan_basis=plan_basis):
        return True
    a = c.get("plot_audit") or {}
    if not (c.get("body", "").strip() and a.get("version") == VERSION and a.get("passed")
            and a.get("body_hash") == body_hash(c["body"])):
        return False
    # A lost plan receipt is recoverable when its signed underlying content still matches.
    expected = _plan_fingerprint(p, number, include_contract=True, basis=plan_basis)
    plan_ok = (a.get("plan_hash") == expected
               or not p.get("plan_audit") and a.get("plan_content_hash") == plan_content_hash(p, number))
    if not plan_ok:
        return False
    dep = dependencies[number - 1] if dependencies is not None else dependency_hash(p, number)
    if a.get("dependency_hash") == dep:
        return True
    sem_dep = sem_dependencies[number - 1] if sem_dependencies is not None else semantic_dependency_hash(p, number)
    return bool(a.get("semantic_dependency_hash") and a.get("semantic_dependency_hash") == sem_dep)


def rebase_plan_hashes(p):
    """Refresh plan_hash ONLY on chapters whose underlying outline/rules/bible content remained unchanged."""
    chapters = p.get("chapters") or []
    original_dependencies = dependency_hashes(p, len(chapters))
    semantic = semantic_dependency_hashes(p, len(chapters))
    chain = hashlib.sha256()
    rebased = 0
    migrated_dependencies = []
    verified_prefix = True
    for i, c in enumerate(chapters):
        a = c.get("plot_audit") or {}
        if (verified_prefix and a.get("passed") and not c.get("fact_recheck_required")
                and a.get("body_hash") == sig(c.get("body", ""))
                and (a.get("dependency_hash") == original_dependencies[i]
                     or a.get("semantic_dependency_hash") == semantic[i])):
            content = plan_content_hash(p, c["number"])
            plan = plan_hash(p, c["number"])
            # Receipts without a historical content hash can prove the plan only
            # by matching the original plan hash (including its audited contract).
            if a.get("plan_content_hash") == content or a.get("plan_hash") == plan:
                if a.get("plan_hash") != plan or a.get("plan_content_hash") != content:
                    a.update(plan_hash=plan, plan_content_hash=content)
                    rebased += 1
                a.update(dependency_hash=chain.hexdigest(), semantic_dependency_hash=semantic[i])
        migrated_dependencies.append(chain.hexdigest())
        verified_prefix = verified_prefix and current(p, c["number"], migrated_dependencies, semantic)
        _update_dependency(chain, c)
    return rebased


def backfill_semantic_hashes(p):
    """Migrate only receipts whose original strict dependency chain still verifies."""
    chapters = p.get("chapters") or []
    if not any(c.get("plot_audit") and not c["plot_audit"].get("semantic_dependency_hash") for c in chapters):
        return False
    original = dependency_hashes(p, len(chapters))
    semantic = semantic_dependency_hashes(p, len(chapters))
    chain = hashlib.sha256()
    changed = False
    for i, c in enumerate(chapters):
        a = c.get("plot_audit") or {}
        if (a.get("dependency_hash") == original[i]
                and not c.get("fact_recheck_required") and a.get("passed")
                and a.get("body_hash") == sig(c.get("body", ""))
                and (not a.get("semantic_dependency_hash")
                     or a["semantic_dependency_hash"] == semantic[i])):
            if a.get("semantic_dependency_hash") != semantic[i] or a["dependency_hash"] != chain.hexdigest():
                a.update(semantic_dependency_hash=semantic[i], dependency_hash=chain.hexdigest())
                changed = True
        _update_dependency(chain, c)
    return changed


def freeze_legacy_chapters(p):
    """Pin the original text and plan once. A later freeze must not bless edits."""
    count = 0
    basis = None
    for c in p.get("chapters") or []:
        if c.get("body", "").strip() and not c.get("legacy_frozen") and not c.get("fact_recheck_required"):
            if basis is None:
                basis = _plan_basis(p, True)
            c.update(legacy_frozen=True, frozen_body_hash=body_hash(c["body"]),
                     frozen_plan_hash=_plan_fingerprint(p, c["number"], include_contract=True, basis=basis))
            if not c.get("summary"):
                body = c["body"].strip()
                c["summary"] = body[:180] + ("…" if len(body) > 180 else "")
            count += 1
    return count


def revoke_legacy_freeze(c):
    """A changed import must pass review before it can be frozen again."""
    if c.get("legacy_frozen") or "frozen_body_hash" in c or "frozen_plan_hash" in c:
        c.pop("legacy_frozen", None)
        c.pop("frozen_body_hash", None)
        c.pop("frozen_plan_hash", None)
        c["fact_recheck_required"] = True


def stale_chapters(p, through=None):
    """A stale prefix invalidates dependent chapters only when semantic ledger exports change."""
    prefix = p["chapters"][:through]
    if not prefix:
        return []
    valid, _ = _verified_prefix(p, len(prefix))
    return [c["number"] for c, ok in zip(prefix, valid) if c["body"].strip() and not ok]


THREAD_STATUSES = ("open", "advanced", "resolved", "dropped")
THREAD_RESOLUTIONS = ("payoff", "superseded", "archived", "manual")


def apply_thread_overrides(project, threads, through):
    overrides = project.get("thread_overrides") or {}
    volumes = (project.get("master_outline") or {}).get("volumes", [])
    if not overrides and not volumes:
        return threads
    out = []
    for row in threads:
        if row.get("tier") == "volume" and row.get("status") in ("advanced", "open"):
            planted = row.get("planted", 0)
            end = next((v["end"] for v in volumes if v["start"] <= planted <= v["end"]), 0)
            if end > row.get("due", 0):
                row = row | {"due":end,"original_due":row.get("original_due",row.get("due",0)),
                             "due_evidence":{"actor":"volume_end","before":row.get("due",0),"chapter":planted}}
        o = overrides.get(row["id"])
        if o and o.get("chapter", 0) <= through:
            if row.get("chapter", 0) > o.get("chapter", 0) and row["status"] in ("resolved", "dropped"):
                out.append(row)
                continue
            row = row | {"manual": True, "note": o.get("note", "")}
            if o.get("status"):
                row["status"] = o["status"]
                if row["status"] in ("resolved", "dropped"):
                    row["resolution"] = "superseded" if o.get("actor") == "recalibrate" else "manual"
                    row["settled_chapter"] = o["chapter"]
            if isinstance(o.get("due"), int) and o["due"] > 0:
                row.setdefault("original_due", row.get("due",0))
                row["due_evidence"] = {"chapter":o.get("chapter",through),"before":row.get("due",0),
                                       "actor":o.get("actor","author"), "note":o.get("note","")}
                row["due"] = o["due"]
        out.append(row)
    return out


def thread_report(project):
    total = narrative.total(project)
    written_through = max((c["number"] for c in project["chapters"] if c.get("body", "").strip()), default=0)
    stale = stale_chapters(project)
    invalid = set(stale)
    latest = {}
    through = 0
    for chapter in project["chapters"][:written_through]:
        receipt = body_receipt(chapter)
        if chapter["number"] in invalid or not chapter.get("body", "").strip():
            break
        through = chapter["number"]
        if receipt.get("passed"):
            for row in receipt.get("threads", []):
                latest[row["id"]] = row
    threads = apply_thread_overrides(project, list(latest.values()), through)
    active = [r for r in threads if r.get("status") not in ("resolved", "dropped")]
    overdue = [r for r in active if r.get("due") and r["due"] <= through]
    due_soon = [r for r in active if r.get("due") and through < r["due"] <= through + 5]
    return {
        "version": 1, "through": through, "written_through": written_through, "planned": total,
        "counts": {"open": len(active), "overdue": len(overdue), "due_soon": len(due_soon),
                   "resolved": sum(r.get("status") == "resolved" for r in threads),
                   "dropped": sum(r.get("status") == "dropped" for r in threads)},
        "threads": sorted(threads, key=lambda r: (r.get("status") == "resolved",
                                                  r.get("status") == "dropped",
                                                  r.get("due") or 10**6)),
        "stale": stale,
    }


TIER_GRACE = {"chapter": 0, "volume": 3, "book": 3}

def settle_thread_lifecycle(p, number, total, threads, *, body=None):
    """Auto-converge stale chapter-tier hooks; returns rows to append to the receipt."""
    settled = []
    for row in threads:
        if row.get("tier") != "chapter" or row.get("status") in ("resolved", "dropped"):
            continue
        due = row.get("due") or 0
        if not due or number - due < 3:
            continue
        if still_relevant(p, row, number, window=2, body=body):
            continue
        settled.append(row | {"status": "dropped", "resolution": "superseded",
                              "settled_chapter": number, "chapter": number})
    return settled


def still_relevant(p, row, number, *, window=2, body=None):
    key = normalized(row.get("desc", ""))[:12]
    if row.get("chapter", 0) > number - window or len(key) < 4:
        return True                      # 无法判断时保守保留
    for c in p["chapters"][max(0, number - window):number]:
        text = body if body is not None and c["number"] == number else c.get("body", "")
        if key in normalized(text):
            return True
    return False


def reconcile_resources(rows, events, latest, number, chapter, body_hash):
    """Rebuild only evidenced closing balances. Historical receipts stay immutable."""
    chains = resource_chains(events)
    keys = dict.fromkeys(k for k in rows if k[0]=="fact" and k[3] in RESOURCE_FIELDS)
    keys.update(dict.fromkeys(("fact","",name,field) for name,field in chains if name))
    issues = []
    for key in keys:
        _, _, name, field = key
        old, fact = latest.get(key), rows.get(key)
        chain = chains.get((name, field), [])
        last = chain[-1] if chain else {}
        value = fact["value"] if fact else last.get("to")
        problem = resource_problem(name, field, old and old["value"], value, chain)
        if problem:
            issues.append({"severity":"blocking","category":"continuity","origin":"code",
                           "resource_incomplete":True, "account":[name,field], "quote":(fact or last).get("quote",""),
                           "source_ids":[old["id"]] if old else [],
                           "reason":f"{name}／{field}：{problem} 请核对原文与账本提取，不得补造金额。"})
        elif chain and (not fact or fact["value"] != last["to"]):
            row = dict(fact or {}, kind="fact", holder="", subject=name, field=field,
                       value=last["to"], quote=last["quote"], chapter=number,
                       source_uid=chapter.get("uid",""), body_hash=body_hash)
            row.setdefault("entity_id", (old or {}).get("entity_id") or "entity-"+sig(name)[:16])
            # Existing IDs are referenced by later preconditions in older manuscripts.
            row.setdefault("id", sig(packed(row))[:24])
            rows[key] = row
    return issues


RESOURCE_INSTRUCTION = (
    "以账户主体为准。先分清买卖双方、付款人和收款人；实收用credit（to=from+amount），"
    "实付用debit（to=from-amount）。每笔同时给同单位的from、正数amount、非负to和原文B编号。"
    "出示卡、报价、预算、索要、未交付、待验收结算均不算实际收支。交易方向与章纲或前文颠倒应单独报冲突。"
    "灵石按品级分账，subject写账户主体，field如中品灵石余额。索赔、单笔实收、概数均不能充作余额，期初未知时不得倒推。"
    "库存件数的subject写具体物资名。只引用该物资实际交接、消耗或明确盘点数量的原句。"
    "持有、查看、复制、读取不消耗原件；单据上的地点数、页码不是份数，电子档案销毁不等于实体介质消耗。"
    "禁止把无关物资、金额或数量塞进同一句证据，无法核实就不记账。")


def resource_recheck_prompt(project, number, body, receipt):
    gaps = [i for i in receipt["issues"] if i.get("resource_incomplete")]
    accounts = {tuple(i["account"]) for i in gaps}
    history = [{"subject":r["subject"],"field":r["field"],"value":r["value"],"quote":r["quote"]}
               for r in ledger(project,number-1)[0]
               if r["kind"] == "fact" and (r["subject"],r["field"]) in accounts]
    return (REVIEW_MARKER + "仅复核列出的账户，不改正文。原有其他结论保留。"
            + RESOURCE_INSTRUCTION +
            '只返回 JSON {"facts":[{"kind":"fact","subject":"账户主体","field":"原字段","value":"期末数","quote":"B编号"}],'
            '"events":[{"subject":"账户主体","field":"原字段","type":"credit或debit","from":"期初数",'
            '"amount":"收支数","to":"期末数","quote":"B编号"}]}。未核实的数组填空数组。'
            + "\n作品资料：\n" + packed({"章号":number,"验收范围":"资源补核","本章原文编号":evidence_spans(body),
                                       "原账本待核对":gaps,"前章已核对余额":history}))


def merge_resource_recheck(project, body, receipt, initial, supplement):
    """Only merge requested accounts. Revalidate the combined original review before use."""
    accounts = {tuple(i["account"]) for i in receipt["issues"] if i.get("resource_incomplete")}
    spans = evidence_spans(body)
    def affected(row):
        if not isinstance(row.get("subject"),str) or not isinstance(row.get("field"),str):
            return False
        return (canonical(project,row["subject"].strip()),account_field(resolve_quote(row,spans))) in accounts
    if not isinstance(supplement,dict):
        raise AuditError("资源补核须返回 facts 和 events 数组")
    merged = dict(initial)
    for key in ("facts","events"):
        corrected = [row for row in _rows(supplement,key,32) if affected(row)]
        merged[key] = [row for row in initial.get(key,[]) if not affected(row)] + corrected
    return merged


def _verified_prefix(p, through):
    """One thread-local snapshot. Checkpoint writes do not change manuscript inputs."""
    dependencies = dependency_hashes(p, through)
    prefix = p["chapters"][:through]
    # The strict chain includes prose, receipts, outline, rules, UID and manual changes.
    # Track inputs outside that chain too, including frozen imports and split remaps.
    flags = [(c.get("legacy_frozen"), c.get("frozen_body_hash"), c.get("frozen_plan_hash"),
              c.get("fact_recheck_required"), c.get("split_outline")) for c in prefix]
    basis = _plan_basis(p, True)
    key = (p.get("id"), through, dependencies[-1], VERSION,
           packed((basis, bool(p.get("plan_audit")), p.get("thread_overrides"), flags)))
    if getattr(_prefix_cache, "verified_key", None) != key:
        semantic = semantic_dependency_hashes(p, through)
        valid = [current(p, c["number"], dependencies, semantic, plan_basis=basis) for c in prefix]
        _prefix_cache.verified = valid, {}
        _prefix_cache.verified_key = key
    return _prefix_cache.verified


def ledger(p, through):
    if not through:
        return [], [], [], []
    valid, cache = _verified_prefix(p, through)
    if "ledger" not in cache:
        cache["ledger"] = deepcopy(_build_ledger(p, through, valid))
    # Callers may annotate rows or update a saved project in place.
    return deepcopy(cache["ledger"])


def _build_ledger(p, through, valid):
    facts, history, threads, summaries = {}, [], {}, []
    aliases = {}
    for entity in narrative.contract(p).get("entities",[]):
        if isinstance(entity,dict) and entity.get("name"):
            for label in [entity["name"],*entity.get("aliases",[])]:
                aliases.setdefault(label,entity["name"])
    for c, ok in zip(p["chapters"][:through], valid):
        if not ok:
            # Do not import a later receipt which depended on an invalid prefix.
            break
        a = body_receipt(c)
        if c.get("legacy_frozen") is True and not a:
            summary = deterministic_chapter_digest(c)
            summaries.append({"chapter": c["number"], "summary": summary,
                              "progress": "", "plot_functions": []})
            continue
        summaries.append({"chapter": c["number"], "summary": a.get("summary", ""),
                          "progress": a.get("progress", ""), "plot_functions": a.get("plot_functions", [])})
        rows = {}
        for row in a.get("facts", []):
            row=row | {"subject":aliases.get(row["subject"],row["subject"]),"holder":aliases.get(row["holder"],row["holder"])}
            if row["kind"] == "fact":
                row["field"] = account_field(row)
            rows[(row["kind"], row["holder"], row["subject"], row["field"])] = row
        events = [e | {"subject":aliases.get(e["subject"],e["subject"])} for e in a.get("events", [])
                  if e.get("subject") and e.get("type") in ("credit","debit") and e.get("quote")]
        if events:
            reconcile_resources(rows, events, facts, c["number"], c, a["body_hash"])
        history.extend(rows.values())
        facts.update(rows)
        for row in a.get("threads", []):
            threads[row["id"]] = row
    verified_through = summaries[-1]["chapter"] if summaries else 0
    return list(facts.values()), history, apply_thread_overrides(p, list(threads.values()), verified_through), summaries


def canonical(p,name):
    for entity in narrative.contract(p).get("entities",[]):
        if isinstance(entity,dict) and name in [entity.get("name")]+entity.get("aliases",[]):
            return entity.get("name",name)
    return name


def mentioned(p,name,text,*,entities=None):
    if name and name in text:
        return True
    if entities is None:
        entities = narrative.contract(p).get("entities", [])
    return any(isinstance(e,dict) and e.get("name")==name and any(a and a in text for a in e.get("aliases",[]))
               for e in entities)


def _recent_writing_advice(p, summaries):
    recent_advice=[]
    for row in summaries[-3:]:
        ch=p["chapters"][row["chapter"]-1]
        for issue in (ch.get("plot_audit") or {}).get("issues",[]):
            if issue.get("severity")=="warning" and (issue.get("category") in {"progression","payoff","hook"}
                                                   or issue.get("texture_flags")):
                recent_advice.append({"章":ch["number"],"意见":issue["reason"][:450]})
    return recent_advice[-5:]


def context(p, number, mentions="", *, compact_facts=False):
    """Keep the chapter-input projection stable for existing saved drafts."""
    facts, history, threads, summaries = ledger(p, number - 1)
    # Checking the contract hashes the whole plan. Use one verified snapshot for
    # this projection, including alias lookups for every current and historical fact.
    contract = narrative.contract(p)
    entities = contract.get("entities", [])
    core = " ".join(str(r.get("name", "")) for r in p.get("role_cards", [])[:5])
    def relevant(row):
        return (mentioned(p, row["subject"], mentions, entities=entities)
                or mentioned(p, row["holder"], mentions, entities=entities))
    def priority(row):
        return (relevant(row),
                row["subject"] in core, row["field"] in {"生死", "世界规则", "身份", "condition", "rule","伤势","境界","rank","持有人","owner","knowledge","知情"},
                row["chapter"])
    selected = sorted(facts, key=priority, reverse=True)[:64]
    related = [r for r in history if relevant(r)][-24:]
    active=[r for r in threads if r["status"] not in ("resolved", "dropped")]
    core_ids={r["id"] for r in contract["promises"] if r.get("mandatory")}
    def thread_priority(r):
        due=r.get("due",0)
        return (r.get("id") in core_ids,
                bool(r.get("id") and r["id"] in mentions or r.get("desc") and r["desc"] in mentions),
                bool(due and due<=number),bool(due and due<=number+3),-due if due else 0,r.get("chapter",0))
    active.sort(key=thread_priority,reverse=True)
    omitted=active[32:]
    if compact_facts:
        keys=("id","kind","holder","subject","field","value","chapter","quote")
        seen={row["id"] for row in selected}
        selected=[{key:row[key] for key in keys if key in row} for row in selected]
        related=[{key:row[key] for key in keys if key in row} for row in related if row["id"] not in seen]
    writing = ({"本章追读钩子任务":hook_targets(p, number, narrative.total(p), threads)}
               if style_instructions(p.get("writing_style")) else {})
    return {"已验收事实（fact客观／belief角色认知／claim言论，禁止混同）": selected,
            "相关历史变化与原句": related,
            "伏笔进展": active[:32],
            "未覆盖范围":{"当前事实":max(0,len(facts)-len(selected)),"历史变化":max(0,len(history)-len(related)),
                "活跃伏笔":len(omitted),"到期伏笔":[r["id"] for r in omitted if r.get("due") and r["due"]<=number]},
            "本书题材与核心承诺":contract,
            "近期给后续写作的审核建议":_recent_writing_advice(p, summaries),
            "近期已验收推进": summaries[-5:],
            "未放入本次上下文的当前事实数": max(0, len(facts) - len(selected))} | writing


def _plot_function_counts(summaries):
    counts = {}
    for row in summaries:
        for tag in {canonical_plot_function(t) for t in row.get("plot_functions", []) if t}:
            counts[tag] = counts.get(tag, 0) + 1
    return counts


def _continuity_card(p, number, through, outline, facts, threads, state):
    """Select writer evidence from the accepted prefix. Never infer a witness from a scene."""
    score = name_relevance(p, outline)
    unknown = "未记录知情人"
    slots = {}

    def add(subject, field, value, chapter, quote, scope=unknown, *, kind="fact", holder="", due=False):
        relevance = max(score(subject), score(field), score(value), score(holder), min(2, score(quote)))
        critical = True
        if field in {"rank", "境界", "境界／等级"}:
            field, transition = "境界", "交代突破或跌境的过程和依据"
        elif field in {"location", "位置", "地点", "所在位置"}:
            field, transition = "位置", "写出去向、行程及抵达依据"
        elif field in evidence.BRIDGE_FIELDS:
            transition = "交代职务、称谓与本人身份，区分肉身、分身、残魂或物品剩余部位"
        elif field in evidence.OWNERS:
            transition = "核对实际持有人，写明交出、接住或归还的双方"
        elif field in {"knowledge", "已知信息", "知情", "知识", "已知事项"}:
            field, transition = "知情", "他人须有目击、告知或查证经过"
        elif kind in {"claim", "belief"}:
            transition = "他人须有目击、告知或查证经过"
        elif field == "未兑现承诺":
            transition = "交代兑现行动或变更缘由"
        elif re.search(r"倒计时|期限|剩余天数|时间|纪年|日程|clock|countdown|timeline", field + subject):
            transition = "写明经过的时间，过夜后同步核对剩余期限"
            relevance = max(1, relevance)
        else:
            transition = "交代改变该状态的行动和结果"
            critical = False
        if due:
            relevance = max(3, relevance)
        key = subject, field, kind, scope, value if kind == "event_knowledge" else ""
        entry = {"当前状态":f"{subject}／{field}：{value}", "发生章":chapter,
                 "原句摘要":quote[:100], "知情范围":scope, "过渡前提":transition}
        priority = (relevance, critical, chapter)
        if key not in slots or chapter >= slots[key][1]["发生章"]:
            slots[key] = priority, entry

    for row in facts:
        kind = row["kind"]
        scope = unknown
        if kind == "belief":
            scope = row["holder"] + "的认知"
        elif kind == "claim":
            scope = row["holder"] + "的说法"
        elif row["field"] in {"知情", "知识", "已知信息", "knowledge"}:
            scope = row["subject"]
        add(row["subject"], row["field"], row["value"], row["chapter"], row["quote"], scope,
            kind=kind, holder=row["holder"])

    for name, fields in cast_snapshot(p, through).items():
        for field, row in fields.items():
            add(name, CAST_FIELDS[field], row["value"], row["chapter"],
                row.get("quote") or "作者修正，无正文引句", name if field == "knowledge" else unknown)

    # fact_state is the end-of-book view. Use only the replay through this chapter's predecessor.
    # Older event-only records may lack a receipt quote. Mark that explicitly.
    def event_excerpt(chapter, value):
        body = p["chapters"][chapter - 1]["body"]
        if value and value in body:
            return next((s for s in re.findall(r"[^。！？\n]+[。！？]?", body) if value in s), value)
        return "事件账本摘要，无逐字引句"

    known_facts = {(r["subject"], r["value"]) for r in facts
                   if r["kind"] == "fact" and r["field"] in {"知情", "知识", "已知信息", "knowledge"}}
    clocks = {(r["chapter"], r["value"]) for r in facts if r["field"] in {"纪年", "故事时间", "story_clock"}}
    for event in p.get("fact_events") or []:
        if not isinstance(event, dict) or not isinstance(event.get("delta"), dict):
            continue
        chapter = int(event.get("chapter_no") or 0)
        if not 1 <= chapter <= through:
            continue
        delta = event.get("delta") or {}
        clock = state.get("story_clock")
        if clock and delta.get("story_clock") == clock and (chapter, clock) not in clocks:
            add("故事时间", "时间锚", clock, chapter, event_excerpt(chapter, clock))
        for name, update in (delta.get("character_updates") or {}).items():
            if not isinstance(update, dict):
                continue
            known = state.get("character_locks", {}).get(name, {}).get("known_facts", [])
            for value in update.get("add_known_facts") or []:
                if value in known and (name, value) not in known_facts:
                    add(name, "已知事项", value, chapter, event_excerpt(chapter, value), name, kind="event_knowledge")
    thread_ids = {r["id"] for r in threads}
    for pid, promise in state.get("promises", {}).items():
        if pid not in thread_ids and promise["status"] == "active":
            add(pid, "未兑现承诺", promise["text"], promise["chapter"], event_excerpt(promise["chapter"], promise["text"]))
    for row in threads:
        if row["status"] not in {"resolved", "dropped"}:
            add(row["id"], "未兑现承诺", row["desc"], row["chapter"], row.get("quote", ""),
                due=0 < row.get("due", 0) <= number)

    card = []
    size = 2
    for priority, entry in sorted(slots.values(), key=lambda item: item[0], reverse=True):
        if not priority[0]:
            break
        cost = len(packed(entry)) + 1
        if size + cost <= 1200:
            card.append(entry)
            size += cost
        if len(card) == 8:
            break
    return card


def focused_context(p, number, mentions="", *, compact_facts=False, source_ledger=None, writer_outline=None):
    """Project ledger evidence for the request while retaining protected facts and hooks."""
    facts, history, threads, summaries = (
        ledger(p, number - 1) if source_ledger is None else source_ledger
    )
    contract=narrative.contract(p)
    core={r["name"] for r in p.get("role_cards", [])[:5] if isinstance(r,dict) and r.get("name")}
    names={row["name"] for row in contract.get("entities",[]) if row.get("name")}
    names.update(row[key] for row in history+facts for key in ("subject","holder") if row[key])
    score=name_relevance(p, mentions)
    scores={name:score(name) for name in names}
    local={name for name in names if scores[name]}
    relevant=local|core
    global_fields={"世界规则","世界观规则","rule","时间线","纪年","timeline"}
    critical_fields=global_fields|RESOURCE_FIELDS|evidence.BRIDGE_FIELDS|{
        "生死","身份","condition","伤势","境界","rank","持有人","owner","knowledge","知情",
        "位置","地点","location","关系","relationship",
    }
    def touches(row,names):
        return row["subject"] in names or row["holder"] in names
    def essential(row):
        return row["field"] in global_fields or row["field"] in critical_fields and touches(row,relevant)
    def priority(row):
        return (essential(row),max(scores.get(row["subject"],0),scores.get(row["holder"],0)),row["chapter"]>=max(1,number-8),
                touches(row,core),row["field"] in critical_fields,row["chapter"])
    ordered=sorted(facts,key=priority,reverse=True)
    if compact_facts:
        def protected(row):
            return row["field"] in global_fields or (
                row["chapter"] >= number-5 and (touches(row,relevant) or row["field"] in critical_fields)
            )
        ordered=sorted((row for row in ordered if protected(row) or touches(row,local)),
                       key=lambda row: (protected(row), row["field"] in global_fields, touches(row,relevant)),
                       reverse=True)
    fact_limit=36 if compact_facts else 45
    fact_char_budget=5200 if compact_facts else 7500
    fact_keys=("id","kind","holder","subject","field","value","chapter","quote")
    selected,picked_ids,fact_chars=[],set(),0
    for row in ordered:
        entry={key:(row[key][:120]+"…" if key=="quote" and isinstance(row[key],str)
                    and len(row[key])>120 and not irreversible_state(row) else row[key])
               for key in fact_keys if key in row}
        size=len(packed(entry))
        if len(selected)>=(1 if compact_facts else 12) and (len(selected)>=fact_limit or fact_chars+size>fact_char_budget):
            break
        selected.append(entry)
        picked_ids.add(row["id"])
        fact_chars+=size
    # A dormant character or object can return long after the relevance window.
    for row in facts:
        if row["id"] not in picked_ids and irreversible_state(row):
            selected.append({key:row[key] for key in fact_keys if key in row})
            picked_ids.add(row["id"])
    hist_candidates=[row for row in reversed(history)
                     if row["id"] not in picked_ids
                     and (touches(row,local) or row["chapter"]>=max(1,number-5))
                     and (not compact_facts or touches(row,local) or row["field"] in global_fields)]
    related,rel_chars=[],0
    rel_limit=8 if compact_facts else 10
    for row in hist_candidates:
        entry={key:(row[key][:100]+"…" if key=="quote" and isinstance(row[key],str) and len(row[key])>100 else row[key])
               for key in fact_keys if key in row}
        size=len(packed(entry))
        if related and (len(related)>=rel_limit or rel_chars+size>(1400 if compact_facts else 3000)):
            break
        related.append(entry)
        rel_chars+=size
    related.reverse()
    active=[r for r in threads if r["status"] not in ("resolved", "dropped")]
    core_ids={r["id"] for r in contract["promises"] if r.get("mandatory")}
    def due_now(row):
        return bool(row.get("due") and row["due"]<=number)
    def mentioned_thread(row):
        return bool(row["id"] in mentions or row.get("desc") and row["desc"] in mentions)
    def must_include(row):
        return row["id"] in core_ids or row.get("tier")=="book" or due_now(row) or mentioned_thread(row)
    def thread_priority(r):
        due=r.get("due",0)
        return (must_include(r),mentioned_thread(r),due_now(r),bool(due and due<=number+3),
                -due if due else 0,r.get("chapter",0))
    active.sort(key=thread_priority,reverse=True)
    selected_threads,thread_chars=[],0
    for row in active:
        size=len(packed(row))
        if selected_threads and not must_include(row) and (len(selected_threads)>=20 or thread_chars+size>3200):
            break
        selected_threads.append(row)
        thread_chars+=size
    compact_contract=contract | {
        "milestones":[row for row in contract.get("milestones",[]) if number-3<=row["chapter"]<=number+3],
        "entities":[row for row in contract.get("entities",[]) if row.get("name") in relevant],
    }
    targets = hook_targets(p, number, narrative.total(p), threads, editorial=True)
    writing = {"本章读者期待参考": targets} if style_instructions(p.get("writing_style")) else {}
    functions = _plot_function_counts(summaries[-8:])
    recent4 = _plot_function_counts(summaries[-4:])
    repeated_fns=[tag for tag,cnt in recent4.items() if cnt>=3]
    omitted_threads = active[len(selected_threads):]
    reminders = {}
    if summaries:
        pending = evidence.prior_evidence(p["chapters"],summaries[-1]["chapter"],score)
        if pending:
            reminders["交接与身份待核原句（未入账，不得据此推定已交付或同一人）"] = pending
    due = [row for row in active if due_now(row)]
    if due or len(active) > 12:
        reminders["伏笔优先回收"] = {"活跃总数":len(active), "到期数":len(due),
            "本章优先核对":[row["id"] for row in sorted(due or active,key=lambda r:r.get("due") or 10000)[:8]],
            "要求":"优先用人物行动推进或回收到期旧线，交代兑现结果。"}
    state = {}
    if p.get("fact_events") and summaries:
        state = replay_fact_events(p, summaries[-1]["chapter"])
        reminders["已验收资产与人物立场"] = {key:state[key] for key in
            ("story_clock","ledger_balances","character_locks","warnings") if state[key]}
    if writer_outline is not None and summaries:
        reminders["本章连续性证据卡"] = _continuity_card(
            p, number, summaries[-1]["chapter"], writer_outline, facts, threads, state)
    return {"已验收事实（fact客观／belief角色认知／claim言论，禁止混同）": selected,
            "相关历史变化与原句": related,
            "伏笔进展": selected_threads,
            "未覆盖范围":{"当前事实":max(0,len(facts)-len(selected)),"历史变化":max(0,len(history)-len(related)),
                "活跃伏笔":len(omitted_threads),
                "到期伏笔":[r["id"] for r in omitted_threads if r.get("due") and r["due"]<=number]},
            "本书题材与核心承诺":compact_contract,
            "近期给后续写作的审核建议":_recent_writing_advice(p, summaries),
            "近期已验收推进": summaries[-5:],
            "最近8章剧情功能频次（重复是风险提示，不是定罪）":functions,
            "未放入本次上下文的当前事实数": max(0, len(facts) - len(selected))} | writing | reminders | (
                {"近期同质化整改要求": (
                    (f"最近4章连续高频出现「战斗博弈」({recent4.get('战斗博弈', 0)}次)，严禁继续单人武器/战报式打斗；"
                     "本章必须切换为「关系推进」「恩怨清算」或「人物对话与日常对比」，安排至少2名配角与主角正面交锋。"
                     if "战斗博弈" in repeated_fns else
                     f"最近4章连续重复出现「{'、'.join(repeated_fns)}」({max(recent4[t] for t in repeated_fns)}次)；"
                     "本章必须切换剧情动作类型，推进人物情感、恩怨打脸、实际收益或核心冲突。")
                )}
                if repeated_fns else {}) | {"逾期未兑现的主线悬念": targets["逾期追讨"]}


@lru_cache(maxsize=512)
def _long_paragraphs(body):
    # String keys use a cached hash and full text equality, including on collisions.
    return tuple(key for line in body.splitlines() if len(key := normalized(line)) >= 40)


def _paragraph_positions(project_id, history):
    """Each chapter owns only the keys it introduced. Rewind from the first edit."""
    if getattr(_prefix_cache, "paragraph_book", None) != project_id:
        _prefix_cache.paragraph_book = project_id
        _prefix_cache.paragraphs = [], {}
    entries, first = _prefix_cache.paragraphs
    for pos, chapter in enumerate(history):
        stamp = (chapter.get("uid"), chapter["number"], chapter["body"])
        if pos < len(entries):
            if stamp == entries[pos][0]:
                continue
            for _, keys in entries[pos:]:
                for key in keys:
                    del first[key]
            del entries[pos:]
        owned = []
        for key in _long_paragraphs(chapter["body"]):
            if key not in first:
                first[key] = pos
                owned.append(key)
        entries.append((stamp, owned))
    return first


def repeat_findings(p, number, body):
    history = p["chapters"][:number - 1]
    first = _paragraph_positions(p.get("id") or id(p), history)
    findings = []
    for line in body.splitlines():
        pos = first.get(normalized(line))
        # An earlier recheck may have a shorter horizon than the cached index.
        if pos is not None and pos < len(history):
            findings.append({"chapter": history[pos]["number"], "quote": line[:240]})
            if len(findings) == 8:
                break
    return findings


def evidence_spans(body):
    spans=[]
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Split sentences without cutting before closing quotes; merge <4-char fragments on the same line via verbatim slices.
        cuts = [0]
        for m in re.finditer(r"[。！？；][”」\"']?(?![”」\"'])", line):
            cuts.append(m.end())
        if cuts[-1] < len(line):
            cuts.append(len(line))
        ranges = []
        for s, e in zip(cuts, cuts[1:]):
            seg = line[s:e].strip()
            if not seg:
                continue
            ls = s + (len(line[s:e]) - len(line[s:e].lstrip()))
            le = e - (len(line[s:e]) - len(line[s:e].rstrip()))
            ranges.append([ls, le])
        merged = []
        idx = 0
        while idx < len(ranges):
            s, e = ranges[idx]
            if len(normalized(line[s:e])) < 4:
                if idx + 1 < len(ranges) and len(normalized(line[s:ranges[idx + 1][1]])) <= 240:
                    ranges[idx + 1][0] = s
                elif merged and len(normalized(line[merged[-1][0]:e])) <= 240:
                    merged[-1][1] = e
                else:
                    merged.append([s, e])
            else:
                merged.append([s, e])
            idx += 1
        for s, e in merged:
            part = line[s:e].strip()
            norm_len = len(normalized(part))
            if 4 <= norm_len <= 240:
                spans.append(part)
            elif norm_len > 240:
                spans.extend(part[i:i+120] for i in range(0, len(part), 120)
                             if len(normalized(part[i:i+120])) >= 4)
    return {f"B{i}":span for i,span in enumerate(spans,1)}


def resolve_quote(row, spans):
    reference=row.get("quote_ref")
    quote=row.get("quote","")
    for key in (reference,quote):
        if isinstance(key,str):
            identifier=key.strip().strip("【】[]` ")
            match=re.fullmatch(r"[Bb]\s*0*(\d+)(?:[：:].*)?",identifier,flags=re.S)
            if match:
                identifier="B"+match[1]
            if identifier in spans:
                return row | {"quote":spans[identifier]}
    if isinstance(quote,str):
        plain=quote.strip()
        for left,right in (("“","”"),("「","」"),('"','"')):
            if plain.startswith(left) and plain.endswith(right) and plain[1:-1] in spans.values():
                return row | {"quote":plain[1:-1]}
    return row


def verified_issue(row, number, spans, body):
    # A real reference cannot vouch for a different, fabricated literal quotation.
    source = {k:v for k,v in row.items() if k!="quote_ref"} if row.get("quote") else row
    quote = resolve_quote(source, spans).get("quote") or row.get("quote_ref") or ""
    rows, _ = verify_review_issues([row | {"chapter":number,"quote":quote}], {number:body} if type(number) is int else {})
    return rows[0]


def same_state(subject, recorded, expected):
    quotes=str.maketrans("“”‘’",'""""')
    recorded,expected=(normalized(value).translate(quotes).strip("。；;：:") for value in (recorded,expected))
    if recorded==expected:
        return True
    subject=normalized(subject)
    if len(subject)>=2:
        explicit,implicit=(recorded,expected) if subject in recorded else (expected,recorded)
        if implicit and subject not in implicit and explicit.count(subject)==1:
            if explicit.replace(subject,"",1).strip("：:，,")==implicit:
                return True
    expected_forms={expected}
    for size in range(2,len(subject)+1):
        prefix=subject[:size]
        if expected.startswith(prefix):
            expected_forms.add(expected[size:].lstrip("：:，,"))
        if recorded.startswith(prefix) and recorded[size:].lstrip("：:，,")==expected:
            return True
    return recorded in expected_forms or any(
        len(form)>=8 and re.search(r"(?:^|[，。；：,;:])"+re.escape(form)+r"(?:$|[，。；：,;:])",recorded)
        for form in expected_forms)


def holder_name(p, value):
    value=normalized(value)
    if value in {"未知","持有人不明","持有人未知","无人持有"}:
        return "持有人不明"
    if re.search(r"不再持有|并非|移交|归还|交给|递给|交到|抢走|夺走|取走|收走|收回",value):
        return ""
    described=re.match(r"^(?:由)?([\u3400-\u9fff·]{2,16}?)(?:仍|继续|暂时)?(?:持有|保管|掌管)"
                       r"(?=$|[，,。；;：:（(]|并|且)",value)
    stored=re.match(r"^(?:原件)?(?:仍在|还在|目前在)([\u3400-\u9fff·]{2,16}?)(?:的)?"
                    r"(?:手中|手里|身上|怀里|旧铁盒|铁盒|保险柜|抽屉)",value)
    held=re.match(r"^由([\u3400-\u9fff·]{2,16}?)(?:折好|收好|揣|放入|放进|收进|装进|塞进|拿着|带走|与)",value)
    specific=described or stored or held
    if specific:
        return canonical(p,specific[1])
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9.'·-]{0,24}",value):
        return canonical(p,value)
    if re.fullmatch(r"[\u3400-\u9fff·]{1,12}",value) and not re.search(
            r"入内兜|进内兜|放在|塞进|收入|不明|原件|复印件|遗失|丢失|失踪|没有|未见|碎片|尚在|留在",value):
        return canonical(p,value)
    return ""


_RIGHTS = re.compile(r"权限|控制权|管理权|操作权|访问权|使用权|授权")
_POSSESSION = re.compile(r"持有|保管|掌管|交给|交到|交还|移交|归还|递给|递还|拿|握|捏|攥|拾起|捡起|系在|佩在|"
                         r"收[下好起到]|接[过到收]|还给|夺走|抢走|取[出回走]|摸出|揣|带走|"
                         r"手中|手里|怀里|身上|铁盒|保险柜|抽屉|放入|放进|归属|所有")


def _status_covered(project, subject, field, value, quote):
    """A verbatim object mention alone cannot assign an owner or a permission."""
    if field in evidence.OWNERS and value != subject and value in quote and subject in quote:
        # Allow a short movement clause, without treating an intervening actor as the owner.
        if re.search(re.escape(value) + r"(?:走上前|上前一步|俯身|弯腰|走近|伸手|上前)[，,]?"
                     r"(?:弯腰|俯身|伸手)?(?:拾起|捡起|接过|收下)了?[^，,。；;！？]{0,10}" + re.escape(subject), quote):
            return True
    return any(_status_clause_covered(project,subject,field,value,part)
               for part in re.split(r"[，,。；;！？\n]",quote) if part)


def _status_clause_covered(project, subject, field, value, quote):
    if not mentioned(project,subject,quote):
        return False
    if field in {"持有人","owner"}:
        if value == "持有人不明":
            return bool(re.search(r"丢失|不明|遗失|不见|不翼而飞|失窃|找不到|无人持有",quote))
        if not mentioned(project,value,quote) or value == subject:
            return False
        if re.search(r"未曾|未能|没有|并未|不再|尚未|还未|准备|打算|即将|将要|拒绝|索要|勒令|限你|命令|要求",quote):
            return False
        handoff = re.search(r"(?:交给|交还|递还|递给|还给|归还给|移交给|系在|佩在)了?",quote)
        if handoff and not mentioned(project,value,quote[handoff.end():]):
            return False
        if take := re.search(r"拾起|捡起|接过|收下",quote):
            if not mentioned(project,value,quote[:take.start()]):
                return False
            received = re.split(r"审视|打量|看着|检查|望向|盯着|旁边|旁的|之后|随后|查看",quote[take.end():])[0]
            if not mentioned(project,subject,received) and not mentioned(project,subject,quote[:take.start()]):
                return False
        return bool(_POSSESSION.search(quote))
    if not _RIGHTS.search(quote) or re.search(r"未获|未能|没有|无权|拒绝|尚未|申请|等待授权|拟授予|准备|请求授予|能否获得|无权限|撤销|收回|取消|失去",quote):
        return False
    if not re.search(r"取得|获得|获授|拥有|授予|归属|属于|权限归|授权给|授予给|掌管|掌握|授予了|接管|已授权|移交|赋予|享有|控制权归|管理权归|开放给",quote):
        return False
    if any(level in value and level not in quote for level in ("最高","唯一","全部","只读","临时","永久")):
        return False
    # For an object as subject, also require the named grantee in the cited sentence.
    recipient = re.search(r"(?:归属[于]?|归|授予|授权给|由)([\u3400-\u9fff·]{2,16}?)(?:掌握|掌管|控制|持有|管理|操作|所有|$)",value)
    grantee = recipient[1] if recipient else re.split(
        r"最高|唯一|全部|只读|临时|永久|拥有|获[得取]|掌握|被授予|权限|控制权|管理权|访问权",value)[0]
    grantee = grantee.removeprefix("由").rstrip("的：:，, ")
    return not grantee or mentioned(project,grantee,quote)


def hook_targets(p, number, total, threads, *, editorial=False):
    import serial_pacing

    total = serial_pacing.story_total(p, total)
    volume = serial_pacing.volume_at(p, number)
    volume_end = volume.get("end", total)
    volume_close = volume.get("end") == number and serial_pacing.settled_end(p, number)
    if serial_pacing.running(p) and not serial_pacing.settled_end(p, volume_end):
        volume_end = total
    required = number < total and (number <= 3 or number == volume.get("start"))
    active = [r for r in threads if r.get("tier") and r["status"] not in ("resolved", "dropped")]
    due = [r for r in active if r["due"] <= number]
    pulse = [r for r in active if r["tier"] == "book" and r["chapter"] < volume.get("start", 1)]
    overdue = sorted((r for r in due if r["tier"] in ("volume", "book") and
                      (number == total or number - r["due"] >= TIER_GRACE[r["tier"]])),
                     key=lambda r: r["due"])
    if editorial:
        due = [r for r in due if r["due"] >= number-5][-6:]
        return {"卷末章":volume_end,"到期":due,"可沿用":active[-12:],
                "卷末推进":pulse[-1:] if volume_close and number<total else [], "逾期追讨":overdue[:3]}
    return {"双钩子":required,"卷末章":volume_end,"到期":due,
            "可沿用":active[-24:],"卷末推进":pulse[-1:] if volume_close and number<total else [], "逾期追讨":overdue[:3]}


def author_rules(p, c):
    return {"作者全书正文限制": p.get("prose_rules") or {}, "作者本章正文限制": c.get("prose_rules") or {}}


def has_semantic_rules(rules):
    return any(r.get("guidance","").strip() for r in rules.values())


_ACTIVE = re.compile(
    r"^(?:本人|亲自|突然|忽然|此时|当场|竟然|竟|仍然|仍|又|再度|再次|已经|正在|正|自|从[^，。]{1,10}?|在[^，。]{1,10}?|向[^，。]{1,10}?|当众|大声|亲口|亲自出面|带队)"
    r"{0,4}(?:下令|发号施令|发布命令|命令|传令|率领|带领|率军|指挥|出场|现身|出现|走|推开|推门|站起|迈|冲|"
    r"赶到|来到|返回|回到|自断|抬手|挥手|举起|拿起|取出|祭出|发话|宣布|吩咐|下达|发令|开口|说[道：]|喊|喝道|冷笑|点头|签署|发来|派出|"
    r"带着|站在|坐在|盯着|看着|拔出|出手|发出指令|发出命令)")
_PHYSICAL = re.compile(r"(?:摩挲|抚摸|摸到|握住|握紧|拿出|取出|掏出|捡起|戴上|佩戴|摘下|拿起|递出|交出|举起|捏住|挂在|攥着|握着|手持|握在|摸了摸|抓起|投入|放入|扔进|丢进|抛入)[^，。；！？]{0,16}$")
_RESTORED = re.compile(r"(?:重新|再次|已经|终于|被|又|已|成功|从[^，。]{1,10}?){0,4}(?:凝聚成形|凝成实体|化为实体|实体化|凝形|具现|重现实体|恢复原形|恢复实体|修复|重铸|重塑|复原|分离出来)")


def irreversible_state(fact):
    """Keep the prompt's protected states in sync with the local gate."""
    if fact.get("kind") != "fact":
        return ""
    import macro_book_review as macro
    field, value = fact["field"], fact["value"]
    if field in macro.LIFE_FIELDS | {"生命状态","状态","存活状态"} and value in macro.DEAD:
        return "dead"
    name, quote = fact.get("subject",""), fact.get("quote","")
    if name and re.search(r"融[合入进]",value):
        # Only the component can lose its independent form. The receiving vessel persists.
        vessel = re.escape(name)
        if (re.search(r"(?:融入|融进|融于|没入|投入|注入|嵌入|入)了?(?:这[只座尊枚件]|那[只座尊枚件])?" + vessel,quote)
                or re.search(vessel + r"(?:中|内|上|里|身)?(?:已|又|成功|彻底)?(?:吸收|容纳|接纳|吞噬|融入了|融合了)",quote)
                or (name.endswith(("鼎","炉","壶","塔","器","瓶","剑")) and
                    re.search(r"(?:融入|融进|融于|没入|投入|注入|嵌入|入)" + re.escape(name[-1]),quote)
                    and name[-1]+"身" in quote)
                or re.search(r"作为载体|承载|容纳|吸收",value)):
            return ""
    if name and "焚毁" in value and re.search(r"未被焚毁|并未焚毁|没有化为灰烬|未化为灰烬|完好无损",quote):
        return ""
    if field in {"状态","形态","物品状态","剩余部位","库存状态"} and re.search(
            r"^(?:已|已经|整株|整份|整件|全部|彻底|被|完全|全数|均)*(?:用尽|耗尽|用完|消耗完毕|化汤|熬成汤|炼化完毕|消耗殆尽)$",value):
        if (name not in quote or re.search(r"仅剩|余下|还剩|尚余|一部分|部[分位]|碎叶|残余|只摘|少许|准备|打算|计划|尚未",quote)
                or not re.search(r"用尽|耗尽|用完|消耗完|整[株件份朵棵块]|全部|全数|最后一|殆尽",quote)):
            return ""
        return "lost"
    if (field in {"状态","形态","物品状态","存在状态","物理形态","物品形态","实体状态","形态变化","status","state"}
            and re.search(r"^(?:已|已经|彻底|永久|被|与.{1,10}?|和.{1,10}?){0,4}(?:融合|融入|融进|销毁|毁灭|摧毁|粉碎|消融|焚毁|fused|destroyed)", value)):
        return "lost"
    return ""


def irreversible_issues(project, body, facts, events=(), *, restorations=None):
    """Require a present-tense action or physical interaction, never a name alone."""
    import macro_book_review as macro

    issues = []
    entities = None
    for fact in facts:
        state = irreversible_state(fact)
        if not state:
            if quote := evidence.part_reused(fact,body):
                issues.append({"severity":"warning","category":"continuity","origin":"code",
                               "quote":quote,"source_ids":[fact["id"]],
                               "reason":f"{fact['subject']}在第{fact['chapter']}章已有部位消耗，请核实完整物品的来源及余量。"})
            continue
        name, value = fact["subject"], fact["value"]
        dead = state == "dead"
        if not name:
            continue
        names = {name}
        if entities is None:
            entities = [*narrative.contract(project).get("entities",[]), *project.get("role_cards",[]),
                        *project.get("setting_cards",[])]
        for entity in entities:
            if isinstance(entity,dict) and entity.get("name") == name:
                names.update(entity.get("aliases") or [])
        labels = sorted(filter(None,names), key=len, reverse=True)
        if not any(label in body for label in labels):
            continue
        action_quotes = {e["quote"] for e in events if e.get("subject") in labels
                         and e.get("subject_role")=="agent" and e.get("type") in macro.ACTION_TYPES}
        restored = False
        for sentence in re.findall(r"[^。！？；\n]+[。！？；]?",body):
            for hit in re.finditer("|".join(map(re.escape,labels)),sentence):
                left, right = sentence[:hit.start()], sentence[hit.end():].lstrip()
                context = re.split(r"但[是]?|然而|此刻|眼下",left)[-1]
                if (macro.OTHER_CONTEXT.search(context) or re.search(r"想起|忆起|记得|当年|生前|昔日|曾见|如果|假装|冒充|录像|录音|遗言|梦到|提起|回放",context)
                        or re.match(r"曾|生前|当年|昔日|临死|死前|留下的|遗留|旧部|部下|手下|的旧部|的部下|麾下|残部|的手下|的遗|的死讯|的尸|的画像|的碎片|的残骸|的虚影|的印记|的图案", right)):
                    continue
                if dead:
                    if (re.match(r"(?:的)?(?:分身|化身|残魂|分魂|替身|傀儡|投影|幻影)", right)
                            or hit[0]!=name and re.search(r"分身|替身|本体|另有其人|新任|继任",sentence)):
                        continue
                    restored = macro._state_statement(hit[0]+right, [hit[0]], macro.REVIVAL_WORDS, revival=True)
                    restored = restored or re.match(r"(?:原来|其实|当初)?(?:只是|是)假死", right)
                    active = (not macro.NON_AGENT.match(right) and
                              (_ACTIVE.match(right) or any(hit[0] in q and (q in sentence or sentence in q)
                                                          for q in action_quotes)))
                else:
                    if re.search(r"另[一有]|第二[株朵块枚个]|新[得买获购]|刚买|刚换|新的一",left[-12:]):
                        continue
                    if (evidence.unrealized_action(left,right)
                            or re.match(r"(?:的)?(?:残片|碎片|碎叶|余羹|残渣|灰烬|图案|仿品|复制品|印记)",right)):
                        continue
                    restored = (_RESTORED.match(right) or re.search(r"(?:成功|重新|已经)(?:修复|重铸|复原)了?$",left))
                    active = (_PHYSICAL.search(left) or re.match(r"(?:又|重新|再次|仍然|正|被|还|依然|仍)*(?:挂在|戴在|躺在|落在|握在|放在|出现在|握住|拿起|塞回|揣进|递给|取出|掏出|实体出现|投入|放入|扔进|丢进|抛入)",right))
                if restored and not re.search(r"传闻|传言|如果|要是|能否|计划|有望|尚未|并未复|没有复|[？?]",sentence):
                    if restorations is not None:
                        quote = sentence[max(0,hit.start()-60):hit.end()+120][:240]
                        restorations.append((fact, "存活" if dead else "恢复实体", quote))
                    break
                restored = False
                if active:
                    quote = sentence[max(0,hit.start()-60):hit.end()+120][:240]
                    required = "已死亡却再次主动行动，核实身份、时间线及复生" if dead else f"已{value.removeprefix('已')}却再次实体出现，核实形态恢复"
                    issues.append({"severity":"blocking","category":"continuity","origin":"code",
                                   "irreversible":True,"quote":quote,"source_ids":[fact["id"]],
                                   "reason":f"{name}在第{fact['chapter']}章{required}依据。"})
                    break
            if restored or (issues and issues[-1]["source_ids"]==[fact["id"]]):
                break
    return issues


_LARGE_AMOUNT = re.compile(r"(?:[0-9]+(?:\.[0-9]+)?|[零一二两三四五六七八九十百千]+)[万亿]")
_ROUND_AMOUNT = {"一":"1","二":"2","两":"2","三":"3","四":"4","五":"5","六":"6","七":"7",
                 "八":"8","九":"9","十":"10","百":"100","千":"1000","一百":"100","一千":"1000"}


_LAYER_SPEC = re.compile(r"(?P<count>[一二两双三四五六七八九十]|[0-9]{1,2})层"
                         r"(?:防弹|真空|特种|中空|钢化|加厚|隔音|保温|隔热|防爆|复合|强化|防寒){0,4}"
                         r"(?P<item>玻璃|滤网|隔板|保温板|窗户|隔音板)")


def chapter_wording_warnings(title, body, prior=()):
    """Surface likely copy errors without changing an authored title or inventing a figure."""
    yield from prose_evidence.wording_warnings(body, prior)
    amounts=_LARGE_AMOUNT.findall(title or "")
    if amounts:
        actual=list(dict.fromkeys(_LARGE_AMOUNT.findall(body)))
        for amount in amounts:
            alternatives=[item for item in actual if item[-1]==amount[-1]]
            expected=_ROUND_AMOUNT.get(amount[:-1],amount[:-1])
            if alternatives and all(_ROUND_AMOUNT.get(v[:-1],v[:-1])!=expected for v in alternatives):
                yield alternatives[0], (f"章名写「{amount}」，正文出现「{'、'.join(alternatives[:3])}」。"
                                       "请核对单位、金额和实际结果，按正文事实修正章名。")
    if wrong := re.search(r"居高临大(?=[地的，。！？、；\s]|$)",body):
        yield wrong[0], "疑似成语误写，请核对是否应为「居高临下」。"
    # Similar descriptions may concern different objects. Surface both readings
    # to the editor without converting either of them into an established fact.
    def layers(hit):
        return _ROUND_AMOUNT.get(hit["count"],"2" if hit["count"]=="双" else hit["count"])
    for hit in _LAYER_SPEC.finditer(body):
        context=body[max(0,hit.start()-20):hit.start()]
        if re.search(r"改装|更换|换成|改成|加装|拆掉|升级|原本|另一",context):
            continue
        for chapter in reversed(prior):
            previous=next((m for m in _LAYER_SPEC.finditer(chapter["body"]) if m["item"]==hit["item"]),None)
            if previous:
                if layers(previous)!=layers(hit):
                    yield hit[0],(f"第{chapter['number']}章写「{previous[0]}」，本章写「{hit[0]}」。"
                                  "请确认是否为同一处，若规格变动请补足更换或改装依据。")
                break


def prose_blockers(p, body, number=None):
    """Anchor visible defects to the actual text before requesting a semantic audit."""
    from editorial_profiles import bracket_format_allowed
    from serial_guards import META_LABELS, SYSTEM_MARKERS, chapter_meta_findings

    issues=[]
    def add(at, reason):
        start=max(body.rfind("\n",0,at)+1,at-60)
        anchor=body[start:start+220].split("\n",1)[0]
        issues.append({"severity":"blocking","origin":"code","category":"clarity","source_ids":[],
                       "quote":anchor,"reason":reason})

    for kind, hits in chapter_meta_findings(body,allow_brackets=bracket_format_allowed(p)).items():
        for hit in hits[:5]:
            at=body.rfind(hit) if kind=="truncated_ending" else body.find(hit)
            if kind=="isolated_punctuation":
                isolated=re.search(r"(?m)^[^\S\r\n]*"+re.escape(hit)+r"[^\S\n]*$",body)
                if isolated:
                    at=isolated.start()
            label=META_LABELS[kind]
            if kind=="truncated_ending":
                add(at,"章尾疑似截断，请补全末句动作和结果，保留原有情节。")
            else:
                sample=f"U+{ord(hit):04X}" if kind=="dirty_character" else hit[:40]
                add(at,f"正文含{label}「{sample}」，请按上下文改为完整中文叙述。")
    if marker := SYSTEM_MARKERS.search(body):
        add(marker.start(),"正文含占位符或软件输出标记，请清理。")

    # Preserve positions across paragraph boundaries, including multi-line speech.
    masked=re.sub(r'“[^“”]*”|「[^「」]*」|『[^『』]*』|‘[^‘’]*’|"[^"]*"',
                  lambda m:" " * len(m[0]),body)
    for match in list(re.finditer(r"[“”「」『』]",masked))[:4]:
        add(match.start(),"对白引号未配对，请核实说话人和台词边界并补齐，保留原话与自称。")
    for match in list(DIRECT_SPEECH.finditer(body))[:8]:
        if masked[match.start()]!=" " and not THOUGHT_CUE.search(body[max(0,match.start()-24):match.end()].rstrip()):
            add(match.start(),"冒号后疑似直接台词漏引号，请核实说话人，用成对中文引号标明台词，保留原话与自称。")
    for quote in prose_evidence.unmarked_lines(body):
        add(body.find(quote),"疑似直接台词漏引号，请逐处标明台词与说话人动作的边界，保留原话与自称。")
    prior = p.get("chapters",[])[max(0,number-6):number-1] if number else ()
    issues.extend(prose_evidence.duplicate_issues(body,prior))
    titles = (c.get("title") for c in p.get("chapters",[])[:number-1]) if number else ()
    for leaked in leak_matches(body,titles)[:5]:
        issues.append({"severity":"blocking","category":"rules","origin":"code","quote":leaked[:240],
                       "source_ids":[],"reason":f"正文疑似残留旧章标题、提示词破墙引用或流水日序「{leaked[:40]}」，请改为自然剧情叙述。"})
    return issues


def local_review_blockers(p, number, body, *, quality, facts=None, events=(), literal_only=False, restorations=None):
    """Run literal hard rules before paying for semantic review."""
    issues = []
    seen = set()
    for rule in author_rules(p, p["chapters"][number - 1]).values():
        for word in rule.get("blocked", []):
            at = body.find(word) if word and word not in seen else -1
            if at >= 0:
                seen.add(word)
                issues.append({"severity":"blocking","category":"rules","origin":"code","source_ids":[],
                               "quote":body[max(0,at-20):at+len(word)+20],"reason":f"正文包含作者禁用词「{word}」。"})
    if quality:
        issues.extend(prose_blockers(p,body,number))
    if not literal_only and number > 1:
        issues.extend(irreversible_issues(p, body, facts if facts is not None else ledger(p,number-1)[0], events,
                                        restorations=restorations))
    return issues


def review_basis(p, number, body):
    return {"version": VERSION, "body_hash": sig(body), "dependency_hash": dependency_hash(p, number),
            "semantic_dependency_hash": semantic_dependency_hash(p, number),
            "plan_content_hash": plan_content_hash(p, number), "plan_hash": plan_hash(p, number)}


def local_rejection(p, number, body, issues):
    return review_basis(p, number, body) | {
        "passed":False,"checks":dict.fromkeys(CHECKS,False),"issues":issues,
        "summary":"","progress":"","facts":[],"threads":[],"events":[],"quality":{},
    }


def pacing_candidate(project, number, body):
    import serial_pacing
    if not serial_pacing.running(project) or not 1 <= number <= len(project["chapters"]):
        return None
    chapters = list(project["chapters"])
    chapters[number-1] = dict(chapters[number-1], body=body)
    candidate = dict(project, chapters=chapters)
    return candidate if serial_pacing.eligibility(candidate, number)[0] else None


def review_prompt(p, number, body, total, *, quality=False, guidance=None, serial_pair=False):
    from candidate_split import effective_outline
    from context_builder import NARRATIVE_RULES, chapter_message, fit_prompt_budget, volume_material
    from serial_guards import sentence_prefix
    import serial_pacing

    c = p["chapters"][number - 1]
    prior = ledger(p, number - 1)
    _, _, threads, summaries = prior
    layout = p.get("master_outline") or {}
    boundary = next((v for v in layout.get("volumes", [])
                     if v.get("end") == number), None) if serial_pacing.settled_end(p,number) else None
    if layout.get("volumes"):
        layout = layout | {"volumes": [
            volume_material(v, sentence_prefix, 4000, 4000, details=(
                v == serial_pacing.volume_at(p,number) if serial_pacing.running(p) else v["start"] <= number <= v["end"]))
            for v in layout["volumes"]]}
    scope = "全书终局" if number == total else "卷末" if boundary else "单章"
    import editorial_profiles as profiles
    profile = profiles.review_context(p)
    material = focused_context(p, number, effective_outline(c) + "\n" + body,
                               compact_facts=True, source_ledger=prior)
    material.update({"章号": number, "全书章数": total, "章名待核实":c.get("title",""),
                     "本章原文编号": evidence_spans(body),
                     "四层题材画像": profile,
                     "验收范围": scope, "本章路标（是计划，不是事实）": effective_outline(c),
                     "故事设定（作者约束，不代表角色已知）": p.get("bible", {}),
                     "总纲（未来计划不得写入已发生事实）": layout,
                     "人工状态修正": [{"chapter": x["number"], "changes": x["cast_manual"]}
                                     for x in p["chapters"][:number] if x.get("cast_manual")],
                     "重复段落候选（可能是回忆或引文，须判断）": repeat_findings(p, number, body)})
    if number>1:
        material["前章结尾原文（核对转场与状态）"]=p["chapters"][number-2]["body"][-600:]
    reasons = ((p.get("edit_revision") or {}).get("dependency_reasons") or {}).get(c["uid"], [])
    if reasons and c.get("fact_recheck_required"):
        material["跨章衔接专项核对（逐项核实来源及时间，有冲突列入issues）"] = reasons
    if locks := canon_context(p):
        material.update(locks)
        material["铁律核验"] = "逐条对照核心口径锁。明确违背时在 continuity 报 blocking，引用相应正文并指出冲突条款。"
    material["状态提取口径"] = ("有正文依据时在 facts 记录账户余额或银两，value 和收支金额可用十进制数字字符串。"
        "人物对主角的立场有明确变化时用字段「立场档位」，从敌对、抵触、中立、支持到同盟依次为 -2 至 2。"
        "分字段记录职级、实名与称谓、肉身/分身/残魂、交接进度、物品剩余部位。未接住、要约、命令都不能当作交割。")
    if p.get("work_type") != "short_story":
        from context_builder import pacing_targets
        material["连载节奏核验"] = pacing_targets(number, total, p)
    if p.get("revision_direction"):
        material["已确认的后续修订方向"]=p["revision_direction"]
        material["修订验收规则"]="在作者指定的章节起按新规则复核。前文的旧规则是历史状态，要核对变化过程。"
    if guidance:
        material["类似问题的已验证修订经验（须用本章原文独立判断）"]=[row["guidance"] for row in guidance]
    if boundary or number == total:
        start = 1 if number == total else boundary.get("start", 1)
        rows=[r for r in summaries if r["chapter"]>=start]
        width=min(180,max(45,6000//max(1,len(rows))))
        material["本范围逐章推进记录"]=[row | {"summary":row["summary"][:width],"progress":row["progress"][:width]}
                                      for row in rows]
        material["验收承诺"] = ("检查结局兑现、主线结果与代价、核心伏笔和感情线去向，不可用新伏笔冒充完结。"
                                 if number == total else "检查卷目标是否改变局面、人物付出代价、冲突升级，不能连续原地调查。")
    if "验收承诺" in material and is_male(p):
        material["验收承诺"] = material["验收承诺"].replace("人物付出代价", "主角拿到可见战果").replace("结果与代价", "结果与所得")
    material = fit_prompt_budget(material, max_chars=24000)
    shape = {"checks": dict.fromkeys(CHECKS, True),
             "summary": "只记录本章正文实际发生的事实，120至220字，不从章纲抄未来事件",
             "progress": "本章改变的局面／扩大筹码／下一步压力，合计不超过240字" if is_male(p) else "本章改变的局面／付出代价／下一步压力，合计不超过240字",
             "plot_functions":["本章实际剧情功能，1至4个稳定短标签，如关系推进、身份冲突、程序手续、案件查证、能力成长、战斗博弈、终局兑现"],
             "facts": [{"kind": "fact", "holder": "", "subject": "人物或物品规范名",
                        "field": "境界／生死／伤势／位置／持有人／知识／关系／世界规则等稳定字段",
                        "value": "本章末状态", "quote": "B1"}],
             "events":[{"subject":"同一规范名","field":"同一属性","from":"旧状态","to":"新状态",
                            "type":"transfer / death / revival / rank_change / debit / credit / action",
                            "subject_role":"type 为 action 时主动行为者填 agent；其他事件省略",
                            "amount":"金额用正十进制字符串，计数用正整数，其他事件不填",
                            "quote":"变化过程的本章原句"}],
             "threads": [{"id": "沿用旧ID，新伏笔自取稳定短ID", "desc": "伏笔描述", "status": "open / advanced / resolved",
                           "due": 0, "quote": "本章实际埋下、推进或回收的原句"}],
             "preconditions": [{"fact_id": "相关旧事实ID", "expected": "照抄行动前必须已成立的同主体同属性起点。持有人填人名。转场抵达、交接、晋阶后的结果只写facts。无法确认时删除此前提",
                                "quote": "依赖这个前提的本章原句"}],
             "issues": [{"severity": "blocking / warning", "category": "continuity / knowledge / causality / beats / progression / resolution / hook / pacing / rules",
                         "reason": "具体冲突、依据、影响和修复建议", "quote": "问题所在的本章原句",
                         "missing_event": "仅在完全漏写本章核心事件时，逐字引用章纲的必写事件；否则留空",
                         "source_ids": ["引用的历史事实ID，无则空数组"],
                         "same_state_only":"只有备注前后确属同一事实、明确无冲突时才填true"}]}
    task = (REVIEW_MARKER + "\n你是独立于写作者的连续性编辑。先逐项核查，再输出JSON，不按感受打分。"
            "客观事实、角色误解、传闻、欺骗、倒叙和梦境必须分开；境界/持有人变化有过程就不是矛盾。"
            "不要把总纲、章纲或作者设定直接当作已经发生的剧情或角色知识。"
            "facts只收录本章正文有原句支持的当前状态和变化，未变的不用重复。"
            "每条subject、field、value都是非空字符串，field只填一个属性名；无法确定的整条省略。"
            "权限或持有人原句须同时证实对象、获权人或持有人及权限等级或实际持有动作；仅初始化、出现、操作不能推断最高权限。"
                "持有人字段的value只填持有人的规范人名或机构名。物品已经丢失且新持有人未知，填持有人不明。"
                "收纳位置、数量、外观、封条、代管限制或手续另作字段。持有人未变时省略这条状态。"
            "kind填fact、belief或claim。holder仅供belief/claim填写知情者或说话者；写fact时可省略holder。"
            "同一人物/物品用稳定规范名、同一属性沿用旧field；陈述人物相信某事应记belief，不能升级为fact。"
            "重要物品持有人、生死、境界发生变化时，events必须说明旧状态到新状态的过程和证据，不能只有新状态一句话。"
            "须跨句跨段检查转场和破境，分清本人修为、招式或外来灵力、器物灵光与暗纹；持有物品与知道配方分别记录。"
            "称谓与实名、分身与死者、职级变化需核查身份桥接；同职同门不等于同一人或共享知识。"
            "分别跟踪唯一物品、已耗部位、余料、补货与新的一件；载体和融入物、实物与焚去的附着物须分清。"
            "若已确认死亡的人物在当前时间线亲自行动，可记action，subject_role填agent，原句须包含人物与主动行为。"
            "重要物品融合或销毁请记录形态，重新实体出现须核对恢复证据。死者旧部行动、尸身被移动、悼念、回忆、冒名或另有解释的行动应区分；假死真相揭开或明确复生应记真实状态变化。"
            "作者规则或正文明确给出整数系统积分、库存件数时，事实value、事件from、to用同单位的纯数字字符串。"
            "有明确收支时events用credit或debit，金额允许小数，计数用正整数，同一资源按本章发生顺序排列。"
            + RESOURCE_INSTRUCTION +
            "现金余额、银行卡余额、采购预算、公司资产分别用独立同名field，事实只记末笔余额。证据不全时注明缺口，禁止推算虚构交易。"
            "核对前章末尾、章纲及本章开场的地点和物件规格，转场须有依据，已经发生的事件不得再次充当首次发生。"
            "核查买卖方向、付款人、收款人和到账凭据。核查错字和不完整成语，引用原句。"
            "先辨认说话人与旁白，保留台词自称，一次列全漏标段落。核对称谓、职级和人名。"
            "确定串名时引用含错名的原句和正确角色名，不确定则仅提示。核对同一人物在本章的两次抵达、"
            "门被毁后又被推开、比赛已结束又要开始等可疑重演，排除回忆、折返、另件及不同赛程。"
            "前后同一环节的明确冲突给出两处原文。材质、叫法或动线有歧义时只提示核查。"
            "核对章名核心数字、时间与实际结果，百亿与十亿不可混同；单纯章名不符不改正文，不计入剧情阻断项。"
            "核实第一屏冲突与兑现，清单灌水、AI总结腔和说教标注具体跳读原句。必须检查本书题材和核心承诺是否推进，避免多章重复同一种剧情功能；未覆盖范围不等于已经检查。"
            "本章完整正文已按顺序拆句编号在「本章原文编号」中，优先把对应的 B 编号直接填入 quote（例如 B12），程序会还原为原句。"
            "也可填逐字原文，4至240字，不要自行改写引文。source_ids只能引用提供的历史事实ID。"
            "少量提取真正发生的变化。尤其threads只列本章确实埋下、发生变化或回收的伏笔；切勿列计划中的伏笔。"
            "同一伏笔保留原承诺，推进须引用直接相关的实质进展。后续新危机另建ID，禁止更换描述冒充原线兑现。"
            "未发现变化时facts/threads/preconditions可为空。summary、progress不可为空。"
            "未能检查的项checks填false并解释，不能伪装为通过。单章无需完结时resolution填true。"
            "blocking 宁缺毋滥，只用于确凿的严重事实、生死或设定矛盾、严重视角或人称穿帮、"
            "关键行动前提缺失、严重越权知情、明确违规红线、完全漏写本章核心事件或终章未兑现主线。"
            "非致命节奏、章尾钩子、推进偏慢、衔接不够顺和润色建议一律标 warning，避免无谓整章返工。"
            "分别核对截止、到达、开始等不同时间节点。若本章与历史事实原文对同一事件的时间有明确冲突，"
            "且本章没有写明改期等原因，标为blocking，同时给出本章quote和对应历史事实source_ids。"
            "确认为同一事实、仅重复原句的备注才可填same_state_only为true，并在preconditions引用同一事实；有任何疑点均不填。"
            "完全漏写核心事件时用 beats，checks.beats 填 false，missing_event 引用章纲，quote 可留空。"
            "终章核心主线未收束也可不填 quote；其他 blocking 必须有本章逐字原句。"
            "不能修改旧事实来迎合新稿。不要输出修订正文。")
    task += ("\n核对本章是否给主角能力首次擅加每日次数、冷却、消耗、反噬或冻结，或用别的名称恢复作者已取消的限制。"
             "仅在作者或前文未确立该限制且有本章原句时报告；对手施压与人物选择的后果照常验收。")
    if number==total and p.get("ending_policy")=="he":
        task += "\n"+ending_rule(p)+"悲剧或归宿缺失属于终局未兑现，作为 blocking 报告，并说明应写实的结果。"
    rules=author_rules(p,c)
    if quality or has_semantic_rules(rules):
        material.update(rules)
    # Local rechecks can collect evidence without enabling automatic prose repair.
    if quality or (c.get("plot_audit") and (c.get("body") != body or not body_receipt(c).get("reader_response"))):
        profile = reader_response.focus(p,number,[(p["chapters"][row["chapter"]-1].get("plot_audit") or {}) for row in summaries[-2:]])
        material["本章读者兑现检查"] = profile
        shape["reader_response"] = reader_response.SHAPE
        task += ("\n按「本章读者兑现检查」填 reader_response。用正文编号分别标人物行动或具体压力、已经发生的因果结果。"
                 "旁人惊讶、抽象宣称地位上升或口头承诺本身无法证明兑现。"
                 "若本章有扎实的蓄势、张力或旧冲突升级，允许填 setup，引用具体场景即可，无须补奖励。"
                 "有具体铺垫但该出现的回报完全没写，填 missing 并给原场景内能执行的一步改法。"
                 "暂时找不到证据则填 unverified。同步填写reader_response.retention，chapter填本章实际章号。"+retention.TASK)
    if quality:
        material["章末原文（章尾证据从此引用）"] = body[-700:]
        shape["quality"] = {
            "payoff": {"grade": "strong / weak / missing", "quote": "实际兑现或最接近兑现的一处原句",
                       "reason": "主角在本章做了什么，实际改变了什么；给出具体改法"},
            "hook": {"grade": "strong / weak / missing / closure（仅终章）", "quote": "章末原文中的一句",
                     "reason": "结尾留下什么具体压力、选择或待解问题；终章说明如何收束"},
            "rules": RULE_GRADE}
        task += ("\n另行给出quality三项判断。兑现可以是局势反转、当众验证、关系或任务取得的真实进展，"
                 "按题材和本章目标判断；仅预告未来收益、反派口头认输却局势没变，不能判为有效兑现。"
                 "严查「静态书房开会/盘账复盘水章」：若整章主要靠人物坐书房商议对策、盘点账目或口头分析反派阴谋充数（即便引号对白占比达标）却无现场交锋或突发变故，payoff 须判 weak 或 missing 并要求改为现场行动冲突。"
                 "章尾需要具体可追问的压力、选择、结果或新信息（最后200字强钩子）。按章末实际文字判断，空喊马上有大事或「各自回房歇息/散会/静待明日」平淡收尾一律判 weak 或 missing。"
                 "同时核查是否严守主角有限视角（若切到反派书房写全知密谋独白须在 issues 指出改回主角侧线索反推）及单场群戏是否堆砌过多配角人名。"
                 "最终章可用closure：从章末具体动作或已发生结果判断，读者应看得出主冲突和主角去向；"
                 "新任务、下章再见或含糊的感悟不能冒充收束。"
                 "规则只判作者明确的要求；例如按作者限制逐次核对系统使用与实际支付的代价、女主是否亲自行动。"
                 "兑现和追读意见要可操作，列为编辑建议。能明确定位的作者硬规则违规仍须修订。")
        if p.get("work_type") != "short_story":
            material["追读钩子记录"] = hook_targets(p, number, total, threads, editorial=True)
            shape["reader_hooks"] = {
                "question": "章尾让读者追问的具体问题；终章或缺失填空字符串",
                "continues": "章尾承接未完短钩子时填已有ID，否则填空字符串",
                "secondary": {"question":"正文另一个中长悬念","quote":"独立的本章B编号",
                              "tier":"volume / book","continues":"推进已有中长悬念则填ID，否则填空"},
            }
            task += ("\n如有明确的追读点，输出reader_hooks，用一句话说明读者接下来期待看到什么。"
                     "章里的选择、后果、新信息或压力应和主线相关；泛泛预告或同一种惊吓反复出现时记为偏弱。"
                     "正文确有不同的重要长线时，用另一处正文给secondary；没有时填null。"
                     "参考到期和卷末记录，优先检查读者看得见的短线回报。"
                     "若正文确有推进或回收，将对应ID、advanced或resolved、本章原句填入threads；保留原问题，"
                     "逐一核对资料中的到期、逾期追讨及卷末推进ID。只有原句给出旧问题的答案、实质新线索或可见结果，才登记对应变化。"
                     "禁止拿另一个悬念的引文充数。终章写出关键结果，收束明确时用closure。"
                     "对照近期推进判断是否反复用同一种翻盘办法；给出能产生新局面的动作建议。")
    elif has_semantic_rules(rules):
        shape["rule_check"]=RULE_GRADE
        task+=("这是已保存正文的复核。逐条对照作者全书和本章正文限制，单独给rule_check结论。"
               "只有能在本章原文定位的明确违规则判violation，由作者设定推测的事件不算违规。")
    if quality and (candidate := pacing_candidate(p, number, body)):
        import serial_stage_review as stage
        _, pacing, decision_shape, _ = stage.pacing_prompt(candidate, number)
        material["本章收束核对"] = {k:v for k,v in pacing.items() if k != "本章正文"}
        shape["pacing"] = decision_shape
        task += stage.PACING_REVIEW_TAIL
    if serial_pair and (previous:=reader_response.pair_source(p,number)):
        material["同批前一章原文编号"]=previous
        shape["pair_pacing"]=reader_response.PAIR_SHAPE
        task+=("\n对照同批两章正文检查衔接及整体进展，尤其核对前一章最后造成的压力或结果。自然转场、有效蓄势、同一冲突的升级允许 setup 或 progress。"
               "仅在有充分依据说明章尾形成的压力、选择或结果被无故丢掉，或者本章复演同一个冲突且局面未变时，填 stalled。"
               "previous_ref 必须来自同批前一章编号表，candidate_ref 来自本章编号表。找不到两边依据时填 unverified。")
    import chapter_titles
    task += chapter_titles.review_instructions(p, c, material, shape)
    task += ("\n生成前逐条确认引文编号。facts、threads、events只写编号表能直接证实的条目；"
             "找不到编号的可选提取项请省略。已经发现的剧情矛盾必须保留在issues。"
             "\n输出JSON结构：" + packed(shape))
    from editorial_profiles import review_matrix
    material["频道专项核验"] = review_matrix(p)
    pacing_tail = ("\n【弹性连载】参考章次不判定卷末或终局。终卷正文已写出自然落点时，"
                   "章尾可判 closure；全书收束由后续阶段复核与完结核对核实。"
                   if serial_pacing.terminal_volume(p) else "")
    return chapter_message(NARRATIVE_RULES, task, material, pacing_tail, audit=True)


def validate(p, number, body, value, *, quality=False, finale=False, omit_unproven=False, serial_pair=False,
             wording_patch=False, recheck=False):
    if not isinstance(value, dict):
        raise AuditError("剧情验收未返回对象")
    checks = value.get("checks")
    invalid_checks = ["checks."+key for key in CHECKS if not isinstance(checks, dict) or type(checks.get(key)) is not bool]
    if invalid_checks:
        raise AuditError("剧情验收缺少完整的六项检查结果，JSON 字段缺失或类型无效：" + "、".join(invalid_checks))
    for key, maximum in (("summary", 1500), ("progress", 600)):
        if not isinstance(value.get(key), str) or not 1 <= len(value[key].strip()) <= maximum:
            raise AuditError("剧情验收缺少有效的" + key)
    facts, history, old_threads, recent = ledger(p, number - 1)
    sources = {r["id"]: r for r in history}
    latest = {(r["kind"],r["holder"],r["subject"],r["field"]):r for r in facts}
    cleaned = {}
    omissions=[]
    issues=[]
    spans=evidence_spans(body)
    entities = narrative.contract(p).get("entities",[])
    # The contract also names locations and objects. Only character names disqualify a place value.
    names = {r["name"] for r in p.get("role_cards",[]) if isinstance(r,dict) and r.get("name")}
    names.update(r["subject"] for r in facts if r["field"] in evidence.RANKS | evidence.LOCATIONS)
    names.update(alias for r in entities if r.get("name") in names for alias in r.get("aliases",[]) if alias)
    for index,raw in enumerate(_rows(value, "facts", 32),1):
        row=resolve_quote(raw,spans)
        kind=row.get("kind")
        if isinstance(kind,str):
            kind=kind.strip().lower()
            kind={"事实":"fact","客观事实":"fact","信念":"belief","认知":"belief","说法":"claim","传闻":"claim"}.get(kind,kind)
            row=row | {"kind":kind}
        if kind not in ("fact","belief","claim") or not has_quote(body, row.get("quote")):
            detail=(f"第{index}条事实引用不在本章正文，请使用B编号" if kind in ("fact","belief","claim") else
                    f"第{index}条事实的kind必须为fact、belief或claim")
            if omit_unproven:
                omissions.append(detail)
                continue
            raise AuditError(detail)
        if type(row.get("value")) is int:
            row=row | {"value":str(row["value"])}
        invalid=next((key for key in ("subject", "field", "value")
                      if not isinstance(row.get(key),str) or not 1<=len(row[key].strip())<=300),None)
        if invalid:
            if omit_unproven or invalid=="field":
                omissions.append(f"第{index}条可选事实缺少有效字段：{invalid}")
                continue
            raise AuditError("事实条目字段无效：" + invalid)
        # The holder is only meaningful for knowledge or reported speech.
        holder = "" if kind=="fact" else row.get("holder", "")
        if not isinstance(holder, str) or len(holder) > 40 or (kind!="fact" and not holder.strip()):
            if omit_unproven:
                omissions.append(f"第{index}条可选事实缺少可核对的知情者或说话者")
                continue
            raise AuditError("角色认知和言论必须注明知情者／说话者")
        if (row["kind"]=="fact" and re.search(r"以为|误以为|听说|据说|传闻|梦见|谎称|怀疑",row["quote"])
                and not re.search(r"但是|然而|其实|却|事实上|实际上|证实|确认",row["quote"])
                and len([s for s in re.split(r"[，。；！？]",row["quote"]) if s.strip()])==1):
            raise AuditError("该引文只有角色认知、传闻或推测，不能提取为客观事实；请改为belief/claim或移除这条事实，不修改正文")
        item = {k: row[k].strip() for k in ("kind", "subject", "field", "value", "quote")}
        if kind=="fact" and item["field"] in {"持有人","owner"}:
            identity=holder_name(p,item["value"])
            if not identity:
                omissions.append(f"{item['subject']}的持有人没有明确的人名或机构名，未改写持有记录")
                continue
            item["value"]=identity
        if kind == "fact":
            item["field"] = account_field(row | {"field":item["field"]})
        item["subject"]=canonical(p,item["subject"])
        if kind=="fact" and item["field"] in evidence.RANKS:
            rank = evidence.normalized_state(item["subject"],item["field"],item["value"])
            if (not rank or rank in item["quote"] and not evidence.rank_statement(item["subject"],rank,item["quote"])
                    or re.search(r"鼎身|灵光|暗纹|法阵|大阵|配方|招式|灵力",item["value"])
                    or rank not in item["quote"] and re.search(r"鼎身|灵光|暗纹|法阵|大阵|配方|招式|灵力",item["quote"])):
                omissions.append(f"{item['subject']}／{item['field']}：原句未确认人物本身的境界，未入账")
                continue
        if kind == "fact" and item["field"] in RESOURCE_FIELDS:
            if gap := resource_evidence_gap(item):
                omissions.append(f"{item['subject']}／{item['field']}：{gap}，未记入账本")
                continue
        if kind == "fact" and (item["field"] in {"持有人","owner"} or _RIGHTS.search(item["field"])):
            covered = _status_covered(p,item["subject"],item["field"],item["value"],item["quote"])
            if not covered and item["field"] in evidence.OWNERS:
                # Recover the original full sentence if the cited fragment left out the receiving actor.
                matches = [q for q in spans.values() if normalized(item["quote"]) in normalized(q)
                           and _status_covered(p,item["subject"],item["field"],item["value"],q)]
                if len(matches)==1:
                    item["quote"] = matches[0]
                    covered = True
            if not covered:
                omissions.append(f"{item['subject']}／{item['field']}：引文不能证明归属或权限，未更新")
                old=latest.get(("fact","",item["subject"],item["field"]))
                if old and old["value"] != item["value"]:
                    issues.append({"severity":"warning" if checks["continuity"] else "blocking",
                                   "category":"continuity","origin":"code","quote":item["quote"],
                                   "source_ids":[old["id"]],
                                   "reason":f"{item['subject']}／{item['field']}：原句未覆盖转移过程，需对照前章核实。"})
                continue
        item["entity_id"]=next((e["id"] for e in entities if e.get("name")==item["subject"]),
                                "entity-"+sig(item["subject"])[:16])
        item.update(holder=canonical(p,holder.strip()), chapter=number, source_uid=p["chapters"][number-1].get("uid", ""),
                    body_hash=sig(body))
        item["id"] = sig(packed(item))[:24]
        cleaned[(item["kind"], item["holder"], item["subject"], item["field"])] = item
    threads = []
    existing_hooks = {r["id"]:r for r in old_threads}
    for index,raw in enumerate(_rows(value, "threads", 20),1):
        row=resolve_quote(raw,spans)
        due=row.get("due",0)
        if isinstance(due,str) and due.isascii() and due.isdecimal() and len(due)<=4:
            row=row | {"due":int(due)}
        if not has_quote(body,row.get("quote")) and omit_unproven:
            omissions.append(f"第{index}条伏笔变化缺少本章原文依据")
            continue
        if (row.get("status") not in ("open", "advanced", "resolved") or not has_quote(body, row.get("quote"))
                or not isinstance(row.get("id"), str) or not 1 <= len(row["id"]) <= 60
                or not isinstance(row.get("desc"), str) or not 1 <= len(row["desc"]) <= 300
                or type(row.get("due", 0)) is not int or not 0 <= row.get("due", 0) <= 1000):
            raise AuditError(f"第{index}条threads没有有效本章证据或必要字段；请填写原文B编号、id、desc、status及整数due")
        prior = existing_hooks.get(row["id"])
        cleaned_thread = {k: row.get(k, 0) for k in ("id", "desc", "status", "due", "quote")} | {"chapter": number}
        if prior:
            if prior["status"] in ("resolved", "dropped"):
                continue
            cleaned_thread.update({k: prior[k] for k in ("tier", "planted") if k in prior})
            if prior.get("tier") == "chapter" and row["status"] == "advanced":
                cleaned_thread["due"] = min(narrative.total(p), number + 3)
        elif row["id"].startswith("reader-"):
            continue
        if not cleaned_thread["due"]:
            cleaned_thread["due"] = (prior or {}).get("due") or min(narrative.total(p), number + 5)
        if prior:
            cleaned_thread = evidence.thread_update(prior,cleaned_thread)
            if not cleaned_thread:
                omissions.append(f"伏笔{row['id']}的引文未能证明原承诺取得进展，保留上次可靠凭据")
                continue
        if cleaned_thread["status"] == "resolved":
            cleaned_thread.update(resolution="payoff", settled_chapter=number)
        threads.append(cleaned_thread)
    events=value.get("events",[])
    if not isinstance(events,list) or len(events)>32 or any(not isinstance(e,dict) for e in events):
        raise AuditError("状态转移事件数组无效")
    verified_events=[]
    for index, raw in enumerate(events, 1):
        event=resolve_quote(raw,spans)
        if event.get("type") in ("credit","debit") and isinstance(event.get("field"),str):
            event = event | {"field":account_field(event)}
            event = {k:(str(v) if k in {"from","to"} and type(v) is int else v)
                     for k,v in event.items() if not (k=="to" and v is None)}
        malformed = next((key for key in ("subject","field","type","from","to","subject_role")
                          if key in event and not isinstance(event[key], str)), None)
        monetary = event.get("type") in ("credit","debit") and isinstance(event.get("field"),str) and event["field"] in RESOURCE_FIELDS
        if malformed:
            detail = f"events[{index - 1}].{malformed} 须为字符串"
            if monetary or not omit_unproven:
                raise AuditError(detail)
            omissions.append(detail)
            continue
        if has_quote(body,event.get("quote")):
            if event.get("type") in ("credit", "debit"):
                event = event | {"subject":canonical(p,event.get("subject","").strip()),
                                 "field":account_field(event)}
                if not event["subject"] and event["field"] in RESOURCE_FIELDS:
                    raise AuditError("收支事件缺少账户主体，请核对原文。")
                if event["field"] not in RESOURCE_FIELDS:
                    omissions.append("收支事件未指明有效资源字段，未记入账本")
                    continue
                if gap := resource_evidence_gap(event):
                    omissions.append(f"{event['subject']}／{event['field']}：{gap}，未记入收支")
                    continue
                if event["field"] in STONE_FIELDS:
                    account = (event["subject"],event["field"])
                    previous = latest.get(("fact","",*account))
                    opening = event | {"value":event.get("from"), "type":""}
                    if not previous and (not re.search(r"原本?有|起初有|最初有|期初|原先有|原先还剩",event["quote"])
                                         or resource_evidence_gap(opening)):
                        omissions.append(f"{account[0]}／{account[1]}：未证实期初数，单笔交易不推定余额")
                        continue
                event=complete_stock_event(event)
            if (event.get("field") in {"持有人","owner"} or _RIGHTS.search(event.get("field",""))) and (
                    not event.get("to") or not _status_covered(p,event.get("subject",""),event["field"],event["to"],event["quote"])):
                omissions.append("转移事件原句未覆盖对象及持有或权限关系，未记入变更")
                continue
            if event.get("field") in evidence.RANKS and event.get("type")=="rank_change":
                rank = evidence.normalized_state(event.get("subject",""),event["field"],event.get("to",""))
                if (not rank or not event.get("subject") or
                        not evidence.rank_statement(event["subject"],rank,event["quote"])):
                    omissions.append("境界变化事件缺少本人和目标境界的共同依据，未记入变更")
                    continue
            verified_events.append(event)
        elif omit_unproven and not monetary:
            omissions.append("有状态转移缺少本章原文依据")
        else:
            raise AuditError("状态转移事件缺少本章原句")
    events=verified_events
    issues.extend(reconcile_resources(cleaned, events, latest, number, p["chapters"][number-1], sig(body)))
    critical={"持有人":r"交给|递给|还给|递还|交还|夺走|抢走|归还|取回|接过|交到|系在|佩在|拾起|捡起",
              "owner":r"交给|递给|还给|递还|交还|夺走|抢走|归还|取回|接过",
              "生死":r"验尸|尸身|尸体|尸骨|气息断|确认死亡|复活|复生|起死回生|转世",
              "境界":r"突破|晋升|跌落|废去|渡劫|凝丹|结丹|重修",
              "rank":r"突破|晋升|跌落|废去|渡劫|凝丹|结丹|重修"}
    critical.update(dict.fromkeys(evidence.RANKS,critical["境界"]))
    for f in cleaned.values():
        old=latest.get((f["kind"],f["holder"],f["subject"],f["field"]))
        if old and f["kind"]=="fact" and (attribute:=evidence.identity_gap(old,f,body)):
            issues.append({"severity":"warning","category":"continuity","origin":"code",
                           "quote":f["quote"],"source_ids":[old["id"]],
                           "reason":f"{f['subject']}的{attribute}从「{old['value']}」变为「{f['value']}」，请核实称谓与身份桥接。"})
        if f["kind"]=="fact" and f["field"] in RESOURCE_FIELDS and resource_value(f["value"], f["field"]) is None:
            raise AuditError("明确的资源状态应填纯数字，金额可带小数；没有正文依据时不要提取。")
        pattern=critical.get(f["field"])
        if not old or not pattern or f["kind"]!="fact":
            continue
        ownership=f["field"] in {"持有人","owner"}
        compare=(lambda value:holder_name(p,value)) if ownership else normalized
        former,current=compare(old["value"]),compare(f["value"])
        if (former==current or ownership and not former
                or evidence.same_attribute(f["subject"],f["field"],former,current,old["quote"],f["quote"])):
            continue
        witnesses=[f["quote"]]+[e["quote"] for e in events if canonical(p,e.get("subject",""))==f["subject"]
                  and e.get("field")==f["field"] and isinstance(e.get("from"),str) and isinstance(e.get("to"),str)
                  and compare(e["from"])==former and compare(e["to"])==current]
        def window_around(quote):
            if not quote:
                return ""
            idx = body.find(quote)
            if idx < 0:
                return quote
            return body[max(0, idx - 220):min(len(body), idx + len(quote) + 220)]

        def shows_change(quote):
            if f["field"] in evidence.RANKS:
                return evidence.rank_progression(f["subject"],quote,body,names)
            ctx = window_around(quote)
            if not ownership:
                return re.search(pattern, ctx)
            if current=="持有人不明":
                return mentioned(p,f["subject"],ctx) and re.search(r"不见了|不翼而飞|找不到|已经丢了|已失窃",ctx)
            return re.search(pattern,ctx) and (
                mentioned(p,current,ctx) or mentioned(p,former,ctx)
            )

        if not any(shows_change(quote) for quote in witnesses):
            # When the LLM continuity check itself passed, this is usually a pronoun/multi-sentence transfer
            # or an auditor extraction slip — record as warning instead of deadlocking overnight writing.
            sev = "warning" if checks.get("continuity") else "blocking"
            disposition = ("已记录提醒，留待原文复核" if sev == "warning"
                           else "连续性检查未通过，须补明转移依据后复审")
            issues.append({"severity":sev,"category":"continuity","origin":"code","quote":f["quote"],"source_ids":[old["id"]],
                "reason":f"重要状态从「{old['value']}」变成「{f['value']}」，未能从本章原文核对同一主体的完整转移过程：{f['subject']}／{f['field']}（{disposition}）。"})
    suggestions = []
    from candidate_split import effective_outline

    outline = normalized(effective_outline(p["chapters"][number-1]))
    current_text = normalized(body)
    for raw in _rows(value, "issues", 24):
        row=resolve_quote(raw,spans)
        if (row.get("severity") not in ("blocking", "warning") or row.get("category") not in REVIEW_CATEGORIES
                or not isinstance(row.get("reason"), str) or not 1 <= len(row["reason"]) <= 1600):
            raise AuditError("审阅意见格式无效")
        category, severity = row["category"], row["severity"]
        missing_event = row.get("missing_event")
        event_text = normalized(missing_event) if isinstance(missing_event, str) else ""
        missing_core = (category == "beats" and not checks["beats"] and 4 <= len(event_text) <= 240
                        and event_text in outline)
        missing_finale = category == "resolution" and finale and not checks["resolution"]
        cited = bool(row.get("quote") or row.get("quote_ref"))
        if cited:
            row = verified_issue(raw, number, spans, body)
        quote = row.get("quote") or ""
        exact = isinstance(quote, str) and 4 <= len(normalized(quote)) <= 240 and normalized(quote) in current_text
        if cited and not exact:
            suggestions.append(row | {"quote":"","severity":"advisory","source_ids":[],"quote_verified":False})
            omissions.append("审阅意见的引文未命中对应章节原文")
        if (category in EDITORIAL_WARNINGS or category == "beats" and not missing_core
                or not exact and not (missing_core or missing_finale)):
            severity = "warning"
        if exact and prose_evidence.wrong_name(p,quote,row["reason"]):
            category,severity = "continuity","blocking"
        ids = row.get("source_ids", []) if exact else []
        if cited and not exact and category not in EDITORIAL_WARNINGS | {"continuity", "beats"} and not missing_finale:
            continue
        if omit_unproven and severity == "warning" and (
                isinstance(ids,list) and any(isinstance(x,str) and x not in sources for x in ids)
                or quote and not has_quote(body,quote)):
            omissions.append("有非阻断意见缺少对应的原文或历史事实，未作为已确认意见")
            continue
        if not isinstance(ids, list) or any(not isinstance(x, str) or x not in sources for x in ids):
            raise AuditError("审阅意见引用了不存在的历史事实")
        issues.append({"severity":severity,"category":category,"reason":row["reason"],
                       "quote":quote if exact else "", "source_ids":ids} |
                      ({"missing_event":missing_event.strip()} if missing_core else {}) |
                      ({"same_state_only":True} if raw.get("same_state_only") is True else {}) |
                      ({"quote_verified":False} if cited and not exact else {}))
    dependencies=[]
    unchanged=[]
    for raw in _rows(value, "preconditions", 20):
        row=resolve_quote(raw,spans)
        fact_id=row.get("fact_id")
        old = sources.get(fact_id) if isinstance(fact_id,str) else None
        if not old or not has_quote(body, row.get("quote")) or not isinstance(row.get("expected"), str):
            omissions.append("有行动前提缺少可核对的历史事实编号或本章原文，不判为前提冲突")
            continue
        old=latest[(old["kind"],old["holder"],old["subject"],old["field"])]
        for aliases in (evidence.LOCATIONS, evidence.RANKS, evidence.OWNERS):
            if old["field"] in aliases:
                old=max((latest.get((old["kind"],old["holder"],old["subject"],f),old) for f in sorted(aliases)),
                        key=lambda row:row["chapter"])
                break
        dependencies.append({k:old.get(k,"") for k in ("id","kind","holder","subject","field")} | {"quote":row["quote"]})
        # This compares declared states, not the meaning of free-form prose.
        ownership=old["field"] in {"持有人","owner"}
        former,expected=(holder_name(p,v) for v in (old["value"],row["expected"])) if ownership else ("","")
        if ownership and (not former or not expected or normalized(row["expected"])==normalized(old["subject"])):
            omissions.append(f"{old['subject']}的行动前提只描述了物品，未给出可比较的持有人")
            continue
        equal_owner=ownership and former==expected
        new_state=cleaned.get((old["kind"],old["holder"],old["subject"],old["field"]))
        changed=new_state and new_state["value"]!=old["value"]
        if (old["kind"]=="fact" and not changed and row["expected"]==old["value"]
                and normalized(row["quote"])==normalized(old["quote"])):
            prior_body=p["chapters"][old["chapter"]-1]["body"]
            before=witness_contexts(prior_body,old["quote"])
            if before and witness_contexts(body,row["quote"])==before:
                unchanged.append({"id":old["id"],"quote":row["quote"]})
        if (not equal_owner and not same_state(old["subject"],old["value"],row["expected"])
                and not evidence.same_attribute(old["subject"],old["field"],old["value"],row["expected"],
                                                old["quote"],row["quote"])):
            gap=evidence.unsupported_premise(old,row["expected"],row["quote"],body,names)
            if ownership and not _status_covered(p,old["subject"],old["field"],expected,row["quote"]):
                gap="原句无法证实所填持有人"
            if gap:
                omissions.append(f"{old['subject']}／{old['field']}：{gap}，不判为前提冲突")
                dependencies.pop()
                continue
            dense_ownership=ownership and max(len(old["value"]),len(row["expected"]))>24
            typed=(old["field"] in critical and not dense_ownership) or (
                old["field"] in {"位置","地点","location","身份","identity"}
                and max(len(old["value"]),len(row["expected"]))<=16)
            strict=typed or not omit_unproven
            difference=(f"行动前提与第{old['chapter']}章记录不符" if strict else
                        f"行动前提与第{old['chapter']}章记录表述不同")
            issues.append({"severity": "blocking" if strict else "warning", "category": "continuity", "quote": row["quote"],
                           "source_ids": [old["id"]],
                           "reason": f"{difference}：{old['subject']}／{old['field']}记录为「{old['value']}」，"
                                     f"本章依赖「{row['expected']}」。"+
                                     ("需核实或补足变化过程。" if strict else "保留两处原文供审核。")})
    for key, ok in checks.items():
        if key in CHECKS and not ok and not any(i["category"] == key for i in issues):
            essential = key in {"knowledge","causality"} or key=="resolution" and finale
            unverified = any(i["category"] == key for i in suggestions)
            if unverified and not essential:
                continue
            issues.append({"severity": "blocking" if essential else "warning",
                           "category": key, "quote": "", "source_ids": [],
                           "reason": "审稿判定核心逻辑未通过，原引文待核实，请复核修正" if unverified else "该项未获充分核实：" + key})
    qualities=value.get("quality")
    if isinstance(qualities,dict):
        qualities={k:resolve_quote(v,spans) if isinstance(v,dict) else v for k,v in qualities.items()}
    import serial_pacing

    quality_results = check_quality(qualities, body, finale or serial_pacing.terminal_volume(p)) if quality else {}
    if quality and not quality_results:
        raise AuditError("新稿缺少本章兑现、章尾钩子或正文限制的质量审核。")
    rules=author_rules(p,p["chapters"][number-1])
    if not quality and has_semantic_rules(rules):
        row=value.get("rule_check")
        if not isinstance(row,dict):
            raise AuditError("旧稿复核必须包含对已保存作者硬性规则的检查。")
        quality_results=check_quality({"rules":resolve_quote(row,spans)},body,finale,rule_only=True)
    restorations = []
    issues.extend(local_review_blockers(p,number,body,quality=quality,facts=facts,events=events,
                                        restorations=restorations))
    for old, state, quote in restorations:
        key = ("fact","",old["subject"],old["field"])
        if key not in cleaned and has_quote(body,quote):
            row = {k:old[k] for k in ("kind","holder","subject","field","entity_id") if k in old}
            row.update(value=state,quote=quote,chapter=number,source_uid=p["chapters"][number-1].get("uid",""),
                       body_hash=sig(body))
            cleaned[key] = row | {"id":sig(packed(row))[:24]}
    track_style = quality and p.get("work_type") != "short_story"
    for key, row in quality_results.items():
        if row["grade"] == "unverified":
            suggestions.append({"severity":"advisory","category":key,"reason":row["reason"],
                                "chapter":number,"quote":"","quote_verified":False})
            if key == "hook":
                issues.append({"severity":"warning","category":key,"reason":row["reason"],
                               "quote":"","source_ids":[],"quote_verified":False})
        if row["grade"] in {"weak", "missing", "violation"}:
            strict = key == "rules" and row["grade"] == "violation"
            issues.append({"severity": "blocking" if strict else "warning",
                           "category": key, "quote": row["quote"], "source_ids": [],
                           "reason": f"{QUALITY_LABELS[key]}{QUALITY_GRADES[row['grade']]}：{row['reason']}"})
    if track_style:
        track_reader_hooks(p, number, body, value, quality_results, old_threads, threads, issues)
    texture_flags = []
    if quality:
        for quote, reason in chapter_wording_warnings(p["chapters"][number-1].get("title"),body,
                                                     p["chapters"][max(0,number-6):number-1]):
            issues.append({"severity":"warning","category":"clarity","origin":"code","quote":quote,
                           "reason":reason,"source_ids":[]})
        if pov_issue := pov_mismatch_issue(p, number, body):
            issues.append(pov_issue)
        if b_issue := bureaucracy_issue(p, number, body):
            issues.append(b_issue | {"severity":"warning"})
        if era_issue := worldview_drift_issue(p, number, body):
            issues.append(era_issue)
        if tex_issue := prose_texture_issue(body, p, number):
            texture_flags = list(tex_issue.get("texture_flags") or [])
            issues.append(tex_issue)
    reader = {}
    previous = p["chapters"][number-1].get("plot_audit") or {}
    prior_reader = previous.get("reader_response") or {}
    same_text = previous.get("body_hash")==sig(body)
    if quality or value.get("reader_response"):
        target=reader_response.focus(p,number,[(p["chapters"][row["chapter"]-1].get("plot_audit") or {}) for row in recent[-2:]])
        reader=reader_response.read(value.get("reader_response"),target,spans)
    if same_text and previous.get("passed") and prior_reader:
        if recheck or not quality or not reader or reader.get("grade")=="unverified":
            reader = dict(prior_reader)
        elif not reader.get("retention") and prior_reader.get("retention"):
            reader["retention"] = prior_reader["retention"]
    if reader.get("grade") in {"weak","missing"} and reader.get("reason"):
        issues.append({"severity":"warning","category":"payoff","quote":reader.get("action",""),"source_ids":[],
                       "reason":reader["reason"]+(" 建议："+reader["fix"] if reader.get("fix") else "")})
    pair={}
    prior_pair=previous.get("pair_pacing") or {}
    if same_text and prior_pair.get("previous_quote") and number>1 and (
            prior_pair["previous_quote"] in p["chapters"][number-2]["body"]):
        pair=dict(prior_pair)
    if serial_pair and (pair_source:=reader_response.pair_source(p,number)):
        pair=reader_response.read_pair(value.get("pair_pacing"),pair_source,spans)
        if pair["grade"]=="stalled":
            issues.append({"severity":"warning","category":"progression","source_ids":[],
                           "quote":pair["candidate_quote"],"reason":pair["reason"],
                           "related":[{"chapter":number-1,"quote":pair["previous_quote"]}]})
    functions=value.get("plot_functions",[])
    if not isinstance(functions,list) or len(functions)>4 or any(not isinstance(t,str) or not 1<=len(t)<=30 for t in functions):
        raise AuditError("剧情功能标签格式无效")
    import chapter_titles
    title_advice = chapter_titles.advice(p, p["chapters"][number - 1], value, spans)
    raw_sug_title = value.get("suggested_title")
    suggested_title = ""
    if isinstance(raw_sug_title, str) and raw_sug_title.strip():
        import editorial_profiles as profiles
        cleaned_t = profiles.clean_fanqie_title(raw_sug_title)
        cleaned_t = re.sub(r"[·・]\s*(?:变局|余波|破局|收网|续锋|起势|初锋|开局|暗涌)\s*$", "", cleaned_t).strip()
        if 4 <= len(cleaned_t) <= 16 and not profiles.title_issues(cleaned_t):
            suggested_title = cleaned_t
    pacing = {}
    if quality and isinstance(value.get("pacing"), dict) and (candidate := pacing_candidate(p, number, body)):
        from serial_stage_review import validate_pacing
        try:
            validate_pacing(candidate, number, value["pacing"])
            pacing["pacing_candidate"] = {k:value["pacing"].get(k) for k in ("pacing_decision","quote","reason")}
        except ValueError:
            pass  # A saved eligible chapter can still take the original focused review.
    return review_basis(p,number,body) | pacing | {"passed": not any(i["severity"] == "blocking" for i in issues),
            "checks": checks,
            "summary": value["summary"].strip(), "progress": value["progress"].strip(),
            "plot_functions":list(dict.fromkeys(functions)),
            "facts": list(cleaned.values()), "preconditions":dependencies, "threads": threads, "issues": issues, "quality": quality_results,
            "events":events,"unproven_extractions":omissions,"suggestions":suggestions,
            "pending_evidence":evidence.pending_evidence(spans,cleaned.values()),
            "revision_lessons":review_lesson_categories(issues, body),
            "scope": "chapter", "limits": "语义项为模型判断；未检出的矛盾不代表不存在"} | (
                {"reader_response":reader} if reader else {}) | (
                {"reader_response_stale":True} if prior_reader and not same_text and
                    (not reader or reader.get("grade")=="unverified") else {}) | (
                {"pair_pacing":pair} if pair else {}) | (
                {"texture_flags":texture_flags} if texture_flags else {}) | (
                {"title_advice":title_advice} if title_advice else {}) | (
                {"suggested_title":suggested_title} if suggested_title else {}) | (
                {"unchanged_witnesses":unchanged} if unchanged else {})


def review_lesson_categories(issues, body):
    guidance = {"pacing": "progression"}
    warnings = {guidance.get(row["category"], row["category"]) for row in issues
                if row["severity"] == "warning" and row["category"] in EDITORIAL_WARNINGS | {"continuity", "beats", "payoff"}}
    return sorted(lessons.categories(issues, body) | warnings)


def track_reader_hooks(p, number, body, value, quality, old_threads, threads, issues):
    import serial_pacing

    total = serial_pacing.story_total(p, narrative.total(p))
    targets = hook_targets(p, number, total, old_threads, editorial=True)
    changes = {r["id"]:r for r in threads if r.get("tier")}
    active = {r["id"]:r for r in targets["可沿用"] + targets["逾期追讨"]}
    hook = quality["hook"]

    def advise(reason, quote="", **evidence):
        issues.append({"severity":"warning","category":"hook","reason":reason,"quote":quote,"source_ids":[]} | evidence)

    def verify_deadlines():
        settled = settle_thread_lifecycle(p, number, total, [row for row in old_threads if row["id"] not in changes], body=body)
        for row in settled:
            threads.append(row)
            changes[row["id"]] = row
            advise(f"章尾追问「{row['desc']}」已收敛。")
        required = targets["到期"] + targets["逾期追讨"] + targets["卷末推进"]
        for row in {r["id"]: r for r in required}.values():
            change = changes.get(row["id"], {})
            state = change.get("status")
            can_advance = number<total and (row["tier"]=="chapter" or (row in targets["卷末推进"] and row not in targets["逾期追讨"]))
            # A claimed payoff citing only the original question needs fresh evidence.
            if (state in ("resolved", "advanced") and row.get("quote")
                    and normalized(change["quote"]) == normalized(row["quote"])
                    and 1 <= row.get("chapter", 0) < number):
                before = witness_contexts(p["chapters"][row["chapter"]-1]["body"], row["quote"])
                if before and witness_contexts(body, change["quote"]) == before:
                    threads[:] = [item for item in threads if item["id"] != row["id"]]
                    advise(f"「{row['desc']}」只引用了旧提问，需要核对本章可见的回报。",
                          due_hook=row, can_advance=can_advance, needs_hook_review=True)
                    continue
            if state not in ("resolved", "dropped") and not (can_advance and state=="advanced"):
                advise(f"建议用一个事件回应第{row['planted']}章的读者期待「{row['desc']}」。",
                      due_hook=row, can_advance=can_advance)
    if number == total:
        verify_deadlines()
        if hook["grade"] != "closure":
            advise("终章宜写出已发生的结果和主角去向。", hook["quote"])
        return
    details = value.get("reader_hooks")
    if not isinstance(details,dict):
        details = {}

    def capture(data, tier, quote, suffix):
        question = data.get("question")
        if not isinstance(question,str) or not 4<=len(question.strip()):
            return False
        question=question.strip()[:200]
        linked=data.get("continues")
        if isinstance(linked,str) and linked.strip().casefold() in {"none","null","无","无续接","新建"}:
            linked=""
        prior = active.get(linked) if isinstance(linked,str) else None
        if prior and prior["tier"] == tier:
            row = changes.get(linked)
            if not row:
                row=prior | {"chapter":number,"status":"advanced","quote":quote}
                if tier=="chapter":
                    row["due"]=min(total,number+5)
                row=evidence.thread_update(prior,row)
                if not row:
                    return False
                threads.append(row)
                changes[linked]=row
            if row["status"]=="advanced":
                return True
            if normalized(question)!=normalized(prior["desc"]):
                linked=""
        if linked:
            return False
        due = {"chapter":min(total, number+5),"volume":targets["卷末章"],"book":total}[tier]
        if due<=number:
            return False
        threads.append({"id":f"reader-{number}-{suffix}","desc":question,"status":"open",
                        "quote":quote,"tier":tier,"due":due,"planted":number,"chapter":number})
        return True

    if hook["grade"] == "strong":
        if not isinstance(details.get("question"),str) or len(details["question"].strip())<4:
            details=details | {"question":hook["reason"][:200]}
        if not capture(details,"chapter",hook["quote"],"end"):
            advise("章尾缺少可登记的具体读者期待。", hook["quote"])
        else:
            hook["question"]=details["question"].strip()[:200]
    secondary = details.get("secondary")
    if isinstance(secondary,dict):
        secondary = resolve_quote(secondary,evidence_spans(body))
        quote = secondary.get("quote","")
        tier = secondary.get("tier")
        if (tier in ("volume","book") and has_quote(body,quote)
                and normalized(quote) not in normalized(hook["quote"])
                and normalized(hook["quote"]) not in normalized(quote)
                and secondary.get("question") != details.get("question")):
            capture(secondary,tier,quote,"seed")
    verify_deadlines()


def _hook_review_findings(receipt):
    blockers=[issue for issue in receipt["issues"] if issue["severity"]=="blocking"]
    if any("due_hook" not in issue and not issue.get("needs_second_hook") for issue in blockers):
        return []
    return [row for row in receipt["issues"] if row in blockers or row.get("needs_hook_review")]


def focused_hook_review(p, number, total, body, receipt, *, cases=()):
    blockers=_hook_review_findings(receipt)
    if not blockers:
        return ""
    material={"待核对": [{"id":issue["due_hook"]["id"],"问题":issue["due_hook"]["desc"],
                           "允许只推进":issue["can_advance"]} for issue in blockers if "due_hook" in issue],
              "正文原文编号":evidence_spans(body)}
    second=any(issue.get("needs_second_hook") for issue in blockers)
    if second:
        targets=hook_targets(p,number,total,ledger(p,number-1)[2])
        material["另核对场景中的中长悬念"]={"章尾已经提出的问题":receipt["quality"]["hook"],
                                           "已有中长悬念":[r for r in targets["可沿用"] if r["tier"]!="chapter"]}
    joint = ""
    if cases:
        material["连续性线索"] = continuity_material(cases)
        material["候选正文"] = body
        joint = "\n" + _continuity_instruction(material["连续性线索"]) + " 同一 JSON 对象同时填写 results、hooks 和 secondary。"
    return (HOOK_REVIEW_MARKER+"按资料逐个检查列出的旧钩子。对照这个问题和本章实际发生的事，逐个判定。"
            "明确答出旧问题填resolved。若允许只推进，并且出现了实质新线索、选择或可见结果，填advanced。"
            "人物只提了一遍旧问题、换成别的悬念或承诺以后行动，填missing。不要借用别的线索，不准补写正文。"
            "每个ID判一次，有成果须引用最直接的B编号，missing的quote留空。"
            "若资料要求另查中长悬念，找一处正文中真实存在、与章尾提问不同的具体追问。"
            "追问可来自新的行动、人物选择或冲突。续接已有悬念时必须有新的进展；没有就填null。只返回JSON。"
            '\n{"hooks":[{"id":"原ID","status":"resolved / advanced / missing","quote":"B编号"}],'
            '"secondary":{"question":"不同的具体追问","tier":"volume / book","quote":"B编号","continues":"续接ID或空"}}'
            + joint + "\n作品资料：\n"+packed(material))


def reconcile_due_hooks(body, number, total, receipt, value, *, project=None):
    blockers={i["due_hook"]["id"]:i for i in _hook_review_findings(receipt) if "due_hook" in i}
    rows=_rows(value,"hooks",len(blockers)) if isinstance(value,dict) else []
    if ({r.get("id") for r in rows if isinstance(r.get("id"),str)}!=set(blockers)
            or len(rows)!=len(blockers)):
        raise AuditError("专项复核必须逐个核对指定的到期钩子ID")
    spans=evidence_spans(body)
    accepted={}
    for r in rows:
        issue=blockers[r["id"]]
        status=r.get("status")
        quote=resolve_quote(r,spans).get("quote","")
        if status=="missing" or status=="advanced" and not issue["can_advance"]:
            continue
        if status not in {"resolved","advanced"} or not has_quote(body,quote):
            raise AuditError("到期钩子缺少可核实的本章原文")
        row=issue["due_hook"]
        if issue.get("needs_hook_review") and normalized(quote)==normalized(row["quote"]):
            continue
        due=min(total,number+3) if row["tier"]=="chapter" and status=="advanced" else row["due"]
        change=evidence.thread_update(row,row | {"status":status,"quote":quote,"due":due,"chapter":number})
        if change:
            if status=="resolved":
                change.update(resolution="payoff",settled_chapter=number)
            accepted[row["id"]]=change
    issues=[i for i in receipt["issues"] if i.get("due_hook",{}).get("id") not in accepted]
    threads=[r for r in receipt["threads"] if r["id"] not in accepted]+list(accepted.values())
    secondary=value.get("secondary")
    second=any(i.get("needs_second_hook") for i in issues)
    if project is not None and second and isinstance(secondary,dict):
        hook=receipt["quality"]["hook"]
        question=secondary.get("question")
        quote=resolve_quote(secondary,spans).get("quote","")
        tier=secondary.get("tier")
        if (isinstance(question,str) and 4<=len(question.strip())<=200 and tier in ("volume","book")
                and has_quote(body,quote) and normalized(question)!=normalized(hook.get("question",""))
                and normalized(quote) not in normalized(hook["quote"])
                and normalized(hook["quote"]) not in normalized(quote)):
            targets=hook_targets(project,number,total,ledger(project,number-1)[2])
            linked=secondary.get("continues")
            prior=next((r for r in targets["可沿用"] if r["id"]==linked and r["tier"]==tier),None)
            due=total if tier=="book" else targets["卷末章"]
            if prior:
                if not any(r["id"]==prior["id"] for r in threads):
                    change=evidence.thread_update(prior,prior | {"status":"advanced","quote":quote,"chapter":number})
                    if change:
                        threads.append(change)
            elif due>number and not linked:
                threads.append({"id":f"reader-{number}-seed","desc":question.strip(),"status":"open",
                                "quote":quote,"tier":tier,"due":due,"planted":number,"chapter":number})
            if prior or due>number and not linked:
                issues=[i for i in issues if not i.get("needs_second_hook")]
    return receipt | {"issues":issues,"threads":threads,
                      "passed":not any(i["severity"]=="blocking" for i in issues)}


def check_quality(value, body, finale, *, rule_only=False):
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) != ({"rules"} if rule_only else set(QUALITY_LABELS)):
        raise AuditError("质量审核需要分别返回本章兑现、章尾钩子和正文限制。")
    grades = {"payoff": {"strong", "weak", "missing"}, "hook": {"strong", "weak", "missing"},
              "rules": {"compliant", "violation"}}
    if finale:
        grades["hook"].add("closure")
    result = {}
    for key, row in value.items():
        label = QUALITY_LABELS[key]
        if not isinstance(row, dict) or not isinstance(row.get("grade"), str) or row["grade"] not in grades[key]:
            raise AuditError(f"{label}判断无效。")
        grade, quote, reason = row["grade"], row.get("quote", ""), row.get("reason")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 800:
            raise AuditError(f"{label}缺少具体依据。")
        if quote and isinstance(quote,str):
            verified, missing = verify_review_issues([{"chapter":1,"quote":quote}],{1:body})
            if missing:
                result[key]={"grade":"unverified","quote":"","reason":reason.strip()}
                continue
            quote=verified[0]["quote"]
        if not isinstance(quote, str) or (quote or grade not in {"compliant","missing"}) and not has_quote(
                body[-700:] if key == "hook" else body, quote):
            raise AuditError(f"{label}审核引用不在{('章末' if key == 'hook' else '本章')}原文。")
        result[key] = {"grade": grade, "quote": quote, "reason": reason.strip()}
    return result


def _rows(value, key, maximum):
    rows = value.get(key)
    if not isinstance(rows, list) or len(rows) > maximum or any(not isinstance(r, dict) for r in rows):
        raise AuditError("剧情验收数组无效：" + key)
    return rows


def continuity_cases(project, number, body, receipt, previous=()):
    """Ground continuity warnings and preserve earlier blockers through a rewrite."""
    issues = receipt["issues"]
    candidates = [(i, row) for i, row in enumerate(issues) if (row["severity"] == "warning" or row.get("irreversible"))
                  and row["category"] in {"continuity", "knowledge", "causality"}
                  and row.get("source_ids") and has_quote(body, row.get("quote"))]
    if all((receipt.get("checks") or {}).get(key) is True for key in ("continuity","knowledge","causality")):
        same = {(row["id"], normalized(row["quote"])) for row in receipt.get("unchanged_witnesses", [])}
        candidates = [(i,row) for i,row in candidates if not (
            row["category"]=="continuity" and row.get("same_state_only") is True and len(row["source_ids"])==1
            and (row["source_ids"][0],normalized(row["quote"])) in same)]
    if not candidates and not previous:
        return []
    current, history, _, _ = ledger(project, number - 1)
    facts = {row["id"]: row for row in history}
    slots = {(row["kind"], row["holder"], row["subject"], row["field"]): row["id"] for row in current}
    cases = []
    for index, row in [*enumerate(previous, -len(previous)), *candidates]:
        prior = []
        keys = list(dict.fromkeys(row.get("source_ids", [])))
        for key in keys.copy():
            if fact := facts.get(key):
                latest = slots[(fact["kind"], fact["holder"], fact["subject"], fact["field"])]
                if latest not in keys:
                    keys.append(latest)
        for key in keys:
            fact = facts.get(key)
            if not fact or not has_quote(project["chapters"][fact["chapter"]-1]["body"], fact["quote"]):
                continue
            old_body = normalized(project["chapters"][fact["chapter"]-1]["body"])
            anchor = normalized(fact["quote"])
            at = old_body.find(anchor)
            if at < 0:
                continue  # A focused decision needs a continuous source passage.
            prior.append({k: fact[k] for k in ("id", "chapter", "quote", "subject", "field", "value")} | {
                "context": old_body[max(0,at-180):at+len(anchor)+180]})
        if prior:
            cases.append({"index": index, "issue": row, "history": prior})
    return cases


CONTINUITY_INSTRUCTION = (
    "逐项用前章原文与完整候选章核实同一人物、同一事件和同一时点。"
    "区分死者旧部、回忆与本人当前行动；融合或销毁后的实体再现必须引用恢复依据。"
    "前章事实描述只帮助定位，以引文为准。合理的状态变化、倒叙、误解或同义表达应判 cleared。"
    "分清起点与到达地点、器物与修为、实物与知识、称谓与实名、分身与本人、载体与融入物、要约与实际交付。"
    "检查候选全章中跨句跨段发生的转场和晋阶，不能只凭邻近一句判冲突。"
    "两侧原文直接冲突才判 conflict；上下文不足时填 uncertain。"
    "已修稿要在当前正文里找证据核对原矛盾有没有真正消除，不能只看旧句是否被删。"
    "权限核对被授权对象、获权人、级别；持有核对同一物品和交接方向。只看到名称或初始化不是授权或交接。"
    "每条线索按给定整数id原样返回一次，不能改号、合并、漏项。source_id必须取自该项前章证据的id。"
    "conflict 和 cleared 均引用有实质依据的本章逐字原句（4 至 240 字，无省略号）及一条对应前章事实 ID。"
    "即使证据不足也须在 results 返回该项，判 uncertain 时说明原因，quote 和 source_id 可留空。")


def _continuity_instruction(material):
    shape={"results":[{"id":row["id"],"status":"conflict / cleared / uncertain","reason":"核对原文的依据",
                       "quote":"本章原文","source_id":"对应的前章事实ID"} for row in material]}
    return CONTINUITY_INSTRUCTION + "仅核对下列线索，保持给定 id，逐项填入判定：" + packed(shape)


def continuity_material(cases):
    return [{"id":case.get("request_id",i), "已修稿复核":case["index"] < 0,
             "问题":case["issue"].get("continuity_claim") or case["issue"]["reason"],
             "原待核对句":case["issue"]["quote"] or case["issue"].get("previous_quote", ""),
             "前章证据":case["history"]} for i,case in enumerate(cases,1)]


def continuity_prompt(number, body, cases):
    material = continuity_material(cases)
    return (CONTINUITY_REVIEW_MARKER + "\n" + _continuity_instruction(material)
            + "\n作品资料：\n" + packed({"章号":number,"候选正文":body,"线索":material}))


def collect_continuity(body, pending, value, *, project=None):
    """Keep verified rows within one request chain. Duplicate ids cannot clear a case."""
    rows = value.get("results") if isinstance(value,dict) else None
    grouped = {}
    if isinstance(rows,list):
        for row in rows:
            key = row.get("id") if isinstance(row,dict) else None
            if isinstance(key,str) and re.fullmatch(r"[1-9][0-9]?",key):
                key = int(key)
            if type(key) is int and key in pending:
                grouped.setdefault(key,[]).append(row)
    updates = []
    errors = []
    for key, entries in grouped.items():
        if len(entries) != 1:
            errors.append(f"id={key} 重复")
            continue
        try:
            result = reconcile_continuity(body,[pending[key]],{"results":[entries[0] | {"id":1}]},project=project)
        except AuditError as exc:
            errors.append(f"id={key} {exc}")
            continue
        updates.extend(result)
        del pending[key]
    return updates, errors


def reconcile_continuity(body, cases, value, *, project=None):
    rows = value.get("results") if isinstance(value, dict) else None
    if (not isinstance(rows, list) or len(rows) != len(cases)
            or any(not isinstance(row, dict) or type(row.get("id")) is not int for row in rows)
            or {row["id"] for row in rows} != set(range(1, len(cases)+1))):
        raise AuditError("跨章原文复核缺少逐项结果")
    decisions = []
    current_text = normalized(body)
    for row in rows:
        case = cases[row["id"]-1]
        status, reason = row.get("status"), row.get("reason")
        if status not in ("conflict", "cleared", "uncertain") or not isinstance(reason, str) or not reason.strip():
            raise AuditError("跨章原文复核缺少判定或理由")
        quote = row.get("quote")
        prior = next((fact for fact in case["history"] if fact["id"] == row.get("source_id")), None)
        quote = normalized(quote) if isinstance(quote, str) else ""
        anchored = prior and 4 <= len(quote) <= 240 and quote in current_text
        if status != "uncertain" and not anchored:
            raise AuditError("跨章原文复核结论缺少可追溯的双方原文")
        if anchored and status != "uncertain":
            field=prior.get("field","")
            if _RIGHTS.search(field) or field in {"持有人","owner"}:
                entities=narrative.contract(project).get("entities",[]) if project and "chapters" in project else []
                relevant=[part for part in re.split(r"[，,。；;！？\n]",quote)
                          if mentioned(project,prior.get("subject",""),part,entities=entities)]
                if _RIGHTS.search(field):
                    if not any(_RIGHTS.search(part) and re.search(
                            r"获得|取得|授权|掌握|拥有|归|授予|获授|撤销|转移|收回|取消|失去|掌管|移交|赋予|享有|无权|拒绝|未获",part)
                               for part in relevant):
                        raise AuditError("权限判定须引用该对象的授权或权限原句，证据不足请填 uncertain")
                elif not any(_POSSESSION.search(part) or re.search(r"丢失|遗失|不见|失窃|销毁|不翼而飞|找不到",part)
                             for part in relevant):
                    raise AuditError("持有人判定须引用该物品的持有、交接或遗失原句，证据不足请填 uncertain")
        if status == "cleared" and case["issue"].get("irreversible") and case["index"] >= 0:
            # A generic model clearance cannot waive a missing restoration.
            decisions.append((case["index"], case["issue"] | {"continuity_review":"needs_evidence"}))
            continue
        if status == "cleared":
            if case["index"] >= 0:
                decisions.append((case["index"], None))
            continue
        original=case["issue"]
        issue = original | {"reason": reason.strip()[:800], "continuity_review": status,
            "continuity_claim": original.get("continuity_claim") or original["reason"],
            "quote": row["quote"].strip() if anchored else original["quote"] if case["index"]>=0 else "",
            "related": [{"chapter": fact["chapter"], "quote": fact["quote"]}
                        for fact in ([prior] if anchored else case["history"][:3])]}
        if anchored:
            issue["source_ids"]=[prior["id"]]
            issue.pop("previous_quote",None)
        elif case["index"]<0:
            issue["previous_quote"]=original["quote"] or original.get("previous_quote", "")
        if status == "conflict" or case["index"] < 0:
            issue.update(severity="blocking", origin="continuity_review")
        decisions.append((case["index"], issue))
    return decisions


def repair_findings(project, number, body, receipt):
    blockers=[dict(issue) for issue in receipt.get("issues",[]) if issue["severity"]=="blocking"]
    if any(row.get("source_ids") for row in blockers):
        for case in continuity_cases(project, number, body, {"issues":[]}, blockers):
            blockers[case["index"]]["前文原句"]=[{key: fact[key] for key in ("id","chapter","quote")}
                                                for fact in case["history"][:6]]
    # One POV diagnostic can represent many unquoted lines. Give the patcher
    # all original paragraph anchors in one pass instead of one per paid round.
    expanded=[]
    for issue in blockers:
        if issue.get("origin")=="code" and issue.get("reason","").startswith("第三人称叙述层混入"):
            rows = [raw[:220] for raw,line in _clean_narration_lines(body)
                    if FIRST_PERSON_PRONOUN.search(line)]
            if rows:
                expanded.extend(issue | {"quote":quote} for quote in dict.fromkeys(rows))
                continue
        expanded.append(issue)
    return expanded


def repair_notes(receipt, *, findings=None):
    from book_editor import writing_findings
    blockers=findings if findings is not None else [issue for issue in receipt.get("issues",[]) if issue["severity"]=="blocking"]
    hooks=[issue for issue in blockers if "due_hook" in issue]
    hook_instruction=("优先补齐标有due_hook的每一个旧问题。直接写进本章的一个新行动或可见结果，并给出实际答案或"
                      "一条能排除旧猜测的新证据。把旧问题和新证据在同场戏里明确连接。只提旧问题、另开悬念或者留到下章都不通过。\n"
                      if hooks else "")
    return (REPAIR_MARKER + "\n只修复有证据的问题，保留已成立的冲突、人物选择和本章路标。"
            "不得倒改旧章或世界规则来让错误成立；不凭空补新能力。修改须自然融入场景，"
            "不要写解释性补丁或修订说明。保持原有节奏，不留空行，必须输出完整的修订正文。\n"
            + hook_instruction + packed(writing_findings(blockers)))


def memory_text(receipt):
    # Construct the ledger from validated evidence, not the writer's guesses.
    return "\n".join(f"{r['kind']} {r['holder']} {r['subject']}／{r['field']}：{r['value']}"
                     for r in receipt["facts"])[:4500] or "本章没有提取到有原句支持的新状态；请沿用前文已验收记录。"


def report(p):
    from workbench import count

    stale = set(stale_chapters(p))
    written = [c for c in p["chapters"] if c["body"].strip()]
    rows = [f"正文 {len(written)} 章；章均目标 {p['chapter_size']:,} 字；"
            f"当前有效验收 {len(written)-len(stale)} 章；待复核 {len(stale)} 章。",
            "语义检查由模型判断，不能保证任意30万字作品零矛盾。旧正文修改后，依赖它的后文会重新核对。"]
    for c in written:
        a = c.get("plot_audit") or {}
        label = "待复核" if c["number"] in stale else "已验收"
        rows.append(f"\n第{c['number']}章 {c.get('title','')} · {count(c['body']):,} 字 · {label}")
        if a:
            rows.append("剧情推进：" + a.get("progress", ""))
            rows.append(f"核对范围：{a.get('scope','chapter')}；自动修订：{a.get('repair_rounds',0)}轮。")
            for key, row in a.get("quality", {}).items():
                rows.append(f"{QUALITY_LABELS[key]} · {QUALITY_GRADES[row['grade']]}：{row['reason']}")
                if row["quote"]:
                    rows.append("    依据：" + row["quote"])
            for f in a.get("facts", []):
                rows.append(f"{f['kind']} {f['holder']} {f['subject']}／{f['field']}：{f['value']}"
                            f"\n    依据：{f['quote']}")
            for i in a.get("issues", []):
                rows.append(f"{i['severity']}：{i['reason']}")
        rejected = c.get("plot_rejected")
        if rejected:
            rows.append("保留了一份未通过的候选稿，未写入正式正文和记忆。")
            rows.append(rejected.get("reason", ""))
            rows.extend(i["reason"] for i in rejected.get("receipt", {}).get("issues", []))
    return "\n".join(rows)

def deterministic_chapter_digest(chapter):
    return _digest_body((chapter.get("body") or "").strip())


@lru_cache(maxsize=512)
def _digest_body(body):
    sentences = [s.strip() for s in re.findall(r"[^。！？\n]+[。！？]?", body) if s.strip()]
    if not sentences:
        return body[:180]
    peak = max(sentences[1:-1] or sentences, key=lambda s: (len(re.findall(r"夺|揭|拒|赢|败|杀|救|[0-9]|[“”]",s)), len(s)))
    return "…".join(dict.fromkeys((sentences[0][:50], peak[:70], sentences[-1][-55:])))


def effective_chapter_summary(chapter):
    audit = body_receipt(chapter)
    if audit.get("summary"):
        return audit["summary"]
    return deterministic_chapter_digest(chapter)
