"""Offline checks at both sides of the length and adjustment boundaries."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

import sys

ROOT = Path(__file__).resolve().parent / "系统源码"
for module_dir in ("启动","核心引擎","模型与网关","剧情与过签门禁","立项与编辑"):
    sys.path.insert(0,str(ROOT/module_dir))
from workbench import novel, chapter
from api_usage import UsageProvider
from diagnostics import DiagnosticLog
from workbench import Desk, count


def book(size):
    p = novel("旧信", "都市", size*2100, 2100, "当面查清旧账。")
    p["chapters"] = [chapter(i, f"来客{i}", "对照旧账，当面追讨。") for i in range(1,size+1)]
    return p


class FitContractTests(TestCase):
    def test_boundary_modes_and_private_band(self):
        for size, mode, target in (
            (1200,"整章扩写",2000),(1499,"整章扩写",2000),(1500,"局部扩写",2000),
            (1799,"局部扩写",2000),(1800,None,None),(2250,None,None),(2700,None,None),
            (2701,"局部精简",2150),(3000,"局部精简",2150),(3001,"整章精简",2150),
            (3054,"整章精简",2150),(3541,"整章精简",2150),(3081,"整章精简",2150),
            (3141,"整章精简",2150),(3534,"整章精简",2150)):
            with self.subTest(size=size), TemporaryDirectory() as folder:
                p=book(1)
                p["prose_rules"]={"guidance":"正文验收范围 1,800–2,700 字。保持原有视角。"}
                p["chapters"][0]["outline"]="本章1800～2700字。主角还清1800元。"
                mock=Mock(spec=UsageProvider)
                source="雨"*(size-2)+"\n尾声"
                job=dict(state="running",done=0,total=1,project=p["id"],id="c"*32,action="daily_serial")
                log=DiagnosticLog(Path(folder)/"diagnostics.jsonl")
                desk=Desk(None,mock,track_usage=False,serial_length=True,diagnostics=log)
                def complete(**request):
                    self.assertIn(mode,job["message"])
                    task, raw=request["user"].split("\n作品资料：\n",1)
                    data=json.loads(raw)
                    self.assertIn(mode,task)
                    self.assertNotRegex(request["user"],r"只差|1,?800\s*[字–～]|2,?700\s*字|验收区间|上限|下限|anchor")
                    self.assertIn("还清1800元",data["本章大纲"])
                    self.assertEqual(data["目标正文字符"],target)
                    self.assertIn(f"{abs(size-target):,} 字",task)
                    self.assertIn(f"{target:,} 字",task)
                    if mode=="局部扩写":
                        reply={"addition":"云"*(target-size)}
                    elif mode=="局部精简":
                        reply={"patches":[{"paragraph":1,"replacement":"雨"*(target-2)}]}
                    else:
                        self.assertIn('"body"',task)
                        self.assertNotIn('"patches"',task)
                        reply={"body":"风"*target}
                    return json.dumps(reply),"stop",{}
                mock.complete.side_effect=complete
                result, failed=desk._fit_serial_draft(p,"write",1,source,"","mock","最低1800字，最高2700字。",
                                                       job=job, charges=[])
                self.assertFalse(failed)
                self.assertEqual(count(result["body"]),target or size)
                if mode is None:
                    mock.complete.assert_not_called()
                    self.assertEqual(result["body"],source)
                    continue
                mock.complete.assert_called_once()
                row,=log.recent(p["id"])
                self.assertEqual((row["fit_mode"],row["target_words"],row["planned_words"]),
                                 (mode,target,abs(size-target)))
                self.assertEqual(row["result_words"],target)
                self.assertIn("字数通过",log.readable_path.read_text(encoding="utf8"))

    def test_more_than_eight_paragraphs_and_recomputed_delta(self):
        p=book(1)
        mock=Mock(spec=UsageProvider)
        source="\n".join(["花"*50]*10+["雨"*2398,"尾声"])
        replies=[{"body":source},{"patches":[{"paragraph":i,"replacement":"花"*10} for i in range(1,11)]}]
        mock.complete.side_effect=[(json.dumps(x),"stop",{}) for x in replies]
        result,failed=Desk(None,mock,track_usage=False,serial_length=True)._fit_serial_draft(
            p,"write",1,"灯"*3500,"","mock","",job=None,charges=[])
        self.assertFalse(failed)
        self.assertEqual(count(result["body"]),2500)
        self.assertTrue(result["body"].endswith("雨"*2398+"\n尾声"))
        first,second=[r.kwargs["user"] for r in mock.complete.call_args_list]
        self.assertIn("净删减约 1,350 字",first)
        self.assertIn("净删减约 750 字",second)
        self.assertIn("局部精简",second)
