"""跨视频共享解码、OCR 进程池，先准备全部证据，再独占 GPU 整理。"""

import shutil
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import psutil
from filelock import FileLock

from . import asr
from .bili import BiliClient
from .common import (
    START_CMD,
    STOP_CMD,
    WORK_ROOT,
    VideoError,
    command,
    model_ids,
    read_json,
    require_model,
    write_json,
)
from .evidence import mark_reference_images
from .frames import analyze
from .ocr import init_ocr, scan_frames
from .source import bili_url, download_sources, local_source, read_subtitles


def quotas(root):
    cores = psutil.cpu_count(logical=False) or 4
    budget = max(2, cores - min(4, max(0, cores - 2)))
    decode = min(8, max(1, budget // 2))
    available = budget - decode
    p = root / "calibration.json"
    cpu = read_json(p).get("cpu", {}) if p.is_file() else {}
    d = cpu.get("recommended_decode", {})
    o = cpu.get("recommended_ocr", {})
    dw = max(1, min(decode, int(d.get("workers", 2))))
    ow = max(1, min(available, int(o.get("workers", 4))))
    return {
        "decode_workers": dw,
        "decode_threads": max(1, min(decode // dw, int(d.get("threads", 4)))),
        "ocr_workers": ow,
        "ocr_threads": max(1, min(available // ow, int(o.get("threads", 3)))),
    }


def visual_work(job, decoders, pool, limits, keep):
    start = time.time()
    files, keys = analyze(
        job.video, job.probe, job.path, decoders, limits["decode_workers"], limits["decode_threads"]
    )
    decoded = time.time()
    lines = scan_frames(job.path, job.probe["duration"], files, keys, pool, keep)
    return lines, {
        "visual_start": start,
        "visual_end": time.time(),
        "decode_s": round(decoded - start, 3),
        "ocr_s": round(time.time() - decoded, 3),
        "ocr_frames": len(files),
    }


@dataclass
class Job:
    path: Path
    video: Path
    source: dict
    probe: dict
    visual: object = None
    lines: list = field(default_factory=list)
    audio: Path | None = None
    timings: dict = field(default_factory=dict)
    error: str = ""


def prepare_many(inputs, root, model="large-v3", keep=False, asr_mode="auto", all_parts=False, session=None):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    limits = quotas(root)
    jobs, errors = [], []
    bili = None
    with ExitStack() as stack:
        decoders = stack.enter_context(ThreadPoolExecutor(limits["decode_workers"]))
        pool = stack.enter_context(
            ProcessPoolExecutor(
                limits["ocr_workers"], initializer=init_ocr, initargs=(limits["ocr_threads"],)
            )
        )
        coordinator = stack.enter_context(ThreadPoolExecutor(limits["decode_workers"] + 1))
        for item in inputs:
            job = None
            try:
                url = bili_url(item)
                if url and bili is None:
                    WORK_ROOT.mkdir(parents=True, exist_ok=True)
                    bili = BiliClient.installed()
                    if not bili.call("get_login_status").get("logged_in"):
                        print("Bili23 尚未登录，按当前可用的画质和字幕下载。", flush=True)
                if url:
                    # Bili23 keeps one shared parse selection; protect it until this URL's tasks are created.
                    with FileLock(str(WORK_ROOT / ".bili-parse.lock"), timeout=0):
                        sources = list(download_sources(bili, url, all_parts))
                else:
                    sources = [local_source(item)]
                for source in sources:
                    job = None
                    video = Path(source["path"])
                    started = time.monotonic()
                    probe = asr.probe_video(video)
                    path = asr.new_job(source, root, model)
                    write_json(path / "probe.json", probe)
                    job = Job(path, video, source, probe)
                    job.visual = coordinator.submit(visual_work, job, decoders, pool, limits, keep)
                    jobs.append(job)
                    if asr_mode == "auto" and source.get("subtitle"):
                        job.lines = read_subtitles(
                            Path(source["subtitle"]), source["subtitle_ai"], probe["duration"]
                        )
                        if job.lines:
                            write_json(path / "subtitle.json", job.lines)
                    if not job.lines and probe["has_audio"]:
                        audio = path / (source["id"] + ".wav")
                        # 每段占一个共享名额，抽音频也经过同一执行器。
                        decoders.submit(asr.extract_audio, video, audio).result()
                        job.audio = audio
                    job.timings["probe_extract_s"] = round(time.monotonic() - started, 3)
                    job = None
            except (OSError, ValueError, VideoError) as exc:
                if job and job.visual:
                    job.error = str(exc)
                else:
                    errors.append(f"{item}：{exc}")
                print(f"{item}：{exc}", flush=True)
        audio_jobs = [j for j in jobs if j.audio and not j.error]
        asr_window = None
        if audio_jobs:
            if session:
                session.before_asr()
            with tempfile.TemporaryDirectory(prefix="asr-", dir=root) as temp:
                start = time.time()
                try:
                    outputs = asr.transcribe_many([j.audio for j in audio_jobs], model, Path(temp))
                    for job, output in zip(audio_jobs, outputs, strict=True):
                        if not output.is_file():
                            job.error = "Whisper 跳过了此音轨，未生成转写结果"
                            continue
                        output.replace(job.path / "asr.json")
                        job.lines = asr.make_timeline(
                            read_json(job.path / "asr.json"), job.probe["duration"], allow_empty=True
                        )
                        if not keep:
                            job.audio.unlink()
                except (VideoError, OSError) as exc:
                    for job in audio_jobs:
                        job.error = str(exc)
                finish = time.time()
                asr_window = (start, finish)
                for job in audio_jobs:
                    job.timings.update(asr_start=start, asr_end=finish, asr_s=round(finish - start, 3))
        ready = []
        for job in jobs:
            try:
                visual, timings = job.visual.result()
                if job.error:
                    raise VideoError(job.error)
                lines = mark_reference_images(sorted(job.lines + visual, key=lambda row: row["start"]))
                desc = " ".join(job.source.get("description", "").split())
                if desc.strip("-— "):
                    lines.insert(0, {"start": 0, "end": 0, "source": "简介", "text": desc})
                if not lines:
                    raise VideoError("这段视频没有可用的旁白、字幕或画面文字。")
                for i, line in enumerate(lines, 1):
                    line["id"] = f"S{i:03}"
                (job.path / "timeline.txt").write_text(asr.render_timeline(lines) + "\n", encoding="utf-8")
                timing = {**job.timings, **timings}
                overlap = (
                    max(
                        0,
                        min(asr_window[1], timing["visual_end"]) - max(asr_window[0], timing["visual_start"]),
                    )
                    if asr_window
                    else 0
                )
                write_json(
                    job.path / "prepare.json",
                    {
                        "probe_extract_s": timing.get("probe_extract_s", 0),
                        "asr_s": timing.get("asr_s", 0),
                        "whisper_threads": 2 if job.audio else 0,
                        "lines": lines,
                        "limits": limits,
                        "timings": timing,
                        "overlap_s": round(overlap, 3),
                    },
                )
                print(f"证据就绪 {job.path}", flush=True)
                ready.append(job.path)
            except (OSError, ValueError, RuntimeError, VideoError) as exc:
                errors.append(f"{job.path}：{exc}")
    return ready, errors


class ModelSession:
    def __init__(self, managed):
        self.managed = managed
        self.restore = False
        self.started = False

    def before_asr(self):
        if self.managed and model_ids() is not None:
            require_model()
            print("暂停本机千问以转写旁白。", flush=True)
            command([STOP_CMD])
            self.restore = True

    def ensure(self):
        if self.managed and model_ids() is None:
            print("正在启动本机千问。", flush=True)
            command([START_CMD])
            self.started = True
            until = time.monotonic() + 60
            while model_ids() is None and time.monotonic() < until:
                time.sleep(1)
        require_model()

    def finish(self):
        if self.restore:
            if model_ids() is None:
                command([START_CMD])
        elif self.started:
            command([STOP_CMD])


@contextmanager
def service_session(managed):
    s = ModelSession(managed)
    with ExitStack() as stack:
        if managed:
            WORK_ROOT.mkdir(parents=True, exist_ok=True)
            stack.enter_context(FileLock(str(WORK_ROOT / ".managed-qwen.lock"), timeout=0))
        try:
            yield s
        finally:
            s.finish()


def clean_job(job):
    job = Path(job).resolve()
    marker = job / ".video2recipe-job.json"
    if not marker.is_file():
        raise VideoError("此目录没有视频工具创建的任务标记，无法清理。")
    meta = read_json(marker)
    source = read_json(job / "source.json")
    if (
        Path(meta["root"]).resolve() != job.parent
        or meta["id"] != source["id"]
        or Path(source["path"]).resolve().is_relative_to(job)
    ):
        raise VideoError("任务目录或原视频位置不符合清理条件。")
    shutil.rmtree(job)
