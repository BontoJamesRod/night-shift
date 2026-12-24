"""The shop itself.

Everything lives in one folder: a SQLite database, a small "disk", a TLS certificate
and a state file. Faults change those real things; the logs and metrics are whatever
the shop then produces. Two things are simulated so that runs repeat exactly:
the clock, and latency (derived from the work SQLite really did, not from wall time).
"""

from __future__ import annotations

import importlib
import json
import os
import random
import sqlite3
import traceback
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from .catalogue import FIXES

DISK_QUOTA = 600_000        # bytes. The "disk" is a folder with a limit, never the real disk.
STEPS_PER_MS = 45           # SQLite virtual machine steps counted as one millisecond
INDEX_SQL = "CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id)"
MIGRATION_SQL = "ALTER TABLE orders ADD COLUMN gift_note TEXT"
PRODUCTS = [
    ("Moss ball", 650), ("Driftwood branch", 1899), ("Neon tetra", 240), ("Glass scraper", 1250),
    ("Sponge filter", 1599), ("Java fern", 799), ("Quiet air pump", 2750), ("Test strips", 1120),
    ("Black sand 5 kg", 1480), ("Snail trap", 560), ("LED hood light", 5400), ("Fish flakes", 480),
]

DEFAULT_STATE = {
    "now": "2026-03-14T01:30:00+00:00",
    "release": "r41", "previous_release": "r41",
    "config": {"payment_timeout_ms": 5000, "pool_size": 10, "log_rotation": True, "workers": 4},
    "previous_config": None,
    "jobs": {"stock_sync_leaks": False},
    "leaked_connections": 0,
    "provider_up": True,
    "payment_mode": "live",
    "cache": {}, "cache_listener": True,
    "applied": [],              # idempotency keys of fixes already carried out
}


class DiskFull(OSError):
    pass


class PoolEmpty(RuntimeError):
    pass


@dataclass
class Response:
    status: int                 # 0 means the TLS handshake failed, so no HTTP response
    ms: float
    body: dict = field(default_factory=dict)


class Shop:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.state = json.loads((self.folder / "state.json").read_text("utf-8"))
        self.db = sqlite3.connect(self.folder / "shop.db", isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA synchronous=OFF")
        self.db.execute("PRAGMA journal_mode=MEMORY")
        self._steps = 0
        self.db.set_progress_handler(self._count_steps, 50)
        self.disk = self.folder / "disk"
        self.disk_used = sum(f.stat().st_size for f in self.disk.rglob("*") if f.is_file())
        self._logfile = open(self.disk / "logs" / "app.log", "a", encoding="utf-8")
        self.cert = x509.load_pem_x509_certificate((self.folder / "cert.pem").read_bytes())
        self.on_log = None          # set by the recorder
        self.busy = 1               # connections in normal use this minute
        self.overload = 0.0         # demand divided by capacity this minute

    # ---- creation and saving ------------------------------------------------------------

    @classmethod
    def create(cls, folder: Path, seed: int = 7) -> Shop:
        folder = Path(folder)
        (folder / "disk" / "receipts").mkdir(parents=True)
        (folder / "disk" / "logs").mkdir()
        (folder / "state.json").write_text(json.dumps(DEFAULT_STATE), "utf-8")
        db = sqlite3.connect(folder / "shop.db")
        db.execute("CREATE TABLE products(id INTEGER PRIMARY KEY, name TEXT, price_cents INTEGER)")
        db.execute("CREATE TABLE orders(id INTEGER PRIMARY KEY, customer_id INTEGER, total_cents INTEGER, created TEXT)")
        db.executemany("INSERT INTO products(name, price_cents) VALUES(?,?)", PRODUCTS)
        rng = random.Random(seed)
        db.executemany("INSERT INTO orders(customer_id,total_cents,created) VALUES(?,?,?)",
                       ((rng.randrange(1, 2500), rng.randrange(500, 9000), "2026-02-01") for _ in range(20_000)))
        db.execute(INDEX_SQL)
        db.commit()
        db.close()
        start = datetime.fromisoformat(DEFAULT_STATE["now"])
        write_certificate(folder, start - timedelta(days=30), start + timedelta(days=60))
        return cls(folder)

    def save(self) -> None:
        tmp = self.folder / "state.tmp"
        tmp.write_text(json.dumps(self.state), "utf-8")
        os.replace(tmp, self.folder / "state.json")

    def close(self) -> None:
        self.save()
        self._logfile.close()
        self.db.close()

    # ---- clock, log, disk, database -------------------------------------------------------

    @property
    def now(self) -> datetime:
        return datetime.fromisoformat(self.state["now"])

    def tick(self, seconds: float) -> None:
        self.state["now"] = (self.now + timedelta(seconds=seconds)).isoformat()

    def log(self, component: str, level: str, message: str, customer_text: str | None = None) -> None:
        """Text typed by a customer goes in its own field, never mixed into the message."""
        if self.on_log:
            self.on_log(self.now, component, level, message, customer_text)
        try:
            self._write(self._logfile, f"{self.state['now']} {level} {component} {message}\n")
        except DiskFull:
            pass                    # the shop keeps going; the log collector still has the line

    def _write(self, handle, text: str) -> None:
        size = len(text.encode("utf-8"))
        if self.disk_used + size > DISK_QUOTA:
            raise DiskFull(28, "No space left on device")
        handle.write(text)
        self.disk_used += size

    def _count_steps(self) -> int:
        self._steps += 50
        return 0

    def query(self, sql: str, args=()) -> tuple[list, float]:
        if self.state["leaked_connections"] + self.busy > self.state["config"]["pool_size"]:
            size = self.state["config"]["pool_size"]
            raise PoolEmpty(f"timed out after 3000 ms waiting for a database connection ({size}/{size} in use)")
        self._steps = 0
        rows = self.db.execute(sql, args).fetchall()
        return rows, 2 + self._steps / STEPS_PER_MS

    # ---- requests ---------------------------------------------------------------------------

    def request(self, path: str, rng: random.Random, **args) -> Response:
        if self.cert.not_valid_after_utc <= self.now:
            self.log("edge", "ERROR", f"TLS handshake failed: certificate expired at {self.cert.not_valid_after_utc:%Y-%m-%d %H:%M}Z")
            return Response(0, 15)
        base = 25 + rng.random() * 30
        if self.overload > 1:
            base += min(4000, 900 * (self.overload - 1) * (1 + rng.random()))
            if rng.random() < 1 - 1 / self.overload:
                self.log("edge", "WARN", f"503 {path}: no free web worker, request queue full")
                return Response(503, base)
        try:
            handler = {"/": self._home, "/product": self._product, "/search": self._search,
                       "/account": self._account, "/checkout": self._checkout}[path]
            status, ms, body = handler(rng, **args)
            response = Response(status, base + ms, body)
        except PoolEmpty as error:
            self.log("db", "ERROR", f"{path}: {error}")
            response = Response(500, 3000 + base)
        except DiskFull as error:
            self.log("web", "ERROR", f"{path}: could not save receipt: [Errno 28] {error.strerror}")
            response = Response(500, base)
        except sqlite3.OperationalError as error:
            self.log("db", "ERROR", f"{path}: {error}")
            response = Response(500, base)
        except Exception as error:  # a crash in release code: log it as a real app would
            frame = traceback.extract_tb(error.__traceback__)[-1]
            self.log("web", "ERROR", f"{path}: {type(error).__name__}: {error} in {frame.name} ({Path(frame.filename).name}:{frame.lineno})")
            response = Response(500, base)
        if response.status < 400:
            self.log("web", "INFO", f"{response.status} {path} {response.ms:.0f} ms", args.get("q"))
        return response

    @property
    def release(self):
        return importlib.import_module(f"nightshift.shop.releases.{self.state['release']}")

    def _home(self, rng):
        rows, ms = self.query("SELECT id, name, price_cents FROM products")
        return 200, ms, {"banner": self.release.BANNER, "products": rows}

    def _product(self, rng, product: int = 1):
        price, ms = self._cached_price(product)
        return 200, ms, {"id": product, "price_cents": price}

    def _cached_price(self, product: int) -> tuple[int, float]:
        cached = self.state["cache"].get(str(product))
        if cached is not None:
            return cached, 1
        rows, ms = self.query("SELECT price_cents FROM products WHERE id=?", (product,))
        self.state["cache"][str(product)] = rows[0][0]
        return rows[0][0], ms

    def _search(self, rng, q: str = ""):
        rows, ms = self.query("SELECT id, name FROM products WHERE name LIKE ?", (f"%{q[:40]}%",))
        return 200, ms, {"results": rows}

    def _account(self, rng, customer: int = 1):
        rows, ms = self.query("SELECT id, total_cents FROM orders WHERE customer_id=? ORDER BY id DESC LIMIT 5", (customer,))
        if ms > 500:
            self.log("db", "WARN", f"slow query {ms:.0f} ms: SELECT ... FROM orders WHERE customer_id=? (rows returned: {len(rows)})")     # noqa: S608 - a log line
        return 200, ms, {"orders": rows}

    def _checkout(self, rng, customer: int = 1, product: int = 1, qty: int = 1, coupon: bool = False):
        shown, ms = self._cached_price(product)
        rows, more = self.query("SELECT price_cents FROM products WHERE id=?", (product,))
        ms += more
        if rows[0][0] != shown:
            self.log("web", "WARN", f"409 /checkout: price changed for product {product}: basket has {shown}, catalogue has {rows[0][0]}")
            return 409, ms, {"error": "The price of an item in your basket has changed."}
        cart = {"lines": [{"price_cents": shown, "qty": qty}]}
        if coupon:
            cart["coupon"] = {"percent": 10}
        total = self.release.order_total(cart)
        # A customer's loyalty lookup uses the same index as the account page.
        _, more = self.query("SELECT count(*) FROM orders WHERE customer_id=?", (customer,))
        ms += more
        paid, more = self._pay(rng)
        ms += more
        if not paid:
            return 502, ms, {"error": "We could not take payment. Please try again."}
        columns = self.release.ORDER_COLUMNS
        values = {"customer_id": customer, "total_cents": total, "created": self.state["now"], "gift_note": ""}
        self.query(f"INSERT INTO orders({','.join(columns)}) VALUES({','.join('?' * len(columns))})",
                   [values[c] for c in columns])
        order = self.db.execute("SELECT max(id) FROM orders").fetchone()[0]
        with open(self.disk / "receipts" / "receipts.txt", "a", encoding="utf-8") as f:
            self._write(f, f"order {order} customer {customer} total {total} " + "-" * 120 + "\n")
        return 200, ms, {"order": order, "total_cents": total}

    def _pay(self, rng) -> tuple[bool, float]:
        """The outside payment provider, imitated locally. Nothing leaves this machine."""
        if self.state["payment_mode"] == "queued":
            return True, 3
        if not self.state["provider_up"]:
            self.log("payments", "ERROR", "provider replied 503 Service Unavailable to charge request")
            return False, 90
        latency = 180 + rng.random() * 260
        self.last_provider_ms = latency
        limit = self.state["config"]["payment_timeout_ms"]
        if latency > limit:
            self.log("payments", "ERROR", f"charge request abandoned after {limit} ms: no reply yet")
            return False, limit
        return True, latency

    # ---- the only way to change the shop ----------------------------------------------------

    def apply_fix(self, name: str, key: str) -> bool:
        """Carry out one approved fix. The key makes it safe to call again after a crash."""
        if name not in FIXES:
            raise PermissionError(f"{name} is not an allowed fix")
        if key in self.state["applied"]:
            return False
        getattr(self, f"_fix_{name}")()
        self.state["applied"].append(key)
        self.save()
        return True

    def _fix_rollback_release(self):
        self.state["release"] = self.state["previous_release"]

    def _fix_rerun_migration(self):
        columns = [row[1] for row in self.db.execute("PRAGMA table_info(orders)")]
        if "gift_note" not in columns:
            self.db.execute(MIGRATION_SQL)

    def _fix_create_index(self):
        self.db.execute(INDEX_SQL)

    def _fix_stop_job_and_recycle_pool(self):
        self.state["jobs"]["stock_sync_leaks"] = False
        self.state["leaked_connections"] = 0

    def _fix_revert_config(self):
        if self.state["previous_config"]:
            self.state["config"] = self.state["previous_config"]

    def _fix_clear_old_logs(self):
        self._logfile.flush()
        for old in (self.disk / "logs").glob("app.log.*"):
            old.unlink()
        self.state["config"]["log_rotation"] = True
        self.disk_used = sum(f.stat().st_size for f in self.disk.rglob("*") if f.is_file())

    def _fix_renew_certificate(self):
        write_certificate(self.folder, self.now, self.now + timedelta(days=90))
        self.cert = x509.load_pem_x509_certificate((self.folder / "cert.pem").read_bytes())

    def _fix_queue_payments(self):
        self.state["payment_mode"] = "queued"

    def _fix_flush_cache(self):
        self.state["cache"] = {}
        self.state["cache_listener"] = True

    def _fix_scale_out(self):
        self.state["config"]["workers"] = 24


def write_certificate(folder: Path, start: datetime, end: datetime) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "quillfish.example")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(start.astimezone(UTC)).not_valid_after(end.astimezone(UTC))
            .sign(key, hashes.SHA256()))
    (folder / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
