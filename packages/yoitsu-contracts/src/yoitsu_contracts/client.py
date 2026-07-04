from __future__ import annotations

from typing import Any

import httpx

from .env import api_key_headers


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

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
