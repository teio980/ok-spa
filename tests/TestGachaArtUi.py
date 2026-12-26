import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


COMMON = textwrap.dedent(
    """
    import tempfile
    import threading
    import time
    from pathlib import Path
    from types import SimpleNamespace

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication([])
    from src.gacha_art_ui import GachaArtBridge, GachaAvatarBadge, GachaPortraitFrame

    def pump(rounds=20):
        for _ in range(rounds):
            app.processEvents()
            time.sleep(0.003)

    def wait_for(predicate, timeout=4.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return True
            time.sleep(0.004)
        app.processEvents()
        return bool(predicate())

    def png(path, width, height, color):
        image = QImage(width, height, QImage.Format.Format_RGB32)
        image.fill(QColor(color))
        assert image.save(str(path), "PNG"), path

    class Receiver:
        def __init__(self):
            self.got = []

        def ready(self, pixmap):
            self.got.append(pixmap)

    class PixelStore:
        allow_network = False

        def __init__(self, paths, focus=(50, 25, 900)):
            self.paths = paths
            self.focus = focus
            self.calls = []
            self.lock = threading.Lock()

        def resolve_cached(self, name, kind):
            with self.lock:
                self.calls.append((name, kind))
                path = self.paths.get(name)
            if path is None:
                return None
            return SimpleNamespace(path=str(path), focus=self.focus, kind=kind)

        def invalidate(self):
            pass

        def close(self):
            pass
    """
)


class GachaArtBridgeTest(unittest.TestCase):
    """Artwork resolution stays asynchronous, cached and generation-safe."""

    def _run_script(self, body: str) -> None:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        script = COMMON + textwrap.dedent(body)
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        numbered = "\n".join(f"{index:3}: {line}" for index, line in enumerate(script.splitlines(), 1))
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}\nscript:\n{numbered}")

    def test_success_is_off_thread_deduplicated_and_cached(self):
        self._run_script(
            """
            with tempfile.TemporaryDirectory() as folder:
                folder = Path(folder)
                source = folder / "avatar.png"
                png(source, 40, 40, "#2040ff")
                gate = PixelStore({"hero": source})
                bridge = GachaArtBridge(gate)
                first, second = Receiver(), Receiver()
                assert bridge.subscribe("hero", "avatar", first.ready) is None
                assert bridge.subscribe("hero", "avatar", second.ready) is None
                assert bridge.is_pending("hero", "avatar")
                assert wait_for(lambda: len(first.got) == 1 and len(second.got) == 1)
                assert not bridge.is_pending("hero", "avatar") and not bridge.is_failed("hero", "avatar")
                assert gate.calls == [("hero", "avatar")], gate.calls
                pixmap = bridge.cached("hero", "avatar")
                assert pixmap is not None and not pixmap.isNull()
                assert pixmap.width() == 40 and pixmap.height() == 40
                assert first.got[0].toImage().pixelColor(20, 20).blue() > 200
                assert second.got[0].toImage().pixelColor(20, 20).blue() > 200
                assert bridge.focus("hero", "avatar") == (50, 25, 900)
                third = Receiver()
                returned = bridge.subscribe("hero", "avatar", third.ready)
                assert returned is not None and returned.cacheKey() == pixmap.cacheKey()
                assert gate.calls == [("hero", "avatar")]
                pump()
                assert third.got == []  # cached hit is returned directly, not signalled twice

                # Blank names, invalid kinds and unknown names are harmless.
                assert bridge.subscribe("", "avatar", third.ready) is None
                assert bridge.subscribe("hero", "motive", third.ready) is None
                assert bridge.subscribe("hero", "portrait", third.ready) is None
                assert wait_for(lambda: len(third.got) == 1)
                assert third.got[0] is not None and not third.got[0].isNull()
                assert bridge.cached("hero", "portrait") is not None
                ghost = Receiver()
                assert bridge.subscribe("ghost", "avatar", ghost.ready) is None
                assert wait_for(lambda: bridge.is_failed("ghost", "avatar"))
                assert ghost.got == [None] and bridge.cached("ghost", "avatar") is None
                bridge.close()
            """
        )

    def test_failure_retries_once_then_marks_failed_until_explicit_retry(self):
        self._run_script(
            """
            with tempfile.TemporaryDirectory() as folder:
                folder = Path(folder)
                source = folder / "late.png"
                png(source, 24, 24, "#20c080")

                class SwitchingStore(PixelStore):
                    def __init__(self):
                        super().__init__({"hero": source})
                        self.available = False

                    def resolve_cached(self, name, kind):
                        with self.lock:
                            self.calls.append((name, kind))
                        return SimpleNamespace(path=str(source), focus=None, kind=kind) if self.available else None

                store = SwitchingStore()
                bridge = GachaArtBridge(store)
                failed = Receiver()
                bridge.subscribe("hero", "avatar", failed.ready)
                assert wait_for(lambda: bridge.is_failed("hero", "avatar"))
                assert store.calls == [("hero", "avatar"), ("hero", "avatar")], store.calls
                assert failed.got == [None]
                assert bridge.cached("hero", "avatar") is None

                # While blacklisted, a redraw cannot resubmit or notify again.
                extra = Receiver()
                assert bridge.subscribe("hero", "avatar", extra.ready) is None
                pump()
                assert len(store.calls) == 2 and extra.got == []

                store.available = True
                bridge.retry_failed()
                recovered = Receiver()
                assert bridge.subscribe("hero", "avatar", recovered.ready) is None
                assert wait_for(lambda: len(recovered.got) == 1)
                assert len(store.calls) == 3
                pixmap = bridge.cached("hero", "avatar")
                assert pixmap is not None and pixmap.toImage().pixelColor(5, 5).green() > 150
                assert recovered.got[0] is not None and not recovered.got[0].isNull()
                assert not bridge.is_failed("hero", "avatar")
                bridge.close()
            """
        )

    def test_invalidate_and_close_discard_late_results(self):
        self._run_script(
            """
            with tempfile.TemporaryDirectory() as folder:
                folder = Path(folder)
                red, blue = folder / "red.png", folder / "blue.png"
                png(red, 20, 20, "#ff0000")
                png(blue, 20, 20, "#0000ff")

                class GateStore(PixelStore):
                    def __init__(self, paths):
                        super().__init__(paths)
                        self.release = threading.Event()
                        self.started = threading.Event()
                        self.started_count = 0

                    def resolve_cached(self, name, kind):
                        with self.lock:
                            index = self.started_count
                            self.started_count += 1
                        if index == 0:
                            self.started.set()
                            assert self.release.wait(4.0), "test gate was never released"
                        path = self.paths[name][min(index, len(self.paths[name]) - 1)]
                        focus = (10, 10, 500) if index == 0 else (50, 25, 900)
                        with self.lock:
                            self.calls.append((name, kind, index))
                        return SimpleNamespace(path=str(path), focus=focus, kind=kind)

                paths = {"hero": [red, blue, blue]}
                store = GateStore(paths)
                bridge = GachaArtBridge(store)
                stale = Receiver()
                try:
                    bridge.subscribe("hero", "avatar", stale.ready)
                    assert store.started.wait(2.0), "old worker did not start"
                    bridge.invalidate()
                    fresh = Receiver()
                    bridge.subscribe("hero", "avatar", fresh.ready)
                    assert wait_for(lambda: bridge.cached("hero", "avatar") is not None)
                    pixmap = bridge.cached("hero", "avatar")
                    assert pixmap.toImage().pixelColor(10, 10).blue() > 200
                    assert bridge.focus("hero", "avatar") == (50, 25, 900)
                    assert len(store.calls) == 1  # only the fresh generation has resolved so far
                    store.release.set()
                    pump(40)
                    assert len(store.calls) == 2  # stale worker finished, but its red asset was discarded
                    current = bridge.cached("hero", "avatar")
                    assert current is not None
                    assert current.toImage().pixelColor(10, 10).blue() > 200
                    assert stale.got == []
                    assert len(fresh.got) == 1 and fresh.got[0].toImage().pixelColor(10, 10).blue() > 200
                    assert bridge.focus("hero", "avatar") == (50, 25, 900)
                finally:
                    store.release.set()
                    bridge.close()

                # close() rejects new subscriptions and late queued results.
                store2 = GateStore({"hero": [red, red, red]})
                bridge2 = GachaArtBridge(store2)
                late = Receiver()
                try:
                    bridge2.subscribe("hero", "avatar", late.ready)
                    assert store2.started.wait(2.0), "worker did not start"
                    bridge2.close()
                    assert bridge2.subscribe("hero", "avatar", late.ready) is None
                    store2.release.set()
                    time.sleep(0.04)
                    pump(40)
                    assert late.got == []
                    assert bridge2.cached("hero", "avatar") is None
                    assert len(store2.calls) == 1
                finally:
                    store2.release.set()
                    bridge2.close()
            """
        )


class GachaArtPaintTest(unittest.TestCase):
    """Offscreen pixels prove avatar fallback and 0.65 focus/fade rendering."""

    def _run_script(self, body: str) -> None:
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        script = COMMON + textwrap.dedent(body)
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        numbered = "\n".join(f"{index:3}: {line}" for index, line in enumerate(script.splitlines(), 1))
        self.assertEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}\nscript:\n{numbered}")

    def test_avatar_falls_back_then_paints_resolved_art(self):
        self._run_script(
            """
            with tempfile.TemporaryDirectory() as folder:
                source = Path(folder) / "avatar.png"
                png(source, 40, 40, "#2040ff")
                badge = GachaAvatarBadge(size=48, fallback="A", color="#ff2200")
                badge.resize(48, 48)
                badge.show()
                pump()
                fallback = badge.grab().toImage().pixelColor(24, 24)
                assert fallback.red() > 200 and fallback.blue() < 60, fallback.name()
                bridge = GachaArtBridge(PixelStore({"hero": source}))
                receiver = Receiver()
                bridge.subscribe("hero", "avatar", receiver.ready)
                assert wait_for(lambda: len(receiver.got) == 1)
                badge.bind(bridge, "hero", "avatar")
                pump()
                painted = badge.grab().toImage().pixelColor(24, 24)
                assert painted.blue() > 200 and painted.red() < 100, painted.name()
                badge.bind(None, "nobody", "avatar")
                badge._art_ready(None)
                pump()
                assert badge.grab().toImage().pixelColor(24, 24).blue() > 200
                bridge.close()
            """
        )

    def test_banner_focus_keeps_centre_opaque_at_sixty_five_percent(self):
        self._run_script(
            """
            with tempfile.TemporaryDirectory() as folder:
                wide = Path(folder) / "wide.png"
                png(wide, 400, 60, "#ff0000")
                frame = GachaPortraitFrame(width=240, height=80, banner=True, opacity=0.65)
                assert not frame.has_artwork()
                blank = QImage(240, 80, QImage.Format.Format_ARGB32_Premultiplied)
                blank.fill(Qt.GlobalColor.transparent)
                frame.render(blank)
                assert blank.pixelColor(120, 40).alpha() == 0

                frame.show()
                pump()
                frame.set_artwork(QPixmap(str(wide)), (50, 25, 900))
                assert frame.has_artwork()
                pump()
                image = frame.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                centre = image.pixelColor(120, 40)
                left = image.pixelColor(3, 40)
                right = image.pixelColor(236, 40)
                # Centre receives 0.65 opacity; both ends fade to clear.
                assert 130 <= centre.alpha() <= 190, centre.alpha()
                assert centre.red() > 200 and centre.green() < 30 and centre.blue() < 30, centre.name()
                assert left.alpha() < 20 and right.alpha() < 20, (left.alpha(), right.alpha())
                intermediate = image.pixelColor(45, 40)
                assert 0 < intermediate.alpha() < centre.alpha(), intermediate.alpha()

                frame.set_artwork(None, None)
                assert not frame.has_artwork()
                pump()
                cleared = frame.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                assert cleared.pixelColor(120, 40).alpha() == 0
            """
        )


if __name__ == "__main__":
    unittest.main()
