"""Database layer for the Telegram mini shop bot (SQLite locally, PostgreSQL when DATABASE_URL is set)."""

import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).parent / "shop.db"


def _get_database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url


class _PgRow(dict):
    """Dict row that also supports integer indexing like sqlite3.Row."""

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class _PgCursor:
    def __init__(self, cur: Any) -> None:
        self._cur = cur

    @property
    def rowcount(self) -> int:
        return int(getattr(self._cur, "rowcount", 0) or 0)

    def fetchone(self) -> _PgRow | None:
        row = self._cur.fetchone()
        return _PgRow(row) if row is not None else None

    def fetchall(self) -> list[_PgRow]:
        return [_PgRow(r) for r in self._cur.fetchall()]


_READ_CACHE: dict[Any, tuple[float, Any]] = {}


def _rc_get(key: Any, ttl: float = 15.0) -> Any:
    entry = _READ_CACHE.get(key)
    if entry is not None and (time.time() - entry[0] < ttl):
        return entry[1]
    return None


def _rc_set(key: Any, val: Any) -> None:
    _READ_CACHE[key] = (time.time(), val)


class _PgConn:
    """Thin wrapper around a psycopg connection matching sqlite3.Connection usage."""

    is_postgres = True

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _PgCursor:
        if not sql.lstrip().upper().startswith(("SELECT", "PRAGMA")):
            _READ_CACHE.clear()
        pg_sql = sql.replace("?", "%s")
        cur = self._conn.cursor()
        cur.execute(pg_sql, params)
        return _PgCursor(cur)

    def executemany(self, sql: str, seq_of_params: list[tuple[Any, ...]]) -> None:
        _READ_CACHE.clear()
        pg_sql = sql.replace("?", "%s")
        with self._conn.cursor() as cur:
            cur.executemany(pg_sql, seq_of_params)


_PG_LOCAL = threading.local()


def _get_pg_conn(database_url: str):
    import psycopg
    from psycopg.rows import dict_row

    conn = getattr(_PG_LOCAL, "conn", None)
    last_used = getattr(_PG_LOCAL, "last_used", 0.0)
    if conn is not None:
        if getattr(conn, "closed", True) or (time.time() - last_used > 240):
            try:
                conn.close()
            except Exception:
                pass
            conn = None
    if conn is None:
        conn = psycopg.connect(database_url, row_factory=dict_row, connect_timeout=10)
        _PG_LOCAL.conn = conn
    _PG_LOCAL.last_used = time.time()
    return conn


@contextmanager
def get_conn(db_path: Path = DB_PATH):
    """Yield a database connection (PostgreSQL if DATABASE_URL is set, else SQLite)."""
    database_url = _get_database_url()
    if database_url and db_path == DB_PATH:
        import psycopg

        conn = _get_pg_conn(database_url)
        try:
            yield _PgConn(conn)
            conn.commit()
            _PG_LOCAL.last_used = time.time()
        except (psycopg.OperationalError, psycopg.InterfaceError):
            try:
                conn.close()
            except Exception:
                pass
            _PG_LOCAL.conn = None
            conn = _get_pg_conn(database_url)
            raise
        except Exception:
            try:
                conn.rollback()
            except Exception:
                _PG_LOCAL.conn = None
            raise
        return

    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    before_changes = conn.total_changes
    try:
        yield conn
        conn.commit()
        if db_path == DB_PATH and conn.total_changes != before_changes:
            _READ_CACHE.clear()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path = DB_PATH) -> None:
    """Initialize database tables and seed sample products if empty."""
    with get_conn(db_path) as conn:
        if getattr(conn, "is_postgres", False):
            ddl_statements = [
                """
                CREATE TABLE IF NOT EXISTS products (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'ទូទៅ',
                    price DOUBLE PRECISION NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    image_file_id TEXT,
                    stock INTEGER NOT NULL DEFAULT 10,
                    is_active INTEGER NOT NULL DEFAULT 1
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS cart_items (
                    user_id BIGINT NOT NULL,
                    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (user_id, product_id)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    customer_name TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    address TEXT NOT NULL,
                    total_amount DOUBLE PRECISION NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    payment_proof_file_id TEXT,
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS order_items (
                    id SERIAL PRIMARY KEY,
                    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
                    product_id INTEGER NOT NULL,
                    product_name TEXT NOT NULL,
                    unit_price DOUBLE PRECISION NOT NULL,
                    quantity INTEGER NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS refund_requests (
                    id SERIAL PRIMARY KEY,
                    request_code TEXT NOT NULL UNIQUE,
                    order_id INTEGER NOT NULL,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    amount DOUBLE PRECISION NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL,
                    proof_file_id TEXT,
                    refund_method TEXT NOT NULL DEFAULT 'credit',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    tx_id TEXT UNIQUE,
                    admin_id BIGINT,
                    admin_note TEXT,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS brands (
                    id SERIAL PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS free_resources (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    res_type TEXT NOT NULL,
                    file_id TEXT,
                    url TEXT,
                    description TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS bot_users (
                    user_id BIGINT PRIMARY KEY,
                    first_name TEXT NOT NULL DEFAULT '',
                    last_seen TEXT NOT NULL,
                    credit_balance DOUBLE PRECISION NOT NULL DEFAULT 0,
                    is_frozen INTEGER NOT NULL DEFAULT 0
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS auto_replies (
                    id SERIAL PRIMARY KEY,
                    keywords TEXT NOT NULL,
                    reply TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS topups (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    amount DOUBLE PRECISION NOT NULL,
                    proof_file_id TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS tool_rentals (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    deal_type TEXT NOT NULL DEFAULT 'rent',
                    price DOUBLE PRECISION NOT NULL,
                    duration TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    image_file_id TEXT,
                    stock INTEGER NOT NULL DEFAULT 1,
                    is_active INTEGER NOT NULL DEFAULT 1
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS resellers (
                    user_id BIGINT PRIMARY KEY,
                    api_key TEXT UNIQUE NOT NULL,
                    discount_pct DOUBLE PRECISION NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS khqr_transactions (
                    md5 TEXT PRIMARY KEY,
                    tx_id TEXT UNIQUE,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    customer_name TEXT NOT NULL DEFAULT '',
                    amount DOUBLE PRECISION NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    to_account TEXT NOT NULL DEFAULT '',
                    chat_id BIGINT NOT NULL DEFAULT 0,
                    msg_id BIGINT NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    created_at TEXT NOT NULL,
                    paid_at TEXT
                )
                """,
            ]
            for stmt in ddl_statements:
                conn.execute(stmt)
            conn.execute(
                "ALTER TABLE bot_users ADD COLUMN IF NOT EXISTS credit_balance DOUBLE PRECISION NOT NULL DEFAULT 0"
            )
            conn.execute(
                "ALTER TABLE bot_users ADD COLUMN IF NOT EXISTS is_frozen INTEGER NOT NULL DEFAULT 0"
            )
            conn.execute(
                "ALTER TABLE tool_rentals ADD COLUMN IF NOT EXISTS stock INTEGER NOT NULL DEFAULT 1"
            )
        else:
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

                CREATE TABLE IF NOT EXISTS refund_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_code TEXT NOT NULL UNIQUE,
                    order_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    amount REAL NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL,
                    proof_file_id TEXT,
                    refund_method TEXT NOT NULL DEFAULT 'credit',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    tx_id TEXT UNIQUE,
                    admin_id INTEGER,
                    admin_note TEXT,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                );

                CREATE TABLE IF NOT EXISTS brands (
                    name TEXT PRIMARY KEY
                );

                CREATE TABLE IF NOT EXISTS free_resources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    res_type TEXT NOT NULL,
                    file_id TEXT,
                    url TEXT,
                    description TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bot_users (
                    user_id INTEGER PRIMARY KEY,
                    first_name TEXT NOT NULL DEFAULT '',
                    last_seen TEXT NOT NULL,
                    credit_balance REAL NOT NULL DEFAULT 0,
                    is_frozen INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS auto_replies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    keywords TEXT NOT NULL,
                    reply TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS topups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    amount REAL NOT NULL,
                    proof_file_id TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tool_rentals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    deal_type TEXT NOT NULL DEFAULT 'rent',
                    price REAL NOT NULL,
                    duration TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    image_file_id TEXT,
                    stock INTEGER NOT NULL DEFAULT 1,
                    is_active INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS resellers (
                    user_id INTEGER PRIMARY KEY,
                    api_key TEXT UNIQUE NOT NULL,
                    discount_pct REAL NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS khqr_transactions (
                    md5 TEXT PRIMARY KEY,
                    tx_id TEXT UNIQUE,
                    user_id INTEGER NOT NULL,
                    username TEXT,
                    customer_name TEXT NOT NULL DEFAULT '',
                    amount REAL NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    to_account TEXT NOT NULL DEFAULT '',
                    chat_id INTEGER NOT NULL DEFAULT 0,
                    msg_id INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    created_at TEXT NOT NULL,
                    paid_at TEXT
                );
                """
            )
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(bot_users)").fetchall()]
            if "credit_balance" not in cols:
                conn.execute("ALTER TABLE bot_users ADD COLUMN credit_balance REAL NOT NULL DEFAULT 0")
            if "is_frozen" not in cols:
                conn.execute("ALTER TABLE bot_users ADD COLUMN is_frozen INTEGER NOT NULL DEFAULT 0")
            tcols = [r["name"] for r in conn.execute("PRAGMA table_info(tool_rentals)").fetchall()]
            if "stock" not in tcols:
                conn.execute("ALTER TABLE tool_rentals ADD COLUMN stock INTEGER NOT NULL DEFAULT 1")

        brand_count = conn.execute("SELECT COUNT(*) FROM brands").fetchone()[0]
        if brand_count == 0:
            for b in ("OPPO", "VIVO", "HONOR", "HUAWEI", "XIAOMI"):
                conn.execute(
                    "INSERT INTO brands (name) VALUES (?) ON CONFLICT (name) DO NOTHING", (b,)
                )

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
    if db_path == DB_PATH:
        cached = _rc_get(("prods_cat", category))
        if cached is not None:
            return [dict(r) for r in cached]
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM products WHERE is_active = 1 AND category = ? ORDER BY id",
            (category,),
        ).fetchall()
        res = [dict(r) for r in rows]
        if db_path == DB_PATH:
            _rc_set(("prods_cat", category), res)
        return [dict(r) for r in res]


def get_all_products(active_only: bool = True, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    if db_path == DB_PATH:
        cached = _rc_get(("all_prods", active_only))
        if cached is not None:
            return [dict(r) for r in cached]
    with get_conn(db_path) as conn:
        query = "SELECT * FROM products"
        if active_only:
            query += " WHERE is_active = 1"
        query += " ORDER BY category, id"
        rows = conn.execute(query).fetchall()
        res = [dict(r) for r in rows]
        if db_path == DB_PATH:
            _rc_set(("all_prods", active_only), res)
        return [dict(r) for r in res]


def get_product(product_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    if db_path == DB_PATH:
        cached = _rc_get(("prod", product_id))
        if cached is not None:
            return dict(cached)
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        res = dict(row) if row else None
        if db_path == DB_PATH and res is not None:
            _rc_set(("prod", product_id), res)
        return dict(res) if res is not None else None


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
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO products (name, category, price, description, image_file_id, stock)
                VALUES (?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (name, category, price, description, image_file_id, stock),
            )
            return cur.fetchone()[0]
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


_ALLOWED_PRODUCT_FIELDS = {"name", "price", "stock", "description", "image_file_id", "category"}


def update_product_field(
    product_id: int, field: str, value: Any, db_path: Path = DB_PATH
) -> None:
    if field not in _ALLOWED_PRODUCT_FIELDS:
        raise ValueError(f"Invalid product field: {field}")
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE products SET {field} = ? WHERE id = ?", (value, product_id))


def add_to_cart(user_id: int, product_id: int, qty: int = 1, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO cart_items (user_id, product_id, quantity)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, product_id)
            DO UPDATE SET quantity = cart_items.quantity + EXCLUDED.quantity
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
    if db_path == DB_PATH:
        cached = _rc_get(("cart", user_id))
        if cached is not None:
            return [dict(r) for r in cached]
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
        res = [dict(r) for r in rows]
        if db_path == DB_PATH:
            _rc_set(("cart", user_id), res)
        return [dict(r) for r in res]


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
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO orders (
                    user_id, username, customer_name, phone, address,
                    total_amount, status, payment_proof_file_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                RETURNING id
                """,
                (user_id, username, customer_name, phone, address, total, payment_proof_file_id, now),
            )
            order_id = cur.fetchone()[0]
        else:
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


def create_direct_order(
    user_id: int,
    username: str | None,
    customer_name: str,
    product_id: int,
    quantity: int = 1,
    db_path: Path = DB_PATH,
) -> tuple[int, float, list[dict[str, Any]]]:
    """Create a confirmed digital order directly for one product without touching cart_items."""
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT id AS product_id, name, price, stock FROM products WHERE id = ? AND is_active = 1",
            (product_id,),
        ).fetchone()
        if not row:
            raise ValueError("Product not found")
        total = float(row["price"]) * quantity
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO orders (
                    user_id, username, customer_name, phone, address,
                    total_amount, status, payment_proof_file_id, created_at
                )
                VALUES (?, ?, ?, '-', 'Digital Direct Delivery', ?, 'confirmed', NULL, ?)
                RETURNING id
                """,
                (user_id, username, customer_name, total, now),
            )
            order_id = cur.fetchone()[0]
        else:
            cur = conn.execute(
                """
                INSERT INTO orders (
                    user_id, username, customer_name, phone, address,
                    total_amount, status, payment_proof_file_id, created_at
                )
                VALUES (?, ?, ?, '-', 'Digital Direct Delivery', ?, 'confirmed', NULL, ?)
                """,
                (user_id, username, customer_name, total, now),
            )
            order_id = cur.lastrowid

        conn.execute(
            """
            INSERT INTO order_items (order_id, product_id, product_name, unit_price, quantity)
            VALUES (?, ?, ?, ?, ?)
            """,
            (order_id, row["product_id"], row["name"], row["price"], quantity),
        )
        new_stock = max(0, int(row["stock"]) - quantity)
        conn.execute("UPDATE products SET stock = ? WHERE id = ?", (new_stock, row["product_id"]))
        item = dict(row)
        item["quantity"] = quantity
        return order_id, total, [item]


def create_tool_order(
    user_id: int,
    username: str | None,
    customer_name: str,
    tool_id: int,
    tool_name: str,
    unit_price: float,
    quantity: int = 1,
    note: str = "-",
    deal_type: str = "rent",
    duration: str = "",
    proof_file_id: str | None = None,
    db_path: Path = DB_PATH,
) -> int:
    """Create a PENDING tool rental/purchase order in existing orders/order_items tables."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = round(float(unit_price) * int(quantity), 2)
    addr = f"tool:{tool_id}:{deal_type}:{duration}".strip(":")
    with get_conn(db_path) as conn:
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO orders (
                    user_id, username, customer_name, phone, address,
                    total_amount, status, payment_proof_file_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                RETURNING id
                """,
                (user_id, username, customer_name, (note or "-")[:200], addr[:200], total, proof_file_id, now),
            )
            order_id = cur.fetchone()[0]
        else:
            cur = conn.execute(
                """
                INSERT INTO orders (
                    user_id, username, customer_name, phone, address,
                    total_amount, status, payment_proof_file_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (user_id, username, customer_name, (note or "-")[:200], addr[:200], total, proof_file_id, now),
            )
            order_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO order_items (order_id, product_id, product_name, unit_price, quantity)
            VALUES (?, ?, ?, ?, ?)
            """,
            (order_id, tool_id, tool_name, float(unit_price), int(quantity)),
        )
        return int(order_id)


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


_SETTINGS_CACHE: dict[str, str | None] = {}
_SETTINGS_CACHE_TS: dict[str, float] = {}


def get_setting(key: str, default: str | None = None, db_path: Path = DB_PATH) -> str | None:
    now = time.time()
    if db_path == DB_PATH and key in _SETTINGS_CACHE and (now - _SETTINGS_CACHE_TS.get(key, 0.0) < 15.0):
        val = _SETTINGS_CACHE[key]
        return val if val is not None else default
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        val = row["value"] if row else None
        if db_path == DB_PATH:
            _SETTINGS_CACHE[key] = val
            _SETTINGS_CACHE_TS[key] = now
        return val if val is not None else default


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
    if db_path == DB_PATH:
        _SETTINGS_CACHE[key] = value
        _SETTINGS_CACHE_TS[key] = time.time()


def get_brands(db_path: Path = DB_PATH) -> list[str]:
    if db_path == DB_PATH:
        cached = _rc_get("brands")
        if cached is not None:
            return list(cached)
    with get_conn(db_path) as conn:
        order_col = "id" if getattr(conn, "is_postgres", False) else "rowid"
        rows = conn.execute(f"SELECT name FROM brands ORDER BY {order_col}").fetchall()
        brands = [r["name"] for r in rows]
        cat_rows = conn.execute(
            "SELECT DISTINCT category FROM products WHERE is_active = 1"
        ).fetchall()
        for r in cat_rows:
            if r["category"] not in brands:
                brands.append(r["category"])
        brands.sort(key=lambda b: (0 if b.strip().lower() == "digital tools" else 1))
        if db_path == DB_PATH:
            _rc_set("brands", list(brands))
        return brands


def add_brand(name: str, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO brands (name) VALUES (?) ON CONFLICT (name) DO NOTHING",
            (name.strip(),),
        )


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


def get_free_resources(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    if db_path == DB_PATH:
        cached = _rc_get("free_res")
        if cached is not None:
            return [dict(r) for r in cached]
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM free_resources ORDER BY id DESC").fetchall()
        res = [dict(r) for r in rows]
        if db_path == DB_PATH:
            _rc_set("free_res", res)
        return [dict(r) for r in res]


def get_free_resource(res_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    if db_path == DB_PATH:
        cached = _rc_get(("free_res_one", res_id))
        if cached is not None:
            return dict(cached)
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM free_resources WHERE id = ?", (res_id,)).fetchone()
        res = dict(row) if row else None
        if db_path == DB_PATH and res is not None:
            _rc_set(("free_res_one", res_id), res)
        return dict(res) if res is not None else None


def add_free_resource(
    title: str,
    res_type: str,
    file_id: str | None = None,
    url: str | None = None,
    description: str = "",
    db_path: Path = DB_PATH,
) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO free_resources (title, res_type, file_id, url, description, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (title, res_type, file_id, url, description, now),
            )
            return cur.fetchone()[0]
        cur = conn.execute(
            """
            INSERT INTO free_resources (title, res_type, file_id, url, description, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (title, res_type, file_id, url, description, now),
        )
        return cur.lastrowid


def delete_free_resource(res_id: int, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM free_resources WHERE id = ?", (res_id,))


def update_free_resource_title(res_id: int, title: str, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("UPDATE free_resources SET title = ? WHERE id = ?", (title.strip(), res_id))


def record_user(user_id: int, first_name: str = "", db_path: Path = DB_PATH) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO bot_users (user_id, first_name, last_seen)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                first_name = EXCLUDED.first_name,
                last_seen = EXCLUDED.last_seen
            """,
            (user_id, first_name, now),
        )


def get_all_user_ids(db_path: Path = DB_PATH) -> list[int]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT user_id FROM bot_users
            UNION
            SELECT DISTINCT user_id FROM orders
            UNION
            SELECT DISTINCT user_id FROM cart_items
            """
        ).fetchall()
        return [int(r[0]) for r in rows]


def get_recent_users(limit: int = 15, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT user_id, first_name, credit_balance, COALESCE(is_frozen, 0) AS is_frozen, last_seen FROM bot_users ORDER BY last_seen DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def is_user_frozen(user_id: int, db_path: Path = DB_PATH) -> bool:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(is_frozen, 0) AS is_frozen FROM bot_users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return bool(row and row["is_frozen"])


def set_user_frozen(user_id: int, frozen: int, db_path: Path = DB_PATH) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO bot_users (user_id, first_name, last_seen, credit_balance, is_frozen)
            VALUES (?, '', ?, 0, ?)
            ON CONFLICT(user_id) DO UPDATE SET is_frozen = EXCLUDED.is_frozen
            """,
            (user_id, now, 1 if frozen else 0),
        )


def force_deduct_user_credit(user_id: int, amount: float, db_path: Path = DB_PATH) -> float:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT credit_balance FROM bot_users WHERE user_id = ?", (user_id,)
        ).fetchone()
        bal = float(row["credit_balance"]) if row else 0.0
        new_bal = max(0.0, round(bal - amount, 4))
        conn.execute(
            "UPDATE bot_users SET credit_balance = ? WHERE user_id = ?",
            (new_bal, user_id),
        )
        return new_bal


def is_proof_used(file_unique_id: str, db_path: Path = DB_PATH) -> bool:
    if not file_unique_id:
        return False
    return get_setting(f"used_proof:{file_unique_id}", None, db_path) is not None


def mark_proof_used(file_unique_id: str, user_id: int, db_path: Path = DB_PATH) -> None:
    if not file_unique_id:
        return
    set_setting(f"used_proof:{file_unique_id}", str(user_id), db_path)


def get_auto_replies(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT * FROM auto_replies ORDER BY id").fetchall()
        return [dict(r) for r in rows]


def add_auto_reply(keywords: str, reply: str, db_path: Path = DB_PATH) -> int:
    with get_conn(db_path) as conn:
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                "INSERT INTO auto_replies (keywords, reply) VALUES (?, ?) RETURNING id",
                (keywords.strip(), reply.strip()),
            )
            return cur.fetchone()[0]
        cur = conn.execute(
            "INSERT INTO auto_replies (keywords, reply) VALUES (?, ?)",
            (keywords.strip(), reply.strip()),
        )
        return cur.lastrowid


def delete_auto_reply(ar_id: int, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM auto_replies WHERE id = ?", (ar_id,))


def get_user_credit(user_id: int, db_path: Path = DB_PATH) -> float:
    if db_path == DB_PATH:
        cached = _rc_get(("credit", user_id))
        if cached is not None:
            return float(cached)
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT credit_balance FROM bot_users WHERE user_id = ?", (user_id,)
        ).fetchone()
        val = float(row["credit_balance"]) if row else 0.0
        if db_path == DB_PATH:
            _rc_set(("credit", user_id), val)
        return val


def add_user_credit(user_id: int, amount: float, db_path: Path = DB_PATH) -> float:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO bot_users (user_id, first_name, last_seen, credit_balance)
            VALUES (?, '', ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                credit_balance = bot_users.credit_balance + EXCLUDED.credit_balance,
                last_seen = EXCLUDED.last_seen
            """,
            (user_id, now, amount),
        )
        row = conn.execute(
            "SELECT credit_balance FROM bot_users WHERE user_id = ?", (user_id,)
        ).fetchone()
        return float(row["credit_balance"]) if row else 0.0


def deduct_user_credit(user_id: int, amount: float, db_path: Path = DB_PATH) -> bool:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT credit_balance FROM bot_users WHERE user_id = ?", (user_id,)
        ).fetchone()
        bal = float(row["credit_balance"]) if row else 0.0
        if bal + 1e-9 < amount:
            return False
        new_bal = max(0.0, round(bal - amount, 4))
        conn.execute(
            "UPDATE bot_users SET credit_balance = ? WHERE user_id = ?",
            (new_bal, user_id),
        )
        return True


def create_topup(
    user_id: int,
    username: str | None,
    customer_name: str,
    amount: float,
    proof_file_id: str | None,
    db_path: Path = DB_PATH,
) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO topups (user_id, username, customer_name, amount, proof_file_id, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                RETURNING id
                """,
                (user_id, username, customer_name, amount, proof_file_id, now),
            )
            return cur.fetchone()[0]
        cur = conn.execute(
            """
            INSERT INTO topups (user_id, username, customer_name, amount, proof_file_id, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
            """,
            (user_id, username, customer_name, amount, proof_file_id, now),
        )
        return cur.lastrowid


def get_topup(topup_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM topups WHERE id = ?", (topup_id,)).fetchone()
        return dict(row) if row else None


def set_topup_status(topup_id: int, status: str, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("UPDATE topups SET status = ? WHERE id = ?", (status, topup_id))


def get_tool_rentals(active_only: bool = True, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    if db_path == DB_PATH:
        cached = _rc_get(("tools", active_only))
        if cached is not None:
            return [dict(r) for r in cached]
    with get_conn(db_path) as conn:
        q = "SELECT * FROM tool_rentals"
        if active_only:
            q += " WHERE is_active = 1"
        q += " ORDER BY id DESC"
        rows = conn.execute(q).fetchall()
        res = [dict(r) for r in rows]
        if db_path == DB_PATH:
            _rc_set(("tools", active_only), res)
        return [dict(r) for r in res]


def get_tool_rental(item_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    if db_path == DB_PATH:
        cached = _rc_get(("tool_one", item_id))
        if cached is not None:
            return dict(cached)
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM tool_rentals WHERE id = ?", (item_id,)).fetchone()
        res = dict(row) if row else None
        if db_path == DB_PATH and res is not None:
            _rc_set(("tool_one", item_id), res)
        return dict(res) if res is not None else None


def add_tool_rental(
    name: str,
    deal_type: str,
    price: float,
    duration: str = "",
    description: str = "",
    image_file_id: str | None = None,
    stock: int = 1,
    db_path: Path = DB_PATH,
) -> int:
    with get_conn(db_path) as conn:
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO tool_rentals (name, deal_type, price, duration, description, image_file_id, stock)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (name, deal_type, price, duration, description, image_file_id, stock),
            )
            return cur.fetchone()[0]
        cur = conn.execute(
            """
            INSERT INTO tool_rentals (name, deal_type, price, duration, description, image_file_id, stock)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (name, deal_type, price, duration, description, image_file_id, stock),
        )
        return cur.lastrowid


_ALLOWED_TOOL_FIELDS = {"name", "deal_type", "price", "duration", "description", "image_file_id", "stock"}


def update_tool_rental_field(
    item_id: int, field: str, value: Any, db_path: Path = DB_PATH
) -> None:
    if field not in _ALLOWED_TOOL_FIELDS:
        raise ValueError(f"Invalid tool_rentals field: {field}")
    with get_conn(db_path) as conn:
        conn.execute(f"UPDATE tool_rentals SET {field} = ? WHERE id = ?", (value, item_id))


def deduct_tool_stock(item_id: int, qty: int = 1, db_path: Path = DB_PATH) -> bool:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT stock FROM tool_rentals WHERE id = ?", (item_id,)).fetchone()
        if not row or int(row["stock"]) < qty:
            return False
        conn.execute("UPDATE tool_rentals SET stock = stock - ? WHERE id = ?", (qty, item_id))
        return True


def get_reseller(user_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM resellers WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def get_reseller_by_key(api_key: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM resellers WHERE api_key = ? AND is_active = 1", (api_key.strip(),)
        ).fetchone()
        return dict(row) if row else None


def create_or_rotate_reseller_key(
    user_id: int, discount_pct: float | None = None, db_path: Path = DB_PATH
) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new_key = "rk_" + secrets.token_hex(20)
    with get_conn(db_path) as conn:
        existing = conn.execute("SELECT discount_pct FROM resellers WHERE user_id = ?", (user_id,)).fetchone()
        disc = float(existing["discount_pct"]) if (existing and discount_pct is None) else float(discount_pct or 0.0)
        conn.execute(
            """
            INSERT INTO resellers (user_id, api_key, discount_pct, is_active, created_at)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                api_key = EXCLUDED.api_key,
                discount_pct = EXCLUDED.discount_pct,
                is_active = 1
            """,
            (user_id, new_key, disc, now),
        )
    return new_key


def set_reseller_discount(user_id: int, discount_pct: float, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE resellers SET discount_pct = ? WHERE user_id = ?",
            (max(0.0, min(90.0, discount_pct)), user_id),
        )


def set_reseller_active(user_id: int, is_active: int, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("UPDATE resellers SET is_active = ? WHERE user_id = ?", (is_active, user_id))


def list_resellers(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT r.*, COALESCE(u.first_name, '') AS first_name, COALESCE(u.credit_balance, 0) AS credit_balance
            FROM resellers r
            LEFT JOIN bot_users u ON u.user_id = r.user_id
            ORDER BY r.created_at DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def delete_tool_rental(item_id: int, db_path: Path = DB_PATH) -> None:
    with get_conn(db_path) as conn:
        conn.execute("UPDATE tool_rentals SET is_active = 0 WHERE id = ?", (item_id,))


def update_free_resource_content(
    res_id: int,
    res_type: str,
    file_id: str | None = None,
    url: str | None = None,
    description: str = "",
    db_path: Path = DB_PATH,
) -> None:
    with get_conn(db_path) as conn:
        conn.execute(
            """
            UPDATE free_resources
            SET res_type = ?, file_id = ?, url = ?, description = ?
            WHERE id = ?
            """,
            (res_type, file_id, url, description, res_id),
        )


def migrate_pg_to_sqlite(db_path: Path = DB_PATH) -> dict[str, int]:
    """Copy all tables from PostgreSQL (DATABASE_URL) into local SQLite shop.db."""
    database_url = _get_database_url()
    if not database_url:
        raise RuntimeError("DATABASE_URL is not set.")

    import psycopg
    from psycopg.rows import dict_row

    # 1. Initialize local SQLite schema without touching PostgreSQL
    saved_url = os.environ.pop("DATABASE_URL", None)
    try:
        init_db(db_path)
    finally:
        if saved_url is not None:
            os.environ["DATABASE_URL"] = saved_url

    tables = [
        "brands",
        "products",
        "cart_items",
        "orders",
        "order_items",
        "settings",
        "free_resources",
        "bot_users",
        "auto_replies",
        "topups",
        "tool_rentals",
        "resellers",
        "khqr_transactions",
    ]
    clear_order = [
        "khqr_transactions",
        "order_items",
        "orders",
        "cart_items",
        "products",
        "brands",
        "settings",
        "free_resources",
        "bot_users",
        "auto_replies",
        "topups",
        "tool_rentals",
        "resellers",
    ]

    counts: dict[str, int] = {}
    pg_conn = psycopg.connect(database_url, row_factory=dict_row, connect_timeout=15)
    sq_conn = sqlite3.connect(db_path)
    try:
        sq_conn.execute("PRAGMA foreign_keys = OFF")
        for tbl in clear_order:
            sq_conn.execute(f"DELETE FROM {tbl}")

        for tbl in tables:
            with pg_conn.cursor() as cur:
                cur.execute(f"SELECT * FROM {tbl}")
                rows = cur.fetchall()
            counts[tbl] = len(rows)
            if not rows:
                continue
            sq_cols = {r[1] for r in sq_conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            cols = [c for c in rows[0].keys() if c in sq_cols]
            if not cols:
                continue
            col_list = ", ".join(cols)
            placeholders = ", ".join("?" for _ in cols)
            values = [tuple(r[c] for c in cols) for r in rows]
            sq_conn.executemany(
                f"INSERT OR REPLACE INTO {tbl} ({col_list}) VALUES ({placeholders})",
                values,
            )
        sq_conn.commit()
    except Exception:
        sq_conn.rollback()
        raise
    finally:
        pg_conn.close()
        sq_conn.close()

    return counts


def create_khqr_tx(
    md5: str,
    user_id: int,
    username: str | None,
    customer_name: str,
    amount: float,
    currency: str,
    to_account: str,
    chat_id: int,
    msg_id: int,
    db_path: Path = DB_PATH,
) -> None:
    """Record a pending KHQR payment invoice."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO khqr_transactions (
                md5, user_id, username, customer_name, amount, currency,
                to_account, chat_id, msg_id, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
            ON CONFLICT(md5) DO NOTHING
            """,
            (
                md5,
                user_id,
                username,
                customer_name or "",
                float(amount),
                currency.upper(),
                to_account,
                chat_id,
                msg_id,
                now,
            ),
        )


def get_khqr_tx(md5: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """Fetch a KHQR transaction record by MD5."""
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM khqr_transactions WHERE md5 = ?", (md5,)).fetchone()
        return dict(row) if row else None


def get_recent_pending_khqr_by_amount(
    amount: float,
    currency: str = "USD",
    max_age_minutes: int = 30,
    limit: int = 5,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """Fetch recent PENDING KHQR invoices matching exact amount and currency."""
    cutoff = (datetime.now() - timedelta(minutes=max_age_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM khqr_transactions
            WHERE status = 'PENDING'
              AND UPPER(currency) = ?
              AND ABS(amount - ?) <= 0.001
              AND created_at >= ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (currency.strip().upper(), float(amount), cutoff, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]


def mark_khqr_manual(md5: str, db_path: Path = DB_PATH) -> None:
    """Mark a pending KHQR invoice as handled manually (e.g. screenshot submitted)."""
    with get_conn(db_path) as conn:
        conn.execute(
            "UPDATE khqr_transactions SET status = 'MANUAL' WHERE md5 = ? AND status = 'PENDING'",
            (md5,),
        )


def reject_khqr_tx(md5: str, db_path: Path = DB_PATH) -> bool:
    """Reject a PENDING KHQR invoice atomically. Returns True if updated."""
    with get_conn(db_path) as conn:
        cur = conn.execute(
            "UPDATE khqr_transactions SET status = 'REJECTED' WHERE md5 = ? AND status = 'PENDING'",
            (md5,),
        )
        return getattr(cur._cur if hasattr(cur, "_cur") else cur, "rowcount", 1) > 0


def claim_and_credit_khqr(
    md5: str,
    tx_id: str,
    user_id: int,
    amount: float,
    username: str | None = None,
    customer_name: str = "",
    db_path: Path = DB_PATH,
) -> tuple[bool, float, str]:
    """Atomically claim a verified KHQR payment (by md5 & tx_id) and credit the user."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    clean_tx_id = (tx_id or md5).strip()
    with get_conn(db_path) as conn:
        if not getattr(conn, "is_postgres", False):
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT status, user_id, amount FROM khqr_transactions WHERE md5 = ?",
            (md5,),
        ).fetchone()
        if row and str(row["status"]).upper() in ("PAID", "REJECTED"):
            bal_row = conn.execute(
                "SELECT credit_balance FROM bot_users WHERE user_id = ?", (user_id,)
            ).fetchone()
            return False, float(bal_row["credit_balance"]) if bal_row else 0.0, f"already_{str(row['status']).lower()}"

        dup_tx = conn.execute(
            "SELECT md5 FROM khqr_transactions WHERE tx_id = ? AND status = 'PAID'",
            (clean_tx_id,),
        ).fetchone()
        if dup_tx:
            bal_row = conn.execute(
                "SELECT credit_balance FROM bot_users WHERE user_id = ?", (user_id,)
            ).fetchone()
            return False, float(bal_row["credit_balance"]) if bal_row else 0.0, "duplicate_tx_id"

        if row:
            cur = conn.execute(
                """
                UPDATE khqr_transactions
                SET status = 'PAID', tx_id = ?, paid_at = ?
                WHERE md5 = ? AND status != 'PAID'
                """,
                (clean_tx_id, now, md5),
            )
            if getattr(cur._cur if hasattr(cur, "_cur") else cur, "rowcount", 1) == 0:
                return False, 0.0, "already_claimed"
        else:
            conn.execute(
                """
                INSERT INTO khqr_transactions (
                    md5, tx_id, user_id, username, customer_name, amount,
                    currency, to_account, status, created_at, paid_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'USD', '', 'PAID', ?, ?)
                """,
                (md5, clean_tx_id, user_id, username, customer_name or "", float(amount), now, now),
            )

        conn.execute(
            """
            INSERT INTO bot_users (user_id, first_name, last_seen, credit_balance)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                credit_balance = bot_users.credit_balance + EXCLUDED.credit_balance,
                last_seen = EXCLUDED.last_seen
            """,
            (user_id, customer_name or "Customer", now, float(amount)),
        )
        conn.execute(
            """
            INSERT INTO topups (user_id, username, customer_name, amount, proof_file_id, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'approved', ?)
            """,
            (user_id, username, customer_name or "Customer", float(amount), f"khqr:{clean_tx_id}", now),
        )
        bal_row = conn.execute(
            "SELECT credit_balance FROM bot_users WHERE user_id = ?", (user_id,)
        ).fetchone()
        new_bal = float(bal_row["credit_balance"]) if bal_row else float(amount)
        return True, new_bal, "ok"


def get_active_refund_for_order(order_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM refund_requests WHERE order_id = ? AND status IN ('PENDING', 'APPROVED') ORDER BY id DESC LIMIT 1",
            (order_id,),
        ).fetchone()
        return dict(row) if row else None


def create_refund_request(
    order_id: int,
    user_id: int,
    username: str | None,
    customer_name: str,
    amount: float,
    reason: str,
    proof_file_id: str | None = None,
    db_path: Path = DB_PATH,
) -> tuple[bool, dict[str, Any] | None, str]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    req_code = f"RF{order_id}{int(datetime.now().timestamp()) % 10000}"
    with get_conn(db_path) as conn:
        dup = conn.execute(
            "SELECT id, status FROM refund_requests WHERE order_id = ? AND status IN ('PENDING', 'APPROVED') LIMIT 1",
            (order_id,),
        ).fetchone()
        if dup:
            return False, None, f"already_{str(dup['status']).lower()}"
        if getattr(conn, "is_postgres", False):
            row = conn.execute(
                """
                INSERT INTO refund_requests (
                    request_code, order_id, user_id, username, customer_name,
                    amount, reason, proof_file_id, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
                RETURNING *
                """,
                (req_code, order_id, user_id, username, customer_name, float(amount), reason, proof_file_id, now),
            ).fetchone()
            return True, dict(row), "ok"
        cur = conn.execute(
            """
            INSERT INTO refund_requests (
                request_code, order_id, user_id, username, customer_name,
                amount, reason, proof_file_id, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
            """,
            (req_code, order_id, user_id, username, customer_name, float(amount), reason, proof_file_id, now),
        )
        row = conn.execute("SELECT * FROM refund_requests WHERE id = ?", (cur.lastrowid,)).fetchone()
        return True, (dict(row) if row else None), "ok"


def get_refund_request(refund_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM refund_requests WHERE id = ?", (refund_id,)).fetchone()
        return dict(row) if row else None


def get_refund_requests(status: str | None = None, limit: int = 20, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM refund_requests WHERE status = ? ORDER BY id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM refund_requests ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]


def approve_refund_credit(
    refund_id: int,
    admin_id: int,
    db_path: Path = DB_PATH,
) -> tuple[bool, float, str, str]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM refund_requests WHERE id = ?", (refund_id,)).fetchone()
        if not row or row["status"] != "PENDING":
            return False, 0.0, "", "already_resolved"
        order_id = int(row["order_id"])
        user_id = int(row["user_id"])
        amount = round(float(row["amount"]), 2)
        dup = conn.execute(
            "SELECT id FROM refund_requests WHERE order_id = ? AND status = 'APPROVED' LIMIT 1",
            (order_id,),
        ).fetchone()
        if dup:
            return False, 0.0, "", "order_already_refunded"
        tx_id = f"refund_credit:{refund_id}:{order_id}"
        cur = conn.execute(
            """
            UPDATE refund_requests
            SET status = 'APPROVED', refund_method = 'credit', tx_id = ?, admin_id = ?, resolved_at = ?
            WHERE id = ? AND status = 'PENDING'
            """,
            (tx_id, admin_id, now, refund_id),
        )
        if getattr(cur._cur if hasattr(cur, "_cur") else cur, "rowcount", 1) == 0:
            return False, 0.0, "", "already_resolved"
        conn.execute(
            """
            INSERT INTO bot_users (user_id, first_name, last_seen, credit_balance)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                credit_balance = bot_users.credit_balance + EXCLUDED.credit_balance,
                last_seen = EXCLUDED.last_seen
            """,
            (user_id, row["customer_name"] or "Customer", now, amount),
        )
        conn.execute("UPDATE orders SET status = 'refunded' WHERE id = ?", (order_id,))
        bal_row = conn.execute("SELECT credit_balance FROM bot_users WHERE user_id = ?", (user_id,)).fetchone()
        new_bal = float(bal_row["credit_balance"]) if bal_row else amount
        return True, new_bal, tx_id, "ok"


def approve_refund_manual(
    refund_id: int,
    admin_id: int,
    note: str = "ABA/Bakong Manual Refund",
    db_path: Path = DB_PATH,
) -> tuple[bool, str, str]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM refund_requests WHERE id = ?", (refund_id,)).fetchone()
        if not row or row["status"] != "PENDING":
            return False, "", "already_resolved"
        order_id = int(row["order_id"])
        dup = conn.execute(
            "SELECT id FROM refund_requests WHERE order_id = ? AND status = 'APPROVED' LIMIT 1",
            (order_id,),
        ).fetchone()
        if dup:
            return False, "", "order_already_refunded"
        tx_id = f"refund_bank:{refund_id}:{order_id}"
        cur = conn.execute(
            """
            UPDATE refund_requests
            SET status = 'APPROVED', refund_method = 'bank', tx_id = ?, admin_id = ?, admin_note = ?, resolved_at = ?
            WHERE id = ? AND status = 'PENDING'
            """,
            (tx_id, admin_id, note, now, refund_id),
        )
        if getattr(cur._cur if hasattr(cur, "_cur") else cur, "rowcount", 1) == 0:
            return False, "", "already_resolved"
        conn.execute("UPDATE orders SET status = 'refunded' WHERE id = ?", (order_id,))
        return True, tx_id, "ok"


def reject_refund_request(
    refund_id: int,
    admin_id: int,
    note: str = "",
    db_path: Path = DB_PATH,
) -> bool:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE refund_requests
            SET status = 'REJECTED', admin_id = ?, admin_note = ?, resolved_at = ?
            WHERE id = ? AND status = 'PENDING'
            """,
            (admin_id, note, now, refund_id),
        )
        return getattr(cur._cur if hasattr(cur, "_cur") else cur, "rowcount", 1) > 0
