"""
Generate AutoAssist's fake (synthetic) dataset.

Everything is seeded with 42, so every run produces the same files.
No real personal data is used anywhere: names come from the Faker library.

Run:  python data/generate.py
Writes: data/inventory.csv, data/staff.csv, data/staff_calendar.csv,
        data/leads_history.csv, data/customers.csv, data/lenders.csv
"""
import csv
import math
import os
import random

from faker import Faker

SEED = 42
HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# Vehicle catalog: ~25 popular models with realistic base prices and specs.
# (make, model, body_type, base_msrp_new, mpg, seats, cargo_cuft, tow_lbs, trims)
# ---------------------------------------------------------------------------
CATALOG = [
    # SUVs
    ("Toyota", "RAV4", "SUV", 30500, 30, 5, 37, 1500, ["LE", "XLE", "Limited"]),
    ("Honda", "CR-V", "SUV", 31000, 30, 5, 39, 1500, ["LX", "EX", "EX-L"]),
    ("Toyota", "Highlander", "SUV", 39500, 24, 8, 48, 5000, ["LE", "XLE", "Platinum"]),
    ("Honda", "Pilot", "SUV", 39000, 22, 8, 52, 5000, ["Sport", "EX-L", "Elite"]),
    ("Ford", "Explorer", "SUV", 38000, 23, 7, 47, 5300, ["Active", "ST-Line", "Platinum"]),
    ("Hyundai", "Tucson", "SUV", 28500, 28, 5, 38, 2000, ["SE", "SEL", "Limited"]),
    ("Kia", "Sorento", "SUV", 31500, 26, 7, 45, 3500, ["LX", "EX", "SX"]),
    ("Kia", "Telluride", "SUV", 37500, 23, 8, 46, 5000, ["LX", "EX", "SX"]),
    ("Subaru", "Outback", "SUV", 29500, 28, 5, 33, 2700, ["Base", "Premium", "Touring"]),
    ("Mazda", "CX-5", "SUV", 29000, 28, 5, 31, 2000, ["Select", "Preferred", "Signature"]),
    ("Chevrolet", "Equinox", "SUV", 28000, 28, 5, 30, 1500, ["LS", "LT", "RS"]),
    ("Jeep", "Grand Cherokee", "SUV", 40000, 22, 5, 37, 6200, ["Laredo", "Limited", "Overland"]),
    # Sedans
    ("Toyota", "Camry", "Sedan", 28500, 32, 5, 15, 0, ["LE", "SE", "XSE"]),
    ("Honda", "Accord", "Sedan", 29000, 32, 5, 17, 0, ["LX", "EX", "Touring"]),
    ("Honda", "Civic", "Sedan", 24500, 35, 5, 15, 0, ["LX", "Sport", "EX"]),
    ("Toyota", "Corolla", "Sedan", 22500, 35, 5, 13, 0, ["LE", "SE", "XSE"]),
    ("Hyundai", "Elantra", "Sedan", 22000, 36, 5, 14, 0, ["SE", "SEL", "Limited"]),
    ("Nissan", "Altima", "Sedan", 27000, 32, 5, 15, 0, ["S", "SV", "SL"]),
    # Trucks
    ("Ford", "F-150", "Truck", 40000, 20, 5, 52, 13000, ["XL", "XLT", "Lariat"]),
    ("Chevrolet", "Silverado 1500", "Truck", 39000, 20, 5, 63, 13300, ["WT", "LT", "LTZ"]),
    ("Ram", "1500", "Truck", 40500, 21, 5, 57, 12750, ["Tradesman", "Big Horn", "Laramie"]),
    ("Toyota", "Tacoma", "Truck", 33000, 21, 5, 39, 6500, ["SR", "SR5", "TRD Off-Road"]),
    ("Toyota", "Tundra", "Truck", 42000, 19, 5, 58, 12000, ["SR5", "Limited", "Platinum"]),
    # Minivans
    ("Honda", "Odyssey", "Minivan", 39000, 22, 8, 33, 3000, ["EX", "EX-L", "Touring"]),
    ("Toyota", "Sienna", "Minivan", 39500, 36, 8, 34, 3500, ["LE", "XLE", "Platinum"]),
    ("Chrysler", "Pacifica", "Minivan", 40000, 22, 7, 32, 3600, ["Touring", "Touring L", "Limited"]),
]

COLORS = ["White", "Black", "Silver", "Gray", "Blue", "Red", "Green", "Pearl White"]
COMMON_FEATURES = [
    "Apple CarPlay", "Android Auto", "Blind spot monitoring", "Adaptive cruise control",
    "Heated seats", "Sunroof", "Remote start", "Premium cabin air filter",
    "All-weather floor mats", "Power liftgate", "Roof rails",
]


def _vin(rng: random.Random) -> str:
    chars = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"
    return "".join(rng.choice(chars) for _ in range(17))


def make_inventory(rng: random.Random, n: int = 300):
    rows = []
    for i in range(n):
        make, model, body, base, mpg, seats, cargo, tow, trims = rng.choice(CATALOG)
        trim_idx = rng.choices([0, 1, 2], weights=[45, 35, 20])[0]
        trim = trims[trim_idx]
        condition = rng.choices(["New", "Used", "CPO"], weights=[40, 40, 20])[0]

        if condition == "New":
            year = rng.choice([2026, 2027])
            mileage = rng.randint(3, 40)
            price = base * (1 + 0.12 * trim_idx) * rng.uniform(0.98, 1.06)
            floor_ratio = rng.uniform(0.95, 0.97)
        else:
            year = rng.randint(2019, 2025) if condition == "Used" else rng.randint(2022, 2025)
            age = 2027 - year
            mileage = int(max(4000, age * rng.uniform(9000, 14000)))
            depreciation = 0.85 * (0.9 ** (age - 1))
            price = base * (1 + 0.12 * trim_idx) * depreciation * rng.uniform(0.95, 1.05)
            price -= (mileage - age * 12000) * 0.05  # high-mileage cars cost less
            if condition == "CPO":
                price *= 1.04
            floor_ratio = rng.uniform(0.92, 0.95)

        list_price = int(round(max(price, 9000) / 100.0) * 100 - 1)  # e.g. 31499
        floor_price = int(round(list_price * floor_ratio / 100.0) * 100)

        features = rng.sample(COMMON_FEATURES, k=rng.randint(3, 6))
        # Higher trims usually have leather; base trims cloth.
        has_leather = trim_idx == 2 or (trim_idx == 1 and rng.random() < 0.5)
        features.append("Leather seats" if has_leather else "Cloth seats")
        if seats >= 7:
            features.append("Third-row seating")
        if body == "Truck" or tow >= 5000:
            if rng.random() < 0.7:
                features.append("Tow package")
        if rng.random() < 0.6 and body != "Sedan":
            features.append("All-wheel drive")
        if model in ("RAV4", "Camry", "Sienna", "CR-V", "Accord") and rng.random() < 0.35:
            features.append("Hybrid powertrain")
            mpg_val = mpg + 10
        else:
            mpg_val = mpg

        days_on_lot = int(min(180, rng.expovariate(1 / 40))) + 1

        rows.append({
            "vin": _vin(rng),
            "stock_no": f"RB{1000 + i}",
            "year": year,
            "make": make,
            "model": model,
            "trim": trim,
            "body_type": body,
            "condition": condition,
            "mileage": mileage,
            "color": rng.choice(COLORS),
            "mpg": mpg_val,
            "seats": seats,
            "cargo_cuft": cargo,
            "tow_lbs": tow,
            "features": "; ".join(sorted(set(features))),
            "list_price": list_price,
            "floor_price": floor_price,
            "days_on_lot": days_on_lot,
        })
    return rows


def make_staff(fake: Faker):
    titles = ["Sales Consultant"] * 4 + ["Sales Manager"]
    return [{"rep_id": f"R{i + 1}", "name": fake.name(), "title": titles[i]} for i in range(5)]


def make_calendar(rng: random.Random, staff):
    """Hourly slots 9:00-18:00 for 14 days. Dates are stored as day offsets
    from 'today' so the calendar is always in the future when the app loads."""
    rows = []
    for day in range(14):
        for rep in staff:
            for hour in range(9, 18):
                rows.append({
                    "rep_id": rep["rep_id"],
                    "day_offset": day,
                    "hour": hour,
                    "is_booked": 1 if rng.random() < 0.35 else 0,
                })
    return rows


def make_leads_history(rng: random.Random, n: int = 1000):
    """Past leads with a 'converted' label. Patterns are planted on purpose so
    the lead-scoring model has something real to learn."""
    sources = ["Website chat", "Third-party listing", "Walk-in", "Referral", "Phone"]
    rows = []
    for i in range(n):
        source = rng.choice(sources)
        timeline = rng.choices(["This week", "This month", "1-3 months", "Just browsing"],
                               weights=[15, 30, 30, 25])[0]
        budget_known = rng.random() < 0.6
        trade_in = rng.random() < 0.4
        payment = rng.choices(["Finance", "Cash", "Lease", "Unknown"], weights=[45, 15, 15, 25])[0]
        response_min = int(rng.expovariate(1 / 90)) + 1
        test_drive = rng.random() < 0.35

        z = -2.2
        z += {"This week": 1.6, "This month": 1.0, "1-3 months": 0.2, "Just browsing": -1.0}[timeline]
        z += 0.5 if budget_known else 0
        z += 0.4 if trade_in else 0
        z += {"Finance": 0.4, "Cash": 0.6, "Lease": 0.3, "Unknown": -0.3}[payment]
        z += 1.4 if test_drive else 0
        z += 0.6 if response_min <= 15 else (-0.5 if response_min > 120 else 0)
        z += {"Referral": 0.5, "Walk-in": 0.4, "Website chat": 0.1, "Phone": 0.0,
              "Third-party listing": -0.2}[source]
        p = 1 / (1 + math.exp(-z))
        rows.append({
            "lead_id": f"L{10000 + i}",
            "source": source,
            "timeline": timeline,
            "budget_known": int(budget_known),
            "has_trade_in": int(trade_in),
            "payment_method": payment,
            "response_time_min": response_min,
            "test_drive_taken": int(test_drive),
            "converted": int(rng.random() < p),
        })
    return rows


def make_customers(fake: Faker, rng: random.Random, inventory):
    """A few returning customers, so the assistant can show it remembers them."""
    rows = []
    notes = [
        "Asked about third-row SUVs for a growing family",
        "Interested in hybrids; long commute",
        "Looked at trucks for towing a camper",
        "First-time buyer, wants a reliable sedan",
        "Has a teenage driver, cares about safety features",
    ]
    for i in range(5):
        car = rng.choice(inventory)
        rows.append({
            "customer_id": f"C{100 + i}",
            "name": fake.name(),
            "email": fake.free_email(),
            "phone": fake.numerify("(555) ###-####"),
            "last_visit_days_ago": rng.randint(20, 200),
            "looked_at": f"{car['year']} {car['make']} {car['model']}",
            "notes": notes[i],
        })
    return rows


def make_lenders():
    """Fictional lenders. APR (%) for a 48-month loan by credit band; longer terms cost more.
    Blank = the lender doesn't serve that credit band."""
    return [
        {"lender": "Riverbend Credit Union", "new_only": 0, "apr_excellent": 5.49, "apr_good": 6.79,
         "apr_fair": 9.49, "apr_rebuilding": "", "add_60": 0.30, "add_72": 0.75},
        {"lender": "First Harbor Bank", "new_only": 0, "apr_excellent": 5.99, "apr_good": 6.99,
         "apr_fair": 8.99, "apr_rebuilding": 13.99, "add_60": 0.25, "add_72": 0.60},
        {"lender": "Summit Auto Finance", "new_only": 0, "apr_excellent": 6.49, "apr_good": 7.49,
         "apr_fair": 10.49, "apr_rebuilding": 15.49, "add_60": 0.20, "add_72": 0.50},
        {"lender": "Lakeside Capital", "new_only": 0, "apr_excellent": "", "apr_good": 8.99,
         "apr_fair": 11.99, "apr_rebuilding": 17.99, "add_60": 0.25, "add_72": 0.50},
        {"lender": "Manufacturer Promo Financing", "new_only": 1, "apr_excellent": 2.99, "apr_good": 4.49,
         "apr_fair": "", "apr_rebuilding": "", "add_60": 0.50, "add_72": 1.50},
    ]


def write_csv(name, rows):
    path = os.path.join(HERE, name)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"  wrote {name:<22} {len(rows):>5} rows")


def main():
    rng = random.Random(SEED)
    Faker.seed(SEED)
    fake = Faker("en_US")

    print("Generating synthetic data (seed 42)...")
    inventory = make_inventory(rng)
    staff = make_staff(fake)
    write_csv("inventory.csv", inventory)
    write_csv("staff.csv", staff)
    write_csv("staff_calendar.csv", make_calendar(rng, staff))
    write_csv("leads_history.csv", make_leads_history(rng))
    write_csv("customers.csv", make_customers(fake, rng, inventory))
    write_csv("lenders.csv", make_lenders())
    print("Done.")


if __name__ == "__main__":
    main()
