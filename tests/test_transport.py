import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from oopz_tts.models import Cancelled, PlaybackJob
from oopz_tts.transport import EdgeTransport, _WarmWebSocket, _save_preconnected


class Connector:
    closed = False

    async def close(self):
        self.closed = True


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.output = Path(self.temporary.name) / "test.mp3"
        self.transport = EdgeTransport()
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.transport.close)
        self.cancel = threading.Event()
        self.job = PlaybackJob("tts", "test", text="测试。")
        self.patches = [
            patch("oopz_tts.transport._edge_proxy", return_value=None),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def wait_for_slot(self):
        async def ready():
            for _ in range(100):
                if self.transport._ready:
                    return
                await asyncio.sleep(.01)
            raise AssertionError("The test warm connection did not become ready")
        asyncio.run_coroutine_threadsafe(ready(), self.transport._loop).result(2)

    def test_prewarm_reuses_one_connection_and_sends_no_text(self):
        connector = Connector()
        calls = []

        async def connect(proxy):
            return connector

        async def save(job, path, proxy, connection):
            calls.append(connection)
            path.write_bytes(job.text.encode())

        with patch("oopz_tts.transport._preconnect", side_effect=connect) as warming, patch("oopz_tts.transport._save_speech", side_effect=save):
            self.transport.warm()
            self.wait_for_slot()
            self.assertEqual(calls, [])
            self.transport.warm()
            self.transport.save(self.job, self.output, self.cancel)
            self.transport.save(self.job, self.output, self.cancel)
            self.assertEqual(calls, [connector, None])
            warming.assert_called_once_with(None)
            self.assertTrue(connector.closed)

    def test_unfinished_warmup_does_not_delay_a_submitted_sentence(self):
        entered = threading.Event()
        released = threading.Event()
        calls = []

        async def connect(proxy):
            entered.set()
            try:
                await asyncio.sleep(60)
            finally:
                released.set()

        async def save(job, path, proxy, connection):
            self.assertTrue(released.is_set(), "Handshake session must close before the normal request")
            calls.append(connection)
            path.write_bytes(b"speech")

        with patch("oopz_tts.transport._preconnect", side_effect=connect), patch("oopz_tts.transport._save_speech", side_effect=save):
            self.transport.warm()
            self.assertTrue(entered.wait(1))
            self.transport.save(self.job, self.output, self.cancel)
            self.assertEqual(calls, [None])
            self.transport.close()

    def test_activity_during_foreground_does_not_open_a_competing_connection(self):
        entered = threading.Event()
        release = threading.Event()

        async def save(job, path, proxy, connection):
            entered.set()
            while not release.is_set():
                await asyncio.sleep(.01)
            path.write_bytes(b"speech")

        with patch("oopz_tts.transport._preconnect") as warming, patch("oopz_tts.transport._save_speech", side_effect=save), ThreadPoolExecutor(1) as pool:
            request = pool.submit(self.transport.save, self.job, self.output, self.cancel)
            try:
                self.assertTrue(entered.wait(1))
                self.transport.warm()
                self.transport._warming.result(1)
                warming.assert_not_called()
            finally:
                release.set()
            request.result(2)
        self.assertEqual(self.output.read_bytes(), b"speech")

    def test_cancel_closes_partial_file_and_keeps_existing_output(self):
        entered = threading.Event()
        released = threading.Event()

        async def save(job, path, proxy, connection):
            try:
                with path.open("wb") as stream:
                    stream.write(b"partial")
                    entered.set()
                    await asyncio.sleep(60)
            finally:
                released.set()

        self.output.write_bytes(b"existing")
        with patch("oopz_tts.transport._save_speech", side_effect=save), ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.transport.save, self.job, self.output, self.cancel)
            self.assertTrue(entered.wait(1))
            self.cancel.set()
            with self.assertRaises(Cancelled):
                result.result(2)
            self.assertTrue(released.is_set())
            self.assertEqual(self.output.read_bytes(), b"existing")
            self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_short_deadline_cancels_the_cloud_request(self):
        released = threading.Event()

        async def save(job, path, proxy, connection):
            try:
                await asyncio.sleep(60)
            finally:
                released.set()

        job = PlaybackJob("tts", "test", text="测试", online_timeout=.12)
        with patch("oopz_tts.transport._save_speech", side_effect=save):
            with self.assertRaises(TimeoutError):
                self.transport.save(job, self.output, self.cancel)
        self.assertTrue(released.is_set())
        self.assertFalse(self.output.exists())

    def test_cancel_closes_claimed_warm_socket_before_returning(self):
        # The real preconnect imports both libraries before publishing its slot.
        __import__("aiohttp")
        __import__("edge_tts")
        connector = Connector()
        entered = threading.Event()

        async def connect(_proxy):
            return connector

        async def save(_job, _path, _proxy, connection):
            self.assertIs(connection, connector)
            entered.set()
            await asyncio.sleep(60)

        with patch("oopz_tts.transport._preconnect", side_effect=connect), patch("oopz_tts.transport._save_speech", side_effect=save), ThreadPoolExecutor(1) as pool:
            self.transport.warm()
            self.wait_for_slot()
            result = pool.submit(self.transport.save, self.job, self.output, self.cancel)
            self.assertTrue(entered.wait(1))
            self.cancel.set()
            with self.assertRaises(Cancelled):
                result.result(2)
        self.assertTrue(connector.closed)
        self.assertFalse(self.output.exists())

    def test_online_only_keeps_ten_second_deadline(self):
        async def before(job, target, cancel, deadline, timeout):
            self.assertEqual(timeout, 10)
            target.write_bytes(b"speech")

        job = PlaybackJob("tts", "test", text="测试", online_timeout=2, offline_fallback=False)
        with patch.object(self.transport, "_save_before", side_effect=before):
            self.transport.save(job, self.output, self.cancel)
        self.assertEqual(self.output.read_bytes(), b"speech")

    def test_stale_connection_retries_cold_within_same_request(self):
        import aiohttp
        connector = Connector()
        calls = []

        async def connect(proxy):
            return connector

        async def save(job, path, proxy, connection):
            calls.append(connection)
            if connection:
                path.write_bytes(b"failed attempt")
                raise aiohttp.ClientConnectionError()
            path.write_bytes(b"complete")

        with patch("oopz_tts.transport._preconnect", side_effect=connect), patch("oopz_tts.transport._save_speech", side_effect=save):
            self.transport.warm()
            self.wait_for_slot()
            self.transport.save(self.job, self.output, self.cancel)
        self.assertEqual(calls, [connector, None])
        self.assertEqual(self.output.read_bytes(), b"complete")

    def test_long_text_uses_normal_multichunk_path_without_resubmission(self):
        connector = Connector()
        calls = []

        async def connect(proxy):
            return connector

        async def save(job, path, proxy, connection):
            calls.append(connection)
            path.write_bytes(b"complete")

        with patch("oopz_tts.transport._preconnect", side_effect=connect), patch("oopz_tts.transport._save_speech", side_effect=save):
            self.transport.warm()
            self.wait_for_slot()
            self.transport.save(PlaybackJob("tts", "long", text="中" * 2000), self.output, self.cancel)
            self.transport.close()
        self.assertEqual(calls, [None])
        self.assertTrue(connector.closed)

    def test_close_cancels_inflight_synthesis_and_rejects_new_requests(self):
        entered = threading.Event()

        async def save(job, path, proxy, connection):
            entered.set()
            await asyncio.sleep(60)

        with patch("oopz_tts.transport._save_speech", side_effect=save), ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.transport.save, self.job, self.output, self.cancel)
            self.assertTrue(entered.wait(1))
            self.transport.close()
            with self.assertRaises(Cancelled):
                result.result(2)
            with self.assertRaises(Cancelled):
                self.transport.save(self.job, self.output, self.cancel)
        self.assertFalse(self.transport._thread.is_alive())


class WarmWebSocketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "audio.mp3"
        self.job = PlaybackJob("tts", "test", text="等我到 B 点。<你好 & 再见>", rate=12)

    @staticmethod
    def audio(data=b"mp3-data", content_type=b"audio/mpeg"):
        import aiohttp
        header = b"X-RequestId:test\r\nPath:audio\r\nContent-Type:" + content_type
        raw = (len(header) + 2).to_bytes(2, "big") + header + b"\r\n" + data
        return SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=raw)

    @staticmethod
    def message(kind):
        import aiohttp
        return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=f"Path:{kind}\r\n\r\n")

    @staticmethod
    def socket(messages):
        class Socket:
            closed = False
            sent = []

            async def send_str(self, data):
                self.sent.append(data)

            async def close(self):
                self.closed = True

            def __aiter__(self):
                async def received():
                    for message in messages:
                        yield message
                return received()

        return Socket()

    async def test_handshake_sends_no_text_or_speech_config_and_closes_its_session(self):
        from oopz_tts.transport import _preconnect

        socket = self.socket([])

        class Session:
            closed = False

            async def ws_connect(self, *_args, **_kwargs):
                return socket

            async def close(self):
                self.closed = True

        session = Session()
        with patch("aiohttp.ClientSession", return_value=session):
            connection = await _preconnect(None)
        self.assertEqual(socket.sent, [])
        await connection.close()
        self.assertTrue(socket.closed)
        self.assertTrue(session.closed)

    async def test_single_turn_uses_requested_voice_rate_and_escaped_text(self):
        import json
        socket = self.socket([self.message("turn.start"), self.audio(b"first"), self.message("audio.metadata"), self.audio(b"second"), self.message("turn.end")])
        await _save_preconnected(self.job, self.path, SimpleNamespace(websocket=socket))
        self.assertEqual(self.path.read_bytes(), b"firstsecond")
        self.assertEqual(len(socket.sent), 2)
        _, config = socket.sent[0].split("\r\n\r\n", 1)
        self.assertEqual(json.loads(config)["context"]["synthesis"]["audio"]["outputFormat"], "audio-24khz-48kbitrate-mono-mp3")
        self.assertIn("XiaoxiaoNeural", socket.sent[1])
        self.assertIn("rate='+12%'", socket.sent[1])
        self.assertIn("&lt;你好 &amp; 再见&gt;", socket.sent[1])

    async def test_close_after_audio_is_an_incomplete_turn(self):
        from edge_tts.exceptions import NoAudioReceived
        socket = self.socket([self.audio()])
        with self.assertRaises(NoAudioReceived):
            await _save_preconnected(self.job, self.path, SimpleNamespace(websocket=socket))

    async def test_turn_end_requires_audio_and_binary_payloads_require_audio_mime(self):
        from edge_tts.exceptions import NoAudioReceived, UnexpectedResponse
        for messages, error in (([self.message("turn.end")], NoAudioReceived), ([self.audio(content_type=b"text/html")], UnexpectedResponse)):
            socket = self.socket(messages)
            with self.assertRaises(error):
                await _save_preconnected(self.job, self.path, SimpleNamespace(websocket=socket))
