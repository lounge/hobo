"""Keeping LM Studio's models loaded, against a stand-in for its model API."""

import asyncio
import logging

import pytest
from aiohttp import web
from hobo.config import Config
from hobo.lmstudio import CONTEXT, Keeper


class FakeLMStudio:
    """LM Studio's model API: the models it has, each with the context it is loaded
    with (None: not loaded), and what it was asked to do."""

    def __init__(self, **loaded: int | None) -> None:
        self.loaded = {name.replace("_", "/"): context for name, context in loaded.items()}
        self.asked: list[tuple] = []
        self.refuse = 0  # loads with more context than this are refused; 0: none are
        # Requests cut off once each, by kind ("load", "unload"), as when LM Studio quits.
        self.cut_off: list[str] = []
        self.headers: list[str] = []
        self.app = web.Application()
        self.app.router.add_get("/api/v1/models", self.models)
        self.app.router.add_post("/api/v1/models/load", self.load)
        self.app.router.add_post("/api/v1/models/unload", self.unload)

    async def models(self, request):
        self.headers.append(request.headers.get("Authorization", ""))
        return web.json_response({"models": [
            {"type": "llm", "key": key, "variants": [f"{key}@q4_k_m"], "loaded_instances": [
                {"id": key, "config": {"context_length": context, "parallel": 4}}
            ] if context else []}
            for key, context in self.loaded.items()]})

    def _cuts_off(self, request, kind: str) -> bool:
        if kind not in self.cut_off:
            return False
        self.cut_off.remove(kind)
        request.transport.abort()
        return True

    async def load(self, request):
        body = await request.json()
        self.asked.append(("load", body["model"], body.get("context_length")))
        if self._cuts_off(request, "load"):
            return web.Response()
        context = body.get("context_length", 4096)
        if self.refuse and context > self.refuse:
            return web.json_response({"error": {"message": "not enough memory"}}, status=400)
        self.loaded[body["model"]] = context
        return web.json_response({"type": "llm", "instance_id": body["model"], "status": "loaded",
                                  "load_config": {"context_length": context}})

    async def unload(self, request):
        body = await request.json()
        self.asked.append(("unload", body["instance_id"]))
        if self._cuts_off(request, "unload"):
            return web.Response()
        self.loaded[body["instance_id"]] = None
        return web.json_response({"instance_id": body["instance_id"]})


@pytest.fixture
async def serve():
    runners = []

    async def start(app: web.Application) -> Config:
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        runners.append(runner)
        cfg = Config()
        cfg.llm.base_url = f"http://127.0.0.1:{runner.addresses[0][1]}/v1"
        cfg.llm.model, cfg.vision.model = "q/talk", "q/look"
        return cfg

    yield start
    for runner in runners:
        await runner.cleanup()


async def test_both_models_are_loaded_before_the_first_request(serve):
    lm = FakeLMStudio(q_talk=None, q_look=None)
    cfg = await serve(lm.app)
    await Keeper(cfg).check()
    # The one that looks with what LM Studio gives it: a picture needs no conversation.
    assert lm.asked == [("load", "q/talk", CONTEXT), ("load", "q/look", None)]
    assert cfg.llm.context == CONTEXT  # what the assistants cut their conversations back by


async def test_a_model_loaded_with_too_little_is_loaded_anew_once_no_bindle_waits_on_it(serve):
    lm = FakeLMStudio(q_talk=4096, q_look=4096)
    cfg = await serve(lm.app)
    busy = True
    keeper = Keeper(cfg, quiet=lambda: not busy)
    await keeper.check()
    assert lm.asked == [] and cfg.llm.context == 4096
    busy = False
    await keeper.check()
    assert lm.asked == [("unload", "q/talk"), ("load", "q/talk", CONTEXT)]
    assert cfg.llm.context == CONTEXT


async def test_more_than_enough_is_kept_and_used_unless_the_config_says_less(serve):
    lm = FakeLMStudio(q_talk=32768, q_look=4096)
    cfg = await serve(lm.app)
    await Keeper(cfg).check()
    assert lm.asked == [] and cfg.llm.context == 32768
    cfg.llm.context = 8192
    await Keeper(cfg).check()
    assert lm.asked == [] and cfg.llm.context == 8192


async def test_the_config_says_what_to_load_with(serve):
    lm = FakeLMStudio(q_talk=16384, q_look=4096)
    cfg = await serve(lm.app)
    cfg.llm.context = 24576
    await Keeper(cfg).check()
    assert lm.asked == [("unload", "q/talk"), ("load", "q/talk", 24576)]


async def test_a_model_loaded_anew_by_hand_is_followed(serve, caplog):
    lm = FakeLMStudio(q_talk=16384, q_look=4096)
    cfg = await serve(lm.app)
    keeper = Keeper(cfg)
    await keeper.check()
    lm.loaded["q/talk"] = 32768
    with caplog.at_level(logging.INFO, "hobo.lmstudio"):
        await keeper.check()
    assert cfg.llm.context == 32768 and "now has a context of 32768" in caplog.text
    # LM Studio restarted: both are gone, and are loaded again.
    lm.loaded = {"q/talk": None, "q/look": None}
    await keeper.check()
    assert lm.asked[-2:] == [("load", "q/talk", CONTEXT), ("load", "q/look", None)]
    assert cfg.llm.context == CONTEXT


async def test_a_load_refused_is_warned_of_once_and_not_unloaded_for_again(serve, caplog):
    lm = FakeLMStudio(q_talk=4096, q_look=4096)
    lm.refuse = 8192
    cfg = await serve(lm.app)
    keeper = Keeper(cfg)
    with caplog.at_level(logging.WARNING, "hobo.lmstudio"):
        await keeper.check()
        await keeper.check()  # gone: loaded with what LM Studio gives, which fits
        await keeper.check()
    assert lm.asked == [("unload", "q/talk"), ("load", "q/talk", CONTEXT),
                        ("load", "q/talk", None)]
    assert cfg.llm.context == 4096
    assert caplog.text.count("could not load q/talk with 16384 tokens of context: 400 not "
                             "enough memory\n") == 1


@pytest.mark.parametrize("cut_off", ["load", "unload"])
async def test_a_load_cut_off_is_tried_again_with_the_context_asked_for(serve, cut_off):
    # LM Studio quit as it loaded the model, say. Taken for a no to the context, it left
    # the model loaded with LM Studio's 4096 tokens until Hobo was started again.
    lm = FakeLMStudio(q_talk=4096, q_look=4096)
    lm.cut_off = [cut_off]
    cfg = await serve(lm.app)
    keeper = Keeper(cfg)
    await keeper.check()
    lm.loaded["q/talk"] = None  # LM Studio started again
    await keeper.check()
    assert lm.asked[-1] == ("load", "q/talk", CONTEXT)
    assert cfg.llm.context == CONTEXT


async def test_one_model_for_both_is_loaded_once(serve):
    lm = FakeLMStudio(q_talk=None)
    cfg = await serve(lm.app)
    cfg.vision.model = cfg.llm.model
    await Keeper(cfg).check()
    assert lm.asked == [("load", "q/talk", CONTEXT)]


async def test_a_model_lm_studio_does_not_have_is_warned_of_once(serve, caplog):
    lm = FakeLMStudio(q_talk=16384)
    cfg = await serve(lm.app)
    keeper = Keeper(cfg)
    with caplog.at_level(logging.WARNING, "hobo.lmstudio"):
        await keeper.check()
        await keeper.check()
    assert lm.asked == [] and caplog.text.count("no model q/look") == 1


async def test_the_api_key_is_given(serve):
    lm = FakeLMStudio(q_talk=16384, q_look=4096)
    cfg = await serve(lm.app)
    cfg.llm.api_key = "sk-lm-hemlig"
    await Keeper(cfg).check()
    assert lm.headers == ["Bearer sk-lm-hemlig"]


async def test_another_kind_of_server_is_left_alone_and_not_asked_again(serve):
    asked = []

    async def not_found(request):
        asked.append(request.path)
        raise web.HTTPNotFound

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", not_found)
    cfg = await serve(app)
    keeper = Keeper(cfg)
    await keeper.check()
    await asyncio.wait_for(keeper.keep(), 1)  # not looking every minute
    assert asked == ["/api/v1/models"] and cfg.llm.context == 0


async def test_no_model_no_request():
    # A test's Config() asks nothing of a model server that may well be running here.
    cfg = Config()
    cfg.llm.base_url = "http://127.0.0.1:9/v1"  # nothing listens there; nor is it asked
    keeper = Keeper(cfg)
    await keeper.check()
    await asyncio.wait_for(keeper.keep(), 1)
    assert cfg.llm.context == 0
