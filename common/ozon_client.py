"""Клиент для работы с Ozon Seller API с retry и логированием."""

from __future__ import annotations

import logging
import os
import time
from typing import Any

import requests
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

OZON_API_URL = "https://api-seller.ozon.ru"
DEFAULT_MAX_RETRIES = 5
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class OzonApiError(Exception):
    """Ошибка ответа Ozon Seller API."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class OzonClient:
    def __init__(
        self,
        max_retries: int = DEFAULT_MAX_RETRIES,
        timeout: int = 60,
    ) -> None:
        self.client_id = os.getenv("OZON_CLIENT_ID", "").strip()
        self.api_key = os.getenv("OZON_API_KEY", "").strip()
        if not self.client_id or not self.api_key:
            raise OzonApiError(
                "Не заданы OZON_CLIENT_ID / OZON_API_KEY в .env"
            )

        self.max_retries = max_retries
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Client-Id": self.client_id,
                "Api-Key": self.api_key,
                "Content-Type": "application/json",
            }
        )

    def post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{OZON_API_URL}{endpoint}"
        last_error: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            try:
                logger.info("POST %s (attempt %s/%s)", endpoint, attempt, self.max_retries)
                response = self.session.post(url, json=payload, timeout=self.timeout)

                if response.status_code in RETRYABLE_STATUS_CODES:
                    wait_seconds = 2**attempt
                    logger.warning(
                        "HTTP %s на %s — повтор через %s с (attempt %s/%s)",
                        response.status_code,
                        endpoint,
                        wait_seconds,
                        attempt,
                        self.max_retries,
                    )
                    if attempt == self.max_retries:
                        raise OzonApiError(
                            f"Исчерпаны попытки для {endpoint}: HTTP {response.status_code}",
                            status_code=response.status_code,
                        )
                    time.sleep(wait_seconds)
                    continue

                if not response.ok:
                    body = response.text[:500]
                    logger.error(
                        "Ошибка API %s: HTTP %s — %s",
                        endpoint,
                        response.status_code,
                        body,
                    )
                    raise OzonApiError(
                        f"Ошибка {endpoint}: HTTP {response.status_code} — {body}",
                        status_code=response.status_code,
                    )

                return response.json()

            except (requests.Timeout, requests.ConnectionError) as exc:
                last_error = exc
                wait_seconds = 2**attempt
                logger.warning(
                    "Сетевая ошибка на %s: %s — повтор через %s с (attempt %s/%s)",
                    endpoint,
                    exc,
                    wait_seconds,
                    attempt,
                    self.max_retries,
                )
                if attempt == self.max_retries:
                    break
                time.sleep(wait_seconds)

        logger.error("Не удалось выполнить запрос %s: %s", endpoint, last_error)
        raise OzonApiError(f"Сетевая ошибка для {endpoint}: {last_error}") from last_error
