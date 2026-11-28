"""Render the README examples offline; native Windows frames are captured in CI.

Run with: python screenshot_generation/generate_screenshots.py --output-dir .cache/screenshots
Validation alone needs only Pillow, not the application or a desktop.
"""

from argparse import ArgumentParser
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import locale
import os
from pathlib import Path, PureWindowsPath
import platform
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SNAPSHOT_TIME = datetime(2025, 10, 3, 5, 6, 47, tzinfo=timezone.utc)
WINDOW_WIDTH = 1080
WINDOW_HEIGHT = 420
OPTIONS_HEIGHT = 600
TAB_IMAGES = {
    "jumps": "ss_jump.png",
    "trade": "ss_trade.png",
    "finance": "ss_finance.png",
    "services": "ss_services.png",
    "cmdr": "ss_cmdr.png",
    "misc": "ss_miscellaneous.png",
    "notes": "ss_notes.png",
    "active_journals": "ss_active_journals.png",
    "options": "ss_options.png",
}
IMAGE_NAMES = (*TAB_IMAGES.values(), "ss_trade_post.png")


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        value = cls.fromtimestamp(SNAPSHOT_TIME.timestamp(), timezone.utc)
        return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)

    def astimezone(self, tz=None):
        # These examples use UTC even on a developer's computer in another zone.
        value = self if self.tzinfo is not None else self.replace(tzinfo=timezone.utc)
        return datetime.astimezone(value, timezone.utc if tz is None else tz)


@dataclass
class ScreenshotScene:
    controller: object
    callback_errors: list

    def settle(self):
        """Allow tksheet's 100 ms resize debounce to run, with a finite Tk loop."""
        root = self.controller.root
        root.update_idletasks()
        root.after(250, root.quit)
        root.mainloop()
        root.update_idletasks()
        if self.callback_errors:
            raise RuntimeError(f"Unhandled Tk callback errors: {self.callback_errors!r}")


@contextmanager
def screenshot_scene(root, work_dir):
    """Build the same finite real-controller/model/view scene as the GUI tests."""
    # Direct invocation from screenshot_generation/ must also find the repository's modules.
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {
            "PYSTRAY_BACKEND": "dummy", "PYTHON_DOTENV_DISABLED": "1",
        }))
        stack.enter_context(patch("dotenv.load_dotenv", return_value=False))
        import controller
        import model
        import settings
        import sv_ttk
        import utility
        import view
        from humanize import naturaltime
        import httpx
        import keyring
        import pyperclip
        import requests
        import socket
        import webbrowser

        unexpected_operations = []

        def unexpected(*args, **kwargs):
            unexpected_operations.append(True)
            raise RuntimeError("Unexpected external operation or dialog during screenshot capture")

        # A future rendering change must not silently start a service or swallow
        # a network error and publish an error-state screenshot instead.
        for obj, names in (
            (socket.socket, ("connect", "connect_ex")),
            (socket, ("create_connection", "getaddrinfo")),
            (requests.sessions.Session, ("request",)),
            (httpx.Client, ("send",)), (httpx.AsyncClient, ("send",)),
            (keyring, ("get_password", "set_password", "delete_password")),
            (pyperclip, ("copy", "paste")),
            (webbrowser, ("open", "open_new_tab")),
            (controller, ("playsound", "open_new_tab", "open_file", "AuthHandler")),
            (controller.Observer, ("start",)), (controller.Icon, ("run",)),
        ):
            for name in names:
                stack.enter_context(patch.object(obj, name, unexpected))
        for name in vars(view.CarrierView):
            if name.startswith("show_"):
                stack.enter_context(patch.object(view.CarrierView, name, unexpected))

        market = json.loads((FIXTURES / "market.json").read_text(encoding="utf-8"))
        stack.enter_context(patch.object(controller, "getStations", return_value=(
            market["stations"], market["pad_sizes"], market["market_ids"], market["updated"],
        )))
        stack.enter_context(patch.object(view, "getStockPrice", return_value=(
            market["stock"], market["price"],
        )))
        timer_stats = (FIXTURES / "timer_stats.json").read_bytes()

        def sample_timer_stats(url, *args, **kwargs):
            if url != f"{utility.SUPABASE_URL}/rest/v1/rpc/jump_timer_stats_cached_v2":
                return unexpected(url, *args, **kwargs)
            response = requests.Response()
            response.status_code = 200
            response._content = timer_stats
            response.url = url
            return response

        stack.enter_context(patch.object(utility.HTTP_SESSION, "post", sample_timer_stats))
        # One finite refresh exercises the real response parser without consuming
        # the application's polling limiter or making a network request.
        stack.enter_context(patch.object(utility, "getExpectedJumpTimer", utility.getExpectedJumpTimer.__wrapped__))
        stack.enter_context(patch.object(model, "datetime", FrozenDateTime))
        for module in (model, utility):
            stack.enter_context(patch.object(module, "naturaltime", lambda value: naturaltime(
                value, when=SNAPSHOT_TIME,
            )))
        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        stack.enter_context(patch.object(settings, "getConfigSettingsPath", return_value=str(
            work_dir / "config.json",
        )))
        stack.enter_context(patch.object(controller, "getNotesPath", return_value=str(
            work_dir / "notes.csv",
        )))
        shutil.copyfile(FIXTURES / "notes.csv", work_dir / "notes.csv")
        previous_locale = locale.setlocale(locale.LC_ALL)
        stack.callback(locale.setlocale, locale.LC_ALL, previous_locale)
        carrier_model = model.CarrierModel([str(FIXTURES / "journals")])
        # CarrierModel sets the host locale in its constructor; use a fixed one
        # before formatting any tables (including dates from the journals).
        locale.setlocale(locale.LC_ALL, "C")
        sv_ttk.use_dark_theme(root=root)
        root.tk.call("tk", "scaling", 96 / 72)
        root.title("Elite Dangerous Carrier Manager")
        if sys.platform == "win32":
            # Tk defaults to a screen-dependent maximum on Windows. PrintWindow
            # can render the full capture window even when it extends offscreen.
            root.maxsize(WINDOW_WIDTH, OPTIONS_HEIGHT)
        root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}+40+40")
        from PIL import ImageTk
        photo = Image.open(ROOT / "images" / "EDCM.png")
        icons = [ImageTk.PhotoImage(photo.resize((size, size)), master=root) for size in (16, 32, 48)]
        root.iconphoto(True, *icons)
        from popups import apply_theme_to_titlebar
        apply_theme_to_titlebar(root)

        ctl = controller.CarrierController.__new__(controller.CarrierController)
        ctl.root = root
        ctl.model = carrier_model
        ctl.view = view.CarrierView(root)
        ctl.settings = settings.Settings()
        ctl.view.set_font_size(ctl.settings.get("font_size", "UI"), ctl.settings.get("font_size", "table"))
        ctl.view.checkbox_show_active_journals_var.set(True)
        ctl.view.checkbox_filter_ghost_buys_var.set(False)
        ctl.view.checkbox_minimize_to_tray_var.set(False)
        ctl.view.checkbox_enable_timer_reporting_var.set(ctl.settings.get("timer_reporting", "enabled"))
        ctl.on_sign_out(show_message=False)
        ctl.set_current_version()
        ctl.update_time(SNAPSHOT_TIME)
        ctl.update_timer_stat()
        ctl.redraw_timer_stat()
        ctl.update_tables_fast(SNAPSHOT_TIME)
        ctl.update_tables_slow(SNAPSHOT_TIME)
        ctl.load_notes()
        active_journals = ctl.model.get_data_active_journals()
        if len(active_journals) != 3 or not all(Path(record.journal_file).is_relative_to(ROOT)
                                              for record in active_journals):
            raise RuntimeError("Screenshot fixtures must contain three active sample journals")
        sample_directory = PureWindowsPath(json.loads(
            (FIXTURES / "scene.json").read_text(encoding="utf-8"),
        )["journal_directory"])
        # Read only repository fixtures; display the same fictional Windows
        # installation on developer machines and both CI test platforms.
        active_journals = [record._replace(journal_file=str(sample_directory / Path(record.journal_file).name))
                           for record in active_journals]
        ctl.view.update_table_active_journals(active_journals)
        errors = []
        previous_callback = root.report_callback_exception
        root.report_callback_exception = lambda kind, value, tb: errors.append(value)
        stack.callback(setattr, root, "report_callback_exception", previous_callback)
        root.deiconify()
        root.lift()
        root.focus_force()
        scene = ScreenshotScene(ctl, errors)
        scene.settle()
        yield scene
        if unexpected_operations:
            raise RuntimeError("An unexpected external operation was attempted during rendering")


def capture_window(window):
    """Capture a native Windows window, including its title bar, without the desktop.

    PrintWindow asks Tk to paint the window into a bitmap. Unlike a desktop crop,
    other windows and the runner's screen resolution cannot obscure its contents.
    Pillow decodes that bitmap and writes the PNGs.
    """
    if sys.platform != "win32":
        raise RuntimeError("README screenshot capture requires Windows; GUI scene tests run on either OS")
    import ctypes
    from ctypes import wintypes

    class BitmapInfoHeader(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG),
                    ("planes", wintypes.WORD), ("bit_count", wintypes.WORD),
                    ("compression", wintypes.DWORD), ("image_size", wintypes.DWORD),
                    ("x_pels", wintypes.LONG), ("y_pels", wintypes.LONG),
                    ("colors_used", wintypes.DWORD), ("colors_important", wintypes.DWORD)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    for dll, name, result, arguments in (
        (user32, "GetAncestor", wintypes.HWND, [wintypes.HWND, wintypes.UINT]),
        (user32, "GetWindowRect", wintypes.BOOL, [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]),
        (user32, "GetWindowDC", wintypes.HDC, [wintypes.HWND]),
        (user32, "ReleaseDC", ctypes.c_int, [wintypes.HWND, wintypes.HDC]),
        (user32, "PrintWindow", wintypes.BOOL, [wintypes.HWND, wintypes.HDC, wintypes.UINT]),
        (gdi32, "CreateCompatibleDC", wintypes.HDC, [wintypes.HDC]),
        (gdi32, "CreateCompatibleBitmap", wintypes.HBITMAP, [wintypes.HDC, ctypes.c_int, ctypes.c_int]),
        (gdi32, "SelectObject", wintypes.HANDLE, [wintypes.HDC, wintypes.HANDLE]),
        (gdi32, "GetDIBits", ctypes.c_int, [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT,
                                          wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]),
        (gdi32, "DeleteObject", wintypes.BOOL, [wintypes.HANDLE]),
        (gdi32, "DeleteDC", wintypes.BOOL, [wintypes.HDC]),
    ):
        func = getattr(dll, name)
        func.restype, func.argtypes = result, arguments

    handle = user32.GetAncestor(window.winfo_id(), 2)  # GA_ROOT: Tk's decorated wrapper
    bounds = wintypes.RECT()
    if not handle or not user32.GetWindowRect(handle, ctypes.byref(bounds)):
        raise ctypes.WinError(ctypes.get_last_error())
    width, height = bounds.right - bounds.left, bounds.bottom - bounds.top
    dc = user32.GetWindowDC(handle)
    memory_dc = gdi32.CreateCompatibleDC(dc)
    bitmap = gdi32.CreateCompatibleBitmap(dc, width, height)
    previous = None
    try:
        if not dc or not memory_dc or not bitmap:
            raise ctypes.WinError(ctypes.get_last_error())
        previous = gdi32.SelectObject(memory_dc, bitmap)
        if not previous or not user32.PrintWindow(handle, memory_dc, 2):  # PW_RENDERFULLCONTENT
            raise RuntimeError("Windows could not render the screenshot; inspect the CI capture diagnostics")
        gdi32.SelectObject(memory_dc, previous)
        previous = None
        header = BitmapInfoHeader(size=ctypes.sizeof(BitmapInfoHeader), width=width, height=-height,
                                  planes=1, bit_count=32, image_size=width * height * 4)
        pixels = ctypes.create_string_buffer(header.image_size)
        if gdi32.GetDIBits(memory_dc, bitmap, 0, height, pixels, ctypes.byref(header), 0) != height:
            raise ctypes.WinError(ctypes.get_last_error())
        screenshot = Image.frombytes("RGB", (width, height), pixels.raw, "raw", "BGRX")
        # GetWindowRect includes invisible resize margins. DWM supplies the
        # actual frame bounds; older Windows versions can use the entire bitmap.
        visible = wintypes.RECT()
        dwm = ctypes.WinDLL("dwmapi")
        dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        dwm.DwmGetWindowAttribute.restype = wintypes.LONG
        if dwm.DwmGetWindowAttribute(handle, 9, ctypes.byref(visible), ctypes.sizeof(visible)) == 0:
            crop = (visible.left - bounds.left, visible.top - bounds.top,
                    visible.right - bounds.left, visible.bottom - bounds.top)
            if 0 <= crop[0] < crop[2] <= width and 0 <= crop[1] < crop[3] <= height:
                screenshot = screenshot.crop(crop)
        return screenshot
    finally:
        if previous:
            gdi32.SelectObject(memory_dc, previous)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if memory_dc:
            gdi32.DeleteDC(memory_dc)
        if dc:
            user32.ReleaseDC(handle, dc)


def validate_image(image, name):
    if image.format not in (None, "PNG") or image.mode != "RGB":
        raise ValueError(f"{name}: expected an RGB PNG")
    width, height = image.size
    if name == "ss_trade_post.png":
        valid_size = 700 <= width <= 1200 and 80 <= height <= 240
    else:
        client_height = OPTIONS_HEIGHT if name == "ss_options.png" else WINDOW_HEIGHT
        valid_size = WINDOW_WIDTH <= width <= WINDOW_WIDTH + 40 and client_height <= height <= client_height + 100
    if not valid_size:
        raise ValueError(f"{name}: unexpected capture dimensions {image.size}")
    # Text, backgrounds and the theme must all be present, even if PrintWindow
    # reports success on a runner whose desktop cannot paint real widgets.
    if name == "ss_trade_post.png":
        content_bounds = (10, 34, width - 10, min(height - 10, 110))
    elif name == "ss_options.png":
        content_bounds = (20, 100, width - 20, 500)
    else:
        content_bounds = (20, 110, width - 20, 220)
    # Check the client content, not the title-bar icon and window buttons: a
    # painted OS frame around a blank Tk canvas must also fail validation.
    colors = image.crop(content_bounds).getcolors(maxcolors=16)
    if colors is not None:
        raise ValueError(f"{name}: capture appears blank or incomplete")


def validate_output(output_dir, expected_version=None, expected_commit=None):
    output_dir = Path(output_dir)
    manifest = json.loads((output_dir / "capture.json").read_text(encoding="utf-8"))
    if manifest["platform"] != "win32" or manifest["snapshot_time"] != SNAPSHOT_TIME.isoformat():
        raise ValueError("Screenshot manifest has an unexpected platform or sample clock")
    if expected_version and manifest["version"] != expected_version:
        raise ValueError("Screenshot version does not match the released tag")
    if expected_commit and manifest["source_commit"] != expected_commit:
        raise ValueError("Screenshot source commit does not match the release event")
    if set(manifest["images"]) != set(IMAGE_NAMES):
        raise ValueError("Screenshot manifest does not contain exactly the ten README images")
    if {file.name for file in output_dir.glob("*.png")} != set(IMAGE_NAMES):
        raise ValueError("Screenshot directory does not contain exactly the ten README images")
    for name in IMAGE_NAMES:
        file = output_dir / name
        with Image.open(file) as image:
            image.load()
            validate_image(image, name)
            if list(image.size) != manifest["images"][name]["size"]:
                raise ValueError(f"{name}: dimensions do not match the manifest")
        if hashlib.sha256(file.read_bytes()).hexdigest() != manifest["images"][name]["sha256"]:
            raise ValueError(f"{name}: checksum does not match the manifest")
    return manifest


def verify_visible_content(scene, tab):
    """Reject clipped example content before writing an otherwise valid PNG."""
    view = scene.controller.view
    if tab == "options":
        content = view.tab_options.scrollable_frame
        canvas = view.tab_options.canvas
        required_width, required_height = content.winfo_reqwidth(), content.winfo_reqheight()
        available_width, available_height = canvas.winfo_width(), canvas.winfo_height()
        if required_width > available_width or required_height > available_height:
            raise RuntimeError(
                f"Options screenshot would clip controls: {required_width}x{required_height} required, "
                f"{available_width}x{available_height} available"
            )
    else:
        sheet = getattr(view, "sheet_" + tab)
        if not sheet.get_sheet_data():
            raise RuntimeError(f"{tab}: no sample rows rendered")
        if sum(sheet.get_column_widths()) > sheet.winfo_width() - sheet.RI.winfo_width():
            raise RuntimeError(f"{tab}: screenshot would clip table columns")


def generate(output_dir, expected_version=None):
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    # A previous successful manifest must not survive a failed rerun.
    (output_dir / "capture.json").unlink(missing_ok=True)
    diagnostics = {"platform": sys.platform, "python": platform.python_version(),
                   "os": platform.platform(), "runner_image": os.getenv("ImageVersion"),
                   "snapshot_time": SNAPSHOT_TIME.isoformat(), "images": {}}
    root = None
    try:
        if sys.platform != "win32":
            raise RuntimeError("Generating Windows README screenshots requires Windows")
        import ctypes
        # Apply DPI awareness only to this process, before creating any widgets.
        ctypes.windll.user32.SetProcessDPIAware()
        import tkinter as tk
        root = tk.Tk()
        diagnostics["tk"] = str(root.tk.call("info", "patchlevel"))
        diagnostics["screen"] = [root.winfo_screenwidth(), root.winfo_screenheight()]
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        if expected_version and version != expected_version:
            raise ValueError(f"VERSION {version!r} does not match release tag {expected_version!r}")
        diagnostics["version"] = version
        commit = subprocess.run(["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "HEAD"],
                                cwd=ROOT, capture_output=True, text=True)
        diagnostics["source_commit"] = commit.stdout.strip() if commit.returncode == 0 else None
        with TemporaryDirectory(prefix="edcm-screenshots-") as work_dir, screenshot_scene(root, work_dir) as scene:
            for tab, name in TAB_IMAGES.items():
                height = OPTIONS_HEIGHT if tab == "options" else WINDOW_HEIGHT
                root.geometry(f"{WINDOW_WIDTH}x{height}+40+40")
                scene.controller.view.tab_controller.select(getattr(scene.controller.view, "tab_" + tab))
                if tab == "notes":
                    root.after_idle(scene.controller.view.resize_note_column)
                scene.settle()
                verify_visible_content(scene, tab)
                save_capture(root, name, output_dir, diagnostics)
            # Open the real auto-populated trade dialog using the sample sell
            # order. Its station and market boundaries are supplied above.
            ctl = scene.controller
            ctl.view.tab_controller.select(ctl.view.tab_jumps)
            root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}+40+40")
            ctl.handle_post_trade_logic(0, ctl.model.sorted_ids_display(), ctl.view.sheet_jumps)
            dialogs = [child for child in root.winfo_children() if isinstance(child, tk.Toplevel)]
            if len(dialogs) != 1:
                raise RuntimeError(f"Expected one trade-post dialog, found {len(dialogs)}")
            scene.settle()
            save_capture(dialogs[0], "ss_trade_post.png", output_dir, diagnostics)
        (output_dir / "capture.json").write_text(json.dumps(diagnostics, indent=2) + "\n", encoding="utf-8")
        validate_output(output_dir, expected_version)
    except Exception:
        diagnostics["error"] = traceback.format_exc()
        raise
    finally:
        (output_dir / "diagnostics.json").write_text(json.dumps(diagnostics, indent=2) + "\n", encoding="utf-8")
        if root is not None:
            for callback in root.tk.splitlist(root.tk.call("after", "info")):
                root.tk.call("after", "cancel", callback)
            root.destroy()
    return diagnostics


def save_capture(window, name, output_dir, diagnostics):
    image = capture_window(window)
    validate_image(image, name)
    file = output_dir / name
    image.save(file, format="PNG")
    diagnostics["images"][name] = {"size": list(image.size),
                                   "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}
    print(f"Captured {name}: {image.width}x{image.height}")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--expected-version", help="Require VERSION and captures to match this release tag")
    parser.add_argument("--expected-commit", help="Require the capture manifest to match this release commit")
    parser.add_argument("--validate-only", action="store_true", help="Validate an existing capture without opening Tk")
    args = parser.parse_args()
    if args.expected_commit and not args.validate_only:
        parser.error("--expected-commit is only supported with --validate-only")
    if args.validate_only:
        manifest = validate_output(args.output_dir, args.expected_version, args.expected_commit)
        print(f"Validated {len(manifest['images'])} screenshots for {manifest['version']}")
    else:
        generate(args.output_dir, args.expected_version)


if __name__ == "__main__":
    main()
