"""crypto_arb channel: hourly digest, new-deal posts, message splitting, channel discovery (no network)."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

from test_crypto_arb import NOW, FakeVenues, cfg, contract, option

from crypto_arb import channel, storage
from crypto_arb.engine import scan
from crypto_arb.models import Level


class FakeTG(channel.Telegram):
    def __init__(self):
        super().__init__("token", "@chan")
        self.sent = []

    def send(self, text):
        self.sent.append(text)
        return True


class FakeHTTP:
    def __init__(self, result):
        self.result, self.calls = result, []

    def post(self, url, json):
        self.calls.append((url, json))
        return SimpleNamespace(json=lambda: {"ok": True, "result": self.result})


def _res():
    c, o = contract(), option()
    v = FakeVenues([c], [o], {c.key: ([Level(0.87, 2000)], [])}, {o.key: [Level(900.0, 50)]})
    return scan(cfg(), v, NOW)


def test_first_run_posts_digest_but_no_new_deals(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    res, tg = _res(), FakeTG()
    assert len(res.opportunities) == 1
    out = channel.run(db, res, NOW, tg)
    assert out == {"new": 0, "digest": 1}
    assert "можна відкривати: 1" in tg.sent[0] and "Рішення і виконання — вручну" in tg.sent[0]
    # 5 min later: nothing new, digest not due
    out = channel.run(db, res, NOW + timedelta(minutes=5), tg)
    assert out == {"new": 0, "digest": 0} and len(tg.sent) == 1
    # an hour later: digest again
    out = channel.run(db, res, NOW + timedelta(minutes=60), tg)
    assert out["digest"] == 1


def test_new_deal_is_posted_once(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    tg = FakeTG()
    empty = SimpleNamespace(opportunities=[], cross=[])
    channel.run(db, empty, NOW, tg)                       # first run: digest "нічого"
    assert "жодна" in tg.sent[0]
    res = _res()
    out = channel.run(db, res, NOW + timedelta(minutes=5), tg)
    assert out["new"] == 1 and tg.sent[-1].startswith("🆕 Нова зв'язка")
    out = channel.run(db, res, NOW + timedelta(minutes=10), tg)
    assert out["new"] == 0
    # gone for longer than the window, then back: new again
    channel.run(db, empty, NOW + timedelta(minutes=15), tg)
    out = channel.run(db, res, NOW + timedelta(minutes=10 + 121), tg)
    assert out["new"] == 1


def test_digest_splits_under_limit():
    o = _res().opportunities[0]
    many = [replace(o) for _ in range(200)]
    msgs = channel.digest(many, NOW)
    assert len(msgs) > 1 and all(len(m) <= channel.MAX_LEN for m in msgs)
    assert "вручну" in msgs[-1]
    assert sum(m.count("\n") for m in msgs) >= 200


def test_discover_channel_from_my_chat_member(tmp_path, monkeypatch):
    http = FakeHTTP([{"update_id": 1, "my_chat_member": {
        "chat": {"id": -1001234, "type": "channel", "title": "x"},
        "new_chat_member": {"status": "administrator"}}}])
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.delenv("TELEGRAM_CHANNEL_ID", raising=False)
    db = storage.connect(tmp_path / "a.db")
    tg = channel.resolve(db, None, http)
    assert tg.channel == "-1001234" and storage.meta_get(db, "channel_id") == "-1001234"
    # next time it comes from the database without asking Telegram
    http2 = FakeHTTP([])
    assert channel.resolve(db, None, http2).channel == "-1001234" and not http2.calls


def test_without_token_prints(capsys, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    tg = channel.Telegram(None, None)
    assert tg.send("hi") is False
    assert "[channel] hi" in capsys.readouterr().out


def test_no_channel_yet_then_first_digest_immediately(tmp_path, capsys):
    db = storage.connect(tmp_path / "a.db")
    res = _res()
    channel.run(db, res, NOW, channel.Telegram(None, None))
    assert "[channel]" in capsys.readouterr().out
    tg = FakeTG()                                          # bot added 5 min later
    out = channel.run(db, res, NOW + timedelta(minutes=5), tg)
    assert out == {"new": 0, "digest": 1}
