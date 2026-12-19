"""Synthetic archive and events only. These tests never contact Bangumi or QQ."""

import asyncio
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from test_plugin import WebCase, tiny_png
from test_catalog import FakeBangumi
from astrbot_plugin_bgmwife.catalog import Catalog
from astrbot_plugin_bgmwife.sync_archive import sync
from astrbot_plugin_bgmwife.views import _progress


def archive(root):
    path = Path(root) / "sample.zip"
    records = {
        "character": [
            dict(id=1, name="One", role=1, infobox="|性别=女\n|简体中文名=样例一"),
            dict(id=2, name="Two", role=1, infobox="|性别=男"),
            dict(id=3, name="Three", role=1, infobox="|性别=不明"),
            dict(id=4, name="Four", role=3, infobox="|性別= ♀"),
            dict(id=5, name="Five", role=1, infobox="|性别=男/女"),
            dict(id=6, name="Six", role=1, infobox="|性别=女性"),
        ],
        "subject": [dict(id=11, name="First"), dict(id=12, name="Second")],
        "subject-characters": [
            dict(subject_id=11, character_id=1, type=1),
            dict(subject_id=12, character_id=1, type=2),
            dict(subject_id=11, character_id=4, type=3),
        ],
    }
    with zipfile.ZipFile(path, "w") as z:
        for name, rows in records.items():
            z.writestr(name + ".jsonlines", "\n".join(json.dumps(r) for r in rows))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


class SyncTest(unittest.TestCase):
    def test_first_unlock_in_large_catalog(self):
        text, card, gone = _progress("已收集", [1], range(102500))
        self.assertIn("1 / 102500 位（0.0010%）", text)
        self.assertEqual(card["width"], 0.001)
        self.assertEqual(gone, 0)

    def test_metadata_only_merge_with_existing_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            cat = Catalog(tmp)
            path, digest = archive(tmp)
            old = cat.import_role(
                11, "原作品", dict(id=1, gender="female", original="原角色"), tiny_png()
            )
            with cat.connect() as c:
                local = cat.role(c, "本地", "已确认", dict(gender="female"))
            with self.assertRaises(ValueError):
                sync(cat, path, "0" * 64)
            self.assertEqual(len(cat.snapshot().draw), 2)
            report = sync(cat, path, digest)
            self.assertEqual(
                (report["eligible"], report["added"], report["matched"]), (4, 2, 1)
            )
            self.assertEqual(sync(cat, path, digest)["added"], 0)
            snap = cat.snapshot()
            self.assertEqual(snap.images, 1)
            self.assertEqual(len(snap.paths), 1)
            self.assertEqual(snap.labels[old], ("原角色", "原作品"))
            self.assertIn(local, snap.draw)
            self.assertEqual(snap.page("female", "Second", 1)["items"][0]["key"], old)
            self.assertEqual(snap.page("female", "", 1)["missing"], 3)
            self.assertEqual(set(snap.bgm.values()), {1, 4, 6, None})


class LazyDownloadTest(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        path, digest = archive(self.data_dir)
        sync(self.plugin.catalog, path, digest)
        await self.plugin._refresh_catalog()
        FakeBangumi.downloads.clear()
        self.plugin._client = FakeBangumi
        self.key = next(k for k, c in self.plugin.snapshot.bgm.items() if c == 1)
        self.ref = self.key + "/pending"

    async def test_no_download_on_web_or_gallery_and_single_fetch_for_concurrent_draw(
        self,
    ):
        with patch.object(FakeBangumi, "character", new_callable=AsyncMock) as lookup:
            lookup.return_value = {"id": 1, "gender": "female", "image": "cover"}
            self.assertEqual((await self.ok("overview"))["pool"]["characters"], 3)
            self.assertEqual((await self.ok("pool"))["images"], 0)
            self.assertEqual((await self.ok("local"))["total"], 3)
            self.assertEqual(
                (await self.ok("thumbs", body={"imgs": [self.ref]}))["thumbs"], {}
            )
            lookup.assert_not_awaited()
            components = await asyncio.gather(
                *(self.plugin._build_image_component(self.ref) for _ in range(8))
            )
            self.assertTrue(
                all(x.kind == "bytes" and x.value == tiny_png() for x in components)
            )
            self.assertEqual(FakeBangumi.downloads, ["cover"])
            await self.plugin._refresh_catalog()
            self.assertTrue(self.plugin._local_image_path(self.ref))
            self.assertEqual(
                (await self.plugin._build_image_component(self.ref)).value, tiny_png()
            )
            self.assertEqual((await self.ok("overview"))["pool"]["images"], 1)
            self.assertEqual((await self.ok("local"))["missing"], 2)
            thumbs = await self.ok("thumbs", body={"imgs": [self.ref]})
            self.assertIn(self.ref, thumbs["thumbs"])
            lookup.assert_awaited_once_with(1)

    async def test_outage_keeps_daily_assignment_and_unlock(self):
        with (
            patch.object(
                FakeBangumi, "picture", side_effect=ValueError("offline")
            ) as picture,
            patch.object(self.plugin, "_pick_wife", return_value=self.ref),
        ):
            first, _ = await self.say("抽老婆")
            self.assertIn("样例一", first[0])
            await self.say("查老婆")
            self.assertEqual(self.read_wives()["1001"]["img"], self.ref)
            self.assertIn(self.key, self.read_profiles()["1001"]["wives"])
            self.assertEqual(self.plugin.snapshot.images, 0)
            picture.assert_awaited_once()
        self.plugin._retry_after.clear()
        await self.say("查老婆")
        self.assertEqual(self.plugin.snapshot.images, 1)

    async def test_local_priority_and_missing_artwork(self):
        self.plugin.catalog.upload(self.key, tiny_png(b"abc"))
        await self.plugin._refresh_catalog()
        self.assertEqual(
            (await self.plugin._build_image_component(self.ref)).value, tiny_png(b"abc")
        )
        missing = next(k for k, c in self.plugin.snapshot.bgm.items() if c == 4)
        self.assertIsNone(
            await self.plugin._build_image_component(missing + "/pending")
        )
        self.assertEqual(FakeBangumi.downloads, [])
        self.assertIn(missing, await self.plugin._wife_pool_keys())
