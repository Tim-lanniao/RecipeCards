"""选取 B 站分集、解析下载器附带的中文字幕与作者简介。"""

import html
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

from .common import VideoError


def bili_url(value):
    value = str(value).strip()
    if re.fullmatch(r"BV[0-9a-zA-Z]{10}(?:\?p=\d+)?", value):
        return "https://www.bilibili.com/video/" + value
    match = re.search(r"https?://[^\s<>【】]+|(?<!\w)b23\.tv/[A-Za-z0-9]+", value)
    if match:
        url = match[0].rstrip("。），,)")
        if not url.startswith("http"):
            url = "https://" + url
        host = urlsplit(url).hostname or ""
        if host == "b23.tv" or host == "bilibili.com" or host.endswith(".bilibili.com"):
            return url
        raise VideoError("网络链接仅支持 B 站视频或 b23.tv 短链接。")
    return None


def sidecars(video):
    stem = video.stem.casefold()
    bare = re.sub(r" \(\d+\)$", "", stem)

    def suffix(p):
        name = p.stem.casefold()
        for base in dict.fromkeys((stem, bare)):
            if name == base or name.startswith(base + "."):
                return name[len(base) :].lstrip(".")
        return None

    subtitles, nfos = [], []
    for p in video.parent.iterdir():
        if p.suffix.lower() not in (".srt", ".vtt", ".nfo") or not p.is_file():
            continue
        language = suffix(p)
        if language is None:
            continue
        if p.suffix.lower() == ".nfo":
            nfos.append(p)
            continue
        chinese = re.search(r"zh\b|zh[-_]|中文|汉语|漢語|简体|簡體|繁体|繁體", language)
        ai = re.search("ai[-_. ]|自动|自動|生成|机器", language)
        if chinese or not language:
            subtitles.append((2 if ai else 0 if chinese else 1, str(p), p, bool(ai)))
    sub = min(subtitles) if subtitles else None
    return (sub[2] if sub else None, sub[3] if sub else False, min(nfos) if nfos else None)


def read_subtitles(path, ai, duration):
    body = path.read_text(encoding="utf-8-sig").replace("\r", "")
    clock = r"((?:\d+:)?\d+:\d+[.,]\d+)"

    def seconds(value):
        total = 0.0
        for part in value.replace(",", ".").split(":"):
            total = total * 60 + float(part)
        return total

    lines = []
    for cue in re.split(r"\n\s*\n", body):
        m = re.search(clock + r"\s*-->\s*" + clock + r"[^\n]*\n(.+)", cue, re.DOTALL)
        if not m:
            continue
        start, end = seconds(m[1]), min(duration, seconds(m[2]))
        text = " ".join(html.unescape(re.sub("<[^>]*>", "", m[3])).split())
        if text and 0 <= start < end:
            lines.append(
                {
                    "start": start,
                    "end": end,
                    "text": text,
                    "source": "旁白",
                    "origin": "B站AI字幕" if ai else "字幕文件",
                }
            )
    return lines


def local_source(video):
    video = Path(video).expanduser().resolve()
    if not video.is_file():
        raise VideoError(f"找不到本地视频：{video}")
    sub, ai, nfo = sidecars(video)
    source = {"path": str(video), "title": video.stem}
    if sub:
        source.update(subtitle=str(sub), subtitle_ai=ai)
    if nfo:
        source["nfo"] = str(nfo)
        try:
            tree = ET.parse(nfo).getroot()
            source.update(
                title=tree.findtext("title") or video.stem,
                description=html.unescape(tree.findtext("plot") or "").strip(),
                tags=[tag.text.strip() for tag in tree.findall("tag") if tag.text and tag.text.strip()],
            )
        except ET.ParseError:
            print(f"元数据格式无效，继续处理视频：{nfo.name}", flush=True)
    return source


def wait_file(client, task_id, timeout=1800):
    deadline = time.monotonic() + timeout
    while True:
        info = client.call("get_task_status", task_id=task_id)
        state = str(info.get("status", "")).lower()
        if state == "completed":
            path = Path(info.get("file_path") or "")
            if not path.is_file():
                raise VideoError("Bili23 记录已完成，但下载文件已移走。")
            return path
        if (
            any(s in state for s in ("fail", "error", "cancel", "pause", "abort"))
            or time.monotonic() >= deadline
        ):
            raise VideoError(f"Bili23 下载未完成（{state}），请查看下载器。")
        time.sleep(2)


def download_sources(client, url, all_parts=False):
    parsed = client.call("parse_url", url=url, limit=500)
    episodes = parsed.get("episodes", [])
    if all_parts and len(episodes) < parsed.get("total", len(episodes)):
        raise VideoError("此合集超出 Bili23 一次可返回的 500 集，请分集导入。")
    if not all_parts:
        target = parsed.get("link_target_episode_id")
        episodes = (
            [e for e in episodes if str(e["episode_id"]) == str(target) or e.get("is_link_target")]
            if target is not None or any(e.get("is_link_target") for e in episodes)
            else episodes[:1]
        )
    if not episodes:
        raise VideoError("Bili23 没有返回链接对应的分集。")
    available = parsed.get("available", {})
    quality = next(
        (q for q in ("720P", "1080P", "1080P+", "1080P60", "4K") if q in available.get("video_quality", [])),
        "auto",
    )
    options = {
        "media": "video+audio",
        "container": "mp4",
        "video_quality": quality,
        "video_codec": "AVC/H.264" if "AVC/H.264" in available.get("video_codec", []) else "auto",
        "subtitle": True,
        "subtitle_format": "srt",
        "subtitle_languages": [],
        "metadata": True,
        "metadata_format": "nfo",
        "danmaku": False,
        "cover": False,
    }
    for episode in episodes:
        # 一次创建一个任务以明确分集归属。解析结果在下载器中共享，下一条 URL 须等本条提交完。
        args = {"episode_ids": [str(episode["episode_id"])], "options": options}
        result = client.call("create_download", **args)
        tasks = result.get("tasks", [])
        if not tasks and result.get("duplicates"):
            candidates = client.call("list_tasks", state="all", limit=200)["tasks"]
            tasks = [r for r in candidates if r.get("title") in result["duplicates"]]
            if len(tasks) > 1:
                raise VideoError("Bili23 里有多个同名下载，请从本地文件导入正确的一项。")
        if len(tasks) != 1:
            raise VideoError(f"Bili23 未找到分集 {episode['title']} 对应的下载任务。")
        path = wait_file(client, tasks[0]["task_id"])
        if path.suffix.lower() in (".m4a", ".mp3", ".wav", ".flac", ".aac"):
            new = client.call("create_download", redownload=True, **args)
            path = wait_file(client, new["tasks"][0]["task_id"])
        source = local_source(path)
        source.update(
            title=episode["title"],
            bvid=episode.get("bvid", ""),
            url=url,
            part=episode.get("number"),
            episode_id=episode["episode_id"],
        )
        yield source
