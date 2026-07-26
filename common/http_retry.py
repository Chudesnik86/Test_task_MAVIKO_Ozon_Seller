"""Общая обёртка HTTP POST с retry при 429/5xx и сетевых ошибках."""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

logger = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 5
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class HttpRequestError(Exception):
    """Ошибка HTTP-запроса после исчерпания retry."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def post_with_retry(
    url: str,
    *,
    json: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    session: requests.Session | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    timeout: int = 60,
    label: str | None = None,
) -> dict[str, Any]:
    """
    POST с экспоненциальным backoff при HTTP 429/5xx и сетевых сбоях.

    Возвращает JSON-ответ. Бросает HttpRequestError при финальной ошибке.
    """
    request_label = label or url
    http = session or requests
    last_error: Exception | None = None

    for attempt in range(1, max_retries + 1):
        try:
            logger.info("POST %s (attempt %s/%s)", request_label, attempt, max_retries)
            response = http.post(url, json=json, headers=headers, timeout=timeout)

            if response.status_code in RETRYABLE_STATUS_CODES:
                wait_seconds = 2**attempt
                logger.warning(
                    "HTTP %s на %s — повтор через %s с (attempt %s/%s)",
                    response.status_code,
                    request_label,
                    wait_seconds,
                    attempt,
                    max_retries,
                )
                if attempt == max_retries:
                    raise HttpRequestError(
                        f"Исчерпаны попытки для {request_label}: HTTP {response.status_code}",
                        status_code=response.status_code,
                    )
                time.sleep(wait_seconds)
                continue

            if not response.ok:
                body = response.text[:500]
                logger.error(
                    "Ошибка запроса %s: HTTP %s — %s",
                    request_label,
                    response.status_code,
                    body,
                )
                raise HttpRequestError(
                    f"Ошибка {request_label}: HTTP {response.status_code} — {body}",
                    status_code=response.status_code,
                )

            try:
                return response.json()
            except ValueError as exc:
                raise HttpRequestError(
                    f"Некорректный JSON от {request_label}: {response.text[:200]}"
                ) from exc

        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = exc
            wait_seconds = 2**attempt
            logger.warning(
                "Сетевая ошибка на %s: %s — повтор через %s с (attempt %s/%s)",
                request_label,
                exc,
                wait_seconds,
                attempt,
                max_retries,
            )
            if attempt == max_retries:
                break
            time.sleep(wait_seconds)

    logger.error("Не удалось выполнить запрос %s: %s", request_label, last_error)
    raise HttpRequestError(
        f"Сетевая ошибка для {request_label}: {last_error}"
    ) from last_error
