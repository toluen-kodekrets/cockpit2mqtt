from cockpit2mqtt.trackers import DEAD_TIMEOUT, STALE_AFTER, LifeTracker, StaleTracker


def test_a_frame_number_that_holds_still_goes_stale():
    t = StaleTracker()
    assert t.observe(1, True, 0.0) is False
    assert t.observe(1, True, STALE_AFTER - 0.1) is False
    assert t.observe(1, True, STALE_AFTER) is True
    assert t.observe(2, True, STALE_AFTER + 0.1) is False


def test_no_frames_at_all_goes_stale_and_menus_never_do():
    t = StaleTracker()
    t.observe(7, True, 0.0)
    assert t.tick(True, STALE_AFTER + 1) is True
    t = StaleTracker()
    t.observe(7, False, 0.0)
    assert t.observe(7, False, 60.0) is False
    assert t.tick(False, 60.0) is False


def test_death_event_and_respawn():
    life = LifeTracker()
    assert life.observe([], 100.0, True, 0.0) is False
    assert life.observe(["dead"], 100.0, True, 1.0) is True
    assert life.observe(["respawn"], 100.0, True, 2.0) is False


def test_health_reaching_zero_is_death_until_it_rises_or_times_out():
    life = LifeTracker()
    life.observe([], 50.0, True, 0.0)
    assert life.observe([], 0.0, True, 1.0) is True
    assert life.observe([], 0.0, True, 2.0) is True
    assert life.observe([], 40.0, True, 3.0) is False
    life.observe([], 0.0, True, 10.0)
    assert life.observe([], 0.0, True, 10.0 + DEAD_TIMEOUT) is False


def test_leaving_play_clears_death():
    life = LifeTracker()
    life.observe(["dead"], None, True, 0.0)
    assert life.observe([], None, False, 1.0) is False
