"""Deterministic, network-free provider for the desktop demonstration."""
from __future__ import annotations

import json
import re
import threading

import editorial_profiles as profiles
import ideation
import narrative_gate as narrative
import opening_review
import plot_integrity as plot
import reader_response
import serial_stage_review
import short_story
from workbench import BIBLE, MODELS, Problem, count


TITLES = (
    "最后一张存根", "零点交接簿", "停摆的钟", "雨里的签字", "放在桌上的钥匙",
    "玻璃门外的人", "两面纸", "未完成的一栏", "把名字写回去",
)
SCENES = (
    "窗外的雨停了一阵。姜禾把两份旧纸摊在灯下，轻声说：“罗琴，你把纸翻过去看背面的压痕，两条折线正好接在一处。”罗琴凑近瞅了两眼，皱眉答道：“怪不得原件边角发毛，有人连夜换过夹页。”",
    "褪色的墨迹几乎看不清。罗琴伸手想提笔标注，姜禾按住她的手腕：“别在原件上留新痕，抄件放在左边就行。”罗琴收回钢笔，抬头问道：“那签收日期到底差了几个钟头？”",
    "签字人站在玻璃门外迟疑不进。姜禾抬手敲了敲桌面：“门没锁，进来把这一栏核对清楚，耽误不了你五分钟。”对方松开门把手，低声反问：“我带来的旧信封你们还留着没有？”",
    "走廊的广播突然报起整点。罗琴拿信封压住纸角，压低声音说：“你听，报时和值班表上的钟差着整整一刻钟。”姜禾把怀表摆到台灯下，冷笑道：“就是这一刻钟，把经手人绕了出去。”",
    "桌旁的木椅挡着半扇门缝。姜禾挪开椅子请对方坐下：“东西你带在身上，拿出来当面照着号对一遍，省得事后扯皮。”来人站在原地没坐，摸出折成方块的旧票据：“先说好，对完了我得拿回去。”",
    "雨点又拍打起窗玻璃。罗琴看一眼空着的签名栏，急切地问：“现在派人去渡口拦，还来得及截住那辆货车吗？”姜禾摇头把纸推回去：“急没用，先把这行字的经手人落定，再去堵门才站得住脚。”",
    "门边挂着的旧挂钟滴答走得偏快。姜禾踮脚卸下干电池，指着表盘说：“两次响铃我都拿自己的表记了时分，绝不会听岔。”罗琴翻开厚本子接话：“那就别听他们编的旧说辞，直接对当天值班人。”",
    "灯影斜落在档案袋封底。姜禾抽出一张薄得透光的纸片，扬声喊道：“罗琴，别走，快来看这张夹在封底里的旧凭据！”罗琴折返回来接过纸片，脸色一变：“上回清点库房时，这张纸明明不在里面。”",
    "楼道里传来凌乱的脚步声。姜禾迅速把原件收进牛皮袋，吩咐道：“待会儿不管谁来催，先让他报清经手时间和交接人。”罗琴点了点头，顺手拉紧窗帘：“放心，没有本人当面核字，一页纸我都不会交出去。”",
    "茶杯里的热气早散了。来人盯着桌面沉默良久，终于叹气道：“那晚雨太大，确实是我图省事没对时间就盖了印。”姜禾把笔递到他手边，平静地说：“认了就好，把真实经过写清签上名，剩下的责任各自扛。”",
)
LAST_SENTENCE = "所有记录都核对清楚了，姜禾把签了名的存根归还给罗琴。"


def _payload(prompt, separator):
    _, found, raw = prompt.partition(separator)
    if not found:
        raise Problem("离线演示没有识别到本次任务的资料格式。")
    return json.JSONDecoder().raw_decode(raw.lstrip())[0]


def _outline(number):
    return f"第 {number} 组演示情节。姜禾核对存根上的时间，请罗琴见证差异，以公开签字承担下一步查证的责任。"


def _body(number, target, ending=False, repaired=False):
    opening = (
        "姜禾把误抄的时刻划掉，当面出示原件。"
        if repaired else "姜禾把调度记录交给罗琴，当面指出签收时刻写反了。"
    )
    if number>1 and not repaired:
        opening = f"姜禾把第{number}份记录交给罗琴，指出第{number}处签收时刻写反了。"
    closing = LAST_SENTENCE if ending else f"罗琴没有接纸。她指着第{number}份记录问：“谁愿意在第{number}栏签名？”"
    lead=f"姜禾翻开第 {number} 份记录。"
    rows = [lead,opening]
    length = count(lead + opening + closing)
    for step in range(target):
        # Additional records have distinct evidence. Recycling entire scenes
        # or embedding out-of-story chapter labels would fail the prose gate.
        if number == 1 and step < len(SCENES):
            tagged = SCENES[step]
        else:
            record = number*1000 + step
            file = ("清单","签收簿","存根","信封","发货单","记录册","收条","值班表")[step % 8]
            place = ("东门","西门","南街","渡口","库房","路口","车站","北街","桥边")[step % 9]
            tagged = (f"姜禾抽出{record}号{file}，指了指{place}的印章：“{record}号是谁签的？”"
                      f"罗琴翻到第{record}页：“{place}的值班人写了{record}，比{file}上的数目多了{step+1}。"
                      f"去问{place}的见证人，找出{record}号原件。”")
        if length + count(tagged) > target:
            remainder = target-length
            if remainder > 19:
                # Leave a narrow margin for examples that add a final note.
                note = f"姜禾在第{number}本册子上"
                details = ("核对墨迹","翻过封面","写下日期","看过签名","理好书页","点清凭证",
                           "标出疑点","拭去水渍","对照旧印","翻回首页","压平折痕","收好单据","合上封皮")
                stride = 1+(number-1)%(len(details)-1)
                actions = [details[(index*stride)%len(details)] for index in range(len(details))]
                rows.append(note+"，".join(actions[:max(1,(remainder-len(note))//5)])+"。")
            break
        rows.append(tagged)
        length += count(tagged)
    return "\n".join(rows + [closing])


def _plan_audit(context):
    total = context["完结章"]
    plan = context["总纲"]
    anchors = sorted({int(n) for n in re.findall(r"第\s*(\d+)\s*章", plan.get("throughline", ""))} | {total})
    milestones = []
    for number in anchors[:40]:
        for i, volume in enumerate(plan["volumes"], 1):
            if volume["start"] <= number <= volume["end"]:
                milestones.append({"id": f"demo-{number}", "chapter": number, "volume": i,
                                   "description": "演示规划节点", "global_quote": "", "volume_quote": ""})
                break
    return {
        "status": "passed", "checks": dict.fromkeys(narrative.PLAN_CHECKS, True),
        "report": "离线演示：已走通结构化总纲验收。",
        "contract": {
            "genre_promise": "演示人物通过可以核对的纸面记录解决冲突。",
            "promises": [{"id": "demo-ending", "description": "查清记录并归还签字存根",
                          "due": total, "mandatory": True, "keywords": ["存根", "归还"]}],
            "milestones": milestones, "entities": [],
        },
        "issues": [],
    }


def _demo_lens(chapter, spans, score=80):
    # Only describe the known demonstration scene when it actually appears in the sample.
    pair = next(((ref, s) for ref, s in spans.items() if "签收时刻写反" in s), None)
    if not pair:
        if not spans:
            return {"read_on": {"verdict":"unverified"}, "skim":{"urge":"unknown"}}
        ref, sample = next(iter(spans.items()))
        excerpt = sample.strip()[:28]
        return {"read_on":{"score":score,"chapter":chapter,"quote_ref":ref,
                    "reader_voice":f"我读到「{excerpt}」时，想看这个动作接下来造成什么变化。",
                    "hook":f"「{excerpt}」会怎样影响下一步？","reward":f"眼前的场面是「{excerpt}」。",
                    "gap":"仅凭这个片段，还看不到随后的人物回应。"},
                "skim":{"urge":"none","score":0,"spots":[]}, "fixes":[]}
    ref, _ = pair
    location = {"chapter":chapter, "quote_ref":ref}
    return {"read_on": location | {"score":score, "reader_voice":"我想看罗琴拿到调度记录后，会不会认下写反的签收时刻。",
                "hook":"谁会签字确认更正后的时刻？", "reward":"姜禾拿出原件，让登记错误有了实证。",
                "gap":"发现错误后还缺经手人的现场回应。"},
            "skim":{"urge":"mild", "score":25, "spots":[location | {"end_ref":ref, "kind":"recap",
                "why":"出示记录后若再解释一遍错处，我会想越过核对过程。","keep":"签收时间写反这一条证据"}]},
            "fixes":[location | {"priority":1,"action":"amplify","detail":"姜禾指出时间错误后，让罗琴当场圈出有争议的签字。",
                "expected_gain":"把核对时间变成双方都必须回应的选择。"}]}


def _audit(context):
    spans = context.get("本章原文编号") or {}
    span_list = [s for s in spans.values() if isinstance(s, str) and s.strip() and not s.startswith("【离线演示稿")]
    body = context.get("待验收正文") or "\n".join(span_list)
    first = span_list[0][:90] if span_list else body[:90]
    tail = context.get("章末原文（章尾证据从此引用）") or ""
    last = next((s for s in reversed(span_list) if not tail or s in tail), (tail[-70:] if tail else body[-70:]))
    if count(first) < 4 or count(last) < 4:
        raise Problem("待验收演示稿没有足够的原文作为证据。")
    value = {
        "checks": dict.fromkeys(plot.CHECKS, True), "summary": "演示稿：姜禾核对记录，罗琴在场见证。",
        "progress": "演示进展：按正文证据确认查证和签字行为。",
        "plot_functions": ["记录核对"], "facts": [], "events": [],
        "threads": [], "preconditions": [], "issues": [],
    }
    turn = "姜禾把调度记录交给罗琴，当面指出签收时刻写反了。"
    if turn in body:
        value["facts"].append({"kind": "fact", "subject": "签收时刻", "field": "核对结果",
                               "value": "此前登记写反", "quote": turn})
    if "章末原文（章尾证据从此引用）" in context:
        value["quality"] = {
            "payoff": {"grade": "strong", "quote": first, "reason": "离线演示：本章建立了一项可复核结果。"},
            "hook": {"grade": "closure" if context["验收范围"] == "全书终局" else "strong",
                     "quote": last, "reason": "离线演示：引用来自当前稿结尾。"},
            "rules": {"grade": "compliant", "quote": "", "reason": "离线演示：规则检查结果用于演练。"},
        }
    if context.get("本章读者兑现检查"):
        lens = _demo_lens(context["章号"], spans)
        ref = lens["read_on"].get("quote_ref", "")
        value["reader_response"] = {"grade":"setup","action_ref":ref,"outcome_ref":"",
            "reason":"指出签收时间的错误，留下经手人是否认账的疑问。" if ref else "",
            "retention":lens}
    if previous := context.get("同批前一章原文编号"):
        value["pair_pacing"]={"grade":"setup","previous_ref":next(iter(previous)),
                              "candidate_ref":next(iter(spans),""),"reason":"离线演示记录两章承接。","fix":""}
    elif any((context.get(key) or {}).get("guidance") for key in ("作者全书正文限制","作者本章正文限制")):
        value["rule_check"]={"grade":"compliant","quote":"","reason":"离线演示：规则复核。"}
    if targets := context.get("追读钩子记录"):
        number = context["章号"]
        value["reader_hooks"] = {"question":f"第{number}章还会是谁签下名字？","continues":"","secondary":None}
        for row in {row["id"]:row for row in targets["到期"] + targets["卷末推进"]}.values():
            value["threads"].append({k:row[k] for k in ("id","desc","due")} | {
                "status":"resolved","quote":LAST_SENTENCE if LAST_SENTENCE in body else first,
            })
        if targets.get("双钩子"):
            value["reader_hooks"]["secondary"] = {
                "question":f"第{number}章出现的新签收记录归谁保管？","quote":first,"tier":"book","continues":"",
            }
    return value


def _ending(context):
    if "终章" in context and context["终章"]:
        last = context["终章"][-1]
        chapter_no = last["章"]
        text = last["正文"]
        quote = LAST_SENTENCE if LAST_SENTENCE in text else text.strip()[-75:]
    else:
        spans = context.get("开篇与终章原文编号（编号、章号、原文）") or []
        if not spans:
            raise Problem("终章演示稿没有足够的原文作为证据。")
        max_ch = max(r[1] for r in spans)
        last_row = [r for r in spans if r[1] == max_ch][-1]
        chapter_no = last_row[1]
        match = next((r for r in reversed(spans) if LAST_SENTENCE in r[2]), None)
        quote = (LAST_SENTENCE if match else last_row[2].strip()[-75:])
        if match:
            chapter_no = match[1]
    if count(quote) < 4:
        raise Problem("终章演示稿没有足够的原文作为证据。")
    return {
        "status": "passed", "checks": dict.fromkeys(narrative.END_CHECKS, True),
        "report": "离线演示：终章原文已进入核对记录，展示完结提交步骤。",
        "promise_results": [{"id": item["id"], "status": "fulfilled", "chapter": chapter_no, "quote": quote,
                             "reason": "离线演示：返回与实际存稿一致的原文证据。"}
                            for item in context["核心承诺"]["promises"]],
        "issues": [],
    }


def _workbook_reply(stage, number, context):
    if stage == "plan":
        return {
            "throughline": "旧档案上的签收时间对不上。姜禾当众校对，承担签字的责任并归还存根。",
            "threads": "查验最初的调度记录，与最终提交的原件相互印证。",
            "ending": "原始记录核实，签字存根归还，责任由知情者各自承担。",
            "volumes": [{"start": row["开始章"], "end": row["结束章"], "title": f"存根卷 {row['卷']}",
                         "arc": "核对实物与记录，逐步查到能公开验证的原始凭据。",
                         "outcome": "本卷已有记录得到核对，主角承担取证的后果。",
                         "budget": f"至 {round(row['结束章'] * 100 / context['约计章节数'])}%"}
                        for row in context["固定分卷范围"]],
        }
    if stage == "plan_audit":
        return _plan_audit(context)
    if stage == "outlines":
        return {"chapters": [{"number": i, "title": f"存根第 {i} 号", "outline": _outline(i)}
                             for i in range(number, context["_mock_last_chapter"] + 1)]}
    if stage == "outline":
        return {"outline": _outline(number)}
    if stage in {"draft", "repair"}:
        target = context.get("目标正文字符", 2000)
        if target == profiles.SERIAL_CHAPTER_TARGET:
            target = profiles.SERIAL_CHAPTER_PLANNING_SIZE
        existing = context.get("本章当前正文") or context.get("待修完整正文") or ""
        ending = context.get("预计终章") or LAST_SENTENCE in existing
        return {"body": _body(number, target, ending, repaired=stage == "repair"),
                "summary": "离线演示：核对了一份调度记录。", "continuity": "记录存根和签字的演示进展。",
                "character_events": []}
    if stage == "audit":
        return _audit(context)
    if stage == "ending":
        return _ending(context)
    if stage == "bible":
        return dict(zip(BIBLE, ("离线演示：签收记录出现出入。", "姜禾追查真相，罗琴负责对照档案。",
                              "存根和原始签字可以在档案室查到。", "辨认存根，核对时间，当面签字。",
                              "时间线得到核实，签字存根归还。", "第三人称，以动作和短对话展开。")))
    if stage == "cast":
        return {"character_events": []}
    if stage == "refresh":
        return {"summary": "离线演示：按原文记录本章发生的事件。",
                "continuity": "只记录实际写出的签收事件。", "character_events": []}
    return {"report": "离线演示检查。此报告用于演练评审、返修和提交，实际作品需另行审核。"}


def _proposal(context):
    details = context.get("创作资料") or {}
    brief = details.get("基本信息") or details
    idea = brief.get("idea") or ""
    if not idea and isinstance(details.get("作者原话摘录"), list):
        idea = " ".join(details["作者原话摘录"])
    title = brief.get("title") or TITLES[0]
    return {
        "title": title[:80], "titles": list(TITLES), "genre": (brief.get("genre") or "都市悬疑")[:80],
        "tags": ["悬疑", "反转", "现实推理"], "goal": context.get("目标字数", 6000),
        "chapter_size": max(500, min(6000, int(brief.get("chapter_size") or 2000))),
        "hook": "姜禾发现签收簿记着一笔发生在闭门后的交接。",
        "synopsis": ("作者输入的方向：" + idea[:900] + "\n" if idea else "")
                    + "离线演示：姜禾用存根追查一笔不成立的交接，最终把原始记录公开并承担自己的签字责任。",
        "pitch": "一张时间对不上的纸，一位愿意比对原件的人。离线演示用。",
        "position": "从一份可以当场对照的存根进入故事。",
        "risk": "演示材料用于验证工作流，正式创作需要重新生成和审核。",
        "bible": _workbook_reply("bible", None, {}),
        "opening": [{"title": TITLES[n - 1], "outline": _outline(n)} for n in (1, 2, 3)],
    }


def _wizard(context):
    old = context.get("已确定设定") or {}
    references=[(re.search(r"[\u3400-\u9fff]{1,10}", prior) or [prior[:10]])[0] for prior in old.values()]
    anchor="\n承接："+"、".join(references) if references else ""
    actions = ("当众校对存根", "先追签字人", "复查交接门禁", "核实送信路线", "比对旧录音",
               "交换证词", "拒绝代签", "转交原件", "承担共同责任")
    return {"options": [f"演示候选 {i} · {action}。用一项可见证的动作揭出时间差，以失去一次谈判机会作为代价。{anchor}"
                        for i, action in enumerate(actions, 1)]}


def _ideas(context):
    ideas=[
        ("婚宴上她拿出了原件","婚宴开场前，她收到两份字迹相同的合同，真正受益人就坐在主桌。","她把两张纸当着主持人的面对齐。"),
        ("离职单上的第二个名字","废弃仓库里的一份离职单有第二个签名，女主必须拿它换回同事被扣的赔偿。","卷闸门落下前，她找到了一联盖过章的原单。"),
        ("他忘了那场演出","前搭档唯一忘记的人是她，而乐团亏欠的演出费只能靠那晚的原始录音追回。","女主当场要求重放缺了五秒的现场录音。"),
        ("我把欠条贴到门口","继承小店当天账上只剩一张欠条，女主凭借货号找到了藏在对面店里的订单。","她揭下门口的停业通知，换上一张写着交货时间的纸。"),
        ("停运之后还有一张票","末班车停运后出现新的车票，票上的签名属于三年前离职的总调度。","女主拿着新票核对打印机的交班时间。"),
        ("主桌给谁留的位置","父亲留给她的唯一东西是宴席图，上面有一个一直被人涂掉的座位。","她进门先把被挪走的椅子摆回原位。"),
    ]
    lead="女性"
    if context.get("频道")=="男频" and "采用女性主角" not in context.get("频道与主角要求",""):
        lead="男性"
        ideas=[
            ("重回开厂那一天","男主回到老厂停产当天，靠重新核对出入库记录保住设备，并带工友接下第一批零件订单。","他当着债主的面调出漏记的库存。"),
            ("旧港船单少一页","男主发现一份被调换的船单，必须在码头封闭前循着货号找出责任人，才能保住船队的经营资格。","他打开仓门找到了早该装船的货箱。"),
            ("停运之后还有一张票","男主发现末班车停运后出现一张新票，他决定查清它的来路，为临时失业的同事争取复核机会。","他拿着新票核对打印机的交班时间。"),
        ]
        ideas.extend([
            ("货架上的空箱","男主盘点时发现一箱失踪的零件，循着单号找到新客源。","他拆开了贴着封条的空箱。"),
            ("无人认领的图纸","男主拿到一份无主图纸，决定改造停工的旧车间。","他在图纸背面认出师父的字。"),
            ("提前一天的电报","男主收到明天才发出的电报，赶回村里抢救果园。","他按下水泵的开关。"),
        ])
    return {"ideas":[{"title":title,"genre":context.get("题材偏好") or "都市悬疑",
                     "protagonist":("陈川，男，28岁，档案核对员" if lead=="男性" else "姜禾，女，26岁，档案核对员"),
                     "lead":lead,
                     "premise":"离线演示："+premise,"description":action,
                     "tags":["证据反转","经营成长" if lead=="男性" else "女性成长"],
                     "channel":context.get("频道","AI 推荐"),
                    } for title,premise,action in ideas[:context.get("灵感数量",6)]]}


class MockProvider:
    """Accepts the NativeServices provider protocol and never reads keys or uses I/O."""

    def __init__(self, on_call=None):
        self.on_call = on_call
        self.calls = []
        self.lock = threading.Lock()

    def settings(self):
        return {"configured": True, "verified": True, "source": "demo", "models": MODELS,
                "can_remember": False, "vault_error": False, "offline": True}

    def snapshot_key(self):
        return "offline-demo"

    def configure(self, key, remember=False):
        if key or remember:
            raise Problem("离线演示使用本地样例，请勿输入模型密钥。")
        return self.settings()

    def _call(self, stage, chapter, context, result):
        with self.lock:
            self.calls.append((stage, chapter))
        override = self.on_call(stage, chapter, context) if self.on_call else None
        value = result() if override is None else override
        if stage == "book_editor" and isinstance(value,dict):
            value = {"intent":"update"} | value
        return (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False),
                "stop", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})

    def complete(self, *, user, **kwargs):
        from shelf_originality import CHECK, CHECK_MARKER, REWRITE, REWRITE_MARKER

        if user.startswith(short_story.SEED_MARKER):
            return self._call("short_story_seed",None,_payload(user,"\n资料："),lambda:{
                "titles":["封存前的最后一张回执","交接单上的旧签名"],"genre":"都市悬疑","viewpoint":"third",
                "premise":"档案员姜禾发现物资交接记录与实物不符。她以自己签字担责换取复核，查出原始存根并让当事人当众说明经过。最后原件归档，姜禾承担提前外借的责任，失去晋升机会，换来仓库重新开放。"})
        if user.startswith(("【篇幅调整临时提纲】", "【超长章临时提纲】")):
            data=_payload(user,"\n作品资料：\n")
            number=data["本章"]["number"]
            return self._call("length_replan",number,data,lambda:{"outline":_outline(number)})
        if user.startswith("【丰满过短总纲】"):
            data = _payload(user, "\n作品资料：\n")
            volumes = data["待丰满的总纲原稿"]["volumes"]
            return self._call("master_outline_expansion", None, data, lambda: {
                "throughline": "姜禾把账册副本交给罗琴保管，带原件到现场与签字人对质。证人承认经手，复查便有了明确对象。",
                "threads": "先让两份交接单出现同一个签名。核对签收时间后，再用原始存根查明代签发生在哪一次交接。",
                "ending": "姜禾当面交回存根并取得签收回执。新账册据此改正登记，知情人分别留下证言。",
                "volumes": [{"volume": i, "arc": "把证据从档案室带到签字人面前，要求对方在原件上确认。",
                             "outcome": "主角取得可以公开复查的签收凭据。"} for i in range(1, len(volumes) + 1)],
            })
        if user.startswith("【精简超长章纲】"):
            separator="\n作品资料：\n" if "\n作品资料：\n" in user else "\n资料："
            data=_payload(user,separator)
            return self._call("outline_shorten",None,data,lambda:{"chapters":[]})
        if user.startswith(CHECK_MARKER):
            return self._call(CHECK,None,_payload(user,"\n作品资料：\n"),lambda:{"shelf_similarity":None})
        if user.startswith(REWRITE_MARKER):
            data=_payload(user,"\n作品资料：\n")
            return self._call(REWRITE,None,data,lambda:_workbook_reply("plan",None,data) | {
                "premise":"主角用公开演示证明替换记录的经过，并承担提前公开证据的责任。",
                "hook":"主角发现演示用记录被掉包，当场要求调取台账。",
                "opening":[{"number":number,"outline":_outline(number)} for number in data["已有开篇章号"]],
            })
        if user == "来确认连通。":
            return self._call("connection", None, {}, lambda: "OK")
        if user.startswith("【从现稿提取续写档案】"):
            from native_services import ROLE_FIELDS
            from workbench import BIBLE
            data=_payload(user,"\n资料：")
            return self._call("extract_continuation",None,data,lambda:{
                "seed":"姜禾取回欠契，追查被改写的记录。","launch":{"pitch":"一份错签的借据将旧案重启。"},
                "bible":dict.fromkeys(BIBLE,"姜禾依靠旧账记录追索证物。"),
                "role_cards":[dict.fromkeys(ROLE_FIELDS,"追索证物") | {"name":"姜禾"}],
                "master_outline":{"throughline":"追回借据并揭开旧案","threads":"回收签字时间","ending":"主角取回证物",
                    "volumes":[{"start":1,"end":data["计划完结章"],"title":"旧账","arc":"核对签收记录","outcome":"取回原件"}]}})
        if user.startswith("【短故事逐段原文取证】"):
            data=_payload(user,"\n作品资料：\n")
            sections=data["本窗完整段组"]
            return self._call("short_story_evidence",sections[0]["段组"],data,lambda:{
                "coverage":[{"chapter":row["段组"],"quote_ref":next(iter(row["原文编号"])),
                             "note":"主角在引文中作出回应。"} for row in sections]})
        if user.startswith(short_story.MARKER):
            data=_payload(user,"\n作品资料：\n")
            rows=data.get("整篇正文") or data["各段首尾原文"]
            trial=next(iter(data.get("卡点候选原文") or []),{})
            final=rows[-1]
            quote=(final.get("正文") or final["结尾"]).splitlines()[-1][-120:]
            lead = data["开头300字"][0]
            rhythm = [{"window":item["区间"], "section":item["段组"], "quote":item["抽样原文"].strip()[:70],
                       "change":"离线样例按窗口核对人物行动与结果。"} for item in data["节拍复核窗口"]]
            anchors = {"lead":(lead["段组"],lead["原文"].splitlines()[0][:70]),
                       "twist":(rhythm[0]["section"],rhythm[0]["quote"]),
                       "paywall":(trial.get("段组"),trial.get("段末")), "payoff_end":(final["段组"],quote)}
            return self._call(short_story.ACTION,None,data,lambda:{"report":"离线演示已通读完整故事。","issues":[],
                "trial":{"section":trial.get("段组"),"quote":trial.get("段末")},
                "rhythm":rhythm,
                "ratings":[{"dimension":k,"grade":8,"chapter":anchors[k][0],"quote":anchors[k][1],"reason":"核对该项的正文位置。"}
                           for k in data["评分量表"]["维度"] if k in anchors],
                "retention":{"read_on":{"score":80,"chapter":final["段组"],"quote":quote,
                    "reader_voice":f"我读到「{quote[:25]}」才看清最后的选择。",
                    "hook":"收尾时我在等这次选择的结果。","reward":f"收束落在「{quote[:25]}」。",
                    "gap":"还想看到在场人物对这次选择的回应。"},"skim":{"urge":"none","score":0}},
                "happy_ending":{"status":"fulfilled","section":final["段组"],"quote":quote,"reason":"离线样例结尾。"}})
        if user.startswith("【全书骨架预审】"):
            data=_payload(user,"\n作品资料：\n")
            samples=data["关键章原文片段"]
            def macro_rating(key):
                sample=samples[-1] if key=="ending" else samples[0]
                return {"dimension":key,"grade":8,"chapter":sample["章"],"quote_ref":next(iter(sample["原文编号"]),""),
                        "reason":"以关键章节的原文演示分项评分。"}
            return self._call("macro_submission_scan",None,data,lambda:{
                "report":"离线演示骨架预审报告",
                "ratings":[macro_rating(key) for key in data["评分量表"]["维度"]],
                "issues":[],"suspicions":[]})
        if user.startswith("【跨章原文定向复核】"):
            data=_payload(user,"\n作品资料：\n")
            return self._call("macro_submission_confirm",None,data,lambda:{
                "results":[{"id":row["id"],"status":"uncertain","reason":"离线演示待核实。"}
                           for row in data["跨章待核实线索"]]})
        if user.startswith("【全书通读分批预审】"):
            data=_payload(user,"\n作品资料：\n")
            chapters=data["本批完整正文"]
            start,end=chapters[0]["章"],chapters[-1]["章"]
            return self._call("full_submission_scan",start,data,lambda:{
                "arc_beats":[{"range":[a,min(a+5,end)],"pattern":"主角追回证物","scale_anchor":"一份借据",
                              "evidence_ref":f"C{a}.B1","payoff_score":8} for a in range(start,end+1,6)],
                "ratings":[{"dimension":key,"grade":10,"chapter":end if key=="ending" else start,
                            "quote_ref":f"C{end if key=='ending' else start}.B1",
                            "reason":"以本窗原文演示评分。"} for key in data["本窗评分维度"]],
                "retention":_demo_lens(end,dict(re.findall(r"<<([^>]+)>>(.*?)(?=<<|$)", chapters[-1]["正文"], re.S)),100),
                "issues":[],"report":"已核对本窗剧情推进。"})
        if user.startswith("【跨窗终审合议】"):
            return self._call("full_submission_council",None,_payload(user,"\n作品资料：\n"),lambda:{
                "report":"各卷主线持续推进，已核对跨卷承接。","issues":[]})
        if user.startswith(("【番茄投稿前正文抽检】","【番茄完本签约预审】")):
            delimiter="\n作品资料：\n" if "\n作品资料：\n" in user else "\n资料："
            data=_payload(user,delimiter)
            sample=data["抽检实际正文"][0]
            quote_ref=next(iter(sample["原文编号"]),"")
            return self._call("submission_review",None,data,lambda:{
                "report":"离线演示预审报告","retention":_demo_lens(sample["章"], sample["原文编号"]),
                "checks":{key:"按样稿核对" for key in data["评估维度"]},
                "ratings":[{"dimension":key,"chapter":sample["章"],"quote_ref":quote_ref,"grade":8,
                            "reason":"以样稿原文演示分项评分。"} for key in data["评分量表"]["维度"]],
                "issues":[{"chapter":sample["章"],"quote_ref":quote_ref,"severity":"warning",
                           "reason":"读者需要知道这个选择的实际结果。","reader_effect":"我希望看到人物的行动产生变化。",
                           "fix":"把这次选择直接造成的变化移到行动之后。"}] if quote_ref else [],
            })
        if user.startswith(ideation.MARKER):
            data = _payload(user, "\n构思资料：\n")
            latest = next((row["text"] for row in reversed(data["对话"]) if row["role"] == "user"), "")
            return self._call("chat", None, data, lambda: {
                "reply": "这是离线演示框架，原始灵感仍然保存在当前对话。",
                "framework": {"premise": latest[:120] or "一份无法核对的存根。",
                              "rule": "每个推断都必须找到可以当场比对的原件。",
                              "hero": "姜禾在交接结束前发现签收时间对不上。",
                              "leverage": "一张注明时刻的原始存根。",
                              "ending": "核对时间并按证据承担责任。",
                              "opening": ["发现存根", "签字受到阻拦", "当场核对原件"]},
                "updates": [],
            })
        if user.startswith(opening_review.RATINGS_REPAIR):
            data = _payload(user, "\n作品资料：\n" if "\n作品资料：\n" in user else "\n资料：")
            first = data["开篇"][0]
            return self._call("opening_rating_repair", None, data, lambda: {"ratings": [
                {"dimension": key, "chapter": first["章"], "quote_ref": next(iter(first["原文编号"])),
                 "grade": 8, "reason": "以样稿原文演示缺项补评。"} for key in data["评分量表"]["维度"]
            ]})
        if user.startswith(("模拟目标读者第一次在番茄打开本书","你是第一次打开这本中文网文的读者编辑")):
            data=_payload(user,"\n作品资料：\n" if "\n作品资料：\n" in user else "\n资料：")
            if data.get("待核实意见"):
                return self._call("opening_review_retry",None,data,lambda:{"issues":[]})
            first=data["开篇"][0]
            quote=next(iter(plot.evidence_spans(first["正文"]).values()),"")
            return self._call("opening_review",None,data,lambda:{
                "retention":_demo_lens(first["章"], first["原文编号"]),
                "blurb_hook":{"present":True,"quote":(data.get("简介") or "")[:12],"reason":"离线演示"},
                "blurb_suggestion":first["正文"][:150] if not data.get("简介") else "",
                "report":"离线盲测：想追下去核对签收记录。开篇可以更早交代取证遇到的阻碍。",
                "ratings":[{"dimension":key,"chapter":first["章"],"quote_ref":"B1","grade":8,
                            "reason":"以样稿原文演示评分。"} for key in data["评分量表"]["维度"]],
                "issues":[{"chapter":first["章"],"severity":"warning","quote":quote,
                           "reason":"开篇建立了想继续核对的问题。","reader_effect":"我想更早知道主角准备怎样查证。",
                           "fix":"将原有的查证动作提前到这句之后。"}] if quote else [],
            })
        if "\n资料：" in user:
            data = _payload(user, "\n资料：")
            if user.startswith("你是这部中文小说的修订助手。"):
                return self._call("book_editor",None,data,lambda: {
                    "intent":"answer","reply":"离线演示：主角沿着签收记录追查证据。具体经过可按章核对现稿。",
                })
            if user.startswith("你是这部中文小说的作品内编辑"):
                written=[row for row in data["全书章节索引"] if row["已有正文"]]
                return self._call("book_editor",None,data,lambda: {
                    "reply":"离线演示：结局改成由主角在场公开存根，并交代人物下一步。",
                    "summary":"保留证据主线，让终局当面结清。",
                    "layout":{"ending":"主角当众归还存根，取证的代价由双方当面承担。"},
                    "changes":[{"chapter":written[-1]["章"],"reason":"在现稿结尾的场景落实变化。",
                                "instruction":"明确交还存根的结果和两人的选择。","outline":""}] if written else [],
                    "future":"如果仍有待写章节，将主角公开证据的选择写进关键场景。",
                })
            if ("生成三条高质量、强差异化的原创番茄完本小说灵感" in user[:320]
                    or "条高质量、强差异化的原创长篇连载小说灵感" in user
                    or "生成三条高质量、强差异化的原创七猫长篇连载小说灵感" in user[:320]
                    or user.startswith("生成六个原创番茄完本小说灵感")):
                return self._call("ideas", None, data, lambda: _ideas(data))
            if user.startswith("为「"):
                return self._call("wizard", None, data, lambda: _wizard(data))
            if user.startswith("只重新生成 9 个"):
                return self._call("titles", None, data, lambda: {"titles": [f"演示新题{i}" for i in range(1, 10)]})
            if user.startswith("只重新策划黄金三章"):
                return self._call("opening", None, data, lambda: {"opening": _proposal(data)["opening"]})
            if user.startswith("为三个维度"):
                return self._call("spark", None, data, lambda: {
                    kind: [f"离线演示：{kind} 可选方向 {i}，从签收时间的差异切入。" for i in range(1, 4)]
                    for kind in ("world", "hero", "power")})
            if user.startswith("给下面这些章重新取章名"):
                return self._call("retitle", None, data, lambda: {
                    "titles": [f"旧港档案{item['章']}" for item in data["要重取章名的章"]]})
            if user.startswith("给出原创网文立项书"):
                return self._call("proposal", None, data, lambda: _proposal(data))
        data = _payload(user, "\n作品资料：\n")
        number = data.get("章号", (data.get("本章") or {}).get("number"))
        if user.startswith(serial_stage_review.MARKER):
            if "允许的收束信号" in data:
                return self._call(serial_stage_review.ACTION,number,data,lambda:{
                    "pacing_decision":"continue","reason":"离线演示继续连载。","quote":""})
            return self._call(serial_stage_review.ACTION,None,data,lambda:{
                "status":"keep","reason":"离线演示保留已准备的章纲。","evidence":[],"edits":[]})
        if user.startswith(plot.REVIEW_MARKER):
            stage = "audit"
        elif user.startswith(plot.CONTINUITY_REVIEW_MARKER):
            return self._call("continuity_review",number,data,lambda:{"results":[
                {"id":row["id"],"status":"uncertain","reason":"离线演示未作语义推断。"}
                for row in data["线索"]]})
        elif user.startswith("【调整连载章节字数"):
            return self._call("chapter_length",number,data,
                              lambda:{"body":_body(number,profiles.SERIAL_CHAPTER_PLANNING_SIZE)})
        elif user.startswith("【局部改稿】"):
            return self._call("local_patch",number,data,lambda:{"patches":[
                {"id":row["id"],"replacement":row["原文"]+"姜禾停了一步，先把在场人的质疑答清。"}
                for row in data["选中段落"]]})
        elif user.startswith("【内部审稿修订复核】"):
            return self._call("audit_followup",None,data,lambda:{"results":[
                {"id":row["id"],"status":"fixed","quote_ref":next(iter(data["修后正文编号"])),
                 "reason":"演示稿已处理原审稿意见。"} for row in data["逐项复核"]],
                "window_continuity":[
                    {"id":row["id"],"seams":"continuous","plot_impact":"uncertain",
                     "entry_ref":next(iter(row["边界原文编号"]["接入"]),""),
                     "exit_ref":next(iter(row["边界原文编号"]["接出"]),""),
                     "reason":"离线演示记录两侧衔接。"}
                    for row in data.get("改动场景边界",[]) if "边界原文编号" in row]})
        elif user.startswith(plot.HOOK_REVIEW_MARKER):
            return self._call("hook_review",None,data,lambda:{"hooks":[
                {"id":row["id"],"status":"missing","quote":""} for row in data["待核对"]]})
        elif user.startswith(reader_response.REPAIR_MARKER):
            return self._call("payoff_repair",number,data,lambda:{"body":data["已验收候选正文"]})
        elif user.startswith(plot.REPAIR_MARKER):
            stage = "repair"
        elif user.startswith(narrative.PLAN_MARKER):
            stage = "plan_audit"
        elif user.startswith("只修复交叉验收指出"):
            return self._call("plan_timing",None,data,lambda:{"edits":[]})
        elif "固定分卷范围" in data:
            stage = "plan"
        elif user.startswith("仅规划"):
            number, data["_mock_last_chapter"] = map(int, re.search(r"第 (\d+)–(\d+) 章", user).groups())
            stage = "outlines"
        elif user.startswith("只核对结局"):
            if data.get("终章"):
                number = data["终章"][-1]["章"]
            else:
                spans = data.get("开篇与终章原文编号（编号、章号、原文）") or []
                number = max((r[1] for r in spans), default=1)
            stage = "ending"
        elif user.startswith("只补本章"):
            stage = "outline"
        elif user.startswith("输出可执行的全书设定"):
            stage = "bible"
        elif user.startswith("只做人物状态提取"):
            stage = "cast"
        elif user.startswith("只根据实际正文"):
            stage = "refresh"
        elif user.startswith(("根据审阅意见", "仅改文字表达")):
            stage = "repair"
        elif "【正文】" in user and number is not None:
            stage = "draft"
        else:
            stage = "review"
        return self._call(stage, number, data, lambda: _workbook_reply(stage, number, data))
