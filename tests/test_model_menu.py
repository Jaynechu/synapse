"""/model: the three-item menu, both ways to pick, full ids, and both bridges'
wiring. No process is spawned and no Telegram or iLink call is made."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from synapse_core.commands.registry import CommandContext, Registry
from synapse_core.debounce import InboundBuffer
from synapse_core.model_catalog import CatalogModel, parse_models
from synapse_core.providers.mock import EchoProvider
from synapse_core.sessionend.tracker import SessionTracker
from synapse_core.state import BridgeState
from synapse_tg.config import TgConfig
from synapse_tg.loop import TgLoop
from synapse_wx.loop import MainLoop

OLD = ["claude-sonnet-5-5", "claude-opus-4-8", "claude-opus-5-5", "claude-fable-5-1",
       "claude-haiku-5-5", "claude-opus-5", "claude-fable-5-2", "claude-haiku-4-5-20251001"]
NEW = ["claude-opus-5-6", *OLD]


def _models(ids: list[str]) -> tuple[CatalogModel, ...]:
    raw = [{"value": i} for i in ids]
    if "claude-opus-5-5" in ids:
        raw.insert(0, {"value": "opus", "resolvedModel": "claude-opus-5-5"})
    return parse_models(raw)


class Bench:
    def __init__(self, ids: list[str], **state) -> None:
        self.ids = ids
        self.swaps: list[tuple[str | None, str | None]] = []
        self.state = BridgeState(voice_style="en", **state)
        self.reg = Registry(CommandContext(
            state=self.state,
            swap_provider=lambda model, sid: self.swaps.append((model, sid)),
            close_provider=lambda: None,
            forget_session=lambda: None,
            list_models=lambda: _models(self.ids),
        ))

    def say(self, text: str, chat: object = "a") -> tuple[str, str | None]:
        return self.reg.dispatch(text, chat)


# ── menu ──────────────────────────────────────────────────────


def test_menu_lists_newest_opus_fable_sonnet_in_order() -> None:
    b = Bench(NEW, model="claude-fable-5-2")
    assert b.say("/model") == ("handled", (
        "Model (now: Fable 5.2)\n"
        "1. Opus 5.6\n"
        "2. Fable 5.2 ✅\n"
        "3. Sonnet 5.5\n"
        "Reply with a number, or /model <claude-...>"
    ))
    assert b.swaps == []


def test_menu_marks_the_model_behind_a_cc_alias() -> None:
    _, reply = Bench(OLD, model="opus").say("/model")
    assert "1. Opus 5.5 ✅" in reply


def test_digits_keep_their_family_when_cc_lists_no_fable() -> None:
    b = Bench(["claude-sonnet-5-5", "claude-opus-5-5"])
    _, reply = b.say("/model")
    assert "1. Opus 5.5" in reply and "3. Sonnet 5.5" in reply and "2." not in reply


# ── /model N ──────────────────────────────────────────────────


@pytest.mark.parametrize(("digit", "model"), [
    ("1", "claude-opus-5-6"), ("2", "claude-fable-5-2"), ("3", "claude-sonnet-5-5"),
])
def test_model_number_works_without_a_menu(digit: str, model: str) -> None:
    b = Bench(NEW, session_id="sid-1")
    b.say(f"/model {digit}")
    assert b.swaps == [(model, "sid-1")]
    assert b.state.model == model


@pytest.mark.parametrize("arg", [
    "0", "4", "99", "5.6", "opus", "opus5.6", "sonnet", "haiku", "fable", "5f", "banana",
    "claude-opus-5-6 please",
])
def test_any_other_argument_shows_the_menu(arg: str) -> None:
    b = Bench(NEW)
    verdict, reply = b.say(f"/model {arg}")
    assert verdict == "handled" and "1. Opus 5.6" in reply
    assert b.swaps == []
    b.say("1")
    assert b.swaps == [("claude-opus-5-6", None)]


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-opus-4-8", "claude-new-9-9"])
def test_full_id_passes_through_listed_or_not(model: str) -> None:
    b = Bench(NEW)
    b.say(f"/model {model}")
    assert b.swaps == [(model, None)]


def test_no_list_says_so_and_full_ids_still_work() -> None:
    b = Bench([])
    for text in ("/model", "/model 1"):
        assert b.say(text) == ("handled", "No model list yet. Command: /model <claude-...>")
    assert b.say("1") == ("forward", None)
    b.say("/model claude-opus-5-6")
    assert b.swaps == [("claude-opus-5-6", None)]


# ── bare digit ────────────────────────────────────────────────


def test_bare_digit_right_after_the_menu_picks_once() -> None:
    b = Bench(NEW)
    b.say("/model")
    assert b.say("2") == ("handled", "Model: Fable 5.2")
    assert b.say("3") == ("forward", None)
    assert b.swaps == [("claude-fable-5-2", None)]


@pytest.mark.parametrize(("between", "verdict"), [
    ("hello", "forward"), ("4", "forward"), ("opus", "forward"),
    ("/info", "handled"), ("mm-", "handled"),
])
def test_any_other_message_cancels_the_pick(between: str, verdict: str) -> None:
    b = Bench(NEW)
    b.say("/model")
    assert b.say(between)[0] == verdict
    assert b.say("1") == ("forward", None)
    assert b.swaps == []


def test_bare_digit_and_family_words_are_chat_without_a_menu() -> None:
    b = Bench(NEW)
    for text in ("1", "opus", "sonnet", "haiku", "fable", "5.6"):
        assert b.say(text) == ("forward", None)
    assert b.swaps == []


@pytest.mark.parametrize("pick", ["1", "/model 1"])
def test_pick_uses_the_menu_shown_not_the_refreshed_list(pick: str) -> None:
    b = Bench(OLD)
    b.say("/model")
    b.ids = NEW
    b.say(pick)
    assert b.swaps == [("claude-opus-5-5", None)]


def test_the_pending_pick_belongs_to_its_own_chat() -> None:
    b = Bench(NEW)
    b.say("/model", "a")
    assert b.say("1", "b") == ("forward", None)
    b.say("1", "a")
    assert b.swaps == [("claude-opus-5-6", None)]


def test_a_later_picker_takes_the_digit() -> None:
    b = Bench(NEW)
    b.reg._ctx.list_recent_sessions = lambda: [{"sid": "sid-old", "model": "claude-opus-4-8[1m]"}]
    b.say("/model")
    _, picker = b.say("/resume")
    assert "Opus 4.8" in picker and "[1m]" not in picker
    b.say("1")
    assert b.state.session_id == "sid-old"


def test_resume_drops_the_legacy_suffix_from_a_recorded_model() -> None:
    b = Bench(NEW)
    b.reg._ctx.resolve_resume_model = lambda _sid: "claude-opus-4-8[1m]"
    b.say("/resume sid-old")
    assert b.swaps == [("claude-opus-4-8", "sid-old")]


# ── tg wiring ─────────────────────────────────────────────────


class _TgMessage:
    def __init__(self, text: str | None = None, **media) -> None:
        self.text = text
        self.chat_id = 111
        self.message_id = 1
        self.caption = media.get("caption")
        self.photo = media.get("photo")
        self.reply_to_message = None
        self.replies: list[str] = []

    async def reply_text(self, text: str) -> None:
        self.replies.append(text)


@pytest.fixture()
def tg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TgLoop:
    monkeypatch.setattr(TgLoop, "_make_provider", lambda self: EchoProvider())
    loop = TgLoop(TgConfig(data_dir=tmp_path / "tg", default_model="opus"))
    loop._registry._ctx.list_models = lambda: _models(NEW)
    return loop


async def _tg_say(loop: TgLoop, text: str) -> list[str]:
    msg = _TgMessage(text)
    await loop.on_message(SimpleNamespace(message=msg), SimpleNamespace(bot=object()))
    return msg.replies


async def test_tg_menu_then_digit_switches(tg: TgLoop) -> None:
    menu = await _tg_say(tg, "/model")
    assert "2. Fable 5.2" in menu[0]
    await _tg_say(tg, "2")
    assert tg._state.model == "claude-fable-5-2"


async def test_tg_photo_cancels_the_pick(tg: TgLoop) -> None:
    await _tg_say(tg, "/model")
    await tg.on_photo(
        SimpleNamespace(message=_TgMessage(photo=[object()])), SimpleNamespace(bot=object())
    )
    assert await _tg_say(tg, "2") == []
    assert tg._state.model == "opus"


# ── wx wiring ─────────────────────────────────────────────────


class _ILink:
    def __init__(self) -> None:
        self.inbox: list[dict] = []
        self.sent: list[str] = []

    def poll_messages(self) -> list[dict]:
        msgs, self.inbox = self.inbox, []
        return msgs

    def send_text(self, _to: str, _ctx: str, text: str) -> bool:
        self.sent.append(text)
        return True

    def extract_text(self, msg: dict) -> str:
        return msg.get("text", "")

    def extract_media(self, msg: dict) -> list[dict]:
        return msg.get("media", [])


@pytest.fixture()
def wx(tmp_path: Path):
    ilink = _ILink()
    state = BridgeState(model="opus")
    loop = MainLoop(
        ilink=ilink,
        provider_factory=lambda **_k: EchoProvider(),
        state=state,
        sessions=SessionTracker(state_path=tmp_path / "sessions.json"),
        buffer=InboundBuffer(clock=lambda: 1000.0),
        clock=lambda: 1000.0,
        wallclock=lambda: datetime(2026, 7, 26, 12, 0),
        sleeper=lambda _s: None,
        alert_dir=tmp_path / "alerts",
        channel="wx",
        last_active_path=tmp_path / "last_active.json",
        channel_label="CC-WX",
    )
    loop.set_registry(Registry(CommandContext(
        state=state,
        swap_provider=loop.swap_provider,
        close_provider=loop.close_provider,
        forget_session=loop.forget_session,
        list_models=lambda: _models(NEW),
    )))

    def say(text: str = "", media: list[dict] | None = None) -> None:
        ilink.inbox.append({"from_wxid": "u1", "text": text, "media": media or []})
        loop.tick()

    return SimpleNamespace(say=say, state=state, sent=ilink.sent)


def test_wx_menu_then_digit_switches(wx) -> None:
    wx.say("/model")
    assert "3. Sonnet 5.5" in wx.sent[0]
    wx.say("3")
    assert wx.state.model == "claude-sonnet-5-5"


@pytest.mark.parametrize("caption", ["", "1"])
def test_wx_image_cancels_the_pick(wx, caption: str) -> None:
    wx.say("/model")
    wx.say(caption, media=[{"type": "image"}])
    wx.say("1")
    assert wx.state.model == "opus"
    assert len(wx.sent) == 1
