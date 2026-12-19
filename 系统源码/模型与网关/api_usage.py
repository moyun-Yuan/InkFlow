"""Local metadata-only API accounting and per-task request & cost ceilings."""
import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from llm_gateway import estimate_cost_cny, long_rate_limit, model_rates, usage_token_counts
from model_routing import UTILITY_ACTIONS, WRITE_ACTIONS
from api_usage_archive import defer_usage, settle_usage, usage_totals
from diagnostics import action_identity, error_metadata, reason_code, redact_detail
from log_file_lock import LogBusy, append_line, log_file_lock


_interactive = ContextVar("interactive_trace",default=None)
PROVIDER_STOPS = frozenset({"budget_limit", "request_limit", "long_rate_limit", "provider_config_error",
                            "model_access_denied"})


def task_error_info(code):
    """Public task/RPC policy. Automatic retries are opt-in, independent of the display text."""
    if not isinstance(code, str) or not code:
        code = "task_error"
    retryable = code in {"transient_network", "interrupted"}
    return {"code": code, "retryable": retryable, "requires_user_action": not retryable}


def error_info(error):
    """Follow wrapped provider errors, including exceptions raised with 'from None'."""
    seen = set()
    while isinstance(error, BaseException) and id(error) not in seen:
        seen.add(id(error))
        info = getattr(error, "error_info", None)
        code = info.get("code") if isinstance(info, dict) else getattr(error, "error_code", None)
        if not isinstance(code, str):
            code = None
        if code == "http_403" or (not code and reason_code(error) == "http_403"):
            return task_error_info("model_access_denied")
        if code in PROVIDER_STOPS or code == "user_stopped":
            return task_error_info(code)
        if code == "cancelled":
            return task_error_info("user_stopped")
        if code in {"http_400", "http_401", "http_402", "http_404", "region_unsupported"}:
            return task_error_info("provider_config_error")
        if long_rate_limit(error):
            return task_error_info("long_rate_limit")
        if isinstance(info, dict):
            # Wrapping an explicitly denied resume must never turn it back into an offer to retry.
            policy = task_error_info(code if code in {"interrupted", "transient_network"} else "task_error")
            if info.get("retryable") is not True or info.get("requires_user_action") is not False:
                policy.update(retryable=False, requires_user_action=True)
            return policy
        if code in {"interrupted", "transient_network"}:
            return task_error_info(code)
        delay = getattr(error, "retry_after", None)
        if (code in {"network", "timeout", "stream_interrupted", "stream_error", "http_408",
                     "http_429", "endpoint_cooldown", "credential_cooldown"}
                or isinstance(code, str) and re.fullmatch(r"http_5\d\d", code)
                or isinstance(error, (ConnectionError, TimeoutError))
                or isinstance(delay, (int, float)) and delay > 0):
            return task_error_info("transient_network")
        error = error.__cause__ or error.__context__
    return task_error_info("task_error")


def _ids(task=None,trace_id=None,run_id=None,step_id=None):
    def identifier(value):
        if (isinstance(value,str) and re.fullmatch(r"[a-zA-Z0-9_\-.:/>]{1,120}",value)
                and redact_detail(value)==value):
            return value
        return uuid.uuid4().hex
    return dict(trace_id=identifier(trace_id),job_id=identifier(task),
                run_id=identifier(run_id),step_id=identifier(step_id))


@contextmanager
def interactive_trace(project_id=None):
    """Bridge operations can make multiple unbudgeted calls and validate the last response."""
    ids = _ids()
    pid = project_id if isinstance(project_id,str) and re.fullmatch(r"[0-9a-f]{32}",project_id) else None
    token = _interactive.set((ids,pid))
    try:
        yield ids
    finally:
        _interactive.reset(token)


def current_trace():
    scope = _interactive.get()
    return dict(scope[0]) if scope else {}


class UsageProvider:
    supports_budget_reservation = True

    def __init__(self, inner, path, error_type, diagnostics=None, *, max_bytes=4*1024*1024):
        self.inner,self.path,self.error_type=inner,Path(path),error_type
        self.diagnostics=diagnostics
        self.max_bytes=max_bytes
        self.lock=threading.RLock()
        self.local=threading.local()
        self.counts={}
        self.costs={}
        self.reserved = {}
        self._chapter_cost_cache = None
        self._hard_errors = {}
        self.call_limit=0
        self.budget_limit=0.0
        self.strict_budget = False
        self.settings_invalid = False

    def __getattr__(self,name):
        return getattr(self.inner,name)

    def context(self,task=None,project=None,action="interactive",*,trace_id=None,run_id=None,step_id=None,
                activity=None):
        self.local.task,self.local.project,self.local.action=task,project,action
        self.local.chapter_context = {}
        self.local.on_activity = activity
        self.local.run_key = (task, run_id) if task and run_id else None
        # Generated correlation keys must never turn an interactive call into a budgeted task.
        scope = _interactive.get() if task is None else None
        self.local.scope = scope
        self.local.diagnostic_project = project or (scope[1] if scope else None)
        self.local.ids = scope[0] if scope else _ids(task,trace_id,run_id,step_id)
        self.local.started = None
        self.local.metrics = {}

    def set_chapter_context(self, number, step):
        # Keep the workbench step even when a sub-call changes the billed operation.
        fields = {}
        if type(number) is int and number > 0:
            fields["chapter_number"] = number
        if isinstance(step, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", step):
            fields["step"] = step
        self.local.chapter_context = fields

    def activity(self, phase):
        callback = getattr(self.local, "on_activity", None)
        if callback is not None:
            try:
                callback(phase)
            except Exception:
                # A failed heartbeat must neither interrupt a paid response nor skip accounting.
                pass

    def operation(self,action):
        self.local.action=action

    def diagnostic_context(self):
        return dict(getattr(self.local,"ids",{}))

    def _new_request(self):
        if not hasattr(self.local,"ids"):
            self.context(action=getattr(self.local,"action","interactive"))
        elif self.local.task is None and self.local.scope is not _interactive.get():
            self.context()
        action_id, display_name = action_identity(self.local.action)
        self.local.ids.update(action_id=action_id,display_name=display_name)
        self.local.ids["request_id"] = uuid.uuid4().hex
        self.local.ids.pop("attempt_id",None)
        self.local.started = None
        self.local.metrics = {}

    def record_metrics(self,**metadata):
        # Error attributes go through error_metadata's allowlists, never copy arbitrary response keys.
        self.local.metrics = {key:value for key,value in metadata.items()
                              if key in ("response_headers_ms","first_content_ms","stream_ms","total_ms")
                              and (value is None or type(value) is int and value>=0)}

    def requests_for(self,task):
        with self.lock:
            return self.counts.get(task,0)

    def cost_for(self,task):
        with self.lock:
            return round(self.costs.get(task,0.0),8)

    def restore_task(self,task,checkpoint_count=0,checkpoint_cost=0.0):
        """Restore a resumed task's spent requests and cost from the ledger and checkpoint."""
        floor_cost=float(checkpoint_cost or 0.0) if isinstance(checkpoint_cost,(int,float)) else 0.0
        with self.lock:
            if task in self.counts:
                self.counts[task]=max(self.counts[task],checkpoint_count)
                self.costs[task]=max(self.costs.get(task,0.0),floor_cost)
                return
            try:
                with log_file_lock(self.path):
                    recorded,*_,recorded_cost=usage_totals(self.path,task=task)
            except (OSError,sqlite3.Error) as exc:
                raise self.error_type("暂时无法核对任务用量账本，请查看目录权限或关闭占用的日志文件后继续。") from exc
            self.counts[task]=max(recorded,checkpoint_count)
            self.costs[task]=max(recorded_cost,floor_cost)

    def _coded_error(self, code, message):
        error = self.error_type(message)
        error.error_layer, error.error_code = "gateway", code
        error.error_info = task_error_info(code)
        return error

    def _remember_hard_error(self, error):
        """Keep the first terminal decision across review workers, never retain tracebacks."""
        key = self.local.run_key
        if key:
            code = error_info(error)["code"]
            if code in PROVIDER_STOPS:
                entry = (code, redact_detail(str(error)), getattr(error, "retry_after", None))
                with self.lock:
                    self._hard_errors.setdefault(key, entry)

    def hard_error(self, task, run_id):
        with self.lock:
            saved = self._hard_errors.get((task, run_id))
        if saved:
            code, message, delay = saved
            error = self._coded_error(code, message)
            error.retry_after = delay
            return error

    def clear_hard_error(self, task, run_id):
        with self.lock:
            self._hard_errors.pop((task, run_id), None)

    def before(self,model,*,prompt_bytes=0,max_tokens=4500):
        """Commit one physical attempt only after transport admission and budget checks."""
        if not getattr(self.local,"in_call",False):
            self._new_request()
        self.local.ids.pop("attempt_id",None)
        task=getattr(self.local,"task",None)
        with self.lock:
            if self.settings_invalid:
                raise self._coded_error("provider_config_error",
                    "模型设置损坏，已暂停 API 请求。请在模型中心恢复默认模型设置。")
            if self.local.run_key and (blocked := self.hard_error(*self.local.run_key)):
                raise blocked
            used=self.counts.get(task,0)
            spent=self.costs.get(task,0.0)
            if task and self.budget_limit>0 and spent>=self.budget_limit:
                raise self._coded_error("budget_limit",
                    f"已达到本任务预设资金上限（{self.budget_limit:.2f} 元，已估算消耗 {spent:.2f} 元），"
                    "任务已安全暂停并保留断点。可调高预算上限后继续。"
                )
            if task and self.call_limit and used>=self.call_limit:
                raise self._coded_error("request_limit", f"已达到本任务{self.call_limit}次API请求上限，已保留断点。可提高上限后继续。")
            if task and self.strict_budget and self.budget_limit > 0:
                if model_rates(model) is None:
                    raise self._coded_error("budget_limit",
                        "严格预算无法预占价格未知的模型费用，已暂停任务。请改用有费率的模型。")
                # Conservative input estimate: one token per UTF-8 byte, no cache discount.
                amount = estimate_cost_cny(model, {"prompt_tokens": prompt_bytes,
                                                   "completion_tokens": max_tokens})
                pending = self.reserved.get(task, 0.0)
                if round(spent + pending + amount, 10) > self.budget_limit:
                    raise self._coded_error("budget_limit",
                        f"本任务资金上限 {self.budget_limit:.2f} 元，已消耗 {spent:.6f} 元，"
                        f"在途预占 {pending:.6f} 元，本次需预占 {amount:.6f} 元，已暂停发送。")
                self.reserved[task] = round(pending + amount, 10)
                self.local.reservation = amount
            if task:
                self.counts[task]=used+1
        self.local.ids["attempt_id"] = uuid.uuid4().hex
        self.local.started = time.monotonic_ns()
        self.local.metrics = {}
        self.activity("model_connecting")

    def _settle_attempt(self, cost):
        """Exchange this thread's reservation for its actual cost in a single critical section."""
        task = getattr(self.local, "task", None)
        if not task:
            return
        with self.lock:
            reserved = getattr(self.local, "reservation", 0.0)
            if reserved:
                pending = round(self.reserved[task] - reserved, 10)
                if pending > 0:
                    self.reserved[task] = pending
                else:
                    self.reserved.pop(task)
                self.local.reservation = 0.0
            if cost > 0:
                self.costs[task] = self.costs.get(task, 0.0) + cost

    def after(self,model,usage,error):
        started = getattr(self.local,"started",None)
        if started is None and getattr(self.local, "in_call", False):
            # A local rejection has neither an admitted attempt nor a ledger row.
            return
        if started is None:  # Legacy direct after() callers have no before() callback.
            self._new_request()
            self.local.ids["attempt_id"] = uuid.uuid4().hex
        self.activity("model_response" if error is None else "model_failed")
        if error is not None and long_rate_limit(error):
            # Stop key rotation before it can admit another request for this run.
            self._remember_hard_error(error)
        self.local.started = None
        context = self.diagnostic_context()
        metrics = self.local.metrics.copy()
        if started is not None and metrics.get("total_ms") is None:
            metrics["total_ms"] = max(0,(time.monotonic_ns()-started)//1_000_000)
        if error is not None:
            metrics.update(error_metadata(error))
        usage=usage if isinstance(usage,dict) else {}
        inputs,outputs,cache_hits=usage_token_counts(usage)
        cost_cny=estimate_cost_cny(model,usage)
        pricing_unknown = model_rates(model) is None
        reserved = getattr(self.local, "reservation", 0.0)
        # Without a complete usage receipt, a successful strict call cannot be treated as free.
        usage_known = not usage.get("estimated") and all(
            type(usage.get(k)) is int and usage[k] >= 0 for k in ("prompt_tokens", "completion_tokens"))
        if reserved and error is None and not usage_known:
            cost_cny = max(cost_cny, reserved)
            usage = dict(usage, estimated=True)
        self._settle_attempt(cost_cny)
        cancelled = getattr(error, "error_code", None) == "cancelled" or str(error).rstrip("。") == "操作已取消"
        row={"at":datetime.now(timezone.utc).isoformat(timespec="seconds"),"model":model,
             "task":getattr(self.local,"task",None),"project":getattr(self.local,"project",None),
             "action":getattr(self.local,"action","interactive"),
             "status":"cancelled" if cancelled else "failed" if error else "response_received",
             "usage_known":usage_known,"input":inputs,"output":outputs,"cached_input":cache_hits,
             "cost_cny":None if pricing_unknown else round(cost_cny,8),
             **self.local.chapter_context,**context,**metrics}
        if pricing_unknown:
            row["pricing_unknown"] = True
        if reserved:
            row["reserved_cny"] = round(reserved, 8)
        for name in ("model","action","task","project"):
            if isinstance(row[name],str):
                row[name] = redact_detail(row[name])[:160]
            elif row[name] is not None:
                row[name] = None
        pid = row["project"] or (self.local.scope[1] if self.local.scope else None)
        if not row["project"] and pid:
            row["project_id"] = pid
        if usage.get("estimated"):
            row["usage_estimated"] = True
        if error and not cancelled and (code := reason_code(error)):
            row["code"] = code
        # Never persist keys, prompt text, model responses or provider error text.
        try:
            entry = (json.dumps(row,ensure_ascii=False)+"\n").encode("utf-8")
            try:
                with log_file_lock(self.path):
                    append_line(self.path,entry)
                    settle_usage(self.path,rotate=self.path.stat().st_size >= self.max_bytes)
            except LogBusy:
                defer_usage(self.path,entry)
        except (OSError,sqlite3.Error) as exc:
            if self.diagnostics:
                self.diagnostics.record("usage_write_failed",project_id=pid,task_id=row["task"],
                                        step=row["action"],error=exc,**context)
        if callable(record_attempt := getattr(self.diagnostics,"record_attempt",None)):
            try:
                record_attempt(row)
            except (OSError,sqlite3.Error):
                pass  # The index is never an accounting source or a reason to retry a paid request.
        if error and not cancelled and self.diagnostics:
            self.diagnostics.record("api_failed",project_id=pid,task_id=row["task"],
                                    step=row["action"],model=model,error=error,**context,**metrics)

    def complete(self,**kwargs):
        # One logical request can fan out to several attempts (keys, token limits, fallback).
        self._new_request()
        self.local.in_call = True
        try:
            if self.local.run_key and (blocked := self.hard_error(*self.local.run_key)):
                raise blocked
            return self._complete(kwargs)
        except Exception as exc:
            self._remember_hard_error(exc)
            raise
        finally:
            # A nonstandard transport may raise without notifying its observer.
            if getattr(self.local, "reservation", 0.0):
                self._settle_attempt(0.0)
            self.local.in_call = False

    def _complete(self,kwargs):
        if "prefer_utility" in kwargs and not hasattr(self.inner,"has_fallback_pool"):
            kwargs=dict(kwargs)
            kwargs.pop("prefer_utility",None)
        if getattr(self.inner,"supports_request_observer",False):
            return self.inner.complete(**kwargs,_observer=self)
        prompt_bytes = sum(len(str(kwargs.get(k) or "").encode("utf-8")) for k in ("system","user"))
        self.before(kwargs["model"], prompt_bytes=prompt_bytes,
                    max_tokens=max(1, int(kwargs.get("max_tokens") or 4500)))
        try:
            result=self.inner.complete(**kwargs)
        except Exception as exc:
            self.after(kwargs["model"],getattr(exc, "usage", None),exc)
            raise
        self.after(kwargs["model"],result[2],None)
        return result

    def recent_chapter_costs(self, project, written, limit=10):
        """Return priced, completed chapter samples, including their retries and checks."""
        return self.recent_chapter_samples(project,written,limit)[0]

    def recent_chapter_samples(self, project, written, limit=10, *, write_model="", utility_model=""):
        """Use completed chapters on the selected writing and acceptance routes.

        A chapter spanning a switch is a poor estimate of either route. Never
        remove just the mismatching calls and treat a partial cost/time as whole.
        """
        if not written or not project:
            return [],[]
        # Archives retain individual receipts. The lifetime totals database does not
        # preserve chapter IDs and cannot distinguish a paid chapter from an import.
        path = self.path
        try:
            segments = sorted(path.parent.glob(path.name + ".*.archive"))
            segments += sorted(path.parent.glob(path.name + ".*.pending"))
            if path.is_file():
                segments.append(path)
            if not segments:
                return [],[]
            signature = []
            for segment in segments:
                stat = segment.stat()
                signature.append((segment.name, stat.st_mtime_ns, stat.st_size))
            key = (signature, project, frozenset(written), limit, write_model, utility_model)
            cached = self._chapter_cost_cache
            if cached and cached[0] == key:
                return cached[1]
            # Release the writer lock before JSON decoding, including on large books.
            with log_file_lock(path):
                payloads = [s.read_bytes() for s in segments]
        except OSError:
            return [],[]

        elapsed,missing_times={},set()
        mixed = set()
        totals, completed, incomplete = {}, set(), set()
        for payload in payloads:
            for raw in payload.splitlines():
                try:
                    row = json.loads(raw)
                except (ValueError, RecursionError):
                    continue  # A torn line must not invalidate other receipts.
                if (not isinstance(row, dict) or row.get("project") != project or row.get("action") == "connection"
                        or row.get("status") not in ("response_received", "failed", "cancelled")):
                    continue
                number = row.get("chapter_number")
                if type(number) is not int or number not in written:
                    continue
                cost = row.get("cost_cny")
                success = row.get("status") == "response_received"
                if (row.get("step") or row.get("action")) in ("write","redraft"):
                    action = row.get("action_id") or action_identity(row.get("action"))[0] or row.get("step")
                    if not isinstance(action, str):
                        mixed.add(number)
                        continue
                    draft = action in ("write", "redraft")
                    expected = (write_model if action in WRITE_ACTIONS
                                else utility_model if action in UTILITY_ACTIONS else "")
                    # The wire receipt carries a bare model ID; a planned route
                    # can also include the provider prefix, e.g. gemini:gemma-...
                    if expected and row.get("model") not in (expected, expected.split(":", 1)[-1]):
                        mixed.add(number)
                    if success and (not write_model or draft):
                        completed.add(number)
                    duration=row.get("total_ms")
                    if type(duration) is int and duration>=0:
                        elapsed[number]=elapsed.get(number,0)+duration
                    else:
                        missing_times.add(number)
                if (row.get("pricing_unknown") or row.get("usage_estimated")
                        or type(cost) not in (int, float) or not 0 <= cost < float("inf")
                        or row.get("usage_known") is False):
                    incomplete.add(number)
                    continue
                totals[number] = totals.get(number, 0.0) + cost
        completed -= mixed
        costs = [totals[n] for n in sorted(completed - incomplete, reverse=True) if totals[n] > 0][:limit]
        times = [elapsed[n]/1000 for n in sorted(completed - missing_times, reverse=True) if elapsed[n]>0][:limit]
        self._chapter_cost_cache = key, (costs,times)
        return costs,times

    def report(self,project=None):
        try:
            with log_file_lock(self.path):
                count,failed,cancelled,missing,inputs,outputs,total_cost=usage_totals(self.path,project=project)
        except (OSError,sqlite3.Error):
            return "用量账本暂时无法读取。请稍后刷新，或检查日志目录的访问权限。"
        return (f"API请求：{count}次；失败：{failed}次；已取消：{cancelled}次；未返回用量：{missing}次。\n"
                f"输入 Token（含估算）：{inputs:,}；输出 Token（含估算）：{outputs:,}。\n"
                f"估算费用：约 {total_cost:.2f} 元。\n"
                "包含正文、验收、修订、重试、压缩及多Key重发。向导等未归属作品的调用见全部用量。\n"
                "已发出的取消请求计入用量记录，服务商可能仍计费。收到响应不代表稿件验收通过。\n"
                "价格未知的模型和缺少用量的失败请求未计入费用合计，实际金额以服务商账单为准。")
