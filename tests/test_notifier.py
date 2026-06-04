# tests/test_notifier.py
from leadsubmitter.notifier import ConsoleNotifier, TelegramNotifier, make_notifier
from leadsubmitter.config import NotifierCfg


def test_console_notifier_collects_messages():
    n = ConsoleNotifier()
    n.alert("pause: canary missed")
    n.summary({"submitted": 5})
    assert any("canary missed" in m for m in n.sent)


def test_telegram_notifier_builds_request(monkeypatch):
    captured = {}
    def fake_post(url, data):
        captured["url"] = url
        captured["data"] = data
    n = TelegramNotifier("TOK", "CHAT", _post=fake_post)
    n.alert("hello")
    assert "botTOK/sendMessage" in captured["url"]
    assert captured["data"]["chat_id"] == "CHAT"
    assert captured["data"]["text"] == "hello"


def test_make_notifier_selects_kind():
    assert isinstance(make_notifier(NotifierCfg(kind="console")), ConsoleNotifier)
    assert isinstance(
        make_notifier(NotifierCfg(kind="telegram", telegram_token="t", telegram_chat_id="c")),
        TelegramNotifier)
