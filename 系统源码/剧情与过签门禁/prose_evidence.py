"""Shared literal evidence for the candidate gate and submission preflight."""
from __future__ import annotations

from functools import lru_cache
import re

from review_evidence import indexed_text


_QUOTED = re.compile(r'“[^“”]*”|「[^「」]*」|『[^『』]*』|‘[^‘’]*’|"[^"\n]*"')
_RECALL = re.compile(r"(?:回忆|想起|记起|回想|回响|回荡|原话|复述|重读|重念|引用|默念|誓词|碑文|信上写|又念了一遍)[^。！？\n]{0,26}$")
_META = re.compile(
    r"第\s*[0-9０-９零〇一二两三四五六七八九十百千万]+\s*章(?:节)?"
    r"|(?:这|那)一卷(?:的)?(?:终局|结局|开篇|高潮|结尾|收尾|终章|伏笔)"
    r"|(?:本卷|本章|下章|下一章)(?:的)?(?:终局|结局|开篇|高潮|结尾|收尾|伏笔)"
    r"|(?:章尾|章末钩子|章末悬念|章节提要|章纲|本章目标)\s*[：:]"
)
_TEXT_REFERENCE = re.compile(
    r"《[^》\n]+》|卷宗|法典|条例|法条|法律|章程|法规|契约|合约|合同|文书|条款|手册|经书|"
    r"秘籍|功法|典籍|日记|教材|课本|账册|话本|小说|书中|这本书|书里|书上|翻到|读到|读完|念到|背到|写到|连载|目录"
)


def meta_references(body, titles=()):
    """Look for narrator references, excluding in-world documents and speech."""
    quoted = [m.span() for m in _QUOTED.finditer(body)]
    for match in _META.finditer(body):
        start, end = match.span()
        if match[0].startswith("第"):
            before = body[max(0, start-36):start]
            if (_TEXT_REFERENCE.search(before.split("。")[-1])
                    or re.search(r"【离线演示稿[^】\n]*$",before)
                    or re.match(r"\s*第.{1,7}[条款节]", body[end:])
                    or any(a < start < b for a, b in quoted)):
                continue
            # Generated headings are stripped separately. A standalone heading
            # at the top of an imported chapter isn't narrative leakage.
            if not body[:start].strip() and re.match(r"[ \t]+[^\n]{1,30}(?:\n|$)", body[end:]):
                continue
        yield match[0]
    used_titles = {title.strip() for title in titles if isinstance(title, str) and len(title.strip()) >= 3}
    if used_titles:
        for match in re.finditer(r"【([^【】\n]{3,60})】", body):
            if match[1] in used_titles and not _TEXT_REFERENCE.search(body[max(0,match.start()-24):match.start()]):
                yield match[0]


def _callback(text, start, end):
    if _RECALL.search(text[max(0,start-40):start]):
        return True
    return any(m.start() <= start + 1 and end <= m.end() + 1 for m in _QUOTED.finditer(text))


def _short_refrain(piece):
    # The threshold concerns the length of a distinct phrase. A rhythmic line
    # of 10 characters doesn't become a 20-character passage on the third beat.
    return any(piece.startswith(piece[:size]*2) and piece[size:]==piece[:-size]
               for size in range(1,min(20,len(piece)//2+1)))


@lru_cache(maxsize=128)
def _stripped(text):
    return indexed_text(text)


@lru_cache(maxsize=24)
def _seeds(text, size):
    stripped, _ = _stripped(text)
    index = {}
    for pos in range(len(stripped)-size+1):
        index.setdefault(stripped[pos:pos+size], pos)
    return index


@lru_cache(maxsize=768)
def _matches(body, previous):
    """Return non-overlapping runs and offsets in both unmodified sources."""
    within = previous is None
    size = 20 if within else 40
    source = body if within else previous
    target, offsets = _stripped(body)
    earlier, prior_offsets = _stripped(source)
    if min(len(earlier), len(target)) < size:
        return ()
    index = _seeds(source, size)
    found = []
    pos = 0
    while pos + size <= len(target):
        seed = target[pos:pos+size]
        start = index.get(seed)
        if start is None or (within and pos-start < size):
            pos += 1
            continue
        # Repeated punctuation, sound effects and rhythmic short refrains are
        # not repeated stretches of narrative.
        if len(set(seed)) < 7 or re.search(r"(.)\1{7,}", seed) or re.fullmatch(r"(.{1,10})\1+.{0,2}", seed):
            pos += 1
            continue
        cap = min(len(target)-pos, len(earlier)-start)
        if within:
            cap = min(cap, pos-start)
        run = size
        while run < cap and earlier[start+run] == target[pos+run]:
            run += 1
        a, b = offsets[pos], offsets[pos+run-1]+1
        c, d = prior_offsets[start], prior_offsets[start+run-1]+1
        if not _short_refrain(target[pos:pos+run]) and not _callback(body, a, b):
            found.append((a,b,c,d,run))
        pos += run
    return tuple(found)


def duplicate_runs(body, previous=None):
    source = body if previous is None else previous
    return [dict(start=a, end=b, quote=body[a:b], source_start=c, source_end=d,
                 source_quote=source[c:d], length=length)
            for a,b,c,d,length in _matches(body,previous)]


def duplicate_issues(body, prior):
    for chapter in [None, *prior]:
        source = chapter.get("body") if chapter else None
        if chapter and not source:
            continue
        spans = duplicate_runs(body, source)
        if not spans:
            continue
        longest = max(spans,key=lambda row:row["length"])
        origin = f"第{chapter['number']}章" if chapter else "章内"
        issue = {"kind":"cross_chapter_echo" if chapter else "chapter_echo",
                 "severity":"blocking", "origin":"code", "category":"clarity",
                 "quote":longest["quote"][:220], "source_ids":[], "passages":spans,
                 "reason":f"与{origin}前文有{len(spans)}处连片重复，最长连续{longest['length']}字。"
                          "保留首次发生的动作，改写后一次并推进结果。如为引用或回忆，明确标出。"}
        if chapter:
            issue["related"] = [{"chapter":chapter["number"],"quote":longest["source_quote"][:220]}]
        yield issue


_SPEECH_END = re.compile(
    r"^(?:(?:[\u4e00-\u9fff]{1,5}[，,！])?(?:你|您|我|咱们|别|快|给我|不许|住手|走|滚|闭嘴|放开|站住|救命|小心))"
    r"[^“”「」『』。\n]{0,90}?[！？](?=[\u4e00-\u9fff]{1,7}(?:喊|叫|说|问|道|吼|喝|骂|答|低声|看着|盯着|厉声|怒声|咬牙|目眦|急得|急忙|攥紧|抬手|一把))"
)


def unmarked_lines(body):
    masked = _QUOTED.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), body)
    for raw, line in zip(body.splitlines(), masked.splitlines()):
        if _SPEECH_END.match(line.strip()):
            yield raw.strip()[:220]


def readable_paragraphs(body):
    """For generated blocks only, insert breaks at complete unquoted sentences."""
    if all(len(line)<=390 for line in body.splitlines()):
        return body
    rows = []
    for line in body.splitlines():
        if len(line) <= 390:
            rows.append(line)
            continue
        start = 0
        for m in re.finditer(r'“[^“”]*”|「[^「」]*」|『[^『』]*』|[。！？!?]+[”」』]*',line):
            if m.end()-start >= 120 and line[m.end():].strip() and (
                    m[0][0] in "。！？!?" or re.search(r"[。！？!?][”」』]$",m[0])):
                rows.append(line[start:m.end()])
                start = m.end()
        rows.append(line[start:])
    return "\n".join(rows)


def wording_warnings(body, prior):
    for m in re.finditer(r"头头上|眼睁骂道|陪陪葬|肃穆肃然|宽敞的逼仄|狭窄的宽敞",body):
        yield body[max(0,m.start()-10):m.end()+10], "疑似叠字、漏字或修饰矛盾，核对原句后再改。"
    longest = max(body.splitlines(), key=len, default="")
    if len(longest) > 390:
        yield longest[:90], f"长段有{len(longest)}字符，建议按说话人、动作和结果拆成短段。"
    for noun in ("碗","杯","盏","罐","盆","壶"):
        item = re.compile(r"(?:青瓷|白瓷|粗陶|瓷|陶)"+noun)
        hit = item.search(body)
        if hit:
            previous = next(((ch["number"], match[0]) for ch in reversed(prior)
                             if (match:=item.search(ch["body"]))), None)
            if previous and previous[1] != hit[0]:
                yield hit[0],f"第{previous[0]}章写「{previous[1]}」，请核对是否为同一件器物及材质。"
    routes = {}
    for m in re.finditer(r"(?:^|[。！？\n])([\u4e00-\u9fff]{2,4}?)(?:刚|也|又|才|已经|随即)?"
                         r"(?:从|自|由)([\u4e00-\u9fff]{2,9}?)(?:赶来|赶到|抵达|回来|返回|赶回|飞来|来到|走来|走向|赶往)",body):
        actor = m[1]
        previous = routes.get(actor)
        if previous and previous[2] != m[2] and not re.search(
                r"次日|翌日|第二天|日后|时辰后|离开|折返|赶回|回忆",body[previous.end():m.start()]):
            yield m[0].strip("。！？\n"),f"同章另有「{previous[0].strip()}」，请核对{actor}的两次出发与抵达是否有中途转场。"
        routes[actor] = m


def recent_actions(chapters):
    """Only send recent manuscript evidence, including results outside the tail."""
    result = []
    for chapter in chapters[-5:]:
        body = chapter.get("body","")
        if not body.strip():
            continue
        sentences = re.findall(r"[^。！？\n]+[。！？]?",body)
        events = [line for line in sentences if re.search(
            r"夺冠|获胜|胜出|赢得|赢下|赢了|已结束|已经|宣判|归属|交接|接过|递给|用尽|耗尽|售罄|"
            r"破碎|粉碎|炸裂|摧毁|出剑|拦住|传讯|抵达|赶到|赶回|赶往|启程|离开|归还|失去|击退", line)]
        result.append({"章":chapter["number"],"结果原句":[s[:100] for s in events[-3:]],
                       "上次收尾":body.strip()[-110:]})
    return result


def known_names(project):
    cards = project.get("role_cards") or ()
    names = [r.get("name") for r in cards if isinstance(r,dict)]
    names += [project.get("protagonist"),(project.get("launch") or {}).get("protagonist")]
    return {name.strip() for name in names if isinstance(name,str) and 2<=len(name.strip())<=8}


def replaced_name(project, original, diffs):
    """Catch an unintroduced name replacing a locked actor in the same action."""
    known = known_names(project)
    for row in diffs:
        before, after = row["before"], row["after"]
        for name in known:
            if name not in before or name in after:
                continue
            left, _, right = before.partition(name)
            if len(right)<4:
                continue
            pat = re.escape(left[-8:])+r"([\u4e00-\u9fff]{2,4})"+re.escape(right[:8])
            if hit:=re.search(pat,after):
                other=hit[1]
                if other not in original and other not in known and not other.startswith(("她","他","自己","对方")):
                    return name,other


def wrong_name(project,quote,reason):
    """Only promote explicit, text-backed name conflicts with a known role."""
    if re.search(r"疑似|可能|或许|是否|不确定|并无|未发现|暂无",reason):
        return False
    if not re.search(r"错名|串名|误写|写错|(?:名字|姓名|人名|主角名)[^。！？]{0,24}(?:不符|不一致)",reason):
        return False
    known = known_names(project)
    if not any(name in reason for name in known):
        return False
    return any(name in quote and name not in known for name in
               re.findall(r"[「“‘]([\u4e00-\u9fff]{2,4})[」”’]",reason))
