"""ika 个股 Markdown 笔记及图片，只通过主站本机接口访问。"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from PIL import Image, UnidentifiedImageError


NOTE_ROOT = Path(__file__).resolve().parents[1] / "研究笔记"
TEXT_LIMIT = 2 * 1024 * 1024
IMAGE_LIMIT = 12 * 1024 * 1024
IMAGE_TYPES = {"PNG": ("png", "image/png"), "JPEG": ("jpg", "image/jpeg"),
               "GIF": ("gif", "image/gif"), "WEBP": ("webp", "image/webp")}
LOCK = RLock()
MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
ROUTE = re.compile(r"/ika-notes/([0-9]{6})/(note|preview|import|backup|images|images/[a-f0-9]{64}\.(?:png|jpg|gif|webp))")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".ika-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def read_note(path):
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {"text": "", "revision": None}
    return {"text": data.decode("utf-8-sig"), "revision": digest(data)}


def body(handler, limit):
    length = int(handler.headers.get("Content-Length", "-1"))
    if not 0 <= length <= limit or handler.headers.get("Transfer-Encoding"):
        raise ValueError("请求大小超出限制或缺少长度")
    handler.connection.settimeout(15)
    data = handler.rfile.read(length)
    if len(data) != length:
        raise ValueError("上传内容不完整")
    return data


def serve(handler):
    head = handler.command == "HEAD"
    headers = {"Vary": "Origin"}

    def reply(status, payload):
        handler._json(status, payload, head=head, headers=headers)

    if not handler._can_control(origin_port=handler.server.notes_origin_port) or handler.headers.get("Sec-Fetch-Site") == "cross-site":
        return reply(403, {"error": "请从本机 ika 页面访问研究笔记"})
    origin = handler.headers.get("Origin")
    if origin and origin != f"http://{handler.headers.get('Host')}":
        headers["Access-Control-Allow-Origin"] = origin
    match = ROUTE.fullmatch(urlsplit(handler.path).path)
    if not match:
        return reply(404, {"error": "笔记地址不存在"})
    if handler.command == "OPTIONS":
        handler.send_response(204)
        handler.send_header("Content-Length", "0")
        handler.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST")
        handler.send_header("Access-Control-Allow-Headers", "Content-Type")
        for name, value in headers.items():
            handler.send_header(name, value)
        handler.end_headers()
        return
    code, action = match.groups()
    folder = NOTE_ROOT / code
    path = folder / "研究笔记.md"
    try:
        if handler.command in ("GET", "HEAD"):
            if action == "note":
                return reply(200, read_note(path))
            if action.startswith("images/"):
                data = (folder / action).read_bytes()
                content_type = next(mime for ext, mime in IMAGE_TYPES.values() if action.endswith("." + ext))
                handler.send_response(200)
                handler.send_header("Content-Type", content_type)
                handler.send_header("Content-Length", str(len(data)))
                handler.send_header("Cache-Control", "private, no-cache")
                handler.send_header("X-Content-Type-Options", "nosniff")
                for name, value in headers.items():
                    handler.send_header(name, value)
                handler.end_headers()
                if not head:
                    handler.wfile.write(data)
                return
            return reply(405, {"error": "请求方式不支持"})

        if action == "images":
            data = body(handler, IMAGE_LIMIT)
            with Image.open(io.BytesIO(data)) as image:
                if image.format not in IMAGE_TYPES:
                    raise ValueError("请选择 PNG、JPEG、GIF 或 WebP 图片")
                ext, _ = IMAGE_TYPES[image.format]
                image.verify()
            rel = f"images/{digest(data)}.{ext}"
            with LOCK:
                if not (folder / rel).exists():
                    atomic_write(folder / rel, data)
            return reply(200, {"path": rel})
        if action not in ("note", "import", "backup", "preview"):
            return reply(405, {"error": "请求方式不支持"})
        if handler.headers.get_content_type() != "application/json":
            return reply(415, {"error": "需要 JSON 内容"})
        payload = json.loads(body(handler, TEXT_LIMIT * 6 + 4096).decode("utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
            raise ValueError("笔记文本无效")
        text = payload["text"]
        data = text.encode("utf-8")
        if len(data) > TEXT_LIMIT:
            raise ValueError("笔记正文超过 2 MiB，请将图片作为附件插入")
        if action == "preview":
            return reply(200, {"html": MARKDOWN.render(text)})
        with LOCK:
            current = read_note(path)
            if action == "backup":
                target = folder / f"编辑草稿-{digest(data)}.md"
                if not target.exists():
                    atomic_write(target, data)
                return reply(200, {"file": target.name})
            if action == "import":
                # 不同浏览器的旧稿可能不同，按内容去重保存为独立 Markdown。
                if current["revision"] is not None and current["text"] != text:
                    target = folder / f"旧浏览器笔记-{digest(data)}.md"
                else:
                    target = path
                if not target.exists():
                    atomic_write(target, data)
                return reply(200, {"file": target.name})
            if "revision" not in payload or payload["revision"] != current["revision"]:
                return reply(409, {"error": "项目笔记已更新，请核对磁盘版本后合并"})
            atomic_write(path, data)
        return reply(200, {"revision": digest(data)})
    except FileNotFoundError:
        return reply(404, {"error": "附件不存在"})
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return
    except (ValueError, UnicodeError, UnidentifiedImageError, Image.DecompressionBombError,
            SyntaxError, RecursionError) as exc:
        return reply(400, {"error": str(exc) or "请求内容无效"})
    except OSError:
        return reply(503, {"error": "笔记或图片读写失败，请检查文件权限和磁盘空间"})
