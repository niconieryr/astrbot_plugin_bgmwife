"""Offline, one-shot migration. A new destination is required."""

import argparse
import collections
import json
from pathlib import Path

if __package__:
    from .archive_match import inventory, match
    from .catalog import Catalog, encode
else:
    from archive_match import inventory, match
    from catalog import Catalog, encode


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def migrate_groups(source, target, index):
    counts = collections.Counter()
    config = target / "config"
    profiles = target / "profile"
    config.mkdir()
    profiles.mkdir()
    for path in source.glob("*.json"):
        if not path.stem.isdecimal():
            continue
        assignments = {}
        gallery = {}
        for uid, old in read(path).items():
            ref = index.get(old["img"].replace("\\", "/"))
            if not ref:
                counts["held"] += 1
                continue
            nick = old.get("owner", "")
            key = ref.split("/")[0]
            assignments[uid] = dict(img=ref, date=old["date"], owner=nick)
            gallery[uid] = dict(nick=nick, wives={key: old["date"]}, stats={})
            counts["restored"] += 1
        (config / path.name).write_text(encode(assignments), encoding="utf8")
        (profiles / path.name).write_text(encode(gallery), encoding="utf8")
    for filename in ("records.json", "ntr_status.json"):
        if not (source / filename).is_file():
            continue
        data = read(source / filename)
        if filename == "records.json":
            data = {k: data[k] for k in ("change", "reset", "swap", "ntr") if k in data}
        (config / filename).write_text(encode(data), encoding="utf8")
    return dict(counts)


def migrate(images, cache, dest, groups=None):
    rows = match(inventory(images), cache)
    if not rows:
        raise ValueError("没有图片")
    dest.mkdir(mode=0o700, exist_ok=False)
    catalog = Catalog(dest)
    index = {}
    with catalog.connect() as c:
        for row in rows:
            if row.get("bgm"):
                info = dict(cache["chars"][str(row["bgm"])])
                info.pop("works", None)
            else:
                info = dict(suggestions=row["suggestions"])
            key = catalog.role(c, row["work"], row["name"], info)
            for original in row["files"]:
                filename = catalog.store(
                    (images / original).read_bytes(), limit=64 * 1024 * 1024
                )
                c.execute(
                    "INSERT OR IGNORE INTO images VALUES(?,?,?)",
                    (key, filename, "legacy"),
                )
                c.execute("INSERT INTO legacy VALUES(?,?,?)", (original, key, filename))
                if info.get("gender") == "female":
                    index[original] = key + "/" + filename
    snap = catalog.snapshot()
    stats = snap.page("", "", 1)
    with catalog.connect() as c:
        matched = c.execute("SELECT count(bgm) FROM roles").fetchone()[0]
    result = dict(
        groups=len(rows),
        images=stats["images"],
        roles=stats["counts"],
        eligible_images=snap.images,
        matched=matched,
    )
    if groups:
        result["assignments"] = migrate_groups(groups, dest, index)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--groups", type=Path)
    args = parser.parse_args()
    print(encode(migrate(args.images, read(args.cache), args.dest, args.groups)))
