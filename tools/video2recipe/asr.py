"""探测本地视频，运行共享 GPU 上的 Whisper，并保留带时间的原始证据。"""

import json
import math
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

from filelock import FileLock, Timeout

from .common import GPU_LOCK, STOP_CMD, VideoError, command, model_ids, write_json


def probe_video(video):
    raw = json.loads(
        command(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(video)])
    )
    streams = raw["streams"]
    visual = next(
        (
            s
            for s in streams
            if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if visual is None:
        raise VideoError("输入文件没有视频画面。")
    duration = float(raw["format"].get("duration") or visual.get("duration") or 0)
    if not math.isfinite(duration) or duration <= 0:
        raise VideoError("ffprobe 无法确定视频时长。")
    return {
        "duration": duration,
        "width": visual["width"],
        "height": visual["height"],
        "frame_rate": visual["avg_frame_rate"],
        "video_index": visual["index"],
        "has_audio": any(s["codec_type"] == "audio" for s in streams),
    }


def stamp(seconds):
    minutes, sec = divmod(int(seconds), 60)
    return f"{minutes:02d}:{sec:02d}"


def make_timeline(raw, duration, *, allow_empty=False):
    lines = []
    for seg in sorted(raw.get("segments", []), key=lambda s: s["start"]):
        text = " ".join(seg["text"].split())
        start, end = max(0, seg["start"]), min(duration, seg["end"])
        if (
            seg.get("no_speech_prob", 0) > 0.6
            and seg.get("avg_logprob", 0) < -1
            or seg.get("compression_ratio", 0) > 2.4
            or not text
            or end <= start
        ):
            continue
        if lines and lines[-1]["text"] == text:
            continue
        lines.append(
            {"id": f"S{len(lines) + 1:03}", "start": start, "end": end, "source": "旁白", "text": text}
        )
    if not lines and not allow_empty:
        raise VideoError("没有识别到可用旁白。请使用有清晰中文解说的视频。")
    return lines


def render_timeline(lines):
    return "\n".join(
        f"[{s['id']} {stamp(s['start'])}–{stamp(s['end'])}] {s['source']}"
        + (f"（{s['origin']}）" if s.get("origin") else "")
        + "："
        + " ".join(s["text"].split())
        for s in lines
    )


def transcribe_many(audios, model, output_dir):
    whisper = shutil.which("whisper") or shutil.which("whisper.exe")
    if not whisper:
        raise VideoError("找不到 whisper.exe，请将已安装的 Whisper 命令行加入 PATH。")
    cache = Path.home() / ".cache" / "whisper"
    weights = "large-v3-turbo.pt" if model == "turbo" else "large-v3.pt"
    if not (cache / weights).is_file():
        raise VideoError(f"找不到本地 Whisper 权重：{cache / weights}")
    try:
        with FileLock(str(GPU_LOCK), timeout=0):
            if model_ids() is not None:
                raise VideoError(f"千问正在占用 GPU，请先停止测试服务再转写：{STOP_CMD}")
            free = int(
                command(
                    ["nvidia-smi", "-i", "0", "--query-gpu=memory.free", "--format=csv,noheader,nounits"]
                ).strip()
            )
            required = (8 if model == "turbo" else 12) * 1024
            if free < required:
                raise VideoError(f"GPU 0 空闲 {free} MiB，{model} 需要 {required} MiB。")
            args = [
                whisper,
                *map(str, audios),
                "--model",
                model,
                "--model_dir",
                str(cache),
                "--device",
                "cuda:0",
                "--fp16",
                "True",
                "--language",
                "zh",
                "--task",
                "transcribe",
                "--threads",
                "2",
                "--output_format",
                "json",
                "--output_dir",
                str(output_dir),
                "--verbose",
                "False",
                "--condition_on_previous_text",
                "False",
                "--initial_prompt",
                "以下是普通话做菜视频，用简体中文。生抽、老抽、料酒、蚝油、白糖、克、毫升、勺、小火、中火、大火。",
            ]
            env = dict(
                os.environ,
                CUDA_DEVICE_ORDER="PCI_BUS_ID",
                CUDA_VISIBLE_DEVICES="0",
                PYTHONUTF8="1",
                PYTHONIOENCODING="utf-8",
            )
            command(args, env=env)
    except Timeout as exc:
        raise VideoError("GPU 0 已被其他任务锁定，请在该任务结束后重试。") from exc
    # Whisper 可能在跳过某项后仍返回 0，调用者逐条检查 JSON。
    return [output_dir / (audio.stem + ".json") for audio in audios]


def transcribe(audio, model):
    (output,) = transcribe_many([audio], model, audio.parent)
    if not output.is_file():
        raise VideoError("Whisper 没有生成转写 JSON。")
    return output


def new_job(source, root, model):
    video = Path(source["path"])
    root.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w.-]+", "_", video.stem)[:42]
    prefix = f"{stem}-{datetime.now():%Y%m%d-%H%M%S}-"
    job = Path(tempfile.mkdtemp(prefix=prefix, dir=root)).resolve()
    print(f"工作目录 {job}", flush=True)
    source.update(id=uuid.uuid4().hex[:12], model=model)
    write_json(job / "source.json", source)
    write_json(job / ".video2recipe-job.json", {"root": str(root.resolve()), "id": source["id"]})
    return job


def extract_audio(video, audio):
    command(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-threads",
            "2",
            "-i",
            str(video),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(audio),
        ]
    )


def prepare(video, root, model="large-v3", keep=False):
    from .pipeline import prepare_many

    jobs, errors = prepare_many([video], root, model, keep)
    if errors:
        raise VideoError("\n".join(errors))
    return jobs[0]
