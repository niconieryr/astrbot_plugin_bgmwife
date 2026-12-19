"""Weekly, opt-in Bangumi archive checks. All times follow the publisher's clock."""

import asyncio
import json
import re
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import aiohttp
from astrbot.api import logger

from .bangumi import UA
from .storage import load_json, save_json

BEIJING = ZoneInfo("Asia/Shanghai")
MANIFEST = "https://raw.githubusercontent.com/bangumi/Archive/master/aux/latest.json"
RELEASE = "https://github.com/bangumi/Archive/releases/download/archive/"
FILENAME = re.compile(r"dump-\d{4}-\d{2}-\d{2}\.\d{6}Z\.zip")
MAX_ARCHIVE = 2 * 1024**3


def next_check(now):
    target = now.astimezone(BEIJING).replace(hour=8, minute=0, second=0, microsecond=0)
    target += timedelta(days=(2 - target.weekday()) % 7)
    return target if target > now else target + timedelta(days=7)


def validate_release(data):
    name = data["name"]
    digest = data["digest"]
    size = data["size"]
    if not (
        FILENAME.fullmatch(name)
        and data["browser_download_url"] == RELEASE + name
        and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
        and type(size) is int
        and 0 < size <= MAX_ARCHIVE
    ):
        raise ValueError("归档清单无效")
    return name, digest[7:], size


async def read_manifest(client, proxy):
    async with client.get(
        MANIFEST,
        proxy=proxy,
        allow_redirects=False,
        timeout=aiohttp.ClientTimeout(total=30),
    ) as response:
        if response.status != 200:
            raise ValueError("归档清单不可用")
        raw = bytearray()
        async for chunk in response.content.iter_chunked(16384):
            raw.extend(chunk)
            if len(raw) > 65536:
                raise ValueError("归档清单过大")
    return validate_release(json.loads(raw))


async def download(client, proxy, target, size):
    url = RELEASE + target.name
    for attempt in range(2):
        async with client.get(url, proxy=proxy, allow_redirects=False) as response:
            if not attempt and response.status in (301, 302, 303, 307, 308):
                url = response.headers["Location"]
                parts = urlsplit(url)
                if (
                    parts.scheme != "https"
                    or parts.netloc != "release-assets.githubusercontent.com"
                ):
                    raise ValueError("归档下载地址无效")
                continue
            if response.status != 200 or response.content_length not in (None, size):
                raise ValueError("归档响应无效")
            received = 0
            with target.open("xb") as output:
                async for chunk in response.content.iter_chunked(256 * 1024):
                    received += len(chunk)
                    if received > size:
                        raise ValueError("归档超过预期大小")
                    await asyncio.to_thread(output.write, chunk)
            if received != size:
                raise ValueError("归档下载不完整")
            return


async def merge_archive(root, archive, digest):
    # Isolate archive parsing and its peak memory use from AstrBot. The CLI
    # verifies SHA-256 before parsing and commits the merge in one transaction.
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        str(Path(__file__).with_name("sync_archive.py")),
        str(archive),
        str(root),
        "--sha256",
        digest,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(1800):
            if await proc.wait():
                raise RuntimeError("归档校验或导入失败")
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


class WeeklyArchive:
    def __init__(self, plugin):
        self.plugin = plugin
        self.catalog = plugin.catalog
        self.config = plugin.config
        self.path = str(self.catalog.root / "weekly.json")
        self.state = load_json(self.path)
        self.task = None
        self.stage = ""

    @property
    def enabled(self):
        return self.config.get("archive_auto_sync") is True

    @property
    def due(self):
        try:
            return datetime.fromtimestamp(self.state["next"], BEIJING)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return None

    def status(self):
        due = self.due
        return dict(
            enabled=self.enabled,
            checked=self.state.get("checked", ""),
            result=self.stage or self.state.get("result", "等待首次检查"),
            next_check=due.strftime("%Y-%m-%d %H:%M") if due else "",
        )

    async def configure(self):
        if not self.enabled:
            await self.stop()
        elif self.task is None or self.task.done():
            self.task = asyncio.create_task(self._loop())

    async def stop(self):
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

    async def _loop(self):
        while self.enabled:
            now = datetime.now(BEIJING)
            due = self.due
            if due and due > now:
                # Re-evaluate periodically in case of clock adjustments or suspend.
                await asyncio.sleep(min(3600, (due - now).total_seconds()))
                continue
            await self.check()

    async def check(self):
        self.stage = "检查归档"
        try:
            result = await self._update()
            now = datetime.now(BEIJING)
            due = next_check(now)
            logger.info(
                f"Bangumi 每周同步已完成，{result}，下次检查 {due:%Y-%m-%d %H:%M} 北京时间"
            )
        except Exception as exc:
            now = datetime.now(BEIJING)
            due = min(now + timedelta(hours=6), next_check(now))
            result = self.stage + "失败"
            # Network exceptions can include signed asset URLs and proxy credentials.
            logger.warning(
                f"Bangumi {result} ({type(exc).__name__})，将在 {due:%Y-%m-%d %H:%M} 北京时间重试"
            )
        finally:
            self.stage = ""
        self.state = dict(
            checked=now.strftime("%Y-%m-%d %H:%M"), result=result, next=due.timestamp()
        )
        try:
            save_json(self.path, self.state)
        except OSError:
            logger.warning("未能保存 Bangumi 检查时间，重载后将补查")

    async def _update(self):
        proxy = self.config.get("bangumi_proxy") or None
        timeout = aiohttp.ClientTimeout(total=1800, sock_connect=30, sock_read=90)
        async with aiohttp.ClientSession(
            headers={"User-Agent": UA}, timeout=timeout
        ) as client:
            name, digest, size = await read_manifest(client, proxy)
            report = await asyncio.to_thread(self.catalog.archive_report)
            current = report.get("archive", "")
            if FILENAME.fullmatch(current) and name < current:
                raise ValueError("归档早于本地版本")
            if digest == report.get("sha256"):
                # Also recover if an earlier process committed before a refresh failed.
                if report != self.plugin.snapshot.archive:
                    await self.plugin._refresh_catalog()
                return "归档已是最新"
            self.stage = "下载归档"
            with tempfile.TemporaryDirectory(
                prefix=".weekly-", dir=self.catalog.root
            ) as tmp:
                archive = Path(tmp) / name
                await download(client, proxy, archive, size)
                self.stage = "校验并合并归档"
                await merge_archive(self.catalog.root, archive, digest)
        self.stage = "刷新角色库"
        await self.plugin._refresh_catalog()
        report = self.plugin.snapshot.archive
        if report.get("sha256") != digest:
            raise RuntimeError("归档版本未更新")
        return f"已同步 {name[5:15]} 归档，新增 {report['added']} 位角色"
