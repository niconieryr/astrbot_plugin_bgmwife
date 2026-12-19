"""Weekly sync tests use synthetic archives and a local transport stub."""

import asyncio
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from test_archive_sync import archive
from test_plugin import WebCase, tiny_png
from astrbot_plugin_bgmwife import weekly

NAME = "dump-2026-01-06.210000Z.zip"


class ClockTest(unittest.TestCase):
    def test_beijing_wednesday_with_utc_input(self):
        start = datetime(2026, 1, 7, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(weekly.next_check(start - timedelta(seconds=1)), start)
        self.assertEqual(weekly.next_check(start), start + timedelta(days=7))
        self.assertEqual(
            weekly.next_check(start + timedelta(days=3)), start + timedelta(days=7)
        )

    def test_release_validation(self):
        data = dict(
            name=NAME,
            size=42,
            digest="sha256:" + "a" * 64,
            browser_download_url=weekly.RELEASE + NAME,
        )
        self.assertEqual(weekly.validate_release(data), (NAME, "a" * 64, 42))
        for key, value in (
            ("size", -1),
            ("size", weekly.MAX_ARCHIVE + 1),
            ("browser_download_url", "https://example.invalid/dump.zip"),
            ("digest", "sha256:bad"),
            ("name", "../sample.zip"),
        ):
            with self.assertRaises(ValueError):
                weekly.validate_release({**data, key: value})


class Response:
    def __init__(self, data, redirect=None):
        self.data = data
        self.status = 302 if redirect else 200
        self.headers = {"Location": redirect} if redirect else {}
        self.content_length = None
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def iter_chunked(self, size):
        for i in range(0, len(self.data), 128):
            yield self.data[i : i + 128]


class FakeTransport:
    def __init__(self, manifest, content):
        self.urls = []
        self.manifest = manifest
        self.content = content
        self.redirect = "https://release-assets.githubusercontent.com/example"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def get(self, url, **kwargs):
        assert kwargs["allow_redirects"] is False
        self.urls.append(url)
        if url == weekly.MANIFEST:
            return Response(json.dumps(self.manifest).encode())
        if url == weekly.RELEASE + self.manifest["name"]:
            return Response(b"", self.redirect)
        if url == self.redirect:
            return Response(self.content)
        raise AssertionError("unexpected request")


class WeeklyTest(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        p = self.plugin
        self.key = p.catalog.import_role(
            1, "本地作品", dict(id=1, original="原角色", gender="female"), tiny_png()
        )
        await p._refresh_catalog()
        self.job = p.weekly
        path, digest = archive(self.data_dir)
        self.manifest = dict(
            name=NAME,
            size=path.stat().st_size,
            digest="sha256:" + digest,
            browser_download_url=weekly.RELEASE + NAME,
        )
        self.client = FakeTransport(self.manifest, path.read_bytes())
        self.enterContext(
            patch.object(weekly.aiohttp, "ClientSession", return_value=self.client)
        )

    async def test_real_worker_merge_and_skip_unchanged(self):
        await self.job.check()
        self.assertIn("新增 2 位", self.job.status()["result"])
        self.assertEqual(len(self.client.urls), 3)
        self.assertEqual(self.plugin.snapshot.archive["archive"], NAME)
        self.assertEqual(self.plugin.snapshot.labels[self.key], ("原角色", "本地作品"))
        self.assertEqual((await self.ok("overview"))["pool"]["characters"], 3)
        page = await self.ok("local")
        self.assertEqual(page["missing"], 2)
        self.assertEqual(page["images"], 1)
        self.assertTrue(page["weekly"]["next_check"])
        self.assertEqual(weekly.WeeklyArchive(self.plugin).due, self.job.due)
        await self.job.check()
        self.assertEqual(self.job.status()["result"], "归档已是最新")
        self.assertEqual(self.client.urls[3:], [weekly.MANIFEST])
        self.assertFalse(list(Path(self.data_dir).glob(".weekly-*")))

    async def test_bad_hash_preserves_catalog_then_retries(self):
        self.client.content = b"x" + self.client.content[1:]
        await self.job.check()
        self.assertIn("校验并合并归档失败", self.job.status()["result"])
        self.assertEqual(self.plugin.catalog.archive_report(), {})
        self.assertEqual(list(self.plugin.snapshot.draw), [self.key])
        self.assertGreater(self.job.due, datetime.now(weekly.BEIJING))
        self.assertLessEqual(
            self.job.due, datetime.now(weekly.BEIJING) + timedelta(hours=6)
        )
        self.assertFalse(list(Path(self.data_dir).glob(".weekly-*")))

    async def test_bad_redirect_and_truncated_archive_are_discarded(self):
        self.client.redirect = "https://example.invalid/not-github"
        await self.job.check()
        self.assertEqual(len(self.client.urls), 2)
        self.assertEqual(self.job.status()["result"], "下载归档失败")
        self.client.redirect = "https://release-assets.githubusercontent.com/test"
        self.client.content = self.client.content[:-1]
        await self.job.check()
        self.assertEqual(self.job.status()["result"], "下载归档失败")
        self.assertFalse(list(Path(self.data_dir).glob(".weekly-*")))

    async def test_no_downgrade(self):
        with patch.object(
            self.job.catalog,
            "archive_report",
            return_value=dict(archive="dump-2026-01-13.210000Z.zip"),
        ):
            await self.job.check()
        self.assertEqual(self.client.urls, [weekly.MANIFEST])
        self.assertEqual(self.job.status()["result"], "检查归档失败")

    async def test_enable_catchup_restart_and_disable(self):
        await self.plugin.initialize()
        self.assertIsNone(self.job.task)
        self.job.state = {"next": 1}
        with patch.object(
            self.job, "_update", new_callable=AsyncMock, return_value="归档已是最新"
        ) as update:
            await self.ok("settings/save", body={"values": {"archive_auto_sync": True}})
            task = self.job.task
            await self.plugin.initialize()
            await asyncio.sleep(0)
            self.assertIs(self.job.task, task)
            update.assert_awaited_once()
            self.assertTrue((await self.ok("local"))["weekly"]["enabled"])
            await self.ok(
                "settings/save", body={"values": {"archive_auto_sync": False}}
            )
            self.assertTrue(task.cancelled())
            await self.ok("settings/save", body={"values": {"archive_auto_sync": True}})
            await asyncio.sleep(0)
            update.assert_awaited_once()
            await self.plugin.terminate()
            self.assertTrue(self.job.task.cancelled())

    async def test_stopped_download_leaves_no_temp_files_or_check_marker(self):
        started = asyncio.Event()

        async def slow_download(client, proxy, path, size):
            path.write_bytes(b"x")
            started.set()
            await asyncio.Event().wait()

        with patch.object(weekly, "download", slow_download):
            self.plugin.config["archive_auto_sync"] = True
            await self.plugin.initialize()
            await asyncio.wait_for(started.wait(), 3)
            await self.plugin.terminate()
        self.assertFalse(Path(self.job.path).exists())
        self.assertFalse(list(Path(self.data_dir).glob(".weekly-*")))
