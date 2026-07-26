"""
Задача 2. Утренняя сводка по товарам в Telegram.

Читает последний CSV из task1_export/ и отправляет статус через Bot API.
"""

from __future__ import annotations

import argparse
import csv
import html
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from common.http_retry import HttpRequestError, post_with_retry

load_dotenv(ROOT_DIR / ".env")

EXPORT_DIR = ROOT_DIR / "task1_export"
LOG_FILE = Path(__file__).resolve().parent / "daily_summary.log"
TELEGRAM_MESSAGE_LIMIT = 4096
DEFAULT_LOW_STOCK_THRESHOLD = 5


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


def find_latest_export(export_dir: Path = EXPORT_DIR) -> Path:
    files = sorted(export_dir.glob("products_export_*.csv"))
    if not files:
        raise FileNotFoundError(
            f"Не найден CSV выгрузки в {export_dir}. "
            "Сначала запустите task1_export/export_products.py"
        )
    return files[-1]


def load_products(csv_path: Path) -> list[dict[str, str]]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        products = list(reader)
    logger.info("Прочитано %s товаров из %s", len(products), csv_path.name)
    return products


def format_product_line(product: dict[str, str], threshold: int) -> str:
    name = html.escape((product.get("name") or product.get("article") or "Без названия").strip())
    price_raw = (product.get("price") or "0").strip()
    try:
        stock = int(float(product.get("stock") or 0))
    except ValueError:
        stock = 0

    line = f"• <b>{name}</b> — {html.escape(price_raw)} ₽ — остаток: {stock} шт."
    if stock < threshold:
        line += " ⚠️ <i>заканчивается</i>"
    return line


def build_messages(products: list[dict[str, str]], threshold: int) -> list[str]:
    export_date = ""
    if products:
        export_date = (products[0].get("export_date") or "").strip()

    low_stock_count = 0
    for product in products:
        try:
            stock = int(float(product.get("stock") or 0))
        except ValueError:
            stock = 0
        if stock < threshold:
            low_stock_count += 1

    header_lines = [
        "<b>Утренняя сводка Ozon</b>",
    ]
    if export_date:
        header_lines.append(f"Дата выгрузки: {html.escape(export_date)}")
    header_lines.append(f"Товаров: {len(products)}")
    header_lines.append(f"Порог остатка: {threshold}")
    if low_stock_count:
        header_lines.append(f"⚠️ Заканчивается: {low_stock_count}")
    header_lines.append("")

    header = "\n".join(header_lines)
    if not products:
        return [header + "Нет товаров для отчёта."]

    product_lines = [format_product_line(product, threshold) for product in products]
    messages: list[str] = []
    current = header

    for line in product_lines:
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= TELEGRAM_MESSAGE_LIMIT:
            current = candidate
            continue

        if current:
            messages.append(current)

        # Если одна строка длиннее лимита — режем принудительно
        if len(line) > TELEGRAM_MESSAGE_LIMIT:
            start = 0
            while start < len(line):
                messages.append(line[start : start + TELEGRAM_MESSAGE_LIMIT])
                start += TELEGRAM_MESSAGE_LIMIT
            current = ""
        else:
            current = line

    if current:
        messages.append(current)

    return messages


def send_telegram_message(token: str, chat_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    data = post_with_retry(url, json=payload, label="telegram/sendMessage")
    if not data.get("ok"):
        raise HttpRequestError(f"Telegram API вернул ошибку: {data}")


def hint_chat_id(token: str) -> None:
    """Подсказка: как получить chat_id, если он ещё не задан."""
    logger.error(
        "TELEGRAM_CHAT_ID не задан в .env.\n"
        "Как получить:\n"
        "  1) Напишите боту любое сообщение в Telegram\n"
        "  2) Откройте в браузере:\n"
        "     https://api.telegram.org/bot<TOKEN>/getUpdates\n"
        "  3) Найдите message.chat.id и пропишите его в TELEGRAM_CHAT_ID"
    )
    try:
        url = f"https://api.telegram.org/bot{token}/getUpdates"
        data = post_with_retry(url, json={}, label="telegram/getUpdates")
        updates = data.get("result") or []
        chat_ids: list[str] = []
        for update in updates:
            message = update.get("message") or update.get("my_chat_member") or {}
            chat = message.get("chat") or {}
            chat_id = chat.get("id")
            if chat_id is not None and str(chat_id) not in chat_ids:
                chat_ids.append(str(chat_id))
        if chat_ids:
            logger.info(
                "Найдены chat_id из getUpdates: %s — добавьте один из них в .env",
                ", ".join(chat_ids),
            )
        else:
            logger.info(
                "В getUpdates пока нет сообщений. Сначала напишите боту в Telegram, "
                "затем снова запустите скрипт."
            )
    except HttpRequestError as exc:
        logger.warning("Не удалось запросить getUpdates: %s", exc)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Утренняя сводка товаров в Telegram")
    parser.add_argument(
        "--csv",
        type=Path,
        default=None,
        help="Путь к CSV выгрузки (по умолчанию — самый свежий products_export_*.csv)",
    )
    return parser.parse_args()


def main() -> int:
    setup_logging()
    args = parse_args()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    threshold_raw = os.getenv("LOW_STOCK_THRESHOLD", str(DEFAULT_LOW_STOCK_THRESHOLD)).strip()

    try:
        threshold = int(threshold_raw)
    except ValueError:
        logger.error("LOW_STOCK_THRESHOLD должен быть целым числом, сейчас: %s", threshold_raw)
        return 1

    if not token:
        logger.error("Не задан TELEGRAM_BOT_TOKEN в .env")
        return 1

    if not chat_id:
        hint_chat_id(token)
        return 1

    try:
        csv_path = args.csv.resolve() if args.csv else find_latest_export()
        if not csv_path.exists():
            raise FileNotFoundError(f"CSV не найден: {csv_path}")

        products = load_products(csv_path)
        messages = build_messages(products, threshold)
        logger.info("Подготовлено сообщений к отправке: %s", len(messages))

        for index, message in enumerate(messages, start=1):
            send_telegram_message(token, chat_id, message)
            logger.info("Сообщение %s/%s отправлено в chat_id=%s", index, len(messages), chat_id)

        logger.info("Сводка успешно отправлена")
        return 0

    except FileNotFoundError as exc:
        logger.error("%s", exc)
        return 1
    except HttpRequestError as exc:
        logger.error("Ошибка отправки в Telegram: %s", exc)
        return 1
    except Exception:
        logger.exception("Неожиданная ошибка при формировании сводки")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
