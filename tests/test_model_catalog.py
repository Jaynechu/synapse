"""cc's model list: parsing, the control request, caching and refresh.

Every process is a fake at the Popen boundary; no real claude is started.
"""

from __future__ import annotations

import io
import json
import signal
import subprocess
import threading
from pathlib import Path

import pytest

from synapse_core import bridge_state_store, model_catalog
from synapse_core.model_catalog import CatalogError, ModelCatalog, parse_models, query_models
from synapse_core.model_ids import display_name, family_version, normalize_model

RAW = [
    {"value": "default", "resolvedModel": "claude-opus-5-5", "displayName": "Default (recommended)"},
    {"value": "opus", "resolvedModel": "claude-opus-5-5", "displayName": "Opus 5.5"},
    {"value": "claude-opus-5-6", "displayName": "Opus 5.6"},
    {"value": "claude-haiku-4-5-20251001", "resolvedModel": "claude-haiku-4-5-20251001",
     "displayName": "Haiku 4.5"},
]


def _reply(models=RAW, request_id: str = "model-catalog") -> str:
    return json.dumps({
        "type": "control_response",
        "response": {"subtype": "success", "request_id": request_id,
                     "response": {"models": models}},
    }) + "\n"


class _BlockingStdout:
    """A pipe that stays silent until the process group is signalled."""

    def __init__(self, released: threading.Event) -> None:
        self._released = released

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        pass

    def __iter__(self):
        self._released.wait(5)
        return iter(())


class FakeProc:
    pid = 4242

    def __init__(self, stdout: str | None, ignores_term: bool = False) -> None:
        self.signals: list[int] = []
        self.released = threading.Event()
        self.stdin = io.StringIO()
        self.request = ""
        self.stdout = _BlockingStdout(self.released) if stdout is None else io.StringIO(stdout)
        self.reaped = False
        self._ignores_term = ignores_term

    def signal(self, sig: int) -> None:
        self.request = self.stdin.getvalue()
        self.signals.append(sig)
        self.released.set()

    def wait(self, timeout: float | None = None) -> int:
        if self._ignores_term and signal.SIGKILL not in self.signals:
            raise subprocess.TimeoutExpired("claude", timeout)
        self.reaped = True
        return 0


@pytest.fixture()
def spawn(monkeypatch: pytest.MonkeyPatch):
    """Queue fake processes; returns (queue, argv log)."""
    procs: list[FakeProc] = []
    calls: list[tuple[list[str], dict]] = []
    live: list[FakeProc] = []

    def popen(argv, **kwargs):
        calls.append((argv, kwargs))
        if not procs:
            raise OSError("no such binary")
        live.append(procs.pop(0))
        return live[-1]

    monkeypatch.setattr(model_catalog.subprocess, "Popen", popen)
    monkeypatch.setattr(model_catalog.os, "killpg", lambda _pid, sig: live[-1].signal(sig))
    monkeypatch.setattr(model_catalog, "_binary_stamp", lambda _cc: "v1")
    return procs, calls


def _catalog(tmp_path: Path, clock=lambda: 1000.0) -> ModelCatalog:
    return ModelCatalog(path=tmp_path / "models.json", cc_path="cc-bin", timeout_s=0.1,
                        max_age_s=100.0, check_s=1.0, clock=clock)


# ── ids ───────────────────────────────────────────────────────


def test_versions_compare_numerically_and_ignore_the_date() -> None:
    assert family_version("claude-opus-5-10") > family_version("claude-opus-5-9")
    assert family_version("claude-opus-5-1") > family_version("claude-opus-5")
    assert family_version("claude-haiku-4-5-20251001") == ("haiku", (4, 5))
    assert family_version("claude-3-5-sonnet-20241022") is None


def test_normalize_model_strips_only_the_legacy_suffix() -> None:
    assert normalize_model("claude-opus-5-5[1m]") == "claude-opus-5-5"
    assert normalize_model("opus[1M]") == "opus"
    assert normalize_model("claude-opus-5-5") == "claude-opus-5-5"
    assert normalize_model("") is None
    assert normalize_model(None) is None


@pytest.mark.parametrize(("model", "name"), [
    ("claude-opus-5", "Opus 5"),
    ("claude-opus-4-6", "Opus 4.6"),
    ("claude-haiku-4-5-20251001", "Haiku 4.5"),
    ("claude-future-9", "Future 9"),
    ("opus", "Opus"),
    ("gpt-5o-mini", "gpt-5o-mini"),
    ("claude-", "claude-"),
    (None, "?"),
    ("", "?"),
])
def test_display_name(model: str | None, name: str) -> None:
    assert display_name(model) == name


# ── parsing ───────────────────────────────────────────────────


def test_parse_merges_values_that_share_a_resolved_model() -> None:
    models = parse_models(RAW)
    assert [(m.id, m.name) for m in models] == [
        ("claude-opus-5-5", "Opus 5.5"),
        ("claude-opus-5-6", "Opus 5.6"),
        ("claude-haiku-4-5-20251001", "Haiku 4.5"),
    ]
    assert models[0].values == ("default", "opus")


def test_parse_skips_malformed_entries() -> None:
    assert parse_models("nope") == ()
    assert parse_models([None, {}, {"value": 7}, {"value": "claude-opus-5"}])[0].name == "Opus 5"


# ── query ─────────────────────────────────────────────────────


def test_query_sends_only_the_control_request_and_reaps(spawn) -> None:
    procs, calls = spawn
    proc = FakeProc("not json\n" + _reply([], "someone-else") + _reply())
    procs.append(proc)
    assert query_models("cc-bin", 1.0, threading.Event()) == RAW
    argv, kwargs = calls[0]
    assert argv[0] == "cc-bin"
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in argv
    assert kwargs["start_new_session"] is True
    sent = [json.loads(line) for line in proc.request.splitlines()]
    assert [(m["type"], m["request"]) for m in sent] == [
        ("control_request", {"subtype": "initialize"})
    ]
    assert proc.reaped and proc.signals == [signal.SIGTERM]


@pytest.mark.parametrize(("stdout", "message"), [
    (None, "no reply within"),
    ("", "exited before replying"),
    (_reply(None), "no models"),
])
def test_query_failures_still_reap_the_child(spawn, stdout, message: str) -> None:
    procs, _ = spawn
    proc = FakeProc(stdout)
    procs.append(proc)
    with pytest.raises(CatalogError, match=message):
        query_models("cc-bin", 0.05, threading.Event())
    assert proc.reaped


def test_child_ignoring_sigterm_is_killed(spawn) -> None:
    procs, _ = spawn
    proc = FakeProc(_reply(), ignores_term=True)
    procs.append(proc)
    query_models("cc-bin", 1.0, threading.Event())
    assert proc.signals == [signal.SIGTERM, signal.SIGKILL]
    assert proc.reaped


def test_missing_binary_is_a_catalog_error(spawn) -> None:
    with pytest.raises(CatalogError, match="spawn failed"):
        query_models("cc-bin", 1.0, threading.Event())


# ── cache ─────────────────────────────────────────────────────


def test_failed_refresh_keeps_the_saved_list(spawn, tmp_path: Path) -> None:
    procs, _ = spawn
    procs.extend([FakeProc(_reply()), FakeProc(None)])
    assert _catalog(tmp_path).refresh() is True

    reborn = _catalog(tmp_path)
    assert [m.id for m in reborn.models()][:2] == ["claude-opus-5-5", "claude-opus-5-6"]
    assert reborn.refresh() is False
    assert len(reborn.models()) == 3


def test_no_cache_and_no_cc_leaves_the_list_empty(spawn, tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    assert catalog.refresh() is False
    assert catalog.models() == ()


@pytest.mark.parametrize("body", ["{bad", "[]", '{"models": []}'])
def test_corrupt_cache_is_ignored(tmp_path: Path, body: str) -> None:
    (tmp_path / "models.json").write_text(body)
    assert _catalog(tmp_path).models() == ()


def test_list_goes_stale_on_age_and_on_a_cc_update(
    spawn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    procs, _ = spawn
    procs.append(FakeProc(_reply()))
    now = [1000.0]
    catalog = _catalog(tmp_path, clock=lambda: now[0])
    assert catalog.is_stale()
    catalog.refresh()
    assert not catalog.is_stale()
    now[0] += 101
    assert catalog.is_stale()
    now[0] -= 101
    monkeypatch.setattr(model_catalog, "_binary_stamp", lambda _cc: "v2")
    assert catalog.is_stale()


def test_reading_models_does_not_wait_for_a_running_query(spawn, tmp_path: Path) -> None:
    procs, calls = spawn
    proc = FakeProc(None)
    procs.append(proc)
    catalog = ModelCatalog(path=tmp_path / "m.json", cc_path="cc-bin", timeout_s=30.0,
                           max_age_s=100.0, check_s=1.0)
    catalog.start()
    for _ in range(500):
        if calls:
            break
        threading.Event().wait(0.01)
    assert calls and not proc.reaped
    assert catalog.models() == ()
    catalog.stop()
    assert proc.reaped


# ── saved state migration ─────────────────────────────────────


def test_saved_state_loses_the_legacy_suffix_on_load(tmp_path: Path) -> None:
    p = tmp_path / "bridge_state.json"
    p.write_text(json.dumps({
        "model": "claude-opus-5-5[1m]",
        "model_resolved": {"claude-opus-5-5[1m]": "claude-opus-5-5[1m]", "opus": "claude-opus-5"},
        "session_id": "sid-1",
    }))
    assert bridge_state_store.load(p) == {
        "model": "claude-opus-5-5",
        "model_resolved": {"claude-opus-5-5": "claude-opus-5-5", "opus": "claude-opus-5"},
        "session_id": "sid-1",
    }
