"""
Online Retail II dataset seeder.

Reads online_retail_II.xlsx and prepares its rows for seeding PostgreSQL with raw SQL.
"""
import os
import random
from datetime import timedelta

from openpyxl import load_workbook

from config import BASE_DIR
from db import fetch_all, fetch_one, transaction

DATASET_PATH = os.path.join(BASE_DIR, "online_retail_II.xlsx")

# Fixed seed so every teammate generates the same seed data
RANDOM_SEED = 42

# Column headers exactly as they appear in the original dataset
EXPECTED_COLUMNS = (
    "Invoice",
    "StockCode",
    "Description",
    "Quantity",
    "InvoiceDate",
    "Price",
    "Customer ID",
    "Country",
)


def _normalize_row(row: dict) -> dict:
    """Map a raw Excel row to snake_case keys with basic type conversion."""
    description = row.get("Description")
    customer_id = row.get("Customer ID")
    return {
        "invoice_no": str(row.get("Invoice") or "").strip(),
        "stock_code": str(row.get("StockCode") or "").strip(),
        "description": str(description).strip() if description is not None else None,
        "quantity": int(row["Quantity"]) if row.get("Quantity") is not None else 0,
        "invoice_date": row.get("InvoiceDate"),
        "unit_price": float(row["Price"]) if row.get("Price") is not None else 0.0,
        "customer_id": int(customer_id) if customer_id is not None else None,
        "country": str(row.get("Country") or "").strip(),
    }


def read_dataset(path: str = DATASET_PATH, sheet_names=None, limit=None) -> list:
    """
    Read Online Retail II transactions from the Excel workbook.

    Args:
        path: Path to online_retail_II.xlsx.
        sheet_names: Sheets to read (default: every sheet, i.e. 2009-2010 and 2010-2011).
        limit: Optional maximum number of rows to return (useful for quick tests).

    Returns:
        List of row dictionaries with normalized keys.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"Dataset not found at {path}. Place online_retail_II.xlsx in the project root."
        )

    workbook = load_workbook(path, read_only=True, data_only=True)
    rows = []
    try:
        for sheet_name in sheet_names or workbook.sheetnames:
            row_iter = workbook[sheet_name].iter_rows(values_only=True)
            header = [str(h).strip() if h is not None else "" for h in next(row_iter)]

            missing = [col for col in EXPECTED_COLUMNS if col not in header]
            if missing:
                raise ValueError(f"Sheet '{sheet_name}' is missing columns: {missing}")

            for values in row_iter:
                if all(v is None for v in values):
                    continue
                rows.append(_normalize_row(dict(zip(header, values))))
                if limit is not None and len(rows) >= limit:
                    return rows
    finally:
        workbook.close()

    return rows


def clean_dataset(rows: list) -> list:
    """
    Drop rows that cannot be loaded into the schema.

    Removed rows:
      - cancelled invoices (invoice numbers starting with 'C')
      - rows without a customer id
      - rows with non-positive quantity or price (order_items CHECK constraints)
      - rows missing an invoice number, stock code or invoice date
    """
    cleaned = []
    for row in rows:
        if not row["invoice_no"] or row["invoice_no"].upper().startswith("C"):
            continue
        if row["customer_id"] is None:
            continue
        if row["quantity"] <= 0 or row["unit_price"] <= 0:
            continue
        if not row["stock_code"] or row["invoice_date"] is None:
            continue
        cleaned.append(row)
    return cleaned


# ---------------------------------------------------------------------------
# Categories & suppliers seed generator
# ---------------------------------------------------------------------------

DEFAULT_TAX_RATE = 0.18

# (category_name, department, description)
CATEGORIES = (
    ("Christmas Decorations", "Seasonal", "Baubles, lights, ornaments and festive decorations"),
    ("Home Decor", "Home", "Signs, frames, clocks and decorative accessories"),
    ("Kitchen & Dining", "Home", "Mugs, plates, cake stands and baking accessories"),
    ("Bags & Storage", "Home", "Jumbo bags, lunch bags, boxes and storage tins"),
    ("Candles & Lighting", "Home", "Candles, T-light holders and lanterns"),
    ("Stationery & Cards", "Gifts", "Greeting cards, wrapping paper, notebooks and pens"),
    ("Toys & Games", "Gifts", "Children's toys, games and party supplies"),
    ("Garden & Outdoor", "Home", "Planters, garden tools and outdoor accessories"),
    ("Jewellery & Accessories", "Fashion", "Necklaces, bracelets, hair accessories and purses"),
    ("Miscellaneous", "General", "Products that do not match a specific category"),
)

SUPPLIER_NAME_PREFIXES = (
    "Albion", "Northgate", "Crown", "Harbour", "Meadowbrook", "Oakridge",
    "Silverline", "Brightwell", "Thames", "Kingsway", "Evergreen", "Pioneer",
)
SUPPLIER_NAME_SUFFIXES = ("Trading", "Supplies", "Imports", "Wholesale", "Crafts", "Homeware")

# country -> international dialling code
SUPPLIER_COUNTRIES = {
    "United Kingdom": "44",
    "Germany": "49",
    "France": "33",
    "Netherlands": "31",
    "Spain": "34",
    "Italy": "39",
    "Belgium": "32",
    "Portugal": "351",
    "Denmark": "45",
    "Poland": "48",
    "China": "86",
    "India": "91",
}

CONTACT_FIRST_NAMES = (
    "James", "Emma", "Oliver", "Sophie", "Thomas", "Charlotte",
    "Lukas", "Camille", "Daan", "Lucia", "Marco", "Anna",
)
CONTACT_LAST_NAMES = (
    "Smith", "Taylor", "Brown", "Wilson", "Evans", "Walker",
    "Muller", "Dubois", "de Vries", "Garcia", "Rossi", "Nowak",
)


def generate_category_seed() -> list:
    """Return (query, params) pairs that insert the product categories."""
    query = (
        "INSERT INTO categories "
        "(category_name, description, department, tax_rate, display_order, is_active) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING"
    )
    return [
        (query, (name, description, department, DEFAULT_TAX_RATE, order, True))
        for order, (name, department, description) in enumerate(CATEGORIES, start=1)
    ]


def generate_supplier_seed(count: int = len(SUPPLIER_NAME_PREFIXES), seed: int = RANDOM_SEED) -> list:
    """Return (query, params) pairs that insert deterministic, realistic suppliers."""
    if not 0 < count <= len(SUPPLIER_NAME_PREFIXES):
        raise ValueError(f"count must be between 1 and {len(SUPPLIER_NAME_PREFIXES)}")

    rng = random.Random(seed)
    countries = list(SUPPLIER_COUNTRIES)
    query = (
        "INSERT INTO suppliers "
        "(company_name, contact_name, contact_email, contact_phone, country, lead_time_days) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING"
    )

    statements = []
    for i, prefix in enumerate(SUPPLIER_NAME_PREFIXES[:count]):
        company_name = f"{prefix} {rng.choice(SUPPLIER_NAME_SUFFIXES)} Ltd"
        first_name = rng.choice(CONTACT_FIRST_NAMES)
        last_name = rng.choice(CONTACT_LAST_NAMES)
        country = countries[i % len(countries)]

        domain = prefix.lower() + ".example.com"
        email = f"{first_name.lower()}.{last_name.lower().replace(' ', '')}@{domain}"
        phone = f"+{SUPPLIER_COUNTRIES[country]} {rng.randint(100, 999)} {rng.randint(1000000, 9999999)}"
        # Domestic suppliers deliver faster than overseas ones
        lead_time_days = rng.randint(2, 7) if country == "United Kingdom" else rng.randint(7, 30)

        statements.append(
            (query, (company_name, f"{first_name} {last_name}", email, phone, country, lead_time_days))
        )
    return statements


# ---------------------------------------------------------------------------
# Customers seed generator
# ---------------------------------------------------------------------------

CUSTOMER_FIRST_NAMES = (
    "Alice", "Benjamin", "Clara", "Daniel", "Eleanor", "Frederick",
    "Grace", "Henry", "Isla", "Jack", "Katherine", "Liam",
    "Maya", "Noah", "Olivia", "Patrick", "Quinn", "Rachel",
    "Samuel", "Tessa", "Victor", "Wendy", "Xavier", "Zoe",
)

CUSTOMER_LAST_NAMES = (
    "Anderson", "Bennett", "Carter", "Davies", "Edwards", "Foster",
    "Green", "Harris", "Irwin", "Jenkins", "King", "Lewis",
    "Martin", "Nelson", "O'Connor", "Parker", "Roberts", "Stewart",
    "Thompson", "Turner", "Ward", "White", "Wright", "Young",
)

COUNTRY_CITIES = {
    "United Kingdom": ("London", "Manchester", "Birmingham", "Bristol", "Leeds"),
    "Germany": ("Berlin", "Munich", "Hamburg", "Frankfurt"),
    "France": ("Paris", "Lyon", "Marseille", "Toulouse"),
    "EIRE": ("Dublin", "Cork", "Galway"),
    "Netherlands": ("Amsterdam", "Rotterdam", "Utrecht"),
    "Spain": ("Madrid", "Barcelona", "Valencia"),
    "Belgium": ("Brussels", "Antwerp", "Ghent"),
    "Switzerland": ("Zurich", "Geneva", "Basel"),
    "Portugal": ("Lisbon", "Porto"),
    "Italy": ("Rome", "Milan", "Florence"),
    "Norway": ("Oslo", "Bergen"),
    "Sweden": ("Stockholm", "Gothenburg"),
    "Denmark": ("Copenhagen", "Aarhus"),
    "Finland": ("Helsinki", "Tampere"),
    "Australia": ("Sydney", "Melbourne", "Brisbane"),
    "Austria": ("Vienna", "Salzburg"),
    "Poland": ("Warsaw", "Krakow"),
    "Japan": ("Tokyo", "Osaka"),
    "USA": ("New York", "Chicago", "Boston"),
}

COUNTRY_DIAL_CODES = {
    **SUPPLIER_COUNTRIES,
    "EIRE": "353",
    "Switzerland": "41",
    "Norway": "47",
    "Sweden": "46",
    "Finland": "358",
    "Australia": "61",
    "Austria": "43",
    "Japan": "81",
    "USA": "1",
}


def generate_customer_seed(rows: list, limit: int = 150, seed: int = RANDOM_SEED) -> list:
    """
    Extract unique customers from cleaned dataset rows and return (query, params)
    pairs with deterministic, realistic contact details.
    """
    customers_by_id = {}
    for row in rows:
        cid = row["customer_id"]
        if cid not in customers_by_id:
            customers_by_id[cid] = {
                "country": row["country"] or "United Kingdom",
                "registration_date": row["invoice_date"],
            }
        elif row["invoice_date"] < customers_by_id[cid]["registration_date"]:
            customers_by_id[cid]["registration_date"] = row["invoice_date"]

    selected_ids = sorted(customers_by_id)[:limit]
    rng = random.Random(seed)

    query = (
        "INSERT INTO customers "
        "(customer_id, first_name, last_name, email, phone, city, country, registration_date) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (customer_id) DO NOTHING"
    )

    statements = []
    for cid in selected_ids:
        info = customers_by_id[cid]
        country = info["country"]
        first_name = rng.choice(CUSTOMER_FIRST_NAMES)
        last_name = rng.choice(CUSTOMER_LAST_NAMES)
        clean_last = last_name.lower().replace("'", "").replace(" ", "")
        email = f"{first_name.lower()}.{clean_last}.{cid}@retail-client.example.com"
        dial_code = COUNTRY_DIAL_CODES.get(country, "44")
        phone = f"+{dial_code} {rng.randint(100, 999)} {rng.randint(1000000, 9999999)}"
        cities = COUNTRY_CITIES.get(country, ("Central City",))
        city = rng.choice(cities)

        statements.append(
            (
                query,
                (
                    cid,
                    first_name,
                    last_name,
                    email,
                    phone,
                    city,
                    country,
                    info["registration_date"],
                ),
            )
        )

    if statements:
        statements.append(
            (
                "SELECT setval(pg_get_serial_sequence('customers', 'customer_id'), "
                "COALESCE((SELECT MAX(customer_id) FROM customers), 1))",
                None,
            )
        )

    return statements


# ---------------------------------------------------------------------------
# Products seed generator
# ---------------------------------------------------------------------------

CATEGORY_KEYWORDS = (
    ("Christmas Decorations", ("CHRISTMAS", "XMAS", "BAUBLE", "SANTA", "REINDEER", "SNOWMAN", "GARLAND", "WREATH")),
    ("Candles & Lighting", ("CANDLE", "T-LIGHT", "TEALIGHT", "LANTERN", "LAMP", "LIGHT")),
    ("Kitchen & Dining", ("MUG", "CUP", "PLATE", "CAKE", "BAKING", "TEA", "COFFEE", "BOWL", "SPOON", "FORK", "KITCHEN")),
    ("Bags & Storage", ("BAG", "TIN", "BOX", "BASKET", "STORAGE", "POUCH", "TOTE")),
    ("Stationery & Cards", ("CARD", "WRAP", "PAPER", "NOTEBOOK", "PEN", "PENCIL", "STICKER", "RIBBON", "TAPE")),
    ("Toys & Games", ("TOY", "GAME", "DOLL", "PUZZLE", "PARTY", "BALLOON", "CRAFT")),
    ("Garden & Outdoor", ("GARDEN", "PLANTER", "POT", "BIRD", "OUTDOOR", "FLOWER")),
    ("Jewellery & Accessories", ("NECKLACE", "BRACELET", "RING", "EARRING", "PURSE", "HAIR", "MIRROR", "SCARF")),
    ("Home Decor", ("SIGN", "FRAME", "CLOCK", "HEART", "CUSHION", "DOORMAT", "WALL", "VASE", "HOLDER")),
)


def _infer_category_name(product_name: str) -> str:
    """Match a product description to one of the predefined category names."""
    upper_name = product_name.upper()
    for category_name, keywords in CATEGORY_KEYWORDS:
        if any(keyword in upper_name for keyword in keywords):
            return category_name
    return "Miscellaneous"


def generate_product_seed(
    rows: list,
    category_ids: dict,
    supplier_ids: list,
    limit: int = 250,
    seed: int = RANDOM_SEED,
) -> list:
    """
    Extract unique products from cleaned dataset rows and return (query, params)
    pairs linked to category_id and supplier_id foreign keys.
    """
    if not category_ids:
        raise ValueError("category_ids mapping cannot be empty.")
    if not supplier_ids:
        raise ValueError("supplier_ids list cannot be empty.")

    products_by_code = {}
    for row in rows:
        code = row["stock_code"][:30]
        if code in products_by_code:
            continue
        name = (row["description"] or "").strip()
        if not name:
            continue
        products_by_code[code] = {
            "stock_code": code,
            "product_name": name[:150],
            "unit_price": round(float(row["unit_price"]), 2),
        }
        if len(products_by_code) >= limit:
            break

    rng = random.Random(seed)
    fallback_category_id = category_ids.get("Miscellaneous", next(iter(category_ids.values())))
    query = (
        "INSERT INTO products "
        "(category_id, supplier_id, stock_code, product_name, description, unit_price, stock_quantity, image_filename) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (stock_code) DO NOTHING"
    )

    statements = []
    for item in products_by_code.values():
        category_name = _infer_category_name(item["product_name"])
        category_id = category_ids.get(category_name, fallback_category_id)
        supplier_id = rng.choice(supplier_ids)
        stock_quantity = rng.randint(5, 250)
        description = f"{item['product_name'].title()} - Verified Online Retail II catalog item."

        statements.append(
            (
                query,
                (
                    category_id,
                    supplier_id,
                    item["stock_code"],
                    item["product_name"],
                    description,
                    item["unit_price"],
                    stock_quantity,
                    None,
                ),
            )
        )
    return statements


# ---------------------------------------------------------------------------
# Orders & order_items seed generator
# ---------------------------------------------------------------------------

# Cancelled invoices are removed during cleaning, so seeded orders are mostly completed
ORDER_STATUS_WEIGHTS = (
    ("Delivered", 80),
    ("Shipped", 10),
    ("Processing", 5),
    ("Pending", 5),
)
PAYMENT_METHOD_WEIGHTS = (
    ("Credit Card", 60),
    ("PayPal", 25),
    ("Bank Transfer", 15),
)
STREET_NAMES = (
    "High Street", "Station Road", "Church Lane", "Victoria Road", "Park Avenue",
    "Mill Lane", "King Street", "Queen's Road", "Market Square", "Bridge Street",
)


def generate_order_seed(
    rows: list,
    customers: dict,
    product_codes: set,
    max_orders: int = 300,
    seed: int = RANDOM_SEED,
) -> list:
    """
    Group cleaned dataset rows by invoice and return (query, params) pairs that
    insert orders and their order_items.

    Args:
        rows: Cleaned dataset rows.
        customers: {customer_id: {"city": ..., "country": ...}} for seeded customers.
        product_codes: Stock codes of seeded products.
        max_orders: Maximum number of invoices to turn into orders.
        seed: Random seed for status, payment method, address and discounts.
    """
    invoices = {}
    for row in rows:
        if row["customer_id"] not in customers or row["stock_code"] not in product_codes:
            continue
        invoice = invoices.setdefault(
            row["invoice_no"],
            {"customer_id": row["customer_id"], "order_date": row["invoice_date"], "items": {}},
        )
        item = invoice["items"].setdefault(
            row["stock_code"], {"quantity": 0, "unit_price": round(row["unit_price"], 2)}
        )
        item["quantity"] += row["quantity"]

    rng = random.Random(seed)
    statuses, status_weights = zip(*ORDER_STATUS_WEIGHTS)
    methods, method_weights = zip(*PAYMENT_METHOD_WEIGHTS)

    order_query = (
        "INSERT INTO orders "
        "(customer_id, invoice_no, order_date, order_status, payment_method, shipping_address, total_amount) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (invoice_no) DO NOTHING"
    )
    # order_id and product_id are looked up by their natural keys, so no ids are hard-coded
    item_query = (
        "INSERT INTO order_items "
        "(order_id, product_id, quantity, unit_price, discount_rate, line_total, item_notes) "
        "SELECT o.order_id, p.product_id, %s, %s, %s, %s, %s "
        "FROM orders o JOIN products p ON p.stock_code = %s "
        "WHERE o.invoice_no = %s "
        "AND NOT EXISTS (SELECT 1 FROM order_items oi "
        "WHERE oi.order_id = o.order_id AND oi.product_id = p.product_id)"
    )

    statements = []
    selected = sorted(invoices.items(), key=lambda kv: (kv[1]["order_date"], kv[0]))[:max_orders]
    for invoice_no, invoice in selected:
        customer = customers[invoice["customer_id"]]
        address = (
            f"{rng.randint(1, 250)} {rng.choice(STREET_NAMES)}, "
            f"{customer.get('city') or 'Central City'}, {customer.get('country') or 'United Kingdom'}"
        )

        item_statements = []
        total_amount = 0.0
        for stock_code, item in invoice["items"].items():
            discount_rate = rng.choice((0.05, 0.10)) if rng.random() < 0.1 else 0.0
            line_total = round(item["quantity"] * item["unit_price"] * (1 - discount_rate), 2)
            total_amount += line_total
            item_statements.append(
                (
                    item_query,
                    (item["quantity"], item["unit_price"], discount_rate, line_total, None,
                     stock_code, invoice_no),
                )
            )

        statements.append(
            (
                order_query,
                (
                    invoice["customer_id"],
                    invoice_no,
                    invoice["order_date"],
                    rng.choices(statuses, weights=status_weights)[0],
                    rng.choices(methods, weights=method_weights)[0],
                    address,
                    round(total_amount, 2),
                ),
            )
        )
        statements.extend(item_statements)
    return statements


# ---------------------------------------------------------------------------
# Shipments & reviews seed generator
# ---------------------------------------------------------------------------

UK_CARRIERS = ("Royal Mail", "Royal Mail", "DHL", "UPS")
INTERNATIONAL_CARRIERS = ("DHL", "FedEx", "UPS")
TRACKING_PREFIXES = {"Royal Mail": "RM", "DHL": "DHL", "FedEx": "FDX", "UPS": "1Z"}

REVIEW_RATING_WEIGHTS = ((5, 40), (4, 30), (3, 15), (2, 8), (1, 7))
REVIEW_TEMPLATES = {
    5: (("Absolutely love it", "Great quality and arrived quickly. Would buy again."),
        ("Perfect gift", "Looks even better than in the pictures.")),
    4: (("Very nice", "Good quality for the price, packaging could be better."),
        ("Happy with it", "Does exactly what I expected.")),
    3: (("It's okay", "Decent product but nothing special."),
        ("Average", "Fine for the price, a bit smaller than expected.")),
    2: (("Disappointed", "Quality is lower than I hoped."),
        ("Not great", "Arrived late and one piece was slightly damaged.")),
    1: (("Would not recommend", "Broke after a few days of use."),
        ("Poor quality", "Not as described, I will return it.")),
}


def generate_shipment_seed(orders: list, seed: int = RANDOM_SEED) -> list:
    """
    Return (query, params) pairs that insert one shipment per shipped, delivered
    or processing order.

    Args:
        orders: Rows with order_id, order_date, order_status and the customer's country.
    """
    rng = random.Random(seed)
    query = (
        "INSERT INTO shipments "
        "(order_id, carrier_name, tracking_number, shipping_date, estimated_delivery, "
        "shipping_cost, shipment_status) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (tracking_number) DO NOTHING"
    )

    statements = []
    for order in orders:
        status = order["order_status"]
        if status not in ("Processing", "Shipped", "Delivered"):
            continue

        domestic = order["country"] == "United Kingdom"
        carrier = rng.choice(UK_CARRIERS if domestic else INTERNATIONAL_CARRIERS)
        tracking_number = f"{TRACKING_PREFIXES[carrier]}{order['order_id']:010d}"
        shipping_date = order["order_date"].date() + timedelta(days=rng.randint(0, 2))
        transit_days = rng.randint(1, 4) if domestic else rng.randint(4, 12)
        estimated_delivery = shipping_date + timedelta(days=transit_days)
        shipping_cost = round(rng.uniform(3.99, 9.99) if domestic else rng.uniform(9.99, 39.99), 2)

        if status == "Processing":
            shipment_status = "Preparing"
        elif status == "Shipped":
            shipment_status = "In Transit"
        else:
            shipment_status = "Returned" if rng.random() < 0.03 else "Delivered"

        statements.append(
            (query, (order["order_id"], carrier, tracking_number, shipping_date,
                     estimated_delivery, shipping_cost, shipment_status))
        )
    return statements


def generate_review_seed(purchases: list, review_ratio: float = 0.3, seed: int = RANDOM_SEED) -> list:
    """
    Return (query, params) pairs that insert reviews for a share of delivered purchases.

    Args:
        purchases: Rows with customer_id, product_id and order_date from delivered orders.
        review_ratio: Fraction of purchases that receive a review.
    """
    rng = random.Random(seed)
    ratings, rating_weights = zip(*REVIEW_RATING_WEIGHTS)
    # One review per customer and product, skipped if it already exists
    query = (
        "INSERT INTO reviews "
        "(product_id, customer_id, rating, review_title, review_text, review_date, is_approved) "
        "SELECT %s, %s, %s, %s, %s, %s, %s "
        "WHERE NOT EXISTS (SELECT 1 FROM reviews WHERE product_id = %s AND customer_id = %s)"
    )

    statements = []
    reviewed = set()
    for purchase in purchases:
        key = (purchase["product_id"], purchase["customer_id"])
        if key in reviewed or rng.random() >= review_ratio:
            continue
        reviewed.add(key)

        rating = rng.choices(ratings, weights=rating_weights)[0]
        title, text = rng.choice(REVIEW_TEMPLATES[rating])
        review_date = purchase["order_date"] + timedelta(days=rng.randint(5, 30))
        is_approved = rng.random() < 0.9

        statements.append(
            (query, (key[0], key[1], rating, title, text, review_date, is_approved, key[0], key[1]))
        )
    return statements


def generate_payment_seed(orders: list, seed: int = RANDOM_SEED) -> list:
    """
    Return (query, params) pairs that insert one idempotent payment per order.

    Args:
        orders: Rows with order_id, customer_id, order_date, order_status,
                total_amount, and the customer's country.
    """
    rng = random.Random(seed)
    query = (
        "INSERT INTO payments "
        "(order_id, customer_id, transaction_ref, payment_date, amount, currency, payment_status, notes) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (transaction_ref) DO NOTHING"
    )

    euro_countries = {
        "Germany", "France", "EIRE", "Netherlands", "Spain", "Belgium",
        "Portugal", "Italy", "Finland", "Austria",
    }

    statements = []
    for order in orders:
        order_id = order["order_id"]
        customer_id = order["customer_id"]
        order_status = order["order_status"]
        country = order.get("country") or "United Kingdom"

        if country == "USA":
            currency = "USD"
        elif country in euro_countries:
            currency = "EUR"
        else:
            currency = "GBP"

        if order_status == "Pending":
            payment_status = "Pending"
        elif order_status == "Cancelled":
            payment_status = "Refunded" if rng.random() < 0.7 else "Failed"
        else:
            payment_status = "Refunded" if rng.random() < 0.03 else "Completed"

        transaction_ref = f"TXN-{order_id:08d}"
        payment_date = order["order_date"] + timedelta(minutes=rng.randint(1, 45))
        amount = round(float(order.get("total_amount") or 0.0), 2)
        notes = f"Auto-seeded payment for order #{order_id} ({payment_status})"

        statements.append(
            (
                query,
                (
                    order_id,
                    customer_id,
                    transaction_ref,
                    payment_date,
                    amount,
                    currency,
                    payment_status,
                    notes,
                ),
            )
        )
    return statements


def run_seed_statements(statements: list) -> int:
    """Execute (query, params) pairs inside a single transaction and return how many ran."""
    with transaction() as cur:
        for query, params in statements:
            cur.execute(query, params)
    return len(statements)


if __name__ == "__main__":
    raw_rows = read_dataset()
    clean_rows = clean_dataset(raw_rows)
    print(f"Read {len(raw_rows)} rows, kept {len(clean_rows)} after cleaning.")

    category_count = run_seed_statements(generate_category_seed())
    supplier_count = run_seed_statements(generate_supplier_seed())
    customer_statements = generate_customer_seed(clean_rows)
    run_seed_statements(customer_statements)

    category_rows = fetch_all("SELECT category_id, category_name FROM categories")
    category_ids = {r["category_name"]: r["category_id"] for r in category_rows}
    supplier_rows = fetch_all("SELECT supplier_id FROM suppliers ORDER BY supplier_id")
    supplier_ids = [r["supplier_id"] for r in supplier_rows]

    product_statements = generate_product_seed(clean_rows, category_ids, supplier_ids)
    product_count = run_seed_statements(product_statements)
    print(
        f"Seeded {category_count} categories, {supplier_count} suppliers, "
        f"{max(len(customer_statements) - 1, 0)} customers, and {product_count} products."
    )

    customer_rows = fetch_all("SELECT customer_id, city, country FROM customers")
    customers = {r["customer_id"]: r for r in customer_rows}
    product_codes = {r["stock_code"] for r in fetch_all("SELECT stock_code FROM products")}

    run_seed_statements(generate_order_seed(clean_rows, customers, product_codes))
    order_count = fetch_one("SELECT COUNT(*) AS n FROM orders")["n"]
    item_count = fetch_one("SELECT COUNT(*) AS n FROM order_items")["n"]
    print(f"Seeded {order_count} orders and {item_count} order items.")

    order_rows = fetch_all(
        "SELECT o.order_id, o.customer_id, o.order_date, o.order_status, o.total_amount, c.country "
        "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
        "ORDER BY o.order_id"
    )
    run_seed_statements(generate_shipment_seed(order_rows))
    run_seed_statements(generate_payment_seed(order_rows))

    purchase_rows = fetch_all(
        "SELECT o.customer_id, oi.product_id, o.order_date "
        "FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
        "WHERE o.order_status = 'Delivered' "
        "ORDER BY oi.item_id"
    )
    run_seed_statements(generate_review_seed(purchase_rows))
    shipment_count = fetch_one("SELECT COUNT(*) AS n FROM shipments")["n"]
    review_count = fetch_one("SELECT COUNT(*) AS n FROM reviews")["n"]
    payment_count = fetch_one("SELECT COUNT(*) AS n FROM payments")["n"]
    print(f"Seeded {shipment_count} shipments, {review_count} reviews, and {payment_count} payments.")
