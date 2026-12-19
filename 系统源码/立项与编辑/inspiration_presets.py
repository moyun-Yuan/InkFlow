"""A fictional starter used only by the offline demo."""
from copy import deepcopy

PRESETS = {
    "clocktower": {
        "title": "钟楼的第十三封信",
        "genre": "悬疑推理",
        "tags": ["悬疑", "推理", "小镇"],
        "tag": "修钟师与一封迟到的信",
        "premise": "旧钟楼即将拆除，修钟师在齿轮里找到了一封明天才会寄出的信。",
        "description": "一座停走的钟楼，藏着一条仍在运作的投递路线。",
        "chapter_size": 2100,
        "throughline": "查明信件的寄送时间和投递人，找回被误投的档案。",
        "threads": "红色邮戳和缺齿的齿轮共同指向旧邮局。",
        "ending": "投递簿补上了遗失的一页，钟楼恢复报时。",
        "rules": "所有时间错位均须能通过机械结构解释。",
        "volumes": [{"title": "迟到的邮差", "start": 1, "end": 30,
                     "arc": "从修复齿轮到找到邮递簿，追查邮戳的去向。", "outcome": "还原旧邮路。"}],
        "opening": [
            ("逆行的分针", "修钟师拆开钟盘，发现塞进齿轮的信。"),
            ("没有门牌的收件人", "信纸上的门牌在三十年前的地图上才出现过。"),
            ("第十三格", "邮局的老分拣柜后有一格上了锁的抽屉。"),
        ],
    }
}


def load_preset(preset_id):
    return deepcopy(PRESETS.get(preset_id))


def preset_opening(preset_id):
    return list(PRESETS[preset_id]["opening"])
