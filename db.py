"""SQLite database layer for the Telegram mini shop bot."""

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).parent / "shop.db"


@contextmanager
def get_conn(db_path: Path = DB_PATH):
    """Yield a SQLite connection with row_factory set to sqlite3.Row."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path = DB_PATH) -> None:
    """Initialize database tables and seed sample products if empty."""
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'ទូទៅ',
                price REAL NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                image_file_id TEXT,
                stock INTEGER NOT NULL DEFAULT 10,
                is_active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS cart_items (
                user_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (user_id, product_id),
                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                address TEXT NOT NULL,
                total_amount REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                payment_proof_file_id TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS order_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id INTEGER NOT NULL,
                product_id INTEGER NOT NULL,
                product_name TEXT NOT NULL,
                unit_price REAL NOT NULL,
                quantity INTEGER NOT NULL,
                FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS brands (
                name TEXT PRIMARY KEY
            );
            """
        )

        brand_count = conn.execute("SELECT COUNT(*) FROM brands").fetchone()[0]
        if brand_count == 0:
            for b in ("OPPO", "VIVO", "HONOR", "HUAWEI", "XIAOMI"):
                conn.execute("INSERT OR IGNORE INTO brands (name) VALUES (?)", (b,))

        count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        if count == 0:
            sample_products = [
                ("កាហ្វេទឹកកក", "ភេសជ្ជៈ", 2.00, "កាហ្វេទឹកដោះគោរសជាតិឈ្ងុយឆ្ងាញ់", None, 50),
                ("តែបៃតងទឹកដោះគោ", "ភេសជ្ជៈ", 2.50, "តែបៃតងក្រអូបប្រហើរជាមួយទឹកដោះគោស្រស់", None, 40),
                ("នំខេកសូកូឡា", "អាហារសម្រន់", 3.50, "នំខេកទន់ឆ្ងាញ់ សម្រាប់អាហារសម្រន់", None, 20),
            ]
            conn.executemany(
                """
                INSERT INTO products (name, category, price, description, image_file_id, stock)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                sample_products,
            )


def get_categories(db_path: Path = DB_PATH) -> list[str]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT DISTINCT category FROM products WHERE is_active = 1 ORDER BY category"
        ).fetchall()
        return [r["category"] for r in rows]


def get_products_by_category(category: str, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM products WHERE is_active = 1 AND category = ? ORDER BY id",
            (category,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_all_products(active_only: bool = True, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        query = "SELECT * FROM products"
        if active_only:
            query += " WHERE is_active = 1"
        query += " ORDER BY category, id"
        rows = conn.execute(query).fetchall()
        return [dict(r) for r in rows]


def get_product(product_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        return dict(row) if row else None


def add_product(
    name: str,
    category: str,
    price: float,
    description: str,
    stock: int,
    image_file_id: str | None = None,
    db_path: Path = DB_PATH,
) -> int:
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO products (name, category, price, description, image_file_id, stock)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (name, category, price, description, image_file_id, stock),
        )
        return cur.lastrowid


def delete_product(product_id: int, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("UPDATE products SET is_active = 0 WHERE id = ?", (product_id,))
        conn.execute("DELETE FROM cart_items WHERE product_id = ?", (product_id,))


def update_product_stock(product_id: int, stock: int, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("UPDATE products SET stock = ? WHERE id = ?", (stock, product_id))


def add_to_cart(user_id: int, product_id: int, qty: int = 1, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO cart_items (user_id, product_id, quantity)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, product_id)
            DO UPDATE SET quantity = quantity + excluded.quantity
            """,
            (user_id, product_id, qty),
        )


def update_cart_qty(user_id: int, product_id: int, delta: int, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT quantity FROM cart_items WHERE user_id = ? AND product_id = ?",
            (user_id, product_id),
        ).fetchone()
        if not row:
            return
        new_qty = row["quantity"] + delta
        if new_qty <= 0:
            conn.execute(
                "DELETE FROM cart_items WHERE user_id = ? AND product_id = ?",
                (user_id, product_id),
            )
        else:
            conn.execute(
                "UPDATE cart_items SET quantity = ? WHERE user_id = ? AND product_id = ?",
                (new_qty, user_id, product_id),
            )


def clear_cart(user_id: int, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user_id,))


def get_cart(user_id: int, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT c.product_id, c.quantity, p.name, p.price, p.stock,
                   (c.quantity * p.price) AS subtotal
            FROM cart_items c
            JOIN products p ON p.id = c.product_id
            WHERE c.user_id = ? AND p.is_active = 1
            ORDER BY p.id
            """,
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def create_order(
    user_id: int,
    username: str | None,
    customer_name: str,
    phone: str,
    address: str,
    payment_proof_file_id: str | None = None,
    db_path: Path = DB_PATH,
) -> tuple[int, float, list[dict[str, Any]]]:
    with get_conn(db_path) as conn:
        items = conn.execute(
            """
            SELECT c.product_id, c.quantity, p.name, p.price, p.stock
            FROM cart_items c
            JOIN products p ON p.id = c.product_id
            WHERE c.user_id = ? AND p.is_active = 1
            """,
            (user_id,),
        ).fetchall()
        if not items:
            raise ValueError("Cart is empty")

        total = sum(row["quantity"] * row["price"] for row in items)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            """
            INSERT INTO orders (
                user_id, username, customer_name, phone, address,
                total_amount, status, payment_proof_file_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (user_id, username, customer_name, phone, address, total, payment_proof_file_id, now),
        )
        order_id = cur.lastrowid

        order_items = []
        for row in items:
            conn.execute(
                """
                INSERT INTO order_items (order_id, product_id, product_name, unit_price, quantity)
                VALUES (?, ?, ?, ?, ?)
                """,
                (order_id, row["product_id"], row["name"], row["price"], row["quantity"]),
            )
            new_stock = max(0, row["stock"] - row["quantity"])
            conn.execute("UPDATE products SET stock = ? WHERE id = ?", (new_stock, row["product_id"]))
            order_items.append(dict(row))

        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user_id,))
        return order_id, total, order_items


def get_user_orders(user_id: int, limit: int = 10, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def get_recent_orders(limit: int = 15, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM orders ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_order(order_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not row:
            return None
        order = dict(row)
        items = conn.execute(
            "SELECT * FROM order_items WHERE order_id = ?", (order_id,)
        ).fetchall()
        order["items"] = [dict(i) for i in items]
        return order


def update_order_status(order_id: int, status: str, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id))


def get_setting(key: str, default: str | None = None, db_path: Path = DB_PATH) -> str | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )


def get_brands(db_path: Path = DB_PATH) -> list[str]:
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT name FROM brands ORDER BY rowid").fetchall()
        brands = [r["name"] for r in rows]
        cat_rows = conn.execute(
            "SELECT DISTINCT category FROM products WHERE is_active = 1"
        ).fetchall()
        for r in cat_rows:
            if r["category"] not in brands:
                brands.append(r["category"])
        return brands


def add_brand(name: str, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO brands (name) VALUES (?)", (name.strip(),))


def rename_brand(old_name: str, new_name: str, db_path: Path = DB_PATH) -> None:
    new_name = new_name.strip()
    if not new_name or new_name == old_name:
        return
    with get_conn(db_path) as conn:
        existing = conn.execute("SELECT 1 FROM brands WHERE name = ?", (new_name,)).fetchone()
        if existing:
            conn.execute("DELETE FROM brands WHERE name = ?", (old_name,))
        else:
            conn.execute("UPDATE brands SET name = ? WHERE name = ?", (new_name, old_name))
        conn.execute("UPDATE products SET category = ? WHERE category = ?", (new_name, old_name))


def delete_brand(name: str, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM brands WHERE name = ?", (name,))
        conn.execute(
            "DELETE FROM cart_items WHERE product_id IN (SELECT id FROM products WHERE category = ?)",
            (name,),
        )
        conn.execute("UPDATE products SET is_active = 0 WHERE category = ?", (name,))
