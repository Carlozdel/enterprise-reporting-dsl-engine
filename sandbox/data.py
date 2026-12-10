"""Generates the fake company's data. The same seed always gives the same rows.

Some rows are awkward on purpose, because real data is and reports must cope: sales with no
customer, returns, a closed store, a new store with no sales, products that never sold, products
missing from some stores' stock, a vendor with no products, nulls, accents and apostrophes.
"""

import math
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from faker import Faker

FIRST_DAY = date(2023, 1, 1)
LAST_DAY = date(2025, 12, 31)

CUSTOMERS, PRODUCTS, VENDORS, SALES = 500, 80, 15, 20_000

_CENT = Decimal("0.01")

_STORES = [
    # name, region, city, state, opened, closed, square feet
    ("Boston Harbor", "EAST", "Boston", "MA", date(2012, 4, 14), None, 18_500),
    ("Manhattan Flagship", "EAST", "New York", "NY", date(2009, 9, 1), None, 42_000),
    ("Philadelphia Market", "EAST", "Philadelphia", "PA", date(2016, 3, 19), None, 16_200),
    ("Atlanta Peachtree", "SOUTH", "Atlanta", "GA", date(2014, 6, 7), None, 21_000),
    ("Miami Beach", "SOUTH", "Miami", "FL", date(2018, 11, 3), None, 14_800),
    ("Houston Galleria", "SOUTH", "Houston", "TX", date(2011, 8, 20), None, 27_500),
    ("Chicago Loop", "CENTRAL", "Chicago", "IL", date(2010, 5, 15), None, 31_000),
    ("St. Louis Arch", "CENTRAL", "St. Louis", "MO", date(2015, 2, 28), date(2024, 6, 30), 12_400),
    ("Denver Union", "WEST", "Denver", "CO", date(2017, 10, 7), None, 17_300),
    ("Seattle Pike", "WEST", "Seattle", "WA", date(2013, 7, 13), None, 19_900),
    ("San Francisco Bay", "WEST", "San Francisco", "CA", date(2010, 11, 6), None, 24_600),
    ("Phoenix Desert Ridge", "WEST", "Phoenix", "AZ", date(2026, 1, 15), None, 20_000),
]

_CATALOG = {
    # category: (lowest price, highest price, product nouns)
    "FURNITURE": (80, 900, ["Desk", "Office Chair", "Bookcase", "Filing Cabinet", "Table"]),
    "ELECTRONICS": (25, 1200, ["Monitor", "Keyboard", "Headset", "Webcam", "Printer"]),
    "SUPPLIES": (3, 40, ["Notebook", "Pen Set", "Stapler", "Paper Ream", "Binder"]),
    "LIGHTING": (20, 250, ["Desk Lamp", "Floor Lamp", "LED Panel", "Clip Light"]),
    "KITCHEN": (10, 350, ["Coffee Maker", "Kettle", "Mug Set", "Water Filter"]),
}
_LINES = ["Classic", "Compact", "Pro", "Eco", "Studio", "Executive"]

_VENDOR_COUNTRIES = ["US", "US", "US", "CA", "MX", "DE", "CN", "CN", "VN", "SE"]


@dataclass(frozen=True)
class Table:
    columns: tuple[str, ...]
    rows: list[tuple[Any, ...]]


def generate(seed: int = 2024) -> dict[str, Table]:
    rng = random.Random(seed)
    fake = Faker("en_US")
    fake.seed_instance(seed)

    vendors = _vendors(rng, fake)
    stores = _stores()
    customers = _customers(rng, fake)
    products = _products(rng)
    return {
        "vendors": vendors,
        "store": stores,
        "customers": customers,
        "products": products,
        "stock": _stock(rng, stores, products),
        "sales": _sales(rng, stores, customers, products),
    }


def _money(value: float | Decimal) -> Decimal:
    return Decimal(value).quantize(_CENT, ROUND_HALF_UP)


def _day_between(rng: random.Random, first: date, last: date) -> date:
    return first + timedelta(days=rng.randrange((last - first).days + 1))


def _vendors(rng: random.Random, fake: Faker) -> Table:
    rows = []
    for vendor_id in range(1, VENDORS + 1):
        name = fake.unique.company()
        if vendor_id == 4:
            name = "Möbel Krüger GmbH"
        updated = datetime(2025, 1, 1) + timedelta(seconds=rng.randrange(364 * 86_400))
        rows.append(
            (
                vendor_id,
                name,
                "DE" if vendor_id == 4 else rng.choice(_VENDOR_COUNTRIES),
                None if vendor_id % 6 == 0 else f"orders@vendor{vendor_id:02d}.example.com",
                rng.choice([5, 7, 10, 14, 21, 30, 45]),
                None if vendor_id >= VENDORS - 1 else round(rng.uniform(2.5, 5.0), 1),
                updated,
            )
        )
    columns = ("vendor_id", "vendor_name", "country", "contact_email", "lead_days", "rating")
    return Table((*columns, "updated_at"), rows)


def _stores() -> Table:
    columns = ("store_name", "region", "city", "state", "open_date", "close_date", "sq_feet")
    return Table(
        ("store_id", *columns), [(number, *store) for number, store in enumerate(_STORES, 1)]
    )


def _customers(rng: random.Random, fake: Faker) -> Table:
    rows = []
    for cust_id in range(1, CUSTOMERS + 1):
        business = rng.random() < 0.2
        name = fake.company() if business else fake.name()
        if cust_id == 7:
            business, name = False, "Siobhán O'Brien"
        rows.append(
            (
                cust_id,
                name,
                "BUSINESS" if business else "RETAIL",
                None if rng.random() < 0.12 else f"customer{cust_id:04d}@example.com",
                fake.city(),
                fake.state_abbr(include_territories=False, include_freely_associated_states=False),
                _day_between(rng, date(2015, 1, 1), LAST_DAY),
                Decimal(rng.randrange(5, 101) * 500).quantize(_CENT) if business else None,
            )
        )
    columns = ("cust_id", "cust_name", "cust_type", "email", "city", "state", "join_date")
    return Table((*columns, "credit_limit"), rows)


def _products(rng: random.Random) -> Table:
    names = [
        (category, f"{line} {noun}")
        for category, (_, _, nouns) in _CATALOG.items()
        for noun in nouns
        for line in _LINES
    ]
    rows = []
    for prod_id, (category, name) in enumerate(sorted(rng.sample(names, PRODUCTS)), 1):
        low, high, _ = _CATALOG[category]
        # Prices spread evenly on a ratio scale, so cheap products are the most common.
        price = _money(math.floor(math.exp(rng.uniform(math.log(low), math.log(high)))) + 0.99)
        rows.append(
            (
                prod_id,
                name,
                category,
                rng.randint(1, VENDORS - 1),  # the last vendor supplies nothing yet
                price,
                _money(price * Decimal(rng.randrange(45, 76)) / 100),
                _day_between(rng, date(2018, 1, 1), date(2024, 12, 31)),
                "N" if rng.random() < 0.1 else "Y",
            )
        )
    columns = ("prod_id", "prod_name", "category", "vendor_id", "list_price", "unit_cost")
    return Table((*columns, "launch_date", "active"), rows)


def _stock(rng: random.Random, stores: Table, products: Table) -> Table:
    rows = []
    for store in stores.rows:
        if store[6] is not None:  # closed
            continue
        for product in products.rows:
            if rng.random() < 0.1:
                continue
            reorder_level = rng.choice([5, 10, 20, 40])
            on_hand = 0 if rng.random() < 0.05 else rng.randrange(reorder_level * 6)
            counted = None if rng.random() < 0.15 else _day_between(rng, date(2025, 7, 1), LAST_DAY)
            rows.append((store[0], product[0], on_hand, reorder_level, counted))
    return Table(("store_id", "prod_id", "qty_on_hand", "reorder_level", "last_count"), rows)


def _sales(rng: random.Random, stores: Table, customers: Table, products: Table) -> Table:
    days = [FIRST_DAY + timedelta(days=n) for n in range((LAST_DAY - FIRST_DAY).days + 1)]
    sale_days = sorted(rng.choices(days, weights=[_demand(day) for day in days], k=SALES))

    # The last three products never sell. The rest range from best-sellers to slow movers.
    sellable = products.rows[:-3]
    popularity = [rng.paretovariate(1.3) for _ in sellable]

    rows = []
    for sale_id, day in enumerate(sale_days, 1):
        open_stores = [s for s in stores.rows if s[5] <= day and (s[6] is None or day <= s[6])]
        store = rng.choices(open_stores, weights=[s[7] for s in open_stores])[0]
        product = rng.choices(sellable, weights=popularity)[0]
        while product[6] > day:  # not launched yet
            product = rng.choices(sellable, weights=popularity)[0]

        customer = None
        if rng.random() >= 0.15:
            customer = rng.choice(customers.rows)
            if customer[6] > day:  # had not joined yet
                customer = None

        business = customer is not None and customer[2] == "BUSINESS"
        quantity = rng.randint(2, 25) if business else rng.choices([1, 2, 3, 4], [70, 18, 8, 4])[0]
        if rng.random() < 0.03:
            quantity = -1
        # Prices and costs were about 4% lower for each year further back.
        past = Decimal("0.96") ** (LAST_DAY.year - day.year)
        price, cost = _money(product[4] * past), _money(product[5] * past)
        percent = rng.choices([0, 5, 10, 20], [70, 12, 12, 6])[0]
        discount = _money(quantity * price * percent / 100)
        rows.append(
            (
                sale_id,
                day,
                store[0],
                customer[0] if customer else None,
                product[0],
                rng.choices(["STORE", "ONLINE", "PHONE"], [65, 30, 5])[0],
                quantity,
                price,
                cost,
                discount,
                quantity * price - discount,
            )
        )
    columns = ("sale_id", "sale_date", "store_id", "cust_id", "prod_id", "channel", "quantity")
    return Table((*columns, "unit_price", "unit_cost", "discount", "amount"), rows)


def _demand(day: date) -> float:
    """Busier each year, at weekends, and before the holidays."""
    growth = 1.12 ** (day.year - FIRST_DAY.year)
    weekend = 1.4 if day.weekday() >= 5 else 1.0
    season = {1: 0.8, 2: 0.85, 8: 1.15, 9: 1.1, 11: 1.5, 12: 1.8}.get(day.month, 1.0)
    return growth * weekend * season
