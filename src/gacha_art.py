"""Headless Silver artwork resolver with whitelisted, on-demand downloads.

The store is offline by default: it only reads the runtime catalog cache and
already cached artwork files. With ``allow_network=True`` it may fetch the
public catalog and single whitelisted artwork files into the runtime cache.
It never accepts caller-supplied URLs, never logs request details and never
raises transport or cache errors to its caller.
"""
from __future__ import annotations

import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from src.gacha_art_catalog import (
    ART_KINDS,
    CATALOG_MIRROR_URL,
    CATALOG_SCHEMA_VERSION,
    CATALOG_URL,
    CATALOG_URLS,
    Catalog,
    CatalogError,
    PortraitPlacement,
    SILVER_FALLBACK_FOCUS,
    SILVER_GAME,
    SILVER_ORIGIN,
    catalog_to_bytes,
    coerce_catalog,
    eligible_draw,
    find_character,
    framing,
    image_url,
    merge_catalogs,
    merge_focus,
    month_banner_draw,
    normalize_alias,
    parse_catalog_payload,
    parse_stored_catalog,
    portrait_placement,
    resolve_id,
    resource_name,
    resource_name_for_url,
    select_month_banner,
    valid_focus,
    valid_image_bytes,
)

CATALOG_TTL_SECONDS = 24 * 60 * 60
CATALOG_RETRY_SECONDS = 10 * 60
IMAGE_RETRY_SECONDS = 30
INDEX_LIMIT_BYTES = 512 * 1024
IMAGE_LIMIT_BYTES = 6 * 1024 * 1024
INDEX_TIMEOUT_SECONDS = 4.5
MIRROR_TIMEOUT_SECONDS = 8.0
IMAGE_TIMEOUT_SECONDS = 10.0
MAX_CATALOG_REDIRECTS = 4

_USER_AGENT = "ok-spa-gacha-art/1"
_IMAGE_CONTENT_TYPES = frozenset({"image/webp", "application/octet-stream", "binary/octet-stream"})
_CATALOG_CONTENT_TYPES = frozenset({"application/json", "text/plain", "application/octet-stream"})
_CATALOG_REDIRECT_HOSTS = frozenset(
    {
        "raw.githubusercontent.com",
        "cdn.jsdelivr.net",
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


class ArtError(RuntimeError):
    """A generic, detail-free artwork transport/format failure."""


@dataclass(frozen=True)
class ArtAsset:
    """A resolved artwork reference.

    ``kind`` is the artwork that was actually resolved: ``"avatar"`` or
    ``"portrait"``. A ``"banner"`` request reports which of the two won the
    fallback chain, so renderers can frame it accordingly.
    """

    path: str | None
    kind: str
    fallback: bool = False
    focus: tuple | None = None


class _Job:
    __slots__ = ("future", "generation")

    def __init__(self, future, generation: int):
        self.future = future
        self.generation = generation


def _weapon_focus(configured) -> tuple:
    """Validate a weapon framing value, falling back to the weapon default."""
    return framing(configured, weapon_fallback=True)


def default_cache_root() -> Path:
    """Runtime cache root (ignored by git): ``<app>/cache/gacha-art``."""
    return Path(__file__).resolve().parent.parent / "cache" / "gacha-art"


def _classify_allowed_url(url) -> str | None:
    if not isinstance(url, str) or not url:
        return None
    if url == CATALOG_URL or url == CATALOG_MIRROR_URL:
        return "catalog"
    if resource_name_for_url(url) is not None:
        return "image"
    return None


def _redirect_target_allowed(target: str) -> bool:
    try:
        parts = urlsplit(target)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return False
    if port not in (None, 443):
        return False
    return (parts.hostname or "").lower() in _CATALOG_REDIRECT_HOSTS


def _header(headers, name: str):
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if callable(getter):
        try:
            value = getter(name)
            if value is not None:
                return value
        except Exception:
            pass
    items = getattr(headers, "items", None)
    if callable(items):
        try:
            for key, value in items():
                if str(key).lower() == name.lower():
                    return value
        except Exception:
            pass
    return None


def _close_response(response) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ArtHttpFetcher:
    """Bounded HTTPS fetcher for the whitelisted catalog and artwork URLs.

    ``opener`` is injectable for offline tests; it receives
    ``(urllib.request.Request, timeout=...)`` and returns a response object
    with ``status``/``getcode()``, ``headers`` and ``read(n)``. Redirects are
    handled here, never by the opener.
    """

    def __init__(self, opener=None, max_redirects: int = MAX_CATALOG_REDIRECTS):
        if opener is None:
            opener = urllib.request.build_opener(_NoRedirect()).open
            self._opener = lambda request, timeout: opener(request, timeout=timeout)
        else:
            self._opener = opener
        self._max_redirects = max(0, int(max_redirects))

    def __call__(self, url, limit: int = INDEX_LIMIT_BYTES, timeout: float = IMAGE_TIMEOUT_SECONDS) -> bytes:
        return self.fetch(url, limit=limit, timeout=timeout)

    def fetch(self, url, *, limit: int, timeout: float) -> bytes:
        kind = _classify_allowed_url(url)
        if kind is None:
            raise ArtError("artwork url is not allowed")
        current = url
        redirects = 0
        while True:
            accept = (
                "image/webp,application/octet-stream;q=0.5"
                if kind == "image"
                else "application/json,text/plain;q=0.9,*/*;q=0.1"
            )
            request = urllib.request.Request(
                current, headers={"User-Agent": _USER_AGENT, "Accept": accept}, method="GET"
            )
            try:
                response = self._opener(request, timeout=timeout)
            except urllib.error.HTTPError as exc:
                response = exc
            except Exception:
                raise ArtError("artwork request failed") from None
            try:
                status = getattr(response, "status", None)
                if status is None:
                    getcode = getattr(response, "getcode", None)
                    status = getcode() if callable(getcode) else None
                if isinstance(status, bool) or not isinstance(status, int):
                    raise ArtError("artwork response is invalid")
                headers = getattr(response, "headers", None)
                if status in _REDIRECT_STATUSES:
                    location = _header(headers, "Location")
                    if kind != "catalog" or not isinstance(location, str) or not location.strip():
                        raise ArtError("artwork redirect is not allowed")
                    redirects += 1
                    if redirects > self._max_redirects:
                        raise ArtError("too many artwork redirects")
                    try:
                        current = urljoin(current, location.strip())
                    except ValueError:
                        raise ArtError("artwork redirect is not allowed") from None
                    if not _redirect_target_allowed(current):
                        raise ArtError("artwork redirect is not allowed")
                    continue
                if status != 200:
                    raise ArtError("artwork request was rejected")
                mime_raw = _header(headers, "Content-Type")
                mime = str(mime_raw or "").split(";", 1)[0].strip().lower()
                allowed = _IMAGE_CONTENT_TYPES if kind == "image" else _CATALOG_CONTENT_TYPES
                if mime not in allowed:
                    raise ArtError("artwork content type is not allowed")
                encoding = _header(headers, "Content-Encoding")
                if encoding is not None and str(encoding).strip().lower() not in ("", "identity"):
                    raise ArtError("artwork content encoding is not allowed")
                declared = _header(headers, "Content-Length")
                if declared is not None:
                    try:
                        declared_len = int(str(declared).strip())
                    except (TypeError, ValueError):
                        raise ArtError("artwork size is invalid") from None
                    if declared_len < 0 or declared_len > limit:
                        raise ArtError("artwork is too large")
                chunks = []
                total = 0
                while True:
                    remaining = limit + 1 - total
                    try:
                        chunk = response.read(min(65536, remaining))
                    except Exception:
                        raise ArtError("artwork read failed") from None
                    if not chunk:
                        break
                    if not isinstance(chunk, (bytes, bytearray, memoryview)):
                        raise ArtError("artwork response is invalid")
                    total += len(chunk)
                    if total > limit:
                        raise ArtError("artwork is too large")
                    chunks.append(bytes(chunk))
                if total == 0:
                    raise ArtError("artwork response is empty")
                return b"".join(chunks)
            finally:
                _close_response(response)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


class GachaArtStore:
    """Resolve names to cached artwork, fetching only when explicitly enabled.

    All public resolve/refresh entry points are failure-isolated. The store is
    safe to call from UI worker threads; the Qt bridge (if any) lives outside
    this module.
    """

    def __init__(
        self,
        cache_root: Path | str | None = None,
        *,
        game: str = SILVER_GAME,
        seed_catalog=None,
        fetcher=None,
        clock=time.time,
        allow_network: bool = False,
        max_parallel: int = 4,
    ):
        if game != SILVER_GAME:
            raise ValueError("unsupported artwork game")
        if isinstance(max_parallel, bool) or not isinstance(max_parallel, int) or max_parallel < 1:
            raise ValueError("max_parallel must be a positive integer")
        self.game = game
        self.cache_root = Path(cache_root) if cache_root is not None else default_cache_root()
        self.game_dir = self.cache_root / game
        self.catalog_file = self.game_dir / f"{game}.json"
        self.allow_network = bool(allow_network)
        self._fetcher = fetcher if fetcher is not None else ArtHttpFetcher()
        self._clock = clock
        self._seed = coerce_catalog(seed_catalog) if seed_catalog is not None else None
        self._lock = threading.RLock()
        self._closed = False
        self._generation = 0
        self._catalog = Catalog()
        self._catalog_loaded = False
        self._catalog_retry_at = 0.0
        self._catalog_job: _Job | None = None
        self._image_retry: dict[str, float] = {}
        self._image_jobs: dict[str, _Job] = {}
        self._executor = ThreadPoolExecutor(max_workers=max_parallel, thread_name_prefix="gacha-art")

    # -- catalog ---------------------------------------------------------
    def _now(self) -> float:
        return float(self._clock())

    @classmethod
    def default_cache_root(cls) -> Path:
        """Default ignored runtime cache directory for a new store."""
        return default_cache_root()

    @staticmethod
    def _read_disk_catalog_file(catalog_file: Path) -> Catalog | None:
        try:
            if catalog_file.stat().st_size > 4 * INDEX_LIMIT_BYTES:
                return None
            raw = catalog_file.read_bytes()
        except OSError:
            return None
        try:
            return parse_stored_catalog(raw)
        except CatalogError:
            return None

    def _read_disk_catalog(self) -> Catalog | None:
        return self._read_disk_catalog_file(self.catalog_file)

    def load_catalog_from_disk(self) -> Catalog:
        """Reload the local snapshot: valid disk cache over the seed, else the seed, else empty.

        Never raises and never touches the network.
        """
        with self._lock:
            self._catalog_loaded = False
            self._ensure_catalog_loaded_locked()
            return self._catalog

    def _overlay_seed(self, disk: Catalog) -> Catalog:
        seed = self._seed
        if seed is None:
            return disk
        return Catalog(
            items={**seed.items, **disk.items},
            weapons={**seed.weapons, **disk.weapons},
            labels={**seed.labels, **disk.labels},
            focus=merge_focus(seed.focus, disk.focus),
            pack=disk.pack if disk.pack is not None else seed.pack,
            updated_at=disk.updated_at,
        )

    def _ensure_catalog_loaded_locked(self) -> None:
        if self._catalog_loaded:
            return
        disk = self._read_disk_catalog()
        if disk is not None:
            self._catalog = self._overlay_seed(disk)
        elif self._seed is not None:
            self._catalog = self._seed
        else:
            self._catalog = Catalog()
        self._catalog_loaded = True

    def catalog(self) -> Catalog:
        """Return the current catalog snapshot (disk-first, then optional seed)."""
        with self._lock:
            self._ensure_catalog_loaded_locked()
            return self._catalog

    def lookup_id(self, name) -> str | None:
        try:
            return resolve_id(self.catalog(), self.game, name)
        except Exception:
            return None

    def refresh_catalog(self, *, force: bool = False) -> Catalog:
        """Refresh the catalog when stale/forced; never raises.

        Returns the current snapshot: the refreshed/merged catalog on success,
        otherwise the previous catalog (or seed) unchanged.
        """
        try:
            self._refresh_catalog(force=force)
        except Exception:
            pass
        with self._lock:
            self._ensure_catalog_loaded_locked()
            return self._catalog

    def _catalog_backoff_active(self) -> bool:
        with self._lock:
            try:
                return self._now() < self._catalog_retry_at
            except Exception:
                return False

    def _submit_catalog_locked(self) -> _Job | None:
        generation = self._generation
        try:
            future = self._executor.submit(self._catalog_worker, generation)
        except RuntimeError:
            return None
        job = _Job(future, generation)
        self._catalog_job = job
        future.add_done_callback(lambda _done, job=job: self._forget_catalog_job(job))
        return job

    def _forget_catalog_job(self, job: _Job) -> None:
        with self._lock:
            if self._catalog_job is job:
                self._catalog_job = None

    def _refresh_catalog(self, *, force: bool) -> bool:
        with self._lock:
            if self._closed:
                return False
            self._ensure_catalog_loaded_locked()
            if not self.allow_network:
                return False
            job = self._catalog_job
            if job is not None and job.generation == self._generation and not job.future.done():
                future = job.future
            else:
                if not force:
                    now = self._now()
                    if now < self._catalog_retry_at:
                        return False
                    if self._catalog.updated_at > 0 and now - self._catalog.updated_at < CATALOG_TTL_SECONDS:
                        return False
                job = self._submit_catalog_locked()
                if job is None:
                    return False
                future = job.future
        try:
            return bool(future.result())
        except Exception:
            return False

    def _maybe_schedule_catalog_refresh(self) -> None:
        with self._lock:
            if self._closed or not self.allow_network:
                return
            self._ensure_catalog_loaded_locked()
            try:
                now = self._now()
            except Exception:
                return
            if now < self._catalog_retry_at:
                return
            job = self._catalog_job
            if job is not None and job.generation == self._generation and not job.future.done():
                return
            if self._catalog.updated_at > 0 and now - self._catalog.updated_at < CATALOG_TTL_SECONDS:
                return
            self._submit_catalog_locked()

    def _catalog_worker(self, generation: int) -> bool:
        try:
            incoming = None
            for url, timeout in zip(CATALOG_URLS, (INDEX_TIMEOUT_SECONDS, MIRROR_TIMEOUT_SECONDS)):
                with self._lock:
                    if self._closed or generation != self._generation:
                        return False
                try:
                    raw = self._fetcher(url, INDEX_LIMIT_BYTES, timeout)
                    incoming = parse_catalog_payload(raw)
                    break
                except Exception:
                    continue
            if incoming is None:
                raise CatalogError("catalog refresh failed")
            with self._lock:
                if self._closed or generation != self._generation:
                    return False
                merged = merge_catalogs(self._catalog, incoming, self._now())
                try:
                    _atomic_write_bytes(self.catalog_file, catalog_to_bytes(merged))
                except OSError:
                    pass
                self._catalog = merged
                self._catalog_retry_at = 0.0
                return True
        except Exception:
            with self._lock:
                if not self._closed and generation == self._generation:
                    try:
                        self._catalog_retry_at = self._now() + CATALOG_RETRY_SECONDS
                    except Exception:
                        pass
            return False

    # -- images ----------------------------------------------------------
    @staticmethod
    def _valid_cached_image(path: Path, url: str) -> bool:
        try:
            stat = path.stat()
            if stat.st_size <= 0 or stat.st_size > IMAGE_LIMIT_BYTES:
                return False
            with open(path, "rb") as handle:
                head = handle.read(12)
        except OSError:
            return False
        return valid_image_bytes(head, url)

    def _forget_image_job(self, name: str, job: _Job) -> None:
        with self._lock:
            if self._image_jobs.get(name) is job:
                del self._image_jobs[name]

    def _download_image_worker(self, url: str, path: Path, generation: int) -> bool:
        try:
            data = self._fetcher(url, IMAGE_LIMIT_BYTES, IMAGE_TIMEOUT_SECONDS)
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise ArtError("artwork response is invalid")
            if len(data) > IMAGE_LIMIT_BYTES:
                raise ArtError("artwork is too large")
            if not valid_image_bytes(data, url):
                raise ArtError("artwork format is not supported")
            with self._lock:
                if self._closed or generation != self._generation:
                    return False
                _atomic_write_bytes(path, bytes(data))
            return True
        except Exception:
            with self._lock:
                if not self._closed and generation == self._generation:
                    try:
                        self._image_retry[url] = self._now() + IMAGE_RETRY_SECONDS
                    except Exception:
                        pass
            return False

    def _local_image(self, item_id: str, kind: str, *, online: bool) -> Path | None:
        url = image_url(self.game, item_id, kind)
        name = resource_name(self.game, item_id, kind)
        if url is None or name is None:
            return None
        path = self.game_dir / name
        if self._valid_cached_image(path, url):
            return path
        if not (online and self.allow_network):
            return None
        with self._lock:
            if self._closed:
                return None
            if self._valid_cached_image(path, url):
                return path
            try:
                now = self._now()
            except Exception:
                return None
            if now < self._image_retry.get(url, 0.0):
                return None
            job = self._image_jobs.get(name)
            if job is not None and job.generation == self._generation and not job.future.done():
                future = job.future
            else:
                generation = self._generation
                try:
                    future = self._executor.submit(self._download_image_worker, url, path, generation)
                except RuntimeError:
                    return None
                job = _Job(future, generation)
                self._image_jobs[name] = job
                future.add_done_callback(lambda _done, name=name, job=job: self._forget_image_job(name, job))
        try:
            ok = bool(future.result())
        except Exception:
            ok = False
        if not ok or not self._valid_cached_image(path, url):
            return None
        return path

    # -- resolution ------------------------------------------------------
    def _resolve_asset(self, item_id: str, kind: str, *, online: bool) -> ArtAsset | None:
        if kind in ("avatar", "portrait"):
            path = self._local_image(item_id, kind, online=online)
            if path is None:
                return None
            return ArtAsset(path=str(path), kind=kind, fallback=False, focus=None)
        focus_map = self.catalog().focus
        weapon = item_id.startswith("w_")
        if weapon:
            path = self._local_image(item_id, "portrait", online=online)
            if path is not None:
                return ArtAsset(str(path), "portrait", False, _weapon_focus(focus_map.get("p_" + item_id)))
        else:
            path = self._local_image(item_id, "portrait", online=online)
            if path is not None:
                return ArtAsset(str(path), "portrait", False, framing(focus_map.get("p_" + item_id), True))
        path = self._local_image(item_id, "avatar", online=online)
        if path is None:
            return None
        if weapon:
            return ArtAsset(str(path), "avatar", True, _weapon_focus(focus_map.get(item_id)))
        return ArtAsset(str(path), "avatar", True, framing(focus_map.get(item_id)))

    def _resolve(self, name, kind, *, online: bool) -> ArtAsset | None:
        if kind not in ART_KINDS or not isinstance(name, str):
            return None
        if len(name) > 80:
            return None
        trimmed = name.strip()
        if not trimmed:
            return None
        with self._lock:
            if self._closed:
                return None
            self._ensure_catalog_loaded_locked()
            catalog = self._catalog
            network = online and self.allow_network
        item_id = resolve_id(catalog, self.game, trimmed)
        if network:
            if item_id:
                # Known names are answered immediately; only a stale index is
                # refreshed in the background so cached art never waits on I/O.
                self._maybe_schedule_catalog_refresh()
            elif not self._catalog_backoff_active():
                # Unknown names only block on a refresh when the index is stale
                # (a fresh index or an active retry backoff returns "not found").
                self._refresh_catalog(force=False)
                catalog = self.catalog()
                item_id = resolve_id(catalog, self.game, trimmed)
                if item_id:
                    self._maybe_schedule_catalog_refresh()
        if not item_id:
            return None
        return self._resolve_asset(item_id, kind, online=network)

    def resolve(self, name, kind: str) -> ArtAsset | None:
        """Resolve artwork, using the network only when explicitly enabled."""
        try:
            return self._resolve(name, kind, online=self.allow_network)
        except Exception:
            return None

    def resolve_cached(self, name, kind: str) -> ArtAsset | None:
        """Resolve artwork strictly from the local catalog and image cache."""
        try:
            return self._resolve(name, kind, online=False)
        except Exception:
            return None

    # -- lifecycle -------------------------------------------------------
    def invalidate(self) -> None:
        """Drop in-memory state; in-flight results from before this call are discarded."""
        with self._lock:
            if self._closed:
                return
            self._generation += 1
            self._image_retry.clear()
            self._image_jobs.clear()
            self._catalog_job = None
            self._catalog_retry_at = 0.0
            self._catalog_loaded = False

    def close(self) -> None:
        """Stop accepting work and make all in-flight results stale."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._generation += 1
            self._image_jobs.clear()
            self._catalog_job = None
            executor = self._executor
        try:
            executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


__all__ = [
    "ART_KINDS",
    "ArtAsset",
    "ArtError",
    "ArtHttpFetcher",
    "CATALOG_MIRROR_URL",
    "CATALOG_RETRY_SECONDS",
    "CATALOG_SCHEMA_VERSION",
    "CATALOG_TTL_SECONDS",
    "CATALOG_URL",
    "CATALOG_URLS",
    "Catalog",
    "CatalogError",
    "GachaArtStore",
    "IMAGE_LIMIT_BYTES",
    "IMAGE_RETRY_SECONDS",
    "IMAGE_TIMEOUT_SECONDS",
    "INDEX_LIMIT_BYTES",
    "INDEX_TIMEOUT_SECONDS",
    "MAX_CATALOG_REDIRECTS",
    "MIRROR_TIMEOUT_SECONDS",
    "PortraitPlacement",
    "SILVER_FALLBACK_FOCUS",
    "SILVER_GAME",
    "SILVER_ORIGIN",
    "catalog_to_bytes",
    "coerce_catalog",
    "default_cache_root",
    "eligible_draw",
    "find_character",
    "framing",
    "image_url",
    "merge_catalogs",
    "merge_focus",
    "month_banner_draw",
    "normalize_alias",
    "parse_catalog_payload",
    "parse_stored_catalog",
    "portrait_placement",
    "resolve_id",
    "resource_name",
    "resource_name_for_url",
    "select_month_banner",
    "valid_focus",
    "valid_image_bytes",
]
