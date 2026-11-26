"""一次解码生成时间对齐的场景分析图、字幕条和 OCR 候选图。"""

import math
import tempfile
from pathlib import Path

import cv2
import numpy as np

from .common import VideoError, command, write_json


def decode_part(video, index, begin, end, folder, threads):
    folder.mkdir()
    seek = max(0, begin - 1)
    graph = (
        f"[0:{index}]split=3[a][b][c];"
        "[a]fps=6:start_time=0,scale=64:36,format=rgb24[an];"
        "[b]fps=2:start_time=0,crop=iw:ih*0.35:0:ih*0.65,scale=320:60,format=gray[st];"
        "[c]fps=2:start_time=0,scale='min(1280,iw)':-2[oc]"
    )
    command(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-threads",
            str(threads),
            "-ss",
            str(seek),
            "-t",
            str(end - seek + 0.5),
            "-i",
            str(video),
            "-filter_complex_threads",
            "1",
            "-filter_complex",
            graph,
            "-map",
            "[an]",
            "-threads",
            "1",
            "-f",
            "rawvideo",
            str(folder / "rgb"),
            "-map",
            "[st]",
            "-threads",
            "1",
            "-f",
            "rawvideo",
            str(folder / "gray"),
            "-map",
            "[oc]",
            "-threads",
            "1",
            "-q:v",
            "3",
            str(folder / "%06d.jpg"),
        ]
    )
    return begin, end, seek, folder


def score_frames(frames):
    scores = np.zeros(len(frames), dtype=np.float32)
    fractions = np.zeros_like(scores)
    # 分块计算，长片也只保留一个小块的浮点 HSV 数据。
    for first in range(1, len(frames), 128):
        batch = frames[first - 1 : first + 128]
        hsv = (
            cv2.cvtColor(batch.reshape(-1, 64, 3), cv2.COLOR_RGB2HSV).reshape(batch.shape).astype(np.float32)
        )
        h, s, v = (hsv[..., i] / k for i, k in enumerate((180, 255, 255)))
        hue = np.abs(np.diff(h, axis=0))
        dist = (
            0.5 * np.abs(np.diff(v, axis=0))
            + 0.3 * np.abs(np.diff(s, axis=0))
            + 0.2 * np.minimum(hue, 1 - hue) * 2 * (s[1:] + s[:-1]) / 2
        )
        scores[first : first + len(dist)] = 255 * dist.mean(axis=(1, 2))
        fractions[first : first + len(dist)] = (dist > 0.08).mean(axis=(1, 2))
    return scores, fractions


def pick_frames(scores, fractions):
    picked = []
    total = 0.0
    last_cut = -6
    for i, score in enumerate(scores):
        total += score
        neighbor = max(1, scores[i - 1] if i else 0, scores[i + 1] if i + 1 < len(scores) else 0)
        cut = score >= 12 and score > 2.5 * neighbor and fractions[i] >= 0.35 and i - last_cut >= 3
        if cut:
            last_cut = i
        reason = (
            "切点"
            if cut
            else "积分"
            if total >= 72
            else "兜底"
            if not picked or i - picked[-1][0] >= 120
            else ""
        )
        if reason:
            if picked and i - picked[-1][0] < 9:
                if score > scores[picked[-1][0]]:
                    picked[-1] = (i, reason)
            else:
                picked.append((i, reason))
            total = 0
    return picked


def analyze(video, probe, job, executor, slots, threads, *, segments=None):
    duration = probe["duration"]
    count = segments or (min(4, math.ceil(duration / 120)) if duration > 300 else 1)
    span = math.ceil(duration / count)
    images = job / "ocr"
    images.mkdir()
    with tempfile.TemporaryDirectory(prefix="decode-", dir=job) as tmp:
        tasks = [
            executor.submit(
                decode_part,
                video,
                probe["video_index"],
                start,
                min(start + span, duration),
                Path(tmp) / str(start),
                threads,
            )
            for start in range(0, math.ceil(duration), span)
        ]
        try:
            with (job / "analysis.rgb").open("wb") as rgb, (job / "strip.gray").open("wb") as gray:
                for task in tasks:
                    begin, end, seek, part = task.result()
                    for name, output, rate, size in [
                        ("rgb", rgb, 6, 64 * 36 * 3),
                        ("gray", gray, 2, 320 * 60),
                    ]:
                        with (part / name).open("rb") as stream:
                            stream.seek((begin - seek) * rate * size)
                            output.write(stream.read(math.ceil((end - begin) * rate) * size))
                    jpgs = sorted(part.glob("*.jpg"))[(begin - seek) * 2 : math.ceil((end - seek) * 2)]
                    for num, jpg in enumerate(jpgs, begin * 2):
                        jpg.replace(images / f"{num:06d}.jpg")
        finally:
            for task in tasks:
                if not task.cancel():
                    task.exception()
    jpgs = sorted(images.glob("*.jpg"))
    if not jpgs or not (job / "analysis.rgb").stat().st_size:
        raise VideoError("视频太短，未解码出可识别的画面。")
    rgb = np.memmap(job / "analysis.rgb", dtype=np.uint8, mode="r").reshape(-1, 36, 64, 3)
    gray = np.memmap(job / "strip.gray", dtype=np.uint8, mode="r").reshape(-1, 60, 320)
    scores, fractions = score_frames(rgb)
    picks = pick_frames(scores, fractions)
    keys = {min(len(jpgs) - 1, (i + 1) // 3) for i, _ in picks}
    selected = []
    for i, jpg in enumerate(jpgs):
        change = i < len(gray) and i > 0 and cv2.absdiff(gray[i], gray[i - 1]).mean() >= 6
        # 画面顶部也可能单独换用量字卡。即使底部字幕没动，至少每秒识别一幅。
        if i % 2 == 0 or i in keys or change or (i * 3 < len(scores) and scores[i * 3] >= 5):
            selected.append(jpg)
    write_json(
        job / "frames.json",
        {
            "fps": 6,
            "scores": scores.round(3).tolist(),
            "keyframes": [
                {
                    "time": i / 6,
                    "reason": reason,
                    "file": f"ocr/{jpgs[min(len(jpgs) - 1, (i + 1) // 3)].name}",
                }
                for i, reason in picks
            ],
        },
    )
    return selected, keys
