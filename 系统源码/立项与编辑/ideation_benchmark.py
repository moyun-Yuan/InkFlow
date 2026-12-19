"""Ten synthetic author turns with staged facts and a late correction."""
import json

TURNS=[
 ("想写男频仙侠，先只确定背景：故事发生在大梁北境的临渊城。","world","setting",["临渊城"]),
 ("关键规则是施术必须消耗实名登记的灵票，每张灵票只在当天有效。","world","rule",["灵票"]),
 ("持续矛盾是城主垄断灵票发行，散修联盟要找出伪造灵票的证据。","world","conflict",["城主","散修"]),
 ("主角叫沈砚，最初身份定为宗门账房弟子，因被栽赃盗票而流落街头。","hero","identity",["沈砚","账房"]),
 ("他的眼前目标是三日内找回原始账册，替妹妹赎回被扣的药。","hero","goal",["三日","账册","妹妹"]),
 ("阻碍是他右手旧伤不能持剑，而且城主封锁了查账渠道。","hero","obstacle",["右手","旧伤"]),
 ("不要系统。他的优势是前世做过审计，能识别账册与票据里的造假痕迹。","power","advantage",["审计"]),
 ("改一下身份：沈砚不是宗门账房弟子，改成被逐出仙门的散修，其他经历不变。","hero","identity",["散修"]),
 ("优势的限制是必须拿到原始凭据才能识破造假，无法凭空知道幕后黑手。","power","limit",["凭据"]),
 ("首次兑现是当众比对两张同号灵票与原始账册，迫使票行掌柜放人。","power","first_use",["灵票","账册"]),
]


class Scripted:
    """Exercises storage/merging; it is not a model-quality measurement."""
    def __init__(self):
        self.calls=0
    def snapshot_key(self):
        return "synthetic-fixture"
    def complete(self,*,user,**kwargs):
        self.calls+=1
        data=json.loads(user.split("\n构思资料：\n",1)[1])
        current=data["对话"][-1]
        n=data["已聊轮数"]
        message,slot,field,_=TURNS[(n-1)%10]
        result={"reply":"这个变化会影响主角的行动方式，我们可以继续顺着它讨论。",
                "suggestions":[],"updates":[{"slot":slot,"field":field,"value":message,
                  "sources":[{"message_id":current["id"],"quote":current["text"]}],"adopted_suggestion_id":""}]}
        return json.dumps(result,ensure_ascii=False),"stop",{"prompt_tokens":10,"completion_tokens":10}


def evaluate(send,sid,read,progress=lambda row:None):
    expected={}
    rows=[]
    for n,(message,slot,field,words) in enumerate(TURNS,1):
        d=send(sid,message)
        expected[slot,field]=words
        errors=[]
        if (d.get("pending") or {}).get("status")!="done":
            errors.append((d.get("pending") or {}).get("error","请求未完成"))
        for (k,f),terms in expected.items():
            value=d["slots"][k]["fields"].get(f,{}).get("value","")
            if any(word not in value for word in terms):
                errors.append(f"{k}.{f}缺少基准信息：{terms}")
        for k,v in d["slots"].items():
            for f in v["fields"]:
                if (k,f) not in expected:
                    errors.append(f"尚未由作者给出的字段被提前填入：{k}.{f}")
        row={"round":n,"filled":sum(len(v["fields"]) for v in d["slots"].values()),"errors":errors}
        rows.append(row)
        progress(row)
        if (d.get("pending") or {}).get("status")!="done":
            break
    final=read(sid)
    return {"passed":len(rows)==10 and not any(r["errors"] for r in rows),"rounds":rows,
            "slots":final["slots"],"session":sid,
            "limits":"十轮合成对话的有限抽取验收，不代表任意对话或长篇创作质量保证。"}
