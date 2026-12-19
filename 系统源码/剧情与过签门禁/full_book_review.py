"""Checkpointed editorial review of every chapter's prose."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from json import JSONDecodeError
import review_evidence as evidence_ids
import re
from llm_gateway import Problem, resolve_model_window_spec

from review_scope import written_prefix_chapters, is_complete, editorial_scope, material_disclosure
from channel_style import assessment_ending_rule
import retention
import assessment_scores as scoring
import editorial_profiles as profiles
import plot_integrity as plot
from story_state import canon_context
from review_evidence import indexed_text

VERSION = 3
EVIDENCE_VERSION = 3
REPORT_EVIDENCE_VERSION = 3
SHORT_EVIDENCE_SCOPE = "short_story_evidence"
INVALID_GRADE = "grade 缺失或超出 0–10 数值范围"
RUBRIC = {
    "position": ("书名、简介与题材定位", 8, "书名和简介交代了什么卖点，开篇有无兑现，题材切入有没有辨识度。"),
    "opening": ("起步三章", 12, "写明冲突落在哪一章，主角如何反应，首次兑现和下一步追问是否具体。"),
    "pace": ("主线与分卷推进", 18, "从人物行动和结果看局势是否有变化。区分必要铺垫、重复套路和注水。"),
    "character": ("人物动机与题材兑现", 18, "检查动机、主动选择与可见后果。按题材衡量情绪、关系、成长或实际收益。"),
    "hooks": ("追读钩子与伏笔", 12, "检查追问来自什么行动和得失；区分伏笔推进、回收、重复留问和空喊危机。"),
    "continuity": ("因果与设定一致性", 12, "检查人物所知、行动前提、时间、关系和规则。具体冲突须给两处原文。"),
    "ending": ("结局与核心承诺", 15, "末段是否发生决定性行动，有无交代主冲突的结果、主角所得、人物去向和主要伏笔。"),
    "clarity": ("正文易读性与去冗余", 5, "信息能否自然随行动读懂，有无对白同质、绕圈、重复说明或叙事视角突变。"),
}
LEVELS = scoring.LEVELS
COMMON = ("pace","character","hooks","continuity","clarity")
MACRO_DIMENSIONS = {"pace", "character", "hooks", "continuity"}


def window_plan(project, spec):
    chapters = written_prefix_chapters(project)
    if not chapters:
        return []
    sizes = [len(c["body"]) for c in chapters]
    if spec["tier"] == "1M_DIRECT" and sum(sizes) <= 150000 and len(chapters) <= 70:
        return [(1, len(chapters))]
    volumes = (project.get("master_outline") or {}).get("volumes", [])
    breaks = {v.get("end") for v in volumes} | {c["number"] for c in chapters
              if re.search(r"卷终|卷末|落幕|尾声",c["title"])}
    windows = []
    start = 0
    while start < len(sizes):
        end, chars, snapped = start, 0, 0
        while end < len(sizes) and end-start < spec["max_chapters"]:
            if end > start and chars + sizes[end] > spec["max_chars"]:
                break
            chars += sizes[end]
            end += 1
            if end in breaks and chars >= .75 * spec["max_chars"]:
                snapped = end
        if snapped and end < len(sizes):
            end = snapped
        windows.append((start+1, end))
        start = end
    return windows


def ranges(project):
    return project.get("review_windows") or window_plan(project,resolve_model_window_spec(None,""))


def chapters_in_batch(project,start):
    end = next((r for l,r in ranges(project) if l == start),0)
    return project["chapters"][start-1:end]


def starts(project):
    return [left for left,_ in ranges(project)]


def rubric_material(keys=RUBRIC, scope=None):
    dimensions = {key:{"名称":name,"总分权重":weight,"grade上限":10,"标准":rule}
                  for key in keys for name,weight,rule in (RUBRIC[key],)}
    if scope and "position" in dimensions and not scope["blurb"]:
        dimensions["position"].update(名称="书名与开篇定位",标准="书名提示什么期待？开篇实际展示的卖点有何辨识度？")
    return {"等级":LEVELS,"评分规则":scoring.GRADE_RULE,"维度":dimensions}


def plan_basis(project):
    fields=("is_completed","channel","era_key","has_cp_romance","title","genre","seed","launch","bible","master_outline","prose_rules","role_cards","writing_style")
    return plot.sig(plot.packed([VERSION,{key:project.get(key) for key in fields} | canon_context(project)]))


def assessment_basis(project):
    if project.get("work_type") == "short_story":
        return plot.sig(plot.packed([SHORT_EVIDENCE_SCOPE, EVIDENCE_VERSION, len(written_prefix_chapters(project))]))
    return plot.sig(plot.packed([scoring.VERSION,plan_basis(project),project.get("review_stage"),len(written_prefix_chapters(project)),
        project.get("work_type"),is_complete(project),
        profiles.review_context(project),editorial_scope(project),retention.VERSION,
        profiles.review_matrix(project),profiles.poison_checks(project),assessment_ending_rule(project)]))


def batch_basis(project,start, *, legacy=False):
    boundary = ([[c["uid"],plot.sig(c["body"])] for c in project["chapters"][max(0,start-3):start-1]]
                if legacy else _boundary_references(project, start))
    return plot.sig(plot.packed([plan_basis(project),len(project["chapters"]),
        [[c["uid"],c["number"],c["title"],plot.sig(c["body"]),c.get("prose_rules")]
         for c in chapters_in_batch(project,start)],
        boundary]))


def prefix_basis(project, start):
    """Stamp the evidence and rubric within one settled, ongoing serial window."""
    batch = chapters_in_batch(project, start)
    if not batch or project.get("work_type") == "short_story" or is_complete(project):
        return None
    end = batch[-1]["number"]
    prefix = dict(project, chapters=project["chapters"][:end], is_completed=False)
    return plot.sig(plot.packed([batch_basis(prefix,start), assessment_basis(prefix)]))


def receipt(project,start):
    matched=(project.get("full_submission_batches") or {}).get(str(start))
    if not isinstance(matched,dict):
        return None
    if (matched.get("prefix_basis") and matched["prefix_basis"] == prefix_basis(project,start)
            and matched.get("evidence_version") == EVIDENCE_VERSION):
        return matched
    if matched.get("basis") not in (batch_basis(project,start), batch_basis(project,start,legacy=True)):
        return None
    if project.get("work_type") == "short_story":
        return matched if (matched.get("scope") == SHORT_EVIDENCE_SCOPE and matched.get("evidence_version") == EVIDENCE_VERSION
                           and matched.get("assessment_basis") == assessment_basis(project)) else None
    basis = matched.get("assessment_basis")
    if basis is not None and basis != assessment_basis(project):
        return None
    if basis is None and matched.get("rubric_version") != scoring.VERSION:
        return None
    if basis is None and project.get("wizard_spec"):
        # Pre-upgrade hashes did not cover wizard-only channel/genre/CP overrides.
        if assessment_basis(project) != assessment_basis(dict(project,wizard_spec={})):
            return None
    if matched.get("evidence_version") != EVIDENCE_VERSION:
        lens = matched.get("retention") or {}
        ambiguous = "score_unverified" not in lens and (
            "explicit_stop" not in lens or (lens.get("read_on") or {}).get("score") == 50)
        if (ambiguous or any(k not in matched["ratings"] for k in matched["required"])
                or (1 < start <= 3 and "opening" not in matched["required"])):
            return None
    return matched


def progress(project):
    if not project.get("full_submission_batches"):
        return {"read":0,"batches":0}
    current=[item for start in starts(project) if (item:=receipt(project,start))]
    return {"read":sum(len(item["chapters"]) for item in current),"batches":len(current)}


def _needs_read(item):
    if item is None:
        return True
    if item.get("scope") == SHORT_EVIDENCE_SCOPE:
        return bool(item.get("unverified_count"))
    lens = item.get("retention") or {}
    return (any(key not in item["ratings"] for key in item["required"])
            or bool(item.get("unverified_issue_count") or lens.get("score_unverified") or lens.get("skim_unverified"))
            or any(not (r.get("quote") or r.get("beat_range")) for r in item["coverage"])
            or (lens.get("read_on") or {}).get("score") is None)


def needs_score(project,start):
    return _needs_read(receipt(project,start))


def stored_report(project):
    report=project.get("full_submission_review") or {}
    if (isinstance(report,dict) and report.get("version") == VERSION and report.get("report_evidence_version") == REPORT_EVIDENCE_VERSION
            and report.get("scope") == (SHORT_EVIDENCE_SCOPE if project.get("work_type")=="short_story" else "full")
            and report.get("fingerprint") and report.get("assessment_basis")):
        return report
    return {}


def current_report(project):
    from book_editor import manuscript_basis

    report = stored_report(project)
    if (report and report["fingerprint"] == manuscript_basis(project)
            and report["assessment_basis"] == assessment_basis(project)):
        return report
    return {}


def complete_evidence(project):
    """A matching summary alone cannot stand in for missing or expired windows."""
    report = current_report(project)
    expected = [c["number"] for c in written_prefix_chapters(project)]
    if not report or not expected or report.get("chapters") != len(expected):
        return {}
    windows = ranges(project)
    if report.get("window_ranges") != [list(pair) for pair in windows]:
        return {}
    covered = []
    for start,end in windows:
        batch = receipt(project,start)
        numbers = list(range(start,end+1))
        if (not batch or batch.get("chapters") != numbers or
                [r.get("chapter") for r in batch.get("coverage", [])] != numbers or
                any(not (r.get("quote") or r.get("beat_range")) for r in batch["coverage"])):
            return {}
        covered.extend(numbers)
    return report if covered == expected else {}


def _original_references(chapter):
    body = chapter["body"]
    blocks, offset = {}, 0
    while offset < len(body):
        end = min(offset+300, len(body))
        if end < len(body):
            boundary = body.rfind("\n",offset+249,end)
            if boundary >= 0:
                end = boundary+1
        blocks[f"C{chapter['number']}.B{len(blocks)+1}"] = body[offset:end]
        offset = end
    return blocks


def _boundary_references(project, start):
    # Only these preceding blocks are actually shown to this window.
    refs = {}
    for ch in project["chapters"][max(0, start-3):start-1]:
        blocks = _original_references(ch)
        if blocks:
            key = next(reversed(blocks))
            refs[key] = blocks[key]
    return refs


def _original_quote(body, value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not 4 <= len(plot.normalized(value)) <= 300:
        return ""
    if value in body:
        return value
    # Resolve formatting differences only to a unique, contiguous original.
    # Preserve decimal points, numeric separators and ellipses.
    def significant(text, i):
        char = text[i]
        return char not in "，、。；：？！“”‘’「」『』（）【】,;:!?\"'" or (
            0 < i < len(text)-1 and text[i-1].isdigit() and text[i+1].isdigit()
        )

    for keep, minimum in ((None, 4), (significant, 6)):
        needle, _ = indexed_text(value, keep=keep)
        if len(needle) < minimum:
            continue
        source, offsets = indexed_text(body, keep=keep)
        start = source.find(needle)
        if start >= 0 and source.find(needle,start+1) < 0:
            return body[offsets[start]:offsets[start+len(needle)-1]+1]
    return ""


def prompt(project,start):
    from workbench import Problem, master_outline

    if start not in starts(project):
        raise Problem("全书通读需要正文写齐，并按当前章节顺序复核。")
    chapters=chapters_in_batch(project,start)
    if project.get("work_type") == "short_story":
        material={"本窗完整段组":[{"段组":c["number"],"原文编号":_original_references(c)} for c in chapters]}
        shape={"coverage":[{"chapter":1,"quote_ref":"C1.B1","note":"所引原文中实际发生的动作、发现或情绪变化"}]}
        return ("【短故事逐段原文取证】逐段阅读所给正文，每个段组各选一个对理解因果、情绪或悬念有帮助的原文编号，"
                "写明该处发生的具体变化。仅返回逐段记录，供整篇短故事审核核对。",material,shape,min(6500, max(900, len(chapters)*170)))
    keys=("position","opening",*COMMON) if start==1 else ("opening",*COMMON) if start<=3 else COMMON
    scope = editorial_scope(project)
    profile = profiles.review_context(project)
    if scope["complete"] and chapters[-1]["number"]==len(written_prefix_chapters(project)):
        keys=(*keys,"ending")
    layout=master_outline(project)
    material={"评分量表":rubric_material([key for key in RUBRIC if key != "ending" or scope["complete"]],scope),
              "全书信息":{"书名":project["title"],"题材":project["genre"],"简介":scope["blurb"][:1600],
                         "读者期待":profile["payoff"],
                         "总纲":layout["throughline"][:2400],"结局承诺":layout["ending"][:1800],
                         "完本":scope["complete"],"作者规则":project.get("prose_rules",{})},
              "全书分卷":layout["volumes"],
              "全书节拍":[[c["number"],c["title"],plot.effective_chapter_summary(c)[:85]]
                          for c in written_prefix_chapters(project)]}
    material.update(canon_context(project))
    material["题材专项核验"]=profiles.review_matrix(project)
    material["适用毒点编号"]=profiles.poison_checks(project)
    material["适用赛道"]=profile
    material["适用范围"]=material_disclosure(scope)["applicability"]
    if project.get("review_stage") == "debut":
        material["首秀核验"]="跟踪第4–10章读者继续阅读的理由，以及换场、换卷后前段承诺的进展和回报。"
    material["读者留存视角要求"]=retention.request_material("本窗完整正文")
    if scope["complete"] and (ending_rule := assessment_ending_rule(project)):
        material["结局审核口径"] = ending_rule
    material["本窗评分维度"]=keys
    material["本窗问题上限"]=min(24,max(8,len(chapters)//4))
    if pairs:=evidence_ids.continuity_pairs(chapters):
        material["需对读的消耗与兑现原句（核实后方可定性）"]=pairs
    material["本批完整正文"]=[{"章":c["number"],"章名":c["title"],"正文":"".join(
        f"<<{ref}>>{text}" for ref,text in _original_references(c).items())} for c in chapters]
    if start > 1:
        material["跨窗衔接原文"] = _boundary_references(project, start)
        material["跨窗引证范围"] = "宏观维度可用所列前窗尾段解释本窗的承接。起步三章仅评前三章。"
    task=("【全书通读分批预审】每5–8章给一条arc_beats，连续覆盖全窗，短窗可用一条。"
          "每段记录动作、结果和局面变化；按本书赛道记录线索、选择、关系或资产的实际进展。"
          "按本窗评分维度给0–10分，每项提供同章原文编号和评分理由。opening 仅允许引用前三章。"+scoring.GRADE_RULE+
          "缺简介时以书名和开篇卖点核验，附简介建议；缺总纲依开篇内生承诺判断，现稿免评结局。"
          "未到期伏笔可由阶段推进作证；检查重复桥段是否改变信息、筹码、关系或选择。"
          "跨窗线索提供两章及各自搜索词。硬性因果矛盾须两处原文；连续区间毒点请逐章给range_evidence。"
          "给出总评与有证据的修订方向。")
    shape={"report":"总评","arc_beats":[{"range":[1,5],"pattern":"冲突与结果","payoff_score":8,
              "scale_anchor":"有变化的线索、关系、选择或资产","progress":"这段推进了什么；仍待兑现什么","evidence_ref":"C1.B1"}],
           "ratings":[{"dimension":"维度ID","grade":8,"chapter":1,"quote_ref":"C1.B1","reason":"判断依据"}],
           "issues":[{"dimension":"维度ID","chapter":1,"quote_ref":"C1.B1","severity":"warning / blocking",
                      "poison":"命中适用毒点编号，否则留空","range":[1,1],"range_evidence":[{"chapter":1,"quote":"该章原句"}],
                      "reason":"问题","impact":"读者影响","fix":"改法","related":[]}],
           "suspicions":[{"left_chapter":1,"right_chapter":5,"left_anchor":"前章搜索词","right_anchor":"后章搜索词","reason":"需对照的前后关系"}],
           "retention":retention.SHAPE}
    return task+"\n"+evidence_ids.CONTINUITY_REVIEW+"\n"+retention.TASK,material,shape,6500


def validate_beats(rows, chapters, refs):
    left, right = min(chapters),max(chapters)
    if not isinstance(rows,list) or not rows:
        raise Problem("缺少节拍覆盖记录。")
    beats = []
    expected = left
    for row in rows:
        pair = row.get("range") if isinstance(row,dict) else None
        if not isinstance(pair,list) or len(pair)!=2 or any(type(n) is not int for n in pair):
            raise Problem("节拍章号无效。")
        a,b = pair
        ref = retention.canonical_ref(row.get("evidence_ref"))
        if (not left<=a<=b<=right or abs(a-expected)>2 or b<expected or ref not in refs
                or not isinstance(row.get("pattern"),str) or not row["pattern"].strip()):
            raise Problem(f"节拍 arc_beats.range 或 evidence_ref 无法核实：预期从第{expected}章起，有效窗口为第{left}–{right}章。")
        cited_chapter=int(ref.split(".")[0][1:])
        if not expected<=cited_chapter<=b:
            raise Problem("节拍证据超出本段。")
        payoff = row.get("payoff_score")
        beats.append({"range":[expected,b],"pattern":row["pattern"][:250],"evidence_ref":ref,
                      "progress":str(row.get("progress") or "")[:250],"scale_anchor":str(row.get("scale_anchor") or "")[:200],
                      "payoff_score":payoff if type(payoff) in (int,float) and 0 <= payoff <= 10 else None})
        expected = b+1
    if right-expected+1>2:
        raise Problem("节拍尾部漏读超过两章。")
    beats[-1]["range"][1]=right
    return beats


def _short_coverage(project,start,value,material):
    sections = material["本窗完整段组"]
    response = value.get("coverage") if isinstance(value,dict) else None
    if not isinstance(response,list):
        raise Problem("短故事取证未返回逐段 coverage 记录。")
    rows = defaultdict(list)
    for row in response:
        if isinstance(row,dict) and type(row.get("chapter")) is int:
            rows[row["chapter"]].append(row)
    coverage = []
    for section in sections:
        number,blocks = section["段组"],section["原文编号"]
        row = rows[number][0] if len(rows[number]) == 1 else {}
        ref = retention.canonical_ref(row.get("quote_ref"),number)
        literal = row.get("quote")
        if row.get("quote_ref"):
            block = blocks.get(ref,"")
            quote = _original_quote(block,literal) if literal else block
        else:
            quote = _original_quote("".join(blocks.values()),literal)
        note = row.get("note")
        if not isinstance(note,str) or not note.strip():
            quote = ""
        record = {"chapter":number, "quote":quote, "note":note.strip()[:240] if quote else ""}
        if quote and ref:
            record["quote_ref"] = ref
        coverage.append(record)
    return {"scope":SHORT_EVIDENCE_SCOPE, "basis":batch_basis(project,start), "assessment_basis":assessment_basis(project),
            "evidence_version":EVIDENCE_VERSION, "chapters":[r["chapter"] for r in coverage], "coverage":coverage,
            "unverified_count":sum(not r["quote"] for r in coverage), "issues":[], "required":[], "ratings":{}}


def validate(project,start,value,material):
    from workbench import Problem

    if project.get("work_type") == "short_story":
        return _short_coverage(project,start,value,material)
    chapters={c["number"]:{"正文":c["body"],"原文编号":_original_references(c)} for c in chapters_in_batch(project,start)}
    dimensions=material["本窗评分维度"]
    if not isinstance(value, dict):
        raise Problem("全书通读响应必须是含 ratings、issues 和覆盖记录的 JSON 对象。")
    refs = {ref:text for c in chapters.values() for ref,text in c["原文编号"].items()}
    boundary = material.get("跨窗衔接原文") or {}

    def evidence(row, dimension=None):
        number = row.get("chapter")
        number = number if type(number) is int else None
        literal = row.get("quote")
        raw_ref = row.get("quote_ref")
        ref = retention.canonical_ref(raw_ref, number)
        if raw_ref and not ref:
            return None, ""
        literal_ref = retention.canonical_ref(literal, number)
        if ref and literal_ref and ref != literal_ref:
            return None, ""
        ref = ref or literal_ref
        if ref:
            source = int(ref.split(".")[0][1:])
            if dimension is None and source != number:
                return None, ""  # Local findings must edit the declared chapter.
            block = refs.get(ref)
            if not block and dimension in MACRO_DIMENSIONS and number in chapters:
                block = boundary.get(ref)
            if block:
                if literal and not literal_ref:
                    return source, _original_quote(block,literal)
                return source, block
            return None, ""
        if number in chapters:
            return number, _original_quote(chapters[number]["正文"], row.get("quote"))
        return None, ""

    def cited(row):
        return evidence(row)[1]

    coverage=value.get("coverage")
    beats = []
    if "arc_beats" in value:
        beats = validate_beats(value["arc_beats"], chapters, refs)
        coverage = [{"chapter":n,"note":beat["pattern"],"beat_range":beat["range"],
                     "quote":refs[beat["evidence_ref"]] if beat["evidence_ref"].startswith(f"C{n}.") else ""}
                    for beat in beats for n in range(beat["range"][0],beat["range"][1]+1)]
    else:
        if (not isinstance(coverage,list) or len(coverage)!=len(chapters)
                or any(not isinstance(row,dict) or type(row.get("chapter")) is not int or row["chapter"] not in chapters
                       or not isinstance(row.get("note"),str)
                       or not row["note"].strip() for row in coverage)
                or len({row["chapter"] for row in coverage})!=len(chapters)):
            raise Problem("全书通读未返回本批每一章的结构化覆盖记录。")
        coverage = [{"chapter": row["chapter"], "note": row["note"][:300], "quote": cited(row)}
                    for row in sorted(coverage, key=lambda item: item["chapter"])]

    ratings={}
    scale_evidence={}
    notes = dict.fromkeys(dimensions, "模型未返回此适用维度")
    rows=value.get("ratings") or []
    if not isinstance(rows,list) or len(rows)>20:
        raise Problem("全书通读未返回结构化评分项。")
    for row in rows:
        if not isinstance(row,dict) or not isinstance(key:=row.get("dimension"),str) or key not in dimensions:
            continue
        number, quote = evidence(row, key)
        grade = row.get("grade")
        if not quote or (key == "opening" and number > 3):
            notes[key] = "quote_ref 或 quote 无法在本次提供的适用章节定位"
        elif type(grade) not in (int, float) or not 0 <= grade <= 10:
            notes[key] = INVALID_GRADE
            if isinstance(row.get("reason"),str) and row["reason"].strip():
                scale_evidence[key]={"chapter":number,"quote":quote,"reason":row["reason"].strip()[:550]}
        elif not isinstance(row.get("reason"),str) or not row["reason"].strip():
            notes[key] = "缺少评分依据 reason"
        else:
            # Older batch providers append a corrected rating. Only a fully
            # verified correction may replace a previously verified row.
            ratings[key]={"chapter":number,"quote":quote,"grade":grade,"reason":row["reason"][:550]}

    issues=[]
    raw=value.get("issues")
    if not isinstance(raw,list) or len(raw)>material["本窗问题上限"]:
        raise Problem("全书通读未返回结构化审稿意见。")
    sources = {n:item["正文"] for n,item in chapters.items()}
    unverified_issues = 0
    for row in raw:
        if not isinstance(row,dict):
            continue
        key=row.get("dimension")
        if not isinstance(key,str) or key not in dimensions:
            continue
        if not (quote:=cited(row)) or any(not isinstance(row.get(k),str) or not row[k].strip() for k in ("reason","impact","fix")):
            unverified_issues += 1
            continue
        related=[{"chapter":r["chapter"],"quote":related_quote} for r in row["related"][:4]
                 if isinstance(r,dict) and (related_quote:=cited(r))
                 and (r["chapter"]!=row["chapter"] or (related_quote not in quote and quote not in related_quote))] \
                 if isinstance(row.get("related"),list) else []
        kind=row.get("kind")
        kind=kind if kind in ("story","safety","originality","rules") else "story"
        chapter_rules=plot.author_rules(project,project["chapters"][row["chapter"]-1])
        verified_range = {}
        if row.get("poison") in ("delayed_reversal","cp_gap") and isinstance(row.get("range_evidence"),list):
            for witness in row["range_evidence"]:
                if isinstance(witness,dict) and (original := cited(witness)) and 4 <= len(original) <= 240:
                    verified_range.setdefault(witness["chapter"],original)
        witnesses = [{"chapter":n,"quote":q} for n,q in sorted(verified_range.items())]
        poison = row.get("severity")=="blocking" and profiles.verified_poison(
            project,row | {"range_evidence":witnesses},min(chapters),max(chapters),sources=sources)
        hard=row.get("severity")=="blocking" and (
            poison or key=="continuity" and related or kind=="rules" and plot.has_semantic_rules(chapter_rules))
        severity="risk" if kind in ("safety","originality") else "blocking" if hard else "warning"
        issues.append({"chapter":row["chapter"],"quote":quote,"category":key,"kind":kind,
                       "severity":severity,"reason":row["reason"][:600],"impact":row["impact"][:400],
                       "fix":row["fix"][:400],"related":related})
        if poison:
            issues[-1]["poison"] = row["poison"]
            if witnesses:
                a,b = row["range"]
                issues[-1].update(range=[a,b],range_evidence=[w for w in witnesses if a<=w["chapter"]<=b])
        elif key in {"continuity","character"}:
            issues[-1]=evidence_ids.weigh_continuity_evidence(issues[-1],sources)
    spans = {n: row["原文编号"] for n, row in chapters.items()}
    lens = retention.clean(value.get("retention"), scope="full_batch", spans=spans, commercial=True)
    return {"retention":lens or retention.fallback({}, issues, scope="full_batch"), "basis":batch_basis(project,start),"chapters":[row["chapter"] for row in coverage],
            "coverage":coverage,"arc_beats":beats,"report":str(value.get("report",""))[:1500],
            "suspicions":[r for r in value["suspicions"][:8] if isinstance(r,dict)] if isinstance(value.get("suspicions"),list) else [],
            "required":list(dimensions),"ratings":ratings,"issues":issues,"evidence_version":EVIDENCE_VERSION,
            "assessment_basis":assessment_basis(project),"rubric_version":scoring.VERSION,
            "scale_evidence":{k:v for k,v in scale_evidence.items() if k not in ratings and notes[k]==INVALID_GRADE},
            "unverified_issue_count":unverified_issues,
            "rating_notes":{k:v for k,v in notes.items() if k not in ratings}}


def finish(project):
    from book_editor import manuscript_basis, review_chapter_bodies
    from submission_review import local_issues
    from workbench import Problem

    batches=[receipt(project,start) for start in starts(project)]
    if not batches or not all(batches):
        raise Problem("全书通读还有批次未完成，已读范围和证据都已保存。")
    if project.get("work_type") == "short_story":
        coverage = [r for batch in batches for r in batch["coverage"]]
        missing = sum(not r["quote"] for r in coverage)
        return {"version":VERSION,"report_evidence_version":REPORT_EVIDENCE_VERSION,"scope":SHORT_EVIDENCE_SCOPE,
                "fingerprint":manuscript_basis(project), "assessment_basis":assessment_basis(project),
                "report":f"已提交 {len(coverage)} 个短故事段组，{len(coverage)-missing} 个段组取得可回查原文。",
                "status":"needs_verification" if missing else "evidence_collected", "score":{"dimensions":[],"total":None},
                "chapters":len(coverage),"batch_count":len(batches),"issues":[],"coverage":coverage,"unverified_count":missing}
    dimensions=[]
    scores=defaultdict(list)
    eligible_chapters=defaultdict(int)
    for batch in batches:
        for key in batch["required"]:
            size = sum(n <= 3 for n in batch["chapters"]) if key == "opening" else len(batch["chapters"])
            eligible_chapters[key] += size
            if key in batch["ratings"]:
                scores[key].append((batch["ratings"][key],size))
    scope=editorial_scope(project)
    labels=rubric_material(scope=scope)["维度"]
    for key,(_,weight,_) in RUBRIC.items():
        required=sum(key in b["required"] for b in batches)
        if not required:
            continue
        pairs=scores[key]
        values=sorted((row for row,_ in pairs),key=lambda row:row["grade"])
        observed=sum(size for _,size in pairs)
        enough = observed and len(values)*5 >= required*4 and observed*5 >= eligible_chapters[key]*4
        average=sum(row["grade"]*size for row,size in pairs)/observed if enough else None
        points=round(weight*average/10,2) if average is not None else None
        dimensions.append((values[0] if values else {}) | {"id":key,"label":labels[key]["名称"],"max":weight,"points":points,
                           "grade":round(average,3) if average is not None else None,
                           "reviewed_batches":len(values),"required_batches":required,
                           "reviewed_chapters":observed,"eligible_chapters":eligible_chapters[key],
                           "unverified_windows":[{"start":b["chapters"][0],"reason":b["rating_notes"][key]}
                                                 for b in batches if key in (b.get("rating_notes") or {})],
                           "evidence":values[:3]})
    core = {"pace","character"} | ({"ending"} if scope["complete"] else set())
    score=scoring.editorial_totals(dimensions, required_dimensions=core)
    written = written_prefix_chapters(project)
    issues=local_issues(dict(project, chapters=written))+[issue for batch in batches for issue in batch["issues"]]
    issues.sort(key=lambda issue:({"blocking":0,"risk":1,"warning":2}.get(issue["severity"],3),issue["chapter"]))
    stale = set(plot.stale_chapters(project, len(written)))
    accepted = sum(c["number"] not in stale and bool(plot.body_receipt(c)) for c in written)
    coverage=sorted([row for batch in batches for row in batch["coverage"]],key=lambda x:x["chapter"])
    evidence_count=sum(bool(row.get("quote") or row.get("beat_range")) for row in coverage)
    unverified_issues=sum(batch.get("unverified_issue_count",0) for batch in batches)
    report=f"已逐批提交全部 {len(coverage)} 章完整正文并收到阅读记录。共 {len(batches)} 批。"
    if evidence_count<len(coverage):
        report+=f"其中 {len(coverage)-evidence_count} 章的阅读记录缺少可定位原文，仍待核实。"
    return scoring.finalize({"version":VERSION,"report_evidence_version":REPORT_EVIDENCE_VERSION,
            "assessment_basis":assessment_basis(project),"fingerprint":manuscript_basis(project),"scope":"full","score":score,
            "retention":retention.merge([b.get("retention") for b in batches]),
            "status":("needs_revision" if any(r["severity"]=="blocking" for r in issues) else
                      "needs_verification" if any(r["severity"]=="risk" for r in issues) or score["total"] is None
                      or evidence_count<len(coverage) else "passed"),
            "report":report, **material_disclosure(scope), "window_ranges":[[b["chapters"][0],b["chapters"][-1]] for b in batches],
            "chapters":len(coverage),"batch_count":len(batches),"issues":issues,
            "chapter_bodies":review_chapter_bodies(written),
            "continuity_receipts":accepted,"unverified_count":len(coverage)-evidence_count+unverified_issues,
            "unverified_issue_count":unverified_issues,"cited_chapters":sum(bool(row.get("quote")) for row in coverage),"coverage":coverage}, "full")

def _council_review(project, batches, ask):
    chapters = written_prefix_chapters(project)
    candidates = evidence_ids.continuity_pairs(chapters)+[row for batch in batches for row in batch.get("suspicions",[])]
    pairs = []
    anchors = defaultdict(list)
    for row in candidates:
        a,b = row.get("left_chapter"),row.get("right_chapter")
        if type(a) is int and type(b) is int and 1<=a<b<=len(chapters) and (a,b) not in pairs:
            pairs.append((a,b))
            for n,field in ((a,"left_anchor"),(b,"right_anchor")):
                term = row.get(field)
                if isinstance(term,str) and 4 <= len(term.strip()) <= 240:
                    anchors[n].append(term.strip())
    selected = {n for pair in pairs[:4] for n in pair}
    beats = [beat for batch in batches for beat in batch.get("arc_beats", [])]
    # A window cannot usually nominate the matching passage in another window.
    # Offer verifiable beat excerpts to the council even when no pair was nominated.
    beat_refs = list(dict.fromkeys(beat["evidence_ref"] for beat in beats if beat.get("evidence_ref")))
    if len(beat_refs) > 24:
        beat_refs = [beat_refs[round(i * (len(beat_refs)-1) / 23)] for i in range(24)]
    # A beat can cite the start of its span and leave the actual payoff at its end.
    # Include the boundary prose of each sampled window for the council to check.
    selected_windows = batches if len(batches) <= 6 else [batches[round(i*(len(batches)-1)/5)] for i in range(6)]
    for batch in selected_windows:
        first,last = batch["chapters"][0],batch["chapters"][-1]
        beat_refs.extend((f"C{first}.B1", next(reversed(_original_references(chapters[last-1])))))
    excerpts = {}
    by_chapter = defaultdict(list)
    for ref in dict.fromkeys(beat_refs):
        canonical = retention.canonical_ref(ref)
        if not canonical:
            continue
        number = int(canonical.split(".")[0][1:])
        if 1 <= number <= len(chapters):
            quote = _original_references(chapters[number-1]).get(canonical)
            if quote:
                excerpts[canonical] = quote
                by_chapter[number].append(quote)
    targeted = {}
    for n in sorted(selected):
        body = chapters[n-1]["body"]
        if len(body) <= 3000:
            samples = [body]
        else:
            middle = (len(body)-1000)//2
            samples = [body[:1000],body[middle:middle+1000],body[-1000:]]
            for term in anchors[n][:2]:
                at = body.find(term)
                if at >= 0 and not any(term in chunk for chunk in samples):
                    samples.append(body[max(at-120,0):at+len(term)+120])
        targeted[str(n)] = samples
        by_chapter[n].extend(samples)
    window_of = {n:i for i,batch in enumerate(batches) for n in batch["chapters"]}
    material = {"适用范围":material_disclosure(editorial_scope(project))["applicability"],
                "适用赛道":profiles.review_context(project),"全书节拍":beats,
                "留存曲线":[None if b["retention"].get("score_unverified") else b["retention"]["read_on"] for b in batches],
                "分窗总评":[b["report"] for b in batches],"疑点":candidates[:12],
                "定向复核原文":targeted, "抽选节拍原文":excerpts}
    shape={"report":"全书合议","issues":[{"chapter":1,"quote":"原句","related_chapter":2,
            "related_quote":"第二处原句","category":"continuity / pace / character","reason":"矛盾与读者影响","fix":"具体改法"}],
           "arc_findings":[{"kind":"payoff / progression / repetition","chapter":1,"quote":"前文原句",
                            "related_chapter":2,"related_quote":"后文原句","change":"比较两处选择、信息、关系或筹码有何变化",
                            "reader_effect":"读者期待如何被延续、兑现或消耗"}]}
    value = ask(("【跨窗终审合议】沿同一承诺核对铺设、阶段进展与兑现，给正反两方面的跨窗原文。"
                 "反复场景若逐步改变信息、筹码、关系或主角选择，按progression记录；若重置到原处，说明重复及可合并处。"
                 "尚未到期的长线转为待观察。留存低谷应查对应章节与后续回升。数值、亲密度等只按适用赛道核实。"
                 "同一人物的姓名、亲属、替身、死亡与后续出场需核对。区分假身份和谎言、正副本、临时任命与正式授职；"
                 "证据不够或中间章节可能解释的差异只写入待核实总评。issues以真正需改的章节及其原句为主，关联章仅为旁证。"
                 "arc_findings每项引用按先后顺序的两处原句。issues中的连续性硬矛盾归continuity，重复或通胀按pace/character给出改法。"
                 +evidence_ids.CONTINUITY_REVIEW,
                 material,shape,3800))
    if not isinstance(value,dict) or not isinstance(value.get("report"),str) or not value["report"].strip():
        raise Problem("跨窗终审未返回总评。")
    raw = value.get("issues", [])
    if not isinstance(raw, list):
        raise Problem("跨窗终审的 issues 必须是数组，无问题时返回空数组。")
    def passages(row):
        if not isinstance(row,dict):
            return None
        a,b=row.get("chapter"),row.get("related_chapter")
        if type(a) is not int or type(b) is not int or a == b or a not in by_chapter or b not in by_chapter:
            return None
        nominated = (a,b) in pairs[:4] or (b,a) in pairs[:4]
        if not nominated and window_of[a] == window_of[b]:
            return None
        q = next((q for text in by_chapter[a] if (q := _original_quote(text,row.get("quote")))), "")
        # Assignment expressions in a generator bind in the enclosing scope.
        # Never overwrite the first chapter's verified passage with the second.
        other = next((r for text in by_chapter[b] if (r := _original_quote(text,row.get("related_quote")))), "")
        if q and other:
            return {"chapter":a,"quote":q,"related":[{"chapter":b,"quote":other}]}

    issues=[]
    for row in raw[:12]:
        if not (evidence := passages(row)):
            continue
        a,b = row["chapter"],row["related_chapter"]
        key = row.get("category","continuity" if (a,b) in pairs[:4] or (b,a) in pairs[:4] else "")
        if key in ("continuity","character","pace") and all(isinstance(row.get(k),str) and row[k].strip() for k in ("reason","fix")):
            issue=evidence | {"severity":"blocking" if key=="continuity" else "warning",
                              "category":key,"reason":row["reason"][:600],"fix":row["fix"][:400]}
            issues.append(evidence_ids.weigh_continuity_evidence(issue,{n:chapters[n-1]["body"] for n in (a,b)}))
    findings=[]
    for row in (value.get("arc_findings") if isinstance(value.get("arc_findings"),list) else [])[:12]:
        if not (evidence := passages(row)) or row["chapter"] >= row["related_chapter"]:
            continue
        if (row.get("kind") in ("payoff","progression","repetition")
                and all(isinstance(row.get(k),str) and row[k].strip() for k in ("change","reader_effect"))):
            findings.append(evidence | {"kind":row["kind"],"change":row["change"][:450],"reader_effect":row["reader_effect"][:300]})
    return value["report"].strip()[:3000],issues,findings


def synthesize(project, batches, ask):
    summary,issues,_ = _council_review(project,batches,ask)
    return summary,issues


def _correct_rating_scale(batch,ask):
    """One small clarification of out-of-range grades, only on verified excerpts."""
    evidence={k:v for k,v in (batch.get("scale_evidence") or {}).items()
              if k in batch.get("required",()) and k not in batch["ratings"] and k in RUBRIC}
    if not evidence:
        return False
    task=("【通读评分量纲复核】上一轮的 grade 缺失或越界。只依据本窗已核验引文及原判断，"
          "按给出的维度标准补交 0 到 10 的数字 grade 和具体理由 reason，无法核对则省略。"
          "仅返回 ratings，不改引文、章节及其他评分。")
    request=(task,{"维度标准":{k:RUBRIC[k][2] for k in evidence},"待核实依据":evidence},
             {"ratings":[{"dimension":"原维度ID","grade":"0到10的数字","reason":"依据该处原句的具体判断"}]},1800)
    try:
        result=ask(request)
    except JSONDecodeError:
        return False
    rows=result.get("ratings") if isinstance(result,dict) else None
    if not isinstance(rows,list) or len(rows)>len(evidence):
        return False
    changed=False
    for k,source in evidence.items():
        candidates=[row for row in rows if isinstance(row,dict) and row.get("dimension")==k]
        if len(candidates)!=1:
            continue
        row=candidates[0]
        grade,reason=row.get("grade"),row.get("reason")
        if (type(grade) not in (int,float) or not 0<=grade<=10
                or not isinstance(reason,str) or not reason.strip()
                or any(row[field]!=source[field] for field in ("chapter","quote") if field in row)):
            continue
        batch["ratings"][k]=source | {"grade":grade,"reason":reason.strip()[:550],"scale_rechecked":True}
        batch["rating_notes"].pop(k,None)
        changed=True
    return changed


def run_windows(project, spec, ask, checkpoint):
    """The coordinator alone changes window boundaries, receipts and durable progress."""
    chapters = written_prefix_chapters(project)
    identity = [VERSION, "window-layout", spec["tier"], spec["max_chars"], spec["max_chapters"], len(chapters)]
    old = project.get("review_window_basis") or []
    windows = project.get("review_windows") or []
    compatible = len(old) == len(identity) and old[0] == VERSION and old[2:] == identity[2:]
    if (len(old) == len(identity) and old[:1] == identity[:1] and old[2:5] == identity[2:5]
            and windows and windows[0][0] == 1 and windows[-1][1] == old[-1] < len(chapters)
            and all(a <= b for a,b in windows)
            and all(left[1]+1 == right[0] for left,right in zip(windows,windows[1:]))):
        offset = old[-1]
        tail = window_plan(dict(project, chapters=chapters[offset:]), spec)
        windows = [*windows, *((a+offset,b+offset) for a,b in tail)]
        compatible = True
    if not (compatible and windows and windows[0][0] == 1 and windows[-1][1] == len(chapters)
            and all(a <= b for a, b in windows)
            and all(left[1] + 1 == right[0] for left, right in zip(windows, windows[1:]))):
        windows = window_plan(project, spec)
    # The window content and boundary context are independently validated by
    # receipt(). Keep settled ranges, including ranges split after a timeout.
    project.update(review_window_basis=identity, review_windows=windows)
    project.setdefault("full_submission_batches", {})
    if not ranges(project):
        raise Problem("请先写完第一章正文。")
    pending = []
    basis = assessment_basis(project)
    for a in starts(project):
        item = receipt(project,a)
        # Only a user-initiated re-read can spend a call on a scale correction.
        # With any other evidence gap we need the normal whole-window re-read.
        missing = set(item["required"]) - set(item["ratings"]) if item and item.get("required") else set()
        if (missing and missing.issubset(item.get("scale_evidence") or {})
                and not _needs_read(dict(item,required=[]))):
            if _correct_rating_scale(item,ask):
                project["full_submission_batches"][str(a)] = item
                checkpoint(project)
        elif _needs_read(item):
            pending.append(a)
        else:
            project["full_submission_batches"][str(a)] = dict(item,basis=batch_basis(project,a),assessment_basis=basis)
    active_starts = {str(a) for a in starts(project)}
    project["full_submission_batches"] = {k: v for k, v in project["full_submission_batches"].items()
                                          if k in active_starts}
    checkpoint(project)
    def scan(snapshot, start):
        request = prompt(snapshot,start)
        try:
            value = ask(request)
        except JSONDecodeError:
            if snapshot.get("work_type") == "short_story":
                raise
            value = None
        try:
            fresh = validate(snapshot,start,value,request[1])
        except Problem as exc:
            if snapshot.get("work_type") == "short_story":
                raise
            task, material, shape, limit = request
            last = material["本批完整正文"][-1]["章"]
            correction = (f"上一次输出无法核验：{exc}。本窗是第{start}–{last}章。"
                          "重交一个 JSON 对象，arc_beats 的整数区间按顺序首尾连续覆盖本窗。"
                          "每段的 evidence_ref 只能用该段内正文已有的 C章号.B编号。"
                          "同时重新填写 ratings、issues、retention 和总评。")
            value = ask((task, material | {"本窗输出更正": correction}, shape, limit))
            fresh = validate(snapshot,start,value,material)
        previous = receipt(snapshot,start)
        if previous and snapshot.get("work_type") != "short_story":
            # Both receipts were checked against the identical manuscript and rubric.
            # A second partial answer must not erase a grade already backed by prose.
            fresh["ratings"] = previous["ratings"] | fresh["ratings"]
            fresh["rating_notes"] = {k:v for k,v in fresh["rating_notes"].items() if k not in fresh["ratings"]}
            old_reader = previous.get("retention") or {}
            if (not value.get("retention") and old_reader.get("score_unverified") is False
                    and (old_reader.get("read_on") or {}).get("score") is not None):
                fresh["retention"] = old_reader
        fresh["prefix_basis"] = prefix_basis(snapshot,start)
        return fresh

    with ThreadPoolExecutor(max_workers=spec["concurrency"]) as pool:
        active={}
        tried=set()
        while pending or active:
            while pending and len(active)<spec["concurrency"]:
                a=pending.pop(0)
                snapshot=dict(project,review_windows=list(ranges(project)))
                tried.add(next((l,r) for l,r in ranges(snapshot) if l==a))
                active[pool.submit(scan,snapshot,a)]=a
            done,_=wait(active,return_when=FIRST_COMPLETED)
            for future in done:
                a=active.pop(future)
                try:
                    batch=future.result()
                except (Problem,TimeoutError,OSError) as exc:
                    b=next(r for l,r in ranges(project) if l==a)
                    if a==b or not re.search(r"\b(?:413|502|504|524)\b|超时|断流|数据流中断|context.length|timed? ?out|premature close",str(exc),re.I) or "取消" in str(exc):
                        raise
                    mid=(a+b)//2
                    windows=[]
                    for l,r in ranges(project):
                        if l==a or l in pending and r-l>mid-a:
                            while l<=r:
                                end=min(r,l+mid-a)
                                windows.append((l,end))
                                l=end+1
                        else:
                            windows.append((l,r))
                    project["review_windows"]=windows
                    pending=[l for l,r in windows if l not in active.values() and (l,r) not in tried
                             and _needs_read(receipt(project,l))]
                else:
                    project["full_submission_batches"][str(a)]=batch
                checkpoint(project)
    report=finish(project)
    if report["scope"] == SHORT_EVIDENCE_SCOPE:
        return report
    batches=[receipt(project,a) for a in starts(project)]
    if len(batches)>1:
        summary,issues,findings=_council_review(project,batches,ask)
        report["arc_findings"]=findings
        report["report"]=summary
        report["issues"].extend(issues)
        if any(i["severity"]=="blocking" for i in issues):
            report["status"]="needs_revision"
    elif batches[0]["report"]:
        report["report"]=batches[0]["report"]
    return evidence_ids.identify_report(project, report)
