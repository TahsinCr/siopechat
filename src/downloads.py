"""Frontend-independent streaming downloads with bounded concurrency and atomic files."""

import ipaddress
import mimetypes
import os
import re
import socket
import tempfile
import threading
import time
import uuid
from email.message import Message
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from urllib.parse import unquote as decode_id

from curl_cffi.requests.exceptions import RequestException
from webaiprovider.transport.downloader import NativeDownloadClient, _shares_cookie_scope

from utils.async_work import blocking
from utils.paths import downloads_dir


class Downloads:
    def __init__(
        self,
        settings,
        root,
        accounts,
        client_factory=NativeDownloadClient,
        *,
        resolver=socket.getaddrinfo,
        default_directory=None,
    ):
        self.settings, self.root, self.accounts = settings, Path(root), accounts
        self.default_directory = (
            Path(default_directory) if default_directory is not None else downloads_dir(self.root)
        )
        self.client_factory = client_factory
        self.resolver = resolver
        self._gate = threading.BoundedSemaphore(2)
        self._lock = threading.Lock()
        self._active = set()
        self._history_lock = threading.RLock()
        self._store_lock = threading.RLock()
        self._records = {}
        self._running = set()
        self._dirty_records = set()
        self._history_archive = None
        self.revision = 0
        self.model_revision = 0
        self.history_available = False

    def _history(self):
        # Called under the storage lock, never under the render snapshot lock.
        archive = self.accounts.archive() if hasattr(self.accounts, "archive") else None
        self.history_available = archive is not None
        if archive is not None and archive is not self._history_archive:
            rows = archive.downloads.list()
            if not isinstance(rows, list):
                return None
            changed_model = False
            with self._history_lock:
                disk_ids = set()
                for row in rows:
                    identity = row["id"]
                    disk_ids.add(identity)
                    row["_revision"] = int(row.get("_revision", 0))
                    if row["state"] in ("preparing", "downloading"):
                        row.update(
                            state="interrupted",
                            error="",
                            updated=max(time.time(), float(row.get("updated", 0)) + 0.000001),
                            _revision=row["_revision"] + 1,
                        )
                        self._dirty_records.add(identity)
                        changed_model = True
                    current = self._records.get(identity)
                    if current is None:
                        self._records[identity] = row
                        changed_model = True
                    elif identity in self._dirty_records:
                        if int(row["_revision"]) >= int(current.get("_revision", 0)):
                            changed_model |= self._record_model_changed(current, row)
                            self._records[identity] = row
                            self._dirty_records.discard(identity)
                    else:
                        changed_model |= self._record_model_changed(current, row)
                        self._records[identity] = row
                for identity in tuple(self._records):
                    if identity not in disk_ids and identity not in self._dirty_records:
                        del self._records[identity]
                        self._running.discard(identity)
                        changed_model = True
                snapshots = [
                    dict(self._records[identity])
                    for identity in self._dirty_records
                    if identity in self._records
                ]
                if changed_model or rows:
                    self.revision += 1
                    self.model_revision += int(changed_model)
            stale = self._write_history(archive, snapshots)
            self._finish_history_write(snapshots, stale)
            self._history_archive = archive
        return archive

    @staticmethod
    def _record_model_changed(before, after):
        fields = ("state", "name", "title", "account", "created", "chat_deleted")
        if any(before.get(field) != after.get(field) for field in fields):
            return True
        return before.get("state") not in ("preparing", "downloading") and before.get(
            "size"
        ) != after.get("size")

    @staticmethod
    def _write_history(archive, rows):
        if not rows:
            return {}
        return archive.downloads.put_many(rows) or {}

    def _finish_history_write(self, written, stale):
        stale = stale or {}
        with self._history_lock:
            for row in written:
                identity = row["id"]
                current = self._records.get(identity)
                stored = stale.get(identity)
                if stored is not None:
                    if current and int(stored.get("_revision", 0)) >= int(
                        current.get("_revision", 0)
                    ):
                        if self._record_model_changed(current, stored):
                            self.model_revision += 1
                        self._records[identity] = stored
                        self.revision += 1
                    self._dirty_records.discard(identity)
                elif current and int(current.get("_revision", 0)) == int(row.get("_revision", 0)):
                    self._dirty_records.discard(identity)

    def snapshot(self):
        """Memory-only read for frontend rendering; refresh performs disk work."""
        return self.snapshot_state()[1]

    def snapshot_state(self):
        with self._history_lock:
            return self.revision, [dict(row) for row in self._records.values()]

    def active_snapshot(self):
        with self._history_lock:
            return [dict(self._records[key]) for key in self._running if key in self._records]

    def _update(self, identity, *, persist=False, **values):
        with self._history_lock:
            row = self._records.get(identity)
            if row is None:
                return
            before = dict(row)
            row.update(values)
            row.update(
                updated=max(time.time(), float(before.get("updated", 0)) + 0.000001),
                _revision=int(before.get("_revision", 0)) + 1,
            )
            self._dirty_records.add(identity)
            if row["state"] in ("preparing", "downloading"):
                self._running.add(identity)
            else:
                self._running.discard(identity)
            self.revision += 1
            if self._record_model_changed(before, row):
                self.model_revision += 1
        if persist:
            try:
                with self._store_lock:
                    archive = self._history()
                    with self._history_lock:
                        row = dict(self._records[identity]) if identity in self._records else None
                    if archive and row:
                        row.pop("history_warning", None)
                        stale = self._write_history(archive, [row])
                        self._finish_history_write([row], stale)
                        with self._history_lock:
                            if identity in self._records and identity not in stale:
                                self._records[identity].pop("history_warning", None)
            except (OSError, LookupError):
                with self._history_lock:
                    if identity in self._records:
                        self._records[identity]["history_warning"] = True

    def refresh(self):
        """Reconcile files and known remote deletions without network requests."""
        with self._store_lock:
            archive = self._history()
            deleted = archive.repository.tombstones() if archive else set()
        files_by_directory = {}
        for row in self.snapshot():
            values = {}
            if row["state"] in ("completed", "deleted") and row.get("path"):
                path = Path(row["path"])
                if path.parent not in files_by_directory:
                    files_by_directory[path.parent] = self._file_names(path.parent)
                exists = path.name in files_by_directory[path.parent]
                values["state"] = "completed" if exists else "deleted"
            conversation = row.get("conversation_id") or ""
            remote = decode_id(conversation.removeprefix("@" + row["account"] + "/"))
            values["chat_deleted"] = (row["account"], "conversation", remote) in deleted
            if row.get("history_warning") or any(
                row.get(key) != value for key, value in values.items()
            ):
                self._update(row["id"], persist=True, **values)
        return self.snapshot()

    @staticmethod
    def _file_names(directory):
        """Read each download directory once instead of statting every history path."""
        try:
            with os.scandir(directory) as entries:
                names = set()
                for entry in entries:
                    try:
                        if entry.is_file():
                            names.add(entry.name)
                    except OSError:
                        continue
                return names
        except OSError:
            return set()

    def remove(self, identity, *, delete_file=False):
        with self._store_lock:
            archive = self._history()
            with self._history_lock:
                row = dict(self._records[identity])
            if row["state"] in ("preparing", "downloading"):
                raise ValueError("İndirme sürerken kayıt silinemez")
            if delete_file:
                if row.get("path"):
                    source_path = Path(row["path"])
                    base_dir = self.directory().resolve()
                    target_parent = source_path.parent.resolve()
                    if source_path.name not in {"", ".", ".."} and (
                        target_parent == base_dir or base_dir in target_parent.parents
                    ):
                        target_path = target_parent / source_path.name
                        target_path.unlink(missing_ok=True)
                self._update(identity, persist=True, state="deleted")
                return
            if archive:
                archive.downloads.remove(identity)
            with self._history_lock:
                del self._records[identity]
                self._dirty_records.discard(identity)
                self.revision += 1
                self.model_revision += 1

    def directory(self):
        value = self.settings.snapshot()["application"].get("download_directory", "downloads")
        if os.environ.get("SIOPECHAT_DOWNLOADS_DIR"):
            return downloads_dir(self.root)
        if not value or value == "downloads":
            return self.default_directory
        path = Path(value).expanduser()
        return (path if path.is_absolute() else self.root / path).resolve()

    async def fetch(
        self,
        key,
        url,
        conversation_id=None,
        message_id=None,
        progress=None,
        *,
        title="",
        force_download=False,
        filename=None,
    ):
        identity = (key, conversation_id, url)
        with self._lock:
            if identity in self._active:
                raise ValueError("Bu dosya zaten indiriliyor")
            if not self._gate.acquire(blocking=False):
                raise ValueError("İki indirme sürüyor; tamamlanınca yeniden deneyin")
            self._active.add(identity)
        record_id = uuid.uuid4().hex
        report = self._progress_callback(record_id, progress)

        try:
            await blocking(self._create_record, record_id, key, conversation_id, title)
            source = await self.accounts.resolve_download(key, url, conversation_id, message_id)
            if force_download:
                from dataclasses import replace

                source = replace(source, force_download=True, filename=source.filename or filename)
            try:
                return await blocking(self._fetch_and_record, source, report, record_id)
            except RequestException:
                raise ValueError(
                    "Dosya aktarımı kesildi; bağlantıyı kontrol edip yeniden deneyin"
                ) from None
            except ValueError as error:
                if str(error).startswith("File transfer was interrupted"):
                    raise ValueError(
                        "Dosya aktarımı kesildi; bağlantıyı kontrol edip yeniden deneyin"
                    ) from None
                raise
        except BaseException:
            if self._records.get(record_id, {}).get("state") in ("preparing", "downloading"):
                await blocking(
                    self._update, record_id, persist=True, state="failed", error="download_failed"
                )
            raise
        finally:
            with self._lock:
                self._active.discard(identity)
            self._gate.release()

    def _fetch_and_record(self, source, progress, record_id):
        result = self._fetch(source, progress)
        if result["kind"] == "file":
            self._update(
                record_id,
                persist=True,
                state="completed",
                path=result["path"],
                name=Path(result["path"]).name,
                size=result["size"],
                total=result["size"],
            )
        else:
            self.remove_page(record_id)
        return result

    def save_export(self, key, conversation_id, title, filename, chunks):
        """Atomically save generated conversation content through download history."""
        if not self._gate.acquire(blocking=False):
            raise ValueError("İki indirme sürüyor; tamamlanınca yeniden deneyin")
        record_id = uuid.uuid4().hex
        try:
            self._create_record(record_id, key, conversation_id, title)
            report = self._progress_callback(record_id)
            result = self._save_chunks(chunks, filename, report)
            self._update(
                record_id,
                persist=True,
                state="completed",
                path=result["path"],
                name=result["name"],
                size=result["size"],
                total=result["size"],
            )
            return result
        except Exception:
            if record_id in self._records:
                self._update(record_id, persist=True, state="failed", error="download_failed")
            raise
        finally:
            self._gate.release()

    def _create_record(self, record_id, key, conversation_id, title):
        try:
            with self._store_lock:
                self._history()
        except (OSError, LookupError):
            pass  # A disabled/unavailable archive cannot stop file delivery.
        now = time.time()
        with self._history_lock:
            self._records[record_id] = dict(
                id=record_id,
                account=key,
                conversation_id=conversation_id,
                title=title,
                created=now,
                updated=now,
                state="preparing",
                name="",
                path=None,
                size=0,
                total=None,
                chat_deleted=False,
                error="",
                _revision=0,
            )
            self._dirty_records.add(record_id)
            self.revision += 1
            self.model_revision += 1
        self._update(record_id, persist=True)

    def _progress_callback(self, record_id, callback=None):
        last_saved = 0.0

        def report(name, size, total):
            nonlocal last_saved
            now = time.monotonic()
            persist = now - last_saved >= 1
            if persist:
                last_saved = now
            self._update(
                record_id,
                persist=persist,
                state="downloading",
                name=name,
                size=size,
                total=total,
            )
            if callback:
                callback(name, size, total)

        return report

    def remove_page(self, identity):
        with self._store_lock:
            try:
                archive = self._history()
                if archive:
                    archive.downloads.remove(identity)
            except (OSError, LookupError):
                pass
            with self._history_lock:
                self._records.pop(identity, None)
                self._running.discard(identity)
                self._dirty_records.discard(identity)
                self.revision += 1
                self.model_revision += 1

    @staticmethod
    def _web_url(url):
        parsed = urlsplit(url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or any(ord(c) < 32 or ord(c) == 127 for c in url)
        ):
            raise ValueError("Dosya bağlantısı geçersiz veya desteklenmiyor")
        return parsed

    def _address(self, origin):
        allow_private = self.settings.snapshot()["application"].get("download_allow_private", False)
        port = origin.port or (443 if origin.scheme == "https" else 80)
        try:
            addresses = {
                row[4][0] for row in self.resolver(origin.hostname, port, type=socket.SOCK_STREAM)
            }
            if not addresses or (
                not allow_private
                and any(not ipaddress.ip_address(value).is_global for value in addresses)
            ):
                raise ValueError("Yerel veya özel ağ dosya hedeflerine izin verilmiyor")
        except (OSError, ValueError) as error:
            raise ValueError(
                "Dosya hedefi çözümlenemedi veya ağ politikası tarafından engellendi"
            ) from error
        return sorted(addresses)[0]

    def _fetch(self, source, progress):
        url, headers = source.url, dict(source.headers)
        allow_private = self.settings.snapshot()["application"].get("download_allow_private", False)
        factory = source.client_factory or self.client_factory
        is_native = isinstance(factory, type) and issubclass(factory, NativeDownloadClient)
        client_scope = (
            factory(trust_env=False, allow_private=allow_private)
            if is_native
            else factory(trust_env=False)
        )
        with client_scope as client:
            for _ in range(6):
                origin = self._web_url(url)
                if self.resolver is not socket.getaddrinfo or not isinstance(
                    client, NativeDownloadClient
                ):
                    self._address(origin)
                cookies = getattr(client, "cookies", None)
                if cookies is not None:
                    cookies.clear()  # Only the explicit, origin-scoped source headers carry auth.
                stream_options = (
                    {"allow_private": allow_private}
                    if isinstance(client, NativeDownloadClient)
                    else {}
                )
                with client.stream("GET", url, headers=headers, **stream_options) as response:
                    media_type = (
                        response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    )
                    if response.status_code in (301, 302, 303, 307, 308):
                        target = urljoin(url, response.headers.get("location", ""))
                        if not response.headers.get("location"):
                            raise ValueError("Dosya yönlendirmesi geçersiz")
                        next_origin = self._web_url(target)
                        if origin.scheme == "https" and next_origin.scheme != "https":
                            raise ValueError("HTTPS dosyası HTTP bağlantısına yönlendirilemez")
                        if not (
                            next_origin.scheme == origin.scheme
                            and (
                                next_origin.netloc == origin.netloc
                                or _shares_cookie_scope(
                                    origin.hostname or "", next_origin.hostname or ""
                                )
                            )
                        ):
                            headers = {}  # Never forward account credentials to another origin.
                        url = target
                        continue
                    if (
                        response.status_code in (401, 403)
                        and not source.force_download
                        and not source.filename
                        and media_type in ("text/html", "application/xhtml+xml")
                    ):
                        return {"kind": "page", "url": url}
                    if response.status_code == 206:
                        # No Range was requested: some providers use 206 while generating media.
                        raise ValueError("Dosya henüz hazır değil; biraz sonra yeniden deneyin")
                    if response.status_code >= 400:
                        raise ValueError("Dosya alınamadı (HTTP {0})".format(response.status_code))
                    disposition = Message()
                    disposition["content-disposition"] = response.headers.get(
                        "content-disposition", ""
                    )
                    filename = disposition.get_filename() or source.filename
                    detected_type = media_type or mimetypes.guess_type(origin.path)[0]
                    is_file = (
                        source.force_download
                        or filename
                        or disposition.get_content_disposition() == "attachment"
                        or (
                            detected_type
                            and detected_type
                            not in ("text/html", "application/xhtml+xml", "text/event-stream")
                        )
                    )
                    if not is_file:
                        return {"kind": "page", "url": url}
                    html_types = {"text/html", "application/xhtml+xml"}
                    if media_type in html_types and (
                        source.force_download
                        or source.filename
                        or disposition.get_content_disposition() == "attachment"
                    ):
                        expected_type = mimetypes.guess_type(source.filename or "")[0]
                        delivered_type = mimetypes.guess_type(filename or "")[0]
                        valid_html_attachment = (
                            disposition.get_content_disposition() == "attachment"
                            and delivered_type in html_types
                            and (expected_type is None or expected_type in html_types)
                        )
                        if valid_html_attachment:
                            filename = filename or source.filename
                        else:
                            raise ValueError(
                                "Beklenen dosya yerine HTML sayfası döndü; hesabı doğrulayın"
                            )
                    filename = filename or Path(unquote(origin.path)).name or "download"
                    if not Path(filename).suffix:
                        filename += mimetypes.guess_extension(media_type) or ""
                    return self._save(response, filename, progress)
        raise ValueError("Dosya çok fazla yönlendirildi")

    def _save(self, response, filename, progress):
        total = response.headers.get("content-length", "")
        total = int(total) if total.isdigit() else None
        if response.headers.get("content-encoding"):
            total = None  # Encoded Content-Length cannot measure decoded stream progress.
        return self._save_chunks(
            response.iter_bytes(256 * 1024),
            filename,
            progress,
            total=total,
            exact_total=total is not None and not response.headers.get("content-encoding"),
        )

    def _save_chunks(self, chunks, filename, progress, *, total=None, exact_total=False):
        directory = self.directory()
        directory.mkdir(parents=True, exist_ok=True)
        filename = (
            re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", str(filename)).strip(" .")[:180] or "download"
        )
        if filename.split(".")[0].upper() in {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            *("COM" + str(i) for i in range(1, 10)),
            *("LPT" + str(i) for i in range(1, 10)),
        }:
            filename = "_" + filename
        target = directory / filename
        for index in range(10000):
            candidate = (
                target
                if index == 0
                else target.with_name(f"{target.stem} ({index}){target.suffix}")
            )
            try:
                descriptor = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                continue
            os.close(descriptor)
            target = candidate
            break
        else:
            raise ValueError("İndirme dosya adı ayrılamadı")
        temporary, done = None, False
        try:
            size, last = 0, 0.0
            maximum = self.settings.snapshot()["application"].get(
                "download_max_bytes", 512 * 1024 * 1024
            )
            if total is not None and total > maximum:
                raise ValueError("Dosya indirme boyutu sınırını aşıyor")
            if progress:
                progress(target.name, 0, total)
            with tempfile.NamedTemporaryFile(
                dir=directory, prefix=".download-", suffix=".part", delete=False
            ) as output:
                temporary = Path(output.name)
                for chunk in chunks:
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8")
                    if not isinstance(chunk, bytes):
                        raise TypeError("download chunks must be bytes or text")
                    if size + len(chunk) > maximum:
                        raise ValueError("Dosya indirme boyutu sınırını aşıyor")
                    output.write(chunk)
                    size += len(chunk)
                    now = time.monotonic()
                    if progress and now - last >= 0.2:
                        progress(target.name, size, total)
                        last = now
                if exact_total and size != total:
                    raise ValueError("Dosya aktarımı tamamlanmadı")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, target)
            done = True
            return {"kind": "file", "path": str(target), "name": target.name, "size": size}
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
            if not done:
                target.unlink(missing_ok=True)
