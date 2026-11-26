"""识别整帧，按位置和时间合并字幕、用量字卡，保留原始证据。"""

import itertools
import os
import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from hashlib import blake2s
from pathlib import Path

from .common import write_json


def init_ocr(threads):
    global _ocr
    os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    import cv2
    import psutil
    from rapidocr import RapidOCR

    cv2.setNumThreads(1)
    if os.name == "nt":
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    _ocr = RapidOCR(
        params={
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "Global.log_level": "warning",
        }
    )


def recognize(path):
    return list(_ocr(str(path)).txts or [])


def reread_row(image, bounds):
    """把易被横向压扁的长配料行按字间留白分开，再以原图像素识别。"""
    import numpy as np
    from PIL import ImageOps

    x, y, right, bottom = bounds
    crop = image.crop(
        (max(0, x - 2), max(0, y - 2), min(image.width, right + 3), min(image.height, bottom + 3))
    )
    gray = np.array(crop.convert("L"), dtype=float)
    background = np.median(np.concatenate((gray[0], gray[-1])))
    ink = (np.abs(gray - background) > 45).sum(axis=0) >= 2
    ends = np.flatnonzero(np.diff(np.r_[False, ~ink, False])).reshape(-1, 2)
    cuts = (
        [0]
        + [
            int((a + b) / 2)
            for a, b in ends
            if a > 0 and b < len(ink) and b - a >= max(5, crop.height * 0.20)
        ]
        + [crop.width]
    )
    pieces = []
    for left, right in itertools.pairwise(cuts):
        if right - left < 3:
            continue
        snippet = crop.crop((left, 0, right, crop.height))
        snippet = ImageOps.expand(snippet, border=4, fill=crop.getpixel((0, 0)))
        out = _ocr(snippet, use_det=False, use_cls=False, use_rec=True)
        if out.txts:
            pieces.append((out.txts[0], float(out.scores[0])))
    if not pieces:
        return "", 0.0
    return " ".join(t for t, _ in pieces), sum(c * len(t) for t, c in pieces) / max(
        1, sum(len(t) for t, _ in pieces)
    )


def read_frame(path):
    from PIL import Image

    result = _ocr(str(path), use_det=True, use_cls=True, use_rec=True)
    boxes = []
    with Image.open(path) as im:
        width, height = im.size
        all_boxes = getattr(result, "boxes", None)
        for text, conf, points in zip(
            getattr(result, "txts", None) or (),
            getattr(result, "scores", None) or (),
            all_boxes if all_boxes is not None else (),
        ):
            x, y, right, bottom = map(
                int, (points[:, 0].min(), points[:, 1].min(), points[:, 0].max(), points[:, 1].max())
            )
            if right - x > 10 * (bottom - y) and (
                conf < 0.85 or len(text) * max(1, bottom - y) < (right - x) * 0.45
            ):
                revised, score = reread_row(im, (x, y, right, bottom))
                if score > conf and len(revised) > len(text):
                    text, conf = revised, score
            boxes.append(
                {
                    "text": text,
                    "confidence": round(float(conf), 4),
                    "box": [
                        round(x / width, 4),
                        round(y / height, 4),
                        round(right / width, 4),
                        round(bottom / height, 4),
                    ],
                }
            )
    return {"time": int(path.stem) / 2, "file": "ocr/" + path.name, "boxes": boxes}


def comparable(text):
    return "".join(c.lower() for c in unicodedata.normalize("NFKC", text) if c.isalnum())


def same_text(a, b):
    if a == b:
        return True
    if re.findall(r"\d+(?:[.,]\d+)?", a) != re.findall(r"\d+(?:[.,]\d+)?", b):
        return False
    # 短原料名和数量必须严格区分，例如白糖与白醋、5g 与 5kg。
    if min(len(a), len(b)) < 8 or re.search(r"\d", a + b):
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.85


def frame_lines(frame):
    good = [b for b in frame["boxes"] if b["confidence"] >= 0.6 and comparable(b["text"])]
    good.sort(key=lambda b: (b["box"][1], b["box"][0]))
    lines = []
    # OCR 有时把“原料”和紧邻的“200g”分成两个框。同一行、距离足够近时才能配对。
    for b in good:
        x, y, right, bottom = b["box"]
        found = None
        for row in lines:
            a, top, end, bot = row["box"]
            overlap = min(bot, bottom) - max(top, y)
            if overlap > 0.55 * min(bottom - y, bot - top) and max(x - end, a - right) <= 0.045:
                found = row
                break
        if found is None:
            lines.append({"box": list(b["box"]), "pieces": [(x, b["text"])], "confidence": b["confidence"]})
        else:
            a, top, end, bot = found["box"]
            found["box"] = [min(a, x), min(top, y), max(end, right), max(bot, bottom)]
            found["pieces"].append((x, b["text"]))
            found["confidence"] = min(found["confidence"], b["confidence"])
    for row in lines:
        text = " ".join(word for _, word in sorted(row["pieces"]))
        if len(comparable(text)) < 2:
            continue
        a, top, end, bot = row["box"]
        yield {
            "text": text,
            "source": "字幕" if (top + bot) / 2 >= 0.65 else "画面文字",
            "y": (top + bot) / 2,
            "x": (a + end) / 2,
            "confidence": row["confidence"],
        }


def merge_frames(frames, duration):
    occurrences = defaultdict(list)
    rows = []
    active = []
    for frame in frames:
        timestamp = frame["time"]
        active = [a for a in active if timestamp - a["end"] <= 1.1]
        for item in frame_lines(frame):
            key = comparable(item["text"])
            occurrences[key].append(timestamp)
            match = next(
                (
                    a
                    for a in active
                    if a["source"] == item["source"]
                    and abs(a["y"] - item["y"]) < 0.08
                    and abs(a["x"] - item["x"]) < 0.22
                    and same_text(a["key"], key)
                ),
                None,
            )
            if match:
                match["end"] = min(duration, timestamp + 0.5)
                if item["confidence"] > match["confidence"]:
                    match.update(
                        text=item["text"], confidence=item["confidence"], file=frame["file"], key=key
                    )
            else:
                match = {
                    **item,
                    "key": key,
                    "start": timestamp,
                    "end": min(duration, timestamp + 0.5),
                    "file": frame["file"],
                }
                active.append(match)
                rows.append(match)

    def watermark(row):
        key = row["key"]
        if "bilibili" in key or "哔哩哔哩" in key:
            return True
        times = occurrences[key]
        return (
            row["y"] < 0.20
            and (row["x"] < 0.25 or row["x"] > 0.7)
            and not re.search(r"\d", key)
            and len(times) > 0.4 * len(frames)
            and times[-1] - times[0] > duration / 2
        )

    return [
        {k: r[k] for k in ("start", "end", "source", "text", "file", "confidence")}
        for r in rows
        if not watermark(r)
    ]


def scan_frames(job, duration, selected, keys, pool, keep):
    unique, ordered = {}, []
    for jpg in selected:
        digest = blake2s(jpg.read_bytes()).digest()
        unique.setdefault(digest, jpg)
        ordered.append((digest, jpg))
    results = {}
    for n, (digest, frame) in enumerate(zip(unique, pool.map(read_frame, unique.values(), chunksize=2)), 1):
        results[digest] = frame
        if n % 100 == 0:
            print(f"OCR {job.name}　{n}/{len(unique)} 幅不同画面", flush=True)
    frames = [
        {**results[digest], "time": int(jpg.stem) / 2, "file": "ocr/" + jpg.name} for digest, jpg in ordered
    ]
    lines = merge_frames(frames, duration)
    write_json(job / "ocr.json", {"frames": frames, "lines": lines})
    if not keep:
        retained = {Path(l["file"]).name for l in lines} | {f"{i:06d}.jpg" for i in keys}
        for path in (job / "ocr").glob("*.jpg"):
            if path.name not in retained:
                path.unlink()
    return lines
