"""The words the rules about what was said are made of (`words.py`), alike for each."""

from hobo.heard import rooms_to_look_in
from hobo.words import NUMBER_WORDS, NUMBERS, WEEKDAY, in_words, squash


def test_a_name_is_compared_by_all_its_letters():
    # The timers' own copy (`which`) left out "ö": "kök" and "kak" were the one name "kk".
    assert squash("Kök-Timer 2") == "köktimer2" != squash("Kak-Timer 2")


def test_a_number_said_as_a_word_is_one_table_for_all():
    # The rooms' table went to ten, the hours' to twenty-three: "bedroom twelve" was
    # looked at through Bedroom 2's camera.
    assert NUMBERS["twelve"] == 12 and NUMBER_WORDS["twelve"] == "12"
    assert "twenty one" not in NUMBER_WORDS  # a room's name is compared word by word
    assert rooms_to_look_in("what do you see in bedroom twelve",
                            ["Bedroom 12", "Bedroom 2"]) == ["Bedroom 12"]


def test_a_weekday_is_written_once():
    import re

    assert re.fullmatch(rf"{WEEKDAY}s?", "wednesdays") and not re.fullmatch(WEEKDAY, "weekday")


def test_a_number_is_said_as_the_table_has_it():
    # The table's words, which Whisper writes, and the voice's, are one.
    assert all(in_words(n) == word for word, n in NUMBERS.items() if " " not in word)
    assert [in_words(n) for n in (0, 30, 45, 59)] == ["zero", "thirty", "forty-five",
                                                      "fifty-nine"]
