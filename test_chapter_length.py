"""Offline checks at both sides of the length and adjustment boundaries."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

import sys

ROOT = Path(__file__).resolve().parent / "系统源码"
for module_dir in ("启动","核心引擎","模型与网关","剧情与过签门禁","立项与编辑"):
    sys.path.insert(0,str(ROOT/module_dir))
from workbench import novel, chapter, chapter_length_notes, digest
from api_usage import UsageProvider
from diagnostics import DiagnosticLog
from workbench import Desk, count
from book_editor import local_patch_prompt
import chapter_titles
import editorial_profiles as profiles
import plot_integrity as plot
from submission_review import _catalogue_monotony


def book(size):
    p = novel("旧信", "都市", size*2100, 2100, "当面查清旧账。")
    p["chapters"] = [chapter(i, f"来客{i}", "对照旧账，当面追讨。") for i in range(1,size+1)]
    return p


class FitContractTests(TestCase):
    def test_boundary_modes_and_private_band(self):
        for size, mode, target in (
            (1200,"整章扩写",1850),(1499,"整章扩写",1850),(1500,"局部扩写",1850),
            (1799,"局部扩写",1850),(1800,None,None),(2250,None,None),(2700,None,None),
            (2701,"局部精简",2300),(3000,"局部精简",2300),(3001,"整章精简",2300),
            (3054,"整章精简",2300),(3541,"整章精简",2300),(3081,"整章精简",2300),
            (3141,"整章精简",2300),(3534,"整章精简",2300)):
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
        self.assertIn("净删减约 1,200 字",first)
        self.assertIn("净删减约 600 字",second)
        self.assertIn("局部精简",second)


class CapturedRequest(Exception):
    pass


def example():
    p = novel("旧账", "悬疑", 8400, 2100, "当面核对签收时间。")
    p["bible"].update(arc="查明签收时间。", characters="姜禾追查运单。")
    chapters = [chapter(i, f"来客{i}", "查清眼前的旧账，保管收据。") for i in range(1, 4)]
    Desk._commit_step(p, "outline", 3, chapters)
    return p


def proposal(project, body, **overrides):
    value = dict(checks=dict.fromkeys(plot.CHECKS, True), summary="核对运单。", progress="确认时间。",
                 plot_functions=["追查来客"], facts=[], events=[], threads=[], issues=[], preconditions=[],
                 suggested_title="签收的那个人呢？", title_reason="vague", title_ref="B1")
    value.update(overrides)
    return plot.validate(project, 1, body, value)


class ChapterPolicyTests(TestCase):
    story = "姜禾收起记录，向门口的来客追问签收时间。\n来客没有回答，转身带走了运单。"

    def test_review_suggests_once_and_only_commit_renames(self):
        p = example()
        ch = p["chapters"][0]
        user = plot.review_prompt(p, 1, self.story, 4)
        self.assertIn("暂定章名复核", user)
        self.assertIn("title_ref", user)
        receipt = proposal(p, self.story)
        self.assertTrue(receipt["passed"])
        self.assertEqual(ch["title"], "来客1")
        Desk._commit_step(p, "write", 1, {"body":self.story, "plot_audit":receipt})
        self.assertEqual(ch["title"], "签收的那个人呢？")
        self.assertEqual(ch["title_before_review"], "来客1")
        self.assertEqual(ch["body"], self.story)
        self.assertEqual(ch["plot_audit"]["body_hash"], plot.sig(self.story))
        self.assertTrue(plot.current(p, 1))
        self.assertNotIn("暂定章名复核", plot.review_prompt(p, 1, self.story, 4))

    def test_no_unverified_or_duplicate_title(self):
        p = example()
        for bad in ({"suggested_title":"第1章 另有其人"}, {"suggested_title":"来客2"},
                    {"suggested_title":"签收运单上篇"}, {"suggested_title":"保留原标题"},
                    {"suggested_title":"另有其人\n下一行"}, {"title_ref":"B900"},
                    {"title_ref":{}}, {"title_reason":[]}, {"title_reason":""}):
            with self.subTest(bad=bad):
                receipt = proposal(p, self.story, **bad)
                self.assertTrue(receipt["passed"])
                self.assertNotIn("title_advice", receipt)

    def test_manual_or_locked_and_stale_suggestions_are_never_applied(self):
        p = example()
        result = {"body": self.story, "plot_audit":proposal(p, self.story)}
        for changes in ({"title":"作者新名"}, {"title_locked":True}, {"outline_locked":True},
                        {"publication":{"state":"published"}}, {"status":"final"}, {"body":self.story},
                        {"manual_title":True}, {"generated_title":None}):
            with self.subTest(changes=changes):
                project = copy.deepcopy(p)
                ch = project["chapters"][0]
                ch.update(changes)
                self.assertFalse(chapter_titles.apply_after_pass(project, ch, result))
                self.assertNotIn("暂定章名复核", plot.review_prompt(project, 1, self.story, 4))
        ch = p["chapters"][0]
        self.assertFalse(chapter_titles.apply_after_pass(p, ch, result | {"body":self.story+"后记"}))
        self.assertFalse(chapter_titles.apply_after_pass(p, ch, result | {
            "plot_audit":result["plot_audit"] | {"passed":False}}))
        p["chapters"][1]["title"] = "签收的那个人呢？"
        self.assertFalse(chapter_titles.apply_after_pass(p, ch, result))
        chapter_titles.mark_manual(ch)
        self.assertFalse(chapter_titles.eligible(ch))

    def test_catalogue_run_and_ratio_are_advisory(self):
        def catalogue(numbers, length):
            return [{"number": i, "title": "".join(chr(0x4e00+i*8+k) for k in range(7 if i in numbers else 4))}
                    for i in range(1, length+1)]
        self.assertIsNone(_catalogue_monotony(catalogue(range(1, 6), 6)))
        self.assertIn("连续 6 章", _catalogue_monotony(catalogue(range(1, 7), 6))["detail"])
        nums = {1,2,4,5,7,8,10,11,13,14,16}
        self.assertIsNone(_catalogue_monotony(catalogue(nums,20)))
        flag = _catalogue_monotony(catalogue(nums | {17},20))
        self.assertEqual(flag["code"], "title_template_monotony")
        self.assertIn("60.0%", flag["detail"])

    def test_new_targets_and_private_acceptance_band(self):
        self.assertEqual((profiles.SERIAL_CHAPTER_TARGET, profiles.SERIAL_EXPANSION_TARGET,
                          profiles.SERIAL_CHAPTER_FIT_TARGET, profiles.SERIAL_CHAPTER_PLANNING_SIZE),
                         (1650, 1850, 2300, 2100))
        self.assertEqual(profiles.SERIAL_CHAPTER_BAND, (1800, 2700))
        self.assertIn("还清1800元，核对1800字的证词", chapter_length_notes(
            "本章4000字，主角还清1800元，核对1800字的证词。", target=None))
        self.assertEqual(chapter_length_notes("运费在1800–2700元。", target=None), "运费在1800–2700元。")

    def test_style_hint_and_quoted_material_are_separate(self):
        p = example()
        p["prose_rules"] = {"guidance":"章名优先短句。每章2250字。"}
        ch = p["chapters"][0]
        style = chapter_titles.style_context(p, ch)
        self.assertIn("章名优先短句", style["作者章名偏好"])
        self.assertNotIn("2250", str(style))
        self.assertFalse(chapter_titles.eligible(ch | {"body":self.story}))
        self.assertFalse(chapter_titles.eligible(chapter(1,"旧章名","旧稿")))
        with self.assertRaises(plot.AuditError):
            proposal(p, self.story)
        unchanged = proposal(example(), self.story, suggested_title="", title_ref="", title_reason="")
        self.assertTrue(unchanged["passed"])
        self.assertNotIn("title_advice", unchanged)

    def test_writer_requests_do_not_leak_revision_goal(self):
        for mode in ("outline", "fill_outline", "length_replan", "write", "revise", "redraft"):
            with self.subTest(mode=mode):
                p = example()
                ch = p["chapters"][0]
                notes = "本章目标字数 2250 字。合格区间 1800–2700 字。"
                p["prose_rules"] = {"guidance":notes + "保留收据。"}
                ch["outline"] += notes
                if mode in ("revise", "redraft"):
                    ch.update(body=self.story, author_review="修正动作。"+notes, author_review_hash=digest(self.story))
                provider = Mock(spec=UsageProvider)
                library = Mock(spec=["summaries"])
                library.summaries.return_value = []
                desk = Desk(library, provider, serial_length=True, track_usage=False)
                provider.complete.side_effect = CapturedRequest
                with self.assertRaises(CapturedRequest):
                    desk._request_step(p, mode, 1, notes, "", "offline", "")
                provider.complete.assert_called_once()
                user = provider.complete.call_args.kwargs["user"]
                self.assertNotRegex(user, r"2,?250|1,?800|2,?700|None 字")
                if mode == "revise":
                    self.assertNotRegex(user, r"目标正文字符|本章目标字数|1,?650")
                    self.assertIn(self.story.splitlines()[0],user)
                    self.assertIn("不为凑字数",user)
                else:
                    self.assertIn("1650", user)
                if mode == "outline":
                    self.assertIn("七字四加三", user)
                    self.assertNotIn("最多出现 2 次", user)

    def test_ledger_size_is_independent_when_memory_is_requested_inline(self):
        for mode in ("write", "revise"):
            with self.subTest(mode=mode):
                p = example()
                if mode == "revise":
                    p["chapters"][0].update(body=self.story, author_review="修正动作。",
                                            author_review_hash=digest(self.story))
                library = Mock(spec=["summaries"])
                library.summaries.return_value = []
                provider = Mock(spec=UsageProvider)
                desk = Desk(library, provider, plot_checks=False, serial_length=True, track_usage=False)
                provider.complete.side_effect = CapturedRequest
                with self.assertRaises(CapturedRequest):
                    desk._request_step(p, mode, 1, "本章2250字", "", "offline", "")
                user = provider.complete.call_args.kwargs["user"]
                self.assertIn("控制在 1,500 字内，不要把未来计划当作已发生事实", user)
                self.assertNotIn("2250", user)
                if mode == "revise":
                    self.assertNotRegex(user, r"目标正文字符|本章目标字数|1,?650")

    def test_local_patch_keeps_the_quote_and_removes_old_size_goals(self):
        p = example()
        ch = p["chapters"][0]
        quote = "他递上写满2250字的证词。"
        ch["body"] = quote
        p["prose_rules"] = {"guidance":"每章正文目标约 2250 字。"}
        edit = {"local_patch":{"basis":digest(quote),"spans":[
            {"id":"P1","start":0,"end":len(quote),"text":quote}]},
            "audit_findings":[{"reason":"按 2250 字目标修订。查清时间。","quote":quote}]}
        task, context, _, _ = local_patch_prompt(p, ch, edit)
        self.assertEqual(context["审核意见"][0]["quote"], quote)
        self.assertEqual(context["选中段落"][0]["原文"], quote)
        rendered = (task+json.dumps(context,ensure_ascii=False)).replace(quote,"")
        self.assertNotRegex(rendered, r"2250|1650|目标正文字符|本章目标字数|按本章目标")

    def test_story_repair_keeps_original_only_new_draft_has_a_target(self):
        for method in ("patch", "repair", "rebuild"):
            with self.subTest(method=method):
                p = example()
                ch = p["chapters"][0]
                notes = "本章目标 2250 字。单章合格范围1800–2700字。"
                ch["outline"] += notes
                p["prose_rules"] = {"guidance":notes}
                receipt = {"issues":[{"severity":"blocking","reason":"运单的去向矛盾。","fix":"查明来客。"}]}
                desk = Desk(None, Mock(spec=UsageProvider), serial_length=True, track_usage=False)
                desk._plot_json = Mock(side_effect=CapturedRequest)
                args = (None,p,1,{"body":self.story},receipt,"","offline","")
                with self.assertRaises(CapturedRequest):
                    if method == "patch":
                        desk._repair_length_candidate(*args, [], notes=notes)
                    else:
                        desk._repair_chapter_prose(*args, notes, [], None, 0, method=="rebuild", None,
                                                   "", action="write")
                user = desk._plot_json.call_args.args[1]
                self.assertIn(self.story.splitlines()[0],user)
                self.assertNotRegex(user, r"2,?250|1,?800|2,?700|最多净增|None 字")
                if method == "rebuild":
                    self.assertIn("1650",user)
                else:
                    self.assertNotRegex(user, r"目标正文字符|本章目标字数|1,?650")
