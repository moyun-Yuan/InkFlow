"""Reusable guidance drawn from repairs with a verified outcome."""

GUIDANCE = {
    "opening": "前三章尽早让主角面对具体冲突，写清当场选择、阻力和可见结果。",
    "continuity": "人物状态、财物、地点和时间须承接已确认事实。状态改变要在场景中发生。",
    "knowledge": "角色使用秘密或线索前，先交代消息来源和他何时得知。区分角色所知与读者所知。",
    "causality": "转折前写清行动触发条件。让选择带来有迹可循的后果，避免结果突然出现。",
    "beats": "让本章关键冲突落在动作和决定上，给出有结果的场景。",
    "progression": "每章推进主线或关键关系，交代推进后的状态。相邻章节避免重复同一情节功能。",
    "payoff": "确认本章已有可见的行动结果或情绪兑现，避免只铺垫下一次反击。",
    "hook": "从本章已发生的行动引出具体追问，按约定章次推进或回收，终章优先收束。",
    "resolution": "写出冲突如何解决、选择和所得、关键人物去向，用已发生的事件兑现结局。",
    "rules": "对照当前作品和本章的作者要求，逐项检查禁词、限制和明确的剧情规则。",
}


PLOT_CATEGORIES = frozenset({"opening", "continuity", "knowledge", "causality", "beats",
                            "progression", "payoff", "hook", "resolution"})


def categories(issues, body):
    from plot_integrity import has_quote

    return {issue["category"] for issue in issues
            if issue.get("category") in PLOT_CATEGORIES and issue.get("kind") != "wording"
            and not issue.get("texture_flags") and issue.get("quote_verified") is not False
            and has_quote(body, issue.get("quote"))}


def genre_key(project):
    return project.get("genre", "").partition(" · ")[0].strip()


def followup_prompt(original, candidate, findings, *, scenes=(), patch_bounds=None):
    from plot_integrity import evidence_spans, packed

    scene_rules=(
        "场景改稿还需判断 scene_continuity。用改后B编号给出判断依据。"
        "seams 填 continuous 或 broken，核对接入与接出时的动作、位置、代词和人物情绪是否衔接。"
        "plot_impact 填 unchanged / changed / uncertain。对照两稿的行动结果、因果、知情边界、"
        "人物与物品状态、主线和承诺。发现剧情变化但场景衔接合理时，仍可将 seams 填 continuous。"
        'JSON 加入 "scene_continuity":{"seams":"continuous","plot_impact":"unchanged","quote_ref":"B1","reason":"依据"}。'
    ) if any("边界原文编号" not in scene for scene in scenes) else ""
    window_rules=(
        "逐个检查连续段落的接入和接出。看未改的两侧锚点与修订稿能否在动作、位置、指代、人物知情和情绪上衔接。"
        "在每个范围给出的接入、接出编号中分别选一条对应引文。章首或章末没有旁段时，以当前范围的开头或结尾为准。"
        "seams 填 continuous / broken / uncertain；只有明确断裂才填 broken。"
        "对照修前修后，plot_impact 填 unchanged / changed / uncertain。"
        'JSON 加入 "window_continuity":[{"id":"W1","seams":"continuous","plot_impact":"unchanged",'
        '"entry_ref":"B1","exit_ref":"B2","reason":"说明两侧如何衔接，是否改变事实"}]。每个连续范围须有独立判断。'
    ) if any("边界原文编号" in scene for scene in scenes) else ""
    return (
        "【内部审稿修订复核】你是负责复核的编辑。逐条判断现稿是否解决原审核指出的问题。"
        "fixed 表示已解决，需要修后正文的B编号。dismissed 表示原问题判断有误，也需用修后正文B编号说明。"
        "unresolved 表示仍存在或证据不够，说明下一步具体怎么改。逐条照抄ID，只出现一次。"
        '只返回JSON：{"results":[{"id":1,"status":"fixed / dismissed / unresolved","quote_ref":"B1","reason":"理由"}]}'
        +scene_rules+window_rules+
        "\n作品资料：\n"+packed({"原稿": original, "修后正文编号": evidence_spans(candidate),
                                     "逐项复核": [dict(row, id=i) for i,row in enumerate(findings,1)],
                                     **({"本轮可改原文范围":patch_bounds,
                                         "范围不足时的复核要求":"在 unresolved 的理由中明确说明需改哪些范围外段落，并引用相应修后正文编号。"}
                                        if patch_bounds else {}),
                                     **({"改动场景边界":scenes} if scenes else {})})
    )


def scene_continuity(body, scenes, value):
    """Ground confirmed seams; absent or unusable evidence cannot certify reuse."""
    from plot_integrity import evidence_spans, resolve_quote

    row=value.get("scene_continuity") if isinstance(value,dict) else None
    if not isinstance(row,dict):
        return False,None
    spans=evidence_spans(body)
    quote=resolve_quote(row,spans).get("quote")
    reason=row.get("reason","")
    if (quote not in spans.values() or not isinstance(reason,str) or not reason.strip()
            or not any(quote in s[edge] for s in scenes for edge in ("改后入口","改后出口"))):
        return False,None
    if row.get("seams")=="broken":
        return False,{"category":"audit_followup","severity":"blocking","source_ids":[],
                      "quote":quote,"reason":"场景衔接需要修订："+reason[:260]}
    return row.get("seams")=="continuous" and row.get("plot_impact")=="unchanged",None


def window_continuity(body, scenes, value):
    """Validate both boundaries for every changed window independently."""
    from plot_integrity import AuditError, evidence_spans

    expected={scene["id"]:scene["边界原文编号"] for scene in scenes if "边界原文编号" in scene}
    if not expected:
        return True,[]
    rows=value.get("window_continuity") if isinstance(value,dict) else None
    if (not isinstance(rows,list) or len(rows)!=len(expected)
            or any(not isinstance(row,dict) or not isinstance(row.get("id"),str) for row in rows)
            or {row["id"] for row in rows}!=set(expected)):
        raise AuditError("连续段落复核缺少逐范围结果或使用了重复编号")
    spans=evidence_spans(body)
    confirmed=True
    problems=[]
    for row in rows:
        reason,seams,impact=row.get("reason"),row.get("seams"),row.get("plot_impact")
        if (not isinstance(reason,str) or not reason.strip() or seams not in {"continuous","broken","uncertain"}
                or impact not in {"unchanged","changed","uncertain"}):
            raise AuditError("连续段落复核缺少有效的衔接结论、剧情影响或说明")
        entry,exit=row.get("entry_ref"),row.get("exit_ref")
        allowed=expected[row["id"]]
        # A very short boundary can have no citation-length sentence.
        # It cannot certify that the story facts are unchanged.
        if not allowed["接入"] or not allowed["接出"]:
            confirmed=False
            continue
        if entry not in allowed["接入"] or exit not in allowed["接出"]:
            raise AuditError("连续段落复核需要对应范围的接入和接出原文编号")
        if seams=="broken":
            problems.append({"category":"audit_followup","severity":"blocking","source_ids":[],
                             "quote":spans[entry],"reason":f"连续段落 {row['id']} 衔接需要修订："+reason[:260]})
        confirmed=confirmed and seams=="continuous" and impact=="unchanged"
    return confirmed,problems


def validate_followup(body, findings, value):
    from plot_integrity import AuditError, evidence_spans, resolve_quote

    rows=value.get("results") if isinstance(value,dict) else None
    if (not isinstance(rows,list) or len(rows)!=len(findings)
            or any(not isinstance(r,dict) or type(r.get("id")) is not int for r in rows)
            or {r["id"] for r in rows}!=set(range(1,len(findings)+1))):
        raise AuditError("内部修订复核缺少逐项结果或使用了重复编号")
    spans=evidence_spans(body)
    fixed, unresolved=set(), []
    for row in rows:
        status=row.get("status")
        reason=row.get("reason")
        if status not in ("fixed","dismissed","unresolved") or not isinstance(reason,str) or not reason.strip():
            raise AuditError("内部修订复核需要有效状态和理由")
        quote=resolve_quote(row,spans).get("quote")
        if status!="unresolved" and quote not in spans.values():
            raise AuditError("内部修订复核缺少该结论对应的正文证据")
        if status=="fixed":
            fixed.add(row["id"])
        elif status=="unresolved":
            issue=findings[row["id"]-1]
            unresolved.append({"category":"audit_followup","severity":"blocking","source_ids":[],
                               "quote":quote or "","reason":issue["reason"][:350]+"。复核："+reason[:260]})
    return fixed,unresolved
