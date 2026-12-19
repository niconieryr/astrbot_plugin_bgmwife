"""WebUI handlers and the single background import job."""

import asyncio
import base64
import time

from astrbot.api import logger
from astrbot.api.web import json_response, request

from . import storage
from .bangumi import Bangumi, parse_id
from .catalog import MAX_BYTES
from .panel import PanelError


class LibraryMixin:
    def _install_snapshot(self, snapshot):
        storage.ROLE_LABELS = snapshot.labels
        self.snapshot = snapshot

    def _client(self):
        return Bangumi(self.config.get("bangumi_proxy", ""))

    async def _refresh_catalog(self):
        async with self._refresh_lock:
            self._install_snapshot(await asyncio.to_thread(self.catalog.snapshot))

    async def _fetch_cover(self, key, cid):
        try:
            async with self._cover_slots, asyncio.timeout(12):
                if self._closed or key in self.snapshot.first:
                    return
                async with self._client() as client:
                    info = await client.character(cid)
                    if not info.get("image") or info.get("gender") == "male":
                        self._retry_after[key] = time.monotonic() + 86400
                        return
                    data = await client.picture(info["image"])
            async with self._refresh_lock:
                if self._closed or key in self.snapshot.first:
                    return
                saved = await asyncio.to_thread(self.catalog.save_cover, key, cid, data)
                if saved:
                    self.snapshot.add_art(key, *saved)
                    self._retry_after.pop(key, None)
        except Exception as exc:
            self._retry_after[key] = time.monotonic() + 300
            logger.warning(
                f"Bangumi #{cid} 配图暂不可用，保留文字结果 ({type(exc).__name__})"
            )
        finally:
            self._cover_tasks.pop(key, None)

    async def _ensure_cover(self, img):
        # Only outbound single-character messages trigger network I/O.
        if not isinstance(img, str) or not img.endswith("/pending") or self._closed:
            return
        key = img.partition("/")[0]
        cid = self.snapshot.bgm.get(key)
        if (
            not cid
            or key in self.snapshot.first
            or time.monotonic() < self._retry_after.get(key, 0)
        ):
            return
        task = self._cover_tasks.get(key)
        if task is None:
            task = asyncio.create_task(self._fetch_cover(key, cid))
            self._cover_tasks[key] = task
        # A cancelled message must not cancel the download for other groups.
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=7)
        except TimeoutError:
            pass

    async def web_local(self):
        result = await asyncio.to_thread(
            self.snapshot.page,
            request.query.get("gender", "female"),
            request.query.get("q", "")[:80],
            request.query.get("page", 1, type=int),
        )
        result["weekly"] = self.weekly.status()
        return json_response(result)

    async def web_review(self):
        body = await self._web_body()
        key = str(body.get("key", ""))
        info = None
        if body.get("bgm"):
            cid = parse_id(body["bgm"], "character")
            async with self._client() as client:
                info = await client.character(cid)
        elif body.get("verified") is not True:
            raise PanelError("请先核实角色性别")
        await asyncio.to_thread(self.catalog.review, key, info)
        await self._refresh_catalog()
        return json_response({"ok": True})

    async def web_art(self):
        body = await self._web_body()
        raw = body.get("image")
        if not isinstance(raw, str) or len(raw) > (MAX_BYTES + 2) // 3 * 4:
            raise PanelError("请选择 20 MiB 以内的图片")
        try:
            content = base64.b64decode(raw, validate=True)
            await asyncio.to_thread(self.catalog.upload, str(body.get("key")), content)
        except (ValueError, OSError, SyntaxError) as e:
            raise PanelError("图片无效或角色尚未核实") from e
        await self._refresh_catalog()
        return json_response({"ok": True})

    async def web_subject(self):
        sid = parse_id(request.query.get("id"))
        async with self._client() as client:
            preview = await client.subject(sid)
        self._preview = preview
        return json_response(
            dict(
                id=sid,
                title=preview["title"],
                original=preview["original"],
                total=len(preview["ids"]),
            )
        )

    async def web_import(self):
        sid = parse_id((await self._web_body()).get("id"))
        if self._import_task and not self._import_task.done():
            raise PanelError("已有作品正在导入", 409)
        if not self._preview or self._preview["id"] != sid:
            raise PanelError("请先预览该作品")
        if self._closed:
            raise PanelError("插件正在关闭", 503)
        self._job = dict(
            running=True,
            title=self._preview["title"],
            id=sid,
            total=len(self._preview["ids"]),
            done=0,
            female=0,
            male=0,
            unknown=0,
            failed=[],
            missing=[],
            error="",
        )
        self._import_task = asyncio.create_task(
            self._import_subject(self._preview, self._job)
        )
        return json_response(dict(self._job))

    async def web_progress(self):
        return json_response(dict(self._job))

    async def _import_subject(self, subject, job):
        try:
            async with self._client() as client:
                for cid in subject["ids"]:
                    try:
                        info = await client.character(cid)
                        if info["gender"] != "female":
                            job[info["gender"]] += 1
                            continue
                        await asyncio.to_thread(
                            self.catalog.import_role,
                            subject["id"],
                            subject["title"],
                            info,
                        )
                        job["female"] += 1
                        if not await asyncio.to_thread(self.catalog.has_art, cid):
                            job["missing"].append(cid)
                    except Exception:
                        logger.warning(f"Bangumi 角色 {cid} 导入失败", exc_info=True)
                        job["failed"].append(cid)
                    finally:
                        job["done"] += 1

        except Exception:
            job["error"] = "导入中断，请稍后重新导入该作品"
            logger.error("角色导入失败", exc_info=True)
        finally:
            try:
                if not self._closed:
                    await self._refresh_catalog()
            except Exception:
                job["error"] = "角色库刷新失败，请重新加载插件"
                logger.error("角色库刷新失败", exc_info=True)
            finally:
                job["running"] = False
