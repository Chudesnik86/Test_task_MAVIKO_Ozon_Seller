"""
Задача 1. Выгрузка товаров продавца в CSV через Ozon Seller API.

Эндпоинты:
  - POST /v3/product/list        — список товаров с пагинацией (last_id)
  - POST /v3/product/info/list   — детали батчами до 1000 id
"""

from __future__ import annotations

import csv
import logging
import sys
from datetime import date
from pathlib import Path
from typing import Any, Iterable

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from common.ozon_client import OzonApiError, OzonClient

LIST_ENDPOINT = "/v3/product/list"
INFO_ENDPOINT = "/v3/product/info/list"
LIST_LIMIT = 1000
INFO_BATCH_SIZE = 1000

OUTPUT_DIR = Path(__file__).resolve().parent
LOG_FILE = OUTPUT_DIR / "export_products.log"

CSV_FIELDS = ["article", "name", "price", "stock", "export_date"]


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(LOG_FILE, encoding="utf-8"),
        ],
    )


logger = logging.getLogger(__name__)


def chunked(items: list[Any], size: int) -> Iterable[list[Any]]:
    for index in range(0, len(items), size):
        yield items[index : index + size]


def fetch_all_product_ids(client: OzonClient) -> list[int]:
    """Собирает все product_id через /v3/product/list с курсорной пагинацией."""
    product_ids: list[int] = []
    last_id = ""
    page = 0

    while True:
        page += 1
        payload = {
            "filter": {"visibility": "ALL"},
            "last_id": last_id,
            "limit": LIST_LIMIT,
        }
        data = client.post(LIST_ENDPOINT, payload)
        result = data.get("result") or data
        items = result.get("items") or []
        total = result.get("total")

        for item in items:
            product_id = item.get("product_id")
            if product_id is not None:
                product_ids.append(int(product_id))

        logger.info(
            "Список товаров: страница %s, получено %s, всего собрано %s%s",
            page,
            len(items),
            len(product_ids),
            f" / {total}" if total is not None else "",
        )

        next_last_id = result.get("last_id") or ""
        # Следующая страница нужна только если вернулась полная пачка и есть новый курсор
        if len(items) < LIST_LIMIT or not next_last_id or next_last_id == last_id:
            break
        last_id = next_last_id

    return product_ids


def extract_stock(item: dict[str, Any]) -> int:
    stocks_block = item.get("stocks") or {}
    stock_rows = stocks_block.get("stocks") or []
    if not stock_rows:
        return 0
    return sum(int(row.get("present") or 0) for row in stock_rows)


def fetch_product_details(
    client: OzonClient,
    product_ids: list[int],
    export_date: str,
) -> list[dict[str, Any]]:
    """Получает детали товаров батчами через /v3/product/info/list."""
    rows: list[dict[str, Any]] = []
    batches = list(chunked(product_ids, INFO_BATCH_SIZE))

    for batch_number, batch in enumerate(batches, start=1):
        payload = {
            "product_id": [str(product_id) for product_id in batch],
            "offer_id": [],
            "sku": [],
        }
        data = client.post(INFO_ENDPOINT, payload)
        # В актуальном API items лежат на верхнем уровне; result.items — запасной вариант
        items = data.get("items")
        if items is None:
            items = (data.get("result") or {}).get("items") or []

        logger.info(
            "Детали товаров: батч %s/%s, размер %s, получено %s",
            batch_number,
            len(batches),
            len(batch),
            len(items),
        )

        for item in items:
            rows.append(
                {
                    "article": item.get("offer_id") or "",
                    "name": item.get("name") or "",
                    "price": item.get("price") or "",
                    "stock": extract_stock(item),
                    "export_date": export_date,
                }
            )

    return rows


def write_csv(rows: list[dict[str, Any]], output_path: Path) -> None:
    with output_path.open("w", encoding="utf-8-sig", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    logger.info("CSV сохранён: %s (%s строк)", output_path, len(rows))


def main() -> int:
    setup_logging()
    export_date = date.today().isoformat()
    output_path = OUTPUT_DIR / f"products_export_{export_date}.csv"

    logger.info("Старт выгрузки товаров Ozon на %s", export_date)

    try:
        client = OzonClient()
        product_ids = fetch_all_product_ids(client)
        if not product_ids:
            logger.warning("Товары не найдены — создаю пустой CSV")
            write_csv([], output_path)
            return 0

        rows = fetch_product_details(client, product_ids, export_date)
        write_csv(rows, output_path)
        logger.info("Готово: выгружено %s товаров", len(rows))
        return 0

    except OzonApiError as exc:
        logger.error("Ошибка Ozon API: %s", exc)
        return 1
    except Exception:
        logger.exception("Неожиданная ошибка при выгрузке")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
