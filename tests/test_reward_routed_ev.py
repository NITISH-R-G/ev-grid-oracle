"""Per-EV checks must read the EV named by the action, whatever else is pending."""

from itertools import permutations

import pytest

from ev_grid_oracle.city_graph import build_city_graph
from ev_grid_oracle.env import EVGridCore
from ev_grid_oracle.models import ActionType, EVGridAction
from ev_grid_oracle.reward import compute_reward

GRAPH = build_city_graph()


def make_state(*batteries):
    """A state with one pending EV per battery level, all starting at the first station."""
    state = EVGridCore(city_graph=GRAPH).reset(seed=123).state.model_copy(deep=True)
    state.grid_load_pct = 0.5
    for station in state.stations:
        station.occupied_slots = 0
        station.queue_length = 0
    source = state.stations[0]
    template = state.pending_evs[0]
    state.pending_evs = [
        template.model_copy(
            update={
                "ev_id": f"EV-{i}",
                "battery_pct_0_100": float(battery),
                "urgency": 0.1,
                "neighborhood_slug": source.neighborhood_slug,
                "max_wait_minutes": 10 + i,
            }
        )
        for i, battery in enumerate(batteries)
    ]
    return state


def farthest_station(state):
    source = state.stations[0]
    return max(
        state.stations,
        key=lambda s: (s.lat - source.lat) ** 2 + (s.lng - source.lng) ** 2,
    )


def reward(state, action):
    return compute_reward(
        prev_state=state,
        action=action,
        next_state=state.model_copy(deep=True),
        city_graph=GRAPH,
        step_minutes=5,
    )


def route(state, ev_id):
    return EVGridAction(
        action_type=ActionType.route,
        ev_id=ev_id,
        station_id=farthest_station(state).station_id,
    )


def test_an_empty_ev_cannot_borrow_another_evs_battery():
    state = make_state(0, 100)
    _, breakdown, flags, details = reward(state, route(state, "EV-0"))
    assert "teleportation" in flags
    assert "battery=0.0%" in details["teleportation"]
    assert breakdown["anti_hack"] < 0
    assert breakdown["valid_action_shaping"] == 0


def test_a_charged_ev_is_not_blamed_for_another_evs_battery():
    state = make_state(100, 0)
    _, breakdown, flags, _ = reward(state, route(state, "EV-0"))
    assert "teleportation" not in flags
    assert breakdown["anti_hack"] == 0
    assert breakdown["valid_action_shaping"] > 0


@pytest.mark.parametrize("routed_battery", [0, 100])
def test_order_and_charge_of_other_evs_change_nothing(routed_battery):
    results = []
    for others in permutations([0, 100, 50]):
        state = make_state(routed_battery, *others)
        for pending in permutations(state.pending_evs):
            shuffled = state.model_copy(update={"pending_evs": list(pending)})
            total, breakdown, flags, _ = reward(shuffled, route(shuffled, "EV-0"))
            results.append((total, breakdown["anti_hack"], tuple(flags)))
    assert len(set(results)) == 1, set(results)


def test_each_ev_is_judged_on_its_own_battery():
    state = make_state(0, 100, 0, 100)
    flagged = [
        "teleportation" in reward(state, route(state, ev.ev_id))[2]
        for ev in state.pending_evs
    ]
    assert flagged == [True, False, True, False]


def test_time_window_detail_reports_the_deferred_evs_own_limit():
    state = make_state(50, 50, 50)
    action = EVGridAction(action_type=ActionType.defer, ev_id="EV-0", defer_minutes=11)
    _, _, flags, details = reward(state, action)
    assert "time_window_violation" in flags
    assert details["time_window_violation"].endswith("max_wait_minutes=10")


def test_deferring_with_nothing_pending_does_not_crash():
    state = make_state(50)
    state.pending_evs = []
    action = EVGridAction(action_type=ActionType.defer, ev_id="EV-0", defer_minutes=5)
    reward(state, action)
