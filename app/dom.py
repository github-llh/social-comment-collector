"""DOM 提取：页面已经渲染出的卡片 / 评论。

为什么需要这一层：
抖音搜索页把结果**服务端渲染**进 `[data-e2e="scroll-list"]`，页面根本不会发
`/aweme/v1/web/general/search/single/` 这个 XHR（直接合成请求会因缺少 SPA 计算
的 a_bogus 返回 `search_nil_type: verify_check`）。所以搜索只靠拦截请求是拿不到
数据的，必须以 DOM 为主、XHR 为辅。

这里只放纯函数与注入脚本，不依赖 Playwright 对象，方便单测。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

from .models import CommentItem, ContentItem
from .parsers import parse_count, text_of

AWEME_RE = re.compile(r"/video/(\d+)")
NOTE_RE = re.compile(r"/(?:explore|search_result)/([0-9a-fA-F]{16,})")

DURATION_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
COUNT_RE = re.compile(r"^\d+(?:\.\d+)?[万亿]?$")
META_RE = re.compile(
    r"^(\d{1,2}:\d{2}(:\d{2})?|(合集|视频|作者|图文|直播)$|"
    r"(刚刚|今天|昨天|前天)$|\d+\s*(秒|分钟|小时|天|周|个月|月|年)前$|"
    r"\d{4}[-/.年]\d{1,2}([-/.月]\d{1,2}日?)?$)"
)

# ---------------------------------------------------------------- 注入脚本

DOUYIN_SEARCH_JS = """
() => {
  const cards = [];
  const lists = Array.from(document.querySelectorAll('[data-e2e="scroll-list"]'));
  for (const list of lists) {
    for (const li of list.querySelectorAll('li')) {
      const a = li.querySelector('a[href*="/video/"]');
      if (!a) continue;
      const texts = [];
      for (const el of li.querySelectorAll('*')) {
        if (el.children.length > 0) continue;
        const t = (el.textContent || '').trim();
        if (t) texts.push(t);
      }
      const img = li.querySelector('img[alt]');
      cards.push({
        href: a.getAttribute('href') || '',
        texts: texts,
        alt: img ? (img.getAttribute('alt') || '') : '',
      });
    }
  }
  return cards;
}
"""

XHS_SEARCH_JS = r"""
() => {
  const out = [];
  const seen = new Set();
  const abs = (h) => (!h ? '' : (h.startsWith('http') ? h : 'https://www.xiaohongshu.com' + h));
  const pick = (root, sel) => {
    const el = root.querySelector(sel);
    return el ? (el.textContent || '').trim() : '';
  };

  // 搜索结果卡片的稳定钩子是 section.note-item + data-note-id；
  // 卡片里有两个链接：隐藏的 /explore/{id}（无 token）和带 xsec_token 的封面链接，
  // 必须取后者，否则详情页打不开。
  for (const sec of document.querySelectorAll('section.note-item')) {
    const noteId = sec.getAttribute('data-note-id') || '';
    if (!noteId || seen.has(noteId)) continue;
    let tokenHref = '';
    for (const a of sec.querySelectorAll('a[href]')) {
      const h = a.getAttribute('href') || '';
      if (h.includes('xsec_token=')) { tokenHref = h; break; }
    }
    seen.add(noteId);
    const img = sec.querySelector('img[alt]');
    out.push({
      noteId: noteId,
      href: abs(tokenHref),
      title: pick(sec, '.title span') || pick(sec, '.title') || (img ? (img.getAttribute('alt') || '') : ''),
      author: pick(sec, '.author .name') || pick(sec, '.author-wrapper .name'),
      likes: pick(sec, '.like-wrapper .count'),
    });
  }

  // 兜底：没有 section.note-item 时按带 token 的链接扫
  if (!out.length) {
    for (const a of document.querySelectorAll('a[href*="xsec_token="]')) {
      const h = a.getAttribute('href') || '';
      const m = h.match(/(?:\/explore\/|\/search_result\/)([0-9a-f]{16,})/);
      if (!m || seen.has(m[1])) continue;
      seen.add(m[1]);
      const img = a.querySelector('img[alt]');
      out.push({
        noteId: m[1],
        href: abs(h),
        title: img ? (img.getAttribute('alt') || '') : '',
        author: '',
        likes: '',
      });
    }
  }
  return out;
}
"""

DOUYIN_COMMENT_JS = """
() => {
  // 不能用 cloneNode + innerText：脱离文档后 innerText 退化成无换行的 textContent，
  // 按行解析会整条丢失。这里按结构位置取字段。
  const read = (el) => {
    const infoWrap = el.querySelector('.comment-item-info-wrap');
    let author = '', text = '', meta = '', likes = '';
    if (infoWrap) {
      const nameEl = infoWrap.querySelector(':scope > div') || infoWrap;
      author = (nameEl.innerText || '').trim();
      const wrap = infoWrap.parentElement;
      if (wrap) {
        const kids = Array.from(wrap.children);
        const i = kids.indexOf(infoWrap);
        if (kids[i + 1]) text = (kids[i + 1].innerText || '').trim();
        if (kids[i + 2]) meta = (kids[i + 2].innerText || '').trim();
      }
    }
    const stats = el.querySelector('.comment-item-stats-container');
    if (stats) likes = (stats.innerText || '').trim();
    return { author, text, meta, likes };
  };

  const all = Array.from(document.querySelectorAll('[data-e2e="comment-item"]'));
  const tops = all.filter((el) => !(el.parentElement && el.parentElement.closest('[data-e2e="comment-item"]')));

  const rows = [];
  for (const el of tops) {
    const main = read(el);
    main.sub = false;
    rows.push(main);
    const subNodes = el.querySelectorAll(
      '.replyContainer [data-e2e="comment-item"], [class*="replyContainer"] [data-e2e="comment-item"]'
    );
    for (const sub of subNodes) {
      const item = read(sub);
      item.sub = true;
      rows.push(item);
    }
  }
  return rows;
}
"""

XHS_COMMENT_JS = """
() => {
  const rows = [];
  for (const node of document.querySelectorAll('.comment-item')) {
    const text = (node.innerText || '').trim();
    if (!text) continue;
    const cls = (node.className || '').toString();
    rows.push({ text: text, sub: cls.indexOf('comment-item-sub') >= 0 });
  }
  return rows;
}
"""

SEARCH_STATE_JS = """
() => {
  const text = (document.body && document.body.innerText) || '';
  const title = document.title || '';
  const visible = (sel) => {
    for (const el of document.querySelectorAll(sel)) {
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      if (r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden') return true;
    }
    return false;
  };
  return {
    // 只认明确的「要登录才能看内容」文案或登录弹层，避免把页脚的按钮文本算进来
    loginWall: /登录后查看|请先登录|登录后查看更多|扫码登录后|登录查看搜索结果/.test(text)
      || visible('.login-container')
      || visible('.login-modal'),
    // 验证码只认标题与专门的验证容器；整页搜「验证码」会被登录弹层的「验证码登录」误伤
    captcha: /验证码中间页|安全验证|完成安全验证|拖动滑块完成验证/.test(title)
      || visible('#captcha_container')
      || visible('.captcha-verify-container')
      || visible('.verify-bar'),
    empty: /暂无相关搜索结果|没有找到相关结果|搜索结果为空|暂无结果|暂时没有内容/.test(text),
    text: text.slice(0, 300),
  };
}
"""


# ---------------------------------------------------------------- 解析


def _first_count(texts: list[str]) -> int:
    for t in texts:
        if DURATION_RE.match(t):
            continue
        if COUNT_RE.match(t):
            return parse_count(t)
    return 0


def _author_from_texts(texts: list[str]) -> str:
    for idx, t in enumerate(texts):
        if t == "@" and idx + 1 < len(texts):
            return texts[idx + 1]
        if t.startswith("@") and len(t) > 1:
            return t[1:].strip()
    return ""


def _longest_title(candidates: list[str]) -> str:
    best = ""
    for t in candidates:
        t = (t or "").strip()
        if not t or META_RE.match(t) or COUNT_RE.match(t):
            continue
        if t.startswith("@") and len(t) <= 40:
            continue
        if len(t) > len(best):
            best = t
    return best


def parse_douyin_cards(cards: Any) -> list[ContentItem]:
    items: list[ContentItem] = []
    for raw in cards if isinstance(cards, list) else []:
        if not isinstance(raw, dict):
            continue
        href = text_of(raw.get("href"))
        match = AWEME_RE.search(href)
        if not match:
            continue
        texts = [text_of(t).strip() for t in (raw.get("texts") or []) if text_of(t).strip()]
        alt = text_of(raw.get("alt")).strip()
        title = alt or _longest_title(texts)
        items.append(
            ContentItem(
                platform="douyin",
                content_id=match.group(1),
                title=title,
                author_name=_author_from_texts(texts),
                url=f"https://www.douyin.com/video/{match.group(1)}",
                like_count=_first_count(texts),
                raw=raw,
            )
        )
    return items


def parse_xhs_cards(cards: Any) -> list[ContentItem]:
    """小红书搜索结果卡片 → 内容。

    `data-note-id` 是主键；`xsec_token` 只在封面链接上，且详情页没有它就打不开，
    所以这里优先保留平台给出的那条带 token 的原始链接。
    """
    items: list[ContentItem] = []
    for raw in cards if isinstance(cards, list) else []:
        if not isinstance(raw, dict):
            continue
        href = text_of(raw.get("href")).strip()
        note_id = text_of(raw.get("noteId")).strip()
        if not note_id:
            match = NOTE_RE.search(href)
            note_id = match.group(1) if match else ""
        if not note_id:
            continue

        token = ""
        if href:
            token = (parse_qs(urlparse(href).query).get("xsec_token") or [""])[0]

        if href and not href.startswith("http"):
            href = "https://www.xiaohongshu.com" + (href if href.startswith("/") else "/" + href)

        if not href:
            href = f"https://www.xiaohongshu.com/explore/{note_id}"
            if token:
                href = f"{href}?xsec_token={token}&xsec_source=pc_search"

        items.append(
            ContentItem(
                platform="xhs",
                content_id=note_id,
                title=text_of(raw.get("title")).strip(),
                author_name=text_of(raw.get("author")).strip(),
                url=href,
                xsec_token=token,
                like_count=parse_count(raw.get("likes")),
                raw=raw,
            )
        )
    return items


COMMENT_DATE_RE = re.compile(
    r"^(\d{4}-\d{1,2}-\d{1,2}(?:\s+\d{1,2}:\d{2})?"
    r"|\d{1,2}-\d{1,2}"
    r"|\d+\s*(?:秒|分钟|小时|天|周|个月)前"
    r"|刚刚|昨天|前天)(.*)$"
)

# 「赞」也是点击态标签，会单独占一行，不去掉就会粘进正文
DOM_TAGS = {"置顶评论", "作者", "作者赞过", "回复", "分享", "赞", "点赞",
            "展开", "展开更多", "展开更多回复", "收起"}
EXPAND_TEXT_RE = re.compile(r"^展开\s*\d+\s*条回复$")


def _date_to_ts(text: str) -> int:
    now = datetime.now()
    text = (text or "").strip()
    full = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?$", text)
    if full:
        try:
            return int(datetime(
                int(full.group(1)), int(full.group(2)), int(full.group(3)),
                int(full.group(4) or 0), int(full.group(5) or 0),
            ).timestamp())
        except ValueError:
            return 0
    short = re.match(r"^(\d{1,2})-(\d{1,2})$", text)
    if short:
        try:
            dt = datetime(now.year, int(short.group(1)), int(short.group(2)))
        except ValueError:
            return 0
        if dt > now:
            dt = dt.replace(year=now.year - 1)
        return int(dt.timestamp())
    return 0


def parse_douyin_rows(rows: Any, content_id: str) -> list[CommentItem]:
    """抖音评论卡片（结构化字段）→ 评论对象。"""
    items: list[CommentItem] = []
    current_main = ""
    for raw in rows if isinstance(rows, list) else []:
        if not isinstance(raw, dict):
            continue
        author = text_of(raw.get("author")).strip()
        # 博主回复会带「作者」角标，会粘到昵称后面
        author = re.sub(r"\s*作者\s*$", "", author).strip()
        body = text_of(raw.get("text")).strip()
        if not author or not body:
            continue

        meta = text_of(raw.get("meta")).strip()
        stamp, ip = 0, ""
        match = COMMENT_DATE_RE.match(meta)
        if match:
            stamp = _date_to_ts(match.group(1))
            ip = match.group(2).strip().lstrip("·").strip()

        like_text = re.sub(r"[^\d.万亿]", "", text_of(raw.get("likes")))[:12]
        likes = parse_count(like_text) if like_text else 0

        is_sub = bool(raw.get("sub"))
        parent = current_main if is_sub else ""
        item = CommentItem(
            platform="douyin",
            content_id=content_id,
            comment_id=_fingerprint(content_id, author, body),
            text=body,
            parent_id=parent,
            is_reply=1 if parent else 0,
            like_count=likes,
            ip_location=ip,
            publish_time=stamp,
            author_name=author,
            raw=raw,
        )
        if not is_sub:
            current_main = item.comment_id
        items.append(item)
    return items


def parse_comment_rows(rows: Any, platform: str, content_id: str) -> list[CommentItem]:
    """把页面里的评论条（innerText 行）解析成评论对象。

    评论区 DOM 的文本是固定的几行：作者 / 正文 / [标签] / 日期+IP / 点赞 / 回复，
    按形状从右往左剥离，比依赖混淆类名稳。
    """
    items: list[CommentItem] = []
    current_main = ""
    for raw in rows if isinstance(rows, list) else []:
        if not isinstance(raw, dict):
            continue
        lines = _split_lines(text_of(raw.get("text")))
        if len(lines) < 2:
            continue
        author = lines[0]
        rest = lines[1:]

        def pop_tags() -> None:
            while rest and (rest[-1] in DOM_TAGS or EXPAND_TEXT_RE.match(rest[-1])):
                rest.pop()

        # 顺序是「标签 → 点赞数 → 标签 → 日期+IP」，中间会夹着按钮文案，得反复剥
        pop_tags()
        likes = 0
        if rest and COUNT_RE.match(rest[-1].strip()):
            likes = parse_count(rest.pop().strip())
            pop_tags()

        stamp, ip = 0, ""
        if rest:
            match = COMMENT_DATE_RE.match(rest[-1].strip())
            if match:
                stamp = _date_to_ts(match.group(1))
                ip = match.group(2).strip().lstrip("·").strip()
                rest.pop()

        body = "\n".join(
            line for line in rest
            if line not in DOM_TAGS and line.strip() not in {"...", "…"}
        ).strip()
        # 抖音长评论折叠时正文前会带 "..."，它不是内容
        body = re.sub(r"^(\.{3,}|…+)\s*", "", body).strip()
        if not body:
            continue

        is_sub = bool(raw.get("sub"))
        parent = current_main if is_sub else ""
        item = CommentItem(
            platform=platform,
            content_id=content_id,
            comment_id=_fingerprint(content_id, author, body),
            text=body,
            parent_id=parent,
            is_reply=1 if parent else 0,
            like_count=likes,
            ip_location=ip,
            publish_time=stamp,
            author_name=author,
            raw=raw,
        )
        if not is_sub:
            current_main = item.comment_id
        items.append(item)
    return items


def _text_key(item: CommentItem) -> tuple[str, str]:
    return (item.author_name.strip(), re.sub(r"[\W_]+", "", item.text or "")[:12])


def unify_comment_ids(
    api_items: list[CommentItem],
    dom_items: list[CommentItem],
) -> tuple[list[CommentItem], list[CommentItem]]:
    """把 DOM 条目的指纹 id 映射成接口的原生 comment_id。

    两套 id 混用时，主楼可能来自 DOM、回复来自接口，父子关系就断了。
    这里按「作者 + 文本」把两边对齐，并把 parent_id 里的指纹一起改写。
    """
    if not api_items or not dom_items:
        return api_items, dom_items

    key_to_api = {_text_key(item): item.comment_id for item in api_items}
    remap: dict[str, str] = {}
    for item in dom_items:
        api_id = key_to_api.get(_text_key(item))
        if api_id:
            remap[item.comment_id] = api_id

    if not remap:
        return api_items, dom_items

    for item in dom_items:
        item.comment_id = remap.get(item.comment_id, item.comment_id)
        if item.parent_id:
            item.parent_id = remap.get(item.parent_id, item.parent_id)
    return api_items, dom_items


def merge_comment_sources(
    api_items: list[CommentItem],
    dom_items: list[CommentItem],
    limit: int,
) -> list[CommentItem]:
    """接口数据和 DOM 数据合并去重。

    接口条目有原生 comment_id 和精确时间，优先；DOM 补首屏（接口不发请求的那部分）。
    """
    merged: list[CommentItem] = []
    seen: set[tuple[str, str]] = set()
    for item in list(api_items) + list(dom_items):
        # DOM 的文本常带 "..." 截断或残留标点，接口的是完整文本；
        # 只用「作者 + 去符号后的前 24 字」做归一键，避免同一条被算两次。
        key = _text_key(item)
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged[:limit]


def _fingerprint(content_id: str, author: str, body: str) -> str:
    """稳定指纹：Python 的 hash() 每次进程启动都会变，不能用来做去重键。"""
    digest = hashlib.md5(f"{content_id}|{author}|{body}".encode("utf-8")).hexdigest()[:12]
    return f"{content_id}:dom:{digest}"


def _split_lines(text: str) -> list[str]:
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def parse_douyin_dom_comments(rows: Any, content_id: str) -> list[CommentItem]:
    """DOM 兜底：接口没拦到时用页面文本重建评论（无原生 id，用内容指纹）。"""
    items: list[CommentItem] = []
    for raw in rows if isinstance(rows, list) else []:
        if not isinstance(raw, dict):
            continue
        lines = _split_lines(text_of(raw.get("text")))
        if len(lines) < 2:
            continue
        author = text_of(raw.get("alt")).strip() or lines[0]
        body = lines[1] if len(lines) > 1 else lines[0]
        if body.startswith(author):
            body = body[len(author):].strip()
        if not body:
            continue
        fingerprint = _fingerprint(content_id, author, body)
        items.append(
            CommentItem(
                platform="douyin",
                content_id=content_id,
                comment_id=fingerprint,
                text=body,
                author_name=author,
                like_count=0,
                raw=raw,
            )
        )
    return items


def parse_xhs_dom_comments(rows: Any, content_id: str) -> list[CommentItem]:
    items: list[CommentItem] = []
    for raw in rows if isinstance(rows, list) else []:
        if not isinstance(raw, dict):
            continue
        lines = _split_lines(text_of(raw.get("text")))
        if len(lines) < 2:
            continue
        author = text_of(raw.get("alt")).strip() or lines[0]
        body = lines[1]
        if body.startswith(author):
            body = body[len(author):].strip()
        if not body:
            continue
        fingerprint = _fingerprint(content_id, author, body)
        items.append(
            CommentItem(
                platform="xhs",
                content_id=content_id,
                comment_id=fingerprint,
                text=body,
                author_name=author,
                like_count=0,
                raw=raw,
            )
        )
    return items


def dedupe_by_content_id(items: list[ContentItem]) -> list[ContentItem]:
    seen: set[str] = set()
    out: list[ContentItem] = []
    for item in items:
        if not item.content_id or item.content_id in seen:
            continue
        seen.add(item.content_id)
        out.append(item)
    return out


__all__ = [
    "DOUYIN_COMMENT_JS",
    "DOUYIN_SEARCH_JS",
    "SEARCH_STATE_JS",
    "XHS_COMMENT_JS",
    "XHS_SEARCH_JS",
    "COMMENT_DATE_RE",
    "dedupe_by_content_id",
    "merge_comment_sources",
    "unify_comment_ids",
    "parse_comment_rows",
    "parse_douyin_cards",
    "parse_douyin_dom_comments",
    "parse_xhs_cards",
    "parse_xhs_dom_comments",
]
