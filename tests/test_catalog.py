"""Local-only functional tests for gallery migration, imports and game integration."""

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import _stubs
from test_plugin import WebCase, main, storage, tiny_png

_stubs.load_plugin()
from astrbot_plugin_bgmwife.archive_match import match
from astrbot_plugin_bgmwife.bangumi import parse_id, profile
from astrbot_plugin_bgmwife.catalog import Catalog, delivery_bytes
from astrbot_plugin_bgmwife.import_gallery import migrate


class FakeBangumi:
    downloads = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def subject(self, sid):
        return dict(
            id=sid, title=f"测试作品{sid}", original="Sample", ids=[1, 2, 3, 4, 5]
        )

    async def character(self, cid):
        if cid == 5:
            raise ValueError("test failure")
        return dict(
            id=cid,
            gender={1: "female", 2: "male", 3: "unknown", 4: "female"}[cid],
            original=f"样例{cid}",
            image="cover" if cid == 1 else "",
        )

    async def picture(self, url):
        self.downloads.append(url)
        return tiny_png()


class CatalogTest(unittest.TestCase):
    def test_image_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "example.bmp"
            from PIL import Image

            Image.new("RGB", (10, 10), "orange").save(f)
            original = f.read_bytes()
            self.assertTrue(delivery_bytes(f).startswith(b"\xff\xd8"))
            self.assertEqual(original, f.read_bytes())

    def test_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gallery = root / "images"
            groups = root / "groups"
            groups.mkdir()
            for folder, color in (("one", b"abc"), ("two", b"def")):
                (gallery / folder).mkdir(parents=True)
                (gallery / folder / "测试!花.jpg").write_bytes(tiny_png(color))
            (gallery / "测试!花_2.webp").write_bytes(tiny_png(b"ghi"))
            (gallery / "测试!云.png").write_bytes(tiny_png(b"jkl"))
            (groups / "1.json").write_text(
                json.dumps(
                    {"2": dict(owner="例", img="two/测试!花.jpg", date="2020-01-01")}
                )
            )
            cache = dict(
                index={"花": [1]},
                chars={"1": dict(id=1, gender="female", works=["测试"])},
            )
            out = root / "out"
            stats = migrate(gallery, cache, out, groups)
            self.assertEqual(stats["images"], 4)
            self.assertEqual(stats["roles"], {"female": 1, "unknown": 1})
            cat = Catalog(out)
            snap = cat.snapshot()
            ref = json.loads((out / "config" / "1.json").read_text(encoding="utf8"))[
                "2"
            ]["img"]
            self.assertEqual(Path(snap.paths[ref]).read_bytes(), tiny_png(b"def"))
            self.assertEqual(len(snap.draw[storage.wife_key(ref)]), 3)
            unknown = next(k for k in snap.items if k not in snap.draw)
            cat.review(unknown, dict(id=1, gender="female", original="测试"))
            self.assertEqual(len(cat.snapshot().draw[storage.wife_key(ref)]), 4)
            with self.assertRaises(FileExistsError):
                migrate(gallery, cache, out)

    def test_ambiguous(self):
        cache = dict(
            index={"花": [1, 2]},
            chars={"1": dict(works=["测试"]), "2": dict(works=["测试"])},
        )
        row = match([dict(name="花", work="测试")], cache)[0]
        self.assertNotIn("bgm", row)
        self.assertEqual(row["suggestions"], [1, 2])

    def test_by_id(self):
        self.assertEqual(parse_id("https://bgm.tv/subject/123"), 123)
        self.assertEqual(parse_id("42"), 42)
        for url in (
            "0",
            "/tmp/file",
            "https://example.org/subject/42",
            "https://bgm.tv/character/2",
        ):
            with self.assertRaises(ValueError):
                parse_id(url)
        self.assertEqual(
            profile({"type": 1, "name": "样本", "id": 42})["gender"], "unknown"
        )

    def test_equal_weight(self):
        draw = {"@1": ["@1/a", "@1/b", "@1/c"], "@2": ["@2/d"]}
        with patch("random.choice", side_effect=lambda choices: choices[0]) as pick:
            self.assertEqual(main.WifePlugin._pick_wife(draw), "@1/a")
            self.assertEqual(pick.call_args_list[0].args[0], ["@1", "@2"])
            self.assertEqual(pick.call_args_list[1].args[0], draw["@1"])
        self.assertEqual(main.WifePlugin._pick_wife(draw, "@1"), "@2/d")
        self.assertIsNone(main.WifePlugin._pick_wife({"@1": ["@1/a"]}, "@1"))


class ImportTest(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        FakeBangumi.downloads.clear()
        self.plugin._client = FakeBangumi
        await self.plugin._refresh_catalog()

    async def run_import(self, sid):
        preview = await self.ok("subject", {"id": str(sid)})
        self.assertEqual(preview["total"], 5)
        await self.ok("import/start", body={"id": sid})
        await self.plugin._import_task
        job = await self.ok("import/progress")
        self.assertEqual((job["female"], job["male"], job["unknown"]), (2, 1, 1))
        self.assertEqual(job["failed"], [5])
        self.assertEqual(job["missing"], [4])
        self.assertFalse(job["running"])

    async def test_import_and_local_priority(self):
        self.assertEqual(
            (await self.call("import/start", body={"id": 7})).status_code, 400
        )
        await self.run_import(7)
        await self.run_import(7)
        await self.run_import(8)
        self.assertEqual(FakeBangumi.downloads, ["cover"])
        self.assertEqual(len(await self.plugin._wife_pool_keys()), 2)
        data = await self.ok("local", {"q": "测试作品8"})
        item = next(r for r in data["items"] if r["bgm"] == 1)
        self.assertEqual(len(item["subjects"]), 2)
        key = item["key"]
        await self.ok(
            "art",
            body={"key": key, "image": base64.b64encode(tiny_png(b"abc")).decode()},
        )
        self.assertEqual(len(self.plugin.snapshot.draw[key]), 1)
        self.assertNotIn(self.plugin.snapshot.draw[key][0], item["covers"])
        self.assertEqual(
            (await self.call("art", body={"key": key, "image": "AAAA"})).status_code,
            400,
        )

    async def test_daily_draw(self):
        await self.run_import(7)
        with patch("random.choice", side_effect=lambda seq: seq[0]):
            first, _ = await self.say("抽老婆")
        before = self.read_wives()["1001"]["img"]
        again, _ = await self.say("抽老婆")
        self.assertEqual(before, self.read_wives()["1001"]["img"])
        self.assertIn("样例", first[0])
        self.assertIn("样例", again[0])
        self.assertEqual(len(self.read_profiles()["1001"]["wives"]), 1)
        await self.say("换老婆")
        self.assertNotEqual(
            storage.wife_key(before), storage.wife_key(self.read_wives()["1001"]["img"])
        )
        self.assertEqual(len(self.read_profiles()["1001"]["wives"]), 2)

    async def test_review_rejects_male(self):
        with self.plugin.catalog.connect() as c:
            key = self.plugin.catalog.role(c, "样例", "花", {})
        await self.plugin._refresh_catalog()
        self.assertEqual(
            (await self.call("review", body={"key": key, "bgm": 2})).status_code, 400
        )
        self.assertFalse(self.plugin.snapshot.draw)
        await self.ok("review", body={"key": key, "bgm": 1})
        self.assertIn(key, self.plugin.snapshot.draw)
