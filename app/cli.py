"""命令行入口：不起 Web 服务也能登录、采集、导出。

    python -m app.cli login --platform douyin
    python -m app.cli collect --platform xhs --keyword 露营 --max-contents 20 --max-comments 200
    python -m app.cli export --task 3 --format xlsx
"""
from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path

from . import db, exporters
from .browser import BrowserError, BrowserManager
from .collectors import BlockedError, CollectorError, LoginRequiredError, StoppedError, make_collector
from .config import get_settings
from .models import Platform, dumps


def _print_event(kind: str, data: dict) -> None:
    stamp = time.strftime("%H:%M:%S")
    if kind == "log":
        print(f"[{stamp}] {data.get('message', '')}")
    elif kind == "search_done":
        print(f"[{stamp}] 搜索完成：{data.get('contents')} 条内容")
    elif kind == "progress":
        print(f"[{stamp}] ({data.get('index')}/{data.get('total')}) 处理 {data.get('content_id')} "
              f"{data.get('title') or ''}")
    elif kind == "content_done":
        print(f"[{stamp}]   └ 评论 {data.get('comments')} 条，累计 {data.get('total_comments')}")
    elif kind == "content_error":
        print(f"[{stamp}]   └ 失败：{data.get('error')}")
    elif kind == "blocked":
        print(f"[{stamp}] ! 命中风控 {data.get('kind')}，请在浏览器窗口完成验证…")


def cmd_login(args: argparse.Namespace) -> int:
    settings = get_settings()
    manager = BrowserManager(settings)
    print(f"正在打开{Platform(args.platform).label}登录窗口，扫码后自动保存登录态…")
    try:
        state = manager.login(args.platform)
    finally:
        manager.shutdown()
    print("登录成功" if state.get("logged_in") else f"未检测到登录态：{state.get('message', '')}")
    return 0 if state.get("logged_in") else 1


def cmd_collect(args: argparse.Namespace) -> int:
    settings = get_settings()
    db.init_db()

    params = {
        "max_contents": args.max_contents,
        "max_comments": args.max_comments,
        "sort": args.sort,
        "time_range": args.time_range,
    }
    task_id = db.create_task(args.platform, args.keyword.strip(), params)
    task = db.get_task(task_id)
    db.update_task(task_id, status="running", started_at=db.now())

    stats: dict = {"log": [], "errors": []}

    def emit(kind: str, data: dict) -> None:
        stats["log"] = (stats.get("log") or [])[-150:]
        stats["log"].append({"time": time.strftime("%H:%M:%S"), "kind": kind, **data})
        if kind == "content_done":
            stats["comments"] = data.get("total_comments", 0)
        if kind == "search_done":
            stats["contents"] = data.get("contents", 0)
        db.update_task(task_id, stats_json=dumps(stats))
        _print_event(kind, data)

    manager = BrowserManager(settings)
    print(f"任务 #{task_id}：{Platform(args.platform).label} ·「{args.keyword}」")
    try:
        collector = make_collector(args.platform, manager, settings, task, emit, lambda: False)
        result = collector.run()
    except StoppedError:
        db.update_task(task_id, status="stopped", finished_at=db.now(), error="已停止")
        print("已停止")
        return 130
    except (LoginRequiredError, BlockedError) as exc:
        db.update_task(task_id, status="need_action", finished_at=db.now(), error=str(exc))
        print(f"需人工处理：{exc}")
        return 2
    except CollectorError as exc:
        db.update_task(task_id, status="failed", finished_at=db.now(), error=str(exc))
        print(f"失败：{exc}")
        return 1
    except BrowserError as exc:
        db.update_task(task_id, status="failed", finished_at=db.now(), error=str(exc))
        print(f"浏览器错误：{exc}")
        return 1
    except KeyboardInterrupt:
        db.update_task(task_id, status="stopped", finished_at=db.now(), error="用户中断")
        print("\n已中断")
        return 130
    finally:
        manager.shutdown()

    stats.update({
        "contents": result.get("contents", stats.get("contents", 0)),
        "comments": result.get("comments", stats.get("comments", 0)),
        "errors": (stats.get("errors") or []) + (result.get("errors") or []),
    })
    db.update_task(task_id, status="done", finished_at=db.now(), stats_json=dumps(stats))
    print(f"完成：{stats['contents']} 条内容，{stats['comments']} 条评论（任务 #{task_id}）")

    if args.out:
        path = exporters.export_task(task_id, Path(args.out).suffix.lstrip(".").lower() or "csv")
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        print(f"已导出：{target}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    db.init_db()
    task = db.get_task(args.task)
    if task is None:
        print(f"任务 #{args.task} 不存在")
        return 1
    path = exporters.export_task(args.task, args.format)
    target = Path(args.out) if args.out else path
    if args.out:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    print(f"已导出 {len(exporters.build_rows(args.task))} 行 → {target}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from .doctor import diagnose, format_report

    report = diagnose(args.platform, args.keyword, seconds=args.seconds)
    print(format_report(report))
    return 0 if report.get("selectors") else 1


def cmd_tasks(args: argparse.Namespace) -> int:
    db.init_db()
    for task in db.list_tasks(limit=args.limit):
        counts = db.task_counts(task.id)
        print(
            f"#{task.id:<4} {Platform(task.platform).label:<4} {task.status:<11} "
            f"{task.keyword:<16} 内容 {counts['contents']:<4} 评论 {counts['comments']:<6} "
            f"{task.created_at}"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scc", description="抖音 / 小红书 评论采集器")
    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="打开浏览器扫码登录")
    p_login.add_argument("--platform", choices=["douyin", "xhs"], required=True)
    p_login.set_defaults(func=cmd_login)

    p_collect = sub.add_parser("collect", help="按关键词采集评论")
    p_collect.add_argument("--platform", choices=["douyin", "xhs"], required=True)
    p_collect.add_argument("--keyword", required=True)
    p_collect.add_argument("--max-contents", type=int, default=20)
    p_collect.add_argument("--max-comments", type=int, default=100)
    p_collect.add_argument("--sort", choices=["general", "latest", "hot"], default="general")
    p_collect.add_argument("--time-range", choices=["all", "day", "week", "half_year"], default="all")
    p_collect.add_argument("--out", default="", help="导出文件路径（.csv / .xlsx）")
    p_collect.set_defaults(func=cmd_collect)

    p_export = sub.add_parser("export", help="导出已有任务的评论")
    p_export.add_argument("--task", type=int, required=True)
    p_export.add_argument("--format", choices=["csv", "xlsx"], default="csv")
    p_export.add_argument("--out", default="")
    p_export.set_defaults(func=cmd_export)

    p_doctor = sub.add_parser("doctor", help="诊断某平台某关键词到底卡在哪")
    p_doctor.add_argument("--platform", choices=["douyin", "xhs"], required=True)
    p_doctor.add_argument("--keyword", default="露营")
    p_doctor.add_argument("--seconds", type=float, default=12.0, help="页面停留观察时间")
    p_doctor.set_defaults(func=cmd_doctor)

    p_tasks = sub.add_parser("tasks", help="列出任务")
    p_tasks.add_argument("--limit", type=int, default=20)
    p_tasks.set_defaults(func=cmd_tasks)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
