# -*- coding: utf-8 -*-
"""多后端单元测试：索引/下载队列/切换状态机/别名映射（fake client）。"""
import os
import sys
import shutil
import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("TG_DATA_DIR", tempfile.mkdtemp(prefix="tgb-test-"))

from core.kurigram_backend import (  # noqa: E402
    KurigramBackend, KurigramIndex, file_row_to_rec, message_to_file_rec)


def fake_message(mid=10, chat_id=-100123, uid="kuid1", name="a.mp4",
                 size=1000, text="", caption=""):
    media = SimpleNamespace(
        file_unique_id=uid, file_id="fid-" + uid, file_name=name,
        file_size=size, mime_type="video/mp4", duration=60,
        width=640, height=360,
        thumbs=[SimpleNamespace(file_unique_id="thumb-" + uid,
                                file_id="tfid-" + uid)])
    return SimpleNamespace(
        id=mid, chat=SimpleNamespace(id=chat_id, title="频道",
                                     type=SimpleNamespace(name="CHANNEL"),
                                     username="chan"),
        date=datetime(2026, 12, 22, tzinfo=timezone.utc),
        video=media, photo=None, document=None, audio=None, animation=None,
        voice=None, video_note=None, sticker=None,
        text=text, caption=caption, media_group_id=None,
        forward_date=None, reply_to_message_id=None)


class FakeClient:
    def __init__(self, session_name, workdir):
        self.session_name = session_name
        self.started = False
        self.messages = [fake_message(10), fake_message(9, uid="kuid2",
                                                         name="b.mp4")]
        self.sent = []

    async def start(self):
        self.started = True

    async def stop(self):
        self.started = False

    async def disconnect(self):
        self.started = False

    async def initialize(self):
        pass

    async def get_me(self):
        return SimpleNamespace(id=777, first_name="Test", last_name="",
                               username="tester", phone_number="+86000")

    async def get_dialogs(self):
        yield SimpleNamespace(chat=SimpleNamespace(
            id=-100123, title="频道", type=SimpleNamespace(name="CHANNEL"),
            username="chan", first_name=""))

    async def get_chat_history(self, chat_id, limit=0, offset_id=0):
        for m in self.messages:
            if offset_id and m.id >= offset_id:
                continue
            yield m

    async def get_messages(self, chat_id, message_id):
        for m in self.messages:
            if m.id == message_id:
                return m
        return None

    async def get_media_group(self, chat_id, message_id):
        return [m for m in self.messages if m.id == message_id]

    async def download_media(self, file_id, file_name="downloads/",
                             in_memory=False, progress=None):
        if in_memory:
            import io
            return io.BytesIO(b"\xff\xd8jpeg")
        os.makedirs(os.path.dirname(file_name), exist_ok=True)
        with open(file_name, "wb") as f:
            f.write(b"x" * 1000)
        if progress:
            progress(500, 1000)
            progress(1000, 1000)
        return file_name

    async def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))
        return SimpleNamespace(id=99)

    async def search_messages(self, chat_id, query="", limit=0, offset_id=0):
        yield fake_message(8, uid="kuid3", text="看 https://t.me/chan/10")

    async def connect(self):
        self.started = True

    async def send_code(self, phone):
        return SimpleNamespace(phone_code_hash="hash123")

    async def sign_in(self, phone, phone_code_hash, code):
        assert code == "12345"
        return await self.get_me()

    async def check_password(self, password):
        return await self.get_me()


def make_backend(tmp):
    os.makedirs(os.path.join(tmp, "backend-kurigram", "sessions"),
                exist_ok=True)
    with open(os.path.join(tmp, "backend-kurigram", "sessions",
                           "account-1.session"), "wb") as f:
        f.write(b"fake")
    return KurigramBackend(
        root_dir=os.path.join(tmp, "backend-kurigram"),
        client_factory=lambda name, workdir: FakeClient(name, workdir),
        download_root=os.path.join(tmp, "account"),
        event_publisher=lambda *a: asyncio.sleep(0))


class IndexTest(unittest.TestCase):
    def test_upsert_and_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            idx = KurigramIndex(os.path.join(tmp, "index.db"))
            rec = message_to_file_rec(777, fake_message())
            row_id = idx.upsert_file(rec)
            self.assertGreater(row_id, 0)
            # 重复 upsert 不覆盖下载态
            idx.set_download_state(row_id, "completed", local_path="/tmp/a.mp4")
            idx.upsert_file(rec)
            row = idx.get_file(row_id)
            self.assertEqual(row["download_status"], "completed")
            self.assertEqual(file_row_to_rec(row)["uniqueId"], "kuid1")
            self.assertEqual(len(idx.list_files(777, -100123)), 1)
            self.assertEqual(len(idx.search_files("a.mp4")), 1)
            idx.close()

    def test_alias_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            idx = KurigramIndex(os.path.join(tmp, "index.db"))
            row_id = idx.upsert_file(message_to_file_rec(777, fake_message()))
            idx.put_alias("kuid1", "tdlib-uid-1", chat_id=-100123,
                          message_id=10, file_name="a.mp4", size=1000,
                          source="chat_message")
            self.assertEqual(idx.find_file(unique_id="tdlib-uid-1")["id"],
                             row_id)
            self.assertEqual(
                idx.alias_for_kurigram("kuid1")["tdlib_uid"], "tdlib-uid-1")
            idx.close()


class BackendFlowTest(unittest.IsolatedAsyncioTestCase):
    async def test_full_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            be = make_backend(tmp)
            await be.start()
            accounts = await be.list_telegrams()
            self.assertEqual(accounts[0]["id"], 777)
            self.assertTrue(accounts[0]["authorized"])
            chats = await be.list_chats(777)
            self.assertEqual(chats[0]["chatId"], -100123)
            files = await be.list_files(777, -100123)
            self.assertEqual(len(files), 2)
            self.assertEqual(files[0]["uniqueId"], "kuid1")
            # 下载
            res = await be.start_download(777, {
                "chatId": -100123, "messageId": 10,
                "fileId": files[0]["fileId"]})
            self.assertTrue(res["ok"])
            await asyncio.sleep(0.2)
            row = be.index.get_file(files[0]["fileId"])
            self.assertEqual(row["download_status"], "completed")
            self.assertTrue(os.path.exists(row["local_path"]))
            self.assertEqual(await be.active_download_count(), 0)
            # 缩略图
            content, ctype = await be.fetch_file_bytes(777, "thumb-kuid1")
            self.assertEqual(ctype, "image/jpeg")
            self.assertTrue(content)
            # 具名方法形状
            hist = await be.get_chat_history(-100123, limit=10)
            self.assertEqual(hist["messages"][0]["content"]["video"]
                             ["video"]["remote"]["uniqueId"], "kuid1")
            search = await be.search_chat_messages(-100123, query="t.me")
            self.assertEqual(len(search["messages"]), 1)
            # 设置本地存储
            await be.create_setting({"autoDownloadLimit": "3"})
            settings = await be.get_setting("autoDownloadLimit,uniqueOnly")
            self.assertEqual(settings["autoDownloadLimit"], "3")
            self.assertEqual(be._auto_download_limit(), 3)
            # 删除
            await be.remove_file(777, {"fileId": files[0]["fileId"]})
            self.assertFalse(os.path.exists(row["local_path"]))
            await be.close()

    async def test_wizard(self):
        with tempfile.TemporaryDirectory() as tmp:
            be = KurigramBackend(
                root_dir=os.path.join(tmp, "backend-kurigram"),
                client_factory=lambda n, w: FakeClient(n, w),
                download_root=os.path.join(tmp, "account"),
                event_publisher=lambda *a: asyncio.sleep(0))
            r1 = await be.wizard_send_code("+8613800000000")
            self.assertEqual(r1["state"], "WAIT_CODE")
            r2 = await be.wizard_sign_in("12345")
            self.assertTrue(r2["done"])
            self.assertIn(777, be._clients)
            await be.close()

    async def test_admin_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            be = KurigramBackend(
                root_dir=os.path.join(tmp, "backend-kurigram"),
                client_factory=lambda n, w: FakeClient(n, w),
                download_root=os.path.join(tmp, "account"),
                event_publisher=lambda *a: asyncio.sleep(0))
            status = await be.bootstrap_status()
            if status["required"]:
                await be.auth_bootstrap("", "admin", "password123456")
            res = await be.auth_login(be.username or "admin",
                                      "password123456") \
                if status["required"] else {"ok": True}
            self.assertTrue(res["ok"])
            await be.close()


class DownloadProgressThreadTest(unittest.IsolatedAsyncioTestCase):
    async def test_progress_callback_from_thread_without_loop(self):
        """回归：Pyrogram progress 回调在 Handler 线程（无 event loop）
        里调用，不能抛 'no current event loop'，进度要能发布。"""
        import threading

        class ThreadProgressClient(FakeClient):
            async def download_media(self, file_id, file_name="downloads/",
                                     in_memory=False, progress=None):
                os.makedirs(os.path.dirname(file_name), exist_ok=True)
                with open(file_name, "wb") as f:
                    f.write(b"x" * 1000)
                errors = []

                def _call_progress():
                    try:
                        # 模拟 Handler 线程：确保本线程无当前 event loop
                        asyncio.set_event_loop(None)
                        progress(500, 1000)
                        progress(1000, 1000)
                    except BaseException as e:  # noqa: BLE001
                        errors.append(e)

                t = threading.Thread(target=_call_progress,
                                     name="Handler_0")
                t.start()
                t.join()
                if errors:
                    raise errors[0]
                return file_name

        with tempfile.TemporaryDirectory() as tmp:
            published = []

            async def _publisher(channel, payload):
                published.append((channel, payload))

            os.makedirs(os.path.join(tmp, "backend-kurigram", "sessions"),
                        exist_ok=True)
            with open(os.path.join(tmp, "backend-kurigram", "sessions",
                                   "account-1.session"), "wb") as f:
                f.write(b"fake")
            be = KurigramBackend(
                root_dir=os.path.join(tmp, "backend-kurigram"),
                client_factory=lambda n, w: ThreadProgressClient(n, w),
                download_root=os.path.join(tmp, "account"),
                event_publisher=_publisher)
            await be.start()
            files = await be.list_files(777, -100123)
            res = await be.start_download(777, {
                "chatId": -100123, "messageId": 10,
                "fileId": files[0]["fileId"]})
            self.assertTrue(res["ok"])
            await asyncio.sleep(0.3)
            row = be.index.get_file(files[0]["fileId"])
            self.assertEqual(row["download_status"], "completed")
            # 进度事件（50%/100%）经跨线程调度成功发布
            pcts = [p.get("progress") for _c, p in published
                    if isinstance(p, dict)]
            self.assertIn(50, pcts)
            await be.close()


class SwitchStateMachineTest(unittest.IsolatedAsyncioTestCase):
    async def test_switch_and_rollback(self):
        import core.backend as backend_mod

        class FakeImpl:
            def __init__(self, name, fail_start=False, active=0):
                self.name = name
                self.fail_start = fail_start
                self.active = active
                self.closed = False

            async def start(self):
                if self.fail_start:
                    raise RuntimeError("start boom")

            async def close(self):
                self.closed = True

            async def ping(self, ttl=0):
                return True, ""

            async def active_download_count(self):
                return self.active

            def backend_status(self):
                return {"backend": self.name}

        made = {}

        def fake_make(name):
            impl = FakeImpl(name, fail_start=(name == "kurigram"
                                              and made.get("fail")))
            made[name] = impl
            return impl

        orig_make = backend_mod._make_backend_impl
        orig_save = backend_mod._save_backend_choice
        backend_mod._make_backend_impl = fake_make
        backend_mod._save_backend_choice = lambda name: made.__setitem__(
            "saved", name)
        try:
            facade = backend_mod.BackendFacade.__new__(
                backend_mod.BackendFacade)
            facade._impl = FakeImpl("tdlib", active=2)
            facade._switching = False
            facade._switch_lock = asyncio.Lock()
            facade._last_switch = {}
            # 有活跃下载且未确认 → 拦下
            r = await facade.switch_to("kurigram")
            self.assertTrue(r["needConfirm"])
            self.assertEqual(facade.name, "tdlib")
            # 确认后切换成功并落盘
            r = await facade.switch_to("kurigram", force=True)
            self.assertTrue(r["ok"], r)
            self.assertEqual(facade.name, "kurigram")
            self.assertEqual(made["saved"], "kurigram")
            # 切回 tdlib 时新后端启动失败 → 回滚到 kurigram
            made["fail"] = False
            orig_fake_make = fake_make

            def failing_make(name):
                if name == "tdlib":
                    return FakeImpl(name, fail_start=True)
                return orig_fake_make(name)
            backend_mod._make_backend_impl = failing_make
            r = await facade.switch_to("tdlib", force=True)
            self.assertFalse(r["ok"])
            self.assertEqual(facade.name, "kurigram")
        finally:
            backend_mod._make_backend_impl = orig_make
            backend_mod._save_backend_choice = orig_save


class TgLoginStep3Test(unittest.IsolatedAsyncioTestCase):
    """回归：Kurigram 模式 step3 曾在解析 body 前引用 password 致 NameError。"""

    async def test_kurigram_step3_passes_password(self):
        from routers import system as system_router

        captured = {}

        class FakeBackend:
            name = "kurigram"

            async def wizard_check_password(self, password):
                captured["password"] = password
                return {"ok": True, "state": "READY", "done": True}

        class FakeRequest:
            async def json(self):
                return {"password": "s3cret-2fa"}

        orig_backend = system_router.BACKEND
        system_router.BACKEND = FakeBackend()
        try:
            r = await system_router.tg_login_step3(FakeRequest())
        finally:
            system_router.BACKEND = orig_backend
        self.assertTrue(r["ok"], r)
        self.assertEqual(captured["password"], "s3cret-2fa")

    async def test_step3_empty_password_message(self):
        from routers import system as system_router

        class FakeRequest:
            async def json(self):
                return {"password": ""}

        r = await system_router.tg_login_step3(FakeRequest())
        self.assertFalse(r["ok"])
        self.assertIn("两步验证密码", r["message"])


class CacheWhitelistTest(unittest.IsolatedAsyncioTestCase):
    """缓存白名单共用管理会话显示开关：开=缓存，关=不缓存。"""

    class TwoChatClient(FakeClient):
        async def get_dialogs(self):
            for cid, title in ((-100123, "显示频道"), (-100999, "隐藏频道")):
                yield SimpleNamespace(chat=SimpleNamespace(
                    id=cid, title=title,
                    type=SimpleNamespace(name="CHANNEL"),
                    username="", first_name=""))

        async def get_chat_history(self, chat_id, limit=0, offset_id=0):
            msgs = [fake_message(10, chat_id=chat_id, uid=f"u{chat_id}a"),
                    fake_message(9, chat_id=chat_id, uid=f"u{chat_id}b",
                                 name="b.mp4")]
            for m in msgs:
                if offset_id and m.id >= offset_id:
                    continue
                yield m

        async def get_messages(self, chat_id, message_id):
            return fake_message(message_id, chat_id=chat_id,
                                uid=f"link{message_id}")

        async def get_media_group(self, chat_id, message_id):
            # 相册同组其他消息：链接解析绝不能顺带索引它们
            return [fake_message(message_id, chat_id=chat_id,
                                 uid=f"link{message_id}"),
                    fake_message(message_id + 1, chat_id=chat_id,
                                 uid="album-sibling")]

    def make(self, tmp, hidden):
        os.makedirs(os.path.join(tmp, "backend-kurigram", "sessions"),
                    exist_ok=True)
        with open(os.path.join(tmp, "backend-kurigram", "sessions",
                               "account-1.session"), "wb") as f:
            f.write(b"fake")
        return KurigramBackend(
            root_dir=os.path.join(tmp, "backend-kurigram"),
            client_factory=lambda n, w: self.TwoChatClient(n, w),
            download_root=os.path.join(tmp, "account"),
            event_publisher=lambda *a: asyncio.sleep(0),
            hidden_chat_ids_provider=lambda cid, tg=None:
                str(cid) in hidden and str(cid) != str(tg))

    async def wait_backfill(self, be):
        for _ in range(100):
            if not be._backfill_task or be._backfill_task.done():
                return
            await asyncio.sleep(0.05)
        self.fail("backfill 未在时限内完成")

    async def test_hidden_not_backfilled_not_indexed_live_browse(self):
        hidden = {"-100999"}
        with tempfile.TemporaryDirectory() as tmp:
            be = self.make(tmp, hidden)
            # 启动清扫：预置的隐藏会话存量索引被清，已下载完成保留
            be.index.upsert_account(777)
            be.index.upsert_chat(777, -100999, title="隐藏频道")
            stale = be.index.upsert_file(
                message_to_file_rec(777, fake_message(5, chat_id=-100999,
                                                      uid="stale")))
            done = be.index.upsert_file(
                message_to_file_rec(777, fake_message(6, chat_id=-100999,
                                                      uid="done")))
            be.index.set_download_state(done, "completed",
                                        local_path="/tmp/done.mp4")
            be.index.backfill_put(777, -100999, 5, 10, done=False)
            await be.start()
            await self.wait_backfill(be)
            self.assertIsNone(be.index.get_file(stale))
            self.assertEqual(be.index.get_file(done)["download_status"],
                             "completed")
            self.assertEqual(
                be.index.backfill_get(777, -100999)["scanned"], 0)
            # 回填只扫显示会话；隐藏会话无新索引（除保留的已下载）
            self.assertEqual(len(be.index.list_files(777, -100123)), 2)
            self.assertEqual(
                [r["unique_id"] for r in be.index.list_files(777, -100999)],
                ["done"])
            # 增量 handler 路径：隐藏会话新消息不索引
            self.assertIsNone(be._index_message(
                777, fake_message(20, chat_id=-100999, uid="new-hidden")))
            self.assertIsNotNone(be._index_message(
                777, fake_message(20, chat_id=-100123, uid="new-shown")))
            # 隐藏会话浏览现拉：有结果但不落索引
            page = await be.list_chat_files_page(777, -100999, limit=30)
            self.assertEqual(len(page["files"]), 2)
            self.assertEqual(
                [r["unique_id"] for r in be.index.list_files(777, -100999)],
                ["done"])
            # 会话元数据保留（管理面板列全部）
            self.assertEqual(len(be.index.list_chats(777)), 2)
            await be.close()

    async def test_toggle_off_purges_keeps_completed_on_backfills(self):
        hidden = set()
        with tempfile.TemporaryDirectory() as tmp:
            be = self.make(tmp, hidden)
            await be.start()
            await self.wait_backfill(be)
            self.assertEqual(len(be.index.list_files(777, -100999)), 2)
            rows = be.index.list_files(777, -100999)
            be.index.set_download_state(rows[0]["id"], "completed",
                                        local_path="/tmp/x.mp4")
            # 关开关：清缓存保留已下载
            hidden.add("-100999")
            await be.on_chat_visibility_changed([-100999], shown=False)
            left = be.index.list_files(777, -100999)
            self.assertEqual(len(left), 1)
            self.assertEqual(left[0]["download_status"], "completed")
            self.assertEqual(
                be.index.backfill_get(777, -100999)["scanned"], 0)
            # 开开关：触发回填，索引恢复
            hidden.discard("-100999")
            await be.on_chat_visibility_changed([-100999], shown=True)
            await self.wait_backfill(be)
            self.assertEqual(len(be.index.list_files(777, -100999)), 2)
            await be.close()

    async def test_link_download_indexes_only_target_file(self):
        hidden = {"-100999"}
        with tempfile.TemporaryDirectory() as tmp:
            be = self.make(tmp, hidden)
            await be.start()
            await self.wait_backfill(be)
            # 链接指向隐藏会话的相册消息：只落目标一条，不展开相册、
            # 不回填该会话、不索引同频道其他内容
            recs = await be.resolve_link(777, "https://t.me/c/999/42")
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["uniqueId"], "link42")
            rows = be.index.list_files(777, -100999)
            self.assertEqual([r["unique_id"] for r in rows], ["link42"])
            self.assertEqual(
                be.index.backfill_get(777, -100999)["scanned"], 0)
            # 下载完成后按已下载台账保留，清扫也不删、不扩缓存
            res = await be.start_download(777, {
                "chatId": -100999, "messageId": 42,
                "fileId": recs[0]["fileId"]})
            self.assertTrue(res["ok"])
            await asyncio.sleep(0.3)
            row = be.index.get_file(recs[0]["fileId"])
            self.assertEqual(row["download_status"], "completed")
            be._purge_hidden_cache()
            rows = be.index.list_files(777, -100999)
            self.assertEqual([r["unique_id"] for r in rows], ["link42"])
            await be.close()


if __name__ == "__main__":
    unittest.main()


class BrowsePinsWhitelistTest(unittest.IsolatedAsyncioTestCase):
    """新会话默认关：黑名单→白名单迁移保留开启集合，手动打开才缓存。"""

    def setUp(self):
        from core import browse_pins, config
        self.bp = browse_pins
        self.config = config
        self.tmp = tempfile.mkdtemp(prefix="tgb-pins-")
        self.old_root = config.APP_ROOT_DIR
        config.APP_ROOT_DIR = self.tmp
        self._reset()

    def tearDown(self):
        self.config.APP_ROOT_DIR = self.old_root
        self._reset()

    def _reset(self):
        bp = self.bp
        bp._BROWSE_PINS.clear()
        bp._LEGACY_HIDDEN.clear()
        bp._PENDING_SHOWN.clear()
        bp._MIGRATED = False
        bp._BROWSE_PINS_LOADED = False

    def _write_legacy(self, pins):
        import json
        with open(os.path.join(self.tmp, ".browse_pins.json"), "w") as f:
            json.dump({"pins": pins}, f)

    def test_migration_preserves_shown_new_chat_default_off(self):
        import json
        self._write_legacy(["-100999"])
        # 迁移前旧语义：不在黑名单 = 显示
        self.assertFalse(self.bp.is_chat_hidden(-100123, 777))
        self.assertTrue(self.bp.is_chat_hidden(-100999, 777))
        # 完整全集触发迁移：开启集合原样保留
        self.assertTrue(self.bp.ensure_migrated([-100123, -100999, 777]))
        self.assertFalse(self.bp.is_chat_hidden(-100123, 777))
        self.assertTrue(self.bp.is_chat_hidden(-100999, 777))
        # 新会话默认关；收藏始终显示
        self.assertTrue(self.bp.is_chat_hidden(-100555, 777))
        self.assertFalse(self.bp.is_chat_hidden(777, 777))
        # 幂等：再拿更大全集也不重跑，新会话仍关
        self.assertFalse(self.bp.ensure_migrated(
            [-100123, -100999, -100555, 777]))
        self.assertTrue(self.bp.is_chat_hidden(-100555, 777))
        with open(os.path.join(self.tmp, ".browse_pins.json")) as f:
            data = json.load(f)
        self.assertEqual(data["version"], 2)
        self.assertIn("-100123", data["shown"])
        self.assertNotIn("-100999", data["shown"])

    def test_manual_open_and_show_all(self):
        self._write_legacy(["-100999"])
        self.bp.ensure_migrated([-100123, -100999, 777])
        # 手动打开新会话
        self.assertTrue(self.bp._browse_pin_apply(-100555, True))
        self.assertFalse(self.bp.is_chat_hidden(-100555, 777))
        # 批量关已关的无变更；显示全部以全集为准
        self.assertEqual(
            self.bp._browse_pins_apply_many_ids([-100999], False), [])
        changed = self.bp._browse_pins_clear_ids([-100123, -100999])
        self.assertEqual(changed, ["-100999"])
        self.assertFalse(self.bp.is_chat_hidden(-100999, 777))
        # 之后新会话仍默认关
        self.assertTrue(self.bp.is_chat_hidden(-100777, 777))

    async def test_new_chat_not_indexed_until_opened(self):
        self._write_legacy(["-100999"])
        self.bp.ensure_migrated([-100123, -100999, 777])

        class ThreeChatClient(CacheWhitelistTest.TwoChatClient):
            async def get_dialogs(self):
                for cid, title in ((-100123, "显示频道"),
                                   (-100999, "隐藏频道"),
                                   (-100555, "新频道")):
                    yield SimpleNamespace(chat=SimpleNamespace(
                        id=cid, title=title,
                        type=SimpleNamespace(name="CHANNEL"),
                        username="", first_name=""))

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "backend-kurigram", "sessions"))
            with open(os.path.join(tmp, "backend-kurigram", "sessions",
                                   "account-1.session"), "wb") as f:
                f.write(b"fake")
            be = KurigramBackend(
                root_dir=os.path.join(tmp, "backend-kurigram"),
                client_factory=lambda n, w: ThreeChatClient(n, w),
                download_root=os.path.join(tmp, "account"),
                event_publisher=lambda *a: asyncio.sleep(0))
            await be.start()
            for _ in range(100):
                if not be._backfill_task or be._backfill_task.done():
                    break
                await asyncio.sleep(0.05)
            # 只回填开启的；新频道/隐藏频道不索引，元数据在面板可见
            self.assertEqual(len(be.index.list_files(777, -100123)), 2)
            self.assertEqual(len(be.index.list_files(777, -100555)), 0)
            self.assertEqual(len(be.index.list_files(777, -100999)), 0)
            self.assertEqual(len(be.index.list_chats(777)), 3)
            # 增量消息：新频道不索引，收藏始终索引
            self.assertIsNone(be._index_message(
                777, fake_message(20, chat_id=-100555, uid="new1")))
            self.assertIsNotNone(be._index_message(
                777, fake_message(20, chat_id=777, uid="saved1")))
            # 手动打开新频道 → 触发回填
            self.bp._browse_pin_apply(-100555, True)
            await be.on_chat_visibility_changed([-100555], shown=True)
            for _ in range(100):
                if not be._backfill_task or be._backfill_task.done():
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(len(be.index.list_files(777, -100555)), 2)
            await be.close()


class ThumbFetchTest(unittest.IsolatedAsyncioTestCase):
    """缩略图回源限流：同 uid 去重、磁盘缓存、并发上限。"""

    async def test_dedup_and_disk_cache(self):
        import io
        calls = []

        class ThumbClient(CacheWhitelistTest.TwoChatClient):
            async def download_media(self, file_id, in_memory=False):
                calls.append(file_id)
                await asyncio.sleep(0.05)
                return io.BytesIO(b"\xff\xd8fakejpeg")

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "backend-kurigram", "sessions"))
            with open(os.path.join(tmp, "backend-kurigram", "sessions",
                                   "account-1.session"), "wb") as f:
                f.write(b"fake")
            be = KurigramBackend(
                root_dir=os.path.join(tmp, "backend-kurigram"),
                client_factory=lambda n, w: ThumbClient(n, w),
                download_root=os.path.join(tmp, "account"),
                event_publisher=lambda *a: asyncio.sleep(0),
                hidden_chat_ids_provider=lambda cid, tg=None: False)
            await be.start()
            for _ in range(100):
                if not be._backfill_task or be._backfill_task.done():
                    break
                await asyncio.sleep(0.05)
            rows = be.index.list_files(777, -100123)
            uid = rows[0]["thumb_unique_id"]
            # 10 并发同 uid 只回源一次
            results = await asyncio.gather(*[
                be.fetch_file_bytes(777, uid) for _ in range(10)])
            self.assertTrue(all(r[0] == b"\xff\xd8fakejpeg"
                                for r in results))
            self.assertEqual(len(calls), 1)
            # 清内存缓存后走磁盘，不再回源
            be._thumb_cache.clear()
            data, ctype = await be.fetch_file_bytes(777, uid)
            self.assertEqual(data, b"\xff\xd8fakejpeg")
            self.assertEqual(len(calls), 1)
            await be.close()


class PauseResumeHashUploadTest(unittest.IsolatedAsyncioTestCase):
    def _backend(self, client):
        tmp = tempfile.mkdtemp(prefix="tgb-pr-")
        be = KurigramBackend(
            root_dir=os.path.join(tmp, "root"),
            download_root=os.path.join(tmp, "dl"),
            client_factory=lambda name, workdir: client,
            event_publisher=lambda *a, **k: asyncio.sleep(0),
            hidden_chat_ids_provider=lambda cid, tg=None: False)
        be._started = True
        be._clients[777] = client
        self.addAsyncCleanup(be.close)
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        return be, tmp

    async def test_pause_resume_stream_and_hash(self):
        data = b"x" * (1024 * 1024 + 500)
        gate = asyncio.Event()

        class StreamClient(FakeClient):
            async def stream_media(self, file_id, offset=0):
                chunks = [data[:1024 * 1024], data[1024 * 1024:]]
                for i, c in enumerate(chunks):
                    if i < offset:
                        continue
                    if i == 1 and not gate.is_set():
                        await gate.wait()
                    yield c

        client = StreamClient("s", "")
        be, _tmp = self._backend(client)
        row_id = be._index_message(777, fake_message(
            10, uid="pause1", name="p.mp4", size=len(data)), force=True)
        row = be.index.get_file(row_id)
        await be.start_download(777, {"fileId": row_id})
        await asyncio.sleep(0.2)
        res = await be.pause_download(777, {"fileId": row_id})
        self.assertTrue(res["ok"])
        gate.set()
        await asyncio.sleep(0.3)
        row = be.index.get_file(row_id)
        self.assertEqual(row["download_status"], "paused")
        part = row["local_path"] + ".part"
        self.assertTrue(os.path.exists(part))
        self.assertGreaterEqual(os.path.getsize(part), 1024 * 1024)
        res = await be.resume_download(777, {"fileId": row_id})
        self.assertTrue(res["ok"])
        for _ in range(50):
            await asyncio.sleep(0.1)
            row = be.index.get_file(row_id)
            if row["download_status"] == "completed":
                break
        self.assertEqual(row["download_status"], "completed")
        self.assertEqual(os.path.getsize(row["local_path"]), len(data))
        import hashlib as _h
        self.assertEqual(row["sha256"], _h.sha256(data).hexdigest())

    async def test_hash_dedup_layer(self):
        from services.archive_service import _check_file_dedup
        tasks = [{"_unique_id": "old1", "filename": "old.mp4",
                  "_size_bytes": 1000, "_sha256": "a" * 64,
                  "_download_status": "completed",
                  "local_path": __file__, "status": "downloaded"}]
        # 换频道重传：uid/文件名都变，哈希相同 → 命中
        r = await _check_file_dedup("new9", "renamed.mp4", 1000,
                                    tasks_list=tasks, sha256="a" * 64)
        self.assertTrue(r["duplicate"])
        self.assertEqual(r["matchedBy"], "sha256")
        # 同名同大小但哈希不同 → 误杀消除
        r = await _check_file_dedup("new9", "old.mp4", 1000,
                                    tasks_list=tasks, sha256="b" * 64)
        self.assertFalse(r["duplicate"])
        # 哈希未知同大小 → 疑似提示不拦截
        r = await _check_file_dedup("new9", "other.mp4", 1000,
                                    tasks_list=tasks)
        self.assertFalse(r["duplicate"])
        self.assertTrue(r.get("suspected"))

    async def test_upload_dispatch_and_index(self):
        sent = {}

        class UpClient(FakeClient):
            async def send_video(self, chat, path, file_name=None, **kw):
                sent["kind"] = "video"
                return fake_message(99, chat_id=777, uid="up1",
                                    name=file_name, size=4)

            async def send_document(self, chat, path, file_name=None, **kw):
                sent["kind"] = "document"
                return fake_message(100, chat_id=777, uid="up2",
                                    name=file_name, size=4)

        be, tmp = self._backend(UpClient("s", ""))
        fpath = os.path.join(tmp, "v.mp4")
        with open(fpath, "wb") as f:
            f.write(b"data")
        res = await be.upload_to_saved(777, fpath, filename="v.mp4")
        self.assertTrue(res["ok"])
        self.assertEqual(sent["kind"], "video")
        row = be.index.find_file(unique_id="up1")
        self.assertIsNotNone(row)
        self.assertEqual(row["chat_id"], 777)
        self.assertTrue(row["sha256"])
