"""The guide page (site/arb/guide.html): how to use each venue of the scanner, step by step, with links.

Static text. Facts were checked on CHECKED against the venues' own help pages (as the search showed them)
and their public APIs (order sizes); what is not confirmed officially says so on the page.
"""

from __future__ import annotations

from html import escape
from pathlib import Path

from . import nav, strategies

CHECKED = "29.12.2026"

BETS = [
    {"id": "polymarket", "name": "Polymarket", "kind": "Ставки", "url": "https://polymarket.com/crypto",
     "lead": "Ринок ставок на блокчейні. Купуєш частки YES або NO за ціною від 0 до 1 долара; виграшна частка платить $1.",
     "access": ("warn", "Офіційна довідка обмежує лише Крим, Донецьку й Луганську області. Водночас українські "
                        "провайдери блокують сайт. Перевір правила для себе до внесення грошей."),
     "steps": ["Відкрий сайт і зареєструйся через пошту або криптогаманець.",
               "Натисни <b>Deposit</b> і поповни баланс (USDC або інший актив зі списку). Обов'язково звір мережу "
               "переказу: помилка в мережі може коштувати грошей. Першим надішли малу суму.",
               "Перейди на ставку за посиланням зі сканера: воно веде прямо на потрібну подію.",
               "Знайди рядок зі своїм рівнем. <b>↑</b> означає «торкнеться зверху», <b>↓</b> — «торкнеться знизу».",
               "Обери <b>No</b> (зворотний хедж) або <b>Yes</b>, як написано в плані угоди.",
               "Перемкни тип ордера з <b>Market</b> на <b>Limit</b>, введи ціну й кількість часток з плану.",
               "Відкриті ліміти видно під стаканом і на сторінці <b>Portfolio</b>. Там же їх скасовують."],
     "facts": [("Комісія", "Лімітка, що чекає в стакані, — без комісії. Ринковий ордер платить комісію, "
                           "найбільшу біля ціни 0.50. Точну суму видно у вікні ордера."),
               ("Що таке «торкнулось»", "Хвилинна свічка Binance дійшла до рівня: High для ↑, Low для ↓."),
               ("Розрахунок", "Через оракул UMA за правилами на сторінці ринку. Результат можна оскаржити, тоді "
                              "виплата затримується."),
               ("Вийти раніше", "Так: продай частки в стакан до розрахунку.")],
     "traps": ["Читай блок <b>Rules</b>: дедлайн там за нью-йоркським часом (ET).",
               "Рахується торкання після старту саме цього ринку, а не з початку місяця.",
               "Лімітка може виконатись частково. Опціон має відповідати тій кількості, що справді куплена."],
     "links": [("Довідка", "https://help.polymarket.com/en/"),
               ("Лімітні ордери", "https://help.polymarket.com/en/articles/13364444-limit-orders"),
               ("Комісії", "https://help.polymarket.com/en/articles/13364478-trading-fees"),
               ("Обмеження за країнами", "https://help.polymarket.com/en/articles/13364163-geographic-restrictions"),
               ("Як розраховують ринки", "https://docs.polymarket.com/concepts/resolution"),
               ("Продати раніше", "https://docs.polymarket.com/polymarket-learn/FAQ/sell-early")]},
    {"id": "kalshi", "name": "Kalshi", "kind": "Ставки", "url": "https://kalshi.com/category/crypto",
     "lead": "Регульована американська біржа контрактів на події. Контракт коштує від 1 до 99 центів і платить $1.",
     "access": ("risk", "Кілька довідників за осінь 2026 вказують Україну серед обмежених юрисдикцій Kalshi; один "
                        "пише лише про окуповані території. Офіційний список — у Member Agreement. Перевір його "
                        "до реєстрації: торгівля з обмеженої країни порушує угоду."),
     "steps": ["Перевір, чи дозволена твоя країна (посилання «Доступ з-за кордону» нижче).",
               "Зареєструйся і пройди перевірку особи.",
               "Поповни рахунок. З-за кордону доступні картка, криптовалюта і банківський переказ (wire).",
               "Відкрий серію за посиланням зі сканера і знайди свій рівень та дату.",
               "Обери <b>No</b> або <b>Yes</b>, потім <b>Limit order</b>; ціна вводиться в центах.",
               "Введи кількість контрактів з плану, перевір комісію у підсумку й підтвердь."],
     "facts": [("Комісія", "Ринковий ордер: 0.07 × кількість × ціна × (1 − ціна), округлено вгору до цента. "
                           "Лімітка, що чекала в стакані, дешевша; скасування безкоштовне."),
               ("Депозит", "Мінімум для більшості способів $10, для wire — $1,000. Картка може додати 2 %."),
               ("Що таке «торкнулось»", "Усереднене хвилинне значення індексу CF Benchmarks. Короткий прокол на "
                                        "одній біржі може не зарахуватись."),
               ("Вийти раніше", "Так: продай контракти в стакан.")],
     "traps": ["Джерело ціни не таке, як у Polymarket. Тому в парі між майданчиками один може зарахувати торкання, "
               "а другий ні.",
               "Дедлайн вказано за ET. Звір дату з другою ногою.",
               "Обсяг у стакані малий: велику суму одразу за ринком не купуй."],
     "links": [("Довідка", "https://help.kalshi.com/en/"),
               ("Доступ з-за кордону", "https://help.kalshi.com/en/articles/14026044-international-access-eligibility"),
               ("Комісії", "https://help.kalshi.com/en/articles/19008082-fees"),
               ("Тарифи (PDF)", "https://kalshi.com/docs/kalshi-fee-schedule.pdf"),
               ("Поповнення криптою", "https://help.kalshi.com/en/articles/13823799-crypto-deposits"),
               ("Поповнення карткою", "https://help.kalshi.com/en/articles/13823795-card-deposits"),
               ("Як торгувати: старт", "https://news.kalshi.com/p/how-to-trade-on-kalshi")]},
]

_REGIONS = ("Вторинні джерела вказують обмеження лише для окупованих територій України. Офіційний список звір під "
            "час реєстрації: він змінюється.")

OPTIONS = [
    {"id": "deribit", "name": "Deribit", "kind": "Опціони", "url": "https://www.deribit.com/options/BTC",
     "lead": "Найбільший вибір страйків і дат. Має найдовші опціони BTC та ETH, зараз до 31.12.2027.",
     "access": ("warn", _REGIONS),
     "steps": ["Зареєструйся, пройди перевірку особи й увімкни двофакторний захист.",
               "Поповни рахунок. Для опціонів <b>USDC</b> потрібен USDC, для звичайних BTC / ETH — сама монета.",
               "Відкрий опціон за посиланням зі сканера або обери монету, дату й страйк у таблиці.",
               "Ліворуч <b>Calls</b> (заробляють на рості), праворуч <b>Puts</b> (на падінні). Натисни на ціну <b>Ask</b>.",
               "Обери <b>Buy</b>, тип <b>Limit</b>, кількість з плану й ціну не вищу за план.",
               "Після покупки позиція видна у вкладці <b>Positions</b>. Продаж: та сама форма, <b>Sell</b> + "
               "<b>Reduce only</b>."],
     "facts": [("Комісія", "0.03 % від ціни монети, але не більше 12.5 % ціни опціону. Експірація: 0.015 %."),
               ("Розрахунок", "Щодня о 08:00 UTC, автоматично. Ціна — середнє індексу за 07:30–08:00."),
               ("Валюта", "BTC і ETH без позначки USDC рахуються в самій монеті. З позначкою <b>_USDC</b> — у доларах.")],
     "traps": ["Ціна звичайного опціону BTC показана в BTC. Сканер уже перевів її в долари.",
               "Опціон, оплачений у монеті, дешевшає в доларах разом із нею. Для хеджу зручніший <b>USDC</b>.",
               "Мінімум для XRP — 1,000 монет, для SOL і HYPE — 10."],
     "links": [("Опціони BTC", "https://www.deribit.com/options/BTC"),
               ("Опціони USDC", "https://www.deribit.com/options/USDC"),
               ("Комісії", "https://support.deribit.com/hc/en-us/articles/25944746248989-Fees"),
               ("Опціони в USDC: правила", "https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options"),
               ("Опціони в монеті: правила", "https://support.deribit.com/hc/en-us/articles/31424939096093-Inverse-Options"),
               ("Тестовий рахунок", "https://test.deribit.com/")]},
    {"id": "okx", "name": "OKX", "kind": "Опціони", "url": "https://www.okx.com/trade-option/btc-usd",
     "lead": "Довгі опціони BTC та ETH до 31.12.2027 і дуже малий мінімальний розмір.",
     "access": ("warn", _REGIONS),
     "steps": ["Зареєструйся і пройди перевірку особи.",
               "Поповни рахунок і переведи кошти в <b>Trading account</b>.",
               "Відкрий <b>Trade → Options</b> або посилання зі сканера.",
               "Обери дату вгорі, потім страйк. Ліворуч <b>Call</b>, праворуч <b>Put</b>.",
               "У вікні ордера обери <b>Buy</b>, <b>Limit</b> і введи ціну.",
               "Перерахуй кількість у <b>контракти</b>: 1 контракт BTC = 0.01 BTC, 1 контракт ETH = 0.1 ETH."],
     "facts": [("Комісія", "Залежить від рівня рахунку; для опціонів обмежена 7 % премії. Сканер рахує обережніше: "
                           "0.03 % ціни монети, максимум 12.5 % премії."),
               ("Розрахунок", "О 08:00 UTC у день експірації, автоматично."),
               ("Валюта", "BTC і ETH рахуються в монеті. SOL і HYPE — у доларах.")],
     "traps": ["Найчастіша помилка — ввести монети замість контрактів. Для 0.05 BTC потрібно 5 контрактів.",
               "<b>Simple options</b> — інший продукт з націнкою в ціні. Сканер рахує звичайний ланцюжок "
               "(<b>Options chain</b>)."],
     "links": [("Опціони BTC", "https://www.okx.com/trade-option/btc-usd"),
               ("Опціони ETH", "https://www.okx.com/trade-option/eth-usd"),
               ("Як почати", "https://www.okx.com/en-us/help/get-started-with-okx-options"),
               ("Що таке опціони", "https://www.okx.com/en-us/help/whats-options-trading"),
               ("Комісії", "https://www.okx.com/en-us/fees")]},
    {"id": "bybit", "name": "Bybit", "kind": "Опціони", "url": "https://www.bybit.com/trade/option/usdt/BTC",
     "lead": "Опціони в USDT на BTC, ETH, SOL, XRP, HYPE, DOGE. Дальні дати є лише для BTC та ETH.",
     "access": ("warn", _REGIONS),
     "steps": ["Зареєструйся, пройди перевірку особи й поповни <b>Unified Trading Account</b> у USDT.",
               "Увімкни <b>Cross Margin</b> або <b>Portfolio Margin</b>: з ізольованою маржею опціони не працюють.",
               "Відкрий <b>Derivatives → Options</b> або посилання зі сканера.",
               "Обери монету й дату. Ліворуч <b>Calls</b>, праворуч <b>Puts</b>. Натисни на контракт, далі <b>Go to Trade</b>.",
               "Обери <b>Buy</b>, <b>Limit</b>, ціну в USDT і кількість у монетах.",
               "Перевір, що в полі ціни стоїть саме ціна, а не <b>IV (%)</b>: вони перемикаються поруч."],
     "facts": [("Комісія", "Базовий рівень: 0.02 % лімітка, 0.03 % ринковий ордер; не більше 7 % ціни опціону."),
               ("Експірація", "0.015 % для BTC / ETH, 0.02 % для SOL, XRP, DOGE. Для денних опціонів і тих, що "
                              "згоріли, комісії немає."),
               ("Розрахунок", "О 08:00 UTC, автоматично, в USDT.")],
     "traps": ["Режим <b>Easy</b> ховає стакан. Для угод зі сканера бери режим <b>Pro</b>."],
     "links": [("Опціони BTC", "https://www.bybit.com/trade/option/usdt/BTC"),
               ("Як почати", "https://www.bybit.com/en/help-center/article/How-to-Get-Started-with-Options-Trading-on-Bybit"),
               ("Що таке опціони", "https://www.bybit.com/en/help-center/article/Introduction-to-Bybit-Options"),
               ("Комісії", "https://www.bybit.com/en/help-center/article/Bybit-Option-Fees-Explained")]},
    {"id": "binance", "name": "Binance", "kind": "Опціони", "url": "https://www.binance.com/en/eoptions/BTCUSDT",
     "lead": "Опціони в USDT, малий мінімальний розмір. Є BNB і DOGE, яких немає на Deribit та OKX.",
     "access": ("warn", _REGIONS),
     "steps": ["Зареєструйся і пройди перевірку особи.",
               "Відкрий <b>Derivatives → Options</b> і створи рахунок для опціонів.",
               "Переведи USDT зі <b>Spot</b> у гаманець <b>Options</b>.",
               "Відкрий посилання зі сканера, обери дату і страйк: <b>Calls</b> ліворуч, <b>Puts</b> праворуч.",
               "Обери <b>Buy</b>, <b>Limit</b>, ціну в USDT і кількість у монетах."],
     "facts": [("Комісія", "Довідка вказує 0.024 % ціни монети, не більше 10 % ціни опціону. Сканер рахує обережніше: 0.03 %."),
               ("Експірація", "0.015 %, лише якщо опціон виконався в плюс."),
               ("Розрахунок", "О 08:00 UTC, автоматично, в USDT.")],
     "traps": ["Стакани тонкі. Перевір, що продавець справді стоїть на потрібну кількість."],
     "links": [("Опціони BTC", "https://www.binance.com/en/eoptions/BTCUSDT"),
               ("Опціони ETH", "https://www.binance.com/en/eoptions/ETHUSDT"),
               ("Комісії", "https://www.binance.com/en/support/faq/detail/5326e5de61c34fed98abe28d2f175a23"),
               ("Характеристики контрактів", "https://www.binance.com/en-ZA/support/faq/binance-options-contract-specifications-cdee5d43b70d4d2386980d41786a8533"),
               ("Що таке опціони", "https://binance.com/en/support/faq/acc50814eb0f4beba3799643d8b7a0d4")]},
]

# Smallest order in coins, from the venues' APIs on CHECKED (Bybit / Binance: the owner's PC feed).
SIZES = (("", "BTC", "ETH", "SOL", "XRP", "HYPE", "BNB", "DOGE"),
         ("Deribit (USDC)", "0.01", "0.1", "10", "1,000", "10", "—", "—"),
         ("Deribit (у монеті)", "0.1", "1", "—", "—", "—", "—", "—"),
         ("OKX", "0.01", "0.1", "0.1", "—", "0.1", "—", "—"),
         ("Bybit", "0.01", "0.1", "1", "10", "1", "—", "100"),
         ("Binance", "0.01", "0.01", "0.01", "1", "—", "0.01", "10"))

FLOW = (("Перевір угоду", "Відкрий її на вкладці «Угоди». Подивись умови: ⛔ означає ризик, який треба зрозуміти до входу."),
        ("Звір ціни", "Відкрий обидва посилання. Ціни в стаканах мають бути не гірші за план."),
        ("Почни з лімітної ноги", "План каже, яка нога лімітна. Її став першою: вона може не виконатись, і тоді ти нічого не втратиш."),
        ("Одразу закрий другу", "Щойно перша виконалась, купуй другу на ту саму частку плану. Якщо обидві за ринком — роби їх одну за одною без паузи."),
        ("Запиши вхід", "«Мої угоди» → угода → «Зайти». Сайт почне стежити за позицією."),
        ("Вийди вчасно", "Торкнулось — продай опціон одразу. Не торкнулось — дочекайся виплати ставки."))

WORDS = (("NO / YES", "Ставка, що ціна не торкнеться / торкнеться рівня до дедлайну."),
         ("Put / Call", "Опціон, що дорожчає, коли ціна падає / росте."),
         ("Страйк", "Ціна, від якої опціон починає заробляти."),
         ("Експірація", "Момент розрахунку опціону. Має бути не раніше дедлайну ставки."),
         ("Премія", "Ціна опціону. Більше за неї покупець втратити не може."),
         ("Bid / Ask", "Ціна, за якою купують у тебе / продають тобі."),
         ("Limit / Market", "Ордер за твоєю ціною, що може чекати / одразу за ціною стакана."),
         ("Ліквідність", "Скільки можна купити, не зсунувши ціну."))

CSS = """
.g-lead{font-size:15px;color:var(--mute);max-width:75ch;margin:0 0 18px}
.g-flow{list-style:none;padding:0;margin:0;display:grid;grid-template-columns:repeat(3,1fr);gap:10px;counter-reset:s}
.g-flow li{counter-increment:s;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;font-size:14px}
.g-flow b{display:block;font-size:15px;margin-bottom:4px}.g-flow b::before{content:counter(s) ". ";color:var(--acc)}
.g-pick{display:grid;grid-template-columns:repeat(6,1fr);gap:10px}
.g-pick a{display:block;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:13px 14px;color:var(--fg)}
.g-pick a:hover{border-color:var(--acc);text-decoration:none}.g-pick b{display:block;font-size:15px}
.g-pick span{font-size:12px;color:var(--mute)}
.g-v{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px 22px;margin-top:16px}
.g-h{display:flex;justify-content:space-between;align-items:flex-start;gap:16px}
.g-h h2{font-size:21px;margin:0 0 4px;display:block}.g-h p{margin:0;color:var(--mute);font-size:14px;max-width:65ch}
.g-h .btn{flex:none;margin:0}
.g-ac{border-radius:9px;padding:10px 13px;margin:14px 0 0;font-size:14px;background:var(--warnbg)}
.g-ac.risk{background:var(--badbg)}.g-ac b{color:var(--warn)}.g-ac.risk b{color:var(--bad)}
.g-two{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);gap:26px;margin-top:4px}
.g-v h3{font-size:14px;margin:18px 0 8px}.g-steps{margin:0;padding-left:22px;font-size:14px}
.g-steps li{margin:0 0 8px;padding-left:4px}.g-steps li::marker{color:var(--acc);font-weight:600}
.g-facts{margin:0;font-size:14px}.g-facts dt{color:var(--mute);font-size:12px}.g-facts dd{margin:0 0 9px}
.g-traps{margin:0;padding-left:18px;font-size:14px}.g-traps li{margin-bottom:6px}
.g-links{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px;padding-top:14px;border-top:1px solid var(--line)}
.g-links a{font-size:13px;padding:6px 11px;border-radius:8px;background:var(--panel2);border:1px solid var(--line)}
.g-words{display:grid;grid-template-columns:repeat(2,1fr);gap:0 26px;margin:0;font-size:14px}
.g-words div{display:grid;grid-template-columns:130px 1fr;gap:12px;padding:8px 0;border-bottom:1px solid var(--line)}
.g-words dt{font-weight:600}.g-words dd{margin:0;color:var(--mute)}
@media(max-width:1000px){.g-pick{grid-template-columns:repeat(3,1fr)}.g-flow{grid-template-columns:repeat(2,1fr)}}
.mob .g-flow,.mob .g-two,.mob .g-words{grid-template-columns:minmax(0,1fr)}.mob .g-two{gap:0}
.mob .g-pick{grid-template-columns:repeat(2,1fr)}.mob .g-v{padding:16px}.mob .g-h{flex-direction:column}
.mob .g-h .btn{width:100%;justify-content:center}.mob .g-words div{grid-template-columns:105px 1fr}
"""


def _link(text: str, url: str, cls: str = "") -> str:
    c = f" class='{cls}'" if cls else ""
    return f"<a{c} href='{escape(url, quote=True)}' target=_blank rel=noopener>{escape(text)}</a>"


def _venue(v: dict) -> str:
    lvl, text = v["access"]
    steps = "".join(f"<li>{x}</li>" for x in v["steps"])
    facts = "".join(f"<dt>{escape(a)}</dt><dd>{b}</dd>" for a, b in v["facts"])
    traps = "".join(f"<li>{x}</li>" for x in v["traps"])
    links = "".join(_link(a, b) for a, b in v["links"])
    return (f"<section class=g-v id=sec-{v['id']}><div class=g-h><div><h2>{v['name']}</h2><p>{v['lead']}</p></div>"
            f"{_link('Відкрити ' + v['name'] + ' ↗', v['url'], 'btn')}</div>"
            f"<div class='g-ac {lvl}'><b>{'⛔' if lvl == 'risk' else '⚠️'} Доступ з України.</b> {text}</div>"
            f"<div class=g-two><div><h3>Як поставити</h3><ol class=g-steps>{steps}</ol></div>"
            f"<div><h3>Що треба знати</h3><dl class=g-facts>{facts}</dl><h3>Де помиляються</h3>"
            f"<ul class=g-traps>{traps}</ul></div></div><div class=g-links>{links}</div></section>")


def page(db=None) -> str:
    from .export import CSS as BASE  # noqa: PLC0415 - export imports this module
    from .export import FONTS

    flow = "".join(f"<li><b>{escape(a)}</b>{escape(b)}</li>" for a, b in FLOW)
    pick = "".join(f"<a href='#sec-{v['id']}'><b>{v['name']}</b><span>{v['kind']}</span></a>" for v in BETS + OPTIONS)
    words = "".join(f"<div><dt>{escape(a)}</dt><dd>{escape(b)}</dd></div>" for a, b in WORDS)
    head, *rows = SIZES
    size = ("<tr>" + "".join(f"<th{' class=l' if not x else ''}>{x or 'Біржа'}</th>" for x in head) + "</tr>"
            + "".join("<tr>" + "".join(f"<td{' class=l' if i == 0 else ''}>{x}</td>" for i, x in enumerate(r))
                      + "</tr>" for r in rows))
    sections = [("sec-strat", "Стратегії", None), ("sec-flow", "Порядок угоди", None), *((f"sec-{v['id']}", v["name"], None) for v in BETS + OPTIONS),
                ("sec-size", "Мінімальні розміри", None), ("sec-words", "Словник", None)]
    return f"""<!doctype html><html lang=uk><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Гайд · Crypto arb</title>
{FONTS}<style>{BASE}{nav.CSS}{CSS}{strategies.CSS}</style><script>{nav.JS}</script></head><body>
{nav.bar("guide", nav.counts(db) if db is not None else None)}{nav.sections(sections)}
<main><h2 class=ptitle>Гайд: стратегії та платформи</h2>
<p class=g-lead>Угода завжди має дві частини, які страхують одна одну: ставку (Polymarket або Kalshi) і опціон або другу ставку.
Спершу прочитай, як працюють стратегії, далі — кроки на кожній платформі.</p>
{strategies.html()}
<section id=sec-flow><h2>Порядок угоди</h2><ol class=g-flow>{flow}</ol></section>
<section id=sec-venues><h2>Платформи</h2><div class=g-pick>{pick}</div></section>
{"".join(_venue(v) for v in BETS)}
{"".join(_venue(v) for v in OPTIONS)}
<section id=sec-size><h2>Мінімальний розмір опціону, у монетах</h2><div class=tbl><table>{size}</table></div>
<p class=muted>З API бірж, {CHECKED}. «—» означає, що сканер там цю монету не торгує.</p></section>
<section id=sec-words><h2>Словник</h2><dl class=g-words>{words}</dl></section>
<p class=foot>Перевірено {CHECKED}. Комісії, правила та доступ змінюються: остаточні цифри дивись у вікні ордера.
Інструмент нічого не купує. Рішення і виконання — вручну.</p></main></body></html>"""


def write(db, out_dir: Path) -> None:
    (Path(out_dir) / "guide.html").write_text(page(db), encoding="utf-8")
