"""Typed records derived from committed chapter evidence."""
import re
from decimal import Decimal

from serial_guards import build_arc_archive_entry, plan_next_arc_span, replay_fact_events


RESOURCE_FIELDS={"系统积分","库存件数","resource_points","inventory_count","账户余额","灵石数量","气血值","寿元"}
DECIMAL_FIELDS = {"账户余额", "银两", "余额", "balance", "现金", "现金余额", "银行卡余额",
                  "银行存款", "采购预算", "公司资产", "银行卡", "银行账户余额"}
RESOURCE_FIELDS |= DECIMAL_FIELDS
INVENTORY_FIELDS = {"库存件数", "inventory_count"}
_STONES = tuple(grade + "灵石" for grade in (
    "下品", "中品", "上品", "极品", "低品", "高品", "凡品", "绝品", "仙品", "低阶", "中阶", "高阶", ""))
_STONE = re.compile("|".join(_STONES))
STONE_FIELDS = {unit + "余额" for unit in _STONES}
RESOURCE_FIELDS |= STONE_FIELDS
_DOCUMENT = re.compile(r"图纸|交接单|手绘图|清单|地图|档案|文件|契约|单据")
_COUNT = r"[零〇一二两三四五六七八九十百千万亿0-9]+"
_UNIT = r"[件份张本套卷箱袋包桶瓶罐盒支枚个台块只斤吨根把条颗辆批册捆匹双对升]"
_STOCK_MOVEMENT = re.compile(
    r"收[到下走回购取]|入库|入账|购入|买[入下了回]|领[取到走]|接[收过手]|拿[到走出]|获得|补充|增加|多了|"
    r"出库|发[给放出]|取[走用出]|用[掉去完了]|消耗|耗[尽去]|交[还给出付]|售出|卖[出掉了]|送[给出]|"
    r"销毁|焚毁|毁掉|撕碎|烧[掉毁了]|丢[失了]|损失|减少|扣[除去减掉]|少了|吃[掉完了]|喝[掉完了]")
_INCOMING = re.compile(r"到账|入账|进账|汇入|转入|存入|打入|收款|收入|收下|收了|收取|收到|回款|赚[了到]|增加|获[得利]")
_OUTGOING = re.compile(r"支[付出]|付款|付[了出给清完款]|付(?=[零〇一二两三四五六七八九十百千万亿0-9])|"
                       r"花[去费掉了]|扣[除去减掉款了]|转[给出账]|汇[出给]|刷[了卡掉]|消耗|取出|减少|减去")
_PENDING = re.compile(r"尚未|还未|未曾|没有|并未|并非|还没|并没|不曾|未|将在|即将|准备|打算|需要|计划|预计|承诺|待|才会|报价|索要|要价|预算|拒绝|不肯|申请|假如|如果")
_STOCK_IN = re.compile(r"收[到下回购取]|入库|入账|购入|买[入下了回]|领[取到]|接[收过手]|拿到|获得|补充|增加|多了")
_STOCK_OUT = re.compile(r"出库|用[掉去完了]|消耗|耗[尽去]|售出|卖[出掉了]|销毁|焚毁|毁掉|撕碎|烧[掉毁了]|丢[失了]|损失|减少|扣[除去减掉]|少了|吃[掉完了]|喝[掉完了]")
_STOCK_LABEL = re.compile(r"^(?:的)?(?:投放点|分发点|发放点|领取点|存放点|收货点|报价单|清单|配送单|签收单|订单|交接单|货单|发票|标签|编号|图纸)")
_BALANCE = re.compile(r"余额|还剩|剩余|结余|剩下|只剩|余|剩|清点|数了数|存有|还有|手里|账户|银行卡|现金|有")
_NUMERALS = str.maketrans("零〇一二两三四五六七八九", "001223456789")
_MONEY = re.compile(r"(?P<num>(?:[0-9]+(?:\.[0-9]+)?[万亿]?|[零〇一二两三四五六七八九十百千万亿]+?))"
                    r"(?P<unit>元|块(?:钱)?|两半|两(?:银子)?|文钱|美元|人民币|[万亿](?![元块]))")
CANON_SLOT = "【核心口径锁（绝对铁律）】"


def canon_context(project):
    locks = (project.get("canon_locks") or "").strip()[:420]
    return {CANON_SLOT: locks} if locks else {}


def locked_names(project, *, collections=("role_cards", "setting_cards")):
    names = set()
    for collection in collections:
        for row in project.get(collection, []):
            if isinstance(row, dict) and row.get("author_locked"):
                names.update([row.get("name", ""), *row.get("aliases", [])])
    return names - {""}


def name_relevance(project, mentions):
    """Rank explicit aliases above partial name overlap, without merging identities."""
    from narrative_gate import contract

    corpus = re.sub(r"\s+", "", mentions).casefold()
    grams = {corpus[i:i+2] for i in range(len(corpus)-1)}
    aliases = {}
    for row in [*contract(project).get("entities", []), *project.get("role_cards", [])]:
        if isinstance(row, dict) and row.get("name"):
            aliases.setdefault(row["name"], set()).update(row.get("aliases") or [])

    def score(name):
        best = 0
        for label in [name, *aliases.get(name, ())]:
            label = label.casefold().strip()
            if not label:
                continue
            if label in corpus:
                return 4
            hits = {label[i:i+2] for i in range(len(label)-1)} & grams
            best = max(best, min(len(hits), 3))
        return best
    return score


def arc_spans(project):
    from narrative_gate import total

    start = 1
    last = total(project)
    ends = {min(v["end"],last) for v in (project.get("master_outline") or {}).get("volumes", [])}
    for boundary in sorted(ends | {last}):
        while start <= boundary:
            span = plan_next_arc_span(start, boundary)
            yield span
            start = span[1] + 1


def resource_value(value, attribute=""):
    pattern = r"[0-9]{1,11}(?:\.[0-9]{1,8})?" if attribute in DECIMAL_FIELDS else r"[0-9]{1,11}"
    return Decimal(value) if isinstance(value,str) and re.fullmatch(pattern,value) else None


def account_field(row):
    field = row.get("field")
    if isinstance(field, str):
        subject = str(row.get("subject") or "")
        label = re.sub(r"灵石[（(](.{1,3}品)[）)]",r"\1灵石",field)
        units = set(_STONE.findall(label))
        numeric = str(row.get("value","")).isdecimal() or row.get("type") in ("credit","debit")
        if units and (numeric or re.search(r"余额|结余|数量|资产|库存|持有|剩余|灵石$|灵石[（(]", label)):
            return next(iter(units)) + "余额" if len(units) == 1 else "灵石余额"
        if field in {"余额","资产","资源","数量","库存","库存件数","账户余额","余额数量","资金","财产","balance"} or (
                numeric and _STONE.fullmatch(subject)):
            units = set(_STONE.findall(subject)) or set(_STONE.findall(str(row.get("quote") or "")))
            if units:
                return next(iter(units)) + "余额" if len(units) == 1 else "灵石余额"
    if field in {"库存", "库存数量", "inventory"}:
        return "库存件数"
    # A model may repeat the account holder in the field. Strip only the
    # verified subject, never merge named accounts by a loose suffix match.
    if isinstance(field,str) and isinstance(row.get("subject"),str):
        label = field.removeprefix(row["subject"]).removeprefix("的")
        if label in {"账户资金","私人账户资金","个人账户资金","私人账户余额","个人账户余额","账户余额"}:
            field = "账户余额"
    if field not in {"余额", "账户余额", "balance"}:
        return field
    label = row.get("account") or row.get("quote", "")
    matches = [key for key, pattern in (
        ("现金余额", r"现金|现钞"), ("银行卡余额", r"银行卡|卡内|卡里|银行账户"),
        ("采购预算", "采购预算"), ("公司资产", "公司资产")
    ) if re.search(pattern, str(label))]
    return matches[0] if len(matches) == 1 else field


def _actual_movement(pattern, quote):
    # A quote, pledge, request or a negated payment is not a realized transaction.
    for clause in re.split(r"[，,。；;！？]", quote):
        for match in pattern.finditer(clause):
            if not _PENDING.search(clause[:match.start()]):
                return True
    return False


def _quantity(token):
    """Read exact Arabic or Chinese quantities, including 万/亿, without float rounding."""
    token = token.translate(_NUMERALS)
    if not token or len(token) > 32:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", token):
        return Decimal(token)
    for unit, scale in (("亿", 10**8), ("万", 10**4), ("千", 1000), ("百", 100), ("十", 10)):
        if unit in token:
            left, _, right = token.partition(unit)
            if unit in right:
                return None
            high = _quantity(left) if left else 1
            low = _quantity(right) if right else 0
            if high is not None and low is not None and low < scale:
                return high * scale + low
            return None


def _amounts(text):
    for match in _MONEY.finditer(text):
        unit = match["unit"]
        value = _quantity(match["num"] + (unit if unit in ("万","亿") else ""))
        if value is not None:
            yield value + (Decimal("0.5") if unit == "两半" else 0)


def _stock_evidence(name, quote, *, event):
    """Only associate an item with counts and movements from its own clause."""
    for clause in re.split(r"[，,。；;！？\n]", quote):
        generic = name in {"店铺","仓库","库房","仓储","库存"} and "库存" in clause
        if not generic and name not in clause:
            continue
        if event and not _actual_movement(_STOCK_MOVEMENT, clause):
            continue
        if not event and (_PENDING.search(clause) or not re.search(r"库存|还剩|剩下|只剩|仅剩|共计|共有|总计|合计|只有|仅有|存有|还有|现有|清点|盘点",clause)):
            continue
        for match in re.finditer(f"({_COUNT}){_UNIT}",clause):
            before, after = clause[:match.start()], clause[match.end():]
            if not generic:
                if after.startswith(name):
                    if _STOCK_LABEL.match(after[len(name):]):
                        continue
                elif not re.search(re.escape(name) + r"(?:的?库存|还剩|有|共|现有|仅有|剩下|只剩|共计|总计|为|[：:])*$",before):
                    continue
            if (value := _quantity(match[1])) is not None:
                yield value,clause


_STONE_BALANCE = re.compile(r"余额|结余|剩余|剩下|还剩|只剩|尚余|仅剩|剩|共有|共计|一共|合计|总计|总数|现有|仅有|尚有|还有|存有|持有|库存|身上有|手[里中]有|袋[里中]有|原本?有|起初有|最初有")
_STONE_APPROX = re.compile(r"大约|约莫|大概|粗略|估摸|将近|超过|不足|不到|至少|至多|数十|上百|近[一二两三四五六七八九十百千万亿0-9]|约|余枚|多枚|左右|上下|[零一二两三四五六七八九十百千万亿0-9][余多几]")
_STONE_MOVE = {"credit":re.compile(r"实收|收[下到取了]|入账|到账|获得|赚[了到]|收入|收进"),
               "debit":re.compile(r"付[出给了清]|实付|支[付出]|交[出给付]|消耗|扣[除掉]|花[了掉去]")}
_STONE_NUMBER = re.compile(f"({_COUNT})(?:枚|颗|块|个)?")


def _stone_supported(row, *, event):
    """The owner, grade, transaction direction and exact amount must share a clause."""
    owner, field = row["subject"], account_field(row)
    amount = resource_value(str(row.get("amount" if event else "value")), field)
    if (amount is None or not owner or _STONE.search(owner)
            or owner in {"本人","未知","不详","主角","资产","库存","账户","数量"}):
        return False
    for clause in re.split(r"[，,。；;！？\n]", re.sub(r"\s+","",row["quote"])):
        if (owner not in clause or _PENDING.search(clause) or _STONE_APPROX.search(clause)
                or re.search(r"索赔|索取|作赔|赔偿要求|应付|开价|讨要|标价|拟付|要求|须赔|作为赔偿拿钱",clause)):
            continue
        units = list(_STONE.finditer(clause))
        if len(units) != 1 or units[0][0] + "余额" != field:
            continue
        unit = units[0]
        for count in _STONE_NUMBER.finditer(clause):
            if _quantity(count[1]) != amount or count.start() and clause[count.start()-1] in ".-负":
                continue
            if count.end() == unit.start():
                prefix = clause[:count.start()]
            elif unit.end() <= count.start() and re.fullmatch(
                    r"(?:的|余额|为|共|合计|总计|共有|只剩|还剩|剩余|尚余|现有|结余|为数|有|是|[：:])*",
                    clause[unit.end():count.start()]):
                prefix = clause[:count.start()]
            else:
                continue
            if owner not in prefix or re.search(r"看见|目睹|看着|发现|得知|听说|以为|据说|传闻|猜测|认为",prefix):
                continue
            if event:
                direct = prefix[prefix.find(owner)+len(owner):]
                movement = _STONE_MOVE[row["type"]].search(direct)
                if movement and re.fullmatch(r"(?:当场|已经|实际|又|随后|共|一共|刚刚|才|已|终于|这次|这笔|亲手|总计|立即|随即)*(?:从.{1,8}处)?",
                                             direct[:movement.start()]):
                    return True
            elif _STONE_BALANCE.search(prefix) and not any(p.search(prefix) for p in _STONE_MOVE.values()):
                return True
    return False


def resource_evidence_gap(row):
    """Reject spurious extraction, not the manuscript. Arithmetic is checked separately."""
    field, name, quote = account_field(row), row["subject"], row["quote"]
    event = row.get("type") in ("credit", "debit")
    if field in STONE_FIELDS:
        if not _stone_supported(row,event=event):
            return "原句未同时证实账户主体、灵石品级与精确" + ("收支方向和数量" if event else "余额")
    elif field in INVENTORY_FIELDS:
        counts = {count for count,_ in _stock_evidence(name,quote,event=event)}
        if not counts:
            return "原句没有同一物资的实际交接、消耗或明确盘点数量"
        stated = resource_value(str(row.get("amount" if event else "value")),field)
        if not event and stated not in counts:
            return "库存数量未得到该物资的盘点原句支持"
        if _DOCUMENT.search(name):
            if stated is not None and stated not in counts:
                return "地点、页码、标记数量不能当作单据份数"
            if event and re.search(r"电子档案|电子文件|数据档案|电子版|电子副本",quote):
                return "电子资料和实体介质须分开核对"
    elif field in DECIMAL_FIELDS:
        clauses = [part for part in re.split(r"[，,。；;！？\n]",quote) if not _STONE.search(part)]
        if event and not any((_actual_movement(_INCOMING, part) or _actual_movement(_OUTGOING, part))
                             and list(_amounts(part)) for part in clauses):
            return "原句未证实实际收支，出示卡片、报价和预算不能记为付款"
        if not event and not any(_BALANCE.search(part) and not _PENDING.search(part)
                                 and resource_value(row.get("value"),field) in _amounts(part) for part in clauses):
            return "原句不能证明账户数额"
    return ""


def complete_stock_event(event):
    """Fill one missing endpoint only if an explicit movement count corroborates it."""
    field = event["field"]
    if field not in INVENTORY_FIELDS:
        return event
    start = resource_value(event.get("from"), field)
    missing = [key for key in ("amount","to") if event.get(key) in (None, "")]
    if start is None or len(missing) != 1:
        return event
    sign = 1 if event["type"] == "credit" else -1
    key = missing[0]
    other = resource_value(str(event.get("to" if key == "amount" else "amount")), field)
    if other is None:
        return event
    amount = (other - start) * sign if key == "amount" else other
    if amount <= 0:
        return event
    # Do not mistake a different item's quantity, a balance, or a map label for a delta.
    quote = event["quote"]
    quantities = list(_stock_evidence(event["subject"], quote, event=True))
    if len(re.findall(_COUNT + _UNIT, quote)) != 1 or len(quantities) != 1 or quantities[0][0] != amount:
        return event
    end = start + sign * amount
    if end < 0:
        return event
    return event | {key: str(amount if key == "amount" else end)}


def resource_chains(events):
    chains = {}
    for event in events:
        if event.get("type") in ("credit", "debit") and event.get("field") in RESOURCE_FIELDS:
            chains.setdefault((event.get("subject"), account_field(event)), []).append(event)
    return chains


def resource_problem(subject, attribute, previous, current, events):
    """Validate the opening amount, each transfer and the reported checkpoint."""
    if attribute not in RESOURCE_FIELDS:
        return ""
    after = resource_value(current, attribute)
    balance = resource_value(previous, attribute)
    checkpoints = set()
    for event in events:
        if event.get("subject") != subject or account_field(event) != attribute or event.get("type") not in ("debit","credit"):
            continue
        if attribute in DECIMAL_FIELDS and subject in (quote := event.get("quote","")):
            outgoing = re.search(re.escape(subject) + r"(?:当场|已|实际|又|随后|共|一共|刚刚)*(?:支付|付给|付出|付了|转给|汇给)",quote)
            incoming = re.search(re.escape(subject) + r"(?:当场|已|实际|又|随后|共|一共|刚刚)*(?:收到|收取|收了|收款|(?:的)?账户(?:内)?到账)",quote)
            incoming = incoming or re.search(r"(?:转给|付给|汇给|向|给)" + re.escape(subject) + r"(?:转账|汇款|付款|支付|了|[0-9零〇一二两三四五六七八九十百千万亿])",quote)
            if (event["type"] == "credit" and outgoing and not incoming or
                    event["type"] == "debit" and incoming and not outgoing):
                return "收支方向与原句中的付款人、收款人不符。"
        amount = resource_value(str(event.get("amount")), attribute)
        start = resource_value(event.get("from"), attribute)
        if amount is None or amount <= 0 or start is None:
            return "账本信息不完整，须提供正数 amount 和非负期初数量 from。"
        if resource_value(event.get("to"), attribute) is None:
            return "账本缺少有效期末数量 to，须核对同一资源的 from、amount 和 to。"
        if balance is not None and start != balance:
            return "资源变动的起始数量与已确认状态不一致。"
        checkpoints.add(start)
        balance = start + (amount if event["type"] == "credit" else -amount)
        if balance < 0 or resource_value(event.get("to"), attribute) != balance:
            return "资源扣减或增加的数量对不上。"
        quote = event.get("quote","")
        if quote and attribute in INVENTORY_FIELDS:
            matches = [clause for value,clause in _stock_evidence(subject,quote,event=True) if value == amount]
            if not matches:
                return "变动数量与该物资的原文不符。"
            wrong, right = (_STOCK_OUT,_STOCK_IN) if event["type"]=="credit" else (_STOCK_IN,_STOCK_OUT)
            if all(wrong.search(part) and not right.search(part) for part in matches):
                return "入库或消耗方向与该物资的原文不符。"
        if quote and attribute in DECIMAL_FIELDS:
            amounts = {value for part in re.split(r"[，,。；;！？\n]",quote)
                       if _actual_movement(_INCOMING,part) or _actual_movement(_OUTGOING,part)
                       for value in _amounts(re.split(r"余额|还剩|剩余|结余|只剩",part)[0])}
            if amount not in amounts:
                return "收支金额与所引原句不符，请核对数字和单位。"
        checkpoints.add(balance)
    if balance is None or after == balance or after in checkpoints:
        return ""
    return "资源数量变化缺少能核对的收支事件。"


def receipt_delta(receipt):
    balances, characters, promises, fulfilled, dropped = {}, {}, {}, [], []
    delta = {}
    for row in receipt.get("facts", []):
        name, field, value = row["subject"], account_field(row), row["value"]
        if row["kind"] != "fact":
            continue
        if field in RESOURCE_FIELDS and resource_value(value, field) is not None:
            balances[f"{name}／{field}"] = value
        elif field in {"立场档位", "stance_tier"} and value in {"-2","-1","0","1","2","+1","+2"}:
            characters.setdefault(name, {})["stance_tier"] = int(value)
        elif field in {"知情", "知识", "已知信息", "knowledge"}:
            characters.setdefault(name, {}).setdefault("add_known_facts", []).append(value)
        elif field in {"纪年", "故事时间", "story_clock"}:
            delta["story_clock"] = value
    for row in receipt.get("threads", []):
        if row["status"] == "resolved":
            fulfilled.append(row["id"])
        elif row["status"] == "dropped":
            dropped.append(row["id"])
        else:
            promises[row["id"]] = row["desc"]
    # An evidenced transaction can establish a closing balance even without a duplicate fact.
    for (name, field), chain in resource_chains(receipt.get("events", [])).items():
        key = f"{name}／{field}"
        closing = chain[-1].get("to")
        if not resource_problem(name, field, None, balances.get(key, closing), chain):
            balances[key] = closing
        else:
            balances.pop(key, None)
    if dropped:
        delta["drop_promises"] = dropped
    return delta | {"balance_set": balances, "character_updates": characters,
                    "add_promises": promises, "fulfill_promises": fulfilled}


def sync_serial_state(project):
    """Reconcile only committed, contiguous receipts, including edits and restored backups."""
    import plot_integrity as plot

    chapters = project.get("chapters", [])
    events = project.get("fact_events") or []
    if not (events or project.get("fact_state") or project.get("arc_archives")
            or any(c.get("plot_audit") for c in chapters)):
        return
    prefix = next((i for i,c in enumerate(chapters) if not c.get("plot_audit") and not c.get("legacy_frozen")), len(chapters))
    dependencies = plot.dependency_hashes(project, prefix)
    semantic = plot.semantic_dependency_hashes(project, prefix)
    verified_events = []
    for chapter in chapters[:prefix]:
        number = chapter["number"]
        if not plot.current(project, number, dependencies, semantic):
            break
        delta = receipt_delta(plot.body_receipt(chapter))
        verified_events.append({"chapter_no":number, "delta":delta})
    through = len(verified_events)
    project["fact_events"] = verified_events
    project["fact_state"] = replay_fact_events(project, through)

    archives = []
    for start,end in arc_spans(project):
        if end > through:
            break
        archives.append(build_arc_archive_entry(len(archives)+1, start, end, chapters[start-1:end]))
    project["arc_archives"] = archives


def indexed_records(project):
    from plot_integrity import body_receipt, ledger

    _,history,_,summaries=ledger(project,len(project["chapters"]))
    rows=[]
    open_facts={}
    def locator(number,quote):
        c=project["chapters"][number-1]
        start=c["body"].find(quote) if quote else -1
        return {"chapter_uid":c["uid"],"body_hash":c["plot_audit"]["body_hash"],
                "offset":start if start>=0 else None}

    for fact in history:
        key=(fact["kind"],fact["holder"],fact.get("entity_id") or fact["subject"],fact["field"])
        if key in open_facts:
            open_facts[key]["until_chapter"]=fact["chapter"]
        row={"record_kind":"fact","entity":fact["subject"],"attribute":fact["field"],
             "from_chapter":fact["chapter"],"until_chapter":None,"evidence":fact["quote"],"data":fact,
             "source":locator(fact["chapter"],fact["quote"])}
        open_facts[key]=row
        rows.append(row)
    open_threads={}
    for chapter in project["chapters"][:len(summaries)]:
        receipt = body_receipt(chapter)
        for event in receipt.get("events",[]):
            subject,field=event.get("subject"),event.get("field")
            if not isinstance(subject,str) or not isinstance(field,str):
                continue
            rows.append({"record_kind":"event","entity":subject,"attribute":field,
                         "from_chapter":chapter["number"],"until_chapter":None,
                         "evidence":event.get("quote",""),"data":event,
                         "source":locator(chapter["number"],event.get("quote",""))})
        for thread in receipt.get("threads",[]):
            if thread["id"] in open_threads:
                open_threads[thread["id"]]["until_chapter"]=chapter["number"]
            row={"record_kind":"thread","entity":thread["id"],"attribute":"伏笔",
                 "from_chapter":chapter["number"],"until_chapter":None,
                 "evidence":thread["quote"],"data":thread,
                 "source":locator(chapter["number"],thread["quote"])}
            open_threads[thread["id"]]=row
            rows.append(row)
    return rows
