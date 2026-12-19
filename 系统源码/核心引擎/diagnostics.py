"""Bounded local diagnostics. Store event metadata and stable codes only."""
from datetime import datetime, timedelta, timezone
from contextlib import ExitStack, closing
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import threading
import traceback
from log_file_lock import append_line, log_file_lock
from secret_redaction import redact_text, redact_payload, redaction_generation


APP_VERSION = "2.0.41"

EVENTS = {
    "app_opened": "软件已启动",
    "auto_patch_settled": "已清理中断任务的自动补丁标记",
    "task_started": "任务已启动",
    "task_resumed": "任务已从断点继续",
    "step_started": "开始处理步骤",
    "step_saved": "步骤已保存",
    "step_failed": "步骤未通过",
    "checkpoint_saved": "章节断点已保存",
    "candidate_reused": "沿用断点中的候选稿",
    "retry_scheduled": "安排自动重试",
    "repair_scheduled": "安排自动修订或复核",
    "expansion_attempt": "已尝试扩充偏短正文",
    "compression_attempt": "已尝试压缩超长正文",
    "split_attempt": "超长候选正在预审分章",
    "split_rejected": "两个场景未达到独立成章要求",
    "split_saved": "两个分章已一起验收保存",
    "oversize_saved": "分章未通过，超长单章已通过剧情验收入库",
    "length_redraft_started": "单章超长，开始按临时提纲重写",
    "length_redraft_saved": "超长重写候选已保存，等待验收",
    "shelf_name_overlap": "书架里有同名人物",
    "outline_length_warning": "精简后章纲仍超出建议篇幅，已保留可用版本",
    "master_outline_length_warning": "总纲丰满扩写未达下限，已保留可用版本",
    "task_finished": "任务已完成",
    "task_paused": "任务已暂停，断点已保存",
    "task_interrupted": "上次任务因程序关闭或重启中断",
    "task_failed": "任务已停止",
    "operation_failed": "界面操作未完成",
    "api_failed": "模型请求失败",
    "api_attempt": "模型请求尝试",
    "provider_fallback": "本步骤切换到用户启用的备用服务",
    "secondary_review": "交给第二模型独立复核",
    "usage_write_failed": "本次 Token 用量记录写入失败",
    "delivery_saved": "本地交付包已校验",
    "delivery_pending": "正文已完成 · 尚有投稿前待办步骤",
    "volume_review_warning": "卷末审读发现待核对线索",
    "delivery_failed": "上传包制作或校验失败",
    "submission_review_started": "开始番茄完本签约预审（前10+中4+末3章，预计 1–3 分钟）",
    "submission_review_finished": "番茄完本签约预审已完成",
    "saved_task": "作品库中已有的任务状态",
}

HTTP_CODES={400:"模型请求参数不被接受",401:"密钥无效或已过期",402:"模型账户余额不足",403:"模型账户无访问权限",
            413:"请求体超过网关限制",524:"反向代理等待上游超时",
            429:"模型服务限速",500:"模型服务暂时故障",502:"模型服务网关异常",
            503:"模型服务暂时不可用",504:"模型服务网关超时"}
REASONS = {
    "region_unsupported":"模型服务不支持当前地区（HTTP 400）",
    "context_limit":"输入上下文超过模型限制（HTTP 400）",
    "endpoint_cooldown":"端点正在冷却或等待恢复探测",
    "request_limit":"达到本任务的 API 请求上限",
    "network":"连接超时、断开或响应流未完成",
    "plan_missing_status":"总纲验收响应缺少结构化状态",
    "plan_patch_invalid":"总纲修复没有提供可应用的章次修改",
    "evidence_invalid":"审核引用缺失或与原文不符",
    "output_shape":"模型响应格式或必要字段不完整",
    "provider_config_error":"当前角色的服务商连接未配置完整",
    "model_access_denied":"当前账号无权访问所选模型（HTTP 403）",
    "length_out_of_range":"正文字数超出设定范围",
    "local_patch_out_of_range":"局改方案超出篇幅，保留合规候选",
    "step_failure":"模型或本地工作步骤未能完成",
    "author_rules":"正文违反已保存的作者规则",
    "plan_review":"总纲验收发现待修订或待核实的问题",
    "ending_review":"完本核对发现待修订或待核实的问题",
    "submission_review":"签约预审发现待修订或待核实的问题",
    "chapter_review":"逐章验收发现需要修订的问题",
    "local_patch_review":"定点修补未通过限定段落复核",
    "shelf_similarity":"立项大纲与书架已有作品高度相似",
    "outline_scope":"章纲超出单章容量",
    "stale_context":"作品、章节顺序或写作依据已变动",
    "missing_prerequisite":"前置章节、章纲或审核尚未就绪",
    "storage":"本地文件或数据库操作失败",
    "interrupted":"上一次任务中断，进度可从已保存断点恢复",
    "content_blocked":"模型触发内容安全过滤或返回空候选",
    "unexpected":"应用内部发生异常",
}
REASONS.update({f"http_{status}":f"{label}（HTTP {status}）" for status,label in HTTP_CODES.items()})
ADVICE = {
    "region_unsupported":"在模型设置中核对供应商支持地区，选择对当前地区开放的服务。",
    "context_limit":"缩小输入窗口，或选用可容纳完整上下文的模型。",
    "http_400":"核对接口协议、模型名称和输出参数。",
    "http_401":"重新保存有效的 API Key，再运行模型连通测试。",
    "http_402":"核对账户额度，或选择有余额的模型服务。",
    "http_403":"请在模型中心更换无权访问的模型，或将其从备用顺序中移除。",
    "model_access_denied":"请在模型中心更换无权访问的模型，或将其从备用顺序中移除。",
    "http_413":"缩小本次窗口，核对反向代理的请求体上限。",
    "http_429":"降低同时运行的任务数，待限流解除后继续。",
    "http_502":"检查代理到上游的连接，稍后从断点继续。",
    "http_524":"检查代理读取超时，缩小本次窗口后继续。",
    "endpoint_cooldown":"等待端点恢复探测，或使用已配置的备用服务。",
    "output_shape":"检查列出的 JSON 字段和类型，重新执行当前审核步骤。",
    "provider_config_error":"到模型中心检查该角色所用服务商的地址、密钥和可用模型。",
    "plan_missing_status":"检查总纲审核响应中 status 字段的值。",
    "author_rules":"核对本章与全书保存的作者规则，再局部修订命中段落。",
    "network":"检查连接和代理的读超时，再从断点继续。",
}
SCHEMA_FIELDS = {"status","summary","progress","checks","facts","threads","preconditions","issues",
                 "reason","evidence","edits","edits.chapter","edits.outline","field","results","amount","from","to",
                 "choices.message.content","choices","grade","quote","chapter","ratings","quote_ref",
                 *("checks."+name for name in ("continuity","knowledge","causality","beats","progression","resolution"))}
EVENT_FIELDS = set("""at version event message project_id task_id step phase operation model from_model to_model
    code chapter done total attempt delay_seconds elapsed_ms source_words result_words min_words max_words excess_words
    target_words planned_words fit_mode edited_paragraphs
    candidate_saved can_resume detail error_type trace http_status advice retry_after_seconds cooldown_seconds
    fields rule trace_id job_id run_id step_id request_id attempt_id action_id display_name
    response_headers_ms first_content_ms stream_ms total_ms error_layer error_code bad_fields
    blockers merged_count status input output cached_input cost_cny pricing_unknown usage_known usage_estimated""".split())

SCHEMA_FIELDS.update({"choices.delta", "choices.delta.content", "choices.finish_reason", "max_tokens",
                      "report", "retention", "pacing_decision", "title", "outline", "json"})
CORRELATION_KEYS = ("trace_id", "job_id", "run_id", "step_id", "request_id", "attempt_id")
TIMING_KEYS = ("response_headers_ms", "first_content_ms", "stream_ms", "total_ms")
ERROR_EVENTS = {name for name in EVENTS if name.endswith("_failed")} | {
    "provider_fallback", "retry_scheduled", "task_interrupted", "saved_task", "split_rejected", "delivery_pending"}


def reason_code(error):
    """Map the transient error text to fixed wording before anything is persisted."""
    message=str(error)
    if re.search(r"HTTP\s+400\b",message,re.I):
        if re.search("当前地区|地区不支持|location is not supported|unsupported_country", message,re.I):
            return "region_unsupported"
        if "context_length_exceeded" in message:
            return "context_limit"
    if isinstance(error, (ConnectionError,TimeoutError)):
        return "network"
    http=re.search(r"HTTP\s+(\d{3})\b",message,re.I)
    if http and int(http[1]) in HTTP_CODES:
        return "http_"+http[1]
    if isinstance(error, OSError):
        return "storage"
    patterns=(
        ("provider_config_error",r"未配置.{0,8}(?:Key|密钥|连接)|(?:服务商|密钥|API ?Key).{0,10}未配置|provider_config_error"),
        ("output_shape",r"Expecting property name|缺少具体依据|正文限制判断无效|阶段检查字段"),
        ("endpoint_cooldown","熔断保护|恢复探测"),
        ("request_limit","请求上限|资金上限|预算上限"), ("plan_missing_status","缺少结构化状态"),
        ("plan_patch_invalid","章次补丁|有效修改项"), ("evidence_invalid","引用不在|缺少.*原文|引用.*重复|证据不足|原文.*不匹配"),
        ("outline_scope","章纲超出单章容量"), ("local_patch_review","定点修补未通过限定段落复核"),
        ("length_out_of_range",r"字数|超长|过短|返回\s*[\d,]+\s*字|压缩后还有\s*[\d,]+\s*字|目标区间\s*[\d,]"), ("author_rules","禁用词|硬性规则|正文限制"),
        ("output_shape",r"JSON|格式不完整|格式无效|未返回|无法读取的响应|缺少有效的|数组无效|字段.*无效|字段.*完整|未写完|没写完|不是可用|剧情功能标签|缺少逐项结果|重复编号"),
        ("submission_review","签约预审"), ("ending_review","完结验收|完结核对|核心承诺尚未"),
        ("plan_review","总纲交叉验收|总纲.*待修订"), ("chapter_review","剧情验收仍有问题|逐章验收"),
        ("stale_context","已变动|已经更新|另一个窗口修改|章节顺序已改变|依据.*改动"),
        ("content_blocked","缺少候选内容|内容安全策略|安全策略"),
        ("network","超时|连接.*失败|连接.*中断|响应流|数据流中断|限速"),
        ("missing_prerequisite","前置|没有待|先写完|缺少章纲|尚未通过|没有.*正文"),
        ("storage","数据库|文件.*权限|磁盘空间|database|disk I/O"),
    )
    return next((code for code,pattern in patterns if re.search(pattern,message,re.I)),None)


def _symbol(value, *, action=False):
    # Only action slots accept localized names. Keep codes, IDs and model names ASCII.
    if action and isinstance(value, str) and not value.isascii():
        return action_identity(value)[0] or None
    return value if (isinstance(value,str) and re.fullmatch(r"[a-zA-Z0-9_\-.:/>]{1,120}",value)
                     and redact_detail(value)==value) else None


def sanitize_fields(values):
    if not isinstance(values, (list, tuple)):
        return []
    return list(dict.fromkeys(field for field in values if isinstance(field, str) and field in SCHEMA_FIELDS))


def error_metadata(error, code=None):
    """Keep legacy reason codes separate from transport / contract / business failures."""
    reason = code or reason_code(error) or "step_failure"
    layer = getattr(error, "error_layer", None)
    symbol = _symbol(getattr(error, "error_code", None))
    if layer not in ("transport", "http", "stream", "response", "gateway") or not symbol:
        symbol = reason
        if reason.startswith("http_") or reason in {"context_limit", "region_unsupported", "model_access_denied"}:
            layer = "http"
        elif reason == "network":
            layer = "transport"
        elif reason in {"output_shape", "plan_missing_status", "plan_patch_invalid", "evidence_invalid"}:
            layer = "validation"
        elif reason in {"request_limit", "endpoint_cooldown", "content_blocked"}:
            layer = "gateway"
        elif reason in {"storage", "unexpected"}:
            layer = "local"
        else:
            layer = "workflow"
    result = {"error_layer": layer, "error_code": symbol}
    fields = sanitize_fields(getattr(error, "bad_fields", None))
    if reason in {"output_shape", "plan_missing_status"}:
        fields += re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", str(error))
        if reason == "plan_missing_status":
            fields.append("status")
    if paths := sanitize_fields(fields):
        result["bad_fields"] = paths
    return result


def _blockers(values):
    if not isinstance(values, list):
        return []
    return [{"rule_id": item["rule_id"], "chapters": sorted({n for n in item["chapters"]
            if type(n) is int and n > 0})} for item in values if isinstance(item, dict)
            and _symbol(item.get("rule_id")) and isinstance(item.get("chapters"), list)]


def redact_detail(detail):
    return " ".join(redact_text(detail).splitlines()).strip()


def _id(value):
    return value if isinstance(value,str) and re.fullmatch(r"[0-9a-f]{32}",value) else None


def _frames(error):
    return [{"file":name,"line":frame.lineno,"function":_symbol(frame.name) or "(module)"}
            for frame in traceback.extract_tb(error.__traceback__)[-8:]
            if (name:=Path(frame.filename).name) in {
                "workbench.py","desktop_v2.py","native_services.py","sqlite_library.py","api_usage.py",
                "plot_integrity.py","narrative_gate.py","submission_review.py","book_editor.py","delivery_v2.py"}]


def _event_time(at):
    try:
        stamp = datetime.fromisoformat(at) if isinstance(at, str) else None
        if stamp is not None and stamp.utcoffset() is not None:
            return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _event_ts(at):
    # One UTC scale for offset and fractional ISO times. Undated records sort last.
    stamp = _event_time(at)
    return (stamp - _EPOCH) // timedelta(microseconds=1) if stamp else -1


def event_order(row):
    """Match the index when synthetic checkpoints are added by the desktop."""
    return _event_ts(row.get("at")), row.get("seq", 0)


def history_cursor(events):
    """before_seq resolves this row to (event_ts, seq). Skip synthetic rows."""
    return next((row["seq"] for row in reversed(events) if "seq" in row), None)


def event_row(event, *, project_id=None, task_id=None, step=None, chapter=None, phase=None, operation=None,
              done=None, total=None, attempt=None, delay_seconds=None, elapsed_ms=None, code=None, error=None,
              detail=None, source_words=None, result_words=None, min_words=None, max_words=None, excess_words=None,
              target_words=None, planned_words=None, fit_mode=None, edited_paragraphs=None,
              candidate_saved=None, can_resume=None, model=None, from_model=None, to_model=None,
              at=None, include_trace=False, cooldown_seconds=None, blockers=None,
              action_id=None, display_name=None, trace_id=None, job_id=None, run_id=None, step_id=None,
              request_id=None, attempt_id=None, error_layer=None, error_code=None, bad_fields=None,
              response_headers_ms=None, first_content_ms=None, stream_ms=None, total_ms=None):
    code=code if code in REASONS else reason_code(error) if error is not None else None
    supplied = _event_time(at)
    timestamp = supplied or datetime.now(timezone.utc)
    precision = "microseconds" if supplied and supplied.microsecond % 1000 else "milliseconds"
    msg = EVENTS[event] + (" · " + REASONS[code] if code else "")
    if event in {"compression_attempt","expansion_attempt"} and phase=="length_fit" and detail:
        msg = EVENTS[event]  # Keep the operation title stable. Code and detail carry the attempt outcome.
    if event=="oversize_saved" and step in {"revise","redraft"}:
        msg="超长改稿已通过剧情验收入库"
    if _symbol(from_model) and _symbol(to_model):
        msg += f"（{from_model} → {to_model}）"
    elif _symbol(model):
        msg += f"（{model}）"
    row={"at": timestamp.isoformat(timespec=precision),
         "version":APP_VERSION,"event":event,"message":msg}
    http = re.search(r"HTTP\s+(\d{3})\b", str(error or REASONS.get(code,"")), re.I)
    if http and int(http[1]) in HTTP_CODES:
        row["http_status"] = int(http[1])
    if code in ADVICE:
        row["advice"] = ADVICE[code]
    retry_after = getattr(error,"retry_after",None)
    if isinstance(retry_after,(float,int)) and 0 <= retry_after < 2**31:
        import math
        row["retry_after_seconds"] = math.ceil(retry_after)
    if type(cooldown_seconds) is int and cooldown_seconds > 0:
        row["cooldown_seconds"] = cooldown_seconds
    if error or code or event.endswith("_failed"):
        row.update(error_metadata(error, code))
    if _symbol(error_layer) and _symbol(error_code):
        row.update(error_layer=error_layer, error_code=error_code)
    if fields := sanitize_fields(bad_fields) or row.get("bad_fields"):
        row["bad_fields"] = row["fields"] = fields
    if event == "delivery_pending" and (items := _blockers(blockers)):
        row["blockers"] = items
    if code == "author_rules":
        if "含禁用词" in str(error):
            terms = re.findall(r"「([\u3400-\u9fff]{1,16})」", str(error).partition("含禁用词")[2])[:6]
            row["rule"] = "作者禁用词" + (" · "+"、".join(terms) if terms else "")
        elif "视角" in str(error):
            row["rule"] = "作者视角规则"
    for key,value in (("project_id",project_id),("task_id",task_id)):
        if _id(value):
            row[key]=value
    for key, value in zip(CORRELATION_KEYS, (trace_id, job_id or task_id, run_id, step_id, request_id, attempt_id)):
        if _symbol(value):
            row[key] = value
    for key, value in zip(TIMING_KEYS, (response_headers_ms, first_content_ms, stream_ms, total_ms)):
        if type(value) is int and value >= 0:
            row[key] = value
        elif value is None and type(total_ms) is int:
            row[key] = None
    # A workflow step and its nested AI action can be different (e.g. write → 剧情验收).
    action, label = action_identity(action_id or step or operation)
    if action:
        row.update(action_id=action, display_name=_action_label(display_name) or label)
    for key,value in (("step",step),("phase",phase),("operation",operation),("code",code),
                      ("model",model),("from_model",from_model),("to_model",to_model)):
        if symbol := _symbol(value, action=key in ("step","operation")):
            row[key]=symbol
    for key,value in (("chapter",chapter),("done",done),("total",total),("attempt",attempt),
                      ("delay_seconds",delay_seconds),("elapsed_ms",elapsed_ms),("source_words",source_words),
                      ("result_words",result_words),("min_words",min_words),("max_words",max_words),
                      ("target_words",target_words),("planned_words",planned_words),
                      ("edited_paragraphs",edited_paragraphs),("excess_words",excess_words)):
        if type(value) is int and value>=0:
            row[key]=value
    if fit_mode in ("局部扩写","局部精简","整章扩写","整章精简"):
        row["fit_mode"]=fit_mode
    for key,value in (("candidate_saved",candidate_saved),("can_resume",can_resume)):
        if type(value) is bool:
            row[key]=value
    raw_detail_src = detail if isinstance(detail, str) and detail.strip() else None
    if raw_detail_src is not None:
        raw_detail = redact_detail(raw_detail_src)
        if raw_detail:
            row["detail"] = raw_detail[:600 if event=="split_rejected" else 120]
    if isinstance(error,Exception) and include_trace:
        row["error_type"]=_symbol(type(error).__name__) or "Exception"
        if frames:=_frames(error):
            row["trace"]=frames
    return redact_payload(row)


READABLE_EVENTS = {
    "task_started", "task_resumed", "task_paused", "step_saved", "provider_fallback", "api_failed",
    "expansion_attempt", "compression_attempt", "repair_scheduled", "step_failed", "task_failed",
    "task_interrupted", "task_finished", "split_rejected", "split_saved", "oversize_saved",
    "delivery_saved", "delivery_pending", "delivery_failed",
    "volume_review_warning",
    "length_redraft_started", "length_redraft_saved", "shelf_name_overlap", "outline_length_warning",
    "submission_review_started", "submission_review_finished",
}


STEP_LABELS = {
    "shelf_plan": "立项书架核对", "shelf_replan": "重写相似大纲",
    "outline": "分章章纲", "fill_outline": "补齐章纲", "redraft_outline": "重拟章纲",
    "master_outline": "全书总纲", "complete_master": "完善总纲", "bible": "故事资料",
    "plan_audit": "总纲交叉验收", "opening_check": "开篇盲测",
    "serial_stage_review": "连载阶段检查",
    "short_story_review": "短故事整篇审核",
    "ending_audit": "完本终审核对", "submission_audit": "番茄完本签约预审",
    "submission_preflight": "投稿前本地体检", "write": "正文初稿", "redraft": "重写正文",
    "review": "优化审阅", "revise": "优化改稿", "plot_recheck": "前后衔接复核",
    "polish": "润色", "compress": "超长脱水压缩", "refresh": "剧情档案刷新",
    "macro_submission_scan": "骨架扫描", "macro_submission_confirm": "骨架确认",
    "full_submission_scan": "全书通读", "full_submission_finish": "通读评分汇总",
    "cast_scan": "人物卡扫描",
}

ACTION_LABELS = {
    **STEP_LABELS,
    "chapter_acceptance": "剧情验收", "continuity_recheck": "前后衔接复核", "stage_review": "连载阶段检查",
    "interactive": "交互调用", "connection": "连接测试", "independent_review": "独立复审",
    "wizard": "向导或创作工具", "revision_assistant": "修订助手", "inspiration": "灵感生成",
    "book_proposal": "开书方案", "framework_chat": "框架对话", "opening_blind": "开篇盲测",
    "opening_assessment": "开篇评估", "opening_first_three": "前3章开篇评估",
    "opening_first_ten": "前10章开篇评估", "opening_missing_scores": "开篇缺项评分复核",
    "opening_quote_check": "开篇盲测引文复核", "submission_check": "番茄完本签约预审",
    "submission_missing_scores": "完本签约预审缺项评分复核", "full_review": "全书通读",
    "ending_check": "完结核对", "oversize_compression": "超长压缩", "retitle": "重取章名",
    "plot_repair": "剧情修订", "local_rewrite": "局部改稿", "expand_body": "补足正文",
    "adjust_body": "调整正文", "internal_recheck": "内部审稿修订复核", "ideation": "对话构思",
    "profile_calibration": "导入画像校准", "rewrite_title": "重写独立章名", "locate_quote": "定位评估原文",
    "short_story_proposal": "短故事智能补全立项", "inspiration_launch": "AI 灵感直开",
    "revision_plan": "修订助手补拟方案", "revision_volumes": "修订助手补齐分卷",
    "short_story_card": "短故事建书卡AI生成", "book_card_polish": "建书卡AI润色",
    "chat_proposal": "对话立项书", "shorten_outline": "精简开篇章纲", "reverse_outline": "逆向续写建档",
    "signing_review": "2万字申签预审", "debut_review": "首秀读完率预审", "adapt": "作品分析",
    "continuity_check": "连续性检查", "length_replan": "字数修复临时提纲", "delivery": "交付检查",
    "autobook": "自动成书", "plan_only": "仅规划", "daily_serial": "连载续写",
    "finish_work": "完本收尾", "batch_write": "批量写作", "edit_book": "全书修订",
    "opening_reader_test": "前三章读者盲测", "project_editor": "作品内 AI 编辑",
    "fanqie_card_polish": "番茄建书卡AI润色", "short_story_launch": "一键短故事立项",
}
ACTION_IDS = {label: key for key, label in ACTION_LABELS.items()}
ACTION_IDS["5章章纲"]="outline"
ACTION_IDS.update(plot_recheck="continuity_recheck", serial_stage_review="stage_review",
                  serial_pacing_review="stage_review")


def _action_label(value):
    if (isinstance(value, str) and re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9 _·（）\-]{1,48}", value)
            and redact_detail(value) == value):
        return value


def action_identity(action):
    if not isinstance(action, str) or not action:
        return "", ""
    key = ACTION_IDS.get(action) or _symbol(action)
    if key:
        return key, ACTION_LABELS.get(key, action)
    if _action_label(action) and re.search(r"[\u3400-\u9fff]", action):
        return "action_" + sha256(action.encode()).hexdigest()[:16], action
    return "", ""


def human_step_title(row, *, completed=True):
    step = str(row.get("step") or "")
    ch = row.get("chapter")
    ch_prefix = f"第 {ch} 章" if isinstance(ch, int) and ch > 0 else ""
    if completed:
        by_step = {
            "write": f"{ch_prefix}初稿已完成" if ch_prefix else "章节初稿已完成",
            "redraft": f"{ch_prefix}重写稿已完成" if ch_prefix else "章节重写已完成",
            "review": f"{ch_prefix}优化审阅已完成" if ch_prefix else "单章优化审阅已完成",
            "revise": f"{ch_prefix}优化改稿已保存" if ch_prefix else "章节优化改稿已保存",
            "plot_recheck": f"{ch_prefix}前后衔接复核已通过" if ch_prefix else "前后衔接复核已通过",
            "fill_outline": f"{ch_prefix}章纲已补齐" if ch_prefix else "章纲已补齐",
            "redraft_outline": f"{ch_prefix}章纲已重拟" if ch_prefix else "章纲已重拟",
            "outline": row.get("detail") or "分章章纲已生成",
            "master_outline": "全书总纲已生成",
            "complete_master": "总纲与分卷已完善",
            "bible": "全书设定档案已生成",
            "plan_audit": "总纲交叉验收已完成",
            "opening_check": "开篇盲测已完成",
            "submission_preflight": "投稿前本地体检已完成",
            "ending_audit": "完本终审核对已完成",
            "submission_audit": "番茄完本签约预审已完成",
            "macro_submission_scan": "全书骨架扫描已完成",
            "macro_submission_confirm": "跨章原文复核已完成",
            "full_submission_scan": f"全书通读批次（第 {ch} 章起）已完成" if ch_prefix else "全书通读批次已完成",
            "full_submission_finish": "全书通读评分汇总已完成",
        }
        if step in by_step:
            return by_step[step]
        if ch_prefix:
            label = STEP_LABELS.get(step, "步骤")
            return f"{ch_prefix}{label}已完成"
        return f"{STEP_LABELS.get(step, '步骤')}已完成"
    label = STEP_LABELS.get(step, step or "步骤")
    return f"{ch_prefix} · {label}" if ch_prefix else label


def _format_readable_line(row):
    try:
        ts = datetime.fromisoformat(row["at"]).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (KeyError, ValueError, OSError):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ev = row.get("event", "")
    icon = {"step_saved": "✅", "split_saved": "✅", "task_finished": "🎉", "delivery_saved": "📦",
            "delivery_pending": "📌", "volume_review_warning": "⚠️", "submission_review_started": "🔍", "submission_review_finished": "✅",
            "provider_fallback": "⚠️", "expansion_attempt": "⚠️", "compression_attempt": "⚠️", "repair_scheduled": "⚠️",
            "split_rejected": "⚠️", "oversize_saved": "⚠️", "outline_length_warning": "⚠️",
            "length_redraft_started": "⚠️", "length_redraft_saved": "✍️",
            "task_interrupted": "⏸️", "task_paused": "⏸️", "task_started": "🚀", "task_resumed": "🚀"}.get(ev, "🛑")
    if ev == "step_saved":
        body_text = human_step_title(row, completed=True)
    else:
        if row.get("display_name") and ev in {"api_failed", "provider_fallback", "secondary_review"}:
            scope = (f"第{row['chapter']}章 " if row.get("chapter") else "") + f"【{row['display_name']}】"
        elif row.get("chapter"):
            scope = f"第{row['chapter']}章 "
        elif row.get("step") in STEP_LABELS:
            scope = f"【{STEP_LABELS[row['step']]}】"
        else:
            scope = ""
        body_text = f"{scope}{row.get('message', ev)}"
    words = f" ({row['result_words']}字)" if row.get("result_words") else ""
    if row.get("fit_mode") and all(k in row for k in ("attempt","target_words","planned_words","source_words")):
        verb = "补写" if ev == "expansion_attempt" else "删减"
        words = (f" · {row['fit_mode']} 第{row['attempt']}轮 · 原稿 {row['source_words']:,} 字"
                 f" · 目标 {row['target_words']:,} 字 · 预计{verb} {row['planned_words']:,} 字")
        if "result_words" in row:
            diff = row['result_words'] - row['source_words']
            words += f" · 结果 {row['result_words']:,} 字 · 实际{'增加' if diff>=0 else '减少'} {abs(diff):,} 字"
        if "edited_paragraphs" in row:
            words += f" · 调整 {row['edited_paragraphs']} 段"
        words += " · 本轮未通过" if row.get("code") else " · 字数通过"
    model_tag = f" @{row['model']}" if row.get("model") else ""
    secs = f" [{row['elapsed_ms'] // 1000}s]" if row.get("elapsed_ms") else ""
    detail = f" — {row['detail']}" if row.get("detail") and row.get("detail") != body_text else ""
    extra = [row.get("rule"), "、".join(row.get("fields", [])), row.get("advice")]
    if ev == "delivery_pending" and row.get("task_id"):
        extra.append("任务 " + row["task_id"])
    for item in row.get("blockers", ()):
        extra.append(item["rule_id"] + (" 第" + "、".join(map(str, item["chapters"])) + "章" if item["chapters"] else ""))
    if "retry_after_seconds" in row:
        extra.append(f"服务端建议等待 {row['retry_after_seconds']} 秒")
    if "cooldown_seconds" in row:
        extra.append(f"模型入池冷却 {row['cooldown_seconds']} 秒")
    hint = " · ".join(filter(None,extra))
    return f"[{ts}] {icon} {body_text}{words}{model_tag}{secs}{detail}" + (f" · {hint}" if hint else "") + "\n"


def _decode_event(line):
    try:
        row = json.loads(line)
    except (ValueError, UnicodeError, RecursionError):
        return None
    if (not isinstance(row, dict) or not isinstance(row.get("event"), str) or row["event"] not in EVENTS
            or not isinstance(row.get("at"), str) or not isinstance(row.get("message"), str)):
        return None
    row = redact_payload({k: v for k, v in row.items() if k in EVENT_FIELDS})
    if isinstance(row.get("code"), str) and row["code"] in ADVICE:
        row.setdefault("advice", ADVICE[row["code"]])
    if "bad_fields" in row:
        row["bad_fields"] = sanitize_fields(row["bad_fields"])
    if "blockers" in row:
        row["blockers"] = _blockers(row["blockers"])
    return row


def _attempt_row(usage, *, live=False):
    """A read-only projection. Never feed this table into budget recovery or totals."""
    if not isinstance(usage, dict) or usage.get("status") not in ("failed", "cancelled", "response_received"):
        return None
    at = usage.get("at")
    stamp = _event_time(at)
    if live and usage.get("request_id") and stamp and at == stamp.isoformat(timespec="seconds"):
        # The meter writes whole seconds. Bound its live callback time by that
        # second even when the ledger write crosses a second boundary.
        now = datetime.now(timezone.utc)
        at = max(stamp, min(now, stamp.replace(microsecond=999000))).isoformat(timespec="milliseconds")
    row = event_row("api_attempt", at=at, task_id=usage.get("task"),
                    project_id=usage.get("project") or usage.get("project_id"),
                    step=usage.get("action"), model=usage.get("model"),
                    **{k: usage[k] for k in (*CORRELATION_KEYS, *TIMING_KEYS, "action_id", "display_name",
                         "error_layer", "error_code", "bad_fields") if k in usage},
                    code=_symbol(usage.get("code")))
    if stamp is None:
        row["at"] = ""  # Never substitute the time of a ledger backfill.
    row["status"] = usage["status"]
    for field in ("input", "output", "cached_input", "cost_cny", "pricing_unknown", "usage_known", "usage_estimated"):
        if type(usage.get(field)) in (int, float, bool) and 0 <= usage[field] < float("inf"):
            row[field] = usage[field]
    return row


_SCHEMA = """
    CREATE TABLE IF NOT EXISTS sources (
        identity TEXT PRIMARY KEY, size INTEGER, modified INTEGER, position INTEGER, anchor BLOB
    );
    CREATE TABLE IF NOT EXISTS events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, project_id TEXT, job_id TEXT,
        trace_id TEXT, step_id TEXT, attempt_id TEXT, event TEXT NOT NULL,
        exceptional INTEGER NOT NULL, payload TEXT NOT NULL, event_ts INTEGER NOT NULL DEFAULT -1
    );
    CREATE INDEX IF NOT EXISTS project_seq ON events(project_id,seq);
    CREATE INDEX IF NOT EXISTS job_seq ON events(job_id,seq);
    CREATE INDEX IF NOT EXISTS trace_seq ON events(trace_id,seq);
    CREATE INDEX IF NOT EXISTS source_events ON events(source);
    CREATE INDEX IF NOT EXISTS project_errors ON events(project_id,seq) WHERE exceptional=1;
    CREATE INDEX IF NOT EXISTS recent_errors ON events(seq) WHERE exceptional=1;
    CREATE UNIQUE INDEX IF NOT EXISTS one_attempt ON events(attempt_id) WHERE event='api_attempt';
    CREATE INDEX IF NOT EXISTS event_time ON events(event_ts,seq);
    CREATE INDEX IF NOT EXISTS project_time ON events(project_id,event_ts,seq);
    CREATE INDEX IF NOT EXISTS job_time ON events(job_id,event_ts,seq);
    CREATE INDEX IF NOT EXISTS trace_time ON events(trace_id,event_ts,seq);
    CREATE INDEX IF NOT EXISTS project_error_time ON events(project_id,event_ts,seq) WHERE exceptional=1;
    CREATE INDEX IF NOT EXISTS error_time ON events(event_ts,seq) WHERE exceptional=1;
    PRAGMA user_version=2;
"""
_INDEX_ERRORS = (OSError, sqlite3.Error, UnicodeError, ValueError, OverflowError, RecursionError)


def _index_event(db, row, source=None):
    def text(key):
        return row.get(key) if isinstance(row.get(key), str) else None
    db.execute("""INSERT OR IGNORE INTO events
        (source,project_id,job_id,trace_id,step_id,attempt_id,event,exceptional,payload,event_ts)
        VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (source, text("project_id"), text("job_id") or text("task_id"), text("trace_id"),
         text("step_id"), text("attempt_id"), row["event"], int(row["event"] in ERROR_EVENTS),
         json.dumps(row, ensure_ascii=False, separators=(",", ":")), _event_ts(text("at"))))


def _anchor(handle, position):
    # Validate the append boundary on growth, including truncate-and-rewrite on the same inode.
    handle.seek(max(0, position - 128))
    return sha256(handle.read(min(128, position))).digest()


def _copy_page(page):
    """The bridge may sort or augment this snapshot. Most log fields are immutable scalars."""
    rows = []
    for event in page["events"]:
        row = event.copy()
        for key, value in event.items():
            if type(value) in (list, dict):
                row[key] = deepcopy(value)
        rows.append(row)
    return dict(page, events=rows)


class DiagnosticLog:
    def __init__(self, path, max_bytes=1024*1024, archives=2):
        self.path=Path(path)
        self.readable_path=self.path.with_name("运行日志-人话版.log")
        self.max_bytes=max_bytes
        self.archives=archives
        self.index_path = self.path.with_name(self.path.stem + "_index.sqlite3")
        self._checkpoint_lock = threading.Lock()
        self._checkpoints = {}
        self._pages = {}
        self._page_lock = threading.Lock()
        self._files = [self._archive_path(n) for n in range(archives, 0, -1)] + [self.path]

    def _stamp(self):
        # Other desktop/web processes may append, rotate or rebuild the index.
        # Also invalidate when new credentials become known to the redactor.
        stamp = [redaction_generation()]
        for path in (*self._files, self.index_path):
            try:
                stat = path.stat()
                stamp.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
            except FileNotFoundError:
                stamp.append(None)
        return stamp

    def _sync_file(self, db, path, usage=False):
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None
        # A rename to .1 / .2 must not re-import the same lines. Birth time also
        # distinguishes recycled Windows file IDs. Offsets commit with the rows.
        identity = f"{'usage' if usage else 'log'}:{stat.st_dev}:{stat.st_ino}:{getattr(stat, 'st_birthtime_ns', 0)}"
        previous = db.execute("SELECT size,modified,position,anchor FROM sources WHERE identity=?",
                              (identity,)).fetchone()
        if previous and previous[:2] == (stat.st_size, stat.st_mtime_ns):
            return identity
        with path.open("rb") as stream:
            position = 0
            if previous:
                size, _, offset, digest = previous
                if stat.st_size > size and _anchor(stream, offset) == digest:
                    position = offset
                else:
                    db.execute("DELETE FROM events WHERE source=?", (identity,))
            stream.seek(position)
            while position < stat.st_size:
                line = stream.readline(stat.st_size - position)
                if not line:
                    break
                if usage:
                    try:
                        row = _attempt_row(json.loads(line))
                    except (ValueError, TypeError, RecursionError):
                        row = None
                else:
                    row = _decode_event(line)
                if row:
                    _index_event(db, row, identity)
                elif not line.endswith(b"\n"):
                    # A torn last line may be completed by another process later.
                    break
                position += len(line)
            db.execute("INSERT OR REPLACE INTO sources VALUES (?,?,?,?,?)",
                       (identity, stat.st_size, stat.st_mtime_ns, position, _anchor(stream, position)))
        return identity

    def _sync(self, db, *, include_usage=False):
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "COMMIT;")
        elif version == 1:
            # Retired exceptions may exist only in this index. Keep their seq
            # and the file offsets together while adding the time key once.
            db.create_function("payload_time", 1, lambda data: _event_ts(json.loads(data).get("at")))
            db.executescript("""
                BEGIN IMMEDIATE;
                ALTER TABLE events ADD COLUMN event_ts INTEGER NOT NULL DEFAULT -1;
                UPDATE events SET event_ts=payload_time(payload);
            """ + _SCHEMA + "COMMIT;")
        live = {self._sync_file(db, path) for path in self._files}
        if include_usage:
            # Read only on incident drill-down, including after an index rebuild.
            # No settle_usage, receipts, renames, or accounting writes.
            ledger = self.path.parent.parent / "settings" / "api-usage.jsonl"
            if self.path.parent.name == "diagnostics" and self.path.name == "diagnostics.jsonl":
                segments = sorted(p for p in ledger.parent.glob(ledger.name + ".*")
                                  if p.suffix in (".archive", ".pending"))
                for path in [*segments, ledger]:
                    live.add(self._sync_file(db, path, usage=True))
        for (source,) in db.execute("SELECT identity FROM sources").fetchall():
            if source in live or (source.startswith("usage:") and not include_usage):
                continue
            db.execute("DELETE FROM events WHERE source=? AND exceptional=0 AND event!='api_attempt'", (source,))
            db.execute("UPDATE events SET source=NULL WHERE source=?", (source,))
            db.execute("DELETE FROM sources WHERE identity=?", (source,))

    @staticmethod
    def _trim(db):
        # Ordinary events expire with their source file. Preserve the latest
        # 50,000 retired exceptions and attempts irrespective of checkpoint volume.
        high = db.execute("SELECT max(seq) FROM events").fetchone()[0] or 0
        if high > 50000 and high % 256 == 0:
            db.execute("""DELETE FROM events WHERE source IS NULL AND (event_ts,seq)<=(
                SELECT event_ts,seq FROM events WHERE source IS NULL
                ORDER BY event_ts DESC,seq DESC LIMIT 1 OFFSET 50000)""")

    def _update_index(self, attempt=None):
        try:
            with closing(sqlite3.connect(self.index_path, timeout=.2)) as db, db:
                self._sync(db)
                if attempt:
                    _index_event(db, attempt)
                self._trim(db)
        except _INDEX_ERRORS:
            # The JSONL append is authoritative. A later query catches up.
            pass

    def record_attempt(self, usage):
        try:
            with log_file_lock(self.path):
                self._update_index(_attempt_row(usage, live=True))
        except _INDEX_ERRORS:
            pass

    def _archive_path(self, n):
        return self.path.with_name(self.path.name+f".{n}")

    def _append(self,path,payload,archives,archive_path):
        if path.exists() and path.stat().st_size+len(payload)>self.max_bytes:
            try:
                for n in range(archives,1,-1):
                    older = archive_path(n-1)
                    if older.is_file():
                        older.replace(archive_path(n))
                if archives:
                    path.replace(archive_path(1))
                else:
                    path.unlink()
            except PermissionError:
                # A viewer can allow appends but prevent renames. Retry rotation next time.
                pass
        append_line(path,payload)

    def record(self, event, **metadata):
        row=event_row(event,**metadata)
        job = row.get("job_id")
        with self._checkpoint_lock:
            if job:
                current = self._checkpoints.get(job)
                if event == "checkpoint_saved" and not row.get("code"):
                    key = (row.get("step_id") or row.get("step"), row.get("phase"),
                           row.get("chapter"), row.get("run_id"))
                    if current and current[0] == key:
                        row["merged_count"] = (current[1] or {}).get("merged_count", 0) + 1
                        self._checkpoints[job] = (key, row)
                        return
                    self._flush_checkpoint(job)
                    self._checkpoints[job] = (key, None)
                    if len(self._checkpoints) > 256:
                        self._flush_checkpoint(next(iter(self._checkpoints)))
                elif event in ERROR_EVENTS or event.startswith(("step_", "task_")) or event == "checkpoint_saved":
                    self._flush_checkpoint(job)
            self._write(row)

    def _flush_checkpoint(self, job):
        _, last = self._checkpoints.pop(job, (None, None))
        if last:
            self._write(last)

    def _write(self, row):
        event = row["event"]
        payload=(json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n").encode("utf-8")
        try:
            with log_file_lock(self.path):
                if (self.path.exists() and self.path.stat().st_size + len(payload) > self.max_bytes
                        and not self.index_path.exists()):
                    # The very first new event can rotate away a pre-upgrade archive.
                    self._update_index()
                self._append(self.path,payload,self.archives,self._archive_path)
                self._update_index()
                if event in READABLE_EVENTS:
                    line = _format_readable_line(row).encode("utf-8")
                    self._append(self.readable_path,line,3,lambda n:self.readable_path.with_suffix(f".{n}.log"))
        except OSError:
            # Diagnostics must not interrupt generation or overwrite a saved result.
            return

    @staticmethod
    def _tail_lines(path: Path, max_bytes: int):
        size = path.stat().st_size
        if size <= max_bytes:
            return path.read_bytes().splitlines(), True
        with path.open("rb") as f:
            f.seek(size - max_bytes)
            chunk = f.read(max_bytes)
        lines = chunk.splitlines()
        # Drop potentially truncated first line when seeking mid-file
        return (lines[1:] if len(lines) > 1 else lines), False

    @staticmethod
    def _older_lines(path, tail_size):
        """Walk preceding complete records backwards, without loading a legacy log into memory."""
        with path.open("rb") as handle:
            handle.seek(0, 2)
            end = max(0, handle.tell() - tail_size)
            handle.seek(end)
            partial = handle.readline(tail_size)
            while end:
                start = max(0, end - 65536)
                handle.seek(start)
                chunk = handle.read(end-start) + partial
                records = chunk.split(b"\n")
                partial = records[0][-tail_size:]
                for line in reversed(records[1:]):
                    if line:
                        yield line
                end = start
            if partial:
                yield partial

    def recent(self, pid=None, limit=100, *, skip_events=None, after_seq=None, errors_only=False, job_id=None):
        return self.query(pid, limit, skip_events=skip_events, after_seq=after_seq,
                          errors_only=errors_only, job_id=job_id)["events"]

    def query(self, pid=None, limit=100, *, after_seq=None, before_seq=None,
              errors_only=False, job_id=None, trace_id=None, step_id=None, skip_events=None):
        filters = {"project_id": pid, "job_id": job_id, "trace_id": trace_id, "step_id": step_id}
        skip = set(skip_events or ())
        cacheable = not (trace_id or job_id or step_id) and before_seq is None and limit <= 200
        page_key = (pid, limit, after_seq, errors_only, frozenset(skip))
        try:
            if cacheable:
                with self._page_lock:
                    cached = self._pages.get(page_key)
                if cached and cached[0] == self._stamp():
                    return _copy_page(cached[1])
            if not self.path.parent.exists():
                return {"events": [], "next_seq": 0, "next_cursor": None, "has_more": False}
            with log_file_lock(self.path), closing(sqlite3.connect(self.index_path, timeout=.2)) as db, db:
                self._sync(db, include_usage=bool(trace_id or job_id))
                high = db.execute("SELECT max(seq) FROM events").fetchone()[0] or 0
                reset = after_seq is not None and after_seq > high
                forward = after_seq is not None and not reset
                where, args = [], []
                for key, value in filters.items():
                    if value is not None:
                        where.append(key + "=?")
                        args.append(value)
                if errors_only:
                    where.append("exceptional=1")
                elif not trace_id and not job_id:
                    where.append("source IS NOT NULL AND event!='api_attempt'")
                if skip:
                    where.append("event NOT IN (" + ",".join("?" for _ in skip) + ")")
                    args.extend(skip)
                if forward:
                    where.append("seq>?")
                    args.append(after_seq)
                if before_seq is not None:
                    # History seeks by the last displayed row, even when an older
                    # attempt acquired a larger seq during the first drill-down.
                    where.append("(event_ts,seq)<(SELECT event_ts,seq FROM events WHERE seq=?)")
                    args.append(before_seq)
                # Consume a contiguous seq window for sync, or a chronological
                # window for snapshots/history. A late insert must not be skipped.
                order = "seq ASC" if forward else "event_ts DESC,seq DESC"
                sql = "SELECT event_ts,seq,payload FROM events WHERE " + " AND ".join(where)
                found = db.execute(sql + f" ORDER BY {order} LIMIT ?", (*args, limit+1)).fetchall()
                if cacheable:
                    db.commit()
                    stamp = self._stamp()
            more = len(found) > limit
            page = found[:limit]
            cursor = page[-1][1] if forward and page and more else high
            if forward:
                page.sort(reverse=True)  # (event_ts, seq) within the consumed window
            events = [dict(redact_payload(json.loads(payload)), seq=seq) for _, seq, payload in page]
            result = {"events": events, "next_seq": cursor, "next_cursor": history_cursor(events),
                      "has_more": more, "reset": reset}
            if cacheable:
                with self._page_lock:
                    if len(self._pages) >= 16:
                        self._pages.pop(next(iter(self._pages)))
                    self._pages[page_key] = stamp, _copy_page(result)
            return result
        except _INDEX_ERRORS:
            # Index unavailable, locked log or read-only volume. Never treat a file
            # offset as a sequence number. The client replaces the snapshot.
            events = self._legacy_recent(pid, limit, skip_events=skip, errors_only=errors_only,
                                         job_id=job_id, trace_id=trace_id, step_id=step_id)
            return {"events": events, "next_seq": None, "next_cursor": None, "has_more": False, "reset": True}

    def _legacy_recent(self, pid=None, limit=100, *, skip_events=None, errors_only=False,
                       job_id=None, trace_id=None, step_id=None):
        events=[]
        skip=set(skip_events) if skip_events else set()
        tail_window = 256 * 1024 if pid is None else 512 * 1024
        def collect(lines):
            for line in lines:
                row = _decode_event(line)
                if (not row or row["event"] in skip or (errors_only and row["event"] not in ERROR_EVENTS)
                        or (pid is not None and row.get("project_id") != pid)
                        or (job_id and (row.get("job_id") or row.get("task_id")) != job_id)
                        or (trace_id and row.get("trace_id") != trace_id)
                        or (step_id and row.get("step_id") != step_id)):
                    continue
                events.append(row)
                if len(events) >= limit:
                    return True
            return False
        if not self.path.parent.exists():
            return events
        with ExitStack() as guard:
            try:
                guard.enter_context(log_file_lock(self.path))
            except OSError:
                # Polling can return a partial snapshot during rotation or on a read-only disk.
                # Each file read below tolerates a rename and skips incomplete JSON.
                pass
            for path in (self.path,*(self._archive_path(n) for n in range(1,self.archives+1))):
                try:
                    lines, read_all = self._tail_lines(path, tail_window)
                except OSError:
                    continue
                if collect(reversed(lines)):
                    return events
                # Fallback to full scan of this file only when pid-filtered query didn't find enough in tail
                if not read_all and len(events) < limit:
                    try:
                        if collect(self._older_lines(path, tail_window)):
                            return events
                    except OSError:
                        continue
        return events
