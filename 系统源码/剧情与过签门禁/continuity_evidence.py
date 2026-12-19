"""Evidence checks on exported states, distinct from prose or model judgements."""
import re


LOCATIONS = {"位置", "地点", "所在地", "所在位置", "location"}
RANKS = {"境界", "修为", "修为境界", "境界／等级", "rank"}
OWNERS = {"持有人", "owner"}
BRIDGE_FIELDS = {"身份", "职级", "职务", "称谓", "形态", "肉身", "分身", "物品状态", "剩余部位", "交接进度"}
_LEVEL = re.compile(r"炼气|练气|筑基|金丹|假丹|结丹|元婴|化神|炼虚|合体|大乘|渡劫|[一二三四五六七八九十0-9]+[重层阶级]|初境|中境|末境|圆满")
_PROGRESS = re.compile(r"连破|冲破|破开|破境|突破|晋升|晋级|晋入|进阶|跃升|攀升|跃至|升至|踏入|迈入|冲上|直冲|冲至|跨入|一举跨过|跌落|跌至|降至|退回|废去|渡劫|凝丹|结丹|重修|碎丹|凝婴|冲关|境界松动|壁障.{0,5}(?:碎|破|裂)|[层阶]依次[到至][一二三四五六七八九十0-9]")
_MOVEMENT = re.compile(r"赶到|赶往|抵达|行至|到达|来到|来至|撤回|撤到|退回|转入|移步|移至|回到|返回|走[进出到向入]|赶回|冲[进出入到]|奔[赴向]|前往|踏入|驶[入到向]|飞[往抵至入]|降落|跃[至入]|穿过|离开|连夜行车|经由|穿行|带[到往]|送[到往]|转移[到至]")
_ATTRIBUTE = re.compile(r"灵光|暗纹|鼎身|器灵|阵法|大阵|威压|法术|招式|功法|法器|剑气|灵力|神念|残魂|分魂")
_SECONDARY = re.compile(r"配方|知识|知晓|听说|知道|得知|图谱|图纸|线索|下落|用法|消息|记忆|记载|见过")


def normalized_state(subject, field, value):
    """Conservative normalization inside the same attribute, retaining negation."""
    value = re.sub(r"\s+", "", value).strip("。；;：:")
    value = value.removeprefix(subject).lstrip("的：:,，")
    if field in LOCATIONS:
        return re.sub(r"^(?:位置|地点|目前|当前|仍然|仍|已|在|正处于|处于|身处|位于|坐落于|是在|所在|是|为|身在|正在)+", "", value).replace("山脚下","山脚")
    if field in RANKS:
        value = re.sub(r"^(?:修为境界|修为|境界|目前|当前|仍|已|达到了?|处于|突破至|踏入|为|是)+", "", value)
        value = re.sub(r"[（(](?:临界|接近|逼近|直逼|即将|将近)[^（）()]+[）)]$", "", value)
        return value.removesuffix("境界")
    return value


def same_attribute(subject, field, before, after, old_quote="", quote=""):
    first, last = (normalized_state(subject, field, x) for x in (before, after))
    if first == last and first:
        return True
    if field in LOCATIONS:
        short, long = sorted((first,last), key=len)
        return (len(short)>=5 and long.endswith(short) and not re.search(r"非|不在|并非|不是",long))
    if field in RANKS:
        boundary = r"(?:触及|逼近|接近|直逼|临近|将至).{0,9}?(?:壁障|圆满)"
        old = re.search(boundary, old_quote)
        return bool(old and old[0] in quote and re.search(boundary,first) and re.search(boundary,last))
    return False


def _arrival(subject, destination, quote, body, names):
    """Distinguish a destination from the place a character is leaving."""
    dense = re.sub(r"\s+", "", body)
    pos = dense.find(quote)
    if pos < 0:
        return False
    for occurrence in re.finditer(re.escape(destination), dense[:pos+len(quote)]):
        start = occurrence.start()
        context = re.split(r"[。！？；]",dense[:start])[-1]
        leg = re.split(r"[,，]",context)[-1]
        move = list(_MOVEMENT.finditer(leg))
        if not move:
            continue
        move = move[-1]
        if (move[0]=="离开" or re.search(r"打算|计划|准备|尚未|还未|未能|无法|并没|不能|如果|想要|途中|离开|从|自$",leg[move.end():])
                or re.search(r"打算|计划|准备|尚未|还未|未能|无法|并没|不能|如果|想要|未$",leg[:move.start()])):
            continue
        if re.search(r"翌日|次日|多年后|另一边|与此同时",dense[occurrence.end():pos]):
            continue
        if any(name != subject and name in leg[:move.start()] for name in names) and subject not in leg[:move.start()]:
            continue
        if start < pos and subject not in context and not re.search(r"几人|众人|一行人|三人|二人|两人",context):
            continue
        if subject in context or not any(n in context for n in names) or re.search(r"几人|众人|一行人|三人|二人|两人",context):
            return True
    return False


def rank_progression(subject, quote, body, names):
    """Follow an actor's consecutive actions through the cited sentence, never a later fix."""
    dense, target = re.sub(r"\s+", "", body), re.sub(r"\s+", "", quote)
    pos = dense.find(target)
    if pos < 0:
        return False
    through = dense[:pos+len(target)]
    if subject not in through:
        return False
    # A repeated personal name in the end-state sentence must not cut off the journey.
    current = re.findall(r"[^。！？；]+[。！？；]?", through)
    for sentence in reversed(current):
        if re.search(r"翌日|次日|另一边|与此同时|几个时辰后|数日后|多年后",sentence) and subject not in sentence:
            break
        actor = next((name for name in names if name != subject and name in sentence
                      and re.search(re.escape(name) + r"[^，。！？；]{0,12}(?:" + _PROGRESS.pattern + ")", sentence)), None)
        if actor and not re.search(re.escape(subject)+r"[^，。；]{0,12}(?:" + _PROGRESS.pattern + ")",sentence):
            break
        for part in re.split(r"[，,]", sentence):
            m = _PROGRESS.search(part)
            if not m or re.search(r"尚未|并未|无法|还没|未能|没能|即将|打算|计划|准备|如果|只差|欲|未曾|未$",part[:m.start()]):
                continue
            if m[0] in {"踏入","迈入","冲上","直冲","冲至","跨入","破开","退回","一举跨过","跌落","升至","冲破"} and not re.search(
                    r"境界|修为|壁障|瓶颈|关隘|层|阶",part) and not _LEVEL.search(part):
                continue
            if (_ATTRIBUTE.search(part[:m.start()])
                    and not (subject in part[:m.start()] and re.search(r"借(?:助)?|凭(?:借)?|依靠|在.{0,16}帮助下",part[:m.start()]))):
                continue
            if subject in part[:m.start()] and re.search(r"目睹|见到|看着|眼看|听闻|察觉|发现|替|帮助",part[:m.start()]):
                continue
            if subject in part[:m.start()] or (re.match(r"(?:他|她|又|终于|随即|一举|旋即|接着|随后|再|顷刻间|转眼间|一口气|境界|修为|体内|竟|从|自|便|在|连|二人|三人|众人|一行人|几人|一路|丑时|清晨|夜里|当夜|天亮)",part) or m.start()==0):
                return True
        if subject in sentence and sentence not in target and not _LEVEL.search(sentence):
            break
    return False


def unsupported_premise(old, expected, quote, body, names):
    """Explain why the quote cannot establish a different starting state."""
    subject, field = old["subject"], old["field"]
    value = normalized_state(subject,field,expected)
    text = re.sub(r"\s+", "", quote)
    if not value or value == subject:
        return "未给出可比较的属性值"
    if field in OWNERS:
        if _SECONDARY.search(value) or (_SECONDARY.search(text) and not re.search(r"持有|交给|接过|拿出|取出|交还|保管",text)):
            return "知识或配方不能证明实物归属"
        return ""
    if field not in LOCATIONS | RANKS:
        inventory = r"持有|拥有|库存|归属|保管"
        if (_SECONDARY.search(value) and re.search(inventory,field+old["value"])
                or _SECONDARY.search(field+old["value"]) and re.search(inventory,value)
                or _SECONDARY.search(text) and re.search(inventory,field+old["value"])
                and not re.search(inventory+r"|取得|拿到|拿出|交给|接过",text)):
            return "物品归属与知识不是同一属性"
        if re.search(r"暗纹",value) and "灵光" in field+old["value"] or "灵光" in value and "暗纹" in field+old["value"]:
            return "不同物品属性须分别核对"
        if value not in text:
            return "所填状态没有本章逐字引文支持"
        return ""
    if value not in text or value not in re.sub(r"\s+", "", body):
        return "所填状态没有本章逐字引文支持"
    if field in LOCATIONS:
        if (value in names or re.search(r"死亡|生死|伤势|修为|灵力|呼吸|平稳|昏迷|濒死|存活|重伤|受伤|失踪|苏醒|境界|已死",value)
                or _LEVEL.fullmatch(value) or re.fullmatch(r"(?:炼气|筑基|金丹|化神|元婴)(?:[一二三四五六七八九十0-9]层|大圆满|初境|后期|境界)",value)):
            return "姓名、生命体征或境界不能作为地点"
        if _arrival(subject,value,text,body,names):
            return "转场后的到达地点不能作为前章起点"
        if subject not in text and not re.search(r"(?:他|她|三人|几人|众人|一行人)",text):
            return "引文未证实同一人物所在位置"
        if not re.search(r"(?:在|位于|处于|身处|来自|自|从|困于|守着|留守|身陷|藏身|坐镇|身居|抵达|赶到|走到)" +
                         re.escape(value) + r"(?!身旁|身边|眼前|面前|身后)",text):
            return "引文未说明该值是人物起点"
    if field in RANKS:
        if not _LEVEL.search(value) or _ATTRIBUTE.search(value):
            return "不是可比的人物境界"
        if not rank_statement(subject, value, text):
            return "引文未证实同一人物的自身境界"
        if rank_progression(subject,quote,body,names):
            return "本章有境界变化过程，结果不能作为前章起点"
    return ""


def rank_statement(subject, value, text):
    """Separate a person's rank from an item's level or borrowed power."""
    for part in re.split(r"[，,。！？；]", text):
        if value not in part:
            continue
        if re.search(r"看见|目睹|看到|察觉|听闻|感应到|打量|注视|眼看",part[:part.find(value)]):
            continue
        if (_ATTRIBUTE.search(part) and not re.search(r"自身修为|修为(?:已|达到|为|是)|境界(?:已|达到|为|是)|借助?.+突破", part)
                or re.search(r"逼近|接近|临界|直逼|即将|险些",part[:part.find(value)]) and "圆满" in value):
            continue
        if subject in part or re.match(r"(?:他|她|修为|境界)",part) or (subject in text and _PROGRESS.search(part)):
            return True
    return False


_PENDING = re.compile(r"接[过住手下到]|递给|递出|交给|交出|归还|拾起|捡起|落[在入].{1,9}手|系在|佩在|收入袖|宣判|归属|归.{1,6}所有|收下|实收|灵石|接[剑鼎印令旗刀]|化作残魂|分身|替身|本体|掌门|长老袍")


def pending_evidence(spans, facts):
    """Keep unbooked actions visible, never promote these hints to proven facts."""
    proven = {row["quote"] for row in facts if row.get("kind")=="fact"
              and (row["field"] in OWNERS | BRIDGE_FIELDS or row["field"].endswith("余额"))}
    entries = [s for s in spans.values() if s not in proven and _PENDING.search(s)]
    return list(dict.fromkeys(entries))[-8:]


def prior_evidence(chapters, through, score):
    ranked = []
    for chapter in chapters[:through]:
        number = chapter["number"]
        for quote in (chapter.get("plot_audit") or {}).get("pending_evidence", ()):
            match = score(quote)
            if match or through-number < 3:
                ranked.append((match, number, quote))
    return [{"章":n, "原句":q} for _,n,q in sorted(ranked, reverse=True)[:6]]


def thread_update(prior, change):
    """Keep the original promise and its deadline even when new evidence advances it."""
    desc = prior.get("original_desc", prior.get("desc", ""))
    quote = change["quote"]
    if (not prior.get("tier") and change["status"] in {"advanced","resolved"}
            and re.sub(r"\s+","",quote) == re.sub(r"\s+","",prior.get("quote",""))):
        return None
    if desc:
        # Normalize aspect markers inside common verb-object expressions for matching only.
        def terms_text(text):
            return re.sub(r"签(?:了|下|上|过)?名字?", "签名", text)
        anchor = terms_text(quote)
        terms = [s[i:i+2] for s in re.findall(r"[\u3400-\u9fffA-Za-z0-9]{2,}", terms_text(desc))
                 for i in range(len(s)-1) if s[i:i+2] not in {"是否","为何","如何","究竟","到底","什么","的人","是谁","能否","已经"}]
        if (terms and not any(term in anchor for term in terms)
                or change["status"]=="resolved" and re.search(r"尚未|仍未|还没|待查|计划|准备|打算|有望|能否|不知|暂时|[？?]",quote)):
            return None
        if change["status"]=="resolved" and change.get("desc")!=desc and re.search(
                r"新危机|新威胁|再遭|又被|劫持|威胁|再度失踪|追踪|定位",change.get("desc","")) and not re.search(
                r"解决|告破|解除|救出|脱困|找回|找到|查明|揭开|脱险|破除|逃出|确认",quote):
            return None
    updated = change | {"original_due":prior.get("original_due",prior.get("due",0)),
                        "original_desc":desc,"desc":desc}
    if change.get("desc") and change["desc"] != desc:
        updated["progress_desc"] = change["desc"]
    if change.get("due") and change["due"] != prior.get("due"):
        updated["due_evidence"] = {"chapter":change["chapter"], "quote":quote, "before":prior.get("due",0)}
    elif prior.get("due_evidence"):
        updated["due_evidence"] = prior["due_evidence"]
    return updated


def part_reused(fact, body):
    """A remaining piece does not prove a full second object. Keep the original evidence."""
    if (fact.get("kind") != "fact" or fact["field"] not in {"状态","形态","物品状态","剩余部位","库存状态"}
            or not re.search(r"仅剩|只剩|摘下|摘去|剥下|割去|切掉|已用掉|耗去|用掉大半|残缺",fact["value"]+fact["quote"])):
        return ""
    name = fact["subject"]
    if len(name)<2 or name not in body:
        return ""
    for sentence in re.findall(r"[^。！？；\n]+[。！？；]?",body):
        if name not in sentence or re.search(r"回忆|想起|若是|如果|打算|尚未|准备|计划",sentence):
            continue
        if re.search(r"另[一有]|第二|新[的买获]|再次购|又得|补货|复原|重生|重新长",sentence):
            return ""
        if re.search(r"取出|拿出|拿起|掏出|投入|摘下|扔进|丢进|放入|抛入",sentence) and re.search(
                r"完整|整株|整朵|整棵|整块|完好|一瓣未少",sentence):
            return sentence[:240]
    return ""


def identity_gap(old, new, body):
    """Only request verification for two explicitly different forms or offices."""
    fields = {
        "职级": r"掌门|宗主|长老|执事|护法|盟主|弟子|门主|家主|首领|将军|统领|副官",
        "形态": r"肉身|真身|本体|分身|化身|残魂|分魂|替身",
    }
    field = old["field"]
    if field not in {"职级","身份","职务","形态","肉身"} or old["subject"] not in new["quote"]:
        return ""
    for label,pattern in fields.items():
        former, current = (set(re.findall(pattern,row["value"])) for row in (old,new))
        if not former or not current or former & current:
            continue
        if not any(v in old["quote"] for v in former) or not any(v in new["quote"] for v in current):
            continue
        before = body.partition(new["quote"])[0] + new["quote"]
        if not re.search(re.escape(old["subject"]) + r"[^。！？]{0,30}(?:继任|接任|兼任|晋升|被贬|失去|卸任|改任|罢免|化为|化作|重塑|毁去|被毁|崩毁|冒充|假扮)",before):
            return label
    return ""


def unrealized_action(left, right):
    """Commands, intentions and negations are not evidence of physical handling."""
    if re.search(r"遵命|依言|如约|照办|按(?:照)?命令|随即|立即|当即|真的|当场",left[-12:]):
        return False
    return bool(re.search(r"(?:限[你尔他她]|命令|勒令|要求|逼迫|索要|威胁|催促|必须|务必|不许|不肯|拒绝|尚未|还没|没能|并未|并没|没有|不要|若|准备|打算|只要|要[求他她你])[^。；！？]{0,28}$",left)
                or re.search(r"[？?]|否则",right))
