"""Run the installed FP16 detector in its isolated local Python environment."""

from __future__ import annotations

from contextlib import suppress
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock, Thread
from time import perf_counter
from uuid import uuid4


INSTALL_DIR = Path(os.environ.get("INKFLOW_FP16_HOME") or Path.home() / "InkFlow-FP16")
MODEL_FILES = ("onnx/model_fp16.onnx", "aidetect.json", "fusion.json", "id_map.bin", "tokenizer.json")
PASSAGE_END = re.compile(r"[。！？!?；;\n]+[”’」』）】]*")
LEADING_SPACE = re.compile(r"\s*")
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]")
RUN_LOCK = Lock()


def installed(root=INSTALL_DIR):
    model_dir = root / "model"
    return ((root / "runtime" / "Scripts" / "python.exe").is_file()
            and (model_dir / "manifest.json").is_file()
            and all((model_dir / name).is_file() for name in MODEL_FILES))


def worker_command(root):
    return [str(root / "runtime" / "Scripts" / "python.exe"), "-IB", str(Path(__file__).resolve()), str(root)]


def worker_options():
    return {"creationflags":getattr(subprocess, "CREATE_NO_WINDOW", 0),
            "env":os.environ | {"HF_HUB_OFFLINE":"1", "HF_HUB_DISABLE_TELEMETRY":"1"}}


def classify(body, root=INSTALL_DIR):
    from llm_gateway import Problem

    if not installed(root):
        raise Problem("本地 FP16 模型或运行环境尚未安装完整，请检查 INKFLOW_FP16_HOME 指定的模型目录。")
    if not RUN_LOCK.acquire(blocking=False):
        raise Problem("本地检测正在运行，请稍候。")
    try:
        result = subprocess.run(
            worker_command(root), input=body.encode("utf-8"), capture_output=True, timeout=120, **worker_options(),
        )
    except subprocess.TimeoutExpired:
        raise Problem("本地 FP16 检测超时，请检查核显负载后重试。") from None
    except OSError:
        raise Problem("无法启动本地 FP16 运行环境。") from None
    finally:
        RUN_LOCK.release()

    if result.returncode:
        raise Problem("本地 FP16 推理失败，请检查 Intel 核显驱动和模型文件。")
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise Problem("本地检测未返回可读取的结果。") from None


class RangeDetection:
    """Keep the latest range and its chapter results in this workbench session."""

    def __init__(self, root=INSTALL_DIR):
        self.root = root
        self.lock = Lock()
        self.jobs = {}

    def start(self, pid, revision, start, end, chapters):
        from llm_gateway import Problem

        if not installed(self.root):
            raise Problem("本地 FP16 模型尚未就绪，请检查 INKFLOW_FP16_HOME 指定的模型目录。")
        if not RUN_LOCK.acquire(blocking=False):
            raise Problem("本地检测正在运行，请稍候。")
        job = {"id":uuid4().hex, "revision":revision, "start":start, "end":end, "total":len(chapters),
               "current":chapters[0]["number"], "state":"running", "message":"", "process":None, "reports":{}}
        with self.lock:
            self.jobs[pid] = job
        try:
            Thread(target=self._run, args=(job, chapters), daemon=True).start()
        except RuntimeError:
            with self.lock:
                self.jobs.pop(pid)
            RUN_LOCK.release()
            raise Problem("无法启动本地范围检测，请重试。") from None
        return self.status(pid)

    def _run(self, job, chapters):
        process = None
        finished = False
        error = "本地范围检测中断，已完成的章节仍可查看。"
        try:
            process = subprocess.Popen(worker_command(self.root) + ["--batch"], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **worker_options())
            with self.lock:
                job["process"] = process
                if job["state"] == "stopping":
                    return
            with process.stdin:
                process.stdin.write(json.dumps([row["body"] for row in chapters], ensure_ascii=False).encode("utf-8"))
            for i, (chapter, line) in enumerate(zip(chapters, process.stdout, strict=True)):
                report = json.loads(line)
                report.update({key:chapter[key] for key in ("uid", "number", "title", "words")})
                with self.lock:
                    job["reports"][chapter["uid"]] = report
                    job["current"] = chapters[i + 1]["number"] if i + 1 < len(chapters) else None
            finished = process.wait() == 0
        except (OSError, ValueError, TypeError):
            pass
        finally:
            if process:
                if process.poll() is None:
                    with suppress(OSError):
                        process.terminate()
                process.stdin.close()
                process.stdout.close()
                process.wait()
            with self.lock:
                job["process"] = None
                job["current"] = None
                job["state"] = "cancelled" if job["state"] == "stopping" else "done" if finished else "failed"
                if job["state"] == "failed":
                    job["message"] = error
                RUN_LOCK.release()

    def active(self):
        with self.lock:
            return any(job["state"] in {"running", "stopping"} for job in self.jobs.values())

    def status(self, pid):
        with self.lock:
            job = self.jobs.get(pid)
            if not job:
                return None
            result = {key:job[key] for key in ("id", "revision", "start", "end", "total", "current", "state", "message")}
            result["chapters"] = [
                {key:report[key] for key in ("uid", "number", "title", "words", "score", "flagged")}
                | {"segment_count":len(report["segments"])} for report in job["reports"].values()
            ]
            return result

    def detail(self, pid, scan_id, uid):
        from llm_gateway import Problem

        with self.lock:
            job = self.jobs.get(pid)
            report = job["reports"].get(uid) if job and job["id"] == scan_id else None
            if not report:
                raise Problem("此章节的检测结果已更新或尚未生成。")
            return report

    def cancel(self, pid, scan_id):
        with self.lock:
            job = self.jobs.get(pid)
            if job and job["id"] == scan_id and job["state"] == "running":
                job["state"] = "stopping"
                process = job["process"]
                if process and process.poll() is None:
                    with suppress(OSError):
                        process.terminate()
        return self.status(pid)


def passages(body, tokenizer, config):
    """Keep every non-whitespace character within a complete tokenizer window."""
    limit = config["max_len"]
    start = 0
    while start < len(body):
        start = LEADING_SPACE.match(body, start).end()
        if start == len(body):
            break
        stop = min(start + config["max_seg"], len(body))
        encoded = tokenizer.encode(body[start:stop])
        if len(encoded.ids) > limit:
            content_offsets = [end for (begin, end), special in zip(encoded.offsets, encoded.special_tokens_mask)
                               if not special and end > begin]
            content_limit = limit - sum(encoded.special_tokens_mask)
            stop = start + content_offsets[content_limit - 1]

        if stop < len(body):
            minimum = start + config["min_seg"]
            boundary = max((match.end() for match in PASSAGE_END.finditer(body, start, stop)
                            if match.end() >= minimum), default=stop)
            stop = boundary

        while True:
            text = body[start:stop].rstrip()
            encoded = tokenizer.encode(text)
            if len(encoded.ids) <= limit:
                break
            stop -= 1
        yield text, start, encoded.ids
        start = stop


def run_models(root, bodies):
    import numpy as np
    import openvino as ov
    from tokenizers import Tokenizer

    started = perf_counter()
    model_dir = root / "model"
    config = json.loads((model_dir / "aidetect.json").read_text(encoding="utf-8"))
    calibration = json.loads((model_dir / "fusion.json").read_text(encoding="utf-8"))
    tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
    tokenizer.no_truncation()
    tokenizer.no_padding()
    vocabulary_map = np.fromfile(model_dir / "id_map.bin", dtype="<i4")
    limit = config["max_len"]
    human_index = config["labels"].index("human")

    core = ov.Core()
    model = core.read_model(str(model_dir / "onnx" / "model_fp16.onnx"))
    model.reshape({port.any_name: [1, limit] for port in model.inputs})
    compiled = core.compile_model(model, "GPU", {
        "INFERENCE_PRECISION_HINT": "f16", "PERFORMANCE_HINT": "LATENCY",
        "CACHE_DIR": str(root / "compiled-cache"),
    })
    request = compiled.create_infer_request()
    load_ms = round((perf_counter() - started) * 1000)
    device = core.get_property("GPU", "FULL_DEVICE_NAME")
    threshold = config["thresholds"]["ai"]

    for body in bodies:
        chapter_started = perf_counter()
        segments = []
        for order, (text, start, ids) in enumerate(passages(body, tokenizer, config), 1):
            mapped = vocabulary_map[ids].astype(np.int64)
            padded = np.full((1, limit), config["pad_id"], dtype=np.int64)
            attention = np.zeros((1, limit), dtype=np.int64)
            padded[0, :len(ids)] = mapped
            attention[0, :len(ids)] = 1
            logits = request.infer({"input_ids": padded, "attention_mask": attention})[compiled.output(0)][0]
            exponent = np.exp(logits.astype(np.float64) - np.max(logits))
            ai = float(np.clip(1 - exponent[human_index] / exponent.sum(), 1e-6, 1 - 1e-6))
            letters = sum(char.isalpha() for char in text)
            is_chinese = len(HAN.findall(text)) * 5 >= max(letters, 1)
            features = (math.log(ai / (1 - ai)), float(is_chinese), math.log1p(len(text)))
            logit = calibration["intercept"] + sum(
                (value - mean) / scale * coef for value, mean, scale, coef in
                zip(features, calibration["mean"], calibration["scale"], calibration["coef"], strict=True)
            )
            score = 1 / (1 + math.exp(-logit))
            segments.append({"order": order, "score": score, "excerpt": text,
                             "start": start, "end": start + len(text)})

        total_chars = sum(len(row["excerpt"]) for row in segments)
        yield {
            "model":config["version"], "device":device, "load_ms":load_ms,
            "elapsed_ms":round((perf_counter() - chapter_started) * 1000),
            "score":sum(row["score"] * len(row["excerpt"]) for row in segments) / total_chars,
            "flagged":sum(row["score"] >= threshold for row in segments),
            "threshold":threshold, "segments":segments,
        }


def run_model(root, body):
    result = next(run_models(root, [body]))
    result["elapsed_ms"] += result["load_ms"]
    return result


if __name__ == "__main__":
    root = Path(sys.argv[1])
    payload = sys.stdin.buffer.read().decode("utf-8")
    if "--batch" in sys.argv[2:]:
        for report in run_models(root, json.loads(payload)):
            print(json.dumps(report, allow_nan=False), flush=True)
    else:
        print(json.dumps(run_model(root, payload), allow_nan=False))
