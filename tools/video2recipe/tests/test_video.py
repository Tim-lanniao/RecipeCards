import itertools
import json
import tempfile
import threading
import unittest
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from test_m1 import example

from tools.video2recipe import asr, frames, ocr, qwen
from tools.video2recipe.bili import BiliClient
from tools.video2recipe.common import VideoError, command, read_json
from tools.video2recipe.contact import contact_sheet
from tools.video2recipe.evidence import (
    apply_evidence,
    mark_reference_images,
    measured_labels,
)
from tools.video2recipe.pipeline import ModelSession, clean_job, quotas
from tools.video2recipe.source import download_sources, local_source, read_subtitles


class VideoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_segment_boundaries_and_keyframes(self):
        v = self.root / "cuts.mp4"
        args = ["ffmpeg", "-nostdin", "-v", "error"]
        for color in ("black", "white", "red"):
            args += ["-f", "lavfi", "-i", f"color={color}:s=160x90:r=24:d=2"]
        command(
            [
                *args,
                "-filter_complex",
                "[0:v][1:v][2:v]concat=n=3:v=1:a=0",
                "-c:v",
                "libx264",
                "-threads",
                "1",
                str(v),
            ]
        )
        p = asr.probe_video(v)
        with ThreadPoolExecutor(4) as pool:
            for n in (1, 4):
                job = self.root / str(n)
                job.mkdir()
                frames.analyze(v, p, job, pool, 4, 1, segments=n)
        for name in ("analysis.rgb", "strip.gray", "frames.json"):
            self.assertEqual(
                (self.root / "1" / name).read_bytes(), (self.root / "4" / name).read_bytes(), name
            )
        keys = read_json(self.root / "1/frames.json")["keyframes"]
        self.assertEqual([k["time"] for k in keys if k["reason"] == "切点"], [2, 4])
        self.assertTrue(contact_sheet(self.root / "1").startswith("data:image/jpeg"))
        with Image.open(self.root / "1/contact.jpg") as sheet:
            self.assertEqual(sheet.size, (798, 450))
        self.assertEqual(len(frames.pick_frames(np.zeros(360), np.zeros(360))), 3)
        scores = np.full(180, 5.0)
        moving = frames.pick_frames(scores, np.zeros(180))
        self.assertTrue(any(reason == "积分" for _, reason in moving))
        self.assertTrue(all(b[0] - a[0] >= 9 for a, b in itertools.pairwise(moving)))

    def test_lavfi_motion_and_static_fallback(self):
        for name, pattern in [
            ("moving", "testsrc2=size=160x90:rate=12:duration=30"),
            ("static", "color=black:size=160x90:rate=12:duration=60"),
        ]:
            job = self.root / name
            job.mkdir()
            video = self.root / (name + ".mp4")
            command(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-nostdin",
                    "-f",
                    "lavfi",
                    "-i",
                    pattern,
                    "-c:v",
                    "libx264",
                    "-threads",
                    "1",
                    str(video),
                ]
            )
            with ThreadPoolExecutor(1) as pool:
                frames.analyze(video, asr.probe_video(video), job, pool, 1, 1)
            keys = read_json(job / "frames.json")["keyframes"]
            self.assertTrue(all(y["time"] - x["time"] >= 1.5 for x, y in itertools.pairwise(keys)))
            if name == "moving":
                self.assertIn("积分", {k["reason"] for k in keys})
            else:
                self.assertEqual(
                    [(k["reason"], k["time"]) for k in keys], [("兜底", 0), ("兜底", 20), ("兜底", 40)]
                )

    def test_merge_preserves_digits_filters_watermark(self):
        def row(text, x, y, confidence=0.99):
            return {"text": text, "confidence": confidence, "box": [x, y, x + 0.1, y + 0.03]}

        records = [
            {
                "time": i / 2,
                "file": f"{i}.jpg",
                "boxes": [
                    row("频道台标", 0.85, 0.05),
                    row("酱油", 0.2, 0.4),
                    row("15g" if i < 3 else "10g", 0.31, 0.4),
                    row("焯水", 0.3, 0.85),
                    row("错字", 0.2, 0.16, 0.3),
                ],
            }
            for i in range(8)
        ]
        lines = ocr.merge_frames(records, 4)
        self.assertEqual({l["text"] for l in lines}, {"酱油 15g", "酱油 10g", "焯水"})
        for i, r in enumerate(lines):
            r["id"] = f"S{i + 1:03}"
        data = example()
        data["ingredients"] = []
        fixed, checks = apply_evidence(data, lines)
        self.assertEqual(fixed["ingredients"][0]["name"], "酱油")
        self.assertEqual(checks[0]["status"], "多处用量待核")
        self.assertEqual(checks[0]["alternatives"][0]["amount"], "10g")

    def test_subtitle_and_nfo_match_only_same_video(self):
        v = self.root / "同名 (1).mp4"
        v.touch()
        cue = "1\n00:00:01,000 --> 00:00:03,500\n放入两个鸡蛋\n"
        for name in ("同名.字幕.ai-zh.srt", "同名.字幕.zh-CN.srt", "同名其他.字幕.zh-CN.srt"):
            (self.root / name).write_text(cue, encoding="utf-8")
        (self.root / "同名.元数据.nfo").write_text("<movie><plot>作者用料</plot></movie>", encoding="utf-8")
        source = local_source(v)
        self.assertEqual(source["description"], "作者用料")
        self.assertTrue(source["subtitle"].endswith("同名.字幕.zh-CN.srt"))
        lines = read_subtitles(Path(source["subtitle"]), False, 3)
        self.assertEqual((lines[0]["start"], lines[0]["end"], lines[0]["text"]), (1.0, 3, "放入两个鸡蛋"))

    def test_quantity_table_keeps_alternatives_and_ignores_quoted_standard(self):
        def row(i, text, time):
            return {
                "id": f"S{i:03}",
                "text": text,
                "start": time,
                "end": time + 1,
                "source": "画面文字",
                "file": "ocr/a.jpg",
            }

        lines = mark_reference_images(
            [
                row(1, "本地公布了最新标准", 1),
                row(2, "鸡蛋34只", 1),
                row(3, "材料：米饭250g(煮熟后)，鸡蛋三颗(三个蛋黄，一个蛋白)", 9),
                row(4, "番茄3个约650g，大蒜25g，香菜/葱花15g", 11),
                row(5, "请走进厨房炒一碗", 12),
            ]
        )
        observed = {name: amount for name, amount, line in measured_labels(lines)}
        self.assertEqual(
            observed,
            {
                "米饭": "250g（煮熟后）",
                "鸡蛋": "三颗（三个蛋黄，一个蛋白）",
                "番茄": "3个约650g",
                "大蒜": "25g",
                "香菜/葱花": "15g",
            },
        )

    def test_two_quantities_for_two_parts_of_a_dish(self):
        lines = [
            {"id": "S001", "start": 20, "end": 23, "source": "画面文字", "text": "盐 Salt 3克/g"},
            {"id": "S002", "start": 50, "end": 52, "source": "字幕", "text": "盐Salt适量by taste"},
        ]
        draft = example()
        draft["ingredients"] = [
            {
                "name": "盐",
                "amount": "3克",
                "group": "土豆泥",
                "amount_source": "画面文字",
                "evidence_id": "S001",
            },
            {"name": "盐", "amount": "适量", "group": "鸡汁", "amount_source": "字幕", "evidence_id": "S002"},
        ]
        _, checks = apply_evidence(draft, lines)
        self.assertEqual(
            [(c["amount"], c["status"]) for c in checks], [("3克", "已核对"), ("适量", "已核对")]
        )

    def test_ocr_pool_is_ordered_and_worker_independent(self):
        paths = []
        for i in range(8):
            path = self.root / f"{i:06}.jpg"
            im = Image.new("RGB", (320, 100), "white")
            ImageDraw.Draw(im).text(
                (10, 20), f"Salt {i + 10} g", font=ImageFont.load_default(size=36), fill="black"
            )
            im.save(path)
            paths.append(path)
        outputs = []
        for workers in (1, 8):
            with ProcessPoolExecutor(workers, initializer=ocr.init_ocr, initargs=(1,)) as pool:
                outputs.append(list(pool.map(ocr.read_frame, paths)))
        self.assertEqual(outputs[0], outputs[1])
        self.assertTrue(all(r["boxes"] for r in outputs[0]))
        self.assertEqual([r["time"] for r in outputs[0]], [i / 2 for i in range(8)])

    def test_trial_review_requires_grounded_citations_and_survives_retry(self):
        lines = [
            {"id": f"S{i:03}", "start": t, "end": t + 1, "text": words, "source": "旁白"}
            for i, (t, words) in enumerate(
                [(10, "蛋液流速不够均匀"), (20, "换上小嘴的工具"), (31, "转成中火轻轻拨弄")], 1
            )
        ]
        (self.root / "qwen").mkdir()
        valid = {"text": "流速不匀时改用窄嘴工具。", "evidence_ids": ["S001", "S002"]}
        invalid = {"text": "无来源的改动", "evidence_ids": ["S003", "S999"]}
        with patch.object(qwen, "request_json", return_value={"findings": [valid, invalid]}) as api:
            result = qwen.review_trials(self.root, example(), lines, [])
            again = qwen.review_trials(self.root, example(), lines, [])
        self.assertEqual(api.call_count, 1)
        self.assertEqual(result["tips"], again["tips"])
        self.assertIn("00:10、00:20", result["tips"][0])
        self.assertNotIn("无来源的改动", "".join(result["tips"]))

    def test_new_download_is_polled_until_the_requested_file_exists(self):
        v = self.root / "new.mp4"
        v.touch()
        client = Mock()
        client.call.side_effect = [
            {"episodes": [{"episode_id": "12", "title": "新建下载"}]},
            {"created": 1, "tasks": [{"task_id": "T1"}]},
            {"status": "downloading"},
            {"status": "completed", "file_path": str(v)},
        ]
        with patch("tools.video2recipe.source.time.sleep"):
            (result,) = download_sources(client, "https://b23.tv/test")
        self.assertEqual(result["path"], str(v))
        self.assertEqual(client.call.call_args_list[-1].kwargs, {"task_id": "T1"})

    def test_truncated_gateway_response_retries_with_more_output(self):
        reply = {
            "choices": [{"message": {"content": json.dumps(example())}}],
            "usage": {"prompt_tokens": 500},
        }
        with patch.object(
            qwen, "local_api", side_effect=[VideoError("HTTP 502: finish_reason=length"), reply]
        ) as api:
            job = self.root / "task"
            job.mkdir()
            result = qwen.request_json(job, "test", "系统", "内容", qwen.SCHEMA, 900, [])
        self.assertEqual(result["title"], "试菜")
        self.assertGreater(
            api.call_args_list[1].args[1]["max_tokens"], api.call_args_list[0].args[1]["max_tokens"]
        )

    def test_managed_model_restores_initial_state(self):
        with (
            patch("tools.video2recipe.pipeline.model_ids", side_effect=[None, ["Q"]]),
            patch("tools.video2recipe.pipeline.require_model"),
            patch("tools.video2recipe.pipeline.command") as run,
        ):
            s = ModelSession(True)
            s.ensure()
            s.finish()
            self.assertEqual(run.call_count, 2)
        with (
            patch("tools.video2recipe.pipeline.model_ids", side_effect=[["Q"], None]),
            patch("tools.video2recipe.pipeline.require_model"),
            patch("tools.video2recipe.pipeline.command") as run,
        ):
            s = ModelSession(True)
            s.before_asr()
            s.finish()
            self.assertEqual(run.call_count, 2)

    def test_real_http_mcp_and_duplicate_download(self):
        v = self.root / "第二集.mp4"
        v.touch()
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(handler):
                self.assertEqual(handler.headers["Authorization"], "Bearer test-only")
                packet = json.loads(handler.rfile.read(int(handler.headers["Content-Length"])))
                method = packet["method"]
                if method == "notifications/initialized":
                    handler.send_response(202)
                    handler.end_headers()
                    return
                if method == "initialize":
                    result = {"protocolVersion": "2025-06-18"}
                else:
                    self.assertEqual(handler.headers["Mcp-Session-Id"], "test-session")
                    params = packet["params"]
                    calls.append(params)
                    ep = [
                        {"episode_id": str(i), "title": t, "number": i, "bvid": "BVxxxx"}
                        for i, t in [(1, "第一集"), (2, "第二集")]
                    ]
                    values = {
                        "parse_url": {"episodes": ep, "link_target_episode_id": "2", "total": 2},
                        "create_download": {"created": 0, "duplicates": ["第二集"]},
                        "list_tasks": {"tasks": [{"task_id": "abc", "title": "第二集"}]},
                        "get_task_status": {"status": "completed", "file_path": str(v)},
                    }
                    result = {"structuredContent": values[params["name"]]}
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream")
                handler.send_header("Mcp-Session-Id", "test-session")
                handler.end_headers()
                payload = {"jsonrpc": "2.0", "id": packet["id"], "result": result}
                handler.wfile.write(("data: " + json.dumps(payload) + "\n\n").encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = BiliClient(server.server_port, "test-only")
            self.assertNotIn("test-only", str(client.server_error("mock", "headers: Bearer test-only")))
            client.connect()
            (source,) = download_sources(client, "https://b23.tv/example")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assertEqual(source["part"], 2)
        self.assertEqual(calls[1]["arguments"]["episode_ids"], ["2"])
        self.assertNotIn("test-only", str(source))

    def test_long_record_and_context_fallback(self):
        line = "[S001 00:00–00:03] 简介：用料\n"
        text = line + "\n".join(
            f"[S{i:03} 00:10–00:20] 旁白：" + ("先试做，发现太湿，最后改用摊凉的米饭。" * 12)
            for i in range(2, 65)
        )
        chunks = qwen.split_records(text, 1000, self.root)
        self.assertGreater(len(chunks), 4)
        self.assertTrue(all(qwen.estimate_tokens(c, self.root) <= 1000 for c in chunks))
        self.assertEqual(sum("简介" in c for c in chunks), 1)
        calls = []

        def api(route, payload, **kwargs):
            schema = payload["response_format"]["json_schema"]["name"]
            calls.append(schema)
            answer = (
                example()
                if schema == "recipe"
                else {
                    "ingredients": [],
                    "actions": [{"time": "S002", "text": "成功做法：摊凉米饭"}],
                    "tips": [],
                }
            )
            return {
                "choices": [{"message": {"content": json.dumps(answer)}}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 80},
            }

        job = self.root / "job"
        job.mkdir()
        with patch.object(qwen, "local_api", side_effect=api), patch.object(qwen, "require_model"):
            result, metrics = qwen.generate(job, "视频：测试\n文字记录：" + text, text)
        self.assertEqual(result["title"], "试菜")
        self.assertGreaterEqual(calls.count("notes"), 2)
        self.assertEqual(calls[-1], "recipe")
        self.assertEqual(len(calls), len(metrics))

    def test_bounded_cpu_and_owned_cleanup(self):
        with patch("psutil.cpu_count", return_value=24):
            q = quotas(self.root)
        self.assertLessEqual(
            q["decode_workers"] * q["decode_threads"] + q["ocr_workers"] * q["ocr_threads"], 20
        )
        with self.assertRaises(VideoError):
            clean_job(self.root)
        job = asr.new_job({"path": str(self.root / "original.mp4")}, self.root, "turbo")
        clean_job(job)
        self.assertFalse(job.exists())


if __name__ == "__main__":
    unittest.main()
