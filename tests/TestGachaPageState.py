import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


COMMON = textwrap.dedent(
    """
    import json
    import os
    import tempfile
    import threading
    import time

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    from ok.ui.qt.common.config import Language, cfg
    cfg.language = Language.CHINESE_SIMPLIFIED
    import src.gacha_page as page_module
    from src.gacha_store import GachaStore
    from src.silver_gacha_api import SilverGachaError, SyncResult

    def pump():
        for _ in range(50):
            app.processEvents()
            time.sleep(0.005)

    def isolated_page(store, folder):
        # 页面级测试一律用临时目录里的 settings/preferences，不碰真实注册表与用户目录。
        root = page_module.Path(folder)
        settings = QSettings(str(root / "page.ini"), QSettings.Format.IniFormat)
        preferences = page_module.GachaPreferences(root / "prefs.json")
        return page_module.GachaPage(store, settings=settings, preferences=preferences)
    """
)


class GachaPageStateTest(unittest.TestCase):
    """Exercise real Qt widgets and worker threads without showing a window."""

    def _run_script(self, body: str) -> None:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        # 子进程的默认用户配置目录指向临时沙箱：若页面误用默认构造，写入会落在这里并可被断言。
        with tempfile.TemporaryDirectory() as sandbox:
            env["APPDATA"] = sandbox
            env["XDG_CONFIG_HOME"] = sandbox
            result = subprocess.run(
                [sys.executable, "-c", COMMON + textwrap.dedent(body)],
                cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
            )
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def test_corrupt_local_file_shows_error_and_is_not_overwritten(self):
        self._run_script(
            """
            with tempfile.TemporaryDirectory() as folder:
                folder = page_module.Path(folder)
                store = GachaStore(folder)
                original = json.dumps({
                    "version": 1, "uid": "10001", "records": [{"id": "broken"}],
                })
                path = folder / "records_10001.json"
                path.write_text(original, encoding="utf-8")
                accounts = store.accounts()
                assert accounts == ["10001"], accounts
                page = isolated_page(store, folder)
                page.show()
                pump()
                assert "未覆盖原文件" in page.status.text(), page.status.text()
                assert "尚无本机记录" not in page.status.text(), page.status.text()
                assert path.read_text(encoding="utf-8") == original
                assert page.export_action.isEnabled() is False
                assert page.error_state.isVisible()
                for widget in (
                    page.stats_row, page.pool_header, page.pool_card,
                    page.events_header, page.event_card,
                ):
                    assert not widget.isVisible()
                for label in (
                    page.total_label, page.five_label, page.average_label,
                    page.average_up_label, page.limited_label,
                ):
                    assert label.text() == page_module.UNKNOWN, label.text()
                assert "读取失败" in page.limited_caption.text()
                assert page.remove_action.isEnabled()

                # Removing the bad file must recover the normal empty state,
                # not leave the error card or its redacted metrics behind.
                path.unlink()
                page.refresh()
                pump()
                assert not page.error_state.isVisible()
                # The upstream-style overview now starts collapsed; recovery
                # must still expose a toggle that reveals fresh metrics.
                assert not page.stats_row.isVisible()
                page.range_bar.overview_button.click()
                pump()
                assert page.stats_row.isVisible()
                assert page.total_label.text() == "0"
                assert "读取失败" not in page.limited_caption.text()
                assert page.export_action.isEnabled() is False
                page.shutdown()
            """
        )

    def test_unparseable_and_invalid_utf8_files_show_error_state(self):
        self._run_script(
            """
            for original in (b"{broken", b"\\xff\\xfe{broken"):
                with tempfile.TemporaryDirectory() as folder:
                    folder = page_module.Path(folder)
                    store = GachaStore(folder)
                    path = folder / "records_10001.json"
                    path.write_bytes(original)
                    assert store.accounts() == ["10001"], store.accounts()
                    page = isolated_page(store, folder)
                    page.show()
                    pump()
                    assert "已损坏，未覆盖原文件" in page.status.text(), page.status.text()
                    assert "尚无本机记录" not in page.status.text(), page.status.text()
                    assert path.read_bytes() == original
                    assert page.export_action.isEnabled() is False
                    assert page.error_state.isVisible()
                    assert not page.stats_row.isVisible()
                    assert page.remove_action.isEnabled()
                    page.shutdown()
            """
        )

    def test_success_merges_and_reenables_controls(self):
        self._run_script(
            """
            row = {
                "id": "test-1", "pool_id": "2001", "pool_name": "限时剧目",
                "name": "测试角色", "item_type": "角色", "time": "2026-01-01 12:00:00",
                "level": 4, "rarity": 5, "is_up": True, "uid": "10001",
            }
            def fake_sync_all(*, progress, should_cancel):
                progress("正在读取官方抽卡记录 1/5…")
                return SyncResult(uid="10001", records=[row], errors=[])
            page_module.sync_all = fake_sync_all
            with tempfile.TemporaryDirectory() as folder:
                store = GachaStore(page_module.Path(folder))
                page = isolated_page(store, folder)
                page.start_sync()
                worker = page._sync_worker
                assert worker is not None
                assert worker.wait(5000)
                pump()
                assert page._sync_worker is None
                assert "同步完成：读取 1 条，新增 1 条，本机共 1 条。" == page.status.text(), page.status.text()
                assert page.current_uid() == "10001"
                assert page.total_label.text() == "1"
                assert page.export_action.isEnabled() is True
                assert page.import_action.isEnabled() is True
                assert page.account_box.isEnabled() is True
                assert len(store.load("10001")) == 1
                page.shutdown()
            """
        )

    def test_partial_sync_keeps_records_and_names_failed_pool(self):
        self._run_script(
            """
            row = {
                "id": "test-1", "pool_id": "2001", "pool_name": "限时剧目",
                "name": "测试角色", "item_type": "角色", "time": "2026-01-01 12:00:00",
                "level": 4, "rarity": 5, "is_up": True, "uid": "10001",
            }
            def fake_sync_all(*, progress, should_cancel):
                return SyncResult(
                    uid="10001", records=[row],
                    errors=[{"pool_name": "限定剧目", "message": "网络超时"}],
                )
            page_module.sync_all = fake_sync_all
            with tempfile.TemporaryDirectory() as folder:
                store = GachaStore(page_module.Path(folder))
                page = isolated_page(store, folder)
                page.start_sync()
                assert page._sync_worker is not None
                assert page._sync_worker.wait(5000)
                pump()
                assert page._sync_worker is None
                assert "以下卡池未成功：限定剧目。网络超时" in page.status.text(), page.status.text()
                assert "读取 1 条" in page.status.text()
                assert page.total_label.text() == "1"
                assert len(store.load("10001")) == 1
                page.shutdown()
            """
        )

    def test_cancel_waits_for_worker_and_keeps_existing_records(self):
        self._run_script(
            """
            started = threading.Event()
            def fake_sync_all(*, progress, should_cancel):
                progress("正在读取官方抽卡记录 1/5…")
                started.set()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if should_cancel():
                        raise SilverGachaError("cancelled")
                    time.sleep(0.005)
                raise AssertionError("cancel was not observed")
            page_module.sync_all = fake_sync_all
            with tempfile.TemporaryDirectory() as folder:
                store = GachaStore(page_module.Path(folder))
                page = isolated_page(store, folder)
                page.start_sync()
                assert started.wait(3000), "worker did not start"
                page.start_sync()
                worker = page._sync_worker
                assert worker is not None
                assert worker.wait(5000)
                pump()
                assert page._sync_worker is None
                assert page.status.text() == "同步已取消，本机记录未改动。", page.status.text()
                assert page.import_action.isEnabled() is True
                assert page.account_box.isEnabled() is True
                assert page.refresh_button.text() == "刷新数据"
                assert store.accounts() == []
                page.shutdown()
            """
        )

    def test_sync_failure_reports_message_and_unlocks_page(self):
        self._run_script(
            """
            def fake_sync_all(*, progress, should_cancel):
                raise SilverGachaError("未找到国服登录数据")
            page_module.sync_all = fake_sync_all
            with tempfile.TemporaryDirectory() as folder:
                store = GachaStore(page_module.Path(folder))
                page = isolated_page(store, folder)
                page.start_sync()
                assert page._sync_worker is not None
                assert page._sync_worker.wait(5000)
                pump()
                assert page._sync_worker is None
                assert page.status.text() == "同步失败：未找到国服登录数据", page.status.text()
                assert page.import_action.isEnabled() is True
                assert page.account_box.isEnabled() is True
                assert page.refresh_button.text() == "刷新数据"
                page.shutdown()
            """
        )

    def test_artwork_network_toggle_drives_bridge_store_and_requests(self):
        """F1：联网获取素材默认开启；页面开关必须让 store 真正联网/离线，显式关闭后保持离线。"""
        self._run_script(
            """
            import json as _json
            import src.gacha_art as art_module
            import src.gacha_art_ui as art_ui

            calls = []
            class RecordingFetcher:
                def __call__(self, url, limit=art_module.INDEX_LIMIT_BYTES, timeout=art_module.INDEX_TIMEOUT_SECONDS):
                    calls.append(url)
                    raise art_module.ArtError("offline in test")

            fetcher = RecordingFetcher()
            real_store = art_module.GachaArtStore
            with tempfile.TemporaryDirectory() as folder:
                folder = page_module.Path(folder)
                # F4：真实用户配置的快照，页面级测试不得改动它们。
                real_settings = QSettings("ok-spa", "gacha")
                real_range_before = real_settings.value("gacha/silver_range")
                def make_store(*, allow_network=False):
                    return real_store(folder / "art", fetcher=fetcher, allow_network=allow_network)
                original_ui_store = art_ui.GachaArtStore
                art_ui.GachaArtStore = make_store
                try:
                    store = GachaStore(folder / "records")
                    preferences = page_module.GachaPreferences(folder / "prefs.json")
                    assert preferences.art_network is True, "fresh preferences must default to online artwork"
                    page = page_module.GachaPage(
                        store,
                        settings=QSettings(str(folder / "page.ini"), QSettings.Format.IniFormat),
                        preferences=preferences,
                    )
                    page.show()
                    pump()
                    bridge = page.art_bridge
                    assert bridge is not None
                    assert page.art_network_action.isChecked() is True
                    assert bridge.store.allow_network is True
                    online_seen = []
                    online_cb = lambda pixmap: online_seen.append(pixmap)
                    bridge.subscribe("测试角色", "avatar", online_cb)
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline and art_module.CATALOG_URL not in calls:
                        app.processEvents()
                        time.sleep(0.01)
                    assert art_module.CATALOG_URL in calls, calls
                    requested = list(calls)

                    page.art_network_action.setChecked(False)
                    pump()
                    bridge = page.art_bridge
                    assert bridge is not None
                    assert bridge.store.allow_network is False
                    assert preferences.art_network is False
                    assert page.art_network_action.isChecked() is False
                    closed_seen = []
                    closed_cb = lambda pixmap: closed_seen.append(pixmap)
                    bridge.subscribe("测试角色", "avatar", closed_cb)
                    pump()
                    time.sleep(0.2)
                    pump()
                    assert calls == requested, calls

                    # 显式关闭要落盘，并在下次打开页面时继续生效。
                    saved = _json.loads(preferences.path.read_text(encoding="utf-8"))
                    assert saved["art_network"] is False, saved
                    reopened_prefs = page_module.GachaPreferences(folder / "prefs.json")
                    assert reopened_prefs.art_network is False
                    offline_page = page_module.GachaPage(
                        GachaStore(folder / "records"),
                        settings=QSettings(str(folder / "offline.ini"), QSettings.Format.IniFormat),
                        preferences=reopened_prefs,
                    )
                    offline_page.show()
                    pump()
                    offline_bridge = offline_page.art_bridge
                    assert offline_bridge is not None
                    assert offline_page.art_network_action.isChecked() is False
                    assert offline_bridge.store.allow_network is False
                    before_offline = list(calls)
                    offline_bridge.subscribe("测试角色", "avatar", lambda pixmap: None)
                    pump()
                    time.sleep(0.2)
                    pump()
                    assert calls == before_offline, calls
                    offline_page.shutdown()

                    # 重新开启必须真正恢复联网请求，而不是只改开关外观。
                    page.art_network_action.setChecked(True)
                    pump()
                    bridge = page.art_bridge
                    assert bridge is not None
                    assert bridge.store.allow_network is True
                    assert preferences.art_network is True
                    assert page.art_network_action.isChecked() is True
                    online_again = []
                    online_again_cb = lambda pixmap: online_again.append(pixmap)
                    bridge.subscribe("测试角色", "avatar", online_again_cb)
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline and len(calls) <= len(before_offline):
                        app.processEvents()
                        time.sleep(0.01)
                    assert len(calls) > len(before_offline), calls

                    explicit = make_store(allow_network=False)
                    rejected = False
                    try:
                        art_ui.GachaArtBridge(explicit, None, online=True)
                    except ValueError:
                        rejected = True
                    assert rejected, "online=True with an explicitly offline store must not be ignored"
                    sandbox_config = page_module.Path(os.environ["APPDATA"]) / "ok-spa"
                    assert not sandbox_config.exists(), "page wrote default user preferences: " + str(list(sandbox_config.rglob("*")))
                    assert real_settings.value("gacha/silver_range") == real_range_before, "test wrote real user settings"
                    assert page_module.Path(page.settings.fileName()).resolve() == (folder / "page.ini").resolve()
                    assert preferences.path.resolve() == (folder / "prefs.json").resolve()
                    assert preferences.art_network is True
                    page.shutdown()
                finally:
                    art_ui.GachaArtStore = original_ui_store
            """
        )

    def test_zero_draw_pool_stays_visible_in_narrow_range(self):
        """F2：范围内 0 抽的卡池保留卡片，显示 0 抽 / — / 暂无记录，保底取全量。"""
        self._run_script(
            """
            def record(pool, level, at, name="测试物品"):
                return {
                    "id": f"{pool}-{at}", "pool_id": pool, "level": level,
                    "rarity": {0: 3, 1: 4, 2: 4, 3: 5, 4: 5}[level], "time": at, "name": name,
                }
            records = [
                record("2001", 4, "2026-01-02 10:00:00", "旧角色"),
                record("2001", 0, "2026-01-03 10:00:00"),
                record("3001", 0, "2026-12-10 10:00:00"),
                record("3001", 4, "2026-12-11 10:00:00", "新角色"),
                record("3001", 0, "2026-12-12 10:00:00"),
            ]
            with tempfile.TemporaryDirectory() as folder:
                folder = page_module.Path(folder)
                real_settings = QSettings("ok-spa", "gacha")
                real_range_before = real_settings.value("gacha/silver_range")
                store = GachaStore(folder / "records")
                store.save("10001", records)
                page = isolated_page(store, folder)
                assert page_module.Path(page.settings.fileName()).resolve() == (folder / "page.ini").resolve()
                page.show()
                pump()
                cards = {str(widget.card.name): widget for widget in page._pool_cards}
                assert list(cards) == ["限时剧目", "限时独白"], list(cards)
                lifetime_pity = cards["限时剧目"].pity_label.text()
                assert "保底" in lifetime_pity, lifetime_pity
                assert cards["限时剧目"].title_button.text().startswith("限时剧目  2 抽"), cards["限时剧目"].title_button.text()

                state = page.range_bar.apply_change("custom", start="2026-12-01", end="2026-12-31")
                assert state.error is None, state.error
                pump()
                # F4：区间偏好写入注入的临时 ini，而不是真实用户配置。
                assert real_settings.value("gacha/silver_range") == real_range_before, "range change wrote real user settings"
                saved = QSettings(str(folder / "page.ini"), QSettings.Format.IniFormat).value("gacha/silver_range")
                assert isinstance(saved, str) and "2026-12-01" in saved, saved
                sandbox_config = page_module.Path(os.environ["APPDATA"]) / "ok-spa"
                assert not sandbox_config.exists(), "page wrote default user preferences: " + str(list(sandbox_config.rglob("*")))
                cards = {str(widget.card.name): widget for widget in page._pool_cards}
                assert list(cards) == ["限时剧目", "限时独白"], list(cards)
                zero = cards["限时剧目"]
                assert zero.title_button.text().startswith("限时剧目  0 抽"), zero.title_button.text()
                assert zero.metric_value["avg5"].text() == "—", zero.metric_value["avg5"].text()
                assert zero.metric_value["avgUp"].text() == "—", zero.metric_value["avgUp"].text()
                assert zero.pity_label.text() == lifetime_pity, (zero.pity_label.text(), lifetime_pity)
                empty = zero.recent_strip.findChild(page_module.QLabel, "gachaRecentEmpty")
                assert empty is not None and empty.text() == "暂无记录", empty
                assert zero.chips == []
                active = cards["限时独白"]
                assert active.title_button.text().startswith("限时独白  3 抽"), active.title_button.text()
                assert page._overview.total == 3
                assert page.range_bar.total_label.text() == "3 抽", page.range_bar.total_label.text()

                # 展开范围内 0 抽的卡池：详情区按空数据渲染，不残留其它卡池的数据。
                page._select_pool("限时剧目")
                pump()
                assert page._expanded_pool == "限时剧目"
                assert page.expansion.isVisible()
                rating = page.rating_panel
                assert rating.stats.title_label.text() == "手气待揭晓", rating.stats.title_label.text()
                assert rating.metrics.primary_value.text() == "—", rating.metrics.primary_value.text()
                assert rating.metrics.spread_value.text() == "—", rating.metrics.spread_value.text()
                assert rating.rhythm_caption.text() == ""
                assert page.trend_panel.line.labels == [] and page.trend_panel.line.series == []
                assert list(page.trend_panel.buckets.buckets.counts) == [0, 0, 0, 0, 0], page.trend_panel.buckets.buckets.counts
                assert page.trend_panel.bucket_caption.text() == "再抽到一次同稀有度，就能统计本区间的出货间隔。", page.trend_panel.bucket_caption.text()
                assert page.history_view.model().rowCount() == 0
                empty_labels = [label for label in page.history_view.findChildren(page_module.QLabel)
                                if label.text() == "这段时间没有抽卡记录"]
                assert empty_labels and any(label.isVisible() for label in empty_labels)
                page.set_insight("odds")
                pump()
                assert page.odds_panel.isVisible()
                assert str(page.odds_panel.card.name) == "限时剧目"
                assert "最迟 99 抽出 UP" in page.odds_panel.remaining_label.text(), page.odds_panel.remaining_label.text()

                # 切回全部区间：范围内 0 抽的卡池仍保留，展开态不随刷新丢失。
                state = page.range_bar.apply_change("all")
                assert state.error is None, state.error
                pump()
                cards = {str(widget.card.name): widget for widget in page._pool_cards}
                assert list(cards) == ["限时剧目", "限时独白"], list(cards)
                assert page._expanded_pool == "限时剧目", page._expanded_pool
                assert cards["限时剧目"].expanded is True
                assert cards["限时剧目"].title_button.text().startswith("限时剧目  2 抽"), cards["限时剧目"].title_button.text()
                assert page._overview.total == 5
                assert page.range_bar.total_label.text() == "5 抽", page.range_bar.total_label.text()
                page.shutdown()
            """
        )

    def test_recent_five_star_chip_expands_its_pool_without_detail_dialog(self):
        """点击最近五星徽章只展开所属卡池卡片，不再弹出角色放大详情图。"""
        self._run_script(
            """
            from PySide6.QtCore import QEvent, QPointF, QTimer, Qt
            from PySide6.QtGui import QMouseEvent
            from PySide6.QtWidgets import QApplication

            def record(pool, level, at, name="测试物品"):
                return {
                    "id": f"{pool}-{at}", "pool_id": pool, "level": level,
                    "rarity": {0: 3, 1: 4, 2: 4, 3: 5, 4: 5}[level], "time": at, "name": name,
                }
            records = [
                record("2001", 0, "2026-01-02 10:00:00"),
                record("2001", 4, "2026-12-10 10:00:00", "灰姑娘"),
                record("2001", 0, "2026-12-11 10:00:00"),
                record("3001", 0, "2026-01-03 10:00:00"),
                record("3001", 4, "2026-12-12 10:00:00", "夜航星"),
                record("3001", 0, "2026-12-13 10:00:00"),
            ]
            assert not hasattr(page_module, "GachaCharacterDialog"), "角色放大详情弹窗应已移除"
            with tempfile.TemporaryDirectory() as folder:
                folder = page_module.Path(folder)
                store = GachaStore(folder / "records")
                store.save("10001", records)
                page = isolated_page(store, folder)
                page.show()
                pump()
                try:
                    cards = {str(widget.card.name): widget for widget in page._pool_cards}
                    owner = cards["限时剧目"]
                    chip = owner.chips[0]
                    assert chip.name_label.fullText() == "灰姑娘", chip.name_label.fullText()
                    # 初始为全部折叠：徽章可见，点击应展开它所属的卡片。
                    assert page._expanded_pool is None, page._expanded_pool
                    assert chip.isVisible() and not owner.expanded, (chip.isVisible(), owner.expanded)
                    assert "点击展开当前卡池" in chip.toolTip(), chip.toolTip()
                    assert chip.cursor().shape() == Qt.CursorShape.PointingHandCursor

                    # 旧实现会在真实鼠标释放时进入模态 exec() 并打开角色放大图。
                    # 定时器只负责在回归到旧行为时记录并关闭模态框，避免测试挂死。
                    opened_modals = []
                    watcher = QTimer()
                    watcher.setInterval(5)

                    def reject_unexpected_modal():
                        modal = QApplication.activeModalWidget()
                        if modal is not None:
                            opened_modals.append(type(modal).__name__)
                            modal.reject()

                    watcher.timeout.connect(reject_unexpected_modal)
                    watcher.start()
                    center = QPointF(chip.rect().center())
                    global_center = QPointF(chip.mapToGlobal(chip.rect().center()))
                    press = QMouseEvent(
                        QEvent.Type.MouseButtonPress, center, global_center,
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                    )
                    release = QMouseEvent(
                        QEvent.Type.MouseButtonRelease, center, global_center,
                        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                    )
                    QApplication.sendEvent(chip, press)
                    QApplication.sendEvent(chip, release)
                    pump()
                    watcher.stop()
                    assert opened_modals == [], opened_modals
                    assert QApplication.activeModalWidget() is None

                    assert page._selected_pool == "限时剧目", page._selected_pool
                    assert page._expanded_pool == "限时剧目", page._expanded_pool
                    assert owner.expanded is True
                    assert page.expansion.isVisible()
                    assert page.expansion.parent() is owner
                    assert not hasattr(owner, "characterClicked")
                    assert not hasattr(page, "_open_character")
                    assert not hasattr(page, "create_character_dialog")
                finally:
                    page.shutdown()
            """
        )


if __name__ == "__main__":
    unittest.main()
