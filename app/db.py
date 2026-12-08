from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterable, Iterator

from .config import get_settings
from .models import CollectTask, CommentItem, ContentItem, dumps, loads

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS task (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    platform        TEXT    NOT NULL,
    keyword         TEXT    NOT NULL,
    params_json     TEXT    NOT NULL DEFAULT '{}',
    status          TEXT    NOT NULL DEFAULT 'queued',
    error           TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL,
    started_at      TEXT    NOT NULL DEFAULT '',
    finished_at     TEXT    NOT NULL DEFAULT '',
    stats_json      TEXT    NOT NULL DEFAULT '{}',
    checkpoint_json TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_task_created ON task(created_at DESC);

CREATE TABLE IF NOT EXISTS content (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id       INTEGER NOT NULL,
    platform      TEXT    NOT NULL,
    content_id    TEXT    NOT NULL,
    title         TEXT    NOT NULL DEFAULT '',
    author_name   TEXT    NOT NULL DEFAULT '',
    author_id     TEXT    NOT NULL DEFAULT '',
    url           TEXT    NOT NULL DEFAULT '',
    xsec_token    TEXT    NOT NULL DEFAULT '',
    publish_time  INTEGER NOT NULL DEFAULT 0,
    like_count    INTEGER NOT NULL DEFAULT 0,
    comment_count INTEGER NOT NULL DEFAULT 0,
    raw_json      TEXT    NOT NULL DEFAULT '',
    created_at    TEXT    NOT NULL,
    UNIQUE(task_id, platform, content_id)
);
CREATE INDEX IF NOT EXISTS idx_content_task ON content(task_id);

CREATE TABLE IF NOT EXISTS comment (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id      INTEGER NOT NULL,
    platform     TEXT    NOT NULL,
    content_id   TEXT    NOT NULL,
    comment_id   TEXT    NOT NULL,
    parent_id    TEXT    NOT NULL DEFAULT '',
    is_reply     INTEGER NOT NULL DEFAULT 0,
    text         TEXT    NOT NULL DEFAULT '',
    like_count   INTEGER NOT NULL DEFAULT 0,
    ip_location  TEXT    NOT NULL DEFAULT '',
    publish_time INTEGER NOT NULL DEFAULT 0,
    author_name  TEXT    NOT NULL DEFAULT '',
    author_id    TEXT    NOT NULL DEFAULT '',
    sub_count    INTEGER NOT NULL DEFAULT 0,
    raw_json     TEXT    NOT NULL DEFAULT '',
    created_at   TEXT    NOT NULL,
    UNIQUE(task_id, platform, comment_id)
);
CREATE INDEX IF NOT EXISTS idx_comment_task ON comment(task_id, platform);
CREATE INDEX IF NOT EXISTS idx_comment_content ON comment(platform, content_id);
"""

TASK_FIELDS = {
    "platform", "keyword", "params_json", "status", "error",
    "started_at", "finished_at", "stats_json", "checkpoint_json",
}


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _conn() -> sqlite3.Connection:
    conn: sqlite3.Connection | None = getattr(_local, "conn", None)
    if conn is None:
        settings = get_settings()
        settings.db_file.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(settings.db_file), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        _local.conn = conn
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = _conn()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def init_db() -> None:
    _conn().executescript(SCHEMA)


def close_db() -> None:
    conn: sqlite3.Connection | None = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None


# ---------------------------------------------------------------- task


def create_task(platform: str, keyword: str, params: dict[str, Any]) -> int:
    with tx() as conn:
        cur = conn.execute(
            "INSERT INTO task(platform, keyword, params_json, status, created_at) VALUES(?,?,?,?,?)",
            (platform, keyword, dumps(params), "queued", now()),
        )
        return int(cur.lastrowid)


def _row_to_task(row: sqlite3.Row) -> CollectTask:
    return CollectTask(
        id=row["id"],
        platform=row["platform"],
        keyword=row["keyword"],
        params=loads(row["params_json"], {}) or {},
        status=row["status"],
        error=row["error"],
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        stats=loads(row["stats_json"], {}) or {},
        checkpoint=loads(row["checkpoint_json"], {}) or {},
    )


def get_task(task_id: int) -> CollectTask | None:
    row = _conn().execute("SELECT * FROM task WHERE id=?", (task_id,)).fetchone()
    return _row_to_task(row) if row else None


def list_tasks(limit: int = 50, offset: int = 0) -> list[CollectTask]:
    rows = _conn().execute(
        "SELECT * FROM task ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset)
    ).fetchall()
    return [_row_to_task(r) for r in rows]


def update_task(task_id: int, **fields: Any) -> None:
    payload = {k: v for k, v in fields.items() if k in TASK_FIELDS}
    if not payload:
        return
    assignments = ", ".join(f"{k}=?" for k in payload)
    with tx() as conn:
        conn.execute(f"UPDATE task SET {assignments} WHERE id=?", (*payload.values(), task_id))


def pending_task_ids() -> list[int]:
    rows = _conn().execute(
        "SELECT id FROM task WHERE status IN ('queued','running','need_action') ORDER BY id"
    ).fetchall()
    return [int(r["id"]) for r in rows]


# ---------------------------------------------------------------- content


def upsert_contents(items: Iterable[ContentItem], task_id: int) -> int:
    rows = [
        (
            task_id, it.platform, it.content_id, it.title, it.author_name, it.author_id,
            it.url, it.xsec_token, int(it.publish_time), int(it.like_count),
            int(it.comment_count), dumps(it.raw) if it.raw is not None else "", now(),
        )
        for it in items
    ]
    if not rows:
        return 0
    with tx() as conn:
        conn.executemany(
            """INSERT INTO content(task_id, platform, content_id, title, author_name, author_id,
                                   url, xsec_token, publish_time, like_count, comment_count, raw_json, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(task_id, platform, content_id) DO UPDATE SET
                   title=excluded.title, author_name=excluded.author_name,
                   author_id=excluded.author_id, url=excluded.url,
                   xsec_token=excluded.xsec_token, publish_time=excluded.publish_time,
                   like_count=excluded.like_count, comment_count=excluded.comment_count,
                   raw_json=excluded.raw_json""",
            rows,
        )
    return len(rows)


def list_contents(task_id: int) -> list[dict[str, Any]]:
    rows = _conn().execute(
        "SELECT * FROM content WHERE task_id=? ORDER BY id", (task_id,)
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- comment


def upsert_comments(items: Iterable[CommentItem], task_id: int) -> int:
    rows = [
        (
            task_id, it.platform, it.content_id, it.comment_id, it.parent_id, int(it.is_reply),
            it.text, int(it.like_count), it.ip_location, int(it.publish_time),
            it.author_name, it.author_id, int(it.sub_count), dumps(it.raw) if it.raw is not None else "",
            now(),
        )
        for it in items
    ]
    if not rows:
        return 0
    with tx() as conn:
        conn.executemany(
            """INSERT INTO comment(task_id, platform, content_id, comment_id, parent_id, is_reply,
                                   text, like_count, ip_location, publish_time, author_name,
                                   author_id, sub_count, raw_json, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(task_id, platform, comment_id) DO UPDATE SET
                   text=excluded.text, like_count=excluded.like_count,
                   ip_location=excluded.ip_location, sub_count=excluded.sub_count,
                   raw_json=excluded.raw_json""",
            rows,
        )
    return len(rows)


def task_counts(task_id: int) -> dict[str, int]:
    conn = _conn()
    contents = conn.execute(
        "SELECT COUNT(*) AS n FROM content WHERE task_id=?", (task_id,)
    ).fetchone()["n"]
    comments = conn.execute(
        "SELECT COUNT(*) AS n FROM comment WHERE task_id=?", (task_id,)
    ).fetchone()["n"]
    return {"contents": int(contents), "comments": int(comments)}


def query_comments(
    task_id: int | None = None,
    platform: str | None = None,
    keyword: str | None = None,
    q: str | None = None,
    page: int = 1,
    size: int = 50,
) -> dict[str, Any]:
    where: list[str] = []
    args: list[Any] = []
    if task_id:
        where.append("c.task_id=?")
        args.append(task_id)
    if platform:
        where.append("c.platform=?")
        args.append(platform)
    if keyword:
        where.append("t.keyword LIKE ?")
        args.append(f"%{keyword}%")
    if q:
        where.append("(c.text LIKE ? OR c.author_name LIKE ?)")
        args += [f"%{q}%", f"%{q}%"]
    clause = f"WHERE {' AND '.join(where)}" if where else ""

    joins = "FROM comment c LEFT JOIN task t ON t.id=c.task_id"
    total = int(_conn().execute(f"SELECT COUNT(*) AS n {joins} {clause}", args).fetchone()["n"])
    size = max(1, min(int(size), 500))
    page = max(1, int(page))
    rows = _conn().execute(
        f"""SELECT c.*, t.keyword AS keyword, co.title AS content_title
            {joins}
            LEFT JOIN content co ON co.task_id=c.task_id AND co.platform=c.platform
                                AND co.content_id=c.content_id
            {clause}
            ORDER BY c.like_count DESC, c.id DESC LIMIT ? OFFSET ?""",
        (*args, size, (page - 1) * size),
    ).fetchall()
    return {
        "total": total,
        "page": page,
        "size": size,
        "items": [dict(r) for r in rows],
    }


def _comment_tree(task_id: int, content_id: str, q: str | None = None) -> list[dict[str, Any]]:
    """某个内容下的评论树：主评论按点赞降序，回复按时间升序挂在主评论下。"""
    rows = _conn().execute(
        "SELECT * FROM comment WHERE task_id=? AND content_id=? ORDER BY id",
        (task_id, content_id),
    ).fetchall()
    comments = [dict(r) for r in rows]

    if q:
        needle = q.lower()
        keep = {
            c["comment_id"] for c in comments
            if needle in (c.get("text") or "").lower() or needle in (c.get("author_name") or "").lower()
        }
        # 命中的是回复时，把父评论一起留下，否则上下文丢了
        parents = {c["parent_id"] for c in comments if c["comment_id"] in keep and c["parent_id"]}
        keep |= parents
        comments = [c for c in comments if c["comment_id"] in keep]

    replies: dict[str, list[dict[str, Any]]] = {}
    mains: list[dict[str, Any]] = []
    for c in comments:
        if c["parent_id"]:
            replies.setdefault(c["parent_id"], []).append(c)
        else:
            c["replies"] = []
            mains.append(c)

    for main in mains:
        main["replies"] = sorted(
            replies.get(main["comment_id"], []),
            key=lambda x: (x.get("publish_time") or 0, x["id"]),
        )
    mains.sort(key=lambda x: (-(x.get("like_count") or 0), -(x.get("publish_time") or 0)))
    return mains


def grouped_comments(
    task_id: int,
    q: str | None = None,
    page: int = 1,
    size: int = 5,
) -> dict[str, Any]:
    """按内容分页返回评论树。

    以「内容」而不是「评论」分页，父子关系不会被切到两页。
    """
    conn = _conn()
    size = max(1, min(int(size), 30))
    page = max(1, int(page))
    # 只对「确实采到评论」的内容分页，否则用户翻十页都是空分组
    where = (
        "c.task_id=? AND EXISTS (SELECT 1 FROM comment x "
        "WHERE x.task_id=c.task_id AND x.content_id=c.content_id)"
    )
    total = int(conn.execute(
        f"SELECT COUNT(*) AS n FROM content c WHERE {where}", (task_id,)
    ).fetchone()["n"])

    rows = conn.execute(
        f"SELECT c.* FROM content c WHERE {where} ORDER BY c.id LIMIT ? OFFSET ?",
        (task_id, size, (page - 1) * size),
    ).fetchall()

    groups = []
    for row in rows:
        content = dict(row)
        comments = _comment_tree(task_id, content["content_id"], q)
        if q and not comments:
            continue
        groups.append({"content": content, "comments": comments})

    return {"total": total, "page": page, "size": size, "groups": groups}


def all_comments_for_task(task_id: int) -> list[dict[str, Any]]:
    rows = _conn().execute(
        """SELECT c.*, t.keyword AS keyword, co.title AS content_title
           FROM comment c
           LEFT JOIN task t ON t.id=c.task_id
           LEFT JOIN content co ON co.task_id=c.task_id AND co.platform=c.platform
                               AND co.content_id=c.content_id
           WHERE c.task_id=?
           ORDER BY c.content_id, c.is_reply, c.like_count DESC""",
        (task_id,),
    ).fetchall()
    return [dict(r) for r in rows]
