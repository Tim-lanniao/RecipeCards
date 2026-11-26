"""工作目录、外部进程和本机千问接口。"""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from filelock import FileLock

BASE_URL = f"http://127.0.0.1:{os.environ.get('RECIPECARDS_QWEN_PORT', '18081')}/v1"
MODEL = os.environ.get("RECIPECARDS_QWEN_MODEL", "qwen3.8-flash-next-iq3_s")
WORK_ROOT = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RecipeCards" / "video2recipe"
START_CMD = os.environ.get("RECIPECARDS_QWEN_START", str(WORK_ROOT / "start.cmd"))
STOP_CMD = os.environ.get("RECIPECARDS_QWEN_STOP", str(WORK_ROOT / "stop.cmd"))
GPU_LOCK = Path(os.environ.get("RECIPECARDS_GPU_LOCK", Path.home() / "MinerU" / "home" / "books-gpu0.lock"))


class VideoError(Exception):
    """可直接展示给命令行用户的错误。"""


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as stream:
        tmp = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def command(args, *, env=None):
    result = subprocess.run(
        args,
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
    )
    if result.returncode:
        raise VideoError(
            f"{Path(args[0]).name} 失败（{result.returncode}）\n{(result.stderr or result.stdout)[-2500:]}"
        )
    return result.stdout


def local_api(route, payload=None, timeout=5):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = Request(BASE_URL + route, data=data, headers={"Content-Type": "application/json"})
    # 本机服务必须直连。系统代理可能会把视频记录转发给外部服务器。
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as exc:
        body = exc.read(2500).decode("utf-8", errors="replace")
        raise VideoError(f"本机千问 HTTP {exc.code}：{body}") from exc


def model_ids():
    try:
        return [m["id"] for m in local_api("/models")["data"]]
    except URLError as exc:
        if isinstance(exc.reason, ConnectionRefusedError):
            return None
        raise VideoError(f"无法确认本机千问状态：{exc.reason}") from exc


def require_model():
    ids = model_ids()
    if ids is None:
        raise VideoError(f"请先启动本机千问，再重试 build：{START_CMD}")
    if MODEL not in ids:
        raise VideoError(f"本机服务没有提供模型 {MODEL}，当前模型为 {ids}")


def update_calibration(root, values):
    root.mkdir(parents=True, exist_ok=True)
    path = root / "calibration.json"
    with FileLock(str(root / ".calibration.lock"), timeout=15):
        data = read_json(path) if path.is_file() else {}
        if "tokens_per_char" in values:
            values = {
                **values,
                "tokens_per_char": max(data.get("tokens_per_char", 0), values["tokens_per_char"]),
            }
        write_json(path, {**data, **values})
