"""crypto_arb channel: hourly digest, new-deal posts, message splitting, channel discovery (no network)."""

import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

from test_crypto_arb import NOW, FakeVenues, cfg, contract, option

from crypto_arb import channel, outbox, storage
from crypto_arb.engine import scan
from crypto_arb.models import Level


class FakeTG(channel.Telegram):
    def __init__(self):
        super().__init__("token", "@chan")
        self.sent, self.replies = [], []

    def send(self, text, ref=None, reply_to=None):
        self.sent.append(text)
        self.replies.append(reply_to)
        self.last_id = 100 + len(self.sent)
        return True


EMPTY = SimpleNamespace(opportunities=[], cross=[], health={})


def at(minutes):
    return NOW + timedelta(minutes=minutes)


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
    # an hour later: nothing changed and nothing was posted in between, so no digest
    out = channel.run(db, res, NOW + timedelta(minutes=60), tg)
    assert out["digest"] == 0 and out["digest_skipped"] == 1 and len(tg.sent) == 1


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


def test_deal_back_after_gone_is_posted_again_as_a_reply(tmp_path):
    """The bug of 29.12: a deal back within 2 hours was never posted, only the digest had it."""
    db = storage.connect(tmp_path / "a.db")
    tg, res = FakeTG(), _res()
    channel.run(db, EMPTY, NOW, tg)
    channel.run(db, res, at(5), tg)
    first_id = tg.last_id
    assert "gone" not in channel.run(db, EMPTY, at(10), tg)            # a one-scan gap: silence
    assert channel.run(db, res, at(15), tg)["new"] == 0
    assert "gone" not in channel.run(db, EMPTY, at(20), tg)
    assert channel.run(db, EMPTY, at(30), tg)["gone"] == 1             # missing for 15 min
    assert "Більше не проходить" in tg.sent[-1] and tg.replies[-1] == first_id
    assert channel.run(db, res, at(35), tg)["new"] == 1                # back 20 min later: posted
    assert tg.sent[-1].startswith("🔁 Знову проходить") and tg.replies[-1] == first_id


def test_more_new_deals_than_one_scan_posts_go_out_with_the_next(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    tg, o = FakeTG(), _res().opportunities[0]
    many = SimpleNamespace(cross=[], health={}, opportunities=[
        replace(o, contract=replace(o.contract, market_id=f"m{i}")) for i in range(11)])
    channel.run(db, EMPTY, NOW, tg)
    assert [channel.run(db, many, at(m), tg)["new"] for m in (5, 10, 15)] == [8, 3, 0]


def test_digest_is_sent_when_something_changed_or_was_posted(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    tg, res = FakeTG(), _res()
    channel.run(db, EMPTY, NOW, tg)
    assert channel.run(db, EMPTY, at(60), tg)["digest"] == 0           # still nothing
    assert channel.run(db, res, at(65), tg)["new"] == 1
    assert channel.run(db, res, at(120), tg)["digest"] == 1            # a post came in between
    assert channel.run(db, res, at(180), tg)["digest"] == 0
    # a changed deal: other profit (over 20%), other flag, other set
    a = {"k": [10.0, False]}
    assert channel.same_digest(a, {"k": [11.0, False]}) and not channel.same_digest(a, {"k": [15.0, False]})
    assert not channel.same_digest(a, {"k": [10.0, True]})
    assert not channel.same_digest(a, {"z": [10.0, False]})
    assert not channel.same_digest(None, {})


def test_source_outage_does_not_close_a_deal(tmp_path):
    db = storage.connect(tmp_path / "a.db")
    tg, res = FakeTG(), _res()
    channel.run(db, EMPTY, NOW, tg)
    channel.run(db, res, at(5), tg)
    down = SimpleNamespace(opportunities=[], cross=[], health={"polymarket": {"ok": False, "error": "x"}})
    assert "gone" not in channel.run(db, down, at(30), tg)
    assert channel.run(db, EMPTY, at(35), tg)["gone"] == 1


def _queue(db, res, now, path):
    box = channel.Outbox(FakeTG())
    out = channel.run(db, res, now, box)
    box.write(str(path))
    return out, json.loads(path.read_text(encoding="utf-8"))["messages"]


def test_ids_come_back_from_the_post_job_and_a_failed_post_is_repeated(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "SECRET")
    db, box, rep = storage.connect(tmp_path / "a.db"), tmp_path / "o.json", tmp_path / "p.json"
    res = _res()
    _queue(db, EMPTY, NOW, box)
    calls = []

    def refuse(token, body):
        calls.append(body)
        return {"ok": False, "error_code": 400, "description": "Bad Request"}

    def slow_then_ok(token, body):
        calls.append(body)
        if len(calls) == 1:
            return {"ok": False, "error_code": 429, "description": "slow", "parameters": {"retry_after": 7}}
        return {"ok": True, "result": {"message_id": 555}}

    assert _queue(db, res, at(5), box)[0]["new"] == 1
    outbox.main([str(box), str(rep)], call=refuse, sleep=lambda s: None)
    assert len(calls) == 1                                             # a refusal is not repeated blindly
    assert len(channel.delivered(db, json.loads(rep.read_text()))) == 1
    out, msgs = _queue(db, res, at(10), box)
    assert out["new"] == 1 and msgs[0]["ref"]                          # the next scan sends it again
    calls.clear()
    waits = []
    outbox.main([str(box), str(rep)], call=slow_then_ok, sleep=waits.append)
    assert waits[0] == 7 and channel.delivered(db, json.loads(rep.read_text())) == []
    assert _queue(db, EMPTY, at(20), box)[0]["new"] == 0
    msgs = _queue(db, EMPTY, at(30), box)[1]
    assert msgs[0]["reply_to"] == 555
    calls[:] = [None]
    outbox.main([str(box), str(rep)], call=slow_then_ok, sleep=waits.append)
    assert calls[1]["reply_parameters"] == {"message_id": 555, "allow_sending_without_reply": True}
    assert "SECRET" not in capsys.readouterr().out


def test_post_that_never_arrives_stops_after_three_tries(tmp_path):
    db, box = storage.connect(tmp_path / "a.db"), tmp_path / "o.json"
    _queue(db, EMPTY, NOW, box)
    n = 0
    for i in range(6):
        n += _queue(db, _res(), at(5 + 5 * i), box)[0]["new"]
        channel.delivered(db, {"sent": {}, "failed": []})
    assert n == channel.MAX_TRIES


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


def test_deal_found_at_night_is_posted_in_the_morning(tmp_path):
    db, tg = storage.connect(tmp_path / "a.db"), FakeTG()
    channel.run(db, EMPTY, NOW, tg)
    night = NOW.replace(hour=23)
    assert channel.run(db, _res(), night, tg)["new"] == 0
    assert channel.run(db, _res(), night + timedelta(hours=6), tg)["new"] == 1     # 07:00 Kyiv


def test_gone_deals_posted_once(tmp_path):
    db, tg = storage.connect(tmp_path / "a.db"), FakeTG()
    channel.run(db, EMPTY, NOW, tg)
    channel.run(db, _res(), at(5), tg)
    assert [channel.run(db, EMPTY, at(m), tg).get("gone", 0) for m in (10, 20, 25, 30)] == [0, 1, 0, 0]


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
    assert doc["chat_id"] == "@chan" and doc["messages"] and "Зведення" in doc["messages"][0]["text"]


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
