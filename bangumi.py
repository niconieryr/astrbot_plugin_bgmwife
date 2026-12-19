"""Public Bangumi v0 API. Only resolve numeric IDs and official image URLs."""

import asyncio
import json
import re
from urllib.parse import urlsplit

import aiohttp

from .catalog import MAX_BYTES

UA = "niconieryr/astrbot_plugin_bgmwife/2.6.0 (https://github.com/niconieryr/astrbot_plugin_bgmwife)"


def parse_id(value, kind="subject"):
    match = re.fullmatch(
        rf"(?:(?:https?://)?(?:bgm\.tv|bangumi\.tv|chii\.in)/{kind}/)?([1-9][0-9]{{0,8}})/?",
        str(value).strip(),
    )
    if not match:
        raise ValueError("请输入有效的 Bangumi 编号或对应条目链接")
    return int(match[1])


def profile(d):
    box = {
        v.get("key"): v.get("value")
        for v in d.get("infobox") or []
        if isinstance(v, dict)
    }
    aliases = box.get("别名")
    names = (
        [a["v"] for a in aliases if isinstance(a, dict) and isinstance(a.get("v"), str)]
        if isinstance(aliases, list)
        else []
    )
    sex = d.get("gender")
    if d.get("type") != 1 or sex not in ("female", "male"):
        sex = "unknown"
    images = d.get("images") or {}
    return dict(
        id=int(d["id"]),
        original=d["name"],
        cn=str(box.get("简体中文名") or ""),
        aliases=names,
        birthday=str(box.get("生日") or ""),
        gender=sex,
        summary=(d.get("summary") or "")[:2000],
        image=images.get("large") or images.get("medium") or "",
    )


class Bangumi:
    def __init__(self, proxy=""):
        self.proxy = proxy or None

    async def __aenter__(self):
        self.session = aiohttp.ClientSession(
            headers={"User-Agent": UA}, timeout=aiohttp.ClientTimeout(total=16)
        )
        return self

    async def __aexit__(self, *_):
        await self.session.close()

    async def fetch(self, url, image=False):
        limit = MAX_BYTES if image else 8 * 1024 * 1024
        for attempt in range(3):
            await asyncio.sleep(0.45)
            try:
                async with self.session.get(
                    url, proxy=self.proxy, allow_redirects=False
                ) as response:
                    if response.status == 429 or response.status >= 500:
                        await asyncio.sleep(3 * (attempt + 1))
                        continue
                    if response.status != 200:
                        raise ValueError(
                            f"Bangumi 返回 HTTP {response.status}，请核查条目"
                        )
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        data.extend(chunk)
                        if len(data) > limit:
                            raise ValueError("Bangumi 响应过大")
                    return bytes(data) if image else json.loads(data)
            except (aiohttp.ClientError, TimeoutError):
                await asyncio.sleep(attempt + 1)
        raise ValueError("Bangumi 暂时无法访问，请检查网络或稍后重试")

    async def subject(self, sid):
        url = f"https://api.bgm.tv/v0/subjects/{int(sid)}"
        d = await self.fetch(url)
        if int(d["id"]) != sid:
            raise ValueError("作品编号不匹配")
        roles = await self.fetch(url + "/characters")
        ids = list(dict.fromkeys(int(v["id"]) for v in roles if v.get("type") == 1))
        return dict(
            id=sid, title=d.get("name_cn") or d["name"], original=d["name"], ids=ids
        )

    async def character(self, cid):
        info = profile(await self.fetch(f"https://api.bgm.tv/v0/characters/{int(cid)}"))
        if info["id"] != cid:
            raise ValueError("角色编号不匹配")
        return info

    async def picture(self, url):
        p = urlsplit(url)
        if (
            p.scheme != "https"
            or p.netloc != "lain.bgm.tv"
            or not p.path.startswith("/pic/crt/")
        ):
            raise ValueError("没有可用的 Bangumi 角色图")
        return await self.fetch(url, image=True)
