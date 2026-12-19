"""Keep internal acceptance limits and legacy size instructions out of prose requests."""
import re

import editorial_profiles as profiles

KEEP_SCALE = "沿用原稿篇幅和节奏，只改有依据的问题，不为凑字数增删"
_COUNT = r"\d(?:[,，]?\d){2,5}"
_RANGE = r"\s*字?\s*[-–—~～－至到]\s*"
_DIRECTIVE = re.compile(
    r"(第\s*\d+\s*章|本章|每章|单章|章均|正文|成稿|篇幅|目标字数|字数目标|字数要求|目标正文字符)"
    r"(?:正文|目标|篇幅|字数|长度|要求|控制|扩写|精简|写到|写至|写|约|为|在|至少|不超过|以内|[：:=\s])*"
    + _COUNT + "(?:" + _RANGE + _COUNT + r")?\s*字"
)
_AUDIT_BAND = re.compile(
    r"(?:正文|篇幅|字数|成稿|本章|每章|单章|验收|合格|允许|要求|控制|目标|限定|限制|范围|区间|上下限|在|为|须|应|需|约|[：: ])*"
    r"(?:1[,，]?800" + _RANGE + r"(?:2[,，]?700|3[,，]?600)|1[,，]?850" + _RANGE + r"2[,，]?(?:550|700)|"
    r"(?:上限|下限|最多|最少|最低|最高|不超过|不少于|不得超过|不得低于|至少)\s*[为：: ]*\s*(?:1[,，]?800|2[,，]?700))"
    r"(?:\s*字|(?![\d,，])(?=\s*(?:$|[。；，、！! \n])))"
)
_POINT_TARGET = re.compile(
    r"(?:按|控制在|调整到|目标[为约：: ]*)\s*(?:约\s*)?" + _COUNT + r"\s*字(?:的?目标)?"
)


def chapter_length_notes(notes, *, target=profiles.SERIAL_CHAPTER_TARGET, limits_only=False):
    replacement = KEEP_SCALE if target is None else f"正文目标约 {target} 字"
    if limits_only:
        # Engine templates also describe memory, outline and summary sizes.
        # Only remove internal acceptance limits from those mixed instructions.
        return _AUDIT_BAND.sub(replacement, notes)
    # One pass prevents re-matching the replacement. Do not run on quoted prose.
    def replace(match):
        prefix = match[1] or ""
        if prefix not in ("本章", "每章", "单章", "章均") and not prefix.startswith("第"):
            prefix = ""
        return prefix + replacement
    return _LENGTH_NOTE.sub(replace, notes)


_LENGTH_NOTE = re.compile("|".join((p.pattern for p in (_DIRECTIVE, _AUDIT_BAND, _POINT_TARGET))))


def _instruction(value, target):
    if isinstance(value, str):
        return chapter_length_notes(value, target=target)
    if isinstance(value, list):
        return [_instruction(item, target) for item in value]
    if isinstance(value, dict):
        return {k: _instruction(v, target) if k in {
            "guidance", "outline", "章纲", "reason", "fix", "instruction", "target", "要求", "建议"
        } else v for k, v in value.items()}
    return value


def writer_instructions(data, target):
    """Filter instruction fields only. Preserve literal manuscripts, quotes and factual ledgers."""
    clean = dict(data)
    for key in ("目标正文字符", "本章目标字数"):
        if target is None:
            clean.pop(key, None)
        elif key in clean:
            clean[key] = target
    for key in ("作者全书正文限制", "作者本章正文限制", "本章大纲", "本章章纲", "本次补充要求", "选题约束",
                "本章审阅意见", "本章审核意见", "审核意见", "复核反馈", "原审核必须逐项处理的意见", "定点修补复核反馈",
                "本章", "本章读者兑现目标", "后续章纲，仅用于铺垫", "前几章章纲", "上批章纲",
                "已验证的修订经验（仅参考，服从本书规格和作者要求）"):
        if key in clean:
            clean[key] = _instruction(clean[key], target)
    return clean
