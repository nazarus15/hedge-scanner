"""crypto_arb channel: hourly digest, new-deal posts, message splitting, channel discovery (no network)."""

import json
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
    assert f'trade.html#/d/{res.opportunities[0].anchor}">✅ Зайти' in tg.sent[-1]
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


def test_quiet_hours_kyiv():
    night = NOW.replace(hour=23)            # 23:00 UTC = 01:00 Kyiv (winter, UTC+2)
    assert channel.quiet(night) and not channel.quiet(NOW)
    assert not channel.quiet(NOW.replace(hour=5))   # 07:00 Kyiv: posts resume


def test_night_scan_posts_no_single_deals(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    tg = FakeTG()
    channel.run(db, SimpleNamespace(opportunities=[], cross=[], health={}), NOW, tg)    # start + digest
    tg.sent.clear()
    night = NOW.replace(hour=23)
    posted = channel.run(db, _res(), night, tg)
    assert posted["new"] == 0 and not any("Нова" in m for m in tg.sent)


def test_gone_deals_posted_once(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    tg = FakeTG()
    empty = SimpleNamespace(opportunities=[], cross=[], health={})
    channel.run(db, empty, NOW, tg)                                     # channel started
    channel.run(db, _res(), NOW + timedelta(minutes=5), tg)             # announced as new
    assert any("Нова" in m for m in tg.sent)
    tg.sent.clear()
    channel.run(db, empty, NOW + timedelta(minutes=10), tg)
    assert sum("Більше не проходять" in m for m in tg.sent) == 1
    tg.sent.clear()
    channel.run(db, empty, NOW + timedelta(minutes=15), tg)
    assert not any("Більше не проходять" in m for m in tg.sent)


def test_outage_alert_after_30_min_and_recovery(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    bad, good = {"kalshi": {"ok": False, "error": "HTTP 503"}}, {"kalshi": {"ok": True}}
    assert channel.outages(db, bad, NOW) == []
    assert channel.outages(db, bad, NOW + timedelta(minutes=20)) == []
    msgs = channel.outages(db, bad, NOW + timedelta(minutes=35))
    assert len(msgs) == 1 and "35 хв" in msgs[0] and "503" in msgs[0]
    assert channel.outages(db, bad, NOW + timedelta(minutes=40)) == []        # once per outage
    assert channel.outages(db, good, NOW + timedelta(minutes=45)) == ["✅ kalshi знову працює"]
    assert channel.outages(db, good, NOW + timedelta(minutes=50)) == []


def test_outbox_queues_posts_for_after_deploy(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    box = channel.Outbox(FakeTG())
    channel.run(db, _res(), NOW, box)
    path = tmp_path / "outbox.json"
    box.write(str(path))
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["chat_id"] == "@chan" and doc["messages"] and "Зведення" in doc["messages"][0]


def test_posts_without_trading_signal_line():
    msgs = channel.digest(_res().opportunities, NOW)
    assert "не торговий сигнал" not in msgs[-1] and "Рішення і виконання — вручну" in msgs[-1]


def test_hot_apr_is_flagged_in_the_first_line():
    """APR > 50% (deals of 2+ days): the post's first line — the notification preview — starts with ‼️."""
    o = _res().opportunities[0]
    hot = SimpleNamespace(apr=0.87, days=10)
    assert channel.hot(hot) and channel.headline(hot) == "‼️ APR 87% · Нова зв'язка"
    assert not channel.hot(SimpleNamespace(apr=0.50, days=10))          # strictly above 50%
    assert not channel.hot(SimpleNamespace(apr=5.0, days=1))            # under 2 days: APR is not shown
    assert channel.headline(SimpleNamespace(apr=0.2, days=10)) == "🆕 Нова зв'язка"
    assert not channel.hot(o)                                            # fixture: APR 33% over 30 days
    calm = channel.digest([o], NOW)[0]
    assert "‼️" not in calm
    fast = replace(o, days=10.0)                                         # same profit in 10 days: APR ~100%
    msg = channel.digest([o, fast], NOW)[0]
    assert msg.startswith("‼️ 🕐") and "‼️ APR понад 50%: 1" in msg and msg.count("• ‼️ ") == 1
