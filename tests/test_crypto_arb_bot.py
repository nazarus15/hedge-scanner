"""Positions the owner enters on the trade page: actions, stats, the page data, the bot."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from crypto_arb import bot, channel, manage, storage, tracking, trade
from crypto_arb.execution import for_owner, scale_plan

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def _plan(capital=400.0):
    return {
        "strategy": "reverse_hedge",
        "coin": "BTC",
        "scale": 1.0,
        "anchor": "d-0123abcd",
        "days": 17,
        "contract": {
            "venue": "polymarket",
            "market_id": "m",
            "key": "pm|m",
            "kind": "touch_down",
            "level": 80000.0,
            "window_end": "2027-01-01T05:00:00+00:00",
            "title": "BTC dip 80k",
            "url": "https://polymarket.com/x",
        },
        "option": {"venue": "deribit", "instrument": "BTC-1JAN27-85000-P", "key": "o"},
        "n": 500.0,
        "q": 0.5,
        "capital": capital,
        "profit_not_touched": 20.0,
        "profit_touched": 10.0,
        "min_profit": 10.0,
        "apr": 0.5,
        "recovery_level": 83000.0,
        "execution": "taker",
        "exits": [],
        "legs": [
            {
                "venue": "polymarket",
                "instrument": "tok",
                "side": "buy",
                "outcome": "NO",
                "qty": 500.0,
                "limit_price": 0.6,
                "est_cost_usd": 300.0,
                "est_fee_usd": 0.0,
            },
            {
                "venue": "deribit",
                "instrument": "BTC-1JAN27-85000-P",
                "side": "buy",
                "outcome": "put",
                "qty": 0.5,
                "limit_price": 0.0025,
                "est_cost_usd": 100.0,
                "est_fee_usd": 0.0,
            },
        ],
        "limits": {"bet": 0.6, "opt": 200.0},
        "filled": {"bet": True, "opt": True},
    }


class FakeTg:
    token = "t"

    def __init__(self, updates):
        self.updates, self.sent = updates, []

    def call(self, method, **kw):
        if method == "getMe":
            return {"username": "arb_bot"}
        if method == "getUpdates":
            return [u for u in self.updates if u["update_id"] >= kw["offset"]]
        self.sent.append(kw)
        return {}


def _msg(uid, chat, text, kind="private"):
    return {"update_id": uid, "message": {"chat": {"id": chat, "type": kind}, "text": text}}


def _db(tmp_path, monkeypatch=None):
    if monkeypatch:
        monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    db = storage.connect(tmp_path / "a.db")
    storage.cache_deals(db, [("d-0123abcd", "reverse_hedge|pm|m|opt", _plan())], NOW)
    return db


def _act(i, kind, **kw):
    return {"id": f"a{i}", "ts": f"2026-12-15T10:00:{i:02d}Z", "kind": kind, **kw}


def test_scale_plan_down_unless_up():
    half = scale_plan(_plan(), 200.0)
    assert half["capital"] == 200.0 and half["n"] == 250.0 and half["min_profit"] == 5.0
    assert half["legs"][0]["est_cost_usd"] == 150.0
    assert scale_plan(_plan(), 10_000.0)["capital"] == 400.0  # the book shown held no more
    assert scale_plan(_plan(), 800.0, up=True)["n"] == 1000.0  # the owner's real amount


def test_enter_part_of_the_signal_with_own_prices(tmp_path):
    db = _db(tmp_path)
    out = manage.apply(db, [_act(1, "enter", anchor="d-0123abcd", amount=100, bet=0.62, cid="c1")], NOW)
    assert out[0][1] and "25% сигналу" in out[0][2]
    row = storage.by_cid(db, "c1")
    p = json.loads(row["plan"])
    # 1/4 of the signal: 125 NO + 0.125 opt; NO paid 0.62 instead of 0.60 -> +$2.50 cost, -$2.50 profit
    assert p["n"] == 125.0 and p["capital"] == pytest.approx(102.5) and p["min_profit"] == pytest.approx(0.0)
    assert p["signal_capital"] == 400.0 and row["source"] == "manual"
    # applied once: the same file again changes nothing
    assert manage.apply(db, [_act(1, "enter", anchor="d-0123abcd", amount=100, cid="c1")], NOW) == []
    assert len(storage.my_positions(db)) == 1


def test_amount_reduce_close_and_refusals(tmp_path):
    db = _db(tmp_path)
    manage.apply(db, [_act(1, "enter", anchor="d-0123abcd", cid="c1")], NOW)
    pid = storage.by_cid(db, "c1")["id"]
    storage.update_position(db, pid, mtm=4.0, now=NOW)
    manage.apply(db, [_act(2, "amount", cid="c1", amount=800)], NOW)  # doubled
    row = storage.get_position(db, pid)
    assert row["mtm"] == 8.0 and json.loads(row["plan"])["min_profit"] == 20.0
    manage.apply(db, [_act(3, "reduce", cid="c1", pct=25, pnl=3.0)], NOW)  # a quarter closed for +$3
    row = storage.get_position(db, pid)
    p = json.loads(row["plan"])
    assert p["capital"] == 600.0 and p["realized"] == 3.0 and p["closed_capital"] == 200.0
    assert row["mtm"] == 6.0 and tracking.total(row) == 9.0
    out = manage.apply(
        db,
        [
            _act(4, "close", cid="c1"),
            _act(5, "close", cid="c1"),
            _act(6, "enter", anchor="d-ffffffff", cid="c9"),
            _act(7, "jump", cid="c1"),
        ],
        NOW,
    )
    assert [o[1] for o in out] == [True, False, False, False]
    assert "+$9.00" in out[0][2] and "уже закрита" in out[1][2] and "48 год" in out[2][2]
    row = storage.get_position(db, pid)
    assert row["status"] == "closed_manual" and tracking.total(row) == 9.0


def test_prices_and_note(tmp_path):
    db = _db(tmp_path)
    manage.apply(db, [_act(1, "enter", anchor="d-0123abcd", cid="c1")], NOW)
    storage.update_position(db, 1, mtm=1.0, now=NOW)
    manage.apply(
        db,
        [
            _act(2, "prices", cid="c1", bet=0.58, opt=210.0),  # -$10 on NO, +$5 on the put
            _act(3, "note", pid=1, text="продав пут"),
        ],
        NOW,
    )
    row = storage.get_position(db, 1)
    p = json.loads(row["plan"])
    assert p["capital"] == pytest.approx(395.0) and p["min_profit"] == pytest.approx(15.0)
    assert row["mtm"] == pytest.approx(6.0)
    assert "📝 продав пут" in row["events"]


def test_stats_of_a_position(tmp_path):
    db = _db(tmp_path)
    manage.enter(db, "d-0123abcd", NOW, cid="c1")
    storage.add_mark(db, 1, NOW, -2.0, 85000.0, 0.59, 190.0)
    storage.add_mark(db, 1, NOW + timedelta(hours=1), 8.0, 84000.0, 0.62, 205.0)
    storage.update_position(db, 1, mtm=8.0, now=NOW)
    st = tracking.stats(storage.get_position(db, 1), storage.get_marks(db, 1), NOW + timedelta(days=2))
    assert (
        st["value"] == 8.0 and st["of_plan"] == pytest.approx(0.8) and st["value_pct"] == pytest.approx(0.02)
    )
    assert (st["best"], st["worst"]) == (8.0, -2.0) and st["dist"] == pytest.approx(0.05)
    assert st["legs"][0]["change"] == pytest.approx(10.0) and st["legs"][1]["change"] == pytest.approx(2.5)
    assert st["apr_now"] is None                                  # under 3 days: not annualised
    st = tracking.stats(storage.get_position(db, 1), [], NOW + timedelta(days=4))
    assert st["apr_now"] == pytest.approx(0.02 * 365 / 4)
    assert st["branches"] == [
        ("не торкнеться до дедлайну", 20.0),
        ("торкнеться, опціон продано за планом", 10.0),
    ]


def test_trade_page_data_and_html(tmp_path):
    db = _db(tmp_path)
    manage.enter(db, "d-0123abcd", NOW, amount=200, cid="c1")
    manage.apply(db, [_act(1, "close", cid="nope")], NOW)
    d = trade.data(db, NOW)
    assert [x["anchor"] for x in d["deals"]] == ["d-0123abcd"] and d["deals"][0]["live"] is False
    assert d["deals"][0]["orders"][1]["url"].startswith("https://www.deribit.com/options/")
    pos = d["positions"][0]
    assert pos["cid"] == "c1" and pos["capital"] == 200.0 and pos["orders"][0]["qty"] == 250.0
    assert pos["legs"][0]["entry"] == 0.6  # stats legs are not the orders
    assert d["applied"][0]["ok"] is False and d["summary"]["open"] == 1
    trade.write(db, tmp_path)
    html = (tmp_path / "trade.html").read_text()
    assert "Рішення і виконання — вручну" in html and "actions.json" in html
    assert json.loads((tmp_path / "trade.json").read_text())["positions"][0]["id"] == 1
    assert "</script><script>" in html and html.count("</script>") == 3  # data, page JS, view switch


def test_load_actions(tmp_path):
    f = tmp_path / "a.json"
    assert manage.load_actions(f) == []
    f.write_text("{bad")
    assert manage.load_actions(f) == []
    f.write_text('[{"id": "a1"}, 5]')
    assert manage.load_actions(f) == [{"id": "a1"}]


def test_bot_my_stats_and_strangers(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    manage.enter(db, "d-0123abcd", NOW, cid="c1")
    storage.update_position(db, 1, mtm=3.5, now=NOW)
    tg = FakeTg(
        [_msg(1, 42, "/my"), _msg(2, 7, "/my"), _msg(3, -100, "/my", "group"), _msg(4, 42, "/stats 1")]
    )
    assert bot.poll(db, tg, NOW) == 3
    assert storage.meta_get(db, "owner_chat") == "42"  # the first person becomes the owner
    assert "+$3.50" in tg.sent[0]["text"] and "trade.html#/p/1" in tg.sent[0]["text"]
    assert tg.sent[1]["text"] == "Це приватний бот."
    assert tg.sent[2]["reply_markup"]["inline_keyboard"][0][0]["url"].endswith("trade.html#/p/1")
    assert storage.meta_get(db, "tg_offset") == "4" and bot.poll(db, tg, NOW) == 0
    assert "вікні угод" in bot.handle(db, "/help", NOW)[0]


def test_owner_from_env(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001")  # a channel id is not a person
    assert bot.owner(db) is None
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    assert bot.owner(db) == "42"


def test_deal_cache_expires(tmp_path):
    db = _db(tmp_path)
    storage.cache_deals(db, [], NOW + timedelta(hours=49))
    assert storage.get_deal(db, "d-0123abcd") is None


def test_owner_events_and_daily_status(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    manage.enter(db, "d-0123abcd", NOW, cid="c1")
    storage.meta_set(db, "owner_chat", "42")
    tg = FakeTg([])
    bot.notify(db, tg, [("42", for_owner("📄 paper #1 BTC: ТОРКНУЛОСЬ — опціон продано, P&L $+9.00"))], NOW)
    assert "продавай опціон зараз" in tg.sent[0]["text"] and "paper" not in tg.sent[0]["text"]
    assert tg.sent[0]["reply_markup"]["inline_keyboard"][0][0]["url"].endswith("#/p/1")
    assert "Мої угоди" in tg.sent[1]["text"]  # 12:00 Kyiv: the daily status
    bot.notify(db, tg, [], NOW + timedelta(hours=1))
    assert len(tg.sent) == 2  # once a day


def test_spark():
    assert tracking.spark([1.0]) == ""
    assert "var(--good)" in tracking.spark([-1.0, 2.0, 3.0])


def test_report_twice_a_day(tmp_path, monkeypatch):
    """Morning (09:00) and evening (21:00 Kyiv) report on every deal: mine, simulation, scanner tracking."""
    from datetime import UTC, datetime  # noqa: PLC0415

    assert bot.report_slot(datetime(2026, 12, 21, 6, 59, tzinfo=UTC)) == "2026-12-20 21"   # 08:59 Kyiv
    assert bot.report_slot(datetime(2026, 12, 21, 7, 0, tzinfo=UTC)) == "2026-12-21 09"
    assert bot.report_slot(datetime(2026, 12, 21, 19, 0, tzinfo=UTC)) == "2026-12-21 21"
    db = _db(tmp_path, monkeypatch)
    manage.enter(db, "d-0123abcd", NOW, cid="c1")
    storage.meta_set(db, "owner_chat", "42")
    tg = FakeTg([])
    bot.notify(db, tg, [], NOW)
    t = tg.sent[0]["text"]
    assert "звіт" in t and "Мої угоди" in t and "Відкрито <b>1</b>" in t and "#/p/1" in t
    assert "Рішення і виконання — вручну" in t                         # CLAUDE.md: in every notification
    bot.notify(db, tg, [], NOW + timedelta(hours=1))
    assert len(tg.sent) == 1
    bot.notify(db, tg, [], NOW + timedelta(hours=12))                 # past 21:00 Kyiv: the evening one
    assert len(tg.sent) == 2 and "Вечірній" in tg.sent[1]["text"]
    bot.notify(db, tg, [(None, "📄 #1 BTC: ТОРКНУЛОСЬ")], NOW + timedelta(hours=13))
    assert "вручну" in tg.sent[2]["text"]


def test_page_numbers_nan_and_bad_prices_refused(tmp_path):
    """NaN/inf from the page would spread through the plan and break the page's JSON.parse; a bet price
    outside (0, 1) or a non-positive option price is no real fill."""
    db = _db(tmp_path)
    out = manage.apply(db, [_act(1, "enter", anchor="d-0123abcd", amount="nan", cid="c1"),
                            _act(2, "enter", anchor="d-0123abcd", bet=1.5, cid="c2"),
                            _act(3, "enter", anchor="d-0123abcd", opt=0, cid="c3"),
                            _act(4, "enter", anchor="d-0123abcd", cid="c4"),
                            _act(5, "amount", cid="c4", amount="inf"),
                            _act(6, "prices", cid="c4", bet=-0.1)], NOW)
    assert [ok for _, ok, _ in out] == [False, False, False, True, False, False]
    assert storage.by_cid(db, "c1") is None and storage.by_cid(db, "c2") is None


def test_split_message_under_telegram_limit():
    text = "\n".join(f"рядок {i} " + "x" * 90 for i in range(100))      # ~10k characters
    parts = bot.split_message(text)
    assert len(parts) == 3 and all(len(x) <= 4000 for x in parts)
    assert "\n".join(parts) == text
    assert bot.split_message("y" * 9000) == ["y" * 4000, "y" * 4000, "y" * 1000]
    # a huge line after short ones: the short ones stay first (they were sent after it)
    assert bot.split_message("head\n" + "y" * 4500 + "\ntail") == ["head", "y" * 4000, "y" * 500 + "\ntail"]


def test_telegram_call_error_never_shows_the_token():
    class H:
        def post(self, url, **kw):
            raise OSError(f"connect failed: {url}")

    tg = channel.Telegram("123:SECRET", "c", http=H())
    with pytest.raises(RuntimeError) as e:
        tg.call("sendMessage", text="x")
    assert "SECRET" not in str(e.value) and e.value.__cause__ is None


def test_owner_chat_id_from_env_is_trimmed(monkeypatch, tmp_path):
    db = storage.connect(tmp_path / "o.db")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", " 12345\n")
    assert bot.owner(db) == "12345"
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100777")                  # a channel is not the owner
    assert bot.owner(db) is None
