# Online Retail Database Management System

A comprehensive, relational database web application built for the **Database Systems Term Project (2026-2027 Fall Term)**. The project models an end-to-end retail and e-commerce platform using the **UCI Online Retail II** dataset, normalized and extended into a relational architecture with 9 main tables with pure **Raw SQL** (no ORM) data access.

---

## 🚀 Key Features & Highlights

- **Pure Raw SQL Execution:** Fully compliant with the strict non-ORM requirement. All queries (CRUD, aggregations, transactions) are written as native, parameterized SQL statements via PostgreSQL drivers.
- **Normalized Architecture with 9 Main Tables:** Exceeds the minimum requirement (6 tables) with 9 core entities, each containing between 5 and 7 non-key attributes.
- **Relational Integrity:** Implements 11 Foreign Key constraints linking customers, orders, order items, products, categories, suppliers, shipments, reviews, payments, and product images.
- **Audit Logging:** An additional audit log table tracks data modifications (INSERT, UPDATE, DELETE) for enterprise observability.
- **Modern Responsive UI:** Clean Bootstrap 5 dashboard with dynamic forms (textboxes, textareas, checkboxes, radio buttons, dropdowns).
- **Advanced Capabilities:** File upload for product imagery, session authentication, CSV export, live stock alerts, and Chart.js analytics.

---

## 🗄️ Relational Database Schema

| Table Name | Description | Key Column | Foreign Keys |
| :--- | :--- | :--- | :--- |
| `customers` | Registered retail clients and contact information | `customer_id` (PK) | - |
| `orders` | Transaction headers and billing details | `order_id` (PK) | `customer_id` ➔ `customers` |
| `categories` | Product classification and tax rules | `category_id` (PK) | - |
| `suppliers` | Vendors and logistics lead times | `supplier_id` (PK) | - |
| `products` | Inventory catalog and unit prices | `product_id` (PK) | `category_id`, `supplier_id` |
| `order_items` | Individual line items per transaction | `item_id` (PK) | `order_id`, `product_id` |
| `shipments` | Delivery tracking and courier status | `shipment_id` (PK) | `order_id` ➔ `orders` |
| `reviews` | Customer ratings (1-5 stars) and feedback | `review_id` (PK) | `product_id`, `customer_id` |
| `payments` | Payments recorded against orders | `payment_id` (PK) | (`order_id`, `customer_id`) ➔ `orders`, `customer_id` ➔ `customers` |
| `product_images` | Product images stored as BYTEA (Extra Table) | `image_id` (PK) | `product_id` ➔ `products` |
| `users` | Application accounts and roles (Extra Table) | `user_id` (PK) | - |
| `audit_logs` | System change tracking (Extra Table) | `log_id` (PK) | - |

---

## 🛠️ Tech Stack

- **Backend:** Python 3.12 (Docker image) + Flask (Modular Blueprint Architecture)
- **Database:** PostgreSQL 16 (Containerized via Docker Compose)
- **Database Driver:** `psycopg2-binary` (Raw SQL, connection pooling)
- **Frontend:** Jinja2, HTML5, Bootstrap 5, JavaScript, Chart.js

---

## ⚙️ Quick Start Guide

### Prerequisites
- Python 3.10+
- Docker & Docker Compose
- Git

### 1. Clone the Repository
```bash
git clone https://github.com/littleketto/online-retail-database-project.git
cd online-retail-database-project
```

### 2. Configure Environment Variables
```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"
```
Paste the generated value into `.env` as `FLASK_SECRET_KEY`. Then generate a separate password for each of these with `python -c "import secrets; print(secrets.token_hex(24))"`:

| Variable | Used for |
| :--- | :--- |
| `POSTGRES_PASSWORD` | PostgreSQL superuser (`POSTGRES_USER`), for administration only |
| `APP_DB_PASSWORD` | `retail_app` (`APP_DB_USER`), the non-superuser role the application connects with |
| `PGADMIN_PASSWORD` | pgAdmin login |

There are no default passwords: `docker compose` refuses to start while any of these is empty, and the application requires `FLASK_SECRET_KEY` and `APP_DB_PASSWORD`.

### 3. Start PostgreSQL and Load the Schema
```bash
docker compose up -d --wait postgres pgadmin
```
PostgreSQL (`5432`) and pgAdmin (`http://localhost:5050`) are reachable only from this machine.

What happens to the schema depends on the `postgres_data` volume:

| Volume | Schema and application role |
| :--- | :--- |
| **Empty** (first start) | Created automatically: `sql/schema.sql` runs first, then `sql/app_role.sql` |
| **Already contains a database** | **Nothing is applied.** PostgreSQL skips both files on every start; follow the steps below |

#### Applying schema updates to an existing volume
Do this whenever `sql/schema.sql` or `sql/app_role.sql` changes (for example after `git pull`), or when tables, views, functions or triggers are missing. Run the commands in this order:
```bash
docker compose up -d --wait --force-recreate postgres
docker compose exec postgres psql -U postgres -d retail_db -v ON_ERROR_STOP=1 --single-transaction -f /docker-entrypoint-initdb.d/10-schema.sql
docker compose exec postgres psql -U postgres -d retail_db -f /docker-entrypoint-initdb.d/20-app_role.sql
```
- The first command makes the container see the current files and `.env` values. The data stays in the volume.
- Both files are safe to re-run and keep existing rows. If one fails, none of its changes are saved: fix the reported error and run it again.
- `app_role.sql` must follow `schema.sql`, because it grants the application access to the tables and views. It also sets the role's password to the current `APP_DB_PASSWORD`.
- If you changed `POSTGRES_USER` or `POSTGRES_DB` in `.env`, use those values instead of `postgres` and `retail_db`.
- When editing `schema.sql`: `CREATE TABLE IF NOT EXISTS` does not alter an existing table, so a new column or constraint also needs an `ALTER TABLE` there. New tables must be added to the grants in `app_role.sql`.

**Volumes created before the passwords became mandatory:** `POSTGRES_PASSWORD` is also ignored on an existing volume, so the old superuser password stays valid until you change it. After filling in `.env`, run the following once and enter the new `POSTGRES_PASSWORD` when prompted, then apply the schema as above (`-V` also resets pgAdmin, including its old login and saved servers):
```bash
docker compose up -d --wait -V postgres pgadmin
docker compose exec postgres psql -U postgres -d retail_db -c "\password postgres"
```

### 4. Install Python Dependencies
```bash
python -m pip install -r requirements.txt
```

### 5. Load the Seed Data
The dataset is not part of the repository. Download [Online Retail II](https://archive.ics.uci.edu/dataset/502/online+retail+ii) from the UCI repository, place `online_retail_II.xlsx` in the project root, then run:
```bash
python seed_data.py
```
This fills the categories, suppliers, customers, products, orders, order items, shipments, payments and reviews, and prints the row counts. Reading the workbook takes a while. Running it again does not duplicate or overwrite existing rows, but seeded rows you have deleted may come back.

### 6. Create the First Admin
There is no default account. Set `ADMIN_USERNAME` and `ADMIN_PASSWORD` (at least 12 characters) in `.env`, then run:
```bash
python -m flask --app app create-admin
```
The command refuses to run once any admin exists. Clear `ADMIN_PASSWORD` from `.env` afterwards; logins only check the `users` table. Further accounts register as `viewer` and can be promoted by an admin on the user management page.

### 7. Verify the Installation
```bash
python tests/verify_app.py --live-db
```
Besides the offline checks, this tests the running database: the `users` and `payments` tables, the audit triggers, the main pages for every role, and adding, editing and deleting records. Its test rows are rolled back. The installation is correct when the output contains both of these lines:
```text
Verified 19 live endpoints against PostgreSQL.
All verification checks PASSED.
```
With `--live-db`, the script fails if it cannot reach PostgreSQL: check that the container is running and that `APP_DB_PASSWORD` is correct. Without the flag it only reports `Skipped live DB checks`, which means that the database was **not** tested. If a table or trigger is reported as missing or outdated, [apply the schema again](#applying-schema-updates-to-an-existing-volume).

### 8. Run the Application
```bash
python app.py
```
Open your browser and navigate to `http://localhost:5000`.

**Running the app in Docker instead:** skip step 4. The container installs its dependencies on every start, so wait until `docker compose logs retail_web` shows that Flask is running, then run steps 5 to 7 inside it:
```bash
docker compose up -d retail_web
docker compose exec retail_web python seed_data.py
docker compose exec retail_web python -m flask --app app create-admin
docker compose exec retail_web python tests/verify_app.py --live-db
```

---

## 👥 Team & Responsibilities

| Member | Assigned Tables | Foreign Key Included |
| :--- | :--- | :---: |
| **Ozan Şahingöz** (`Ozian12125`, `sahingoz23`) | `customers`, `orders` | ✅ (`customer_id`) |
| **Çağdaş Candan** (`littleketto`) | `products`, `shipments`, `order_items` | ✅ (`category_id`, `supplier_id`, `order_id`, `product_id`) |
| **Özkan Öztürk** (`ozturkom22`) | `suppliers`, `reviews` | ✅ (`product_id`, `customer_id`) |
| **Emirhan Ulu** (`ulue23`) | `categories`, `payments` | ✅ (`order_id`, `customer_id`) |
