"""
Online Retail II dataset seeder.

Reads online_retail_II.xlsx and prepares its rows for seeding PostgreSQL with raw SQL.
"""
import os

from openpyxl import load_workbook

from config import BASE_DIR

DATASET_PATH = os.path.join(BASE_DIR, "online_retail_II.xlsx")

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


if __name__ == "__main__":
    raw_rows = read_dataset()
    clean_rows = clean_dataset(raw_rows)
    print(f"Read {len(raw_rows)} rows, kept {len(clean_rows)} after cleaning.")
