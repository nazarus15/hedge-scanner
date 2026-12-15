"""The owner's "I entered" flow: deal cache -> /start e_<anchor> -> tracked manual position -> /my, /exit."""

from datetime import UTC, datetime, timedelta

from crypto_arb import bot, storage, tracking
from crypto_arb.execution import for_owner, scale_plan

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def _plan(capital=400.0):
    return {"strategy": "reverse_hedge", "coin": "BTC", "scale": 1.0, "anchor": "d-0123abcd", "days": 17,
            "contract": {"venue": "polymarket", "market_id": "m", "key": "pm|m", "kind": "touch_down",
                         "level": 80000.0, "window_end": "2027-01-01T05:00:00+00:00", "title": "BTC dip 80k",
                         "url": "u"},
            "n": 500.0, "q": 0.5, "capital": capital, "profit_not_touched": 20.0, "profit_touched": 10.0,
            "min_profit": 10.0, "apr": 0.5, "recovery_level": None, "execution": "taker", "exits": [],
            "legs": [{"qty": 500.0, "est_cost_usd": 300.0, "est_fee_usd": 0.0, "outcome": "NO"},
                     {"qty": 0.5, "est_cost_usd": 100.0, "est_fee_usd": 0.0}],
            "limits": {"bet": 0.6, "opt": 200.0}, "filled": {"bet": True, "opt": True}}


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


def _db(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    db = storage.connect(tmp_path / "a.db")
    storage.cache_deals(db, [("d-0123abcd", "reverse_hedge|pm|m|opt", _plan())], NOW)
    return db


def test_scale_plan_only_down():
    half = scale_plan(_plan(), 200.0)
    assert half["capital"] == 200.0 and half["n"] == 250.0 and half["min_profit"] == 5.0
    assert half["legs"][0]["est_cost_usd"] == 150.0
    assert scale_plan(_plan(), 10_000.0)["capital"] == 400.0     # the book shown held no more


def _t(reply):
    return reply[0]


def test_enter_from_button_then_my_and_exit(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    tg = FakeTg([_msg(1, 42, "/start e_d-0123abcd")])
    assert bot.poll(db, tg, NOW) == 1
    assert storage.meta_get(db, "owner_chat") == "42"            # the first person becomes the owner
    assert "Веду <b>#1</b>" in tg.sent[0]["text"] and "+$10.00" in tg.sent[0]["text"]
    kb = tg.sent[0]["reply_markup"]["inline_keyboard"]
    assert [b.get("callback_data") for row in kb for b in row] == ["s:1", None, "a:1", "x:1"]
    row = storage.get_position(db, 1)
    assert row["source"] == "manual" and row["status"] == "open" and row["chat_id"] == "42"
    assert storage.all_positions(db) == []                        # not mixed with the auto paper ones
    assert bot.enter_url(db) == "https://t.me/arb_bot?start=e_"
    assert "вже ведеться: <b>#1</b>" in _t(bot.handle(db, "/start e_d-0123abcd", "42", NOW))
    storage.update_position(db, 1, mtm=3.5, now=NOW)
    assert "+$3.50" in _t(bot.handle(db, "/my", "42", NOW))
    assert "+$3.50" in _t(bot.handle(db, "/exit 1", "42", NOW))
    assert storage.get_position(db, 1)["status"] == "closed_manual"
    assert "Відкритих угод немає" in _t(bot.handle(db, "/my", "42", NOW))
    assert "уже закрита" in _t(bot.handle(db, "/exit 1", "42", NOW))


def test_buttons_close_with_confirmation_and_actual_pnl(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    bot.handle(db, "/start e_d-0123abcd", "42", NOW)
    storage.meta_set(db, "owner_chat", "42")
    press = {"update_id": 3, "callback_query": {"id": "q", "data": "x:1",
                                                "message": {"chat": {"id": 42, "type": "private"}}}}
    tg = FakeTg([press])
    bot.poll(db, tg, NOW)
    assert "Закрити <b>#1</b>" in tg.sent[-1]["text"]             # asks first
    assert storage.get_position(db, 1)["status"] == "open"
    assert tg.sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "y:1"
    assert "з фактичним" in _t(bot.handle(db, "/exit 1 9.80", "42", NOW))
    assert storage.get_position(db, 1)["pnl"] == 9.80
    db2 = _db(tmp_path / "b", monkeypatch)
    bot.handle(db2, "/start e_d-0123abcd", "42", NOW)
    assert "за поточною оцінкою" in _t(bot.press(db2, "y:1", NOW))
    assert "/amount 1" in _t(bot.handle(db2, "/start a_1", "42", NOW))


def test_amount_note_and_stats(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    bot.handle(db, "/enter d-0123abcd 100", "42", NOW)
    assert storage.get_position(db, 1)["plan"].count('"capital": 100.0') == 1
    storage.update_position(db, 1, mtm=1.0, now=NOW)
    assert "$800.00" in _t(bot.handle(db, "/amount 1 800", "42", NOW))   # up too: the owner's real amount
    p = storage.get_position(db, 1)
    assert p["mtm"] == 8.0 and '"filled": {"bet": true, "opt": true}' in p["plan"]
    assert "Додано" in _t(bot.handle(db, "/note 1 продав пут по 410", "42", NOW))
    storage.add_mark(db, 1, NOW, -2.0, 85000.0, 0.59, 190.0)
    storage.add_mark(db, 1, NOW + timedelta(hours=1), 8.0, 84000.0, 0.62, 205.0)
    t = _t(bot.handle(db, "/start s_1", "42", NOW + timedelta(days=1)))
    assert "Найкраще +$8.00 · найгірше −$2.00" in t
    assert "до рівня 80,000: <b>5.0%</b>" in t
    assert "NO: 0.6 → 0.62" in t and "продав пут" in t
    assert "Немає такої" in _t(bot.handle(db, "/stats 99", "42", NOW))


def test_enter_with_amount_and_strangers(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    tg = FakeTg([_msg(5, 42, "/enter d-0123abcd 100"), _msg(6, 7, "/my"), _msg(7, -100, "/my", "group")])
    assert bot.poll(db, tg, NOW) == 2
    assert '"capital": 100.0' in storage.get_position(db, 1)["plan"]
    assert tg.sent[1] == {"chat_id": "7", "text": "Це приватний бот.", "parse_mode": "HTML",
                          "disable_web_page_preview": True}
    assert storage.meta_get(db, "tg_offset") == "7"
    assert bot.poll(db, tg, NOW) == 0                             # offset: nothing handled twice


def test_unknown_deal_and_owner_from_env(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001")               # a channel id is not a person
    assert bot.owner(db) is None
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    assert bot.owner(db) == "42"
    assert "не знайдено" in _t(bot.handle(db, "/start e_d-ffffffff", "42", NOW))
    assert "/enter" in _t(bot.handle(db, "/help", "42", NOW))


def test_deal_cache_expires(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    storage.cache_deals(db, [], NOW + timedelta(hours=49))
    assert storage.get_deal(db, "d-0123abcd") is None


def test_owner_events_and_daily_status(tmp_path, monkeypatch):
    db = _db(tmp_path, monkeypatch)
    bot.handle(db, "/start e_d-0123abcd", "42", NOW)
    storage.meta_set(db, "owner_chat", "42")
    tg = FakeTg([])
    bot.notify(db, tg, [("42", for_owner("📄 paper #1 BTC: ТОРКНУЛОСЬ — опціон продано, P&L $+9.00"))], NOW)
    assert "продавай опціон зараз" in tg.sent[0]["text"] and "paper" not in tg.sent[0]["text"]
    assert tg.sent[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "s:1"
    assert "Мої угоди" in tg.sent[1]["text"]                      # 12:00 Kyiv: the daily status
    bot.notify(db, tg, [], NOW + timedelta(hours=1))
    assert len(tg.sent) == 2                                      # once a day


def test_tracking_stats_and_spark():
    assert tracking.spark([1.0]) == ""
    svg = tracking.spark([-1.0, 2.0, 3.0])
    assert "polyline" in svg and "var(--good)" in svg
