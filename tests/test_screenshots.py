"""Real sample scenes plus the contract guarding screenshot publication."""
import hashlib
import json
import sys
import tkinter as tk

from PIL import Image
import pytest

from screenshot_generation import generate_screenshots as screenshots


def test_naive_and_aware_sample_clocks_both_use_utc():
    assert screenshots.FrozenDateTime.now().astimezone() == screenshots.SNAPSHOT_TIME
    assert screenshots.FrozenDateTime.now(screenshots.timezone.utc) == screenshots.SNAPSHOT_TIME


@pytest.mark.gui
@pytest.mark.integration
def test_sample_journals_render_every_tab_and_trade_dialog_offline(tk_root, tmp_path):
    import controller
    from utility import getCurrentVersion
    with screenshots.screenshot_scene(tk_root, tmp_path) as scene:
        ctl = scene.controller
        assert [ctl.model.get_callsign(cid) for cid in ctl.model.sorted_ids_display()] == [
            'PTN-123', 'NAC-123', 'DEC-OMM',
        ]
        rows = ctl.view.sheet_jumps.get_sheet_data()
        assert rows[1][6] == 'Jumping'
        assert rows[1][7] == 'N16 (Wregoe NA-W b57-4)'
        assert rows[1][8] == 'Star'
        assert rows[1][9] == '0 h 14 m 42 s'
        assert ctl.model.get_rows_pending_decom() == [2]
        assert ctl.view.clock_utc.cget('text') == '05:06:47'
        assert ctl.view.label_version.cget('text') == getCurrentVersion()
        assert ctl.view.label_timer_stat.cget('text') == (
            'Average jump timer: 00 h 15 m 42 s based on 5 report(s) '
            'from an hour ago to 42 seconds ago\nTimers are expected to go up'
        )
        assert len(ctl.view.sheet_finance.get_sheet_data()) == 4  # three carriers + totals
        assert len(ctl.view.sheet_trade.get_sheet_data()) == 2
        assert [row[2:] for row in ctl.view.sheet_cmdr.get_sheet_data()] == [
            ['Quaaybuwan', 'Blair Relay'], ['Terminus', 'N.A.C. Carrier'], ['HIP 78825', 'Nebuchadnezzar'],
        ]
        assert ctl.view.sheet_misc.get_sheet_data()[0][-1] == '22 hours ago'
        assert 'Blair Relay' in ctl.view.sheet_notes.get_sheet_data()[0][-1]
        assert all(row[-1].startswith('C:\\Users\\Skywalker\\Saved Games\\Frontier Developments\\Elite Dangerous\\')
                   for row in ctl.view.sheet_active_journals.get_sheet_data())
        assert str(ctl.view.checkbox_enable_timer_reporting.cget('state')) == 'disabled'
        for tab in screenshots.TAB_IMAGES:
            width = screenshots.WINDOW_WIDTH
            height = screenshots.OPTIONS_HEIGHT if tab == 'options' else screenshots.WINDOW_HEIGHT
            if sys.platform != 'win32':
                # Font substitution on Linux is intentionally not a Windows
                # pixel-size contract; still verify that all content renders.
                if tab == 'options':
                    content = ctl.view.tab_options.scrollable_frame
                    width = max(width, content.winfo_reqwidth() + 40)
                    height = max(height, content.winfo_reqheight() + 100)
                else:
                    sheet = getattr(ctl.view, 'sheet_' + tab)
                    width = max(width, sum(sheet.get_column_widths()) + sheet.RI.winfo_reqwidth() + 40)
            tk_root.geometry(f"{width}x{height}")
            ctl.view.tab_controller.select(getattr(ctl.view, 'tab_' + tab))
            if tab == 'notes':
                tk_root.after_idle(ctl.view.resize_note_column)
            scene.settle()
            screenshots.verify_visible_content(scene, tab)

        # Exercise the actual auto-population path, not a second dialog mock.
        original = controller.TradePostView
        dialogs = []
        from unittest.mock import patch
        def remember_dialog(*args, **kwargs):
            dialog = original(*args, **kwargs)
            dialogs.append(dialog)
            return dialog
        with patch.object(controller, 'TradePostView', remember_dialog):
            ctl.handle_post_trade_logic(0, ctl.model.sorted_ids_display(), ctl.view.sheet_jumps)
        scene.settle()
        assert len(dialogs) == 1
        dialog = dialogs[0]
        assert dialog.cbox_stations.get() == 'Blair Relay'
        assert dialog.cbox_pad_size.get() == 'M'
        assert dialog.cbox_profit.get() == '14'
        assert dialog.label_price.cget('text') == 'Station price 26,645 cr'
        assert dialog.label_stock.cget('text') == 'Demand 24,070 units'
        dialog.popup.destroy()


@pytest.mark.gui
def test_scene_rejects_even_swallowed_external_operations(tk_root, tmp_path):
    with pytest.raises(RuntimeError, match='unexpected external operation was attempted'):
        with screenshots.screenshot_scene(tk_root, tmp_path):
            import requests
            try:
                requests.get('https://example.invalid')
            except RuntimeError:
                pass


@pytest.fixture
def current_version():
    return (screenshots.ROOT / 'VERSION').read_text(encoding='utf-8').strip()


@pytest.fixture
def capture_directory(tmp_path, current_version):
    """Small text-like patterns exercise PNG validation without a desktop."""
    manifest = {
        'platform': 'win32', 'snapshot_time': screenshots.SNAPSHOT_TIME.isoformat(),
        'version': current_version, 'source_commit': 'a' * 40, 'images': {},
    }
    for name in screenshots.IMAGE_NAMES:
        size = (950, 130) if name == 'ss_trade_post.png' else (1082, 632 if name == 'ss_options.png' else 452)
        image = Image.new('RGB', size, (28, 28, 30))
        for shade in range(50):
            image.putpixel((shade + 30, 60 if name == 'ss_trade_post.png' else 130),
                           (150 + shade, 150 + shade, 150 + shade))
        target = tmp_path / name
        image.save(target)
        manifest['images'][name] = {'size': list(size), 'sha256': hashlib.sha256(target.read_bytes()).hexdigest()}
    (tmp_path / 'capture.json').write_text(json.dumps(manifest), encoding='utf-8')
    return tmp_path


def test_complete_artifact_validates_without_importing_application(capture_directory, current_version):
    manifest = screenshots.validate_output(capture_directory, current_version, 'a' * 40)
    assert len(manifest['images']) == 10


@pytest.mark.parametrize('damage, error', [
    ('missing', 'exactly the ten'), ('extra', 'exactly the ten'),
    ('corrupt', 'identify image'), ('blank', 'blank or incomplete'),
    ('frame_only', 'blank or incomplete'),
    ('size', 'unexpected capture dimensions'), ('checksum', 'checksum'),
    ('manifest_size', 'dimensions do not match'),
    ('version', 'version does not match'), ('commit', 'source commit does not match'),
])
def test_invalid_capture_cannot_be_published(capture_directory, current_version, damage, error):
    image = capture_directory / 'ss_jump.png'
    manifest_file = capture_directory / 'capture.json'
    manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
    if damage == 'missing':
        image.unlink()
    elif damage == 'extra':
        (capture_directory / 'other.png').write_bytes(image.read_bytes())
    elif damage == 'corrupt':
        image.write_bytes(b'not a PNG')
    elif damage == 'blank':
        Image.new('RGB', (1082, 452)).save(image)
    elif damage == 'frame_only':
        frame = Image.new('RGB', (1082, 452), (28, 28, 30))
        for shade in range(50):
            frame.putpixel((shade + 30, 10), (150 + shade, 150 + shade, 150 + shade))
        frame.save(image)
    elif damage == 'size':
        Image.new('RGB', (100, 100)).save(image)
    elif damage == 'checksum':
        manifest['images']['ss_jump.png']['sha256'] = 'wrong'
    elif damage == 'manifest_size':
        manifest['images']['ss_jump.png']['size'] = [1082, 999]
    elif damage == 'version':
        manifest['version'] = f'{current_version}-mismatch'
    elif damage == 'commit':
        manifest['source_commit'] = 'b' * 40
    manifest_file.write_text(json.dumps(manifest), encoding='utf-8')
    with pytest.raises((ValueError, OSError), match=error):
        screenshots.validate_output(capture_directory, current_version, 'a' * 40)


@pytest.mark.gui
@pytest.mark.skipif(sys.platform != 'win32', reason='Native Windows capture')
def test_native_capture_is_repeatable_and_includes_frame(tk_root, tmp_path):
    # Reproduce the width limit of the small Windows CI desktop.
    tk_root.maxsize(1028, 768)
    with screenshots.screenshot_scene(tk_root, tmp_path) as scene:
        scene.settle()
        assert tk_root.winfo_width() == screenshots.WINDOW_WIDTH
        first = screenshots.capture_window(tk_root)
        second = screenshots.capture_window(tk_root)
        screenshots.validate_image(first, 'ss_jump.png')
        assert first.height > tk_root.winfo_height()
        assert first.tobytes() == second.tobytes()


@pytest.mark.gui
@pytest.mark.skipif(sys.platform != 'win32', reason='Native Windows capture')
def test_capture_failure_removes_old_success_manifest_and_keeps_diagnostics(tmp_path, monkeypatch):
    output_dir = tmp_path / 'output'
    output_dir.mkdir()
    (output_dir / 'capture.json').write_text('{}', encoding='utf-8')
    def fail_capture(window):
        raise RuntimeError('Simulated native capture failure')
    monkeypatch.setattr(screenshots, 'capture_window', fail_capture)
    with pytest.raises(RuntimeError, match='Simulated native capture failure'):
        screenshots.generate(output_dir)
    assert not (output_dir / 'capture.json').exists()
    assert 'Simulated native capture failure' in json.loads(
        (output_dir / 'diagnostics.json').read_text(encoding='utf-8'),
    )['error']
    assert tk._default_root is None
