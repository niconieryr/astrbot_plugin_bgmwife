"""Match a legacy gallery to an official Bangumi Archive zip. No image uploads."""

import collections
import json
import re
import unicodedata
import zipfile
from pathlib import Path

EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"}
TITLES = {
    "碧蓝档案": "蔚蓝档案",
    "明日方舟终末地": "明日方舟：终末地",
    "东方project": "东方Project",
    "fate": "Fate",
    "vocaloid": "VOCALOID",
}


def norm(s):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s).casefold())


def inventory(root):
    groups = {}
    for f in sorted(root.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in EXTENSIONS:
            continue
        if f.is_symlink() or not f.resolve().is_relative_to(root.resolve()):
            raise ValueError("图库内有外部链接")
        work, _, name = re.sub(r"_\d+$", "", f.stem).partition("!")
        if not name:
            raise ValueError("请按 作品!角色 命名")
        work = TITLES.get(work.casefold(), work)
        key = (work.strip().casefold(), name.strip().casefold())
        item = groups.setdefault(key, dict(work=work, name=name, files=[]))
        item["files"].append(f.relative_to(root).as_posix())
    return list(groups.values())


def field(box, name):
    m = re.search(r"\|\s*(?:" + name + r")\s*=\s*([^\r\n|{}]*)", box)
    return m.group(1).strip() if m else ""


def aliases(box):
    block = re.search(r"\|\s*别名\s*=\s*\{([^}]*)}", box)
    return (
        [
            x.split("|")[-1].strip()
            for x in re.findall(r"\[([^\]]+)]", block[1])
            if x.split("|")[-1].strip()
        ]
        if block
        else []
    )


def gender(s):
    if s.casefold() in ("女", "女性", "♀", "雌", "雌性", "母", "雌性单体", "雌性 100%", "female"):
        return "female"
    if s.casefold() in ("男", "男性", "♂", "雄", "male"):
        return "male"
    return "unknown"


def lookup_name(row):
    # Old artwork sometimes uses alternative translations.
    aliases = {("小魔女学园", "亚可·篝墩子"): "篝敦子"}
    return norm(aliases.get((row["work"], row["name"]), row["name"]))


def candidates(rows, archive):
    need = {lookup_name(g) for g in rows}
    chars = {}
    index = collections.defaultdict(set)
    subjects = collections.defaultdict(list)
    with zipfile.ZipFile(archive) as z:

        def entries(name):
            with z.open(name + ".jsonlines") as f:
                yield from map(json.loads, f)

        for d in entries("character"):
            if d["role"] != 1:
                continue
            box = d["infobox"] or ""
            cn = field(box, "简体中文名|中文名")
            names = [cn, d["name"], *aliases(box)]
            hits = {norm(s) for s in names if s} & need
            hits.update(
                {norm(part) for s in names[:2] for part in re.split("[/／]", s)} & need
            )
            if not hits:
                continue
            for k in hits:
                index[k].add(d["id"])
            chars[d["id"]] = dict(
                id=d["id"],
                original=d["name"],
                cn=cn,
                aliases=names[2:],
                gender=gender(field(box, "性别|性別")),
                birthday=field(box, "生日"),
                summary=(d["summary"] or "")[:2000],
                works=[],
            )
        for rel in entries("subject-characters"):
            if rel["character_id"] in chars:
                subjects[rel["subject_id"]].append(rel["character_id"])
        for d in entries("subject"):
            if d["id"] not in subjects:
                continue
            works = [
                s for s in [d["name_cn"], d["name"], *aliases(d["infobox"] or "")] if s
            ]
            for cid in subjects[d["id"]]:
                chars[cid]["works"].extend(works)
    return {
        "chars": {str(k): v for k, v in chars.items()},
        "index": {k: sorted(v) for k, v in index.items()},
    }


# A series name in the old file can correspond to many individual subjects.
SERIES = {
    "东方project": ("东方", "東方"),
    "崩坏系列": ("崩坏", "崩壊"),
    "灰色系列": ("灰色的", "グリザイア"),
    "炼金工房系列": ("炼金工房", "のアトリエ"),
    "暖暖系列": ("暖暖",),
    "异度之刃": ("异度神剑", "ゼノブレイド"),
    "超次元游戏海王星": ("游戏海王星", "ネプテューヌ"),
    "舰队collection": ("舰队收藏", "艦隊これくしょん"),
    "鹿乃子乃子虎视眈眈": ("鹿乃子", "しかのこのこのこ"),
    "碧蓝幻想": ("グランブルーファンタジー", "granbluefantasy"),
    "精灵宝可梦": ("宝可梦", "ポケットモンスター"),
    "乱马二分之一": ("乱马12",),
    "三坪房間的侵略者": ("三坪房间的侵略者",),
    "charlotte夏洛特": ("夏洛特",),
    "sdvx": ("soundvoltex",),
    "恋爱要在征服世界后": ("恋爱要在世界征服后",),
}


def score(row, candidate):
    title = norm(row["work"])
    if not title:
        return 0
    works = [norm(s) for s in candidate["works"]]
    if title in works:
        return 3
    if len(title) >= 3 and any(title in w for w in works):
        return 2
    if any(alias in w for w in works for alias in SERIES.get(title, ())):
        return 1
    return 0


def match(rows, data):
    for row in rows:
        ids = data["index"].get(lookup_name(row), [])
        scores = [(score(row, data["chars"][str(i)]), i) for i in ids]
        best = max([s for s, _ in scores], default=0)
        hits = [i for s, i in scores if s == best and s]
        if len(hits) == 1:
            row["bgm"] = hits[0]
        else:
            row["suggestions"] = (hits or ids)[:10]
    return rows


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "cache", type=Path, help="Private matching cache outside the repository"
    )
    args = parser.parse_args()
    rows = inventory(args.images)
    data = candidates(rows, args.archive)
    args.cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    print("roles", len(rows), "images", sum(len(r["files"]) for r in rows))
