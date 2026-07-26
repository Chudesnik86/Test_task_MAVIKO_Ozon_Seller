"""
Задача 3. Очистка сырого каталога catalog_raw.csv → catalog_clean.csv.

Без API: парсинг бренда / OEM / количества, нормализация цены,
удаление пустых строк и схлопывание дублей по offer_id.
"""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

import pandas as pd

RAW_CATALOG = Path(__file__).parent / "catalog_raw.csv"
CLEAN_CATALOG = Path(__file__).parent / "catalog_clean.csv"
LOG_FILE = Path(__file__).parent / "clean_catalog.log"

# Слова-описания товара — не считаем брендом
PRODUCT_STOPWORDS = {
    "колодки",
    "тормозные",
    "тормозной",
    "передние",
    "передний",
    "перед",
    "задние",
    "задний",
    "диск",
    "фильтр",
    "масляный",
    "воздушный",
    "салонный",
    "угольный",
    "щетки",
    "стеклоочистителя",
    "автополотенце",
    "микрофибры",
    "барабанные",
    "комплект",
    "набор",
    "пара",
    "series",
    "из",
}

# Количество: число + шт / компл / набор; либо «пара» → 2
QTY_EXPLICIT_RE = re.compile(
    r"""
    (?:
        (?:компл(?:ект)?|к-т|набор)\s*[(\s]*\s*(\d+)\s*шт\.?
        |
        \(?\s*(?:компл(?:ект)?|к-т)\s*(\d+)\s*шт\.?\s*\)?
        |
        (\d+)\s*шт\.?
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)
QTY_PAIR_RE = re.compile(r"(?<!\w)пара(?!\w)", re.IGNORECASE)
QTY_KIT_NO_NUMBER_RE = re.compile(
    r"(?<!\w)(?:комплект|к-т|компл)(?!\w)",
    re.IGNORECASE,
)

# OEM только если есть явное слово OEM
OEM_RE = re.compile(r"\bOEM\s+([A-Za-z0-9-]+)\b", re.IGNORECASE)

# Цена: опциональное «от», число с пробелами/запятой/точкой, суффикс валюты
PRICE_RE = re.compile(
    r"""
    ^\s*
    (?P<from>от\s+)?
    (?P<number>
        \d{1,3}(?:[ \u00a0]\d{3})+(?:[.,]\d+)?   # 1 500 / 8 990,00
        |
        \d+[.,]\d+                                 # 390.50 / 390,5
        |
        \d+                                        # 1500 / 250
    )
    \s*
    (?:руб\.?|р\.?|rub\.?)?
    \s*$
    """,
    re.IGNORECASE | re.VERBOSE,
)


def setup_logging() -> None:
    # На Windows-консоли (cp1251) безопасно пишем через utf-8 с replace
    stream = sys.stdout
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(stream),
            logging.FileHandler(LOG_FILE, encoding="utf-8"),
        ],
        force=True,
    )


logger = logging.getLogger(__name__)


def normalize_offer_id(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return ""
    return text.upper()


def is_completely_empty(row: pd.Series) -> bool:
    for value in row.tolist():
        if value is None or (isinstance(value, float) and pd.isna(value)):
            continue
        if str(value).strip():
            return False
    return True


def parse_price(raw: object) -> tuple[float | None, bool]:
    """
    Возвращает (price, price_from).

    «от 450 руб» → (450.0, True) — трактуем число как цену, но помечаем.
    Пустая цена → (None, False).
    """
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None, False
    text = str(raw).strip()
    if not text or text.lower() == "nan":
        return None, False

    match = PRICE_RE.match(text)
    if not match:
        logger.warning("Не удалось разобрать цену: %r", text)
        return None, False

    number = match.group("number")
    number = number.replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        return float(number), bool(match.group("from"))
    except ValueError:
        logger.warning("Некорректное число цены: %r", text)
        return None, False


def parse_stock(raw: object) -> int | None:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    text = str(raw).strip()
    if not text or text.lower() == "nan":
        return None
    try:
        return int(float(text.replace(",", ".")))
    except ValueError:
        logger.warning("Не удалось разобрать stock: %r", text)
        return None


def parse_oem(name: str) -> str | None:
    """OEM только при явном ключевом слове OEM — не путаем с 40х40 и артикулами."""
    match = OEM_RE.search(name)
    if not match:
        return None
    return match.group(1).strip()


def parse_quantity(name: str) -> tuple[int | None, str | None]:
    """
    Возвращает (quantity, quantity_type).

    quantity_type: шт | комплект | набор | пара
    «комплект» без числа → (None, 'комплект')
    «пара» → (2, 'пара')
    """
    lower = name.lower()

    if QTY_PAIR_RE.search(name):
        return 2, "пара"

    match = QTY_EXPLICIT_RE.search(name)
    if match:
        qty = next(group for group in match.groups() if group)
        qty_int = int(qty)
        # Тип упаковки по контексту вокруг совпадения
        window = name[max(0, match.start() - 20) : match.end()].lower()
        if "набор" in window:
            qtype = "набор"
        elif any(token in window for token in ("компл", "к-т")):
            qtype = "комплект"
        else:
            qtype = "шт"
        return qty_int, qtype

    if QTY_KIT_NO_NUMBER_RE.search(name):
        return None, "комплект"

    return None, None


def _offer_id_patterns(offer_id: str) -> list[str]:
    """Варианты написания артикула в названии: MF1041 / MF-1041 / MF 1041 / DBA 42312."""
    if not offer_id:
        return []
    patterns = {re.escape(offer_id)}
    # Буквы + цифры: вставить опциональные разделители
    split = re.match(r"^([A-Za-zА-Яа-я]+)[- ]?(\d+[A-Za-z0-9]*)$", offer_id)
    if split:
        letters, digits = split.group(1), split.group(2)
        patterns.add(rf"{re.escape(letters)}[- ]?{re.escape(digits)}")
    return list(patterns)


def extract_brand(name: str, offer_id: str) -> str | None:
    """
    Бренд — слово непосредственно перед артикулом в названии.
    Если артикула в тексте нет — первое слово, не похожее на описание товара.
    """
    tokens = re.findall(r"[A-Za-zА-Яа-яЁё0-9-]+", name)
    if not tokens:
        return None

    def brand_before(index: int) -> str | None:
        if index <= 0:
            return None
        candidate = tokens[index - 1]
        if candidate.lower() in PRODUCT_STOPWORDS or candidate.isdigit():
            return None
        # Кусок артикула (MF из MF1041) брендом не считаем
        if offer_id and candidate.upper() in offer_id.upper():
            return None
        return _normalize_brand(candidate)

    # 1) Артикул одним токеном
    patterns = _offer_id_patterns(offer_id)
    for index, token in enumerate(tokens):
        for pattern in patterns:
            if re.fullmatch(pattern, token, flags=re.IGNORECASE):
                brand = brand_before(index)
                if brand:
                    return brand
                break

    # 2) Артикул двумя токенами: DBA 42312 / MF 1041
    if offer_id:
        for index in range(len(tokens) - 1):
            left, right = tokens[index], tokens[index + 1]
            combo = f"{left}{right}".upper().replace("-", "")
            offer_compact = offer_id.upper().replace("-", "").replace(" ", "")
            if combo != offer_compact:
                continue
            # Сначала слово перед буквенной частью (Mavico перед MF)
            brand = brand_before(index)
            if brand:
                return brand
            # Иначе сама буквенная часть — бренд (DBA)
            if re.fullmatch(r"[A-Za-zА-Яа-яЁё]+", left):
                return _normalize_brand(left)

    # 3) Fallback: первое «имя собственное», не стоп-слово и не размер (40х40)
    for token in tokens:
        lower = token.lower()
        if lower in PRODUCT_STOPWORDS:
            continue
        if re.fullmatch(r"\d+[xх]\d+", lower):
            continue
        if re.fullmatch(r"\d+", token):
            continue
        if offer_id and re.fullmatch(
            "|".join(_offer_id_patterns(offer_id)) or r"(?!)",
            token,
            flags=re.IGNORECASE,
        ):
            continue
        if re.search(r"[A-Za-zА-Яа-яЁё]", token):
            return _normalize_brand(token)

    return None


def _normalize_brand(brand: str) -> str:
    """mavico / MAVICO / Mavico → Mavico; DBA остаётся DBA; Деталиус без изменений."""
    if brand.isupper() and len(brand) <= 4 and brand.isascii():
        return brand  # DBA, OEM-подобные короткие бренды
    if brand.lower() == "mavico":
        return "Mavico"
    if brand.isupper() and brand.isascii() and len(brand) > 4:
        return brand.title()
    return brand[0].upper() + brand[1:] if brand else brand


def richness_score(row: pd.Series) -> int:
    """Чем выше — тем предпочтительнее строка при выборе «базовой» среди дублей."""
    score = 0
    if pd.notna(row.get("oem")) and str(row.get("oem")).strip():
        score += 100
    if pd.notna(row.get("price")):
        score += 50
    if pd.notna(row.get("stock")):
        score += 20
    if pd.notna(row.get("quantity")):
        score += 10
    if pd.notna(row.get("brand")) and str(row.get("brand")).strip():
        score += 5
    name = str(row.get("name") or "")
    score += min(len(name), 200)
    # Предпочитаем нормальный регистр, а не ВСЕ КАПСОМ / всё нижним
    if name and not name.isupper() and not name.islower():
        score += 15
    return score


def merge_group(group: pd.DataFrame) -> pd.Series:
    """Схлопывает дубли: не теряем OEM/цену/остаток из разных строк."""
    ordered = group.copy()
    ordered["_score"] = ordered.apply(richness_score, axis=1)
    ordered = ordered.sort_values("_score", ascending=False)
    best = ordered.iloc[0].copy()

    for column in ("oem", "brand", "quantity", "quantity_type", "price", "stock"):
        if pd.isna(best.get(column)) or str(best.get(column) or "").strip() == "":
            for _, row in ordered.iterrows():
                value = row.get(column)
                if pd.notna(value) and str(value).strip() != "":
                    best[column] = value
                    break

    # price_from: True, если у выбранной цены был «от»
    price_from = False
    for _, row in ordered.iterrows():
        if pd.notna(row.get("price")) and abs(float(row["price"]) - float(best["price"])) < 1e-9:
            price_from = bool(row.get("price_from"))
            break
    best["price_from"] = price_from

    # needs_clarification если цены так и нет
    best["needs_clarification"] = bool(pd.isna(best.get("price")))

    best = best.drop(labels=["_score"], errors="ignore")
    return best


def clean_catalog(df: pd.DataFrame) -> pd.DataFrame:
    logger.info("Исходных строк: %s", len(df))

    # 1. Пустые строки
    empty_mask = df.apply(is_completely_empty, axis=1)
    empty_count = int(empty_mask.sum())
    df = df.loc[~empty_mask].copy()
    logger.info("Удалено полностью пустых строк: %s", empty_count)

    # 2. Базовая нормализация полей
    df["offer_id"] = df["offer_id"].map(normalize_offer_id)
    df["name"] = df["name"].fillna("").map(lambda x: str(x).strip())

    parsed_prices = df["price"].map(parse_price)
    df["price"] = parsed_prices.map(lambda x: x[0])
    df["price_from"] = parsed_prices.map(lambda x: x[1])
    df["stock"] = df["stock"].map(parse_stock)

    df["oem"] = df["name"].map(parse_oem)
    qty_parsed = df["name"].map(parse_quantity)
    df["quantity"] = qty_parsed.map(lambda x: x[0])
    df["quantity_type"] = qty_parsed.map(lambda x: x[1])
    df["brand"] = [
        extract_brand(name, offer_id)
        for name, offer_id in zip(df["name"], df["offer_id"], strict=True)
    ]
    df["needs_clarification"] = df["price"].isna()

    # 3. Дедуп: строки без offer_id не схлопываем между собой
    with_id = df[df["offer_id"] != ""].copy()
    without_id = df[df["offer_id"] == ""].copy()

    merged_rows: list[pd.Series] = []
    for offer_id, group in with_id.groupby("offer_id", sort=False):
        if len(group) > 1:
            logger.info(
                "Дубли offer_id=%s: %s строк -> схлопываем (сохраняем OEM/полноту)",
                offer_id,
                len(group),
            )
        merged_rows.append(merge_group(group))

    cleaned = pd.DataFrame(merged_rows)
    if not without_id.empty:
        logger.info(
            "Строк без offer_id сохранено отдельно: %s (не удаляем — товар может быть валидным)",
            len(without_id),
        )
        cleaned = pd.concat([cleaned, without_id], ignore_index=True)

    # Порядок колонок
    columns = [
        "offer_id",
        "name",
        "brand",
        "oem",
        "quantity",
        "quantity_type",
        "price",
        "price_from",
        "stock",
        "needs_clarification",
    ]
    cleaned = cleaned.reindex(columns=columns)

    # Типы: quantity/stock как Int64 (nullable)
    for col in ("quantity", "stock"):
        cleaned[col] = cleaned[col].astype("Int64")

    cleaned = cleaned.reset_index(drop=True)
    logger.info("Итоговых строк: %s", len(cleaned))
    return cleaned


def main() -> int:
    setup_logging()
    try:
        df = pd.read_csv(RAW_CATALOG, dtype=str)
        cleaned = clean_catalog(df)
        cleaned.to_csv(CLEAN_CATALOG, index=False, encoding="utf-8-sig")
        logger.info("Сохранено: %s", CLEAN_CATALOG)
        print(cleaned.to_string(index=False))
        return 0
    except Exception:
        logger.exception("Ошибка очистки каталога")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
