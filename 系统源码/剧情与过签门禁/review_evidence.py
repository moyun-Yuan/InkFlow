"""Common sampling, fingerprints and source offsets for review evidence."""

from functools import lru_cache
import hashlib
import json
import re
import unicodedata


def sig(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@lru_cache(maxsize=512)
def body_hash(text):
    return sig(text)


def sampled_chapter_numbers(total, *, head, tail, middle):
    return sorted({*range(1, min(head, total) + 1), *range(max(1, total-tail+1), total+1), *middle})


def indexed_text(text, *, keep=None, map_char=None):
    """Strip whitespace and retain the source index of every emitted character."""
    chunks, offsets = [], []
    for index, char in enumerate(text):
        if char.isspace() or (keep is not None and not keep(text, index)):
            continue
        mapped = char if map_char is None else map_char(char)
        chunks.append(mapped)
        offsets.extend([index] * len(mapped))
    return "".join(chunks), offsets


# The code identifies a defect, while scope identifies an observation of it.
CATEGORIES = ("continuity", "knowledge", "causality", "hooks", "pace", "character",
              "clarity", "wording", "rules", "opening", "ending", "progression",
              "position", "payoff", "safety", "originality", "chapter_boundary")


def normalized(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split()).strip("。.!！")


def issue_category(row):
    category = row.get("category") or row.get("dimension")
    kind = row.get("kind")
    if kind and kind not in ("story", "body"):
        return str(kind)
    return str(category or "progression")


CONTINUITY_REVIEW = (
    "核对知情范围时，组织相同、同一职务或某人认出身份，均不能证明另一人也知情。"
    "必须引出当事人目击、获报或传讯的正文。判定物证毁损时连读相邻原句，区分物件本体和被烧掉的附着物，"
    "排除未执行、否定及幸存反证。仅近名不能认作同物。逐笔核实整株耗尽、剩余部位、再次取得的原句。"
    "核对同一承诺是否有两次最终兑现，区分短期压制和根除，重复出手需对照各自对象、代价和结果。"
)
_KNOWLEDGE = re.compile(r"必然|必定|必应|应该|理应|本应|应当|应已|应知|不可能不|不可能没|不应不|没理由不|"
                        r"不可能.{0,6}不|同属|同为|同门|同一(?:组织|门派|宗门|势力|部门)|消息.{0,4}互通|共享")
_KNOWS = re.compile(r"知情|知道|得知|知晓|应知|认识|认出|辨认|认不出|认不得|获悉|传达|通报|上报|消息|情报|信息")
_TRANSFER = re.compile(r"亲眼(?:所见|目睹|看到|看见)|亲耳听|早已知道|早已知晓|收到了?.{0,8}(?:回报|禀报|消息|传讯|密信|报告|通知)|"
                       r"听完.{0,10}(?:禀报|汇报|回报)|当面告知|已经?向.{1,10}(?:告知|禀告|汇报|通报)|"
                       r"(?:已经?|当即|亲自)(?:告知|告诉|通知|禀报|传讯|发信)|得知.{0,12}(?:真相|身份)")
_DESTROYED = re.compile(r"焚(?:毁|尽|烧)|烧(?:毁|尽|成|掉|光)|销毁|化为灰烬|付之一炬|毁于火|毁掉|已毁")
_SURVIVED = re.compile(r"(?:(?:不曾|没有|并未|未被|不但没|未|没被|没)(?:被|遭|完全|彻底|烧成)?"
                       r"(?:化(?:为|作)灰烬|成灰|烧毁|焚毁|烧掉|烧尽|烧光|损毁|烧着|烧坏|燃烧)|"
                       r"(?:完好无损|毫发无损|分毫未损|安然无恙)|(?:烧|焚)(?:去|掉|尽|毁)的(?:只是|仅是|是).{0,8}(?:怨力|附着物|污渍|字迹|煞气))")


def weigh_continuity_evidence(issue, bodies):
    """Bound decisive claims by the supplied, verified passages; retain the original critique."""
    if issue.get("severity") != "blocking" or issue.get("poison") or issue.get("kind") in {"rules","safety"}:
        return issue
    reason = issue["reason"]
    citations = [issue, *issue.get("related", [])]
    if (_KNOWLEDGE.search(reason) or issue.get("category")=="knowledge") and _KNOWS.search(reason):
        if not any(_TRANSFER.search(row["quote"]) and not re.search(r"未曾|未能|未向|没有|并未|若是|如果|假如",row["quote"])
                   for row in citations):
            return issue | {"severity":"warning", "evidence_note":"缺少当事人目击或获报的引文，不能据同一组织推断知情。"}
    if _DESTROYED.search(reason):
        for row in citations:
            body, quote = bodies.get(row["chapter"], ""), row["quote"]
            pos = body.find(quote)
            if pos < 0 or not re.search(r"火|焚|烧|灰烬|燃",quote):
                continue
            # Inspect the continuation of an abbreviated citation in its own scene.
            scene = body[max(0,pos-40):pos+len(quote)+180]
            # A different object surviving the fire cannot disprove this finding.
            survival=_SURVIVED.search(scene)
            if survival:
                prefix=re.split(r"[。；！？\n，]",scene[:survival.start()])[-1]
                subject=re.sub(r"(?:不仅|不但|反而|竟然|却|也|仍然|竟|并|居然)$","",prefix)
                subject=re.sub(r"^(?:那张|这张|那封|那份|那件|这份|那本|那枚|这件|其中的)","",subject)
                if (2<=len(subject)<=8 and subject not in (reason+quote)
                        and not re.search(r"^(?:它们?|实物|本体|纸张|物证|原件|纸页|上面|表面)$",subject)):
                    continue
                return issue | {"severity":"warning", "evidence_note":"相邻原句含幸存或局部焚除反证，需核实损毁的对象。",
                                "counter_evidence":{"chapter":row["chapter"],"quote":scene}}
    return issue


_FINALITY = re.compile(r"(?:彻底|永久|永远|完全)(?:被|地|得以)?(?:解除|消除|化解|根除|解开|破除|斩断|崩解|消散|清除|终结)")
_UNIQUE_EFFECT = re.compile(r"(?:[\d一二三四五六七八九十百千数多]+年[\u3400-\u9fff]{0,7}|[\u3400-\u9fff]{2,6})"
                            r"(?:死劫|命劫|蛊毒|毒咒|绝症|诅咒|封印|契约|禁制|锚点|顽疾|心魔)")
_PREVIOUSLY = re.compile(r"先前|曾经|那时|早已|早在|想起|回想|记得|回忆|回顾|当初|多年前|自从|上次|从前|"
                          r"之后|以后|此前|那次|那一日|当年|得知|听说|听闻|据说|听到|提起|谈起|传闻|复发|重现|重新|再度|"
                          r"吗|若|[？?]|假如|希望|将会|一定要|能否|可能|准备|誓要|必须|暂时|差点|以为|不|没|未")
_WHOLE = re.compile(r"(?:整株|整棵|整朵|整枚|整颗|整瓶|全部的?|所有的?)([\u3400-\u9fff]{2,8}?)"
                    r"(?=都|已|被|化作|化为|化成|入锅|下锅|投入|丢进|烧尽|耗尽|用完|吃完|吞下|熬成|煮成|[，,。])")
_EXHAUST = re.compile(r"化(?:作|为|成|汤)|烧尽|耗尽|用完|吃完|吞下|熬成|煮成|尽数投入|一滴不剩")


@lru_cache(maxsize=512)
def _continuity_clues(body):
    """Only index explicit claims. Matching names are comparison cues, never proof of identity."""
    clues=[]
    if not (_FINALITY.search(body) or _EXHAUST.search(body)):
        return ()
    for match in re.finditer(r"[^。！？!?\n]+[。！？!?]?", body):
        text=match.group().strip()
        if not text or len(text)>300:
            continue
        if _FINALITY.search(text) and not _PREVIOUSLY.search(text) and (effect:=_UNIQUE_EFFECT.search(text)):
            name=re.sub(r"^(?:那道|那场|这道|这场|身上的|体内的|终于|至此|如今|彻底解除|彻底化解|彻底消除)","",effect.group())
            if term:=re.search(r"[\d一二三四五六七八九十百千数多]+年.+$", name):
                name=term.group()
            if len(name)>=4:
                clues.append(("payoff",name,text))
        if _EXHAUST.search(text) and (whole:=_WHOLE.search(text)) and not re.search(r"若|假如|没|未|想要|打算|准备",text):
            clues.append(("inventory",whole[1],text))
    return tuple(clues)


def continuity_pairs(chapters, *, inventory=True):
    """Supply both original lines, including when the two chapters are in different windows."""
    paid,used={},{}
    findings=[]
    for chapter in chapters:
        n,body=chapter["number"],chapter["body"]
        for name,(earlier,quote) in list(used.items()):
            if name not in body:
                continue
            for sentence in re.finditer(r"[^。！？!?\n]+[。！？!?]?", body):
                text=sentence.group().strip()
                if (name in text and len(text)<=300 and re.search(r"取出|拿出|端出|掏出|丢入|投入|放入|整株|整棵|完整",text)
                        and not re.search(r"新得|新采|重新买|又一|另一|第二|剩余|残渣|碎片|余汤",text)):
                    findings.append({"left_chapter":earlier,"right_chapter":n,"left_anchor":quote,"right_anchor":text,
                                     "kind":"inventory","reason":f"核实{name}整份耗用后再出现的来源，区分同名新物、余量与原物。"})
                    used.pop(name)
                    break
        for kind,name,text in _continuity_clues(body):
            if kind=="inventory":
                if inventory:
                    used[name]=(n,text)
                continue
            if name in paid and paid[name][0] != n:
                earlier,quote=paid[name]
                findings.append({"left_chapter":earlier,"right_chapter":n,"left_anchor":quote,"right_anchor":text,
                                 "kind":"payoff","reason":f"{name}两次宣告彻底解决，请核实首次范围、复发原因和本次代价。"})
            paid[name]=(n,text)
        if len(findings)>=12:
            break
    return findings[:12]


def identify(project, row, *, stamp=None):
    number = row.get("chapter")
    chapters = project.get("chapters", ())
    if number == 0 and stamp is None:
        stamp = [None, sig(json.dumps([[c.get("uid"),body_hash(c.get("body",""))] for c in chapters]))]
    if type(number) is not int or not 0 <= number <= len(chapters):
        return dict(row)
    if stamp is None:
        chapter = chapters[number - 1]
        stamp = [chapter.get("uid"), body_hash(chapter.get("body", ""))]
    key = [project.get("id"), stamp, number, normalized(row.get("quote")),
           issue_category(row), normalized(row.get("reason"))]
    return dict(row, issue_id=sig(json.dumps(key, ensure_ascii=False)), issue_basis=stamp)


def identify_report(project, report):
    if "issues" in report:
        report["issues"] = [identify(project, row) for row in report["issues"]]
    return report


def finding_views(project, reports):
    """Keep display ownership separate from immutable source indices used by repairs."""
    groups, views = {}, {}
    dispositions = project.get("review_dispositions") or {}
    for scope, report in reports.items():
        rows = []
        for index, raw in enumerate(report.get("issues") or ()):
            stamp = (report.get("chapter_bodies") or {}).get(str(raw.get("chapter")))
            if raw.get("issue_id"):
                row = dict(raw)
            elif report.get("historical") and not stamp:
                rows.append(dict(raw, source_index=index))
                continue
            else:
                row = identify(project, raw, stamp=stamp)
            rows.append(row)
            row["source_index"] = index
            if row.get("issue_id"):
                groups.setdefault(row["issue_id"], []).append((scope, row))
        views[scope] = dict(report, issues=rows) if report else {}
    for key, group in groups.items():
        archived = (project.get("review_issue_sources") or {}).get(key, [])
        sources = list(dict.fromkeys([*archived, *(scope for scope, _ in group)]))
        owner = min(group, key=lambda pair: (
            pair[1].get("patch_state") not in (None, "current"),
            pair[1].get("severity") != "blocking", pair[1].get("quote_verified") is False))[1]
        for _, row in group:
            fixed = key in dispositions and dispositions[key] != row.get("issue_basis")
            if fixed:
                n = row["chapter"]
                # Undo or restore to the reported version reopens the finding.
                ch = project["chapters"][n-1] if n <= len(project["chapters"]) else {}
                fixed = [ch.get("uid"), body_hash(ch.get("body", ""))] != row.get("issue_basis")
            row.update(sources=sources, disposition="resolved" if fixed else "open",
                       shared_duplicate=row is not owner or fixed)
    return views


def record_sources(project, scope, report):
    identify_report(project, report)
    for row in report.get("issues", ()):
        if key := row.get("issue_id"):
            sources = project.setdefault("review_issue_sources", {}).setdefault(key, [])
            if scope not in sources:
                sources.append(scope)



def settle_revision(project, chapter, result, findings):
    """Only an adopted, checked repair may settle an old version's selected finding."""
    if not (result.get("plot_audit") or {}).get("passed") or chapter["body"] == result["body"]:
        return
    for row in findings:
        original = identify(project, row)
        if row.get("issue_id") and original.get("issue_id") == row["issue_id"]:
            quote = normalized(row.get("quote"))
            if quote and quote not in normalized(result["body"]):
                project.setdefault("review_dispositions", {})[row["issue_id"]] = [
                    chapter["uid"], body_hash(result["body"])]
