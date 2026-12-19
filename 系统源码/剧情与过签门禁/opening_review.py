"""Opening editorial scoring shared by the one-click task and manual blind read."""
import review_evidence as evidence_ids
import assessment_scores as scoring
import editorial_profiles as profiles
import retention
import plot_integrity as plot
from review_scope import editorial_scope, material_disclosure, optional_tail_issue, TAIL_SUGGESTION
from story_state import canon_context

TASK = ("模拟目标读者第一次在番茄打开本书。读完第一屏，具体说出我开始关心谁、想知道什么；"
        "沿正文追踪这份期待在哪个动作、发现、决定或关系变化中得到回应，还有什么值得翻页。"
        "观察从设定说明进入现场要等多久，人物为何在意眼前的事；日常细节、信息变化、情绪余味都可以构成兑现。"
        "按作品实际承诺判断拖沓、强行煽情、重复爽点或跳读，指出读者从哪句开始失去兴趣。群像、慢热、推理与多视角都可成立。"
        "只用已给的正文判断故事；有投稿简介时核对承诺，缺简介或总纲时不扣正文分。"
        "最多列六个问题。每条列章节、原文编号、读者受影响的原因以及作者可以立即执行的一项修改。"
        "如需核实跨章问题，每个相关章给逐字原句。只有原文证实的严重矛盾、严重承诺落空或适用毒点才标 blocking。"
        "其余可选优化标 warning；无实证的问题留待核实；可保留的有效铺垫请说明它推进了什么。"
        +evidence_ids.CONTINUITY_REVIEW+profiles.FANQIE_REJECTION_REVIEW+profiles.FANQIE_SERIAL_REVIEW+scoring.PROMPT)
ISSUE = {"chapter":1,"severity":"blocking / warning","poison":"适用毒点编号或空","range":[1,1],
         "range_evidence":[{"chapter":1,"quote":"涉及区间时提供实际原句"}],"quote_ref":"B1","reason":"这句具体发生了什么",
         "reader_effect":"这个位置让我期待、困惑或失去耐心的原因","fix":"在所引位置改哪个动作、信息或句子，保留什么",
         "kind":"story / wording（只改引文中的措辞或标点） / missing_ending_beat"}
SERIAL_SAMPLE_CHAPTERS = 10
QUICK_SAMPLE_CHAPTERS = 3
RATINGS_REPAIR = "补评开篇中尚未有可核实分数的维度。"


def has_current_assessment(project, sample_size=None):
    from book_editor import current_opening_review

    report=current_opening_review(project, sample_size=sample_size)
    score = report.get("score") or {}
    return score.get("version") == scoring.VERSION and score.get("editorial_score") is not None


def prompt(project, *, sample_size=None):
    from book_editor import opening_sample
    from workbench import Problem

    sample=opening_sample(project, sample_size=sample_size)
    if not sample:
        if sample_size:
            raise Problem(f"请先连续写完前 {sample_size} 章再做开篇评估。")
        raise Problem("请先写完开篇章节再做读者盲测。")
    reading=dict(project,chapters=project["chapters"][:len(sample)],is_completed=False)
    profile=profiles.review_context(reading)
    material={"评分量表":scoring.material("opening", profile)}
    blurb = profiles.submission_blurb(project)
    material["书名"]=project["title"]
    material["题材"]=project.get("genre", "")
    if blurb:
        material["简介"]=blurb
    else:
        material["定位核验"]="未提供投稿简介。用书名与已读正文判断作品承诺；另写可编辑简介草案，只用正文可见事实。"
    material["读者定位"]=profile
    material.update(canon_context(project))
    task=TASK
    material["黄金三章核验"] = ("按实际给出的章节追踪第一屏的兴趣、人物当下想要什么、随后有何改变。"
        "分别找出让我愿意翻页的动作、已经得到的情绪回报，以及使期待落空的段落；写清下一章我在等谁做什么。")
    if sample_size==SERIAL_SAMPLE_CHAPTERS:
        task += ("\n本次读完给出的前十章，定位第4–10章兑现、变化或重复等待的场景；比较前三章之后的追读理由。")
    elif sample_size==QUICK_SAMPLE_CHAPTERS:
        task += ("\n本次只评连续的前三章，判断开篇期待、首次卖点兑现与第三章后的追读理由。"
                 "引用和修订意见只使用这三章正文。")
    material["题材专项核验"]=profiles.review_matrix(reading)
    material["适用毒点编号"]=profiles.poison_checks(reading)
    if "lost_spotlight" in material["适用毒点编号"]:
        material["关键破局核验"] = ("判定 lost_spotlight 前，读完该场冲突的起因、决定和结果。"
            "核对谁提出并推动了有效选择，谁只履行自己的权限或配合。主角主动取得的盟友配合仍计入主角行动。"
            "如需判为阻断，主引文和 range_evidence 必须提供同章两处不重叠原句，交代主角处置和他人代劳的因果。")
    material["简介钩子"]=profiles.blurb_hook(project)
    material["读者留存视角要求"] = retention.request_material(f"连续前 {len(sample)} 章")
    material["开篇"]=[row | {"原文编号":plot.evidence_spans(row["正文"])} for row in sample]
    return task+"\n"+TAIL_SUGGESTION+"\n"+retention.TASK,material,{"report":"卖点、追读理由和可能跳读处",
                          "issues":[ISSUE | {"category":" / ".join(evidence_ids.CATEGORIES)}],"ratings":[scoring.SHAPE],"retention":retention.SHAPE,
                          "blurb_suggestion":profiles.BLURB_GUIDANCE if not blurb else "已有简介，留空"},6000


def _has_spotlight_witness(row, body, quote):
    witnesses = row.get("range_evidence")
    if not isinstance(witnesses, list):
        return False
    anchor = body.find(quote)
    for item in witnesses:
        if not isinstance(item, dict) or item.get("chapter") != row["chapter"] or not isinstance(item.get("quote"), str):
            continue
        other = item["quote"].strip()
        position = body.find(other)
        if (4 <= len(other) <= 240 and position >= 0
                and (position + len(other) <= anchor or position >= anchor + len(quote))):
            return True
    return False


def findings(rows, material, project=None):
    from workbench import Problem

    if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows[:6]):
        raise Problem("盲测报告 JSON 字段 issues 必须是问题对象数组，无问题请返回空数组。")
    spans={row["章"]:row["原文编号"] for row in material["开篇"]}
    bodies={row["章"]:row["正文"] for row in material["开篇"]}
    issues,unresolved=[],[]
    for row in rows[:6]:
        if missing := optional_tail_issue(row, bodies):
            issues.append(missing)
            continue
        number=row.get("chapter")
        quote=retention.source_quote(row,spans)
        reason,fix=row.get("reason"),row.get("fix")
        if row.get("kind")=="missing_ending_beat" or not quote or not isinstance(reason,str) or not 1<=len(reason.strip())<=800:
            unresolved.append(row | {"chapter":number,"severity":"advisory","quote":"","quote_verified":False})
            continue
        raw_sev = str(row.get("severity") or "").strip().lower()
        sev = "blocking" if raw_sev in {"blocking", "hard", "critical", "severe", "硬伤"} else "warning"
        if project is not None and row.get("poison"):
            sev="blocking" if profiles.verified_poison(project,row,min(spans),max(spans),sources=bodies) else "warning"
            if sev == "blocking" and row["poison"] == "lost_spotlight" and not _has_spotlight_witness(row, bodies[number], quote):
                sev = "warning"
        issue={"chapter":number,"severity":sev,"category":row.get("category") if row.get("category") in evidence_ids.CATEGORIES else "opening","quote":quote,"quote_verified":True,"reason":reason.strip()}
        if isinstance(row.get("range_evidence"),list):
            related=[]
            for entry in row["range_evidence"][:10]:
                if not isinstance(entry,dict):
                    continue
                n,q=entry.get("chapter"),entry.get("quote")
                if (type(n) is int and isinstance(q,str) and 4<=len(q.strip())<=240 and q.strip() in bodies.get(n,"")
                        and (n!=number or q.strip() not in quote)):
                    related.append({"chapter":n,"quote":q.strip()})
            if related:
                issue["related"]=related
        if not row.get("poison"):
            issue=evidence_ids.weigh_continuity_evidence(issue,bodies)
        if isinstance(row.get("reader_effect"), str) and row["reader_effect"].strip():
            issue["reader_effect"]=row["reader_effect"].strip()[:300]
        if row.get("kind")=="wording":
            issue["kind"]="wording"
        if isinstance(fix,str) and fix.strip():
            issue["fix"]=fix.strip()[:400]
        if issue not in issues:
            issues.append(issue)
    return issues,unresolved


def validate(project, result, material, *, sample_size=None):
    from book_editor import opening_fingerprint, review_chapter_bodies, stored_opening_review
    from workbench import Problem, count, required_str

    invalid = []
    if not isinstance(result, dict):
        raise Problem("开篇评估 JSON 字段 json 必须是单个对象。")
    report = result.get("report")
    if not isinstance(report, str) or not report.strip() or len(report) > 3500:
        invalid.append("report（1至3500字的文字）")
    if not isinstance(result.get("issues"), list) or any(not isinstance(row, dict) for row in result["issues"][:6]):
        invalid.append("issues（问题对象数组）")
    if result.get("ratings") is not None and not isinstance(result["ratings"], list):
        invalid.append("ratings（评分数组）")
    if result.get("retention") is not None and not isinstance(result["retention"], dict):
        invalid.append("retention（读者反馈对象）")
    if invalid:
        raise Problem("开篇评估 JSON 字段无效，请修正 " + "、".join(invalid) + "。")
    sampled = project["chapters"][:len(material["开篇"])]
    reading=dict(project,chapters=sampled,is_completed=False)
    issues,unresolved=findings(result.get("issues"),material,reading)
    spans={row["章"]:row["原文编号"] for row in material["开篇"]}
    profile=profiles.review_context(reading)
    review={"report":required_str(result,"report",3500),"issues":issues,
            "score":scoring.score("opening",result.get("ratings"),spans,profile=profile),
            "unverified_count":len(unresolved),"suggestions":unresolved,
            "fingerprint":opening_fingerprint(project, sample_size=sample_size),
            "chapter_bodies":review_chapter_bodies(sampled)}
    review.update(material_disclosure(editorial_scope(reading)))
    review["applicability"]["ending_basis"]="只读开篇样本，完本收束不在本次核验范围。"
    draft=result.get("blurb_suggestion")
    if not material.get("简介") and isinstance(draft,str) and draft.strip():
        review["blurb_suggestion"]=profiles.limit_generated_blurb(draft, project)
    scope = f"opening{sample_size or 3}"
    review["retention"] = (retention.clean(result.get("retention"), scope=scope, spans=spans, commercial=True)
                           or retention.fallback(review, issues, scope=scope))
    if sample_size:
        review.update(sample_chapters=sample_size, sample_words=sum(count(row["正文"]) for row in material["开篇"]))
    former=stored_opening_review(project,sample_size or QUICK_SAMPLE_CHAPTERS)
    old=former.get("score") or {}
    if (not project.get("review_stage") and old.get("version") == scoring.VERSION
            and former.get("fingerprint") == review["fingerprint"]
            and former.get("sample_chapters") == sample_size and review["score"]["missing_dimensions"]):
        previous = [row | {"dimension": row.get("id")} for row in (old.get("dimensions") or ()) if isinstance(row, dict)]
        supplement = scoring.score("opening", previous, spans)
        merged = scoring.fill_missing_score("opening", review["score"], supplement)
        if merged is not review["score"]:
            review["reused_rating_dimensions"] = [key for key in review["score"]["missing_dimensions"]
                                                   if key not in merged["missing_dimensions"]]
            review["score"] = merged
    if (old.get("version")==scoring.VERSION and old.get("total") is not None
            and former.get("sample_chapters")==sample_size):
        if former.get("fingerprint")!=review["fingerprint"]:
            review["prior_total"]=old["total"]
        elif former.get("prior_total") is not None:
            review["prior_total"]=former["prior_total"]
    return evidence_ids.identify_report(project, scoring.finalize(review, "opening"))


def missing_ratings_prompt(review, material):
    missing = (review.get("score") or {}).get("missing_dimensions")
    if not missing:
        return None
    task = (RATINGS_REPAIR + "只输出一个 JSON 对象，ratings 字段的值为数组。"
            "逐项写出量表里的英文 dimension ID、0–10 的数值 grade、整数 chapter、"
            "该章准确的单个 quote_ref（如 B1）和具体 reason。只用下列原文，证据不足的可以省略。"
            + profiles.FANQIE_REJECTION_REVIEW + profiles.FANQIE_SERIAL_REVIEW)
    data = scoring.rating_repair_material(
        material, missing, "开篇", ("评分量表", "书名", "题材", "简介", "读者定位", "简介钩子"),
        {"章": None, "章名": "", "原文编号": None},
    )
    return task, data, {"ratings": [scoring.SHAPE]}, 3000


def merge_ratings(review, result, material):
    source = {row["章"]: row["原文编号"] for row in material["开篇"]}
    supplement = scoring.score("opening", result.get("ratings"), source)
    return scoring.merge_review_score(review, "opening", supplement)
