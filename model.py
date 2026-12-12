import os

import pandas as pd
from os import listdir, path
import re
import json
import threading
import locale
import inspect
import hashlib
from copy import deepcopy
from math import isfinite
from datetime import datetime, timezone, timedelta
from humanize import naturaltime
from random import random
from typing import Callable, Iterator, Literal, NamedTuple, Sequence
from collections import namedtuple, deque
from utility import getHMS, getHammerCountdown, getResourcePath, getJournalPath, getRoutePath, write_route_csv
from config import PADLOCK, CD, CD_cancel, JUMPLOCK, ladder_systems, AVG_JUMP_CAL_WINDOW, ASSUME_DECCOM_AFTER

_SINGLE_DIGIT_TOKEN = re.compile(r'(?<!\d)(\d)(?!\d)')
_CARRIER_CALLSIGN_PATTERN = re.compile(r'^[A-Z0-9]{3}-[A-Z0-9]{3}$')


def get_route_progress(waypoints: Sequence[str], progress: int, system_name: str | None, *, confirmed_jump: bool = True) -> int:
    if progress >= len(waypoints) or not isinstance(system_name, str):
        return progress

    system_name = system_name.strip().casefold()
    names = [name.strip().casefold() for name in waypoints]
    if confirmed_jump and system_name == names[progress]:
        return progress + 1

    # A known location or a detour to a visited system could be an earlier occurrence.
    if system_name in names[:progress]:
        return progress
    return next((index + 1 for index in range(progress, len(names)) if names[index] == system_name), progress)

def format_local_datetime_aligned(dt: datetime) -> str:
    """
    Keep user's locale date/time format (%x %X), but pad single-digit numeric
    fields so visual width is consistent (e.g. 8 -> 08, 2/3 -> 02/03).
    Works on Windows + Linux.
    """
    s = dt.astimezone().strftime('%x %X')
    return _SINGLE_DIGIT_TOKEN.sub(r'0\1', s)

class JournalReader:
    _timestamp_pattern = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')

    @classmethod
    def version_hash(cls) -> str:
        src = inspect.getsource(cls)
        return hashlib.md5(src.encode('utf-8')).hexdigest()

    def __init__(self, journal_paths:list[str], dropout:bool=False, droplist:list[str]=None):
        self.version = self.version_hash()
        
        self.journal_paths = journal_paths
        self.journal_processed = set()
        self.journal_latest = {}
        self.journal_latest_unknown_fid = {}
        self._journal_pending = {}
        # File progress is independent of account identity and displayed session status.
        self._journal_cursors = {}
        self._load_games = []
        self._carrier_locations = []
        self._jump_requests = []
        self._jump_cancels = []
        self._stats = []
        self._trade_orders = []
        self._carrier_buys = []
        self._trit_deposits = []
        self._carrier_owners = {}
        self._docking_perms = []
        self._squadron_startup = []
        self._docked = []
        self._undocked = []
        self._fsd_jumps = []
        self._music_tracks = []
        self.tracked_items = ['load_games', 'carrier_locations', 'jump_requests', 'jump_cancels', 'stats', 'trade_orders', 'carrier_buys', 'trit_deposits', 'docking_perms', 'squadron_startup', 'docked', 'undocked', 'fsd_jumps', 'music_tracks']
        self._last_items_count = {item_type: len(getattr(self, f'_{item_type}')) for item_type in self.tracked_items}
        self._last_items_count_pending = {item_type: len(getattr(self, f'_{item_type}')) for item_type in self.tracked_items}
        self.dropout = dropout
        self.droplist = droplist
        if self.dropout == True:
            if self.droplist is None:
                print('Dropout mode active, journal data is randomly dropped')
                self.droplist = [i for i in range(len(self.tracked_items) + 1) if random() < 0.5]
                for i in self.droplist:
                    print(f'{(self.tracked_items + ["carrier_owners"])[i]} was dropped')
            else:
                print('Dropout mode active, journal data is dropped')
                self.droplist = [(self.tracked_items + ["carrier_owners"]).index(i) for i in self.droplist]
                for i in self.droplist:
                    print(f'{(self.tracked_items + ["carrier_owners"])[i]} was dropped')

    def read_journals(self):
        journals = []
        for journal_path in self.journal_paths:
            try:
                files = listdir(journal_path)
            except OSError as e:
                print(f'{journal_path} {e}')
                continue
            r = r'^Journal\.\d{4}-\d{2}-\d{2}T\d{6}\.\d{2}\.log$'
            journal_files = sorted([i for i in files if re.fullmatch(r, i)], reverse=False)
            journals += [path.join(journal_path, i) for i in journal_files]
        directory_order = {path.normcase(path.abspath(directory)): index
                           for index, directory in enumerate(self.journal_paths)}

        def journal_order(filename):
            # Directory enumeration can temporarily omit a known newer journal.
            directory = path.normcase(path.abspath(path.dirname(filename)))
            return directory_order.get(directory, -1), path.basename(filename)

        for journal in journals:
            newer_latest = {fid: info for fid, info in self.journal_latest.items()
                            if journal_order(info['filename']) > journal_order(journal)}
            if journal in self._journal_pending:
                pending = self._journal_pending[journal]
                # A delayed tail may reveal its FID only after a newer journal is active.
                self._read_journal(journal, pending['byte_pos'], pending['fid'], set(newer_latest))
            elif journal not in self.journal_processed:
                self._read_journal(journal)
            elif journal in self._journal_cursors:
                cursor = self._journal_cursors[journal]
                try:
                    has_updates = path.getsize(journal) > cursor['byte_pos']
                except OSError as e:
                    print(f'{journal} {e}')
                    continue
                if has_updates:
                    self._read_journal(journal, cursor['byte_pos'], cursor['fid'])
            # Older shared files may still grow without replacing a newer session's display.
            self.journal_latest.update(newer_latest)
            # Once a newer journal identifies the same commander, the old tail is final.
            for pending_path, pending in list(self._journal_pending.items()):
                latest = self.journal_latest.get(pending['fid'])
                if latest is not None and journal_order(latest['filename']) > journal_order(pending_path):
                    self._retire_pending_journal(pending_path)

    def _retire_pending_journal(self, journal_path:str):
        self._journal_pending.pop(journal_path, None)
        self._journal_cursors.pop(journal_path, None)
        self.journal_latest_unknown_fid.pop(journal_path, None)
        self.journal_processed.add(journal_path)

    def _remember_journal_cursor(self, journal_path:str, byte_pos:int, fid:str|None):
        self._journal_cursors[journal_path] = {'byte_pos': byte_pos, 'fid': fid}
        for info in self.journal_latest.values():
            if info['filename'] == journal_path:
                info['byte_pos'] = byte_pos
        if journal_path in self.journal_latest_unknown_fid:
            self.journal_latest_unknown_fid[journal_path]['byte_pos'] = byte_pos
        self.journal_processed.add(journal_path)

    def _read_journal(self, journal_path:str, byte_pos:int=0, fid_last:str|None=None,
                      superseded_fids:set[str]|None=None):
        items = []
        incomplete = False
        try:
            with open(journal_path, 'rb') as f:
                f.seek(byte_pos)
                while True:
                    byte_pos_new = f.tell()
                    line = f.readline()
                    if not line:
                        break
                    if not line.endswith(b'\n'):
                        incomplete = True
                        break
                    try:
                        item = json.loads(line.decode('utf-8'))
                        if not isinstance(item, dict) or not isinstance(item.get('event'), str) or not item['event']:
                            raise ValueError('Journal record must have an event name')
                        if item['event'] == 'Commander' and (not isinstance(item.get('FID'), str) or not item['FID']):
                            raise ValueError('Commander record must have an FID')
                        if item['event'] == 'CarrierStats' and type(item.get('CarrierID')) is not int:
                            raise ValueError('CarrierStats record must have a CarrierID')
                        self._timestamp_key(item)
                        items.append(item)
                    except (UnicodeDecodeError, ValueError, KeyError) as e:
                        # Skip damaged complete records; partial records wait for a newline.
                        print(f'{journal_path} {e}')
        except OSError as e:
            print(f'{journal_path} {e}')
            return

        if len(items) == 0:
            # Advance over malformed complete lines without changing known identity/status.
            self._remember_journal_cursor(journal_path, byte_pos_new, fid_last)
            if incomplete:
                self._journal_pending[journal_path] = {'byte_pos': byte_pos_new, 'fid': fid_last}
            else:
                self._journal_pending.pop(journal_path, None)
            return
        # An unknown-FID tail may reveal its identity only after its successor was read.
        # Retire it before parsing, so historical events cannot reach incremental consumers.
        fids = [item['FID'] for item in items if item['event'] == 'Commander']
        if superseded_fids:
            pending_fid = fids[0] if fids and all(fid == fids[0] for fid in fids) else fid_last
            if pending_fid in superseded_fids:
                self._retire_pending_journal(journal_path)
                return
        parsed_fid, is_active = self._parse_items(items, fid_last)
        if fids and parsed_fid is None:
            fid = None
        elif fid_last is None:
            fid = parsed_fid
        elif parsed_fid is not None and parsed_fid != fid_last:
            fid = None
        else:
            fid = fid_last
        self._remember_journal_cursor(journal_path, byte_pos_new, fid)
        if incomplete:
            self._journal_pending[journal_path] = {'byte_pos': byte_pos_new, 'fid': fid}
        else:
            self._journal_pending.pop(journal_path, None)
        if is_active:
            if fid is None:
                match = re.search(r'\d{4}-\d{2}-\d{2}T\d{6}', journal_path)
                if datetime.now() - datetime.strptime(match.group(0), '%Y-%m-%dT%H%M%S') < timedelta(hours=1): # allows one hour for fid to show up
                    self.journal_latest_unknown_fid[journal_path] = {'filename': journal_path, 'byte_pos': byte_pos_new, 'is_active': is_active}
                else:
                    self.journal_latest_unknown_fid.pop(journal_path, None)
            else:
                self.journal_latest_unknown_fid.pop(journal_path, None)
                self.journal_latest[fid] = {'filename': journal_path, 'byte_pos': byte_pos_new, 'is_active': is_active}
        else:
            self.journal_latest_unknown_fid.pop(journal_path, None)
            if fid is not None:
                self.journal_latest[fid] = {'filename': journal_path, 'byte_pos': byte_pos_new, 'is_active': is_active}
        self.journal_processed.add(journal_path)


    def _parse_items(self, items:list, fid_last:str|None=None) -> tuple[str|None, bool]:
        fid_parsed = None
        fid_temp = [i['FID'] for i in items if i['event'] =='Commander']
        if len(fid_temp) > 0:
            if all(i == fid_temp[0] for i in fid_temp):
                fid_parsed = fid_temp[0]
        fid = fid_parsed if fid_temp else fid_last
        for item in items:
            if item['event'] == 'LoadGame':
                self._load_games.append(item)
            if item['event'] == 'CarrierLocation':
                self._carrier_locations.append(item)
            if item['event'] == 'CarrierJumpRequest':
                self._jump_requests.append(item)
            if item['event'] == 'CarrierJumpCancelled':
                self._jump_cancels.append(item)
            if item['event'] == 'CarrierStats':
                self._stats.append(item)
                if fid is not None and item.get('CarrierType', None) != 'SquadronCarrier':
                    self._carrier_owners.setdefault(item['CarrierID'], fid)
            if item['event'] == 'CarrierDepositFuel':
                self._trit_deposits.append(item)
            if item['event'] == 'CarrierTradeOrder':
                self._trade_orders.append(item)
            if item['event'] == 'CarrierBuy':
                self._carrier_buys.append(item)
            if item['event'] == 'CarrierDockingPermission':
                self._docking_perms.append(item)
            if item['event'] == 'SquadronStartup':
                item['FID'] = fid
                self._squadron_startup.append(item)
            if item['event'] == 'Docked':
                item['FID'] = fid
                self._docked.append(item)
            if item['event'] == 'Undocked':
                item['FID'] = fid
                self._undocked.append(item)
            if item['event'] == 'FSDJump':
                item['FID'] = fid
                self._fsd_jumps.append(item)
            if item['event'] == 'Music':
                item['FID'] = fid
                self._music_tracks.append(item)
                
        is_active = len(items) == 0 or items[-1]['event'] != 'Shutdown'
        return fid_parsed, is_active
    
    @classmethod
    def _timestamp_key(cls, item) -> str:
        timestamp = item['timestamp']
        if not isinstance(timestamp, str) or cls._timestamp_pattern.fullmatch(timestamp) is None:
            raise ValueError(f'Invalid journal timestamp {timestamp!r}: expected YYYY-MM-DDTHH:MM:SSZ')
        try:
            datetime.fromisoformat(timestamp[:-1])
        except ValueError as e:
            raise ValueError(f'Invalid journal timestamp {timestamp!r}: invalid date or time') from e
        return timestamp

    def _get_parsed_items(self):
        return [sorted(getattr(self, f'_{item_type}'), key=self._timestamp_key, reverse=True)
                for item_type in self.tracked_items] + [self._carrier_owners]
    
    def get_items(self) -> list:
        self._last_items_count_pending = {item_type: len(getattr(self, f'_{item_type}')) for item_type in self.tracked_items}
        items = self._get_parsed_items()
        if self.dropout:
            for i in self.droplist:
                items[i] = type(items[i])()
        return items
    
    def get_new_items(self) -> list:
        items = []
        for item_type in self.tracked_items:
            items.append(getattr(self, f'_{item_type}')[self._last_items_count[item_type]:])
        self._last_items_count_pending = {item_type: len(getattr(self, f'_{item_type}')) for item_type in self.tracked_items}
        return items + [self._carrier_owners]
    
    def update_items_count(self):
        self._last_items_count = self._last_items_count_pending.copy()

    def get_latest_active_journals(self) -> dict[str, str]|None:
        results = {}
        for fid, info in self.journal_latest.items():
            if info['is_active']:
                results[fid] = info['filename']
        return results if results else None
        
    def get_active_unknown_fid_journals(self) -> dict[str, str]|None:
        results = {}
        for journal, info in self.journal_latest_unknown_fid.items():
            if info['is_active']:
                results[journal] = info['filename']
        return results if results else None

class CarrierModel:
    def __init__(self, journal_paths:list[str], journal_reader:JournalReader|None=None, dropout:bool=False, droplist:list[str]=None, music_tracking_len:int=3):
        self.journal_reader = journal_reader if journal_reader else JournalReader(journal_paths, dropout=dropout, droplist=droplist)
        self.dropout = dropout
        self.droplist = droplist
        self.carriers = {}
        self._field_update_times = {}
        self.carriers_updated = {}
        self.cmdr_balances = {}
        self.cmdr_names = {}
        self._load_game_times = {}
        self.cmdr_squadrons = {}
        self.cmdr_locations = {}
        self.carrier_owners = {}
        self.active_timer = False
        self.manual_timers = {}
        self.routes = {}
        self.cmdr_music: dict[str, deque[str]] = {}
        self._music_tracking_len = music_tracking_len
        self.journal_paths = journal_reader.journal_paths if journal_reader else journal_paths
        # self.read_counter = 0
        self._ignore_list = []
        self._sfc_white_list = []
        self._notify_while_ignored_list = []
        self.custom_order = []
        self._squadron_abbv_mapping = {}
        self._callback_status_change = lambda carrierID, status_old, status_new: print(f'{self.get_name(carrierID)} status changed from {status_old} to {status_new}')
        self._callback_music_change = lambda fid, music_tracks: print(f'{fid} music changed, sequence: {music_tracks}')
        self.df_commodities = pd.read_csv(getResourcePath(path.join('3rdParty', 'aussig.BGS-Tally', 'commodity.csv')))
        self.df_commodities['symbol'] = self.df_commodities['symbol'].str.lower()
        self.df_commodities = self.df_commodities.set_index('symbol')
        self.df_commodities_rare = pd.read_csv(getResourcePath(path.join('3rdParty', 'aussig.BGS-Tally', 'rare_commodity.csv')))
        self.df_commodities_rare['symbol'] = self.df_commodities_rare['symbol'].str.lower()
        self.df_commodities_rare = self.df_commodities_rare.set_index('symbol')
        self.df_commodities_all = pd.concat([self.df_commodities, self.df_commodities_rare])
        self.df_upkeeps = pd.DataFrame(
            {'Service': {0: 'Refuel', 1: 'Repair', 2: 'Rearm', 3: 'Shipyard', 4: 'Outfitting', 5: 'Exploration', 6: 'VistaGenomics', 7: 'PioneerSupplies', 8: 'Bartender', 9: 'VoucherRedemption', 10: 'BlackMarket'}, 'Active': {0: 1500000, 1: 1500000, 2: 1500000, 3: 6500000, 4: 5000000, 5: 1850000, 6: 1500000, 7: 5000000, 8: 1750000, 9: 1850000, 10: 2000000}, 'Paused': {0: 750000, 1: 750000, 2: 750000, 3: 1800000, 4: 1500000, 5: 700000, 6: 700000, 7: 1500000, 8: 1250000, 9: 850000, 10: 1250000}, 'Off': {0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10: 0}}
            ).set_index('Service')
        try:
            locale.setlocale(locale.LC_ALL, '')
        except locale.Error:
            locale.setlocale(locale.LC_ALL, 'C')
        self.read_journals()
        self.read_routes()
        self.update_carriers(datetime.now(timezone.utc))

    def read_routes(self):
        now = datetime.now(timezone.utc)
        for carrierID, carrier in self.carriers.items():
            route_path = getRoutePath(carrierID)
            if route_path is None:
                continue
            try:
                saved_at = datetime.fromtimestamp(os.path.getmtime(route_path), timezone.utc)
                route = pd.read_csv(route_path, keep_default_na=False, dtype={'Done': bool, 'System Name': str})
                if (route.empty or not {'Done', 'System Name'}.issubset(route.columns)
                        or route['System Name'].str.strip().eq('').any()):
                    raise ValueError('Route CSV is missing waypoints or required columns')
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                print(f'Could not read saved route {route_path}: {error}')
                continue

            progress = next((index for index, done in enumerate(route['Done']) if not done), len(route))
            caught_up = self._get_route_progress_since_save(route['System Name'].tolist(), progress, carrier, saved_at, now)
            if caught_up > progress:
                updated = route.copy()
                updated.loc[updated.index[:caught_up], 'Done'] = True
                try:
                    write_route_csv(route_path, updated)
                except OSError as error:
                    print(f'Could not save recovered route progress to {route_path}: {error}')
                else:
                    route = updated
                    progress = caught_up

            self.routes[carrierID] = {'route': route, 'progress': progress, 'length': len(route)}

    def _get_route_progress_since_save(self, waypoints: list[str], progress: int, carrier: dict, saved_at: datetime, now: datetime) -> int:
        if progress == len(waypoints):
            return progress

        jumps = carrier['jumps']
        arrived = jumps.loc[(jumps['DepartureTime'] > saved_at) & (jumps['DepartureTime'] <= now)]
        latest_arrival = saved_at
        for system_name, latest_arrival in arrived.sort_values('DepartureTime')[['SystemName', 'DepartureTime']].itertuples(index=False, name=None):
            progress = get_route_progress(waypoints, progress, system_name)

        location = carrier['CarrierLocation']
        if location['timestamp'] is not None and latest_arrival < location['timestamp'] <= now:
            progress = get_route_progress(waypoints, progress, location['SystemName'], confirmed_jump=False)
        return progress

    def read_journals(self):
        self.journal_reader.read_journals()
        first_read = self.carriers == {}
        load_games, carrier_locations, jump_requests, jump_cancels, stats, trade_orders, carrier_buys, trit_deposits, docking_perms, squadrons, docked, undocked, fsd_jumps, music_tracks, self.carrier_owners = self.journal_reader.get_items() if first_read else self.journal_reader.get_new_items()
        # print(self.read_counter, first_read, len(load_games), len(carrier_locations), len(jump_requests), len(jump_cancels), len(stats), len(trade_orders), len(carrier_buys), len(trit_deposits), len(docking_perms))
        # self.read_counter += 1
        self.process_load_games(load_games, first_read)

        self.process_itinerary(docked, undocked, fsd_jumps, first_read)
        
        self.process_stats(stats, first_read)
        
        self.process_carrier_buys(carrier_buys, first_read)

        self.process_trit_deposits(trit_deposits, first_read)

        self.process_docking_perms(docking_perms, first_read)
        
        self.process_carrier_locations(carrier_locations, first_read)

        self.process_jumps(jump_requests, jump_cancels, first_read)

        self.process_trade_orders(trade_orders, first_read)

        self.process_squadrons(squadrons, first_read)

        self.process_music_tracks(music_tracks, first_read)

        self.fill_missing_data()

        self.update_ignore_list()

        self.journal_reader.update_items_count()

    def process_load_games(self, load_games, first_read:bool=True):
        for load_game in sorted(load_games, key=lambda item: item['timestamp']):
            fid = load_game['FID']
            timestamp = datetime.strptime(load_game['timestamp'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
            if fid not in self._load_game_times or timestamp >= self._load_game_times[fid]:
                self._load_game_times[fid] = timestamp
                self.cmdr_balances[fid] = load_game['Credits']
                self.cmdr_names[fid] = load_game['Commander']
    
    def process_itinerary(self, docked, undocked, fsd_jumps, first_read:bool=True):
        df_events = pd.DataFrame(docked + undocked + fsd_jumps, columns=['timestamp', 'event', 'StationName', 'StarSystem', 'MarketID', 'FID'], )
        df_events['timestamp'] = df_events['timestamp'].apply(lambda x: datetime.strptime(x, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc))
        df_events = df_events.sort_values(by='timestamp', ascending=True).reset_index(drop=True)
        df_events = df_events.astype({'MarketID': 'Int64'})

        for fid in df_events['FID'].unique():
            df_fid = df_events[df_events['FID'] == fid].copy()
            if df_fid.empty:
                if fid not in self.cmdr_locations.keys():
                    self.cmdr_locations[fid] = pd.DataFrame(columns=['StarSystem', 'StationName', 'MarketID', 'DockedAt', 'UndockedAt', 'JumpedInAt'])
            else:
                df_old:pd.DataFrame = self.cmdr_locations.get(fid, pd.DataFrame(columns=['StarSystem', 'StationName', 'MarketID', 'DockedAt', 'UndockedAt', 'JumpedInAt'])).copy()
                df_old = df_old.astype({'MarketID': 'Int64'})
                itinerary = df_old.to_dict('records')
                for i in range(df_fid.shape[0]):
                    event = df_fid.iloc[i]
                    if event['event'] == 'Docked':
                        if len(itinerary) == 0 or pd.isna(event['StarSystem']) or pd.isna(itinerary[-1]['StarSystem']) or itinerary[-1]['StarSystem'] != event['StarSystem'] or pd.notna(itinerary[-1]['DockedAt']):
                            itinerary.append({'StarSystem': event['StarSystem'], 'StationName': event['StationName'], 'MarketID': event['MarketID'], 'DockedAt': event['timestamp'], 'UndockedAt': None, 'JumpedInAt': None})
                        else:
                            itinerary[-1]['DockedAt'] = event['timestamp']
                            itinerary[-1]['StationName'] = event['StationName']
                            itinerary[-1]['MarketID'] = event['MarketID']
                    elif event['event'] == 'Undocked':
                        if len(itinerary) == 0 or pd.isna(event['MarketID']) or pd.isna(itinerary[-1]['MarketID']) or itinerary[-1]['MarketID'] != event['MarketID'] or pd.notna(itinerary[-1]['UndockedAt']):
                            itinerary.append({'StarSystem': None, 'StationName': event['StationName'], 'MarketID': event['MarketID'], 'DockedAt': None, 'UndockedAt': event['timestamp'], 'JumpedInAt': None})
                        else:
                            itinerary[-1]['UndockedAt'] = event['timestamp']
                            itinerary[-1]['StationName'] = event['StationName']
                            if pd.notna(itinerary[-1]['StarSystem']) and itinerary[-1]['StationName'] == event['StationName']:
                                itinerary[-1]['StarSystem'] = itinerary[-1]['StarSystem']
                    elif event['event'] == 'FSDJump':
                        itinerary.append({'StarSystem': event['StarSystem'], 'StationName': None, 'MarketID': None, 'DockedAt': None, 'UndockedAt': None, 'JumpedInAt': event['timestamp']})
                    else:
                        raise ValueError(f'Unknown event type {event["event"]} in itinerary events')

                df_itinerary = pd.DataFrame(itinerary)
                df_itinerary = df_itinerary.astype({'MarketID': 'Int64'})
                self.cmdr_locations[fid] = df_itinerary.copy()

    def _accept_field_update(self, carrierID, field, timestamp, from_stats=True):
        times = self._field_update_times.setdefault(carrierID, {})
        previous = times.get(field)
        # Stats retain precedence over other events recorded in the same second.
        update = (timestamp, from_stats)
        if previous is not None and update < previous:
            return False
        times[field] = update
        return True

    def process_stats(self, stats, first_read:bool=True):
        def usable_number(value):
            try:
                return not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value)
            except OverflowError:
                return False

        # Initial results are newest-first. Replay them oldest-first so damaged
        # fields can retain older usable values while healthy fields advance.
        if first_read:
            # Preserve the reader's carrier order when replaying their records.
            for stat in stats:
                self.carriers.setdefault(stat['CarrierID'], {})
        for stat in sorted(stats, key=lambda item: item['timestamp']) if first_read else stats:
            carrierID = stat['CarrierID']
            timestamp = datetime.strptime(stat['timestamp'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
            carrier = self.carriers.setdefault(stat['CarrierID'], {
                'isSquadronCarrier': stat.get('CarrierType') == 'SquadronCarrier',
            })
            if first_read:
                carrier['isSquadronCarrier'] = stat.get('CarrierType') == 'SquadronCarrier'
            owner = self.carrier_owners.get(stat['CarrierID'])
            for key, default in (('Callsign', 'Unknown'), ('Name', 'Unknown'), ('PendingDecom', False)):
                source_key = 'PendingDecommission' if key == 'PendingDecom' else key
                carrier.setdefault(key, default)
                if (isinstance(stat.get(source_key), type(default))
                        and self._accept_field_update(carrierID, key, timestamp)):
                    carrier[key] = stat[source_key]
            carrier['CMDRName'] = self.cmdr_names.get(owner)
            if carrier.get('StatTime') is None or timestamp >= carrier['StatTime']:
                carrier['StatTime'] = timestamp
            fuel = carrier.setdefault('Fuel', {'FuelLevel': 'Unknown', 'JumpRange': 'Unknown'})
            for source_key, key in (('FuelLevel', 'FuelLevel'), ('JumpRangeCurr', 'JumpRange')):
                if (usable_number(stat.get(source_key))
                        and self._accept_field_update(carrierID, key, timestamp)):
                    fuel[key] = stat[source_key]
                    if key == 'FuelLevel':
                        fuel.pop('DepotTime', None)
            permissions = carrier.setdefault('DockingPerm', {'DockingAccess': None, 'AllowNotorious': None})
            for key, value_type in (('DockingAccess', str), ('AllowNotorious', bool)):
                if (isinstance(stat.get(key), value_type)
                        and self._accept_field_update(carrierID, key, timestamp)):
                    permissions[key] = stat[key]
            finance = carrier.setdefault('Finance', {'CarrierBalance': None, 'CmdrBalance': None})
            finance['CmdrBalance'] = self.cmdr_balances.get(owner)
            for section, mapping in (
                ('Finance', {'CarrierBalance': 'CarrierBalance'}),
                ('SpaceUsage', {'Crew': 'Services', 'Cargo': 'Cargo', 'CargoSpaceReserved': 'BuyOrder',
                                'ShipPacks': 'ShipPacks', 'ModulePacks': 'ModulePacks', 'FreeSpace': 'FreeSpace'}),
            ):
                target = carrier.setdefault(section, {key: None for key in mapping.values()})
                values = stat.get(section)
                if not isinstance(values, dict):
                    print(f"Ignoring invalid CarrierStats {section} for {stat['CarrierID']}")
                    continue
                for source_key, key in mapping.items():
                    value = values.get(source_key)
                    if usable_number(value):
                        if self._accept_field_update(carrierID, (section, key), timestamp):
                            target[key] = value
                    else:
                        print(f"Ignoring invalid CarrierStats {section}.{source_key} for {stat['CarrierID']}")
            try:
                crew = stat['Crew']
                if crew is not None and (not isinstance(crew, list) or any(
                    not isinstance(row, dict) or not isinstance(row.get('CrewRole'), str)
                    or not isinstance(row.get('Activated'), bool)
                    or (row.get('Enabled') is not None and not isinstance(row['Enabled'], bool))
                    for row in crew
                )):
                    raise ValueError('invalid crew collection')
                df_services = pd.DataFrame(crew, columns=['CrewRole', 'Activated', 'Enabled']).set_index('CrewRole')
                df_services.loc[:, 'Enabled'] = df_services['Enabled'].convert_dtypes().fillna(False)
                if self._accept_field_update(carrierID, 'Services', timestamp):
                    carrier['Services'] = df_services.drop(['Captain', 'CarrierFuel', 'Commodities'], axis=0, errors='ignore')
            except (KeyError, TypeError, ValueError) as exc:
                print(f"Ignoring invalid CarrierStats Crew for {stat['CarrierID']}: {exc}")
                if 'Services' not in carrier:
                    carrier['Services'] = pd.DataFrame(columns=['CrewRole', 'Activated', 'Enabled']).set_index('CrewRole')

    def process_carrier_buys(self, carrier_buys, first_read:bool=True):
        for carrier_buy in carrier_buys:
            if carrier_buy['CarrierID'] not in self.carriers.keys():
                self.carriers[carrier_buy['CarrierID']] = {'Callsign': carrier_buy['Callsign'], 'Name': 'Unknown', 'CMDRName': self.cmdr_names[self.carrier_owners[carrier_buy['CarrierID']]] if carrier_buy['CarrierID'] in self.carrier_owners.keys() and self.carrier_owners[carrier_buy['CarrierID']] in self.cmdr_names.keys() else None}
            if 'SpawnLocation' not in self.carriers[carrier_buy['CarrierID']].keys():
                self.carriers[carrier_buy['CarrierID']]['SpawnLocation'] = carrier_buy['Location']
            if 'TimeBought' not in self.carriers[carrier_buy['CarrierID']].keys():
                self.carriers[carrier_buy['CarrierID']]['TimeBought'] = datetime.strptime(carrier_buy['timestamp'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)    
    
    def process_trit_deposits(self, trit_deposits, first_read:bool=True):
        for trit_deposit in sorted(trit_deposits, key=lambda item: item['timestamp']):
            carrierID = trit_deposit['CarrierID']
            if carrierID in self.carriers:
                timestamp = datetime.strptime(trit_deposit['timestamp'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
                fuel = self.carriers[carrierID].setdefault('Fuel', {'FuelLevel': 'Unknown', 'JumpRange': 'Unknown'})
                if self._accept_field_update(carrierID, 'FuelLevel', timestamp, from_stats=False):
                    fuel.update(FuelLevel=trit_deposit['Total'], DepotTime=timestamp)
                if self._accept_field_update(carrierID, 'JumpRange', timestamp, from_stats=False):
                    fuel['JumpRange'] = None
    
    def process_docking_perms(self, docking_perms, first_read:bool=True):
        for docking_perm in sorted(docking_perms, key=lambda item: item['timestamp']):
            carrierID = docking_perm['CarrierID']
            if carrierID in self.carriers:
                permission_time = datetime.strptime(docking_perm['timestamp'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
                permissions = self.carriers[carrierID].setdefault('DockingPerm', {'DockingAccess': None, 'AllowNotorious': None})
                for key in ('DockingAccess', 'AllowNotorious'):
                    if self._accept_field_update(carrierID, key, permission_time, from_stats=False):
                        permissions[key] = docking_perm[key]

    def process_carrier_locations(self, carrier_locations, first_read:bool=True):
        for carrier_location in carrier_locations:
            if carrier_location['CarrierID'] in self.carriers.keys():
                if not first_read or 'CarrierLocation' not in self.carriers[carrier_location['CarrierID']].keys():
                    self.carriers[carrier_location['CarrierID']]['CarrierLocation'] = {'SystemName': carrier_location['StarSystem'], 'Body': None, 'BodyID': carrier_location['BodyID'], 'timestamp': datetime.strptime(carrier_location['timestamp'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)}
    
    def process_jumps(self, jump_requests, jump_cancels, first_read:bool=True):
        jumps = pd.DataFrame(jump_requests + jump_cancels, columns=['CarrierID', 'timestamp', 'event', 'SystemName', 'Body', 'BodyID', 'DepartureTime']).sort_values('timestamp', ascending=False)
        for carrierID in self.carriers.keys():
            fc_jumps = jumps[jumps['CarrierID'] == carrierID][['timestamp', 'event', 'SystemName', 'Body', 'BodyID', 'DepartureTime']].copy()
            fc_jumps['timestamp'] = fc_jumps['timestamp'].apply(lambda x: datetime.strptime(x, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc))
            last_cancel = fc_jumps[fc_jumps['event'] == 'CarrierJumpCancelled'].iloc[0] if len(fc_jumps[fc_jumps['event'] == 'CarrierJumpCancelled']) > 0 else None
            if first_read or last_cancel is not None:
                self.carriers[carrierID]['last_cancel'] = last_cancel
            if len(fc_jumps) == 0:
                if first_read or 'jumps' not in self.carriers[carrierID].keys():
                    self.carriers[carrierID]['jumps'] = pd.DataFrame(columns=['timestamp', 'event', 'SystemName', 'Body', 'BodyID', 'DepartureTime']).copy()
                    self.carriers[carrierID]['last_cancel'] = None
                continue
            cancelled = []
            flag = False
            for item in range(len(fc_jumps)):
                if fc_jumps.iloc[item]['event'] == 'CarrierJumpCancelled':
                    flag = True
                    cancelled.append(None)
                elif flag:
                    cancelled.append(True)
                    flag = False
                else:
                    cancelled.append(False)
            fc_jumps['cancelled'] = cancelled
            fc_jumps = fc_jumps[fc_jumps['cancelled'] == False].drop(['event', 'cancelled'], axis=1)
            # Only historical records support inferring a missing departure time.
            fc_jumps_no_departure_time = fc_jumps[fc_jumps['DepartureTime'].isna() &
                (fc_jumps['timestamp'] < datetime(year=2022, month=12, day=1, tzinfo=timezone.utc))].copy()
            fc_jumps_no_departure_time['DepartureTime'] = fc_jumps_no_departure_time['timestamp'] + timedelta(minutes=15)
            fc_jumps_with_departure_time = fc_jumps[fc_jumps['DepartureTime'].notna()].copy()
            fc_jumps_with_departure_time['DepartureTime'] = fc_jumps_with_departure_time['DepartureTime'].apply(lambda x: datetime.strptime(x, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc))
            fc_jumps = pd.concat([fc_jumps_with_departure_time, fc_jumps_no_departure_time])
            fc_jumps = fc_jumps.sort_values('timestamp', ascending=False)
            if not first_read:
                old_jumps = self.carriers[carrierID]['jumps'].copy()
                if len(old_jumps) > 0:
                    if flag:
                        old_jumps.drop(0, axis=0, inplace=True)
                    if len(fc_jumps) > 0:
                        fc_jumps = pd.concat([fc_jumps, old_jumps])
                    else:
                        fc_jumps = old_jumps

            # keep a clean, contiguous 0-based index (most recent = 0) so the old_jumps.drop(0, ...)
            fc_jumps = fc_jumps.reset_index(drop=True)
            # only the two most recent jumps and jumps within the averaging window are ever read back out
            # (see calculate_average_jump_costs), so drop everything older to stop this growing without
            # bound for the life of a carrier. fc_jumps is kept sorted most-recent-first, hence iloc here.
            if len(fc_jumps) > 2:
                cutoff = datetime.now(timezone.utc) - timedelta(weeks=AVG_JUMP_CAL_WINDOW + 1)
                keep = fc_jumps['timestamp'] >= cutoff
                keep.iloc[:2] = True
                fc_jumps = fc_jumps[keep].reset_index(drop=True)
            self.carriers[carrierID]['jumps'] = fc_jumps.copy()

    def get_jump_history(self) -> Iterator[tuple[int, pd.DataFrame]]:
        """Rebuild the pre-v1.6.4 full jump history for bulk timer reporting."""
        reader = self.journal_reader
        # Snapshot both append-only lists at the same completed journal update.
        counts = reader._last_items_count
        jump_requests = reader._jump_requests[:counts['jump_requests']]
        jump_cancels = reader._jump_cancels[:counts['jump_cancels']]
        for events in (jump_requests, jump_cancels):
            events.sort(key=lambda event: event['timestamp'], reverse=True)

        jumps = pd.DataFrame(jump_requests + jump_cancels, columns=['CarrierID', 'timestamp', 'event', 'SystemName', 'Body', 'BodyID', 'DepartureTime']).sort_values('timestamp', ascending=False)
        for carrierID in self.sorted_ids_display():
            fc_jumps = jumps[jumps['CarrierID'] == carrierID][['timestamp', 'event', 'SystemName', 'Body', 'BodyID', 'DepartureTime']].copy()
            fc_jumps['timestamp'] = fc_jumps['timestamp'].apply(lambda x: datetime.strptime(x, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc))
            if len(fc_jumps) == 0:
                continue
            cancelled = []
            flag = False
            for item in range(len(fc_jumps)):
                if fc_jumps.iloc[item]['event'] == 'CarrierJumpCancelled':
                    flag = True
                    cancelled.append(None)
                elif flag:
                    cancelled.append(True)
                    flag = False
                else:
                    cancelled.append(False)
            fc_jumps['cancelled'] = cancelled
            fc_jumps = fc_jumps[fc_jumps['cancelled'] == False].drop(['event', 'cancelled'], axis=1)
            # Only historical records support inferring a missing departure time.
            fc_jumps_no_departure_time = fc_jumps[fc_jumps['DepartureTime'].isna() &
                (fc_jumps['timestamp'] < datetime(year=2022, month=12, day=1, tzinfo=timezone.utc))].copy()
            fc_jumps_no_departure_time['DepartureTime'] = fc_jumps_no_departure_time['timestamp'] + timedelta(minutes=15)
            fc_jumps_with_departure_time = fc_jumps[fc_jumps['DepartureTime'].notna()].copy()
            fc_jumps_with_departure_time['DepartureTime'] = fc_jumps_with_departure_time['DepartureTime'].apply(lambda x: datetime.strptime(x, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc))
            fc_jumps = pd.concat([fc_jumps_with_departure_time, fc_jumps_no_departure_time])
            fc_jumps = fc_jumps.sort_values('timestamp', ascending=False)
            yield carrierID, fc_jumps

    def process_trade_orders(self, trade_orders, first_read:bool=True):
        if len(trade_orders) != 0:
            df_trade_orders = pd.DataFrame(trade_orders, columns=['CarrierID', 'timestamp', 'event', 'Commodity', 'Commodity_Localised', 'CancelTrade', 'PurchaseOrder', 'SaleOrder', 'Price']).sort_values('timestamp', ascending=True).reset_index(drop=True).copy()
            for carrierID in self.carriers.keys():
                if 'active_trades' not in self.carriers[carrierID].keys():
                    fc_active_trades = {}
                else:
                    df_active_trades = self.carriers[carrierID]['active_trades']
                    fc_active_trades = {df_active_trades.iloc[i]['Commodity']: df_active_trades.iloc[i].to_dict() for i in range(len(df_active_trades))}
                fc_trade_orders = df_trade_orders[df_trade_orders['CarrierID'] == carrierID]
                new_history = fc_trade_orders[fc_trade_orders['CancelTrade'] != True].copy()
                old_history = self.carriers[carrierID].get('trade_history')
                if old_history is None or old_history.empty:
                    self.carriers[carrierID]['trade_history'] = new_history
                elif not new_history.empty:
                    self.carriers[carrierID]['trade_history'] = pd.concat([old_history, new_history], ignore_index=True)
                if len(fc_trade_orders) > 0:
                    for i in range(len(fc_trade_orders)):
                        order = fc_trade_orders.iloc[i].to_dict()
                        commodity = order['Commodity']
                        if order['CancelTrade'] == True:
                            fc_active_trades.pop(commodity, None)
                        else:
                            fc_active_trades[commodity] = order
                self.carriers[carrierID]['active_trades'] = pd.DataFrame(fc_active_trades.values(), columns=['CarrierID', 'timestamp', 'event', 'Commodity', 'Commodity_Localised', 'CancelTrade', 'PurchaseOrder', 'SaleOrder', 'Price']).sort_values('timestamp', ascending=True).reset_index(drop=True).copy()
                
    def process_squadrons(self, squadrons, first_read:bool=True):
        for squadron in squadrons:
            if squadron['FID'] is not None and (squadron['FID'] not in self.cmdr_squadrons.keys() or not first_read):
                self.cmdr_squadrons[squadron['FID']] = squadron['SquadronName']
        for carrierID in self.carriers.keys():
            if self.carriers[carrierID].get('SquadronName', None) is None or not first_read:
                self.carriers[carrierID]['SquadronName'] = self.cmdr_squadrons.get(self.carrier_owners.get(carrierID, None), None)

    def process_music_tracks(self, music_tracks, first_read:bool=True):
        if first_read:
            self.cmdr_music.clear()
            # Full reads are newest-first. A stable sort keeps same-second tracks in journal order.
            music_tracks = sorted(music_tracks, key=lambda track: track['timestamp'])
        fids = set()
        for music_track in music_tracks:
            track_name = music_track.get('MusicTrack')
            if not isinstance(track_name, str) or not track_name.strip():
                continue
            fid = music_track['FID']
            fids.add(fid)
            if fid not in self.cmdr_music:
                self.cmdr_music[fid] = deque(maxlen=self._music_tracking_len)
            self.cmdr_music[fid].append(track_name)
        if not first_read and fids:
            for fid in fids:
                self._callback_music_change(fid, list(self.cmdr_music[fid]))

    def fill_missing_data(self):
        for carrierID in self.carriers.keys():
            if 'SpawnLocation' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['SpawnLocation'] = 'Unknown'

            if 'TimeBought' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['TimeBought'] = None

            if 'CarrierLocation' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['CarrierLocation'] = {'SystemName': 'Unknown', 'Body': None, 'BodyID': None, 'timestamp': None}
                
            if 'Finance' not in self.carriers[carrierID].keys():
                if self.carriers[carrierID]['TimeBought'] is not None:
                    self.carriers[carrierID]['Finance'] = {'CarrierBalance': 0, 
                                                        'CmdrBalance': self.cmdr_balances[self.carrier_owners[carrierID]] if carrierID in self.carrier_owners.keys() and self.carrier_owners[carrierID] in self.cmdr_balances.keys() else None,
                                                        }
                
            if 'Fuel' not in self.carriers[carrierID].keys():
                if self.carriers[carrierID]['TimeBought'] is not None:
                    self.carriers[carrierID]['Fuel'] = {'FuelLevel': 500, 'JumpRange': 'Unknown'}
                else:
                    self.carriers[carrierID]['Fuel'] = {'FuelLevel': 'Unknown', 'JumpRange': 'Unknown'}

            if 'Services' not in self.carriers[carrierID].keys():
                if self.carriers[carrierID]['TimeBought'] is not None:
                    self.carriers[carrierID]['Services'] = pd.DataFrame({'Activated': {'BlackMarket': False, 'Refuel': False, 'Repair': False, 'Rearm': False, 'VoucherRedemption': False, 'Exploration': False, 'Shipyard': False, 'Outfitting': False}, 'Enabled': {'BlackMarket': False, 'Refuel': False, 'Repair': True, 'Rearm': False, 'VoucherRedemption': False, 'Exploration': False, 'Shipyard': False, 'Outfitting': False}})

            if 'StatTime' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['StatTime'] = None
                
            if 'DockingPerm' not in self.carriers[carrierID].keys():
                if self.carriers[carrierID]['TimeBought'] is not None:
                    self.carriers[carrierID]['DockingPerm'] = {'DockingAccess': 'all', 'AllowNotorious': False}
                else:
                    self.carriers[carrierID]['DockingPerm'] = {'DockingAccess': None, 'AllowNotorious': None}
                
            if 'isSquadronCarrier' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['isSquadronCarrier'] = False

            if 'SpaceUsage' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['SpaceUsage'] = {'Services': None, 'Cargo': None, 'BuyOrder': None, 'ShipPacks': None, 'ModulePacks': None, 'FreeSpace': None}
            self.carriers[carrierID]['SpaceUsage']['TotalCapacity'] = 60000 if self.carriers[carrierID]['isSquadronCarrier'] else 25000

            if 'PendingDecom' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['PendingDecom'] = False

            if 'active_trades' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['active_trades'] = pd.DataFrame({}, columns=['CarrierID', 'timestamp', 'event', 'Commodity', 'Commodity_Localised', 'CancelTrade', 'PurchaseOrder', 'SaleOrder', 'Price'])

            if 'trade_history' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['trade_history'] = pd.DataFrame(columns=self.carriers[carrierID]['active_trades'].columns)

            if 'SquadronName' not in self.carriers[carrierID].keys():
                self.carriers[carrierID]['SquadronName'] = None

    def set_custom_order(self, call_signs: list[str]):
        self.custom_order = call_signs
    
    def add_sfc_whitelist(self, call_signs: list[str]):
        for call_sign in call_signs:
            carrierID = self.get_id_by_callsign(call_sign)
            if carrierID is not None and call_sign not in self._sfc_white_list:
                self._sfc_white_list.append(call_sign)

    def update_ignore_list(self):
        for carrierID in self.get_carriers_pending_decom():
            if carrierID in self._ignore_list:
                continue
            now = datetime.now(timezone.utc)
            if self.get_stat_time(carrierID) is not None and now.astimezone() - self.get_stat_time(carrierID) > ASSUME_DECCOM_AFTER:
                self._ignore_list.append(carrierID)
        for carrierID in self.sorted_ids():
            if self.is_squadron_carrier(carrierID) and self.get_callsign(carrierID) not in self._sfc_white_list:
                self._ignore_list.append(carrierID)

    def add_ignore_list(self, call_signs:list[str]):
        for call_sign in call_signs:
            carrierID = self.get_id_by_callsign(call_sign)
            if carrierID is not None and carrierID not in self._ignore_list:
                self._ignore_list.append(carrierID)
    
    def reset_ignore_list(self):
        self._ignore_list = []

    def reset_sfc_whitelist(self):
        self._sfc_white_list = []

    def get_ignore_list(self) -> list[str]:
        return self._ignore_list.copy()
    
    def reset_notify_while_ignored_list(self):
        self._notify_while_ignored_list = []
    
    def add_notify_while_ignored_list(self, call_sign:str):
        carrierID = self.get_id_by_callsign(call_sign)
        if carrierID is not None and carrierID not in self._notify_while_ignored_list:
            self._notify_while_ignored_list.append(carrierID)
            
    def set_squadron_abbv_mapping(self, mapping:list[dict[str, str]]):
        self._squadron_abbv_mapping = {list(item.keys())[0].lower(): list(item.values())[0].upper() for item in mapping}

    def update_carriers(self, now):
        carriers = self.carriers.copy()
        for carrierID in carriers.keys():
            data = carriers[carrierID].copy()
            if len(data['jumps']) == 0:
                data['latest_depart'] = None
                data['latest_jump_plot'] = None
                latest_body = None
                latest_body_id = None
                pre_system = None
                pre_body = None
                pre_body_id = None
                if data['CarrierLocation']['timestamp'] is not None:
                    latest_system = data['CarrierLocation']['SystemName']
                    latest_body = data['CarrierLocation']['Body']
                    latest_body_id = data['CarrierLocation']['BodyID']
                else:
                    latest_system = data['SpawnLocation']
                time_diff = None
            else:
                data['latest_depart'] = data['jumps'].iloc[0]['DepartureTime']
                data['latest_jump_plot'] = data['jumps'].iloc[0]['timestamp']
                latest_body = data['jumps'].iloc[0]['Body']
                latest_body_id = data['jumps'].iloc[0]['BodyID']
                latest_system = data['jumps'].iloc[0]['SystemName']
                pre_body = data['jumps'].iloc[1]['Body'] if len(data['jumps']) > 1 else 'Unknown'
                pre_body_id = data['jumps'].iloc[1]['BodyID'] if len(data['jumps']) > 1 else 'Unknown'
                pre_system = data['jumps'].iloc[1]['SystemName'] if len(data['jumps']) > 1 else data['SpawnLocation']
                time_diff = now - data['latest_depart']
            
            if data['last_cancel'] is not None:
                time_diff_cancel = now - data['last_cancel']['timestamp']
            else:
                time_diff_cancel = None

            if time_diff is not None and time_diff < timedelta(0):
                self.active_timer = True
                data['status'] = 'jumping'
                if data['CarrierLocation']['timestamp'] is not None and (len(data['jumps']) == 1 or data['CarrierLocation']['timestamp'] > data['jumps'].iloc[1]['DepartureTime']) and data['CarrierLocation']['SystemName'] != pre_system:
                    pre_system = data['CarrierLocation']['SystemName']
                    pre_body = data['CarrierLocation']['Body']
                    pre_body_id = data['CarrierLocation']['BodyID']
                data['current_system'] = pre_system
                data['current_body'] = pre_body
                data['current_body_id'] = pre_body_id
                data['destination_system'] = latest_system
                data['destination_body'] = latest_body
                data['destination_body_id'] = latest_body_id
                data['previous_system'] = None
                data['previous_body'] = None
                data['previous_body_id'] = None
            elif time_diff is not None and time_diff < CD:
                self.active_timer = True
                data['status'] = 'cool_down'
                if data['CarrierLocation']['timestamp'] is not None and (len(data['jumps']) == 1 or data['CarrierLocation']['timestamp'] > data['jumps'].iloc[1]['DepartureTime']) and data['CarrierLocation']['timestamp'] < data['latest_depart'] and data['CarrierLocation']['SystemName'] != latest_system:
                    pre_system = data['CarrierLocation']['SystemName']
                    pre_body = data['CarrierLocation']['Body']
                    pre_body_id = data['CarrierLocation']['BodyID']
                data['current_system'] = latest_system
                data['current_body'] = latest_body
                data['current_body_id'] = latest_body_id
                data['destination_system'] = None
                data['destination_body'] = None
                data['destination_body_id'] = None
                data['previous_system'] = pre_system
                data['previous_body'] = pre_body
                data['previous_body_id'] = pre_body_id
            elif time_diff_cancel is not None and time_diff_cancel < CD_cancel:
                self.active_timer = True
                data['status'] = 'cool_down_cancel'
                if data['CarrierLocation']['timestamp'] is not None and (len(data['jumps']) <= 1 or data['CarrierLocation']['timestamp'] > data['jumps'].iloc[1]['DepartureTime']) and data['CarrierLocation']['timestamp'] < data['last_cancel']['timestamp'] and data['CarrierLocation']['SystemName'] != latest_system:
                    latest_system = data['CarrierLocation']['SystemName']
                    latest_body = data['CarrierLocation']['Body']
                    latest_body_id = data['CarrierLocation']['BodyID']
                data['current_system'] = latest_system
                data['current_body'] = latest_body
                data['current_body_id'] = latest_body_id
                data['destination_system'] = None
                data['destination_body'] = None
                data['destination_body_id'] = None
                data['previous_system'] = pre_system
                data['previous_body'] = pre_body
                data['previous_body_id'] = pre_body_id
            else:
                self.active_timer = False
                data['status'] = 'idle'
                if data['CarrierLocation']['timestamp'] is not None and (data['latest_depart'] is None or data['CarrierLocation']['timestamp'] > data['latest_depart']) and data['CarrierLocation']['SystemName'] != latest_system:
                    latest_system = data['CarrierLocation']['SystemName']
                    latest_body = data['CarrierLocation']['Body']
                    latest_body_id = data['CarrierLocation']['BodyID']
                data['current_system'] = latest_system
                data['current_body'] = latest_body
                data['current_body_id'] = latest_body_id
                data['destination_system'] = None
                data['destination_body'] = None
                data['destination_body_id'] = None
                data['previous_system'] = pre_system
                data['previous_body'] = pre_body
                data['previous_body_id'] = pre_body_id
            
            data['cmdr_music'] = self.cmdr_music.get(self.carrier_owners.get(carrierID, None), None)

            carriers[carrierID] = data
                  
        old_status = {carrierID: self.carriers_updated[carrierID]['status'] for carrierID in self.carriers_updated.keys()}
        new_status = {carrierID: carriers[carrierID]['status'] for carrierID in carriers.keys()}
        self.carriers_updated = carriers.copy()

        for carrierID in old_status.keys() & new_status.keys():
            if new_status[carrierID] != old_status[carrierID] and (carrierID not in self._ignore_list or carrierID in self._notify_while_ignored_list):
                # print(f'model:{self.get_name(carrierID)} status changed from {old_status[carrierID]} to {new_status[carrierID]}')
                self._callback_status_change(carrierID, old_status[carrierID], new_status[carrierID])

    def register_status_change_callback(self, callback:Callable[[str, str, str], None]):
        self._callback_status_change = lambda carrierID, status_old, status_new: threading.Thread(target=callback, args=(carrierID, status_old, status_new)).start()

    def register_music_change_callback(self, callback:Callable[[str, list[str]], None]):
        self._callback_music_change = lambda fid, music_tracks: threading.Thread(target=callback, args=(fid, music_tracks)).start()
    
    def get_carriers(self):
        return self.carriers_updated.copy()

    def get_data(self, now: datetime):
        return [self.generateInfo(carrierID, now) for carrierID in self.sorted_ids_display()]

    def generateInfo(self, carrierID: int, now: datetime):
        carrier = self.get_carriers()[carrierID]
        location_system, location_body = getLocation(carrier['current_system'], carrier['current_body'], carrier['current_body_id'])
        route_info = self.routes.get(carrierID, None)
        route_counter = ""
        if route_info is not None:
            route_counter = f"{route_info['progress']}/{route_info['length']}"
        fuel_level = carrier['Fuel']['FuelLevel']
        timer = self.manual_timers.get(carrierID, None)
        timer = timer['time'].strftime('%H:%M:%S') if timer is not None else ''
        if carrier['status'] == 'jumping':
            destination_system, destination_body = getLocation(carrier['destination_system'], carrier['destination_body'], carrier['destination_body_id'])
            time_diff = carrier['latest_depart'] - now
            h, m, s = getHMS(time_diff.total_seconds())
            return (
                f"{carrier['Name']}", 
                f"{carrier['Callsign']}", 
                f"{fuel_level}",
                f"{route_counter}",
                f"{location_system}", 
                f"{location_body}", 
                f"Pad Locked" if time_diff < PADLOCK else "Jump Locked" if time_diff < JUMPLOCK else f"Jumping",
                f"{destination_system}", 
                f"{destination_body}", 
                f"{h:.0f} h {m:02.0f} m {s:02.0f} s", 
                f"{timer}",
                )
        elif carrier['status'] == 'cool_down':
            time_diff = CD - (now - carrier['latest_depart'])
            h, m, s = getHMS(time_diff.total_seconds())
            return (
                f"{carrier['Name']}", 
                f"{carrier['Callsign']}", 
                f"{fuel_level}",
                f"{route_counter}",
                f"{location_system}", 
                f"{location_body}", 
                f"Cooling Down",
                f"", 
                f"",
                f"{h:.0f} h {m:02.0f} m {s:02.0f} s", 
                f"{timer}",
                )
        elif carrier['status'] == 'cool_down_cancel':
            time_diff = CD_cancel - (now - carrier['last_cancel']['timestamp'])
            h, m, s = getHMS(time_diff.total_seconds())
            return (
                f"{carrier['Name']}", 
                f"{carrier['Callsign']}", 
                f"{fuel_level}",
                f"{route_counter}",
                f"{location_system}", 
                f"{location_body}", 
                f"Cooling Down",
                f"", 
                f"",
                f"{h:.0f} h {m:02.0f} m {s:02.0f} s", 
                f"{timer}",
                )
        else:
            return (
                f"{carrier['Name']}", 
                f"{carrier['Callsign']}", 
                f"{fuel_level}",
                f"{route_counter}",
                f"{location_system}", 
                f"{location_body}", 
                f"Idle",
                f"", 
                f"",
                f"",
                f"{timer}",
                )
    
    def get_data_finance(self):
        df = pd.DataFrame([self.generate_info_finance(carrierID) for carrierID in self.sorted_ids_display()], columns=['Carrier Name', 'Squadron', 'Carrier Balance', 'CMDR Balance', 'Services Upkeep', 'Est. Jump Cost', 'Funded Till'])
        # handles unknown cmdr balance
        idx_no_cmdr = df[df['CMDR Balance'].isna()].index
        idx_no_carrier = df[df['Carrier Balance'].isna()].index
        idx_squadron_carriers = [i for i in range(len(self.sorted_ids_display())) if self.is_squadron_carrier(self.sorted_ids_display()[i])]
        df.loc[idx_no_cmdr, 'CMDR Balance'] = 0
        # Use zero only while calculating known contributions, then mark every
        # balance/total that depends on an unavailable carrier balance unknown.
        df.loc[idx_no_carrier, 'Carrier Balance'] = 0
        df.insert(4, 'Total', df['Carrier Balance'].astype(int) + df['CMDR Balance'].astype(int))
        df = pd.concat([df, pd.DataFrame([['Total'] + [''] +[df.iloc[:,i].astype(int).sum() for i in range(2, 7)] + ['']], columns=df.columns)], axis=0, ignore_index=True)
        df = df.astype('object') # to comply with https://pandas.pydata.org/docs/dev/whatsnew/v2.1.0.html#deprecated-silent-upcasting-in-setitem-like-series-operations
        df.iloc[:, 2:] = df.iloc[:, 2:].apply(lambda x: [f'{int(xi):,}' if isinstance(xi, (int, float)) else xi for xi in x])
        df.loc[idx_no_cmdr, 'CMDR Balance'] = 'Unknown'
        if len(idx_no_carrier):
            df.loc[idx_no_carrier, ['Carrier Balance', 'Total']] = 'Unknown'
            df.loc[df.index[-1], ['Carrier Balance', 'Total']] = 'Unknown'
        df.loc[idx_squadron_carriers, 'CMDR Balance'] = 'N/A'
        return df.values.tolist()

    def generate_info_finance(self, carrierID: int):
        finance = [n for n in self.get_finance(carrierID).values()]
        upkeep = self.calculate_upkeep(carrierID=carrierID)
        jump_cost = self.calculate_average_jump_costs(carrierID=carrierID)
        afloat_time = self.calculate_afloat_time(carrierID=carrierID, carrier_balance=finance[0], upkeep=upkeep, jump_cost=jump_cost)
        return (self.get_name(carrierID=carrierID), self.generate_info_squadron_name(carrierID), *finance, upkeep, jump_cost, afloat_time)

    def get_finance(self, carrierID: int):
        return self.get_carriers()[carrierID]['Finance']

    def generate_info_cmdr_name(self, carrierID: int) -> str:
        cmdr_name = self.get_cmdr_name(carrierID=carrierID) if not self.is_squadron_carrier(carrierID) else self.get_callsign(carrierID=carrierID)
        return cmdr_name if cmdr_name is not None else 'Unknown'

    def get_cmdr_name(self, carrierID: int) -> str|None:
        return self.get_carriers()[carrierID]['CMDRName']

    def calculate_afloat_time(self, carrierID: int, carrier_balance: int|None, upkeep: int, jump_cost: int) -> str:
        if carrier_balance is None:
            return 'Unknown'
        stat_time = self.get_stat_time(carrierID=carrierID)
        stat_time = stat_time if stat_time is not None else datetime.now().astimezone()
        return naturaltime(stat_time + timedelta(weeks=carrier_balance / (upkeep + jump_cost)))

    def calculate_upkeep(self, carrierID: int) -> int:
        df = self.generate_info_services(carrierID=carrierID)
        result = 10000000 if self.is_squadron_carrier(carrierID) else 5000000
        for i in df.index:
            result += self.df_upkeeps.loc[i, df.loc[i]]
        return result

    def calculate_average_jump_costs(self, carrierID: int) -> int:
        df = self.get_carriers()[carrierID]['jumps']
        df = df[datetime.now().astimezone() - df['timestamp'] < timedelta(weeks=AVG_JUMP_CAL_WINDOW)]
        return int(round(len(df) / AVG_JUMP_CAL_WINDOW, 2) * 100000)
    
    def get_data_services(self):
        df = pd.DataFrame([self.generate_info_services(carrierID) for carrierID in self.sorted_ids_display()], columns=['Refuel', 'Repair', 'Rearm', 'Shipyard', 'Outfitting', 'Exploration', 'VistaGenomics', 'PioneerSupplies', 'Bartender', 'VoucherRedemption', 'BlackMarket'])
        df[['VistaGenomics', 'PioneerSupplies', 'Bartender']] = df[['VistaGenomics', 'PioneerSupplies', 'Bartender']].fillna('Off')
        df = df.fillna('Off')
        df['Carrier Name'] = [self.get_name(carrierID) for carrierID in self.sorted_ids_display()]
        return df[['Carrier Name', 'Refuel', 'Repair', 'Rearm', 'Shipyard', 'Outfitting', 'Exploration', 'VistaGenomics', 'PioneerSupplies', 'Bartender', 'VoucherRedemption', 'BlackMarket']].values.tolist()

    def generate_info_services(self, carrierID: int) -> pd.Series:
        df = self.get_services(carrierID=carrierID)
        status = []
        for i in range(len(df)):
            if df.iloc[i]['Activated'] == False:
                status.append('Off')
            elif df.iloc[i]['Enabled'] == False:
                status.append('Paused')
            else:
                status.append('Active')
        df['Status'] = status
        return df['Status'].T

    def get_services(self, carrierID: int):
        return self.get_carriers()[carrierID]['Services']
    
    def get_data_cmdr(self):
        df = pd.DataFrame()
        df['Carrier Name'] = [self.get_name(carrierID) for carrierID in self.sorted_ids_display()]
        df['CMDR Name'] = [self.generate_info_cmdr_name(carrierID) for carrierID in self.sorted_ids_display()]
        cmdr_locations = [self.generate_info_cmdr_location(carrierID) for carrierID in self.sorted_ids_display()]
        df['Current System'] = [cmdr_locations[i][0] for i in range(len(cmdr_locations))]
        df['Current Station'] = [cmdr_locations[i][1] for i in range(len(cmdr_locations))]
        return df[['Carrier Name', 'CMDR Name', 'Current System', 'Current Station']].values.tolist()
    
    def get_data_misc(self):
        df = pd.DataFrame()
        df['Carrier Name'] = [self.get_name(carrierID) for carrierID in self.sorted_ids_display()]
        df['Docking Permission'] = [self.generate_info_docking_perm(carrierID)[0] for carrierID in self.sorted_ids_display()]
        df['Allow Notorious'] = [self.generate_info_docking_perm(carrierID)[1] for carrierID in self.sorted_ids_display()]
        df['Services'] = [self.generate_info_space_usage(carrierID)[0] for carrierID in self.sorted_ids_display()]
        df['Cargo'] = [self.generate_info_space_usage(carrierID)[1] for carrierID in self.sorted_ids_display()]
        df['BuyOrder'] = [self.generate_info_space_usage(carrierID)[2] for carrierID in self.sorted_ids_display()]
        df['ShipPacks'] = [self.generate_info_space_usage(carrierID)[3] for carrierID in self.sorted_ids_display()]
        df['ModulePacks'] = [self.generate_info_space_usage(carrierID)[4] for carrierID in self.sorted_ids_display()]
        df['FreeSpace'] = [self.generate_info_space_usage(carrierID)[5] for carrierID in self.sorted_ids_display()]
        df['Time Bought'] = [self.generate_info_time_bought(carrierID=carrierID) for carrierID in self.sorted_ids_display()]
        df['Last Updated'] = [self.generate_info_stat_time(carrierID=carrierID) for carrierID in self.sorted_ids_display()]
        return df[['Carrier Name', 'Docking Permission', 'Allow Notorious', 'Services', 'Cargo', 'BuyOrder', 'ShipPacks', 'ModulePacks', 'FreeSpace', 'Time Bought', 'Last Updated']].values.tolist()

    def generate_info_cmdr_location(self, carrierID: int) -> tuple[str, str]:
        fid = self.carrier_owners.get(carrierID, None)
        if fid is not None:
            system, station = self.get_cmdr_current_location(fid)
            if system is not None:
                if station is not None:
                    if _CARRIER_CALLSIGN_PATTERN.match(station):
                        carrier_id = self.get_id_by_callsign(station)
                        if carrier_id is not None:
                            station = self.get_name(carrier_id)
                            system_carrier = self.get_current_system(carrier_id)
                            system = system_carrier if system_carrier is not None else system
                            system = get_custom_system_name(system)
                else:
                    station = 'Undocked'
            return (get_custom_system_name(system) if system is not None else 'Unknown', station)
        return ('Unknown', 'Unknown')
    
    def generate_info_squadron_name(self, carrierID: int) -> str:
        squadron_name = self.get_squadron_name(carrierID=carrierID)
        if squadron_name is None:
            return self.get_callsign(carrierID=carrierID) if self.is_squadron_carrier(carrierID) else 'Unknown'
        else:
            squadron_name_lower = squadron_name.lower()
            if squadron_name_lower in self._squadron_abbv_mapping.keys():
                return self._squadron_abbv_mapping[squadron_name_lower][:4]
            if len(squadron_name) <= 6:
                return squadron_name.upper()
            abbv = ''.join([word[0] for word in squadron_name.split() if word[0].isalpha()]).upper()
            return abbv[:4]
            
    
    def generate_info_docking_perm(self, carrierID: int) -> tuple[Literal['All', 'Friends', 'Squadron', 'Squadron&Friends', 'None', 'Unknown'], Literal['Yes', 'No', 'Unknown']]:
        if self.is_squadron_carrier(carrierID):
            docking_perm = {'DockingAccess': 'squadron', 'AllowNotorious': False}
        else:
            docking_perm = self.get_docking_perm(carrierID=carrierID)
        match docking_perm['DockingAccess']:
            case 'all':
                docking = 'All'
            case 'friends':
                docking = 'Friends'
            case 'squadron':
                docking = 'Squadron'
            case 'squadronfriends':
                docking = 'Squadron&Friends'
            case 'none':
                docking = 'None'
            case _:
                docking = 'Unknown'
        notorious = 'Yes' if docking_perm['AllowNotorious'] else 'No' if docking_perm['AllowNotorious'] is not None else 'Unknown'
        return (docking, notorious)
    
    def get_docking_perm(self, carrierID: int):
        return self.get_carriers()[carrierID]['DockingPerm']

    def generate_info_space_usage(self, carrierID: int):
        space_usage = self.get_space_usage(carrierID=carrierID)
        return tuple(f'{int(space_usage[key])}t' if space_usage[key] is not None else 'Unknown'
                     for key in ('Services', 'Cargo', 'BuyOrder', 'ShipPacks', 'ModulePacks', 'FreeSpace'))

    def get_space_usage(self, carrierID: int):
        return self.get_carriers()[carrierID]['SpaceUsage']

    def get_capacity_used(self, carrierID: int) -> int|None:
        space_usage = self.get_space_usage(carrierID=carrierID)
        if space_usage['FreeSpace'] is None or space_usage['TotalCapacity'] is None or space_usage['Cargo'] is None:
            return None
        return space_usage['TotalCapacity'] - space_usage['FreeSpace'] - space_usage['Cargo']

    def get_cargo_tonnage(self, carrierID: int) -> int|None:
        space_usage = self.get_space_usage(carrierID=carrierID)
        if space_usage['Cargo'] is None:
            return None
        return space_usage['Cargo']

    def get_total_capacity(self, carrierID: int) -> int:
        space_usage = self.get_space_usage(carrierID=carrierID)
        return space_usage['TotalCapacity']
    
    def generate_info_stat_time(self, carrierID: int) -> str:
        stat_time = self.get_stat_time(carrierID=carrierID)
        return naturaltime(stat_time) if stat_time is not None else 'Never'
    
    def get_stat_time(self, carrierID: int) -> datetime|None:
        return self.get_carriers()[carrierID]['StatTime']

    def generate_info_time_bought(self, carrierID: int) -> str:
        time_bought = self.get_time_bought(carrierID=carrierID)
        return format_local_datetime_aligned(time_bought) if time_bought is not None else 'Unknown'
    
    def get_time_bought(self, carrierID: int) -> datetime|None:
        return self.get_carriers()[carrierID]['TimeBought']
    
    def get_carriers_pending_decom(self) -> list[str]:
        return [carrierID for carrierID in self.sorted_ids() if self.get_pending_decom(carrierID)]
    
    def get_rows_pending_decom(self) -> list[int]|None:
        decomming = [i for i, carrierID in enumerate(self.sorted_ids_display()) if self.get_pending_decom(carrierID)]
        return decomming if len(decomming) > 0 else None

    def get_pending_decom(self, carrierID: int) -> bool:
        return self.get_carriers()[carrierID]['PendingDecom']
    
    def get_name(self, carrierID: int) -> str:
        """
        Get the name of the carrier.
        """
        return self.get_carriers()[carrierID]['Name']
    
    def get_callsign(self, carrierID: int) -> str:
        """
        Get the callsign of the carrier.
        """
        return self.get_carriers()[carrierID]['Callsign']
    
    def get_squadron_name(self, carrierID: int) -> str|None:
        """
        Get the squadron name of the carrier.
        """
        squadron_name = self.get_carriers()[carrierID]['SquadronName']
        return squadron_name
    
    def get_status(self, carrierID: int) -> str:
        return self.get_carriers()[carrierID]['status']

    def get_latest_departure(self, carrierID:int) -> datetime|None:
        return self.get_carriers()[carrierID]['latest_depart']

    def get_latest_jump_plot(self, carrierID:int) -> datetime|None:
        return self.get_carriers()[carrierID]['latest_jump_plot']

    def get_jump_timer_in_seconds(self, latest_jump_plot: datetime|None, latest_depart: datetime|None) -> int|None:
        if latest_depart is None or latest_jump_plot is None:
            return None
        time_diff = latest_depart - latest_jump_plot
        return int(time_diff.total_seconds())

    def get_current_system(self, carrierID: int, use_custom_name:bool=False) -> str:
        system_name = self.get_carriers()[carrierID]['current_system']
        return get_custom_system_name(system_name) if use_custom_name else system_name

    def get_destination_system(self, carrierID: int, use_custom_name:bool=False) -> str|None:
        system_name = self.get_carriers()[carrierID]['destination_system']
        return get_custom_system_name(system_name) if use_custom_name else system_name

    def get_previous_system(self, carrierID: int, use_custom_name:bool=False) -> str|None:
        system_name = self.get_carriers()[carrierID]['previous_system']
        return get_custom_system_name(system_name) if use_custom_name else system_name

    def get_current_or_destination_system(self, carrierID: int, use_custom_name:bool=False) -> str:
        return self.get_destination_system(carrierID=carrierID, use_custom_name=use_custom_name) if self.get_status(carrierID=carrierID) == 'jumping' else self.get_current_system(carrierID=carrierID, use_custom_name=use_custom_name)

    def get_current_body(self, carrierID: int) -> str:
        _, body = getLocation(self.get_carriers()[carrierID]['current_system'], self.get_carriers()[carrierID]['current_body'], self.get_carriers()[carrierID]['current_body_id'])
        return body

    def get_destination_body(self, carrierID: int) -> str|None:
        _, body = getLocation(self.get_carriers()[carrierID]['destination_system'], self.get_carriers()[carrierID]['destination_body'], self.get_carriers()[carrierID]['destination_body_id'])
        return body

    def get_previous_body(self, carrierID: int) -> str|None:
        _, body = getLocation(self.get_carriers()[carrierID]['previous_system'], self.get_carriers()[carrierID]['previous_body'], self.get_carriers()[carrierID]['previous_body_id'])
        return body

    def get_current_or_destination_body(self, carrierID: int) -> str:
        return self.get_destination_body(carrierID=carrierID) if self.get_status(carrierID=carrierID) == 'jumping' else self.get_current_body(carrierID=carrierID)

    def get_current_body_id(self, carrierID: int) -> int:
        return self.get_carriers()[carrierID]['current_body_id']

    def get_destination_body_id(self, carrierID: int) -> int|None:
        return self.get_carriers()[carrierID]['destination_body_id']

    def get_previous_body_id(self, carrierID: int) -> int|None:
        return self.get_carriers()[carrierID]['previous_body_id']

    def get_current_or_destination_body_id(self, carrierID: int) -> int:
        return self.get_destination_body_id(carrierID=carrierID) if self.get_status(carrierID=carrierID) == 'jumping' else self.get_current_body_id(carrierID=carrierID)

    def get_id_by_callsign(self, callsign: str) -> int|None:
        for carrierID in self.get_carriers().keys():
            if self.get_callsign(carrierID) == callsign:
                return carrierID
        return None
    
    def get_cmdr_location(self, fid:str, time:datetime) -> tuple[str|None, str|None]:
        if fid not in self.cmdr_locations.keys():
            return None, None
        df = self.cmdr_locations[fid]
        df_docked = df[(df['DockedAt'].notna()) & (df['DockedAt'] <= time) & ((df['UndockedAt'].isna()) | (df['UndockedAt'] > time))]
        if df_docked.empty:
            df_jumped = df[(df['JumpedInAt'].notna()) & (df['JumpedInAt'] <= time)]
            if df_jumped.empty:
                return None, None
            return df_jumped.iloc[-1]['StarSystem'], None
        return df_docked.iloc[-1]['StarSystem'], df_docked.iloc[-1]['StationName']

    def get_cmdr_current_location(self, fid:str) -> tuple[str|None, str|None]:
        if fid not in self.cmdr_locations.keys() or self.cmdr_locations[fid].empty:
            return None, None
        last_location = self.cmdr_locations[fid].iloc[-1]
        if pd.isna(last_location['DockedAt']) or pd.notna(last_location['UndockedAt']):
            return last_location['StarSystem'], None
        return last_location['StarSystem'], last_location['StationName']

    def sorted_ids(self) -> list[int]:
        ids = self.get_carriers().keys()
        custom_order_lookup = {callsign: idx for idx, callsign in enumerate(self.custom_order)}
        custom_ordered_ids = sorted(
            [carrierID for carrierID in ids if self.get_callsign(carrierID) in custom_order_lookup],
            key=lambda x: custom_order_lookup[self.get_callsign(x)]
        )
        remaining_ids = [carrierID for carrierID in ids if carrierID not in custom_ordered_ids]
        return custom_ordered_ids + sorted(remaining_ids, key=lambda x: self.get_time_bought(x) if self.get_time_bought(x) is not None else datetime(year=2020, month=6, day=9).replace(tzinfo=timezone.utc), reverse=False) # Assumes carrier bought at release if no buy event found

    def sorted_ids_display(self) -> list[int]:
        return [i for i in self.sorted_ids() if i not in self._ignore_list]

    def is_squadron_carrier(self, carrierID: int) -> bool:
        return self.get_carriers()[carrierID]['isSquadronCarrier']

    def get_departure_hammer_countdown(self, carrierID: int) -> str|None:
        latest_depart = self.get_latest_departure(carrierID)
        return getHammerCountdown(latest_depart.to_datetime64()) if latest_depart is not None else None

    def get_cooldown_hammer_countdown(self, carrierID: int) -> str|None:
        latest_cooldown = self.get_latest_departure(carrierID) + CD if self.get_latest_departure(carrierID) is not None else None
        return getHammerCountdown(latest_cooldown.to_datetime64()) if latest_cooldown is not None else None

    def get_cooldown_cancel_hammer_countdown(self, carrierID: int) -> str|None:
        latest_cooldown = self.get_carriers()[carrierID]['last_cancel']['timestamp'] + CD_cancel if self.get_carriers()[carrierID]['last_cancel'] is not None else None
        return getHammerCountdown(latest_cooldown.to_datetime64()) if latest_cooldown is not None else None

    def get_formatted_largest_order(self, carrierID: int, filter_commodity: str = None, in_tons: bool = False) -> tuple[str, str, int | float, int]|None:
        df_active_trades = self.get_active_trades(carrierID=carrierID)
        df_active_trades['Trade Type'] = df_active_trades.apply(lambda x: 'Loading' if x['PurchaseOrder'] > 0 else 'Unloading', axis=1)
        df_active_trades['Amount'] = df_active_trades.apply(lambda x: x['PurchaseOrder'] if x['PurchaseOrder'] > 0 else x['SaleOrder'], axis=1).astype(float)
        df_active_trades['Commodity'] = df_active_trades['Commodity'].apply(lambda x: self.df_commodities_all.loc[x]['name'] if x in self.df_commodities_all.index else None)
        df_active_trades = df_active_trades[df_active_trades['Commodity'].notna()]
        if filter_commodity is not None:
            df_active_trades = df_active_trades[df_active_trades['Commodity'].str.lower() == filter_commodity.lower()]
        df_active_trades['timestamp'] = df_active_trades['timestamp'].apply(lambda x: datetime.strptime(x, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc))
        df_active_trades = df_active_trades.sort_values('timestamp', ascending=False)
        if len(df_active_trades) == 0:
            return None
        else:
            df_active_trades = self.filter_likely_active_trades(df_active_trades, is_squadron_carrier=self.is_squadron_carrier(carrierID))
            if df_active_trades.empty:
                return None
            df_active_trades.sort_values('timestamp', ascending=False, inplace=True)
            df_active_trades.sort_values('Amount', ascending=False, inplace=True)
            largest_order = df_active_trades.iloc[0]
            commodity = largest_order['Commodity']
            amount = largest_order['Amount']
            if not in_tons:
                amount = round(amount / 500) * 500 / 1000
            if amount % 1 == 0:
                amount = int(amount)
            price = int(largest_order['Price'])
            order_type = largest_order['Trade Type'].lower()
            return (order_type, commodity, amount, price)

    def filter_likely_active_trades(self, df_active_trades: pd.DataFrame, is_squadron_carrier: bool=False) -> pd.DataFrame:
        result = df_active_trades.copy()
        total_tonnage = 0
        for i in range(len(result)):
            total_tonnage += result.iloc[i]['Amount']
            if total_tonnage > (60000 if is_squadron_carrier else 25000):
                result = result.iloc[:i]
                break
        return result

    def get_data_trade(self, filter_ghost_buys: bool=False) -> tuple[pd.DataFrame, list[int]|None]:
        trades = [self.generate_info_trade(carrierID, filter_ghost_buys=filter_ghost_buys) for carrierID in self.sorted_ids_display()]
        df = pd.concat(trades, axis=0, ignore_index=True) if len(trades) > 0 else pd.DataFrame(columns=['CarrierID', 'Carrier Name', 'Trade Type', 'Amount', 'Commodity', 'Price', 'Time Set (Local)', 'Pending Decom'])
        self.trade_carrierIDs: list[int] = df['CarrierID'].to_list()
        trades = df.drop(['Pending Decom', 'CarrierID'], axis=1, errors='ignore')
        pending_decom = [i for i, decomming in enumerate(df['Pending Decom']) if decomming == True]
        return trades.values.tolist(), pending_decom if len(pending_decom) > 0 else None

    def generate_info_trade(self, carrierID: int, filter_ghost_buys: bool=False) -> pd.DataFrame:
        carrier_name = self.get_name(carrierID)
        active_trades = self.get_active_trades(carrierID)
        if len(active_trades) == 0:
            return pd.DataFrame({}, columns=['CarrierID', 'Carrier Name', 'Trade Type', 'Amount', 'Commodity', 'Price', 'Time Set (Local)', 'Pending Decom'])
        else:
            active_trades['CarrierID'] = carrierID
            active_trades['Carrier Name'] = carrier_name
            active_trades['Commodity'] = active_trades['Commodity'].apply(lambda x: self.df_commodities_all.loc[x]['name'] if x in self.df_commodities_all.index else None)
            active_trades = active_trades[active_trades['Commodity'].notna()]
            active_trades['Trade Type'] = active_trades.apply(lambda x: 'Loading' if x['PurchaseOrder'] > 0 else 'Unloading', axis=1)
            active_trades['Amount'] = active_trades.apply(lambda x: x['PurchaseOrder'] if x['PurchaseOrder'] > 0 else x['SaleOrder'], axis=1)
            active_trades['Time Set (Local)'] = active_trades['timestamp'].apply(lambda x: format_local_datetime_aligned(datetime.strptime(x, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)))
            if filter_ghost_buys:
                unloading_trades = active_trades[active_trades['Trade Type'] == 'Unloading'].copy()
                likely_active_trades = self.filter_likely_active_trades(active_trades)
                if unloading_trades.empty:
                    active_trades = likely_active_trades
                else:
                    active_trades = pd.concat([unloading_trades, likely_active_trades]).sort_values('Time Set (Local)', ascending=False).drop_duplicates().reset_index(drop=True)
            active_trades = active_trades.sort_values('timestamp', ascending=False)
            active_trades['Amount'] = active_trades['Amount'].apply(lambda x: f'{int(x):,}')
            active_trades['Price'] = active_trades['Price'].apply(lambda x: f'{int(x):,}')
            active_trades['Pending Decom'] = self.get_pending_decom(carrierID=carrierID)
            return active_trades[['CarrierID', 'Carrier Name', 'Trade Type', 'Amount', 'Commodity', 'Price', 'Time Set (Local)', 'Pending Decom']]

    def get_active_trades(self, carrierID: int) -> pd.DataFrame:
        return self.get_carriers()[carrierID]['active_trades'].copy()
    
    def get_trade_history(self, carrierID: int) -> pd.DataFrame:
        carrier_name = self.get_name(carrierID)
        active_trades = self.carriers[carrierID]['trade_history'].copy()
        if len(active_trades) == 0:
            return pd.DataFrame({}, columns=['Carrier Name', 'CarrierID', 'Trade Type', 'Amount', 'Commodity', 'Price', 'Time Set (Local)'])
        else:
            active_trades['CarrierID'] = self.get_callsign(carrierID)
            active_trades['Carrier Name'] = carrier_name
            active_trades['Commodity'] = active_trades['Commodity'].apply(lambda x: self.df_commodities_all.loc[x]['name'] if x in self.df_commodities_all.index else None)
            active_trades = active_trades[active_trades['Commodity'].notna()]
            active_trades['Trade Type'] = active_trades.apply(lambda x: 'Loading' if x['PurchaseOrder'] > 0 else 'Unloading', axis=1)
            active_trades['Amount'] = active_trades.apply(lambda x: x['PurchaseOrder'] if x['PurchaseOrder'] > 0 else x['SaleOrder'], axis=1)
            active_trades['Time Set (Local)'] = active_trades['timestamp'].apply(lambda x: datetime.strptime(x, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).astimezone().strftime('%x %X'))
            active_trades = active_trades.sort_values('timestamp', ascending=False)
            active_trades['Amount'] = active_trades['Amount'].apply(lambda x: f'{int(x):,}')
            active_trades['Price'] = active_trades['Price'].apply(lambda x: f'{int(x):,}')
            return active_trades[['Carrier Name', 'CarrierID', 'Trade Type', 'Amount', 'Commodity', 'Price', 'Time Set (Local)']]

    def get_owned_carrier(self, fid: str) -> int|None:
        # A commander's journals can retain personal carriers they have since replaced.
        owned = (carrierID for carrierID, owner in self.carrier_owners.items()
                 if owner == fid and carrierID in self.carriers)
        earliest = datetime.min.replace(tzinfo=timezone.utc)
        return max(owned, default=None, key=lambda cid: (
            self.carriers[cid].get('TimeBought') or self.carriers[cid].get('StatTime') or earliest
        ))
    
    class ActiveJournalInfo(NamedTuple):
        fid: str
        cmdr_name: str
        carrier_name: str
        journal_file: str

    def generate_info_active_journals(self) -> list['CarrierModel.ActiveJournalInfo']|None:
        active = self.journal_reader.get_latest_active_journals()
        if active is None:
            return None
        fids, journals = active.keys(), active.values()
        return [
            self.ActiveJournalInfo(
                fid=fid,
                cmdr_name=self.cmdr_names.get(fid, 'Unknown'),
                carrier_name=self.get_name(self.get_owned_carrier(fid)) if self.get_owned_carrier(fid) is not None else 'N/A',
                journal_file=journal,
            )
            for fid, journal in zip(fids, journals)
        ]

    def generate_info_active_unknown_fid_journals(self) -> list['CarrierModel.ActiveJournalInfo']|None:
        active = self.journal_reader.get_active_unknown_fid_journals()
        if active is None:
            return None
        _, journals = active.keys(), active.values()
        return [
            self.ActiveJournalInfo(
                fid='Unknown (journal corrupted)',
                cmdr_name='Unknown',
                carrier_name='Unknown',
                journal_file=journal,
            )
            for journal in journals
        ]
    
    def get_data_active_journals(self) -> list['CarrierModel.ActiveJournalInfo']:
        active_journals = self.generate_info_active_journals()
        unknown_fid_journals = self.generate_info_active_unknown_fid_journals()
        if active_journals is None and unknown_fid_journals is None:
            return [self.ActiveJournalInfo('N/A', 'N/A', 'N/A', 'No active journals detected')]
        elif unknown_fid_journals is None:
            return active_journals
        elif active_journals is None:
            return unknown_fid_journals
        else:
            return active_journals + unknown_fid_journals
    
    def get_active_journal_paths(self) -> list[str]|None:
        active_journals = self.journal_reader.get_latest_active_journals()
        unknown_fid_journals = self.journal_reader.get_active_unknown_fid_journals()
        paths = []
        if active_journals is not None:
            paths += list(active_journals.values())
        if unknown_fid_journals is not None:
            paths += list(unknown_fid_journals.values())

        return paths if paths else None

    def get_journal_paths(self) -> list[str]|None:
        return self.journal_reader.journal_paths        

def getLocation(system, body, body_id):
    if system == 'HIP 58832':
        result_system, result_body = system, {0: 'Star', 1: '1', 2: '2', 3: '3', 4: '4', 5: '5', 16: '6'}.get(body_id, 'Unknown') # Yes, the body_id of Planet 6 is 16, don't ask me why
    elif body is None or isinstance(body, float):
        if body_id == 0:
            result_system, result_body = system, 'Star'
        else:
            result_system, result_body = system, 'Unknown'
    elif system == body:
        if body_id == 0:
            result_system, result_body = body, 'Star'
        else:
            result_system, result_body = system, body
    else:
        if isinstance(body, str) and system in body:
            result_system, result_body = system, body.replace(f'{system} ', '')
        else: 
            result_system, result_body = system, body
    
    result_system = get_custom_system_name(result_system)
    return result_system, result_body

def get_custom_system_name(system_name):
    if system_name in ladder_systems.keys():
        system_name = f'{ladder_systems[system_name]} ({system_name})'
    return system_name

if __name__ == '__main__':
    model = CarrierModel([getJournalPath()])
    now = datetime.now(timezone.utc)
    model.update_carriers(now)
    print(pd.DataFrame(model.get_data(now), columns=[
            'Carrier Name', 'Carrier ID', 'Fuel', 'Current System', 'Body',
            'Status', 'Destination System', 'Body', 'Timer', 'Swap Timer'
        ]))
    print(pd.DataFrame(model.get_data_finance(), columns=[
            'Carrier Name', 'Squadron', 'Carrier Balance', 'CMDR Balance', 'Total', 'Services Upkeep', 'Est. Jump Cost', 'Funded Till'
        ]))
    print(pd.DataFrame(model.get_data_trade()[0], columns=[
            'Carrier Name', 'Trade Type', 'Amount', 'Commodity', 'Price', 'Time Set (local)'
        ]))
    print(pd.DataFrame(model.get_data_services(), columns=[
            'Carrier Name', 'Refuel', 'Repair', 'Rearm', 'Shipyard', 'Outfitting', 'Cartos', 'Genomics', 'Pioneer', 'Bar', 'Redemption', 'BlackMarket'
        ]))
    print(pd.DataFrame(model.get_data_misc(), columns=[
            'Carrier Name', 'Docking', 'Notorious', 'Services', 'Cargo', 'BuyOrder', 'ShipPacks', 'ModulePacks', 'FreeSpace', 'Time Bought (Local)', 'Last Updated'
        ]))
    # print(model.df_upkeeps)
