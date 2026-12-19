"""Submission readiness sampling with verifiable chapter evidence."""
from collections import Counter, OrderedDict
import review_evidence as evidence_ids
import hashlib
import math
import re
import threading
from editor_tools import chapter_title_key, duplicate_findings
import assessment_scores as scoring
import retention
import editorial_profiles as profiles
import plot_integrity as plot
from review_evidence import sampled_chapter_numbers
from serial_guards import META_LABELS, SYSTEM_MARKERS, extra_prose_signals, health_signal_quotes, serial_repetition_flags
import prose_evidence
from review_scope import editorial_scope, is_complete, material_disclosure, written_prefix_chapters, optional_tail_issue, TAIL_SUGGESTION


PREFLIGHT_VERSION = 10
SAMPLE_SIZE = 1600
SAMPLE_BREAK = re.compile(r"[。！？；!?][”」』）\"']*|\r?\n+")
SAMPLE_BOUNDARY_CLAIM = re.compile(
    r"(?:章首|章末|章尾|(?:章(?:节)?|正文|文本|稿件|片段)的?(?:首尾|开头|末尾|末句|结尾))"
    r"[^。！？\n]{0,50}(?:截断|残句|断在|没写完)"
)
SAMPLE_BOUNDARY_ASIDE = re.compile(
    r"[，,](?:以及|另有|还有)(?:第)?(?P<chapters>\d+(?:[、，,](?:第)?\d+)*)章"
    r"(?P<claim>[^，,。！？\n]{1,70})"
)
READER_SIGNALS = frozenset({"opening_dialogue", "consec_low_dialogue", "tech_manual_bloat", "genre_jargon",
                            "style_drift", "scene_mix_imbalance", "cp_intimacy_gap", "cp_emotion_sparse",
                            "static_meeting_flow", "flat_chapter_tail", "short_lead", "split_titles"})


SPLIT_TITLE_RE = re.compile(
    r"(?:[（(]\s*[上中下]\d*\s*[）)]|[·・]\s*(?:变局|余波|破局|收网|续锋|起势|初锋|开局|暗涌|新章\d*))\s*$"
)
CP_INTIMACY_SIGNALS_RE = re.compile(
    r"心动|脸红|耳根(?:发红|通红|微热)|心跳如擂|吃醋|醋意|失态|拥入怀|揽入怀|吻|唇瓣|指尖相触|掌心滚烫|破例|舍不得|护短|心疼"
)
TITLE_NO_ROMANCE_RE = re.compile(r"不谈情(?!怀)|无\s*cp(?![A-Za-z])|独美|不谈恋爱", re.I)
ROMANCE_DRIFT_RE = re.compile(r"贴唇|讨吻|缠绵|(?<![口语])吻(?!合)")
TITLE_TWO_PART_RE = re.compile(r"[^,，\s][^,，]*[,，][^,，]*[^,，\s]")
TITLE_PREFIX_RE = re.compile(r"^第\s*[0-9零一二三四五六七八九十百千万两]+\s*章\s*")
TITLE_BIGRAM_RE = re.compile(r"(?=([\u4e00-\u9fff]{2}))")
TITLE_STOP_WORDS = frozenset(
    "一个 这个 那个 一次 这次 那次 一天 今天 明天 昨天 这里 那里 他们 我们 你们 自己 怎么 什么 但是 已经 还是 "
    "原来 终于 竟然 突然 又是 这就 再也 不再 不能 不许 不要 不是 没有 时候 第章 上篇 下篇".split()
)
TITLE_FUNCTION_CHARS = frozenset("的了着地得么吗呢啊吧和与及却而")
ENDING_EXCLAMATION_RE = re.compile(r"""[！!][”」』"’']*\Z""")


def word_floor(project):
    """Return hard total-word threshold honoring channel commercial floor (男频>=30W / 女频>=15W)."""
    import serial_pacing

    if serial_pacing.enabled(project):
        return serial_pacing.word_floor(project)
    goal = int(project.get("goal") or 0)
    if goal >= 100000:
        ch = profiles.infer_channel(project)
        ch_floor = profiles.CHANNEL_PROFILES.get(ch, {}).get("min_goal", 150000)
        return max(goal, ch_floor)
    if goal >= 10000:
        return int(goal * 0.95)
    return 0


def _excerpt(prose):
    start = max(0, (len(prose)-SAMPLE_SIZE)//2)
    end = min(len(prose), start+SAMPLE_SIZE)
    if end < len(prose):
        boundaries = [m.end() for m in SAMPLE_BREAK.finditer(prose, start, end)]
        if len(boundaries) >= 2 and boundaries[-1]-boundaries[0] >= SAMPLE_SIZE//2:
            start, end = boundaries[0], boundaries[-1]
    return prose[start:end]


def prompt(project):
    from workbench import count, master_outline
    chapters=written_prefix_chapters(project)
    total=len(chapters)
    # Read the opening and tail in full and sample four evenly spaced middle chapters.
    mid_start, mid_end = 11, max(11, total - 3)
    if mid_end > mid_start:
        mid_picks = [mid_start + (mid_end - mid_start) * i // 5 for i in (1, 2, 3, 4)]
    else:
        mid_picks = []
    chosen=sampled_chapter_numbers(total, head=10, tail=3, middle=mid_picks)
    samples={}
    excerpts={}
    for n in chosen:
        c=chapters[n-1]
        prose = c["body"]
        excerpt = prose if n <= 10 or n >= total-2 else _excerpt(prose)
        excerpts[n] = excerpt
        samples[n] = plot.evidence_spans(excerpt)
    checks={"opening":"题材承诺与开篇读者期待",
            "story":"阶段进展、重复等待与下一章吸引力",
            "ending":"核心期待的结局兑现与余味",
            "safety":"抽检可见的安全及原创风险",
            "rules":"作者明确约定与赛道适用性"}
    if not is_complete(project):
        checks.pop("ending")
    actual_words=sum(count(c["body"]) for c in chapters)
    goal=int(project.get("goal") or 0)
    health = manuscript_health(project)
    chapter_metrics=[prose_texture_metrics(c.get("body") or "") for c in chapters if (c.get("body") or "").strip()]
    avg_cv=(round(sum(m["sentence_cv"] for m in chapter_metrics if m["sentence_count"]>=2)
                  /max(1,sum(m["sentence_count"]>=2 for m in chapter_metrics)),3) if chapter_metrics else 0.0)
    avg_dialogue=(round(sum(m["dialogue_ratio"] for m in chapter_metrics)/len(chapter_metrics),3)
                  if chapter_metrics else 0.0)
    total_connectives=sum(m["essay_connectives"] for m in chapter_metrics)
    profile=profiles.review_context(project)
    material={"评估维度":checks,"评分量表":scoring.material("submission", profile),
              "读者留存视角要求":retention.request_material("本次目录抽检的实际正文"),
              "书名":project["title"],"题材":project.get("genre",""),"读者定位":profile,
              "专项核验":profiles.review_matrix(project),
              "本地核验线索":{"红灯":health["red_flags"][:6],"黄灯":health["yellow_flags"][:6],
                         "统计":health["stats"],"用法":"先回看抽检原文；比例和关键词只供定位，不能证明阅读体验或要求改稿。"},
              "目标总字数":project["goal"],"本地实测正文总字数":actual_words,
              "字数达成比":round(actual_words/goal,4) if goal>0 else 1.0,
              "全书文风统计学体检":{"章节数":len(chapter_metrics),"平均句长变异系数":avg_cv,
                               "平均对白占比":avg_dialogue,"解释型连接词总次数":total_connectives},
              "作者全书正文限制":project.get("prose_rules") or {}}
    scope=editorial_scope(project)
    material["核验范围"]={key:scope[key] for key in ("position_basis","promise_basis","ending_basis")}
    if scope["blurb"]:
        material["简介"]=scope["blurb"]
    outline=master_outline(project)
    if scope["has_outline"]:
        promises={key:outline[key][:800] for key in ("throughline","threads")
                  if isinstance(outline[key],str) and outline[key].strip()}
        volumes=[{key:str(row.get(key) or "")[:200] for key in ("arc","outcome")}
                 for row in (outline["volumes"] or []) if isinstance(row,dict) and (row.get("arc") or row.get("outcome"))]
        if volumes:
            promises["volumes"]=volumes[:24]
        if promises:
            material["总纲中可对照的承诺"]=promises
    if scope["complete"] and (ending:=str(outline["ending"] or "").strip()):
        material["原定结局"]=ending[:1600]
    material["简介钩子"]=profiles.blurb_hook(project)
    material["全书目录与各章字数"]=[[c["number"],c["title"],count(c["body"])] for c in chapters]
    material["抽检边界规则"] = ("章中摘录不提供真实章首或章尾，忽略抽样切点，不据此判定正文缺失。"
                                "整章的文本首尾缺失用 chapter_boundary 并引用真正的首尾。")
    material["抽检实际正文"]=[{"章":n,"原文编号":samples[n],"正文":excerpts[n],
                          "正文范围":"整章" if excerpts[n] == chapters[n-1]["body"] else "仅章中摘录，前后仍有正文",
                          "作者本章正文限制":chapters[n-1].get("prose_rules") or {}} for n in chosen]
    return (
        "【番茄投稿前正文抽检】按读者定位和作者明确约定阅读所给章节。说明第一屏让我关心什么、"
        "中段哪处有了新进展或让我跳读，抽到的末段兑现了什么、我还在等什么。"
        "从所引场景说明带来情绪、关系、成长、认知、生活质感或解谜进展的具体动作和结果。"
        "静态对话、不同视角、平静章尾都可以有效；先辨认它给读者的新内容。材料未附简介或总纲时免扣正文分；"
        "稿件标为未完结时只看当前阶段。目录不能证明未抽到的情节，统计不能单独证明读者流失。"
        "只提示所见安全或原创风险，不凭同类题材指控抄袭，不预测签约概率。"
        "每项check填简短判断和修改方向。最多八条问题，逐条给章号、B编号、读者影响和在此处可做的一项修改。"
        "有原文证实的严重问题才标blocking，其他用warning。"
        +profiles.FANQIE_REJECTION_REVIEW+profiles.FANQIE_SERIAL_REVIEW+TAIL_SUGGESTION+scoring.PROMPT+retention.TASK,
        material,{"report":"投稿前结论和优先修什么","checks":checks,
                  "issues":[{"category":" / ".join(evidence_ids.CATEGORIES),"chapter":1,"quote_ref":"B1","severity":"warning","kind":"story / safety / originality / chapter_boundary / missing_ending_beat",
                             "reason":"引文体现的具体问题","reader_effect":"它为什么影响这个位置的阅读",
                             "fix":"在这段移动、替换或删减什么，保留什么"}],"ratings":[scoring.SHAPE],"retention":retention.SHAPE},
        5600)


AI_ESSAY_CONNECTIVES = re.compile(
    r"这意味着|换句话说|换言之|事实上|显而易见|毫无疑问|不可否认|"
    r"值得注意的是|更重要的是|说到底|归根结底|某种程度上|仿佛在诉说|不是[^，。！？\n]{1,18}而是"
)
STATIC_MEETING_RE = re.compile(
    r"书房(?:里|内|中)|议事厅(?:里|内|中)?|坐下商议|商议对策|共同商议|盘点账目|汇总账目|核对总账|"
    r"复盘(?:今日|方才|眼下|局势)|分析(?:敌方|反派|眼下)?(?:局势|动向|阴谋)|接下来(?:只需|便要|该如何应对)|"
    r"从长计议|明日再(?:行)?商议|推演(?:局势|下一步)"
)
KINETIC_CONFLICT_RE = re.compile(
    r"猛地|骤然|破门|踹门|闯入|拍案|摔在|拔剑|亮出|按住|揪住|扇了|当众|冷喝|厉声|匕首|押上|查封|围住|截住|血"
)
FLAT_ENDING_TAIL_RE = re.compile(
    r"(?:(?:众人|二人|几人|大家)?(?:纷纷|各自)?(?:点头|散去|离去|退下|回房休息|歇息|安歇|睡去)"
    r"|静待(?:明日|天明|次日|时机|好戏)(?:的到来|上演)?"
    r"|心中(?:暗暗)?(?:下定决心|有了计较|期待着明日|松了一口气)"
    r"|夜色(?:渐深|已深|沉沉)，[^。！？]{2,28}(?:陷入沉睡|重归平静|安然入睡))[。！”」\"']*\s*$"
)
CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")


def _bigram_mattr(text, window=250):
    chars = CJK_CHAR_RE.findall(text or "")
    if len(chars) < 300:
        return None
    bigrams = [chars[i] + chars[i + 1] for i in range(len(chars) - 1)]
    if len(bigrams) <= window:
        return len(set(bigrams)) / len(bigrams)
    counts = Counter(bigrams[:window])
    total_ttr = len(counts) / window
    for idx in range(window, len(bigrams)):
        outgoing = bigrams[idx - window]
        counts[outgoing] -= 1
        if counts[outgoing] == 0:
            del counts[outgoing]
        counts[bigrams[idx]] += 1
        total_ttr += len(counts) / window
    return total_ttr / (len(bigrams) - window + 1)


_PROSE_METRICS_LOCK = threading.Lock()
_PROSE_METRICS_CACHE = OrderedDict()
_PROSE_METRICS_CAP = 2048


def prose_texture_metrics(body):
    """Compute structural and statistical prose metrics (cached by content hash for fast UI polling)."""
    text = body or ""
    key = hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()
    with _PROSE_METRICS_LOCK:
        cached = _PROSE_METRICS_CACHE.get(key)
        if cached is not None:
            _PROSE_METRICS_CACHE.move_to_end(key)
            return dict(cached)
    chars = len(plot.normalized(text))
    raw_sentences = re.split(r"[。！？!?…\n]+", text)
    sentences = [s for s in (plot.normalized(item) for item in raw_sentences) if len(s) >= 4]
    sentence_count = len(sentences)
    distinct_sentences = len(set(sentences))
    if sentence_count >= 2:
        lengths = [len(s) for s in sentences]
        mean = sum(lengths) / sentence_count
        variance = sum((x - mean) ** 2 for x in lengths) / sentence_count
        sentence_cv = math.sqrt(variance) / mean if mean > 0 else 0.0
    else:
        mean, sentence_cv = float(len(sentences[0])) if sentences else 0.0, 0.0

    dialogue_chars = sum(len(plot.normalized(span)) for span in plot.DIALOGUE_SPAN.findall(text))
    dialogue_ratio = dialogue_chars / chars if chars > 0 else 0.0

    paragraphs = [ln.strip() for ln in text.splitlines() if ln.strip()]
    paragraph_count = len(paragraphs)
    distinct_paragraphs = len(set(paragraphs))
    openers = []
    for para in paragraphs:
        lead = plot.normalized(para.lstrip("“「\"'（( \t"))
        if not lead:
            continue
        openers.append(lead[0] if lead[0] in {"他", "她", "我", "它"} else lead[:2])
    max_consecutive = 0
    run_len = 0
    prev_opener = None
    for op in openers:
        run_len = run_len + 1 if op == prev_opener else 1
        prev_opener = op
        if run_len > max_consecutive:
            max_consecutive = run_len
    if openers:
        top_opener, top_count = Counter(openers).most_common(1)[0]
        top_opener_ratio = top_count / len(openers)
    else:
        top_opener, top_opener_ratio = "", 0.0

    result = {
        "chars": chars,
        "sentence_count": sentence_count,
        "distinct_sentences": distinct_sentences,
        "sentence_mean": round(mean, 2),
        "sentence_cv": round(sentence_cv, 3),
        "dialogue_ratio": round(dialogue_ratio, 3),
        "paragraph_count": paragraph_count,
        "distinct_paragraphs": distinct_paragraphs,
        "max_consecutive_opener": max_consecutive,
        "top_opener": top_opener,
        "top_opener_ratio": round(top_opener_ratio, 3),
        "essay_connectives": len(AI_ESSAY_CONNECTIVES.findall(text)),
        "static_meeting_hits": len(STATIC_MEETING_RE.findall(text)),
        "kinetic_conflict_hits": len(KINETIC_CONFLICT_RE.findall(text)),
        "flat_tail_hook": bool(FLAT_ENDING_TAIL_RE.search((text or "").strip()[-180:])),
        "bigram_mattr": (round(mattr, 3) if (mattr := _bigram_mattr(text)) is not None else None),
    }
    with _PROSE_METRICS_LOCK:
        _PROSE_METRICS_CACHE[key] = result
        _PROSE_METRICS_CACHE.move_to_end(key)
        while len(_PROSE_METRICS_CACHE) > _PROSE_METRICS_CAP:
            _PROSE_METRICS_CACHE.popitem(last=False)
    return dict(result)


def local_issues(project):
    from workbench import forbidden_matches

    chapters=project["chapters"]
    findings = []
    repeated = {}
    for row in duplicate_findings(chapters):
        is_title = row["kind"] == "title"
        if is_title and project.get("work_type") == "short_story":
            continue
        number = row["drop"][0]
        finding = {"chapter": number, "chapters": row["chapters"], "quote": row["text"],
                   "kind": row["kind"], "category": "clarity",
                   "severity": "blocking" if is_title else "warning"}
        if is_title:
            finding["reason"] = "章名重复，请逐章改名。"
        else:
            others = [chapter for chapter in row["chapters"] if chapter != number]
            chapter_list = "、".join(map(str, others))
            finding["reason"] = f"与第 {chapter_list} 章重复出现这段文字，请核对是否为有意引用。"
            finding["related"] = [{"chapter": chapter} for chapter in others]
            pair = (number,tuple(others))
            if pair in repeated:
                original = repeated[pair]
                passages = original.setdefault("passages", [{"quote":original["quote"]}])
                passages.append({"quote":row["text"]})
                original["reason"] = f"与第 {chapter_list} 章有 {len(passages)} 段文字重复，请逐处核对是否为有意引用。"
                continue
            repeated[pair] = finding
        findings.append(finding)
    for index,chapter in enumerate(chapters):
        number=chapter["number"]
        # Identical chapters have their own hard gate in preflight.
        recent = [ch for ch in chapters[max(0,index-5):index] if ch["body"]!=chapter["body"]]
        for issue in prose_evidence.duplicate_issues(chapter["body"],recent):
            if issue["kind"]=="cross_chapter_echo":
                source=issue["related"][0]["chapter"]
                prior = repeated.get((number,(source,)))
                if prior is not None:
                    issue["chapters"]=prior["chapters"]
                    issue["paragraphs"]=prior.get("passages",[{"quote":prior["quote"]}])
                    prior.update(issue)
                    continue
            findings.append(issue | {"chapter":number})
        for word in forbidden_matches(project,chapter,chapter["body"]):
            offset=chapter["body"].find(word)
            findings.append({"chapter":chapter["number"],"quote":chapter["body"][max(0,offset-20):offset+len(word)+20],
                             "kind":"rules","category":"rules","severity":"blocking",
                             "reason":f"删除或替换正文里的作者禁用词「{word}」。"})
    return [evidence_ids.identify(project,row) for row in sorted(findings,key=lambda r:r["severity"]!="blocking")]


def _catalogue_monotony(written):
    # A short run is meaningful even before there is enough data for percentages.
    seven, run, longest = [], [], []
    for chapter in sorted(written, key=lambda c: c["number"]):
        title = TITLE_PREFIX_RE.sub("", (chapter.get("title") or "").strip()).strip()
        number = chapter["number"]
        if re.fullmatch(r"[\u3400-\u9fff]{7}", title):
            seven.append(number)
            run = run + [number] if run and run[-1] + 1 == number else [number]
            if len(run) > len(longest):
                longest = run
        else:
            run = []
    if len(written) < 15 and len(longest) < 6:
        return None
    comma_chapters = []
    term_chapters = {}
    for chapter in written:
        title = TITLE_PREFIX_RE.sub("", (chapter.get("title") or "").strip())
        if TITLE_TWO_PART_RE.fullmatch(title):
            comma_chapters.append(chapter["number"])
        terms = dict.fromkeys(TITLE_BIGRAM_RE.findall(title))
        for term in terms:
            if term not in TITLE_STOP_WORDS and not TITLE_FUNCTION_CHARS.intersection(term):
                term_chapters.setdefault(term, []).append(chapter["number"])
    repeated = sorted(((term, nums) for term, nums in term_chapters.items()
                       if len(nums) >= 5 and len(nums) * 100 >= 15 * len(written)),
                      key=lambda item: (-len(item[1]), item[0]))
    details = []
    flagged = set()
    if len(written) >= 15 and len(seven) * 100 > 55 * len(written):
        details.append(f"七字无标点章名占 {len(seven) / len(written):.1%}")
        flagged.update(seven)
    if len(longest) >= 6:
        details.append(f"第 {longest[0]}–{longest[-1]} 章连续 {len(longest)} 章使用七字无标点章名")
        flagged.update(longest)
    if len(written) >= 15 and len(comma_chapters) * 100 > 65 * len(written):
        details.append(f"逗号两段式 {len(comma_chapters) / len(written):.1%}")
        flagged.update(comma_chapters)
    if len(written) >= 15 and repeated:
        details.append("复读词 " + "、".join(f"「{term}」{len(nums)} 章" for term, nums in repeated[:6]))
        flagged.update(n for _, nums in repeated for n in nums)
    if details:
        return {"code": "title_template_monotony", "title": "章名模板或实词复读",
                "detail": "；".join(details) + "。按各章独有的事件、动作或意象取名。",
                "chapters": sorted(flagged)[:20]}
    return None


def similar_title_flag(written):
    # Compare across the whole catalogue. Exact duplicates have a separate blocker.
    prefixes={}
    pairs=[]
    for chapter in written:
        key=chapter_title_key(chapter.get("title"))
        if len(key)<6:
            continue
        first,other=prefixes.setdefault(key[:6],(chapter["number"],key))
        if key!=other:
            pairs.append((first,chapter["number"],key[:6]))
    if pairs:
        examples="、".join(f"第{a}和第{b}章「{prefix}…」" for a,b,prefix in pairs[:5])
        return {"code":"similar_chapter_titles","title":"多章沿用相同的章名开头",
                "detail":examples+"。请对读这几章的行动和结果，若在重复同一场交易或冲突，突出本次新增代价或回报再改名。",
                "chapters":sorted({n for a,b,_ in pairs for n in (a,b)})[:25]}


def _prose_health_flags(project, written, total_words, red_flags, yellow_flags):
    """Aggregate chapter evidence once, retaining the legacy prose advisories."""
    guard_titles = {"nanny_parenthetical": "存在保姆级括号解释",
                    "hook_tail_overlap": "近章结尾断章钩子意象重合"}
    legacy_hits = {}
    meta = {}
    adverbs = Counter()
    adverb_chapters = []
    brackets = {}
    exclamation_chapters = []
    romance_chapters = {}
    recent = []
    allow_brackets = profiles.bracket_format_allowed(project)
    no_romance = TITLE_NO_ROMANCE_RE.search(project.get("title") or "")
    for chapter in written:
        number, body = chapter["number"], chapter["body"]
        for signal in extra_prose_signals(body, recent, allow_brackets=allow_brackets):
            code = signal["code"]
            if code == "meta_leak_or_truncation":
                evidence = {kind: quotes for kind, quotes in signal["evidence"].items()
                            if kind != "truncated_ending" or not SYSTEM_MARKERS.search(quotes[0])}
                if evidence:
                    meta[number] = evidence
            elif code == "ai_adverb_density":
                adverbs.update(signal["counts"])
                adverb_chapters.append(number)
            elif code == "bracket_format_pollution":
                brackets[number] = signal
            elif code in guard_titles:
                legacy_hits.setdefault(code, []).append((number, signal["message"]))
        recent = (recent + [body])[-3:]
        if ENDING_EXCLAMATION_RE.search(body.rstrip()):
            exclamation_chapters.append(number)
        if no_romance:
            hits = ROMANCE_DRIFT_RE.findall(chapter.get("title") or "") + ROMANCE_DRIFT_RE.findall(body)
            if hits:
                romance_chapters[number] = hits

    if meta:
        examples = {}
        for number, evidence in meta.items():
            for kind, quotes in evidence.items():
                sample = f"U+{ord(quotes[0]):04X}" if kind=="dirty_character" else quotes[0][:36]
                examples.setdefault(kind, f"第 {number} 章{META_LABELS[kind]}「{sample}」")
        red_flags.append({"code": "meta_leak_or_truncation", "title": "正文残留或疑似截断",
                          "detail": f"涉及 {len(meta)} 章。" + "；".join(examples.values()) + "。投稿前核对并修复。",
                          "chapters": list(meta)[:25],
                          "blocking_chapters": [n for n, evidence in meta.items() if evidence.keys() != {"truncated_ending"}]})

    density = sum(adverbs.values()) * 10000 / max(1, total_words)
    if len(written) >= 5 and density > 55:
        top = "、".join(f"「{term}」{hits} 次" for term, hits in adverbs.most_common(5))
        yellow_flags.append({"code": "ai_adverb_density",
                             "title": "高风险 AI 味：节奏副词过密" if density > 80 else "节奏副词密度偏高",
                             "detail": f"全书叙述命中 {density:.1f} 次/万字（{top}）。用具体动作和结果替代反复强调。",
                             "chapters": adverb_chapters[:20]})
    if len(written) >= 10 and len(exclamation_chapters) * 100 > 55 * len(written):
        yellow_flags.append({"code": "ending_exclamation_flood", "title": "章尾感叹号过密",
                             "detail": f"感叹号收尾占 {len(exclamation_chapters) / len(written):.1%}。"
                                       "可用冷冽陈述、动作定格或悬念反问轮换收尾。",
                             "chapters": exclamation_chapters[:20]})
    if title_flag := _catalogue_monotony(written):
        yellow_flags.append(title_flag)
    if project.get("work_type")!="short_story" and (similar:=similar_title_flag(written)):
        yellow_flags.append(similar)
    bracket_count = sum(signal["count"] for signal in brackets.values())
    if bracket_count >= 12 or any(signal["count"] >= 4 for signal in brackets.values()):
        peak = max(brackets, key=lambda n: brackets[n]["count"])
        signal = brackets[peak]
        yellow_flags.append({"code": "bracket_format_pollution", "title": "正文方括号式标签过多",
                             "detail": f"共 {bracket_count} 处，第 {peak} 章有 {signal['count']} 处（如{signal['sample']}）。"
                                       "把招式、技能或工单名称融入叙述。",
                             "chapters": list(brackets)[:20]})
    intimacy = Counter(term for hits in romance_chapters.values() for term in hits)
    if sum(intimacy.values()) >= 6:
        top = "、".join(f"「{term}」{hits} 次" for term, hits in intimacy.most_common())
        yellow_flags.append({"code": "title_promise_drift", "title": "书名的无恋爱承诺待核对",
                             "detail": f"书名含「{no_romance[0]}」，目录和正文多次出现亲密用语（{top}）。"
                                       "回读相关场景，核对是否形成与书名背离的恋爱线。",
                             "chapters": list(romance_chapters)[:20]})
    for code, hits in legacy_hits.items():
        numbers = [number for number, _ in hits]
        yellow_flags.append({"code": code, "title": guard_titles[code],
                             "detail": f"涉及第 {', '.join(map(str, numbers[:12]))} 章：{hits[0][1]}",
                             "chapters": numbers[:20]})


def _review_basis(project, chapters):
    """Track exemptions and pending plot checks outside the manuscript fingerprint."""
    frozen = plot.frozen_numbers(project, chapters)
    pending = {c["number"] for c in chapters if c.get("fact_recheck_required")
               or c.get("legacy_frozen") and c["number"] not in frozen}
    if pending:
        pending.intersection_update(plot.stale_chapters(project, through=len(chapters)))
    return {"frozen": sorted(frozen), "pending": sorted(pending)}


def manuscript_health(project):
    """Run local checks with only verified chapter-length exemptions."""
    return _manuscript_health(project, plot.frozen_numbers(project, project.get("chapters") or []))


def _manuscript_health(project, frozen):
    from workbench import count

    prof = profiles.resolve_book_profile(project)
    prof_summary = profiles.public_profile_summary(project)
    chapters = project.get("chapters") or []
    written = [c for c in chapters if (c.get("body") or "").strip()]
    commercial = prof["commercial"]
    hard_floor, ceiling = profiles.SERIAL_CHAPTER_BAND
    pref_lo = hard_floor

    red_flags = []
    yellow_flags = []

    short_chs = []
    golden_short_chs = []
    under_pref_runs = []
    cur_run = []
    split_title_chs = []
    opening_low_diag = []
    scene_low_diag = []
    consec_low_diag_pairs = []
    safety_chs = []
    tech_manual_chs = []
    jargon_chs = []
    worldview_chs = []
    oversize_chs = []
    oversize_accepted_chs = []
    static_meeting_chs = []
    flat_tail_chs = []
    first_person_slip_chs = []
    cp_intimacy_chs = []
    explicit_scene_counts = Counter()
    inferred_scene_counts = Counter()

    per_ch_records = []
    prev_low = False
    prev_diag = None
    prev_num = None

    for ch in written:
        num = ch["number"]
        body = ch.get("body") or ""
        title = ch.get("title") or ""
        w = count(body)
        m = prose_texture_metrics(body)
        stype = profiles.infer_scene_type(ch, prof)
        inferred_scene_counts[stype] += 1
        if profiles.normalize_scene_type(ch.get("scene_type")):
            explicit_scene_counts[stype] += 1
        _, _, warn_floor = profiles.scene_dialogue_bounds(prof, stype)

        per_ch_records.append({
            "number": num,
            "words": w,
            "dialogue_ratio": m["dialogue_ratio"],
            "scene_type": stype,
            "warn_floor": warn_floor,
        })

        # Chapter length and mechanical split titles.
        if w < hard_floor and num not in frozen:
            short_chs.append(num)
            if num <= 3:
                golden_short_chs.append(num)
        if w > ceiling and num not in frozen:
            oversize_chs.append(num)
        if ch.get("oversize_accepted"):
            oversize_accepted_chs.append(num)
        if commercial and w < pref_lo and num not in frozen:
            cur_run.append(num)
        else:
            if len(cur_run) >= 2:
                under_pref_runs.append(list(cur_run))
            cur_run = []
        if SPLIT_TITLE_RE.search(title):
            split_title_chs.append(num)
        if w >= 1000 and m.get("static_meeting_hits", 0) >= 5 and m.get("kinetic_conflict_hits", 0) <= 1:
            static_meeting_chs.append(num)
        if num < len(chapters) and w >= 1000 and m.get("flat_tail_hook"):
            flat_tail_chs.append(num)
        if CP_INTIMACY_SIGNALS_RE.search(body):
            cp_intimacy_chs.append(num)
        if plot.pov_mismatch_issue(project, num, body):
            first_person_slip_chs.append(num)
        if era_issue := plot.worldview_drift_issue(project, num, body, profile=prof):
            worldview_chs.append(era_issue)

        # 2. Dialogue checks (Golden 3 + scene_type + consecutive low dialogue)
        d_ratio = m["dialogue_ratio"]
        if (commercial or project.get("work_type")=="short_story") and num <= 3 and w >= 1000 and d_ratio < prof["opening_dialogue_floor"]:
            opening_low_diag.append((num, round(d_ratio * 100, 1)))
        is_scene_low = bool(commercial and w >= 1000 and d_ratio < warn_floor)
        if is_scene_low:
            scene_low_diag.append(num)
        if prev_num is not None and num == prev_num + 1 and commercial and w >= 1000:
            both_scene = is_scene_low and prev_low
            both_channel = (d_ratio < prof["consec_dialogue_floor"] and (prev_diag or 0.0) < prof["consec_dialogue_floor"])
            if both_scene or both_channel:
                consec_low_diag_pairs.append((prev_num, num))
        prev_low = is_scene_low
        prev_diag = d_ratio
        prev_num = num

        # 3. Genre overlay checks (safety redline / scifi tech manual / era jargon)
        for g_item in profiles.check_genre_jargon(body, prof, d_ratio):
            if g_item["code"] == "safety_manufacture":
                safety_chs.append((num, g_item["detail"]))
            elif g_item["code"] == "tech_manual_bloat":
                tech_manual_chs.append(num)
            elif g_item["code"] == "genre_jargon":
                jargon_chs.append(num)

    if len(cur_run) >= 2:
        under_pref_runs.append(list(cur_run))

    total_words = sum(r["words"] for r in per_ch_records)
    avg_words = round(total_words / len(per_ch_records)) if per_ch_records else 0
    min_words = min((r["words"] for r in per_ch_records), default=0)
    avg_diag = round(sum(r["dialogue_ratio"] for r in per_ch_records) / len(per_ch_records), 3) if per_ch_records else 0.0
    opening_rows = [r for r in per_ch_records if r["number"] <= 3]
    opening_diag_avg = round(sum(r["dialogue_ratio"] for r in opening_rows) / len(opening_rows), 3) if opening_rows else 0.0

    # Assemble deterministic RED / YELLOW flags
    t_issues = profiles.title_issues(project.get("title") or "")
    if t_issues and len((project.get("title") or "").strip()) > 15:
        red_flags.append({
            "code": "title_length",
            "title": f"书名不符合 15 字硬规范（当前 {len((project.get('title') or '').strip())} 字）",
            "detail": "；".join(t_issues) + "。建议在作品规格中精简至 9–14 字以内（含标点）。",
            "chapters": [],
        })

    if project.get("work_type") == "short_story" and written:
        lead = written[0]["body"][:300]
        if not re.search(r"[！？?!“]|突然|竟|却|拒|背叛|死|醒|闯|夺|失踪|发现|危险", lead):
            yellow_flags.append({"code":"short_lead", "title":"前300字导语待核实",
                                 "detail":"核对第一屏是否有具体危机、反差或情绪爆点。","chapters":[1]})
    if safety_chs:
        red_flags.append({
            "code": "safety_manufacture",
            "title": "高危实操制造红线",
            "detail": f"共 {len(safety_chs)} 章疑似含武器/危险品制造步骤（如第 {safety_chs[0][0]} 章），投稿前必须改为概略/虚构描写。",
            "chapters": [c for c, _ in safety_chs[:20]],
        })

    if commercial and (golden_short_chs or len(short_chs) >= 3):
        red_flags.append({
            "code": "short_chapters",
            "title": f"短章跌破 {hard_floor:,} 字硬底线",
            "detail": (
                f"共 {len(short_chs)} 章不足 {hard_floor:,} 字（最低 {min_words:,} 字"
                + (f"，含黄金三章第 {','.join(map(str, golden_short_chs))} 章" if golden_short_chs else "")
                + "），易触发平台过短扣分，建议扩写补齐。"
            ),
            "chapters": short_chs[:25],
        })
    elif commercial and short_chs:
        yellow_flags.append({
            "code": "short_chapters",
            "title": f"零星章节低于 {hard_floor:,} 字",
            "detail": f"第 {', '.join(map(str, short_chs))} 章低于 {hard_floor:,} 字（最低 {min_words:,} 字），建议微幅扩充。",
            "chapters": short_chs,
        })

    if commercial and under_pref_runs and len(short_chs) < 3:
        flat_runs = [n for run in under_pref_runs for n in run]
        yellow_flags.append({
            "code": "consec_under_band",
            "title": f"连续章节低于推荐下限 {pref_lo:,} 字",
            "detail": f"共 {len(under_pref_runs)} 处连续短章区间（涉及 {len(flat_runs)} 章），注意避免整体字数缩水。",
            "chapters": flat_runs[:20],
        })

    if split_title_chs:
        yellow_flags.append({
            "code": "split_titles",
            "title": "存在「（上）（下）」拆章后缀",
            "detail": "请核对目录分篇是否有意，各章是否提供了独立的阅读进展。",
            "chapters": split_title_chs,
        })

    _prose_health_flags(project, written, total_words, red_flags, yellow_flags)
    yellow_flags.extend(serial_repetition_flags(written, project=project))

    if worldview_chs:
        first = worldview_chs[0]
        yellow_flags.append({"code": "worldview_drift", "title": "科幻/末世时空用语待核",
                             "detail": f"涉及 {len(worldview_chs)} 章。第 {first['chapter']} 章：{first['reason']}",
                             "chapters": [issue["chapter"] for issue in worldview_chs[:20]]})

    if opening_low_diag:
        desc = "、".join(f"第{n}章({pct}%)" for n, pct in opening_low_diag)
        yellow_flags.append({"code":"opening_dialogue","title":"开篇对白占比提示",
                             "detail":f"{desc}。独行、内心活动和环境叙事均可能成立，回看行动是否可读。",
                             "chapters":[n for n, _ in opening_low_diag]})

    if commercial and consec_low_diag_pairs:
        pair_chs = sorted({n for pair in consec_low_diag_pairs for n in pair})
        yellow_flags.append({
            "code": "consec_low_dialogue",
            "title": "连续章节对白占比较低",
            "detail": "核实这些场景中的变化是否清楚，单凭比例无法判断是否需要补对白。",
            "chapters": pair_chs[:20],
        })

    if tech_manual_chs:
        yellow_flags.append({
            "code": "tech_manual_bloat",
            "title": f"军工/技术参数说明书倾向（{len(tech_manual_chs)} 章）",
            "detail": f"涉及第 {', '.join(map(str, tech_manual_chs[:12]))} 章等，参数词密度 >{prof['tech_manual_per_1k']}/千字且对白 <15%。",
            "chapters": tech_manual_chs[:25],
        })

    if jargon_chs:
        yellow_flags.append({
            "code": "genre_jargon",
            "title": f"用语语境待核（{len(jargon_chs)} 章）",
            "detail": f"回看第 {', '.join(map(str, jargon_chs[:12]))} 章等原句，结合时代、人物身份及题材设定判断是否穿帮。",
            "chapters": jargon_chs[:25],
        })

    # 4. Early-book explicit time-anchor conflict
    for tc in profiles.check_time_anchor_conflicts(written):
        yellow_flags.append({
            "code": "time_anchor_conflict",
            "title": "前文节令/时间锚点疑似冲突",
            "detail": tc["detail"],
            "chapters": tc["chapters"],
        })

    # 5. Cross-segment style drift (first 15 written chapters vs last 15 written chapters)
    drift_diag_diff = 0.0
    if len(per_ch_records) >= 30:
        head = per_ch_records[:15]
        tail = per_ch_records[-15:]
        head_diag = sum(r["dialogue_ratio"] for r in head) / 15.0
        tail_diag = sum(r["dialogue_ratio"] for r in tail) / 15.0
        drift_diag_diff = round(abs(head_diag - tail_diag), 3)
        if drift_diag_diff > 0.18:
            yellow_flags.append({
                "code": "style_drift",
                "title": "前后章节对白占比差异较大",
                "detail": (
                    f"前 15 章 vs 末 15 章：对白占比 {head_diag*100:.1f}% → {tail_diag*100:.1f}%（差 {drift_diag_diff*100:.1f}%），"
                ),
                "chapters": [head[0]["number"], head[-1]["number"], tail[0]["number"], tail[-1]["number"]],
            })

    if oversize_chs:
        yellow_flags.append({
            "code": "oversize_chapters",
            "title": f"存在偏长章节（{len(oversize_chs)} 章 >{ceiling:,} 字）",
            "detail": f"检查第 {', '.join(map(str, oversize_chs[:12]))} 章等正文的场景分配和重复内容。",
            "chapters": oversize_chs[:20],
        })

    # 7. Whole-book scene_mix balance warning (use explicit scene_type when >=20, else inferred for legacy books)
    total_explicit_scenes = sum(explicit_scene_counts.values())
    scene_counts = explicit_scene_counts if total_explicit_scenes >= 20 else inferred_scene_counts
    scene_is_inferred = total_explicit_scenes < 20
    total_scenes = sum(scene_counts.values())
    if total_scenes >= 20:
        build_ratio = scene_counts.get("build", 0) / total_scenes
        climax_ratio = (scene_counts.get("clash", 0) + scene_counts.get("payoff", 0)) / total_scenes
        mix = prof["scene_mix"]
        max_build = max(.30, mix["build"] + .15)
        min_climax = max(.12, mix["clash"] + mix["payoff"] - .20)
        if build_ratio > max_build or climax_ratio < min_climax:
            yellow_flags.append({
                "code": "scene_mix_imbalance",
                "title": "全书章型节奏分布偏平" + ("（推断）" if scene_is_inferred else ""),
                "detail": (f"按{prof['overlay_label']}判断，铺垫章占 {build_ratio:.0%}（提示线 {max_build:.0%}），"
                           f"交锋与兑现章占 {climax_ratio:.0%}（提示线 {min_climax:.0%}）。可核对铺垫后是否有实际推进。"),
                "chapters": [],
            })
    if first_person_slip_chs:
        red_flags.append({
            "code": "first_person_slip",
            "title": f"叙述视角或对白引号待核对（{len(first_person_slip_chs)} 章）",
            "detail": f"第 {', '.join(map(str, first_person_slip_chs[:12]))} 章请先区分对白、心声和旁白。台词补成对引号并保留自称，旁白再按本章视角核对。",
            "chapters": first_person_slip_chs[:25],
        })
    cp_track=profiles.review_context(project)["relationship_mode"]=="cp"
    if cp_track:
        signals = set(cp_intimacy_chs)
        gap = []
        for chapter in written + [{"number": None}]:
            n = chapter["number"]
            if n is None or n in signals or gap and n != gap[-1]+1:
                if len(gap) > 5:
                    yellow_flags.append({"code":"cp_intimacy_gap", "title":"亲密互动断档待核实",
                        "detail":f"第{gap[0]}–{gap[-1]}章未命中选取的亲密词，回看人物立场、信任或共同决定是否变化。",
                        "chapters":gap[:]})
                gap.clear()
            if n is not None and n not in signals:
                gap.append(n)
    if total_scenes >= 12 and cp_track:
        emotion_ratio = scene_counts.get("emotion", 0) / total_scenes
        intimacy_ratio = len(cp_intimacy_chs) / max(1, len(written))
        if emotion_ratio < 0.08 or intimacy_ratio < 0.15:
            yellow_flags.append({
                "code": "cp_emotion_sparse",
                "title": f"感情场景待核（推定情感章 {emotion_ratio:.0%}）",
                "detail": "先看读者从两人言行中能否理解关系变化；含蓄关照、共同行动或主动划界也可推进关系。",
                "chapters": [],
            })
    if static_meeting_chs:
        yellow_flags.append({
            "code": "static_meeting_flow",
            "title": f"商议或复盘词频提示（{len(static_meeting_chs)} 章）",
            "detail": "回看是否重复已知内容，还是产生了新决定、利益交换或关系变化。",
            "chapters": static_meeting_chs[:20],
        })
    if flat_tail_chs:
        yellow_flags.append({
            "code": "flat_chapter_tail",
            "title": f"平静章尾待核（{len(flat_tail_chs)} 章）",
            "detail": "核对该章兑现了什么，场景收束后还有什么具体的人或事让读者想追。",
            "chapters": flat_tail_chs[:20],
        })

    if red_flags:
        verdict, verdict_label = "not_recommended", "🔴 不建议直接投稿"
    elif yellow_flags:
        verdict, verdict_label = "warn", "🟡 建议局部优化后投稿"
    else:
        verdict, verdict_label = "ready", "🟢 达到投稿基线"

    return {
        "verdict": verdict,
        "verdict_label": verdict_label,
        "profile": prof_summary,
        "red_flags": red_flags,
        "yellow_flags": yellow_flags,
        "stats": {
            "written": len(written),
            "avg_words": avg_words,
            "min_words": min_words,
            "short_chapters_count": len(short_chs),
            "oversize_chapters_count": len(oversize_chs),
            "oversize_accepted_count": len(oversize_accepted_chs),
            "split_titles_count": len(split_title_chs),
            "opening_dialogue_avg": opening_diag_avg,
            "avg_dialogue_ratio": avg_diag,
            "tech_manual_count": len(tech_manual_chs),
            "jargon_count": len(jargon_chs),
            "drift_dialogue_diff": drift_diag_diff,
            "scene_mix_inferred": scene_is_inferred,
        },
        "_safety_chs": safety_chs,
        "_short_chs": short_chs,
        "_frozen": sorted(frozen),
    }


def health_repair_quotes(project, chapter, flag):
    """None means this check needs a separate evidence lookup."""
    body=chapter["body"]
    code=flag["code"]
    if code in READER_SIGNALS:
        return []
    if code=="first_person_slip":
        issue=plot.pov_mismatch_issue(project,chapter["number"],body)
        if not issue:
            return []
        quotes=[original[:400] for original,line in plot._clean_narration_lines(body)
                if plot.FIRST_PERSON_PRONOUN.search(line)]
        return quotes or [issue["quote"]]
    if code in {"nanny_parenthetical", "hook_tail_overlap", "meta_leak_or_truncation",
                "ai_adverb_density", "ending_exclamation_flood", "bracket_format_pollution"}:
        return health_signal_quotes(body, code, allow_brackets=profiles.bracket_format_allowed(project))
    if code == "worldview_drift":
        issue = plot.worldview_drift_issue(project, chapter["number"], body)
        return [issue["quote"]] if issue else []
    if code in {"title_template_monotony", "similar_chapter_titles", "title_promise_drift", "ending_hook_monotony", "beat_template_repetition"}:
        return []
    return None


# A repeated noun in the middle of a clause is worth a second look.
# Common verb reduplication, counting and exclamations are intentionally left alone.
_REPEATED_TERM = re.compile(r"(?<=[在于为从至把将与及的对向入])([\u4e00-\u9fff]{2,4})\1(?=[\u4e00-\u9fff]{2})")


def repeated_term_quote(body):
    for match in _REPEATED_TERM.finditer(body):
        word = match[1]
        if len(set(word)) < 2 or word[0] in "一二三四五六七八九十每几两" or word[-1] in "了着过":
            continue
        return body[max(0,match.start()-10):match.end()+10].strip()
    return ""


def preflight(project, *, health=None):
    from book_editor import manuscript_basis
    from workbench import count, digest, planned_count

    chapters=written_prefix_chapters(project)
    scope=dict(project,chapters=chapters)
    findings=local_issues(scope)
    review_basis = _review_basis(project, chapters)
    frozen = set(review_basis["frozen"])
    if not (isinstance(health, dict) and "stats" in health and health.get("_frozen") == review_basis["frozen"]):
        health = _manuscript_health(scope, frozen)
    prof=profiles.resolve_book_profile(project)

    def add(number, kind, reason, quote="", severity="blocking"):
        findings.append({"chapter":number,"kind":kind,"category":"clarity","reason":reason,
                         "quote":quote,"severity":severity})

    if not chapters or is_complete(project) and [row["number"] for row in chapters]!=list(range(1,planned_count(project)+1)):
        add(0,"sequence","章节数量或章号与完结计划不一致。")
    goal=int(project.get("goal") or 0)
    total_words=sum(count(c["body"]) for c in chapters)
    floor=word_floor(project) if is_complete(project) and not project.get("imported_origin") else 0
    shortfall=max(0,floor-total_words)
    if floor>0 and shortfall>0:
        add(0,"word_count",
            f"全书实测正文总字数 {total_words:,} 字，低于目标红线 {floor:,} 字（目标 {goal:,} 字，缺口 {shortfall:,} 字），请扩写偏短章节或补充章节后再交付。",
            severity="blocking")
    for ch_num, detail in health.get("_safety_chs", []):
        add(ch_num, "safety", detail, severity="blocking")
    for number in review_basis["pending"]:
        add(number, "plot", "本章缺少与当前正文和章纲匹配的有效剧情回执，请重新核验。")
    seen={}
    metrics_list=[]
    flagged_style={item["chapter"] for item in findings if item.get("kind")=="style"}
    for chapter in chapters:
        number,body=chapter["number"],chapter["body"]
        normalized=plot.normalized(body)
        if not normalized:
            add(number,"empty","发现空章，请补齐正文。")
        else:
            chapter_words=count(body)
            lo, hi = profiles.SERIAL_CHAPTER_BAND
            if number not in frozen and not lo <= chapter_words <= hi:
                add(number, "word_count",
                    f"正文实测 {chapter_words:,} 字，超出单章验收范围 {lo:,}–{hi:,} 字。",
                    severity="blocking")
            metrics_list.append(prose_texture_metrics(body))
            if len(normalized)>=120:
                identity=digest(normalized)
                other=seen.setdefault(identity,number)
                if other!=number:
                    add(number,"duplicate_chapter",f"正文与第 {other} 章完全重复，请核对是否发错章。")
        if repeated:=repeated_term_quote(body):
            add(number,"wording","句中有相邻重复词，请确认是否为有意叠用。",repeated,severity="warning")
        for match in list(SYSTEM_MARKERS.finditer(body))[:5]:
            add(number,"placeholder","发现草稿标记或软件输出残留，请清理。",match[0])
        for quote, reason in plot.chapter_wording_warnings(chapter.get("title"),body,
                                                          project["chapters"][max(0,number-6):number-1]):
            add(number,"wording",reason,quote,severity="warning")
        for leaked in plot.leak_matches(body,(c.get("title") for c in chapters[:number-1]))[:5]:
            add(number,"placeholder","发现残留旧章名、破墙章号或流水日序，请清理。",leaked)
        for quote in prose_evidence.unmarked_lines(body):
            add(number,"punctuation","直接台词疑似漏引号，请核对说话人动作和台词边界。",quote)
        if body.count("”")>body.count("“") or body.count("“")-body.count("”")>1:
            add(number,"punctuation","中文双引号数量不匹配，请核对跨段对白。",severity="warning")

    # Confirmed defects can block; a missing terminal mark alone merits a red health light and manual review.
    for flag in health["red_flags"]:
        if flag["code"] not in {"safety_manufacture", "short_chapters"}:
            blocking_chapters = flag.get("blocking_chapters") or []
            chapter_numbers = blocking_chapters or flag["chapters"]
            severity = "blocking" if blocking_chapters or flag["code"] in {"first_person_slip", "title_length"} else "warning"
            add(chapter_numbers[0] if chapter_numbers else 0, "health",
                f"【红灯 · {flag['title']}】{flag['detail']}", severity=severity)
            findings[-1]["health_code"]=flag["code"]
    for flag in health["yellow_flags"]:
        if flag["code"]!="short_chapters" and flag["code"] not in READER_SIGNALS:
            add(flag["chapters"][0] if flag["chapters"] else 0, "health",
                f"【黄灯 · {flag['title']}】{flag['detail']}", severity="warning")
            findings[-1]["health_code"]=flag["code"]

    findings.sort(key=lambda row:row["severity"]!="blocking")
    blocking=sum(row["severity"]=="blocking" for row in findings)
    # Escalate verdict to not_recommended whenever any structural blocking issue exists
    verdict = health["verdict"]
    verdict_label = health["verdict_label"]
    red_flags = list(health["red_flags"])
    if blocking and verdict != "not_recommended":
        verdict = "not_recommended"
        verdict_label = "🔴 不建议直接投稿"
        red_flags.insert(0, {
            "code": "structural_blocking",
            "title": f"存在 {blocking} 项阻断级基础缺陷",
            "detail": "包含空章、总字数未达标、禁用词、重复章或软件残留标记，须先处理。",
            "chapters": [row["chapter"] for row in findings if row["severity"] == "blocking" and row.get("chapter")][:15],
        })

    cv_rows=[m["sentence_cv"] for m in metrics_list if m["sentence_count"]>=2]
    prose_metrics={
        "avg_sentence_cv":round(sum(cv_rows)/len(cv_rows),3) if cv_rows else 0.0,
        "avg_dialogue_ratio":round(sum(m["dialogue_ratio"] for m in metrics_list)/len(metrics_list),3) if metrics_list else 0.0,
        "flagged_chapters":sorted(flagged_style),
    }
    return {"version":PREFLIGHT_VERSION,"fingerprint":manuscript_basis(project),"status":"needs_revision" if blocking else "passed",
            "profile_basis":profiles.review_profile_basis(project), "review_basis":review_basis,
            "verdict":verdict,"verdict_label":verdict_label,
            "red_flags":red_flags,"yellow_flags":health["yellow_flags"],
            "health_stats":health["stats"],"profile":health["profile"],
            "issues":[evidence_ids.identify(project,r) for r in findings],"checked":len(chapters),"blocking":blocking,"findings":len(findings),
            "words":total_words,"goal":goal,"min_words":floor,"word_shortfall":shortfall,
            "prose_metrics":prose_metrics}


def current_preflight(project):
    from book_editor import manuscript_basis

    report=project.get("submission_preflight") or {}
    return report if (report.get("version")==PREFLIGHT_VERSION
                      and report.get("profile_basis")==profiles.review_profile_basis(project)
                      and report.get("review_basis")==_review_basis(project, written_prefix_chapters(project))
                      and report.get("fingerprint")==manuscript_basis(project)) else {}


def _sample_boundary_claim(row, partial_chapters):
    if not isinstance(row, dict) or type(row.get("chapter")) is not int or row["chapter"] not in partial_chapters:
        return False
    if row.get("kind") in ("safety", "originality"):
        return False
    return row.get("kind") == "chapter_boundary" or bool(SAMPLE_BOUNDARY_CLAIM.search(str(row.get("reason") or "")))


def _check_retention_boundaries(lens, partial_chapters):
    drops = lens.get("drop_reasons")
    if not isinstance(drops, list):
        return lens
    verified = []
    for row in drops:
        if _sample_boundary_claim(row, partial_chapters):
            continue
        reason = row.get("reason", "") if isinstance(row, dict) else ""
        if isinstance(reason, str):
            for match in SAMPLE_BOUNDARY_ASIDE.finditer(reason):
                numbers = {int(number) for number in re.findall(r"\d+", match["chapters"])}
                if numbers <= partial_chapters and SAMPLE_BOUNDARY_CLAIM.search("章" + match["claim"]):
                    row = row | {"reason": reason[:match.start()] + reason[match.end():], "severity": "warning"}
                    break
        verified.append(row)
    return lens if drops == verified else lens | {"drop_reasons": verified}


def recheck_saved_sample_boundaries(project, report):
    """Revalidate sample-specific findings in an unchanged manuscript's saved report."""
    chapters = written_prefix_chapters(project)
    partial = {n for n in report.get("sampled", []) if type(n) is int and 10 < n < len(chapters)-2
               and len(chapters[n-1]["body"]) > SAMPLE_SIZE}
    if not partial or not isinstance(report.get("score"), dict):
        return report
    issues = report.get("issues") or []
    retained = [row for row in issues if not _sample_boundary_claim(row, partial)]
    lens = report.get("retention") or {}
    checked = _check_retention_boundaries(lens, partial)
    if retained == issues and checked is lens:
        return report
    updated = report | {"issues": retained, "retention": checked, "score": dict(report["score"])}
    updated.pop("status", None)
    return scoring.finalize(updated, "submission")


def validate(project, result, material):
    from book_editor import submission_fingerprint
    from workbench import Problem, required_str

    checks=material["评估维度"]
    samples={row["章"]:row["原文编号"] for row in material["抽检实际正文"]}
    full_chapters={row["章"] for row in material["抽检实际正文"]
                   if row.get("正文") == project["chapters"][row["章"]-1]["body"]}
    partial_chapters=set(samples)-full_chapters
    chosen=list(samples)
    rows=result.get("issues")
    if not isinstance(rows,list) or len(rows)>8 or any(not isinstance(row,dict) for row in rows):
        raise Problem("签约预审没有返回可读的问题清单，可重试。")
    dimensions=result.get("checks")
    if not isinstance(dimensions,dict):
        raise Problem("签约预审没有返回完整维度，可重试。")
    issues=[]
    suggestions=[]
    for row in rows:
        if _sample_boundary_claim(row, partial_chapters):
            continue
        if missing := optional_tail_issue(row, full_chapters):
            issues.append(missing)
            continue
        n=row.get("chapter")
        quote=retention.source_quote(row,samples)
        reason=row.get("reason")
        if row.get("kind")=="missing_ending_beat" or not quote or not isinstance(reason,str) or not reason.strip():
            suggestions.append(row | {"chapter":n,"severity":"advisory","quote":"","quote_verified":False})
            continue
        issue={"chapter":n,"quote":quote,"quote_verified":True,"reason":reason.strip()[:800],
               "kind":row.get("kind") if row.get("kind") in ("story","safety","originality","chapter_boundary") else "story",
               "severity":"blocking" if row.get("severity")=="blocking" else "warning"}
        if row.get("category") in evidence_ids.CATEGORIES:
            issue["category"] = row["category"]
        for field,limit in (("fix",400),("reader_effect",300)):
            if isinstance(row.get(field),str) and row[field].strip():
                issue[field]=row[field].strip()[:limit]
        issues.append(issue)
    local=local_issues(project)
    report={"fingerprint":submission_fingerprint(project),"report":required_str(result,"report",2600),
            "status":"needs_revision" if any(i["severity"]=="blocking" for i in local+issues) else "passed",
            "checks":{label:required_str(dimensions,key,700) for key,label in checks.items()},
            "issues":local+issues,"local_findings":len(local),"sampled":chosen,
            "unverified_count":len(suggestions),"suggestions":suggestions,
            "score":scoring.score("submission",result.get("ratings"),samples,profile=profiles.review_context(project))}
    report.update(material_disclosure(editorial_scope(project)))
    lens = result.get("retention")
    if isinstance(lens, dict):
        lens = _check_retention_boundaries(lens, partial_chapters)
    report["retention"]=retention.clean(lens, scope="submission", spans=samples, commercial=True) or retention.fallback(report, issues, scope="submission")
    return evidence_ids.identify_report(project, scoring.finalize(report, "submission"))


RATINGS_REPAIR = "【完本签约预审缺项评分复核】"


def missing_ratings_prompt(report, material, *, core_only=False):
    missing = report["score"]["missing_core" if core_only else "missing_dimensions"]
    if not missing:
        return None
    data = scoring.rating_repair_material(
        material, missing, "抽检实际正文",
        ("书名", "题材", "简介", "读者定位", "核验范围", "全书目录与各章字数", "评分量表"),
        {"章": None, "原文编号": None, "正文范围": ""},
    )
    task = (RATINGS_REPAIR + "只提交一个 JSON 对象，其中 ratings 是数组。"
            "只补评量表内列出的英文 dimension ID，每项返回 0–10 的数值 grade、整数 chapter、"
            "该章单个 quote_ref（如 B1）与具体理由 reason。只能引用本次抽检原文，证据不足可省略。"
            + profiles.FANQIE_REJECTION_REVIEW + profiles.FANQIE_SERIAL_REVIEW)
    return task, data, {"ratings": [scoring.SHAPE]}, 2800


def merge_ratings(report, result, material):
    samples = {row["章"]: row["原文编号"] for row in material["抽检实际正文"]}
    supplement = scoring.score("submission", result.get("ratings"), samples, profile=material["读者定位"])
    return scoring.merge_review_score(report, "submission", supplement)
