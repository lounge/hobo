"""Hobo from the command line: `hobo-cli`, where a command is typed instead of
spoken, and the one-time setup commands for Hue, Spotify, Plejd and iCloud."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import sys
import time
from collections.abc import Callable

from . import tls
from .config import bindle_token, config_dir, load_config, save_secret
from .devices import connect_home, fake_home
from .llm import Assistant
from .logins import Logins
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


def _pick(ask: Callable[[str], str], question: str, most: int, several: bool) -> list[int]:
    """Numbers from 1 to `most`, as typed: one, or with `several` any of them ("1 3", or
    "all"). [] for Enter alone."""
    answer = ask(question).strip().lower()
    while True:
        if several and answer == "all":
            return list(range(1, most + 1))
        numbers = answer.replace(",", " ").split()
        if all(n.isdecimal() and 1 <= int(n) <= most for n in numbers) and (
                several or len(numbers) <= 1):
            return sorted({int(n) for n in numbers})
        answer = ask(f"{'Numbers' if several else 'A number'} from 1 to {most}"
                     f"{', or all' if several else ''}: ").strip().lower()


def icloud_setup(ask: Callable[[str], str] = input,
                 ask_secret: Callable[[str], str] = getpass.getpass,
                 connect: Callable | None = None, send: Callable | None = None,
                 mac: bool = sys.platform == "darwin") -> int:
    """`hobo-icloud-setup`: the Apple ID and an app-specific password, tried on iCloud
    before they are kept; the calendars read, and the one added to; and the phone's number,
    for "send that to my phone", with a message there to try it, which also has macOS ask,
    now and not at the first command, to let this terminal control Messages. Run again,
    Enter keeps what was saved. `connect` and `send` stand in for iCloud and Messages in
    the tests."""
    from .tools.calendars import ICloud, LoginRefused, trouble
    from .tools.messages import SendFailed, osascript, why

    connect, send = connect or ICloud, send or osascript
    saved = load_config().icloud
    print("Hobo reads and adds to your iCloud calendar with a password made for it alone, not\n"
          "your Apple ID's own. Make one at https://account.apple.com (Sign-In and Security,\n"
          "App-Specific Passwords), named Hobo. It is kept in config/secrets.toml.\n")
    user = ask(f"Apple ID{f' [{saved.user}]' if saved.user else ''}: ").strip() or saved.user
    if not user:
        print("Without an Apple ID there is nothing to set up.", file=sys.stderr)
        return 1
    keep = saved.password if user == saved.user else ""
    password = ask_secret(f"App-specific password{' [the one saved]' if keep else ''}: ")
    password = password.strip() or keep
    if not password:
        print("Without the password there is nothing to set up.", file=sys.stderr)
        return 1
    print("Asking iCloud for your calendars...")
    try:
        found = connect(user, password).calendars()
    except LoginRefused:
        print("iCloud refused them. Give an app-specific password made for this Apple ID, "
              "not the Apple ID's own password.", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 - said, whatever it was
        print(trouble(e), file=sys.stderr)
        return 1
    if not found:
        print("This Apple ID has no calendars with events in them.", file=sys.stderr)
        return 1
    save_secret("icloud", "user", user)
    path = save_secret("icloud", "password", password)
    names = [c.name for c in found]
    print()
    for n, name in enumerate(names, 1):
        print(f"  {n}. {name}")
    # Hobo reads them all when none is named, so all of them is kept as [].
    kept = [names.index(name) + 1 for name in saved.calendars if name in names]
    chosen = _pick(ask, "\nWhich are read? Their numbers, such as 1 3, or all "
                        f"[{' '.join(map(str, kept)) if kept else 'all'}]: ",
                   len(names), several=True) or kept
    chosen = [] if len(chosen) == len(names) else chosen
    save_secret("icloud", "calendars", [names[n - 1] for n in chosen])
    read = chosen or range(1, len(names) + 1)
    first = names.index(saved.add_to) + 1 if saved.add_to in names else read[0]
    if len(names) > 1:
        picked = _pick(ask, f"Which one are new events added to? [{first}]: ", len(names),
                       several=False)
        first = picked[0] if picked else first
    save_secret("icloud", "add_to", names[first - 1])
    if not mac:
        print("\nSending to the phone takes Messages, on a Mac: left out here.")
    else:
        # Not the Apple ID by default. Messages here is signed in to it, as a rule, and what
        # it sent to itself came to the phone from its address or the phone's, as Messages
        # chose: in two threads there.
        phone = ask(f'\nYour phone\'s number, for "send that to my phone"'
                    f"{f' [{saved.phone}]' if saved.phone else ''}: ").strip() or saved.phone
        if not phone:
            print("Without it nothing is sent to the phone.")
        else:
            save_secret("icloud", "phone", phone)
            print("If Messages on this Mac is signed in to your own Apple ID, set its Settings,"
                  "\niMessage, \"Start new conversations from\" to this number too: from your"
                  "\nemail, what Hobo sends lands in another thread on the phone.")
        if phone and ask("Send a message there now, to try it? macOS asks to let this "
                         "terminal control Messages: allow it. [Y/n] "
                         ).strip().lower() in ("", "y", "yes"):
            try:
                asyncio.run(send("Hobo can send to this phone.", phone))
                print("Sent: it should be on the phone in a moment. Run Hobo from this "
                      "terminal app, or allow the one that runs it too.")
            except SendFailed as e:
                print(why(str(e)), file=sys.stderr)
            except TimeoutError:
                print("Messages did not answer.", file=sys.stderr)
    print(f"\nSaved to {path}. Restart Hobo to use them.")
    return 0


def icloud_setup_main(argv: list[str] | None = None) -> None:
    argparse.ArgumentParser(
        prog="hobo-icloud-setup",
        description="Connect Hobo to iCloud: the Apple ID and an app-specific password, "
                    "tried before they are kept in secrets.toml; the calendars it reads and "
                    "adds to; and the phone that \"send that to my phone\" sends to. Run it "
                    "again to change them: Enter keeps each answer saved before.",
    ).parse_args(argv)
    try:
        sys.exit(icloud_setup())
    except (KeyboardInterrupt, EOFError):
        print()
        sys.exit(130)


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


def certificate_main(argv: list[str] | None = None) -> None:
    """`hobo-certificate`: the certificate devices trust Hobo by, with its fingerprint to
    compare. Printed on Hobo's machine, whenever it is asked for: the log says it once, as
    Hobo starts, and a page that a device fetched before it trusted Hobo could be another
    machine's, with that one's own."""
    p = argparse.ArgumentParser(
        prog="hobo-certificate",
        description="Print where the certificate is that phones, computers and bindles trust "
                    "Hobo by, with its SHA-256 fingerprint: before a device trusts it, see "
                    "that the fingerprint among its details is this one.")
    p.parse_args(argv)
    path = config_dir() / tls.CA_FILE
    try:
        name, fingerprint = tls.described(config_dir())
    except FileNotFoundError:
        sys.exit(f"There is no {path} yet. Hobo makes it the first time it listens beyond "
                 "this machine: see the README, Hobo on the network.")
    except (OSError, ValueError) as e:
        sys.exit(f"{path} cannot be read as a certificate: {e}")
    print(f"{name}: {path}\nSHA-256 {fingerprint}")


def logins_main(argv: list[str] | None = None) -> None:
    """`hobo-logins`: the browsers on other machines let into the dashboard."""
    p = argparse.ArgumentParser(
        prog="hobo-logins",
        description="List the browsers on other machines that gave Hobo's token to see the "
                    "dashboard, or forget some: a browser forgotten must give the token "
                    "again, from its next request, also while Hobo runs. A new token in "
                    "[server] forgets them all.")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--forget", type=int, nargs="+", metavar="N",
                       help="forget these, by their number in the list")
    which.add_argument("--forget-all", action="store_true", help="forget every one")
    args = p.parse_args(argv)
    logins = Logins()
    if args.forget_all or args.forget:
        listed = len(logins.listed())
        if args.forget and (wrong := [n for n in args.forget if not 1 <= n <= listed]):
            sys.exit(f"There is no login {', '.join(map(str, wrong))}: there are {listed}.")
        print(f"Forgot {logins.forget(None if args.forget_all else args.forget)}.")
        return
    listed = logins.listed()
    if not listed:
        print("No browser on another machine is let in.")
        return
    for n, login in enumerate(listed, 1):
        print(f"{n:>3}  since {time.strftime('%Y-%m-%d %H:%M', time.localtime(login.since))}, "
              f"last {time.strftime('%Y-%m-%d', time.localtime(login.seen))}, "
              f"from {login.address or 'an unknown address'}\n"
              f"     {login.browser or 'a browser that did not say'}")
