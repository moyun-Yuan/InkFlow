"""Unified 4-layer editorial profile system (Channel x Genre Overlay x Book x Scene Type).

Single source of truth for word-count bands, dialogue bounds, genre-specific prose
guardrails, and deterministic 0-token manuscript health rules. All books (existing
and new alike) follow the same unified standards.
"""
from __future__ import annotations

import os
import re
from creative_direction import TRACKS, track_channel
from channel_style import male_rules


SCENE_TYPES = {
    "action": "动作破局",
    "build": "蓄势铺垫",
    "clash": "正面交锋",
    "emotion": "情感拉扯",
    "reveal": "揭秘反转",
    "payoff": "爽点兑现",
}

SCENE_HINTS = {
    "action": "动作与推进为主，用具体选择和实战后果带动节奏，穿插关键短对话。",
    "build": "铺垫/基建/筹备章，严禁写成纯参数清单或说明书，须借人物分歧或阻碍带出信息。",
    "clash": "核心交锋/博弈/对峙章，须有高密度正面交锋对白与当场局势反转。",
    "emotion": "情感互动/关系拉扯章，须写出眼神、动作距离与有来有回的对白试探。",
    "reveal": "揭秘/调查/反转章，围绕关键线索与人物改口推进，少用旁白复述结论。",
    "payoff": "阶段兑现/收割高潮章，明确呈现可见硬收益、身份打脸或情感边界突破。",
}

# Unified prose texture thresholds (single source of truth shared by plot_integrity & submission_review)
PROSE_THRESHOLDS = {
    "sentence_cv": 0.22,
    "top_opener_ratio": 0.48,
    "bigram_mattr": 0.60,
    "essay_connectives": 5,
    "dash_density": 8,
}

SERIAL_CHAPTER_BAND = (1800, 2700)
# Draft capacity, dedicated length correction and volume planning are independent.
SERIAL_CHAPTER_TARGET = 1650
SERIAL_POLISH_TARGET = sum(SERIAL_CHAPTER_BAND) // 2  # Only for manual wording polish.
SERIAL_CHAPTER_FIT_TARGET = 2300
SERIAL_EXPANSION_TARGET = 1850
SERIAL_CHAPTER_PLANNING_SIZE = 2100




# Independent Axis 2: Era / Setting Axis (decoupled from plot/romance overlay)
ERA_AXES = {
    "ancient": {
        "key": "ancient",
        "label": "古代时空",
        "strict_era": True,
        "anachronism_jargon": (
            "报备", "逻辑闭环", "心理素质", "系统性", "流程", "KPI",
            "情绪价值", "维度", "底层逻辑", "复盘", "抓手", "赛道",
            "赋能", "颗粒度", "合规", "台账", "审批", "闭环",
        ),
        "era_guidance": "全书严守古代礼法、称谓、货币器物与生产条件，禁止现代职场/互联网黑话穿帮。",
    },
    "republic": {
        "key": "republic",
        "label": "民国/近代时空",
        "strict_era": True,
        "anachronism_jargon": (
            "KPI", "底层逻辑", "抓手", "赋能", "情绪价值", "赛道",
            "颗粒度", "逻辑闭环", "复盘", "破防", "内卷", "摆烂",
        ),
        "era_guidance": "贴合民国/近代社会秩序、报馆洋行、军政称谓与时代物价，禁止当代互联网与大厂黑话穿帮。",
    },
    "era_retro": {
        "key": "era_retro",
        "label": "年代文时空（50–90年代）",
        "strict_era": True,
        "anachronism_jargon": (
            "KPI", "底层逻辑", "抓手", "赋能", "情绪价值", "赛道",
            "颗粒度", "逻辑闭环", "复盘", "网红", "直播间",
        ),
        "era_guidance": "贴合对应年代票证、工分/国营厂体制、物价与邻里称谓，禁止当代大厂与网红黑话穿帮。",
    },
    "modern": {
        "key": "modern",
        "label": "现代都市/现实",
        "strict_era": False,
        "anachronism_jargon": (),
        "era_guidance": "保持现代生活常识、行业流程与人际边界可信，少用空洞官样手续替代人物博弈。",
    },
    "future_scifi": {
        "key": "future_scifi",
        "label": "未来/星际/末世时空",
        "strict_era": False,
        "anachronism_jargon": (),
        "era_guidance": "突出未来/星际/末世生存规则与科技代价，用具体场景与人物抉择带出世界观而非堆砌参数。",
    },
    "fantasy_world": {
        "key": "fantasy_world",
        "label": "异界/玄幻/规则副本",
        "strict_era": False,
        "anachronism_jargon": (
            "报备", "台账", "审批表", "回执", "签收单", "流程图", "KPI", "底层逻辑", "抓手",
        ),
        "era_guidance": "围绕超凡体系、宗门/领地/副本规则展开，用实力增量与规则博弈代替现代公文查账。",
    },
}

_ERA_BY_TAG = {
    "古代": "ancient",
    "民国": "republic",
    "现代": "modern",
    "未来": "future_scifi",
    "异世界": "fantasy_world",
}

# L1: Channel Profiles (男频 / 女频)
CHANNEL_PROFILES = {
    "男频": {
        "channel": "男频",
        "min_goal": 300_000,
        "default_chapter_size": SERIAL_CHAPTER_PLANNING_SIZE,
        "words_band_ratio": (0.89, 1.12),
        "sweet_spot_band": SERIAL_CHAPTER_BAND,
        "light_oversize_cap": 3700,
        "hard_floor": 2000,
        "opening_floor": 2000,
        "repair_floor": 1950,
        "volume_chapters": (25, 35),
        "opening_dialogue_floor": 0.25,
        "consec_dialogue_floor": 0.18,
        "payoff_cadence": (3, 5),
        "psych_guidance": "心理描写 ≤15%，动作、博弈与可见硬收益优先，行文利落。",
        "dialogue_by_scene": {
            "action":  (0.15, 0.32, 0.12),
            "build":   (0.12, 0.28, 0.10),
            "clash":   (0.30, 0.52, 0.22),
            "emotion": (0.25, 0.45, 0.18),
            "reveal":  (0.20, 0.38, 0.15),
            "payoff":  (0.28, 0.48, 0.20),
        },
        "channel_redline": "开篇 3 章内必须把核心危机、主角反制手段与第一笔可见硬收益写实，忌长段空泛铺设定；首章前 300 字焦点锁死主角切身险境与筹码，章尾动作主权归主角。",
    },
    "女频": {
        "channel": "女频",
        "min_goal": 150_000,
        "default_chapter_size": SERIAL_CHAPTER_PLANNING_SIZE,
        "words_band_ratio": (0.89, 1.12),
        "sweet_spot_band": SERIAL_CHAPTER_BAND,
        "light_oversize_cap": 3200,
        "hard_floor": 2000,
        "opening_floor": 2000,
        "repair_floor": 1950,
        "volume_chapters": (20, 30),
        "opening_dialogue_floor": 0.35,
        "consec_dialogue_floor": 0.25,
        "payoff_cadence": (5, 8),
        "psych_guidance": "心理描写 20%–35%，重微表情、眼神拉扯、称谓变化与情绪落差。",
        "dialogue_by_scene": {
            "action":  (0.20, 0.38, 0.15),
            "build":   (0.20, 0.35, 0.15),
            "clash":   (0.38, 0.58, 0.28),
            "emotion": (0.42, 0.62, 0.32),
            "reveal":  (0.25, 0.45, 0.20),
            "payoff":  (0.35, 0.55, 0.25),
        },
        "channel_redline": "开篇 3 章内立住女主不得不入局的绝境压力、人物关系张力与情感/打脸兑现；首章前 300 字锁死女主本人处境，禁止旁白直接剧透下结论，章尾动作主权归女主。",
    },
}

# L2: 7 Genre Overlay Packs
GENRE_OVERLAYS = {
    "scifi_apocalypse": {
        "key": "scifi_apocalypse",
        "label": "末世科幻/高武军事",
        "keywords": (
            "末世", "科幻", "极寒", "丧尸", "废土", "星际", "赛博", "高武",
            "军旅", "军事", "谍战", "抗战", "天灾", "避难所", "囤货", "机甲", "末日",
        ),
        "dialogue_delta": {"action": -0.02, "build": -0.02},
        "tech_manual_re": re.compile(
            r"口径|枪机|膛线|枪管|复进簧|撞针|弹匣|配比|熔点|电解|离心|液压|扭矩|"
            r"电路图|导线|稳压|公差|耐压|焦耳|帕斯卡|安培|伏特|转速|功率|配方|原料配比|"
            r"参数|型号|毫米|千瓦|兆帕|千伏|摄氏度|碳钢|钢板|焊接|螺栓|蓄电池|锂电|发电机|外骨骼|伺服|承重|压强"
        ),
        "tech_manual_per_1k": 5.0,
        "tech_manual_dialogue_cap": 0.15,
        "forbidden_jargon": ("报备", "台账", "审批表", "KPI", "抓手", "底层逻辑"),
        "jargon_label": "军工参数说明书/公文词",
        "safety_redline": "严禁描写真实枪械、炸药、燃烧瓶或危险化学品的制造步骤、原料配比与引信结构；战斗装备一律使用虚构或概略描写。",
        "writing_focus": "绝境压迫感与硬核破局并重；避难所基建、囤货或装备改造必须通过人物冲突、取舍与实战后果推进，严禁大段纯参数清单。",
        "scene_mix": {"action": 0.30, "build": 0.22, "clash": 0.18, "payoff": 0.18, "reveal": 0.08, "emotion": 0.04},
    },
    "xianxia_xuanhuan": {
        "key": "xianxia_xuanhuan",
        "label": "玄幻仙侠/传统升级",
        "keywords": (
            "玄幻", "仙侠", "修真", "修仙", "武侠", "奇幻", "宗门", "御兽",
            "凡人", "签到", "长生", "苟道", "灵气", "诡秘", "炼丹", "江湖",
        ),
        "dialogue_delta": {},
        "forbidden_jargon": (
            "报备", "台账", "审批", "原件", "存根", "合规",
            "回执", "签收单", "流程图", "KPI", "底层逻辑", "抓手",
        ),
        "jargon_label": "现代职场公文词",
        "safety_redline": "冲突围绕境界压制、宗门博弈与成长代价展开，避免无底线屠戮无辜平民或违背公序良俗。",
        "writing_focus": "核心爽点在境界突破、功法法宝对抗、秘境奇遇与可见战力增量；严禁把修仙冲突写成连章查账房、验封条、跑审批。",
        "scene_mix": {"action": 0.28, "build": 0.20, "clash": 0.20, "payoff": 0.20, "reveal": 0.08, "emotion": 0.04},
    },
    "ancient_romance": {
        "key": "ancient_romance",
        "label": "古言宅斗/宫斗权谋",
        "keywords": (
            "古言", "古代", "宫斗", "宅斗", "古风", "侯府", "世子", "王爷",
            "后宫", "庶女", "嫡女", "换亲", "和离", "权谋", "主母", "嫁妆", "陪嫁", "贵妃", "太子",
        ),
        "dialogue_delta": {},
        "forbidden_jargon": (
            "报备", "逻辑闭环", "心理素质", "系统性", "流程", "KPI",
            "情绪价值", "维度", "底层逻辑", "复盘", "抓手", "赛道",
            "赋能", "颗粒度", "合规", "台账", "审批", "闭环",
        ),
        "jargon_label": "现代黑话/时代穿帮词",
        "safety_redline": "严守古代礼法称谓与权谋逻辑，禁止现代职场黑话穿帮；复仇博弈须师出有名、不伤及无辜。",
        "writing_focus": "重当场拆招、言辞机锋、宅门/朝堂权力消长与微表情博弈；对白有来有回、暗藏锋芒。",
        "scene_mix": {"clash": 0.30, "emotion": 0.24, "payoff": 0.20, "reveal": 0.14, "build": 0.08, "action": 0.04},
    },
    "modern_romance": {
        "key": "modern_romance",
        "label": "现言甜宠/豪门娱乐圈",
        "keywords": (
            "现代言情", "现言", "甜宠", "婚恋", "豪门", "总裁", "娱乐圈", "青春",
            "双男主", "现实情感", "先婚后爱", "破镜重圆", "追妻", "闪婚", "民国", "恋综",
        ),
        "dialogue_delta": {},
        "forbidden_jargon": ("报备", "台账", "存根", "审核表", "签收单"),
        "jargon_label": "公文审核词",
        "safety_redline": "拒绝违法强迫与极端贬损；感情推进体现双向边界、情感拉扯与实质偏爱。",
        "writing_focus": "CP 互动与情绪推拉为核心；每章须有具体肢体距离变化、眼神交锋、吃醋或护短动作，严禁写成冷冰冰的审单据或走流程。",
        "scene_mix": {"emotion": 0.34, "clash": 0.26, "payoff": 0.18, "reveal": 0.10, "build": 0.08, "action": 0.04},
    },
    "mystery_suspense": {
        "key": "mystery_suspense",
        "label": "悬疑灵异/刑侦推理",
        "keywords": (
            "悬疑", "灵异", "刑侦", "推理", "密室", "探案", "法医", "盗墓", "旧案",
        ),
        "dialogue_delta": {"reveal": -0.03, "build": -0.03},
        "opening_dialogue_delta": -0.04,
        "consec_dialogue_delta": -0.03,
        "forbidden_jargon": (),  # Case/evidence terminology is native to detective & mystery genres.
        "jargon_label": "合规与线索提示",
        "safety_redline": "严禁描写可模仿的真实犯罪作案手法、制毒投毒配方或过度血腥猎奇细节。",
        "writing_focus": "每轮调查必须给出可验证的新线索、排除一种假设或迫使关键人改口；线索交待利落，不靠反复复述案情凑字。",
        "scene_mix": {"reveal": 0.30, "action": 0.22, "clash": 0.20, "build": 0.14, "payoff": 0.10, "emotion": 0.04},
    },
    "mystery_rules": {
        "key": "mystery_rules",
        "label": "规则怪谈/克苏鲁无限流",
        "keywords": (
            "规则怪谈", "怪谈", "克苏鲁", "诡秘", "无限流", "都市异闻", "规则副本", "异常校园", "旧神",
        ),
        "dialogue_delta": {"action": -0.05, "build": -0.05, "reveal": -0.05},
        "opening_dialogue_delta": -0.07,
        "consec_dialogue_delta": -0.05,
        "forbidden_jargon": (),
        "jargon_label": "合规与诡异氛围提示",
        "safety_redline": "严禁宣扬真实自伤、封建迷信实操或过度血腥猎奇；悬疑恐怖感来自规则悖论与智斗求生。",
        "writing_focus": "规则守则、认知污染与步步紧逼的异变细节为核心；允许适度高密度环境/心理压迫感描写，每章必须揭示一条可利用的规则漏洞或生存筹码。",
        "scene_mix": {"reveal": 0.30, "action": 0.26, "build": 0.18, "clash": 0.12, "payoff": 0.12, "emotion": 0.02},
    },
    "era_farming": {
        "key": "era_farming",
        "label": "年代种田/经营致富",
        "keywords": (
            "年代", "种田", "经商", "知青", "逃荒", "养崽", "赶海", "摆摊",
        ),
        "dialogue_delta": {},
        "forbidden_jargon": ("KPI", "底层逻辑", "抓手", "赋能", "情绪价值", "赛道", "颗粒度", "逻辑闭环", "复盘"),
        "jargon_label": "违和现代黑话",
        "safety_redline": "贴合对应年代物价、生活常识与称谓，避免违和的现代网红或大厂黑话。",
        "writing_focus": "重烟火气、实打实的经营/手艺/生计突破与邻里亲情碰撞；用具体交易、风味与人情冷暖兑现爽感。",
        "scene_mix": {"build": 0.26, "clash": 0.22, "payoff": 0.22, "emotion": 0.16, "action": 0.08, "reveal": 0.06},
    },
    "urban_brainhole": {
        "key": "urban_brainhole",
        "label": "都市脑洞/神豪职场",
        "keywords": (
            "都市脑洞", "脑洞", "神豪", "职场", "战神", "赘婿", "官场", "逆袭", "短故事",
        ),
        "dialogue_delta": {},
        "forbidden_jargon": ("存根", "审批表"),
        "jargon_label": "公文注水词",
        "safety_redline": "严禁违法犯罪教学、低俗擦边与违背公序良俗；商业/职场爽感保持基本逻辑自洽。",
        "writing_focus": "快节奏、强对比、高爽感反馈；每轮交锋尽快给到实利、身份反转或当场打脸结果，少用枯燥手续拖节奏。",
        "scene_mix": {"clash": 0.28, "payoff": 0.26, "action": 0.18, "build": 0.12, "reveal": 0.10, "emotion": 0.06},
    },
}

GENRE_OVERLAYS["historical"] = GENRE_OVERLAYS["ancient_romance"] | {
    "key": "historical",
    "label": "历史架空/古代基建",
    "keywords": ("历史架空", "历史古代", "历史脑洞", "架空历史", "寒门科举", "王朝争霸", "基建经营", "基建"),
    "writing_focus": "用时代制度、技术条件和利益关系制造阻力，让主角以具体行动兑现经营、基建、晋升或治理成果。",
    "safety_redline": "保持时代语汇、生产条件和礼法一致，避免现代职场黑话穿帮。",
    "scene_mix": {"action": .16, "build": .22, "clash": .25, "payoff": .22, "reveal": .10, "emotion": .05},
}
GENRE_OVERLAYS["modern_daily"] = GENRE_OVERLAYS["era_farming"] | {
    "key": "modern_daily",
    "label": "现代日常/现实生活",
    "keywords": ("都市日常", "萌宠动物", "美食日常", "都市种田", "乡村致富", "家庭伦理", "现实职业", "群像成长", "沙雕搞笑"),
    "forbidden_jargon": (),
    "jargon_label": "现代生活常识提示",
    "writing_focus": "用鲜活生活细节、小目标、经营手艺、亲邻幽默与关系变化推进，安排清晰可见的阶段回报。",
    "safety_redline": "保持现代生活常识与行业细节可信，避免用重复手续或空洞说教替代人物选择。",
    "scene_mix": {"action": .06, "build": .24, "clash": .16, "payoff": .22, "reveal": .08, "emotion": .24},
}
GENRE_OVERLAYS["fantasy_wuxia"] = {
    "key": "fantasy_wuxia",
    "label": "西幻领主/武侠江湖",
    "keywords": ("西方奇幻", "武侠江湖", "领主经营", "蒸汽魔法", "龙骑士", "武林", "江湖", "镖局"),
    "dialogue_delta": {},
    "forbidden_jargon": ("报备", "台账", "审批表", "KPI", "底层逻辑", "抓手", "颗粒度", "赋能"),
    "jargon_label": "现代公文/互联网黑话",
    "safety_redline": "贴合西幻魔法领地或武侠江湖义气规则，不强行套用修仙境界术语或现代职场黑话。",
    "writing_focus": "武侠重招式意境、门派恩怨与快意恩仇；西幻重领地经营、奇幻生态与冒险小队成长，以具体对抗与奇遇兑现爽点。",
    "scene_mix": {"action": 0.28, "build": 0.18, "clash": 0.22, "payoff": 0.18, "reveal": 0.08, "emotion": 0.06},
}
GENRE_OVERLAYS["xianxia_romance"] = {
    "key": "xianxia_romance",
    "label": "仙侠言情/宿命恋歌",
    "keywords": ("仙侠言情", "师门恩怨", "宿敌联手", "重生修仙", "仙凡抉择"),
    "dialogue_delta": {},
    "forbidden_jargon": ("报备", "台账", "审批", "原件", "存根", "KPI", "底层逻辑", "抓手", "情绪价值"),
    "jargon_label": "现代职场公文词",
    "safety_redline": "兼具仙侠意境与双向情感张力，拒绝无底线虐女或冷冰冰的查账公文感。",
    "writing_focus": "情感宿命拉扯与仙门历练并重；每次秘境/师门危机都同步推动双方信任反转、护短偏爱或修为破局。",
    "scene_mix": {"emotion": 0.30, "clash": 0.22, "payoff": 0.18, "action": 0.14, "reveal": 0.10, "build": 0.06},
}
GENRE_OVERLAYS["suspense_romance"] = {
    "key": "suspense_romance",
    "label": "悬疑恋爱/双面拉扯",
    "keywords": ("悬疑恋爱", "嫌疑人恋人", "双面身份", "旧案牵连"),
    "dialogue_delta": {"reveal": -0.02},
    "opening_dialogue_delta": -0.03,
    "forbidden_jargon": (),
    "jargon_label": "合规与线索提示",
    "safety_redline": "严禁描写可模仿的犯罪实操手法；情感推进与案件疑点须互相咬合、边界清晰。",
    "writing_focus": "查案反转与亲密试探双线互咬：每个新证据既推进案情，又改变两人的怀疑、护短或信任距离。",
    "scene_mix": {"emotion": 0.24, "reveal": 0.24, "clash": 0.22, "payoff": 0.16, "build": 0.08, "action": 0.06},
}
GENRE_OVERLAYS["female_power"] = {
    "key": "female_power",
    "label": "女强事业/快穿爽文",
    "keywords": ("女强搞事业", "快穿任务", "女频脑洞", "女频衍生", "女强", "快穿", "穿书改命", "读心术", "女配翻身"),
    "dialogue_delta": {},
    "psych_guidance": "心理描写 15%–25%，重智斗筹谋、情绪反差与事业/破局落地，干脆利落不拖沓。",
    "forbidden_jargon": ("存根", "审批表"),
    "jargon_label": "公文注水词",
    "safety_redline": "立住大女主独立主线、清醒底线与实质事业/任务成果，避免恋爱脑降智。",
    "writing_focus": "主角清醒搞事业、手撕极品或跨世界破局；每轮反制给出清晰地位跃升、利益回报或观众/系统惊叹爽感。",
    "scene_mix": {"clash": 0.28, "payoff": 0.28, "build": 0.14, "reveal": 0.12, "emotion": 0.12, "action": 0.06},
}
GENRE_OVERLAYS["competitive_action"] = {
    "key": "competitive_action",
    "label": "高武竞技/热血冒险",
    "keywords": ("都市高武", "游戏竞技", "体育竞技", "动漫衍生", "男频衍生", "公路冒险", "电竞", "高武", "副本闯关"),
    "dialogue_delta": {"action": -0.02},
    "forbidden_jargon": ("报备", "台账", "审批表", "KPI", "抓手"),
    "jargon_label": "公文注水词",
    "safety_redline": "比赛/战斗/冒险规则前后自洽，拒绝无理由开挂降智与违背体育/公序良俗描写。",
    "writing_focus": "核心爽点在赛场操作、高武对决、临场破局、排名晋级与团队高燃配合；动作与战局拆解清晰利落。",
    "scene_mix": {"action": 0.32, "payoff": 0.24, "clash": 0.18, "build": 0.14, "reveal": 0.08, "emotion": 0.04},
}
GENRE_OVERLAYS["military_war"] = {
    "key": "military_war",
    "label": "抗战谍战/军事军旅",
    "keywords": ("抗战谍战", "军事军旅", "谍战", "军旅", "潜伏", "隐蔽战线", "军营"),
    "dialogue_delta": {"action": -0.02, "build": -0.02},
    "forbidden_jargon": ("KPI", "底层逻辑", "抓手", "赋能", "情绪价值", "赛道", "颗粒度"),
    "jargon_label": "违和互联网黑话",
    "safety_redline": "严禁描写真实武器、炸药、引信等制造步骤与配比；尊重历史与军纪底线，拒绝神剧化浮夸。",
    "writing_focus": "紧扣情报博弈、危机潜伏、战术协同与战友袍泽情谊；通过严密细节与生死抉择制造高压张力。",
    "scene_mix": {"action": 0.28, "reveal": 0.22, "clash": 0.20, "build": 0.14, "payoff": 0.12, "emotion": 0.04},
}

# Explicit 1:1 mapping covering ALL 74 built-in TRACKS (zero unmapped tracks)
_OVERLAY_BY_TRACK = {
    # scifi_apocalypse (4)
    "科幻末世": "scifi_apocalypse", "星际科幻": "scifi_apocalypse",
    "赛博未来": "scifi_apocalypse", "末日求生": "scifi_apocalypse",
    # xianxia_xuanhuan (5)
    "玄幻仙侠": "xianxia_xuanhuan", "传统玄幻": "xianxia_xuanhuan",
    "玄幻脑洞": "xianxia_xuanhuan", "东方仙侠": "xianxia_xuanhuan",
    "都市修真": "xianxia_xuanhuan",
    # fantasy_wuxia (2)
    "西方奇幻": "fantasy_wuxia", "武侠江湖": "fantasy_wuxia",
    # xianxia_romance (1)
    "仙侠言情": "xianxia_romance",
    # ancient_romance (5)
    "古言权谋": "ancient_romance", "古代言情": "ancient_romance",
    "宫斗宅斗": "ancient_romance", "古风世情": "ancient_romance",
    "古言脑洞": "ancient_romance",
    # modern_romance (12 + alias)
    "现代言情": "modern_romance", "现言甜宠": "modern_romance",
    "豪门职场": "modern_romance", "青春甜宠": "modern_romance",
    "职场婚恋": "modern_romance", "豪门总裁": "modern_romance",
    "现言脑洞": "modern_romance", "豪门世家": "modern_romance",
    "娱乐圈文": "modern_romance", "星际言情": "modern_romance",
    "民国言情": "modern_romance", "双男主": "modern_romance",
    "现实情感": "modern_romance",
    # suspense_romance (1)
    "悬疑恋爱": "suspense_romance",
    # mystery_suspense (5)
    "悬疑灵异": "mystery_suspense", "悬疑脑洞": "mystery_suspense",
    "刑侦推理": "mystery_suspense", "女频悬疑": "mystery_suspense",
    "女性悬疑短篇": "mystery_suspense",
    # mystery_rules (4)
    "规则怪谈": "mystery_rules", "诡秘克苏鲁": "mystery_rules",
    "无限流": "mystery_rules", "都市异闻": "mystery_rules",
    # historical (4)
    "历史架空": "historical", "历史古代": "historical",
    "历史脑洞": "historical", "基建经营": "historical",
    # era_farming (3)
    "年代种田": "era_farming", "种田经商": "era_farming", "年代文": "era_farming",
    # modern_daily (9)
    "都市日常": "modern_daily", "都市种田": "modern_daily",
    "家庭伦理": "modern_daily", "现实职业": "modern_daily",
    "群像成长": "modern_daily", "美食日常": "modern_daily",
    "萌宠动物": "modern_daily", "乡村致富": "modern_daily",
    "沙雕搞笑": "modern_daily",
    # urban_brainhole (7)
    "都市脑洞": "urban_brainhole", "都市职场": "urban_brainhole",
    "都市官场": "urban_brainhole", "神豪商业": "urban_brainhole",
    "战神赘婿": "urban_brainhole", "职场逆袭": "urban_brainhole",
    "短故事": "urban_brainhole",
    # female_power (4)
    "女频脑洞": "female_power", "快穿任务": "female_power",
    "女强搞事业": "female_power", "女频衍生": "female_power",
    # competitive_action (6)
    "都市高武": "competitive_action", "游戏竞技": "competitive_action",
    "体育竞技": "competitive_action", "动漫衍生": "competitive_action",
    "男频衍生": "competitive_action", "公路冒险": "competitive_action",
    # military_war (2)
    "抗战谍战": "military_war", "军事军旅": "military_war",
}

# Order matters when multiple keywords appear in custom/free-form genre names
OVERLAY_PRIORITY = (
    "suspense_romance",
    "xianxia_romance",
    "mystery_rules",
    "mystery_suspense",
    "military_war",
    "scifi_apocalypse",
    "historical",
    "ancient_romance",
    "fantasy_wuxia",
    "xianxia_xuanhuan",
    "female_power",
    "modern_romance",
    "competitive_action",
    "modern_daily",
    "era_farming",
    "urban_brainhole",
)

# Extra heuristic cues for inferring channel when `channel` is missing or "AI 推荐"
FEMALE_SIGNAL_RE = re.compile(
    r"女频|言情|甜宠|婚恋|宫斗|宅斗|侯府|世子|王妃|世子爷|女主|大女主|女强|快穿|穿书|读心|"
    r"养崽|和离|换亲|嫁妆|陪嫁|真假千金|追妻|先婚后爱|总裁|娱乐圈|双男主|庶女|嫡女|后宫|"
    r"现实情感|家庭伦理|女性成长|悬疑恋爱|仙侠言情|民国言情|星际言情|婚姻"
)
MALE_SIGNAL_RE = re.compile(
    r"男频|高武|玄幻|仙侠|修仙|末世|末日|极寒|囤货|丧尸|神豪|战神|赘婿|官场|"
    r"谍战|军事|军旅|星际|机甲|赛博|无限流|诡秘|克苏鲁|签到|苟道|凡人流|电竞|搬空|基建"
)

# Explicit weapon/explosive manufacture instruction redline (actionable recipe/step cues, not plain combat words)
DANGEROUS_TUTORIAL_RE = re.compile(
    r"(?:硝酸钾|硝化甘油|雷酸汞|黑火药|TNT|C4|燃烧瓶|莫洛托夫|土制炸药|自制枪管|复进簧|撞针)"
    r"[^。！？\n]{0,28}(?:按|比例|配比|克|毫升|混合|搅拌|研磨|灌入|焊接|车床|加工|组装|引信|配方)"
)

# Fanqie title hard standard: <= 15 chars (including punctuation), <= 1 regular punctuation (comma/colon/question/exclamation), no brackets
TITLE_MAX_LEN = 15
TITLE_FORBIDDEN_RE = re.compile(r"[《》<>()（）\[\]【】·—\-。．；;、]|[!！?？:：]{2,}")
TITLE_PUNCT_RE = re.compile(r"[，,：:？?！!]")


def clean_fanqie_title(title):
    t = str(title or "").strip()
    t = re.sub(r"^[《\"“']|[》\"”']$", "", t).strip()
    return t


def title_issues(title):
    """Return list of Fanqie title rule violations (empty list means compliant)."""
    t = str(title or "").strip()
    issues = []
    if not t:
        return ["书名不能为空"]
    if len(t) > TITLE_MAX_LEN:
        issues.append(f"书名共 {len(t)} 字，超过番茄 {TITLE_MAX_LEN} 字硬上限（含标点）")
    if TITLE_FORBIDDEN_RE.search(t):
        issues.append("书名含不允许的符号，仅可保留一个逗号、冒号、问号或感叹号")
    if len(TITLE_PUNCT_RE.findall(t)) > 1:
        issues.append("书名最多允许 1 个常规标点（，/：/？/！）")
    return issues


def normalize_idea_title(title):
    """Fix punctuation when possible while preserving the candidate's words."""
    title = clean_fanqie_title(title)
    if not title_issues(title):
        return title
    clean = re.sub(r"[!！?？]{2,}", lambda match: match[0][0], title)
    clean = re.sub(r"\s+", "", TITLE_FORBIDDEN_RE.sub("", clean))
    if not clean or not any(character.isalnum() for character in clean):
        return title
    return TITLE_PUNCT_RE.sub("", clean) if len(clean) > TITLE_MAX_LEN or len(TITLE_PUNCT_RE.findall(clean)) > 1 else clean

# Explicit time-anchor patterns for cross-chapter early contradiction detection
TIME_ANCHOR_GROUPS = (
    ("mid_autumn", "中秋/八月十五", re.compile(r"八月十五|中秋节|中秋夜|中秋前")),
    ("new_year_eve", "除夕/腊月年前", re.compile(r"除夕夜|大年三十|腊月二十[五六七八九]|年前最后")),
    ("spring_festival", "大年初一/春节", re.compile(r"大年初一|正月初一|春节当天")),
)

# Deterministic scene-type inference keywords (used when legacy chapters lack explicit scene_type)
SCENE_INFER_RULES = (
    ("payoff", re.compile(r"打脸|碾压|收割|大胜|成功|夺回|突破|登顶|完胜|立威|翻盘|结案|成婚|兑现|暴涨|搬空")),
    ("reveal", re.compile(r"真相|线索|揭露|查明|发现|秘密|身世|卧底|调查|诡异|疑点|反转|暗账|遗书|幕后")),
    ("emotion", re.compile(r"心动|吃醋|告白|和解|试探|护短|吻|拥抱|误会|温柔|委屈|醋意|偏爱|心动|拉扯|情意")),
    ("clash", re.compile(r"对峙|交锋|吵|质问|谈判|审问|逼宫|争执|挑衅|设局|拆招|当众|发难|反唇相讥|鸿门宴")),
    ("build", re.compile(r"准备|筹备|囤|改造|修建|采购|布局|暗中|部署|锻造|炼丹|招募|清点|计划|试炼前")),
    ("action", re.compile(r"突围|战斗|厮杀|追杀|逃亡|救援|潜入|强攻|火拼|搏杀|破局|袭杀|围剿|冲杀|血战")),
)


def infer_channel(project_or_channel, genre="", title="", seed="", tags=None):
    """Resolve explicit or inferred channel strictly to '男频' or '女频'."""
    if isinstance(project_or_channel, dict):
        p = project_or_channel
        wizard = p.get("wizard_spec") or {}
        brief = wizard.get("brief") or {}
        launch = p.get("launch") or {}
        raw_ch = p.get("channel") or brief.get("channel") or launch.get("channel") or ""
        genre = p.get("genre") or genre
        title = p.get("title") or title
        seed = p.get("seed") or seed
        tags = launch.get("tags") or brief.get("tags") or tags or []
    else:
        raw_ch = project_or_channel or ""
        tags = tags or []

    raw_ch = str(raw_ch).strip()
    if raw_ch.startswith(("男", "女")):
        return raw_ch[0] + "频"
    resolved = track_channel(raw_ch, genre)
    if resolved in ("男频", "女频"):
        return resolved

    blob = " ".join([raw_ch, str(genre or ""), str(title or ""), str(seed or "")[:400], " ".join(map(str, tags or []))])
    f_hits = len(FEMALE_SIGNAL_RE.findall(blob))
    m_hits = len(MALE_SIGNAL_RE.findall(blob))
    if f_hits > m_hits:
        return "女频"
    if m_hits > f_hits:
        return "男频"
    return "女频" if any(k in blob for k in ("言情", "甜", "嫁", "婚", "女主")) else "男频"


def _main_track(genre):
    separators = r"\s*[·・/｜|]\s*"
    genre = genre.strip()
    first = re.split(separators, genre, 1)[0]
    if first in TRACKS:
        return first
    unprefixed = re.sub(r"^(?:男频|女频)[\s·・/｜|：:\-]*", "", genre)
    return re.split(separators, unprefixed, 1)[0]


def match_genre_overlay(project_or_genre, title="", seed="", tags=None):
    """Match the best L2 genre overlay pack for a project or genre string."""
    if isinstance(project_or_genre, dict):
        p = project_or_genre
        launch = p.get("launch") or {}
        brief = (p.get("wizard_spec") or {}).get("brief") or {}
        genre = p.get("genre") or ""
        title = p.get("title") or title
        seed = p.get("seed") or seed
        tags = launch.get("tags") or brief.get("tags") or tags or []
    else:
        genre = str(project_or_genre or "")
        tags = tags or []

    mapped = _OVERLAY_BY_TRACK.get(_main_track(genre))
    if mapped:
        return GENRE_OVERLAYS[mapped]
    primary_text = " ".join([genre, " ".join(tags or []), title])
    full_text = primary_text + " " + str(seed or "")[:360]

    best_key = "urban_brainhole"
    best_score = 0
    for key in OVERLAY_PRIORITY:
        pack = GENRE_OVERLAYS[key]
        score = sum(3 for kw in pack["keywords"] if kw in primary_text)
        score += sum(1 for kw in pack["keywords"] if kw in full_text)
        if score > best_score:
            best_score = score
            best_key = key
    return GENRE_OVERLAYS[best_key]


def resolve_era_axis(project_or_genre, overlay_key="", title="", seed="", tags=None):
    """Resolve independent Axis 2 (Era / Setting) decoupled from plot overlay."""
    if isinstance(project_or_genre, dict):
        p = project_or_genre
        if p.get("era_key") in ERA_AXES:
            return ERA_AXES[p["era_key"]]
        launch = p.get("launch") or {}
        brief = (p.get("wizard_spec") or {}).get("brief") or {}
        genre = str(p.get("genre") or "")
        title = str(p.get("title") or title)
        seed = str(p.get("seed") or seed)
        tags = launch.get("tags") or brief.get("tags") or tags or []
    else:
        genre = str(project_or_genre or "")
        tags = tags or []

    # 1. Explicit 主时空 tag wins
    for t in (tags or []):
        ts = str(t or "").strip()
        if ts in _ERA_BY_TAG:
            return ERA_AXES[_ERA_BY_TAG[ts]]

    primary = " ".join([genre, " ".join(str(t) for t in (tags or [])), title, str(seed or "")[:240]])
    # 2. Explicit genre / setting signals (check fantasy_world before generic "江湖" so "东方仙侠 · 御剑江湖" stays fantasy_world).
    if any(k in primary for k in ("民国", "抗战", "报馆", "洋行", "租界")):
        return ERA_AXES["republic"]
    if any(k in primary for k in ("年代", "知青", "七零", "八零", "六零", "九零", "家属院", "供销社", "工分")):
        return ERA_AXES["era_retro"]
    if any(k in primary for k in ("星际", "赛博", "末世", "末日", "废土", "机甲", "深空")):
        return ERA_AXES["future_scifi"]
    if any(k in primary for k in ("玄幻", "仙侠", "修仙", "修真", "奇幻", "无限流", "异世界", "兽世", "诸天", "宗门")):
        return ERA_AXES["fantasy_world"]
    if any(k in primary for k in ("古代", "古言", "古风", "宫斗", "宅斗", "历史", "武侠", "江湖", "侯府", "朝堂", "科举", "逃荒", "古代逃荒", "古代经商", "古代搭档", "宅门",
                                  "医女", "验尸", "衙门", "县衙", "大夫", "掌柜", "镖局", "书院", "丫鬟", "嬷嬷", "世子", "侯爷", "王爷", "太子", "嫡女", "庶女")):
        return ERA_AXES["ancient"]

    # 3. Fallback by overlay
    if overlay_key in ("ancient_romance", "historical"):
        return ERA_AXES["ancient"]
    if overlay_key == "era_farming":
        return ERA_AXES["era_retro"]
    if overlay_key == "scifi_apocalypse":
        return ERA_AXES["future_scifi"]
    if overlay_key in ("xianxia_xuanhuan", "xianxia_romance", "fantasy_wuxia", "mystery_rules"):
        return ERA_AXES["fantasy_world"]
    return ERA_AXES["modern"]


def resolve_book_profile(project):
    """Build the unified 4-layer EditorialProfile (Channel x Era x Genre Overlay x Scene Type) for ANY book."""
    p = project or {}
    channel = infer_channel(p)
    base = CHANNEL_PROFILES[channel]
    overlay = match_genre_overlay(p)
    era = resolve_era_axis(p, overlay_key=overlay["key"])

    goal = int(p.get("goal") or base["min_goal"])
    raw_size = int(p.get("chapter_size") or base["default_chapter_size"])
    commercial = goal >= 10_000 and p.get("work_type")!="short_story"
    serial = p.get("platform_mode")=="serial" or p.get("work_type") in {"novel","short_story"}

    hard_floor = base["hard_floor"] if commercial else max(180, int(raw_size * 0.8))
    opening_floor = base["opening_floor"] if commercial else hard_floor
    repair_floor = base["repair_floor"] if commercial else max(160, int(raw_size * 0.75))

    if serial:
        preferred_lo, preferred_hi = SERIAL_CHAPTER_BAND
        hard_floor=opening_floor=repair_floor=preferred_lo
        effective_target=SERIAL_CHAPTER_PLANNING_SIZE
    elif commercial:
        preferred_lo, preferred_hi = SERIAL_CHAPTER_BAND
        effective_target = min(preferred_hi, max(preferred_lo, raw_size))
    else:
        effective_target = min(raw_size, 3200)
        ratio_lo, ratio_hi = base["words_band_ratio"]
        preferred_lo = max(hard_floor, int(round(raw_size * ratio_lo)))
        preferred_hi = min(3500, max(int(round(raw_size * ratio_hi)), preferred_lo + 200))

    if commercial and raw_size > 2000:
        if channel == "男频":
            light_oversize_cap = max(base["light_oversize_cap"], min(3800, int(round(raw_size * 1.40))))
        else:
            light_oversize_cap = base["light_oversize_cap"] if raw_size <= 2350 else min(3600, max(3500, int(round(raw_size * 1.36))))
    else:
        light_oversize_cap = 3500

    # Merge scene-type dialogue table with optional L2 overlay delta
    dialogue_by_scene = {}
    deltas = overlay.get("dialogue_delta") or {}
    for stype, (lo, hi, warn) in base["dialogue_by_scene"].items():
        d = float(deltas.get(stype, 0.0))
        dialogue_by_scene[stype] = (
            round(max(0.08, lo + d), 3),
            round(max(0.18, hi + d), 3),
            round(max(0.08, warn + d), 3),
        )

    # Allow L2 overlay (e.g. rules-horror / Cthulhu / mystery) to adjust opening & consecutive dialogue floors
    opening_dialogue_floor = round(
        max(0.15, base["opening_dialogue_floor"] + float(overlay.get("opening_dialogue_delta", 0.0))), 3
    )
    consec_dialogue_floor = round(
        max(0.12, base["consec_dialogue_floor"] + float(overlay.get("consec_dialogue_delta", 0.0))), 3
    )
    psych_guidance = overlay.get("psych_guidance") or base["psych_guidance"]
    writing_focus, safety_redline = overlay["writing_focus"], overlay["safety_redline"]
    if channel == "女频":
        if is_female_cp_romance(p, {"channel": channel, "overlay_key": overlay["key"]}):
            safety_redline += " 鼓励直给发糖与护短偏爱，亲密戏写肢体贴近或点到即止的吻戏留白；脖子以下零露骨描写。"
        elif overlay["key"] in ("modern_romance", "xianxia_romance", "suspense_romance"):
            writing_focus = "按题材推进女主的目标、选择与实绩，通过伙伴、对手和家人兑现人物关系变化。"
            safety_redline = "尊重人物边界，由女主主动决策；无CP作品豁免亲密互动要求。"

    # Merge overlay forbidden jargon + independent Era anachronism jargon
    genre_title_text = f"{p.get('genre', '')} {p.get('title', '')}"
    base_jargon = list(overlay.get("forbidden_jargon") or ())
    if era.get("anachronism_jargon"):
        for term in era["anachronism_jargon"]:
            if term not in base_jargon:
                base_jargon.append(term)
    forbidden_jargon = tuple(base_jargon)
    if overlay["key"] in ("urban_brainhole", "modern_daily") and era["key"] == "modern" and any(
        k in genre_title_text for k in ("职场", "官场", "法律", "律师", "医疗", "纪实", "现实职业")
    ):
        forbidden_jargon = ()
    elif overlay["key"] == "modern_romance" and era["key"] == "modern" and any(
        k in genre_title_text for k in ("职场", "商战", "律政", "甲方", "乙方", "项目")
    ):
        forbidden_jargon = tuple(t for t in forbidden_jargon if t != "报备")

    return {
        "channel": channel,
        "era_key": era["key"],
        "era_label": era["label"],
        "era_strict": bool(era["strict_era"]),
        "era_guidance": era["era_guidance"],
        "overlay_key": overlay["key"],
        "overlay_label": overlay["label"],
        "min_goal": base["min_goal"],
        "default_chapter_size": base["default_chapter_size"],
        "chapter_size": raw_size,
        "effective_target": effective_target,
        "preferred_band": (preferred_lo, preferred_hi),
        "light_oversize_cap": light_oversize_cap,
        "hard_floor": hard_floor,
        "opening_floor": opening_floor,
        "repair_floor": repair_floor,
        "volume_chapters": base["volume_chapters"],
        "opening_dialogue_floor": opening_dialogue_floor,
        "consec_dialogue_floor": consec_dialogue_floor,
        "payoff_cadence": base["payoff_cadence"],
        "psych_guidance": psych_guidance,
        "channel_redline": base["channel_redline"],
        "dialogue_by_scene": dialogue_by_scene,
        "scene_mix": dict(overlay["scene_mix"]),
        "forbidden_jargon": forbidden_jargon,
        "jargon_label": overlay["jargon_label"] if not era["strict_era"] else f"{era['label']}穿帮词/{overlay['jargon_label']}",
        "tech_manual_re": overlay.get("tech_manual_re"),
        "tech_manual_per_1k": overlay.get("tech_manual_per_1k", 6.0),
        "tech_manual_dialogue_cap": overlay.get("tech_manual_dialogue_cap", 0.15),
        "safety_redline": safety_redline,
        "writing_focus": writing_focus,
        "commercial": commercial,
    }


def public_profile_summary(project):
    """JSON-serializable concise summary of the resolved 4-layer profile for UI display."""
    prof = resolve_book_profile(project)
    return {
        "channel": prof["channel"],
        "era_key": prof["era_key"],
        "era_label": prof["era_label"],
        "overlay_key": prof["overlay_key"],
        "overlay_label": prof["overlay_label"],
        "min_goal": prof["min_goal"],
        "chapter_size": prof["chapter_size"],
        "effective_target": prof["effective_target"],
        "preferred_band": list(prof["preferred_band"]),
        "hard_floor": prof["hard_floor"],
        "opening_dialogue_floor": prof["opening_dialogue_floor"],
        "consec_dialogue_floor": prof["consec_dialogue_floor"],
        "payoff_cadence": list(prof["payoff_cadence"]),
        "psych_guidance": prof["psych_guidance"],
        "writing_focus": prof["writing_focus"],
        "safety_redline": prof["safety_redline"],
        "scene_mix": dict(prof["scene_mix"]),
    }


def normalize_scene_type(raw):
    """Return canonical scene_type key or empty string."""
    val = str(raw or "").strip().lower()
    if val in SCENE_TYPES:
        return val
    for key, label in SCENE_TYPES.items():
        if val == label or label in val:
            return key
    return ""


def infer_scene_type(chapter, profile=None):
    """Return explicit chapter scene_type or deterministically infer it from outline/title."""
    ch = chapter or {}
    explicit = normalize_scene_type(ch.get("scene_type"))
    if explicit:
        return explicit
    text = f"{ch.get('title', '')} {ch.get('outline', '')}"
    for key, pat in SCENE_INFER_RULES:
        if pat.search(text):
            return key
    channel = (profile or {}).get("channel", "男频")
    num = int(ch.get("number") or 0)
    if num == 3:
        return "payoff"
    return "clash" if channel == "女频" else "action"


def scene_dialogue_bounds(profile, scene_type):
    """Return (target_lo, target_hi, warn_floor) for a given scene_type."""
    stype = normalize_scene_type(scene_type) or ("clash" if profile["channel"] == "女频" else "action")
    return profile["dialogue_by_scene"].get(stype, (0.20, 0.40, 0.15))


ANCIENT_NARRATION_ABSTRACT_JARGON = (
    "逻辑", "状态", "资源", "层面", "机制", "体系", "概率", "心态", "客观",
)
_QUOTE_STRIP_RE = re.compile(r"“[^”\n]{1,300}”|「[^」\n]{1,300}」|『[^』\n]{1,300}』|‘[^’\n]{1,300}’|\"[^\"\n]{1,300}\"")


def check_genre_jargon(text, profile, dialogue_ratio=None):
    """Check genre-specific jargon/tech-manual/safety issues on a single chapter body.

    Returns a list of dicts: {code, severity, label, hits, detail}.
    """
    body = text or ""
    chars = sum(not ch.isspace() for ch in body)
    if chars < 400:
        return []
    issues = []

    # 1. Dangerous weapon/explosive manufacture instructions (blocking safety redline)
    danger_m = DANGEROUS_TUTORIAL_RE.search(body)
    if danger_m:
        issues.append({
            "code": "safety_manufacture",
            "severity": "blocking",
            "label": "高危实操制造红线",
            "hits": [danger_m.group(0)],
            "detail": f"正文疑似包含武器/危险品制造配比或加工步骤（「{danger_m.group(0)[:40]}」），必须改为虚构或概略描写。",
        })

    # 2. Sci-fi / apocalypse tech-manual check (>6/1k chars AND dialogue < 15%)
    tech_re = profile.get("tech_manual_re")
    if tech_re is not None and chars >= 1200:
        matches = tech_re.findall(body)
        density = len(matches) * 1000.0 / max(1, chars)
        d_ratio = 0.0 if dialogue_ratio is None else float(dialogue_ratio)
        if density > profile.get("tech_manual_per_1k", 6.0) and d_ratio < profile.get("tech_manual_dialogue_cap", 0.15):
            uniq = "、".join(list(dict.fromkeys(matches))[:6])
            issues.append({
                "code": "tech_manual_bloat",
                "severity": "warning",
                "label": "军工/技术参数说明书倾向",
                "hits": list(dict.fromkeys(matches))[:8],
                "detail": (
                    f"专业技术参数词过密（{density:.1f}/千字：{uniq}）且对白占比仅 {d_ratio*100:.1f}%，"
                    "呈说明书化倾向，须转为人物分歧对话与实战后果。"
                ),
            })

    # 3. Genre-specific forbidden jargon (e.g. modern jargon in ancient romance, bureaucracy in xianxia)
    jargon_list = profile.get("forbidden_jargon") or ()
    if jargon_list:
        hit_counts = {}
        for term in jargon_list:
            cnt = body.count(term)
            if cnt > 0:
                hit_counts[term] = cnt
        total_hits = sum(hit_counts.values())
        # Trigger if >= 3 total hits OR >= 2 distinct anachronism terms in strict era genres (ancient/republic/era_retro)
        strict_era = bool(profile.get("era_strict"))
        if total_hits >= 3 or (strict_era and len(hit_counts) >= 2):
            shown = "、".join(f"{k}({v}次)" for k, v in list(hit_counts.items())[:6])
            issues.append({
                "code": "genre_jargon",
                "severity": "warning",
                "label": profile["jargon_label"],
                "hits": list(hit_counts.keys())[:8],
                "detail": f"检测到{profile['jargon_label']}（{shown}），与「{profile['era_label']} · {profile['overlay_label']}」氛围冲突，请改为贴合时空的自然表达。",
            })

    # 4. Ancient-era narration modern abstract words (#31: 逻辑/状态/资源/层面/机制/体系/概率/心态/客观 in non-dialogue narration)
    if profile.get("era_key") == "ancient" and not any(i["code"] == "genre_jargon" for i in issues):
        narration = _QUOTE_STRIP_RE.sub("", body)
        abs_hits = {w: cnt for w in ANCIENT_NARRATION_ABSTRACT_JARGON if (cnt := narration.count(w)) > 0}
        if sum(abs_hits.values()) >= 4 or len(abs_hits) >= 3:
            shown = "、".join(f"{k}({v}次)" for k, v in list(abs_hits.items())[:6])
            issues.append({
                "code": "genre_jargon",
                "severity": "warning",
                "label": "古言叙述层现代抽象词",
                "hits": list(abs_hits.keys())[:8],
                "detail": f"古代时空叙述层出现现代书面抽象词（{shown}），建议替换为古风自然动作或心境描写。",
            })

    return issues


def check_time_anchor_conflicts(chapters, window=25):
    """Detect blatant early-book calendar/holiday conflicts (e.g. 八月十五 vs 除夕 within first 25 chs)."""
    hits = {}
    for ch in (chapters or [])[:window]:
        body = ch.get("body") or ""
        num = ch.get("number")
        for key, label, pat in TIME_ANCHOR_GROUPS:
            if pat.search(body):
                hits.setdefault(key, (label, []))[1].append(num)
    conflicts = []
    if "mid_autumn" in hits and ("new_year_eve" in hits or "spring_festival" in hits):
        ma_label, ma_chs = hits["mid_autumn"]
        ny_key = "new_year_eve" if "new_year_eve" in hits else "spring_festival"
        ny_label, ny_chs = hits[ny_key]
        # Only flag if the gap between first occurrences is very small (<= 8 chapters) — likely timeline slip
        if abs(ma_chs[0] - ny_chs[0]) <= 8:
            conflicts.append({
                "chapters": sorted(set(ma_chs[:2] + ny_chs[:2])),
                "detail": f"前 {window} 章内相邻出现「{ma_label}」（第{ma_chs[0]}章）与「{ny_label}」（第{ny_chs[0]}章），请核对时间跨度是否发生节令错乱。",
            })
    return conflicts


_NO_CP_MARKERS = re.compile(r"(?:无|不组|不设)\s*cp|(?:无|没有|不写|不设)(?:感情|爱情)(?:主)?线|独美|不谈恋爱|单身到底|无女主|无男主", re.I)
_FEMALE_CP_MARKERS = re.compile(
    r"言情|恋爱|婚恋|甜宠|先婚后爱|破镜重圆|追妻|暗恋|青梅竹马|欢喜冤家|军婚|替嫁|换亲|闪婚|"
    r"契约婚姻|双向奔赴|双向心动|感情主线|爱情主线|有\s*cp|1v1", re.I
)


def _lane_text(project):
    brief = (project.get("wizard_spec") or {}).get("brief") or {}
    launch = project.get("launch") or {}
    fields = [project.get("genre"), project.get("subgenre"), brief.get("genre"), brief.get("subgenre"),
              project.get("title"), project.get("seed"), project.get("canon_locks"), brief.get("idea")]
    for group in (project.get("tags"), launch.get("tags"), brief.get("tags")):
        fields.extend(group if isinstance(group, (tuple, list)) else [group])
    return " ".join(str(value) for value in fields if value)


def _selected_lane(lane, pattern):
    for match in re.finditer(pattern, lane):
        prefix = lane[max(0, match.start()-8):match.start()]
        if not re.search(r"(?:不要|拒绝|不写|不是|不走|不做|并非|排除|不采用)\s*[“「]?$", prefix):
            return True
    return False


def relationship_mode(project, profile=None):
    channel = profile["channel"] if profile else infer_channel(project)
    if channel != "女频":
        return "unspecified"
    blob = _lane_text(project)
    if _NO_CP_MARKERS.search(blob):
        return "no_cp"
    declared = project.get("has_cp_romance")
    if type(declared) is bool:
        # Older imports stored the result of a binary guess, including False for missing information.
        if project.get("profile_source") in {"prose_inferred", "llm_inferred"} and "inferred_relationship" not in project:
            return "cp" if _FEMALE_CP_MARKERS.search(blob) else "unspecified"
        return "cp" if declared else "no_cp"
    if project.get("inferred_relationship") == "unspecified":
        # An inferred umbrella label such as “现言甜宠/豪门娱乐圈” can contain Romance by coincidence.
        return "unspecified"
    return "cp" if _FEMALE_CP_MARKERS.search(blob) else "unspecified"


def is_female_cp_romance(project, prof=None):
    return relationship_mode(project or {}, prof) == "cp"


def bracket_format_allowed(project):
    """Exempt declared on-screen formats without inferring a game system from the manuscript."""
    brief = (project.get("wizard_spec") or {}).get("brief") or {}
    launch = project.get("launch") or {}
    lanes = [project.get("genre"), project.get("subgenre"), brief.get("genre"), brief.get("subgenre")]
    for tags in (project.get("tags"), launch.get("tags"), brief.get("tags")):
        lanes.extend(tags if isinstance(tags, (tuple, list)) else [tags])
    lane = " ".join(str(value) for value in lanes if value)
    if _selected_lane(lane, r"(?<![无非])(?:直播|弹幕|网游|电竞|游戏|系统)"):
        return True
    return _selected_lane(project.get("title") or "", r"(?<![无非])(?:直播|弹幕|网游|电竞|游戏系统)")


FANQIE_REJECTION_REVIEW = (
    "按一线平台模板拒五大核心扣分项逐项回读。"
    "① 核对 AI 节奏副词和微表情是否复读，尤其是瞬间、骤然、死死、一抹、一丝及反复皱眉、眼底闪光等。"
    "② 核对所给目录是否反复套用逗号两段式、同一动词或意象，指出具体章名。"
    "③ 对照书名、分类和已给的前五章，核实核心卖点有无场景兑现，检查无 CP 等明确承诺有无背离。"
    "④ 看低对白段是否退化为干瘪动作说明、设定或工序复述，核实人物是否有现场交锋、抉择和后果。"
    "⑤ 检查金手指是否退化为全知报幕，核对主角如何利用准备、筹码和信息差把对手的出招转为可见战果。"
    "按证据和影响扣对应维度分，统计只用于定位。原文证实任一核心项严重影响卖点或追读时，对应维度至多 6 分，"
    "在结论里注明优先修改处，禁止把这类稿件评作 90 分以上水准。只评所给目录与正文，缺失的章节留待核实。"
)


FANQIE_SERIAL_REVIEW = (
    "【段落节拍与章尾钩子检查】回读可见的前 5 章，比较开场、出招、反制和围观反馈的顺序。"
    "若多章复用同一段落节拍，指出原文和可能形成的全书循环；未读章节留待核实。"
    "对照真实章尾，检出清一色台词报信或反派放话，并核实是否反复用同一场景和小反派重开一局、只抬高数值。"
    "番茄爽文评审坚持零憋屈。修订应增加主角的破局操作感，保住核心资产、能力、记忆、亲友和既得战果，禁止用虐主或让反派真赢来制造张力。"
)


FANQIE_HOOK_POOLS = {
    "男频": (
        "主角主动布杀局", "亮出半截底牌或新能力", "大佬/全场震惊失态", "新副本/高阶圈层入场",
        "悬赏/赌约反客为主", "旧敌背后靠山曝光", "规则漏洞反杀预告", "关键重宝/机密情报落袋",
        "隐秘强势力抛橄榄枝", "动作定格立威",
    ),
    "女频": (
        "身份/马甲掉马边缘", "男主私下护短或情绪破防", "关键实锤物证曝光", "当众打脸前的致命反转",
        "主角冷冽反将一军", "反派自投罗网瞬间", "旧怨真相掀开一角", "破例偏爱或名分逼近",
        "新对手携局入场", "冷冽陈述或动作定格",
    ),
}

LONG_MASTER_OUTLINE_GUIDANCE = (
    "长篇总纲的 throughline、threads（支线与伏笔）和 ending 合计目标 1,200–2,200 字。"
    "每卷卷纲正文目标 220–400 字，写实本卷新地图或新圈层、核心阶段对手、主角核心爽点和破局玩法、"
    "伏笔埋设与回收、卷末跃迁结果。严禁一句话空壳卷纲。"
)
LONG_CHAPTER_OUTLINE_MIN_GUIDANCE = (
    "长篇单章章纲目标 250–350 字。单章草拟不足 120 字时，补齐核心冲突、主角行动及可见结果、"
    "章尾钩子再提交，终章写清收束结果。"
)

FANQIE_SERIAL_BEATS = (
    "【破局操作感】爽文坚持一直爽、零憋屈、不虐主，主角保有核心资产、底牌、记忆和既得战果。"
    "对手出招要具体且够狠，让现场局势有压迫感；主角用设套钓鱼、借势打脸、信息差反杀或暗度陈仓反手收割。"
    "写清识局、出手和战果，禁止只报一串数字，或一句「破绽太明显」就一招秒。"
    "【章内节拍轮换】结合前两章，轮换切入方式和冲突推进节奏。"
    "禁止连续 3 章照排「反派喝问→主角冷笑→一招秒→群众惊呼→搭档护住→突发坏消息」或其他固定段落顺序。"
    "【章尾钩子轮换】除终章外，从本频道的钩子池选择与本章行动相符的类型，结合前两章轮换。"
    "禁止连章用撞门喊不好了或新反派隔空放狠话收尾。整卷以感叹号收尾的章节比例不超过 30%。"
    "【单元实质推进】每 10–15 章兑现一次实质阶段变化，调整地图、圈层、对手或破局玩法。"
    "禁止在同一场景与同一小反派连打 5 章以上，禁止只放大金额、人数或境界来充当升级。"
)


def fanqie_serial_beats(project):
    channel = infer_channel(project)
    return FANQIE_SERIAL_BEATS + f"【{channel}专属章尾钩子池】" + "、".join(FANQIE_HOOK_POOLS[channel]) + "。"


def prompt_profile_brief(project, number=None, scene_type=None, *, stage="write", include_length=True):
    """Return concise, actionable 4-layer editorial prompt block for ideation/master/outline/write/repair/ending."""
    prof = resolve_book_profile(project)
    ch_label = prof["channel"]
    ov_label = prof["overlay_label"]
    era_label = prof["era_label"]
    cp_romance = is_female_cp_romance(project, prof)
    long_form = project.get("work_type") != "short_story"
    hook_focus = ("用本频道的钩子收束在具体行动或局势变化上" if long_form
                  else "停在具体新危机、意外来客、反常证据或未决抉择上")
    length = f"每章正文目标约 {SERIAL_CHAPTER_TARGET} 字｜" if include_length else ""
    lines = [
        f"【四层题材画像】{ch_label} × {era_label} × {ov_label}｜{length}"
        f"爽点节拍 每 {prof['payoff_cadence'][0]}–{prof['payoff_cadence'][1]} 章一小爆点。",
        f"【题材重心】{prof['writing_focus']} {prof['psych_guidance']}",
        f"【时空与合规红线】{prof['era_guidance']} {prof['safety_redline']}",
    ]
    if stage in ("ideation", "master_outline"):
        lines.append(
            f"【长线立意与差异化】避开同题材高频撞梗开局，给出清晰的新切口与正向人物底线；"
            f"书名核心卖点须自然贯穿前两卷（40–60 章）而不止前 3 章；"
            f"建议每卷 {prof['volume_chapters'][0]}–{prof['volume_chapters'][1]} 章，结构张弛有度。"
        )
        lines.append(
            "【主辅线权重锁与持续底牌】必须明确「唯一核心主线（占全书 70% 以上篇幅，如纯搞钱经商 OR 纯权谋宅斗 OR 纯升级破局，严禁双主线五五开来回硬切变成四不像）」与「辅助线定位（仅作服务主线的筹码，严禁喧宾夺主）」；"
            "同时明确主角赖以破局的「不可替代核心底牌/信息差/金手指」，要求在前三卷每卷都至少兑现 2–3 次实质优势，严禁第 1 章提完设定后就沦为背景板。"
        )
        lines.append(
            "【反派梯队与阶梯收束红线】为主要反派标注「活跃卷数与彻底退场方式」（前期阶段小反派在所属卷末彻底出局，后续卷严禁反复越狱/假死/投敌返场抢戏；单卷核心活跃反派 ≤2–3 人；中卷提前立住终局大 BOSS 的真实利益诉求）；"
            + ("每卷中段（50%–80%）安排更高量级对手挑衅，主角当场反制、战果全额落袋；" if ch_label == "男频" else
               "每卷中段（50%–80%）至少安排 1 次主角受阻或为守底线付出真实代价的「蓄压破口」，拒绝全书零阻力平推；") +
            "书名/简介级的核心悬念（如装病真相、隐藏马甲、终极身世）须设「保质期锁」，前 3–5 章只露破绽引猜疑与试探，严禁当事人一句台词直接泄底，真正揭底留到中卷转折；"
            "伏笔与支线须按卷阶梯式消化（第 1 卷清开局近忧、中卷清中层暗线、终卷只收核心总账与最终大 BOSS），严禁把 5–6 条暗线全压在最后 1/3 集中流水线爆破。"
        )
        if cp_romance:
            lines.append(
                "【女频 1v1 分卷情感阶梯与利益×情感冲突硬槽位】总纲每一卷必须绑定不可跳级的情感突破里程碑："
                "第 1 卷从契约/试探到初次失态吃醋或心动；第 2 卷发生「利益×情感正面冲突」（算账该止损，但动心了舍不得放手，至少一方为护对方打破自身原则并完成亲密实质突破）；"
                "中后卷持续兑现书名标志性人设反差（如「活阎王」的危险狠辣与唯独对女主的偏爱护短）及主标签体验；终卷完成双向救赎与情感高光定格。"
            )
    elif stage == "outline":
        lines.append(
            "【章型分配（scene_type）】为每章标注 scene_type（六选一：action 动作破局 / build 蓄势铺垫 / "
            "clash 正面交锋 / emotion 情感拉扯 / reveal 揭秘反转 / payoff 爽点兑现），"
            "同批内高低起伏搭配，严禁连续 3 章以上都是 build 铺垫。"
        )
        mix = "、".join(f"{SCENE_TYPES[key]}约 {ratio:.0%}" for key, ratio in prof["scene_mix"].items())
        lines.append(f"以卷为单位参考章型比例：{mix}。允许按剧情调节，各批无需凑齐比例。")
        lines.append(
            "【反制开会盘账流与章尾强钩子 · 单章容量锁 · 情绪微位移】"
            "① 严禁连续规划「坐书房商议对策、盘点账目、口头复盘敌人阴谋」的静态过场章，情报与定计必须嵌入现场突发变故或当面交锋；"
            "② 单章最多承载「1 个核心主冲突场景 + 1 个简短过渡」，严禁把洞房、抄库、敬茶、回门等 3–4 场重头大戏塞进同一章走马灯快进，重头爽点必须展开写透并拉开自然天数间隔；"
            "③ 每章章纲须标明一句「人物关系/情绪微位移」（信任、猜忌、心疼或立场的小幅推进，拒绝纯走账）；"
            f"④ 每章结尾（终章除外）用最后 200 字{hook_focus}，严禁回房歇息平淡收尾；"
            "整卷以感叹号收尾的章节比例不超过 30%，多用冷冽陈述、动作定格或悬念反问；"
            "⑤ 全章紧贴主角有限视角，单场群戏核心具名发言角色控制在 3–4 人以内。"
        )
        if cp_romance:
            lines.append(
                "【女频 1v1 感情拉扯密度与破例戏（防纯工作搭档化）】每 4–6 章必须至少安排 1 处「脱离反派危机的二人日常拉扯/暧昧对手戏」"
                "（私下护短、反差吃醋、贴身照料、斗嘴试探或肢体靠近，不谈案子、不谈反派），每卷至少安排 1 场「算账该止损、动心舍不得放手」的破例护短戏。"
            )
    elif stage in ("write", "repair", "revise"):
        stype = normalize_scene_type(scene_type) or ("clash" if ch_label == "女频" else "action")
        lo, hi, _ = scene_dialogue_bounds(prof, stype)
        st_label = SCENE_TYPES.get(stype, stype)
        st_hint = SCENE_HINTS.get(stype, "")
        lines.append(
            f"【本章章型：{st_label}({stype})】{st_hint} "
            f"本章建议对白占比 {int(lo*100)}%–{int(hi*100)}%"
            + (f"（黄金三章硬底线 ≥{int(prof['opening_dialogue_floor']*100)}%）" if number and number <= 3 else "")
            + "。"
        )
        lines.append(
            "【叙事铁律：禁开会水章 · 章尾200字强钩 · 主角有限视角 · 群戏限人】"
            "① 拒绝「坐书房开会分析局势/纯盘账复盘」静态水戏，用现场交锋、突发阻力和动作后果推剧情；"
            f"② 章尾最后 200 字（终章除外）{hook_focus}，严禁写「各自回房歇息/散会/静待明日」平淡收束；"
            "③ 严守主角有限视角，反派密谋通过主角方截获线索、眼线汇报或对手现场微表情反推，禁止切反派书房写全知内心独白；"
            "④ 单场群戏具名发言与动作聚焦 3–4 名核心角色，其余旁观者用群体称呼收拢防脸盲。"
            "⑤ 仙侠、古言、废土正文严禁用网游式【】或「」标注招式、工单或技能名，改写进叙述。"
            "直播、弹幕、游戏系统题材仅在必要的界面显示中使用标签。"
            "⑥ 严控瞬间、骤然、彻底、死死、猛地、狠狠、一抹、一丝的密度，用动作变化、可见结果与人物现场对白推动情节。"
            "⑦ 章尾禁止残留（本章完）、未完待续、下章预告等元文本。整卷以感叹号收尾的章节比例不超过 30%，"
            "优先用冷冽陈述、动作定格或悬念反问收束完整场景。"
        )
        if cp_romance:
            lines.append(
                "【女频 CP 糖分与日常拉扯】男女主同框时须写出肢体距离、眼神温度、私下护短或情绪破防细节，避免写成纯谈公事的战友工作汇报。"
            )
        if number and number <= 3:
            lines.append(f"【开篇硬约束】{prof['channel_redline']}")
        if prof["forbidden_jargon"]:
            sample_ban = "、".join(prof["forbidden_jargon"][:8])
            lines.append(f"【题材/时空禁词提示】避免出现违和词（如：{sample_ban}）。")
    if ch_label == "男频":
        lines.append(male_rules(stage, number))
    if long_form:
        if stage == "outline":
            lines.append(LONG_CHAPTER_OUTLINE_MIN_GUIDANCE)
        if stage in {"outline", "write", "repair", "revise"}:
            lines.append(fanqie_serial_beats(project))
    return "\n".join(lines)


def volume_arc_guidance(project, ratio):
    """Return genre-aware 4-act volume pacing beat for ratio in [0, 1]."""
    if infer_channel(project) == "男频":
        if ratio <= 0.20:
            return "起局立威（0–20%）：交代本卷核心危机或新局面规则，完成首次立威并抢占关键先机"
        if ratio <= 0.50:
            return "承接与首次小高潮（20–50%）：本卷核心对手主动阻击，主角动用筹码当场反制，拿下第一阶段实质成果"
        if ratio <= 0.80:
            focus = {"modern_daily": "经营成果与口碑", "era_farming": "生产收益与生活保障",
                     "mystery_rules": "规则破解与主动权", "mystery_suspense": "关键证据与主动权"}.get(
                         match_genre_overlay(project)["key"], "战果、资源与声望")
            return f"全面压制与收获（50–80%）：更强对手主动挑衅，主角当场反制，{focus}全部落袋"
        return "卷末高潮与阶段兑现（80–100%）：正面击破本卷核心阻力，兑现本卷 outcome 并抛出引出下一卷的新变局"
    ov = match_genre_overlay(project)["key"]
    if ov in ("modern_romance", "ancient_romance", "xianxia_romance", "suspense_romance"):
        if ratio <= 0.20:
            return "起局立张力（0–20%）：确立人物底线、身份落差或初始利益/关系绑定，完成首次交锋或试探"
        if ratio <= 0.50:
            return "试探拉扯与首次反制（20–50%）：外部刁难、情敌或风波登场，主角借势拆招并推动情感与信任升温"
        if ratio <= 0.80:
            return "信任危机与立场冲撞（50–80%）：核心隐情、旧怨或阵营矛盾爆发，主角面临底线与情感的双重抉择"
        return "情绪高潮与阶段兑现（80–100%）：当场击破本卷核心阻力或心结，兑现本卷关系/地位跃迁并埋下卷引子"
    if ov in ("modern_daily", "era_farming"):
        if ratio <= 0.20:
            return "立生计目标与开局难关（0–20%）：交代眼下生活、经营或家庭困境，拿下第一笔可见小成果"
        if ratio <= 0.50:
            return "口碑扩张与现实摩擦（20–50%）：手艺或生意起势，遭遇挑刺、断供或邻里流言，靠真本事化解"
        if ratio <= 0.80:
            return "突发变故与抗压考验（50–80%）：更大规模的资金、同行打压或家庭矛盾来袭，主角调整策略稳住阵脚"
        return "阶段丰收与生活跃升（80–100%）：彻底站稳脚跟收获口碑与实利，亲情/邻里关系回暖并开启新目标"
    if ov in ("mystery_suspense", "mystery_rules"):
        if ratio <= 0.20:
            return "异常入局与核心谜面（0–20%）：抛出现场异象、规则守则或旧案疑点，建立压迫感与初始假设"
        if ratio <= 0.50:
            return "深入查证与假设反转（20–50%）：拿到关键物证或目击证词，拆穿障眼法并触及更深层禁忌"
        if ratio <= 0.80:
            return "危机反扑与倒计时逼近（50–80%）：幕后真凶反制或规则异变升级，主角陷入生存/时间极限压力"
        return "破局收网与深层余波（80–100%）：公开揭穿真相或完成惊险脱困，兑现本卷解谜并露出幕后大局"
    if ratio <= 0.20:
        return "起局立威（0–20%）：交代本卷核心危机或新局面规则，完成首次立威或抢占关键先机"
    if ratio <= 0.50:
        return "承接与首次小高潮（20–50%）：主角遭遇本卷核心对手阻击，动用筹码拿下第一阶段实质成果"
    if ratio <= 0.80:
        return "危机恶化与代价升级（50–80%）：更强对手下场或局势反转，主角被迫付出代价或底牌受限，切入决战前蓄势"
    return "卷末高潮与阶段兑现（80–100%）：正面击破本卷核心阻力，兑现本卷 outcome 并抛出引出下一卷的新变局"


def prose_rules_text(project=None):
    """Return channel-aware prose texture rules for the selected book."""
    prof = resolve_book_profile(project) if project else CHANNEL_PROFILES["男频"]
    ch = prof["channel"]
    if ch == "女频":
        psych_line = (
            "心理描写服务于微表情、眼神拉扯、称谓变化与情绪落差，忌原地打转的空洞说教和重复解释；"
            "写清行动、交锋与情感推进，按本章冲突分段。"
        )
    else:
        psych_line = (
            "压短重复心理描写、修辞和设定说明，写清行动、博弈与可见结果，按本章冲突分段。"
        )
    return (
        "先写场景里的动作、神态、物件或对话，不要先用抽象主题句总结再展开。"
        "用中文直白叙述，写清人物当下的行动与回应。"
        + psych_line +
        "重要反派与关键配角必须有自己合乎立场的动机、利益盘算或真实忌惮，不要写成为主角送人头、喊完狠话就降智的纸片人。"
        "不要连续两章把主角放在完全相同的场地做同一件事，禁止靠「坐书房开会商议对策、盘点账册、口头复盘敌人阴谋」水字数；每章结尾最后 200 字（终章除外）必须停在突发变故、意外来客、反常证据或两难抉择钩子上，严禁写「各自回房歇息/散会/静待明日」平淡收束。"
        "全章紧贴主角有限视角知觉边界，反派算计通过主角方截获线索或现场破绽反推，不切反派全知内心独白；单场群戏具名发言控制在 3–4 人以内。"
        "避免大段纯旁白说明，确保人物互动与对白自然展开。"
        "不编造未在资料里建立的新规则、新人物或新线索来直接解决问题。"
    )


def idea_profile_brief(project):
    if project.get("channel") in CHANNEL_PROFILES:
        return prompt_profile_brief(project, stage="ideation")
    overlay = match_genre_overlay(project)
    era = resolve_era_axis(project, overlay_key=overlay["key"])
    return (
        f"【题材重心】{overlay['writing_focus']}\n"
        f"【时空与合规红线】{era['era_guidance']} {overlay['safety_redline']}\n"
        "【长线立意与差异化】避开同题材高频撞梗开局，让书名卖点自然贯穿前两卷，并安排具体的阶段回报。"
    )


def endgame_guidance(project):
    ov = match_genre_overlay(project)["key"]
    villain_and_thread_rule = (
        "阶段性小反派必须在所属卷末彻底退场出局，后续卷严禁反复越狱、假死或投敌返场抢戏（单卷核心活跃反派 ≤2–3 人，中卷提前立住终局大 BOSS 的真实利益诉求）；"
        "伏笔与支线按卷阶梯式回收（前卷清开局近忧、中卷清中层暗线、终卷只收核心总账与最终大 BOSS，严禁把 5–6 条暗线全压在最后 1/3 集中爆破）；"
        "终章收束时，次要配角封赏与善后须在倒数第 2 章或终章前半段简练带过，终章最后 500–800 字严禁写成排排坐发奖清单或冷冰冰的算账契约，女频言情终章必须落在男女主纯粹的情感高位画面与温度上。"
    )
    if ov == "ancient_romance":
        return "夺爵、抄家、流放等决定性惩处留给对应人物的终局；前中卷通过可延续的阶段后果推进，避免反复宣判同一结局。" + villain_and_thread_rule
    if ov in ("modern_romance", "xianxia_romance", "suspense_romance"):
        return "终局关系定分、宿命和解或真相大白留到对应收束处；前中卷通过推进信任、反转立场与阶段打脸兑现，避免反复拉扯同一旧误会。" + villain_and_thread_rule
    return "主线终局的决定性结果留到对应收束处；前中卷给出能改变局势的阶段回报，避免反复兑现同一结果。" + villain_and_thread_rule


_NON_PERSON_TAIL = re.compile(
    r"(?:府|殿|宫|院|堂|阁|楼|房|室|库|港|码头|船|舰|基地|宗|门|派|会|社|团|军|卫|队|营|局|司|"
    r"剑|刀|枪|印|契|书|账|箱|银|玉|锦|图|药|丹|阵|石|晶|车|门|墙|窗|街|巷|城|镇|村|山|海|点|线|局|案)$"
)
_ROLE_PREFIX = re.compile(
    r"^(?:姐姐|妹妹|哥哥|弟弟|兄长|父亲|母亲|班长|主任|教务主任|师尊|师兄|师姐|师弟|师妹|"
    r"世子|王爷|侯爷|郡主|公主|皇后|太后|皇帝|闺蜜|前夫|前男友|未婚夫|大伯|二伯|叔叔|婶婶|表姐|表妹|表哥|堂哥|嫡姐|庶妹|族老)"
)
_COMMON_NON_NAMES = {
    "主角", "女主", "男主", "反派", "众人", "百姓", "太后", "皇帝", "皇上", "世子", "王爷", "小姐",
    "夫人", "老爷", "公子", "大人", "掌柜", "侍卫", "护卫", "丫鬟", "嬷嬷", "婆子", "管家", "师尊",
    "师兄", "师姐", "师弟", "师妹", "长老", "宗主", "大伯", "二伯", "叔叔", "婶婶", "父亲", "母亲",
    "嫡姐", "庶妹", "前夫", "前男友", "甲方", "乙方", "老板", "经理", "主任", "班长", "宾客",
    "追读点", "承接", "底线", "筹码", "代价", "结局", "冲突", "钩子", "反转", "核心", "主线", "支线",
    "开篇", "目标", "规则", "设定", "背景", "地点", "时间", "道具", "阶段", "爽点", "爆点", "卖点",
    "人设", "风格", "视角", "节奏", "金手指", "世界观", "备注", "说明", "关系", "身份", "动机", "秘密",
}
_COVER_STYLE_BY_OVERLAY = {
    "historical": "历史题材电影构图，城郭市井、工坊或边关风雪场景，以时代质感和人物冲突为主",
    "modern_daily": "清新现代生活插画，光线自然、生活烟火与细节鲜明，以本书的主要地点与人物行动为主",
    "ancient_romance": "古风工笔厚涂插画，华美汉服刺绣、朱红宫墙/侯府灯火与飞雪金箔氛围，电影级逆光特写",
    "modern_romance": "现代都市高质感言情插画，霓虹落地窗/豪门晚宴光影，高级杂志封面构图，氛围拉扯感",
    "scifi_apocalypse": "硬核科幻末世电影海报风，漫天暴雪冰封港口/钢铁堡垒与冷暖逆光对比，史诗级压迫感",
    "xianxia_xuanhuan": "东方仙侠玄幻厚涂插画，云海剑光、青玉古剑与仙山秘境，冷冽飘逸史诗质感",
    "fantasy_wuxia": "东方武侠/西幻史诗厚涂插画，剑雨竹林或魔法城邦光影，极具锋芒与江湖冒险张力",
    "xianxia_romance": "唯美东方仙侠言情厚涂插画，云海霜华、红绸仙剑与宿命双人眼神特写，极致虐恋/宿命感",
    "suspense_romance": "都市暗夜悬疑言情电影海报，雨夜霓虹剪影与双人咫尺试探，冷暖强光影张力",
    "mystery_suspense": "暗黑悬疑电影感插画，雨夜迷雾小城/旧灯剪影与冷青暖黄强对比，极强悬念感",
    "mystery_rules": "诡秘规则怪谈暗黑插画，幽暗长廊、泛黄守则纸条与怪异光影倒影，极强压迫诡谲氛围",
    "era_farming": "温暖烟火气年代/田园手绘插画，夕阳老街/热气腾腾市井摊位，鲜活治愈质感",
    "urban_brainhole": "现代都市爽文漫画电影风，摩天夜景/金光视觉冲击，强情绪张力与节奏感",
    "female_power": "现代/多世界大女主高定电影海报风，凌厉眼神、光影权位感与破局气场，极具高级爽感",
    "competitive_action": "高燃竞技/都市高武漫画映画风，赛场追光或气血爆发视觉冲击，速度线与张力拉满",
    "military_war": "冷峻写实电影海报风，雨夜暗巷谍影或边地烽烟光影，克制硬朗的高压肃杀质感",
}
_FANQIE_CATEGORY_BY_OVERLAY = {
    "historical": ("历史古代", "历史"),
    "modern_daily": ("都市日常", "现代生活"),
    "ancient_romance": ("宫斗宅斗", "古代言情"),
    "modern_romance": ("豪门总裁", "现代言情"),
    "scifi_apocalypse": ("科幻末世", "末日求生"),
    "xianxia_xuanhuan": ("东方仙侠", "传统玄幻"),
    "fantasy_wuxia": ("西方奇幻", "玄幻武侠"),
    "xianxia_romance": ("仙侠言情", "古风仙恋"),
    "suspense_romance": ("悬疑恋爱", "女频悬疑"),
    "mystery_suspense": ("悬疑灵异", "刑侦推理"),
    "mystery_rules": ("规则怪谈", "悬疑脑洞"),
    "era_farming": ("年代", "种田"),
    "urban_brainhole": ("都市脑洞", "都市高武"),
    "female_power": ("女频脑洞", "现代言情"),
    "competitive_action": ("都市高武", "游戏竞技"),
    "military_war": ("抗战谍战", "历史军事"),
}
_SUBTAG_SLOT_PATTERNS = (
    ("角色", re.compile(r"女主|男主|双强|娇妻|反派|团宠|萌宝|战神|大佬|千金|神医|学霸|疯批|腹黑|病娇|忠犬|姐弟|毒舌|糙汉|嫡女|庶女|世子|王爷|赘婿|师尊|徒弟|天才|咸鱼|单女主|无CP|群像")),
    ("情节", re.compile(r"打脸|逆袭|复仇|换亲|替嫁|退婚|离婚|囤货|基建|种田|经商|破镜重圆|先婚后爱|追妻|火葬场|双洁|虐渣|抄家|流放|权谋|科举|探案|直播|求生|升级|扮猪吃虎|迪化|拉扯|甜宠|暗恋|爽文|经营|成长|破局|潜伏|闯关")),
    ("主题", re.compile(r"重生|穿越|穿书|系统|空间|末世|末日|极寒|修仙|玄幻|都市|年代|古代|民国|宫斗|宅斗|悬疑|灵异|推理|怪谈|克苏鲁|科幻|异能|灵兽|职场|豪门|校园|娱乐圈|综艺|军婚|无限流|快穿|武侠|西幻|高武|电竞")),
)
_DEFAULT_SUBTAGS_BY_TRACK = {
    "西方奇幻": [("主题", "西幻"), ("情节", "升级"), ("情节", "探险"), ("角色", "群像")],
    "星际科幻": [("主题", "星际"), ("情节", "升级"), ("情节", "基建"), ("角色", "天才")],
    "赛博未来": [("主题", "赛博"), ("情节", "逆袭"), ("情节", "反转"), ("角色", "大佬")],
    "军事军旅": [("主题", "铁血"), ("情节", "潜伏"), ("情节", "智斗"), ("角色", "群像")],
    "都市职场": [("主题", "职场"), ("情节", "逆袭"), ("情节", "打脸"), ("角色", "大佬")],
    "都市官场": [("情节", "权谋"), ("情节", "逆袭"), ("情节", "智斗"), ("角色", "大佬")],
    "短故事": [("情节", "反转"), ("情节", "打脸"), ("主题", "爽文")],
    "游戏竞技": [("主题", "电竞"), ("情节", "升级"), ("情节", "逆袭"), ("角色", "天才")],
    "体育竞技": [("情节", "升级"), ("情节", "逆袭"), ("情节", "成长"), ("角色", "天才")],
    "公路冒险": [("情节", "求生"), ("情节", "闯关"), ("情节", "反转"), ("角色", "群像")],
    "民国言情": [("主题", "民国"), ("角色", "双强"), ("情节", "拉扯"), ("情节", "潜伏")],
    "星际言情": [("主题", "星际"), ("角色", "双强"), ("情节", "逆袭"), ("情节", "拉扯")],
    "武侠江湖": [("主题", "武侠"), ("情节", "成长"), ("情节", "逆袭"), ("角色", "群像")],
}
_DEFAULT_SUBTAGS_BY_OVERLAY = {
    "historical": [("主题", "架空"), ("情节", "经营"), ("情节", "权谋"), ("角色", "草根逆袭")],
    "modern_daily": [("主题", "治愈"), ("情节", "成长"), ("情节", "经营"), ("角色", "群像")],
    "ancient_romance": [("主题", "重生"), ("情节", "虐渣"), ("情节", "权谋"), ("角色", "嫡女")],
    "modern_romance": [("情节", "先婚后爱"), ("角色", "双强"), ("情节", "拉扯"), ("主题", "甜宠")],
    "scifi_apocalypse": [("主题", "末世"), ("情节", "囤货"), ("情节", "求生"), ("情节", "基建")],
    "xianxia_xuanhuan": [("主题", "修仙"), ("情节", "逆袭"), ("情节", "升级"), ("角色", "天才")],
    "fantasy_wuxia": [("主题", "江湖"), ("情节", "成长"), ("情节", "逆袭"), ("角色", "群像")],
    "xianxia_romance": [("主题", "修仙"), ("角色", "双强"), ("情节", "拉扯"), ("主题", "重生")],
    "suspense_romance": [("情节", "探案"), ("角色", "双强"), ("情节", "拉扯"), ("主题", "悬疑")],
    "mystery_suspense": [("主题", "推理"), ("情节", "探案"), ("情节", "反转"), ("主题", "悬疑")],
    "mystery_rules": [("主题", "怪谈"), ("情节", "求生"), ("情节", "闯关"), ("角色", "智斗")],
    "era_farming": [("主题", "重生"), ("情节", "经商"), ("情节", "种田"), ("主题", "治愈")],
    "urban_brainhole": [("主题", "系统"), ("情节", "逆袭"), ("情节", "打脸"), ("角色", "大佬")],
    "female_power": [("角色", "大女主"), ("情节", "逆袭"), ("情节", "打脸"), ("主题", "爽文")],
    "competitive_action": [("情节", "升级"), ("情节", "逆袭"), ("角色", "天才"), ("情节", "闯关")],
    "military_war": [("情节", "潜伏"), ("情节", "智斗"), ("角色", "群像"), ("主题", "铁血")],
}


BLURB_GUIDANCE = (
    "写 150–320 字的番茄热榜风作品简介（含标签，严禁超过 500 字）。"
    "第一行单独用方括号【卖点+卖点+卖点】直给高频卖点标签，按真实频道、细分题材和 CP 属性选择；"
    "例如【玄学算命+真假千金+打脸爽文+甜宠】或【废土末世+神级修理+基建群像+无CP】，按本书事实选用；"
    "读者偏好或频道不等于有恋爱线，明确无CP的男频和女频都不得贴甜宠、恋爱或配对标签。"
    "正文用适合手机的短句短段，每段 1–2 句。第一段一刀切入开局最大的反差、痛点或金手指觉醒。"
    "挑 1–2 处具体名场面，用动作、现场反应、实有台词或数字反差写出当场的情绪与拉扯，让读者看见爽点如何兑现。"
    "末句用反转、反问、上门求助或名台词留下短句钩子。"
    "严禁「本书讲述了……」「主角凭借……一步步成长并揭开阴谋……」式总结腔，严禁剧透大结局。"
    "只取实稿或已确认的开篇设定；立项时与同次给出的开篇计划一致。不得编造不存在的设定、场面、台词或数字。"
)
_BLURB_ROMANCE_TAG = re.compile(_FEMALE_CP_MARKERS.pattern + r"|CP|宠妻|宠夫|双洁|耽美|百合|狗粮", re.I)


def blurb_relationship(project):
    if _NO_CP_MARKERS.search(_lane_text(project)):
        return "no_cp"
    if project.get("inferred_relationship") in {"cp", "no_cp", "unspecified"}:
        return project["inferred_relationship"]
    if type(project.get("has_cp_romance")) is bool and project.get("profile_source") not in {"prose_inferred", "llm_inferred"}:
        return "cp" if project["has_cp_romance"] else "no_cp"
    return relationship_mode(project)


def limit_generated_blurb(text, project=None):
    text = text.strip() if isinstance(text, str) else ""
    if project and blurb_relationship(project) == "no_cp":
        def no_cp_tags(match):
            tags = [tag.strip() for tag in re.split(r"[+＋×]", match[1])
                    if tag.strip() and not _BLURB_ROMANCE_TAG.search(tag) and not _NO_CP_MARKERS.search(tag)]
            return "【" + "+".join([*tags[:3], "无CP"]) + "】"

        text = re.sub(r"^【([^】\n]+)】", no_cp_tags, text, count=1)
    if len(text) <= 320:
        return text
    endings = list(re.finditer(r'[。！？!?][」”]?', text[:320]))
    if endings and endings[-1].end() >= 150:
        return text[:endings[-1].end()].rstrip()
    return text[:318].rstrip("，、；： \n") + "……"


def default_blurb(project, premise=None):
    """Assemble a draft from supplied opening facts when no model copy is available."""
    p = project or {}
    launch = p.get("launch") or {}
    first_body = next((str(ch.get("body") or "").strip() for ch in (p.get("chapters") or [])
                       if str(ch.get("body") or "").strip()), "")
    source = str(premise if premise is not None else
                 first_body or p.get("seed") or (p.get("bible") or {}).get("premise") or "").strip()
    source = re.sub(r"^【[^】\n]{1,60}】\s*", "", source)
    source = re.sub(r"^(?:本书讲述了|故事讲述了|本故事讲述了)\s*[：:]?", "", source)
    source = re.split(r"(?:^|(?<=[。！？；，\n]))\s*(?:最终|大结局|结局[：:]|故事最后|终局)", source, maxsplit=1)[0]
    scenes = [scene.strip() for scene in re.findall(r'[^。！？!?\n]+[。！？!?]?[」”]?', source) if scene.strip()]
    if not scenes:
        return ""

    brief = (p.get("wizard_spec") or {}).get("brief") or {}
    raw_tags = launch.get("tags") or p.get("tags") or brief.get("tags") or []
    raw_tags = raw_tags if isinstance(raw_tags, (list, tuple)) else [raw_tags]
    genre = _main_track(str(p.get("genre") or ""))
    no_cp = blurb_relationship(p) == "no_cp"
    tags = []
    for raw in [genre, *raw_tags, *("玄学", "算命", "真假千金", "打脸", "废土", "基建", "规则怪谈", "重生", "复仇")]:
        if not isinstance(raw, str):
            continue
        tag = raw.strip()
        if raw not in raw_tags and tag != genre and not _selected_lane(source, tag):
            continue
        if not re.fullmatch(r"[\w]{2,10}", tag) or (no_cp and _BLURB_ROMANCE_TAG.search(tag)):
            continue
        if not _NO_CP_MARKERS.search(tag) and tag not in tags:
            tags.append(tag)
    if no_cp:
        tags = tags[:3] + ["无CP"]
    label = "【" + "+".join(tags[:4] or [infer_channel(p)]) + "】"
    hook = "这一步，会把局面推向哪里？"
    room = 320 - len(label) - len(hook) - 7
    beats = []
    for scene in scenes[:4]:
        if beats and len(scene) > room:
            break
        if len(scene) > room:
            scene = scene[:room - 1].rstrip("，、；： ") + "…"
        beats.append(scene)
        room -= len(scene)
    if beats[-1].rstrip("」”").endswith(("？", "?")):
        hook = ""
    paragraphs = ["".join(beats[i:i+2]) for i in range(0, len(beats), 2)]
    return label + "\n" + "\n\n".join([*paragraphs, *([hook] if hook else [])])


def canonical_blurb(project):
    """Return existing copy or draft a display-only fallback for the creation card."""
    p = project or {}
    launch = p.get("launch") or {}
    saved = launch.get("fanqie_card") if isinstance(launch.get("fanqie_card"), dict) else {}
    direct = submission_blurb(p)
    if direct and (saved.get("blurb") or p.get("imported_origin") or direct != str(p.get("seed") or "").strip()):
        return direct
    return default_blurb(p)


def submission_blurb(project):
    """Return the supplied submission copy, excluding project notes and unconfirmed reconstructions."""
    launch = project.get("launch") or {}
    card = launch.get("fanqie_card") or {}
    saved = card.get("blurb") if isinstance(card, dict) else None
    if isinstance(saved, str) and saved.strip():
        return saved.strip()
    raw = launch.get("pitch")
    pitch = raw.strip() if isinstance(raw, str) else ""
    if project.get("imported_origin"):
        if "inferred_pitch" in launch:
            return "" if pitch == launch["inferred_pitch"] else pitch
        if project.get("profile_source") == "llm_inferred" and pitch == str(project.get("seed") or "").strip():
            # Old calibrated imports cannot distinguish a manuscript blurb from a generated one.
            return ""
    return pitch


def validate_book_spec(
    title,
    genre,
    goal,
    chapter_size,
    *,
    channel="",
    tags=None,
    seed="",
    chapter_count_override=None,
    strict_title=True,
):
    """Unified commercial spec validator shared across manual/wizard/chat creation and spec edits."""
    ch = infer_channel(channel or "", genre=genre or "", title=title or "", seed=seed or "", tags=tags)
    if strict_title:
        issues = title_issues(title)
        if issues:
            raise ValueError("；".join(issues) + "（请调整书名至 15 字以内，最多 1 个常规标点）。")
    if goal >= 10000:
        min_goal = CHANNEL_PROFILES[ch]["min_goal"]
        if goal < min_goal:
            raise ValueError(f"{ch}作品目标总字数须至少 {min_goal:,} 字（当前 {goal:,} 字），以符合番茄完本签约门槛。")
        if chapter_size < SERIAL_CHAPTER_BAND[0]:
            raise ValueError(f"章均目标须至少 {SERIAL_CHAPTER_BAND[0]:,} 字（默认 {SERIAL_CHAPTER_PLANNING_SIZE:,} 字）。")
        if chapter_count_override:
            max_reachable = int(chapter_count_override) * 3125
            req_goal = max(goal, min_goal)
            if max_reachable < req_goal:
                min_chs = (req_goal + 2499) // 2500
                raise ValueError(
                    f"完结章数 {chapter_count_override} 章按正常章幅最高约 {max_reachable:,} 字，"
                    f"无法达到{ch}目标 {req_goal:,} 字（建议至少规划 {min_chs} 章）。"
                )
    return ch


def _classify_subtag_slot(tag):
    t = str(tag or "").strip()
    for slot, pat in _SUBTAG_SLOT_PATTERNS:
        if pat.search(t):
            return slot
    return "情节"


def normalize_fanqie_subtags(raw_tags, main_category, overlay_key):
    """Normalize up to 2 Fanqie secondary tags (主题/角色/情节), deduplicated against main_category."""
    items = []
    if isinstance(raw_tags, str):
        parts = [x.strip() for x in re.split(r"[\s,，、·/|]+", raw_tags) if x.strip()]
    elif isinstance(raw_tags, list):
        parts = raw_tags
    else:
        parts = []

    main_norm = re.sub(r"[\s/·・（）()]+", "", str(main_category or ""))
    seen = set()

    def push(slot_hint, raw_tag):
        t = str(raw_tag or "").strip()
        m = re.match(r"^(主题|角色|情节)\s*[:：]\s*(.+)$", t)
        if m:
            slot_hint, t = m.group(1), m.group(2).strip()
        t = t[:8]
        if not t or t in seen:
            return
        # Never duplicate main_category inside secondary tags
        if main_norm and (t in main_norm or main_norm in t):
            return
        seen.add(t)
        items.append({"slot": slot_hint or _classify_subtag_slot(t), "tag": t})

    for entry in parts:
        if isinstance(entry, dict):
            push(str(entry.get("slot") or "").strip(), entry.get("tag"))
        else:
            push("", entry)
        if len(items) >= 2:
            return items

    track_key = str(main_category or "").strip()
    fallbacks = (
        _DEFAULT_SUBTAGS_BY_TRACK.get(track_key)
        or _DEFAULT_SUBTAGS_BY_OVERLAY.get(overlay_key, [("主题", "重生"), ("情节", "逆袭")])
    )
    for slot, fallback_tag in fallbacks:
        push(slot, fallback_tag)
        if len(items) >= 2:
            break
    return items[:2]


def _clean_person_name(raw):
    text = str(raw or "").strip()
    if len(text) >= 4:
        stripped = _ROLE_PREFIX.sub("", text)
        if 2 <= len(stripped) <= 3:
            text = stripped
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,4}", text):
        return ""
    if text in _COMMON_NON_NAMES or _NON_PERSON_TAIL.search(text):
        return ""
    return text


def extract_protagonists(project):
    """Deterministically extract up to 2 clean protagonist names (<=5 chars, Fanqie limit) with 0 tokens."""
    p = project or {}
    saved = ((p.get("launch") or {}).get("fanqie_card") or {})
    p1 = str(saved.get("protagonist_1") or "").strip()[:5]
    p2 = str(saved.get("protagonist_2") or "").strip()[:5]
    if p1:
        return p1, p2

    candidates = []

    def push(name):
        clean = _clean_person_name(name)
        if clean and clean not in candidates:
            candidates.append(clean)

    # 1. Explicit role_cards (protagonist roles prioritized)
    role_cards = p.get("role_cards") or []
    lead_cards = [r for r in role_cards if isinstance(r, dict) and re.search(r"主角|女主|男主", str(r.get("role", "")))]
    for card in [*lead_cards, *role_cards]:
        if isinstance(card, dict):
            push(card.get("name"))
            if len(candidates) >= 2:
                return candidates[0], candidates[1]

    # 2. bible.characters (e.g. "沈砚，25岁，铸剑工..." or "沈知意：..." or "苏小满｜...")
    char_text = str((p.get("bible") or {}).get("characters") or "")
    for m in re.finditer(r"(?:^|[。！？\n\r;；]\s*)([\u4e00-\u9fff]{2,5})\s*(?:[，,：:（(|｜])", char_text):
        push(m.group(1))
        if len(candidates) >= 2:
            return candidates[0], candidates[1]

    # 3. Cast events & plot_audit facts/events frequency across chapters (prefer early + whole-book recurring leads)
    from collections import Counter
    freq = Counter()
    chapters = p.get("chapters") or []
    for idx, ch in enumerate(chapters):
        weight = 3 if idx < 5 else 1
        for ev in (ch.get("cast_events") or []):
            if not isinstance(ev, dict):
                continue
            raw_n = str(ev.get("name") or ev.get("character") or "")
            for part in re.split(r"[与和及、，,/]+", raw_n):
                clean = _clean_person_name(part)
                if clean:
                    freq[clean] += weight
        audit = ch.get("plot_audit") or {}
        for fact in (audit.get("facts") or []):
            if not isinstance(fact, dict):
                continue
            for field_k in ("holder", "subject"):
                raw_n = str(fact.get(field_k) or "")
                for part in re.split(r"[与和及、，,/]+", raw_n):
                    clean = _clean_person_name(part)
                    if clean:
                        freq[clean] += weight
    for name, _ in freq.most_common(10):
        push(name)
        if len(candidates) >= 2:
            break

    return (candidates[0] if len(candidates) >= 1 else ""), (candidates[1] if len(candidates) >= 2 else "")


COVER_AUTHOR_CREDIT = " ".join(os.environ.get("INKFLOW_AUTHOR", "").split())[:40]
_COVER_CREDIT_HINT = (
    f"并在书名下方或画面右下角排版作者署名「{COVER_AUTHOR_CREDIT}」。"
    if COVER_AUTHOR_CREDIT else "作者署名处留白，不添加作者姓名。"
)
COVER_PROMPT_GUIDANCE = (
    "生成适配即梦、可灵的竖版 3:4（600×800）中文封面生图提示词，刻画作品真实的核心戏剧名场面，主体居中偏下。"
    "在画面顶部或视觉黄金位置醒目排版书名文字，逐字照录本次指定的实际书名，书名使用纯文字，"
    f"{_COVER_CREDIT_HINT}"
    "按题材选择高质感的中文标题字：玄学、古风用苍劲书法烫金大字，废土科幻用做旧金属立体字，都市、现言用现代杂志感锐利大字。"
    "书名字迹清晰准确，不遮挡人物主体，严禁多余水印、乱码或无关英文。"
)
_COVER_TITLE_CLAUSE = re.compile(r"书名|标题|排版|题字|排字|大字|顶部|黄金位置|署名|作者")
_COVER_QUOTED_TEXT = re.compile(r"《[^》\n]+》|「[^」\n]+」|[“\"][^”\"\n]+[”\"]")
_UNTITLED_COVER_RULE = re.compile(
    r"(?:画面(?:内)?\s*)?(?:严禁|禁止|不得|不要|不能|不|无)\s*(?:生成|添加|出现|保留|显示|含|有)?\s*"
    r"(?:任何|一切)?\s*(?:文字|文本|书名|标题|字样)(?:[、或和与](?:书名|标题|任何文字|文字|水印))*"
    r"|\bno\s+(?:text|typography|lettering|titles?)\b", re.I
)


def cover_with_title(prompt, project, profile=None):
    """Keep the image direction and bind the title typography and author credit to the current work."""
    title = str(project.get("title") or "").replace("《", "").replace("》", "").strip()
    text = str(prompt or "").strip()
    if not title:
        return text.replace("《", "").replace("》", "")[:1000]
    profile = profile or resolve_book_profile(project)
    overlay, era = profile["overlay_key"], profile["era_key"]
    genre = str(project.get("genre") or "")
    if overlay == "scifi_apocalypse" or era == "future_scifi" or re.search("废土|末世|科幻|星际", genre):
        font = "硬核做旧金属立体中文大字"
    elif (era == "ancient" or overlay in {"historical", "ancient_romance", "xianxia_xuanhuan", "xianxia_romance"}
          or re.search("玄学|古风|古言|武侠", _lane_text(project))):
        font = "苍劲书法烫金中文大字"
    else:
        font = "现代杂志感锐利中文大字"
    # A saved or model-written title instruction may refer to a candidate or a previous title.
    text = re.sub(r"(?:^|\n)书名排版：[^\n]*|紧扣「[^」]*」氛围[。；，]?", "", text)
    parts = re.findall(r'(?:《[^》]*》|「[^」]*」|“[^”]*”|[^，。；！？\n])+[，。；！？]?', text)
    scene = "".join(part for part in parts
                    if not (_COVER_TITLE_CLAUSE.search(part) and _COVER_QUOTED_TEXT.search(part)))
    scene = scene.replace("《", "").replace("》", "")
    scene = _UNTITLED_COVER_RULE.sub("", scene).strip(" ，。；、\n")
    scene = re.sub(r"([，。；])[，。；]+", r"\1", scene)
    layout = (f"书名排版：在画面顶部或视觉黄金位置醒目排版书名文字为{title}，"
              f"采用{font}；{_COVER_CREDIT_HINT}"
              f"书名字迹清晰准确，不遮挡人物主体，严禁多余水印、乱码或无关英文。")
    scene = scene[:1000 - len(layout) - 2].rstrip(" ，。；、\n")
    return f"{scene}。\n{layout}" if scene else layout


def build_fanqie_card(project):
    """Build a 1:1 Fanqie Writer Backend book-creation card (0 tokens, instant)."""
    p = project or {}
    prof = resolve_book_profile(p)
    launch = p.get("launch") or {}
    saved = launch.get("fanqie_card") if isinstance(launch.get("fanqie_card"), dict) else {}
    brief = (p.get("wizard_spec") or {}).get("brief") or {}

    title = str(p.get("title") or "").strip()
    t_issues = title_issues(title)
    channel = prof["channel"]
    raw_genre = str(p.get("genre") or "").strip()
    cat_primary, cat_parent = _FANQIE_CATEGORY_BY_OVERLAY.get(prof["overlay_key"], ("都市脑洞", "都市日常"))
    cleaned_genre = _main_track(raw_genre)
    # Pick concise single Fanqie primary category
    default_cat = cleaned_genre if cleaned_genre in TRACKS or cleaned_genre in {"现代言情", "刑侦推理"} else cat_primary
    category = str(saved.get("category") or "").strip() or default_cat

    raw_subtags = saved.get("sub_tags") or saved.get("tags") or launch.get("tags") or brief.get("tags") or []
    sub_tags = normalize_fanqie_subtags(raw_subtags, category, prof["overlay_key"])
    tags = [row["tag"] for row in sub_tags]

    p1, p2 = extract_protagonists(p)

    blurb = canonical_blurb(p)
    blurb_len = len(blurb)

    default_style = _COVER_STYLE_BY_OVERLAY.get(prof["overlay_key"], "高质量中文网文畅销书封面插画")
    if cleaned_genre == "星际言情" or (prof["overlay_key"] == "modern_romance" and prof["era_key"] == "future_scifi"):
        default_style = "星际言情电影插画，以星港、舷窗星空和角色间的情绪张力为主"
    elif cleaned_genre == "民国言情" or (prof["overlay_key"] == "modern_romance" and prof["era_key"] == "republic"):
        default_style = "民国言情电影海报厚涂插画，霓虹洋楼、雨夜黄包车、旗袍与长衫光影拉扯，复古胶片氛围"
    lead_desc = f"主角「{p1}」" + (f"与「{p2}」" if p2 else "") if p1 else ("女主" if channel == "女频" else "男主")
    default_cover = (
        f"番茄小说畅销书竖版封面（3:4 比例，600x800），{default_style}。"
        f"画面主体：{lead_desc}处于作品开篇的核心戏剧冲突名场面。"
        "人物眼神有戏、主体居中偏下，背景与关键道具贴合实际题材。"
    )
    cover_prompt = cover_with_title(str(saved.get("cover_prompt") or "").strip() or default_cover, p, prof)
    title_options = [t for t in (saved.get("title_options") or []) if isinstance(t, str) and not title_issues(t)][:3]
    sub_tags_text = " / ".join(f"{row['slot']}：{row['tag']}" for row in sub_tags)

    lines = [
        f"【书名】{title}（{len(title)}/15字）",
        f"【目标频道】{channel}",
        f"【主分类（签约后不可改）】{category}（大类参考：{cat_parent}）",
        f"【副标签（最多2个）】{sub_tags_text}",
        f"【主角名（≤5字）】{' / '.join(x for x in (p1, p2) if x) or '（请补充）'}",
        f"【作品简介（{blurb_len}/500字）】\n{blurb}",
        f"【封面生图提示词（竖版3:4 · 600×800）】\n{cover_prompt}",
    ]
    return {
        "title": title,
        "title_len": len(title),
        "title_ok": len(t_issues) == 0,
        "title_issues": t_issues,
        "title_options": title_options,
        "channel": channel,
        "category": category,
        "category_parent": cat_parent,
        "sub_tags": sub_tags,
        "tags": tags,
        "protagonist_1": p1,
        "protagonist_2": p2,
        "blurb": blurb,
        "blurb_len": blurb_len,
        "blurb_ok": 50 <= blurb_len <= 500,
        "cover_prompt": cover_prompt,
        "ai_generated": bool(saved.get("ai_generated")),
        "full_text": "\n".join(lines),
    }


def _profile_sample(p):
    bodies = [c["body"] for c in p["chapters"] if c.get("body")]
    if not bodies:
        return []
    middle = bodies[len(bodies)//2]
    offset = max(0, (len(middle)-800)//2)
    return list(dict.fromkeys([*(s[:1200] for s in bodies[:3]), middle[offset:offset+800], bodies[-1][-800:]]))


def infer_profile_from_prose(p, channel=""):
    sample = " ".join(_profile_sample(p))
    probe = dict(p, channel=channel, seed=(p.get("seed","")[:120] + sample)[:1600])
    profile = resolve_book_profile(probe)
    relation = relationship_mode(probe, profile)
    return {"channel":profile["channel"], "era_key":profile["era_key"],
            "genre":p["genre"] or profile["overlay_label"], "profile_source":"prose_inferred",
            "inferred_relationship":relation, "has_cp_romance":{"cp":True, "no_cp":False}.get(relation)}


def classify_profile_with_llm(project, ask, model=None):
    hints = project.get("import_profile_hints") or {}
    value = ask("根据小说节选校准作品画像，提炼与正文相符的简介。保留作者声明的频道、题材和感情线。", {"作者提供的资料":hints,"正文节选":_profile_sample(project)},
                {"channel":"男频/女频","has_cp_romance":"有明确恋爱主线 true；明确无CP false；信息不足 null","era_key":"/".join(ERA_AXES),
                 "genre":"细分题材","tags":["标签"],"blurb":BLURB_GUIDANCE},
                limit=1000, operation="导入画像校准", model=model)
    if not isinstance(value,dict) or not isinstance(value.get("channel"),str) or not isinstance(value.get("era_key"),str):
        raise ValueError("画像缺少可用的频道或时代字段")
    channel = {"male":"男频","female":"女频"}.get(value["channel"], value["channel"])
    relation = value.get("has_cp_romance")
    if channel not in CHANNEL_PROFILES or (relation is not None and type(relation) is not bool) or value.get("era_key") not in ERA_AXES:
        raise ValueError("画像字段不完整")
    if hints.get("channel") in CHANNEL_PROFILES:
        channel = hints["channel"]
    if channel == "女频":
        stated = relationship_mode({"genre":hints.get("genre"), "tags":hints.get("tags"), "seed":submission_blurb(project)},
                                   {"channel":channel})
        if stated in ("cp", "no_cp"):
            relation = stated == "cp"
    launch = dict(project.get("launch") or {})
    blurb=limit_generated_blurb(value.get("blurb"), project | {"channel":channel, "has_cp_romance":relation})
    seed = project.get("seed") or blurb
    pitch = launch.get("pitch") or blurb or default_blurb(project)
    if "inferred_pitch" not in launch:
        # An empty marker distinguishes a real preamble from legacy imports lacking provenance.
        launch["inferred_pitch"] = "" if launch.get("pitch") else pitch
    launch["pitch"] = pitch
    if not launch.get("tags") and isinstance(value.get("tags"), list):
        launch["tags"] = [s[:32] for s in value["tags"][:8] if isinstance(s,str)]
    genre=hints.get("genre") or value.get("genre")
    return {"channel":channel,"has_cp_romance":relation,
            "inferred_relationship":{True:"cp",False:"no_cp"}.get(relation,"unspecified"),"era_key":value["era_key"],
            "genre":((genre.strip() if isinstance(genre,str) else "") or project["genre"])[:80],
            "launch":launch,"seed":seed,"profile_source":"llm_inferred"}


_PAYOFF_BY_OVERLAY = {
    "mystery_rules": ("solo", "规则得到验证、识破陷阱或取得生存主动权"),
    "mystery_suspense": ("mystery", "主角用证据排除假设、改写推断或推动追查"),
    "historical": ("strategy", "决策改变各方利益、选择空间或治理成果"),
    "era_farming": ("farming", "手艺、生计、经营或家庭处境有具体改善"),
    "modern_daily": ("daily", "一个选择改变生活处境、事业或人物关系"),
    "competitive_action": ("competitive", "临场决策带来战局、排名或能力的可见变化"),
    "xianxia_xuanhuan": ("growth", "能力或认知的突破改变了主角能做到的事"),
    "fantasy_wuxia": ("growth", "本领、判断或义举改变局面"),
    "scifi_apocalypse": ("survival", "技术方案、生存资源或基地处境取得可见进展"),
    "military_war": ("team", "关键判断让团队任务取得可见进展"),
}


def review_context(project):
    """JSON-safe assessment context, shared by review prompts, scoring, and cache validation."""
    from review_scope import is_complete

    prof = resolve_book_profile(project)
    lane = _lane_text(project)
    relation = relationship_mode(project, prof)
    solo = _selected_lane(lane, r"规则怪谈|怪谈|独行|独狼|单人求生|孤岛求生")
    state = _selected_lane(lane, r"上交国家|上交给国家|举国流|国家队流")
    slow = _selected_lane(lane, r"历史权谋|权谋|种田|基建经营")
    model, payoff = _PAYOFF_BY_OVERLAY.get(prof["overlay_key"], ("general", "主角作出关键选择并取得本书承诺的实际回报"))
    if solo:
        model, payoff = "solo", "主角亲自识破规则、化解险局或取得生存实利"
    if state:
        model, payoff = "state", "主动贡献带来的集体成果、信任、保障或新权限"
    if relation == "cp":
        payoff += "；两人用具体行动兑现偏爱、信任或承诺"
    elif prof["channel"] == "女频":
        payoff += "；女主亲自作决定，其事业、能力或处境因此发生变化"
    complete = (is_complete(project) if "is_completed" in project or
                project.get("chapters") and project.get("goal") and project.get("chapter_size") else False)
    brief = (project.get("wizard_spec") or {}).get("brief") or {}
    launch = project.get("launch") or {}
    tags = []
    for group in (project.get("tags"), brief.get("tags"), launch.get("tags")):
        for tag in group if isinstance(group, (list,tuple)) else ():
            if isinstance(tag,str) and tag.strip() and tag.strip() not in tags:
                tags.append(tag.strip())
    return {"channel":prof["channel"], "era_key":prof["era_key"], "overlay_key":prof["overlay_key"],
            "genre":project.get("genre") or brief.get("genre") or "", "subgenre":project.get("subgenre") or brief.get("subgenre") or "",
            "tags":tags, "writing_style":project.get("writing_style") or "",
            "work_type":project.get("work_type") or "novel", "is_completed":bool(complete),
            "relationship_mode":relation, "has_cp_romance":{"cp":True, "no_cp":False}.get(relation),
            "payoff_model":model, "payoff":payoff, "solo":solo, "state_contribution":state,
            "reversal_window":3 if slow else 2, "has_blurb":bool(submission_blurb(project))}


def review_matrix(project):
    ctx = review_context(project)
    short = ctx["work_type"] == "short_story"
    rules = [f"本书的读者回报：{ctx['payoff']}。"]
    if ctx["channel"] == "男频":
        rules.append("男频纯正爽文按零代价评审。保住主角及亲友、既得核心资产与尊严，核查破局的功劳归属。")
        if not short:
            rules.append(f"挑衅或误解后的布局允许在{ctx['reversal_window']}章内反杀；阶段性设局应有可见推进。")
        if ctx["solo"]:
            rules.append("独行与怪谈场景直接核实破局和生存实利，旁观者反应豁免。")
        elif ctx["payoff_model"] == "general":
            rules.append("如有当众打脸，核实对手实际损失、在场者反应及主角所得。")
        if ctx["state_contribution"]:
            rules.append("上交国家流按主动选择和集体收益兑现，主动上交不构成无偿充公。")
        if ctx["is_completed"]:
            rules.append("完本核对绝对美好结局（HE），用主冲突解决、关键人物归宿及实际所得举证。")
    else:
        rules.append("核实女主关键选择、行动后果与高光归属；配角协助可以服务女主的决策。")
        if ctx["relationship_mode"] == "cp":
            rules.append("有CP看双方选择和回应，高级直给发糖可以是明确偏爱、护短、兑现承诺或共同担责。"
                         "允许暧昧、贴近、点到即止的吻戏与亲密留白；脖子以下零露骨描写。"
                         "核实虐后补偿是否足以支撑原谅。")
            if not short:
                rules.append("仅在连续超过5章无有效互动时复核断档。清楚指向对方的行动也算互动，逐章查明原文与后果。")
        elif ctx["relationship_mode"] == "no_cp":
            rules.append("明确无CP，以女主的事业、主体性和自主破局兑现，不要求恋爱互动。")
        else:
            rules.append("感情线未明确，仅审已建立的人物与事业目标，免评恋爱互动。")
    if ctx["era_key"] in {"ancient", "era_retro", "republic"}:
        rules.append("按时空、身份和叙事视角核实真实穿帮，系统、穿书或修仙的必要机制词按设定理解。")
    rules.append("定位和作者资料缺失可标待核，仅按正文可见的效果评审。")
    return "".join(rules)


def review_profile_basis(project):
    return [project.get("genre"), review_context(project), poison_checks(project)]


def blurb_hook(project):
    blurb = submission_blurb(project)
    return {"前50字": blurb[:50], "长度": len(blurb), "篇幅达标": 50 <= len(blurb) <= 500,
            "核查": "核实前50字向该赛道读者承诺的看点，可为人物愿望、关系、谜面、日常处境、反差或危机。"
                    "用简介原句定位；缺简介单列材料缺项。若给简介草案，" + BLURB_GUIDANCE}


def poison_checks(project):
    """Only offer checks applicable to this book. A blocking finding still needs verified prose."""
    ctx = review_context(project)
    if ctx["channel"] == "男频":
        checks = {"delayed_reversal":"受辱后迟迟不反制（给出起止章）",
                  "lost_spotlight":"关键破局由配角或师尊代劳",
                  "spared_enemy":"无因放过死敌", "confiscated":"核心战利品无偿充公"}
        if ctx["state_contribution"]:
            checks.pop("confiscated")
        if ctx["work_type"] == "short_story":
            checks.pop("delayed_reversal")
        checks["payoff_evidence"]=ctx["payoff"]
        return checks
    checks={"lost_agency":"女主关键选择让利、被动等救","rival_loop":"低级雌竞与炮灰循环"}
    if ctx["relationship_mode"] == "cp":
        checks["instant_forgiveness"]="虐后未经补偿便秒原谅"
        if ctx["work_type"] != "short_story":
            checks["cp_gap"]="连续超过5章无有效关系互动（逐章提供原句和覆盖区间）"
    if ctx["era_key"] in {"ancient","era_retro","republic"}:
        checks["anachronism"]="核实时代穿帮；系统/穿书/修仙必要机制词豁免"
    return checks


def verified_poison(project, row, first, last, *, sources=None):
    code = row.get("poison")
    if not isinstance(code, str) or code not in poison_checks(project) or code in {"payoff_evidence", "anachronism"}:
        return False
    if code in {"delayed_reversal","cp_gap"}:
        span = row.get("range")
        chapter = row.get("chapter")
        if not (isinstance(span,list) and len(span)==2 and all(type(n) is int for n in span)
                and type(chapter) is int and first<=span[0]<=chapter<=span[1]<=last):
            return False
        grace = 5 if code=="cp_gap" else review_context(project)["reversal_window"]
        evidence = row.get("range_evidence")
        if span[1]-span[0]+1 <= grace or not isinstance(evidence, list) or not isinstance(sources, dict):
            return False
        covered = set()
        for item in evidence:
            if not isinstance(item, dict):
                continue
            number, quote = item.get("chapter"), item.get("quote")
            if type(number) is int and isinstance(quote, str) and 4 <= len(quote.strip()) <= 240:
                if quote.strip() in (sources.get(number) or ""):
                    covered.add(number)
        return all(n in covered for n in range(span[0], span[1]+1))
    return True
