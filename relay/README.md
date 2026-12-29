# Ретранслятор Bybit/Binance (безкоштовно, 24/7, без вашого ПК)

Сервери GitHub (США) не отримують відповіді від Bybit і Binance. Ця функція працює на Vercel у Франкфурті і
віддає скану лише **публічні ринкові дані опціонів** (GET, два хости, шляхи market-data, спільний токен).
Ордерів, ключів бірж і логінів немає.

## Налаштування (≈10 хв, один раз)
1. Придумайте довгий випадковий токен (наприклад, 40 символів з менеджера паролів). Нікуди його не комітьте.
2. https://vercel.com → Sign up through GitHub (тариф Hobby, безкоштовно, без картки).
3. Add New → Project → імпортуйте `nazarus15/hedge-scanner`.
   - **Root Directory:** `relay`
   - Framework: Other. Build/Output — без змін.
   - Environment Variables: `RELAY_TOKEN` = ваш токен.
   - Deploy.
4. Project → Settings → Functions → **Function Region: Frankfurt (fra1)** (якщо не підхопилось з `vercel.json`).
5. Скопіюйте домен проєкту, напр. `https://hedge-scanner-relay.vercel.app`.
6. GitHub → репозиторій → Settings → Secrets and variables → Actions → New repository secret:
   - `RELAY_URL` = `https://<домен>/api/get`
   - `RELAY_TOKEN` = той самий токен.

Наступний скан візьме Bybit/Binance через ретранслятор (у статусі джерел — `via relay`). Фід з ПК лишається
запасним: якщо ретранслятор не відповідає, а фід свіжий — скан бере фід.

## Живі ціни на сайті (`api/book.js`)
Віддає стакан одного ринку Kalshi сторінці сканера (Kalshi не відповідає чужим сайтам). Токена немає: дані
публічні. Натисніть на сторінці угод «Адреса для Kalshi» і введіть домен проєкту (Vercel → Domains).

## Перевірка
```bash
curl -s --compressed -H "x-relay-token: $RELAY_TOKEN" "https://<домен>/api/get?u=https://api.bybit.com/v5/market/time"
```
`401` — токен не той; `403`/`451` — біржа відмовила регіону: змініть Function Region (напр. `arn1` Стокгольм, `dub1` Дублін).

## Ліміти Hobby
Скан кожні ~5 хв робить кілька десятків запитів до цих бірж: ≈ 300 тис. викликів на місяць при ліміті
1 млн. Відповіді стиснуті gzip.
