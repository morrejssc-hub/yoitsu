from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from .env import api_key_headers


@dataclass
class PasloeEvent:
    id: str
    source_id: str
    type: str
    ts: datetime
    data: dict[str, Any]


class AsyncPasloeClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key_env: str = "PASLOE_API_KEY",
        api_key: str | None = None,
        source_id: str = "yoitsu-client",
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self.source_id = source_id
        headers = api_key_headers(api_key_env) if api_key_env else {}
        if api_key is not None:
            headers["X-API-Key"] = api_key
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=timeout,
        )

    async def register_source(self) -> None:
        response = await self._client.post("/sources", json={"id": self.source_id})
        response.raise_for_status()

    async def emit(
        self,
        event_type: str,
        data: dict[str, Any],
        *,
        timeout: float | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        kwargs: dict[str, Any] = {}
        if timeout is not None:
            kwargs["timeout"] = timeout
        payload: dict[str, Any] = {"source_id": self.source_id, "type": event_type, "data": data}
        if idempotency_key:
            payload["idempotency_key"] = idempotency_key
        response = await self._client.post(
            "/events",
            json=payload,
            **kwargs,
        )
        response.raise_for_status()
        return response.json()["id"]

    async def poll(
        self,
        *,
        cursor: str | None = None,
        source: str | None = None,
        type_: str | None = None,
        limit: int = 100,
        order: str = "asc",
    ) -> tuple[list[PasloeEvent], str | None]:
        params: dict[str, Any] = {"limit": limit, "order": order}
        if cursor:
            params["cursor"] = cursor
        if source:
            params["source"] = source
        if type_:
            params["type"] = type_

        response = await self._client.get("/events", params=params)
        response.raise_for_status()
        next_cursor = response.headers.get("X-Next-Cursor")
        events = [_as_event(item) for item in response.json()]
        return events, next_cursor

    async def register_webhook(
        self,
        *,
        url: str,
        secret: str = "",
        event_types: list[str] | None = None,
    ) -> str:
        response = await self._client.post(
            "/webhooks",
            json={"url": url, "secret": secret, "event_types": event_types or []},
        )
        response.raise_for_status()
        return response.json()["id"]

    async def delete_webhook(self, webhook_id: str) -> None:
        response = await self._client.delete(f"/webhooks/{webhook_id}")
        response.raise_for_status()

    async def get(self, path: str, **kwargs: Any) -> httpx.Response:
        response = await self._client.get(path, **kwargs)
        response.raise_for_status()
        return response

    async def post(self, path: str, **kwargs: Any) -> httpx.Response:
        response = await self._client.post(path, **kwargs)
        response.raise_for_status()
        return response

    async def close(self) -> None:
        await self._client.aclose()


class EventEmitter:
    def __init__(self, config, *, timeout: float = 10.0) -> None:
        self._config = config
        self._noop = not getattr(config, "url", "")
        self._client: httpx.Client | None = None
        if not self._noop:
            self._client = httpx.Client(
                base_url=config.url.rstrip("/"),
                headers=api_key_headers(config.api_key_env),
                timeout=timeout,
            )

    def emit(self, event_data: Any) -> dict[str, Any] | None:
        if self._noop or self._client is None:
            return None

        event_type = getattr(event_data, "event_type", "")
        if not event_type:
            return None

        if hasattr(event_data, "model_dump"):
            payload = event_data.model_dump(mode="json")
        else:
            payload = dict(vars(event_data))

        response = self._client.post(
            "/events",
            json={
                "source_id": self._config.source_id,
                "type": event_type,
                "data": payload,
            },
        )
        response.raise_for_status()
        return response.json()

    def emit_raw(self, event_type: str, data: dict[str, Any]) -> dict[str, Any] | None:
        """Emit a raw event with explicit type and data.
        
        Used by EventGateway for capability EventData conversion.
        """
        if self._noop or self._client is None:
            return None

        response = self._client.post(
            "/events",
            json={
                "source_id": self._config.source_id,
                "type": event_type,
                "data": data,
            },
        )
        response.raise_for_status()
        return response.json()

    def list_events(
        self,
        *,
        cursor: str | None = None,
        source: str | None = None,
        type_: str | None = None,
        limit: int = 100,
        order: str = "asc",
    ) -> tuple[list[PasloeEvent], str | None]:
        if self._noop or self._client is None:
            return [], None

        params: dict[str, Any] = {"limit": limit, "order": order}
        if cursor:
            params["cursor"] = cursor
        if source:
            params["source"] = source
        if type_:
            params["type"] = type_

        response = self._client.get("/events", params=params)
        response.raise_for_status()
        next_cursor = response.headers.get("X-Next-Cursor")
        events = [_as_event(item) for item in response.json()]
        return events, next_cursor

    def fetch_all(
        self,
        *,
        source: str | None = None,
        type_: str | None = None,
        limit: int = 100,
    ) -> list[PasloeEvent]:
        events: list[PasloeEvent] = []
        cursor: str | None = None
        while True:
            page, next_cursor = self.list_events(
                cursor=cursor,
                source=source,
                type_=type_,
                limit=limit,
                order="asc",
            )
            events.extend(page)
            if not next_cursor:
                return events
            cursor = next_cursor

    def close(self) -> None:
        if self._client is not None:
            self._client.close()


def _as_event(item: dict[str, Any]) -> PasloeEvent:
    return PasloeEvent(
        id=item["id"],
        source_id=item["source_id"],
        type=item["type"],
        ts=datetime.fromisoformat(item["ts"]),
        data=item.get("data", {}),
    )
