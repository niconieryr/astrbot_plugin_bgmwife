"""WebUI 面板的数据：把群数据整理成页面（views/panel）要的 JSON

这里不保存状态，也不接触请求对象；读哪个群的文件、什么时候加锁由 main.py 决定。
返回值都是可以直接转成 JSON 的字典和列表。
"""

import hashlib
import json
import os
import re
from collections import Counter
from functools import lru_cache

from .storage import (
    RESERVED_NAMES,
    format_wife,
    has_today_wife,
    normalize_name,
    split_wife_key,
    wife_key,
)
from .views import RANK_BOARDS, rank

# 群号只认这些字符：它会被拼进数据文件的路径，页面传来的值必须先过这一关
GROUP_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")
# 每日次数的类别，与 records.json 里的键一致
USAGE_KINDS = ("ntr", "change", "reset", "swap")
# 页面上每个榜单最多列出的人数
BOARD_SIZE = 50
# 分页接口每页条数的上限，以及搜索词的最大长度
MAX_PAGE_SIZE = 60
MAX_QUERY = 50
# 图鉴清理的清单里，改名、删除各自最多列出的条数，其余只给总数
CLEANUP_LIST_LIMIT = 300

class PanelError(Exception):
    """页面传来的参数不对，或者要操作的东西已经不在了；message 会显示在页面上"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def list_group_ids(dirs, mappings) -> list[str]:
    """有数据的群号：数据目录里的 <群号>.json，加上各类记录里出现过的群

    dirs: 要扫描的目录（当天的老婆记录、图鉴档案）；mappings: 以群号为键的字典。
    备份、损坏留档和临时文件（.bak / .broken / .tmp）不算。
    """
    found = set()
    for path in dirs:
        try:
            with os.scandir(path) as entries:
                names = [entry.name for entry in entries if entry.is_file()]
        except OSError:
            continue
        for name in names:
            stem, ext = os.path.splitext(name)
            if ext == ".json" and stem not in RESERVED_NAMES:
                found.add(stem)
    for mapping in mappings:
        found.update(key for key in mapping if isinstance(key, str))
    return sorted(
        (gid for gid in found if GROUP_ID.fullmatch(gid)),
        key=lambda gid: (len(gid), gid),
    )


def clamp_int(value, default: int, low: int, high: int) -> int:
    """把页面传来的数字限制在 [low, high] 内，不是整数时用默认值"""
    if isinstance(value, bool) or not isinstance(value, int):
        value = default
    return max(low, min(high, value))


def _wife_item(key: str, img=None, **extra) -> dict:
    """页面上的一格老婆"""
    chara, source = split_wife_key(key)
    return {
        "key": key,
        "name": chara,
        "source": source or "",
        "initial": chara[:1],
        "img": img if isinstance(img, str) else None,
        **extra,
    }


def _progress(keys, pool_keys) -> dict:
    """收集进度；只算图片池里还有的角色，其余计入 gone。拿不到图片列表时 total 为 0"""
    keys = set(keys)
    if not pool_keys:
        return {"count": len(keys), "total": 0, "gone": 0}
    have = sum(1 for key in keys if key in pool_keys)
    return {"count": have, "total": len(pool_keys), "gone": len(keys) - have}


def _names(cfg: dict, profiles: dict) -> dict[str, str]:
    """{用户: 昵称}：图鉴档案里的昵称优先，其次是今天老婆记录里的"""
    names = {}
    for uid, wife in cfg.items():
        owner = wife.get("owner") if isinstance(wife, dict) else None
        if isinstance(owner, str) and owner:
            names[uid] = owner
    for uid, profile in profiles.items():
        if profile["nick"]:
            names[uid] = profile["nick"]
    return names


def _today_wives(cfg: dict, today: str) -> list[tuple[str, str, dict]]:
    """今天有老婆的人 [(用户, 角色键, 老婆记录)]"""
    wives = []
    for uid, wife in cfg.items():
        if not has_today_wife(cfg, uid, today):
            continue
        key = wife_key(wife.get("img"))
        if key:
            wives.append((uid, key, wife))
    return wives


def group_summary(gid: str, cfg: dict, profiles: dict, today: str, ntr_on) -> dict:
    """总览里的一个群"""
    return {
        "gid": gid,
        "wives_today": len(_today_wives(cfg, today)),
        "members": sum(1 for profile in profiles.values() if profile["wives"]),
        "collected": len({key for p in profiles.values() for key in p["wives"]}),
        "ntr_on": bool(ntr_on),
    }


def group_detail(
    gid: str,
    cfg: dict,
    profiles: dict,
    today: str,
    ntr_on,
    records: dict,
    swap_requests: dict,
    limits: dict,
    pool_keys,
) -> dict:
    """一个群的全部数据：今天的老婆、图鉴进度、成员、排行、今天用掉的次数、交换请求

    records: 插件的次数记录 {类别: {群: {用户: {"date", "count"}}}}
    swap_requests: 交换请求 {群: {发起者: {"target", "date"}}}
    limits: 各类别的每日上限 {类别: 次数}
    """
    names = _names(cfg, profiles)

    def name_of(uid) -> str:
        return names.get(uid) or str(uid)

    today_wives = _today_wives(cfg, today)
    owners = Counter(key for _, key, _ in today_wives)
    wives = [
        _wife_item(
            key,
            wife.get("img"),
            uid=uid,
            owner=str(wife.get("owner") or "神秘群友"),
            clash=owners[key] > 1,
        )
        for uid, key, wife in today_wives
    ]
    # 撞老婆的排在前面，其余保持原有顺序
    wives.sort(key=lambda item: not item["clash"])

    usage: dict[str, dict] = {}
    for kind in USAGE_KINDS:
        for uid, rec in (records.get(kind, {}).get(gid) or {}).items():
            count = rec.get("count")
            if rec.get("date") == today and isinstance(count, int) and count > 0:
                row = usage.setdefault(
                    uid, {"uid": uid, "name": name_of(uid), **dict.fromkeys(USAGE_KINDS, 0)}
                )
                row[kind] = count

    swaps = []
    for uid, rec in (swap_requests.get(gid) or {}).items():
        if rec.get("date") != today:
            continue
        target = str(rec.get("target") or "")
        swaps.append(
            {
                "uid": uid,
                "name": name_of(uid),
                "target": target,
                "target_name": name_of(target),
            }
        )

    members = [
        {
            "uid": uid,
            "name": profile["nick"] or uid,
            "collected": len(profile["wives"]),
            "ntr_ok": profile["stats"].get("ntr_ok", 0),
            "ntr_lost": profile["stats"].get("ntr_lost", 0),
            "revenge_ok": profile["stats"].get("revenge_ok", 0),
        }
        for uid, profile in profiles.items()
    ]
    members.sort(key=lambda member: -member["collected"])

    boards = []
    for board, (title, _, unit) in RANK_BOARDS.items():
        entries = rank(profiles, board)
        boards.append(
            {
                "id": board,
                # 榜单名前面的表情只用于群里的文字版
                "title": title.split(" ", 1)[-1],
                "unit": unit,
                "total": len(entries),
                "items": [
                    {key: entry[key] for key in ("rank", "uid", "name", "value")}
                    for entry in entries[:BOARD_SIZE]
                ],
            }
        )

    return {
        "gid": gid,
        "today": today,
        "ntr_on": bool(ntr_on),
        "wives": wives,
        "progress": _progress(
            (key for profile in profiles.values() for key in profile["wives"]),
            pool_keys,
        ),
        "members": members,
        "boards": boards,
        "limits": limits,
        "usage": list(usage.values()),
        "swaps": swaps,
    }


def member_gallery(
    profiles: dict, uid: str, page, size, pool_keys, images: dict
) -> dict:
    """某位群友的图鉴，最近解锁的排在前面

    images: {角色键: 图片标识}，用来给每一格配缩略图；图片池里已经没有的角色标 gone。
    """
    profile = profiles[uid]
    wives = sorted(profile["wives"].items(), key=lambda kv: (kv[1], kv[0]), reverse=True)
    size = clamp_int(size, 24, 1, MAX_PAGE_SIZE)
    pages = max(1, (len(wives) - 1) // size + 1)
    page = clamp_int(page, 1, 1, pages)
    start = (page - 1) * size
    return {
        "uid": uid,
        "name": profile["nick"] or uid,
        "progress": _progress(profile["wives"], pool_keys),
        "stats": {
            key: profile["stats"].get(key, 0)
            for key in ("ntr_ok", "ntr_lost", "revenge_ok")
        },
        "page": page,
        "pages": pages,
        "items": [
            _wife_item(
                key,
                images.get(key),
                # 解锁时间是「日期」或「日期T时:分:秒」，页面上只显示日期
                date=date[:10],
                gone=bool(pool_keys) and key not in pool_keys,
            )
            for key, date in wives[start : start + size]
        ],
    }


def pool_page(snapshot, query, page, size):
    """Only materialise the visible page. Browsing never downloads artwork."""
    needle = normalize_name(query[:MAX_QUERY]) if isinstance(query, str) else ""
    draw = snapshot.draw
    keys = draw.keys_tuple
    if needle:
        keys = [k for k in keys if needle in normalize_name(
                (snapshot.labels[k][1] or "") + "!" + snapshot.labels[k][0])]
    size = clamp_int(size, 30, 1, MAX_PAGE_SIZE)
    pages = max(1, (len(keys) - 1) // size + 1)
    page = clamp_int(page, 1, 1, pages)
    start = (page - 1) * size
    items = []
    for key in keys[start:start+size]:
        refs = draw[key]
        pending = refs[0].endswith("/pending")
        items.append(_wife_item(key, None if pending else refs[0], count=0 if pending else len(refs)))
    return {
        "images": snapshot.images,
        "characters": len(draw),
        "sources": snapshot.source_count,
        "matched": len(keys),
        "page": page,
        "pages": pages,
        "items": items,
    }


# ==================== 设置 ====================
# 「设置」页按 _conf_schema.json 生成，和 AstrBot 插件配置页读写的是同一份配置。

SCHEMA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_conf_schema.json")

# 设置页的分组：(分组名, [配置键])。每个配置键都要出现一次（tests 里有检查）
SETTING_GROUPS = (
    ("基础", ("admins", "need_prefix")),
    (
        "列表展示",
        ("render_mode", "render_text_commands", "card_template", "random_templates"),
    ),
    (
        "图片输出",
        (
            "render_scale",
            "render_image_type",
            "render_jpeg_quality",
            "render_timeout",
            "render_send_mode",
            "render_send_fallback",
        ),
    ),
    (
        "列表条目",
        ("group_wives_max", "gallery_page_size", "rank_top_n", "rank_single_top_n"),
    ),
    (
        "玩法",
        (
            "ntr_max",
            "ntr_possibility",
            "ntr_streak_penalty",
            "revenge_multiplier",
            "change_max_per_day",
            "swap_max_per_day",
            "reset_max_uses_per_day",
            "reset_success_rate",
            "reset_mute_duration",
            "clash_notice",
        ),
    ),
    ("Bangumi", ("archive_auto_sync", "bangumi_proxy")),
    ("回复文案", ("reply_texts",)),
    ("提示文案", ("hint_texts",)),
)
# 没有写明上限的数值配置，保存时的上限
MAX_NUMBER = 1_000_000_000
# 数值配置的取值范围 {配置键: (下限, 上限)}，与 main.py 读取配置时的限制一致（tests 里有检查）
SETTING_RANGES = {
    "render_jpeg_quality": (1, 100),
    "render_timeout": (10, 120),
    "group_wives_max": (4, 40),
    "gallery_page_size": (4, 40),
    "rank_top_n": (3, 10),
    "rank_single_top_n": (3, 30),
    "ntr_max": (0, MAX_NUMBER),
    "ntr_possibility": (0, 1),
    "ntr_streak_penalty": (0, 1),
    "revenge_multiplier": (0, MAX_NUMBER),
    "change_max_per_day": (-1, MAX_NUMBER),
    "swap_max_per_day": (0, MAX_NUMBER),
    "reset_max_uses_per_day": (0, MAX_NUMBER),
    "reset_success_rate": (0, 1),
    "reset_mute_duration": (0, MAX_NUMBER),
}
# 要填网址的配置项：留空表示用默认地址
URL_SETTINGS = ("bangumi_proxy",)
# 文字类配置的长度上限，以及列表（管理员）的条数上限
MAX_TEXT = 1000
MAX_LIST = 500

# 面板的外观：auto=跟随 WebUI 的亮暗主题，light / dark=固定为日间 / 夜间。
# 它不是插件配置项：由面板右上角的按钮切换，记在数据目录里（见 main.py）
PANEL_THEMES = ("auto", "light", "dark")


@lru_cache(maxsize=1)
def load_settings_schema() -> dict:
    """读出插件的配置定义（_conf_schema.json）；同步读文件且结果会缓存，首次调用放到线程里"""
    with open(SCHEMA_FILE, "r", encoding="utf-8") as f:
        schema = json.load(f)
    if not isinstance(schema, dict):
        raise ValueError("_conf_schema.json 的顶层不是对象")
    return schema


def _check_number(key: str, spec: dict, value):
    """校验一个数值配置，返回 int 或 float"""
    name = spec.get("description") or key
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PanelError(f"「{name}」需要填写数字")
    if value != value or value in (float("inf"), float("-inf")):
        raise PanelError(f"「{name}」需要填写数字")
    if spec["type"] == "int":
        if isinstance(value, float) and not value.is_integer():
            raise PanelError(f"「{name}」需要填写整数")
        value = int(value)
    low, high = SETTING_RANGES.get(key, (-MAX_NUMBER, MAX_NUMBER))
    if not low <= value <= high:
        if high < MAX_NUMBER:
            raise PanelError(f"「{name}」的取值范围是 [{low}, {high}]")
        raise PanelError(f"「{name}」不能小于 {low}")
    return value


def _check_text(name: str, value) -> str:
    if not isinstance(value, str):
        raise PanelError(f"「{name}」需要填写文字")
    if len(value) > MAX_TEXT:
        raise PanelError(f"「{name}」不能超过 {MAX_TEXT} 个字")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise PanelError(f"「{name}」中含有无法使用的控制字符")
    return value


def check_setting(key: str, spec: dict, value):
    """按配置定义校验页面传来的一个值，返回整理好的值；不合要求时抛出 PanelError

    object 类型（回复文案、提示文案）可以只传其中几条，返回的也只有这几条。
    """
    name = spec.get("description") or key
    kind = spec.get("type")
    options = spec.get("options")
    if kind == "bool":
        if not isinstance(value, bool):
            raise PanelError(f"「{name}」只能是开启或关闭")
        return value
    if kind in ("int", "float"):
        return _check_number(key, spec, value)
    if kind == "string":
        value = _check_text(name, value).strip()
        if options is not None:
            if value not in options:
                raise PanelError(f"「{name}」的取值不在可选范围内")
        elif key in URL_SETTINGS and value:
            if not value.lower().startswith(("http://", "https://")):
                raise PanelError(f"「{name}」需要以 http:// 或 https:// 开头")
        return value
    if kind == "list":
        if not isinstance(value, list) or len(value) > MAX_LIST:
            raise PanelError(f"「{name}」的格式不正确")
        items = []
        for item in value:
            # 旧配置里的管理员可能是数字
            if isinstance(item, int) and not isinstance(item, bool):
                item = str(item)
            item = _check_text(name, item).strip()
            if options is not None and item not in options:
                raise PanelError(f"「{name}」的取值不在可选范围内")
            if item and item not in items:
                items.append(item)
        # 勾选类的列表按配置定义里的顺序保存
        return [o for o in options if o in items] if options is not None else items
    if kind == "object":
        children = spec.get("items") or {}
        if not isinstance(value, dict):
            raise PanelError(f"「{name}」的格式不正确")
        checked = {}
        for sub, text in value.items():
            if sub not in children:
                raise PanelError(f"「{name}」中没有 {sub!r} 这一项")
            sub_name = children[sub].get("description") or sub
            checked[sub] = _check_text(sub_name, text)
        return checked
    raise PanelError(f"「{name}」不支持在面板中修改")


def check_settings(schema: dict, values) -> dict:
    """校验页面提交的一批设置 {配置键: 值}，返回整理好的值；不合要求时抛出 PanelError"""
    if not isinstance(values, dict) or not values:
        raise PanelError("没有需要保存的修改")
    checked = {}
    for key, value in values.items():
        if key not in schema:
            raise PanelError(f"没有 {key!r} 这个配置项")
        checked[key] = check_setting(key, schema[key], value)
    return checked


def change_limit(raw):
    """只有明确的 -1 表示不限次，避免把更小的无效值截断为 -1。"""
    if isinstance(raw, bool):
        return 3
    try:
        number = float(raw)
        return -1 if number == -1 else max(0, min(MAX_NUMBER, int(number)))
    except (TypeError, ValueError, OverflowError):
        return 3


def _loose_value(key: str, spec: dict, raw):
    """把已保存的配置值按插件读取配置时的宽松规则整理一遍

    插件读配置时会容错：数字写成了文字也认，选项不分大小写，「文字」算作 text。
    设置页显示的值要和插件实际采用的一致，所以这里用同样的规则；整理不了的原样交回，
    由调用方换成默认值。
    """
    kind = spec.get("type")
    options = spec.get("options")
    default = spec.get("default")
    if key == "change_max_per_day":
        return change_limit(raw)
    if kind == "bool":
        return default if raw is None else bool(raw)
    if kind in ("int", "float"):
        if isinstance(raw, bool):
            return default
        if not isinstance(raw, (int, float)):
            try:
                raw = float(raw)
            except (TypeError, ValueError):
                return default
        if raw != raw:  # NaN
            return default
        low, high = SETTING_RANGES.get(key, (-MAX_NUMBER, MAX_NUMBER))
        raw = max(low, min(high, raw))
        return int(raw) if kind == "int" else raw
    if kind == "string":
        text = "" if raw is None else str(raw).strip()
        if options is not None:
            text = text.lower()
            if key == "render_mode" and text == "文字":
                text = "text"
        return text
    if kind == "list" and isinstance(raw, list):
        items = [
            str(item).strip()
            for item in raw
            if isinstance(item, (str, int)) and not isinstance(item, bool)
        ]
        if options is not None:
            by_lower = {option.lower(): option for option in options}
            items = [by_lower[i.lower()] for i in items if i.lower() in by_lower]
        return items
    return raw


def current_settings(schema: dict, config) -> dict:
    """各配置项现在的值 {配置键: 值}，和插件实际采用的保持一致

    缺失或整理不了的用默认值，超出范围的数值取最近的边界；
    文案类（object）里没填或清空的条目显示默认文案。
    """
    values = {}
    for key, spec in schema.items():
        raw = config.get(key)
        if spec.get("type") == "object":
            stored = raw if isinstance(raw, dict) else {}
            values[key] = {
                sub: stored[sub]
                if isinstance(stored.get(sub), str) and stored[sub].strip()
                else child.get("default", "")
                for sub, child in (spec.get("items") or {}).items()
            }
            continue
        try:
            values[key] = check_setting(key, spec, _loose_value(key, spec, raw))
        except PanelError:
            values[key] = spec.get("default")
    return values


def settings_payload(schema: dict, config) -> dict:
    """设置页要的全部内容：分组、配置定义、现在的值、数值范围"""
    return {
        "groups": [
            {"title": title, "keys": list(keys)} for title, keys in SETTING_GROUPS
        ],
        "schema": schema,
        "values": current_settings(schema, config),
        "ranges": {
            key: [low, high if high < MAX_NUMBER else None]
            for key, (low, high) in SETTING_RANGES.items()
        },
    }


def cleanup_token(gid: str, plan: dict) -> str:
    """一份图鉴清理方案的指纹：页面预览时拿到它，确认执行时带回来

    确认时重新算一遍方案，指纹对不上（图鉴或图片列表在这期间变了）就不执行，
    保证执行的内容和页面上看到的预览完全相同。
    """
    scheme = [gid, sorted(plan["rename"].items()), sorted(plan["remove"])]
    text = json.dumps(scheme, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def cleanup_report(
    plan: dict, pool_size: int, state: str, token: str, backup: str = ""
) -> dict:
    """图鉴清理的预览或结果

    state: preview=预览 changed=方案和预览时不同，没有执行 done=已执行；
    图鉴里没有记录、或没有要清理的记录时，这里改成 empty / clean。
    """
    if not plan["total"]:
        state = "empty"
    elif not plan["stale"]:
        state = "clean"
    guessed = set(plan["guessed"])
    rename = [
        {"from": format_wife(old), "to": format_wife(new), "guessed": old in guessed}
        for old, new in plan["rename"].items()
    ]
    # 按角色名猜出来的排在前面，方便核对
    rename.sort(key=lambda item: not item["guessed"])
    return {
        "state": state,
        "pool_size": pool_size,
        **{
            key: plan[key]
            for key in ("total", "stale", "users", "renamed", "renamed_guess", "removed")
        },
        "rename": rename[:CLEANUP_LIST_LIMIT],
        "rename_total": len(rename),
        "remove": [format_wife(key) for key in plan["remove"][:CLEANUP_LIST_LIMIT]],
        "remove_total": len(plan["remove"]),
        # 超过一半的记录都对不上，多半是图片列表地址或本地图库配错了
        "majority": plan["stale"] * 2 > plan["total"],
        "token": token,
        "backup": backup,
    }
