"""What was said, and what it means where code decides and not the model.

Each rule here is one the model got wrong time after time, or one that must be decided
before the model is asked at all: whether a transcript is a command, whether what is said
over a reply cuts it off, a bare "no" to a question, leaving rude mode, a plain "what do
you see". The comment over each says what went wrong without it. They are words alone, and
know nothing of a session or a conversation: `pipeline` and `llm` act on them.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable

from .words import NUMBER_WORDS, plain


def bare(text: str) -> str:
    """What was said as bare words and numbers: "Don't stop, Hobo!" is "dont stop hobo".
    Digits count: Whisper writes a spoken "thirty percent" as "30%", and "remind me at
    7." is "remind me at 7"."""
    return " ".join(re.findall(r"[^\W_]+", text.lower().replace("'", "").replace("\u2019", "")))


# A word as `bare` takes it, in the text as it was said: an apostrophe within it is part of
# it ("don't" is one word), anything else that is not a letter or digit ends it ("7:30",
# "AC/DC" and "twenty-five" are two).
WORD = re.compile(r"[^\W_]+(?:['\u2019]+[^\W_]+)*")
# What Whisper writes between words where the voice paused, besides the space.
PAUSE = ",.;:!?\u2026-\u2013\u2014"


def _after(text: str, count: int) -> int:
    """Where in `text` its first `count` words end, counted as `bare` counts them. Counted
    in what is between the spaces, "no, make it 7:30" was one word short, and what came
    after the "no" was cut from the wrong place, or the whole of it was looked at again,
    for ever."""
    seen = 0
    for word in WORD.finditer(text):
        seen += len(bare(word.group()).split())
        if seen >= count:
            return word.end()
    return len(text)


# A lone "yes" too: with `keep_listening`, music and talk in the room were heard as "Yes."
# and answered.
FILLERS = {"uh", "um", "hmm", "hm", "ah", "oh", "eh", "mm", "you", "the", "okay", "ok",
           "thank you", "thanks", "bye", "yes", "yeah", "yep", "yup", "so", "well"}


# Not a command by itself, but a real answer to a question the assistant asked.
ANSWERS = {"okay", "ok", "yes", "yeah", "yep", "yup"}


# Said to make the assistant stop talking, and nothing else: no answer is wanted.
QUIET = {"shut up", "be quiet", "hush", "stop talking", "never mind", "nevermind",
         "forget it"}
# "Wait" said longer, which asks for quiet as "wait" does. Cut at the "wait", "Wait a
# minute." was "a minute." for the model, which could set a timer of it.
WAIT_A = ("wait a minute", "wait a second", "wait a sec", "wait a moment")
# The same when said over the assistant's work or its reply. At any other time these
# are commands: "stop" and "quiet" are for the music.
STOP = QUIET | {"stop", "stop it", "stop that", "cancel", "cancel that", "wait", "no",
                "not that", "quiet", "silence", "enough", "thats enough", *WAIT_A}
# Dropped from around such a phrase: "okay, just stop please".
POLITE = {"okay", "ok", "oh", "no", "hey", "just", "please", "now", "hobo", "thanks",
          "thank", "you"}


# Said to a question the assistant asked, these turn it down and want no more of it.
NO = {"no", "nope", "nah"}
NOTHING = {"nothing", "nothing else", "not now", "im good", "im fine"}


def is_command(text: str, answering: bool = False) -> bool:
    """False for an empty transcript or a lone filler sound, which Whisper also
    tends to invent from noise. `answering` is for the reply to a question."""
    words = bare(text)
    return bool(words) and words not in (FILLERS - ANSWERS if answering else FILLERS)


def declines(text: str) -> bool:
    """True for a bare "no" to a question the assistant asked: "No.", "No, thank you",
    "Nope, nothing else". One with more to it is an answer: "no, the kitchen"."""
    said = bare(text).split()
    # "Now" is only polite on its own: the "now" of "not now" is the answer.
    words = [w for i, w in enumerate(said)
             if w not in POLITE - {"no"} or (w == "now" and i and said[i - 1] == "not")]
    while len(words) > 1 and words[0] in NO:
        words = words[1:]  # "no, no", "no, nothing"
    return " ".join(words) in NO | NOTHING


# Said first over a reply, these cut it off too, with something else to say after, said
# apart from it: "no, I meant Gothenburg". The longer before the shorter they begin with.
LEAD = ("shut up", "never mind", "stop", "no", *WAIT_A, "wait", "cancel", "hush")
# Run straight into what follows, a lead-in is a word of what is said, and what follows
# no command of its own (`cuts_in`). Of these it is a command, all of it: "stop the music",
# "cancel my alarm". Of the others it is said to someone in the room: "no way", "no
# problem", "wait for me". Cut at the lead-in, "way!" and "problem." were each a command
# for the model, and a list of such phrases was one more each time.
TAKES_AN_OBJECT = {"stop", "cancel"}


# Not acted on until the person has finished: half-way through, "nobody" and "waiter"
# can be heard as these.
UNSURE = {"no", "wait", "not"}


NAME = "hobo"


def _named(text: str) -> int:
    """How many words into `text` the assistant's name ends, if it begins with that:
    "Hobo, ...", "okay Hobo, ...". 0 if it does not. Whoever says the name first is
    talking to the assistant, whatever they go on to say."""
    words = bare(text).split()
    for i, word in enumerate(words[:3]):
        if word == NAME:
            return i + 1
        if word not in POLITE:
            break
    return 0


def _lead_in(text: str) -> tuple[str, str, bool] | None:
    """The lead-in `text` begins with (`LEAD`), after polite words; what follows it, as it
    was said, capitals and all; and whether that was said apart from it. None without one.
    What follows is always shorter than `text`, so that looking at it again comes to an end."""
    words = bare(text).split()
    polite = 0
    while polite < len(words) and words[polite] in POLITE - {"no"}:
        polite += 1
    said = " ".join(words[polite:])
    for lead in LEAD:
        if said.startswith(lead + " "):
            end = _after(text, polite + len(lead.split()))
            rest = text[end:].lstrip(PAUSE + " ")
            # Whisper writes a comma, or a full stop, where the voice paused.
            return lead, rest, bool(text[end:len(text) - len(rest)].strip())
    return None


def is_own(text: str, saying: str) -> bool:
    """Whether every word of `text` is the reply's own: a run of what it was `saying`, word by
    word. By words and not by letters: a "No." over a reply that says "now" or "not" is the
    person's."""
    words = bare(text)
    return bool(words) and f" {words} " in f" {bare(saying)} "


def cuts_in(text: str, unfinished: bool = False, saying: str = "") -> str | None:
    """How something heard over the assistant's work or its reply, without the wake
    word, interrupts it. None: it does not, and is not for the assistant. "": it asks
    for quiet. Otherwise what came after the "stop", the "no" or the assistant's name,
    as far as it was heard, or all of it for a command that begins with "stop" or
    "cancel" ("stop the music"). What came after is carried on as a command only where
    it could stand as one: said apart from the lead-in, as Whisper writes a pause, and
    more than a filler.
    `unfinished` is for what someone has said so far, while they are still talking.
    `saying` is what the reply was saying as it was heard: what came after that is the
    reply's own voice is no command either. "Stop, the remote Arctic island." asks for
    quiet, where the bindle left "the remote Arctic island" of the reply in what it heard."""
    words = bare(text).split()
    while words and words[0] in POLITE - {"no"}:
        words = words[1:]
    if unfinished and words and words[0] in UNSURE:
        return None
    if is_stop(text, interrupting=True):
        return ""
    if named := _named(text):
        if unfinished:
            return None  # what they want of it is still to come
        rest = text[_after(text, named):].lstrip(PAUSE + " ")
        again = cuts_in(rest, saying=saying)  # "Hobo, stop", "Hobo, no, the kitchen"
        if again is not None:
            return again
        return rest if is_command(rest) and not is_own(rest, saying) else ""
    if lead_in := _lead_in(text):
        lead, rest, apart = lead_in
        again = cuts_in(rest, saying=saying)  # "stop, stop", "no, wait, the kitchen", "no no"
        if again == "":
            return ""
        if lead in TAKES_AN_OBJECT and not apart:
            return text  # "stop the music" is that, and not "the music"
        if again is not None:
            return again
        if not apart:
            return None  # "no way", "no problem at all", "wait for me"
        return rest if is_command(rest) and not is_own(rest, saying) else ""
    return None


def own_voice(text: str, saying: str) -> bool:
    """Whether `text`, heard over a reply that was `saying` this, is the reply's own voice,
    where the bindle did not get all of it out of the microphone: a reply that says "stop"
    must not stop itself. All of it the reply's words; or the reply's words after a "no" or
    a "wait" (`UNSURE`), which Whisper makes of the reply's own: "the remote Arctic island"
    was heard as "No, Arctic island.", which cut the reply off and was asked "Arctic
    island." as a command. Not those after a call for quiet ("no, stop", "wait a minute"),
    nor after any other lead-in, which Whisper does not make of other words, or the
    assistant's name: `cuts_in` gives quiet for those, and nothing more."""
    if is_own(text, saying):
        return True
    if is_stop(text, interrupting=True) or _named(text) or not (lead_in := _lead_in(text)):
        return False
    lead, rest, _ = lead_in
    return lead in UNSURE and cuts_in(rest) is None and is_own(rest, saying)


def past_own(text: str, saying: str) -> str:
    """`text`, heard over a reply that was `saying` this, from where the reply's own words it
    begins with end, when what follows is said apart from them and to the assistant: with a
    lead-in or its name. Heard before it, they kept "Remote Arctic island. No, the
    kitchen." from cutting in at all. Otherwise `text` as it is."""
    words = bare(text).split()
    for count in range(len(words) - 1, 0, -1):
        if not is_own(" ".join(words[:count]), saying):
            continue
        end = _after(text, count)
        rest = text[end:].lstrip(PAUSE + " ")
        apart = bool(text[end:len(text) - len(rest)].strip())
        if apart and (cuts_in(rest) is not None or may_cut_in(rest)):
            return rest
    return text


def may_cut_in(text: str) -> bool:
    """True for the start of something that may turn out to interrupt, and cannot be
    told yet: "no", which may go on "no, the kitchen" or "nobody knows", and the
    assistant's name, with what is wanted of it still to come."""
    if _named(text):
        return True
    words = bare(text).split()
    while words and words[0] in POLITE - {"no"}:
        words = words[1:]
    return bool(words) and words[0] in UNSURE


def may_take_an_object(text: str) -> bool:
    """True for a "stop" or a "cancel" and, besides polite words, nothing yet: what may go
    on "the music" or "my alarm", a command, and not the call for quiet it is so far."""
    words = [w for w in bare(text).split() if w not in POLITE]
    return len(words) == 1 and words[0] in TAKES_AN_OBJECT


def is_stop(text: str, interrupting: bool = False) -> bool:
    """True for "shut up" and the like, which ask for silence and not for an answer.
    `interrupting` is for what is said over the assistant's work or its reply, where a
    plain "stop" means the same."""
    phrases = STOP if interrupting else QUIET
    words = bare(text).split()
    if " ".join(words) in phrases:
        return True
    while words and words[0] in POLITE:
        words = words[1:]
    while words and words[-1] in POLITE:
        words = words[:-1]
    return " ".join(words) in phrases


# What ends rude mode, whatever the model makes of it. Left to the model, the way out was
# lost in two ways. "Rude mode" is heard as "Brood Mode", "Rood Mode" and "Roadmood", which
# the model takes for a light that does not exist. And nothing in the conversation says
# which mode it is in, since the replies are kept as they were first given: it answered
# "I am already in normal mode", or said that it had switched and called no tool. So while
# rude mode is on, these are acted on here: a mode asked for by a polite name, any mode
# asked to end (there is only the one to leave, so a misheard name is that one), and being
# told to stop being rude or to be nice.
_ENDS = ("stop|end|exit|quit|leave|deactivate|disable|cancel|turn off|switch off|shut off|"
         "get out of|no more")
LEAVES_RUDE = re.compile(
    r"\b(normal|standard|polite|nice|regular|default|friendly) modes?\b"
    rf"|\b({_ENDS})( \w+){{0,2}}? \w*(mode|mood)s?\b"
    r"|\w*(mode|mood)s? off\b"
    r"|\b(stop|quit|dont|do not|no more|enough)\b.*\b(rude|rudeness|swearing|cursing|insult\w*)\b"
    r"|\bbe (nice|polite|kind|friendly)( to me| again| now| please)*$")
# Such a request is answered here when it is all that was asked. One with more to it ("stop
# being rude and turn on the kitchen lights") goes on to the model, with rude mode off, for
# the rest of it: told by an "and" or a "then", or by its length.
MORE = re.compile(r"\b(and|then|also|plus)\b")
ALONE_WORDS = 12


# What plainly asks for a look through the camera. Not left to the model either: asked
# alone it looks every time, but after a few questions it had answered with the same stock
# line ("what are you doing?", "what are you saying?") it took "what are you seeing?" for
# one more of them and said it had no camera, and told that it has one it asked what to
# look for. Asked a second time it gave the first answer again, of a picture by then old.
# Only these are taken here; anything else about what is in front of it ("is there anyone
# at the door?") is the model's to read.
LOOKS = re.compile(
    r"\bwhat (do|can) you see\b"
    r"|\bwhat are you (seeing|looking at)\b"
    r"|\bwhat am i (holding|wearing)\b"
    r"|\b(do|can) you see (me|us|this|that|it|anything|anyone|anybody|someone|somebody)\b"
    r"|\blook(ing)? (at|through|into|in) (the|your|my) cameras?\b"
    r"|\b(use|check) (the|your) cameras?\b")


def leaves_rude(text: str) -> bool:
    """Whether what was said asks for rude mode to end."""
    return bool(LEAVES_RUDE.search(plain(text)))


def asks_one_thing(text: str) -> bool:
    """Whether what was said is one request and no more, as far as can be told."""
    words = plain(text)
    return len(words.split()) <= ALONE_WORDS and not MORE.search(words)


def asks_to_look(text: str) -> bool:
    """Whether what was said plainly asks for a look through the camera."""
    return bool(LOOKS.search(plain(text)))


# What plainly asks what the day holds, as it is told after the first alarm of a morning:
# "what's my day like?", "how does my day look tomorrow?", "the morning summary". Not left
# to the model, which was asked to "run the morning summary" and told the time, the weather
# and the news, and nothing of the calendar. Not "how was my day", nor a question about the
# calendar alone ("what's on today?"), which is the model's.
THE_DAY = re.compile(
    r"\b(whats|what is|what will|hows|how is|how will|what does|how does) my day\b"
    r"|\b(morning|daily|day) (summary|summery|briefing|brief|rundown|overview)\b"
    r"|\b(summary|rundown|overview) of (my|the) day\b"
    r"|\b(summarize|summarise|brief me on) (my|the) day\b")


def asks_about_the_day(text: str) -> str:
    """The day what was said plainly asks about, "today" or "tomorrow", as it is told after
    the first alarm of a morning; "" if it does not."""
    said = plain(text)
    if not THE_DAY.search(said):
        return ""
    return "tomorrow" if re.search(r"\btomorrow\b", said) else "today"


# A picture the user sent from the phone, pointed at: "what was in the photo I sent?",
# "I sent you a picture, what is it?", "the image on Telegram". Looked at in place of a
# camera's, from any bindle (`Vision.look`), and looked at without the model deciding when
# that is all that was asked: told nothing of it, the model said it could not see pictures.
# "I" sent it, so that "sent the picture to my phone", as "send" is heard at times, is not.
SENT_PICTURE = r"(picture|photo|photograph|pic|image|screenshot|snapshot)s?"
POINTS_AT_SENT = re.compile(
    rf"\b{SENT_PICTURE}( that)? i( just)? (sent|texted|shared)\b"
    rf"|\bi( just)? (sent|texted|shared)( you)?( a| the| this| that)? {SENT_PICTURE}\b"
    rf"|\b{SENT_PICTURE} (from|on|in) (my phone|telegram|the chat)\b")


def asks_about_sent(text: str) -> bool:
    """Whether what was said points at a picture the user sent from the phone."""
    return bool(POINTS_AT_SENT.search(plain(text)))


# Which room's camera a look is through: a room named in what was said, and no other. Not
# the model's to pass: the plain "what do you see in the bedroom" is looked for here, before
# the model is asked (`asks_to_look`). In the part of what was said that asks for the look
# when one does: "turn off the bedroom lights and tell me what you see" is the camera of the
# bindle asked.
LOOK_WORDS = re.compile(r"\b(see|seeing|seen|look|looking|camera|cameras|picture|pictures"
                        r"|photo|photos|pic|snapshot|show|watch|holding|wearing)\b")
PARTS_SAID = re.compile(r"\b(?:and|then|but|also|plus)\b|[,.;:!?]")
# A room's name typed wrong in a message ("bedrrom") is taken for it this close, when both
# are this long at least: "all" is not the hall.
NAMED_CLOSE = 0.85
NAMED_LONG = 5


def _as_named(text: str) -> list[str]:
    """`text` as `bare` words, with a number said as a word in digits: "bedroom one" is as
    near Bedroom 1 as it is Bedroom 2 by its letters."""
    return [NUMBER_WORDS.get(word, word) for word in bare(text).split()]


def rooms_to_look_in(text: str, rooms: Iterable[str]) -> list[str]:
    """The one of `rooms` named in what was said, as it is written there, for a look
    through its camera: "what do you see in the bedroom", "take a picture from the
    bedrrom camera". More than one where what was said is as close to each ("the
    bedroom", of Bedroom 1 and Bedroom 2), for the user to be asked which; none if none
    is named.

    What was said and the names are both taken alike (`_as_named`): with digits kept in
    the names alone, "bedroom 1" was as close to Bedroom 2, and looked through its camera.
    A name said as it is written goes before one said nearly so, wherever each is."""
    names = {"".join(_as_named(room)): room for room in rooms if room}
    names.pop("", None)
    long = [n for n in names if len(n) >= NAMED_LONG]
    parts = [words for p in PARTS_SAID.split(text.lower()) if (words := _as_named(p))]
    for words in [w for w in parts if LOOK_WORDS.search(" ".join(w))] or parts:
        # "living room" before "living"
        said = ["".join(words[start:start + length])
                for start in range(len(words)) for length in (3, 2, 1)]
        if named := next((names[s] for s in said if s in names), None):
            return [named]
        for s in said:
            if len(s) < NAMED_LONG:
                continue
            close = {n: difflib.SequenceMatcher(None, s, n).ratio() for n in long}
            best = max(close.values(), default=0.0)
            if best >= NAMED_CLOSE:
                return sorted(names[n] for n, ratio in close.items() if ratio == best)
    return []


# "Send that to my phone", and nothing else: what to send is the reply before. First in a
# conversation, with no reply before, "Sent to my iPhone." (as "send" was heard) was answered
# "I've sent the message to your iPhone", with nothing called. In bare words, the whole of
# what was said; "text me the door code 4411", with what to send in it, is the model's.
SENDS = re.compile(
    r"((please|hobo|now|ok|okay) )*((can|could|would|will) you )?"
    r"(send|sent|text|message|forward) (that|it|this|them|the (answer|reply|picture|photo|link"
    r"|article|recipe))? ?(over )?to (me|my (i ?phone|phone|mobile|cell))( please| now)?")


def asks_to_send(text: str) -> bool:
    """Whether what was said plainly asks for the reply before on the user's phone."""
    return bool(SENDS.fullmatch(plain(text)))


# "Take a picture and send it to me": a new picture through the camera, on the user's phone.
# Not the model's: it called `look` alone, which ends the turn with what was seen and sends
# nothing; or `send_to_phone` alone, which sent the picture before; and after a few looks at
# a picture sent from the phone, it said each time that it had no camera. Asked in two steps
# it did both ("take a picture", then "send it to me"). In bare words, the whole of what was
# said, with where in it or not ("from the bedroom"): never another "and" or "then", which
# brings more to do, nor a time, which makes it a timer's ("at 7" is "at" in bare words).
# "Send me the picture" is the one taken before (`asks_to_send`).
PICTURE = r"(a|an|one|another|a new) (picture|photo|photograph|pic|snapshot|snap|selfie|image)"
WHERE = (r"( (?!(and|then|to|at|after|before|every|when|tomorrow|tonight|later|minutes?"
         r"|hours?|seconds?|oclock|morning|evening|night|noon|midnight)\b)\w+){0,5}")
TO_PHONE = r"( over)? to (me|my (i ?phone|phone|mobile|cell))"
ASKING = r"((please|hobo|now|ok|okay) )*((can|could|would|will) you )?"
TAKES_AND_SENDS = re.compile(
    rf"{ASKING}(take|snap|grab|get) (me )?{PICTURE}{WHERE} (and|then|and then) "
    rf"(send|text|message|forward) (it|that|this|them)({TO_PHONE})?{WHERE}"
    rf"|{ASKING}(send|text|message) me {PICTURE}{WHERE}"
    rf"|{ASKING}(send|text|message) {PICTURE}{WHERE}{TO_PHONE}{WHERE}")


def asks_for_a_picture(text: str) -> bool:
    """Whether what was said asks for a picture to be taken and sent to the user's phone,
    and nothing more."""
    return bool(TAKES_AND_SENDS.fullmatch(plain(text)))


# A reply whose last sentence is a question, whatever quote or emoji trails it.
ASKS = re.compile(r"\?[^\w.!?]*$")
# A last question that asks for a new command, not about the one it answers ("Which
# room?"): what is said next is a command of its own, not the answer. In bare words.
# Rude mode ends nearly every reply with "What do you want now?", and each command was
# heard with all those since the last one that asked nothing: the camera was asked "What
# are you doing? Okay. What do you see?".
OFFERS = re.compile(
    r"((so|now|well|okay|ok|alright|right) )?("
    r".*\b(anything|something) else\b.*"
    r"|(what|how) else\b.*"
    r"|what (now|next)|whats next"
    r"|what (do|would) you (want|need|like)( me)?( to do)?( now| next| today)?"
    r"|(what|how) can i (do|help)( you)?( with( .*)?| for you)?( now| next| today)?)")


def awaits_answer(reply: str) -> bool:
    """Whether what is said after `reply` answers the question it ends with, and goes
    with the command that question was about ("Play music." "Which room?" "Kitchen.")."""
    if not ASKS.search(reply):
        return False
    questions = re.findall(r"[^.!?]*\w[^.!?]*\?", reply)
    return not (questions and OFFERS.fullmatch(bare(questions[-1])))


# How a closing offer that asks nothing begins, in bare words: "Let me know if you need
# anything else." In a long conversation every reply came to end with one, as the model
# copied those before, and a "yes" to it was a command that meant nothing. Not every "let
# me know": "let me know which room" and "let me know if you mean the bedroom" are to be
# answered.
_WISH = ("you need", "you want", "you would like", "youd like", "you have", "theres",
         "there is", "there are", "i can", "anything")
CLOSINGS = tuple(f"{lead}let me know {when} {wish}" for lead in ("", "just ", "please ")
                 for when in ("if", "when", "whenever") for wish in _WISH) + (
    "feel free to ask", "feel free to let me know")
# The same the other way round, an offer only by how it ends: "If you need anything else,
# just let me know."
IF_SO = tuple(f"if {wish}" for wish in _WISH)
SAY_SO = re.compile(r".*\b(let me know|just ask|feel free to ask)")
# A choice between things named is a question still: "... if you want the lamp or the
# spots."
CHOICE = re.compile(r"(?!.*\b(anything|something|else|other|more|help)\b).*\bor\b.*")
_SENTENCE = re.compile(r"[.!?][\"')]*\s+|\n+\s*")


def _offers(sentence: str) -> bool:
    said = bare(sentence)
    if "?" in sentence or CHOICE.fullmatch(said):
        return False
    return said.startswith(CLOSINGS) or bool(said.startswith(IF_SO) and SAY_SO.fullmatch(said))


def _may_offer(written: str) -> bool:
    """Whether a sentence that begins with `written` can still turn out to be an offer."""
    said = bare(written)
    return any(said.startswith(start) or start.startswith(said) for start in CLOSINGS + IF_SO)


def without_offer(reply: str, whole: bool = True) -> str:
    """`reply` without the offers of more it closes with (`CLOSINGS`). One that is nothing
    else is left as it is: silence is no answer. One followed by more is no closing.

    With `whole` False, of a reply still being written: as much of it as can be said
    already, without a last sentence that may be such an offer. Said, it could not be taken
    back. More of the reply never makes this less."""
    starts = [0, *(m.end() for m in _SENTENCE.finditer(reply))]
    end = len(reply)
    for start in reversed(starts):
        sentence = reply[start:end]
        if not sentence.strip():
            continue
        unfinished = not whole and end == len(reply) and start == starts[-1]
        if not (_may_offer(sentence) if unfinished else _offers(sentence)):
            break
        end = start
    if whole:
        return reply[:end].rstrip() if end < len(reply) and reply[:end].strip() else reply
    return reply[:end]
