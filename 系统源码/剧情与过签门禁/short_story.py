"""Planning, whole-story review, and article output for short works."""

from bisect import bisect_right

import plot_integrity as plot
import assessment_scores as scoring
import retention
import editorial_profiles as profiles
from channel_style import assessment_ending_rule
from story_state import canon_context


KIND = "short_story"
ACTION = "short_story_review"
MARKER = "【短故事整篇审核】"
SEED_MARKER = "【一键短故事立项】"
MIN_WORDS, MAX_WORDS = 6000, 45000
PREFERRED_BAND = (8000, 35000)
DEFAULT_GOAL = 12000
WHOLE_INPUT_LIMIT = 30000
GUIDANCE = ("这是整篇一次发布的短故事。章号仅用于内部排序，正文不要输出章号或段落标题。"
            "主角尽快遇到核心冲突，每段的行动和结果为下一段提供前因。保持已选叙事视角，"
            "少铺设支线，末段写清冲突解决后的结果和人物变化，避免以悬而未决的预告收尾。")


def is_story(project):
    return project.get("work_type") == KIND


def resolve_viewpoint(project):
    viewpoint = project.get("viewpoint")
    if viewpoint in ("first", "third"):
        return viewpoint
    rules = f"{project.get('seed', '')} {project.get('prose_rules') or ''}"
    return "first" if "第一人称" in rules else "third"


def guidance(project):
    return GUIDANCE + {"first": "第一人称限知。", "third": "第三人称限知。"}[resolve_viewpoint(project)]


def length_band(project, number):
    return profiles.SERIAL_CHAPTER_BAND


def fingerprint(project):
    coverage = batch_coverage(project) if needs_batches(project) else []
    return plot.sig(plot.packed(["short_story_evidence_v2", scoring.VERSION, retention.VERSION, coverage,
        project.get("is_completed"), profiles.review_profile_basis(project), project["title"], project.get("seed"), project.get("goal"),project.get("viewpoint"),
        project.get("prose_rules"), [row["body"] for row in project["chapters"]]]
        + ([project["ending_policy"]] if project.get("ending_policy") else []) + [project.get("canon_locks")]))


def current(project):
    report = project.get("short_story_review") or {}
    return report if report.get("fingerprint") and report["fingerprint"] == fingerprint(project) else {}


def article(project):
    return "\n\n".join(row["body"].strip() for row in project["chapters"] if row["body"].strip())


def needs_batches(project):
    from workbench import count

    return count(article(project))>WHOLE_INPUT_LIMIT


def batch_coverage(project):
    from full_book_review import SHORT_EVIDENCE_SCOPE, current_report

    report = current_report(project)
    if report.get("scope") != SHORT_EVIDENCE_SCOPE or not isinstance(report.get("coverage"),list):
        return []
    bodies = {c["number"]:c["body"] for c in project["chapters"] if c["body"].strip()}
    covered = {}
    for row in report["coverage"]:
        if not isinstance(row,dict):
            continue
        number, quote, note = row.get("chapter"), row.get("quote"), row.get("note")
        if (type(number) is int and number in bodies and isinstance(quote,str) and
                4 <= len(quote.strip()) <= 300 and quote.strip() in bodies[number] and isinstance(note,str) and note.strip()):
            covered[number] = {"chapter":number, "quote":quote.strip(), "note":note.strip()[:500]}
    return [covered[n] for n in sorted(covered)]


class ReviewText:
    """Locate original quotations by non-whitespace manuscript offset across internal section breaks."""
    def __init__(self, project):
        self.sections = {}
        self.words = 0
        for chapter in project["chapters"]:
            body = chapter["body"]
            indices = [i for i, char in enumerate(body) if not char.isspace()]
            if indices:
                self.sections[chapter["number"]] = (self.words, body, indices)
                self.words += len(indices)
        # Equal-sized windows prevent a tiny tail from being scored as a separate missing turn.
        count = max(1, (self.words + 1000) // 2000)
        self.windows = [(i * self.words // count, (i + 1) * self.words // count) for i in range(count)]

    def fragments(self, start, end):
        for number, (offset, body, indices) in self.sections.items():
            lo, hi = max(start-offset, 0), min(end-offset, len(indices))
            if lo < hi:
                yield number, body[indices[lo]:indices[hi-1]+1]

    def contains(self, row, start, end):
        return any(number == row["chapter"] and row["quote"] in text for number, text in self.fragments(start, end))

    def trial(self, row):
        if not row or row["chapter"] not in self.sections:
            return None
        offset, body, indices = self.sections[row["chapter"]]
        quote = row["quote"]
        if body.count(quote) != 1:
            return None
        end = body.index(quote) + len(quote)
        position = offset + bisect_right(indices, end-1)
        if (body[end:].partition("\n")[0].strip() or not 25*self.words <= 100*position <= 45*self.words
                or not quote.rstrip("”’」』）").endswith(("。","！","？","…","?","!", "."))):
            return None
        return row | {"words":position, "percent":round(100*position/self.words, 2)}

    def windows_material(self):
        windows = []
        for i, (start, end) in enumerate(self.windows, 1):
            samples = list(self.fragments(start, end))
            section, body = max(samples, key=lambda sample:len(sample[1]), default=(0,""))
            # Supply verbatim material from the middle as well as section edges in batched reviews.
            midpoint = max(0, (len(body)-220)//2)
            windows.append({"区间":i, "起字":start+1, "止字":end, "段组":section, "抽样原文":body[midpoint:midpoint+220]})
        return windows


def prompt(project):
    text = ReviewText(project)
    context = profiles.review_context(project)
    batched=text.words > WHOLE_INPUT_LIMIT
    task=("根据分批阅读记录和各段原文，独立评审整篇故事。缺少记录的段组列为待核。" if batched
          else "通读完整故事。")
    material={"评分量表":scoring.material("short_story", context), "作品名":project["title"],"题材":project["genre"],
              "作者要求":project.get("prose_rules") or {}, "叙事视角与形式":guidance(project)}
    if batched:
        manuscript={"逐段通读记录":batch_coverage(project),
            "各段首尾原文":[{"段组":c["number"],"开头":c["body"][:320],"结尾":c["body"][-350:]}
                             for c in project["chapters"]]}
    else:
        manuscript={"整篇正文":[{"段组":c["number"],"正文":c["body"]} for c in project["chapters"]]}
    material.update(canon_context(project))
    material["铁律核验"] = "逐条核对上文核心口径锁；违反任一条即按 blocking 记录。"
    he_shape={}
    if rule := assessment_ending_rule(project):
        material["结局约定"]=rule+"单独核对 happy_ending，用收尾处的实际结果举证。"
        he_shape={"happy_ending":{"status":"fulfilled / unfulfilled / uncertain","section":1,
                                  "quote":"结尾实际原句","reason":"说明主线与人物归宿的结果"}}
    material["适用赛道"]=context
    material["专项核验"]=profiles.review_matrix(project)
    material["读者留存视角要求"]=retention.request_material("短故事全文")
    material["评分引文"]="用chapter和逐字quote定位各项评分与留存问题。"
    material["卡点候选原文"]=trial_candidates(project) if context["is_completed"] else []
    if not context["is_completed"]:
        material["完稿范围"]="当前为未完现稿，只评开头与已写段落节拍；全文卡点比例与终局留待写齐后核实。"
    material["开头300字"]=[{"段组":n,"原文":s} for n,s in text.fragments(0,300)]
    material["节拍复核窗口"]=text.windows_material()
    material["收尾原文"]=[{"段组":n,"原文":s} for n,s in text.fragments(max(0,text.words-1200),text.words)]
    material.update(manuscript)
    return (MARKER + task + "按顺序核对导语是否尽早引出事件、叙事视角、人物选择及因果、"
            "情节推进与悬念兑现、结尾是否收束。给出具体修改建议。确定的硬伤可标 blocking，"
            "每项给出段号和对应正文的逐字引文；跨段矛盾必须同时给相关段号与原句。"
            "证据不足列为 warning；不要推测签约结果。建议的试读点用悬念已形成且尚未兑现的完整段落末尾定位，"
            "前300字找事件或情绪反差；按原文检查约每1500–2500字是否推进情绪、揭出新信息或反转。"
            "rhythm逐窗各给一处能说明推进或停滞的原句；跨窗情节按前因后果判断，不要求每窗硬造反转。"
            "付费或解锁卡点应落在全文25%–45%，给出悬念段的末句和段号，找不到合适位置时填 null。"
            "结尾核查冲突是否干脆清算、结果是否落地。8,000–35,000字是短篇评审定位。"
            + retention.TASK + "本次短故事评分与留存引文统一使用段组号 chapter 与逐字 quote，无须填写 B 编号。"
            "按量表给每维 0–10 分及理由；证据不足的维度留待核实。",
            material,
            {"report":"概述具体优点、问题、结尾和优先修法", "issues":[{"section":1,"quote":"逐字原句",
             "reason":"原文出现的具体问题","reader_effect":"这处问题怎样影响理解、情绪或继续阅读的意愿",
             "fix":"针对所引段落可独立执行的修改","severity":"warning / blocking","category":"opening / perspective / causality / pacing / ending",
             "related":[{"section":2,"quote":"另一处原句"}]}],
             "ratings":[{"dimension":"量表维度ID","grade":"0–10实际评分","chapter":1,"quote":"本段逐字原句","reason":"评分依据"}],"retention":retention.SHAPE,
             "rhythm":[{"window":1,"section":1,"quote":"该窗口正文原句","change":"说明新信息、情绪变化或停滞"}],
             "trial":{"section":1,"quote":"建议试读点所在段末句"}} | he_shape, 5200)


def validate(project, value):
    report, rows = value.get("report"), value.get("issues")
    if not isinstance(report,str) or not report.strip() or not isinstance(rows,list):
        raise ValueError("短故事终审需返回总评和问题列表。")
    chs=project["chapters"]
    text = ReviewText(project)
    context = profiles.review_context(project)

    def source(row):
        if not isinstance(row,dict):
            return None
        n,q=row.get("section"),row.get("quote")
        if type(n) is int and 1<=n<=len(chs) and isinstance(q,str) and 4<=len(q.strip())<=240:
            q=q.strip()
            if q in chs[n-1]["body"]:
                return {"chapter":n,"quote":q}
        return None

    issues=[]
    missing_segments=[]
    if text.words > WHOLE_INPUT_LIMIT:
        read={row["chapter"] for row in batch_coverage(project)}
        missing_segments=sorted(set(text.sections)-read)
        if missing_segments:
            issues.append({"chapter":missing_segments[0],"category":"coverage","severity":"advisory",
                           "reason":"下列段组尚缺与正文相符的分批阅读记录："+ "、".join(map(str,missing_segments))})
    unverified=len(missing_segments)
    for row in rows[:15]:
        found=source(row)
        if not found or not isinstance(row.get("reason"),str) or not row["reason"].strip():
            if isinstance(row,dict) and row.get("severity")=="blocking":
                unverified+=1
            continue
        links=row.get("related")
        related=[item for x in links[:4] if (item:=source(x)) and item != found] if isinstance(links,list) else []
        category=row.get("category")
        if category not in ("opening","perspective","causality","pacing","ending"):
            category="story"
        if category == "ending" and not context["is_completed"]:
            continue
        blocking=row.get("severity")=="blocking" and (category!="causality" or bool(related))
        if row.get("severity")=="blocking" and not blocking:
            unverified+=1
        issue = found | {"reason":row["reason"].strip()[:700],"category":category,"related":related,
                         "quote_verified":True,"severity":"blocking" if blocking else "warning"}
        for field in ("reader_effect","impact","fix"):
            content = row.get(field)
            if isinstance(content,str) and content.strip():
                issue[field] = content.strip()[:500]
        issues.append(issue)
    if assessment_ending_rule(project):
        ending=value.get("happy_ending")
        ending=ending if isinstance(ending,dict) else {}
        cited=source(ending)
        reason=ending.get("reason")
        reason=reason.strip()[:700] if isinstance(reason,str) else ""
        verified=bool(reason and cited and text.contains(cited, max(0,text.words-1200), text.words))
        verdict=ending.get("status")
        if verdict!="fulfilled" or not verified:
            blocking=verdict=="unfulfilled" and verified
            issues.append({"chapter":cited["chapter"] if verified else len(chs),
                           "quote":cited["quote"] if verified else "",
                           "category":"ending","severity":"blocking" if blocking else "warning",
                           "reason":("尚未实现圆满 HE 大结局。" if blocking else "圆满结局缺少可核实的结尾原文。")
                                    + (reason if verified else "")})
            unverified+=int(not blocking)
    words=text.words
    trial=text.trial(source(value.get("trial"))) if context["is_completed"] else None
    if not trial and context["is_completed"]:
        unverified+=1
        issues.append({"chapter":0,"category":"paywall","severity":"warning","quote":"",
                       "reason":"尚无可核实的25%–45%付费或解锁卡点，请复核悬念段末原句。"})
    if context["is_completed"] and not PREFERRED_BAND[0] <= words <= PREFERRED_BAND[1]:
        issues.append({"chapter":0,"category":"length","severity":"advisory","reason":"全文不在8,000–35,000字短篇定位内，可按实际发布形式复核。"})
    rhythm = {}
    raw_rhythm = value.get("rhythm")
    if isinstance(raw_rhythm, list):
        for beat in raw_rhythm:
            found = source(beat)
            window = beat.get("window") if found else None
            if type(window) is not int or not 1 <= window <= len(text.windows):
                continue
            change = beat.get("change")
            if isinstance(change,str) and change.strip() and text.contains(found, *text.windows[window-1]):
                rhythm[window] = found | {"window":window,"change":change.strip()[:240]}
    status=("needs_revision" if any(row["severity"]=="blocking" for row in issues) else
            "needs_verification" if unverified or any(row["severity"]=="risk" for row in issues) else "passed")
    spans={c["number"]:plot.evidence_spans(c["body"]) for c in chs}
    ratings = []
    for row in value.get("ratings") if isinstance(value.get("ratings"), list) else ():
        if not isinstance(row, dict) or type(row.get("chapter")) is not int:
            continue
        number = row["chapter"]
        chapter_spans = spans.get(number, {})
        quote = row.get("quote") or plot.resolve_quote(row, chapter_spans).get("quote")
        cited = source({"section":number, "quote":quote})
        if not cited:
            continue
        key = row.get("dimension")
        if key == "lead" and not text.contains(cited, 0, 300):
            continue
        if key == "payoff_end" and not text.contains(cited, max(0,words-1200), words):
            continue
        if key == "twist" and len(rhythm) != len(text.windows):
            continue
        if key == "paywall" and not text.contains(cited, words//4, (45*words+99)//100):
            # A trial sentence may start before 25% and finish precisely on the lower bound.
            if not trial or number != trial["chapter"] or cited["quote"] not in trial["quote"]:
                continue
        chapter_spans[f"S{len(ratings)+1}"] = cited["quote"]
        ratings.append(row | cited)
    score=scoring.score("short_story",ratings,spans,profile=context)
    lens=retention.clean(value.get("retention"),scope="short_story",spans=spans, commercial=True)
    return scoring.finalize({"score":score, "retention":lens or retention.fallback({"score":score},issues,scope="short_story"),
            "fingerprint":fingerprint(project),"report":report.strip()[:3000],"issues":issues,"status":status,
            "words":words,"trial":trial,"rhythm":[rhythm[i] for i in sorted(rhythm)],
            "applicability":{"complete":context["is_completed"],"ending_basis":(
                "按完整短篇评审开头、节拍、卡点与收尾。" if context["is_completed"] else
                "仅评当前已写正文的开头和节拍；全文25%–45%卡点与终局清算待完稿后核对。")},
            "unverified_count":unverified}, "short_story")

def trial_candidates(project):
    from workbench import count
    total = count(article(project))
    offset = 0
    rows = []
    for chapter in project["chapters"]:
        for paragraph in chapter["body"].splitlines():
            offset += count(paragraph)
            if paragraph.strip() and .25 * total <= offset <= .45 * total:
                quote=paragraph.strip()[-120:]
                if len(quote)>=4 and chapter["body"].count(quote)==1:
                    rows.append({"段组":chapter["number"], "段末":quote})
    if len(rows) > 16:
        rows = [rows[i*(len(rows)-1)//15] for i in range(16)]
    return rows
