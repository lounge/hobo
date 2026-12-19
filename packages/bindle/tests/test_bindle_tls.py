"""The bindle reaching Hobo's own server over TLS, as it does from another machine."""

import asyncio
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace as NS

import pytest
from bindle import client
from bindle.client import Bindle, in_the_clear_to_another_machine
from bindle.config import BindleConfig
from bindle_rig import FakeAudio, FakeWake
from hobo import tls
from hobo.config import Config
from hobo.pipeline import Engine
from hobo.server import listen


@asynccontextmanager
async def _hobo(directory):
    """Hobo's server over TLS, with its certificate authority in `directory`; gives the
    address to reach it at."""
    cfg = Config()
    cfg.server.token = "secret"
    engine = Engine(cfg=cfg, stt=NS(), tts=NS(), new_endpointer=lambda: None,
                    new_assistant=lambda: NS())
    secure = tls.server_context(directory, ["localhost"])
    async with listen(engine, "127.0.0.1", 0, secure) as server:
        yield f"wss://localhost:{server.sockets[0].getsockname()[1]}"


async def _run(cfg):
    """Runs a bindle until it is taken or a second has gone by; whether it was taken."""
    audio = FakeAudio()
    bindle = Bindle(cfg, audio, FakeWake(audio))
    task = asyncio.create_task(bindle.run())
    try:
        await asyncio.wait_for(bindle.ready.wait(), 1)
        return True
    except TimeoutError:
        return False
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def test_a_bindle_given_hobos_certificate_reaches_it(tmp_path):
    async with _hobo(tmp_path) as url:
        cfg = BindleConfig(id="mac", token="secret", hobo_url=url, chime=False,
                           ca=str(tmp_path / tls.CA_FILE))
        assert await _run(cfg)


async def test_a_bindle_is_not_fooled_by_another_hobo_and_says_what_it_needs(
        tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(client, "RECONNECT_SECONDS", 0.05)
    tls.server_context(tmp_path / "ours", ["localhost"])
    async with _hobo(tmp_path / "theirs") as url:
        cfg = BindleConfig(id="mac", token="secret", hobo_url=url, chime=False,
                           ca=str(tmp_path / "ours" / tls.CA_FILE))
        assert not await _run(cfg)
    assert "needs Hobo's config/hobo-ca.pem" in caplog.text


@pytest.mark.parametrize("url, refused", [
    ("ws://192.168.0.20:8765", True),
    ("ws://hobo.local:8765", True),
    ("ws://127.0.0.1:8765", False),
    ("ws://localhost:8765", False),
    ("ws://[::1]:8765", False),
    ("wss://hobo.local:8765", False),
])
def test_the_token_is_never_sent_unencrypted_to_another_machine(url, refused):
    assert in_the_clear_to_another_machine(url) is refused
