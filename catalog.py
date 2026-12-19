"""Local identities, credits and artwork. An image reference never determines gender."""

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
            CREATE TABLE IF NOT EXISTS archive_info (name TEXT PRIMARY KEY, report TEXT);
            CREATE INDEX IF NOT EXISTS page_order ON roles(gender,work,name,id);
            CREATE INDEX IF NOT EXISTS credits ON subjects(id);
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

    def archive_report(self):
        with self.connect() as c:
            row = c.execute("SELECT report FROM archive_info WHERE name='latest'").fetchone()
            return json.loads(row[0]) if row else {}

    def snapshot(self):
        # Keep descriptions, aliases and credits on disk even for a six-figure catalog.
        snap = Snapshot(self)
        with self.connect() as c:
            c.execute("BEGIN")
            report = c.execute(
                "SELECT report FROM archive_info WHERE name='latest'"
            ).fetchone()
            snap.archive = json.loads(report[0]) if report else {}
            for key, title, name, cid in c.execute(
                "SELECT id,work,name,bgm FROM roles WHERE gender='female' ORDER BY work='',work,name,id"
            ):
                snap.labels[key] = (name, title)
                snap.bgm[key] = cid
                snap.draw[key] = [key + "/pending"]
            for key, filename, origin in c.execute(
                "SELECT id,file,origin FROM images ORDER BY origin='bangumi',file"
            ):
                if not (self.blobs / filename).is_file():
                    continue
                snap.add_art(key, filename, origin)
        snap.draw.keys_tuple = tuple(snap.draw)
        snap.source_count = len({work for _, work in snap.labels.values() if work})
        return snap

    def save_cover(self, key, cid, data):
        """The role may have been updated by an administrator during download."""
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute(
                "SELECT 1 FROM roles WHERE id=? AND bgm=? AND gender='female'",
                (key, cid),
            ).fetchone():
                return None
            for filename, origin in c.execute(
                "SELECT file,origin FROM images WHERE id=? ORDER BY origin='bangumi',file",
                (key,),
            ):
                if (self.blobs / filename).is_file():
                    return filename, origin
            filename = self.store(data)
            c.execute(
                "INSERT OR IGNORE INTO images VALUES(?,?,?)", (key, filename, "bangumi")
            )
            return filename, "bangumi"

    def records(self, status, query, page):
        where = ["1"]
        params = []
        if status:
            where.append("gender=?")
            params.append(status)
        if query:
            where.append("""(instr(lower(name || ' ' || work || ' ' || ifnull(bgm,'') || ' ' ||
                ifnull(json_extract(details,'$.cn'),'') || ' ' ||
                ifnull(json_extract(details,'$.original'),'') || ' ' ||
                ifnull(json_extract(details,'$.aliases'),'')), lower(?)) OR
                EXISTS (SELECT 1 FROM subjects WHERE subjects.id=roles.id AND instr(lower(title),lower(?))))""")
            params.extend([query, query])
        clauses = " AND ".join(where)
        with self.connect() as c:
            c.execute("BEGIN")
            counts = dict(
                c.execute("SELECT gender,count(*) FROM roles GROUP BY gender")
            )
            total = c.execute(
                "SELECT count(*) FROM roles WHERE " + clauses, params
            ).fetchone()[0]
            pages = max(1, (total + 23) // 24)
            page = min(max(1, page), pages)
            items = []
            for r in c.execute(
                "SELECT * FROM roles WHERE "
                + clauses
                + " ORDER BY work,name,id LIMIT 24 OFFSET ?",
                [*params, (page - 1) * 24],
            ):
                key = r["id"]
                item = dict(
                    key=key,
                    name=r["name"],
                    work=r["work"],
                    gender=r["gender"],
                    bgm=r["bgm"],
                    info=json.loads(r["details"]),
                    photos=[],
                    covers=[],
                    subjects=[
                        t
                        for (t,) in c.execute(
                            "SELECT title FROM subjects WHERE id=?", (key,)
                        )
                    ],
                )
                for f, origin in c.execute(
                    "SELECT file,origin FROM images WHERE id=? ORDER BY file", (key,)
                ):
                    if (self.blobs / f).is_file():
                        item["covers" if origin == "bangumi" else "photos"].append(
                            key + "/" + f
                        )
                items.append(item)
        return dict(items=items, page=page, pages=pages, total=total, counts=counts)


class DrawPool(dict):
    """Membership is fixed per snapshot. Artwork can arrive after the first draw."""

    keys_tuple = ()


class Snapshot:
    def __init__(self, catalog):
        self.catalog = catalog
        self.labels = {}
        self.bgm = {}
        self.paths = {}
        self.draw = DrawPool()
        self.first = {}
        self.local = set()
        self.images = 0

    def add_art(self, key, filename, origin):
        ref = key + "/" + filename
        self.paths[ref] = str(self.catalog.blobs / filename)
        if key not in self.draw or (origin == "bangumi" and key in self.local):
            return
        refs = self.draw[key] if key in self.first else []
        if origin != "bangumi" and key not in self.local:
            self.local.add(key)
            self.images -= len(refs)
            refs = []
        if ref not in refs:
            self.draw[key] = [*refs, ref]
            self.first[key] = self.draw[key][0]
            self.images += 1

    def resolve(self, img):
        if isinstance(img, str) and img.endswith("/pending"):
            return self.first.get(img.partition("/")[0])
        return img

    def page(self, status, query, page):
        return dict(
            self.catalog.records(status, query, page),
            images=len(self.paths),
            archive=self.archive,
            missing=len(self.draw) - len(self.first),
        )
