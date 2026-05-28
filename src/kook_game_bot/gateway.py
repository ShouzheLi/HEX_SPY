from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import zlib

import aiohttp

from .kook_api import KookApiClient


LOGGER = logging.getLogger(__name__)

EventHandler = Callable[[dict[str, Any]], Awaitable[None]]


class GatewayClient:
    def __init__(self, api: KookApiClient, *, compress: int = 0) -> None:
        self._api = api
        self._compress = compress
        self._closed = False
        self._gateway_url: str | None = None
        self._session_id: str | None = None
        self._last_sn = 0
        self._expected_sn: int | None = None
        self._pending_events: dict[int, dict[str, Any]] = {}
        self._pong_event = asyncio.Event()

    async def close(self) -> None:
        self._closed = True

    async def run_forever(self, on_event: EventHandler) -> None:
        backoff = 1.0
        while not self._closed:
            try:
                LOGGER.info("Starting KOOK gateway loop.")
                await self._run_connection(on_event)
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("Gateway connection failed, retrying in %.1fs", backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    async def _run_connection(self, on_event: EventHandler) -> None:
        url = await self._build_gateway_url(resume=bool(self._session_id))
        if self._api.session is None:
            raise RuntimeError("API client is not started.")

        LOGGER.info("Connecting to KOOK gateway%s.", " with session resume" if self._session_id else "")
        self._pong_event.clear()
        async with self._api.session.ws_connect(url, autoping=False, heartbeat=None) as websocket:
            LOGGER.info("KOOK gateway connected.")
            heartbeat_task = asyncio.create_task(self._heartbeat_loop(websocket))
            try:
                async for message in websocket:
                    if message.type == aiohttp.WSMsgType.TEXT:
                        payload = json.loads(message.data)
                    elif message.type == aiohttp.WSMsgType.BINARY:
                        payload = self._decode_binary_payload(message.data)
                    elif message.type in {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR}:
                        raise RuntimeError("WebSocket closed unexpectedly.")
                    else:
                        continue

                    should_continue = await self._handle_signal(payload, on_event)
                    if not should_continue:
                        return
            finally:
                heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat_task

        raise RuntimeError("Gateway websocket ended unexpectedly.")

    async def _build_gateway_url(self, *, resume: bool) -> str:
        if not self._gateway_url or not resume:
            self._gateway_url = await self._api.get_gateway_url(compress=self._compress)
        if not resume or not self._session_id:
            return self._gateway_url

        split = urlsplit(self._gateway_url)
        query = dict(parse_qsl(split.query, keep_blank_values=True))
        query["resume"] = "1"
        query["sn"] = str(self._last_sn)
        query["session_id"] = self._session_id
        return urlunsplit(split._replace(query=urlencode(query)))

    @staticmethod
    def _decode_binary_payload(payload: bytes) -> dict[str, Any]:
        try:
            text = zlib.decompress(payload).decode("utf-8")
        except zlib.error:
            text = zlib.decompress(payload, -zlib.MAX_WBITS).decode("utf-8")
        return json.loads(text)

    async def _handle_signal(self, payload: dict[str, Any], on_event: EventHandler) -> bool:
        signal = payload.get("s")
        if signal == 1:
            data = payload.get("d", {})
            code = data.get("code")
            if code != 0:
                if code == 40103:
                    self._session_id = None
                    self._last_sn = 0
                    self._expected_sn = None
                raise RuntimeError(f"Gateway hello failed with code {code}")
            self._session_id = data.get("session_id") or self._session_id
            LOGGER.info("Gateway hello acknowledged. Session id: %s", self._session_id)
            return True

        if signal == 0:
            sn = int(payload.get("sn", 0))
            event = payload.get("d")
            if not isinstance(event, dict):
                return True
            await self._queue_event(sn, event, on_event)
            return True

        if signal == 3:
            self._pong_event.set()
            return True

        if signal == 5:
            LOGGER.warning("Gateway requested reconnect; clearing sequence state.")
            self._expected_sn = None
            self._pending_events.clear()
            self._session_id = None
            self._last_sn = 0
            return False

        if signal == 6:
            LOGGER.info("Gateway session resume acknowledged.")
            return True

        return True

    async def _queue_event(self, sn: int, event: dict[str, Any], on_event: EventHandler) -> None:
        if self._expected_sn is None:
            self._expected_sn = sn
        if sn < self._expected_sn:
            return

        self._pending_events[sn] = event
        while self._expected_sn in self._pending_events:
            next_event = self._pending_events.pop(self._expected_sn)
            await on_event(next_event)
            self._last_sn = self._expected_sn
            self._expected_sn += 1

    async def _heartbeat_loop(self, websocket: aiohttp.ClientWebSocketResponse) -> None:
        while not self._closed and not websocket.closed:
            await asyncio.sleep(random.randint(25, 35))
            self._pong_event.clear()
            await websocket.send_json({"s": 2, "sn": self._last_sn})
            try:
                await asyncio.wait_for(self._pong_event.wait(), timeout=6)
            except asyncio.TimeoutError:
                LOGGER.warning("Gateway heartbeat timeout, closing websocket.")
                await websocket.close()
                return
