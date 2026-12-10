"""Generates the fake company's data: by default ten million sales lines.

There is nothing personal in it. Customers are a number, a type and a date; vendors, stores and
products have made-up labels. The same size and seed always give the same rows.

Some rows are awkward on purpose, because real data is and reports must cope: orders with no
customer, cancelled orders with no sales, returns, closed stores, stores with no sales yet, products
that never sold or are missing from some stores' stock, vendors with no products, and nulls.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np
import pyarrow as pa

FIRST_DAY, LAST_DAY = date(2021, 1, 1), date(2025, 12, 31)
DEFAULT_SALES = 10_000_000
BATCH_ORDERS = 500_000
_DAY = np.timedelta64(1, "D")

Array = np.ndarray[Any, np.dtype[Any]]

_REGIONS = ["EAST", "SOUTH", "CENTRAL", "WEST"]
_STORE_TYPES = ["FLAGSHIP", "MALL", "OUTLET", "EXPRESS"]
_COUNTRIES = ["US", "CA", "MX", "DE", "CN", "VN", "SE"]
_TIERS = ["BRONZE", "SILVER", "GOLD"]
_CHANNELS = ["STORE", "ONLINE", "PHONE"]
_LINES = ["Classic", "Compact", "Pro", "Eco", "Studio", "Executive"]
_CATALOG = {
    # category: (lowest price, highest price, product nouns)
    "FURNITURE": (80, 900, ["Desk", "Office Chair", "Bookcase", "Filing Cabinet", "Café Table"]),
    "ELECTRONICS": (25, 1200, ["Monitor", "Keyboard", "Headset", "Webcam", "Printer"]),
    "SUPPLIES": (3, 40, ["Notebook", "Pen Set", "Stapler", "Paper Ream", "Binder"]),
    "LIGHTING": (20, 250, ["Desk Lamp", "Floor Lamp", "LED Panel", "Artist's Lamp"]),
    "KITCHEN": (10, 350, ["Coffee Maker", "Kettle", "Mug Set", "Water Filter"]),
}


@dataclass(frozen=True)
class Sizes:
    """How many rows each table gets. Everything follows from the number of sales lines."""

    sales: int

    @property
    def customers(self) -> int:
        return max(self.sales // 20, 100)

    @property
    def products(self) -> int:
        return min(max(self.sales // 2_000, 60), 5_000)

    @property
    def stores(self) -> int:
        return min(max(self.sales // 20_000, 12), 500)

    @property
    def vendors(self) -> int:
        return min(max(self.products // 5, 12), 1_000)


class Company:
    """The small tables are ready at once. Orders and sales come in batches, to save memory."""

    def __init__(self, sales: int = DEFAULT_SALES, seed: int = 2024) -> None:
        self.sizes = Sizes(sales)
        self._seed = seed
        rng = np.random.default_rng(seed)
        self._make_vendors(rng)
        self._make_stores(rng)
        self._make_products(rng)
        self._make_customers(rng)
        self._make_stock(rng)
        self._plan_orders(rng)

    # --- small tables ------------------------------------------------------------------------

    def _make_vendors(self, rng: np.random.Generator) -> None:
        n = self.sizes.vendors
        year = np.datetime64("2025-01-01T00:00:00", "s")
        seconds = rng.integers(0, 364 * 86_400, n).astype("timedelta64[s]")
        rating = np.round(rng.uniform(2.5, 5.0, n), 1)
        unrated = np.arange(n) >= n - max(n // 50, 2)
        self.vendors = pa.table(
            {
                "vendor_id": _int(np.arange(1, n + 1)),
                "vendor_name": [f"Vendor {number:04d}" for number in range(1, n + 1)],
                "country": _pick(rng, _COUNTRIES, n, [30, 10, 10, 10, 25, 10, 5]),
                "lead_days": _int(rng.choice([5, 7, 10, 14, 21, 30, 45], n)),
                "rating": pa.array(rating, mask=unrated),
                "updated_at": pa.array(year + seconds),
            }
        )

    def _make_stores(self, rng: np.random.Generator) -> None:
        n = self.sizes.stores
        future = max(n // 50, 1)  # open after the last day of sales
        opened = np.sort(_days(rng, "2005-01-01", "2025-06-30", n))
        opened[:3] = np.minimum(opened[:3], np.datetime64("2010-01-01"))
        opened[n - future :] = np.sort(_days(rng, "2026-01-10", "2026-06-30", future))
        closed = np.full(n, np.datetime64("NaT", "D"), "datetime64[D]")
        for position in range(4, n - future, 11):
            earliest = max(opened[position], np.datetime64("2022-01-01"))
            closed[position] = earliest + np.timedelta64(int(rng.integers(30, 900)), "D")
        closed[closed > np.datetime64(LAST_DAY)] = np.datetime64("NaT", "D")
        size = rng.integers(40, 450, n) * 100

        self._store_opened, self._store_closed, self._store_size = opened, closed, size
        self.store = pa.table(
            {
                "store_id": _int(np.arange(1, n + 1)),
                "store_name": [f"Store {number:04d}" for number in range(1, n + 1)],
                "region": _pick(rng, _REGIONS, n, [35, 25, 20, 20]),
                "store_type": _pick(rng, _STORE_TYPES, n, [5, 45, 20, 30]),
                "open_date": pa.array(opened),
                "close_date": pa.array(closed),
                "sq_feet": _int(size),
            }
        )

    def _make_products(self, rng: np.random.Generator) -> None:
        n = self.sizes.products
        kinds = [(c, low, high, noun) for c, (low, high, ns) in _CATALOG.items() for noun in ns]
        chosen = rng.integers(0, len(kinds), n)
        lines = rng.integers(0, len(_LINES), n)
        low = np.array([kinds[k][1] for k in chosen], float)
        high = np.array([kinds[k][2] for k in chosen], float)
        # Spread evenly on a ratio scale, so cheap products are the most common.
        price = np.floor(low * (high / low) ** rng.random(n)).astype(np.int64) * 100 + 99
        cost = price * rng.integers(45, 76, n) // 100
        launched = np.sort(_days(rng, "2015-01-01", "2025-10-31", n))
        supplied_by = self.sizes.vendors - max(self.sizes.vendors // 50, 1)

        # From best-sellers to slow movers; one in thirty never sells.
        popularity = rng.pareto(1.3, n) + 0.2
        popularity[popularity > 60] = 60
        popularity[5::30] = 0

        self._price, self._cost = price, cost
        self._launched, self._popularity = launched, popularity
        self.products = pa.table(
            {
                "prod_id": _int(np.arange(1, n + 1)),
                "prod_name": [
                    f"{_LINES[line]} {kinds[kind][3]} {number:04d}"
                    for number, (line, kind) in enumerate(zip(lines, chosen, strict=True), 1)
                ],
                "category": [kinds[kind][0] for kind in chosen],
                "vendor_id": _int(rng.integers(1, supplied_by + 1, n)),
                "list_price": _money(price, 10),
                "unit_cost": _money(cost, 10),
                "launch_date": pa.array(launched),
                "active": _pick(rng, ["Y", "N"], n, [90, 10]),
            }
        )

    def _make_customers(self, rng: np.random.Generator) -> None:
        n = self.sizes.customers
        joined = np.sort(_days(rng, "2015-01-01", str(LAST_DAY), n))
        self._business = rng.random(n) < 0.2
        self._joined = joined
        self.customers = pa.table(
            {
                "cust_id": _int(np.arange(1, n + 1)),
                "cust_type": pa.array(np.where(self._business, "BUSINESS", "RETAIL")),
                "tier": pa.array(
                    np.array(_TIERS)[rng.choice(3, n, p=[0.6, 0.3, 0.1])], mask=rng.random(n) < 0.4
                ),
                "join_date": pa.array(joined),
            }
        )

    def _make_stock(self, rng: np.random.Generator) -> None:
        open_stores = np.flatnonzero(np.isnat(self._store_closed)) + 1
        store = np.repeat(open_stores, self.sizes.products)
        product = np.tile(np.arange(1, self.sizes.products + 1), len(open_stores))
        kept = rng.random(len(store)) >= 0.1
        store, product = store[kept], product[kept]
        n = len(store)
        level = rng.choice([5, 10, 20, 40], n)
        on_hand = np.where(rng.random(n) < 0.05, 0, rng.integers(0, level * 6))
        self.stock = pa.table(
            {
                "store_id": _int(store),
                "prod_id": _int(product),
                "qty_on_hand": _int(on_hand),
                "reorder_level": _int(level),
                "last_count": pa.array(
                    _days(rng, "2025-07-01", str(LAST_DAY), n), mask=rng.random(n) < 0.15
                ),
            }
        )

    # --- orders and sales --------------------------------------------------------------------

    def _plan_orders(self, rng: np.random.Generator) -> None:
        """Decide how many lines each order has, so that they add up to the requested total."""
        weights = np.array([2, 33, 26, 17, 10, 6, 3, 2, 1]) / 100  # 0 lines: cancelled
        guess = int(self.sizes.sales / (weights @ np.arange(9)) * 1.05) + 100
        lines = rng.choice(9, guess, p=weights).astype(np.int64)
        total = np.cumsum(lines)
        last = int(np.searchsorted(total, self.sizes.sales))
        lines = lines[: last + 1]
        lines[last] -= total[last] - self.sizes.sales

        days = np.arange(np.datetime64(FIRST_DAY), np.datetime64(LAST_DAY) + _DAY)
        demand = _demand(days)
        self._order_lines = lines
        self._order_days = np.sort(rng.choice(days, len(lines), p=demand / demand.sum()))
        self.orders_count = len(lines)

    def order_batches(self) -> Iterator[tuple[pa.Table, pa.Table]]:
        """Pairs of tables: some orders, and the sales lines that belong to them."""
        first_sale = 1
        for number, start in enumerate(range(0, self.orders_count, BATCH_ORDERS)):
            rng = np.random.default_rng([self._seed, number])
            orders, sales = self._batch(rng, start, first_sale)
            first_sale += sales.num_rows
            yield orders, sales

    def _batch(
        self, rng: np.random.Generator, start: int, first_sale: int
    ) -> tuple[pa.Table, pa.Table]:
        lines = self._order_lines[start : start + BATCH_ORDERS]
        day = self._order_days[start : start + BATCH_ORDERS]
        n = len(lines)
        order_id = np.arange(start + 1, start + n + 1)

        store = self._pick_stores(rng, day)
        channel = rng.choice(3, n, p=[0.65, 0.30, 0.05])
        # Business customers order four times as often. 15% of buyers are not identified.
        customer = _pick_started(rng, self._joined, np.where(self._business, 4.0, 1.0), day)
        anonymous = rng.random(n) < 0.15
        business = self._business[customer] & ~anonymous

        # One row per sales line from here on.
        of_order = np.repeat(np.arange(n), lines)
        m = len(of_order)
        line_day = day[of_order]
        product = _pick_started(rng, self._launched, self._popularity, line_day)
        quantity = np.where(
            business[of_order],
            rng.integers(2, 26, m),
            rng.choice([1, 2, 3, 4], m, p=[0.70, 0.18, 0.08, 0.04]),
        )
        quantity[rng.random(m) < 0.03] = -1
        # Prices and costs were about 4% lower for each year further back.
        years_ago = LAST_DAY.year - _year(line_day)
        past = 0.96**years_ago
        price = np.rint(self._price[product] * past).astype(np.int64)
        cost = np.rint(self._cost[product] * past).astype(np.int64)
        percent = rng.choice([0, 5, 10, 20], m, p=[0.70, 0.12, 0.12, 0.06])
        discount = np.rint(quantity * price * percent / 100).astype(np.int64)
        amount = quantity * price - discount

        cancelled = lines == 0
        delay = np.where(channel == 0, 0, rng.integers(0, 8, n))
        shipped = day + delay * _DAY
        last = np.datetime64(LAST_DAY)
        waiting = shipped > last
        status = np.select(
            [cancelled, waiting, (shipped + 5 * _DAY > last) & (channel != 0)],
            ["CANCELLED", "OPEN", "SHIPPED"],
            "DELIVERED",
        )
        total = np.rint(np.bincount(of_order, weights=amount, minlength=n)).astype(np.int64)

        channels = np.array(_CHANNELS)
        orders = pa.table(
            {
                "order_id": _int(order_id),
                "order_date": pa.array(day),
                "store_id": _int(store + 1),
                "cust_id": _int(customer + 1, missing=anonymous),
                "channel": pa.array(channels[channel]),
                "status": pa.array(status),
                "ship_date": pa.array(shipped, mask=cancelled | waiting),
                "line_count": _int(lines),
                "order_total": _money(total, 12),
            }
        )
        sales = pa.table(
            {
                "sale_id": _int(np.arange(first_sale, first_sale + m)),
                "order_id": _int(order_id[of_order]),
                "sale_date": pa.array(line_day),
                "store_id": _int(store[of_order] + 1),
                "cust_id": _int(customer[of_order] + 1, missing=anonymous[of_order]),
                "prod_id": _int(product + 1),
                "channel": pa.array(channels[channel[of_order]]),
                "quantity": _int(quantity),
                "unit_price": _money(price, 10),
                "unit_cost": _money(cost, 10),
                "discount": _money(discount, 12),
                "amount": _money(amount, 12),
            }
        )
        return orders, sales

    def _pick_stores(self, rng: np.random.Generator, day: Array) -> Array:
        """Larger stores sell more. Draw again wherever the store had already closed."""
        store = _pick_started(rng, self._store_opened, self._store_size, day)
        while True:
            closed = np.flatnonzero(self._store_closed[store] < day)  # False for NaT
            if len(closed) == 0:
                return store
            store[closed] = _pick_started(rng, self._store_opened, self._store_size, day[closed])


def _pick_started(rng: np.random.Generator, starts: Array, weights: Array, day: Array) -> Array:
    """For each day, a random position among those that had started by then.

    `starts` must be in ascending order.
    """
    running = np.concatenate([[0.0], np.cumsum(weights, dtype=float)])
    available = running[np.searchsorted(starts, day, side="right")]
    chosen: Array = np.searchsorted(running, rng.random(len(day)) * available, side="right") - 1
    return chosen


def _demand(days: Array) -> Array:
    """Busier each year, at weekends, and before the holidays."""
    year, month = _year(days), days.astype("datetime64[M]").astype(int) % 12 + 1
    weekday = (days.astype(int) + 3) % 7  # 1970-01-01 was a Thursday; Monday is 0
    season = np.ones(13)
    season[[1, 2, 8, 9, 11, 12]] = [0.8, 0.85, 1.15, 1.1, 1.5, 1.8]
    weekend = np.where(weekday >= 5, 1.4, 1.0)
    demand: Array = 1.12 ** (year - FIRST_DAY.year) * weekend * season[month]
    return demand


def _year(days: Array) -> Array:
    return days.astype("datetime64[Y]").astype(int) + 1970


def _days(rng: np.random.Generator, first: str, last: str, count: int) -> Array:
    start = np.datetime64(first, "D")
    length = (np.datetime64(last, "D") - start).astype(int) + 1
    days: Array = start + rng.integers(0, length, count) * _DAY
    return days


def _pick(rng: np.random.Generator, names: list[str], count: int, weights: list[int]) -> pa.Array:
    share = np.array(weights) / sum(weights)
    return pa.array(np.array(names)[rng.choice(len(names), count, p=share)])


def _int(values: Array, missing: Array | None = None) -> pa.Array:
    return pa.array(values.astype(np.int32), mask=missing)


def _money(cents: Array, digits: int) -> pa.Array:
    """Whole cents as an exact decimal column, without going through floating point."""
    low_and_high = np.stack([cents, cents >> 63], axis=1)  # the two halves of a 128-bit integer
    return pa.Array.from_buffers(
        pa.decimal128(digits, 2), len(cents), [None, pa.py_buffer(low_and_high.tobytes())]
    )
