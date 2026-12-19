"""Check recent story progress and the next serial batch's outlines before writing."""

import re

import narrative_gate as narrative
import plot_integrity as plot
import serial_pacing
from creative_direction import SERIAL_OUTLINE_LENGTH
from editorial_profiles import LONG_CHAPTER_OUTLINE_MIN_GUIDANCE, fanqie_serial_beats


ACTION = "serial_stage_review"
MARKER = "【连载阶段检查】"
REVIEW_INTERVAL = 8
CAPACITY_SHAPE = {
    "required_events": ["逐项写明本章必须在正文实际发生的关键行动或结果（最多三项）"],
    "essential_scenes": ["为同一主冲突服务的场景，各写一句目的（最多两场）"],
}
HANDOFF_LABEL="【后续承接（本章不展开）】"


def repeated_title_actions(chapters):
    """Count each verb at most once per heading in the rolling ten-title window."""
    actions={}
    for row in chapters[-9:]:
        for word in dict.fromkeys(re.findall(r"[煮炖炒熬炼熔斩破夺追救抢撕揭逼嫁娶闯煎烹蒸]",row.get("title",""))):
            actions.setdefault(word,[]).append(row["number"])
    return {k:v for k,v in actions.items() if len(v)>=2}


def outline_handoff(outline):
    match=re.search(r"(?:^|\n)\s*【?后续承接[（(]本章不展开[）)]】?\s*[：:]?\s*([^\n]+)",outline)
    return match[1].strip() if match else ""


def outline_overloaded(row):
    events, scenes = row.get("required_events"), row.get("essential_scenes")
    return (isinstance(events,list) and len(events)>3 or isinstance(scenes,list) and len(scenes)>2
            or type(scenes) is int and scenes>2
            or type(row.get("core_conflicts")) is int and row["core_conflicts"]>1)


def editable_outline(project, chapter):
    artifact=project.get("chapter_artifact") or {}
    return (not chapter["body"].strip() and chapter.get("status")!="final"
            and (chapter.get("publication") or {}).get("state")!="published"
            and not chapter.get("outline_locked") and not chapter.get("author_locked")
            and not chapter.get("split_outline") and not (chapter.get("proposed_edit") or {}).get("body")
            and not (chapter.get("plot_rejected") or {}).get("body")
            and not (artifact.get("chapter_uid")==chapter["uid"] and artifact.get("candidate"))
            and chapter.get("serial_generated_outline")==plot.sig(chapter["outline"]))


def needs_capacity_review(project, chapter):
    if not editable_outline(project,chapter):
        return False
    signature=plot.sig(chapter["outline"])
    return (chapter.get("serial_capacity_checked")!=signature
            and (chapter.get("serial_capacity_overload")==signature
                 or sum(not c.isspace() for c in chapter["outline"])>650))


def material(project, end):
    # The queue places this step after creating the batch's at most two outlines.
    slots = [c for c in project["chapters"][max(0, end-2):end] if not c["body"].strip()]
    start = slots[0]["number"] if slots else end
    options = [{"chapter": c["number"], "uid": c["uid"], "title": c["title"], "outline": c["outline"],
                "editable": editable_outline(project,c)}
               for c in slots]
    capacity=[c["number"] for c in slots if needs_capacity_review(project,c)]
    required=[c["number"] for c in slots if c["number"] in capacity
              and c.get("serial_capacity_overload")==plot.sig(c["outline"])]
    capacity_signals=["核对单章情节容量，优先保留一条主冲突和当章结果"] if capacity else []
    data = {"待写章纲": options, "检查线索": capacity_signals, "已验收进展": {},
            "待核对容量": capacity, "必须调整容量": required}
    if capacity:
        outline=project.get("master_outline") or {}
        data.update({"主线方向":outline.get("throughline","")[:2200],
                     "相关卷纲":related_volumes(project, start, end),
                     "上一章结尾原文":project["chapters"][start-2]["body"][-900:] if start>1 else "",
                     "作者全书要求":project.get("prose_rules") or {},
                     "作者本章要求":{c["number"]:c.get("prose_rules") or {} for c in slots}})
    through = start - 1
    volumes = related_volumes(project, max(1, through), end)
    milestones = [row for row in narrative.contract(project).get("milestones", [])
                  if start <= row["chapter"] <= end and serial_pacing.locked_milestone(row)]
    by_number = {row["chapter"]:row for row in options}
    unmatched = [row for row in milestones if row["chapter"] in by_number
                 and row.get("description") and row["description"] not in by_number[row["chapter"]]["outline"]]
    if unmatched:
        data["检查线索"] = capacity_signals + ["本批硬节点在对应章纲未找到兑现依据"]
        data["本批必须完成的节点"] = unmatched
        data["未匹配硬节点"] = [row["chapter"] for row in unmatched]
    if not slots or through < 1:
        return data
    _, _, threads, summaries = plot.ledger(project, through)
    if not summaries or summaries[-1]["chapter"] != through:
        return data
    recent = summaries[-REVIEW_INTERVAL:]
    due = [row for row in threads if row.get("tier") in {"volume", "book"}
           and row.get("status") != "resolved" and 0 < row.get("due", 0) <= through]
    last_three = [plot.canonical_plot_function(row["plot_functions"][0]) if row["plot_functions"] else ""
                  for row in recent[-3:]]
    previous = project["chapters"][through-1].get("plot_audit") or {}
    repeat = len(last_three) == 3 and last_three[0] and len(set(last_three)) == 1
    signals = data["检查线索"] + [label for check, label in (
        (bool(due), "长线伏笔已逾期，账本尚无兑现"),
        (repeat, "连续三章主要剧情功能相同，待核实是否停滞"),
        ((previous.get("pair_pacing") or {}).get("grade") == "stalled", "上一批两章存在尚未改善的衔接或重复问题"),
    ) if check]
    if not signals:
        return data
    outline = project.get("master_outline") or {}
    return data | {"检查线索": signals, "已验收进展": {f"C{row['chapter']}": {
            "摘要": row["summary"][:320], "因果进展": row["progress"][:320], "剧情功能": row["plot_functions"]}
            for row in recent},
        "上一章结尾原文": project["chapters"][through-1]["body"][-900:],
        "主线方向": outline.get("throughline", "")[:2200],
        "相关卷纲": volumes,
        "本批必须完成的节点": milestones,
        "已到期和近期到期的伏笔": sorted(due,key=lambda row:abs(row["due"]-through))[:10],
        "作者全书要求": project.get("prose_rules") or {},
        "作者本章要求": {c["number"]: c.get("prose_rules") or {} for c in slots}}


def related_volumes(project, start, end):
    if serial_pacing.running(project):
        return [dict(row) for row in serial_pacing.volumes(project)
                if row in (serial_pacing.volume_at(project, start), serial_pacing.volume_at(project, end))]
    return [dict(row) for row in serial_pacing.volumes(project) if row["start"] <= end and row["end"] >= start]


def pacing_prompt(project, number):
    allowed, words = serial_pacing.eligibility(project, number)
    layout = project.get("master_outline") or {}
    recent = project["chapters"][max(0, number - REVIEW_INTERVAL):number]
    data = {"章号": number, "允许的收束信号": allowed, "已写总字数": words,
            "预估总字数": project["goal"], "完结字数线": serial_pacing.word_floor(project),
            "总纲主线": layout.get("throughline", ""), "约定结局": layout.get("ending", ""),
            "当前卷纲": serial_pacing.volume_at(project, number),
            "近期正文进展": [{"章": c["number"], "摘要": plot.effective_chapter_summary(c)[:320],
                            "结尾": c["body"][-540:]} for c in recent[:-1]],
            "本章正文": recent[-1]["body"], "章纲曾预计本章收束": bool(recent[-1].get("pacing_close_candidate"))}
    return (MARKER + "根据已保存正文判断当前卷目标是否已经兑现。核对行动、结果和后续仍待处理的因果。"
            "终卷还要核对总纲核心主线、关键关系和必要伏笔的实际收束。",
            data, {"pacing_decision": "continue" + (f" / {allowed}" if allowed else ""),
                   "reason": "具体判断，1至700字",
                   "quote": "收束时逐字引用本章正文的连续原句，6至280字，继续时留空"}, 2200)


PACING_REVIEW_TAIL = (
    "\n【弹性连载 · 收束信号】仅在本章正文已经写出兑现结果时，才可返回资料中允许的收束信号，"
    "同时引用本章足以证明结果已发生的原文。中间卷用 close_volume，终卷主线和结局确实写完才用 finish。"
    "章纲预计收束只作为线索。高潮或结局仍在进行时填 continue，并说清还欠哪一步。"
    "即使到达参考末章，也不要因章次给出收束信号。"
)


def validate_pacing(project, number, value):
    allowed, _ = serial_pacing.eligibility(project, number)
    if not isinstance(value, dict):
        raise ValueError("卷末复核 JSON 字段 pacing_decision 缺失，请返回对象。")
    decision = value.get("pacing_decision")
    reason, quote = value.get("reason"), value.get("quote")
    if decision not in ("continue", "close_volume", "finish"):
        raise ValueError("卷末复核 JSON 字段 pacing_decision 无效，请选择明确的收束信号。")
    if decision != "continue" and decision != allowed:
        options = "continue" + (f" 或 {allowed}" if allowed else "")
        raise ValueError(f"卷末复核 JSON 字段 pacing_decision 超出当前卷次或篇幅权限，只允许 {options}。")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 700:
        raise ValueError("卷末复核 JSON 字段 reason 必须填写1至700字的具体判断。")
    if decision != "continue":
        if not isinstance(quote, str) or not 6 <= len(quote.strip()) <= 280:
            raise ValueError("卷末复核 JSON 字段 quote 需提供6至280字的连续正文证据。")
        if quote.strip() not in project["chapters"][number - 1]["body"]:
            raise ValueError(f"卷末复核 JSON 字段 quote 未命中第{number}章正文证据，请逐字引用本章原句。")
    return {"decision": decision, "reason": reason.strip(), "quote": quote.strip() if decision != "continue" else ""}


def prompt(project, end):
    data=material(project,end)
    targets = [row["chapter"] for row in data["待写章纲"] if row["editable"]]
    refs = list(data["已验收进展"])
    contract = (
        f"本批可改章号为 {targets}，可引用的进展编号为 {refs}。"
        '原纲可用时返回 {"status":"keep","reason":"写明判断","evidence":[],"edits":[]}。'
        "存在疑虑却无充分依据或无可改章节时用 observe，edits 也必须是空数组。"
        "只有实际改写才用 adjust，edits 只列改动项，chapter 是整数章号，outline 是替换后的完整章纲，"
        "不得原样回传、仅换标点或提交修改建议。除所列容量核对外，evidence 至少填一个上述编号。"
    )
    capacity_guidance=(
        "容量核对可直接以待写章纲为依据，不要求引用 C 编号。逐项核对是否有第二条独立冲突，"
        "或需要多场戏才能兑现的问题；同一行动的准备与结果可以合并。必须调整容量所列章节必须提交新章纲。"
        "每章只保留一个主冲突、一个当章兑现的结果、一个章尾承接，最多两个必要场景。"
        "独立冲突移至后续章，后续章在本批且可编辑时同步改它的开场和取舍；否则在章尾用「后续承接（本章不展开）」"
        "标明待写事项或填入 deferred。不得改动已有候选、作者章纲或总纲锁定的兑现节点。给每份新章纲列出必写事件与场景。"
    ) if data["待核对容量"] else ""
    return (MARKER + "根据近期已验收进展和卷纲审核这批待写章纲。检查主线停滞、重复冲突、到期伏笔和卷间衔接。"
            "同类行动不一定重复；扎实的铺垫允许暂缓兑现。不要为了提速跳过前因、提前结局或挪动总纲硬节点。"
            + contract +
            "保留作者章纲、章号、人物选择和已有因果。每章写清行动、成果、局面变化和章尾承接。"
            "两章可以一章铺垫一章兑现，具体时间只有影响因果时才写。不要写正文。"
            + capacity_guidance + SERIAL_OUTLINE_LENGTH + LONG_CHAPTER_OUTLINE_MIN_GUIDANCE
            + "\n" + fanqie_serial_beats(project),
            data,
            {"status": "keep / observe / adjust", "reason": "具体判断或调整理由",
             "evidence": [refs[-1]] if refs else [],
             "edits": [{"chapter": targets[0], "outline": "该章完整的新章纲",
                        "deferred":"留给后续批次的承接，可空"} | CAPACITY_SHAPE] if targets else []}, 3600)


def observe_after_correction(data, error):
    """Only advisory proposals may be discarded. Never waive a required rewrite."""
    if (not error.startswith("阶段检查字段") or data.get("必须调整容量") or data.get("未匹配硬节点")):
        return None
    return validate(data, {"status":"observe", "evidence":[], "edits":[],
                           "reason":f"纠正后仍未得到有效调整，保留原纲继续逐章验收。{error}"}) | {"degraded":True}


def validate(data, value):
    recorded = {"chapters": [row["chapter"] for row in data["待写章纲"]], "signals": data["检查线索"],
                "through": data["待写章纲"][0]["chapter"]-1 if data["待写章纲"] else 0,
                "capacity_checked": data.get("待核对容量",[])}
    if not data["检查线索"]:
        return recorded | {"status": "routine", "reason": "", "evidence": [], "edits": {}}
    if not isinstance(value,dict):
        raise ValueError("阶段检查字段 status 缺失，须返回一个含判定和证据的 JSON 对象。")
    status, reason = value.get("status"), value.get("reason")
    if status not in ("keep", "observe", "adjust"):
        raise ValueError("阶段检查字段 status 无效，请选择 keep、observe 或 adjust。")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 700:
        raise ValueError("阶段检查字段 reason 需填写 1至700 字的判断。")
    refs, edits = value.get("evidence", []), value.get("edits", [])
    if isinstance(refs, str):
        refs = [refs] if refs.strip() else []
    if not isinstance(refs, list) or len(refs) > REVIEW_INTERVAL:
        raise ValueError("阶段检查字段 evidence 须为近期进展编号数组。")
    refs = [ref.strip().upper() if isinstance(ref, str) else "" for ref in refs]
    if any(ref not in data["已验收进展"] for ref in refs):
        raise ValueError(f"阶段检查字段 evidence 只能引用 {list(data['已验收进展'])} 中的编号。")
    if not isinstance(edits, list) or len(edits) > 2:
        raise ValueError("阶段检查字段 edits 须为最多两项的章纲数组。")
    targets = {row["chapter"]: row["outline"] for row in data["待写章纲"] if row["editable"]}
    capacity=set(data.get("待核对容量",[]))
    required=set(data.get("必须调整容量",[]))
    revised = {}
    for row in edits:
        number = row.get("chapter") if isinstance(row, dict) else None
        text = row.get("outline") if isinstance(row, dict) else None
        if isinstance(number, str) and re.fullmatch(r"[0-9]{1,5}",number.strip()):
            number = int(number)
        if type(number) is not int or number not in targets or number in revised:
            raise ValueError(f"阶段检查字段 edits.chapter 仅可选择 {list(targets)}，不得重复或修改作者章纲。")
        if not isinstance(text, str) or not 12 <= len(text.strip()) <= 5000:
            raise ValueError(f"阶段检查字段 edits.outline 需填写第{number}章完整新章纲（12至5000字）。")
        if capacity and outline_overloaded(row):
            raise ValueError(f"阶段检查字段 edits 第{number}章重排后仍计划了过多事件或场景。")
        text=text.strip()
        deferred=row.get("deferred")
        if capacity and isinstance(deferred,str) and deferred.strip() and not outline_handoff(text):
            text+="\n"+HANDOFF_LABEL+deferred.splitlines()[0].strip()[:240]
        revised[number] = text
    changed={n:text for n,text in revised.items() if re.sub(r"\W","",text)!=re.sub(r"\W","",targets[n])}
    if not required.issubset(changed):
        raise ValueError(f"阶段检查字段 edits 必须先重排超出容量的章节 {sorted(required-set(changed))}。")
    if status == "adjust" and not changed:
        raise ValueError("阶段检查字段 edits 未包含实质变化。原纲可用请改为 keep 并返回空数组。")
    if status == "adjust" and not refs and not capacity.intersection(changed):
        raise ValueError(f"阶段检查字段 evidence 缺失，请从 {list(data['已验收进展'])} 中引用进展，依据不足请改为 observe。")
    if status != "adjust" and changed:
        raise ValueError("阶段检查字段 edits 与结论冲突，keep 或 observe 不得改纲。")
    return recorded | {"status": status, "reason": reason.strip(), "evidence": list(dict.fromkeys(refs)),
                       "edits": changed}
