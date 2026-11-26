"""视频转菜谱命令行，与桌面视频导入共用入口。"""

import argparse
import sys
from contextlib import ExitStack
from pathlib import Path

from filelock import FileLock, Timeout

from .common import GPU_LOCK, WORK_ROOT, VideoError, write_json
from .output import build
from .pipeline import clean_job, prepare_many, service_session


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="video2recipe", description="把做菜视频的画面字卡、字幕和旁白整理成菜谱"
    )
    commands = parser.add_subparsers(dest="action", required=True)
    prepare = commands.add_parser("prepare", help="从本地文件或 B 站链接提取带时间的证据")
    run = commands.add_parser("run", help="准备视频并把菜谱草稿写入菜谱库")
    second = commands.add_parser("build", help="从已准备的工作目录生成菜谱")
    for p in (prepare, run):
        p.add_argument("inputs", nargs="+", help="视频文件、B 站链接或 BV 号")
        p.add_argument("--whisper-model", choices=["large-v3", "turbo"], default="large-v3")
        p.add_argument(
            "--asr", choices=["auto", "whisper"], default="auto", help="优先中文字幕，或强制语音转写"
        )
        p.add_argument("--all-parts", action="store_true", help="每个分集各生成一份草稿")
        p.add_argument("--work-root", type=Path, default=WORK_ROOT)
        p.add_argument("--keep", action="store_true", help="保留 WAV 和全部候选画面")
    second.add_argument("jobs", type=Path, nargs="+")
    for p in (run, second):
        p.add_argument("--library-dir", type=Path, help="默认使用桌面程序设置的菜谱库")
        p.add_argument("--frames", action="store_true", help="附上带时间的关键帧拼图")
        p.add_argument("--manage-qwen", action="store_true", help="管理本机测试服务，结束后恢复原有运行状态")
        p.add_argument("--clean", action="store_true", help="成功入库后清理该任务的工作目录")
    bench = commands.add_parser("bench", help="校准并发预算或图片 token")
    bench.add_argument("video", type=Path)
    bench.add_argument("--work-root", type=Path, default=WORK_ROOT)
    bench.add_argument("--qwen-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "bench":
            from .bench import benchmark

            benchmark(args.video.resolve(), args.work_root.resolve(), args.qwen_only)
            return 0
        errors = []
        with service_session(getattr(args, "manage_qwen", False)) as session:
            if args.action in ("run", "prepare"):
                jobs, errors = prepare_many(
                    args.inputs,
                    args.work_root,
                    args.whisper_model,
                    args.keep,
                    args.asr,
                    args.all_parts,
                    session,
                )
            else:
                jobs = args.jobs
            if args.action != "prepare":
                with ExitStack() as stack:
                    if any(
                        not (j / ("draft-frames.json" if args.frames else "draft.json")).is_file()
                        for j in jobs
                    ):
                        stack.enter_context(FileLock(str(GPU_LOCK), timeout=0))
                        session.ensure()
                    for job in jobs:
                        try:
                            dest = build(job, args.library_dir, frames=args.frames)
                            (job / "build-error.json").unlink(missing_ok=True)
                            print(f"菜谱草稿 {dest}", flush=True)
                            if args.clean:
                                clean_job(job)
                            else:
                                print(f"核对报告 {job.resolve() / 'report.md'}", flush=True)
                        except (ValueError, OSError, VideoError) as exc:
                            errors.append(f"{job}：{exc}")
                            if (job / ".video2recipe-job.json").is_file():
                                write_json(job / "build-error.json", {"error": str(exc)})
                            print(f"此项生成失败，可用 build 重试：{exc}", file=sys.stderr, flush=True)
        for error in errors:
            print(f"失败：{error}", file=sys.stderr)
        return int(bool(errors))
    except (VideoError, OSError, ValueError, Timeout) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
