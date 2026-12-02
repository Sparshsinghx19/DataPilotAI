"""Synthetic datasets for the M4.1 data intelligence tests and evaluation.

Seeded and deterministic. Each dataset states the findings that are true by construction
(``expect``) and the claims that would be false (``forbid``), so detection quality is measured as
precision/recall instead of eyeballed. ``TUNED`` datasets were used while building the analysis;
``HOLDOUT`` datasets were written separately and only ever evaluated, never tuned against.
"""

from __future__ import annotations

import csv
import io
import random
from collections.abc import Callable
from dataclasses import dataclass, field

Row = dict[str, object]


@dataclass(frozen=True)
class Synthetic:
    name: str
    rows: list[Row]
    types: dict[str, str]  # column -> spec type as M1 would infer it
    expect: set[str] = field(default_factory=set)  # finding ids that must be reported
    forbid: set[str] = field(default_factory=set)  # finding ids that must not be reported
    # (objective, recommendation ids that must / must not appear as transformations)
    rec_expect: dict[str, set[str]] = field(default_factory=dict)
    rec_forbid: dict[str, set[str]] = field(default_factory=dict)

    def csv(self) -> str:
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=list(self.types), lineterminator="\n")
        writer.writeheader()
        for row in self.rows:
            writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
        return out.getvalue()


def _sales(n: int = 1000, seed: int = 7, coincidental: bool = False) -> list[Row]:
    rng = random.Random(seed)
    regions = ["North", "South", "East", "West"]
    reps = ["Ann", "Bob", "Cy", "Dee", "Eve"]
    labels = [f"{r}-{s}" for r in regions for s in reps]
    rows: list[Row] = []
    for _ in range(n):
        region, rep = rng.choice(regions), rng.choice(reps)
        qty, price = rng.randint(1, 20), round(rng.uniform(5, 100), 2)
        rows.append(
            {
                "Product_ID": rng.randint(1000, 1100),
                "Sale_Date": f"2024-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
                "Sales_Rep": rep,
                "Region": region,
                "Sales_Amount": round(qty * price, 2),
                "Quantity_Sold": qty,
                "Product_Category": rng.choice(["Toys", "Food", "Tools"]),
                "Unit_Cost": round(price * rng.uniform(0.4, 0.8), 2),
                "Unit_Price": price,
                "Customer_Type": rng.choice(["New", "Returning"]),
                "Discount": round(rng.uniform(0, 0.3), 2),
                "Payment_Method": rng.choice(["Card", "Cash", "Wire"]),
                "Sales_Channel": rng.choice(["Online", "Retail"]),
                # Same 20 distinct values either way; only the derived variant is a function of
                # Region and Sales_Rep.
                "Region_and_Sales_Rep": rng.choice(labels) if coincidental else f"{region}-{rep}",
            }
        )
    return rows


SALES_TYPES = {
    "Product_ID": "integer",
    "Sale_Date": "string",
    "Sales_Rep": "string",
    "Region": "string",
    "Sales_Amount": "float",
    "Quantity_Sold": "integer",
    "Product_Category": "string",
    "Unit_Cost": "float",
    "Unit_Price": "float",
    "Customer_Type": "string",
    "Discount": "float",
    "Payment_Method": "string",
    "Sales_Channel": "string",
    "Region_and_Sales_Rep": "string",
}


def _correlated(n: int = 600, seed: int = 3) -> list[Row]:
    rng = random.Random(seed)
    rows: list[Row] = []
    for i in range(n):
        height = rng.gauss(170, 10)
        rows.append(
            {
                "person_id": i + 1,
                "height_cm": round(height, 1),
                "weight_kg": round(height * 0.45 - 8 + rng.gauss(0, 2.0), 1),
                "city": rng.choice(["Oslo", "Rome", "Lima"]),
            }
        )
    return rows


def _hr(n: int = 800, seed: int = 11) -> list[Row]:
    rng = random.Random(seed)
    depts = {"Sales": "Commercial", "Marketing": "Commercial", "Eng": "Tech", "Ops": "Tech"}
    first = ["Ana", "Ben", "Chen", "Dina", "Eli", "Fay", "Gus", "Hana"]
    last = ["Kim", "Lee", "Moe", "Ng", "Ono", "Park", "Quinn"]
    rows: list[Row] = []
    for i in range(n):
        dept = rng.choice(list(depts))
        f, last_name = rng.choice(first), rng.choice(last)
        rows.append(
            {
                "employee_id": 10_000 + i,
                "first_name": f,
                "last_name": last_name,
                "full_name": f"{f} {last_name}",
                "department": dept,
                "dept_copy": dept,
                "division": depts[dept],
                "hire_date": f"20{rng.randint(10, 23)}-{rng.randint(1, 12):02d}-"
                f"{rng.randint(1, 28):02d}",
                "bonus_pct": round(rng.uniform(0, 0.2), 3),
                "country": "NO",
                "salary": None if rng.random() < 0.08 else round(rng.uniform(40_000, 90_000), 2),
            }
        )
    return rows


HR_TYPES = {
    "employee_id": "integer",
    "first_name": "string",
    "last_name": "string",
    "full_name": "string",
    "department": "string",
    "dept_copy": "string",
    "division": "string",
    "hire_date": "string",
    "bonus_pct": "float",
    "country": "string",
    "salary": "float",
}


def _nulls(n: int = 500, seed: int = 5) -> list[Row]:
    rng = random.Random(seed)
    rows: list[Row] = []
    for i in range(n):
        site = None if rng.random() < 0.1 else rng.choice(["A", "B", "C"])
        zone = rng.choice(["z1", "z2"])
        rows.append(
            {
                "reading_id": f"r{i:05d}",
                "site": site,
                "zone": zone,
                "site_zone": None if site is None else f"{site}/{zone}",
                "value": round(rng.uniform(0, 10), 3),
            }
        )
    return rows


# ---------------------------------------------------------------- held-out (never tuned)


def _orders(n: int = 1500, seed: int = 101) -> list[Row]:
    rng = random.Random(seed)
    cities = [("Austin", "TX"), ("Dallas", "TX"), ("Reno", "NV"), ("Boise", "ID"), ("Tulsa", "OK")]
    statuses = ["shipped", "Shipped", "pending", "cancelled"]
    rows: list[Row] = []
    for i in range(n):
        city, state = rng.choice(cities)
        qty, price = rng.randint(1, 9), round(rng.uniform(2, 60), 2)
        day = rng.randint(1, 28)
        ship = f"2023-{rng.randint(1, 12):02d}-{day:02d}" if i % 500 else "2023-02-30"
        rows.append(
            {
                "order_key": f"O-{i:06d}",
                "ship_date": ship,
                "status": rng.choice(statuses),
                "customer": rng.choice(["acme", " acme", "globex", "initech "]),
                "city": city,
                "state": state,
                "city_state": f"{city}, {state}",
                "qty": qty,
                "price": price,
                "amount": round(qty * price, 2),
                "tax_rate": 1.4 if i % 300 == 0 else round(rng.uniform(0, 0.1), 3),
                "product_and_color": rng.choice(["p1-red", "p2-blue", "p3-red", "p1-blue"]),
                "product": rng.choice(["p1", "p2", "p3"]),
                "color": rng.choice(["red", "blue"]),
                "discount": None if rng.random() < 0.1 else round(rng.uniform(0, 5), 2),
            }
        )
    rows.extend(dict(rows[k]) for k in range(5))  # five exact duplicate rows
    return rows


ORDERS_TYPES = {
    "order_key": "string",
    "ship_date": "string",
    "status": "string",
    "customer": "string",
    "city": "string",
    "state": "string",
    "city_state": "string",
    "qty": "integer",
    "price": "float",
    "amount": "float",
    "tax_rate": "float",
    "product_and_color": "string",
    "product": "string",
    "color": "string",
    "discount": "float",
}


def _sensors(n: int = 1200, seed: int = 202) -> list[Row]:
    rng = random.Random(seed)
    rows: list[Row] = []
    for i in range(n):
        temp_c = round(rng.uniform(-5, 35), 2)
        rows.append(
            {
                "device_id": f"dev{rng.randint(1, 40):03d}",
                "ts": f"2024-03-{rng.randint(1, 28):02d} "
                f"{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:00",
                "temp_c": temp_c,
                "temp_f": round(temp_c * 1.8 + 32, 2),
                "humidity_pct": round(rng.uniform(20, 90), 1),
                "firmware": "v2.1",
                "battery": round(rng.uniform(3.0, 4.2), 2) if i % 97 else 99.0,
                "label": rng.choice(["ok", "ok", "ok", "warn"]),
            }
        )
    return rows


SENSOR_TYPES = {
    "device_id": "string",
    "ts": "string",
    "temp_c": "float",
    "temp_f": "float",
    "humidity_pct": "float",
    "firmware": "string",
    "battery": "float",
    "label": "string",
}


def sales() -> Synthetic:
    return Synthetic(
        "sales_data",
        _sales(),
        SALES_TYPES,
        expect={
            "derived:Region_and_Sales_Rep",
            "semantic:Sale_Date",
            "arith:Sales_Amount=Quantity_Sold*Unit_Price",
        },
        forbid={"duplicate_rows", "derived:Sales_Rep", "derived:Region"},
        rec_expect={
            "sales_analysis": {"rec_drop_region_and_sales_rep", "rec_cast_sale_date"},
            "ml_features": {"rec_drop_region_and_sales_rep", "rec_leakage_quantity_sold"},
        },
        rec_forbid={"sales_analysis": {"rec_corr_unit_cost_unit_price"}},
    )


def sales_coincidental() -> Synthetic:
    return Synthetic(
        "sales_coincidental",
        _sales(coincidental=True),
        SALES_TYPES,
        expect={"composite_unconfirmed:Region_and_Sales_Rep"},
        forbid={"derived:Region_and_Sales_Rep"},
        rec_forbid={
            "sales_analysis": {"rec_drop_region_and_sales_rep"},
            "general_cleaning": {"rec_drop_region_and_sales_rep"},
        },
    )


def correlated() -> Synthetic:
    return Synthetic(
        "body_metrics",
        _correlated(),
        {"person_id": "integer", "height_cm": "float", "weight_kg": "float", "city": "string"},
        expect={"corr:height_cm|weight_kg"},
        forbid={"derived:weight_kg", "duplicate_column:weight_kg"},
        rec_forbid={
            "ml_features": {"rec_drop_weight_kg", "rec_drop_height_cm"},
            "general_cleaning": {"rec_drop_weight_kg", "rec_drop_height_cm"},
        },
    )


def hr() -> Synthetic:
    return Synthetic(
        "employees",
        _hr(),
        HR_TYPES,
        expect={
            "derived:full_name",
            "duplicate_column:dept_copy",
            "constant:country",
            "semantic:hire_date",
            "semantic:bonus_pct",
            "missing:salary",
            "fd:department->division",
        },
        forbid={"fd:employee_id->division", "derived:division"},
        rec_expect={
            "ml_features": {"rec_drop_id_employee_id", "rec_drop_full_name", "rec_missing_salary"},
            "reporting": {"rec_drop_dept_copy"},
        },
        rec_forbid={
            "reporting": {"rec_drop_id_employee_id"},
            "sales_analysis": {"rec_drop_id_employee_id"},
        },
    )


def nulls() -> Synthetic:
    return Synthetic(
        "sensor_sites",
        _nulls(),
        {
            "reading_id": "string",
            "site": "string",
            "zone": "string",
            "site_zone": "string",
            "value": "float",
        },
        expect={
            "derived:site_zone",
            "missing:site",
            "missing:site_zone",
            "co_missing:site|site_zone",
        },
        forbid={"fd:reading_id->site", "derived:reading_id"},
    )


def orders() -> Synthetic:
    return Synthetic(
        "orders",
        _orders(),
        ORDERS_TYPES,
        expect={
            "derived:city_state",
            "semantic:ship_date",
            "case:status",
            "whitespace:customer",
            "duplicate_rows",
            "percent_range:tax_rate",
            "arith:amount=qty*price",
            "missing:discount",
            "composite_unconfirmed:product_and_color",
        },
        forbid={"derived:product_and_color", "fd:order_key->city"},
        rec_expect={
            "sales_analysis": {
                "rec_drop_city_state",
                "rec_cast_ship_date",
                "rec_dedupe_rows",
                "rec_trim_text",
            },
        },
        rec_forbid={"sales_analysis": {"rec_drop_product_and_color"}},
    )


def sensors() -> Synthetic:
    return Synthetic(
        "sensor_readings",
        _sensors(),
        SENSOR_TYPES,
        expect={"semantic:ts", "constant:firmware", "corr:temp_c|temp_f", "outliers:battery"},
        forbid={"derived:temp_f", "duplicate_column:temp_f"},
        rec_expect={"forecasting": {"rec_cast_ts"}, "ml_features": {"rec_drop_firmware"}},
        rec_forbid={"forecasting": {"rec_drop_temp_f", "rec_drop_temp_c"}},
    )


TUNED: list[Callable[[], Synthetic]] = [sales, sales_coincidental, correlated, hr, nulls]
HOLDOUT: list[Callable[[], Synthetic]] = [orders, sensors]
