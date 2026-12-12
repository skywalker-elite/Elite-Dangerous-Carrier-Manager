"""Finite real-Tk/model smoke coverage; no watchers, services or infinite loops."""
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from tkinter import ttk
import tkinter.font as tkfont

import pandas as pd
import pytest

import controller as module
import utility
from config import font_sizes
from controller import CarrierController
from model import CarrierModel
from view import CarrierView, RoutePlotterView
from tests.journal_helpers import (
    NOW, append_events, event, freeze_clock, sample_events, write_journal,
)
from tests.test_popups import descendants

pytestmark = [pytest.mark.gui, pytest.mark.integration]


def build_app(tk_root, tmp_path, monkeypatch, events=None):
    freeze_clock(monkeypatch)
    journal = write_journal(tmp_path / 'journals', sample_events() if events is None else events)
    model = CarrierModel([str(journal.parent)])
    view = CarrierView(tk_root)
    ctl = CarrierController.__new__(CarrierController)
    ctl.root = tk_root
    ctl.model = model
    ctl.view = view
    ctl._ui_callbacks = Queue()
    # Fail loudly rather than displaying blocking popups in the test runner.
    def unexpected_popup(*args, **kwargs):
        pytest.fail(f'Unexpected GUI warning: {args!r}')
    monkeypatch.setattr(view, 'show_message_box_askretrycancel', unexpected_popup)
    monkeypatch.setattr(view, 'show_message_box_warning', unexpected_popup)
    monkeypatch.setattr('controller.getNotesPath', lambda: str(tmp_path / 'notes.csv'))
    return ctl, journal


def render_tables(ctl):
    ctl.update_tables_fast(NOW)
    ctl.update_tables_slow(NOW)
    ctl.view.update_table_active_journals(ctl.model.get_data_active_journals())
    ctl.load_notes()
    ctl.update_time(NOW)
    ctl.root.update_idletasks()
    ctl.root.update()


@pytest.mark.parametrize('missing_event', [None, 'Commander', 'LoadGame', 'CarrierBuy'])
def test_real_model_renders_all_tables_and_processes_incremental_update(tk_root, tmp_path, monkeypatch, missing_event):
    events = [record for record in sample_events() if record['event'] != missing_event]
    ctl, journal = build_app(tk_root, tmp_path, monkeypatch, events)
    render_tables(ctl)
    for name in ('jumps', 'finance', 'trade', 'services', 'cmdr', 'misc', 'notes'):
        rows = getattr(ctl.view, 'sheet_' + name).get_sheet_data()
        assert rows[0][0] == 'Test Carrier', name
    assert len(ctl.view.sheet_active_journals.get_sheet_data()) == 1
    append_events(journal, event('CarrierLocation', 1, CarrierID=1, StarSystem='Achenar', BodyID=0))
    ctl._perform_journal_update()
    render_tables(ctl)
    assert 'Achenar' in ctl.view.sheet_jumps.get_sheet_data()[0]
    ctl._perform_journal_update()
    render_tables(ctl)
    assert len(ctl.view.sheet_jumps.get_sheet_data()) == 1
    assert len(ctl.view.sheet_trade.get_sheet_data()) == 1


def test_malformed_json_record_does_not_close_gui_or_lose_next_update(tk_root, tmp_path, monkeypatch):
    ctl, journal = build_app(tk_root, tmp_path, monkeypatch)
    with journal.open('ab') as stream:
        stream.write(b'{"event": "CarrierLocation"\n')
    append_events(journal, event('CarrierLocation', 1, CarrierID=1, StarSystem='Achenar', BodyID=0))
    ctl.update_journals()
    render_tables(ctl)
    assert tk_root.winfo_exists()
    assert 'Achenar' in ctl.view.sheet_jumps.get_sheet_data()[0]
    assert len(ctl.view.sheet_trade.get_sheet_data()) == 1


def test_active_journal_tab_can_be_shown_and_hidden(tk_root):
    view = CarrierView(tk_root)
    for shown in (True, False, True):
        view.checkbox_show_active_journals_var.set(shown)
        view.toggle_active_journals_tab()
        assert view.tab_controller.tab(view.tab_active_journals, 'state') == ('normal' if shown else 'hidden')


def test_main_and_route_save_size_and_position(tk_root, tmp_path, monkeypatch):
    ctl, _ = build_app(tk_root, tmp_path, monkeypatch)
    ctl.settings = module.Settings()
    ctl.route_views = {}
    ctl.route_plotter_views = {}
    ctl._route_import_progress_windows = {}
    monkeypatch.setattr(ctl, 'get_selected_row', Mock(return_value=0))
    monkeypatch.setattr(
        CarrierController, '_on_configure',
        module.debounce(0)(CarrierController._on_configure.__wrapped__),
    )
    tk_root.deiconify()
    ctl.save_window_geometry_on_configure()
    ctl.button_click_open_route()
    tk_root.update()
    route_view = ctl.route_views[1]

    route_view.popup.geometry('960x520+110+130')
    tk_root.update()
    assert module.Settings().get('UI', 'route_window_size') == '960x520+110+130'
    route_view.popup.geometry('+160+180')
    tk_root.update()
    assert module.Settings().get('UI', 'route_window_size') == '960x520+160+180'
    route_view.close()

    ctl.button_click_open_route()
    tk_root.update()
    popup = ctl.route_views[1].popup
    assert popup.geometry() == '960x520+160+180'

    tk_root.geometry('1000x460+50+70')
    tk_root.update()
    tk_root.geometry('+90+100')
    tk_root.update()
    saved = module.Settings()
    assert saved.get('UI', 'window_size') == '1000x460+90+100'
    assert saved.get('UI', 'route_window_size') == '960x520+160+180'


def test_route_checkboxes_update_and_save_waypoint_progress(tk_root, tmp_path, monkeypatch):
    ctl, _ = build_app(tk_root, tmp_path, monkeypatch)
    ctl.settings = module.Settings()
    ctl.route_views = {}
    monkeypatch.setattr(ctl, 'get_selected_row', Mock(return_value=0))
    tk_root.deiconify()
    ctl.button_click_open_route()
    sheet = ctl.route_views[1].sheet_route
    ctl._store_imported_route(1, pd.DataFrame({'System Name': ['Sol', 'Achenar', 'Cubeo', 'Sirius']}))
    tk_root.update()
    route_file = utility.getRoutePath(1)

    def click_waypoint(row):
        canvas = sheet.MT
        y = canvas.row_positions[row] + 5
        canvas.event_generate('<ButtonPress-1>', x=5, y=y)
        canvas.event_generate('<ButtonRelease-1>', x=5, y=y)
        tk_root.update()

    for row, progress, expected in (
        (2, 3, [True, True, True, False]),
        (1, 1, [True, False, False, False]),
    ):
        click_waypoint(row)
        route_info = ctl.model.routes[1]
        assert route_info['progress'] == progress
        assert route_info['route']['Done'].tolist() == expected
        assert [row[0] for row in sheet.get_sheet_data()] == expected
        assert pd.read_csv(route_file)['Done'].tolist() == expected

    warning = Mock()
    monkeypatch.setattr(ctl.view, 'show_message_box_warning', warning)
    monkeypatch.setattr(module, 'write_route_csv', Mock(side_effect=OSError('write interrupted')))
    click_waypoint(3)
    warning.assert_called_once_with('Could not save route progress', 'write interrupted')
    assert ctl.model.routes[1]['progress'] == 1
    assert [row[0] for row in sheet.get_sheet_data()] == [True, False, False, False]
    assert pd.read_csv(route_file)['Done'].tolist() == [True, False, False, False]


@pytest.fixture
def route_plotter(tk_root):
    tk_root.deiconify()
    plotter = RoutePlotterView(
        tk_root, tk_root, 'Test Carrier', 'Sol', 12000, 500,
        on_close=Mock(), on_system_name_changed=Mock(), on_system_selected=Mock(),
        on_plot_route=Mock(),
    )
    tk_root.update()
    return plotter


@pytest.mark.parametrize('field', ['start', 'end'])
def test_route_plotter_tracks_paste_and_preserves_selections_on_cursor_keys(tk_root, route_plotter, field):
    combo = getattr(route_plotter, f'cbox_{field}_system')
    combo.focus_force()
    tk_root.update()
    route_plotter.select_system(field, 'Sirius')
    combo.event_generate('<KeyRelease-Left>')
    route_plotter.on_system_selected.assert_called_once_with(field, 'Sirius')
    route_plotter.on_system_name_changed.assert_not_called()

    # Exercise Tk's paste binding without touching the system clipboard.
    combo.tk.eval('proc ::tk::GetSelection {widget selection} {return Alioth}')
    combo.selection_range(0, 'end')
    combo.event_generate('<<Paste>>')
    assert combo.get() == 'Alioth'
    route_plotter.on_system_name_changed.assert_called_with(field, 'Alioth')


@pytest.mark.parametrize(('capacity', 'expected', 'submit'), [
    ('12000+500', '12500', False),
    ('12000 - 500 + 25', '11525', False),
    ('25 - 50', '-25', False),
    ('12000', '12000', False),
    ('12000 +', '12000 +', False),
    ('12000 * 2', '12000 * 2', False),
    ('12 000 + 500', '12 000 + 500', False),
    ('12000 - 500', '11500', True),
])
def test_route_plotter_calculates_capacity_used(tk_root, route_plotter, capacity, expected, submit):
    entry = route_plotter.entry_capacity_used
    entry.focus_force()
    tk_root.update()
    assert tk_root.focus_get() == entry
    entry.delete(0, 'end')
    entry.insert(0, capacity)
    assert entry.get() == capacity

    if submit:
        route_plotter.set_plot_route_enabled(True)
        route_plotter.button_plot_route.invoke()
        route_plotter.on_plot_route.assert_called_once_with(expected)
    else:
        route_plotter.cbox_end_system.focus_force()
        tk_root.update()
        route_plotter.on_plot_route.assert_not_called()

    assert entry.get() == expected


@pytest.mark.parametrize('cargo_tonnage', [None, 500])
def test_route_plotter_accepts_manual_capacity_when_stats_are_unavailable(tk_root, cargo_tonnage):
    on_plot_route = Mock()
    plotter = RoutePlotterView(
        tk_root, tk_root, 'Test Carrier', 'Sol', None, cargo_tonnage,
        on_close=Mock(), on_system_name_changed=Mock(), on_system_selected=Mock(),
        on_plot_route=on_plot_route,
    )
    assert plotter.entry_capacity_used.get() == ''

    plotter.entry_capacity_used.insert(0, '12000 - 500')
    plotter.set_plot_route_enabled(True)
    plotter.button_plot_route.invoke()

    assert plotter.entry_capacity_used.get() == '11500'
    on_plot_route.assert_called_once_with('11500')


@pytest.mark.parametrize(('clicked_widget', 'focused_widget', 'expected'), [
    ('popup', 'popup', '11500'),
    ('label_capacity_used', 'popup', '11500'),
    ('entry_capacity_used', 'entry_capacity_used', '12000 - 500'),
])
def test_route_plotter_handles_capacity_clicks(tk_root, route_plotter, clicked_widget, focused_widget, expected):
    entry = route_plotter.entry_capacity_used
    entry.focus_force()
    tk_root.update()
    assert tk_root.focus_get() == entry
    entry.delete(0, 'end')
    entry.insert(0, '12000 - 500')

    getattr(route_plotter, clicked_widget).event_generate('<Button-1>', x=1, y=1)
    tk_root.update()

    assert tk_root.focus_get() == getattr(route_plotter, focused_widget)
    assert entry.get() == expected
    route_plotter.on_plot_route.assert_not_called()


@pytest.fixture
def timer_app(tk_root, monkeypatch):
    """Real timer UI and bindings with background work and external I/O isolated."""
    model = Mock(journal_paths=[], dropout=True)
    model.get_data_active_journals.return_value = []
    response = Mock(status_code=200)
    response.json.return_value = []
    monkeypatch.setattr(utility, 'HTTP_SESSION', SimpleNamespace(post=Mock(return_value=response)))
    # These finite UI refreshes do not need the polling rate limiter.
    monkeypatch.setattr(utility, 'getExpectedJumpTimer', utility.getExpectedJumpTimer.__wrapped__)
    for name in ('AuthHandler', 'Observer', 'TimeChecker', 'ThreadPoolExecutor'):
        monkeypatch.setattr(module, name, Mock())
    monkeypatch.setattr(module, 'threading', SimpleNamespace(Thread=Mock()))
    for name in ('load_settings', 'update_journals', 'check_time_skew', 'set_current_version',
                 'redraw_fast', 'redraw_slow', 'load_notes', 'check_app_update',
                 'on_sign_in', 'on_sign_out', 'save_window_geometry_on_configure'):
        monkeypatch.setattr(CarrierController, name, Mock())
    browser = Mock()
    monkeypatch.setattr(module, 'open_new_tab', browser)
    ctl = CarrierController(tk_root, model)
    ctl.redraw_timer_stat()
    return SimpleNamespace(controller=ctl, response=response, browser=browser)


def test_timer_report_link_tracks_average_and_empty_data(timer_app):
    ctl = timer_app.controller
    view = ctl.view
    link = view.label_report_to_fdev
    assert view.label_timer_stat.cget('text') == 'No recent timer reported'
    assert not link.winfo_manager()
    for payload, expected_text, report_text in (
        ([{'avg': 3600, 'cnt': 4, 'trend': 'Climb'}],
         'Average jump timer: 01 h 00 m 00 s based on 4 report(s) from N/A to N/A\nTimers are expected to go up',
         'Report 1hr+ timers to FDev'),
        ([{'avg': 900, 'cnt': 5}],
         'Average jump timer: 00 h 15 m 00 s based on 5 report(s) from N/A to N/A', None),
        ([{'avg': None}], 'No recent timer reported', None),
        ([], 'No recent timer reported', None),
        ([{'avg': 7200, 'cnt': 6}],
         'Average jump timer: 02 h 00 m 00 s based on 6 report(s) from N/A to N/A',
         'Report 1hr+ timers to FDev'),
    ):
        timer_app.response.json.return_value = payload
        ctl.update_timer_stat()
        ctl.redraw_timer_stat()
        assert view.label_timer_stat.cget('text') == expected_text
        assert link.cget('text') == (report_text or '')
        assert link.winfo_manager() == ('pack' if report_text else '')
    timer_app.browser.assert_not_called()
    view.set_font_size('large', 'normal')
    font = tkfont.Font(root=ctl.root, font=ttk.Style(ctl.root).lookup(link.cget('style'), 'font'))
    assert font.actual('underline') == 1
    assert font.actual('size') == font_sizes['large']
    assert str(link.cget('cursor')) == 'hand2'


@pytest.mark.parametrize('activation', ['<Button-1>', '<Return>'])
def test_timer_report_link_opens_fdev_issue(timer_app, activation):
    ctl = timer_app.controller
    timer_app.response.json.return_value = [{'avg': 3600, 'cnt': 4}]
    ctl.update_timer_stat()
    ctl.redraw_timer_stat()
    ctl.root.deiconify()
    ctl.root.update()
    link = ctl.view.label_report_to_fdev
    assert link.winfo_ismapped()
    if activation == '<Return>':
        link.focus_force()
        ctl.root.update()
    link.event_generate(activation)
    ctl.root.update()
    timer_app.browser.assert_called_once_with(url='https://issues.frontierstore.net/issue-detail/72422')


def test_confirmed_timer_history_shows_progress_through_upload(timer_app, monkeypatch):
    ctl = timer_app.controller
    root, view = ctl.root, ctl.view
    root.deiconify()
    view.tab_controller.select(view.tab_options)
    root.update()
    wait_window = root.wait_window

    def confirm(dialog):
        dialog.update_idletasks()
        yes = next(button for button in descendants(dialog, ttk.Button) if button.cget('text') == 'Yes')
        root.after_idle(yes.invoke)
        wait_window(dialog)

    monkeypatch.setattr(root, 'wait_window', confirm)
    result = Mock()
    monkeypatch.setattr(view, 'show_message_box_info', result)
    finish_generation, uploading, finish_upload = Event(), Event(), Event()

    def generate():
        assert finish_generation.wait(5), 'Generation was never released'
        return pd.DataFrame([{'timer': 900}])

    def submit(endpoint, body):
        uploading.set()
        assert finish_upload.wait(5), 'Upload was never released'
        return {'ok': True, 'inserted': len(body), 'skipped': 0}

    def update_until(condition):
        deadline = monotonic() + 3
        while not condition():
            assert monotonic() < deadline, 'Tk did not reach the expected state'
            root.update()
            sleep(0.01)

    monkeypatch.setattr(ctl, 'generate_timer_history', generate)
    ctl.auth_handler.invoke_edge.side_effect = submit
    with ThreadPoolExecutor(max_workers=1) as executor:
        ctl._executioner = executor
        try:
            view.button_report_timer_history.invoke()
            bar, = descendants(root, ttk.Progressbar)
            window = bar.winfo_toplevel()
            assert window.winfo_viewable() and bar.winfo_viewable()
            finish_generation.set()
            assert uploading.wait(3), 'Report did not reach the upload'
            ctl._drain_ui_callbacks()
            assert window.winfo_exists() and bar.winfo_viewable()
            initial_value = bar['value']
            update_until(lambda: bar['value'] != initial_value)
            result.assert_not_called()
        finally:
            finish_generation.set()
            finish_upload.set()
        update_until(lambda: result.called)

    assert not window.winfo_exists()
    result.assert_called_once_with('Success', 'Submitted 1 jump timers, 1 accepted, 0 skipped.')


def test_initial_mixed_accounts_render_separate_carriers(tk_root, tmp_path, monkeypatch):
    events = sample_events() + sample_events(fid='F2', carrier_id=2, name='Second Carrier', callsign='DEF-456')
    ctl, _ = build_app(tk_root, tmp_path, monkeypatch, events)
    render_tables(ctl)
    assert set(row[0] for row in ctl.view.sheet_jumps.get_sheet_data()) == {'Test Carrier', 'Second Carrier'}
    assert len(ctl.view.sheet_trade.get_sheet_data()) == 2
    # Identity is ambiguous in a shared file; the view must not invent an owner.
    assert all(ctl.model.get_cmdr_name(cid) is None for cid in ctl.model.sorted_ids_display())
    assert all(row[1] not in ('Commander F1', 'Commander F2') for row in ctl.view.sheet_cmdr.get_sheet_data())


def test_append_from_second_instance_does_not_duplicate_records_in_gui(tk_root, tmp_path, monkeypatch):
    ctl, journal = build_app(tk_root, tmp_path, monkeypatch)
    append_events(journal, *sample_events(fid='F2', carrier_id=2, name='Second Carrier', callsign='DEF-456'))
    for _ in range(3):
        ctl._perform_journal_update()
        render_tables(ctl)
    assert len(ctl.view.sheet_jumps.get_sheet_data()) == 2
    assert len(ctl.view.sheet_trade.get_sheet_data()) == 2
    assert len(ctl.model.journal_reader.get_items()[4]) == 2


def test_damaged_utf8_is_ignored_without_closing_gui(tk_root, tmp_path, monkeypatch):
    ctl, journal = build_app(tk_root, tmp_path, monkeypatch)
    # A deleted byte in a multibyte name must not prevent later valid records.
    with journal.open('ab') as stream:
        stream.write(b'{"event":"Music","MusicTrack":"caf\xc3"}\n')
    append_events(journal, event('CarrierLocation', 1, CarrierID=1, StarSystem='Achenar', BodyID=0))
    # Record the cancellation route without actually destroying the fixture root.
    error_dialog = Mock(return_value=False)
    monkeypatch.setattr(ctl.view, 'show_message_box_askretrycancel', error_dialog)
    closed = Mock()
    ctl.view.root = SimpleNamespace(after=tk_root.after, destroy=closed)
    ctl.update_journals()
    error_dialog.assert_not_called()
    closed.assert_not_called()
    render_tables(ctl)
    assert 'Achenar' in ctl.view.sheet_jumps.get_sheet_data()[0]


def test_missing_journal_keeps_gui_open_and_recovers_when_file_returns(tk_root, tmp_path, monkeypatch):
    ctl, journal = build_app(tk_root, tmp_path, monkeypatch)
    render_tables(ctl)
    original = journal.read_bytes()
    journal.unlink()
    error_dialog = Mock(return_value=False)
    monkeypatch.setattr(ctl.view, 'show_message_box_askretrycancel', error_dialog)
    closed = Mock()
    ctl.view.root = SimpleNamespace(after=tk_root.after, destroy=closed)
    ctl.update_journals()
    closed.assert_not_called()
    journal.write_bytes(original)
    append_events(journal, event('CarrierLocation', 1, CarrierID=1, StarSystem='Achenar', BodyID=0))
    ctl.update_journals()
    render_tables(ctl)
    assert 'Achenar' in ctl.view.sheet_jumps.get_sheet_data()[0]
