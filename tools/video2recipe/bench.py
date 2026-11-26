"""M0 校准。用同一组真实视频帧、十分钟解码负载比较共享 CPU 配额。"""

import base64
import io
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import psutil
from PIL import Image

from .asr import probe_video
from .common import (
    MODEL,
    VideoError,
    command,
    local_api,
    require_model,
    update_calibration,
)
from .ocr import init_ocr, recognize


def sample_frames(video, probe, folder, count):
    pattern = str(folder / "%03d.jpg")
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
            f"0:{probe['video_index']}",
            "-an",
            "-filter_threads",
            "1",
            "-vf",
            f"fps={count / probe['duration']:.10f}:round=up,scale='min(1280,iw)':-2",
            "-frames:v",
            str(count),
            "-q:v",
            "3",
            "-threads",
            "1",
            pattern,
        ]
    )
    frames = sorted(folder.glob("*.jpg"))
    if not frames:
        raise VideoError("FFmpeg 未提取到可测试的画面。")
    return frames


def decode_pass(video, duration, workers, slots):
    def segment(index):
        length = duration / workers
        command(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-threads",
                str(slots // workers),
                "-ss",
                f"{index * length:.4f}",
                "-t",
                f"{length:.4f}",
                "-i",
                str(video),
                "-map",
                "0:V:0",
                "-an",
                "-sn",
                "-filter_threads",
                "1",
                "-vf",
                "fps=2,scale='min(1280,iw)':-2",
                "-threads",
                "1",
                "-f",
                "null",
                "-",
            ]
        )

    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(segment, range(workers)))
    return round(time.monotonic() - start, 3)


def cpu_bench(video, probe, folder):
    physical = psutil.cpu_count(logical=False) or 2
    if physical < 2:
        raise VideoError("联合解码和 OCR 校准需要至少两个物理核。")
    reserved = min(4, physical - 2)
    budget = physical - reserved
    decode_slots = min(8, budget // 2)
    ocr_slots = budget - decode_slots
    frames = sample_frames(video, probe, folder, 50)
    decode_video = video
    if probe["duration"] < 600:
        decode_video = folder / "decode-600s.mkv"
        command(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-stream_loop",
                "-1",
                "-i",
                str(video),
                "-map",
                f"0:{probe['video_index']}",
                "-t",
                "600",
                "-c:v",
                "copy",
                "-an",
                str(decode_video),
            ]
        )
    decode_rows = []
    for workers in (1, 2, 4, 8):
        if workers <= decode_slots:
            seconds = decode_pass(decode_video, 600, workers, decode_slots)
            decode_rows.append({"workers": workers, "threads": decode_slots // workers, "seconds": seconds})
            print(f"解码 {workers} 段，{seconds} 秒", flush=True)
    best_decode = min(decode_rows, key=lambda row: row["seconds"])
    ocr_rows = []
    for workers in sorted({1, min(4, ocr_slots), min(6, ocr_slots), ocr_slots}):
        threads = ocr_slots // workers
        with ProcessPoolExecutor(workers, initializer=init_ocr, initargs=(threads,)) as pool:
            list(pool.map(recognize, [frames[0]] * workers))
            with ThreadPoolExecutor(1) as background:
                start = time.monotonic()
                decode = background.submit(
                    decode_pass, decode_video, 600, best_decode["workers"], decode_slots
                )
                results = list(pool.map(recognize, frames))
                ocr_s = time.monotonic() - start
                decode_s = decode.result()
        row = {
            "workers": workers,
            "threads": threads,
            "ocr_s": round(ocr_s, 3),
            "frames_per_s": round(len(frames) / ocr_s, 3),
            "decode_s": decode_s,
            "joint_s": round(max(ocr_s, decode_s), 3),
        }
        print(f"OCR {workers}×{threads} 加解码，{row}", flush=True)
        ocr_rows.append(row)
    # 保留位置与实际识别文字，便于用原片人工复核。
    examples = [{"frame": i + 1, "text": value} for i, value in enumerate(results) if value]
    if not examples:
        raise VideoError("50 张采样帧均未识别到文字，请换一段带字卡或屏幕字幕的做菜视频。")
    return {
        "physical_cores": physical,
        "reserved": reserved,
        "decode_slots": decode_slots,
        "ocr_slots": ocr_slots,
        "frames": len(frames),
        "decode_video_s": 600,
        "decode_profiles": decode_rows,
        "joint_profiles": ocr_rows,
        "recommended_decode": best_decode,
        "recommended_ocr": min(ocr_rows, key=lambda row: row["joint_s"]),
        "recognized_frames": len(examples),
        "examples": examples[:5],
        "frequent_text": Counter(s for row in examples for s in row["text"]).most_common(5),
    }


def image_bench(frame):
    require_model()
    prompt = "简短描述图中的烹饪画面。"
    measurements = []
    with Image.open(frame) as original:
        for size in [None, (560, 315), (798, 450), (1120, 630)]:
            content = [{"type": "text", "text": prompt}]
            if size:
                buf = io.BytesIO()
                original.resize(size, Image.Resampling.LANCZOS).save(buf, format="JPEG", quality=88)
                url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
                content.append({"type": "image_url", "image_url": {"url": url}})
            result = local_api(
                "/chat/completions",
                {
                    "model": MODEL,
                    "messages": [{"role": "user", "content": content}],
                    "temperature": 0,
                    "max_tokens": 32,
                    "chat_template_kwargs": {"enable_thinking": False},
                },
                timeout=300,
            )
            n = result["usage"]["prompt_tokens"]
            measurements.append(
                {
                    "size": size,
                    "prompt_tokens": n,
                    "extra_tokens": n - measurements[0]["prompt_tokens"] if measurements else 0,
                }
            )
            print(f"图片 {size or '无图'}：输入 {n} token", flush=True)
    return measurements


def benchmark(video, root, qwen_only=False):
    probe = probe_video(video)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bench-", dir=root) as temp:
        folder = Path(temp)
        if qwen_only:
            result = image_bench(sample_frames(video, probe, folder, 1)[0])
            update_calibration(root, {"image_usage": result})
        else:
            result = cpu_bench(video, probe, folder)
            update_calibration(root, {"cpu": {**result, "source": video.name}})
    print(f"校准结果 {root / 'calibration.json'}")
