"""Structured plan/ending acceptance. Evidence checks do not prove semantics."""
import json
import re

from channel_style import required_ending_rule, is_male
from story_state import canon_context
from review_evidence import body_hash, sig, continuity_pairs

PLAN_MARKER="【总纲交叉验收】"
PLAN_CHECKS=("milestones","genre","ending","volume_progress")
END_CHECKS=("main_conflict","core_promises","relationships","loose_ends")
HE_PROMISE_ID="author-happy-ending"
VERSION=1
CITATION_ERROR="里程碑引用不在对应计划原文中"
PLAN_FORMAT_ERROR="总纲验收缺少结构化状态"
CHAPTER_WINDOW=re.compile(r"第\s*(\d+)\s*(?:章\s*)?(?:(?:至|到|[-－–—~～])\s*第?\s*(\d+)\s*)?章")
LOOKBACK=re.compile(r"(?:自|源于|始于|回收|呼应|回扣|承接|提及|回忆|早在|曾在|来自|延续)\s*$")
OLD_COVERAGE_REASON=re.compile(r"主线明确写出的第\d+(?:[–—-]\d+)?章节点尚未与分卷交叉核对。")


def packed(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True)


_PLAN_RULE = re.compile(
    r"CP|感情线|恋爱|婚恋|单女主|多女主|双男主|双女主|后宫|官配|男主|女主|主角身份|主角.{0,6}(?:是|为|不能|必须)|"
    r"结局|结尾.{0,4}(?:死亡|成婚|团圆)|终局|大团圆|悲剧|\b(?:HE|BE)\b|金手指|异能|能力|系统|修炼|"
    r"重生|穿越|复活|世界[观规]|设定|时代|主线|阵营|身份|血统|身世|反派|超自然|魔法|力量体系", re.I)


def plan_rules(p):
    guidance = (p.get("prose_rules") or {}).get("guidance","")
    return [part.strip() for part in re.split(r"[，,。；;！!？?\n]+",guidance)
            if _PLAN_RULE.search(part) and not re.search(r"(?:口吻|语气|句式|标点|段长|人称|对白|措辞|禁用词)",part)]


def source_hash(p):
    source={k:p.get(k) for k in ("title","genre","seed","bible","master_outline","goal","chapter_size","chapter_count_override")}
    # Receipts describe the authored plan. Ignore annotations stored alongside it.
    from context_builder import OUTLINE_FIELDS, VOLUME_DETAILS, BIBLE_FIELDS
    layout = source["master_outline"]
    if isinstance(layout, dict):
        source["master_outline"] = {k: layout[k] for k in OUTLINE_FIELDS if k in layout}
        if "volumes" in layout:
            keys = ("start", "end", "title", "arc", "outcome", "budget", *VOLUME_DETAILS)
            source["master_outline"]["volumes"] = [{k: v[k] for k in keys if k in v} for v in layout["volumes"]]
    if isinstance(source["bible"], dict):
        source["bible"] = {k: source["bible"][k] for k in BIBLE_FIELDS if k in source["bible"]}
    if rule := required_ending_rule(p):
        source["结局要求"] = rule
    import editorial_profiles as profiles
    prof = profiles.resolve_book_profile(p)
    source["profile"] = {key:prof[key] for key in ("channel","era_key","overlay_key","writing_focus")}
    source["relationship"] = p.get("has_cp_romance")
    source["plan_rules"] = plan_rules(p)
    source.update(canon_context(p))
    return sig(packed(source))


def current_plan(p):
    a=p.get("plan_audit") or {}
    return a.get("version")==VERSION and a.get("status")=="passed" and a.get("fingerprint")==source_hash(p)


def total(p):
    import serial_pacing

    if serial_pacing.running(p):
        return serial_pacing.estimate(p)
    return max(len(p["chapters"]),p.get("chapter_count_override") or (p["goal"]+p["chapter_size"]-1)//p["chapter_size"])


def volume_reference_fields(volume):
    from context_builder import VOLUME_DETAILS
    return tuple(volume.get(key, "") for key in ("arc", "outcome", *VOLUME_DETAILS))


def plan_references(p):
    """Give the reviewer stable IDs for literal clauses from the allowed fields."""
    outline=p.get("master_outline") or {}

    def clauses(prefix, fields):
        parts=[part.strip() for field in fields
               for part in re.split(r"[\r\n]+|(?<=[。！？；])",field or "") if part.strip()]
        return {f"{prefix}-{i}":part for i,part in enumerate(parts,1)}

    main=clauses("G",(outline.get("throughline"),outline.get("ending")))
    volumes=[clauses(f"V{i}",volume_reference_fields(vol))
             for i,vol in enumerate(outline.get("volumes",[]),1)]
    return main,volumes


def chapter_windows(text):
    """Single chapter or range; a later payoff may refer back to an earlier seed."""
    for match in CHAPTER_WINDOW.finditer(text):
        if LOOKBACK.search(text[max(0,match.start()-8):match.start()]):
            continue
        first=int(match[1])
        last=int(match[2] or match[1])
        if first<=last:
            yield first,last


def required_plan_windows(p, global_refs):
    throughline=(p.get("master_outline") or {}).get("throughline","")
    return [{"global_ref":ref,"chapter":first,"end":last}
            for ref,quote in global_refs.items() if quote in throughline
            for first,last in sorted(set(chapter_windows(quote)))
            if not any((a,b)!=(first,last) and first<=a<=b<=last for a,b in chapter_windows(quote))]


def plan_coverage_only(report):
    issues=report.get("issues") or []
    if not isinstance(issues,list) or not issues or not all(isinstance(i,dict) for i in issues):
        return False
    if report.get("coverage_missing"):
        return report.get("status")=="needs_verification" and issues==report["coverage_missing"]
    return all(OLD_COVERAGE_REASON.fullmatch(str(i.get("reason",""))) for i in issues)


def plan_prompt(p):
    global_refs,volume_refs=plan_references(p)
    volumes=(p.get("master_outline") or {}).get("volumes",[])
    windows=required_plan_windows(p,global_refs)
    for row in windows:
        interval=(row["chapter"],row["end"])
        row["可对照的分卷原文编号"]=[ref for volume,refs in zip(volumes,volume_refs)
                                    if volume["start"]<=interval[0]<=interval[1]<=volume["end"]
                                    for ref,quote in refs.items() if interval in chapter_windows(quote)]
    shape={"status":"passed / needs_revision / needs_verification","report":"中文核对结论",
           "checks":dict.fromkeys(PLAN_CHECKS,True),
           "contract":{"genre_promise":"本书必须持续提供的题材体验",
               "promises":[{"id":"稳定短ID","description":"必须兑现的核心承诺","due":total(p),
                            "mandatory":True,"keywords":["供检索用的具体词，不作为兑现判据"]}],
               "milestones":[{"id":"节点ID","chapter":1,"volume":1,"description":"关键转折",
                              "global_ref":"里程碑原文编号的主线 ID，例如 G-1，无对应原句填空字符串",
                              "volume_ref":"里程碑原文编号的本卷 ID，例如 V1-1，无对应原句填空字符串",
                              "volume_excerpt":"当卷纲原句有多个事件时，逐字摘出本节点的片段，否则留空"}],
               "entities":[{"id":"稳定实体ID","name":"规范名","aliases":["别名"]}]},
           "issues":[{"kind":"conflict / uncertain / scheduling","reason":"具体冲突、关键待核实之处或安排提示","chapter":1}]}
    import editorial_profiles as profiles
    prof=profiles.resolve_book_profile(p)
    return (PLAN_MARKER+"\n独立交叉检查全书主线、分卷、核心结局和题材承诺。"
            "特别核对同一转折在主线与分卷中的章次：例如主线75章调回总部而分卷101章后才调回，不能通过。"
            "不能因范围连续就认定剧情一致；抽取至少一个关键节点和一个核心承诺。"
            "按本书频道、主时空与题材画像核对具体承诺（不可用反复查档/走流程替代核心题材体验，也不强加别的类型）。"
            "重点核查三项结构防雷红线："
            "① 唯一主线与持续底牌：主线必须保持单一核心主线占 70% 以上权重（严禁经商与朝堂/两条不相干主线五五开摇摆成四不像），开篇确立的核心底牌/信息差/金手指须在前中卷持续运转兑现（不可第 1 章提完就沦为背景板），15 万字中短篇严禁强塞 5 条以上并行大支线；"
            "② 反派活跃区间与彻底退场：阶段性小反派在所属卷末败亡/出局后必须彻底退场，后续卷若让已垮台小反派反复越狱/投敌/诈尸返场抢走大 BOSS 戏份，列为 conflict（needs_revision）；"
            "③ 伏笔按卷阶梯回收：threads 与 promises 必须按卷阶梯式消化（前卷清近忧、中卷清中层暗线、终卷只收核心总账与终局大 BOSS），若把 5 条以上未解暗线全部堆在最后 1/3 集中流水线爆破，需指出并要求前移分摊。"
            "检查总纲已明确安排的事件是否违背作者硬性规则，待写场景尚未细化不算矛盾。"
            "里程碑chapter必须落在所属volume的实际范围内。逐条核对资料里的「主线指定章次待核条目」。"
            "表中给出章次完全相同的分卷编号供对照；用原文核实为同一事件后优先采用。"
            "对每条给一个范围内的chapter和该条的global_ref；同一G编号出现多条时仍须逐条覆盖，"
            "例如同一句有第30章和第35—38章，需分别填第30章和第二个范围内的一章。"
            "第122—124章是一个范围，从范围内选节点章号；同句「自第3章」的回顾不是当前节点。"
            "证据只填「里程碑原文编号」中的 ID，由系统回填原句。只选真正描述该节点的对应原文。"
            "volume_ref 只能使用该卷的 ID。跨卷回指是早前已经发生的事，不当成本卷新节点。"
            "这是写作前的规划验收。分卷通常只描述事件顺序，未定具体章号属于正常情况。"
            "对未标章号的事件，选择所属卷范围内合理的计划章完成登记。主线没有写出具体章号也按同样方式安排，"
            "可只选择有明确原文依据的代表性事件，无须逐句覆盖未指定章号的主线。"
            "同侧缺少相应原句时引用留空。章次由写作规划分配、卷纲未标对应章号、未逐句复述主线详情，"
            "均不构成验收失败。若确需记录这种排期提示，用kind=scheduling，状态仍可为passed。"
            "明确矛盾才列needs_revision；只在关键事件的归属、因果或结局本身无法核定时列needs_verification。"
            "梗概、设定、伏笔表和审稿意见用于参考，里面的历史预测章号不作为现行总纲的章次。"
            "以当前完结章和这次提供的总纲、分卷为准。"
            "本侧没有对应原句时填空字符串，不要填概述，不要添加 global_quote 或 volume_quote。"
            "一条卷纲原句若串列多个事件，用volume_excerpt逐字摘录本节点的完整分句，避免拾取另一事件的章号。"
            "本事件原文已经写明章号时，摘录必须包含该章号。"
            "不能验证的标needs_verification，矛盾标needs_revision，不要修改计划。"
            "entities仅提取资料中有依据的实体和别名，不编新设定。\n输出JSON结构："+packed(shape)
            +"\n作品资料：\n"+packed({"书名":p["title"],"题材":p["genre"],
                "频道与题材画像":{"频道":prof["channel"],"主时空":prof["era_label"],
                                "题材簇":prof["overlay_label"],"题材重心":prof["writing_focus"],
                                "收束原则":profiles.endgame_guidance(p)},
                "梗概":p["seed"],
                "作者设定":p["bible"],"作者硬性规则":plan_rules(p),"感情线":p.get("has_cp_romance"),
                "总纲":p.get("master_outline",{}),"完结章":total(p),
                "主线指定章次待核条目":windows, **canon_context(p),
                "里程碑原文编号":{"主线":global_refs,"分卷":{str(i):refs for i,refs in enumerate(volume_refs,1)}},
                "结局要求":required_ending_rule(p)}))


def plan_quote(m, side, refs, source_fields):
    ref=m.get(side+"_ref","")
    quote=m.get(side+"_quote","")
    if not isinstance(ref,str) or not isinstance(quote,str):
        raise ValueError(CITATION_ERROR+"，请按编号返回。")
    ref=ref.strip().strip("【】[]`")
    if ref:
        if ref not in refs:
            raise ValueError(CITATION_ERROR+"，主线使用 G 编号，分卷使用所属卷的 V 编号。")
        excerpt=m.get("volume_excerpt") if side=="volume" else None
        if excerpt:
            # Accept an exact event clause, rather than applying adjacent
            # events' chapter labels to this milestone.
            if not isinstance(excerpt,str) or len(excerpt.strip())<4 or excerpt.strip() not in refs[ref]:
                raise ValueError(CITATION_ERROR+"，分卷摘录须逐字出现在引用的原文中。")
            pieces=re.split(r"[。！？；，]",refs[ref])
            if any(piece.strip()==excerpt.strip().strip("。！？；，") for piece in pieces):
                return excerpt.strip()
        return refs[ref]
    quote=quote.strip()
    if quote and not any(quote in (field or "") for field in source_fields):
        raise ValueError(CITATION_ERROR+"，请按编号返回。")
    return quote


def structured_json(text):
    if not isinstance(text,str):
        raise ValueError("模型回复不是 JSON 文本")
    source=text.strip().lstrip("\ufeff").strip()
    try:
        return json.loads(source)
    except json.JSONDecodeError:
        fences=re.findall(r"```(?:json)?\s*([\s\S]*?)```",source,flags=re.I)
        if len(fences)==1:
            return json.loads(fences[0])
        raise


def plan_fields(value):
    for _ in range(3):
        if any(key in value for key in ("checks","检查","contract","核心承诺")):
            break
        wrapped=next((value[key] for key in ("result","data","plan_audit","planAudit","audit","审核结果")
                      if isinstance(value.get(key),dict)),None)
        if wrapped is None:
            break
        value=wrapped
    cleaned=dict(value)
    for key,alternates in {"status":("state","verdict","审核状态","状态"),
                           "checks":("检查","检查项"),"contract":("storyContract","story_contract","核心承诺"),
                           "issues":("问题","问题列表"),"report":("审核结论","结论","summary")}.items():
        if key not in cleaned:
            alternative=next((value[name] for name in alternates if name in value),None)
            if alternative is not None:
                cleaned[key]=alternative
    if isinstance(cleaned.get("checks"),dict):
        cleaned["checks"]={key: {"true":True,"false":False,"通过":True,"未通过":False}.get(item.strip().lower(),item)
                           if isinstance(item,str) else item for key,item in cleaned["checks"].items()}
    if cleaned.get("status") in (None,"") and isinstance(cleaned.get("checks"),dict) and isinstance(cleaned.get("issues"),list):
        checks=cleaned["checks"]
        if all(type(checks.get(key)) is bool for key in PLAN_CHECKS) and isinstance(cleaned.get("contract"),dict):
            cleaned["status"]=("needs_revision" if cleaned["issues"] else "passed"
                               if all(checks.values()) else "needs_verification")
    return cleaned


def validate_plan(p,v):
    if not isinstance(v,dict):
        raise ValueError(PLAN_FORMAT_ERROR)
    v=plan_fields(v)
    status=v.get("status")
    if isinstance(status,str):
        status=status.strip().casefold().replace("-","_").replace(" ","_")
        status={"通过":"passed","pass":"passed","待修订":"needs_revision","待核实":"needs_verification"}.get(status,status)
    if status not in ("passed","needs_revision","needs_verification"):
        raise ValueError(PLAN_FORMAT_ERROR+"，请按给定 JSON 字段填 status、checks、contract 和 issues。")
    checks=v.get("checks")
    if not isinstance(checks,dict) or any(type(checks.get(k)) is not bool for k in PLAN_CHECKS):
        raise ValueError("总纲验收缺少完整检查结果")
    contract=v.get("contract")
    if not isinstance(contract,dict) or not isinstance(contract.get("genre_promise"),str) or not contract["genre_promise"].strip():
        raise ValueError("缺少本书题材承诺")
    promises=contract.get("promises")
    milestones=contract.get("milestones")
    global_refs,volume_refs=plan_references(p)
    required_windows=required_plan_windows(p,global_refs)
    if (not isinstance(promises,list) or not 1<=len(promises)<=24 or not isinstance(milestones,list)
            or not 1<=len(milestones)<=max(40,len(required_windows))):
        raise ValueError("核心承诺或关键节点缺失")
    ids=set()
    for row in promises:
        if (not isinstance(row,dict) or not isinstance(row.get("id"),str) or not 1<=len(row["id"])<=60
                or row["id"] in ids or not isinstance(row.get("description"),str) or not 1<=len(row["description"])<=600
                or type(row.get("due")) is not int or not 1<=row["due"]<=total(p)
                or type(row.get("mandatory")) is not bool or not isinstance(row.get("keywords",[]),list)
                or len(row.get("keywords",[]))>12 or any(not isinstance(x,str) or not 1<=len(x)<=40 for x in row.get("keywords",[]))):
            raise ValueError("核心承诺字段无效")
        ids.add(row["id"])
    if not any(row["mandatory"] for row in promises):
        raise ValueError("至少需要一个必须兑现的核心承诺")
    entities=contract.get("entities",[])
    if not isinstance(entities,list) or len(entities)>100:
        raise ValueError("实体别名表无效")
    names={}
    for e in entities:
        if (not isinstance(e,dict) or not isinstance(e.get("id"),str) or not isinstance(e.get("name"),str)
                or not 1<=len(e["id"])<=60 or not 1<=len(e["name"])<=80 or not isinstance(e.get("aliases",[]),list)
                or len(e.get("aliases",[]))>20 or any(not isinstance(a,str) or not 1<=len(a)<=80 for a in e.get("aliases",[]))):
            raise ValueError("实体ID、规范名或别名格式无效")
        for name in [e["name"]]+e.get("aliases",[]):
            if name in names and names[name]!=e["id"]:
                raise ValueError("同一个别名对应多个实体，需要消歧")
            names[name]=e["id"]
    raw_issues=v.get("issues",[])
    if not isinstance(raw_issues,list) or any(not isinstance(i,dict) or not isinstance(i.get("reason"),str) for i in raw_issues):
        raise ValueError("总纲问题列表无效")
    scheduling=[i for i in raw_issues if i.get("kind")=="scheduling"]
    issues=[i for i in raw_issues if i.get("kind")!="scheduling"]
    outline=p.get("master_outline") or {}
    volumes=outline.get("volumes",[])
    validated=[]
    for m in milestones:
        if (not isinstance(m,dict) or type(m.get("chapter")) is not int or type(m.get("volume")) is not int
                or not 1<=m["volume"]<=len(volumes) or not isinstance(m.get("description"),str)):
            raise ValueError("里程碑缺少有效章次和所属卷")
        vol=volumes[m["volume"]-1]
        accepted=dict(m)
        evidence={}
        for side,refs,fields in (("global",global_refs,(outline.get("throughline",""),outline.get("ending",""))),
                                 ("volume",volume_refs[m["volume"]-1],volume_reference_fields(vol))):
            q=plan_quote(m,side,refs,fields)
            accepted[side+"_quote"]=q
            evidence[q]=list(chapter_windows(q))
        eligible=[n for n in range(vol["start"],vol["end"]+1)
                  if all(not windows or any(first<=n<=last for first,last in windows) for windows in evidence.values())]
        number=m["chapter"]
        if vol["start"]<=number<=vol["end"] and number not in eligible and len(eligible)==1 and any(evidence.values()):
            accepted["chapter_adjusted_from"]=number
            number=eligible[0]
            accepted["chapter"]=number
        if not vol["start"]<=number<=vol["end"]:
            issues.append({"chapter":min(total(p),max(1,number)),"reason":"里程碑章次与所属分卷不一致："+m["description"]})
        for quote,windows in evidence.items():
            if windows and not any(first<=number<=last for first,last in windows):
                issues.append({"chapter":number,"reason":"关键节点原文的明确章次与统一里程碑不符："+quote})
        validated.append(accepted)
    contract=dict(contract,milestones=validated)
    coverage_missing=[]
    for window in required_windows:
        ref,first,last=window["global_ref"],window["chapter"],window["end"]
        if not any(first<=m["chapter"]<=last and
                   (m.get("global_ref")==ref or m["global_quote"] and m["global_quote"] in global_refs[ref])
                   for m in validated):
            label=str(first) if first==last else f"{first}–{last}"
            coverage_missing.append(window | {"reason":f"{ref} 第{label}章缺少模型逐项核对记录。"})
    # For ultra-long serial books (>= 200 chapters / >= 500k words), treat un-enumerated macro chapter windows as soft scheduling notes
    if total(p)>=200 and coverage_missing and all(checks.values()):
        for item in coverage_missing:
            scheduling.append({"kind":"scheduling","chapter":item.get("chapter",1),"reason":item.get("reason","")})
        coverage_missing=[]
    if any(not isinstance(i,dict) or not isinstance(i.get("reason"),str) for i in issues):
        raise ValueError("总纲问题列表无效")
    if any(i.get("kind")!="uncertain" for i in issues):
        status="needs_revision"
    elif issues:
        status="needs_verification"
    elif coverage_missing and all(checks.values()):
        status="needs_verification"
    elif status!="needs_revision" and not all(checks.values()):
        status="needs_verification"
    elif scheduling and all(checks.values()) and not coverage_missing:
        status="passed"
    elif status in {"needs_revision","needs_verification"} and not issues and not coverage_missing:
        issues.append({"reason":"请给出未通过或未核实的具体原文项目。","kind":"uncertain"})
        status="needs_verification"
    return {"version":VERSION,"status":status,"report":str(v.get("report",""))[:10000],"checks":checks,
            "contract":contract,"issues":issues+coverage_missing,"coverage_missing":coverage_missing,
            "scheduling_notes":scheduling[:20],
            "fingerprint":source_hash(p)}


def contract(p):
    if current_plan(p):
        result=p["plan_audit"]["contract"]
    else:
        result={"genre_promise":p.get("genre",""),"promises":[{"id":"main-ending",
                "description":(p.get("master_outline") or {}).get("ending","") or p.get("seed",""),
                "due":total(p),"mandatory":True,"keywords":[]}],"milestones":[],"entities":[]}
    if required_ending_rule(p):
        promises=[row for row in result["promises"] if row["id"]!=HE_PROMISE_ID]
        promises.append({"id":HE_PROMISE_ID,"description":"圆满 HE：主线解决，主角和核心正面人物获得具体的好归宿。",
                         "due":total(p),"mandatory":True,"keywords":[]})
        result=result | {"promises":promises}
    return result


def ending_chapter_basis(chapters, *, budget=12000):
    limit=max(45,min(240,budget//max(1,len(chapters))))
    rows=[]
    for chapter in chapters:
        body=chapter["body"]
        fingerprint=body_hash(body)
        receipt=chapter.get("plot_audit") or {}
        row={"章":chapter["number"],"章名":chapter.get("title","")}
        summary=(receipt.get("summary") if receipt.get("body_hash")==fingerprint else
                 chapter.get("summary") if chapter.get("memory_hash")==fingerprint else None)
        if summary:
            row["正文摘要"]=summary[:limit]
        elif body:
            row["正文摘录"]=(body if len(body)<=limit else body[:limit//2]+"……"+body[-limit//2:])
        rows.append(row)
    return rows


def ending_spans(p):
    seen = set()
    picked = []
    for chapter in list(p["chapters"][:3]) + list(p["chapters"][-3:]):
        num = chapter["number"]
        if num not in seen:
            seen.add(num)
            picked.append(chapter)
    return {f"E{chapter['number']}-{i}":(chapter["number"],row)
            for chapter in picked
            for i,row in enumerate(chapter["body"].splitlines(),1)
            if 4<=len(row)<=1000}


_DECISIVE_ACTION = re.compile(
    r"崩解|溃散|消散|湮灭|消失|断裂|破碎|破除|摧毁|解除|化解|消除|根除|斩断|剥离|破灭|"
    r"化为灰烬|灰飞烟灭|烟消云散|恢复|归位|了结|结清|兑现|作废|废除|落定|昭雪|团聚|重逢|成婚"
)
_TENTATIVE = re.compile(r"担心|担忧|害怕|恐怕|可能|暂时|暂缓|一时|只是压制|尚待|似乎|也许|如果|是否|万一|复发|反复")


def _promise_candidates(chapters, promise, focus=None):
    """Recall passages, never promote a result. Diversify by target and chapter."""
    description = promise["description"]
    terms = _promise_search_terms(promise) | {t.strip() for t in promise.get("keywords", []) if len(t.strip()) >= 2}
    # Long noun phrases are often split across lines or abbreviated in the prose.
    fragments = (part for part in _RECALL_TERM_BREAK.split(description) if 3 <= len(part) <= 20)
    pairs = {s[i:i+2] for s in fragments for i in range(len(s)-1)} - _RECALL_GENERIC_TERMS
    words = sorted(terms | pairs, key=lambda word: (-len(word), word))[:64]
    if not words:
        return []
    pattern = re.compile("|".join(map(re.escape, words)))
    due = promise["due"]
    matches = []
    for chapter in chapters:
        number, body = chapter["number"], chapter["body"]
        if not pattern.search(body):
            continue
        for sentence in _RECALL_SENTENCE.finditer(body):
            line = sentence.group().strip()
            hit = pattern.search(line)
            if not hit:
                continue
            start = max(0, hit.start()-70)
            excerpt = line[start:start+220]
            hits = set(pattern.findall(excerpt))
            topical = hits & terms
            outcome = _DECISIVE_ACTION.search(excerpt) or _RECALL_OUTCOME.search(excerpt)
            tentative = _TENTATIVE.search(excerpt) or _CONTRARY_EVIDENCE.search(excerpt) or _QUALIFIED_OUTCOME.search(excerpt)
            rank = (1 if tentative else 3 if outcome else 2, bool(topical),
                    sum(min(len(word), 6) for word in hits), bool(focus and number in focus), -abs(number-due))
            matches.append((rank, number, excerpt, hits))
    matches.sort(key=lambda item: item[0], reverse=True)
    chosen, seen, covered = [], set(), set()
    for diverse in (True,False):
        for rank, number, text, hits in matches:
            if (diverse and not hits-covered) or (not diverse and number in seen):
                continue
            chosen.append({"chapter":number,"quote":text})
            covered.update(hits)
            seen.add(number)
            if len(chosen) >= (8 if focus is not None else 5):
                return chosen
    return chosen


def _retry_context(p, previous, promise, candidates):
    """Expand only unresolved IDs, with fresh text from the current manuscript."""
    if not previous or previous.get("status") != "needs_verification":
        return None
    last = next((r for r in previous.get("promise_results", []) if r.get("id")==promise["id"]), {})
    if last.get("status") == "fulfilled":
        return None
    requested = {int(n) for n in re.findall(r"第\s*(\d{1,5})\s*章", str(last.get("reason","")))}
    requested.add(promise["due"])
    if type(last.get("chapter")) is int:
        requested.add(last["chapter"])
    targets = [r["chapter"] for r in candidates[:3]]
    targets.extend(sorted(n for n in requested if type(n) is int and 1 <= n <= len(p["chapters"])))
    excerpts = []
    for number in dict.fromkeys(targets):
        body = p["chapters"][number-1]["body"]
        quote = next((row["quote"] for row in candidates if row["chapter"]==number), "")
        anchor = max(0,body.find(quote)-160) if quote else max(0,len(body)-520)
        excerpts.append({"chapter":number, "quote":body[anchor:anchor+540]})
        if len(excerpts)>=6:
            break
    return {"id":promise["id"], "上次待核原因":str(last.get("reason",""))[:180], "原句上下文":excerpts}


def _payoff_pairs(p):
    return continuity_pairs(p["chapters"],inventory=False)


def _payoff_verdicts(p, value):
    """Do not turn a string match into a rewrite. Require an explicit comparison of both passages."""
    rows=value.get("payoff_comparisons")
    rows=rows if isinstance(rows,list) else []
    results,issues=[],[]
    for pair in _payoff_pairs(p):
        left,right=pair["left_chapter"],pair["right_chapter"]
        match=next((r for r in rows if isinstance(r,dict)
                    and type(r.get("left_chapter")) is int and type(r.get("right_chapter")) is int
                    and (r["left_chapter"],r["right_chapter"])==(left,right)), {})
        reason=match.get("reason")
        verdict=match.get("verdict")
        proof=ending_evidence(p,match)
        if (not isinstance(reason,str) or not reason.strip() or not proof or not left<=proof["chapter"]<=right
                or verdict not in ("distinct","repeated")):
            verdict="uncertain"
        else:
            results.append({"left_chapter":left,"right_chapter":right,"verdict":verdict,**proof,"reason":reason[:500]})
        if verdict!="distinct":
            issues.append({"chapter":right,"quote":pair["right_anchor"],
                           "related":[{"chapter":left,"quote":pair["left_anchor"]}],
                           "reason":f"对读第{left}、{right}章。"+(reason[:500] if verdict=="repeated" else pair["reason"]),
                           "payoff_verdict":verdict})
    return results,issues


def ending_prompt(p, *, previous=None):
    c=contract(p)
    all_spans=ending_spans(p)
    evidence=[]
    supplements=[]
    early_terms=set()
    prior={r["id"]:r for r in (previous or {}).get("promise_results",[]) if isinstance(r,dict) and "id" in r}
    for promise in c["promises"]:
        terms=promise.get("keywords",[])
        early_terms.update(terms)
        old=prior.get(promise["id"],{})
        focus=None
        if previous and old.get("status")!="fulfilled":
            focus={promise["due"]}
            if type(old.get("chapter")) is int:
                focus.add(old["chapter"])
        matches=_promise_candidates(p["chapters"],promise,focus)
        if extra:=_retry_context(p,previous,promise,matches):
            supplements.append(extra)
        evidence.append({"id":promise["id"],"候选原文（出现关键词不代表兑现）":matches})

    # Collect opening chapters (Ch 1-3) verifiable E-spans + final 2 chapters' full E-spans (no duplicate full-body dump).
    final_nums={ch["number"] for ch in p["chapters"][-2:]}
    opening_nums={ch["number"] for ch in p["chapters"][:3]} - final_nums
    opening_fact_quotes=set()
    for ch in p["chapters"][:3]:
        for f in (ch.get("plot_audit") or {}).get("facts", []):
            q=str(f.get("quote","")).strip()
            if len(q)>=4:
                opening_fact_quotes.add(q)
    selected_spans=[]
    for key,(number,text) in all_spans.items():
        if number in final_nums:
            selected_spans.append([key,number,text[:420]])
        elif number in opening_nums:
            if any(w and w in text for w in early_terms) or any(q in text for q in opening_fact_quotes):
                selected_spans.append([key,number,text[:320]])
    if opening_nums and not any(row[1] in opening_nums for row in selected_spans):
        fallback_opening = []
        for key,(number,text) in all_spans.items():
            if number in opening_nums:
                fallback_opening.append([key,number,text[:260]])
                if len(fallback_opening) >= 18:
                    break
        selected_spans = fallback_opening + selected_spans

    opening_review=p.get("opening_review") or {}
    opening_note=({
        "状态":opening_review.get("status",""),
        "总分":(opening_review.get("score") or {}).get("total"),
        "结论":str(opening_review.get("report",""))[:260],
    } if opening_review.get("report") else None)

    import editorial_profiles as profiles
    prof=profiles.resolve_book_profile(p)
    compact_bible={k:str(v)[:320] for k,v in (p.get("bible") or {}).items() if v}
    compact_master={k:(str(v)[:360] if isinstance(v,str) else v)
                    for k,v in (p.get("master_outline") or {}).items() if k!="volumes" and v}
    data={"作者题材与梗概":{"频道":prof["channel"],"主时空":prof["era_label"],"题材":p["genre"],
                        "题材簇":prof["overlay_label"],"题材重心":prof["writing_focus"],
                        "终局收束原则":profiles.endgame_guidance(p),
                        "梗概":str(p.get("seed",""))[:400],"设定":compact_bible},
          "总纲":compact_master,"核心承诺":c,
          "逐章摘要或摘录":ending_chapter_basis(p["chapters"], budget=9000),
          "开篇与终章原文编号（编号、章号、原文）":selected_spans,
          "必须逐个返回的ID":[promise["id"] for promise in c["promises"]],
          "兑现证据候选":evidence}
    if opening_note:
        data["开篇盲测已核实记录"]=opening_note
    if supplements:
        data["上轮待核承诺定点补证"]=supplements
    if pairs:=_payoff_pairs(p):
        data["两次最终兑现待比对的原句"]=pairs
    he_check=""
    if rule := required_ending_rule(p):
        he_check=("\n"+rule
                  +f"必须单独核对 {HE_PROMISE_ID}，用最后两章的实际结果举证。结局悲剧、苦乐参半或主角没有得到明确好归宿时填 unfulfilled。"
                  "原文只说以后会好、无法确认结果时填 uncertain。\n")
    from context_builder import fit_prompt_budget
    data=fit_prompt_budget(data, max_chars=30000)
    shape={"status":"passed / needs_revision / needs_verification","report":"结论和依据",
           "checks":dict.fromkeys(END_CHECKS,True),
           "promise_results":[{"id":"逐一对应核心承诺ID","status":"fulfilled / unfulfilled / uncertain",
                                "chapter":total(p),"quote":"实际兑现的正文原句或E编号，不能用计划或摘要","reason":"说明兑现或缺失",
                                "additional_evidence":[{"chapter":1,"quote":"同一承诺其他阶段的原句，无则返回空数组"}]}],
           "issues":[{"chapter":total(p),"reason":"需要修改的具体情节","quote":"本章原句，可空"}]}
    if pairs:
        shape["payoff_comparisons"]=[{"left_chapter":pairs[0]["left_chapter"],"right_chapter":pairs[0]["right_chapter"],
            "verdict":"每组各填一次。不同阶段、对象或有复发依据填 distinct，重复兑现填 repeated，不确定填 uncertain",
            "chapter":"能证明区别或重复的章号（整数）","quote":"对应正文原句","reason":"对读两处，说明区别或矛盾"}]
    return (f"只核对结局是否兑现核心承诺、主角选择与{'所得' if is_male(p) else '代价'}、题材体验与关键伏笔。"
            "promise_results 按「必须逐个返回的ID」逐个填，每个 ID 原样抄一遍、只出现一条；"
            "一个承诺涉及多处内容时，将理由合并到同条 reason，quote 选择最能证明兑现的原句。"
            "每条引文的 chapter 都填原文所在章号，逐段核对 additional_evidence 和待核承诺定点补证。"
            "区分阶段压制、解除一个诱因和彻底根除。两章均宣告同一承诺最终兑现时，逐句对照对象、代价与复发原因，"
            "排除回忆和转述后，若无新原因却再次完成同一不可逆结果，列出两处引文并判需修订。"
            "必须逐一核对核心承诺。可把「开篇与终章原文编号」中的 E 编号（如 E1-5、E152-40）直接填入 quote，由程序还原原句；"
            "若某条核心承诺明确属于开篇/前三章/前卷的阶段性承诺，且「开篇与终章原文编号」或「兑现证据候选」已有对应章节原句或 E1/E2/E3 编号佐证，应直接判定 fulfilled，绝不要因前期承诺未在终章重复而判 uncertain 或要求重写大结局！"
            "若证据在中段章节，quote 需逐字复制「兑现证据候选」中的该章原句。词频或提到求婚不能代替真的求婚。"
            "以番茄完本读者的阅读体验核对：读完最后一章，读者应能说出主冲突最后怎么解决、"
            "主角的选择与结果，以及与题材有关的关键关系归宿。逐项核对终章正文，再把这几项写入报告。"
            "仅留一句感悟、明天再查或另开主冲突，不能算收束；交代清楚必要结果后可以保留生活感。"
            "检查重复执行同一剧情功能、题材漂移、结尾新开待查事项。"
            "主线或必要承诺缺失填needs_revision；证据不足填needs_verification；只有全通过才passed。"
            "issues定位应修章节；不要修改正文，不评价签约。"+he_check+"\n输出JSON结构："+packed(shape)
            +"\n作品资料：\n"+packed(data))


def ending_evidence(p, row):
    n=row.get("chapter")
    q=row.get("quote","") or row.get("quote_ref","") or row.get("evidence_id","")
    if isinstance(q,str):
        identifier=q.strip().strip("【】[]`")
        if re.fullmatch(r"E\d+-\d+",identifier):
            evidence=ending_spans(p).get(identifier)
            if evidence and (type(n) is int and n==evidence[0] or n is None or n==""):
                return {"chapter":evidence[0],"quote":evidence[1]}
            return None
        q=q.strip()
    if (type(n) is int and 1<=n<=len(p["chapters"]) and isinstance(q,str)
            and 4<=len(q)<=1000 and q in p["chapters"][n-1]["body"]):
        return {"chapter":n,"quote":q}
    return None


_MISSING_ENDING_QUOTE = "缺少可追溯的正文原句。"
_CITATION_ONLY_REASON = re.compile(
    r"漏[摘引]|(?:缺少|未提供|未摘录|未找到|未能找到).{0,16}(?:原句|引文|引用|E编号)"
    r"|(?:原句|引文|引用|E编号|E\d+-\d+).{0,16}(?:缺失|不匹配|不一致|无法匹配|无法核验|无法对应|对不上)"
)
_NEGATIVE_ENDING_REPORT = re.compile(
    r"(?:尚未|仍未|还未|未能|没有|没能|未)(?:被|能|得到|彻底|完全|明确|正式|充分|真正|妥善){0,3}"
    r"(?:兑现|回收|收束|完成|解决|落实|写完|写齐|写到|写出|闭环)"
    r"|(?:主线|核心伏笔|结局|承诺).{0,10}(?:尚未|未能|没有)"
    r"(?!.{0,8}(?:摘录|给出|提供|找到)).{0,8}(?:兑现|回收|收束|完成|解决)"
    r"|(?:主线|核心伏笔|结局|承诺).{0,8}(?:仍然?|尚|还)?缺失"
    r"|(?:需要|必须|仍需).{0,6}(?:修改|重写|补写|修订)(?:终章|结局)"
    r"|\b(?:unfulfilled|unresolved|not (?:yet )?(?:fulfilled|resolved|completed))\b",
    re.IGNORECASE,
)
_NO_OPEN_ENDS = re.compile(
    r"(?<![并非不难绝])(?:无|没有|不存在|未发现|未留下)(?:任何|其他|明显的?)?"
    r"未(?:能|被|完全|妥善)?(?:收束|兑现|回收|解决|完成|闭环)的?(?:悬念|伏笔|问题|承诺|支线|主线|情节|矛盾)"
)


def _ending_report_text(report):
    # Mask only the negated noun phrase. An actual unresolved clause elsewhere
    # in the same report must still prevent acceptance.
    return _NO_OPEN_ENDS.sub("。",report)


_OUTCOME_VERB = (
    r"攻克|达标|投产|量产|交付|归还|夺回|结清|签署|签订|解除|销毁|找到|撤销|"
    r"落网|伏法|判决|生效|公开|交还|团聚|追回|起航|定型|收回|接管|下线|"
    r"取回|找回|胜诉|到账|入账|付清|批量生产|国产化"
)
_TEST_KIND = r"测试|抽检|检验|验收|认证"
_TEST_TYPE = r"(?:出厂|可靠性|满载|质量|最终|国家级|整机|性能)?"
_RECALL_TERM_BREAK = re.compile(
    r"第[一二三四五六七八九十百\d]+[卷章]|当庭|彻底|最终|正式|核心|关键|必须|成功|已经|"
    r"解决|实现|打破|完成|退场|出局|迫使|获得|打败|交给|送回|送还|揭开|揭穿|揭露|查明|查清|公布|"
    r"回收|兑现|旧敌|外资|技术|封锁|自主量产|[与及和的将把并]|[^\w]+|"
    rf"{_OUTCOME_VERB}|(?:通过了?)?{_TEST_TYPE}(?:{_TEST_KIND})"
)
_RECALL_GENERIC_TERMS = frozenset((
    "主线", "主角", "女主", "男主", "角色", "人物", "反派", "结局", "圆满", "剧情", "故事", "归宿", "好归宿",
    "承诺", "伏笔", "关系", "冲突", "问题", "结果", "证据", "原文", "正面人物", "具体",
    "公司", "工厂", "产品", "项目", "对手", "协议", "计划", "任务", "行动", "目标",
))
_RECALL_SENTENCE = re.compile(r"[^。！？!?]+[。！？!?]*[”’」』]?")
_RECALL_OUTCOME = re.compile(
    r"(?:均|都|全部|双双)?(?P<done>已经|已|终于|最终|成功|正式|当场|当庭)?(?:全部|顺利|提前|彻底|正式)?"
    rf"(?:通过(?P<tested>了)?{_TEST_TYPE}(?P<test>{_TEST_KIND})"
    rf"|(?:(?:完成|实现)(?P<achieved>了)?)?(?P<verb>{_OUTCOME_VERB})(?P<acted>了)?)"
)
# Explicit contradictions also disqualify a model's literal citation. Ordinary model
# judgments need not use the narrow vocabulary required for a local promotion.
_CONTRARY_EVIDENCE = re.compile(
    r"[?？吗呢]|是否|能否|可否|难道|莫非|岂非|怎会|何曾|"
    r"不曾|未曾|尚未|仍未|还未|未能|并未|从未|没能|毫无|绝非|并非|"
    rf"(?:没(?:有)?|不|未|无法)(?:真正|正式|成功|顺利|已经|已)?(?:通过|完成|实现|{_OUTCOME_VERB})"
)
_QUALIFIED_OUTCOME = re.compile(
    r"倘若|若是|如果|假如|假设|只要|一旦|即使|除非|万一|要是|假使|假若|否则|"
    r"打算|计划|准备|即将|有望|预期|预计|估计|预告|预测|声称|据称|宣称|谎称|"
    r"听说|据说|传说|听闻|传闻|传言|谣言|网传|据悉|据传|据报道|扬言|造谣|"
    r"谣传|辟谣|谎报|撒谎|愿望|但愿|梦里|梦中|猜想|断言|谁敢|盼望|奢望"
)
_RECALL_PENDING = re.compile(
    r"不|未|没|无从|无法|尚无|并无|绝无|非但|差点|险些|失败|落空|被否|否认|否定|"
    r"倘|若|或许|可能|大概|似乎|也许|应该|恐怕|究竟|到底|为何|何时|怎么|"
    r"力争|争取|期待|希望|拟|将|明天|明日|后天|明年|日后|下周|下月|下个|"
    r"即刻|届时|马上|快要|就要|定于|正在|还在|要求|必须|务必|命令|下令|禁止|假装|"
    r"还需|有待|尚待|待定|草案|意向|承诺|保证|目标|幻想|设想|想象|梦见|以为|"
    r"称|说|报道|宣告|表示|声言|猜测|怀疑|认为|宣扬|"
    r'告诉|强调|答应|听到|传出|谎言|虚假|造假|[“”‘’「」『』"]'
)
# A noun at the end of an arbitrary clause can be embedded in a wish, a
# quotation or a claim. Admit only recognized modifiers for automatic proof.
_RESULT_MODIFIERS = re.compile(
    r"(?:这|那|该|首批|首款|新一代|新一批|最后一批|第[一二三四五六七八九十\d]+批|"
    r"国产的?|自研的?|自主研发的?|自主生产的?|试制的?|本厂的?|我们的?)*"
)
_RESULT_TIME = re.compile(r"^(?:当天|当日|当晚|翌日|次日|昨天|今天|今日|同日|本月)[，,]?\s*")


def _doubtful_citation(quote, body=None):
    if _CONTRARY_EVIDENCE.search(quote):
        return True
    if not _RECALL_OUTCOME.search(quote):
        return False
    # A shortened verbatim excerpt can leave out "据称" or a trailing "吗？".
    source = body or quote
    start = source.find(quote)
    for sentence in _RECALL_SENTENCE.finditer(source):
        if sentence.start() >= start + len(quote):
            break
        if sentence.end() > start and _RECALL_OUTCOME.search(sentence.group()):
            if _CONTRARY_EVIDENCE.search(sentence.group()) or _QUALIFIED_OUTCOME.search(sentence.group()):
                return True
    return False


def _unsafe_recall_sentence(text):
    return _CONTRARY_EVIDENCE.search(text) or _QUALIFIED_OUTCOME.search(text) or _RECALL_PENDING.search(text)


def _promise_search_terms(promise):
    def specific(term):
        return bool(re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9]{2,24}", term)
                    and not term.isdecimal() and term not in _RECALL_GENERIC_TERMS)

    keywords = [term.strip() for term in promise.get("keywords", [])]
    terms = {part for word in keywords for part in _RECALL_TERM_BREAK.split(word) if specific(part)}
    description = promise["description"]
    fragments = [description]
    if terms:
        known_terms = "|".join(map(re.escape, sorted(terms, key=lambda term: (-len(term), term))))
        fragments = re.split(known_terms, description)
    for phrase in fragments:
        terms.update(term for term in _RECALL_TERM_BREAK.split(phrase) if len(term) <= 6 and specific(term))
    return {term for term in terms if not any(term != other and term in other for other in terms)}


def _confirmed_targets(quote, previous, description, targets):
    """Return the literal subject/object of a completed, promise-specific outcome."""
    clause = _RESULT_TIME.sub("", quote.strip().rstrip("。！!"))
    outcome = _RECALL_OUTCOME.search(clause)
    if not outcome or not any(outcome.group(k) for k in ("done", "tested", "achieved", "acted")):
        return None
    if _unsafe_recall_sentence(quote):
        return None
    action = outcome["test"] or outcome["verb"]
    # Passing acceptance or entering production can substantiate industrialization.
    # A different completed action involving the same nouns cannot.
    if action not in description and not (
            "国产化" in description and action in {"投产", "量产", "批量生产", "验收", "认证", "下线"}):
        return None
    before, after = clause[:outcome.start()], clause[outcome.end():]
    if after:
        if not outcome["test"] and re.fullmatch(r"[\u3400-\u9fff·]{0,6}", before) and targets.fullmatch(after):
            return after, False
        return None
    if (subject := targets.search(before)) and _RESULT_MODIFIERS.fullmatch(before[:subject.start()]):
        return subject.group(), False
    # A pronoun may only refer to the immediately preceding, explicitly named pair.
    if (previous and re.fullmatch(r"(?:这)?两(?:者|件样品|项产品|件产品|种产品)", before)
            and not _unsafe_recall_sentence(previous)):
        source = previous.strip().rstrip("。！!")
        delivered = re.search(r"(?:送进|送到|送往|送交)(?:检测室|实验室|质检室|车间)$", source)
        if delivered:
            source = re.sub(r"^[\u3400-\u9fff·]{1,6}把", "", source[:delivered.start()])
        if (pair := targets.search(source)) and _RESULT_MODIFIERS.fullmatch(source[:pair.start()]):
            return pair.group(), True
    return None


def _auto_recall_promise_evidence(p, promise, *, cited=None):
    """Search prose, or recheck only the literal passages in a saved receipt."""
    terms = _promise_search_terms(promise)
    if len(terms) < 2:
        return None
    pattern = re.compile("|".join(map(re.escape, sorted(terms, key=lambda term: (-len(term), term)))))
    targets = re.compile(rf"(?:{pattern.pattern})(?:(?:和|与|及|、|以及)(?:{pattern.pattern}))*$")
    due = promise["due"]
    volumes = (p.get("master_outline") or {}).get("volumes") or []
    start, end = next(((v["start"], v["end"]) for v in volumes
                       if isinstance(v, dict) and type(v.get("start")) is int and type(v.get("end")) is int
                       and v["start"] <= due <= v["end"]), (due, due))
    chapters = sorted(p["chapters"], key=lambda ch: (
        not start <= ch["number"] <= end, abs(ch["number"] - due), -ch["number"]))
    single_hits = {}
    for chapter in chapters:
        if cited is not None and not any(row["chapter"] == chapter["number"] for row in cited):
            continue
        body = chapter["body"]
        if not pattern.search(body):
            continue
        previous = None
        for sentence in _RECALL_SENTENCE.finditer(body):
            quote = sentence.group()
            match = _confirmed_targets(quote, previous.group() if previous else "", promise["description"], targets)
            preceding, previous = previous, sentence
            if not match:
                continue
            target, use_previous = match
            hits = set(pattern.findall(target))
            if use_previous and len(hits) != 2:
                continue
            candidate = body[preceding.start():sentence.end()] if use_previous else quote
            row = {"chapter": chapter["number"], "quote": candidate.strip()}
            if (cited is not None and row not in cited) or ending_evidence(p, row) != row:
                continue
            if hits == terms:
                return row
            if len(hits) == 1 and len(target) >= 3:
                single_hits.setdefault(target, row)
    if len(terms) == 2 and single_hits.keys() == terms:
        primary, other = single_hits.values()
        return {**primary, "additional_evidence": [other]}
    return None


def merge_promise_result(p, rows, promise=None):
    states={r["status"] for r in rows}
    merged=dict(rows[0])
    if len(states)>1:
        return {"id":merged["id"],"status":"uncertain","reason":"同一承诺的多条审核结论互相冲突。"}, False
    if merged["status"]!="fulfilled":
        return merged,True
    cited=[proof for row in rows if (proof:=ending_evidence(p,row))]
    if not cited:
        reason="自动补证原句已失效。" if merged.get("auto_recalled") else _MISSING_ENDING_QUOTE
        return {"id":merged["id"],"status":"uncertain","reason":reason},False
    merged.pop("additional_evidence",None)
    for result in rows:
        extras=result.get("additional_evidence",[])
        if not isinstance(extras,list) or len(extras)>24:
            return {"id":merged["id"],"status":"uncertain","reason":"补充引文列表无效。"},False
        for row in extras:
            if not isinstance(row,dict) or not (proof:=ending_evidence(p,row)):
                return {"id":merged["id"],"status":"uncertain","reason":"补充引文与对应章号的正文不一致。"},False
            cited.append(proof)
    if any(_doubtful_citation(proof["quote"],p["chapters"][proof["chapter"]-1]["body"]) for proof in cited):
        return {"id":merged["id"],"status":"uncertain","reason":"引文含疑问、否定或未确认的结果，需核实。"},False
    if merged.get("auto_recalled") and not (
            promise and _auto_recall_promise_evidence(p,promise,cited=cited)):
        return {"id":merged["id"],"status":"uncertain","reason":"自动补证原句已失效或不完整。"},False
    merged.update(cited[0])
    dedup={(r["chapter"],r["quote"]):r for r in cited}
    if len(dedup)>1:
        merged["additional_evidence"]=list(dedup.values())[1:25]
    return merged,True


_NEGATIVE_PROMISE_REASON = re.compile(
    r"未兑现|尚未兑现|没有兑现|未能兑现|未完成|尚未完成|证据不足|缺少证据|无法核实|待核实|未落实|缺失"
)
_POSITIVE_PROMISE_REASON = re.compile(r"判为已兑现|已兑现|已落实|得到落实|完整兑现|圆满收束")


def normalize_promise_results(results, allowed_ids, *, p=None, top_passed=False):
    aliases={"兑现":"fulfilled","已兑现":"fulfilled","已完成":"fulfilled","met":"fulfilled",
             "passed":"fulfilled","pass":"fulfilled","true":"fulfilled","yes":"fulfilled","落实":"fulfilled",
             "未兑现":"unfulfilled","未完成":"unfulfilled","not_fulfilled":"unfulfilled","unmet":"unfulfilled",
             "failed":"unfulfilled","violated":"unfulfilled","false":"unfulfilled","no":"unfulfilled",
             "待核实":"uncertain","证据不足":"uncertain","不确定":"uncertain","unknown":"uncertain"}
    if isinstance(results,dict):
        results=[row | {"id":key} if isinstance(row,dict) else {"id":key,"status":row}
                 for key,row in results.items()]
    if not isinstance(results,list) or len(results)>72:
        raise ValueError("完结核对结果数组无效")
    found=[]
    for index,row in enumerate(results,1):
        if not isinstance(row,dict):
            raise ValueError(f"第{index}条承诺兑现结果不是对象")
        key=row.get("id",row.get("promise_id"))
        raw_status=None
        for sk in ("status","result","state","verdict","状态","兑现状态"):
            val=row.get(sk)
            if val is not None and (not isinstance(val,str) or val.strip()):
                raw_status=val
                break
        if isinstance(raw_status,bool):
            status="fulfilled" if raw_status else "unfulfilled"
        elif isinstance(raw_status,str):
            status=raw_status.strip().lower()
            status=aliases.get(status,status)
        else:
            status=None
        reason_txt=str(row.get("reason") or "")
        if isinstance(key,str):
            key=key.strip()
        # A literal E-reference establishes provenance only. Automatic status
        # recovery must satisfy the same result test as automatic quote recovery.
        if p is not None and status in (None,"uncertain") and (proof:=ending_evidence(p,row)):
            promise=allowed_ids.get(key) if isinstance(allowed_ids,dict) and isinstance(key,str) else None
            if (top_passed and promise and key!=HE_PROMISE_ID and not _NEGATIVE_PROMISE_REASON.search(reason_txt)
                    and not _doubtful_citation(reason_txt)
                    and (status is None or _POSITIVE_PROMISE_REASON.search(reason_txt))
                    and _auto_recall_promise_evidence(p,promise,cited=[proof])):
                status="fulfilled"
                row=row | {"auto_recalled":True}
            else:
                status="uncertain"
        if not isinstance(key,str) or status not in ("fulfilled","unfulfilled","uncertain"):
            raise ValueError(f"第{index}条承诺兑现结果缺少ID或明确status（必须填写 fulfilled / unfulfilled / uncertain）")
        if key not in allowed_ids:
            comparable=re.sub(r"[-_\s]+","-",key.casefold())
            matches=[identifier for identifier in allowed_ids
                     if re.sub(r"[-_\s]+","-",identifier.casefold())==comparable]
            if len(matches)!=1:
                raise ValueError(f"第{index}条承诺兑现结果使用了未列出的ID")
            key=matches[0]
        found.append(row | {"id":key,"status":status})
    return found


def validate_ending(p,v,*,previous=None):
    if isinstance(v,dict) and "report" not in v:
        v=next((v[key] for key in ("result","data","ending_audit")
                if isinstance(v.get(key),dict) and "report" in v[key]),v)
    if not isinstance(v,dict) or not isinstance(v.get("report"),str) or not v["report"].strip():
        raise ValueError("完结核对缺少报告")
    status=v.get("status","needs_verification")
    checks=v.get("checks",{})
    if isinstance(status,str):
        status={"通过":"passed","待修订":"needs_revision","待核实":"needs_verification"}.get(status,status)
    if status not in ("passed","needs_revision","needs_verification"):
        raise ValueError("完结核对状态无效")
    valid_checks = isinstance(checks,dict) and all(type(checks.get(k)) is bool for k in END_CHECKS)
    if not valid_checks:
        checks = {}
        status = "needs_verification"
    results=v.get("promise_results",[])
    issues=v.get("issues",[]) if valid_checks else []
    if not isinstance(issues,list) or len(issues)>30:
        raise ValueError("完结核对结果数组无效")
    issues=[dict(issue) if isinstance(issue,dict) else issue for issue in issues]
    final=total(p)
    if len(p["chapters"])>=final:
        lines=p["chapters"][final-1]["body"].strip().splitlines()
        last=lines[-1].strip() if lines else ""
        footer=last.strip("（）()【】[]*。！! ")
        if re.fullmatch(r"(?:本书|全文)?(?:未完待续|下章继续|敬请期待下章)",footer):
            status="needs_revision"
            checks=dict(checks,main_conflict=False)
            if not any(isinstance(i,dict) and i.get("chapter")==final and i.get("quote")==last for i in issues):
                issues.append({"chapter":final,"reason":"全书末章仍有明确的待续提示，需要把终局写完再提交。","quote":last})
    if not valid_checks:
        return {"version":VERSION,"status":status,"report":v["report"],"checks":checks,"issues":issues,"promise_results":[]}
    group_by_id={}
    promises=contract(p)["promises"]
    promises_by_id={row["id"]:row for row in promises}
    report_text=_ending_report_text(v["report"])
    negative_report=bool(_NEGATIVE_ENDING_REPORT.search(report_text))
    can_recall=(status!="needs_revision" and all(checks[k] for k in END_CHECKS) and not negative_report
                and not _doubtful_citation(report_text))
    normalized=normalize_promise_results(results,promises_by_id,p=p,top_passed=status=="passed" and can_recall)
    can_recall=can_recall and not any(row["status"]=="unfulfilled" for row in normalized)
    allow_prior=can_recall and status=="passed" and not issues
    missing_reasons={row["id"]:"核心承诺尚未取得兑现证据："+row["description"] for row in promises}
    recalled_reasons=set()
    # The caller verifies both manuscript and promise fingerprints. Only reuse
    # literal evidence for a fresh affirmative finding with a missing quotation.
    prior={row["id"]:row for row in (previous or {}).get("promise_results",[])
           if isinstance(row,dict) and row.get("status")=="fulfilled" and row.get("id") in promises_by_id}
    byid={}
    for r in normalized:
        group_by_id.setdefault(r["id"],[]).append(r)
    for identifier,rows in group_by_id.items():
        merged,proved=merge_promise_result(p,rows,promises_by_id[identifier])
        if can_recall and identifier!=HE_PROMISE_ID and merged["status"]=="uncertain":
            reasons=[str(row.get("reason") or "") for row in rows]
            citation_gap=(merged.get("reason")==_MISSING_ENDING_QUOTE
                          and all(not _NEGATIVE_PROMISE_REASON.search(reason) or _CITATION_ONLY_REASON.search(reason)
                                  for reason in reasons))
            if proved and all(_CITATION_ONLY_REASON.search(reason) for reason in reasons):
                citation_gap=not any(ending_evidence(p,row) for row in rows)
            if citation_gap and not any(_NEGATIVE_ENDING_REPORT.search(reason) or _doubtful_citation(reason)
                                        for reason in reasons):
                old=prior.get(identifier)
                reused=False
                if (old and allow_prior and all(row["status"]=="fulfilled" for row in rows)
                        and not any(row.get("quote") or row.get("ref") for row in rows)):
                    saved,ok=merge_promise_result(p,[old],promises_by_id[identifier])
                    if ok and saved["status"]=="fulfilled":
                        merged={**saved,"reused_evidence":True}
                        proved=reused=True
                if not reused and (proof:=_auto_recall_promise_evidence(p,promises_by_id[identifier])):
                    merged={"id":identifier,"status":"fulfilled",**proof,"auto_recalled":True,
                            "reason":"已由正文自动检索补齐原句证据"}
                    proved=True
                    recalled_reasons.update((_MISSING_ENDING_QUOTE+" 承诺ID："+identifier,missing_reasons[identifier]))
        if (identifier==HE_PROMISE_ID and merged["status"]=="fulfilled"
                and merged.get("chapter",0)<max(1,final-1)):
            merged={"id":identifier,"status":"uncertain","reason":"圆满结局需要最后两章的实际结果作为证据。"}
            proved=False
        byid[identifier]=merged
        if not proved:
            if status!="needs_revision":
                status="needs_verification"
            issues.append({"chapter":final,"reason":merged["reason"]+" 承诺ID："+identifier,"quote":""})
    if recalled_reasons:
        # A saved audit may already contain these locally generated citation blockers.
        issues=[issue for issue in issues if not (isinstance(issue,dict) and issue.get("chapter")==final
                and not issue.get("quote") and isinstance(issue.get("reason"),str) and issue["reason"] in recalled_reasons)]
    for promise in promises:
        r=byid.get(promise["id"])
        if promise["mandatory"] and (not r or r["status"]!="fulfilled"):
            status=("needs_revision" if status=="needs_revision" or r and r["status"]=="unfulfilled"
                    else "needs_verification")
            issues.append({"chapter":final,"reason":missing_reasons[promise["id"]],"quote":""})
    if status=="needs_verification" and recalled_reasons and not issues:
        status="passed"
    for i in issues:
        if not isinstance(i,dict) or type(i.get("chapter")) is not int or not 1<=i["chapter"]<=total(p) or not isinstance(i.get("reason"),str):
            raise ValueError("完结问题没有有效章节和原因")
        q=i.get("quote","")
        if q:
            cited=ending_evidence(p,i)
            if not cited:
                i["quote"]=""
                i["reason"]+="（该引文无法对应原文，需进一步核对。）"
                if status=="passed":
                    status="needs_verification"
            else:
                i["quote"]=cited["quote"]
    if status=="passed" and (issues or not all(checks[k] for k in END_CHECKS)):
        status="needs_revision"
    if status=="passed" and negative_report:
        status="needs_verification"
        issues.append({"chapter":total(p),"reason":"报告文字与通过状态冲突，必须重新核对。","quote":""})
    comparisons,conflicts=_payoff_verdicts(p,v)
    for conflict in conflicts:
        if conflict not in issues:
            issues.append(conflict)
        if conflict["payoff_verdict"]=="repeated":
            status="needs_revision"
        elif status=="passed":
            status="needs_verification"
    return {"version":VERSION,"status":status,"report":v["report"],"checks":checks,
            "promise_results":list(byid.values()),"issues":issues,
            **({"payoff_comparisons":comparisons} if comparisons else {})}


def plan_report(p):
    a=p.get("plan_audit",{})
    labels={"passed":"通过（模型判断）","needs_revision":"待修订","needs_verification":"待核实"}
    c=a.get("contract",{})
    rows=["总纲验收："+labels.get(a.get("status"),"尚未验收"),a.get("report",""),
          "\n题材承诺："+c.get("genre_promise","")]
    if a and a.get("fingerprint")!=source_hash(p):
        rows.insert(0,"计划或作者设定已改变，以下记录需要重新核对。")
    rows.append("\n核心承诺")
    rows.extend(f"第{r['due']}章前：{r['description']}（{'必须兑现' if r['mandatory'] else '可选'}）" for r in c.get("promises",[]))
    rows.append("\n关键节点")
    rows.extend(f"第{r['chapter']}章／第{r['volume']}卷：{r['description']}" for r in c.get("milestones",[]))
    rows.extend("问题："+i["reason"] for i in a.get("issues",[]))
    return "\n".join(rows)
