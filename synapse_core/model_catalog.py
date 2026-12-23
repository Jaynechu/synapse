"""The model list cc itself reports, cached on disk and refreshed off-thread.

cc answers an `initialize` control request on its stream-json stdin with the
same list its own /model menu shows; no user message is sent. A daemon thread
asks again when the cached list ages out or the cc binary changes. Readers only
ever see the in-memory snapshot, so they never wait for cc.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from synapse_core import bridge_state_store
from synapse_core.config import ConfigView
from synapse_core.model_ids import display_name

logger = logging.getLogger(__name__)

_CACHE_NAME = "model_catalog.json"
_REQUEST_ID = "model-catalog"
_REQUEST = json.dumps({
    "type": "control_request",
    "request_id": _REQUEST_ID,
    "request": {"subtype": "initialize"},
})
_ARGS = (
    "-p",
    "--input-format", "stream-json",
    "--output-format", "stream-json",
    "--verbose",
    "--setting-sources", "",
    "--strict-mcp-config",
    "--tools", "",
)
_CANCEL_POLL_S = 0.2
_REAP_GRACE_S = 2.0


class CatalogError(Exception):
    """cc did not return a usable model list."""


@dataclass(frozen=True)
class CatalogModel:
    id: str
    name: str
    # Every token cc lists for this model ("default", "opus", the id itself).
    values: tuple[str, ...]


def parse_models(raw: object) -> tuple[CatalogModel, ...]:
    """cc's `models` array → one entry per resolved model, in cc's order.
    The "default" entry is labelled by role, so its name is not used."""
    if not isinstance(raw, list):
        return ()
    values: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        value = item.get("value")
        model_id = item.get("resolvedModel") or value
        if not (isinstance(value, str) and value and isinstance(model_id, str)):
            continue
        values.setdefault(model_id, []).append(value)
        name = item.get("displayName")
        if value != "default" and isinstance(name, str) and name.strip():
            names.setdefault(model_id, name.strip())
    return tuple(
        CatalogModel(mid, names.get(mid) or display_name(mid), tuple(vals))
        for mid, vals in values.items()
    )


def _pump(stdout: TextIO, lines: queue.Queue[str | None]) -> None:
    try:
        with stdout:
            for line in stdout:
                lines.put(line)
    except (OSError, ValueError) as e:
        logger.debug("model catalog stdout read ended: %s", e)
    finally:
        lines.put(None)


def _models_in(line: str) -> list | None:
    """The model array if `line` is the reply to our request, else None."""
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(event, dict) or event.get("type") != "control_response":
        return None
    response = event.get("response")
    if not isinstance(response, dict) or response.get("request_id") != _REQUEST_ID:
        return None
    body = response.get("response")
    models = body.get("models") if isinstance(body, dict) else None
    if not isinstance(models, list):
        raise CatalogError(f"reply carries no models (error={response.get('error')!r})")
    return models


def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _reap(proc: subprocess.Popen) -> None:
    _signal_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=_REAP_GRACE_S)
    except subprocess.TimeoutExpired:
        _signal_group(proc, signal.SIGKILL)
        proc.wait()
    try:
        proc.stdin.close()
    except OSError:
        pass


def query_models(cc_path: str, timeout_s: float, cancel: threading.Event) -> list:
    """Ask cc for its raw model list. Raises CatalogError; the child is always
    terminated and reaped before this returns."""
    try:
        proc = subprocess.Popen(
            [cc_path, *_ARGS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
    except OSError as e:
        raise CatalogError(f"spawn failed: {e}") from e
    try:
        lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(
            target=_pump, args=(proc.stdout, lines), name="model-catalog-reader", daemon=True,
        ).start()
        # stdin stays open until the reply is in; EOF would tell cc to exit.
        try:
            proc.stdin.write(_REQUEST + "\n")
            proc.stdin.flush()
        except OSError as e:
            raise CatalogError(f"request write failed: {e}") from e
        deadline = time.monotonic() + timeout_s
        while not cancel.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                raise CatalogError(f"no reply within {timeout_s:g}s")
            try:
                line = lines.get(timeout=min(left, _CANCEL_POLL_S))
            except queue.Empty:
                continue
            if line is None:
                raise CatalogError("cc exited before replying")
            models = _models_in(line)
            if models is not None:
                return models
        raise CatalogError("cancelled")
    finally:
        _reap(proc)


def _binary_stamp(cc_path: str) -> str:
    """Identity of the installed cc; changes when cc updates itself."""
    found = shutil.which(cc_path)
    if found is None:
        return ""
    real = os.path.realpath(found)
    try:
        return f"{real}:{os.stat(real).st_mtime_ns}"
    except OSError:
        return ""


class ModelCatalog:
    """Last known model list plus the thread that keeps it current."""

    def __init__(
        self,
        *,
        path: Path,
        cc_path: str,
        timeout_s: float,
        max_age_s: float,
        check_s: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path = Path(path)
        self._cc_path = cc_path
        self._timeout_s = timeout_s
        self._max_age_s = max_age_s
        self._check_s = check_s
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._models: tuple[CatalogModel, ...] = ()
        self._fetched_at = 0.0
        self._stamp = ""
        self._load()

    @classmethod
    def from_config(cls, cfg: ConfigView, state_dir: Path) -> ModelCatalog:
        return cls(
            path=state_dir / _CACHE_NAME,
            cc_path=cfg.cc_path,
            timeout_s=cfg.model_catalog_timeout_s,
            max_age_s=cfg.model_catalog_max_age_s,
            check_s=cfg.model_catalog_check_s,
        )

    def models(self) -> tuple[CatalogModel, ...]:
        return self._models

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="model-catalog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2 * _REAP_GRACE_S)

    def is_stale(self) -> bool:
        age = self._clock() - self._fetched_at
        return (
            not self._models
            or not 0 <= age < self._max_age_s
            or _binary_stamp(self._cc_path) != self._stamp
        )

    def refresh(self) -> bool:
        """Query cc and replace the saved list. On failure the old one stays."""
        stamp = _binary_stamp(self._cc_path)
        try:
            raw = query_models(self._cc_path, self._timeout_s, self._stop)
        except CatalogError as e:
            if not self._stop.is_set():
                logger.warning("model catalog refresh failed (%s); keeping last list", e)
            return False
        models = parse_models(raw)
        if not models:
            logger.warning("model catalog refresh returned no models; keeping last list")
            return False
        self._models, self._fetched_at, self._stamp = models, self._clock(), stamp
        self._save(raw)
        return True

    def _run(self) -> None:
        delay = self._check_s
        while not self._stop.is_set():
            try:
                ok = not self.is_stale() or self.refresh()
            except Exception:
                logger.exception("model catalog refresh crashed")
                ok = False
            # Repeated failures back off instead of respawning cc every check.
            delay = self._check_s if ok else min(delay * 2, self._max_age_s)
            self._stop.wait(delay)

    def _load(self) -> None:
        if not self._path.is_file():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            models = parse_models(data["models"])
            fetched_at, stamp = float(data["fetched_at"]), str(data["cc"])
        except (OSError, ValueError, TypeError, KeyError) as e:
            logger.warning("model catalog cache unreadable (%s); ignoring", e)
            return
        self._models, self._fetched_at, self._stamp = models, fetched_at, stamp

    def _save(self, raw: list) -> None:
        body = json.dumps(
            {"cc": self._stamp, "fetched_at": self._fetched_at, "models": raw},
            ensure_ascii=False,
        )
        try:
            bridge_state_store._atomic_write(self._path, body)
        except OSError as e:
            logger.warning("model catalog save failed (%s)", e)
