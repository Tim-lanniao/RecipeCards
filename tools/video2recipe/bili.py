"""Bili23 官方回环 MCP 的轻量客户端。登录和媒体下载由下载器管理。"""

import json
import os
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .common import VideoError, read_json


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class BiliClient:
    def __init__(self, port, token):
        self.url = f"http://127.0.0.1:{int(port)}/mcp"
        self.headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": "2025-06-18",
        }
        self.sequence = 0
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def rpc(self, method, params=None, *, notification=False):
        packet = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            packet["params"] = params
        if not notification:
            self.sequence += 1
            packet["id"] = self.sequence
        req = Request(self.url, data=json.dumps(packet).encode(), headers=self.headers)
        try:
            with self.opener.open(req, timeout=90) as reply:
                session = reply.headers.get("Mcp-Session-Id")
                if session:
                    self.headers["Mcp-Session-Id"] = session
                if notification:
                    return
                if "text/event-stream" in reply.headers.get("Content-Type", ""):
                    event = []
                    data = None
                    for raw in reply:
                        line = raw.decode("utf-8").rstrip("\r\n")
                        if line.startswith("data:"):
                            event.append(line[5:].lstrip())
                        elif not line and event:
                            msg = json.loads("\n".join(event))
                            event = []
                            if msg.get("id") == packet["id"]:
                                data = msg
                                break
                    if data is None:
                        raise VideoError("Bili23 未返回本次请求的结果。")
                else:
                    data = json.load(reply)
        except HTTPError as exc:
            raise VideoError(f"Bili23 MCP 返回 HTTP {exc.code}，请检查服务和本机令牌。") from exc
        if data.get("error"):
            raise self.server_error(method, data["error"].get("message", "未知错误"))
        return data["result"]

    def connect(self):
        info = self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "RecipeCards", "version": "1"},
            },
        )
        self.headers["MCP-Protocol-Version"] = info["protocolVersion"]
        self.rpc("notifications/initialized", notification=True)

    @classmethod
    def installed(cls):
        folder = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Bili23 Downloader"
        if not (folder / "config.json").is_file():
            raise VideoError("未找到 Bili23 Downloader 的设置，请安装并打开下载器。")
        settings = read_json(folder / "config.json").get("MCP", {})
        if not settings.get("mcp_enabled") or not settings.get("mcp_token"):
            raise VideoError("请在 Bili23 的「设置 → 高级 → MCP 服务器」启用本机服务。")
        client = cls(settings.get("mcp_port", 23330), settings["mcp_token"])
        try:
            client.connect()
        except URLError as exc:
            if not isinstance(exc.reason, ConnectionRefusedError):
                raise VideoError(f"无法连接 Bili23 MCP：{exc.reason}") from exc
            exe = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Bili23 Downloader/Bili23.exe"
            if not exe.is_file():
                raise VideoError("请启动 Bili23 Downloader 后重新导入。") from exc
            subprocess.Popen([str(exe)], cwd=exe.parent)
            until = time.monotonic() + 60
            while True:
                try:
                    client.connect()
                    break
                except URLError:
                    if time.monotonic() >= until:
                        raise VideoError("Bili23 未在 60 秒内就绪。")
                    time.sleep(1)
        return client

    def call(self, name, **args):
        response = self.rpc("tools/call", {"name": name, "arguments": args})
        items = response.get("content", [])
        message = "\n".join(c["text"] for c in items if c.get("type") == "text")
        if response.get("isError"):
            raise self.server_error(name, message)
        if "structuredContent" in response:
            return response["structuredContent"]
        try:
            return json.loads(message)
        except ValueError as exc:
            raise VideoError(f"Bili23 {name} 返回了无法识别的结果。") from exc

    def server_error(self, method, message):
        token = self.headers["Authorization"].removeprefix("Bearer ")
        message = str(message).replace(token, "[已隐藏]") if token else str(message)
        return VideoError(f"Bili23 {method}：{message[:500]}")
