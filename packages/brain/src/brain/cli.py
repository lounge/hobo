"""Text harness for the brain: type a command instead of speaking it."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .config import load_config, save_secret
from .devices import connect_home, fake_home
from .llm import Assistant


async def _chat(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.model:
        cfg.llm.model = args.model
    if args.dry_run:
        home, actions = fake_home()
    else:
        home, actions = await connect_home(cfg), None
    for note in home.notes:
        print(f"! {note}", file=sys.stderr)
    if not home.tools:
        print("No devices available. Use --dry-run to try without them.", file=sys.stderr)
        return 1
    if args.verbose:
        print(home.description, file=sys.stderr)
    assistant = Assistant(cfg.llm, home.tools, home.description)

    async def one(text: str) -> None:
        turn = await assistant.ask(text, on_text=lambda t: print(t, end="", flush=True))
        print()
        for call in turn.calls:
            print(f"  [{call.name} {call.arguments} -> {call.result}]", file=sys.stderr)
        print(f"  [{turn.timing()}]", file=sys.stderr)

    try:
        if args.text:
            await one(" ".join(args.text))
        else:
            while True:
                try:
                    text = (await asyncio.to_thread(input, "> ")).strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if text:
                    await one(text)
        if actions is not None and args.verbose:
            print(f"  recorded: {actions}", file=sys.stderr)
    finally:
        await home.close()
    return 0


def main() -> None:
    p = argparse.ArgumentParser(description="Send a text command to the brain.")
    p.add_argument("text", nargs="*", help="the command; leave out for an interactive prompt")
    p.add_argument("--dry-run", action="store_true",
                   help="use a pretend home; nothing real is changed")
    p.add_argument("--model", help="override the model from config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING)
    sys.exit(asyncio.run(_chat(args)))


async def _pair() -> int:
    from aiohue import create_app_key
    from aiohue.errors import LinkButtonNotPressed

    from .tools.hue import find_bridge

    cfg = load_config()
    host = cfg.hue.host or await find_bridge(cfg.hue.bridge_id)
    if not host:
        print("No Hue bridge found. Set [hue] host in config/config.toml.", file=sys.stderr)
        return 1
    print(f"Press the round button on the Hue bridge ({host}) now. Waiting up to 60 s...")
    for _ in range(30):
        try:
            key = await create_app_key(host, "home_assistant#brain")
        except LinkButtonNotPressed:
            await asyncio.sleep(2)
            continue
        path = save_secret("hue", "app_key", key)
        print(f"Paired. Key saved to {path}")
        return 0
    print("The button was not pressed in time. Run the command again.", file=sys.stderr)
    return 1


def pair_main() -> None:
    sys.exit(asyncio.run(_pair()))


def spotify_link_main() -> None:
    """One-time: let the brain browse Spotify through Sonos, as the Sonos app does."""
    from .tools.sonos import discover
    from .tools.spotify import spotify_service

    speakers = discover()
    if not speakers:
        sys.exit("No Sonos speakers found.")
    service = spotify_service(speakers[0])
    url = service.begin_authentication()
    print(f"Open this link, log in to Spotify and approve:\n\n  {url}\n")
    input("Press Enter here when the page says you are done... ")
    try:
        service.complete_authentication()
        found = service.search("playlists", "rock", count=1)
    except Exception as e:  # noqa: BLE001 - report whatever the service said
        sys.exit(f"Linking failed: {e}")
    print(f"Linked. Test search returned {len(found)} result(s).")
