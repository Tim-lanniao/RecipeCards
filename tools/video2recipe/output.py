"""复用桌面程序的格式写入草稿，并留下可逐项回看的核对记录。"""

import re
from pathlib import Path

from filelock import FileLock, Timeout

from RecipeCards.model import Recipe, Settings, Store

from .asr import stamp
from .common import VideoError, read_json, write_json
from .evidence import apply_evidence, mark_reference_images, normalize
from .qwen import generate, review_trials, trial_context, validate


def make_recipe(data, checks, source):
    groups = {"": []}
    pending = list(data["unknowns"])
    for ing, check in zip(data["ingredients"], checks, strict=True):
        groups.setdefault(ing["group"].strip(), []).append(f"{check['name']} | {check['amount']}")
        if check["status"] == "待核":
            pending.append(f"{check['name']}的用量未能与引用的文字对应，请查核对报告。")
    ingredients = []
    for group, items in groups.items():
        if group:
            ingredients.append(f"【{group}】")
        ingredients.extend(items)
    video = Path(source["path"])
    return Recipe(
        id=source["id"],
        title=data["title"].strip() or video.stem,
        category=data["category"],
        servings=data["servings"],
        prep_time=data["prep_time"],
        cook_time=data["cook_time"],
        ingredients="\n".join(ingredients),
        prep="\n".join(data["prep"]),
        steps="\n".join(data["steps"]),
        tips="\n".join([*data["tips"], *(f"待核对：{u}" for u in pending)]),
        source=(
            f"B站 {source['bvid']}：{source.get('title', video.stem)}"
            if source.get("bvid")
            else f"视频：{video.name}"
        )
        + "（自动整理，待核对）",
    )


def render_report(recipe, checks, source, preparation, metrics):
    out = [
        f"# {recipe.title} · 菜谱核对报告",
        "",
        f"视频文件　{source['path']}",
        (
            f"转写模型　{source['model']}，CPU 配额 {preparation['whisper_threads']} 线程"
            if preparation["whisper_threads"]
            else "语音转写跳过。本次使用已有字幕或画面文字。"
        ),
        f"探测与提取音轨 {preparation['probe_extract_s']} 秒，转写 {preparation['asr_s']} 秒。",
        "",
    ]
    if source.get("url"):
        out.append(f"[B 站原片]({source['url']})")
    if "limits" in preparation:
        t = preparation["timings"]
        l = preparation["limits"]
        out.append(
            f"解码 {l['decode_workers']}×{l['decode_threads']}，OCR {l['ocr_workers']}×{l['ocr_threads']}。"
            f"解码 {t['decode_s']} 秒，OCR {t['ocr_s']} 秒，抽取 {t['ocr_frames']} 幅候选画面。"
            f"本批 GPU 转写与本片画面处理重叠 {preparation['overlap_s']} 秒。"
        )
    for i, metric in enumerate(metrics, 1):
        usage = metric["usage"]
        stage = {"notes": "分段笔记", "recipe": "菜谱汇总", "review": "试做与火候复核"}.get(
            metric.get("stage"), "菜谱汇总"
        )
        visual = "，附关键帧拼图" if metric.get("image") else ""
        reused = "，复用已存笔记" if metric.get("cached") else ""
        out.append(
            f"千问请求 {i}（{stage}{visual}{reused}）用时 {metric['seconds']} 秒，整机 CPU 平均 {metric['system_cpu_pct']}%，"
            f"输入 {usage.get('prompt_tokens', '?')} token，输出 {usage.get('completion_tokens', '?')} token。"
        )
    out.extend(["", "## 原料用量及出处", ""])
    for entry in checks:
        line = entry["line"]
        evidence = (
            f" · {line['id']} [{stamp(line['start'])}–{stamp(line['end'])}] {line['text']}" if line else ""
        )
        if line and line.get("file"):
            evidence += f" [查看字卡]({line['file']})"
        out.append(f"- {entry['name']}　{entry['amount']}　{entry['status']}{evidence}")
        for alt in entry.get("alternatives", []):
            r = alt["line"]
            link = f" [查看字卡]({r['file']})" if r.get("file") else ""
            out.append(f"  - 另见 {alt['amount']}，{r['id']} [{stamp(r['start'])}] {r['text']}{link}")
    if recipe.tips:
        out.extend(["", "## 提示与待核对项", "", recipe.tips])
    return "\n".join(out) + "\n"


def build(job, library=None, *, frames=False):
    job = Path(job).resolve()
    if not (job / "prepare.json").is_file():
        raise VideoError(f"找不到完整的 prepare 结果：{job}")
    try:
        with FileLock(str(job / ".build.lock"), timeout=0):
            return _build(job, library, frames)
    except Timeout as exc:
        raise VideoError(f"该工作目录正在生成菜谱：{job}") from exc


def prompt_records(lines):
    """同一时刻的口播、CC 和硬字幕常逐字相同，给模型保留一份和对应的原始编号。"""
    last = {}
    selected = []
    for row in lines:
        if row.get("origin") == "参考资料画面":
            continue
        key = re.sub(r"[^\w./%]", "", normalize(row["text"]))
        if key and key in last and row["start"] <= last[key] + 1:
            last[key] = max(last[key], row["end"])
            continue
        selected.append(row)
        last[key] = row["end"]
    return selected


def needs_model(job, frames):
    cache = job / ("draft-frames.json" if frames else "draft.json")
    if not (job / "prepare.json").is_file():
        return False
    if not cache.is_file():
        return True
    if read_json(cache).get("trial_reviewed"):
        return False
    return bool(trial_context(mark_reference_images(read_json(job / "prepare.json")["lines"])))


def _build(job, library, frames):
    source = read_json(job / "source.json")
    if not re.fullmatch(r"[0-9a-f]{12}", source["id"]):
        raise VideoError("工作目录里的菜谱 ID 无效。")
    preparation = read_json(job / "prepare.json")
    preparation["lines"] = mark_reference_images(preparation["lines"])
    duration = read_json(job / "probe.json")["duration"]
    cache = job / ("draft-frames.json" if frames else "draft.json")
    if cache.is_file():
        saved = read_json(cache)
        data, metrics = saved["result"], saved["metrics"]
        validate(data)
    else:
        # 参考报道保留在完整时间轴，汇总只读作者的操作和配方。
        prompt_lines = prompt_records(preparation["lines"])
        model_timeline = "\n".join(
            f"[{r['id']} {stamp(r['start'])}] {r['source']}：{' '.join(r['text'].split())}"
            for r in prompt_lines
        )
        tags = "、".join(source.get("tags", [])[:12])
        hint = f"\n视频标签（仅供分类）：{tags}" if tags else ""
        user_text = f"视频：{source.get('title') or Path(source['path']).stem}\n时长：{stamp(duration)}{hint}\n\n文字记录：\n{model_timeline}"
        data, metrics = generate(job, user_text, model_timeline, lines=preparation["lines"], frames=frames)
        saved = {"result": data, "metrics": metrics}
        write_json(cache, saved)

    if not saved.get("trial_reviewed"):
        data = review_trials(job, data, preparation["lines"], metrics)
        write_json(cache, {"result": data, "metrics": metrics, "trial_reviewed": True})

    data, checks = apply_evidence(data, preparation["lines"])
    recipe = make_recipe(data, checks, source)
    store = Store(Settings(data_dir=str(library.resolve()))) if library else Store()
    if library and store.data_dir != library.resolve():
        raise VideoError(f"指定的菜谱库不可写：{library}")
    dest = store.recipe_dir / f"{recipe.id}.json"
    (job / "report.md").write_text(
        render_report(recipe, checks, source, preparation, metrics), encoding="utf-8"
    )
    archive = job / "recipe.json"
    # 如果切换了拼图等生成选项，只允许替换仍与上一次工具归档一致的版本。
    refresh = (
        dest.exists()
        and archive.exists()
        and read_json(dest) == read_json(archive)
        and Recipe.from_dict(read_json(archive)).content_key() != recipe.content_key()
    )
    if not dest.exists() or refresh:
        store.save(recipe)
        write_json(job / "recipe.json", recipe.to_dict())
    elif not archive.exists():
        # 上一次可能在入库以后中断。补齐归档，同时保留用户的界面编辑。
        write_json(job / "recipe.json", read_json(dest))
    return dest
