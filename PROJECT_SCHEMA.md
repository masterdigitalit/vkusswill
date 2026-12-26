# Архитектура и схема проекта `vkusvill-mini-shop-bot`

Документ описывает актуальную архитектуру, схему базы данных, потоки данных, REST API, реферальную систему, результаты аудита безопасности и дорожную карту улучшений Telegram-бота и Mini App мини-магазина продуктов со скидкой 50%.

---

## 1. Общая архитектура системы

Проект состоит из двух независимых Python-сервисов (`bot` и `webapp`), работающих поверх общей базы данных (`SQLite WAL` по умолчанию или `PostgreSQL`), и reverse-proxy `Caddy` с автоматическим HTTPS.

```mermaid
flowchart TD
    TGClient["Покупатель в Telegram"]
    TGAdmin["Администратор в Telegram"]

    subgraph Infra["Docker Compose (VPS)"]
        Caddy["Caddy 2 (TLS / Reverse Proxy :80 :443)"]
        WebApp["FastAPI Mini App (webapp.app :8000)"]
        Bot["Aiogram 3 Bot (bot.main / Long Polling)"]
        DB[("SQLite WAL / PostgreSQL (./data/bot.db)")]
        Uploads[("Локальные файлы (./data/uploads)")]
        Redis[("Redis FSM (опционально)")]
    end

    TGAPI["Telegram Bot API"]
    YK["ЮKassa API / Payments"]

    TGClient -->|"Сообщения / команды / deep link"| TGAPI
    TGAdmin -->|"Админ-команды / статусы"| TGAPI
    TGAPI <-->|"Long Polling"| Bot

    TGClient -->|"HTTPS Mini App + initData"| Caddy
    TGAdmin -->|"HTTPS Admin Mini App + initData"| Caddy
    Caddy -->|"reverse_proxy webapp:8000"| WebApp

    Bot -->|"SQLAlchemy Async"| DB
    WebApp -->|"SQLAlchemy Async"| DB
    WebApp -->|"Раздача /uploads"| Uploads
    Bot -.->|"Если задан REDIS_URL"| Redis

    WebApp -->|"Notification Bridge (aiogram Bot)"| TGAPI
    WebApp <-->|"Create / Verify Payment"| YK
    Bot <-->|"Telegram Payments"| YK
    YK -->|"POST /api/yookassa/webhook"| Caddy
```

### Ключевые архитектурные особенности
- **Единый слой доступа к данным**: оба процесса (`bot/main.py` и `webapp/app.py`) используют общие модели (`bot/db/models.py`), сессию (`bot/db/session.py`) и репозиторий (`bot/db/repository.py`).
- **Денежные суммы в копейках**: все цены, доставки, скидки, комиссии, бонусы и прибыль хранятся как `INTEGER` в копейках (исключает ошибки округления `float`).
- **Устойчивый FSM**: состояния Telegram-бота сохраняются в таблице `fsm_states` (или в Redis при задании `REDIS_URL`) и переживают перезапуск контейнера.
- **SQLite WAL + Foreign Keys**: для SQLite автоматически включаются `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000` для безопасной конкурентной работы контейнеров `bot` и `webapp`.

---

## 2. Структура проекта и модулей

| Путь | Назначение |
| :--- | :--- |
| `bot/main.py` | Точка входа Telegram-бота (`aiogram 3`, регистрация middleware, роутеров, FSM storage, глобального `on_error`) |
| `bot/config.py` | Конфигурация `pydantic-settings` (`.env`: токены, админы, БД, ЮKassa, флаги безопасности) |
| `bot/middlewares.py` | `DbSessionMiddleware` — инжект `session`, `repo`, `settings` в каждый апдейт |
| `bot/states.py` | Группы FSM-состояний (`SearchState`, `CheckoutState`, `AdminCategoryState`, `AdminProductState`, `AdminOrderState`, `AdminSettingsState`, `AdminReferralState`) |
| `bot/db/models.py` | ORM-модели SQLAlchemy 2.0 + `StrEnum` статусов, способов доставки/оплаты и типов реф. транзакций |
| `bot/db/session.py` | Фабрика async-движка, SQLite PRAGMA, идемпотентные авто-миграции столбцов и индексов |
| `bot/db/storage.py` | `SQLAlchemyStorage` — реализация `BaseStorage` aiogram поверх таблицы `fsm_states` |
| `bot/db/repository.py` | Бизнес-логика и CRUD: настройки, пользователи, рефералы, каталог, корзина, заказы, пересчёт прибыли, статистика |
| `bot/handlers/customer.py` | Покупательские хендлеры: `/start` (с `ref_<CODE>`), `/ref`, каталог, поиск, корзина, «Мои заказы», «Помощь» |
| `bot/handlers/checkout.py` | 7-шаговый мастер оформления заказа, списание реф. бонусов, блокировка двойного клика, Telegram Payments |
| `bot/handlers/admin.py` | Админ-панель `/admin`: категории, товары, заказы, «нет в наличии», «дом -> метро», рефералы и настройка %, настройки, статистика |
| `bot/keyboards/customer.py` | Inline/Reply клавиатуры покупателя |
| `bot/keyboards/admin.py` | Inline-клавиатуры админ-панели |
| `bot/services/notifications.py` | Уведомления админам (с обновлением карточки у всех админов при взятии заказа), покупателям и реферерам |
| `bot/services/yookassa.py` | Создание платежей (`create_yookassa_payment`) и серверная верификация (`fetch_yookassa_payment`) через SDK ЮKassa |
| `bot/utils/formatting.py` | Форматирование цен/процентов, HTML-экранирование, рендер карточек товаров и заказов, `edit_or_send` |
| `bot/utils/telegram_auth.py` | HMAC-SHA256 валидация `Telegram.WebApp.initData`, проверка URL изображений и magic bytes загружаемых файлов |
| `webapp/app.py` | FastAPI-приложение Mini App: REST API покупателя, рефералов, админки, вебхук ЮKassa, security headers |
| `webapp/seed.py` | Начальное наполнение каталога демо-товарами, если таблица категорий пуста |
| `webapp/static/index.html` | SPA-интерфейс Mini App (витрина, корзина, чекаут с бонусами, заказы, реферальный кабинет, админ-панель) |
| `webapp/static/pay.html` | Встроенная демо-страница оплаты (активна только при `ALLOW_DEMO_PAYMENT=true` / локальной разработке) |
| `tests/` | Автотесты репозитория, реферальной системы, криптографической авторизации и API |
| `Dockerfile`, `docker-compose.yml`, `Caddyfile` | Сборка и оркестрация сервисов `bot`, `webapp`, `caddy` |

> [!WARNING]
> **Артефакт PR #1 (`d4de563`) в корне репозитория:** в корень проекта были загружены 5 файлов-дубликатов (`app.py`, `index.html`, `models.py`, `repository.py`, `session.py`), содержащие доработку изображений категорий (`categories.image_url` и плитки каталога). Рабочие сервисы (`bot.main` и `webapp.app`) **не импортируют** эти корневые файлы. Рекомендуется перенести нужную логику в `bot/db/*` и `webapp/*`, после чего удалить дубликаты из корня.

---

## 3. Схема базы данных (ER-диаграмма)

```mermaid
erDiagram
    users ||--o{ users : "referred_by_id"
    users ||--o{ cart_items : "has"
    users ||--o{ orders : "places"
    users ||--o{ referral_transactions : "owns"
    categories ||--o{ products : "contains"
    products ||--o{ cart_items : "in_cart"
    products ||--o{ order_items : "referenced_by"
    orders ||--o{ order_items : "contains"
    orders ||--o{ order_admin_messages : "tracked_in"
    orders ||--o{ referral_transactions : "generates"

    users {
        int id PK
        bigint telegram_id UK
        string username
        string name
        string phone
        string referral_code UK
        int referred_by_id FK
        datetime referred_at
        int referral_balance "копейки"
        int referral_total_earned "копейки"
        float custom_referral_percent "персональный % или NULL"
        datetime created_at
    }

    categories {
        int id PK
        string name
        int sort_order
        bool is_active
    }

    products {
        int id PK
        int category_id FK
        string name
        text description
        string photo_file_id
        string image_url
        string weight
        int vv_price "копейки"
        int our_price "копейки"
        bool is_active
        datetime created_at
    }

    cart_items {
        int id PK
        int user_id FK
        int product_id FK
        int quantity
    }

    orders {
        int id PK
        string number UK "VV-1001"
        int user_id FK
        string status "new|accepted|purchased|in_delivery|completed|cancelled"
        string customer_name
        string customer_phone
        string delivery_type "metro|home"
        string address_or_metro
        string preferred_time
        text comment
        string payment_method "cash|online"
        string payment_status "pending|paid|refunded"
        int items_total "копейки"
        int delivery_cost "копейки"
        int bonus_used "копейки"
        int total_amount "копейки"
        bigint admin_id
        string yookassa_payment_id
        string yookassa_payment_type
        int yookassa_fee "копейки"
        int tax_amount "копейки"
        int buyout_cost "копейки"
        int delivery_expense "копейки"
        int referral_reward "копейки"
        float referral_percent_applied
        int net_profit "копейки"
        text cancel_reason
        datetime created_at
        datetime updated_at
    }

    order_items {
        int id PK
        int order_id FK
        int product_id FK
        string product_name
        int price "копейки"
        int quantity
        bool out_of_stock
    }

    order_admin_messages {
        int id PK
        int order_id FK
        bigint admin_telegram_id
        bigint message_id
    }

    referral_transactions {
        int id PK
        int user_id FK
        int source_user_id FK
        int order_id FK
        string tx_type "earn|spend|refund|admin_adjust"
        int amount "копейки со знаком"
        float percent_applied
        string note
        datetime created_at
    }

    settings {
        string key PK
        text value
    }

    fsm_states {
        string key PK
        string state
        text data "JSON"
    }
```

### Ключи таблицы `settings`
| Ключ | Значение по умолчанию | Назначение |
| :--- | :--- | :--- |
| `delivery_cost` | `9900` | Стоимость доставки до дома (копейки) |
| `orders_enabled` | `1` | Флаг приёма заказов (`1` / `0`) |
| `tax_rate` | `4.0` | Ставка налога (%) |
| `yookassa_fees` | JSON (`bank_card: 3.5`, `sbp: 0.7`, ...) | Комиссии ЮKassa по типам оплаты (%) |
| `referral_enabled` | `1` | Включение/выключение реферальной системы (`1` / `0`) |
| `referral_percent` | `5.0` | Общий реферальный процент (`0..50%`) |
| `referral_max_pay_percent` | `50.0` | Макс. доля стоимости товаров, оплачиваемая бонусами (`0..100%`) |
| `welcome_text` | HTML | Текст приветствия в `/start` |
| `help_text` | HTML | Текст раздела «Помощь» |

---

## 4. Жизненный цикл заказа и расчёт финансов

```mermaid
stateDiagram-v2
    [*] --> new : Создание заказа (списание бонусов при выборе)
    new --> accepted : Админ нажал "Взять в работу"
    new --> cancelled : Отмена клиентом или админом (возврат бонусов)
    accepted --> purchased : Выкуп товаров (ввод buyout_cost / OOS)
    accepted --> cancelled : Отмена админом (возврат бонусов)
    purchased --> in_delivery : Курьер выехал
    in_delivery --> completed : Заказ доставлен и оплачен (начисление реф. % рефереру)
    completed --> [*]
    cancelled --> [*]
```

### Формулы расчёта (все суммы в копейках)
- **Итого к оплате клиентом:**
  $$\text{total\_amount} = \max(0,\; \text{items\_total} - \text{bonus\_used}) + \text{delivery\_cost}$$
- **Реферальное вознаграждение рефереру (при переходе заказа в `completed`):**
  $$\text{reward\_base} = \max(0,\; \text{items\_total} - \text{bonus\_used}), \quad \text{referral\_reward} = \operatorname{round}\left(\text{reward\_base} \times \frac{p_{\text{eff}}}{100}\right)$$
  где $p_{\text{eff}} = \text{custom\_referral\_percent}$ (если задан у реферера) либо глобальный `referral_percent`.
- **Чистая прибыль заказа:**
  $$\text{net\_profit} = \text{total\_amount} - \text{yookassa\_fee} - \text{tax\_amount} - \text{buyout\_cost} - \text{delivery\_expense} - \text{referral\_reward}$$

---

## 5. Поток работы реферальной системы

```mermaid
sequenceDiagram
    actor Ref as Реферер (Партнёр)
    actor Friend as Новый клиент
    participant App as Бот / Mini App
    participant DB as База данных
    actor Admin as Администратор

    Ref->>App: Открывает "Рефералы" (/ref или Mini App)
    App->>DB: get_user_referral_summary()
    App-->>Ref: Ссылка t.me/bot?start=ref_CODE и код

    Friend->>App: Переход по ссылке / ввод кода
    App->>DB: bind_referrer(friend_id, CODE)
    Note over DB: Защита: не сам себе, нет цикла,<br/>привязка 1 раз, только до 1-го заказа
    App-->>Ref: Уведомление о новом реферале

    Friend->>App: Оформляет заказ
    App->>DB: create_order (атомарное списание бонусов если выбрано)
    Admin->>App: Переводит заказ в статус COMPLETED
    App->>DB: update_order_status(COMPLETED)
    Note over DB: Идемпотентное начисление<br/>UniqueConstraint(order_id, tx_type)
    App-->>Ref: Уведомление "+X ₽ (Y%)"
```

---

## 6. REST API Mini App (`webapp/app.py`)

| Метод | Эндпоинт | Доступ | Описание |
| :--- | :--- | :--- | :--- |
| `GET` | `/` | Публичный | SPA Mini App (`index.html`) |
| `GET` | `/pay/{order_id}` | Dev/Demo | Демо-форма оплаты (отключена, если `ALLOW_DEMO_PAYMENT=false`) |
| `GET` | `/api/catalog` | Опц. Auth | Каталог, категории, стоимость доставки, настройки реф. программы, `is_admin`, `referral_balance` |
| `GET` | `/api/orders` | User Auth | История заказов текущего пользователя |
| `GET` | `/api/orders/{order_id}` | Опц. Auth | Для владельца/админа — полный заказ; для постороннего — только статус/номер/сумма (без ПДн и прибыли) |
| `POST` | `/api/orders` | User Auth | Создание заказа (`create_order_from_items`, с поддержкой `use_bonus` и `referral_code`) |
| `POST` | `/api/orders/{order_id}/cancel` | User Auth | Отмена заказа в статусе `new` (+ автоматический возврат списанных бонусов) |
| `GET` | `/api/referral` | User Auth | Реферальный кабинет: ссылка, код, ставка %, баланс, приглашённые, история операций |
| `POST` | `/api/referral/apply` | User Auth | Привязка реферального кода пригласившего |
| `POST` | `/api/yookassa/webhook` | Verified YooKassa | Обработка `payment.succeeded` / `refund.succeeded` с проверкой статуса и суммы через API ЮKassa |
| `POST` | `/api/admin/upload` | Admin Auth | Загрузка фото товара (потоковый лимит 8 МБ + проверка magic bytes) |
| `GET` | `/api/admin/orders` | Admin Auth | Список заказов с фильтром и финансовой раскладкой |
| `POST` | `/api/admin/orders/{id}/take` | Admin Auth | Атомарное взятие заказа в работу |
| `POST` | `/api/admin/orders/{id}/status` | Admin Auth | Смена статуса заказа, ввод `buyout_cost`/`delivery_expense`, начисление реф. бонусов при `completed` |
| `POST` | `/api/admin/orders/{id}/items/{item_id}/oos` | Admin Auth | Переключение «нет в наличии» с пересчётом суммы и прибыли |
| `POST` | `/api/admin/orders/{id}/metro` | Admin Auth | Смена доставки «дом -> метро» с пересчётом суммы и прибыли |
| `GET/POST/PATCH/DELETE` | `/api/admin/products...` | Admin Auth | CRUD товаров с валидацией цен и URL изображений |
| `POST/PATCH` | `/api/admin/categories...` | Admin Auth | Создание и редактирование категорий |
| `GET` | `/api/admin/referrals` | Admin Auth | Сводная статистика реферальной программы и список партнёров |
| `PATCH` | `/api/admin/referrals/{user_id}` | Admin Auth | Установка или сброс персонального реферального процента пользователя |
| `GET/PATCH` | `/api/admin/settings` | Admin Auth | Чтение и изменение настроек магазина, комиссий ЮKassa, налогов и реферального процента |

> **Аутентификация Mini App:** клиент передаёт `X-Telegram-Init-Data` (`window.Telegram.WebApp.initData`). При активном `BOT_TOKEN` сервер проверяет подпись HMAC-SHA256 и срок годности (`auth_date <= 24 ч`). Фолбэк по `X-Telegram-Id` разрешён **только** в dev-режиме (когда не задан реальный `BOT_TOKEN` или явно выставлен `ALLOW_INSECURE_DEV_AUTH=true`).

---

## 7. Результаты аудита безопасности

### Критичные (Critical) — исправлено в текущем обновлении
1. **Обход авторизации админки и клиентов через подделку `X-Telegram-Id`** (`webapp/app.py`) — любой пользователь мог подставить чужой Telegram ID в заголовок или тело `POST /api/orders`; при пустом `ADMIN_IDS` админ-доступ выдавался всем.
   - *Исправлено:* внедрена HMAC-SHA256 валидация `X-Telegram-Init-Data` (`bot/utils/telegram_auth.py`), отказ по умолчанию при пустом `ADMIN_IDS`, строгий приоритет проверенного Telegram ID над телом запроса.
2. **Подделка оплаты через открытый вебхук `/api/yookassa/webhook`** (`webapp/app.py`, `webapp/static/pay.html`) — любой POST-запрос помечал заказ оплаченным без проверки в ЮKassa; встроенная страница `pay.html` собирала данные карт и слала фейковый вебхук из браузера.
   - *Исправлено:* при настроенных ключах ЮKassa каждый вебхук проверяется обратным запросом `Payment.find_one(payment_id)` (проверка статуса `succeeded`, `order_id` и суммы); демо-страница `/pay/{id}` и демо-вебхук отключены в продакшене по умолчанию (`ALLOW_DEMO_PAYMENT=false`).
3. **IDOR и утечка персональных данных / коммерческой тайны в `GET /api/orders/{order_id}`** (`webapp/app.py`) — перебором целочисленных ID раскрывались ФИО, телефоны, адреса, `buyout_cost` и `net_profit`.
   - *Исправлено:* финансовые метрики отдаются только админам (`include_financials=True`), персональные данные — только владельцу заказа и админам.

### Высокий риск (High) — исправлено в текущем обновлении
4. **Stored XSS в Mini App** (`webapp/static/index.html`, `webapp/static/pay.html`) — поля заказа (`customer_name`, `address_or_metro`, `comment`, `product_name` и др.) вставлялись в `innerHTML` без экранирования.
   - *Исправлено:* добавлены `escHtml()` и `safeUrl()` на все динамические подстановки и `is_safe_image_url()` на сервере.
5. **Небезопасная загрузка файлов (`POST /api/admin/upload`)** — чтение всего файла в RAM до проверки лимита 8 МБ и проверка только по расширению имени.
   - *Исправлено:* потоковое чтение чанками с ранним отсечением >8 МБ + проверка magic bytes (`JPEG`, `PNG`, `GIF`, `WEBP`).
6. **Отсутствие валидации статусов/цен и перезапись корзины бота** — `StatusUpdatePayload.status` принимал произвольные строки, `UpdateProductPayload` допускал отрицательные цены, `POST /api/orders` затирал постоянную корзину бота, а `max(Order.id) + 1001` имел гонку номеров заказов.
   - *Исправлено:* строгий `OrderStatus` enum, запрет переходов из `cancelled` и отмены `completed`, allowlist полей в `update_product`, `create_order_from_items`, генерация номера после `flush()` (`VV-{order.id + 1000}`), идемпотентность `on_successful_payment` и проверки в `on_pre_checkout`.

### Средний риск (Medium) — частично исправлено + рекомендации для продакшена
7. **SQLite блокировки и скрытие ошибок миграций** — *исправлено:* включены `PRAGMA journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`, инспекция столбцов вместо `except Exception: pass`; исправлен пересчёт прибыли при OOS и смене доставки на метро; добавлен предпросмотр HTML для `welcome_text` и `help_text`; скрыты `/docs` и `/openapi.json` по умолчанию (`ENABLE_DOCS=false`); добавлены HTTP security-заголовки.
8. **Рекомендуется выполнить на уровне инфраструктуры (VPS):**
   - Добавить непривилегированного пользователя (`USER appuser`) и `HEALTHCHECK` в `Dockerfile`.
   - В `Caddyfile` ограничить доступ к `/api/yookassa/webhook` по официальным IP-подсетям ЮKassa (`185.71.76.0/27`, `185.71.77.0/27`, `77.75.153.0/25`, `77.75.156.11`, `77.75.156.35`, `77.75.154.128/25`, `2a02:5180::/32`) и задать `request_body { max_size 10MB }`.
   - Подключить rate-limiting (в Caddy или через `slowapi`/Redis) на `POST /api/orders`, `/api/referral/apply`, `/api/admin/upload`.
   - Удалить `webapp/static/pay.html` после подключения реального магазина ЮKassa, чтобы никогда не имитировать платёжную форму сбора карт на собственном домене (PCI DSS).

---

## 8. Дорожная карта улучшений (Product & Engineering)

1. **Продуктовые улучшения (рост конверсии и LTV):**
   - **Кнопка «Повторить заказ» в 1 клик** в истории заказов (бот + Mini App) — резко повышает повторные покупки в продуктовом e-commerce.
   - **Бесплатная доставка от порога чека** (например, от 1 500 ₽) и **выбор фиксированных слотов доставки** вместо свободного текста (удобнее группировать курьерские маршруты).
   - **Многоуровневые реферальные тиры** поверх уже внедрённого `custom_referral_percent` (автоматическое повышение ставки: 5% -> 7% от 5 активных друзей -> 10% от 15 друзей) + приветственный бонус приглашённому (Give & Get).
   - **Автовозвраты через ЮKassa SDK (`Refund.create`)** при отметке «Нет в наличии» или отмене оплаченного онлайн-заказа.
   - **Напоминание о брошенной корзине** через 2–4 часа (не чаще раза в сутки) с кнопкой быстрого перехода к оформлению.
2. **Инженерные улучшения:**
   - **Перенос фичи из 5 корневых файлов PR #1** (`categories.image_url` + бенто-плитки) в `bot/db/*` и `webapp/*` и очистка корня репозитория.
   - **Инициализация Alembic** для версионируемых миграций БД и переход на **PostgreSQL** при росте трафика.
   - **Единый сервисный слой (`OrderService`)** для устранения дублирования логики уведомлений между `bot/handlers/` и `webapp/app.py`.
   - **Эндпоинт `/health`** и автоматический бэкап SQLite (`sqlite3 .backup`) по cron.
