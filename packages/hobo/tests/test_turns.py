"""The last turns, kept in a file for the dashboard to have after a restart."""

import json

from hobo.turns import KeptTurns


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_turns_are_there_again_after_a_restart(tmp_path):
    path = tmp_path / "config" / "turns.jsonl"  # a folder that is not there yet
    turns = KeptTurns(path, kept=3)
    assert list(turns) == []
    for n in range(2):
        turns.append({"heard": f"command {n}", "reply": "Tänd lampan."})
    assert "Tänd" in path.read_text(encoding="utf-8")  # as written, not as \u escapes
    assert list(KeptTurns(path, kept=3)) == list(turns)


def test_only_the_last_are_kept_and_the_file_does_not_grow_for_ever(tmp_path):
    path = tmp_path / "turns.jsonl"
    turns = KeptTurns(path, kept=3)
    for n in range(20):
        turns.append({"heard": f"command {n}"})
        assert len(_lines(path)) <= 6
    assert [t["heard"] for t in turns] == ["command 17", "command 18", "command 19"]
    assert [t["heard"] for t in KeptTurns(path, kept=3)] == [
        "command 17", "command 18", "command 19"]
    assert not list(tmp_path.glob(".*.tmp"))


def test_a_line_cut_off_half_way_does_not_cost_the_rest(tmp_path):
    path = tmp_path / "turns.jsonl"
    path.write_text('{"heard": "one"}\n{"heard": "tw\n[1, 2]\n{"heard": "three"}\n',
                    encoding="utf-8")
    assert [t["heard"] for t in KeptTurns(path)] == ["one", "three"]


def test_a_file_that_cannot_be_written_only_costs_the_keeping(tmp_path, caplog):
    turns = KeptTurns(tmp_path / "turns.jsonl")
    (tmp_path / "turns.jsonl").mkdir()  # a folder where the file should be
    with caplog.at_level("WARNING"):
        turns.append({"heard": "one"})
        turns.append({"heard": "two"})
    assert [t["heard"] for t in turns] == ["one", "two"]
    assert caplog.text.count("turns are not kept") == 1  # said once
