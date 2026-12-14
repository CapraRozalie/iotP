"""HTTP client for the Golemio sorted-waste-stations API."""

from __future__ import annotations

import logging
from types import TracebackType
from typing import Self

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from iot_project.config import Settings
from iot_project.models import Feature, FeatureCollection

log = logging.getLogger(__name__)

RETRY_STATUSES = (429, 500, 502, 503, 504)


class PaginationError(RuntimeError):
    """The API kept returning full pages beyond `GOLEMIO_MAX_PAGES`."""


def build_retry() -> Retry:
    """Retry transient failures on GET: up to 4 times, waiting 2 s, 4 s, 8 s, ... between.

    A read timeout is retried only once: each attempt can already take the full read
    timeout (120 s by default), so more retries could block a run for ~10 minutes.
    """
    return Retry(
        total=4,
        read=1,
        backoff_factor=2,
        status_forcelist=RETRY_STATUSES,
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
    )


class GolemioClient:
    """Fetches all waste stations around the configured point, page by page.

    Use as a context manager so the underlying HTTP session is always closed::

        with GolemioClient(settings) as client:
            features = client.fetch_all()
    """

    def __init__(self, settings: Settings, session: requests.Session | None = None) -> None:
        self._settings = settings
        self._timeout = (settings.http_connect_timeout, settings.http_read_timeout)
        self._session = session if session is not None else requests.Session()
        adapter = HTTPAdapter(max_retries=build_retry())
        self._session.mount("https://", adapter)
        self._session.mount("http://", adapter)
        self._session.headers.update(
            {
                "X-Access-Token": settings.golemio_api_key.get_secret_value(),
                "Accept": "application/json",
            }
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._session.close()

    def fetch_page(self, offset: int) -> list[Feature]:
        """Fetch one page of stations. Raises `requests.RequestException` on failure."""
        s = self._settings
        params: dict[str, str | int] = {
            "latlng": s.golemio_latlng,
            "range": s.golemio_range,
            "limit": s.golemio_page_limit,
            "offset": offset,
        }
        response = self._session.get(s.golemio_url, params=params, timeout=self._timeout)
        response.raise_for_status()
        return FeatureCollection.model_validate(response.json()).features

    def fetch_all(self) -> list[Feature]:
        """Fetch every page: stop at an empty page or one shorter than the page limit.

        Raises `PaginationError` if there are more than `golemio_max_pages` pages, so an API that
        ignores `offset` cannot keep the collector looping forever.
        """
        limit = self._settings.golemio_page_limit
        max_pages = self._settings.golemio_max_pages
        all_features: list[Feature] = []
        offset = 0
        # One request past the limit tells "exactly max_pages pages" from "too many".
        for page in range(max_pages + 1):
            features = self.fetch_page(offset)
            if not features:
                break
            if page == max_pages:
                raise PaginationError(
                    f"More than {max_pages} full pages ({len(all_features)}+ stations); "
                    "raise GOLEMIO_MAX_PAGES if that many stations are expected"
                )
            all_features.extend(features)
            log.info("Retrieved %d stations...", len(all_features))
            if len(features) < limit:
                break
            offset += limit
        log.info("Total stations retrieved: %d", len(all_features))
        return all_features
