"""Saved route recovery and progression through missed carrier jumps."""
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from controller import CarrierController
from tests.journal_helpers import NOW, append_events, event, freeze_clock, make_model, sample_events, stamp
from utility import getRoutePath, write_route_csv


def save_route(systems, done, saved_at):
    route_path = Path(getRoutePath(1))
    write_route_csv(route_path, pd.DataFrame({'Done': done, 'System Name': systems}))
    os.utime(route_path, (saved_at, saved_at))
    return route_path


@pytest.mark.parametrize('contents', ['', 'Done,Unrecognized\n,Sol\n', 'Done,System Name\n,\n'])
def test_corrupt_saved_route_does_not_prevent_startup(tmp_path, contents):
    route_path = Path(getRoutePath(1))
    route_path.parent.mkdir(parents=True, exist_ok=True)
    route_path.write_text(contents, encoding='utf-8')

    model = make_model(tmp_path)

    assert model.get_current_system(1) == 'Sol'
    assert model.routes == {}
    assert route_path.read_text(encoding='utf-8') == contents


def test_restart_replays_departed_jumps_in_order_and_leaves_future_jump_pending(tmp_path, monkeypatch):
    freeze_clock(monkeypatch)
    route_file = save_route(['Sol', 'Achenar', 'Sol', 'Cubeo'], [True, False, False, False],
                            pd.Timestamp(stamp(-3600)).timestamp())
    records = sample_events()
    records[4]['timestamp'] = stamp(-3900)
    records.extend([
        event('CarrierJumpRequest', -3000, CarrierID=1, SystemName='Achenar', Body='A', BodyID=0, DepartureTime=stamp(-2100)),
        event('CarrierJumpRequest', -2000, CarrierID=1, SystemName='sol', Body='A', BodyID=0, DepartureTime=stamp(-1100)),
        event('CarrierJumpRequest', -60, CarrierID=1, SystemName='Cubeo', Body='A', BodyID=0, DepartureTime=stamp(840)),
    ])

    model = make_model(tmp_path, records)

    assert model.routes[1]['progress'] == 3
    assert pd.read_csv(route_file, keep_default_na=False)['Done'].tolist() == [True, True, True, False]


def test_restart_uses_new_location_without_jumping_to_earlier_visited_duplicate(tmp_path, monkeypatch):
    freeze_clock(monkeypatch)
    route_file = save_route(['Sol', 'Achenar', 'Sol', 'Cubeo'], [True, False, False, False],
                            pd.Timestamp(stamp(-3600)).timestamp())
    records = sample_events()

    model = make_model(tmp_path, records)
    assert model.routes[1]['progress'] == 1

    records.append(event('CarrierLocation', -10, CarrierID=1, StarSystem='Cubeo', BodyID=0))
    model = make_model(tmp_path, records)
    assert model.routes[1]['progress'] == 4
    assert pd.read_csv(route_file, keep_default_na=False)['Done'].tolist() == [True] * 4


@pytest.mark.parametrize('cancelled', [False, True])
def test_live_route_progress_after_sleeping_through_cooldown(tmp_path, monkeypatch, cancelled):
    freeze_clock(monkeypatch)
    route_file = save_route(['Sol', 'Sol', 'Achenar', 'Achenar'], [True, False, False, False],
                            pd.Timestamp(stamp(-10)).timestamp())
    model = make_model(tmp_path, [*sample_events(),
        event('CarrierJumpRequest', -3600, CarrierID=1, SystemName='Sol', DepartureTime=stamp(-2700)),
        event('CarrierJumpRequest', -20, CarrierID=1, SystemName='Achenar', DepartureTime=stamp(880)),
    ])
    assert model.get_status(1) == 'jumping'

    ctl = CarrierController.__new__(CarrierController)
    ctl.model = model
    ctl.route_views = {}
    ctl.notification_settings = ctl.notification_settings_carrier = {}
    ctl.webhook_handler_carrier = {}
    ctl.webhook_handler = ctl.webhook_handler_public = None
    ctl._queue_ui_callback = lambda callback, *args: callback(*args)
    model._callback_status_change = ctl.status_change

    if cancelled:
        append_events(next(tmp_path.glob('Journal.*.log')), event('CarrierJumpCancelled', 60, CarrierID=1))
        model.read_journals()
    for seconds in (1200, 1201):
        model.update_carriers(NOW + timedelta(seconds=seconds))

    assert model.get_status(1) == 'idle'
    expected = [True, False, False, False] if cancelled else [True, True, True, False]
    assert model.routes[1]['progress'] == sum(expected)
    assert pd.read_csv(route_file)['Done'].tolist() == expected


def test_failed_progress_save_retains_old_file_and_can_be_retried(tmp_path, monkeypatch):
    route_file = Path(getRoutePath(1))
    route = pd.DataFrame({'Done': [True, False, False], 'System Name': ['Sol', 'Achenar', 'Cubeo']})
    write_route_csv(route_file, route)
    old_contents = route_file.read_bytes()
    route_info = {'route': route, 'progress': 1, 'length': 3}
    controller = CarrierController.__new__(CarrierController)
    controller.model = SimpleNamespace(routes={1: route_info}, get_current_system=lambda _: 'Cubeo')
    view = Mock()
    controller.route_views = {1: view}

    def failing_csv(_frame, file, **_kwargs):
        file.write('partial data')
        raise OSError('write interrupted')

    with monkeypatch.context() as patch:
        patch.setattr(pd.DataFrame, 'to_csv', failing_csv)
        with pytest.raises(OSError, match='write interrupted'):
            controller._update_route_after_jump(1)

    assert route_file.read_bytes() == old_contents
    assert list(route_file.parent.iterdir()) == [route_file]
    assert route_info['progress'] == 1
    assert route['Done'].tolist() == [True, False, False]
    view.set_data.assert_not_called()

    controller._update_route_after_jump(1)

    assert route_info['progress'] == 3
    assert pd.read_csv(route_file)['Done'].tolist() == [True, True, True]
    view.set_data.assert_called_once()


def test_malformed_music_is_skipped_on_startup_and_incremental_read(tmp_path, monkeypatch):
    freeze_clock(monkeypatch)
    model = make_model(tmp_path, [*sample_events(), event('Music', -1)])
    assert model.cmdr_music == {}

    callback = Mock()
    model._callback_music_change = callback
    journal = next(tmp_path.glob('Journal.*.log'))
    append_events(journal, event('Music', 1, MusicTrack=None), event('Music', 2, MusicTrack='GalaxyMap'))
    model.read_journals()

    assert list(model.cmdr_music['F1']) == ['GalaxyMap']
    callback.assert_called_once_with('F1', ['GalaxyMap'])
