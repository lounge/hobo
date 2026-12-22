"""LM Studio's models, kept loaded the way Hobo needs them.

Left to itself, LM Studio loads a model the first time it is asked for, with 4096 tokens
of context, most of which the prompt and the tools take, and unloads it after an hour of
quiet. With Auto-Evict on, as it comes, it keeps only one model loaded that way: the first
look unloads the model that talks, and the next command loads it back, seconds each. A
model loaded through its API stays until it is unloaded or LM Studio quits. So Hobo loads
both that way before its first request, and looks again every minute: for LM Studio
restarted under it, or the model loaded anew by hand with another context.

Another kind of model server has no such API, and is left as it is.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

import aiohttp

from .config import Config

log = logging.getLogger(__name__)

LOOK_EVERY_S = 60.0
# What the talking model is loaded with when `[llm] context` does not say: room for the
# prompt and the tools (about 2600 tokens) several times over, as LM Studio shares the
# context among the requests it runs at once.
CONTEXT = 16384
# From a disk the machine has not read it from since it started, a model as large as
# the 35B one the Mac runs takes a while to load.
LOAD_TIMEOUT_S = 180.0


class Refused(Exception):
    """LM Studio answered a request with an error."""


async def _refusal(answer: aiohttp.ClientResponse) -> Refused:
    """LM Studio's own words for what went wrong, without the JSON they come in."""
    text = await answer.text()
    try:
        text = json.loads(text)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        pass
    return Refused(f"{answer.status} {str(text)[:200]}")


class Keeper:
    """Keeps the model that talks, and the one that looks, loaded in LM Studio."""

    def __init__(self, cfg: Config, quiet: Callable[[], bool] = lambda: True) -> None:
        self.llm = cfg.llm
        self.vision = cfg.vision.model if cfg.vision.model != cfg.llm.model else ""
        # As set in the file: `llm.context` is how the assistants are told what the model
        # has, which changes as the model is loaded anew.
        self.wanted = cfg.llm.context
        # Loading a model anew unloads it first, which would cut off a request to it:
        # done only when no bindle is waiting on one.
        self.quiet = quiet
        self.url = cfg.llm.base_url.rstrip("/").removesuffix("/v1") + "/api/v1/models"
        self.lm_studio = True  # until the server says it has no such API
        self._warned: set[str] = set()
        # Models LM Studio would not load with the context asked for. Not unloaded again
        # for more, which would leave them unloaded each time; loaded with what LM
        # Studio gives if they go.
        self._refused: set[str] = set()
        self._lock = asyncio.Lock()

    async def check(self) -> None:
        """Load whichever model is not loaded, and the talking one anew if it has less
        context than it needs; then tell the assistants how much it has."""
        if not self.lm_studio or not self.llm.model:
            return
        async with self._lock, aiohttp.ClientSession(
                headers={"Authorization": f"Bearer {self.llm.api_key}"}) as http:
            models = await self._models(http)
            if models is None:
                return
            has = await self._keep(http, models, self.llm.model, self.wanted or CONTEXT)
            if self.vision:
                await self._keep(http, models, self.vision, 0)
        if has:
            # Not more than `[llm] context` says: whoever set it wants no more used.
            context = min(has, self.wanted) if self.wanted else has
            if self.llm.context and context != self.llm.context:
                log.info("%s now has a context of %d tokens", self.llm.model, context)
            self.llm.context = context

    async def keep(self) -> None:
        """Look every minute, for as long as Hobo runs."""
        while self.lm_studio and self.llm.model:
            await asyncio.sleep(LOOK_EVERY_S)
            await self.check()

    async def _models(self, http: aiohttp.ClientSession) -> list[dict] | None:
        try:
            async with http.get(self.url, timeout=aiohttp.ClientTimeout(total=5)) as answer:
                if answer.status >= 400 and answer.status != 404:
                    # Its token, say, which does not let it see the models.
                    raise await _refusal(answer)
                try:
                    body = await answer.json(content_type=None)
                except ValueError:
                    body = None
        except (aiohttp.ClientConnectionError, TimeoutError) as e:
            # Not running yet, or gone: the warm-up, or the next command, says so.
            log.debug("LM Studio did not answer: %s", e)
            return None
        except (aiohttp.ClientError, Refused) as e:
            self._warn("models", "could not ask LM Studio which models are loaded: %s", e)
            return None
        models = body.get("models") if isinstance(body, dict) else None
        if not isinstance(models, list):
            self.lm_studio = False
            log.info("the model server is not LM Studio 0.4 or later: its models are left "
                     "as they are")
            return None
        self._warned.discard("models")
        return models

    async def _keep(self, http: aiohttp.ClientSession, models: list[dict], model: str,
                    context: int) -> int | None:
        """Load `model` if it is not loaded, or anew if it has less than `context` tokens
        (0: any). Returns how many it has now; None if it is not loaded."""
        entry = next((m for m in models
                      if model == m.get("key") or model in (m.get("variants") or [])), None)
        if entry is None:
            self._warn(model, "LM Studio has no model %s: download it there, or correct "
                       "its name in config.toml", model)
            return None
        instances = entry.get("loaded_instances") or []
        instance = next((i for i in instances if i.get("id") == model),
                        instances[0] if instances else None)
        if model in self._refused:
            context = 0
        if instance:
            has = int((instance.get("config") or {}).get("context_length") or 0)
            if has >= context or not self.quiet():
                return has
            log.info("%s has a context of %d tokens: loading it anew with %d",
                     model, has, context)
        else:
            log.info("loading %s in LM Studio", model)
        body: dict = {"model": model, "echo_load_config": True}
        if context:
            body["context_length"] = context
        try:
            if instance:
                await self._post(http, "unload", {"instance_id": instance["id"]}, 30)
            try:
                loaded = await self._post(http, "load", body, LOAD_TIMEOUT_S)
            except Refused:
                # LM Studio's own no to the load. Not anything else, which says nothing of
                # the context (LM Studio quitting as it loads, a load that took too long,
                # an unload that failed): taken for a no, it left the model with LM
                # Studio's 4096 tokens until Hobo was started again.
                if context:
                    self._refused.add(model)
                raise
        except (aiohttp.ClientError, TimeoutError, Refused) as e:
            self._warn(model, "LM Studio could not load %s%s: %s", model,
                       f" with {context} tokens of context" if context else "", e)
            return None
        self._warned.discard(model)
        return int((loaded.get("load_config") or {}).get("context_length") or context) or None

    async def _post(self, http: aiohttp.ClientSession, what: str, body: dict,
                    timeout: float) -> dict:
        async with http.post(f"{self.url}/{what}", json=body,
                             timeout=aiohttp.ClientTimeout(total=timeout)) as answer:
            if answer.status >= 400:
                raise await _refusal(answer)
            return await answer.json()

    def _warn(self, about: str, message: str, *args) -> None:
        """Once, until it comes right: it is looked at again every minute."""
        log.log(logging.DEBUG if about in self._warned else logging.WARNING, message, *args)
        self._warned.add(about)
