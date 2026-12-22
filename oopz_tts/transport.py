"""One optional ready WebSocket for the next online speech request."""

import asyncio
import concurrent.futures
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape

from .models import Cancelled, PlaybackJob


def _edge_proxy() -> str | None:
    # Windows Internet Settings normally lists HTTP(S), not WSS.
    proxies = urllib.request.getproxies()
    for key in ("https", "http"):
        proxy = proxies.get(key)
        if not isinstance(proxy, str) or not proxy:
            continue
        if "://" not in proxy:
            proxy = "http://" + proxy
        parsed = urllib.parse.urlsplit(proxy)
        if parsed.scheme.lower() in ("http", "https") and parsed.hostname:
            return proxy
    return None


class _WarmWebSocket:
    """An upgraded, text-free connection owned by the transport event loop."""

    def __init__(self, session, websocket):
        self.session = session
        self.websocket = websocket

    @property
    def closed(self):
        return self.session.closed or self.websocket.closed

    async def close(self):
        try:
            await self.websocket.close()
        finally:
            await self.session.close()


async def _preconnect(proxy):
    import aiohttp
    try:
        from edge_tts.communicate import WSS_URL, WSS_HEADERS, SEC_MS_GEC_VERSION, _SSL_CTX, connect_id
        from edge_tts.drm import DRM
    except ImportError:
        return None
    endpoint = urllib.parse.urlsplit(WSS_URL)
    if endpoint.scheme != "wss" or not endpoint.hostname or endpoint.username or endpoint.password:
        return None
    session = aiohttp.ClientSession(
        trust_env=True, timeout=aiohttp.ClientTimeout(total=None, sock_connect=6),
    )
    started = time.monotonic()
    try:
        websocket = await asyncio.wait_for(session.ws_connect(
            f"{WSS_URL}&ConnectionId={connect_id()}"
            f"&Sec-MS-GEC={DRM.generate_sec_ms_gec()}"
            f"&Sec-MS-GEC-Version={SEC_MS_GEC_VERSION}",
            compress=15, proxy=proxy, headers=DRM.headers_with_muid(WSS_HEADERS), ssl=_SSL_CTX,
            timeout=aiohttp.ClientWSTimeout(ws_close=0.2),
        ), timeout=6)
    except BaseException:
        await session.close()
        raise
    logging.info("Speech WebSocket ready in %.3fs", time.monotonic() - started)
    # No speech configuration, SSML or user text is sent during warming.
    return _WarmWebSocket(session, websocket)


async def _save_preconnected(job, path, connection):
    import aiohttp
    import edge_tts
    from edge_tts.communicate import connect_id, date_to_string, get_headers_and_data, mkssml, ssml_headers_plus_data
    from edge_tts.exceptions import NoAudioReceived, UnexpectedResponse, WebSocketError

    client = edge_tts.Communicate(job.text, job.voice, rate=f"{job.rate:+d}%")
    chunks = list(client.texts)
    if len(chunks) != 1:
        raise NoAudioReceived("The warmed connection accepts one text chunk")
    websocket = connection.websocket
    await websocket.send_str(
        f"X-Timestamp:{date_to_string()}\r\n"
        "Content-Type:application/json; charset=utf-8\r\n"
        "Path:speech.config\r\n\r\n"
        '{"context":{"synthesis":{"audio":{"metadataoptions":{'
        '"sentenceBoundaryEnabled":"true","wordBoundaryEnabled":"false"},'
        '"outputFormat":"audio-24khz-48kbitrate-mono-mp3"}}}}\r\n'
    )
    started = time.monotonic()
    await websocket.send_str(ssml_headers_plus_data(
        connect_id(), date_to_string(), mkssml(client.tts_config, chunks[0]),
    ))
    received_audio = False
    with path.open("wb") as stream:
        async for message in websocket:
            if message.type == aiohttp.WSMsgType.TEXT:
                raw = message.data.encode("utf-8")
                headers, _ = get_headers_and_data(raw, raw.find(b"\r\n\r\n"))
                kind = headers.get(b"Path")
                if kind == b"turn.end":
                    if not received_audio:
                        raise NoAudioReceived("No audio received on warmed connection")
                    return
                if kind not in (b"audio.metadata", b"response", b"turn.start"):
                    raise UnexpectedResponse("Unexpected speech message")
            elif message.type == aiohttp.WSMsgType.BINARY:
                raw = message.data
                if len(raw) < 2:
                    raise UnexpectedResponse("Speech audio header is missing")
                header_length = int.from_bytes(raw[:2], "big")
                if header_length > len(raw) or header_length < 2:
                    raise UnexpectedResponse("Speech audio header length is invalid")
                headers, data = get_headers_and_data(raw, header_length)
                if headers.get(b"Path") != b"audio":
                    raise UnexpectedResponse("Unexpected speech binary message")
                if headers.get(b"Content-Type") is None and not data:
                    continue
                if headers.get(b"Content-Type") != b"audio/mpeg" or not data:
                    raise UnexpectedResponse("Speech audio payload is invalid")
                if not received_audio:
                    logging.info("Online speech first packet in %.3fs (websocket_ready=True)", time.monotonic() - started)
                    received_audio = True
                stream.write(data)
            elif message.type == aiohttp.WSMsgType.ERROR:
                raise WebSocketError("Speech WebSocket failed")
    # A close without turn.end can leave an apparently valid but truncated MP3.
    raise NoAudioReceived("Warmed connection closed before synthesis completed")


async def _save_speech(job, path, proxy, connector):
    import edge_tts
    if isinstance(connector, _WarmWebSocket):
        await _save_preconnected(job, path, connector)
        return
    client = edge_tts.Communicate(job.text, job.voice, rate=f"{job.rate:+d}%", proxy=proxy, connector=connector)
    started = time.monotonic()
    received_audio = False
    with path.open("wb") as stream:
        async for message in client.stream():
            if message["type"] == "audio":
                if not received_audio:
                    logging.info("Online speech first packet in %.3fs (websocket_ready=False)", time.monotonic() - started)
                    received_audio = True
                stream.write(message["data"])


class EdgeTransport:
    """Own the aiohttp connector and its use on one asyncio event loop."""

    _cooldown = 6.0
    _idle_time = 20.0

    def __init__(self):
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._loop = None
        self._thread = None
        self._warming = None
        self._warm_task = None  # Task and request count are owned by the event loop.
        self._foreground_count = 0
        self._next_warm = 0.0
        self._ready = None  # (proxy, connector, claimed event), network thread only

    def _start_locked(self):
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(target=self._run_loop, args=(self._loop,), daemon=True, name="OopzTTS speech")
            self._thread.start()
        return self._loop

    @staticmethod
    def _run_loop(loop):
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    def warm(self):
        """A UI activity hint. Never synthesize, send a draft, or wait here."""
        with self._lock:
            if self._closed.is_set() or time.monotonic() < self._next_warm:
                return
            if self._warming is not None and not self._warming.done():
                return
            loop = self._start_locked()
            self._next_warm = time.monotonic() + self._cooldown
            self._warming = asyncio.run_coroutine_threadsafe(self._warm_once(), loop)

    async def _warm_once(self):
        task = asyncio.current_task()
        self._warm_task = task
        try:
            # UI activity can be queued just after Enter schedules synthesis.
            # Only one connection should compete for the next speech turn.
            if self._foreground_count:
                return
            try:
                proxy = _edge_proxy()
                connector = await _preconnect(proxy)
            except Exception:
                return  # Network and provider support are optional for prewarming.
            if connector is None:
                return
            claimed = asyncio.Event()
            slot = (proxy, connector, claimed)
            self._ready = slot
            try:
                await asyncio.wait_for(claimed.wait(), self._idle_time)
            except TimeoutError:
                pass
            finally:
                if self._ready is slot:
                    self._ready = None
                    await connector.close()
        finally:
            if self._warm_task is task:
                self._warm_task = None

    async def _send(self, job, path):
        self._foreground_count += 1
        try:
            proxy = _edge_proxy()
            # The warm path implements one speech turn. The library owns splitting,
            # retry metadata and offset compensation for longer submissions.
            slot = self._ready if len(escape(job.text).encode("utf-8")) <= 4096 else None
            if slot is None and self._warm_task is not None:
                # Cancel the speculative connection and let its session close
                # before creating the foreground connection on this same loop.
                warming = self._warm_task
                warming.cancel()
                await asyncio.gather(warming, return_exceptions=True)
            if slot is not None:
                self._ready = None
                warm_proxy, connector, claimed = slot
                claimed.set()
                try:
                    if proxy == warm_proxy and not connector.closed:
                        import aiohttp
                        from edge_tts.exceptions import EdgeTTSException
                        try:
                            await _save_speech(job, path, proxy, connector)
                            return True
                        except (aiohttp.ClientError, EdgeTTSException, ValueError, ImportError):
                            pass  # Closed idle sockets or protocol changes use the library path.
                        except RuntimeError as error:
                            if str(error) != "Session is closed":
                                raise
                finally:
                    await connector.close()
            await _save_speech(job, path, proxy, None)
            return False
        finally:
            self._foreground_count -= 1

    async def _save_before(self, job, target, cancel, deadline, timeout):
        if self._closed.is_set() or cancel.is_set():
            raise Cancelled()
        if time.monotonic() >= deadline:
            raise TimeoutError(f"在线语音生成超过 {timeout:g} 秒。")
        task = asyncio.create_task(self._send(job, target))
        try:
            while True:
                if cancel.is_set() or self._closed.is_set():
                    raise Cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"在线语音生成超过 {timeout:g} 秒。")
                if task.done():
                    return await task
                await asyncio.wait({task}, timeout=min(0.05, remaining))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def save(self, job: PlaybackJob, output: Path, cancel: threading.Event):
        if self._closed.is_set() or cancel.is_set():
            raise Cancelled()
        timeout = job.online_timeout if job.offline_fallback else 10
        started = time.monotonic()
        deadline = started + timeout
        # The path handed to edge-tts stays private until successful completion.
        # Wait for file handles to close before releasing the user's stop action.
        with tempfile.TemporaryDirectory(dir=output.parent) as directory:
            partial = Path(directory) / "speech.mp3"
            with self._lock:
                if self._closed.is_set():
                    raise Cancelled()
                loop = self._start_locked()
                future = asyncio.run_coroutine_threadsafe(self._save_before(job, partial, cancel, deadline, timeout), loop)
            try:
                used_warm_connection = future.result()
            except concurrent.futures.CancelledError as error:
                raise Cancelled() from error
            if cancel.is_set() or self._closed.is_set():
                raise Cancelled()
            os.replace(partial, output)
        logging.info("Online speech prepared in %.3fs (preconnected=%s)", time.monotonic() - started, bool(used_warm_connection))

    def close(self):
        with self._lock:
            if self._closed.is_set():
                return
            self._closed.set()
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=2)
