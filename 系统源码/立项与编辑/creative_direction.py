"""Local editorial presets for the native story wizard."""

import re

from channel_style import BOOK_CHANNELS, is_male, normalize_style_channel

CHANNELS = ("AI 推荐", "男频", "女频")
TRACKS = {
    "都市脑洞": ("职业逆袭","直播异闻","都市异能","黑科技","身份反转"),
    "科幻末世": ("极寒封城","末日囤货","机械叛乱","废土基地","异兽复苏"),
    "玄幻仙侠": ("宗门修行","凡人流","灵气复苏","家族经营","御兽"),
    "历史架空": ("王朝权谋","古代经商","边军崛起","寒门科举","基建种田"),
    "悬疑灵异": ("规则怪谈","小城旧案","志怪民俗","密室推理","追凶"),
    "游戏竞技": ("电竞职业","副本闯关","模拟经营","体育竞技","全息网游"),
    "现言甜宠": ("先婚后爱","双向暗恋","破镜重圆","欢喜冤家","青梅竹马"),
    "豪门职场": ("真假千金","协议婚约","律政职场","商战继承","娱乐圈"),
    "古言权谋": ("宅斗","宫廷","女将军","重生复仇","悬案查证"),
    "年代种田": ("年代经商","穿书养崽","下乡知青","古代逃荒","美食经营"),
    "女频脑洞": ("读心术","穿书改命","玄学直播","快穿任务","兽世"),
    "现实情感": ("婚姻选择","原生家庭","逆境创业","代际冲突","女性成长"),
    "都市日常": ("校园生活","职业成长","家庭邻里","带娃日常","生活流"),
    "都市高武": ("武道高考","气血修行","镇守边境","武馆经营","异能对决"),
    "都市修真": ("灵气复苏","中医传承","归来修行","都市寻宝","古法传人"),
    "都市种田": ("返乡创业","果园养殖","赶海打渔","乡村美食","农场经营"),
    "都市职场": ("底层晋升","行业内幕","法律案件","产品创业","医疗职场"),
    "都市官场": ("基层工作","县城治理","乡镇发展","民生事件","人情世故"),
    "神豪商业": ("投资经营","产业逆袭","拍卖鉴宝","财富系统","商业竞争"),
    "战神赘婿": ("旧将归来","家族恩怨","隐姓埋名","身份曝光","守护家人"),
    "历史古代": ("大唐风云","三国谋略","宋明商贾","古代县令","边军建设"),
    "历史脑洞": ("历代对话","王朝直播","穿越基建","沙盘治国","科技强国"),
    "传统玄幻": ("王朝武道","少年成长","家族崛起","宗门试炼","异界大陆"),
    "玄幻脑洞": ("签到升级","长生苟道","召唤流","模拟修炼","宗门建设"),
    "东方仙侠": ("凡人修仙","古典仙侠","诡秘修仙","御剑江湖","仙门百艺"),
    "西方奇幻": ("领主经营","蒸汽魔法","龙骑士","冒险小队","异种文明"),
    "武侠江湖": ("门派纷争","少年游历","镖局护送","小人物学武","武林悬案"),
    "悬疑脑洞": ("循环谜题","诡异职业","都市传闻","怪谈调查","超自然规则"),
    "刑侦推理": ("连环旧案","法医鉴证","小镇失踪","密室推理","冷案重启"),
    "无限流": ("规则副本","闯关求生","任务世界","多人博弈","恐怖轮回"),
    "星际科幻": ("深空航行","星舰经营","机甲战场","外星接触","文明求生"),
    "赛博未来": ("义体改造","网络都市","人工智能","地下组织","公司战争"),
    "末日求生": ("天灾囤货","废土重建","避难所","海上求生","丧尸围城"),
    "抗战谍战": ("隐蔽战线","敌后情报","抗战群像","城市潜伏","历史救援"),
    "军事军旅": ("训练成长","边地驻守","军营群像","工程保障","战地医疗"),
    "体育竞技": ("足球青训","篮球联赛","赛车竞技","格斗成长","冰雪赛事"),
    "动漫衍生": ("原创角色","异世界支线","群像补完","平行世界","日常篇"),
    "男频衍生": ("历史衍生","武侠衍生","游戏世界","诸天历练","平行时空"),
    "青春甜宠": ("青梅竹马","双向暗恋","校园重逢","毕业告白","学霸同桌"),
    "职场婚恋": ("先婚后爱","同事变伴侣","事业搭档","离婚重启","异地抉择"),
    "豪门总裁": ("契约关系","联姻博弈","真千金","企业继承","共同创业"),
    "现言脑洞": ("读心掉马","穿书改命","玄学直播","空间系统","灵魂互换"),
    "豪门世家": ("鉴定亲缘","家产博弈","商界联手","家族秘密","成年继承"),
    "娱乐圈文": ("恋综修罗场","剧组职场","退圈复出","经纪人成长","竞演节目"),
    "古代言情": ("青梅成亲","古代经商","小官家庭","边关重逢","医女探案"),
    "宫斗宅斗": ("重生复仇","后宅管家","深宫求生","世家婚姻","主母成长"),
    "古风世情": ("族产纷争","和离再嫁","府中群像","闺阁成长","家族兴衰"),
    "古言脑洞": ("穿书救赎","读心宫廷","空间囤货","系统科举","反派重来"),
    "种田经商": ("逃荒安家","摆摊起家","小城开店","乡村养殖","古代美食"),
    "年代文": ("年代重生","下乡知青","改革创业","工厂家属院","赶集摆摊"),
    "民国言情": ("乱世重逢","报馆记者","梨园旧事","商宅恩怨","留学归来"),
    "仙侠言情": ("师门恩怨","宿敌联手","重生修仙","下山历练","仙凡抉择"),
    "女频悬疑": ("女主刑侦","民俗异闻","宅门旧案","惊悚副本","亲缘谜题"),
    "快穿任务": ("女配翻身","救赎任务","职业体验","反派养成","跨世界成长"),
    "女强搞事业": ("女性创业","职业逆袭","竞技成长","白手起家","技术改良"),
    "星际言情": ("星际种田","机甲搭档","流浪星球","异族关系","星际学校"),
    "双男主": ("双向救赎","古代搭档","日常成长","悬疑同行","共同打拼"),
    "女频衍生": ("原创视角","角色补完","背景再想象","平行世界","情感支线"),
    "家庭伦理": ("亲子冲突","养老困境","二婚家庭","赡养纠纷","婚姻困局"),
    "短故事": ("反转爽文","家庭短篇","乡镇异闻","现实抉择","悬疑一案"),
    "女性悬疑短篇": ("身份谜局","密友关系","婚姻秘密","重返事发地","第一人称推理"),
    "现实职业": ("医疗纪实","互联网职场","小城教师","刑事律师","新闻调查"),
    "群像成长": ("同窗重聚","创业团队","乡村振兴","职场合伙","毕业十年"),
    "公路冒险": ("穿越荒漠","长途货运","流浪小队","寻找失踪者","沿途异闻"),
    "都市异闻": ("民俗怪谈","深夜店铺","代驾异闻","老楼租客","城市传说"),
    "规则怪谈": ("生存规则","怪谈调查","公寓守则","副本规则","异常校园"),
    "沙雕搞笑": ("无厘头日常","反套路整活","社畜怨种","家庭搞笑","群像整活"),
    "诡秘克苏鲁": ("旧神低语","邪神信徒","小镇异变","禁书调查","理智崩塌"),
    "基建经营": ("建城发展","领地经营","工坊升级","赈灾治水","产业布局"),
    "美食日常": ("夜市摊","家常菜馆","美食探访","厨艺比试","三餐四季"),
    "萌宠动物": ("猫咪日常","警犬搭档","异兽伙伴","动物救助","动物园日常"),
    "乡村致富": ("果园合作社","赶海直播","山货电商","民宿经营","返乡种地"),
    "职场逆袭": ("新人上位","行业黑幕","项目攻坚","带团队","跳槽博弈"),
    "悬疑恋爱": ("密室相遇","嫌疑人恋人","双面身份","旧案牵连","真相与信任"),
}
MALE_EXTRA = ("都市异闻","规则怪谈","沙雕搞笑","诡秘克苏鲁","基建经营",
              "美食日常","萌宠动物","乡村致富","职场逆袭")
FEMALE_EXTRA = ("悬疑恋爱","美食日常","萌宠动物","职场逆袭","沙雕搞笑","都市异闻")
SHARED_TRACKS = ("现实情感","短故事","现实职业","家庭伦理","群像成长","公路冒险",
                 "科幻末世","末日求生","玄幻仙侠","悬疑灵异","无限流","刑侦推理")
_TRACK_ORDER = tuple(TRACKS)
_FEMALE_TRACK_END = _TRACK_ORDER.index("都市异闻")
BY_CHANNEL = {
    "男频": tuple(dict.fromkeys((*_TRACK_ORDER[:6], *_TRACK_ORDER[12:38], *SHARED_TRACKS, *MALE_EXTRA))),
    "女频": tuple(dict.fromkeys((*_TRACK_ORDER[6:12], *_TRACK_ORDER[38:_FEMALE_TRACK_END], *SHARED_TRACKS, *FEMALE_EXTRA))),
    "AI 推荐": _TRACK_ORDER,
}
TAGS = {
    "冲突与爽点": ("重生","穿越","误会反转","穿书","开局打脸","身份掉马","复仇","经营","成长",
                   "群像","双强","反套路","日常","先婚后爱","双向奔赴","救赎","真假千金","破镜重圆","逆风翻盘","极限求生"),
    "机制与能力": ("无系统","系统","签到","模拟","空间","囤货","经营养成","御兽","直播","规则副本","回档",
                   "读心","玄学","无金手指","家族传承","科技升级","幕后流","多世界"),
    "情绪与文风": ("轻松","热血","快节奏","慢热","治愈","高压","甜宠","幽默","克制","黑色幽默","细水长流",
                   "强反转","拉扯","悬念密集","烟火气","硬核推理","治愈成长","轻喜剧"),
    "主时空": ("现代","古代","民国","未来","异世界"),
    "地点与场景": ("校园","职场","小城","娱乐圈","宗门","末日","星际","赛博","山区","海岛",
                   "边地","县城","电竞圈","庙堂","工厂"),
    "人物与关系": ("女性群像","少年成长","中年重启","专业人士","草根主角","反派视角","亲情","师徒",
                   "搭档","宿敌","姐弟","青梅竹马","家族","邻里","单女主","无感情线"),
    "平台热词": ("扮猪吃虎","白切黑","马甲","团宠","追妻火葬场","大女主","双强","沙雕","爽文","虐文",
                 "日常流","基建","美食","签到流","苟道","无限流","规则怪谈","克苏鲁","民俗","盗墓",
                 "丧尸","天灾","机甲","星际","修真","炼丹","御兽","诡秘","悬疑","年代感"),
}
TAG_HINTS = {
    "冲突与爽点": "每个标签都要在开篇三章或主线里兑现一次，不要只在简介里堆标签",
    "机制与能力": "写清能力如何使用及其实际效果；标签写着无金手指就不要临时加系统",
    "情绪与文风": "文风标签决定句子长短和描写密度，每章至少有一处对应情绪的兑现点",
    "主时空": "全书遵守选定的主时空及对应的制度、场所、称谓和物件",
    "地点与场景": "用主时空里成立的对应场景，安排进主线或后续分卷",
    "人物与关系": "关系标签决定谁和谁有戏，人物状态表里的立场要跟标签一致",
    "平台热词": "这些是番茄读者检索用的词，正文里要让读者看得出它凭什么算这个标签",
}


ABILITY_DESIGN_RULE = (
    "【主角能力设定】默认让能力可以按剧情需要使用。只有作者明确指定或确认时，才允许加入使用次数、"
    "冷却、积分或资源消耗、寿命伤势反噬、冻结或同类门槛。作者明确取消的限制从指定章开始失效，"
    "不得换一种条件加回。冲突和后果可以来自对手行动、人物选择与局势变化。"
)

HE_ENDING_RULE = (
    "【圆满 HE 大结局】全书必须有正向且明确的结局。主冲突当场解决，核心承诺和关键伏笔收回，"
    "主角与核心正面人物获得符合已铺垫关系、事业或家庭目标的好归宿。已有感情主线时明确人物走到一起或维持圆满关系。"
    "用实际行动或终章场景写出结果，禁止靠主角牺牲、永久失去核心依靠、永别、开放悬念或一句承诺收场。"
    "允许中途受挫；结尾的圆满必须有前文因果和真实达成的结果。"
)


def tag_brief(tags):
    """A short instruction block so tags reach the prompt instead of sitting in a field."""
    tags = [t for t in (tags or []) if isinstance(t, str) and t.strip()]
    if not tags:
        return ""
    groups = []
    used = set()
    for group, names in TAGS.items():
        hit = [t for t in tags if t in names and t not in used]
        if hit:
            used.update(hit)
            hint = TAG_HINTS.get(group, "")
            groups.append("、".join(hit) + (f"（{hint}）" if hint else ""))
    return "；".join(groups)


def find_tracks(channel, query=""):
    terms=query.casefold().split()
    return tuple(name for name in BY_CHANNEL.get(channel,BY_CHANNEL["AI 推荐"])
                 if all(q in " ".join((name,*TRACKS[name])).casefold() for q in terms))
STAGES = {"world": "故事背景", "hero": "开篇变故", "power": "第一次反击"}
GUIDED_COUNT = 9

GENRE_ERAS = {
    "古代": ("古代","古言","古风","宫斗","宅斗","历史架空","历史古代"),
    "现代": ("现代","现言","都市","青春甜宠","职场婚恋","豪门总裁","现实职业"),
    "民国": ("民国",),
    "未来": ("星际","赛博未来",),
}
ERA_SCENE_EXAMPLES = {
    "古代": {"校园":"书院、私塾或官学","职场":"衙门、商号或工坊里的同行竞争","小城":"古代小城",
             "县城":"古代县城与县衙","县城小城":"古代县城与街巷"},
    "民国": {"校园":"民国学校或新式学堂","职场":"报馆、银行、洋行或工厂","县城":"当时的县城"},
}
CHANNEL_WRITING = {
    "男频": (
        "尽早交代主角目标、谁拦他和眼下能得到什么。人物用行动取得结果，反馈给到具体资源、资格、信息、能力或掌控感。"
        "每轮胜利都要改变处境并扩大筹码，后续换一种更难的对手继续碾压；全程不写主角吃亏、失手、付出不可逆代价或尊严受辱，"
        "句子和场景推进保持利落。"),
    "女频": "开篇尽早写出人物立场与关系压力。让主角有自己的目标、决定和行动，用对方的回应推进信任或边界变化。情绪要有缘由、爆点和回收；事业、悬疑或无感情线题材以自身主线带来的成果和选择为准。",
    "AI 推荐": "按题材选择读者持续追读的理由：升级看增量，关系看选择和回应，事业看可验证的成果，悬疑看线索和反转。开篇尽早兑现一次，后续用难度和代价形成推进。",
}
GENRE_WRITING = (
    (("悬疑", "刑侦", "推理", "探案", "查证", "怪谈", "案件"),
     "悬疑场景用一个能改变判断的关键细节推动一次行动，写出这件事让谁改口、转向或冒险。保留解谜所需的依据，合并反复对账、核印、问话和复述结论的过程。"),
    (("言情", "甜宠", "婚恋", "豪门", "现实情感", "双男主", "情绪拉扯", "恋爱", "先婚后爱"),
     "关系场景让人物提出具体需求或划出界线，由对方以行动接住、拒绝或付代价。章内写明关系如何变化，少让证物和旁观者替当事人表达情绪。"
     "必须写出具体的肢体距离变化、眼神接触、情绪失控/吃醋、偏爱护短或亲密拉扯动作，严禁把感情戏写成审材料、走报备、查档案、对单据的职场公文。"),
    (("职场", "经商", "经营", "基建", "事业", "种田", "创业", "商业"),
     "事业场景让专业本领取得当场结果，例如拿到订单、解决现场问题或重夺决策权，写清这会改变谁的处境。表格、手续和验收留足够说明关键转折的部分。"),
    (("玄幻", "仙侠", "修真", "高武", "竞技", "升级", "求生", "无限流"),
     "用一次实际对抗、试炼或冒险展示增长和代价，给读者看升级后能做到哪件以前做不到的事。随行动交代规则，少在结果发生前反复宣讲体系。"
     "必须写出境界压制、功法法宝对抗、资源夺取、秘境机缘或修为突破的实质爽感，严禁把修仙冲突写成连章查账房、验封条、核文书。"),
    (("搞笑", "喜剧", "沙雕", "治愈", "美食", "萌宠", "日常"),
     "轻喜剧靠误会落差和当事人的反应兑现。日常治愈可以用一次照顾、理解或小成果结束本章，强度随题材调整。"),
)
SCENE_PAYOFF = (
    "一场戏优先写清眼下目标、关键行动和见得着的结果。背景、规则与能力说明尽快落到人的决定、利益得失或关系处境变化。"
    "同一条信息交代一次就够，连续几章换推进方法。阶段回报要具体可感（如拿到实利、身份反转、战力破局或情感边界变化），高潮留给重要转折。"
    "非探案审计题材严禁连续两章以上围绕「核对单据、查编号、签报备、验封条」打转。"
)

WRITING_STYLES = {
    "fanqie": ("快节奏爽文", "以题材承诺定爽点。开篇当场出事，主角主动破局，效果写成可见的局势变化。喜剧、悬疑、感情、事业分别兑现自己的看点。"),
    "growth": ("升级逆袭", "主角靠选择、技能或筹码取得可见收益。每轮收益换来新的处境和难题，变化体现在资格、资源、控制权或能力。"),
    "emotion": ("情绪拉扯", "写清双方各自目标和不能接受的条件。关键场景让选择带来明确的信任、关系边界或权力变化。"),
    "suspense": ("悬疑追读", "每次调查让证据支持或排除一种解释。关键线索有可见来处，翻案建立在读者早已见过的信息上。"),
}
READER_RHYTHM = (
    "章章安排一个具体、由本章行为造成的章尾追问，终章以完整结果收束。"
    "起步三章和各卷开头还要在正文中埋下一个不同的中长悬念，有单独可见的物件、选择或反常事件。"
    "收到前一章留下的问题就尽早用行动回应，三章内至少推进一次短钩子；卷级悬念在相关卷中兑现，全书悬念在各卷有新信息。"
    "让人物选择引发新压力，避免连章重复来电、突然闯门、众人震惊和空泛预告。每章写实质变化，高潮强度随题材和卷内位置调整。"
    "保留题材最有辨识度的行动和代价。规则与背景随行动带出；定期用外部事件让局势改写，长线铺垫之间要有阶段回报。"
)

READER_PACING = {
    "fanqie": "前三章把核心麻烦、主角行动和第一次看得见的回报写出来。常规章优先有一处局势或关系变化，同场冲突能给结果就当场给；较大的反转分轮推进。章尾尽量把选择、风险或下一步利益摆在读者眼前。少让复核手续和幕后暗示挤占人物对手戏。",
    "growth": "尽早让读者知道主角下一步想拿到什么、靠什么去争。一次对抗给出具体收益或代价，底牌到手后尽快用行动展示价值。短线多在几章内给过程回报，升级与反制换不同的结果。",
    "emotion": "先写清关系里谁欠谁、谁想退出或争取什么。让读者及早看懂身份和立场带来的期待，沿着选择、回应与边界变化给具体回报。大揭晓前每隔几章写出有分量的小变化，重要和解要有付出和结果。",
    "suspense": "允许关键谜团跨章铺陈，每一轮至少给出有效信息、排除一条解释或迫使人物换策略。再次用到早期线索时自然提醒读者，保留有辨识度的推理和关键证据。",
}


def style_instructions(choice, *, legacy=False):
    preset = WRITING_STYLES.get(choice) if isinstance(choice,str) else None
    return f"{preset[0]}。{preset[1]}{READER_RHYTHM if legacy else READER_PACING[choice]}" if preset else ""


def story_setting(genre, subgenre, tags):
    if {"系统","无系统"}.issubset(tags):
        raise ValueError("「系统」和「无系统」意思相反，请选一个。")
    eras=[tag for tag in dict.fromkeys(tags) if tag in TAGS["主时空"]]
    if len(eras)>1:
        raise ValueError("请选择一个主时空。穿越、双线或多世界可以在作者灵感里交代副时空和切换条件。")
    genre_era=next((era for era,prefixes in GENRE_ERAS.items() if genre.startswith(prefixes)),"")
    subgenre_era=next((era for era,prefixes in GENRE_ERAS.items() if subgenre.startswith(prefixes)),"")
    era=eras[0] if eras else genre_era or subgenre_era
    for label, inferred in (("主类型",genre_era),("细分题材",subgenre_era)):
        if era and inferred and era!=inferred:
            raise ValueError(f"所选{label}是{inferred}背景，和主时空「{era}」冲突。请调整其中一项。")
    scenes=[tag for tag in tags if tag in TAGS["地点与场景"] or tag=="县城小城"]
    examples=ERA_SCENE_EXAMPLES.get(era,{})
    return {"主时空":era or "按题材与灵感为每个候选选定一个",
            "场景偏好":{tag:examples.get(tag,tag) for tag in scenes},
            "时空用法":"整条候选的日常制度、称谓、职业、地理和道具应符合主时空。"
                       "场景标签可以改写成当时成立的场景，也可分阶段使用。"
                       "只有作者明确要求穿越、双时空或多世界，才安排其他时空，并交代叙事主线落在哪里。"}


def track_channel(channel, genre=""):
    if channel in ("男频","女频"):
        return channel
    genre=genre.partition(" · ")[0]
    if genre in set(BY_CHANNEL["男频"])-set(BY_CHANNEL["女频"]):
        return "男频"
    if genre in set(BY_CHANNEL["女频"])-set(BY_CHANNEL["男频"]):
        return "女频"
    return "AI 推荐"


def writing_channel(channel, genre=""):
    return normalize_style_channel(channel, genre=genre)


def channel_writing(channel, genre=""):
    return CHANNEL_WRITING[writing_channel(channel, genre)]


IDEA_CHANNEL_LEADS = {"男频": "男性", "女频": "女性"}
IDEA_CROSS_CHANNEL_TAGS = {
    "男频": frozenset({"甜宠", "现言甜宠", "青春甜宠", "大女主", "女强", "女性成长", "追妻", "追妻火葬场", "先婚后爱", "娇妻"}),
    "女频": frozenset({"后宫流", "开后宫", "多女主"}),
}
IDEA_LEAD_MARKERS = {
    "男性": re.compile(r"(?<![双多])男主(?:角)?|主角(?:是|为|设定为|：|:)?男(?:性|生|人|子)|男性(?:为|担任)?主角"),
    "女性": re.compile(r"(?<![双多])女主(?:角)?|主角(?:是|为|设定为|：|:)?女(?:性|生|人|子)|女性(?:为|担任)?主角"),
}
IDEA_PREFERENCE_NEGATION = re.compile(r"不要|不想|不写|不做|不走|不能|不是|拒绝|避免|排除|(?:别|勿|禁)(?:写|用)")


def _positive_preferences(text):
    return "。".join(IDEA_PREFERENCE_NEGATION.split(part, maxsplit=1)[0]
                    for part in re.split(r"[，,。；;、！!?？\n]", text))


def resolve_idea_channel(channel, genre, preference):
    if channel in IDEA_CHANNEL_LEADS:
        return channel
    for text in (genre, preference):
        matches = {name for name in IDEA_CHANNEL_LEADS if name in _positive_preferences(text)}
        if len(matches) == 1:
            return matches.pop()
    return track_channel(channel, genre)


def idea_audience(channel, author_text):
    """Return the expected lead and request guidance for inspiration generation."""
    if channel not in IDEA_CHANNEL_LEADS:
        return "", "频道由题材和作者偏好决定。主角视角按故事需要选择，作者明确指定时遵照执行。"
    positive = _positive_preferences(author_text)
    if re.search(r"双男主|双女主|双主角|群像|反串|双视角|视角互换", positive):
        return "", f"仍按{channel}读者定位构思，主角组合与叙事视角遵循作者明确指定的特殊设定。"
    specified = [lead for lead, pattern in IDEA_LEAD_MARKERS.items() if pattern.search(positive)]
    if len(specified) == 1:
        return specified[0], f"按作者要求采用{specified[0]}主角，主要冲突及回报仍服务{channel}读者。"
    if channel == "男频":
        return "男性", "纯正男频男性主角主视角：主角须为男性（明确硬朗男名、年龄与男性社会/职业身份），全篇统一用「他」或男性第一人称「我」叙述；主线聚焦搞钱、实力升级、技术或信息差碾压、资源与势力掌控或绝境求生，靠自身手腕与可见回报推动爽感。"
    return "女性", "纯正女频女性主角主视角：主角须为女性（明确姓名、年龄与身份），全篇统一用「她」或女性第一人称「我」叙述；主线突出她的选择、成长、事业逆袭或关系张力，给出扎实的情绪爆点与回报。"


IDEA_PROTAGONIST_GENDER = {
    "男性": re.compile(r"(?:^|[，,、\s/（(：:])男(?:性|生|人|子|孩)?(?:$|[，,、\s/）)\d岁])|(?<![双多])男主(?:角)?"),
    "女性": re.compile(r"(?:^|[，,、\s/（(：:])女(?:性|生|人|子|孩)?(?:$|[，,、\s/）)\d岁])|(?<![双多])女主(?:角)?"),
}
IDEA_HE_PRONOUN = re.compile(r"(?<![其利排无])他(?![们人日乡处山])")
IDEA_SHE_PRONOUN = re.compile(r"她(?!们)")
IDEA_FEMALE_LEAD_CUES = re.compile(
    r"(?:^|[，,。；;！？\s])她(?:反手|当场|冷笑|笑了一声|直接|转身|重生|穿越|绑定|激活|觉醒|获得|拿到|靠|凭|凭借|用|接手|买下|创办|建立|揭穿|扯下|撕掉|拍出|甩出|亮出|递出|掏出|抬手|一步步|一路|誓要|决定|必须|不仅)"
    r"|(?:逼|迫|陷害|诬陷|算计|背叛|抛弃|赶走|扫地出门|欺压|羞辱|轻视)她"
    r"|把她(?:赶|推|卖|送|关|逼)|将她(?:赶|推|卖|送|逼)"
    r"|她(?:的)?(?:未婚夫|渣男前任|前夫|婆家|婆婆|嫡姐|庶妹|继母|继妹)"
)
IDEA_MALE_LEAD_CUES = re.compile(
    r"(?:^|[，,。；;！？\s])(?<![其利排无])他(?![们人日乡处山])(?:反手|当场|冷笑|直接|转身|重生|穿越|绑定|激活|觉醒|获得|拿到|靠|凭|凭借|用|接手|买下|创办|建立|揭穿|一路|誓要|决定|必须)"
    r"|(?:逼|迫|陷害|诬陷|算计|背叛|抛弃|赶走|扫地出门|欺压|羞辱|轻视)他(?![们人日乡处山])"
)


def screen_idea_audience(channel, expected_lead, author_text, author_tags, model_tags, row):
    """Keep author choices and flag concrete signs of a different audience (ISS-072)."""
    if channel not in IDEA_CHANNEL_LEADS:
        return list(dict.fromkeys(author_tags + model_tags)), ""
    positive = _positive_preferences(author_text)
    blocked = IDEA_CROSS_CHANNEL_TAGS[channel]
    kept = [tag for tag in model_tags if tag.strip("#＃ ") not in blocked or tag.strip("#＃ ") in positive]
    tags = list(dict.fromkeys(author_tags + kept))
    other_channel = "女频" if channel == "男频" else "男频"
    genre = row.get("genre")
    wrong_genre = isinstance(genre, str) and other_channel in genre and channel not in genre
    wrong_lead = False
    if expected_lead:
        other_lead = "女性" if expected_lead == "男性" else "男性"
        title_text = str(row.get("title") or "")
        protagonist_text = str(row.get("protagonist") or "").strip()
        body_text = "。".join(str(row.get(key) or "") for key in ("premise", "description", "throughline", "ending"))
        reported_lead = str(row.get("lead") or "").strip()
        reported_lead = {"男主": "男性", "女主": "女性", "男": "男性", "女": "女性"}.get(reported_lead, reported_lead)

        # 1. Explicit protagonist field or self-reported lead mismatch (never trust self-report blindly).
        prot_other = bool(protagonist_text and IDEA_PROTAGONIST_GENDER[other_lead].search(protagonist_text))
        prot_expected = bool(protagonist_text and IDEA_PROTAGONIST_GENDER[expected_lead].search(protagonist_text))
        explicit_expected = bool(IDEA_LEAD_MARKERS[expected_lead].search(body_text))
        explicit_other = bool(IDEA_LEAD_MARKERS[other_lead].search(body_text))

        wrong_lead = (
            reported_lead == other_lead
            or (prot_other and not prot_expected)
            or (explicit_other and not explicit_expected)
        )

        # 2. Text-evidence pronoun/subject audit ALWAYS overrides a false self-reported lead.
        if not wrong_lead and not explicit_expected:
            he_count = len(IDEA_HE_PRONOUN.findall(body_text))
            she_count = len(IDEA_SHE_PRONOUN.findall(body_text))
            first_person_body = len(re.findall(r"我(?!们)", body_text))
            if expected_lead == "男性":
                female_cue = bool(IDEA_FEMALE_LEAD_CUES.search(body_text))
                if first_person_body == 0 and he_count == 0 and (
                    she_count >= 2
                    or (she_count >= 1 and (female_cue or "她" in title_text))
                ):
                    wrong_lead = True
                elif she_count >= 2 and she_count > he_count and female_cue and first_person_body == 0:
                    wrong_lead = True
                elif re.search(r"她(?:的)?(?:未婚夫|渣男前任|前夫|婆家|婆婆)|她[^。]{0,16}被(?:未婚夫|渣男)背叛", body_text) and he_count == 0:
                    wrong_lead = True
            elif expected_lead == "女性":
                male_cue = bool(IDEA_MALE_LEAD_CUES.search(body_text))
                if first_person_body == 0 and she_count == 0 and (
                    he_count >= 2
                    or (he_count >= 1 and male_cue)
                ):
                    wrong_lead = True
    if wrong_lead and expected_lead:
        warning = f"疑似主角性别偏离（当前{channel}要求{expected_lead}主角），选用前请核对或换一批。"
    elif wrong_genre or wrong_lead:
        warning = f"疑似偏离{channel}设定，选用前请核对主角和故事主线。"
    else:
        warning = ""
    return tags, warning


MALE_READER_PACING = (
    "前三章把核心麻烦、主角行动和第一次看得见的回报写出来。常规章至少有一处主角主动出手并当场拿到结果，"
    "同场冲突能给结果就当场给。章尾把更大的好处、更强的对手或下一步利益摆在读者眼前，"
    "不得以主角陷入绝境、被擒、被误解收尾。")


MALE_WORDING_SWAPS = (
    ("增长和代价", "增长与收益"),
    ("收益或代价", "收益与成果"),
    ("做出选择、付出什么代价", "做出选择、拿到什么结果"),
)

def editorial_direction(p):
    """Scene-level editorial advice for the manuscript request."""
    genre=p.get("genre", "")
    directions=[guidance for terms,guidance in GENRE_WRITING if any(term in genre for term in terms)]
    text = "\n".join([SCENE_PAYOFF,*directions[:2]])
    if is_male(p):
        for old, new in MALE_WORDING_SWAPS:
            text = text.replace(old, new)
    return text


def book_writing(p):
    wizard=p.get("wizard_spec") or {}
    brief=wizard.get("brief") or {}
    genre=p.get("genre","")
    direction = channel_writing(p.get("channel") or brief.get("channel") or (p.get("launch") or {}).get("channel"),genre)
    # The persisted chapter signatures include this text.
    style = style_instructions(p.get("writing_style"),legacy=True)
    return direction + ("\n" + style if style else "")


def reader_pacing(p):
    if is_male(p):
        return MALE_READER_PACING
    style = p.get("writing_style")
    if not isinstance(style,str) or style not in READER_PACING:
        style = "suspense" if any(word in p.get("genre", "") for word in ("悬疑", "推理", "刑侦", "怪谈")) else "fanqie"
    return READER_PACING[style]


def current_book_writing(p):
    writing = book_writing(p).removesuffix(READER_RHYTHM)
    if is_male(p):
        return "\n".join((writing, reader_pacing(p), "终章写明主冲突结果、主角所得与关键关系的美好归宿。"))
    return "\n".join((writing, reader_pacing(p),
                      "保留少数贯穿全书的核心承诺；长线之间要有阶段回报，终章写明主冲突、所得和关键关系的结果。"))

TITLE_DIRECTION = (
    "【番茄爆款书名硬规范】面向番茄信息流读者拟 9 个高点击书名，每条必须严格 ≤15 字（含所有汉字、数字、字母和标点，黄金长度 9–14 字），"
    "最多 1 个常规标点（，/？/！），严禁冒号、书名号、括号、破折号和连续叹号。"
    "【浓厚番茄味铁律】大白话 + 强冲突 + 具象数字/狠物件 + 0.5 秒看懂爽点（谁 + 碰上啥离谱/憋屈事 + 靠什么反手爽翻）。"
    "必须用具体狠词（如百亿、十万两、侯府、冷库、宝库、断粮、换亲、退婚、流放、读心、加点、搬空、掀桌）；"
    "严禁文艺散文空词（风月、尘埃、往事、余生、彼岸、微光、时光、钟表铺、证人等）。"
    "按 3 组各出 3 个（共 9 个，每组内部换句式）："
    "男频参考：A 极端困境+具象爽果（极寒三天，我先搬空百亿港口 / 全城断粮，我在堡垒吃火锅）；"
    "B 反问挑衅+反手暴击（让我替死？我搬空宗门宝库 / 退婚嫌我废？我反手成剑尊）；"
    "C 短促脑洞+奇特外挂（我靠扣血就能无限加点 / 诡异降临，我把规则改收租）。"
    "女频参考：A 当场变局+利益拉满（换亲当晚，世子连夜搬空侯府 / 离婚当天，前夫跪求别断财路）；"
    "B 强身份反差+打脸（嫡姐抢探花，我嫁疯批活阎王 / 假千金摆摊算命，全京城哭求）；"
    "C 口语挑衅+情绪钩（退婚后，我靠读心端了侯府 / 重生不忍了，我当众掀了祠堂）。"
    "不套已有畅销书原名，不许诺开篇前三章没有的利益或金手指；输出前逐条数清总字数绝不超过 15 字。"
)

MALE_OPENING_BEATS = (
    "第1章当场出事：前几段让主角遇到书名承诺的麻烦，亮出眼前损失和对手；用一件东西、一句对话或一次行动给足反常细节，"
    "章末主角当场作出选择并拿到第一笔小胜。",
    "第2章当场兑现：接上一章的选择，主角用自己的筹码打出一记看得见的反击，对手吃瘪、资源或资格到手；"
    "结尾抛出更大的好处或更强的对手。",
    "第3章立威扩大：主角再赢一局，把第一笔收益变成可持续的底牌，章末锁定下一阶段目标。",
)

OPENING_BEATS = (
    "第1章当场出事：前几段就让主角在具体场景遇到书名承诺的麻烦，展示眼前损失和对手。"
    "用一件东西、一句对话或一次行动给足反常细节，章末迫使主角当场作出选择。少写自我介绍与历史沿革。",
    "第2章出手受阻：接上一章最后的选择，主角要试一次自己的筹码，不管是能力、人脉还是职业判断。"
    "让阻力具体到有人回击、信息不对或条件不足，给读者一个可见的小结果，并留下一个代价或反制。",
    "第3章首次兑现：让第1章承诺的期待在场景里兑现，读者看得见谁得到什么、对方怎么反应。"
    "可以是关系翻盘、小胜、证据出现或首次用出能力。兑现旧问题后，再让后果抬高接下来要解决的问题。",
)

CHAPTER_OUTLINE_DETAILS = (
    "\n章纲分行写，主要交代场景之间的因果，给正文留下动作和对白的发挥空间。"
    "【接入与知情】交代地点、视角、上章留下的局面，以及会影响行动的知情差。"
    "时间通常写成「当晚」「次日清晨」「抵达后」等相对顺序。只有明确的截止期限、时间线谜题，"
    "或剧情确实依赖的约定时刻才写到点分。沿用正文和跨章事实中对剧情必要的精确时间，区分缴费截止和手术时间等不同节点。"
    "【场景推进】按先后简写关键场景。交代阻力、人物怎么应对、这个行动如何引出下一步。"
    "普通场景用一两句话交代，关键转折或重要线索可以展开。保留必要的证据和交锋要点，省去逐句对白和逐分钟的流水账。"
    "【关键选择与结果】写清主角做了什么决定、付出什么代价和当章实际发生的变化。"
    "【伏笔与章尾】有伏笔时，标明本章埋下、推进或回收的线索，以及谁看见了什么。"
    "写出章尾的具体动作、消息或局势和它引出的下一章问题。把留待以后才揭晓的信息标出来。"
    "依本章需要安排详略，短章也要有完整因果，避免为填栏重复剧情或补造细节。"
)

SERIAL_OUTLINE_TARGET = (250, 350)
SERIAL_OUTLINE_REWRITE_BAND = (250, 400)
SERIAL_OUTLINE_REWRITE_THRESHOLD = 450
CHAPTER_TITLE_GUIDANCE = (
    "作者指定的章名风格优先。根据题材、频道、文风、本章事件和人物情绪自主取名。"
    "只抓一个值得读者关注的细节、选择、矛盾、悬念或关键台词，尤其开篇要有看点，避免把情节压成摘要。"
    "允许短语、口语、疑问、反差、意象和自然标点，通常 4–12 字，不要求统一长度。"
    "参考近期章名，避免连续套用七字四加三、相同的动宾结构或逗号两段式，无需刻意轮换句式或避开必要的关键词。"
    "忠于本章，不虚构或夸大，不提前揭露关键反转。批内和全书不重名，不加章号或上下篇后缀。"
)

SERIAL_OUTLINE_LENGTH = (
    f"\n【单章容量】每份章纲 {SERIAL_OUTLINE_TARGET[0]}–{SERIAL_OUTLINE_TARGET[1]} 字。"
    "只围绕 1 个核心冲突、1 个当章爽点或结果、1 个章尾钩子，按因果精炼表达。"
    "最多两个为同一冲突服务的必要场景，必写事件最多三项。"
    "只交代接入、关键选择、已发生的结果和章尾承接。仅保留会改变剧情的时间、物件和知情差。"
    "对白、走位、表情及过程细节留给正文。下一章的独立冲突只留起因或引子，不在章尾提前展开。"
    "动作密集时合并同一目标下的铺垫与交锋，把可独立兑现的次要情节留到适合的后续章。"
    "守住总纲规定的揭晓顺序和本批最后一章必须完成的交接，不往已锁定的章节挪情节。"
)

OPENING_DIRECTION = (
    "把标题、简介、第一章发生的事对到同一个阅读承诺。不要三章都在埋设定，也不强行套打脸、系统或家族退婚。"
    "悬疑可兑现线索或推理，感情向可兑现关系主动权变化，经营或升级可兑现一笔收益或首次能力实证。"
    + "".join(OPENING_BEATS)
    + CHAPTER_OUTLINE_DETAILS
    + SERIAL_OUTLINE_LENGTH
    + CHAPTER_TITLE_GUIDANCE
)
