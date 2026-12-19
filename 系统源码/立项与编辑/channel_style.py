"""Channel style contract: the book-level style axis is 男频 / 女频."""

BOOK_CHANNELS = ("男频", "女频")

LEGACY_CHANNEL_ALIASES = {
    "男频": "男频", "女频": "女频",
    "男生": "男频", "女生": "女频",
    "AI 推荐": None, "": None, "自动": None, "通用": None,
}

MALE_PURE_RULES = (
    "【男频纯正爽文铁律】本书是一爽到底的男频爽文：主角全程不受伤致残、不吃瘪、不受辱、不被长期压制、"
    "不失去重要资产、亲人、挚友或核心底牌，不出现不可逆的牺牲与遗憾。冲突来自更强的对手和更大的局面，"
    "不来自主角受损。每一次受挫都必须在同章或下一章内以更大收益反手兑现；章末必须是主角掌握主动。"
    "全书结局为绝对美好结局（HE）：主冲突当场解决，主角所得与关键关系圆满，反派彻底退场。"
)

MALE_STAGE_RULES = {
    "ideation": "立项：每条灵感都必须让主角靠信息差/金手指/硬实力当场翻盘，禁止以「付出代价」作为核心卖点。",
    "master_outline": "总纲：每卷绑定一次「更高量级对手主动挑衅→主角当场碾压→战果与资源全额落袋」的爆点；"
                       "严禁规划主角受伤、失忆、破产、亲友被夺、尊严受辱等不可逆损失。",
    "outline": "章纲：每章至少一个主角主动出手并拿到可见结果的节点；章末应保住主角主动权，"
               "不得以主角陷入绝境、被擒、被误解收尾。",
    "write": "正文：动作与对话优先，爽点当场兑现；主角的让步只能是战术性示弱，且在本章内反手赢回。",
    "repair": "修复：只修表达与节奏，不得以「增加挫折感/代价感」为修改方向。",
    "revise": "改稿：任何修订都不得删掉主角的既得收益或加入新的损失。",
    "ending": "结局：写足主角的所得、地位、资源与关系圆满；禁止开放式、苦乐参半、牺牲式收尾。",
}


def male_rules(stage: str, number: int | None = None) -> str:
    return MALE_PURE_RULES + "\n" + MALE_STAGE_RULES.get(stage, "")


def style_rules(project, stage: str, number: int | None = None) -> str:
    from editorial_profiles import resolve_book_profile
    return male_rules(stage, number) if resolve_book_profile(project)["channel"] == "男频" else ""


def normalize_style_channel(value, *, genre="", seed="", title="", tags=None) -> str:
    """严格返回 '男频' 或 '女频'；历史值映射，不抛错。"""
    raw = str(value or "").strip()
    alias = LEGACY_CHANNEL_ALIASES.get(raw)
    if alias:
        return alias
    blob = " ".join([raw, str(genre or ""), str(title or ""), str(seed or "")[:400],
                     " ".join(str(t) for t in (tags or []))])
    if raw.startswith("男") or "男频" in blob:
        return "男频"
    if raw.startswith("女") or "女频" in blob:
        return "女频"
    from editorial_profiles import infer_channel
    return infer_channel(raw, genre=genre, title=title, seed=seed, tags=tags)

MALE_PERFECT_ENDING_RULE = (
    "【男频绝对美好结局】终章必须：①当场解决主冲突；②保住并扩大核心资产、班底与亲友；"
    "③拿到与全书铺垫相称的地位、资源或关系圆满；④主要反派彻底退场。"
    "禁止主角牺牲、重伤、失忆、孤独收场、开放结局、苦乐参半或「得到了什么也失去了什么」式收尾。")

def is_male(project):
    from editorial_profiles import infer_channel
    return infer_channel(project) == "男频"


def ending_rule(project):
    from creative_direction import HE_ENDING_RULE
    from editorial_profiles import is_female_cp_romance
    if is_male(project):
        return MALE_PERFECT_ENDING_RULE
    if is_female_cp_romance(project):
        return HE_ENDING_RULE
    return HE_ENDING_RULE.replace("已有感情主线时明确人物走到一起或维持圆满关系。",
                                  "无CP作品以女主自身选择、事业与关键人物的归宿兑现结局。")


def required_ending_rule(project):
    return ending_rule(project) if is_male(project) or project.get("ending_policy") == "he" else ""


def assessment_ending_rule(project):
    """Verify the ending against promises established in this manuscript."""
    from editorial_profiles import review_context

    context = review_context(project)
    if not context["is_completed"]:
        return ""
    if context["channel"] == "男频":
        return ("【男频绝对美好结局】核实主冲突解决、主角零代价获得本书承诺的成果，已建立的关键关系有美好归宿。"
                f"本书兑现方式：{context['payoff']}。" +
                ("独行主角可以选择继续独行，不强加伴侣或班底。" if context["solo"] else ""))
    if project.get("ending_policy") != "he":
        return ""
    if context["relationship_mode"] == "cp":
        return "【圆满 HE 大结局】核实主冲突解决，感情中的选择与回应落地，双方已建立的目标得到正向兑现。"
    return "【圆满 HE 大结局】核实主冲突解决、女主自主选择以及已建立的人生或事业目标的正向兑现。"
