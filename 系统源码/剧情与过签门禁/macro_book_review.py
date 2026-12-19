"""Whole-book outline and ledger review with targeted prose verification."""
import review_evidence as evidence_ids
import re
from collections import defaultdict, deque

import narrative_gate as narrative
import plot_integrity as plot
from review_evidence import sampled_chapter_numbers
import assessment_scores as scoring
import editorial_profiles as profiles
from retention import canonical_ref
from review_scope import written_prefix_chapters, editorial_scope, material_disclosure
from full_book_review import RUBRIC, rubric_material, _original_quote, assessment_basis

VERSION = 3
CONFIRMATIONS_PER_BATCH = 6
LIFE_FIELDS = {"生死", "life_state", "alive"}
DEAD = {"死亡", "已死", "已死亡", "确认死亡", "身亡", "已身亡", "阵亡", "dead", "deceased"}
ALIVE = {"活着", "存活", "在世", "未死", "复活", "已复活", "alive"}
ACTION_TYPES = {"act", "action", "appears", "action_taken", "出场", "行动", "rank_change", "debit", "credit"}
OTHER_CONTEXT = re.compile(r"回想|回忆|记忆里|梦见|梦中|梦里|幻觉中|幻象中|曾经|多年前|往日|前世|当初|"
                           r"想象|倘若|假如|要是|万一|假设|据说|传闻|传言|听说|以为|在画像里")
NON_AGENT = re.compile(r"^(?:的|之|身边|身后|背后|门下|手下|尸体|尸身|遗体|灵位|遗像|影像|"
                       r"画像|魂牌|名字|旧部|死讯|遗物|墓碑|塑像|字迹|牌位|复活传闻|被|由|并未|"
                       r"没有|还没|从未|不会|未能|无法|不能|本该|应该|想要|打算|如果|怎么会|能否)")
DEATH_WORDS = re.compile(r"(?:已经|早已|确已|终究|当场|真的)?(?:死亡|死了|已死|阵亡|身亡|"
                         r"咽了气|断了气|气息断绝|心跳停止|没有了气息|失去了呼吸|停止了呼吸|落了气)")
REVIVAL_WORDS = re.compile(r"(?:并没死|并没有死|并未死|未死|没有死|仍活着|还活着|确实活着|"
                           r"尚在人世|死而复生|起死回生|假死|诈死|复活|复生|重获肉身|"
                           r"借尸还魂|借体重生|夺舍重生|假死脱身|活了过来)")
STATE_DOUBT = re.compile(r"并未|未必|未曾|没能|不能|不会|无法|没有|尚未|不曾|疑似|好像|"
                         r"只有.{0,8}(?:才能|可以)|计划|企图|打算|有望|希望|能否|传闻|据说|真假未明")
PRIORITIES = {"critical":3, "high":3, "medium":2, "low":1}


def _items(value, key):
    rows = value.get(key) if isinstance(value, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _short(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _basis(project, *, legacy=False):
    from book_editor import manuscript_basis

    source = [manuscript_basis(project), project.get("plan_audit"), project.get("ending_audit"),
              [chapter.get("plot_audit") for chapter in project["chapters"]]]
    if not legacy:
        source.append(assessment_basis(project))
    return plot.sig(plot.packed(source))


def current_report(project):
    report = project.get("macro_submission_review") or {}
    version = report.get("version")
    if version not in {1, 2, VERSION}:
        return {}
    current_basis = _basis(project)
    if report.get("fingerprint") != current_basis and (version == VERSION or report.get("fingerprint") != _basis(project,legacy=True)):
        return {}
    if version != VERSION:
        # Older scans discarded overflow. Their pending checkpoint still works,
        # but the stored assessment cannot certify the scope of this version.
        report = report | {"legacy_scope": True}
        report["status"] = _status(report)
    return report


def needs_confirmation(project):
    return bool(current_report(project).get("pending"))


def _issue(chapter, quote, category, severity, reason, impact="", fix="", related=()):
    return {"chapter": chapter, "quote": quote, "category": category, "kind": "story",
            "severity": severity, "reason": reason, "impact": impact, "fix": fix, "related": list(related)}


def _names(contract, subject):
    entry = next((row for row in contract.get("entities",[]) if row["name"] == subject), None)
    return tuple(dict.fromkeys([subject, *(entry["aliases"] if entry else ())]))


def _subject_clauses(quote, names):
    for sentence in re.split(r"[。！？；\n]+", quote):
        for name in names:
            if not name:
                continue
            for match in re.finditer(re.escape(name), sentence):
                before, after = sentence[:match.start()], sentence[match.end():]
                if not OTHER_CONTEXT.search(before) and not OTHER_CONTEXT.match(after.lstrip()):
                    yield before, after.lstrip()


def _agent_action(quote, names, role):
    for before, after in _subject_clauses(quote, names):
        # Do not treat a possessed object, a passive action or a possibility
        # as action performed by the character named in the source.
        if re.search(r"(?:给|把|将|替|向|对|关于|为了|等着|送给|想起)(?:了|过)?$", before) or NON_AGENT.match(after):
            continue
        clause=re.split(r"[，。！？；]",after,1)[0]
        if (clause and role=="agent" and not re.search(r"尸体|尸身|遗骸|残骸|遗体|被|尚未|并非",clause)):
            return True
    return False


def _state_statement(quote, names, expression, *, revival=False):
    for before, after in _subject_clauses(quote, names):
        if re.search(r"(?:因|被|替|为|让|以为|害得|说|谈及|谈到)$", before):
            continue
        fragment = re.split(r"[，、：]", after, maxsplit=1)[0]
        found = expression.search(fragment)
        if not found:
            continue
        prefix = fragment[:found.start()]
        if (STATE_DOUBT.search(prefix) or prefix.startswith(("的","之","身边","门下","旧部","家人"))
                or re.search(r"看到|听说|发现|目睹|谈论|提到|知道|宣布|害得|等待", prefix)):
            continue
        if prefix and not re.fullmatch(r"(?:原来|终于|居然|竟然|竟|其实|只是|正是|才|刚刚|确实|当晚|"
                                       r"早在|又|再次|再度|却|果然|真的|已经|已|瞬间|当场|就|便|随即|"
                                       r"(?:在|于|从)[^\s]{1,12}?)+", prefix):
            continue
        tail = fragment[found.end():]
        if re.match(r"了吗|了么|吗$|可行|与否|有望|传言|传闻",tail):
            continue
        if not revival and re.match(r"消息|报道|没有|疑云|过一次",tail):
            continue
        return True
    return False


def _position(body, quote):
    return plot.normalized(body).find(plot.normalized(quote))


def _life_transitions(chapter, facts, contract):
    # The latest transition must have its own evidence before the action.
    # An act itself is not proof that a prior death was reversed.
    body = chapter["body"]
    rows = []
    for fact in facts:
        subject, quote, value = fact["subject"], fact["quote"], fact["value"].strip().casefold()
        if not plot.has_quote(body, quote):
            continue
        names = _names(contract, subject)
        if value in DEAD and _state_statement(quote, names, DEATH_WORDS):
            rows.append((subject, _position(body, quote), "dead", fact))
        if value in ALIVE and _state_statement(quote, names, REVIVAL_WORDS, revival=True):
            rows.append((subject, _position(body, quote), "alive", fact))
    for event in _items(plot.body_receipt(chapter), "events"):
        subject = event.get("subject")
        quote = event.get("quote")
        if (event.get("type") not in {"revival","fake_death_reveal","return_to_life"} or not isinstance(subject,str)
                or not plot.has_quote(body, quote)):
            continue
        name = next((row["name"] for row in contract.get("entities",[]) if subject==row["name"] or subject in row["aliases"]), subject)
        if _state_statement(quote, _names(contract, name), REVIVAL_WORDS, revival=True):
            rows.append((name, _position(body, quote), "alive", {"chapter":chapter["number"],"quote":quote}))
    return sorted(rows, key=lambda item:item[1])


def _life_candidates(project, chapters, history):
    contract = narrative.contract(project)
    facts = defaultdict(list)
    for fact in history:
        if fact["kind"] == "fact" and fact["field"] in LIFE_FIELDS:
            facts[fact["chapter"]].append(fact)
    states = {}
    candidates = []
    restorations = defaultdict(list)
    for chapter in chapters:
        number = chapter["number"]
        transitions = _life_transitions(chapter, facts[number], contract)
        seen = set()
        for event in _items(plot.body_receipt(chapter), "events"):
            if event.get("type") not in ACTION_TYPES or event.get("subject_role") in {"object","recipient","mentioned"}:
                continue
            subject = event.get("subject")
            if not isinstance(subject, str) or not subject:
                continue
            subject = plot.canonical(project, subject)
            state, death = states.get(subject, ("", None))
            quote = event.get("quote")
            if state != "dead" or subject in seen or not plot.has_quote(chapter["body"],quote):
                continue
            names = _names(contract, subject)
            if not _agent_action(quote, names, event.get("subject_role")):
                continue
            position = _position(chapter["body"], quote)
            prior = [state for name, at, state, _ in transitions if name==subject and at<=position]
            if prior and prior[-1]=="alive":
                continue
            if _state_statement(quote, names, REVIVAL_WORDS, revival=True):
                continue
            candidates.append({"left_chapter":death["chapter"], "right_chapter":number,
                               "left_anchor":death["quote"], "right_anchor":quote, "subject":subject,
                               "kind":"life", "priority":"high",
                               "reason":f"{subject}在已登记死亡后又直接采取行动，需核对时间线、身份或复生缘由。"})
            seen.add(subject)
        for subject, _, state, fact in transitions:
            states[subject] = state, fact
            if state == "alive":
                restorations[subject].append({"chapter":fact["chapter"],"quote":fact["quote"]})
    for candidate in candidates:
        explanation = next((row for row in restorations[candidate["subject"]]
                            if row["chapter"] >= candidate["right_chapter"]), None)
        if explanation:
            candidate["explanation"] = explanation
    return candidates


def _ledger_review(project, ledger):
    from workbench import ending_fingerprint

    _, history, threads, summaries = ledger
    prefix = len(summaries)
    chapters = project["chapters"]
    issues = []
    for thread in threads:
        due = thread.get("due", 0)
        if thread.get("status") not in {"open", "advanced"} or not 0 < due <= prefix:
            continue
        chapter = thread["chapter"]
        if plot.has_quote(chapters[chapter-1]["body"], thread["quote"]):
            label = "核心承诺" if thread.get("tier") in {"volume", "book"} else "读者期待"
            issues.append(_issue(chapter, thread["quote"], "hooks", "warning",
                                 f"{label}「{thread['desc']}」到第 {due} 章仍无已登记的兑现。",
                                 "无法从账本判断正文是否已经兑现。", "核对原文和兑现记录。"))

    candidates = _life_candidates(project, chapters[:prefix], history)

    audit = project.get("ending_audit") or {}
    audit_current = bool(audit and audit.get("fingerprint") == ending_fingerprint(project))
    results = {row.get("id"): row for row in _items(audit, "promise_results")} if audit_current else {}
    promises = []
    scope = editorial_scope(project)
    written = len(written_prefix_chapters(project))
    for promise in narrative.contract(project).get("promises", []):
        if not _short(promise.get("description"), 230):
            continue
        if (not scope["complete"] and (promise["id"] in {"main-ending", narrative.HE_PROMISE_ID}
                or type(promise.get("due")) is not int or promise["due"] > written)):
            continue
        if promise["id"] == "main-ending" and not scope["has_outline"] and not narrative.current_plan(project):
            continue
        row = results.get(promise["id"], {})
        evidence = narrative.ending_evidence(project, row)
        state = row.get("status") if evidence else None
        promises.append({"编号": promise["id"], "承诺": _short(promise.get("description"), 230),
                         "期限": promise.get("due"), "核心": bool(promise.get("mandatory")),
                         "记录": {"fulfilled": "已找到兑现原文", "unfulfilled": "终审核对未兑现"}.get(state, "缺少可核对记录"),
                         "依据": evidence})
        if promise.get("mandatory") and row.get("status") == "unfulfilled":
            if evidence:
                issues.append(_issue(evidence["chapter"], evidence["quote"], "ending", "warning",
                                     "完结核对指出未兑现：" + _short(promise.get("description"), 230),
                                     "读者可能读不到承诺的具体结果。", "核对并补足终局的行动和结果。"))
            else:
                # The end audit can report non-fulfilment without a corresponding source.
                promises[-1]["记录"] = "终审提出未兑现，正文证据待核实"
    checked = sum(bool(plot.body_receipt(c)) for c in chapters[:prefix])
    state = {"chapters": checked, "facts": len(history), "threads": len(threads),
             "mandatory_promises": sum(row["核心"] for row in promises),
             "promises_verified": sum(row["核心"] and row["记录"] == "已找到兑现原文" for row in promises)}
    return state, issues, candidates, promises


def _sample_chapters(total, layout):
    pivots = sorted({v["end"] for v in layout["volumes"] if 3 < v["end"] <= total-3})
    if len(pivots) > 5:
        pivots = [pivots[i * (len(pivots)-1) // 4] for i in range(5)]
    if not pivots:
        pivots = [max(1, total*i//4) for i in (1, 2, 3)]
    return sampled_chapter_numbers(total, head=3, tail=3, middle=pivots)


def volume_review_fingerprint(project, start, end):
    """Deterministic fingerprint for a volume's 0-token progress review (ISS-049)."""
    layout = project.get("master_outline") or {}
    vol = next((v for v in layout.get("volumes", []) if v.get("start") == start and v.get("end") == end), None)
    chapters = (project.get("chapters") or [])[:end]
    rows = []
    for ch in chapters:
        audit = ch.get("plot_audit") or {}
        rows.append([
            ch.get("number"),
            plot.sig(ch.get("body") or ""),
            audit.get("body_hash", ""),
            audit.get("summary", ""),
            audit.get("plot_functions") or [],
            [(t.get("id"), t.get("status"), t.get("due")) for t in (audit.get("threads") or []) if isinstance(t, dict)],
        ])
    import json
    return plot.sig(json.dumps({"vol": [start, end, (vol or {}).get("title", "")], "chapters": rows},
                               ensure_ascii=False, sort_keys=True))


def current_volume_reviews(project):
    """Recover missing or stale volume reviews from the verified chapter prefix."""
    layout = project.get("master_outline") or {}
    volumes = [v for v in layout.get("volumes", []) if isinstance(v, dict)
               and type(v.get("start")) is int and type(v.get("end")) is int and 1 <= v["start"] <= v["end"]]
    chapters = project.get("chapters") or []
    raw_map = {}
    if isinstance(project.get("volume_reviews"), dict):
        for k, v in project["volume_reviews"].items():
            if isinstance(v, dict) and v.get("end"):
                raw_map[str(v["end"])] = v
    single = project.get("volume_review")
    if isinstance(single, dict) and single.get("end") and str(single["end"]) not in raw_map:
        raw_map[str(single["end"])] = single

    fresh_map = {}
    verified_through = None
    for volume in sorted(volumes, key=lambda row: row["end"]):
        start, end = volume.get("start"), volume["end"]
        if not 1 <= end <= len(chapters) or not (chapters[end - 1].get("body") or "").strip():
            continue
        row = raw_map.get(str(end))
        if row and row.get("start") != start:
            row = None
        if row and row.get("fingerprint") == volume_review_fingerprint(project, start, end):
            fresh_map[str(end)] = dict(row, stale=False)
            continue
        if verified_through is None:
            prefix = next((index for index, chapter in enumerate(chapters) if not (chapter.get("body") or "").strip()),
                          len(chapters))
            stale = plot.stale_chapters(project, prefix)
            verified_through = stale[0] - 1 if stale else prefix
        if end <= verified_through:
            recomputed = volume_progress_review(project, end)
            if recomputed:
                fresh_map[str(end)] = dict(recomputed, stale=False)
                continue
        if not row:
            continue
        fresh_map[str(end)] = {
            "start": start, "end": end, "title": volume.get("title") or row.get("title", ""),
            "covered": row.get("covered", 0), "tagged": row.get("tagged", 0),
            "warnings": [], "previous_overdue_count": 0, "stale": True,
        }
    latest = None
    if fresh_map:
        latest_key = max(fresh_map.keys(), key=lambda k: int(k) if str(k).isdigit() else 0)
        latest = fresh_map[latest_key]
    return latest, fresh_map


def volume_progress_review(project, end):
    """Check the ledger at a volume boundary before writing the next volume."""
    layout = project.get("master_outline") or {}
    volume = next((v for v in layout.get("volumes", []) if v.get("end") == end), None)
    if not volume:
        return None
    start = volume["start"]
    manuscript = project.get("chapters") or []
    _, _, threads, summaries = plot.ledger(project, min(end, len(manuscript)))
    current = [row for row in summaries if row["chapter"] >= start]
    tagged = [(row["chapter"], plot.canonical_plot_function(row["plot_functions"][0]))
              for row in current if row["plot_functions"]]
    counts = defaultdict(list)
    for number, tag in tagged:
        counts[tag].append(number)
    warnings = []
    for tag, chapters in sorted(counts.items(), key=lambda item: (-len(item[1]), item[0])):
        if len(chapters) >= 4 and len(chapters) * 5 >= (end-start+1) * 4:
            examples = "、".join(str(n) for n in chapters[:5])
            warnings.append(f"本卷 {len(chapters)} 章以「{tag}」为主（例如 {examples}），请核对局面是否确有变化。")
            break
    prior = []
    for row in summaries:
        key = re.sub(r"[\W_]+", "", row["summary"])
        if len(key) < 32:
            continue
        grams = {key[i:i+3] for i in range(len(key)-2)}
        if row["chapter"] < start:
            prior.append((row["chapter"], grams))
            continue
        similar = next((n for n, old in prior if len(grams & old) >= .75 * len(grams | old)), None)
        if similar is not None:
            warnings.append(f"第 {row['chapter']} 章与卷外第 {similar} 章的验收提要高度相似，请核对情节是否重复。")
            break
    overdue = [row for row in threads if row["status"] != "resolved" and 0 < row.get("due", 0) <= end
               and row.get("tier") in {"book", "volume"}]
    newly_due = sorted((row for row in overdue if row["due"] >= start), key=lambda row: row["due"])
    for row in newly_due[:3]:
        warnings.append(f"「{row['desc'][:100]}」在第 {row['due']} 章到期，账本仍待登记兑现。")
    receipt = plot.body_receipt(manuscript[end-1]) if 1 <= end <= len(manuscript) else {}
    lens = (receipt.get("reader_response") or {}).get("retention")
    return ({"retention": lens} if lens else {}) | {"start": start, "end": end, "title": volume["title"],
            "covered": len(current), "tagged": len(tagged), "warnings": warnings,
            "previous_overdue_count": len(overdue)-len(newly_due),
            "fingerprint": volume_review_fingerprint(project, start, end)}


def _references(chapter, target="", cap=1100, max_rows=32):
    number = chapter["number"]
    all_spans = list(plot.evidence_spans(chapter["body"]).items())
    terms = [target] if len(target) >= 4 else []
    terms.extend(word for word in re.split(r"[，。；、！？：\s]+", target) if 4 <= len(word) <= 120)
    for index, (_, text) in enumerate(all_spans):
        if any(term in text or (len(text) >= 8 and text in term) for term in terms):
            choices = sorted(range(len(all_spans)), key=lambda position: (abs(position-index), position))
            break
    else:
        choices = [i for left in range((len(all_spans)+1)//2)
                   for i in dict.fromkeys((left, len(all_spans)-left-1))]
    selected = []
    for i in choices:
        size = len(all_spans[i][1])
        if len(selected) >= max_rows:
            break
        if size <= cap:
            selected.append(i)
            cap -= size
    return {f"C{number}-{all_spans[i][0]}": all_spans[i][1] for i in sorted(selected)}


def _sample(chapter, target=""):
    return {"章": chapter["number"], "章名": chapter["title"], "原文编号": _references(chapter, target)}


def prompt(project):
    from workbench import Problem, master_outline

    chapters = written_prefix_chapters(project)
    if not chapters:
        raise Problem("请先写完第一章正文。")
    layout = master_outline(project)
    ledger = plot.ledger(project, len(chapters))
    state, _, candidates, promises = _ledger_review(project, ledger)
    summaries = {row["chapter"]: row["summary"] for row in ledger[3]}
    per_summary = max(24, min(165, 18000//len(chapters)))
    hooks = sorted(ledger[2], key=lambda row: (row.get("tier") not in {"volume", "book"},
                                               row.get("status") == "resolved", -row["chapter"]))[:28]
    selected = _sample_chapters(len(chapters), layout)
    scope = editorial_scope(project)
    profile = profiles.review_context(project)
    material = {
        "全书信息": {"书名": project["title"], "题材": project["genre"], "梗概": _short(project.get("seed"), 950),
                     "投稿简介": scope["blurb"][:1600], "完本": scope["complete"],
                     "题材观察": profiles.review_matrix(project), "预期": profile["payoff"],
                     "主线": _short(layout["throughline"], 1000), "原定结局": _short(layout["ending"], 850),
                     "作者规则": project.get("prose_rules") or {}},
        "分卷": [[v["start"], v["end"], v["title"], _short(v.get("arc"), 300), _short(v.get("outcome"), 230)]
                 for v in layout["volumes"]],
        "全书章节提要（计划未代替摘要）": [[c["number"], c["title"], _short(summaries.get(c["number"]) or plot.effective_chapter_summary(c), per_summary)]
                                for c in chapters],
        "读者期待及伏笔账本": [[row["chapter"], row["due"], row["status"], _short(row["desc"], 125)] for row in hooks],
        "核心承诺": promises[:24], "账本覆盖": state,
        "待做定向复核的生死线索数":len(candidates),
        "关键章原文片段": [_sample(chapters[number-1]) for number in selected],
        "评分量表": rubric_material([key for key in RUBRIC if key != "ending" or scope["complete"]],scope),
        "适用赛道": profile,"适用范围": material_disclosure(scope)["applicability"],
    }
    task = ("【全书骨架预审】根据本书适用赛道、完本状态与可用材料，用全书章节提要与分卷看主线和人物弧光。"
            "提要、规划和账本帮助发现问题，正文未抽到的地方只能提出待核实线索。覆盖不足要诚实说明。"
            "核对每次回到相似场景后信息、关系、筹码和主角决定是否发生有效变化，沿铺垫寻找阶段进展和最终回报。"
            "前三章用前三章原文；已完本查末段兑现，连载现稿只看当下已到期的阶段承诺。"
            "逐项按0至10评分并给理由，必须用原文编号说明，少证据可以留空。原文编号照抄，禁止转述成引文。"
            "issues只写可从该片段定位的问题，最多六条。若怀疑跨章矛盾，把两章、可搜索词和影响优先级交到suspicions，"
            "优先检查各卷转折与终局，需要时分批核对。纯措辞标low，明确可能推翻主要因果、承诺或结局才标high。"
            "report只写总评和优先修订方向，不预测签约。")
    shape = {"report": "总评与优先修订方向",
             "ratings": [{"dimension": "维度ID", "grade": 8, "quote_ref": "C1-B1", "reason": "证据与得分理由"}],
             "issues": [{"dimension": "维度ID", "quote_ref": "C1-B1", "reason": "问题", "impact": "读者影响", "fix": "最小改法"}],
             "suspicions": [{"left_chapter": 1, "right_chapter": len(chapters), "left_anchor": "正文里可能出现的前文搜索词",
                             "right_anchor": "后文搜索词", "priority":"high / medium / low", "reason": "待确认的前后冲突"}]}
    return task, material, shape, 4700


def _citations(samples):
    return {reference: {"chapter": sample["章"], "quote": excerpt}
            for sample in samples for reference, excerpt in sample["原文编号"].items()}


def _cite(citations, row, ref_key="quote_ref", *, rating=False):
    chapter = row.get("chapter")
    literal = row.get("quote") if ref_key == "quote_ref" else None
    raw = row.get(ref_key)
    reference = canonical_ref(raw, chapter)
    if not raw and isinstance(literal,str):
        reference = canonical_ref(literal,chapter)
        if not reference and type(chapter) is int:
            matches = [source | {"quote":quote} for source in citations.values() if source["chapter"] == chapter
                       and (quote := _original_quote(source["quote"],literal))]
            return matches[0] if len(matches)==1 else None
    source = citations.get(reference.replace(".", "-"))
    if not source or not rating and chapter is not None and (type(chapter) is not int or chapter != source["chapter"]):
        return None
    if literal:
        if literal_ref := canonical_ref(literal,chapter):
            return source if reference == literal_ref else None
        quote = _original_quote(source["quote"],literal)
        return source | {"quote":quote} if quote else None
    return source


def _score(value, citations, complete=True, last=None, scope=None):
    ratings = {}
    duplicates = set()
    for row in _items(value, "ratings")[:24]:
        key = _short(row.get("dimension"), 30)
        evidence = _cite(citations, row, rating=True)
        grade = row.get("grade")
        reason = _short(row.get("reason"), 550)
        if not evidence or key == "opening" and evidence["chapter"] > 3:
            continue
        if last is not None and key == "ending" and evidence["chapter"] < max(1,last-2):
            continue
        if key in RUBRIC and type(grade) in (int, float) and 0 <= grade <= 10 and reason:
            if key in ratings:
                duplicates.add(key)
            ratings[key] = evidence | {"grade": grade, "reason": reason}
    dimensions = []
    labels = rubric_material(scope=scope)["维度"]
    for key, (_, weight, _) in RUBRIC.items():
        if key == "ending" and not complete:
            continue
        rating = {} if key in duplicates else ratings.get(key, {})
        points = round(weight*rating["grade"]/10, 2) if rating else None
        dimensions.append({"id": key, "label": labels[key]["名称"], "max": weight, "points": points,
                           "evidence": [rating] if rating else []} | rating)
    return scoring.editorial_totals(dimensions, required_dimensions={"pace","character"} | ({"ending"} if complete else set()))


def _pending(rows, total, volumes):
    buckets = defaultdict(list)
    seen = set()
    for row in rows:
        left, right = row.get("left_chapter"), row.get("right_chapter")
        reason = _short(row.get("reason"), 500)
        if type(left) is not int or type(right) is not int or not 1 <= left < right <= total or not reason:
            continue
        anchors = (_short(row.get("left_anchor"), 240), _short(row.get("right_anchor"), 240))
        key = (left, right, *(plot.normalized(anchor) for anchor in anchors), plot.normalized(reason) if not all(anchors) else "")
        if key in seen:
            continue
        seen.add(key)
        volume = next((index for index, v in enumerate(volumes, 1) if v["start"] <= right <= v["end"]), None)
        group = (0, volume) if volume and len(volumes)>1 else (1, ((right-1)*4)//total)
        priority = _short(row.get("priority"), 12).lower()
        candidate = {"left_chapter":left, "right_chapter":right, "left_anchor":anchors[0], "right_anchor":anchors[1],
                     "reason":reason, "volume":volume, "priority":priority if priority in PRIORITIES else "medium"}
        if row.get("kind")=="life":
            candidate.update(kind="life",subject=row["subject"])
            if row.get("explanation"):
                candidate["explanation"] = row["explanation"]
        buckets[group].append(candidate)

    def rank(candidate):
        return (-PRIORITIES[candidate["priority"]], candidate.get("kind")!="life")

    queues = [deque(sorted(buckets[group],key=rank)) for group in sorted(buckets)]
    result = []
    # Give each affected volume a turn before pulling a second item from any
    # volume. Queue order is persisted so a resume does not reschedule work.
    while queues:
        queues.sort(key=lambda queue:rank(queue[0]))
        for queue in queues:
            result.append({"id":f"X{len(result)+1}"} | queue.popleft())
        queues = [queue for queue in queues if queue]
    return result


def _status(report):
    if any(row["severity"] == "blocking" for row in report["issues"]):
        return "needs_revision"
    if (report["pending"] or report["unverified_count"] or report.get("legacy_scope") or (report.get("score_kind") != "deep_read" and report["score"]["total"] is None)
            or report["summary_coverage"] < report["chapters"]
            or report["ledger"]["promises_verified"] < report["ledger"]["mandatory_promises"]):
        return "needs_verification"
    return "passed"


def validate(project, value, material):
    from submission_review import local_issues
    from workbench import Problem, master_outline

    summary = _short(value.get("report"), 2600) if isinstance(value, dict) else ""
    if not summary:
        raise Problem("骨架预审缺少总评。")
    chapters = written_prefix_chapters(project)
    scope = editorial_scope(project)
    ledger, issues, candidates, _ = _ledger_review(project, plot.ledger(project, len(chapters)))
    samples = material["关键章原文片段"]
    citations = _citations(samples)
    unverified = 0
    for row in _items(value, "issues")[:8]:
        evidence = _cite(citations, row)
        key = _short(row.get("dimension"), 30)
        reason = _short(row.get("reason"), 600)
        if key == "ending" and not scope["complete"]:
            continue
        if not evidence or key not in RUBRIC or not reason:
            unverified += 1
            continue
        issues.append(_issue(evidence["chapter"], evidence["quote"], key, "warning", reason,
                             _short(row.get("impact"), 400), _short(row.get("fix"), 400)))
    issues = local_issues(dict(project,chapters=chapters)) + issues
    model_candidates = [row | {"kind":"model"} for row in _items(value, "suspicions")]
    pending = _pending(candidates + model_candidates, len(chapters), master_outline(project)["volumes"])
    score = _score(value,citations,scope["complete"],len(chapters),scope)
    report = {"version": VERSION, "fingerprint": _basis(project), "scope": "macro",
              "report": summary, "score": score, "score_kind":"editorial_only","editorial_score":score["total"],
              "retention_score":None,"final_score":None, **material_disclosure(scope), "issues": issues,
              "chapters": len(chapters), "sampled": [row["章"] for row in samples],
              "ledger_checked": ledger["chapters"], "ledger": ledger,
              "summary_coverage": sum(bool(row[2]) for row in material["全书章节提要（计划未代替摘要）"]), "pending": pending, "confirmations":[],
              "unverified_count": unverified}
    report["status"] = _status(report)
    return evidence_ids.identify_report(project, report)


def from_deep_read(project):
    """Keep ledger and bilateral checks even when the manuscript already has a deep read."""
    from full_book_review import complete_evidence, receipt, starts
    from submission_review import local_issues
    from workbench import master_outline

    full = complete_evidence(project)
    if not full:
        return {}
    existing = current_report(project)
    if existing:
        return existing
    chapters = written_prefix_chapters(project)
    ledger, issues, candidates, _ = _ledger_review(project, plot.ledger(project,len(chapters)))
    for start in starts(project):
        batch = receipt(project,start)
        candidates.extend(row | {"kind":"model"} for row in batch.get("suspicions", []))
    pending = _pending(candidates,len(chapters),master_outline(project)["volumes"])
    report = {"version":VERSION, "fingerprint":_basis(project), "scope":"macro",
              "report":"已复用全书通读，另核对事实账本、核心承诺与跨章疑点。", "score":{},
              "score_kind":"deep_read", "chapters":len(chapters), "summary_coverage":len(chapters),
              "ledger_checked":ledger["chapters"], "ledger":ledger, "pending":pending,
              "confirmations":[], "sampled":[], "issues":local_issues(project)+issues+full["issues"],
              "unverified_count":full.get("unverified_count",0)}
    report["status"] = _status(report)
    return evidence_ids.identify_report(project, report)


def confirm_prompt(project):
    from workbench import Problem

    report = current_report(project)
    pending = report.get("pending", [])[:CONFIRMATIONS_PER_BATCH]
    if not pending:
        raise Problem("没有需要原文复核的跨章线索。")
    chapters = project["chapters"]
    sources = []
    for item in pending:
        row = item | {"前章原文": _sample(chapters[item["left_chapter"]-1], item["left_anchor"]),
                      "后章原文": _sample(chapters[item["right_chapter"]-1], item["right_anchor"])}
        if explanation := row.pop("explanation",None):
            row["可能的生死解释"] = _sample(chapters[explanation["chapter"]-1],explanation["quote"])
        sources.append(row)
    material = {"跨章待核实线索":sources}
    task = ("【跨章原文定向复核】逐条判断两章原文是否在同一时间线、同一人物或同一事件上互相矛盾。"
            "留意视角、叙事回忆、不同人物或时间及正常的状态变化。证实confirmed须填写前后各一个确切原文编号和冲突理由。"
            "生死疑点须确认后章人物是主动行动者。提起亡者、处理遗体、旁人祭拜或回忆均不构成复生。"
            "所谓死亡可能是误判或假死；有复生、重生、夺舍或明确幻境时，核对时间先后和作品设定。"
            "能从原文明示为不矛盾则写rejected，并引用两个相关编号。若可能的生死解释有关键依据，填explanation_ref。"
            "原文片段不足或解释尚不清楚，用uncertain。"
            "指出最小修订方法。只看给定原文，不新增其他线索。")
    shape = {"results": [{"id": row["id"], "status": "confirmed / rejected / uncertain", "left_ref": "前章原文编号",
                           "right_ref": "后章原文编号", "explanation_ref": "可选的生死解释原文编号",
                           "reason": "复核理由", "fix": "可行的局部修订"} for row in pending]}
    return task, material, shape, 3600


def validate_confirmation(project, value, material):
    from workbench import Problem

    original = current_report(project)
    if not original.get("pending"):
        raise Problem("原文复核依据的书稿或账本已更新，请重新评估。")
    supplied = {row["id"]: row for row in material["跨章待核实线索"]}
    if list(supplied) != [row["id"] for row in original["pending"][:CONFIRMATIONS_PER_BATCH]]:
        raise Problem("本批线索与当前复核进度不一致，请继续当前批次。")
    if not isinstance(value,dict) or not isinstance(value.get("results"),list):
        raise Problem("定向复核未返回 results 数组。")
    results = {}
    duplicates = set()
    for row in _items(value, "results"):
        key = _short(row.get("id"), 20).upper()
        if key in results:
            duplicates.add(key)
        if key in supplied:
            results[key] = row
    issues, decisions = list(original["issues"]), []
    for key, source in supplied.items():
        row = results.get(key, {}) if key not in duplicates else {}
        left = _cite(_citations([source["前章原文"]]), row, "left_ref")
        right = _cite(_citations([source["后章原文"]]), row, "right_ref")
        reason = _short(row.get("reason"), 600)
        status = row.get("status") if left and right and reason else "uncertain"
        if status=="confirmed" and source.get("kind")=="life":
            names = _names(narrative.contract(project),source["subject"])
            if not (_state_statement(left["quote"],names,DEATH_WORDS) and _agent_action(right["quote"],names,"agent")):
                status = "uncertain"
        explanation = _cite(_citations([source["可能的生死解释"]]), row, "explanation_ref") if "可能的生死解释" in source else None
        if status == "confirmed":
            issues.append(_issue(right["chapter"], right["quote"], "continuity", "blocking", reason,
                                 "两处正文的事实无法同时成立。", _short(row.get("fix"), 400), [left]))
        elif status != "rejected":
            status = "uncertain"
        decisions.append({"id":key,"status":status,
                          "reason":("未取得能支持结论的两处原文依据。" if status=="uncertain" and row.get("status")!="uncertain"
                                    else reason or "缺少可确定的上下文。"),
                          "left_chapter":source["left_chapter"],"right_chapter":source["right_chapter"],
                          "evidence":[evidence for evidence in (left,right,explanation) if evidence]})
    issues.sort(key=lambda row: (row["severity"] != "blocking", row["chapter"]))
    report = original | {"issues": issues, "pending":original["pending"][len(supplied):],
                         "confirmations":original.get("confirmations",[])+decisions,
                         "unverified_count": original["unverified_count"] + sum(r["status"] == "uncertain" for r in decisions)}
    report["status"] = _status(report)
    return evidence_ids.identify_report(project, report)
