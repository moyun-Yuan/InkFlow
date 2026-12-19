"""无人值守连载与断点续跑脚本（直连本地工作台 API）。

用法示例：
  1. 交互式选书并自动写到全书完成（中断自动续跑）：
     python -B 系统源码/启动/auto_run_book.py
  2. 按书名关键词指定作品、写到第 50 章并自动导出 Word：
     python -B 系统源码/启动/auto_run_book.py --book "示例书名" --target-chapters 50 --export-docx
  3. 仅列出当前书库与进度：
     python -B 系统源码/启动/auto_run_book.py --list

退出码 1 启动/连接失败，2 任务需人工处理，3 重试耗尽，4 任务冲突或队列操作失败，
5 心跳超时并已请求暂停，6 导出失败。只自动恢复同一本书的原日更断点。
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

_ENTRY = str(Path(__file__).resolve().parent)
if _ENTRY not in sys.path:
    sys.path.insert(0, _ENTRY)

from web_app import (LAUNCHER_PATH, ROOT, compatible_workspace, listening_port, workspace_identity)
from api_usage import task_error_info
from desktop_state import atomic_bytes
from secret_redaction import redact_text
from workbench import ACTIVE_TASK_STATES as ACTIVE, Problem

WEB_APP = Path(__file__).resolve().parent / "web_app.py"
LOG_PATH = ROOT / "data" / "diagnostics" / "auto_runner.log"
PAUSED = {"paused", "stopped"}
RECOVERABLE = {"error", "interrupted"}
BACKOFF = (10, 20, 40, 60)


class RpcError(RuntimeError):
    def __init__(self, message, error_info=None):
        super().__init__(redact_text(str(message)))
        self.error_info = error_info if isinstance(error_info, dict) else task_error_info("invalid_response")


def is_hard_stop(error) -> bool:
    """Fail closed on an unknown contract. Display messages have no authority to permit a retry."""
    info = getattr(error, "error_info", error)
    if isinstance(info, dict):
        info = info.get("error_info", info)
    if not isinstance(info, dict) or not isinstance(info.get("code"), str):
        return True
    return (not task_error_info(info.get("code"))["retryable"]
            or info.get("retryable") is not True or info.get("requires_user_action") is not False)


def ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str) -> None:
    line = f"[{ts()}] {redact_text(str(msg))}"
    print(line, flush=True)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


class WorkbenchClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 8775):
        if host != "127.0.0.1" or not 0 <= port <= 65535:
            raise ValueError("工作台仅支持本机回环地址和有效端口。")
        self.host = host
        self.incompatible = ""
        self._select_port(port)

    def _select_port(self, port):
        self.port = port
        self.host_header = f"{self.host}:{port}"
        self.origin = f"http://{self.host_header}"

    def is_alive(self) -> bool:
        self.incompatible = ""
        expected = workspace_identity(ROOT, False)
        for port in dict.fromkeys([listening_port(ROOT), self.port]):
            if not port:
                continue
            url = f"http://{self.host}:{port}{LAUNCHER_PATH}"
            try:
                with urlopen(url, timeout=2) as resp:
                    if resp.status != 200 or resp.geturl() != url:
                        continue
                    if compatible_workspace(json.loads(resp.read(4096)), expected, port):
                        self._select_port(port)
                        return True
            except Problem as exc:
                self.incompatible = str(exc)
                return False
            except (OSError, HTTPException, ValueError):
                continue
        return False

    def ensure_server(self, auto_launch: bool = True) -> bool:
        if self.is_alive():
            return True
        if self.incompatible:
            log(self.incompatible)
            return False
        if not auto_launch:
            return False
        log("未检测到本地工作台，正在后台自动启动 web_app.py ...")
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUTF8"] = "1"
        process = subprocess.Popen(
            [sys.executable, "-B", str(WEB_APP), "--no-browser", "--home", str(ROOT), "--port", str(self.port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            time.sleep(0.5)
            if (listening_port(ROOT) or process.poll() is not None) and self.is_alive():
                log(f"本地工作台已就绪：{self.origin}")
                return True
            if self.incompatible or process.poll() is not None:
                break
        return False

    def call(self, method: str, args: dict | None = None, timeout: int = 30) -> dict:
        payload = json.dumps({"method": method, "args": args or {}}, ensure_ascii=False).encode("utf-8")
        req = Request(
            f"{self.origin}/api",
            data=payload,
            headers={
                "Host": self.host_header,
                "Origin": self.origin,
                "X-OneClick-Client": "browser",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                if resp.geturl() != req.full_url:
                    raise RpcError("本地工作台 API 地址发生变化。")
                data = json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            try:
                error = json.loads(exc.read(8192))
            except ValueError:
                error = {}
            info = error.get("error_info") if isinstance(error, dict) else None
            raise RpcError(f"工作台 {method} 返回 HTTP {exc.code}", info) from None
        except (URLError, OSError, HTTPException) as exc:
            raise ConnectionError(f"无法连接本地工作台 {self.origin}: {redact_text(str(exc))}") from None
        except ValueError:
            raise RpcError(f"接口 {method} 返回无效 JSON。") from None
        if not isinstance(data, dict):
            raise RpcError(f"接口 {method} 返回格式错误。")
        if data.get("ok") is not True:
            raise RpcError(data.get("error") or f"接口 {method} 返回失败", data.get("error_info"))
        if not isinstance(data.get("data"), dict):
            raise RpcError(f"接口 {method} 缺少返回数据。")
        return data["data"]


def pick_book(books: list[dict], query: str) -> dict:
    if not books:
        raise SystemExit("当前书库为空，请先在网页工作台新建作品。")
    if query:
        q = query.strip().casefold()
        if not q:
            raise SystemExit("作品书名或 ID 不能为空白。")
        matches = [b for b in books if b.get("id", "").casefold().startswith(q)
                   or q in str(b.get("title", "")).casefold()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise SystemExit(f"「{query}」匹配到 {len(matches)} 本作品，拒绝启动。请使用 --list 查询并指定完整 ID。")
        raise SystemExit(f"未找到书名或 ID 包含「{query}」的作品。")

    print("\n当前书库作品列表：")
    for idx, b in enumerate(books, 1):
        written = int(b.get("written") or 0)
        planned = int(b.get("planned") or b.get("chapters") or 0)
        words = int(b.get("words") or 0)
        print(f"  [{idx}] 《{b.get('title', '未命名')}》  已写 {written}/{planned} 章（{words:,} 字）  ID: {b.get('id', '')[:8]}")
    while True:
        raw = input("\n请输入要全自动续跑的作品编号（直接回车选第 1 本，输入 q 退出）：").strip()
        if raw.lower() == "q":
            raise SystemExit(0)
        if not raw:
            return books[0]
        if raw.isdigit() and 1 <= int(raw) <= len(books):
            return books[int(raw) - 1]
        print("输入无效，请输入列表中的数字编号。")


def export_docx(client: WorkbenchClient, pid: str, title: str, *, start_chapter: int = 1,
                max_chapters: int, revision: int) -> Path:
    if not 1 <= start_chapter <= max_chapters:
        raise ValueError("导出章节范围无效。")
    result = client.call("exportFanqieDocx", {"pid": pid, "revision": revision,
                         "start_chapter": start_chapter, "max_chapters": max_chapters}, timeout=120)
    count = max_chapters - start_chapter + 1
    if (result.get("saved") is not True or result.get("chapters") != count
            or not isinstance(result.get("contents"), str) or not result["contents"]):
        raise ValueError("导出响应缺少文档或返回的章节数与指定范围不符。")
    content = base64.b64decode(result["contents"], validate=True)
    if not content:
        raise ValueError("导出文档为空。")
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", result.get("name") or f"{title}.docx").strip(". ")
    if not safe.lower().endswith(".docx"):
        raise ValueError("导出文件名必须以 .docx 结尾。")
    path = ROOT / "作品交付" / "自动续跑导出" / safe
    atomic_bytes(path, content)
    if not path.is_file() or path.stat().st_size != len(content):
        raise OSError("导出文件未落盘或大小不符。")
    log(f"已导出第 {start_chapter}–{max_chapters} 章到 {path}")
    return path


def queue_identity(pid, job, bound_id=None):
    """The server repeats these checks under the desk lock before each mutation."""
    revision = job.get("project_revision")
    if type(revision) is not int or revision < 1 or "task" not in job:
        raise RpcError("缺少可靠的任务状态或作品版本。")
    args = {"pid": pid, "project_revision": revision, "revision": revision, "unattended": True}
    task = job["task"]
    if task is None and bound_id is None:
        return args
    if (not isinstance(task, dict) or any(not isinstance(task.get(key), str) or not task[key]
                                          for key in ("id", "action", "state"))):
        raise RpcError("原任务已消失或缺少身份信息。")
    if bound_id and task["id"] != bound_id:
        raise RpcError("原任务已切换，停止守护。")
    if (bound_id or task.get("state") != "done") and task["action"] != "daily_serial":
        raise RpcError(f"当前任务为 {task['action']}，仅支持日更连载断点，请在工作台处理原任务。")
    if task.get("state") not in ACTIVE | PAUSED | RECOVERABLE | {"done"}:
        raise RpcError("无法确认当前队列状态。")
    return args | {"task_id": task["id"], "action": task["action"]}


def pause_stalled(client, identity, task):
    """A delayed cancellation must never address a replacement task or become a restart."""
    log(f"任务心跳超时，阶段 {task.get('activity_phase')}，最后心跳 {task.get('heartbeat_at')}。")
    try:
        if task["state"] != "stopping":
            try:
                client.call("pause", identity | {"heartbeat_at":task.get("heartbeat_at"),
                                                  "activity_phase":task.get("activity_phase")})
            except ConnectionError:
                log("暂停请求未收到确认，继续查询原任务落盘状态。")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                job = client.call("job", {"pid": identity["pid"]}, timeout=5)
            except ConnectionError:
                time.sleep(1)
                continue
            queue_identity(identity["pid"], job, identity["task_id"])
            current = job["task"]
            if current["state"] not in ACTIVE and current.get("revision") == job["project_revision"]:
                log(f"原任务已落盘，状态 {current['state']}，作品版本 {job['project_revision']}。请在工作台确认后继续。")
                return 5
            time.sleep(1)
        log("等待断点落盘超时，请在工作台核查当前任务。")
    except (ConnectionError, RuntimeError) as exc:
        log(f"无法确认原任务暂停及落盘结果，请在工作台核查。{exc}")
    return 5


def run_book(client, args, chosen):
    pid = chosen["id"]
    title = chosen.get("title", "未命名")
    log(f"启动无人值守连载《{title}》（ID: {pid[:8]}）。按 Ctrl+C 可退出守护，后台任务需在网页暂停。")
    bound_id = None
    last_activity = None
    last_status = ""
    last_progress = time.monotonic()
    last_written = -1
    failures = 0
    while True:
        try:
            if not client.ensure_server(auto_launch=not args.no_auto_launch):
                log("无法重新确认原工作台的身份和接口版本，已停止守护。")
                return 1
            job = client.call("job", {"pid": pid})
        except (ConnectionError, RuntimeError) as exc:
            if not isinstance(exc, ConnectionError) and is_hard_stop(exc):
                log(f"查询任务失败，已停止守护。{exc}")
                return 2
            failures += 1
            if failures > args.max_retries:
                log(f"查询任务重试次数耗尽。{exc}")
                return 3
            log(f"无法读取任务，稍后重新查询。{exc}")
            time.sleep(BACKOFF[min(failures - 1, len(BACKOFF) - 1)])
            continue
        try:
            identity = queue_identity(pid, job, bound_id)
        except RpcError as exc:
            log(str(exc))
            return 4
        task = job["task"] or {}
        state = task.get("state", "idle")
        error_info = task.get("error_info")
        if state in PAUSED or (error_info and is_hard_stop(error_info)):
            log(f"任务已停止，需要人工处理。{task.get('message') or state}")
            return 2
        progress = task.get("progress") or job.get("completion") or {}
        written = progress.get("written")
        planned = progress.get("planned")
        if type(written) is not int or written < 0 or type(planned) is not int or planned <= 0:
            log("无法确认计划章节与已写章节数，已停止守护。")
            return 4
        target = min(args.target_chapters or planned, planned)
        if args.export_docx and not 1 <= args.export_start <= (args.export_end or target) <= target:
            log("导出区间必须落在本次目标章节内。")
            return 6
        if written > last_written >= 0:
            log(f"已写 {written}/{planned} 章，连续重试计数清零。")
            failures = 0
        last_written = max(last_written, written)
        if state in ACTIVE:
            bound_id = task["id"]
            activity = (bound_id, task.get("heartbeat_at"), task.get("activity_phase"), task.get("done"), written)
            if activity != last_activity:
                last_activity = activity
                last_progress = time.monotonic()
            elif args.stall_minutes > 0 and time.monotonic() - last_progress >= args.stall_minutes * 60:
                return pause_stalled(client, identity, task)
            status = f"运行中 | {written}/{planned} 章 | {task.get('activity_phase') or state} | {task.get('message') or ''}"
            if status != last_status:
                log(status)
                last_status = status
            time.sleep(args.poll)
            continue
        if state in RECOVERABLE:
            # Never infer permission to retry from a Chinese error string or a missing checkpoint.
            if (is_hard_stop(error_info) or task.get("can_resume") is not True
                    or task.get("revision") != identity["project_revision"]):
                log(f"断点不可自动恢复，请在工作台核查。{task.get('message') or state}")
                return 4
            failures += 1
            if failures > args.max_retries:
                log(f"同一进度连续重试超过 {args.max_retries} 次，停止守护。")
                return 3
            wait = BACKOFF[min(failures - 1, len(BACKOFF) - 1)]
            log(f"原日更任务已中断，{wait} 秒后尝试恢复（{failures}/{args.max_retries}）。")
            time.sleep(wait)
            method, command = "resume", identity
        elif written >= target:
            if target == planned:
                project = client.call("open", {"pid": pid})
                if (project.get("revision") != identity["project_revision"]
                        or not (project.get("completion") or {}).get("ending_passed")
                        or (project.get("macro_submission_review") or {}).get("status") != "passed"):
                    log("正文已齐，版本、终审或全书预审仍待确认。请在评估页查看。")
                    return 2
            if args.export_docx:
                try:
                    export_docx(client, pid, title, start_chapter=args.export_start,
                                max_chapters=args.export_end or target, revision=identity["project_revision"])
                except (ValueError, TypeError, OSError, RuntimeError) as exc:
                    log(f"自动导出 Word 失败。{exc}")
                    return 6
            log(f"已达成目标，当前已写 {written}/{planned} 章。")
            return 0
        else:
            count = min(args.batch, target - written)
            log(f"启动日更连载 {count} 章，当前进度 {written}/{planned} 章。")
            method, command = "startDailySerial", identity | {"count": count}
        try:
            result = client.call(method, command)
            ack = queue_identity(pid, result, identity.get("task_id") if method == "resume" else None)
            if ack.get("action") != "daily_serial" or (
                    method == "startDailySerial" and ack["task_id"] == identity.get("task_id")):
                raise RpcError("未收到预期的日更任务确认。")
            bound_id = ack["task_id"]
        except (ConnectionError, RuntimeError) as exc:
            # A lost reply can still mean the mutation committed. Do not issue another command.
            log(f"{method} 失败或结果未确认，停止守护并保留原队列。{exc}")
            return 4
        last_activity = None
        last_status = ""
        time.sleep(args.poll)


def main() -> int:
    parser = argparse.ArgumentParser(description="无人值守日更连载与断点续跑脚本")
    parser.add_argument("--book", default="", help="唯一书名关键词或 ID 前缀，留空交互选择")
    parser.add_argument("--port", type=int, default=8775, help="首选本地工作台端口，0 表示自动分配")
    parser.add_argument("--poll", type=int, default=6, help="轮询状态间隔秒数")
    parser.add_argument("--target-chapters", type=int, default=0, help="目标写到第几章，0 表示当前全部计划章节")
    parser.add_argument("--batch", type=int, default=10, help="每批连载推进章数（1–20）")
    parser.add_argument("--max-retries", type=int, default=30, help="同一章无进展时的最大连续重试次数")
    parser.add_argument("--stall-minutes", type=int, default=10, help="心跳超时后仅暂停当前任务，0 禁用")
    parser.add_argument("--export-docx", action="store_true", help="完成后导出 Word 到作品交付/自动续跑导出/")
    parser.add_argument("--export-start", type=int, default=1, help="起始章号，默认从第 1 章导出")
    parser.add_argument("--export-end", type=int, default=0, help="结束章号，默认导出至本次目标章")
    parser.add_argument("--no-auto-launch", action="store_true", help="工作台未启动时不自动拉起")
    parser.add_argument("--list", action="store_true", help="仅列出书库作品与进度")
    args = parser.parse_args()
    if (not 0 <= args.port <= 65535 or not 1 <= args.batch <= 20 or args.poll < 1
            or min(args.max_retries, args.stall_minutes, args.target_chapters, args.export_end) < 0
            or args.export_start < 1 or (args.export_end and args.export_end < args.export_start)):
        parser.error("请检查端口、轮询、批次、重试次数和章节范围。")
    try:
        client = WorkbenchClient(port=args.port)
        if not client.ensure_server(auto_launch=not args.no_auto_launch):
            log("无法连接或启动匹配当前书库和接口版本的本地工作台。")
            return 1
        boot = client.call("bootstrap")
        books = boot.get("books") or []
        if args.list:
            for idx, book in enumerate(books, 1):
                print(f"[{idx}] 《{book.get('title')}》 已写 {book.get('written', 0)}/{book.get('planned', 0)} 章 id={book.get('id')}")
            return 0
        return run_book(client, args, pick_book(books, args.book))
    except (OSError, RuntimeError) as exc:
        log(f"工作台操作失败。{exc}")
        return 2 if isinstance(exc, RpcError) and is_hard_stop(exc) else 1
    except KeyboardInterrupt:
        log("已手动退出守护，后台任务请在工作台查看。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
