import json
import os
import sys
import threading
import time
from queue import Empty, Queue
from typing import Any, Callable, Literal, TYPE_CHECKING
from realtime import PostgresChangesPayload, AsyncRealtimeClient, RealtimeSubscribeStates
import pyperclip
import re
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from webbrowser import open_new_tab
from datetime import datetime, timezone, timedelta, date
from os import makedirs, path, remove
from shutil import copyfile
from tkinter import TclError, Tk, Toplevel, filedialog
import traceback
import tomlkit
import pickle
import asyncio
import pandas as pd
from string import Template
from playsound3 import playsound

from pystray import Icon, Menu, MenuItem
from PIL import Image
from supabase import FunctionsHttpError
from humanize import naturaltime, ordinal
from concurrent.futures import Future, ThreadPoolExecutor
from numpy import datetime64
from auth import AuthHandler
from route_parser import getRoute, plotRoute, searchSystems
from settings import Settings, SettingsValidationError
from model import CarrierModel, get_route_progress
from view import CarrierView, TradePostView, ManualTimerView, MenuOption, TradeHistoryView, RouteView, RoutePlotterView
from station_parser import EDSMError, SpanshError, getStations
from utility import getHammerCountdown, checkTimerFormat, getHumanizedExpectedJumpTimer, getRoutePath, getTimerStatDescription, getCurrentVersion, getLatestVersion, getPrereleaseUpdateVersion, getResourcePath, isOnPrerelease, isUpdateAvailable, getSettingsPath, getSettingsDefaultPath, getSettingsDir, getAppDir, getCachePath, open_file, getInfoHash, getExpectedJumpTimer, getCruiseStatus, getNotesPath, write_route_csv
from decos import debounce
from discord_handler import DiscordWebhookHandler
from time_checker import TimeChecker
from config import PLOT_WARN, UPDATE_INTERVAL, UPDATE_INTERVAL_TIMER_STATS, REDRAW_INTERVAL_FAST, REDRAW_INTERVAL_SLOW, REMIND_INTERVAL, PLOT_REMIND, SAVE_CACHE_INTERVAL, ladder_systems, SUPABASE_URL, SUPABASE_KEY, TIME_SKEW_WARN_CD, TIME_SKEW_CHECK_CD, ladder_route_up, ladder_route_down

if TYPE_CHECKING: 
    import tksheet

AUTOCOMPLETE_DEBOUNCE_MS = 250

class JournalEventHandler(FileSystemEventHandler):
    def __init__(self, controller: 'CarrierController'):
        self.controller = controller
    def on_modified(self, event):
        if not event.is_directory and event.src_path.endswith('.log'):
            self.controller._schedule_journal_update()
    on_created = on_modified

class CarrierController:
    def __init__(self, root:Tk, model:CarrierModel, no_cache:bool=False):
        self.root = root
        self.model = model
        self.no_cache = no_cache
        self._ui_callbacks = Queue()
        self.root.after(0, self._drain_ui_callbacks)
        self.tray_icon = None
        self.notification_settings = {}
        self.notification_settings_carrier = {}
        self.webhook_handler = None
        self.webhook_handler_carrier = {}
        self.auth_handler = AuthHandler()
        menu_options: dict[str, list[MenuOption]] = {
            'jumps': [
                MenuOption('Copy name (ID)', self.menu_click_copy_name_callsign),
                MenuOption('Copy name (ID) and services', self.menu_click_copy_name_callsign_services),
                MenuOption('Inara System', self.button_click_inara_system), 
                MenuOption('Inara Carrier', self.button_click_inara_carrier),
            ],
            'services': [
                MenuOption('Copy name (ID) and services', self.menu_click_copy_name_callsign_services),
            ],
            'cmdr': [
                MenuOption('Inara System', self.button_click_inara_system_cmdr),
                MenuOption('Inara Station', self.button_click_inara_station_cmdr),
            ],
        }
        self.view = CarrierView(root, menu_options=menu_options)
        self.model.register_status_change_callback(self.status_change)
        self.model.register_music_change_callback(self.music_change)
        self.load_settings(getSettingsPath())
        self.timer_desp, self.report_text = getHumanizedExpectedJumpTimer()

        self.view.button_open_route.configure(command=self.button_click_open_route)
        self.view.button_get_hammer.configure(command=self.button_click_hammer)
        self.view.button_post_trade.configure(command=self.button_click_post_trade)
        self.view.button_manual_timer.configure(command=self.button_click_manual_timer)
        self.view.button_clear_timer.configure(command=self.button_click_clear_timer)
        self.view.button_post_departure.configure(command=self.button_click_post_departure)
        self.view.button_post_trade_trade.configure(command=self.button_click_post_trade_trade)
        self.view.button_trade_history.configure(command=self.button_click_trade_history)
        self.view.checkbox_filter_ghost_buys_var.trace_add('write', lambda *args: self.settings.set_config('Trade', 'filter_ghost_buys', value=self.view.checkbox_filter_ghost_buys_var.get()))
        self.view.button_load_note.configure(command=self.load_notes)
        self.view.button_save_notes.configure(command=self.save_notes)
        self.view.button_open_notes_file.configure(command=lambda: open_file(getNotesPath()))
        self.view.button_open_journal.configure(command=self.button_click_open_journal)
        self.view.button_open_journal_folder.configure(command=self.button_click_open_journal_folder)
        self.view.button_show_journal_paths.configure(command=self.button_click_show_journal_paths)
        self.view.button_check_updates.configure(command=lambda: self.check_app_update(notify_is_latest=True))
        self.view.button_reload_settings.configure(command=self.button_click_reload_settings)
        self.view.button_open_settings.configure(command=lambda: open_file(getSettingsPath()))
        self.view.button_reset_settings.configure(command=self.button_click_reset_settings)
        self.view.button_open_settings_dir.configure(command=lambda: open_file(getSettingsDir()))
        self.view.button_test_trade_post.configure(command=self.button_click_test_trade_post)
        self.view.button_test_wine_unload.configure(command=self.button_click_test_wine_unload)
        self.view.button_test_discord.configure(command=self.button_click_test_discord_webhook)
        self.view.button_test_discord_ping.configure(command=self.button_click_test_discord_webhook_ping)
        self.view.button_test_sound_jump_plotted.configure(command=self.button_click_test_sound_jump_plotted)
        self.view.button_test_sound_jump_completed.configure(command=self.button_click_test_sound_jump_completed)
        self.view.button_test_sound_jump_cancelled.configure(command=self.button_click_test_sound_jump_cancelled)
        self.view.button_test_sound_cooldown_finished.configure(command=self.button_click_test_sound_cooldown_finished)
        self.view.button_test_sound_stop.configure(command=self.button_click_test_sound_stop)
        self.view.button_clear_cache.configure(command=self.button_click_clear_cache)
        self.view.button_go_to_github.configure(command=lambda: open_new_tab(url='https://github.com/skywalker-elite/Elite-Dangerous-Carrier-Manager'))
        for event in ('<Button-1>', '<Return>'):
            self.view.label_report_to_fdev.bind(event, lambda _: open_new_tab(url='https://issues.frontierstore.net/issue-detail/72422'))
        self.view.button_check_time_skew.configure(command=lambda: self.check_time_skew(silent=False))
        self.view.checkbox_show_active_journals_var.trace_add('write', lambda *args: self.settings.set_config('UI', 'show_active_journals_tab', value=self.view.checkbox_show_active_journals_var.get()))
        self.view.checkbox_minimize_to_tray_var.trace_add('write', lambda *args: self.settings.set_config('UI', 'minimize_to_tray', value=self.view.checkbox_minimize_to_tray_var.get()))
        self.view.checkbox_minimize_to_tray.configure(command=lambda: self.setup_tray_icon())
        self.view.checkbox_enable_timer_reporting_var.trace_add('write', lambda *args: self.settings.set_config('timer_reporting', 'enabled', value=self.view.checkbox_enable_timer_reporting_var.get()))
        self.view.button_login.configure(command=self.button_click_login)
        self.view.button_verify_roles.configure(command=self.button_click_verify_roles)
        self.view.button_report_timer_history.configure(command=self.button_click_report_timer_history)
        self.view.button_timer_contributions.configure(command=self.button_click_timer_contributions)
        self.view.button_delete_account.configure(command=self.button_click_delete_account)
        self.route_views: dict[int, RouteView] = {}
        self.route_plotter_views: dict[int, RoutePlotterView] = {}
        self._route_plotter_autocomplete_request_ids: dict[tuple[int, str], int] = {}
        self._route_plotter_autocomplete_after_ids: dict[tuple[int, str], str] = {}
        self._route_plotter_system_search_results: dict[tuple[int, str], dict[str, dict[str, int | str]]] = {}
        self._route_plotter_selected_systems: dict[tuple[int, str], dict[str, int | str]] = {}
        self._route_plotter_plotting: dict[int, object] = {}
        self._route_import_progress_windows: dict[int, tuple[object, Any, Any]] = {}

        # initial load
        self.update_journals()

        self._observer = Observer()
        handler = JournalEventHandler(self)
        for jp in self.model.journal_paths:
            watch_dir = jp if os.path.isdir(jp) else os.path.dirname(jp)
            self._observer.schedule(handler, watch_dir, recursive=False)
        self._observer.daemon = True
        self._observer.start()

        # check time skew
        self.last_time_skew_check = datetime.min
        self.last_time_skew_warned = datetime.min
        self.time_skew_warning_suppressed = False
        self.time_checker = TimeChecker()
        self._executioner = ThreadPoolExecutor(max_workers=1)
        self.check_time_skew()

        self.set_current_version()
        self.redraw_fast()
        self.redraw_slow()
        threading.Thread(target=self.update_timer_stat_loop, daemon=True).start()
        self.view.update_table_active_journals(self.model.get_data_active_journals())
        # self._start_realtime_listener()
        self.check_app_update()
        self.minimize_hint_sent = False

        self.load_notes()

        # self.auto_set_ladder_route_all()

        if not self.model.dropout and not self.no_cache:
            self._start_cache_save_loop()

        if self.auth_handler.is_logged_in():
            self.on_sign_in(show_message=False)
        else:
            self.on_sign_out(show_message=False)

        self.auth_handler.register_auth_event_callback('SIGNED_IN', lambda: self._queue_ui_callback(self.on_sign_in))
        self.auth_handler.register_auth_event_callback('SIGNED_OUT', lambda: self._queue_ui_callback(self.on_sign_out))

        self.save_window_geometry_on_configure()

    def _schedule_journal_update(self):
        self._queue_ui_callback(self._schedule_journal_update_on_ui)

    def _schedule_journal_update_on_ui(self):
        # coalesce rapid events
        if getattr(self, '_journal_update_pending', False):
            return
        self._journal_update_pending = True
        self.view.root.after(0, self._perform_journal_update)

    def _queue_ui_callback(self, callback: Callable[..., Any], *args: Any, **kwargs: Any):
        self._ui_callbacks.put((callback, args, kwargs))

    def _drain_ui_callbacks(self):
        while True:
            try:
                callback, args, kwargs = self._ui_callbacks.get_nowait()
            except Empty:
                break
            try:
                callback(*args, **kwargs)
            except Exception:
                print(f'Error running UI callback:\n{traceback.format_exc()}')
        try:
            self.root.after(50, self._drain_ui_callbacks)
        except TclError:
            pass

    def _perform_journal_update(self):
        self._journal_update_pending = False
        self.update_journals()
        self.view.update_table_active_journals(self.model.get_data_active_journals())

    def set_current_version(self):
        self.view.label_version.configure(text=getCurrentVersion())
    
    def check_app_update(self, notify_is_latest:bool=False):
        if isUpdateAvailable():
            if isOnPrerelease():
                version_latest = getPrereleaseUpdateVersion()
            else:
                version_latest = getLatestVersion()
            prompt = f'New version available: {version_latest}\nGo to download?'
            if self.view.show_message_box_askyesno('Update Available', prompt):
                if isOnPrerelease():
                    url = f'https://github.com/skywalker-elite/Elite-Dangerous-Carrier-Manager/releases/tag/{version_latest}'
                else:
                    url = 'https://github.com/skywalker-elite/Elite-Dangerous-Carrier-Manager/releases/latest'
                open_new_tab(url=url)
        elif notify_is_latest:
            version_current = getCurrentVersion()
            self.view.show_message_box_info('No update available', f'You are using the latest version: {version_current}')
    
    def load_settings(self, settings_file:str):
        if not os.path.exists(settings_file):
            if settings_file == getSettingsDefaultPath():
                raise FileNotFoundError(f'Default settings file not found at {settings_file}')
            else:
                if self.view.show_message_box_askyesno('Settings file not found', 'Do you want to create a new settings file?'):
                    try:
                        makedirs(getAppDir(), exist_ok=True)
                    except Exception as e:
                        self.view.show_message_box_warning('Error', f'Could not create app directory:\n{e}')
                    try:
                        copyfile(getSettingsDefaultPath(), settings_file)
                    except Exception as e:
                        self.view.show_message_box_warning('Error', f'Could not copy default settings file:\n{e}')
                    if self.view.show_message_box_askyesno('Success!', 'Settings file created using default settings. \nDo you want to edit it now?'):
                        try:
                            open_file(settings_file)
                        except Exception as e:
                            self.view.show_message_box_warning('Error', f'Could not open settings file:\n{e}')
                        self.view.show_message_box_info('Waiting', 'Click OK when you are done editing and saved the file', grab_focus=False, topmost=False)
                else:
                    self.view.show_message_box_info('Settings', 'Using default settings')
                    settings_file=getSettingsDefaultPath()
        try:
            self.settings = Settings(settings_file=settings_file)
            if self.settings.auto_update_info:
                if self.view.show_message_box_askyesno('Settings file missing keys', "Your settings file is missing some keys, would you like to add them automatically with default values?\n" + "\n".join(self.settings.auto_update_info) + "\nNote: while your current settings will carry over, if you have custom comments or formatting in your settings.toml, those will be lost during the update. You may want to back up your current settings.toml before proceeding."):
                    try:
                        self.settings.merge_user_into_defaults()
                    except Exception as e:
                        self.view.show_message_box_warning('Error', f'Could not merge user settings into defaults:\n{e}')
                else:
                    self.view.show_message_box_info('Settings', 'Using default values for missing keys, but not updating settings file.\nThe warnings will continue to show until the missing keys are added to the settings file, either manually or by allowing the auto-update.')
            self.settings = Settings(settings_file=settings_file) # load again to apply any auto updates

        except tomlkit.exceptions.TOMLKitError as e:
            if settings_file == getSettingsDefaultPath():
                raise e
            else:
                self.view.show_message_box_warning('Settings file corrupted', f'Using default settings\n{e}')
                self.settings = Settings(settings_file=getSettingsDefaultPath())
        except SettingsValidationError as e:
            if settings_file == getSettingsDefaultPath():
                raise e
            else:
                self.view.show_message_box_warning('Settings file validation failed', f'{e}\nUsing default settings')
                self.settings = Settings(settings_file=getSettingsDefaultPath())
        finally:
            if self.settings.validation_warnings:
                self.view.show_message_box_warning('Settings file warnings', f'{"\n".join(self.settings.validation_warnings)}')
            self.notification_settings = dict(self.settings.get('notifications'))
            self.notification_settings.update(dict(self.settings.get('discord')))
            self.webhook_handler = DiscordWebhookHandler(self.notification_settings.get('webhook'), self.notification_settings.get('userID'))
            self.webhook_handler_public = DiscordWebhookHandler(self.notification_settings.get('webhook_public'), self.notification_settings.get('userID'))
            for override in self.settings.get('advanced', 'carrier_notification_overrides'):
                for callsign in override:
                    print(f'Applying notification overrides for carrier {callsign}')
                    print(override[callsign])
                    carrier_notification_settings = self.notification_settings.copy()
                    for key, value in override[callsign].items():
                        if key in carrier_notification_settings:
                            carrier_notification_settings[key] = value
                        elif key == 'notify_while_ignored':
                            # special case, not part of notification settings
                            pass
                        else:
                            print(f'Warning: unknown setting {key} in override for carrier {callsign}')
                            self.view.show_message_box_warning('Warning', f'Unknown setting {key} in override for carrier {callsign}')
                    self.notification_settings_carrier[callsign] = carrier_notification_settings
                    if carrier_notification_settings.get('webhook') != self.notification_settings.get('webhook') or carrier_notification_settings.get('userID') != self.notification_settings.get('userID'):
                        self.webhook_handler_carrier[callsign] = DiscordWebhookHandler(carrier_notification_settings.get('webhook'), carrier_notification_settings.get('userID'))
                        self.webhook_handler_carrier[callsign + '_public'] = DiscordWebhookHandler(carrier_notification_settings.get('webhook_public'), carrier_notification_settings.get('userID'))
            self.apply_settings_to_model()
            self.view.set_font_size(self.settings.get('font_size', 'UI'), self.settings.get('font_size', 'table'))
            self.root.geometry(self.settings.get('UI', 'window_size'))
            self.view.checkbox_filter_ghost_buys_var.set(self.settings.get('Trade', 'filter_ghost_buys'))
            self.view.checkbox_show_active_journals_var.set(self.settings.get('UI', 'show_active_journals_tab'))
            self.view.checkbox_minimize_to_tray_var.set(self.settings.get('UI', 'minimize_to_tray'))
            self.setup_tray_icon()

    def apply_settings_to_model(self):
        self.model.reset_ignore_list()
        self.model.reset_sfc_whitelist()
        self.model.add_sfc_whitelist(self.settings.get('squadron_carriers', 'whitelist'))
        self.model.add_ignore_list(self.settings.get('advanced', 'ignore_list'))
        self.model.reset_notify_while_ignored_list()
        for override in self.settings.get('advanced', 'carrier_notification_overrides'):
            for callsign in override:
                if override[callsign].get('notify_while_ignored', False):
                    self.model.add_notify_while_ignored_list(callsign)
        self.model.set_custom_order(self.settings.get('advanced', 'custom_order'))
        self.model.set_squadron_abbv_mapping(self.settings.get('name_customization', 'squadron_abbv'))
        self.model.read_journals() # re-read journals to apply ignore list and custom order
    
    def status_change(self, carrierID:int, status_old:str, status_new:str):
        # print(f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) status changed from {status_old} to {status_new}')
        callsign = self.model.get_callsign(carrierID)
        notification_settings = self.notification_settings_carrier.get(callsign, self.notification_settings)
        carrier_webhook_handler: DiscordWebhookHandler = self.webhook_handler_carrier.get(callsign, self.webhook_handler)
        carrier_webhook_handler_public: DiscordWebhookHandler = self.webhook_handler_carrier.get(callsign + '_public', self.webhook_handler_public)
        if status_new == 'jumping':
            # jump plotted
            # print(f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) plotted jump to {self.model.get_destination_system(carrierID)} body {self.model.get_destination_body(carrierID)}')
            if notification_settings.get('jump_plotted'):
                self._queue_ui_callback(self.view.show_non_blocking_info, 'Jump plotted', f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) plotted jump to {self.model.get_destination_system(carrierID, use_custom_name=True)} body {self.model.get_destination_body(carrierID)}')
            if notification_settings.get('jump_plotted_sound'):
                self.play_sound(notification_settings.get('jump_plotted_sound_file'))
            censor_mode = self.model.get_current_system(carrierID) in ['HD 105341','HIP 58832'] or self.model.get_destination_system(carrierID) in ['HD 105341','HIP 58832']
            if notification_settings.get('jump_plotted_discord'):
                carrier_webhook_handler.send_jump_status_embed(
                    status='jump_plotted', name=self.model.get_name(carrierID), callsign=self.model.get_callsign(carrierID), 
                    current_system=self.model.get_current_system(carrierID, use_custom_name=True), current_body=self.model.get_current_body(carrierID),
                    other_system=self.model.get_destination_system(carrierID, use_custom_name=True), other_body=self.model.get_destination_body(carrierID),
                    timestamp=None if censor_mode else self.model.get_departure_hammer_countdown(carrierID), ping=notification_settings.get('jump_plotted_discord_ping'))
            if notification_settings.get('jump_plotted_discord_public'):
                if not censor_mode:
                    carrier_webhook_handler_public.send_jump_status_embed(
                        status='jump_plotted', name=self.model.get_name(carrierID), callsign=self.model.get_callsign(carrierID), 
                        current_system=self.model.get_current_system(carrierID, use_custom_name=True), current_body=self.model.get_current_body(carrierID),
                        other_system=self.model.get_destination_system(carrierID, use_custom_name=True), other_body=self.model.get_destination_body(carrierID),
                        timestamp=self.model.get_departure_hammer_countdown(carrierID), ping=notification_settings.get('jump_plotted_discord_public_ping'))
            if self.settings.get('timer_reporting', 'enabled'):
                self.report_jump_timer(carrierID)
        elif status_new == 'cool_down':
            # jump completed
            # print(f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) has arrived at {self.model.get_current_system(carrierID)} body {self.model.get_current_body(carrierID)}')
            self._queue_ui_callback(self._update_route_after_jump, carrierID)
            if notification_settings.get('jump_completed'):
                self._queue_ui_callback(self.view.show_non_blocking_info, 'Jump completed', f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) has arrived at {self.model.get_current_system(carrierID, use_custom_name=True)} body {self.model.get_current_body(carrierID)}')
            if notification_settings.get('jump_completed_sound'):
                self.play_sound(notification_settings.get('jump_completed_sound_file'))
            censor_mode = self.model.get_current_system(carrierID) in ['HD 105341','HIP 58832'] or self.model.get_previous_system(carrierID) in ['HD 105341','HIP 58832']
            if notification_settings.get('jump_completed_discord'):
                carrier_webhook_handler.send_jump_status_embed(
                    status='jump_completed', name=self.model.get_name(carrierID), callsign=self.model.get_callsign(carrierID), 
                    current_system=self.model.get_current_system(carrierID, use_custom_name=True), current_body=self.model.get_current_body(carrierID),
                    other_system=self.model.get_previous_system(carrierID, use_custom_name=True), other_body=self.model.get_previous_body(carrierID),
                    timestamp=self.model.get_cooldown_hammer_countdown(carrierID), ping=notification_settings.get('jump_completed_discord_ping'))
            if notification_settings.get('jump_completed_discord_public'):
                if not censor_mode:
                    carrier_webhook_handler_public.send_jump_status_embed(
                        status='jump_completed', name=self.model.get_name(carrierID), callsign=self.model.get_callsign(carrierID), 
                        current_system=self.model.get_current_system(carrierID, use_custom_name=True), current_body=self.model.get_current_body(carrierID),
                        other_system=self.model.get_previous_system(carrierID, use_custom_name=True), other_body=self.model.get_previous_body(carrierID),
                        timestamp=self.model.get_cooldown_hammer_countdown(carrierID), ping=notification_settings.get('jump_completed_discord_public_ping'))
        elif status_new == 'cool_down_cancel':
            # jump cancelled
            # print(f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) cancelled a jump')
            if notification_settings.get('jump_cancelled'):
                self._queue_ui_callback(self.view.show_non_blocking_info, 'Jump cancelled', f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) cancelled a jump')
            if notification_settings.get('jump_cancelled_sound'):
                self.play_sound(notification_settings.get('jump_cancelled_sound_file'))
            censor_mode = self.model.get_current_system(carrierID) in ['HD 105341','HIP 58832'] or self.model.get_previous_system(carrierID) in ['HD 105341','HIP 58832']
            if notification_settings.get('jump_cancelled_discord'):
                carrier_webhook_handler.send_jump_status_embed(
                    status='jump_cancelled', name=self.model.get_name(carrierID), callsign=self.model.get_callsign(carrierID), 
                    current_system=self.model.get_current_system(carrierID, use_custom_name=True), current_body=self.model.get_current_body(carrierID),
                    other_system=None, other_body=None,
                    timestamp=self.model.get_cooldown_cancel_hammer_countdown(carrierID), ping=notification_settings.get('jump_cancelled_discord_ping'))
            if notification_settings.get('jump_cancelled_discord_public'):
                if not censor_mode:
                    carrier_webhook_handler_public.send_jump_status_embed(
                        status='jump_cancelled', name=self.model.get_name(carrierID), callsign=self.model.get_callsign(carrierID), 
                        current_system=self.model.get_current_system(carrierID, use_custom_name=True), current_body=self.model.get_current_body(carrierID),
                        other_system=None, other_body=None,
                        timestamp=self.model.get_cooldown_cancel_hammer_countdown(carrierID), ping=notification_settings.get('jump_cancelled_discord_public_ping'))
        elif status_new == 'idle' and status_old == 'jumping':
            # A suspended app can miss the entire cooldown of a jump or a cancellation.
            carrier = self.model.get_carriers()[carrierID]
            departure = carrier['latest_depart']
            cancellation = carrier['last_cancel']
            if departure is not None and (cancellation is None or departure > cancellation['timestamp']):
                self._queue_ui_callback(self._update_route_after_jump, carrierID)
        elif status_new == 'idle' and status_old in ['cool_down', 'cool_down_cancel']:
            # cool down complete
            # print(f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) has finished cool down and is ready to jump')
            if notification_settings.get('cooldown_finished'):
                self._queue_ui_callback(self.view.show_non_blocking_info, 'Cool down complete', f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) has finished cool down and is ready to jump')
            if notification_settings.get('cooldown_finished_sound'):
                self.play_sound(notification_settings.get('cooldown_finished_sound_file'))
            censor_mode = self.model.get_current_system(carrierID) in ['HD 105341','HIP 58832']
            if notification_settings.get('cooldown_finished_discord'):
                carrier_webhook_handler.send_jump_status_embed(
                    status='cooldown_finished', name=self.model.get_name(carrierID), callsign=self.model.get_callsign(carrierID), 
                    current_system=self.model.get_current_system(carrierID, use_custom_name=True), current_body=self.model.get_current_body(carrierID),
                    other_system=None, other_body=None,
                    timestamp=self.model.get_cooldown_hammer_countdown(carrierID) if status_old == 'cool_down' else self.model.get_cooldown_cancel_hammer_countdown(carrierID) if status_old == 'cool_down_cancel' else None, 
                    ping=notification_settings.get('cooldown_finished_discord_ping'))
            if notification_settings.get('cooldown_finished_discord_public'):
                if not censor_mode:
                    carrier_webhook_handler_public.send_jump_status_embed(
                        status='cooldown_finished', name=self.model.get_name(carrierID), callsign=self.model.get_callsign(carrierID), 
                        current_system=self.model.get_current_system(carrierID, use_custom_name=True), current_body=self.model.get_current_body(carrierID),
                        other_system=None, other_body=None,
                        timestamp=self.model.get_cooldown_hammer_countdown(carrierID) if status_old == 'cool_down' else self.model.get_cooldown_cancel_hammer_countdown(carrierID) if status_old == 'cool_down_cancel' else None, 
                        ping=notification_settings.get('cooldown_finished_discord_public_ping'))

    def play_sound(self, sound_file:str, block:bool=False):
        if path.exists(sound_file):
            self.sound = playsound(sound_file, block=block)
        else:
            self._queue_ui_callback(self.view.show_message_box_warning, 'Error', f'Sound file {sound_file} not found')

    def button_click_reload_settings(self):
        try:
            self.load_settings(getSettingsPath())
            self.view.show_message_box_info('Success!', 'Settings reloaded')
        except Exception as e:
            self.view.show_message_box_warning('Error', f'Error while reloading settings\n{traceback.format_exc()}')
    
    def button_click_reset_settings(self):
        if self.view.show_message_box_askyesno('Reset settings', 'Do you want to reset the settings to default?'):
            try:
                copyfile(getSettingsDefaultPath(), getSettingsPath())
                self.load_settings(getSettingsPath())
                self.view.show_message_box_info('Success!', 'Settings reset to default')
            except Exception as e:
                self.view.show_message_box_warning('Error', f'Error while resetting settings\n{traceback.format_exc()}')
    
    def update_tables_fast(self, now):
        self.model.update_carriers(now)
        self.view.update_table_jumps(self.model.get_data(now), self.model.get_rows_pending_decom())
    
    def update_tables_slow(self, now):
        pending_decom = self.model.get_rows_pending_decom()
        self.view.update_table_finance(self.model.get_data_finance(), pending_decom)
        self.view.update_table_trade(*self.model.get_data_trade(filter_ghost_buys=self.view.checkbox_filter_ghost_buys_var.get())) #TODO: reduce update rate for performance
        self.view.update_table_services(self.model.get_data_services(), pending_decom) #TODO: reduce update rate for performance
        self.view.update_table_cmdr(self.model.get_data_cmdr()) #TODO: reduce update rate for performance
        self.view.update_table_misc(self.model.get_data_misc(), pending_decom) #TODO: reduce update rate for performance

    def update_time(self, now):
        self.view.update_time(now.strftime('%H:%M:%S'))

    def update_timer_stat_loop(self):
        while True:
            try:
                self.update_timer_stat()
            except Exception:
                # Keep the last good stats and retry after the normal interval.
                print(f'Error updating timer stats:\n{traceback.format_exc()}')
            time.sleep(UPDATE_INTERVAL_TIMER_STATS / 1000)

    def update_timer_stat(self):
        self.timer_desp, self.report_text = getHumanizedExpectedJumpTimer()
    
    def update_journals(self):
        try:
            self.model.read_journals()  # Re-read journals and update model's data
        except Exception as e:
            if self.view.show_message_box_askretrycancel('Error', f'An error occurred during journal update\n{traceback.format_exc()}'):
                self.view.root.after(UPDATE_INTERVAL, self.update_journals)
            else:
                self.view.root.destroy()
    
    def check_time_skew(self, silent: bool = True):
        if datetime.now() - self.last_time_skew_check < TIME_SKEW_CHECK_CD and silent:
            return
        if datetime.now() - self.last_time_skew_warned < TIME_SKEW_WARN_CD and silent:
            return
        if self.time_skew_warning_suppressed and silent:
            return
        if not silent:
            progress_win, progress_bar = self.view.show_indeterminate_progress_bar('Checking time skew', 'Checking system time against game server...')
        future_skew = self._executioner.submit(self.time_checker.check_and_warn)
        def handle_skew_result(future):
            if not silent:
                    progress_win.destroy()
            try:
                warn, message = future.result()
                if warn:
                    if silent:
                        self.time_skew_warning_suppressed = self.view.show_message_box_warning_checkbox('Time Skew Warning', message, 'Don\'t show this warning again for the rest of this session', checkbox_value=self.time_skew_warning_suppressed)
                    else:
                        self.view.show_message_box_warning('Time Skew Warning', message)
                    self.last_time_skew_warned = datetime.now()
                elif not silent:
                    self.view.show_message_box_info('Time Skew Check', message)
                self.last_time_skew_check = datetime.now()
            except Exception as e:
                print(f'Error checking time skew: {e}')
                if not silent:
                    self.view.show_message_box_warning('Time Skew Check Error', f'Error checking time skew:\n{e}')

        future_skew.add_done_callback(lambda future: self._queue_ui_callback(handle_skew_result, future))
    
    def button_click_hammer(self):
        selected_row = self.get_selected_row()
        if selected_row is not None:
            carrierID = self.model.sorted_ids_display()[selected_row]
            carrier_name = self.model.get_name(carrierID)
            carrier_callsign = self.model.get_callsign(carrierID)
            hammer_countdown = self.model.get_departure_hammer_countdown(carrierID)
            if hammer_countdown is not None:
                timestamp = datetime.fromtimestamp(int(''.join(c for c in hammer_countdown if c.isdigit())), timezone.utc)
                self.copy_to_clipboard(hammer_countdown, 'Success!', f'Hammertime countdown for {carrier_name} ({carrier_callsign}) ({naturaltime(timestamp)}) copied!')
            else:
                self.view.show_message_box_warning('Error', f'No jump data found for {carrier_name} ({carrier_callsign})')
        else:
            hammer_countdown = getHammerCountdown(datetime64(datetime.now(timezone.utc).replace(tzinfo=None)))
            self.copy_to_clipboard(hammer_countdown, 'Success!', f'No carrier selected, hammertime countdown for current time copied!')

    def button_click_post_trade(self):
        selected_row = self.get_selected_row()
        self.handle_post_trade_logic(selected_row, self.model.sorted_ids_display(), self.view.sheet_jumps)

    def button_click_post_trade_trade(self):
        selected_row = self.get_selected_row(sheet=self.view.sheet_trade)
        self.handle_post_trade_logic(selected_row, self.model.trade_carrierIDs, self.view.sheet_trade)

    def handle_post_trade_logic(self, selected_row: int, carrier_ids: list[int], sheet: 'tksheet.Sheet'):
        if selected_row is not None:
            carrierID = carrier_ids[selected_row]
            carrier_name = self.model.get_name(carrierID)
            system = self.model.get_current_or_destination_system(carrierID)
            carrier_callsign = self.model.get_callsign(carrierID)
            docking, notorious = self.model.generate_info_docking_perm(carrierID)
            if docking not in ['All', 'Unknown']:
                self.view.show_message_box_warning('Warning', f'{carrier_name} ({carrier_callsign}) has docking permission set to {docking}, haulers may not be able to dock')
            if notorious == 'No':
                self.view.show_message_box_warning('Warning', f'{carrier_name} ({carrier_callsign}) does not allow notorious cmdrs, haulers may not be able to dock')
            
            if sheet.name == 'sheet_trade':
                trade_type, amount, commodity, price = self.view.sheet_trade.data[selected_row][1:5]
                trade_type = trade_type.lower()
                amount = float(amount.replace(',',''))
                amount = round(amount / 500) * 500 / 1000
                if amount % 1 == 0:
                    amount = int(amount)
                order: tuple[str, str, int | float, int] = (trade_type, commodity, amount, price)
            elif sheet.name == 'sheet_jumps':
                order = self.model.get_formatted_largest_order(carrierID=carrierID)
            else:
                raise RuntimeError(f'Unexpected sheet name: {sheet.name}')

            if system == 'HIP 58832':
                self.handle_peak_trade_logic(carrierID, carrier_name, system, carrier_callsign, order)
            elif system == 'Col 285 Sector YF-D c13-18' and order is not None and order[0] == 'loading' and order[1] == 'Wine' and getCruiseStatus() != 'channels_closed':
                self.handle_N16_trade_logic(carrierID, carrier_name, system, carrier_callsign, order)
            else:
                if order is not None:
                    trade_type, commodity, amount, price = order
                    try:
                        stations, pad_sizes, market_ids, market_updated = getStations(sys_name=system)
                    except EDSMError as e:
                        self.view.show_message_box_warning('Error', f'Error fetching station data: {e}')
                        return
                    L = [i for i, ps in enumerate(pad_sizes) if ps == 'L']
                    M = [i for i, ps in enumerate(pad_sizes) if ps == 'M']
                    stations = [stations[i] for i in L + M]
                    pad_sizes = [pad_sizes[i] for i in L + M]
                    market_ids = [market_ids[i] for i in L + M]
                    market_updated = [market_updated[i] for i in L + M]
                    if len(stations) > 0:
                        trade_post_view = TradePostView(self.view.root, carrier_name=carrier_name, trade_type=trade_type, commodity=commodity, stations=stations, pad_sizes=pad_sizes, system=system, amount=amount, market_ids=market_ids, market_updated=market_updated, price=price)
                        trade_post_view.button_post.configure(command=lambda: self.button_click_post(trade_post_view=trade_post_view, carrier_name=carrier_name, carrier_callsign=carrier_callsign, trade_type=trade_type, commodity=commodity, system=system, amount=amount))
                    else:
                        self.view.show_message_box_warning('No station', f'There are no stations in this system ({system})')
                else:
                    self.view.show_message_box_warning('No trade order', f'There is no trade order set for {carrier_name} ({carrier_callsign})')
        else:
            self.view.show_message_box_warning('Warning', f'please select one {"carrier" if sheet.name == "sheet_jumps" else "trade"} and one {"carrier" if sheet.name == "sheet_jumps" else "trade"} only!')

    def handle_peak_trade_logic(self, carrierID: int, carrier_name: str, system: str, carrier_callsign: str, order: tuple[str, str, int | float, int]|None):
        body_id = self.model.get_current_or_destination_body_id(carrierID=carrierID)
        planetary_body = {0: 'Star', 1: 'Planet 1', 2: 'Planet 2', 3: 'Planet 3', 4: 'Planet 4', 5: 'Planet 5', 16: 'Planet 6'}.get(body_id, None) # Yes, the body_id of Planet 6 is 16, don't ask me why
        if planetary_body is not None:
            timed_unload = self.view.show_message_box_askyesno('Timed unload?', 'Is this a timed unload? (Please follow STC instructions)')
            post_string = self.generate_wine_unload_post_string(carrier_callsign=carrier_callsign, planetary_body=planetary_body, timed_unload=timed_unload)
            self.copy_to_clipboard(post_string, 'It\'s wine o\'clock', f'{"Timed" if timed_unload else "Wine"} unload command copied')
            if order is None or (order[0] != 'unloading' or order[1] != 'Wine'): # no wine unload order
                if not timed_unload:
                    self.view.show_message_box_warning('Warning', 'You have not opened the market yet!\nMake sure to open the market before running the unload command!')
            else:
                if timed_unload:
                    self.view.show_message_box_warning('Warning', 'You have already opened the market!\nYou should close the market now and open it when it\'s time to unload.')
                _, _, _, price = order
                if not 21500 < price < 22500:
                    self.view.show_message_box_warning('Price warning', f'You are selling wine at a non-standard price ({price:,} Cr/ton)\nMake sure to follow the guidelines!')

    def handle_N16_trade_logic(self, carrierID: int, carrier_name: str, system: str, carrier_callsign: str, order: tuple[str, str, int | float, int]|None):
        order_trit = self.model.get_formatted_largest_order(carrierID=carrierID, filter_commodity='Tritium', in_tons=True)
        if order_trit is not None and order_trit[0] == 'loading' and order_trit[1] == 'Tritium':
            trit_amount = order_trit[2]
        else:
            trit_amount = None
        post_string = self.generate_wine_load_post_string(carrier_callsign=carrier_callsign, trit_amount=trit_amount)
        self.copy_to_clipboard(post_string, 'Wine load command copied', 'Wine load command copied')

    def button_click_post(self, trade_post_view: TradePostView, carrier_name:str, carrier_callsign:str, trade_type:str, commodity:str, system:str, amount:int|float):
        station = trade_post_view.cbox_stations.get()
        profit = trade_post_view.cbox_profit.get()
        pad_size = trade_post_view.cbox_pad_size.get()
        match pad_size:
            case 'L':
                pad_size = 'Large'
                pad_size_short = 'L'
            case 'M':
                pad_size = 'Medium'
                pad_size_short = 'M'
            case _:
                raise RuntimeError(f'Unexpected pad_size: {pad_size}')

        match trade_type:
            case 'loading':
                trade_type = 'load'
                trading_type = 'loading'
                demand_supply = 'demand'
                to_from = 'from'
            case 'unloading':
                trade_type = 'unload'
                trading_type = 'unloading'
                demand_supply = 'supply'
                to_from = 'to'
            case _:
                raise RuntimeError(f'Unexpected trade_type: {trade_type}')

        post_string = self.generate_trade_post_string(
            trade_type=trade_type,
            trading_type=trading_type,
            carrier_name=carrier_name,
            carrier_callsign=carrier_callsign,
            commodity=commodity,
            system=system,
            station=station,
            profit=profit,
            pad_size=pad_size,
            pad_size_short=pad_size_short,
            demand_supply=demand_supply,
            amount=amount,
            to_from=to_from
        )
        self.copy_to_clipboard(post_string, None, None, on_success=lambda: trade_post_view.popup.destroy())

    def generate_trade_post_string(self, trade_type:str, trading_type:str, carrier_name:str, carrier_callsign:str, commodity:str, system:str, station:str, profit:str, pad_size:str, pad_size_short:str, demand_supply:str, amount:int|float, to_from:str) -> str:
        s = Template(self.settings.get('post_format', 'trade_post_string'))
        post_string = s.safe_substitute(
            trade_type=trade_type,
            trading_type=trading_type,
            carrier_name=carrier_name,
            carrier_callsign=carrier_callsign,
            commodity=commodity,
            system=system,
            station=station,
            profit=profit,
            pad_size=pad_size,
            pad_size_short=pad_size_short,
            demand_supply=demand_supply,
            amount=amount,
            to_from=to_from
        )
        return post_string
    
    def button_click_trade_history(self):
        selected_carrier = self.view.show_dropdown_popup('Trade History', 'Select carrier:', [f'{self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)})' for carrierID in self.model.sorted_ids_display()])
        if selected_carrier is not None:
            carrierID = list(self.model.sorted_ids_display())[selected_carrier]
            carrier_name = self.model.get_name(carrierID)
            data=self.model.get_trade_history(carrierID=carrierID)
            data_loads = data[data['Trade Type'] == 'Loading']
            data_unloads = data[data['Trade Type'] == 'Unloading']
            count = f'Total {len(data):,} orders, {len(data_loads):,} loads and {len(data_unloads):,} unloads'
            amount = f'Total {data["Amount"].apply(lambda x: int(x.replace(",", ""))).sum():,} tons, {data_loads["Amount"].apply(lambda x: int(x.replace(",", ""))).sum():,}t loads and {data_unloads["Amount"].apply(lambda x: int(x.replace(",", ""))).sum():,}t unloads'
            value = f'Order value {sum(int(row[3].replace(",", "")) * int(row[5].replace(",", "")) for row in data.values.tolist()):,} cr, {sum(int(row[3].replace(",", "")) * int(row[5].replace(",", "")) for row in data_loads.values.tolist()):,} cr loads and {sum(int(row[3].replace(",", "")) * int(row[5].replace(",", "")) for row in data_unloads.values.tolist()):,} cr unloads'
            total = f'Total\n{len(data):,} orders\n{data["Amount"].apply(lambda x: int(x.replace(",", ""))).sum():,} tons\n{sum(int(row[3].replace(",", "")) * int(row[5].replace(",", "")) for row in data.values.tolist()):,} cr value'
            loads = f'Loads\n{len(data_loads):,} orders\n{data_loads["Amount"].apply(lambda x: int(x.replace(",", ""))).sum():,} tons\n{sum(int(row[3].replace(",", "")) * int(row[5].replace(",", "")) for row in data_loads.values.tolist()):,} cr value'
            unloads = f'Unloads\n{len(data_unloads):,} orders\n{data_unloads["Amount"].apply(lambda x: int(x.replace(",", ""))).sum():,} tons\n{sum(int(row[3].replace(",", "")) * int(row[5].replace(",", "")) for row in data_unloads.values.tolist()):,} cr value'
            window_size = re.split(r'[+-]', self.settings.get('UI', 'window_size'), maxsplit=1)[0]
            trade_history_view = TradeHistoryView(self.view.root, data=data.values.tolist(), total=total, loads=loads, unloads=unloads, carrier_name=carrier_name, window_size=window_size)
            trade_history_view.button_export_csv.configure(command=lambda: self.save_df_as_csv(data, file_name=f'trade_history_{carrier_name}.csv'))

    def save_df_as_csv(self, data: pd.DataFrame, file_name: str=None):
        file_path = filedialog.asksaveasfilename(defaultextension='.csv', filetypes=[('CSV files', '*.csv')], initialfile=file_name, title='Save trade history as CSV', parent=self.view.root)
        if file_path:
            try:
                data.to_csv(file_path, index=False)
            except Exception as e:
                self.view.show_message_box_warning('Error', f'Error while saving CSV file:\n{e}')
            else:
                self.view.show_message_box_info('Success!', f'Trade history exported to {file_path}')

    def load_notes(self):
        if not path.exists(getNotesPath()):
            df_notes = pd.DataFrame([(self.model.get_name(carrierID), self.model.get_callsign(carrierID), '') for carrierID in self.model.sorted_ids_display()], columns=['Carrier Name', 'Carrier ID', 'Note'])
            df_notes.to_csv(getNotesPath(), index=False)
        df_notes = pd.read_csv(getNotesPath())
        if 'Carrier Name' not in df_notes.columns or 'Carrier ID' not in df_notes.columns or 'Note' not in df_notes.columns:
            self.view.button_save_notes.configure(state='disabled')
            self.view.sheet_notes.unbind("<<SheetModified>>")
            self.view.show_message_box_warning('Error loading notes', 'Notes CSV file must contain "Carrier Name", "Carrier ID", and "Note" columns\nNotes are disabled until this is resolved to avoid data loss. Please correct the notes CSV file and reload the notes.')
            return
        df_notes['Note'] = df_notes['Note'].fillna('')
        for carrierID in self.model.sorted_ids_display():
            if self.model.get_callsign(carrierID) not in df_notes['Carrier ID'].values:
                # print(f'Adding note for {self.model.get_name(carrierID)}')
                new_row = {'Carrier Name': self.model.get_name(carrierID), 'Carrier ID': self.model.get_callsign(carrierID), 'Note': ''}
                df_notes = pd.concat([df_notes, pd.DataFrame([new_row])], ignore_index=True)
        unknown_carriers = []
        update_needed = False
        for n_id in df_notes['Carrier ID'].values:
            carrierID = self.model.get_id_by_callsign(n_id)
            if carrierID is None:
                unknown_carriers.append(n_id)
            else:
                assert self.model.get_callsign(carrierID) == n_id, f'Carrier ID mismatch: expected {n_id}, got {self.model.get_callsign(carrierID)}'
                if self.model.get_name(carrierID) != df_notes.loc[df_notes['Carrier ID'] == n_id, 'Carrier Name'].values[0]:
                    # print(f'Updating carrier name for {n_id} to {self.model.get_name(carrierID)}')
                    df_notes.loc[df_notes['Carrier ID'] == n_id, 'Carrier Name'] = self.model.get_name(carrierID)
                    update_needed = True

        if unknown_carriers:
            self.view.button_save_notes.configure(state='disabled')
            self.view.sheet_notes.unbind("<<SheetModified>>")
            self.view.show_message_box_warning('Error loading notes', f'Unknown carriers found in notes: {", ".join(unknown_carriers)}\nNotes are disabled until this is resolved to avoid data loss. Please remove or correct the unknown carriers in the notes CSV file and reload the notes.')
        else:
            # print('Notes loaded successfully')
            # print(df_notes)
            self.view.button_save_notes.configure(state='normal')
            self.view.sheet_notes.bind("<<SheetModified>>", lambda e: self.save_notes_auto())
            sorted_notes = df_notes.set_index('Carrier ID').loc[[self.model.get_callsign(carrierID) for carrierID in self.model.sorted_ids_display()]].reset_index()
            self.view.update_table_notes(sorted_notes[['Carrier Name', 'Carrier ID', 'Note']].values.tolist())
            if update_needed:
                self.save_notes_auto()

    def save_notes(self):
        notes_data = self.view.sheet_notes.get_sheet_data()
        # print('Saving notes:')
        # print(notes_data)
        df_notes = pd.DataFrame(notes_data, columns=['Carrier Name', 'Carrier ID', 'Note'])
        try:
            df_notes.to_csv(getNotesPath(), index=False)
        except PermissionError:
            self.view.show_message_box_warning('Error', 'Permission denied while saving notes file. Please close the file if it is open in another program and try again.')
        except Exception as e:
            self.view.show_message_box_warning('Error', f'Error while saving notes file:\n{e}')
        else:
            self.view.button_save_notes.configure(text='Saved at ' + datetime.now().strftime('%x %X'))

    @debounce(1)  # Debounce for 1 second
    def save_notes_auto(self):
        self.save_notes()

    def generate_wine_unload_post_string(self, carrier_callsign:str, planetary_body:str, timed_unload:bool=False) -> str:
        if not timed_unload:
            s = Template(self.settings.get('post_format', 'wine_unload_string'))
            post_string = s.safe_substitute(carrier_callsign=carrier_callsign, planetary_body=planetary_body)
        else:
            s = Template(self.settings.get('post_format', 'wine_unload_timed_string'))
            post_string = s.safe_substitute(carrier_callsign=carrier_callsign, planetary_body=planetary_body)
        return post_string
    
    def generate_wine_load_post_string(self, carrier_callsign:str, trit_amount: int | None = None) -> str:
        t = self.settings.get('post_format', 'wine_load_string')
        if trit_amount is not None:
            t += self.settings.get('post_format', 'wine_load_string_trit')
        s = Template(t)
        post_string = s.safe_substitute(carrier_callsign=carrier_callsign, trit_amount=trit_amount)
        return post_string

    def copy_to_clipboard(self, text: str, success_title: str|None=None, success_message: str|None=None, on_success: Callable[[], None]|None=None):
        try:
            pyperclip.copy(text)
        except pyperclip.PyperclipException as e:
            self.view.show_message_box_warning('Error', f'Error while copying to clipboard\n{e}')
        else:
            if success_title and success_message:
                self.view.show_message_box_info(success_title, success_message)
            if on_success:
                on_success()

    def button_click_test_trade_post(self):
        from config import test_trade_data
        try:
            post_string = self.generate_trade_post_string(**test_trade_data)
        except Exception as e:
            self.view.show_message_box_warning('Error', f'Error while generating trade post string\n{e}')
        else:
            self.copy_to_clipboard(post_string, 'Generated!', f'This is what your trade post looks like:\n{post_string}\n\nIt has been copied to your clipboard as well')

    def button_click_test_wine_unload(self):
        from config import test_wine_unload_data
        try:
            post_string = self.generate_wine_unload_post_string(**test_wine_unload_data)
        except Exception as e:
            self.view.show_message_box_warning('Error', f'Error while generating wine unload post string\n{e}')
        else:
            self.copy_to_clipboard(post_string, 'Generated!', f'This is what your wine unload post looks like:\n{post_string}\n\nIt has been copied to your clipboard as well')

    def button_click_test_discord_webhook(self):
        try:
            self.webhook_handler.send_message_with_embed('Test', 'If you see this, the webhook is working')
        except Exception as e:
            self.view.show_message_box_warning('Error', f'Error while sending discord webhook\n{e}')
        else:
            self.view.show_message_box_info('Success!', 'Test message sent to discord')

    def button_click_test_discord_webhook_ping(self):
        try:
            self.webhook_handler.send_message_with_embed('', '', image_url='https://c.tenor.com/HwA2vshx6AgAAAAd/tenor.gif', ping=True)
        except Exception as e:
            self.view.show_message_box_warning('Error', f'Error while sending discord ping\n{e}')
        else:
            self.view.show_message_box_info('Success!', 'Test message sent to discord with ping')

    def button_click_test_sound_jump_plotted(self):
        self.play_sound(self.notification_settings.get('jump_plotted_sound_file'), block=False)

    def button_click_test_sound_jump_completed(self):
        self.play_sound(self.notification_settings.get('jump_completed_sound_file'), block=False)
    
    def button_click_test_sound_jump_cancelled(self):
        self.play_sound(self.notification_settings.get('jump_cancelled_sound_file'), block=False)

    def button_click_test_sound_cooldown_finished(self):
        self.play_sound(self.notification_settings.get('cooldown_finished_sound_file'), block=False)

    def button_click_test_sound_stop(self):
        if hasattr(self, 'sound'):
            self.sound.stop()
        else:
            self.view.show_message_box_warning('Error', 'No sound is currently playing')
    
    def button_click_manual_timer(self):
        selected_row = self.get_selected_row()
        if selected_row is not None:
            if getattr(self, 'manual_timer_view', None) is not None:
                self.manual_timer_view.popup.destroy()
                self.manual_timer_view = None
            carrierID = self.model.sorted_ids_display()[selected_row]
            self.manual_timer_view = ManualTimerView(self.view.root, carrierID=carrierID)
            reg = self.manual_timer_view.popup.register(checkTimerFormat)
            self.manual_timer_view.entry_timer.configure(validate='focusout', validatecommand=(reg, '%s'))
            self.manual_timer_view.button_post.configure(command=self.button_click_manual_timer_post)
        else:
            self.view.show_message_box_warning('Warning', 'Please select one carrier and one carrier only!')
    
    def button_click_clear_timer(self):
        selected_rows = self.get_selected_row(allow_multiple=True)
        if selected_rows is not None:
            for row in selected_rows:
                carrierID = self.model.sorted_ids_display()[row]
                if carrierID in self.model.manual_timers:
                    self.model.manual_timers.pop(carrierID)
        else:
            self.view.show_message_box_warning('Warning', 'Please select at least one carrier!')

    def button_click_manual_timer_post(self):
        if self.manual_timer_view.entry_timer.validate():
            carrierID = self.manual_timer_view.carrierID
            timer = self.manual_timer_view.entry_timer.get()
            timer = datetime.strptime(timer, '%H:%M:%S').replace(tzinfo=timezone.utc).time()
            timer = datetime.combine(datetime.now(timezone.utc).date(), timer, tzinfo=timezone.utc)
            now_utc = datetime.now(timezone.utc)
            if timer < now_utc:
                timer += timedelta(days=1)
            if timer - now_utc > timedelta(days=1):
                timer -= timedelta(days=1)
            assert timer > now_utc, f'Timer must be in the future, {timer}, {now_utc}'
            assert timer - now_utc < timedelta(days=1), f'Timer must be within 24 hours, {timer}, {now_utc}'
            if timer - now_utc > timedelta(hours=1, minutes=15):
                if not self.view.show_message_box_askyesno('Warning', 'Timer set more than 1 hour 15 minutes in the future, are you sure?'):
                    self.manual_timer_view.popup.focus_force()
                    self.manual_timer_view.entry_timer.focus()
                    return
            if len(self.model.manual_timers) == 0:
                self.view.root.after(REMIND_INTERVAL, self.check_manual_timer)
            self.model.manual_timers[carrierID] = {'time': timer, 'reminded': False, 'plot_warned': False}
            self.manual_timer_view.popup.destroy()
            self.check_time_skew(silent=True)
    
    def button_click_post_departure(self):
        selected_row = self.get_selected_row()
        if selected_row is not None:
            carrierID = self.model.sorted_ids_display()[selected_row]
            system_current = self.model.get_current_system(carrierID=carrierID)
            system_dest = self.model.get_destination_system(carrierID=carrierID)
            carrier_name = self.model.get_name(carrierID)
            carrier_callsign = self.model.get_callsign(carrierID)
            hammer_countdown = self.model.get_departure_hammer_countdown(carrierID)
            if system_dest is not None:
                if system_dest in ['HIP 57784','HD 104495','HD 105341','HIP 58832'] and system_current in ['HIP 57784','HD 104495','HD 105341','HIP 58832']:
                    system_dest = f'{ladder_systems[system_dest]} ({system_dest})'
                    system_current = f'{ladder_systems[system_current]} ({system_current})'
                    # /wine_carrier_departure carrier_id:xxx-xxx departure_location:Gali arrival_location:N2 departing_at:<t:1733359620>
                    s = f'/wine_carrier_departure carrier_id:{carrier_callsign} departure_location:{system_current} arrival_location:{system_dest} departing_at:{hammer_countdown}'
                    self.copy_to_clipboard(s, 'Success!', f'Departure command for {carrier_name} ({carrier_callsign}) going {system_current} -> {system_dest} copied!')
                else:
                    self.view.show_message_box_warning('Warning', 'Only movements to and from N3 and up are supported')
            else:
                self.view.show_message_box_warning('Warning', f'{carrier_name} ({carrier_callsign}) doesn\'t have a jump plotted')
        else:
            self.view.show_message_box_warning('Warning', 'Please select one carrier and one carrier only!')

    def button_click_inara_system(self):
        selected_row = self.get_selected_row()
        if selected_row is not None:
            carrierID = self.model.sorted_ids_display()[selected_row]
            system = self.model.get_current_or_destination_system(carrierID=carrierID)
            if system is not None:
                inara_url = f'https://inara.cz/elite/starsystem/?search={system.replace(" ", "+")}'
                open_file(inara_url)
            else:
                self.view.show_message_box_warning('Warning', 'No current or destination system found for this carrier')
        else:
            self.view.show_message_box_warning('Warning', 'Please select one row and one row only!')

    def button_click_inara_carrier(self):
        selected_row = self.get_selected_row()
        if selected_row is not None:
            carrierID = self.model.sorted_ids_display()[selected_row]
            carrier_callsign = self.model.get_callsign(carrierID)
            inara_url = f'https://inara.cz/elite/station/?search={carrier_callsign}'
            open_file(inara_url)
        else:
            self.view.show_message_box_warning('Warning', 'Please select one carrier and one carrier only!')

    def button_click_inara_system_cmdr(self):
        selected_row = self.get_selected_row(self.view.sheet_cmdr)
        if selected_row is not None:
            carrierID = self.model.sorted_ids_display()[selected_row]
            fid = self.model.carrier_owners.get(carrierID, None)
            if fid is not None:
                system, _ = self.model.get_cmdr_current_location(fid)
                if system is not None:
                    inara_url = f'https://inara.cz/elite/starsystem/?search={system.replace(" ", "+")}'
                    open_file(inara_url)
                else:
                    self.view.show_message_box_warning('Warning', 'Current system unknown for this cmdr')
            else:
                self.view.show_message_box_warning('Warning', 'Unknown cmdr, no inara link available')
        else:
            self.view.show_message_box_warning('Warning', 'Please select one row and one row only!')

    def button_click_inara_station_cmdr(self):
        selected_row = self.get_selected_row(self.view.sheet_cmdr)
        if selected_row is not None:
            carrierID = self.model.sorted_ids_display()[selected_row]
            fid = self.model.carrier_owners.get(carrierID, None)
            if fid is not None:
                system, station = self.model.get_cmdr_current_location(fid)
                if station is not None:
                    inara_url = f'https://inara.cz/elite/station/?search={station.replace(" ", "+")}%20[{system.replace(" ", "+")}]'
                    open_file(inara_url)
                else:
                    self.view.show_message_box_warning('Warning', 'Current station unknown for this cmdr')
            else:
                self.view.show_message_box_warning('Warning', 'Unknown cmdr, no inara link available')
        else:
            self.view.show_message_box_warning('Warning', 'Please select one row and one row only!')

    def button_click_open_journal(self):
        selected_row = self.get_selected_row(sheet=self.view.sheet_active_journals)
        if selected_row is not None:
            active_journal_paths = self.model.get_active_journal_paths()
            if not active_journal_paths:
                self.view.show_message_box_warning('Warning', 'No active journals found')
            else:
                journal_file = active_journal_paths[selected_row]
                open_file(journal_file)
        else:
            self.view.show_message_box_warning('Warning', 'Please select one row.')

    def button_click_open_journal_folder(self):
        selected_row = self.get_selected_row(sheet=self.view.sheet_active_journals)
        if selected_row is not None:
            active_journal_paths = self.model.get_active_journal_paths()
            if not active_journal_paths:
                self.view.show_message_box_warning('Warning', 'No active journals found')
            else:
                journal_file = active_journal_paths[selected_row]
                open_file(path.dirname(journal_file))
        else:
            self.view.show_message_box_warning('Warning', 'Please select one row.')

    def button_click_show_journal_paths(self):
        self.view.show_message_box_info('Journal Paths', 'Currently monitoring journals in:\n' + '\n'.join(self.model.get_journal_paths()))

    def check_manual_timer(self):
        now = datetime.now(timezone.utc)
        remind = timedelta(seconds=self.settings.get('plot_reminders', 'remind_seconds'))
        warn = timedelta(seconds=self.settings.get('plot_reminders', 'warn_seconds'))
        clear = timedelta(seconds=self.settings.get('plot_reminders', 'clear_seconds'))
        for carrierID in self.model.sorted_ids():
            timer = self.model.manual_timers.get(carrierID, None)
            if timer is None:
                continue
            if timer['time'] + clear <= now:
                self.model.manual_timers.pop(carrierID)
                continue
            elif timer['time'] - warn <= now and not timer['plot_warned']:
                timer['plot_warned'] = True
                m, s = divmod(warn.total_seconds(), 60)
                self.view.show_message_box_info('Plot imminent!', f'Plot {self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) in {m:02.0f} m {s:02.0f} s', grab_focus=False, topmost=True)
            elif timer['time'] - remind <= now and not timer['reminded']:
                timer['reminded'] = True
                m, s = divmod(remind.total_seconds(), 60)
                self.view.show_message_box_info('Get ready!', f'Be ready to plot {self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)}) in {m:02.0f} m {s:02.0f} s', grab_focus=False, topmost=True)
        if len(self.model.manual_timers) > 0:
            self.view.root.after(REMIND_INTERVAL, self.check_manual_timer)
    
    def redraw_fast(self):
        try:
            now = datetime.now(timezone.utc)
            self.update_tables_fast(now)
            self.update_time(now)
            self.redraw_timer_stat()
        except Exception as e:
            if self.view.show_message_box_askretrycancel('Error', f'An error occurred\n{traceback.format_exc()}'):
                self.view.root.after(REDRAW_INTERVAL_FAST, self.redraw_fast)
            else:
                self.view.root.destroy()
        else:
            self.view.root.after(REDRAW_INTERVAL_FAST, self.redraw_fast)
    
    def redraw_slow(self):
        try:
            now = datetime.now(timezone.utc)
            self.update_tables_slow(now)
        except Exception as e:
            if self.view.show_message_box_askretrycancel('Error', f'An error occurred\n{traceback.format_exc()}'):
                self.view.root.after(REDRAW_INTERVAL_SLOW, self.redraw_slow)
            else:
                self.view.root.destroy()
        else:
            self.view.root.after(REDRAW_INTERVAL_SLOW, self.redraw_slow)

    def redraw_timer_stat(self):
        self.view.update_timer_stat(self.timer_desp, self.report_text)

    # def _start_realtime_listener(self):
    #     self._realtime_loop = asyncio.new_event_loop()
    #     t = threading.Thread(target=self._realtime_loop.run_forever, daemon=True)
    #     t.start()
    #     asyncio.run_coroutine_threadsafe(self._realtime_handler(), self._realtime_loop)

    # async def _realtime_handler(self):
    #     url = f"{SUPABASE_URL}/realtime/v1"
    #     token = SUPABASE_KEY
    #     backoff = 1
    #     while True:
    #         try:
    #             client = AsyncRealtimeClient(url=url, token=token)
    #             ch = client.channel("public:jump_timers_public")
    #             ch.on_postgres_changes(
    #                 event="*", schema="public", table="jump_timers_public",
    #                 callback=self.update_timer_stat
    #             )
    #             await ch.subscribe(callback=self._subscription_state_change)
    #             print("Realtime subscription established")
    #             while client.is_connected:
    #                 await asyncio.sleep(1)
    #             raise RuntimeError("Realtime client disconnected")
    #         except Exception as e:
    #             print(f"[realtime] subscription error: {e}, reconnecting in {backoff}s…")
    #             await asyncio.sleep(backoff)
    #             backoff = min(backoff * 2, 30)

    # def _subscription_state_change(self, state: RealtimeSubscribeStates, exception: Exception | None):
    #     # just logging
    #     if state is RealtimeSubscribeStates.TIMED_OUT:
    #         print(f"Subscription timed out{f', exception={exception!r}' if exception else ''}")
    #     elif state in (RealtimeSubscribeStates.CLOSED, RealtimeSubscribeStates.CHANNEL_ERROR):
    #         print(f"Subscription closed{f', exception={exception!r}' if exception else ''}")
    #     elif state is RealtimeSubscribeStates.SUBSCRIBED:
    #         print("Subscription successful")
    #     else:
    #         print(f"Subscription state={state}, exception={exception!r}")

    def get_selected_row(self, sheet=None, allow_multiple:bool=False) -> int|tuple[int]|None:
        if sheet is None:
            sheet = self.view.sheet_jumps
        selected_rows = sheet.get_selected_rows(get_cells=False, get_cells_as_rows=True, return_tuple=True)
        if selected_rows:
            if allow_multiple:
                return selected_rows
            elif len(selected_rows) == 1:
                return selected_rows[0]
            else:
                return None
        else:
            return None
        
    def _start_cache_save_loop(self):
        self._save_cache_async(schedule_next=True)

    def _schedule_cache_save(self):
        self.view.root.after(SAVE_CACHE_INTERVAL, self._start_cache_save_loop)

    def save_cache(self):
        self._save_cache_async(schedule_next=False)

    def _save_cache_async(self, schedule_next: bool):
        cache_path = getCachePath(self.model.journal_reader.version, self.model.journal_reader.journal_paths)
        if cache_path is not None:
            threading.Thread(target=self._save_cache, args=(cache_path, schedule_next), daemon=True).start()
        else:
            self._queue_ui_callback(self.view.show_message_box_warning, 'Warning', 'Cache path is not set, cannot save cache')

    def _save_cache(self, cache_path:str, schedule_next: bool=False):
        try:
            makedirs(path.dirname(cache_path), exist_ok=True)
            with open(cache_path, 'wb') as f:
                pickle.dump(self.model.journal_reader, f)
        except Exception:
            self._queue_ui_callback(self.view.show_message_box_warning, 'Error', f'Error while saving cache\n{traceback.format_exc()}')
        finally:
            if schedule_next:
                self._queue_ui_callback(self._schedule_cache_save)

    def button_click_clear_cache(self):
        cache_path = getCachePath(self.model.journal_reader.version, self.model.journal_reader.journal_paths)
        if cache_path is not None and path.exists(cache_path):
            try:
                remove(cache_path)
            except Exception as e:
                self._queue_ui_callback(self.view.show_message_box_warning, 'Error', f'Error while clearing cache\n{traceback.format_exc()}')
            else:
                self._queue_ui_callback(self.view.show_message_box_info, 'Success!', 'Cache cleared, EDCM will reload all journals now')
                self.reload()
        else:
            self._queue_ui_callback(self.view.show_message_box_info, 'Info', 'No cache file found')

    def reload(self):
        progress_win, progress_bar = self.view.show_indeterminate_progress_bar('Reloading', 'Reloading all journals, this may take a while depending on the size of your journals')
        thread_reload = threading.Thread(target=self._reload)
        thread_reload.start()
        while thread_reload.is_alive():
            progress_win.update()
            time.sleep(0.0001)
        progress_win.destroy()
        if not self.no_cache:
            self.save_cache()

    def _reload(self):
        self.model = CarrierModel(journal_paths=self.model.journal_paths, journal_reader=None, dropout=self.model.dropout, droplist=self.model.droplist)
        self.model.register_status_change_callback(self.status_change)
        self.model.register_music_change_callback(self.music_change)
        self.model.read_journals()
        self.apply_settings_to_model()

    def button_click_login(self):
        if not self.auth_handler.is_logged_in():
            threading.Thread(target=self.auth_handler.login, daemon=True).start()
        else:
            self._queue_ui_callback(self.view.show_message_box_info, 'Info', f'Already logged in as {self.auth_handler.get_username()}')

    def button_click_logout(self):
        if self.auth_handler.is_logged_in():
            if self.view.show_message_box_askyesno('Logout', f'Do you want to logout of {self.auth_handler.get_username()}?'):
                threading.Thread(target=self.auth_handler.logout, daemon=True).start()
        else:
            self._queue_ui_callback(self.view.show_message_box_info, 'Info', 'Not logged in')

    def button_click_verify_roles(self):
        in_ptn, roles = self.auth_handler.auth_PTN_roles()
        if in_ptn is None:
            self._queue_ui_callback(self.view.show_message_box_warning, 'Error', 'Error while verifying roles, please try again later')
        elif not in_ptn:
            self._queue_ui_callback(self.view.show_message_box_info, 'Not in PTN', 'You are not in the PTN Discord server, please make sure you are using the correct Discord account')
        elif not roles:
            self._queue_ui_callback(self.view.show_message_box_info, 'Info', f'You are in the PTN, but have no elevated roles assigned.')
        else:
            roles_str = ', '.join(roles)
            self._queue_ui_callback(self.view.show_message_box_info, 'Success!', f'You are in the PTN and have the following roles:\n {roles_str}')

    def button_click_delete_account(self):
        if self.auth_handler.is_logged_in():
            if self.view.show_message_box_askyesno('Delete Account', 'Are you sure you want to delete your account?\n'
                                                    'This action cannot be undone.'):
                if self.view.show_message_box_askyesno('Delete Account', 'This will also delete all your data, including all the jump timers you\'ve ever reported.\n'
                                                         'Are you really sure you want to delete your account?'):
                    try:
                        response = self.auth_handler.invoke_edge("delete-account")
                        if 'error' in response:
                            self._queue_ui_callback(self.view.show_message_box_warning, 'Error', f"Error deleting account: {response['error']}")
                    except Exception as e:
                        self._queue_ui_callback(self.view.show_message_box_warning, 'Error', f"Error deleting account: {e}")
                    else:
                        self._queue_ui_callback(self.view.show_message_box_info, 'Success!', 'Your account and data has been deleted successfully')
                        self.auth_handler.logout()

    def on_sign_out(self, show_message: bool=True):
        if show_message:
            self._queue_ui_callback(self.view.show_message_box_info, 'Logged Out', 'You have been logged out')
        self.view.button_login.configure(text='Login with Discord')
        self.view.button_login.configure(command=lambda: threading.Thread(target=self.button_click_login, daemon=True).start())
        self.view.checkbox_enable_timer_reporting.configure(state='disabled')
        # self.view.checkbox_enable_timer_reporting_var.set(False)
        self.view.button_verify_roles.configure(state='disabled')
        self.view.button_delete_account.configure(state='disabled')
        self.view.button_report_timer_history.configure(state='disabled')

    def on_sign_in(self, show_message: bool=True):
        if show_message:
            self._queue_ui_callback(self.view.show_message_box_info, 'Logged In', f'You are now logged in as {self.auth_handler.get_username()}')
        self.view.button_login.configure(text=f'Logout of {self.auth_handler.get_username()}')
        self.view.button_login.configure(command=self.button_click_logout)
        self.view.checkbox_enable_timer_reporting.configure(state='normal')
        self.view.checkbox_enable_timer_reporting_var.set(self.settings.get('timer_reporting', 'enabled'))
        self.view.button_verify_roles.configure(state='normal')
        self.view.button_delete_account.configure(state='normal')
        self.view.button_report_timer_history.configure(state='normal')

    def report_jump_timer(self, carrierID:int):
        if self.model.get_current_system(carrierID) in ['HD 105341','HIP 58832'] or self.model.get_destination_system(carrierID) in ['HD 105341','HIP 58832']:
            print(f'Skipping jump timer report for N1 and N0')
            return
        if carrierID in self.model.get_ignore_list():
            print(f'Skipping jump timer report for ignored carrierID {carrierID}')
            return
        if self.auth_handler.is_logged_in():
            jump_plot_timestamp = self.model.get_latest_jump_plot(carrierID)
            latest_departure_time = self.model.get_latest_departure(carrierID)
            payload = self.generate_timer_payload(carrierID, jump_plot_timestamp, latest_departure_time)
            # Report the jump timer to the server
            try:
                response = self.auth_handler.invoke_edge("submit-report", body=payload)
                print('Report submitted successfully:', response)
            except Exception as e:
                print(f"Error reporting jump timer: {e}")

    def generate_timer_payload(self, carrierID:int, jump_plot_timestamp:datetime|None, latest_departure_time:datetime|None) -> dict:
        timer = self.model.get_jump_timer_in_seconds(jump_plot_timestamp, latest_departure_time)
        if timer is None:
            raise RuntimeError(f'Cannot generate timer payload, timer is None for {self.model.get_name(carrierID)} ({self.model.get_callsign(carrierID)})')
        payload = {
            "journal_timestamp": jump_plot_timestamp.isoformat(),
            "timer": timer,
            "info_hash": getInfoHash(journal_timestamp=jump_plot_timestamp, timer=timer, carrierID=carrierID)
        }
        return payload

    def generate_timer_history(self) -> pd.DataFrame:
        payloads = []
        for carrierID, jumps in self.model.get_jump_history():
            for _, jump in jumps.iterrows():
                jump_plot_timestamp = jump['timestamp']
                departure_time = jump.get('DepartureTime', None)
                if departure_time is None:
                    continue
                payload = self.generate_timer_payload(carrierID, jump_plot_timestamp, departure_time)
                payloads.append(payload)
        df = pd.DataFrame(payloads, columns=['journal_timestamp', 'timer', 'info_hash'])
        return df

    def report_timer_history(self) -> tuple[int|None, int|None, int|None]:
        if self.auth_handler.is_logged_in():
            df = self.generate_timer_history()
            if df.empty:
                return 0, None, None
            def _chunks(seq: list[dict[str, Any]], size: int):
                for i in range(0, len(seq), size):
                    yield seq[i:i+size]
            totals = {"submitted": 0, "inserted": 0, "skipped": 0}
            for chunk in _chunks(df.to_dict(orient='records'), 500):
                response = self.auth_handler.invoke_edge("submit-bulk-report", body=chunk)
                if 'error' in response:
                    raise RuntimeError(f"Error reporting jump timer: {response.error}")
                if response.get('ok', None) is True:
                    totals['submitted'] += len(chunk)
                    totals['inserted'] += response.get('inserted', None)
                    totals['skipped'] += response.get('skipped', None)
                else:
                    print(f"Error reporting jump timer: {response}")
                    raise RuntimeError(f"Error reporting jump timer: {response}")
            return totals['submitted'], totals['inserted'], totals['skipped']
        return None, None, None

    def button_click_report_timer_history(self):
        if not self.auth_handler.is_logged_in():
            return self.view.show_message_box_warning('Not logged in', 'You need to be logged in to report timer history')
        if not self.auth_handler.can_bulk_report():
            return self.view.show_message_box_warning(
                'Permission denied',
                'You need certain PTN roles to report jump timer history.\n'
                'Use "Verify PTN Roles" to refresh your roles if you recently got promoted.\n'
                'If you think you should have access, please contact the developer: Skywalker.'
            )
        if not self.view.show_message_box_askyesno(
            'Report timer history',
            'Caution: This will report every jump you have ever made (except the ignored carriers), do you want to continue?'
        ):
            return

        progress_window, progress_bar = self.view.show_indeterminate_progress_bar(
            'Report timer history', 'Preparing and submitting jump timer history...')
        progress_window.update()

        def close_progress():
            if progress_window.winfo_exists():
                progress_bar.stop()
                progress_window.destroy()

        try:
            future = self._executioner.submit(self.report_timer_history)
        except RuntimeError as e:
            close_progress()
            self.view.show_message_box_warning('Error', f'Could not start timer history reporting.\n{e}')
            return
        future.add_done_callback(lambda done: self._queue_ui_callback(self._finish_report_timer_history, done, close_progress))

    def _finish_report_timer_history(self, future: Future, close_progress: Callable[[], None]):
        close_progress()
        try:
            submitted, inserted, skipped = future.result()
            if submitted is None:
                box = 'warning'; title = 'Error'; msg = 'Error reporting jump timer history, please try again later'
            elif submitted > 0:
                box = 'info'; title = 'Success'; msg = f'Submitted {submitted} jump timers, {inserted} accepted, {skipped} skipped.'
            else:
                box = 'info'; title = 'No Data'; msg = 'No jump timers to report.'
        except FunctionsHttpError as e:
            if e.status == 429:
                box = 'warning'; title = 'Rate limited'; msg = 'You are being rate limited, please try again later'
            else:
                box = 'warning'; title = 'Error'; msg = f'Error reporting jump timer history\n{e.name} {e.status}: {e.message}'
        except Exception:
            box = 'warning'; title = 'Error'; msg = f'Error reporting jump timer history\n{traceback.format_exc()}'

        getattr(self.view, f'show_message_box_{box}')(title, msg)

    def button_click_timer_contributions(self):
        if not self.auth_handler.is_logged_in():
            return self.view.show_message_box_warning('Not logged in', 'You need to be logged in to view timer contributions')
        else:
            response = self.auth_handler.invoke_edge("timer_contributions")
            if 'error' in response:
                return self.view.show_message_box_warning('Error', f"Error fetching timer contributions: {response['error']}")
            submissions, rank = response.get('submissions', 0), response.get('rank', 'N/A')
            if submissions == 0:
                return self.view.show_message_box_info('Timer Contributions', 'You have not submitted any jump timers yet.')
            return self.view.show_message_box_info('Timer Contributions', f'You have submitted {submissions} jump timers.\nYou have the {ordinal(rank)} most reports among all users.\nThank you for your support!')

    def menu_click_copy_name_callsign(self):
        selected_row = self.get_selected_row()
        if selected_row is not None:
            carrierID = self.model.sorted_ids_display()[selected_row]
            carrier_name = self.model.get_name(carrierID)
            carrier_callsign = self.model.get_callsign(carrierID)
            self.copy_to_clipboard(f'{carrier_name} ({carrier_callsign})', None, None)
        else:
            self.view.show_message_box_warning('Warning', 'Please select one carrier and one carrier only!')

    def menu_click_copy_name_callsign_services(self):
        selected_row = self.get_selected_row(sheet=self.view.get_current_active_sheet())
        if selected_row is not None:
            carrierID = self.model.sorted_ids_display()[selected_row]
            carrier_name = self.model.get_name(carrierID)
            carrier_callsign = self.model.get_callsign(carrierID)
            services = pd.DataFrame([self.model.generate_info_services(carrierID)], columns=['Refuel', 'Repair', 'Rearm', 'Shipyard', 'Outfitting', 'Exploration', 'VistaGenomics', 'PioneerSupplies', 'Bartender', 'VoucherRedemption', 'BlackMarket'])
            services[['VistaGenomics', 'PioneerSupplies', 'Bartender']] = services[['VistaGenomics', 'PioneerSupplies', 'Bartender']].fillna('Off')
            services.columns = ['Refuel', 'Repair', 'Rearm', 'Shipyard', 'Outfitting', 'Cartos', 'Genomics', 'Pioneer', 'Bar', 'Redemption', 'BlackMarket']
            services = services.T
            services = services[services['Status'] == 'Active']
            services_str = ', '.join(services.index)
            services_str = services_str.replace('Refuel, Repair, Rearm', '3Rs')
            if services_str == '':
                services_str = 'No active services'
            self.copy_to_clipboard(f'{carrier_name} ({carrier_callsign}) - {services_str}', None, None)
        else:
            self.view.show_message_box_warning('Warning', 'Please select one carrier and one carrier only!')

    def button_click_open_route(self):
        selected_row = self.get_selected_row(sheet=self.view.get_current_active_sheet())
        if selected_row is not None:
            carrierID = self.model.sorted_ids_display()[selected_row]
            if carrierID in self.route_views.keys():
                self.route_views[carrierID].popup.focus_set()
                return
            carrier_name = self.model.get_name(carrierID)
            route_info = self.model.routes.get(carrierID, None)
            route = None
            if route_info is not None:
                route = route_info['route']
            route_view = RouteView(
                self.view.root, carrier_name, route, lambda: self._close_route_view(carrierID),
                window_size=self.settings.get('UI', 'route_window_size'),
                on_waypoint_toggle=lambda row, checked: self._set_route_waypoint_done(carrierID, row, checked),
            )
            self.route_views[carrierID] = route_view
            self.save_window_geometry_on_configure(route_view.popup)
            route_view.button_plot_route.configure(command=lambda: self.button_click_open_route_plotter(carrierID))
            route_view.button_import_route.configure(command=lambda: self.button_click_import_route(carrierID))
            route_view.button_set_ladder_route_up.configure(command=lambda: self.button_click_set_ladder_route_up(carrierID))
            route_view.button_set_ladder_route_down.configure(command=lambda: self.button_click_set_ladder_route_down(carrierID))
            route_view.button_clear_route.configure(command=lambda: self.button_click_clear_route(carrierID))
        else:
            self.view.show_message_box_warning('Warning', 'Please select one carrier and one carrier only!')

    def _close_route_view(self, carrierID:int):
        route_plotter = self.route_plotter_views.get(carrierID)
        if route_plotter is not None:
            route_plotter.close()
        self._close_route_import_progress(carrierID)
        self.route_views.pop(carrierID, None)

    def button_click_open_route_plotter(self, carrierID:int):
        route_plotter = self.route_plotter_views.get(carrierID)
        if route_plotter is not None:
            route_plotter.popup.focus_set()
            return
        if carrierID in self.model.routes and not self.view.show_message_box_askyesno(
            'Warning', 'This carrier already has a route plotted. Do you want to overwrite it?',
        ):
            return
        carrier_name = self.model.get_name(carrierID)
        current_system = self.model.get_current_or_destination_system(carrierID)
        self.route_plotter_views[carrierID] = RoutePlotterView(
            self.view.root,
            self.route_views[carrierID].popup,
            carrier_name,
            current_system,
            self.model.get_capacity_used(carrierID),
            self.model.get_cargo_tonnage(carrierID),
            on_close=lambda: self._close_route_plotter(carrierID),
            on_system_name_changed=lambda field, system_name: self.autocomplete_route_plotter_system(carrierID, field, system_name),
            on_system_selected=lambda field, system_name: self.select_route_plotter_system(carrierID, field, system_name),
            on_plot_route=lambda capacity_used: self.button_click_plot_route(carrierID, capacity_used),
        )
        self._resolve_initial_route_plotter_start_system(carrierID, current_system)

    def _close_route_plotter(self, carrierID:int):
        self._cancel_route_plotter_autocomplete(carrierID)
        self._route_plotter_plotting.pop(carrierID, None)
        self.route_plotter_views.pop(carrierID, None)

    def autocomplete_route_plotter_system(self, carrierID:int, field:Literal['start', 'end'], system_name:str):
        key = (carrierID, field)
        request_id = self._route_plotter_autocomplete_request_ids.get(key, 0) + 1
        self._route_plotter_autocomplete_request_ids[key] = request_id
        self._route_plotter_system_search_results.pop(key, None)
        self._route_plotter_selected_systems.pop(key, None)
        self._update_route_plotter_plot_button_state(carrierID)

        after_id = self._route_plotter_autocomplete_after_ids.pop(key, None)
        if after_id is not None:
            self.root.after_cancel(after_id)

        route_plotter = self.route_plotter_views.get(carrierID)
        if route_plotter is None:
            return
        route_plotter.set_system_suggestions(field, [])
        if not system_name.strip():
            return

        self._route_plotter_autocomplete_after_ids[key] = self.root.after(
            AUTOCOMPLETE_DEBOUNCE_MS,
            lambda: self._start_route_plotter_system_search(carrierID, field, request_id, system_name),
        )

    def _resolve_initial_route_plotter_start_system(self, carrierID:int, system_name:str|None):
        system_name = system_name or ''
        key = (carrierID, 'start')
        request_id = self._route_plotter_autocomplete_request_ids.get(key, 0) + 1
        self._route_plotter_autocomplete_request_ids[key] = request_id
        if not system_name.strip():
            self._clear_initial_route_plotter_start_system(carrierID, system_name)
            return
        threading.Thread(
            target=self._search_route_plotter_systems,
            args=(carrierID, 'start', request_id, system_name, True),
            daemon=True,
        ).start()

    def _start_route_plotter_system_search(self, carrierID:int, field:Literal['start', 'end'], request_id:int, system_name:str):
        key = (carrierID, field)
        self._route_plotter_autocomplete_after_ids.pop(key, None)
        if not self._is_current_route_plotter_autocomplete_request(carrierID, field, request_id):
            return
        threading.Thread(
            target=self._search_route_plotter_systems,
            args=(carrierID, field, request_id, system_name),
            daemon=True,
        ).start()

    def _search_route_plotter_systems(self, carrierID:int, field:Literal['start', 'end'], request_id:int, system_name:str, is_initial_start:bool=False):
        try:
            systems = searchSystems(system_name)
        except Exception:
            systems = []
        self._queue_ui_callback(
            self._show_route_plotter_system_suggestions,
            carrierID,
            field,
            request_id,
            systems,
            is_initial_start,
        )

    def _show_route_plotter_system_suggestions(self, carrierID:int, field:Literal['start', 'end'], request_id:int, systems:list[dict[str, int | str]], is_initial_start:bool=False):
        if not self._is_current_route_plotter_autocomplete_request(carrierID, field, request_id):
            return
        route_plotter = self.route_plotter_views.get(carrierID)
        if route_plotter is None:
            return

        key = (carrierID, field)
        system_results = {
            system['name']: system
            for system in systems
            if isinstance(system.get('name'), str) and system.get('id64') is not None
        }
        self._route_plotter_system_search_results[key] = system_results

        if is_initial_start:
            system_name = route_plotter.get_system_name('start')
            selected_system = next(
                (
                    system
                    for name, system in system_results.items()
                    if name.casefold() == system_name.casefold()
                ),
                None,
            )
            if selected_system is None:
                self._clear_initial_route_plotter_start_system(carrierID, system_name)
                return
            route_plotter.select_system('start', str(selected_system['name']))
            return

        route_plotter.set_system_suggestions(field, list(system_results))

    def _clear_initial_route_plotter_start_system(self, carrierID:int, system_name:str):
        route_plotter = self.route_plotter_views.get(carrierID)
        if route_plotter is None:
            return
        key = (carrierID, 'start')
        self._route_plotter_system_search_results.pop(key, None)
        self._route_plotter_selected_systems.pop(key, None)
        route_plotter.clear_system('start')
        self._update_route_plotter_plot_button_state(carrierID)
        self.view.show_message_box_warning(
            'System not found',
            f'{system_name or "The current system"} is not available in Spansh and has been cleared.',
        )

    def select_route_plotter_system(self, carrierID:int, field:Literal['start', 'end'], system_name:str):
        key = (carrierID, field)
        system = self._route_plotter_system_search_results.get(key, {}).get(system_name)
        if system is None:
            self._route_plotter_selected_systems.pop(key, None)
        else:
            self._route_plotter_selected_systems[key] = system
        self._update_route_plotter_plot_button_state(carrierID)

    def _update_route_plotter_plot_button_state(self, carrierID:int):
        route_plotter = self.route_plotter_views.get(carrierID)
        if route_plotter is None:
            return
        selections_complete = all(
            self._selected_route_system(carrierID, field) is not None
            for field in ('start', 'end')
        )
        route_plotter.set_plot_route_enabled(
            selections_complete and carrierID not in self._route_plotter_plotting,
        )

    def _selected_route_system(self, carrierID:int, field:Literal['start', 'end']):
        system = self._route_plotter_selected_systems.get((carrierID, field))
        if system is not None and system['name'] == self.route_plotter_views[carrierID].get_system_name(field):
            return system
        return None

    def button_click_plot_route(self, carrierID:int, capacity_used_text:str):
        start_system = self._selected_route_system(carrierID, 'start')
        end_system = self._selected_route_system(carrierID, 'end')
        if start_system is None or end_system is None:
            self.view.show_message_box_warning('System selection required', 'Select a start and end system from the Spansh suggestions before plotting a route.')
            self._update_route_plotter_plot_button_state(carrierID)
            return

        try:
            capacity_used = int(capacity_used_text.strip())
        except ValueError:
            self.view.show_message_box_warning('Invalid capacity used', 'Capacity used must be a whole number.')
            return

        total_capacity = self.model.get_total_capacity(carrierID)
        if not isinstance(total_capacity, int):
            self.view.show_message_box_warning('Capacity unavailable', 'The carrier total capacity is unavailable, so the route cannot be plotted.')
            return
        if not 0 <= capacity_used <= total_capacity:
            self.view.show_message_box_warning('Invalid capacity used', f'Capacity used must be between 0 and {total_capacity:,}.')
            return

        self._close_route_import_progress(carrierID)
        request_id = object()
        self._route_plotter_plotting[carrierID] = request_id
        self._update_route_plotter_plot_button_state(carrierID)
        threading.Thread(
            target=self._plot_route,
            args=(
                carrierID,
                request_id,
                str(start_system['id64']),
                str(end_system['id64']),
                total_capacity,
                capacity_used,
            ),
            daemon=True,
        ).start()

    def _plot_route(self, carrierID:int, request_id:object, start_system_id64:str, end_system_id64:str, total_capacity:int, capacity_used:int):
        try:
            job_id = plotRoute(
                start_system_id64,
                end_system_id64,
                total_capacity,
                15000 if self.model.is_squadron_carrier(carrierID) else 25000,
                capacity_used,
            )
        except Exception as error:
            self._queue_ui_callback(self._route_plot_failed, carrierID, request_id, str(error))
            return
        self._queue_ui_callback(self._route_plot_submitted, carrierID, request_id, job_id)

    def _route_plot_submitted(self, carrierID:int, request_id:object, job_id:str):
        if self._route_plotter_plotting.get(carrierID) is not request_id:
            return
        self.route_plotter_views[carrierID].close()
        route_view = self.route_views.get(carrierID)
        if route_view is not None:
            route_view.popup.focus_set()
        self._start_route_import(carrierID, job_id)

    def _start_route_import(self, carrierID:int, route_id:str):
        if carrierID not in self.route_views:
            return
        self._cancel_route_requests(carrierID)

        request_id = object()
        progress_window, progress_bar = self.view.show_indeterminate_progress_bar(
            'Importing route',
            'Importing route from Spansh...',
        )
        self._route_import_progress_windows[carrierID] = request_id, progress_window, progress_bar
        progress_window.protocol('WM_DELETE_WINDOW', lambda: self._close_route_import_progress(carrierID, request_id))
        threading.Thread(
            target=self._fetch_route_for_import,
            args=(carrierID, request_id, route_id),
            daemon=True,
        ).start()

    def _cancel_route_requests(self, carrierID:int):
        self._close_route_import_progress(carrierID)
        if self._route_plotter_plotting.pop(carrierID, None) is not None:
            self._update_route_plotter_plot_button_state(carrierID)

    def _fetch_route_for_import(self, carrierID:int, request_id:object, route_id:str):
        try:
            route = getRoute(route_id)
        except Exception as error:
            self._queue_ui_callback(self._route_import_failed, carrierID, request_id, str(error))
            return
        self._queue_ui_callback(self._complete_route_import, carrierID, request_id, route)

    def _complete_route_import(self, carrierID:int, request_id:object, route:pd.DataFrame):
        if not self._close_route_import_progress(carrierID, request_id):
            return
        try:
            self._store_imported_route(carrierID, route)
        except Exception as error:
            self.view.show_message_box_warning('Route import failed', f'Could not import the route from Spansh:\n{error}')

    def _route_import_failed(self, carrierID:int, request_id:object, error:str):
        if self._close_route_import_progress(carrierID, request_id):
            self.view.show_message_box_warning('Route import failed', f'Could not retrieve the route from Spansh:\n{error}')

    def _close_route_import_progress(self, carrierID:int, request_id:object|None=None) -> bool:
        progress = self._route_import_progress_windows.get(carrierID)
        if progress is None or (request_id is not None and progress[0] is not request_id):
            return False
        _, progress_window, progress_bar = self._route_import_progress_windows.pop(carrierID)
        try:
            progress_bar.stop()
            progress_window.destroy()
        except TclError:
            pass
        return True

    def _route_plot_failed(self, carrierID:int, request_id:object, error:str):
        if self._route_plotter_plotting.get(carrierID) is not request_id:
            return
        self._route_plotter_plotting.pop(carrierID)
        self._update_route_plotter_plot_button_state(carrierID)
        self.view.show_message_box_warning('Route plotting failed', f'Spansh could not create or retrieve the route:\n{error}')

    def _is_current_route_plotter_autocomplete_request(self, carrierID:int, field:Literal['start', 'end'], request_id:int) -> bool:
        return (
            carrierID in self.route_plotter_views
            and self._route_plotter_autocomplete_request_ids.get((carrierID, field)) == request_id
        )

    def _cancel_route_plotter_autocomplete(self, carrierID:int):
        for field in ('start', 'end'):
            key = (carrierID, field)
            self._route_plotter_autocomplete_request_ids[key] = self._route_plotter_autocomplete_request_ids.get(key, 0) + 1
            self._route_plotter_system_search_results.pop(key, None)
            self._route_plotter_selected_systems.pop(key, None)
            after_id = self._route_plotter_autocomplete_after_ids.pop(key, None)
            if after_id is not None:
                self.root.after_cancel(after_id)

    def button_click_import_route(self, carrierID:int):
        clipboard = self.root.clipboard_get()
        # print(f'Clipboard content: {clipboard}')
        regex = re.compile(r'^https://([www]\.)?spansh\.co\.uk/fleet-carrier/results/([A-F0-9\-]+)')
        match = regex.match(clipboard)
        if match is None:
            self.view.show_message_box_warning('Warning', 'Clipboard does not contain a valid Spansh route URL')
            return
        routeId = match.groups()[1]
        # print(f'Found routeId: {routeId}')
        self._start_route_import(carrierID, routeId)

    def _update_route_after_jump(self, carrierID:int):
        # Run on the UI thread so route changes and window closure cannot interleave.
        route_info = self.model.routes.get(carrierID)
        if route_info is None:
            self.auto_set_ladder_route(carrierID)
            return

        route = route_info['route']
        progress = route_info['progress']
        if progress >= len(route):
            return
        next_progress = get_route_progress(route['System Name'].tolist(), progress, self.model.get_current_system(carrierID))
        self._save_route_progress(carrierID, route_info, next_progress)

    def _set_route_waypoint_done(self, carrierID:int, row:int, checked:bool):
        route_info = self.model.routes.get(carrierID)
        if route_info is None or not 0 <= row < route_info['length']:
            return

        progress = route_info['progress']
        next_progress = max(progress, row + 1) if checked else min(progress, row)
        try:
            self._save_route_progress(carrierID, route_info, next_progress)
        except OSError as error:
            self.view.show_message_box_warning('Could not save route progress', str(error))
            return
        self.update_tables_fast(datetime.now(timezone.utc))

    def _save_route_progress(self, carrierID:int, route_info:dict, next_progress:int):
        progress = route_info['progress']
        if next_progress == progress:
            return

        route = route_info['route']
        changed_rows = route.index[min(progress, next_progress):max(progress, next_progress)]
        done = next_progress > progress
        updated = route.copy()
        updated.loc[changed_rows, 'Done'] = done
        write_route_csv(getRoutePath(carrierID), updated)
        route.loc[changed_rows, 'Done'] = done
        route_info['progress'] = next_progress
        # Resolve the current window here; it may have closed or reopened while queued.
        route_view = self.route_views.get(carrierID)
        if route_view is not None:
            route_view.set_data(route)

    def _store_imported_route(self, carrierID:int, route:pd.DataFrame, progress_catch_up:bool=False):
        df = route.reindex(columns=[
            'Done', 'System Name', 'Jumps Remaining', 'Distance', 'Remaining Distance',
            'Fuel Left', 'Tritium in Market', 'Fuel Used', 'Icy Ring', 'Restock?', 'Restock Amount'
        ]).reset_index(drop=True)
        waypoints = df['System Name'].tolist()
        if not waypoints or any(not isinstance(name, str) or not name.strip() for name in waypoints):
            raise ValueError('The route does not include valid system names')

        current_system = self.model.get_current_system(carrierID)
        progress = get_route_progress(waypoints if progress_catch_up else waypoints[:1], 0, current_system)
        df['Done'] = False
        df.loc[df.index[:progress], 'Done'] = True
        write_route_csv(getRoutePath(carrierID), df)
        self.model.routes[carrierID] = {
            'route': df,
            'progress': progress,
            'length': len(route)
        }

        if carrierID in self.route_views:
            self.route_views[carrierID].set_data(df)

    def handle_ladder_route(self, carrierID:int, direction:Literal['up', 'down']):
        df_route = pd.DataFrame(ladder_route_up if direction == 'up' else ladder_route_down, columns=[
            'Done', 'System Name', 'Jumps Remaining', 'Distance', 'Remaining Distance',
            'Fuel Left', 'Tritium in Market', 'Fuel Used', 'Icy Ring', 'Restock?', 'Restock Amount'
        ]).fillna("")
        df_route.loc[:, 'Remaining Distance'] = [f'{sum(df_route['Distance']) - sum(df_route.iloc[:i+1, df_route.columns.get_loc('Distance')]):.2f}' for i in range(len(df_route))]

        self._store_imported_route(carrierID, df_route, progress_catch_up=True)

    def button_click_set_ladder_route_up(self, carrierID:int):
        self._set_manual_ladder_route(carrierID, 'up')

    def button_click_set_ladder_route_down(self, carrierID:int):
        self._set_manual_ladder_route(carrierID, 'down')

    def _set_manual_ladder_route(self, carrierID:int, direction:Literal['up', 'down']):
        if carrierID in self.model.routes and not self.view.show_message_box_askyesno(
            'Warning', 'This carrier already has a route plotted. Do you want to overwrite it?',
        ):
            return
        try:
            self.handle_ladder_route(carrierID, direction)
        except (OSError, ValueError) as error:
            self.view.show_message_box_warning('Could not set ladder route', str(error))
            return
        self._cancel_route_requests(carrierID)

    def auto_set_ladder_route(self, carrierID:int):
        if not self.settings.get('route', 'auto_set_ladder_route'):
            return
        route = self.model.routes.get(carrierID, None)
        if route is not None:
            return
        current_system = self.model.get_current_system(carrierID)
        if current_system is None:
            return
        if current_system in ladder_systems:
            if current_system in ['Col 285 Sector YF-D c13-18', 'Wregoe NA-W b57-4']:
                direction = 'up'
            elif current_system == 'HIP 58832':
                direction = 'down'
            elif self.model.get_cargo_tonnage(carrierID) > 2000:
                if current_system in ladder_route_up['System Name']:
                    direction = 'up'
                else:
                    return
            else:
                direction = 'down'
            
            self.handle_ladder_route(carrierID, direction)

    def auto_set_ladder_route_all(self):
        if not self.settings.get('route', 'auto_set_ladder_route'):
            return
        for carrierID in self.model.sorted_ids_display():
            self.auto_set_ladder_route(carrierID)

    def button_click_clear_route(self, carrierID:int):
        try:
            route_path = getRoutePath(carrierID)
            if route_path is None:
                raise OSError('Carrier route storage is unavailable')
            os.remove(route_path)
        except FileNotFoundError:
            pass
        except OSError as error:
            self.view.show_message_box_warning('Could not clear route', str(error))
            return

        self._cancel_route_requests(carrierID)
        self.model.routes.pop(carrierID, None)
        route_view = self.route_views.get(carrierID)
        if route_view is not None:
            route_view.set_data(None)
        self.update_tables_fast(datetime.now(timezone.utc))

    def music_change(self, fid:str, music_tracks:list[str]) -> None:
        if len(music_tracks) < 3:
            return
        # print(f'Music change detected for FID: {fid}, tracks: {music_tracks}')
        if music_tracks[0] != 'FleetCarrier_Managment' or music_tracks[1] in ['FleetCarrier_Managment', 'GalaxyMap'] or music_tracks[2] != 'GalaxyMap':
            # print(f'Music change ignored for FID: {fid}, tracks: {music_tracks}')
            return
        carrierID = self.model.get_owned_carrier(fid)
        route = self.model.routes.get(carrierID, None)
        if route is None:
            # print(f'No route found for carrierID: {carrierID}')
            return

        progress = route['progress']
        if progress == route['length']:
            # print(f'Route for carrierID: {carrierID} is already complete.')
            return

        if route['route'].at[progress, 'Done']:
            # print(f'Current step for carrierID: {carrierID} is already marked as done.')
            return

        system = route['route'].at[progress, 'System Name']
        # print(f'Copying system name to clipboard for {self.model.get_name(carrierID)}, system: {system}')
        
        self.copy_to_clipboard(system)

    def setup_tray_icon(self):
        if self.view.checkbox_minimize_to_tray_var.get():
            if sys.platform in ['win32', 'linux']:
                if self.tray_icon is None:
                    icon = Icon(
                        'Elite Dangerous Carrier Manager',
                        Image.open(getResourcePath(path.join('images','EDCM.png'))),
                        'EDCM',
                        Menu(
                            MenuItem('Show', self._on_show, default=True),
                            MenuItem('Quit', self._on_quit)
                        )
                    )
                    self.tray_icon = icon
                    if self.tray_icon.HAS_MENU:
                        threading.Thread(target=self.tray_icon.run, daemon=True).start()
                        self.root.bind('<Unmap>', lambda e: self._on_minimize() if self.root.state() == 'iconic' else None)
                    else:
                        self.view.show_message_box_warning('Error', 'System tray not supported on this system, minimize to tray disabled\n \
                                                        for more information, check the FAQ on the GitHub page.')
                        self.tray_icon = None
                        self.view.checkbox_minimize_to_tray_var.set(False)
                else:
                    # tray icon already exists
                    pass
            else:
                self.view.show_message_box_warning('Error', 'System tray not supported on this system, minimize to tray disabled\n \
                                                for more information, check the FAQ on the GitHub page.')
                self.tray_icon = None
                self.view.checkbox_minimize_to_tray_var.set(False)
                self.view.checkbox_minimize_to_tray.config(state='disabled')
        else:
            if self.tray_icon is not None:
                self.tray_icon.stop()
                self.tray_icon = None
            self.root.unbind('<Unmap>')
            self.root.deiconify()

    def _on_show(self, icon, item):
        self._queue_ui_callback(self.root.deiconify)

    def _on_quit(self, icon, item):
        icon.stop()
        self._queue_ui_callback(self.root.destroy)

    def _on_minimize(self):
        self._send_to_tray()

    def _send_to_tray(self):
        if self.tray_icon.HAS_NOTIFICATION and not self.minimize_hint_sent:
            self.tray_icon.notify(
                'EDCM is still running. Click the tray icon to restore the window.',
                'EDCM Minimized to Tray'
            )
            self.minimize_hint_sent = True
        self.root.withdraw()

    def save_window_geometry_on_configure(self, popup: Toplevel | None = None):
        window = popup if popup is not None else self.root
        key = 'route_window_size' if popup is not None else 'window_size'
        last_geometry = window.geometry() if window.winfo_ismapped() else None

        def on_configure(event):
            nonlocal last_geometry
            # The window binding also receives Configure events from child widgets.
            if event.widget is not window or (popup is not None and popup.state() != 'normal'):
                return
            geometry = window.geometry()
            if last_geometry is not None and geometry != last_geometry:
                self._on_configure(key, geometry)
            last_geometry = geometry

        window.bind('<Configure>', on_configure, add='+')

    @debounce(5)
    def _on_configure(self, key: str, geometry: str):
        self.settings.set_config('UI', key, value=geometry)
        self.settings.merge_config()
