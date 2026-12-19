"""Merge the official Bangumi Wiki archive into a local catalog without fetching art."""

import argparse
import collections
import hashlib
import json
import zipfile
from pathlib import Path

if __package__:
    from .archive_match import aliases, field, gender
    from .catalog import Catalog, encode
else:
    from archive_match import aliases, field, gender
    from catalog import Catalog, encode


def read_archive(path):
    characters = {}
    credits = collections.defaultdict(list)
    titles = {}
    with zipfile.ZipFile(path) as z:

        def entries(table):
            with z.open(table + ".jsonlines") as stream:
                yield from map(json.loads, stream)

        for row in entries("character"):
            box = row.get("infobox") or ""
            if gender(field(box, "性别|性別")) != "female":
                continue
            # The character table also includes anthropomorphised ships and machines.
            # Eligibility follows the explicit gender field, independent of subject type.
            cid = int(row["id"])
            name = str(row["name"]).strip()
            cn = field(box, "简体中文名|中文名")
            details = dict(
                id=cid,
                gender="female",
                original=name,
                cn=cn,
                aliases=aliases(box),
                birthday=field(box, "生日"),
                summary=(row.get("summary") or "")[:2000],
            )
            characters[cid] = (cn or name or f"Bangumi #{cid}", encode(details))
        if not characters:
            raise ValueError("归档未包含女性角色")
        for rel in entries("subject-characters"):
            cid = rel["character_id"]
            if cid in characters:
                sid = rel["subject_id"]
                credits[cid].append((rel["type"], sid))
                titles[sid] = ""
        for row in entries("subject"):
            if row["id"] in titles:
                titles[row["id"]] = (row.get("name_cn") or row["name"] or "").strip()
    return characters, credits, titles


def sync(catalog, archive, digest=None):
    with Path(archive).open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest and digest.lower().removeprefix("sha256:") != sha:
        raise ValueError("归档 SHA-256 不匹配")
    characters, credits, titles = read_archive(archive)
    with catalog.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        existing = dict(c.execute("SELECT bgm,id FROM roles WHERE bgm IS NOT NULL"))
        new = 0
        for cid, (name, details) in characters.items():
            entries = sorted(credits.get(cid, ()))
            works = [(sid, titles[sid]) for _, sid in entries if titles[sid]]
            key = existing.get(cid)
            if key is None:
                key = f"@b{cid}"
                work = works[0][1] if works else ""
                c.execute(
                    "INSERT INTO roles VALUES(?,?,?,?,'female',?)",
                    (key, work, name, cid, details),
                )
                new += 1
            else:
                # Stable local identifiers preserve daily assignments and unlock history.
                c.execute(
                    "UPDATE roles SET gender='female',details=? WHERE id=?",
                    (details, key),
                )
            c.executemany(
                "INSERT OR IGNORE INTO subjects VALUES(?,?,?)",
                ((sid, key, title) for sid, title in works),
            )
        actual = {
            r[0] for r in c.execute("SELECT bgm FROM roles WHERE gender='female'")
        }
        if characters.keys() - actual:
            raise RuntimeError("导入不完整，回滚事务")
        total = c.execute(
            "SELECT count(*) FROM roles WHERE gender='female'"
        ).fetchone()[0]
        result = dict(
            archive=Path(archive).name,
            sha256=sha,
            archive_female=len(characters),
            added=new,
            matched=len(characters) - new,
            eligible=total,
            works=sum(bool(t) for t in titles.values()),
        )
        c.execute(
            "INSERT OR REPLACE INTO archive_info VALUES('latest',?)", (encode(result),)
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("data", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    print(encode(sync(Catalog(args.data), args.archive, args.sha256)), flush=True)
