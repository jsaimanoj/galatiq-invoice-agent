"""
Creates and seeds the local SQLite inventory database.
Run once before using the pipeline: python setup_db.py
"""

import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "inventory.db")


def setup(db_path: str = DB_PATH) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute("DROP TABLE IF EXISTS inventory")
        conn.execute("""
            CREATE TABLE inventory (
                item        TEXT PRIMARY KEY,
                stock       INTEGER NOT NULL,
                unit_price  REAL,
                category    TEXT
            )
        """)

        # Seed data — matches the items referenced across all 16 test invoices.
        # FakeItem is deliberately at 0 stock to trigger fraud detection.
        conn.executemany(
            "INSERT INTO inventory VALUES (?, ?, ?, ?)",
            [
                ("WidgetA",     15,   250.00, "widgets"),
                ("WidgetB",     10,   500.00, "widgets"),
                ("GadgetX",      5,   750.00, "gadgets"),
                ("FakeItem",     0,  1000.00, "unknown"),
                # WidgetC, SuperGizmo, MegaSprocket intentionally NOT in DB
                # so those invoices trigger "unknown item" flags.
            ],
        )
        conn.commit()

    print(f"Inventory DB created at: {db_path}")
    print("  WidgetA:  15 in stock @ $250")
    print("  WidgetB:  10 in stock @ $500")
    print("  GadgetX:   5 in stock @ $750")
    print("  FakeItem:  0 in stock (fraud bait)")


if __name__ == "__main__":
    setup()
