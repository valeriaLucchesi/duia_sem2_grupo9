"""Descarga el dataset Olist Brazilian E-Commerce (Kaggle) y construye data/olist.db.

Uso:
    uv run python scripts/download_and_build_db.py

Si ya descargaste manualmente los CSVs desde Kaggle en `data/raw/`,
el script los detecta automáticamente y construye `data/olist.db` sin volver a bajar nada.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
DB_PATH = PROJECT_ROOT / "data" / "olist.db"

# Mapa: nombre de archivo CSV de Kaggle -> nombre limpio de tabla en SQLite
CSV_TO_TABLE = {
    "olist_orders_dataset.csv": "orders",
    "olist_order_items_dataset.csv": "order_items",
    "olist_order_payments_dataset.csv": "order_payments",
    "olist_order_reviews_dataset.csv": "order_reviews",
    "olist_customers_dataset.csv": "customers",
    "olist_sellers_dataset.csv": "sellers",
    "olist_products_dataset.csv": "products",
    "olist_geolocation_dataset.csv": "geolocation",
    "product_category_name_translation.csv": "category_translation",
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_orders_id ON orders(order_id);",
    "CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);",
    "CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(order_status);",
    "CREATE INDEX IF NOT EXISTS idx_orders_purchase_ts ON orders(order_purchase_timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_items_order ON order_items(order_id);",
    "CREATE INDEX IF NOT EXISTS idx_items_product ON order_items(product_id);",
    "CREATE INDEX IF NOT EXISTS idx_items_seller ON order_items(seller_id);",
    "CREATE INDEX IF NOT EXISTS idx_payments_order ON order_payments(order_id);",
    "CREATE INDEX IF NOT EXISTS idx_reviews_order ON order_reviews(order_id);",
    "CREATE INDEX IF NOT EXISTS idx_customers_id ON customers(customer_id);",
    "CREATE INDEX IF NOT EXISTS idx_customers_unique ON customers(customer_unique_id);",
    "CREATE INDEX IF NOT EXISTS idx_products_id ON products(product_id);",
    "CREATE INDEX IF NOT EXISTS idx_products_cat ON products(product_category_name);",
    "CREATE INDEX IF NOT EXISTS idx_sellers_id ON sellers(seller_id);",
    "CREATE INDEX IF NOT EXISTS idx_cat_trans ON category_translation(product_category_name);",
]


def ensure_raw_csvs() -> Path:
    """Verifica si los CSVs están en data/raw/ o los descarga con kagglehub."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    missing = [f for f in CSV_TO_TABLE if not (RAW_DIR / f).exists()]
    if not missing:
        print(f"CSVs encontrados en {RAW_DIR}")
        return RAW_DIR

    print(f"Faltan {len(missing)} archivos CSV en {RAW_DIR}. Descargando con kagglehub...")
    try:
        import kagglehub

        downloaded_path = Path(kagglehub.dataset_download("olistbr/brazilian-ecommerce"))
        print(f"Descargado en cache de kagglehub: {downloaded_path}")
        for filename in CSV_TO_TABLE:
            src = downloaded_path / filename
            if src.exists():
                shutil.copy2(src, RAW_DIR / filename)
        missing_after = [f for f in CSV_TO_TABLE if not (RAW_DIR / f).exists()]
        if missing_after:
            raise FileNotFoundError(f"Siguen faltando archivos tras la descarga: {missing_after}")
        return RAW_DIR
    except Exception as exc:
        print("\nNo se pudo descargar automáticamente con kagglehub:")
        print(f"  {exc}\n")
        print("Descarga manual (toma 1 minuto):")
        print("  1. Abrí https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce")
        print("  2. Hacé clic en 'Download' (archivo archive.zip)")
        print(f"  3. Descomprimí los 9 CSVs dentro de: {RAW_DIR}")
        print("  4. Volvé a correr: uv run python scripts/download_and_build_db.py")
        raise SystemExit(1) from exc


def build_sqlite(raw_dir: Path, db_path: Path) -> None:
    """Carga los 9 CSVs en SQLite y crea índices para consultas rápidas."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(db_path)
    try:
        print(f"\nConstruyendo base SQLite en {db_path} ...")
        for csv_name, table_name in CSV_TO_TABLE.items():
            csv_path = raw_dir / csv_name
            df = pd.read_csv(csv_path)
            # Limpiar posible BOM en encabezados (común en category_translation)
            df.columns = [c.lstrip("\ufeff").strip() for c in df.columns]
            df.to_sql(table_name, conn, if_exists="replace", index=False)
            print(f"  - {table_name:<22} {len(df):>10,} filas | {len(df.columns)} columnas")

        print("\nCreando índices...")
        cur = conn.cursor()
        for stmt in INDEXES:
            cur.execute(stmt)
        conn.commit()
        cur.execute("ANALYZE;")
        conn.commit()
    finally:
        conn.close()

    size_mb = db_path.stat().st_size / (1024 * 1024)
    print(f"\nListo! Base creada en {db_path} ({size_mb:.1f} MB)")


if __name__ == "__main__":
    raw = ensure_raw_csvs()
    build_sqlite(raw, DB_PATH)
