from __future__ import annotations
import re
import tkinter as tk
from tkinter import ttk
from tksheet import Sheet
from typing import Literal, NamedTuple, Callable, TYPE_CHECKING
import tkinter.font as tkfont
if TYPE_CHECKING:
    import pandas as pd
    from tksheet import EventDataDict
from popups import show_message_box_info, show_message_box_warning, show_message_box_info_no_topmost, show_non_blocking_info, show_message_box_askyesno, show_message_box_askretrycancel, show_indeterminate_progress_bar, center_window_relative_to_parent, apply_theme_to_titlebar, show_message_box_info_checkbox, show_message_box_warning_checkbox, show_dropdown_popup
from idlelib.tooltip import Hovertip
from config import WINDOW_SIZE_TIMER, font_sizes, TOOLTIP_HOVER_DELAY, TOOLTIP_BACKGROUND, TOOLTIP_FOREGROUND, WINDOW_SIZE
from station_parser import getStockPrice

COMBOBOX_LIST_FOCUS_DELAY_MS = 25

class MenuOption(NamedTuple):
        label: str
        func: Callable[..., None]
        table_menu: bool = True
        index_menu: bool = False
        header_menu: bool = False
        empty_space_menu: bool = False

class CarrierView:
    def __init__(self, root: tk.Tk, window_size:str|None=None, menu_options:dict[str, list[MenuOption]]|None=None):
        self.root = root
        self.menu_options = menu_options
        self._column_resize_snapshots: dict[int, tuple[tuple[int, tuple[str, ...]], ...]] = {}

        style = ttk.Style(self.root)
        # Removing the focus border around tabs
        style.layout("Tab",
                    [('Notebook.tab', {'sticky': 'nswe', 'children':
                        [('Notebook.padding', {'side': 'top', 'sticky': 'nswe', 'children':
                            #[('Notebook.focus', {'side': 'top', 'sticky': 'nswe', 'children':
                                [('Notebook.label', {'side': 'top', 'sticky': ''})],
                            #})],
                        })],
                    })]
                    )

        self.sheet_colors = {
            'table_bg':    '#1c1c1e',  # main window surface
            'header_bg':   "#202021",  # secondary surface
            'header_fg':   '#f3f3f5',  # light text
            'index_bg':    '#202021',  # secondary surface
            'index_fg':    "#C2C2C4",  # dim light text
            'top_left_bg':  '#202021',  # secondary surface
            'cell_bg':     '#1c1c1e',  # main window surface
            'cell_fg':     '#f3f3f5',  # light text
            'selected_bg': '#0a84ff',  # Fluent accent blue
            'selected_fg': '#ffffff',  # white text on selection
        }
        if window_size is not None:
            self.root.geometry(window_size)

        style = ttk.Style()
        style.element_create('Danger.TButton', 'from', 'sun-valley-dark', 'Button.TButton')
        style.layout('Danger.TButton', style.layout('Button.TButton'))
        style.configure('Danger.TButton', foreground='red')

        # TopBar
        self.top_bar = ttk.Frame(self.root)
        self.top_bar.pack(side='top', fill='x')
        
        # Clock
        self.clock_utc = ttk.Label(self.top_bar, width=8)
        self.clock_utc.pack(side='right', anchor='ne')

        # Version
        self.label_version = ttk.Label(self.top_bar)
        self.label_version.pack(side='left', anchor='nw', padx=10)

        self.timer_stat_frame = ttk.Frame(self.top_bar)
        self.timer_stat_frame.pack(anchor='n', padx=10)
        self.label_timer_stat = ttk.Label(self.timer_stat_frame, justify='center')
        self.label_timer_stat.pack(anchor='n')
        style.configure('ReportLink.TLabel', foreground='#58a6ff', font=('Calibri', font_sizes['normal'], 'underline'))
        self.label_report_to_fdev = ttk.Label(self.timer_stat_frame, style='ReportLink.TLabel', cursor='hand2', takefocus=True)

        self.tab_controller = ttk.Notebook(root)
        self.tab_jumps = ttk.Frame(self.tab_controller)
        self.tab_finance = ttk.Frame(self.tab_controller)
        self.tab_trade = ttk.Frame(self.tab_controller)
        self.tab_services = ttk.Frame(self.tab_controller)
        self.tab_cmdr = ttk.Frame(self.tab_controller)
        self.tab_misc = ttk.Frame(self.tab_controller)
        self.tab_notes = ttk.Frame(self.tab_controller)
        self.tab_options = ScrollableFrame(self.tab_controller)
        self.tab_active_journals = ttk.Frame(self.tab_controller)

        self.tab_controller.add(self.tab_jumps, text='Jumps')
        self.tab_controller.add(self.tab_trade, text='Trade')
        self.tab_controller.add(self.tab_finance, text='Finance')
        self.tab_controller.add(self.tab_services, text='Services')
        self.tab_controller.add(self.tab_cmdr, text='CMDR')
        self.tab_controller.add(self.tab_misc, text='Misc')
        self.tab_controller.add(self.tab_notes, text='Notes')
        self.tab_controller.add(self.tab_active_journals, text='Active Journals', state='hidden')
        self.tab_controller.add(self.tab_options, text='Options')

        # Make the grid expand when the window is resized
        def configure_tab_grid(tab):
            tab.rowconfigure(0, pad=1, weight=1)
            tab.columnconfigure(0, pad=1, weight=1)

        for tab in [self.tab_jumps, self.tab_trade, self.tab_finance, self.tab_services, self.tab_cmdr, self.tab_misc, self.tab_notes, self.tab_active_journals]:
            configure_tab_grid(tab)

        self.tab_controller.pack(expand=True, fill='both')

        # Initialize the tksheet.Sheet widget
        self.sheet_jumps = Sheet(self.tab_jumps, name='sheet_jumps', empty_vertical=0, empty_horizontal=0)

        # Set column headers
        self.sheet_jumps.headers([
            'Carrier Name', 'Carrier ID', 'Fuel', 'Route', 'Current System', 'Body',
            'Status', 'Destination System', 'Body', 'Timer', 'Plot Timer',
        ])

        self.configure_sheet(self.sheet_jumps)
        
        # self.timer_stat_bar = ttk.Frame(self.tab_jumps)
        # self.timer_stat_bar.grid(row=1, column=0, columnspan=3, sticky='ew')
        # self.label_timer_stat = ttk.Label(self.timer_stat_bar, text=f'No timer data available', justify='center')
        # self.label_timer_stat.pack(side='bottom', padx=5, pady=5)

        self.bottom_bar = ttk.Frame(self.tab_jumps)
        self.bottom_bar.grid(row=2, column=0, columnspan=3, sticky='ew')
        self.tab_jumps.grid_rowconfigure(1, weight=0)
        # Buttons
        # Post trade
        self.button_post_trade = ttk.Button(self.bottom_bar, text='Post Trade')
        # self.button_post_trade.grid(row=0, column=0, sticky='sw')
        self.button_post_trade.pack(side='left')
        # Hammertime
        self.button_get_hammer = ttk.Button(self.bottom_bar, text='Get Hammer Time')
        # self.button_get_hammer.grid(row=0, column=1, sticky='s')
        self.button_get_hammer.pack(side='left')
        # Manual timer
        self.button_manual_timer = ttk.Button(self.bottom_bar, text='Enter Plot Timer')
        self.button_manual_timer.pack(side='left')
        # Clear timer
        self.button_clear_timer = ttk.Button(self.bottom_bar, text='Clear Timer')
        self.button_clear_timer.pack(side='left')
        # Departure notice
        self.button_post_departure = ttk.Button(self.bottom_bar, text='Post Departure')
        self.button_post_departure.pack(side='left')
        # Route
        self.button_open_route = ttk.Button(self.bottom_bar, text='Manage Route')
        self.button_open_route.pack(side='left')

        # Trade tab
        self.sheet_trade = Sheet(self.tab_trade, name='sheet_trade', empty_vertical=0, empty_horizontal=0)

        # Set column headers
        self.sheet_trade.headers([
            'Carrier Name', 'Trade Type', 'Amount', 'Commodity', 'Price', 'Time Set (local)'
        ])
        self.sheet_trade['C'].align('right')
        self.sheet_trade['E:F'].align('right')

        self.configure_sheet(self.sheet_trade)

        self.bottom_bar_trade = ttk.Frame(self.tab_trade)
        self.bottom_bar_trade.grid(row=1, column=0, columnspan=3, sticky='ew')
        self.tab_trade.grid_rowconfigure(1, weight=0)
        # Buttons
        # Post trade
        self.button_post_trade_trade = ttk.Button(self.bottom_bar_trade, text='Post Trade')
        # self.button_post_trade.grid(row=0, column=0, sticky='sw')
        self.button_post_trade_trade.pack(side='left')

        self.button_trade_history = ttk.Button(self.bottom_bar_trade, text='View Trade History')
        self.button_trade_history.pack(side='left')

        self.checkbox_filter_ghost_buys_var = tk.BooleanVar()
        self.checkbox_filter_ghost_buys = ttk.Checkbutton(self.bottom_bar_trade, text='Filter Ghost Buys', variable=self.checkbox_filter_ghost_buys_var)
        self.checkbox_filter_ghost_buys.pack(side='right')

        # finance tab
        self.sheet_finance = Sheet(self.tab_finance, name='sheet_finance', empty_vertical=0, empty_horizontal=0)

        # Set column headers
        self.sheet_finance.headers([
            'Carrier Name', 'Squadron', 'Carrier Balance', 'CMDR Balance', 'Total', 'Services Upkeep', 'Est. Jump Cost', 'Funded Till'
        ])
        self.sheet_finance['C:J'].align('right')

        self.configure_sheet(self.sheet_finance)

        # services tab
        self.sheet_services = Sheet(self.tab_services, name='sheet_services', empty_vertical=0, empty_horizontal=0)

        # Set column headers
        self.sheet_services.headers([
            'Carrier Name', 'Refuel', 'Repair', 'Rearm', 'Shipyard', 'Outfitting', 'Cartos', 'Genomics', 'Pioneer', 'Bar', 'Redemption', 'BlackMarket'
        ])
        self.sheet_services['B:L'].align('right')

        self.configure_sheet(self.sheet_services)

        # cmdr tab
        self.sheet_cmdr = Sheet(self.tab_cmdr, name='sheet_cmdr', empty_vertical=0, empty_horizontal=0)
        self.sheet_cmdr.headers([
            'Carrier Name', 'CMDR Name', 'Current System', 'Current Station'
        ])
        
        self.configure_sheet(self.sheet_cmdr)

        # Misc tab
        self.sheet_misc = Sheet(self.tab_misc, name='sheet_misc', empty_vertical=0, empty_horizontal=0)

        # Set column headers
        self.sheet_misc.headers([
            'Carrier Name', 'Docking', 'Notorious', 'Services', 'Cargo', 'BuyOrder', 'ShipPacks', 'ModulePacks', 'FreeSpace', 'Time Bought (Local)', 'Last Updated'
        ])
        self.sheet_misc['B:K'].align('right')

        self.configure_sheet(self.sheet_misc)

        self.sheet_notes = Sheet(self.tab_notes, name='sheet_notes', empty_vertical=0, empty_horizontal=0)
        self.sheet_notes.headers(['Carrier Name', 'Carrier ID', 'Note'])
        self.configure_sheet(self.sheet_notes)
        self.sheet_notes.enable_bindings("edit_cell", "arrowkeys", "select_all", "copy", "paste", "delete", "undo", "redo")
        self.sheet_notes['A:B'].readonly(True)
        self.sheet_notes.MT.bind("<Configure>", lambda _event: self.resize_note_column(), add="+")
        
        self.bottom_bar_note = ttk.Frame(self.tab_notes)
        self.bottom_bar_note.grid(row=1, column=0, columnspan=3, sticky='ew')
        self.tab_notes.grid_rowconfigure(1, weight=0)
        self.button_load_note = ttk.Button(self.bottom_bar_note, text='Load Notes')
        self.button_load_note.pack(side='left')
        self.button_save_notes = ttk.Button(self.bottom_bar_note, text='Save Notes')
        self.button_save_notes.pack(side='left')
        self.button_open_notes_file = ttk.Button(self.bottom_bar_note, text='Open Notes File')
        self.button_open_notes_file.pack(side='left')

        # Active Journals tab
        self.sheet_active_journals = Sheet(self.tab_active_journals, name='sheet_active_journals', empty_vertical=0, empty_horizontal=0)

        # Set column headers
        self.sheet_active_journals.headers(['FID', 'CMDR Name', 'Carrier Name', 'Journal File'])
        
        self.configure_sheet(self.sheet_active_journals)

        self.bottom_bar_active_journals = ttk.Frame(self.tab_active_journals)
        self.bottom_bar_active_journals.grid(row=1, column=0, columnspan=3, sticky='ew')
        self.tab_active_journals.grid_rowconfigure(1, weight=0)
        # Buttons
        self.button_open_journal = ttk.Button(self.bottom_bar_active_journals, text='Open Journal File')
        self.button_open_journal.pack(side='left')
        self.button_open_journal_folder = ttk.Button(self.bottom_bar_active_journals, text='Open Journal Folder')
        self.button_open_journal_folder.pack(side='left')
        self.button_show_journal_paths = ttk.Button(self.bottom_bar_active_journals, text='Show Journal Paths')
        self.button_show_journal_paths.pack(side='left')

        # Options tab
        self.labelframe_EDCM = ttk.Labelframe(self.tab_options.scrollable_frame, text='EDCM')
        self.labelframe_EDCM.grid(row=0, column=0, padx=10, pady=10, sticky='w')
        self.button_check_updates = ttk.Button(self.labelframe_EDCM, text='Check for Updates')
        self.button_check_updates.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_go_to_github = ttk.Button(self.labelframe_EDCM, text='Go to GitHub Repo')
        self.button_go_to_github.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_clear_cache = ttk.Button(self.labelframe_EDCM, text='Clear Cache and Reload')
        self.button_clear_cache.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_check_time_skew = ttk.Button(self.labelframe_EDCM, text='Check Time Skew')
        self.button_check_time_skew.pack(side='left', padx=10, pady=10, anchor='w')
        self.checkbox_show_active_journals_var = tk.BooleanVar()
        self.checkbox_show_active_journals_var.trace_add('write', lambda *args: self.toggle_active_journals_tab())
        self.checkbox_show_active_journals = ttk.Checkbutton(
            self.labelframe_EDCM,
            text='Show Active Journals Tab',
            variable=self.checkbox_show_active_journals_var,
        )
        self.checkbox_show_active_journals.pack(side='left', padx=10, pady=10, anchor='w')
        self.checkbox_minimize_to_tray_var = tk.BooleanVar()
        self.checkbox_minimize_to_tray = ttk.Checkbutton(
            self.labelframe_EDCM,
            text='Minimize to Tray',
            variable=self.checkbox_minimize_to_tray_var,
        )
        self.checkbox_minimize_to_tray.pack(side='left', padx=10, pady=10, anchor='w')

        self.labelframe_timer_reporting = ttk.Labelframe(self.tab_options.scrollable_frame, text='Jump Timer Reporting')
        self.labelframe_timer_reporting.grid(row=1, column=0, padx=10, pady=10, sticky='w')
        self.checkbox_enable_timer_reporting_var = tk.BooleanVar()
        self.checkbox_enable_timer_reporting = ttk.Checkbutton(self.labelframe_timer_reporting, text='Enable Reporting', variable=self.checkbox_enable_timer_reporting_var)
        self.checkbox_enable_timer_reporting.pack(side='left', padx=10, pady=10, anchor='w')
        self.hovertip_enable_timer_reporting = Hovertip(self.checkbox_enable_timer_reporting, 'Enable reporting of jump timers. Requires login with Discord.', hover_delay=TOOLTIP_HOVER_DELAY, background=TOOLTIP_BACKGROUND, foreground=TOOLTIP_FOREGROUND)
        self.button_login = ttk.Button(self.labelframe_timer_reporting, text='Log In with Discord')
        self.button_login.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_verify_roles = ttk.Button(self.labelframe_timer_reporting, text='Verify PTN Roles')
        self.button_verify_roles.pack(side='left', padx=10, pady=10, anchor='w')
        self.hovertip_button_verify_roles = Hovertip(self.button_verify_roles, 'Verify your Discord account has elevated PTN roles.', hover_delay=TOOLTIP_HOVER_DELAY, background=TOOLTIP_BACKGROUND, foreground=TOOLTIP_FOREGROUND)
        self.button_report_timer_history = ttk.Button(self.labelframe_timer_reporting, text='Report Timer History')
        self.button_report_timer_history.pack(side='left', padx=10, pady=10, anchor='w')
        self.hovertip_button_report_timer_history = Hovertip(self.button_report_timer_history, 'Report all jump timers in history.\nRequires having certain PTN roles, which you can verify using the button "Verify PTN Roles".', hover_delay=TOOLTIP_HOVER_DELAY, background=TOOLTIP_BACKGROUND, foreground=TOOLTIP_FOREGROUND)
        self.button_timer_contributions = ttk.Button(self.labelframe_timer_reporting, text='My Contributions')
        self.button_timer_contributions.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_delete_account = ttk.Button(self.labelframe_timer_reporting, text='Delete Account', style='Danger.TButton')
        self.button_delete_account.pack(side='left', padx=10, pady=10, anchor='w')

        self.labelframe_settings = ttk.Labelframe(self.tab_options.scrollable_frame, text='Settings')
        self.labelframe_settings.grid(row=2, column=0, padx=10, pady=10, sticky='w')
        self.button_reload_settings = ttk.Button(self.labelframe_settings, text='Reload Settings File')
        self.button_reload_settings.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_open_settings = ttk.Button(self.labelframe_settings, text='Open Settings File')
        self.button_open_settings.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_open_settings_dir = ttk.Button(self.labelframe_settings, text='Open Settings Directory')
        self.button_open_settings_dir.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_reset_settings = ttk.Button(self.labelframe_settings, text='Reset Settings to Defaults', style='Danger.TButton')
        self.button_reset_settings.pack(side='left', padx=10, pady=10, anchor='w')

        self.labelframe_testing = ttk.Labelframe(self.tab_options.scrollable_frame, text='Testing')
        self.labelframe_testing.grid(row=3, column=0, padx=10, pady=10, sticky='w')
        self.labelframe_testing_trade = ttk.Labelframe(self.labelframe_testing, text='Trade')
        self.labelframe_testing_trade.grid(row=0, column=0, padx=10, pady=10, sticky='w')
        self.button_test_trade_post = ttk.Button(self.labelframe_testing_trade, text='Test Trade Post')
        self.button_test_trade_post.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_test_wine_unload = ttk.Button(self.labelframe_testing_trade, text='Test Wine Unload')
        self.button_test_wine_unload.pack(side='left', padx=10, pady=10, anchor='w')
        self.labelframe_testing_discord = ttk.Labelframe(self.labelframe_testing, text='Discord')
        self.labelframe_testing_discord.grid(row=0, column=1, padx=10, pady=10, sticky='w')
        self.button_test_discord = ttk.Button(self.labelframe_testing_discord, text='Test Discord Webhook')
        self.button_test_discord.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_test_discord_ping = ttk.Button(self.labelframe_testing_discord, text='Test Discord Ping')
        self.button_test_discord_ping.pack(side='left', padx=10, pady=10, anchor='w')
        
        self.labelframe_testing_sound = ttk.Labelframe(self.labelframe_testing, text='Sound')
        self.labelframe_testing_sound.grid(row=1, column=0, columnspan=2, padx=10, pady=10, sticky='w')
        self.button_test_sound_jump_plotted = ttk.Button(self.labelframe_testing_sound, text='Jump Plotted')
        self.button_test_sound_jump_plotted.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_test_sound_jump_completed = ttk.Button(self.labelframe_testing_sound, text='Jump Completed')
        self.button_test_sound_jump_completed.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_test_sound_jump_cancelled = ttk.Button(self.labelframe_testing_sound, text='Jump Cancelled')
        self.button_test_sound_jump_cancelled.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_test_sound_cooldown_finished = ttk.Button(self.labelframe_testing_sound, text='Cooldown Finished')
        self.button_test_sound_cooldown_finished.pack(side='left', padx=10, pady=10, anchor='w')
        self.button_test_sound_stop = ttk.Button(self.labelframe_testing_sound, text='Stop Sound')
        self.button_test_sound_stop.pack(side='left', padx=10, pady=10, anchor='w')

        self.setup_right_click_menu()

    def configure_sheet(self, sheet:Sheet):
        sheet.grid(row=0, column=0, columnspan=3, sticky='nswe')
        sheet.change_theme('dark', redraw=False)
        sheet.set_options(**self.sheet_colors)
        # Enable column resizing to match window resizing
        sheet.enable_bindings('single_select', 'drag_select', 'column_select', 'row_select', 'arrowkeys', 'copy', 'find', 'ctrl_click_select', 'right_click_popup_menu', 'rc_select')
        sheet.column_width_resize_enabled = False
        sheet.row_height_resize_enabled = False
        self._debounce_sheet_resize(sheet)

    def _debounce_sheet_resize(self, sheet:Sheet, delay_ms:int=100):
        # tksheet redraws the whole grid on every single <Configure> event it receives,
        # which fires repeatedly (uncoalesced) while the window is being dragged/resized.
        # Rebind with a debounce so the (expensive) redraw only runs once resizing settles.
        mt = sheet.MT
        original_handler = mt.window_configured
        after_id_holder: dict[str, str|None] = {'id': None}
        def debounced(event=None):
            if after_id_holder['id'] is not None:
                mt.after_cancel(after_id_holder['id'])
            after_id_holder['id'] = mt.after(delay_ms, lambda: original_handler(event))
        mt.bind('<Configure>', debounced)

    def set_font_size(self, font_size:str, font_size_table:str):
        size = font_sizes.get(font_size, font_sizes['normal'])
        size_table = font_sizes.get(font_size_table, font_sizes['normal'])

        # 1) resize all tksheets
        for sheet in [self.sheet_jumps, self.sheet_trade, self.sheet_finance, self.sheet_services, self.sheet_cmdr, self.sheet_misc, self.sheet_notes, self.sheet_active_journals]:
            sheet.font(('Calibri', size_table, 'normal'))
            sheet.header_font(('Calibri', size_table, 'normal'))
            self._column_resize_snapshots.pop(id(sheet), None)
            self._resize_table_columns(sheet)
            sheet.refresh()

        # 2) resize all Tk widgets via named‐fonts
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            f = tkfont.nametofont(name)
            f.configure(size=size)

        # 3) resize all ttk widgets via style
        style = ttk.Style(self.root)
        # catch everything that uses the “.” fallback
        style.configure(".", font=("Calibri", size, "normal"))
        # explicitly re-configure the most common widget styles
        for cls in (
            "TButton", "TLabel", "TEntry", "TCombobox",
            "TNotebook.Tab", "TLabelframe.Label", "TLabelframe"
        ):
            style.configure(cls, font=("Calibri", size, "normal"))
        style.configure('ReportLink.TLabel', font=('Calibri', size, 'underline'))

        # 4) global default for any new tk/ttk widget
        self.root.option_add("*Font", ("Calibri", size, "normal"))

        # 5) some pure-tk popups (Combobox listbox, Menu) still need an option_add
        self.root.option_add("*Listbox*Font", ("Calibri", size, "normal"))
        self.root.option_add("*Menu*Font",    ("Calibri", size, "normal"))

    def setup_right_click_menu(self):
        if self.menu_options is None:
            return
        for sheet_name, menu_option_list in self.menu_options.items():
            sheet:Sheet|None = getattr(self, f"sheet_{sheet_name}", None)
            if sheet is not None:
                for menu_option in menu_option_list:
                    sheet.popup_menu_add_command(**menu_option._asdict())
            else:
                print(f'Warning: No sheet found for menu options with key "{sheet_name}"')

    def update_table(self, table:Sheet, data, rows_pending_decomm:list[int]|None=None, hide_columns:list[int]|None=None):
        table.set_sheet_data(data, reset_col_positions=False, redraw=False)
        table.dehighlight_all(redraw=False)
        if rows_pending_decomm is not None:
            table.highlight_rows(rows_pending_decomm, fg='red', redraw=False)
        table.show_columns(range(table.get_total_columns()), redraw=False, deselect_all=False)
        if hide_columns is not None:
            table.hide_columns(hide_columns, data_indexes=True, redraw=False, deselect_all=False)
        self._resize_table_columns(table)
        table.refresh()

    def _resize_table_columns(self, table:Sheet):
        # Compare rendered text, not character counts: these tables use proportional fonts.
        rows = table.get_sheet_data(get_displayed=True, get_header=True)
        # get_displayed returns formatted values, including hidden columns.
        # column_width instead takes an index into the visible columns.
        columns = (range(max((len(row) for row in rows), default=0))
                   if table.all_columns_displayed() else table.displayed_columns)
        snapshot = tuple((c, tuple(str(row[c]) if c < len(row) else '' for row in rows))
                         for c in columns)
        key = id(table)
        previous = self._column_resize_snapshots.get(key)
        if previous is None or len(previous) != len(snapshot):
            table.set_all_column_widths(redraw=False)
        else:
            for column, text in enumerate(snapshot):
                if text != previous[column]:
                    table.column_width(column, width='text', redraw=False)
        self._column_resize_snapshots[key] = snapshot
    
    def update_table_jumps(self, data, rows_pending_decomm:list[int]|None=None):
        # Hide route column if no route is set
        route_set = any(row[3] != '' for row in data)
        self.update_table(self.sheet_jumps, data, rows_pending_decomm, hide_columns=None if route_set else [3])
    
    def update_table_finance(self, data, rows_pending_decomm:list[int]|None=None):
        self.update_table(self.sheet_finance, data, rows_pending_decomm)

    def update_table_trade(self, data, rows_pending_decomm:list[int]|None=None):
        self.update_table(self.sheet_trade, data, rows_pending_decomm)

    def update_table_services(self, data, rows_pending_decomm:list[int]|None=None):
        self.update_table(self.sheet_services, data, rows_pending_decomm)

    def update_table_cmdr(self, data, rows_pending_decomm:list[int]|None=None):
        self.update_table(self.sheet_cmdr, data, rows_pending_decomm)
    
    def update_table_misc(self, data, rows_pending_decomm:list[int]|None=None):
        self.update_table(self.sheet_misc, data, rows_pending_decomm)

    def update_table_notes(self, data, rows_pending_decomm:list[int]|None=None):
        self.update_table(self.sheet_notes, data, rows_pending_decomm)
        self.resize_note_column()

    def resize_note_column(self):
        margin = 5
        if not self.sheet_notes.winfo_ismapped():
            return
        table_width = self.sheet_notes.MT.winfo_width()
        if table_width <= 1:
            self.sheet_notes.after_idle(self.resize_note_column)
            return
        column_widths = self.sheet_notes.get_column_widths()
        if len(column_widths) < 3:
            return
        # print(f"Resizing note column. Table width: {table_width}, current column widths: {column_widths}")
        fixed_width = column_widths[0] + column_widths[1]
        min_width = self.sheet_notes.default_column_width()
        note_width = max(min_width, table_width - fixed_width - margin)
        # print(f"Calculated note width: {note_width}, current column widths: {column_widths}")
        if int(column_widths[2]) != int(note_width):
            column_widths[2] = note_width
            self.sheet_notes.set_column_widths(column_widths)
            self.sheet_notes.set_refresh_timer(True)

    def update_table_active_journals(self, data):
        self.update_table(self.sheet_active_journals, data)

    def toggle_active_journals_tab(self):
        state = 'normal' if self.checkbox_show_active_journals_var.get() else 'hidden'
        self.tab_controller.tab(self.tab_active_journals, state=state)

    def update_time(self, time:str):
        self.clock_utc.configure(text=time)

    def update_timer_stat(self, text:str, report_text:str|None=None):
        if report_text is None:
            report_text = ''
        self.label_timer_stat.configure(text=text)
        self.label_report_to_fdev.configure(text=report_text)
        if report_text:
            self.label_report_to_fdev.pack(anchor='n')
        else:
            self.label_report_to_fdev.pack_forget()

    def show_message_box_info(self, title:str, message:str, grab_focus: bool=True, topmost: bool=True):
        show_message_box_info(self.root, title, message, grab_focus=grab_focus, topmost=topmost)

    def show_non_blocking_info(self, title: str, message: str):
        show_non_blocking_info(self.root, title, message)
    
    def show_message_box_warning(self, title:str, message:str):
        show_message_box_warning(self.root, title, message)
    
    def show_message_box_askyesno(self, title: str, message: str) -> bool:
        return show_message_box_askyesno(self.root, title, message)
    
    def show_message_box_askretrycancel(self, title: str, message: str) -> bool:
        return show_message_box_askretrycancel(self.root, title, message)

    def show_indeterminate_progress_bar(self, title: str, message: str):
        return show_indeterminate_progress_bar(self.root, title, message)
    
    def show_message_box_info_checkbox(self, title: str, message: str, checkbox_text: str, checkbox_value: bool=False) -> bool:
        return show_message_box_info_checkbox(self.root, title, message, checkbox_text, checkbox_value)
    
    def show_message_box_warning_checkbox(self, title: str, message: str, checkbox_text: str, checkbox_value: bool=False) -> bool:
        return show_message_box_warning_checkbox(self.root, title, message, checkbox_text, checkbox_value)
    
    def show_dropdown_popup(self, title: str, prompt: str, options: list[str]) -> int|None:
        return show_dropdown_popup(self.root, title, prompt, options)
    
    def get_current_active_sheet(self) -> Sheet|None:
        current_tab_text = self.tab_controller.tab(self.tab_controller.select(), "text")
        sheet = getattr(self, f'sheet_{current_tab_text.lower().replace(" ", "_")}', None)
        return sheet

class TradePostView:
    def __init__(self, root, carrier_name:str, trade_type:Literal['loading', 'unloading'], commodity:str, stations:list[str], pad_sizes:list[Literal['L', 'M']], system:str, amount:int|float, 
                 market_ids:list[str], market_updated:list[str], price:str|int, default_station_index:int=0):
        self.trade_type = trade_type
        self.commodity = commodity
        self.pad_sizes = pad_sizes
        self.market_ids = market_ids
        self.market_updated = market_updated
        self.price = int(price.replace(',', '')) if isinstance(price, str) else price

        self.popup = tk.Toplevel(root)
        self.popup.rowconfigure(1, pad=1, weight=1)
        self.popup.columnconfigure(0, pad=1, weight=1)

        apply_theme_to_titlebar(self.popup)
        
        self.label_carrier_name = ttk.Label(self.popup, text=carrier_name)
        self.label_carrier_name.grid(row=0, column=0, padx=2)
        self.label_is = ttk.Label(self.popup, text='is')
        self.label_is.grid(row=0, column=1, padx=2)
        self.label_trade_type = ttk.Label(self.popup, text=trade_type)
        self.label_trade_type.grid(row=0, column=2, padx=2)
        self.label_commodity = ttk.Label(self.popup, text=commodity)
        self.label_commodity.grid(row=0, column=3, padx=2)
        self.label_from_to = ttk.Label(self.popup, text='from' if trade_type=='loading' else 'to')
        self.label_from_to.grid(row=0, column=4, padx=2)
        self.cbox_stations = ttk.Combobox(self.popup, values=stations)
        self.cbox_stations.current(default_station_index)
        self.cbox_stations.bind('<<ComboboxSelected>>', self.on_station_selected)
        self.cbox_stations.grid(row=0, column=5, padx=2)
        self.cbox_pad_size = ttk.Combobox(self.popup, values=['L', 'M'], state='readonly', width=2)
        self.cbox_pad_size.set(pad_sizes[0])
        self.cbox_pad_size.grid(row=0, column=6, padx=2)
        self.cbox_pad_size.bind('<<ComboboxSelected>>', self.on_pad_size_selected)
        self.label_pad_size_desp = ttk.Label(self.popup, text='Pads')
        self.label_pad_size_desp.grid(row=0, column=7, padx=2)
        self.label_in = ttk.Label(self.popup, text='in')
        self.label_in.grid(row=0, column=8, padx=2)
        self.label_system = ttk.Label(self.popup, text=system)
        self.label_system.grid(row=0, column=9, padx=2)
        self.cbox_profit = ttk.Combobox(self.popup, values=[f'{i}' for i in range(10, 21)], width=5)
        self.cbox_profit.current(0)
        self.cbox_profit.grid(row=0, column=10, padx=2)
        self.cbox_profit.bind('<<ComboboxSelected>>', self.on_profit_selected)
        self.label_k_per_ton = ttk.Label(self.popup, text='k/unit profit')
        self.label_k_per_ton.grid(row=0, column=11, padx=2)
        self.label_amount = ttk.Label(self.popup, text=amount)
        self.label_amount.grid(row=0, column=12, padx=2)
        self.label_units = ttk.Label(self.popup, text='k units')
        self.label_units.grid(row=0, column=13, padx=2)
        self.frame_market = ttk.Frame(self.popup)
        self.frame_market.grid(row=1, column=5, columnspan=9, sticky='ew')
        self.label_price = ttk.Label(self.frame_market, text='')
        self.label_price.pack(side='left', padx=2)
        self.label_stock = ttk.Label(self.frame_market, text='')
        self.label_stock.pack(side='left', padx=2)
        self.label_market_updated = ttk.Label(self.frame_market, text='')
        self.label_market_updated.pack(side='left', padx=2)
        self.button_post = ttk.Button(self.popup, text='Copy to clipboard')
        self.button_post.grid(row=2, column=0, columnspan=14, pady=10)
        
        self.on_station_selected(None)
        
        self.popup.attributes('-topmost', True)
        center_window_relative_to_parent(self.popup, root)
        self.popup.focus_set()
    
    def on_station_selected(self, event):
        self.cbox_stations.selection_clear()
        self.popup.focus_set()
        self.cbox_pad_size.current(0 if self.pad_sizes[self.cbox_stations.current()] == 'L' else 1)
        try:
            stock, price = getStockPrice(self.trade_type, self.market_ids[self.cbox_stations.current()], commodity_name=self.commodity)
        except Exception as e:
            self.label_price.configure(text='Error fetching price')
            self.label_stock.configure(text='Error fetching stock')
            self.label_market_updated.configure(text='Error fetching market update')
            return
        self.label_price.configure(text=f'Station price {price:,} cr' if price is not None else 'Station price unknown')
        self.label_stock.configure(text=f'{"Supply" if self.trade_type == "loading" else "Demand"}' + (f' {stock:,} units' if stock is not None else ' unknown'))
        self.label_market_updated.configure(text='Last updated: ' + (self.market_updated[self.cbox_stations.current()] if self.market_updated[self.cbox_stations.current()] is not None else ' unknown'))
        if price is not None:
            profit = self.price - price if self.trade_type == 'loading' else price - self.price
            profit = int(profit / 1000)
            self.cbox_profit.set(profit)

    def on_pad_size_selected(self, event):
        self.cbox_pad_size.selection_clear()
        self.popup.focus_set()

    def on_profit_selected(self, event):
        self.cbox_profit.selection_clear()
        self.popup.focus_set()

class ManualTimerView:
    def __init__(self, root, carrierID:str):
        self.carrierID = carrierID
        self.popup = tk.Toplevel(root)
        self.popup.geometry(WINDOW_SIZE_TIMER)
        self.popup.transient(root)
        apply_theme_to_titlebar(self.popup)
        self.popup.title(f'Timer')
        self.popup.focus_force()
        self.popup.rowconfigure(1, pad=1, weight=1)
        self.popup.columnconfigure(0, pad=1, weight=1)

        self.label_timer_desp = ttk.Label(self.popup, text='Enter timer:')
        self.label_timer_desp.pack(side='top', pady=4, padx=8)
        self.entry_timer = ttk.Entry(self.popup)
        self.entry_timer.focus()
        self.entry_timer.pack(side='top', pady=4, padx=8)
        self.button_post = ttk.Button(self.popup, text='OK')
        self.button_post.pack(side='bottom', ipadx=8, ipady=2, pady=4)
        self.popup.bind('<Return>', lambda _: self.button_post.invoke())

        self.popup.attributes('-topmost', True)
        center_window_relative_to_parent(self.popup, root)
        self.popup.focus_set()

class ScrollableFrame(ttk.Frame):
    """A scrollable frame that can contain other widgets."""
    def __init__(self, container, *args, **kwargs):
        super().__init__(container, *args, **kwargs)
        self.canvas = tk.Canvas(self, borderwidth=0, highlightthickness=0)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.scrollable_frame = ttk.Frame(self.canvas)

        self.canvas.create_window((0,0), window=self.scrollable_frame, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")

        # whenever content or viewport changes, update scrollregion & bar‐visibility
        self.scrollable_frame.bind("<Configure>", lambda e: self._update())
        self.canvas.bind("<Configure>", lambda e: self._update())

        # enable wheel scrolling when cursor is over the scrollable area
        self.scrollable_frame.bind("<Enter>", self._bind_mousewheel)
        self.scrollable_frame.bind("<Leave>", self._unbind_mousewheel)
        self.canvas.bind("<Enter>", self._bind_mousewheel)
        self.canvas.bind("<Leave>", self._unbind_mousewheel)

        # run once after idle to hide if unnecessary
        self.after_idle(self._update)

    def _bind_mousewheel(self, _event):
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)  # Windows / macOS
        self.canvas.bind_all("<Button-4>", self._on_mousewheel)    # Linux up
        self.canvas.bind_all("<Button-5>", self._on_mousewheel)    # Linux down

    def _unbind_mousewheel(self, _event):
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def _update(self):
        # 1) update scrollregion
        self.canvas.configure(scrollregion=self.canvas.bbox("all") or (0,0,0,0))

        # 2) show or hide the bar
        bbox = self.canvas.bbox("all")
        if not bbox:
            self.scrollbar.pack_forget()
            return

        content_h = bbox[3] - bbox[1]
        view_h    = self.canvas.winfo_height()
        if content_h > view_h:
            if not self.scrollbar.winfo_ismapped():
                self.scrollbar.pack(side="right", fill="y")
        else:
            self.scrollbar.pack_forget()

    def _on_mousewheel(self, e):
        # mirror tksheet: only direction, fixed step of 1
        if getattr(e, 'delta', 0) < 0 or getattr(e, 'num', None) == 5:
            self.canvas.yview_scroll(1, "units")
        elif getattr(e, 'delta', 0) >= 0 or getattr(e, 'num', None) == 4:
            if self.canvas.canvasy(0) <= 0:
                return "break"
            self.canvas.yview_scroll(-1, "units")
        return "break"
    
class TradeHistoryView:
    def __init__(self, root, data:list[list], total:str, loads:str, unloads:str, carrier_name:str, window_size:str=WINDOW_SIZE):
        self.popup = tk.Toplevel(root)
        self.popup.geometry(window_size)
        self.popup.transient(root)
        apply_theme_to_titlebar(self.popup)
        self.popup.title(f'Trade History for {carrier_name}')
        self.popup.focus_force()
        self.popup.rowconfigure(0, pad=1, weight=1)
        self.popup.columnconfigure(0, pad=1, weight=1)

        self.sheet_trade_history = Sheet(self.popup, name='sheet_trade_history')

        # Set column headers
        self.sheet_trade_history.headers([
            'Carrier Name', 'CarrierID', 'Trade Type', 'Amount', 'Commodity', 'Price', 'Time Set (Local)'
        ])
        self.sheet_trade_history['C:G'].align('right')

        self.sheet_trade_history.grid(row=0, column=0, columnspan=3, sticky='nswe')
        self.popup.grid_rowconfigure(0, weight=2)
        self.sheet_trade_history.change_theme('dark', redraw=False)
        self.sheet_trade_history.set_options(**{
            'table_bg':    '#1c1c1e',  # main window surface
            'header_bg':   "#202021",  # secondary surface
            'header_fg':   '#f3f3f5',  # light text
            'index_bg':    '#202021',  # secondary surface
            'index_fg':    "#C2C2C4",  # dim light text
            'top_left_bg':  '#202021',  # secondary surface
            'cell_bg':     '#1c1c1e',  # main window surface
            'cell_fg':     '#f3f3f5',  # light text
            'selected_bg': '#0a84ff',  # Fluent accent blue
            'selected_fg': '#ffffff',  # white text on selection
        })
        self.sheet_trade_history.enable_bindings('single_select', 'drag_select', 'column_select', 'row_select', 'arrowkeys', 'copy', 'find', 'ctrl_click_select', 'right_click_popup_menu', 'rc_select')
        self.sheet_trade_history.column_width_resize_enabled = False
        self.sheet_trade_history.row_height_resize_enabled = False

        self.sheet_trade_history.set_sheet_data(data, reset_col_positions=False)
        self.sheet_trade_history.set_all_column_widths()

        self.stats_bar_trade_history = ttk.Frame(self.popup)
        self.stats_bar_trade_history.grid(row=1, column=0, columnspan=3, sticky='ew')

        self.label_history_stats_total = ttk.Label(self.stats_bar_trade_history, text=total, justify='right')
        self.label_history_stats_loads = ttk.Label(self.stats_bar_trade_history, text=loads, justify='right')
        self.label_history_stats_unloads = ttk.Label(self.stats_bar_trade_history, text=unloads, justify='right')

        self.label_history_stats_total.pack(side='left', padx=10, pady=5, anchor='w')
        self.label_history_stats_loads.pack(side='left', padx=10, pady=5, anchor='w')
        self.label_history_stats_unloads.pack(side='left', padx=10, pady=5, anchor='w')

        self.bottom_bar_trade_history = ttk.Frame(self.popup)
        self.bottom_bar_trade_history.grid(row=2, column=0, columnspan=3, sticky='ew')

        self.button_export_csv = ttk.Button(self.bottom_bar_trade_history, text='Export to CSV')
        self.button_export_csv.pack(side='left', padx=10, pady=10, anchor='w')

        center_window_relative_to_parent(self.popup, root)
        self.popup.focus_set()

class RouteView:
    def __init__(
        self, root: tk.Tk, carrier_name:str, data, on_close, window_size:str=WINDOW_SIZE,
        *, on_waypoint_toggle:Callable[[int, bool], None],
    ):
        self.root = root
        self.on_close = on_close
        self.on_waypoint_toggle = on_waypoint_toggle

        self.popup = tk.Toplevel(root)
        self.popup.geometry(window_size)
        self.popup.transient(root)
        apply_theme_to_titlebar(self.popup)
        self.popup.title(f'Route for {carrier_name}')
        self.popup.focus_force()
        self.popup.rowconfigure(0, pad=1, weight=1)
        self.popup.columnconfigure(0, pad=1, weight=1)
        self.popup.protocol("WM_DELETE_WINDOW", self.close)

        self.sheet_route = Sheet(self.popup, name='sheet_route')

        self.sheet_route.headers([
            'Done', 'System Name', 'Jumps Remaining', 'Distance', 'Remaining Distance',
            'Fuel Left', 'Tritium in Market', 'Fuel Used', 'Icy Ring', 'Restock?', 'Restock Amount'
        ])
        self.sheet_route['A'].align('center')
        self.sheet_route['A'].checkbox(edit_data=False, check_function=self._on_waypoint_checkbox)
        self.sheet_route['C:H'].align('right')
        self.sheet_route['K'].align('right')

        self.sheet_route.grid(row=0, column=0, columnspan=3, sticky='nswe')
        self.popup.grid_rowconfigure(0, weight=2)
        self.sheet_route.change_theme('dark', redraw=False)
        self.sheet_route.set_options(**{
            'table_bg':    '#1c1c1e',  # main window surface
            'header_bg':   "#202021",  # secondary surface
            'header_fg':   '#f3f3f5',  # light text
            'index_bg':    '#202021',  # secondary surface
            'index_fg':    "#C2C2C4",  # dim light text
            'top_left_bg':  '#202021',  # secondary surface
            'cell_bg':     '#1c1c1e',  # main window surface
            'cell_fg':     '#f3f3f5',  # light text
            'selected_bg': '#0a84ff',  # Fluent accent blue
            'selected_fg': '#ffffff',  # white text on selection
        })
        self.sheet_route.enable_bindings('single_select', 'drag_select', 'column_select', 'row_select', 'arrowkeys', 'copy', 'find', 'ctrl_click_select', 'right_click_popup_menu', 'rc_select')
        self.sheet_route.column_width_resize_enabled = False
        self.sheet_route.row_height_resize_enabled = False

        self.set_data(data)

        self.bottom_bar_route = ttk.Frame(self.popup)
        self.bottom_bar_route.grid(row=2, column=0, columnspan=3, sticky='ew')

        self.button_plot_route = ttk.Button(self.bottom_bar_route, text='Plot Route')
        self.button_plot_route.pack(side='left', anchor='w')

        self.button_import_route = ttk.Button(self.bottom_bar_route, text='Import From Clipboard')
        self.button_import_route.pack(side='left', anchor='w')

        self.button_set_ladder_route_up = ttk.Button(self.bottom_bar_route, text='Set Ladder Route (Up)')
        self.button_set_ladder_route_up.pack(side='left', anchor='w')

        self.button_set_ladder_route_down = ttk.Button(self.bottom_bar_route, text='Set Ladder Route (Down)')
        self.button_set_ladder_route_down.pack(side='left', anchor='w')

        self.button_clear_route = ttk.Button(self.bottom_bar_route, text='Clear Route')
        self.button_clear_route.pack(side='left', anchor='w')

        self.popup.focus_set()

    def _on_waypoint_checkbox(self, event: EventDataDict) -> None:
        # Keep the saved value visible until the controller commits the progress change.
        ((row, column), previous), = event.cells.table.items()
        self.sheet_route.set_cell_data(row, column, previous, redraw=False)
        self.on_waypoint_toggle(row, event.value)

    def set_data(self, data: pd.DataFrame|None, hide_extra_columns=False):
        rows = None
        if data is not None:
            rows = data.values.tolist()
        self.sheet_route.set_sheet_data(rows)
        self.sheet_route.set_all_column_widths()
        if hide_extra_columns:
            self.sheet_route.hide_columns(list(range(5, data.shape[1])))

    def close(self):
        self.on_close()
        self.popup.destroy()

class RoutePlotterView:
    def __init__(self, root: tk.Tk, parent: tk.Widget, carrier_name:str, start_system:str, capacity_used:int|None, cargo_tonnage:int|None, on_close, on_system_name_changed:Callable[[Literal['start', 'end'], str], None], on_system_selected:Callable[[Literal['start', 'end'], str], None], on_plot_route:Callable[[str], None]):
        self.root = root
        self.parent = parent if parent is not None else root
        self.on_close = on_close
        self.on_system_name_changed = on_system_name_changed
        self.on_system_selected = on_system_selected
        self.on_plot_route = on_plot_route
        self._suggestion_combobox: ttk.Combobox|None = None
        self._suggestion_listbox: str|None = None
        self._suggestion_listbox_focus_out_binding: str|None = None
        self._suggestion_listbox_focus_in_binding: str|None = None
        self._suggestion_listbox_button_press_binding: str|None = None
        self._ignore_next_suggestion_focus_out = False

        self.popup = tk.Toplevel(root)
        self.popup.transient(root)
        apply_theme_to_titlebar(self.popup)
        self.popup.title(f'Route Plotter for {carrier_name}')
        self.popup.focus_force()
        self.popup.rowconfigure(0, pad=1, weight=1)
        self.popup.columnconfigure(0, pad=1, weight=1)
        self.popup.protocol("WM_DELETE_WINDOW", self.close)
        self._select_system_suggestion_command = self.popup.register(self._select_system_suggestion)
        system_edited = self.popup.register(self._system_name_edited)

        self.label_start_system = ttk.Label(self.popup, text='Start System:')
        self.label_start_system.grid(row=0, column=0, padx=10, pady=10, sticky='w')
        self.cbox_start_system = ttk.Combobox(self.popup, values=[start_system], state='normal',
                                              validate='key', validatecommand=(system_edited, 'start', '%P'))
        self.cbox_start_system.set(start_system)
        self.cbox_start_system.grid(row=0, column=1, padx=10, pady=10, sticky='w')
        self.cbox_start_system.bind('<FocusOut>', self._hide_system_suggestions_on_focus_change, add='+')
        self.cbox_start_system.bind('<Button-1>', lambda event: self.hide_system_suggestions(), add='+')
        self.cbox_start_system.bind('<Escape>', lambda event: self.hide_system_suggestions(), add='+')
        self.cbox_start_system.bind('<<ComboboxSelected>>', lambda event: self._on_system_selected('start'), add='+')

        self.label_end_system = ttk.Label(self.popup, text='End System:')
        self.label_end_system.grid(row=0, column=2, padx=10, pady=10, sticky='w')
        self.cbox_end_system = ttk.Combobox(self.popup, values=[], state='normal',
                                            validate='key', validatecommand=(system_edited, 'end', '%P'))
        self.cbox_end_system.grid(row=0, column=3, padx=10, pady=10, sticky='w')
        self.cbox_end_system.bind('<FocusOut>', self._hide_system_suggestions_on_focus_change, add='+')
        self.cbox_end_system.bind('<Button-1>', lambda event: self.hide_system_suggestions(), add='+')
        self.cbox_end_system.bind('<Escape>', lambda event: self.hide_system_suggestions(), add='+')
        self.cbox_end_system.bind('<<ComboboxSelected>>', lambda event: self._on_system_selected('end'), add='+')

        self.label_capacity_used = ttk.Label(self.popup, text='Capacity Used:')
        self.label_capacity_used.grid(row=0, column=4, padx=10, pady=10, sticky='w')
        self.entry_capacity_used = ttk.Entry(self.popup)
        capacity_explanation = 'Carrier capacity data is unavailable. Enter capacity used in tons.'
        if capacity_used is not None and cargo_tonnage is not None:
            total_used = capacity_used + cargo_tonnage
            self.entry_capacity_used.insert(0, str(total_used))
            capacity_explanation = (
                f'Your carrier is using {total_used} tons of capacity '
                f'({cargo_tonnage} tons of cargo and {capacity_used} tons for everything else).'
            )
        self.entry_capacity_used.grid(row=0, column=5, padx=10, pady=10, sticky='w')
        self.entry_capacity_used.bind('<FocusOut>', self._calculate_capacity_used)

        self.label_capacity_used_explanation = ttk.Label(self.popup, text=capacity_explanation)
        self.label_capacity_used_explanation.grid(row=1, column=0, padx=10, pady=10, sticky='e', columnspan=6)

        self.label_spansh_ack = ttk.Label(self.popup, text='Route plotting is powered by Spansh (https://spansh.co.uk).')
        self.label_spansh_ack.grid(row=2, column=0, columnspan=6, padx=10, pady=10, sticky='')

        self.button_plot_route = ttk.Button(
            self.popup,
            text='Plot Route',
            state='disabled',
            command=self._on_plot_route,
        )
        self.button_plot_route.grid(row=3, column=0, padx=10, pady=10, sticky='', columnspan=6)

        # The toplevel binding receives clicks on child widgets as well.
        self.popup.bind('<Button-1>', self._focus_popup_on_background_click, add='+')
        center_window_relative_to_parent(self.popup, self.parent)
        self.popup.focus_set()

    def _focus_popup_on_background_click(self, event):
        if event.widget is not self.popup and not isinstance(event.widget, ttk.Label):
            return
        focused_path = str(self.popup.tk.call('focus'))
        if focused_path == str(self.entry_capacity_used) or focused_path == str(self.cbox_start_system) or focused_path == str(self.cbox_end_system):
            self.popup.focus_set()

    def _calculate_capacity_used(self, _event=None):
        capacity_text = self.entry_capacity_used.get().strip()
        if re.fullmatch(r'[+-]?\d+(?:\s*[+-]\s*\d+)+', capacity_text) is None:
            return

        terms = re.findall(r'[+-]?\d+', ''.join(capacity_text.split()))
        try:
            result = str(sum(map(int, terms)))
        except ValueError:
            return

        self.entry_capacity_used.delete(0, tk.END)
        self.entry_capacity_used.insert(0, result)

    def _on_plot_route(self):
        self._calculate_capacity_used()
        self.on_plot_route(self.entry_capacity_used.get())

    def close(self):
        self.hide_system_suggestions()
        self.on_close()
        self.popup.destroy()

    def get_system_name(self, field:Literal['start', 'end']) -> str:
        combobox = self.cbox_start_system if field == 'start' else self.cbox_end_system
        return combobox.get()

    def _system_name_edited(self, field:Literal['start', 'end'], proposed:str) -> bool:
        # Tk validates entry edits (including paste) separately from combobox selections.
        if proposed != self.get_system_name(field):
            self.on_system_name_changed(field, proposed)
        return True

    def select_system(self, field:Literal['start', 'end'], system_name:str):
        combobox = self.cbox_start_system if field == 'start' else self.cbox_end_system
        combobox.set(system_name)
        combobox.event_generate('<<ComboboxSelected>>')

    def clear_system(self, field:Literal['start', 'end']):
        combobox = self.cbox_start_system if field == 'start' else self.cbox_end_system
        if self._suggestion_combobox == combobox:
            self.hide_system_suggestions()
        combobox.set('')

    def set_plot_route_enabled(self, enabled:bool):
        self.button_plot_route.configure(state='normal' if enabled else 'disabled')

    def set_system_suggestions(self, field:Literal['start', 'end'], system_names:list[str]):
        combobox = self.cbox_start_system if field == 'start' else self.cbox_end_system
        combobox['values'] = system_names
        if not system_names:
            if self._suggestion_combobox == combobox:
                self.hide_system_suggestions()
            return

        self.hide_system_suggestions()
        self._suggestion_combobox = combobox
        popdown = combobox.tk.call('ttk::combobox::PopdownWindow', str(combobox))
        self._suggestion_listbox = f'{popdown}.f.l'
        self._suggestion_listbox_focus_out_binding = combobox.tk.call(
            'bind',
            self._suggestion_listbox,
            '<FocusOut>',
        )
        self._suggestion_listbox_focus_in_binding = combobox.tk.call(
            'bind',
            self._suggestion_listbox,
            '<FocusIn>',
        )
        self._suggestion_listbox_button_press_binding = combobox.tk.call(
            'bind',
            self._suggestion_listbox,
            '<ButtonPress-1>',
        )
        combobox.tk.call('bind', self._suggestion_listbox, '<FocusOut>', 'break')
        combobox.tk.call(
            'bind',
            self._suggestion_listbox,
            '<ButtonPress-1>',
            f'{self._select_system_suggestion_command} %W %y',
        )
        focus_command = f'focus {combobox}'
        restore_focus_in_binding_command = (
            f'bind {self._suggestion_listbox} <FocusIn> '
            f'{{{self._suggestion_listbox_focus_in_binding or ""}}}'
        )
        combobox.tk.call(
            'bind',
            self._suggestion_listbox,
            '<FocusIn>',
            f'after {COMBOBOX_LIST_FOCUS_DELAY_MS} {{{focus_command}}}; {restore_focus_in_binding_command}',
        )
        self._ignore_next_suggestion_focus_out = True
        combobox.tk.eval(f'ttk::combobox::Post {combobox}')

    def hide_system_suggestions(self):
        if self._suggestion_combobox is None:
            return
        try:
            if self._suggestion_listbox is not None:
                self._suggestion_combobox.tk.call(
                    'bind',
                    self._suggestion_listbox,
                    '<FocusOut>',
                    self._suggestion_listbox_focus_out_binding or '',
                )
                self._suggestion_combobox.tk.call(
                    'bind',
                    self._suggestion_listbox,
                    '<FocusIn>',
                    self._suggestion_listbox_focus_in_binding or '',
                )
                self._suggestion_combobox.tk.call(
                    'bind',
                    self._suggestion_listbox,
                    '<ButtonPress-1>',
                    self._suggestion_listbox_button_press_binding or '',
                )
            self._suggestion_combobox.tk.call(
                'ttk::combobox::Unpost',
                str(self._suggestion_combobox),
            )
        except tk.TclError:
            pass
        self._suggestion_listbox = None
        self._suggestion_listbox_focus_out_binding = None
        self._suggestion_listbox_focus_in_binding = None
        self._suggestion_listbox_button_press_binding = None
        self._suggestion_combobox = None
        self._ignore_next_suggestion_focus_out = False

    def _hide_system_suggestions_on_focus_change(self, event):
        if self._ignore_next_suggestion_focus_out and event.widget == self._suggestion_combobox:
            self._ignore_next_suggestion_focus_out = False
            return
        self.popup.after_idle(self._hide_system_suggestions_if_focus_changed)

    def _hide_system_suggestions_if_focus_changed(self):
        if self._suggestion_combobox is None:
            return
        try:
            focused_widget = self._suggestion_combobox.tk.call('focus')
        except tk.TclError:
            self.hide_system_suggestions()
            return
        if focused_widget not in (str(self._suggestion_combobox), self._suggestion_listbox):
            self.hide_system_suggestions()

    def _on_system_selected(self, field:Literal['start', 'end']):
        self.hide_system_suggestions()
        self.on_system_selected(field, self.get_system_name(field))

    def _select_system_suggestion(self, listbox_path: str, y: str):
        combobox = self._suggestion_combobox
        if combobox is None or listbox_path != self._suggestion_listbox:
            return 'break'

        try:
            index = int(combobox.tk.call(listbox_path, 'nearest', y))
            combobox.current(index)
            combobox.selection_range(0, tk.END)
            combobox.icursor(tk.END)
        except tk.TclError:
            return 'break'

        self.hide_system_suggestions()
        combobox.focus_set()
        combobox.event_generate('<<ComboboxSelected>>')
        return 'break'

if __name__ == '__main__':
    import sv_ttk
    from config import WINDOW_SIZE
    from main import apply_theme_to_titlebar
    root = tk.Tk()
    sv_ttk.set_theme("dark")
    root.geometry(WINDOW_SIZE)
    apply_theme_to_titlebar(root)
    view = CarrierView(root)
    view.update_table_jumps([
        ['P.T.N. Carrier', 'PTN-123', '1000', '1/42', 'Quaaybuwan', '1', 'Jumping', 'Sol', 'Earth', '00:15:42', ''],
        ['N.A.C. Carrier', 'NAC-456', '800', '', 'Anlave', 'Anderson', 'Idle', '', '', '', ''],
        ['E.D.C.M Carrier', 'EDC-M42', '500', '42/67', 'Achenar', 'Achenar I', 'Cooling Down', '', '', '00:04:42', ''],
        ['Far Star', 'FS0-042', '300', '', 'Terminus', '1', 'Idle', '', ' ', '', ''],
        ['Heart of Gold', 'HOG-042', '420', '', 'Betelgeuse', '5', 'Jumping', 'Soulianis and Rahm', 'Magrathea', '00:42:42', '']
    ])
    view.update_table_notes([
        ['P.T.N. Carrier', 'PTN-123', 'This is a note for PTN-123'],
        ['N.A.C. Carrier', 'NAC-456', 'This is a note for NAC-456'],
        ['E.D.C.M Carrier', 'EDC-M42', 'This is a note for EDC-M42'],
        ['Far Star', 'FS0-042', 'This is a note for FS0-042'],
        ['Heart of Gold', 'HOG-042', 'This is a note for HOG-042']
    ])
    root.mainloop()
