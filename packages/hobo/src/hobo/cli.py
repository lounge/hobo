"""Hobo from the command line: `hobo-cli`, where a command is typed instead of
spoken, and the one-time setup commands for Hue, Spotify and Plejd."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

from .config import bindle_token, config_dir, load_config, save_secret
from .devices import connect_home, fake_home
from .llm import Assistant
from .memory import MEMORY_FILE, Memory


async def _one(assistant: Assistant, text: str) -> None:
    turn = await assistant.ask(text, on_text=lambda t: print(t, end="", flush=True))
    print()
    for call in turn.calls:
        print(f"  [{call.name} {call.arguments} -> {call.result}]", file=sys.stderr)
    print(f"  [{turn.timing()}]", file=sys.stderr)


def _chat(args: argparse.Namespace, run) -> int:
    """`run` runs a coroutine to its end on the program's one event loop."""
    cfg = load_config()
    if args.model:
        cfg.llm.model = args.model
    home, actions = fake_home() if args.dry_run else (run(connect_home(cfg)), None)
    if home.timers:  # the pretend home's
        home.timers.clock = cfg.timers.clock
    try:
        for note in home.notes:
            print(f"! {note}", file=sys.stderr)
        if not home.description:  # no lights and no speakers
            print("No devices available. Use --dry-run to try without them.", file=sys.stderr)
            return 1
        if args.verbose:
            print(home.description, file=sys.stderr)
        memory = Memory(None if args.dry_run else config_dir() / MEMORY_FILE)
        assistant = Assistant(cfg.llm, home.tools, home.description,
                              conversation=cfg.conversation, memory=memory)
        if args.text:
            run(_one(assistant, " ".join(args.text)))
        else:
            # The prompt waits here, outside the event loop: a thread stuck in
            # input() would keep the program from ending on Ctrl-C.
            while True:
                try:
                    text = input("> ").strip()
                except EOFError:
                    break
                if text:
                    run(_one(assistant, text))
        if actions is not None and args.verbose:
            print(f"  recorded: {actions}", file=sys.stderr)
        return 0
    except KeyboardInterrupt:
        print()
        return 130
    finally:
        run(home.close())


def main() -> None:
    p = argparse.ArgumentParser(description="Send a text command to Hobo.")
    p.add_argument("text", nargs="*", help="the command; leave out for an interactive prompt")
    p.add_argument("--dry-run", action="store_true",
                   help="use a pretend home; nothing real is changed")
    p.add_argument("--model", help="override the model from config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING)
    with asyncio.Runner() as runner:
        sys.exit(_chat(args, runner.run))


async def _hue_setup() -> int:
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
            key = await create_app_key(host, "hobo#hobo")
        except LinkButtonNotPressed:
            await asyncio.sleep(2)
            continue
        path = save_secret("hue", "app_key", key)
        print(f"Paired. Key saved to {path}")
        return 0
    print("The button was not pressed in time. Run the command again.", file=sys.stderr)
    return 1


def hue_setup_main() -> None:
    sys.exit(asyncio.run(_hue_setup()))


def spotify_setup_main() -> None:
    """One-time: let Hobo browse Spotify through Sonos, as the Sonos app does."""
    from .config import config_dir
    from .tools.sonos import discover
    from .tools.spotify import TOKENS_FILE, spotify_service

    speakers = discover()
    if not speakers:
        sys.exit("No Sonos speakers found.")
    service = spotify_service(speakers[0])
    url = service.begin_authentication()
    print(f"Open this link, log in to Spotify and approve:\n\n  {url}\n")
    input("Press Enter here when the page says you are done... ")
    tokens = config_dir() / TOKENS_FILE
    # The Sonos library writes the token as readable by all. Under this mask the file is
    # created private, and the chmod covers one left from before; both hold even when
    # the test search below fails after the token was saved.
    mask = os.umask(0o077)
    try:
        service.complete_authentication()
        found = service.search("playlists", "rock", count=1)
    except Exception as e:  # noqa: BLE001 - report whatever the service said
        sys.exit(f"Linking failed: {e}")
    finally:
        os.umask(mask)
        if tokens.exists():
            tokens.chmod(0o600)
    print(f"Linked. Test search returned {len(found)} result(s).")


async def _plejd_setup() -> int:
    import getpass
    import json

    from pyplejd import PlejdManager, get_sites

    from .config import config_dir, write_private
    from .tools.plejd import SITE_FILE

    print("Plejd has no local pairing, so the mesh key is fetched once from your Plejd\n"
          "account. The password is used for this one request and is not stored.\n")
    email = input("Plejd account email: ").strip()
    password = getpass.getpass("Plejd password: ")
    try:
        sites = await get_sites(email, password)
    except Exception as e:  # noqa: BLE001 - report whatever the service said
        print(f"Login failed: {str(e) or type(e).__name__}", file=sys.stderr)
        return 1
    if not sites:
        print("This account has no Plejd sites.", file=sys.stderr)
        return 1
    site = sites[0]
    if len(sites) > 1:
        for i, s in enumerate(sites, 1):
            print(f"  {i}. {s['title']} ({s['deviceCount']} devices)")
        choice = input("Which site? ").strip()
        while not (choice.isdecimal() and 1 <= int(choice) <= len(sites)):
            choice = input(f"A number from 1 to {len(sites)}: ").strip()
        site = sites[int(choice) - 1]
    data = await PlejdManager(email, password, site["siteId"]).get_raw_sitedata()
    if not data:
        print("Could not read the site's details.", file=sys.stderr)
        return 1
    path = config_dir() / SITE_FILE
    write_private(path, json.dumps(data))
    rooms = {r["roomId"]: r["title"] for r in data.get("rooms", [])}
    print(f"\nSaved {site['title']} to {path}. Devices:")
    for d in data.get("devices", []):
        print(f"  {d.get('title')}  ({rooms.get(d.get('roomId'), 'no room')})")
    return 0


def plejd_setup_main() -> None:
    sys.exit(asyncio.run(_plejd_setup()))


def bindle_token_main(argv: list[str] | None = None) -> None:
    """`hobo-bindle-token`: a bindle's own token, for a bindle on another machine."""
    p = argparse.ArgumentParser(
        prog="hobo-bindle-token",
        description="Print a bindle's own token, to put under [bindle] in its secrets.toml: "
                    "made and kept under [bindles] in Hobo's the first time. It lets that "
                    "bindle in, and nothing else, so one on a machine that is lost or given "
                    "away can be shut out alone. hobo-board-setup gives a board its own.")
    p.add_argument("id", help="the bindle's name, as its [bindle] id")
    p.add_argument("--new", action="store_true",
                   help="make it a new one: the old one no longer lets anything in")
    args = p.parse_args(argv)
    if not args.id.strip():
        sys.exit("The bindle needs a name.")
    print(bindle_token(args.id.strip(), new=args.new))
