"""Local identities, credits and artwork. An image reference never determines gender."""

import collections
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageOps

EXT = {
    "JPEG": "jpg",
    "PNG": "png",
    "WEBP": "webp",
    "BMP": "bmp",
    "GIF": "gif",
    "AVIF": "avif",
}
MAX_BYTES = 20 * 1024 * 1024


def image_info(data, limit=MAX_BYTES):
    if not 0 < len(data) <= limit:
        raise ValueError("图片大小超出限制")
    with Image.open(io.BytesIO(data)) as im:
        if im.format not in EXT or im.width * im.height > 50000000:
            raise ValueError("图片格式或尺寸不支持")
        ext = EXT[im.format]
        im.verify()
    return hashlib.sha256(data).hexdigest() + "." + ext


def delivery_bytes(path):
    """Preserve the original on disk, re-encode large or uncommon images only for delivery."""
    path = Path(path)
    if path.stat().st_size <= 6 * 1024 * 1024 and path.suffix.lower() in (
        ".jpg",
        ".png",
        ".gif",
    ):
        return path.read_bytes()
    with Image.open(path) as original:
        original.thumbnail((2560, 2560))
        image = ImageOps.exif_transpose(original).convert("RGBA")
        rgb = Image.new("RGB", image.size, "white")
        rgb.paste(image, mask=image.getchannel("A"))
        result = io.BytesIO()
        rgb.save(result, format="JPEG", quality=91)
        return result.getvalue()


def encode(value):
    return json.dumps(value, ensure_ascii=False)


class Catalog:
    def __init__(self, root):
        self.root = Path(root)
        self.blobs = self.root / "art"
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "catalog.sqlite3"
        with self.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS roles(
                id TEXT PRIMARY KEY, work TEXT NOT NULL, name TEXT NOT NULL,
                bgm INTEGER UNIQUE, gender TEXT NOT NULL, details TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS images(
                id TEXT REFERENCES roles(id), file TEXT, origin TEXT, PRIMARY KEY(id,file)
            );
            CREATE TABLE IF NOT EXISTS subjects(
                sid INTEGER, id TEXT REFERENCES roles(id), title TEXT, PRIMARY KEY(sid,id)
            );
            CREATE TABLE IF NOT EXISTS legacy(
                original TEXT PRIMARY KEY, id TEXT REFERENCES roles(id), file TEXT
            );
            """)

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.db, timeout=15)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        try:
            with c:
                yield c
        finally:
            c.close()

    def store(self, data, limit=MAX_BYTES):
        filename = image_info(data, limit)
        dest = self.blobs / filename
        if not dest.is_file():
            with tempfile.NamedTemporaryFile(dir=self.blobs, delete=False) as f:
                f.write(data)
            os.replace(f.name, dest)
        return filename

    @staticmethod
    def role(c, work, name, details, key=None):
        bgm = details.get("id")
        if bgm:
            row = c.execute("SELECT id FROM roles WHERE bgm=?", (bgm,)).fetchone()
            if row:
                return row["id"]
        key = key or "@" + uuid.uuid4().hex
        c.execute(
            "INSERT INTO roles VALUES(?,?,?,?,?,?)",
            (key, work, name, bgm, details.get("gender", "unknown"), encode(details)),
        )
        return key

    def import_role(self, sid, title, info, data=None):
        if info.get("gender") != "female" or not info.get("id"):
            raise ValueError("仅允许女性角色")
        filename = self.store(data) if data else None
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            key = self.role(c, title, info.get("cn") or info["original"], info)
            c.execute(
                "UPDATE roles SET gender='female',details=? WHERE id=?",
                (encode(info), key),
            )
            c.execute("INSERT OR IGNORE INTO subjects VALUES(?,?,?)", (sid, key, title))
            if filename:
                c.execute(
                    "INSERT OR IGNORE INTO images VALUES(?,?,?)",
                    (key, filename, "bangumi"),
                )
            return key

    def has_art(self, bgm):
        with self.connect() as c:
            return any(
                (self.blobs / r[0]).is_file()
                for r in c.execute(
                    "SELECT file FROM images JOIN roles USING(id) WHERE bgm=?", (bgm,)
                )
            )

    def upload(self, key, data):
        with self.connect() as c:
            if not c.execute(
                "SELECT 1 FROM roles WHERE id=? AND gender='female'", (key,)
            ).fetchone():
                raise ValueError("请先核实女性角色身份")
            filename = self.store(data)
            c.execute(
                "INSERT OR IGNORE INTO images VALUES(?,?,?)", (key, filename, "upload")
            )

    def review(self, key, info=None):
        """Only unconfirmed records can be attached. Never transfer an existing unlock."""
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM roles WHERE id=?", (key,)).fetchone()
            if not row or row["gender"] != "unknown":
                raise ValueError("仅可审核待确认条目")
            if info is None:
                info = json.loads(row["details"])
                info.update(gender="female", verified="manual")
            if info["gender"] != "female":
                raise ValueError("该 Bangumi 条目未确认为女性")
            other = c.execute(
                "SELECT id FROM roles WHERE bgm=?", (info.get("id"),)
            ).fetchone()
            if other and other[0] != key:
                target = other[0]
                c.execute(
                    "INSERT OR IGNORE INTO images SELECT ?,file,origin FROM images WHERE id=?",
                    (target, key),
                )
                c.execute("DELETE FROM images WHERE id=?", (key,))
                c.execute("UPDATE legacy SET id=? WHERE id=?", (target, key))
                c.execute("DELETE FROM roles WHERE id=?", (key,))
                key = target
            c.execute(
                "UPDATE roles SET gender='female',bgm=?,details=? WHERE id=?",
                (info.get("id"), encode(info), key),
            )

    def snapshot(self):
        items = {}
        with self.connect() as c:
            c.execute("BEGIN")
            for r in c.execute("SELECT * FROM roles ORDER BY work,name"):
                info = json.loads(r["details"])
                items[r["id"]] = dict(
                    key=r["id"],
                    name=r["name"],
                    work=r["work"],
                    gender=r["gender"],
                    bgm=r["bgm"],
                    info=info,
                    photos=[],
                    covers=[],
                    subjects=[],
                )
            for r in c.execute("SELECT * FROM subjects"):
                items[r["id"]]["subjects"].append(r["title"])
            for r in c.execute("SELECT * FROM images ORDER BY file"):
                if (self.blobs / r["file"]).is_file():
                    target = "covers" if r["origin"] == "bangumi" else "photos"
                    items[r["id"]][target].append(r["id"] + "/" + r["file"])
        return Snapshot(items, self.blobs)


class Snapshot:
    """Build once per catalog change. The hot path uses only in-memory lookups."""

    def __init__(self, items, blobs):
        self.items = items
        self.paths = {}
        self.draw = {}
        self.pool = []
        self.labels = {}
        for key, item in items.items():
            self.labels[key] = (item["name"], item["work"])
            refs = item["photos"] + item["covers"]
            for ref in refs:
                self.paths[ref] = str(blobs / ref.split("/", 1)[1])
            if item["gender"] == "female":
                # Text-only characters also participate; no remote call at draw time.
                self.draw[key] = item["photos"] or item["covers"] or [key + "/pending"]
                self.pool.extend(self.draw[key])

    def page(self, status, query, page):
        candidates = [
            v
            for v in self.items.values()
            if (not status or v["gender"] == status)
            and query.casefold()
            in " ".join(
                [
                    v["name"],
                    v["work"],
                    str(v["bgm"] or ""),
                    *v["subjects"],
                    v["info"].get("cn", ""),
                    v["info"].get("original", ""),
                    *v["info"].get("aliases", []),
                ]
            ).casefold()
        ]
        pages = max(1, (len(candidates) + 23) // 24)
        page = min(max(1, page), pages)
        return dict(
            items=candidates[(page - 1) * 24 : page * 24],
            page=page,
            pages=pages,
            total=len(candidates),
            counts=dict(collections.Counter(i["gender"] for i in self.items.values())),
            images=len(self.paths),
            missing=sum(v[0].endswith("/pending") for v in self.draw.values()),
        )
