"""Strategies explained on the guide page: one round-number example each, no fees.

The profit of every outcome is computed from the legs (pay / get), never typed in; the test checks the same
examples against the scanner's own formulas (pricing.branches, scenarios.of, the sizing of futhedge).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html import escape

N = 1000            # contracts in every example: the bet pays $1,000


@dataclass
class Case:
    """One outcome: what each leg returns (same order as Strategy.legs; negative = paid)."""

    name: str
    get: list[float]
    note: str


@dataclass
class Strategy:
    key: str
    name: str
    risky: bool
    idea: str                       # the whole strategy in one or two sentences
    legs: list[tuple[str, float]]   # (what is bought, dollars paid; negative = received)
    cases: list[Case]
    beware: str
    scale: list[tuple[float, str, str]] = field(default_factory=list)   # (price, label, kind) for the ruler

    @property
    def paid(self) -> float:
        return sum(x for _, x in self.legs)

    def profit(self, c: Case) -> float:
        return sum(c.get) - self.paid


def futures_qty(n: float, bet: float, spot: float, level: float) -> float:
    return (n - bet) / abs(spot - level)


_FQ = futures_qty(N, 400, 50_000, 45_000)
_RR = 50_000 + 400 / _FQ            # the perp has earned what the bet cost

STRATEGIES = [
    Strategy("reverse_hedge", "Зворотний хедж", False,
             "Ставиш на те, що ціна <b>не дійде</b> до рівня, і купуєш опціон на випадок, якщо дійде. "
             "Це як здавати авто в оренду й одразу застрахувати його: оренда приносить гроші, страховка покриває аварію.",
             [("1,000 NO на «BTC впаде до 45,000» по $0.80", 800), ("Опціон Put 47,000 на 0.5 BTC", 150)],
             [Case("Ціна не дійшла до 45,000", [N, 0], "Ставка виграла $1,000. Опціон згорів."),
              Case("Ціна впала до 45,000", [0, 0.5 * (47_000 - 45_000)],
                   "Ставка програла. Опціон дає право продати по 47,000, коли ринок уже 45,000: "
                   "різниця $2,000 × 0.5 BTC = $1,000.")],
             "Після торкання опціон треба продати <b>одразу</b>. Якщо ціна відскочить угору, він подешевшає, "
             "а ставка вже програна.",
             [(45_000, "рівень ставки", "lvl"), (47_000, "страйк опціону", "opt"), (50_000, "ціна зараз", "now")]),
    Strategy("cross_venue", "Між майданчиками", False,
             "Та сама подія коштує по-різному на двох сайтах. Купуєш <b>YES</b> там, де він дешевший, і <b>NO</b> на другому. "
             "Якщо правила однакові, одна з двох ставок завжди виграє.",
             [("1,000 YES «BTC впаде до 45,000» на Polymarket по $0.30", 300), ("1,000 NO на те саме на Kalshi по $0.65", 650)],
             [Case("Ціна впала до 45,000", [N, 0], "Виграв YES на Polymarket."),
              Case("Ціна не дійшла до 45,000", [0, N], "Виграв NO на Kalshi.")],
             "Сайти беруть ціну з різних джерел. Перевір, що рівень і дедлайн однакові: якщо вони різні, "
             "можуть програти обидві ставки."),
    Strategy("ladder", "Драбина", False,
             "Щоб упасти до 40,000, ціна спершу мусить пройти 45,000. Тому купуєш <b>YES</b> на ближчий рівень і <b>NO</b> "
             "на дальший. Щонайменше одна ставка завжди виграє.",
             [("1,000 YES на «впаде до 45,000» по $0.20", 200), ("1,000 NO на «впаде до 40,000» по $0.75", 750)],
             [Case("Не дійшла й до 45,000", [0, N], "Виграв NO на 40,000."),
              Case("Дійшла до 45,000, але не до 40,000", [N, N], "Виграли обидві ставки."),
              Case("Впала аж до 40,000", [N, 0], "Виграв YES на 45,000.")],
             "Обидві ставки мають бути на одному сайті, з одним джерелом ціни. Дедлайн YES не може бути раніше за дедлайн NO.",
             [(40_000, "рівень NO", "opt"), (45_000, "рівень YES", "lvl"), (50_000, "ціна зараз", "now")]),
    Strategy("digital_spread", "Ставка проти спреду", False,
             "Ставиш, що у вказаний момент ціна буде <b>нижче</b> за рівень, і береш пару опціонів, яка платить, коли вона "
             "<b>вище</b>. Важлива лише ціна в цей момент, а не весь шлях до нього.",
             [("1,000 NO на «BTC буде вище 52,000» по $0.60", 600), ("Купити Call 50,000 і продати Call 51,000, по 1 BTC", 350)],
             [Case("Нижче 50,000", [N, 0], "Ставка виграла, опціони згоріли."),
              Case("Між 51,000 і 52,000", [N, 51_000 - 50_000], "Платять і ставка, і опціони."),
              Case("Вище 52,000", [0, 51_000 - 50_000], "Ставка програла. Пара опціонів дає різницю страйків: $1,000.")],
             "Обидва опціони мають закінчуватись у той самий момент, що й ставка.",
             [(50_000, "купив Call", "opt"), (51_000, "продав Call", "opt"), (52_000, "рівень ставки", "lvl")]),
    Strategy("mirror_hedge", "Дзеркальний хедж", True,
             "Навпаки: ставиш, що ціна <b>дійде</b> до рівня, а ставку оплачуєш грошима від <b>проданого</b> опціону. "
             "Це не арбітраж: проданий опціон може коштувати тобі дорого.",
             [("1,000 YES «BTC виросте до 55,000» по $0.25", 250), ("Продати Call 56,000 на 1 BTC: отримуєш", -300)],
             [Case("Ціна не дійшла до 55,000", [0, 0], "Ставка програла, але гроші за опціон лишились тобі."),
              Case("Дійшла, опціон викуплено за $700", [N, -700], "Ставка дала $1,000, викуп забрав $700."),
              Case("Дійшла, опціон подорожчав до $1,200", [N, -1200], "Викуп дорожчий за виграш ставки.")],
             "Скільки коштуватиме викуп, наперед не знає ніхто. Без викупу збиток <b>не має межі</b>.",
             [(50_000, "ціна зараз", "now"), (55_000, "рівень ставки", "lvl"), (56_000, "продав Call", "opt")]),
    Strategy("futures_hedge", "Ставка + ф'ючерс", True,
             "Ставиш, що ціна <b>впаде</b> до рівня, і водночас ф'ючерсом заробляєш на <b>рості</b>. "
             "Ціна росте — заробляєш, падає — виходиш у нуль, стоїть — втрачаєш ставку.",
             [("1,000 YES «BTC впаде до 45,000» по $0.40", 400), (f"Ф'ючерс у лонг на {_FQ:g} BTC від 50,000", 0)],
             [Case(f"Ціна виросла до {_RR:,.0f}", [150, _FQ * (_RR - 50_000)],
                   "Ф'ючерс заробив $400 і окупив ставку. Її продаєш за те, що лишилось, наприклад за $150."),
              Case("Ціна впала до 45,000", [N, _FQ * (45_000 - 50_000)], "Ставка дала $1,000, ф'ючерс забрав $600. Вихід у нуль."),
              Case("Ціна стоїть до дедлайну", [0, 0], "Ставка згоріла, ф'ючерс нічого не дав.")],
             "Найгірший випадок — втрата всієї ставки. Ф'ючерс ще потребує застави й щодня бере або дає невелику плату (фандинг).",
             [(45_000, "рівень ставки", "lvl"), (50_000, "ціна зараз", "now"), (_RR, "вихід", "opt")]),
]

BASICS = (
    ("Ставка", "NO по $0.80",
     "Платиш 80 центів. Ціна не дійшла до рівня — отримуєш $1 і заробляєш 20 центів. Дійшла — втрачаєш 80 центів. "
     "YES працює навпаки."),
    ("Опціон Put", "Put 47,000",
     "Право продати BTC по 47,000. BTC упав до 45,000 — право варте $2,000. BTC не впав — втрачаєш лише те, що заплатив."),
    ("Опціон Call", "Call 50,000",
     "Право купити BTC по 50,000. BTC виріс до 52,000 — право варте $2,000. Не виріс — втрачаєш лише те, що заплатив."),
    ("Арбітраж", "$950 → $1,000",
     "Купуєш дві речі, з яких одна точно виплатить $1,000. Якщо разом вони коштують $950, то $50 твої за будь-якого результату."),
)

CSS = """
.g-base{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.g-base div{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;font-size:14px}
.g-base span{color:var(--mute);font-size:12px}.g-base b{display:block;font-size:17px;margin:2px 0 6px}
.st-tag{font-size:12px;font-weight:600;padding:3px 10px;border-radius:999px;background:var(--panel2);color:var(--good);
flex:none;border:1px solid var(--line)}.st-tag.r{color:var(--bad)}
.st-p{display:flex;justify-content:space-between;gap:14px;padding:7px 0;border-bottom:1px solid var(--line);font-size:14px}
.st-p b{white-space:nowrap;font-variant-numeric:tabular-nums}.st-p.t{border:0;font-weight:600}
.st-r{position:relative;height:62px;margin:16px 60px 0}.st-r::before{content:"";position:absolute;left:-40px;right:-40px;top:30px;
height:2px;background:var(--line)}
.st-r i{position:absolute;top:24px;width:14px;height:14px;border-radius:50%;margin-left:-7px;background:var(--mute);
border:3px solid var(--panel)}.st-r i.lvl{background:var(--warn)}.st-r i.opt{background:var(--acc)}
.st-r span{position:absolute;transform:translateX(-50%);white-space:nowrap;font-size:12px;color:var(--mute);top:44px}
.st-r b{position:absolute;transform:translateX(-50%);font-size:13px;top:2px;font-variant-numeric:tabular-nums}
.st-c{padding:11px 0;border-bottom:1px solid var(--line);font-size:14px}.st-c:last-child{border:0}
.st-c .h{display:flex;justify-content:space-between;gap:12px;font-weight:600}
.st-c .h span:last-child{white-space:nowrap;font-size:16px;font-variant-numeric:tabular-nums}
.st-c p{margin:3px 0 0;color:var(--mute);font-size:13px}
.st-w{margin:14px 0 0;font-size:14px;padding:10px 13px;border-radius:9px;background:var(--warnbg)}
.st-w>b:first-child{color:var(--warn)}
@media(max-width:1000px){.g-base{grid-template-columns:repeat(2,1fr)}}
.mob .g-base{grid-template-columns:minmax(0,1fr)}.mob .st-r{margin:16px 44px 0}
"""


def money(x: float, sign: bool = False) -> str:
    x = round(x) or 0
    return ("−" if x < 0 else "+" if sign and x > 0 else "") + f"${abs(x):,}"


def _ruler(st: Strategy) -> str:
    if not st.scale:
        return ""
    out = []
    for i, (px, label, kind) in enumerate(st.scale):      # the order of the prices, not to scale
        x = f"left:{i / (len(st.scale) - 1):.1%}"
        out.append(f"<b style='{x}'>{px:,.0f}</b><i class={kind} style='{x}'></i><span style='{x}'>{escape(label)}</span>")
    return f"<div class=st-r>{''.join(out)}</div>"


def card(st: Strategy) -> str:
    legs = "".join(f"<div class=st-p><span>{escape(a)}</span><b>{money(-x, True) if x < 0 else money(x)}</b></div>"
                   for a, x in st.legs)
    total = (f"<div class='st-p t'><span>Разом витрачено</span><b>{money(st.paid)}</b></div>" if st.paid >= 0 else
             f"<div class='st-p t'><span>Разом отримано на старті</span><b>{money(-st.paid, True)}</b></div>")
    cases = "".join(
        f"<div class=st-c><div class=h><span>{escape(c.name)}</span><span class={_cls(st.profit(c))}>"
        f"{money(st.profit(c), True)}</span></div><p>{escape(c.note)}</p></div>" for c in st.cases)
    tag = "Ризик, лише симуляція" if st.risky else "Арбітраж"
    return (f"<section class=g-v id=st-{st.key}><div class=g-h><div><h2>{escape(st.name)}</h2><p>{st.idea}</p></div>"
            f"<span class='st-tag{' r' if st.risky else ''}'>{tag}</span></div>{_ruler(st)}"
            f"<div class=g-two><div><h3>Що купуєш</h3>{legs}{total}</div>"
            f"<div><h3>Чим закінчиться</h3>{cases}</div></div>"
            f"<div class=st-w><b>Обережно.</b> {st.beware}</div></section>")


def _cls(x: float) -> str:
    return "good" if x > 0.5 else "bad" if x < -0.5 else "muted"


def html() -> str:
    base = "".join(f"<div><span>{escape(a)}</span><b>{escape(b)}</b>{escape(c)}</div>" for a, b, c in BASICS)
    return (f"<section id=sec-strat><h2>Стратегії простими словами</h2><div class=g-base>{base}</div>"
            "<p class=muted>Числа в прикладах круглі, ціни вигадані, комісії не враховано. Реальні суми з комісіями дивись "
            f"у картці угоди.</p></section>{''.join(card(s) for s in STRATEGIES)}")
