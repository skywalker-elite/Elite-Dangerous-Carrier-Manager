"""Exercise route request ordering without starting network threads."""
from functools import partial
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

import controller as module
from controller import CarrierController


@pytest.fixture
def route_requests(monkeypatch):
    ctl = CarrierController.__new__(CarrierController)
    ctl.root = Mock()
    ctl.view = Mock(root=ctl.root)
    ctl.view.show_message_box_askyesno.return_value = True
    ctl.view.show_indeterminate_progress_bar.side_effect = lambda *_: (Mock(), Mock())
    ctl.model = Mock(routes={1: {'progress': 1, 'length': 2}})
    ctl.model.get_total_capacity.return_value = 25000
    ctl.model.is_squadron_carrier.return_value = False
    ctl.route_views = {1: Mock()}
    ctl.route_plotter_views = {}
    ctl._route_plotter_autocomplete_request_ids = {}
    ctl._route_plotter_autocomplete_after_ids = {}
    ctl._route_plotter_system_search_results = {}
    ctl._route_plotter_selected_systems = {}
    ctl._route_plotter_plotting = {}
    ctl._route_import_progress_windows = {}
    ctl._ui_callbacks = Queue()
    ctl._resolve_initial_route_plotter_start_system = Mock()
    ctl._store_imported_route = Mock()

    def make_plotter(*args, on_close, **kwargs):
        return Mock(close=Mock(side_effect=on_close),
                    get_system_name=Mock(side_effect={'start': 'Sol', 'end': 'Sirius'}.__getitem__))

    workers = []

    def defer_worker(*, target, args, daemon):
        return SimpleNamespace(start=lambda: workers.append(partial(target, *args)))

    monkeypatch.setattr(module, 'RoutePlotterView', make_plotter)
    monkeypatch.setattr(module, 'threading', SimpleNamespace(Thread=defer_worker))
    return ctl, workers


def submit_plot(ctl, capacity='2000'):
    ctl._route_plotter_selected_systems.update({
        (1, 'start'): {'id64': 10, 'name': 'Sol'}, (1, 'end'): {'id64': 20, 'name': 'Sirius'},
    })
    ctl.button_click_plot_route(1, capacity)


def deliver_next_result(ctl, workers):
    workers.pop(0)()
    callback, args, kwargs = ctl._ui_callbacks.get_nowait()
    callback(*args, **kwargs)


def test_submit_rejects_a_selection_that_differs_from_the_displayed_system(route_requests):
    ctl, workers = route_requests
    ctl.button_click_open_route_plotter(1)
    plotter = ctl.route_plotter_views[1]
    plotter.get_system_name.side_effect = {'start': 'Sol', 'end': 'Alioth'}.__getitem__

    submit_plot(ctl)

    assert not workers
    plotter.set_plot_route_enabled.assert_called_with(False)
    assert ctl.view.show_message_box_warning.call_args.args[0] == 'System selection required'


@pytest.mark.parametrize('total_capacity, mass', [(25000, 25000), (60000, 15000)])
def test_capacity_limit_matches_carrier_in_request(route_requests, monkeypatch, total_capacity, mass):
    ctl, workers = route_requests
    ctl.model.get_total_capacity.return_value = total_capacity
    ctl.model.is_squadron_carrier.return_value = total_capacity == 60000
    plot_route = Mock(return_value='job')
    monkeypatch.setattr(module, 'plotRoute', plot_route)
    ctl.button_click_open_route_plotter(1)

    submit_plot(ctl, str(total_capacity + 1))
    assert not workers
    ctl.view.show_message_box_warning.assert_called_once_with(
        'Invalid capacity used', f'Capacity used must be between 0 and {total_capacity:,}.')

    submit_plot(ctl, str(total_capacity))
    workers.pop()()
    plot_route.assert_called_once_with('10', '20', total_capacity, mass, total_capacity)


def test_failing_or_closing_replacement_plot_preserves_active_route(route_requests, monkeypatch):
    ctl, workers = route_requests
    active_route = ctl.model.routes[1]
    monkeypatch.setattr(module, 'plotRoute', Mock(side_effect=OSError('temporarily offline')))

    ctl.button_click_open_route_plotter(1)
    assert ctl.model.routes[1] is active_route
    submit_plot(ctl)
    deliver_next_result(ctl, workers)
    ctl.view.show_message_box_warning.assert_called_once()
    assert ctl.model.routes[1] is active_route

    ctl.route_plotter_views[1].close()
    assert ctl.model.routes[1] is active_route


@pytest.mark.parametrize('first_result', ['old-job', OSError('temporarily offline')])
def test_closed_plot_result_cannot_affect_a_replacement_plot(route_requests, monkeypatch, first_result):
    ctl, workers = route_requests
    monkeypatch.setattr(module, 'plotRoute', Mock(side_effect=[first_result, 'new-job']))
    results = Mock(return_value=pd.DataFrame({'System Name': ['Sol']}))
    monkeypatch.setattr(module, 'getRoute', results)

    ctl.button_click_open_route_plotter(1)
    submit_plot(ctl)
    ctl.route_plotter_views[1].close()
    ctl.button_click_open_route_plotter(1)
    replacement = ctl.route_plotter_views[1]
    submit_plot(ctl)

    deliver_next_result(ctl, workers)
    assert ctl.route_plotter_views[1] is replacement
    replacement.close.assert_not_called()
    ctl.view.show_message_box_warning.assert_not_called()
    ctl.view.show_indeterminate_progress_bar.assert_not_called()

    deliver_next_result(ctl, workers)
    deliver_next_result(ctl, workers)
    results.assert_called_once_with('new-job')
    ctl._store_imported_route.assert_called_once_with(1, results.return_value)


def test_new_import_supersedes_a_pending_import(route_requests, monkeypatch):
    ctl, workers = route_requests
    old_route = pd.DataFrame({'System Name': ['Sol']})
    new_route = pd.DataFrame({'System Name': ['Sirius']})
    monkeypatch.setattr(module, 'getRoute', Mock(side_effect=[old_route, new_route]))

    ctl._start_route_import(1, 'old-job')
    _, old_window, _ = ctl._route_import_progress_windows[1]
    ctl._start_route_import(1, 'new-job')
    _, new_window, _ = ctl._route_import_progress_windows[1]
    old_window.destroy.assert_called_once()

    deliver_next_result(ctl, workers)
    new_window.destroy.assert_not_called()
    ctl._store_imported_route.assert_not_called()

    deliver_next_result(ctl, workers)
    new_window.destroy.assert_called_once()
    ctl._store_imported_route.assert_called_once_with(1, new_route)


def test_closing_route_window_cancels_pending_import_and_closes_plotter(route_requests, monkeypatch):
    ctl, workers = route_requests
    monkeypatch.setattr(module, 'getRoute', Mock(return_value=pd.DataFrame({'System Name': ['Sol']})))
    ctl.button_click_open_route_plotter(1)
    plotter = ctl.route_plotter_views[1]
    ctl._start_route_import(1, 'abandoned-job')
    _, progress_window, _ = ctl._route_import_progress_windows[1]

    ctl._close_route_view(1)
    assert 1 not in ctl.route_views
    assert 1 not in ctl.route_plotter_views
    plotter.close.assert_called_once()
    progress_window.destroy.assert_called_once()

    deliver_next_result(ctl, workers)
    ctl._store_imported_route.assert_not_called()


@pytest.mark.parametrize('saved_file_exists', [True, False])
def test_clearing_route_supersedes_pending_import(route_requests, monkeypatch, tmp_path, saved_file_exists):
    ctl, workers = route_requests
    route_path = tmp_path / 'route_1.csv'
    if saved_file_exists:
        route_path.write_text('Done,System Name\n,Sol\n', encoding='utf-8')
    monkeypatch.setattr(module, 'getRoutePath', lambda _: route_path)
    monkeypatch.setattr(module, 'getRoute', Mock(return_value=pd.DataFrame({'System Name': ['Sirius']})))
    ctl.update_tables_fast = Mock()
    ctl._start_route_import(1, 'old-job')

    ctl.button_click_clear_route(1)
    assert 1 not in ctl.model.routes
    assert not route_path.exists()
    ctl.route_views[1].set_data.assert_called_once_with(None)
    ctl.update_tables_fast.assert_called_once()
    ctl.view.show_message_box_warning.assert_not_called()

    deliver_next_result(ctl, workers)
    ctl._store_imported_route.assert_not_called()


def test_failed_route_clear_leaves_active_route_in_place(route_requests, monkeypatch, tmp_path):
    ctl, _ = route_requests
    active_route = ctl.model.routes[1]
    monkeypatch.setattr(module, 'getRoutePath', lambda _: tmp_path)

    ctl.button_click_clear_route(1)

    assert ctl.model.routes[1] is active_route
    ctl.route_views[1].set_data.assert_not_called()
    ctl.view.show_message_box_warning.assert_called_once()
