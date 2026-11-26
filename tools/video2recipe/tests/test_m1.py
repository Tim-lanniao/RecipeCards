import copy
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from RecipeCards.model import Settings, Store, parse_ingredients
from tools.video2recipe import asr, output, qwen
from tools.video2recipe.common import VideoError, read_json, write_json
from tools.video2recipe.evidence import UNSPECIFIED, amount_matches, check_amounts


def ingredient(name, amount, evidence_id="S001", source="旁白", group=""):
    return {
        "name": name,
        "amount": amount,
        "evidence_id": evidence_id,
        "amount_source": source,
        "group": group,
    }


def example():
    return {
        "title": "试菜",
        "category": "",
        "servings": "",
        "prep_time": "",
        "cook_time": "",
        "ingredients": [ingredient("盐", "2克", group="调味"), ingredient("糖", "5克")],
        "prep": [],
        "steps": ["依次加入糖和盐。"],
        "tips": [],
        "unknowns": [],
    }


LINE = {"id": "S001", "start": 2, "end": 5, "source": "旁白", "text": "糖五克、盐两克。"}
SOURCE = {"id": "12345678abcd", "path": "有 空格的本地视频.mp4", "model": "large-v3"}


class EvidenceTests(unittest.TestCase):
    def test_matches_ingredient_quantity_unit_together(self):
        for text in ("糖五克、盐两克", "糖五克盐两克", "五克糖两克盐", "糖５g，鹽２g"):
            with self.subTest(text=text):
                self.assertTrue(amount_matches("盐", "2克", text, ["糖", "盐"]))
                self.assertFalse(amount_matches("盐", "5克", text, ["糖", "盐"]))
                self.assertFalse(amount_matches("盐", "2勺", text, ["糖", "盐"]))

    def test_no_partial_numbers_or_units(self):
        for amount, text, ok in [
            ("2勺", "生抽两勺", True),
            ("2克", "盐12克", False),
            ("2克", "盐2千克", False),
            ("2克", "盐2克到3克", False),
            ("半勺", "1/2勺盐", True),
            ("半勺", "1/20勺盐", False),
            ("2两", "盐二两", True),
            ("3.5克", "盐三点五克", True),
            ("5克", "盐翻炒5分钟", False),
        ]:
            with self.subTest(text=text):
                name = "生抽" if "生抽" in text else "盐"
                self.assertEqual(amount_matches(name, amount, text, [name]), ok)

    def test_wrong_line_source_qualitative_and_unknown(self):
        lines = [LINE, {"id": "S002", "start": 10, "end": 12, "source": "旁白", "text": "食用油适量。"}]
        rows = [
            ingredient("盐", "2克", "S002"),
            ingredient("糖", "5克", source="简介"),
            ingredient("食用油", "适量", "S002"),
            ingredient("水", UNSPECIFIED, "", "未说明"),
        ]
        self.assertEqual(
            [v["status"] for v in check_amounts(rows, lines)], ["待核", "待核", "已核对", "未说明"]
        )
        self.assertTrue(amount_matches("油", "一点", "加一点油", ["油"]))


class TimelineTests(unittest.TestCase):
    def test_busy_gpu_does_not_launch_whisper(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            cache = root / ".cache" / "whisper"
            cache.mkdir(parents=True)
            (cache / "large-v3.pt").touch()
            stack.enter_context(patch.object(Path, "home", return_value=root))
            stack.enter_context(patch.object(asr, "GPU_LOCK", root / "gpu.lock"))
            stack.enter_context(patch.object(asr.shutil, "which", return_value="whisper.exe"))
            stack.enter_context(patch.object(asr, "model_ids", return_value=["运行中的千问"]))
            run = stack.enter_context(patch.object(asr, "command"))
            with self.assertRaisesRegex(VideoError, "千问正在占用"):
                asr.transcribe(root / "video.wav", "large-v3")
            run.assert_not_called()

    def test_filter_order_and_timecodes(self):
        def s(start, text, **extra):
            return dict(start=start, end=start + 2, text=text, **extra)

        raw = {
            "segments": [
                s(10, "煮两分钟"),
                s(1, "洗菜"),
                s(4, "洗菜"),
                s(7, "音乐", compression_ratio=3),
                s(0, "噪音", avg_logprob=-2, no_speech_prob=0.9),
            ]
        }
        lines = asr.make_timeline(raw, 11)
        self.assertEqual([r["text"] for r in lines], ["洗菜", "煮两分钟"])
        self.assertIn("[S002 00:10–00:11]", asr.render_timeline(lines))
        with self.assertRaises(VideoError):
            asr.make_timeline({"segments": []}, 5)

    def test_same_video_stem_has_independent_audio_and_id(self):
        names = []

        def fake_transcribe(audios, model, directory):
            outputs = []
            for audio in audios:
                names.append(audio.name)
                path = directory / (audio.stem + ".json")
                write_json(path, {"segments": [{"start": 0, "end": 1, "text": "糖五克"}]})
                outputs.append(path)
            return outputs

        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            stack.enter_context(
                patch.object(asr, "probe_video", return_value={"has_audio": True, "duration": 4})
            )
            stack.enter_context(patch.object(asr, "command", side_effect=lambda args: Path(args[-1]).touch()))
            stack.enter_context(patch.object(asr, "transcribe_many", side_effect=fake_transcribe))
            stack.enter_context(
                patch(
                    "tools.video2recipe.pipeline.visual_work",
                    return_value=(
                        [],
                        {"visual_start": 0, "visual_end": 1, "decode_s": 0.1, "ocr_s": 0.9, "ocr_frames": 1},
                    ),
                )
            )
            video = root / "同名.mp4"
            video.touch()
            first, second = [asr.prepare(video, root) for _ in range(2)]
            self.assertNotEqual(first, second)
            self.assertNotEqual(*names)
            self.assertTrue(all((job / "asr.json").exists() for job in (first, second)))
            self.assertFalse(list(first.glob("*.wav")))


class BuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.job = self.root / "job"
        self.job.mkdir()
        write_json(self.job / "source.json", SOURCE)
        write_json(self.job / "probe.json", {"duration": 10})
        write_json(
            self.job / "prepare.json",
            {"probe_extract_s": 0.1, "asr_s": 3, "whisper_threads": 2, "lines": [LINE]},
        )

    def model(self, answers):
        def mock_chat(*args, **kwargs):
            return {
                "choices": [{"message": {"content": next(answers)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 100},
            }

        model = patch.object(qwen, "require_model")
        model.start()
        self.addCleanup(model.stop)
        api = patch.object(qwen, "local_api", side_effect=mock_chat)
        mock = api.start()
        self.addCleanup(api.stop)
        return mock

    def test_schema_round_trip_retry_and_edit_protection(self):
        api = self.model(iter(["{}", json.dumps(example())]))
        library = self.root / "library"
        p = output.build(self.job, library)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(read_json(p), read_json(self.job / "recipe.json"))
        store = Store(Settings(data_dir=str(library)))
        (card,) = store.load_all()
        self.assertEqual(p.stem, card.id)
        rows = parse_ingredients(card.ingredients)
        self.assertEqual(
            [(r.name, r.amount, r.is_group) for r in rows],
            [("糖", "5克", False), ("调味", "", True), ("盐", "2克", False)],
        )
        self.assertIn("S001 [00:02–00:05]", (self.job / "report.md").read_text(encoding="utf-8"))
        card.title = "用户的修改"
        store.save(card)
        self.assertEqual(output.build(self.job, library), p)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(store.load_all()[0].title, "用户的修改")
        self.assertEqual(len(list(library.glob("recipes/*.json"))), 1)
        another = output.build(self.job, self.root / "another-library")
        self.assertEqual(read_json(another), read_json(self.job / "recipe.json"))
        self.assertEqual(api.call_count, 2)

    def test_optional_note_belongs_in_tips(self):
        data = example()
        data["ingredients"][0] = ingredient("辣椒", "适量（视频未说明，可选）", "", "未说明")
        with self.assertRaisesRegex(ValueError, "可选说明"):
            qwen.validate(data)

    def test_twice_invalid_leaves_library_empty(self):
        bad = copy.deepcopy(example())
        bad["ingredients"][0]["amount"] = 2
        self.model(iter(["invalid", json.dumps(bad)]))
        library = self.root / "library"
        with self.assertRaisesRegex(VideoError, "两次"):
            output.build(self.job, library)
        self.assertFalse(list(library.glob("recipes/*.json")))
        self.assertFalse((self.job / "draft.json").exists())

    def test_context_limit_is_recoverable_without_truncation(self):
        api = self.model(iter([]))
        with self.assertRaisesRegex(VideoError, "预算"):
            qwen.generate(self.job, "test", "字" * 10000)
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
