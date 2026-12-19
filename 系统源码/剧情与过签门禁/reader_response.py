"""Evidence-backed narrative payoff checks for a chapter under review."""
import retention
import narrative_gate as narrative
from creative_direction import writing_channel


CRITERIA = {
    "gain":("行动与可见收益","找出主角或阵营掌握的新资源、资格、信息、谈判权或实际优势，指出它如何改变下一步。"),
    "emotion":("选择与情绪结果","找出人物的主动选择、现场回应，以及随之发生的关系、地位、边界或处境变化。"),
    "clue":("发现与行动转向","找出足以改变某个判断或行动的事实、反证或发现，以及人物当场采取的动作。"),
    "change":("行动与实际变化","找出本章主角实际做的事，以及它带来的局势、关系或生活变化。"),
}
SHAPE = {"retention": retention.SHAPE, "grade":"strong / setup / weak / missing / unverified",
         "action_ref":"主角选择、行动或临场冲突的 B 原文编号",
         "outcome_ref":"已发生的具体结果或回应的 B 原文编号；尚无结果留空",
         "reason":"明确指出原因、具体后果或缺失的结果",
         "fix":"若有缺口，给出可在原场景补上的动作或反馈"}
REPAIR_MARKER = "【读者兑现定向修订】"
PAIR_SHAPE = {"grade": "progress / setup / stalled / unverified", "previous_ref": "前一章原文编号",
              "candidate_ref": "本章原文编号", "reason": "具体衔接或节奏判断", "fix": "确认停滞时给最小改法"}


def pair_source(project, number):
    from plot_integrity import evidence_spans

    if number < 2:
        return {}
    previous, current = project["chapters"][number-2:number]
    if current.get("serial_pair_previous") != previous["uid"] or not previous["body"].strip():
        return {}
    return evidence_spans(previous["body"])


def read_pair(value, previous, current):
    value = value if isinstance(value, dict) else {}
    grade, reason, fix = (value.get(key) for key in ("grade", "reason", "fix"))

    def cited(spans, key):
        ref = value.get(key)
        return spans.get(ref.strip().upper(), "") if isinstance(ref, str) else ""

    left, right = cited(previous, "previous_ref"), cited(current, "candidate_ref")
    if (grade not in ("progress", "setup", "stalled") or not left or not right
            or not isinstance(reason, str) or not reason.strip()
            or grade == "stalled" and (not isinstance(fix,str) or not fix.strip())):
        return {"grade": "unverified"}
    return {"grade": grade, "trigger": "同批两章节奏", "reason": reason.strip()[:500],
            "previous_quote": left, "candidate_quote": right, "fix": fix.strip()[:500] if isinstance(fix, str) else ""}


def focus(project, number, history=()):
    chapter = project["chapters"][number-1]
    style = project.get("writing_style")
    genre = project.get("genre","")
    header = ((project.get("wizard_spec") or {}).get("brief") or {})
    channel = writing_channel(header.get("channel") or (project.get("launch") or {}).get("channel"),genre)
    if style == "suspense" or (style in (None,"","fanqie") and any(k in genre for k in ("悬疑","刑侦","推理","怪谈"))):
        mode = "clue"
    elif style == "growth":
        mode = "gain"
    elif style == "emotion":
        mode = "emotion"
    else:
        mode = {"男频":"gain","女频":"emotion"}.get(channel,"change")
    contract=narrative.contract(project)
    if number==narrative.total(project):
        trigger="终章兑现"
    elif any(v.get("end")==number for v in (project.get("master_outline") or {}).get("volumes",[])):
        trigger="卷末兑现"
    elif number==3:
        trigger="前三章首次兑现"
    elif any(step.get("chapter")==number for step in contract.get("milestones",[])):
        trigger="总纲关键节点"
    elif len(history)>=2 and all((row.get("reader_response") or {}).get("grade") in {"weak","missing"}
                                for row in history[-2:]):
        trigger="连续两章兑现偏弱"
    else:
        trigger=""
    label,guidance=CRITERIA[mode]
    return {"chapter":number,"criterion":mode,"label":label,"guidance":guidance,"trigger":trigger,
            "target":chapter.get("outline","")}


def read(value, target, spans):
    if not isinstance(value,dict):
        value={}
    grade=value.get("grade")
    if grade not in ("strong","setup","weak","missing","unverified"):
        grade="unverified"
    action=value.get("action_ref")
    result=value.get("outcome_ref")
    action_quote=spans.get(action.strip().upper(),"") if isinstance(action,str) else ""
    outcome_quote=spans.get(result.strip().upper(),"") if isinstance(result,str) else ""
    reason=value.get("reason")
    fix=value.get("fix")
    if (grade != "missing" and not action_quote) or (grade == "strong" and not outcome_quote) or not isinstance(reason, str) or not reason.strip():
        grade="unverified"
    lens = retention.clean(retention.model_response(value, SHAPE).get("retention"), scope="chapter", spans={target.get("chapter"):spans})
    if grade == "strong" and not (lens.get("read_on") or {}).get("detail_verified"):
        grade = "unverified"
    return ({"retention":lens} if lens else {}) | {"grade":grade,"criterion":target["criterion"],"label":target["label"],"trigger":target["trigger"],
            "reason":reason.strip()[:480] if isinstance(reason,str) and reason.strip() else
                     "本次审核未取得足以判断行动与结果的正文证据。",
            "fix":fix.strip()[:480] if isinstance(fix,str) else "",
            "action":action_quote,"outcome":outcome_quote}


def revision_target(receipt, number, body):
    """One grounded local intervention. Ordinary warnings remain advice."""
    reader = receipt.get("reader_response") or {}
    pair = receipt.get("pair_pacing") or {}
    if reader.get("revision_status") or pair.get("revision_status"):
        return None
    if pair.get("grade") == "stalled" and pair.get("previous_quote") and pair.get("fix"):
        target = {"signal":"pair","quote":pair.get("candidate_quote"),"reason":pair.get("reason"),
                  "fix":pair["fix"],"previous_quote":pair["previous_quote"]}
    elif number <= 3 and reader.get("grade") == "missing" and reader.get("fix"):
        target = {"signal":"payoff","quote":reader.get("action"),"reason":reader.get("reason"),"fix":reader["fix"]}
    else:
        lens = reader.get("retention") or {}
        skim = lens.get("skim") or {}
        if reader.get("grade") in {"setup","unverified",None}:
            return None
        spot = next((s for s in skim.get("spots",[]) if s.get("quote_verified") and s.get("keep")
                     and s.get("why") and s.get("chapter")==number), None)
        if skim.get("urge") == "strong" and spot:
            fix = next((f["detail"] for f in lens.get("fixes",[]) if f.get("quote")==spot["quote"]
                        and f.get("chapter")==number and f.get("detail")), "")
            target = {"signal":"skim","quote":spot["quote"],"reason":spot["why"],
                      "fix":(fix or "压缩拖沓或重复的说明。")+"保留："+spot["keep"]}
        else:
            drop = next((row for row in retention.edit_findings(lens)
                         if row.get("chapter")==number and row.get("type") in {"slow","pacifier"}
                         and row.get("severity")=="blocking" and row.get("quote_verified") and row.get("fix")), None)
            if not drop or not (lens.get("read_on") or {}).get("detail_verified"):
                return None
            target = {"signal":"drop","quote":drop["quote"],"reason":drop["reason"],"fix":drop["fix"]}
    quote = target["quote"]
    if not target["reason"] or not quote or len(quote)<4 or quote not in body:
        return None
    return target | {"chapter":number,"category":"progression" if target["signal"]=="pair" else "payoff"}


def improved(before, after, signal):
    if not keeps_beats(before,after,pair=signal=="pair"):
        return False
    old = before.get("reader_response") or {}
    new = after.get("reader_response") or {}
    if signal=="pair" and old.get("grade") in {"setup","strong"} and new.get("grade") not in {"setup","strong"}:
        return False
    if (new.get("retention") or {}).get("explicit_stop"):
        return False
    if signal=="drop":
        lens = new.get("retention") or {}
        read = lens.get("read_on") or {}
        baseline = old["retention"]["read_on"]["score"]
        if not read.get("detail_verified") or read["score"]<=baseline:
            return False
        if any(row.get("severity")=="blocking" for row in lens.get("drop_reasons",[])):
            return False
    if signal=="skim":
        skim = (new.get("retention") or {}).get("skim") or {}
        if skim.get("urge") not in {"none","mild"}:
            return False
        old_score = old["retention"]["skim"].get("score")
        if old_score is not None and (skim.get("score") is None or skim["score"]>=old_score):
            return False
    return True


def keeps_beats(before, after, *, pair=False):
    if not (after["passed"] and after["checks"].get("beats")):
        return False
    before_payoff=before.get("reader_response",{}).get("grade")
    after_payoff=after.get("reader_response",{}).get("grade")
    if pair:
        if after.get("pair_pacing",{}).get("grade") not in {"progress","setup"}:
            return False
        if before_payoff=="strong" and after_payoff!="strong":
            return False
    elif after_payoff!="strong" or after.get("pair_pacing",{}).get("grade")=="stalled":
        return False
    for group, fields in (
        ("facts",("kind","holder","subject","field","value")),
        ("events",("type","subject","field","from","to","amount")),
        ("threads",("id","status","due")),
    ):
        def fingerprints(rows):
            return {tuple(str(row.get(key,"")) for key in fields) for row in rows}

        if not fingerprints(before[group]) <= fingerprints(after[group]):
            return False
    return before.get("quality",{}).get("hook",{}).get("grade")!="closure" or (
        after.get("quality",{}).get("hook",{}).get("grade")=="closure")
