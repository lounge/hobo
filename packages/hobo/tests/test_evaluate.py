"""How `hobo-eval` scores a command: what the model did against what was expected."""

from hobo.evaluate import done_as_expected

KITCHEN_OFF = ("set_state", "Kitchen", {"on": False})


def test_each_action_expected_is_met_by_one_of_its_own():
    # Expected twice, met once: a stray action beside it must not pass.
    expected = [KITCHEN_OFF, ("set_state", "Kitchen", None)]
    stray = ("set_state", "Bedroom", {"on": True})
    assert not done_as_expected(expected, [KITCHEN_OFF, stray])
    assert done_as_expected(expected, [("set_state", "Kitchen", {"brightness": 5.0}),
                                       KITCHEN_OFF])


def test_the_order_of_the_actions_does_not_count_nor_does_what_is_not_asked_about():
    expected = [("set_state", "Kitchen", {"on": False}), ("sonos_pause", "Kitchen")]
    actions = [("sonos_pause", "Kitchen"), ("set_state", "Kitchen", {"on": False, "x": 1})]
    assert done_as_expected(expected, actions)
    assert not done_as_expected(expected, actions[:1])
