from __future__ import annotations

from bot.db.repository import Repository

SEED_CATALOG: list[tuple[str, list[dict[str, object]]]] = [
    (
        "🥛 Молочка",
        [
            {
                "name": "Молоко цельное 3,2–4%",
                "weight": "1 л",
                "vv_price": 11800,
                "description": "Натуральное цельное пастеризованное молоко без сухого молока.",
            },
            {
                "name": "Творог 5% рассыпчатый",
                "weight": "300 г",
                "vv_price": 16800,
                "description": "Нежный рассыпчатый творог из свежего молока.",
            },
            {
                "name": "Сырники классические",
                "weight": "240 г",
                "vv_price": 23600,
                "description": "Домашние сырники из 9% творога, 4 штуки в упаковке.",
            },
            {
                "name": "Йогурт греческий натуральный",
                "weight": "140 г",
                "vv_price": 9400,
                "description": "Густой белковый йогурт без сахара и добавок.",
            },
        ],
    ),
    (
        "🥐 Выпечка",
        [
            {
                "name": "Круассан на сливочном масле",
                "weight": "75 г",
                "vv_price": 13400,
                "description": "Слоёный хрустящий круассан с насыщенным сливочным вкусом.",
            },
            {
                "name": "Хлеб бездрожжевой на закваске",
                "weight": "400 г",
                "vv_price": 12200,
                "description": "Ароматный пшенично-ржаной хлеб с хрустящей корочкой.",
            },
            {
                "name": "Улитка с корицей",
                "weight": "110 г",
                "vv_price": 14600,
                "description": "Мягкая сдобная булочка с ароматной корицей.",
            },
        ],
    ),
    (
        "🍱 Готовая еда",
        [
            {
                "name": "Салат Цезарь с курицей",
                "weight": "210 г",
                "vv_price": 29800,
                "description": "Сочная куриная грудка, романо, пармезан, сухарики и фирменный соус.",
            },
            {
                "name": "Котлеты куриные с картофельным пюре",
                "weight": "280 г",
                "vv_price": 27400,
                "description": "Нежные котлеты из филе бедра с воздушным сливочным пюре.",
            },
            {
                "name": "Блинчики с мясом",
                "weight": "220 г",
                "vv_price": 24800,
                "description": "Тонкие домашние блины с начинкой из говядины и лука.",
            },
        ],
    ),
    (
        "🍓 Фрукты и ягоды",
        [
            {
                "name": "Манго Египет спелое",
                "weight": "500 г",
                "vv_price": 34000,
                "description": "Сладкое, сочное, ароматное манго — хит сезона.",
            },
            {
                "name": "Голубика свежая",
                "weight": "125 г",
                "vv_price": 26800,
                "description": "Крупная сладкая ягода в удобной коробочке.",
            },
            {
                "name": "Бананы спелые",
                "weight": "1 кг",
                "vv_price": 15800,
                "description": "Отборные сладкие бананы.",
            },
        ],
    ),
    (
        "🍰 Сладости",
        [
            {
                "name": "Торт «Маракуйя» муссовый",
                "weight": "450 г",
                "vv_price": 59000,
                "description": "Лёгкий сливочный мусс с яркой кислинкой маракуйи.",
            },
            {
                "name": "Пирожное «Картошка» классическое",
                "weight": "160 г",
                "vv_price": 18400,
                "description": "Классический десерт из бисквитной крошки с какао и сгущёнкой.",
            },
        ],
    ),
    (
        "🧃 Напитки",
        [
            {
                "name": "Морс клюквенный натуральный",
                "weight": "1 л",
                "vv_price": 19600,
                "description": "Сварен из цельной клюквы без консервантов.",
            },
            {
                "name": "Сок апельсиновый прямого отжима",
                "weight": "750 мл",
                "vv_price": 25400,
                "description": "100% свежевыжатый сок без добавления сахара.",
            },
        ],
    ),
]


async def seed_sample_catalog(repo: Repository) -> None:
    """Populate sample categories and products if the catalog is currently empty."""
    existing = await repo.list_categories(only_active=False)
    if existing:
        return

    for idx, (cat_name, products) in enumerate(SEED_CATALOG, start=1):
        cat = await repo.create_category(cat_name, sort_order=idx * 10)
        for p in products:
            vv_price = int(p["vv_price"])  # type: ignore[arg-type]
            await repo.create_product(
                category_id=cat.id,
                name=str(p["name"]),
                weight=str(p["weight"]),
                vv_price=vv_price,
                our_price=vv_price // 2,
                description=str(p.get("description", "")),
                image_url=str(p["image_url"]) if p.get("image_url") else None,
            )
