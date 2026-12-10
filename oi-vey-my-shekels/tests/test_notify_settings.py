import subprocess
import sys

import pytest
import requests

from oivey import notify, watcher
from oivey.journal import JournalError, get_float_setting, set_user_setting, settings_markdown, stop_prices
from oivey.notify import DesktopNotifier, NotifyError, TelegramNotifier, chunks


class Resp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data


class Session:
    def __init__(self, *responses, raise_exc=None):
        self.responses = list(responses)
        self.raise_exc = raise_exc
        self.posts = []

    def post(self, url, json=None, timeout=None):
        self.posts.append((url, json))
        if self.raise_exc:
            raise self.raise_exc
        return self.responses.pop(0)


TOKEN = "123456:ABC-very-secret"


def test_network_error_never_leaks_token():
    exc = requests.ConnectionError(f"HTTPSConnectionPool: Max retries exceeded with url: /bot{TOKEN}/sendMessage")
    tg = TelegramNotifier(TOKEN, "1", session=Session(raise_exc=exc))
    with pytest.raises(NotifyError) as e:
        tg.send("hi")
    assert TOKEN not in str(e.value) and "internet" in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__  # original (with URL) not chained


def test_bad_token_hint():
    tg = TelegramNotifier(TOKEN, "1", session=Session(Resp(401, {"ok": False, "description": "Unauthorized"})))
    with pytest.raises(NotifyError, match="BotFather"):
        tg.send("hi")


def test_rate_limit_retried_once():
    slept = []
    s = Session(Resp(429, {"ok": False, "parameters": {"retry_after": 3}}), Resp(200, {"ok": True, "result": {}}))
    TelegramNotifier(TOKEN, "1", session=s, sleep=slept.append).send("hi")
    assert slept == [3.0] and len(s.posts) == 2


def test_non_json_error_response():
    tg = TelegramNotifier(TOKEN, "1", session=Session(Resp(502, None)))
    with pytest.raises(NotifyError, match="HTTP 502"):
        tg.send("hi")


def test_missing_chat_id():
    with pytest.raises(NotifyError, match="find-chat-id"):
        TelegramNotifier(TOKEN, None, session=Session()).send("hi")


def test_long_message_split_on_lines():
    s = Session(*[Resp(200, {"ok": True, "result": {}}) for _ in range(3)])
    text = "\n".join(f"line {i} " + "x" * 90 for i in range(100))  # ~10k chars
    TelegramNotifier(TOKEN, "1", session=s).send(text)
    parts = [p[1]["text"] for p in s.posts]
    assert len(parts) == 3 and all(len(p) <= 4096 for p in parts)
    assert "\n".join(parts) == text
    assert chunks("y" * 9000, limit=4000) == ["y" * 4000, "y" * 4000, "y" * 1000]


def test_find_chats():
    upd = [{"message": {"chat": {"id": 42, "type": "private", "first_name": "O", "last_name": "H"}}},
           {"message": {"chat": {"id": 42, "type": "private", "first_name": "O"}}},
           {"edited_message": {}}]
    tg = TelegramNotifier(TOKEN, None, session=Session(Resp(200, {"ok": True, "result": upd})))
    assert tg.find_chats() == [{"id": 42, "name": "O", "type": "private"}]


def test_desktop_notifier(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(NotifyError, match="Windows-only"):
        DesktopNotifier().send("a\nb")
    seen = {}

    def runner(cmd, **kw):
        seen.update(cmd=cmd, env=kw["env"])
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(sys, "platform", "win32")
    DesktopNotifier(runner).send("📉 TEVA.TA -7%\n<script>$(rm)</script>")
    assert seen["cmd"][0] == "powershell.exe" and "$env:OIVEY_TOAST_BODY" in seen["cmd"][-1]
    # alert text travels in env vars, never inside the script itself
    assert "TEVA" not in seen["cmd"][-1] and seen["env"]["OIVEY_TOAST_TITLE"] == "📉 TEVA.TA -7%"
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    fail = DesktopNotifier(lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "WinRT error"))
    with pytest.raises(NotifyError, match="WinRT error"):
        fail.send("x")


def test_build_notifiers_notes():
    from types import SimpleNamespace
    n, notes = notify.build_notifiers(SimpleNamespace(telegram_bot_token=None, telegram_chat_id=None, desktop_notify=False))
    assert n == [] and "Telegram off" in notes[0]
    n, notes = notify.build_notifiers(SimpleNamespace(telegram_bot_token=TOKEN, telegram_chat_id=None, desktop_notify=True))
    assert [x.name for x in n] == ["telegram", "desktop"] and "find-chat-id" in notes[0]


# ---------------------------------------------------------------- settings
def test_settings_validation(store):
    assert "move_alert_pct = 4" in set_user_setting(store, "move_alert_pct", "4%")
    assert get_float_setting(store, "move_alert_pct") == 4
    for key, value, msg in [("move_alert_pct", "0", "between"), ("move_alert_pct", "abc", "needs a number"),
                            ("max_position_pct", "nan", "real number"), ("bogus", "1", "Unknown setting"),
                            ("stop_loss:", "1", "which stock"), ("stop_loss:KO", "-5", "above 0")]:
        with pytest.raises(JournalError, match=msg):
            set_user_setting(store, key, value)
    assert "110 ILS (not agorot)" in set_user_setting(store, "stop_loss:teva.ta", "110")
    assert stop_prices(store) == {"TEVA.TA": 110.0}
    assert "TEVA.TA 110" in settings_markdown(store)
    assert "Removed" in set_user_setting(store, "stop_loss:TEVA.TA", "off") and stop_prices(store) == {}
    store.set_setting("score_drop_points", "garbage")  # hand-edited DB
    assert get_float_setting(store, "score_drop_points") == 10


# --------------------------------------------------------------------- CLI
def test_cli_set_and_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OIVEY_DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr("oivey.config.PROJECT_ROOT", tmp_path)  # don't read a real .env
    assert watcher.main(["--set", "move_alert_pct=3", "--set", "stop_loss:KO=50"]) == 0
    assert watcher.main(["--set", "nonsense"]) == 2
    assert watcher.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "move_alert_pct = 3" in out and "KO set at 50 USD" in out
    assert "| move_alert_pct | 3 |" in out and "Telegram off" in out
    assert (tmp_path / "watcher.log").exists()
    assert watcher.main(["--test-alert"]) == 1  # no channel configured -> says so, non-zero
    assert "No alert channel configured" in capsys.readouterr().out
