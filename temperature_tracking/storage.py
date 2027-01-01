"""SQLite-backed persistence for temperature tracking plugin data."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_device_config() -> dict[str, Any]:
    return {
        'report_interval_seconds': 600,
        'brightness': {
            'day_start': '07:00',
            'day': 100,
            'night_start': '21:00',
            'night': 25,
        },
        'primary_short_name': '',
        'secondary': {
            'enabled': False,
            'sensor_id': None,
            'short_name': '',
        },
    }


def _default_sensor(sensor_mac: str) -> dict[str, Any]:
    sensor_id = sensor_mac.replace(':', '').lower()
    now = _now_iso()
    return {
        'id': sensor_id,
        'name': f'Temp Sensor {sensor_mac[-8:]}',
        'mac_address': sensor_mac.upper(),
        'state': 'unknown',
        'configured': False,
        'config': default_device_config(),
        'config_pending': 0,
        'device_type': 0,
        'last_seen': None,
        'last_seen_gateway': None,
        'rssi': None,
        'version': '0.0.0',
        'platform': None,
        'temperature_c': None,
        'humidity_pct': None,
        'battery_mv': None,
        'battery_percent': None,
        'battery_filter_state': None,
        'battery_last_updated': None,
        'flags': None,
        'sender_ip': None,
        'archived': False,
        'archived_at': None,
        'created_at': now,
        'updated_at': now,
    }


class TemperatureStorage:
    """Small SQLite store for temperature sensors and readings."""

    def __init__(self, db_path: Optional[str | Path] = None):
        if db_path is None:
            try:
                from services.data_manager import data_manager
                db_path = data_manager.data_dir / 'temperature_tracking.sqlite3'
            except ImportError:
                db_path = Path(__file__).parents[2] / 'data' / 'temperature_tracking.sqlite3'
            print(f'Using default database path: {db_path}')
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        conn.execute('PRAGMA foreign_keys=ON')
        return conn

    def _initialize(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sensors (
                    id TEXT PRIMARY KEY,
                    mac_address TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    state TEXT NOT NULL,
                    configured INTEGER NOT NULL DEFAULT 0,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    config_pending INTEGER NOT NULL DEFAULT 0,
                    device_type INTEGER NOT NULL DEFAULT 0,
                    last_seen TEXT,
                    last_seen_gateway TEXT,
                    rssi INTEGER,
                    version TEXT,
                    platform TEXT,
                    temperature_c REAL,
                    humidity_pct REAL,
                    battery_mv INTEGER,
                    battery_percent INTEGER,
                    battery_filter_state TEXT,
                    battery_last_updated TEXT,
                    flags INTEGER,
                    sender_ip TEXT,
                    archived INTEGER NOT NULL DEFAULT 0,
                    archived_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS readings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sensor_mac TEXT NOT NULL,
                    temperature_c REAL NOT NULL,
                    humidity_pct REAL,
                    battery_mv INTEGER,
                    battery_percent INTEGER,
                    flags INTEGER,
                    timestamp TEXT NOT NULL,
                    sender_ip TEXT,
                    gateway_radio_mac TEXT,
                    FOREIGN KEY(sensor_mac) REFERENCES sensors(mac_address) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_temperature_readings_sensor_mac
                    ON readings(sensor_mac);

                CREATE INDEX IF NOT EXISTS idx_temperature_readings_timestamp
                    ON readings(timestamp DESC);
                """
            )
            try:
                conn.execute("SELECT config_pending FROM sensors LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute("ALTER TABLE sensors ADD COLUMN config_pending INTEGER NOT NULL DEFAULT 0")
                conn.commit()

            try:
                conn.execute("SELECT device_type FROM sensors LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute("ALTER TABLE sensors ADD COLUMN device_type INTEGER NOT NULL DEFAULT 0")
                conn.commit()

            try:
                conn.execute("SELECT archived FROM sensors LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute("ALTER TABLE sensors ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
                conn.commit()

            try:
                conn.execute("SELECT archived_at FROM sensors LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute("ALTER TABLE sensors ADD COLUMN archived_at TEXT")
                conn.commit()

            try:
                conn.execute("SELECT battery_filter_state FROM sensors LIMIT 1")
            except sqlite3.OperationalError:
                conn.execute("ALTER TABLE sensors ADD COLUMN battery_filter_state TEXT")
                conn.commit()

    @staticmethod
    def _normalize_mac(sensor_mac: str) -> str:
        return str(sensor_mac or '').upper().strip()

    @staticmethod
    def _sensor_matches(row: sqlite3.Row, sensor_id: str) -> bool:
        normalized_id = str(sensor_id or '').strip().lower()
        if not normalized_id:
            return False
        row_id = str(row['id'] or '').lower()
        row_mac = str(row['mac_address'] or '').lower()
        row_mac_compact = row_mac.replace(':', '')
        return normalized_id in {row_id, row_mac, row_mac_compact}

    @staticmethod
    def _row_to_sensor(row: sqlite3.Row) -> dict[str, Any]:
        config = {}
        try:
            config = json.loads(row['config_json'] or '{}')
        except json.JSONDecodeError:
            config = {}

        battery_filter_state = None
        if 'battery_filter_state' in row.keys() and row['battery_filter_state']:
            try:
                parsed_filter = json.loads(row['battery_filter_state'])
                if isinstance(parsed_filter, dict):
                    battery_filter_state = parsed_filter
            except json.JSONDecodeError:
                battery_filter_state = None

        return {
            'id': row['id'],
            'name': row['name'],
            'mac_address': row['mac_address'],
            'state': row['state'],
            'configured': bool(row['configured']),
            'config': config,
            'config_pending': int(row['config_pending'] or 0),
            'device_type': int(row['device_type'] or 0),
            'last_seen': row['last_seen'],
            'last_seen_gateway': row['last_seen_gateway'],
            'rssi': row['rssi'],
            'version': row['version'],
            'platform': row['platform'],
            'temperature_c': row['temperature_c'],
            'humidity_pct': row['humidity_pct'],
            'battery_mv': row['battery_mv'],
            'battery_percent': row['battery_percent'],
            'battery_filter_state': battery_filter_state,
            'battery_last_updated': row['battery_last_updated'],
            'flags': row['flags'],
            'sender_ip': row['sender_ip'],
            'archived': bool(row['archived']) if 'archived' in row.keys() else False,
            'archived_at': row['archived_at'] if 'archived_at' in row.keys() else None,
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
        }

    @staticmethod
    def _merge_config(current_config: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
        merged = dict(current_config or {})
        merged.update({key: value for key, value in updates.items() if value is not None})
        return merged

    @staticmethod
    def _sensor_sort_key(sensor: dict[str, Any]) -> tuple[str, str]:
        display_name = str(sensor.get('name') or sensor.get('mac_address') or sensor.get('id') or '').strip()
        sensor_id = str(sensor.get('id') or sensor.get('mac_address') or '').strip()
        return (display_name.casefold(), sensor_id.casefold())

    def list_sensors(self, include_archived: bool = False, include_reading_counts: bool = False) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            where_clause = '' if include_archived else 'WHERE COALESCE(archived, 0) = 0'
            rows = conn.execute(
                f"SELECT * FROM sensors {where_clause} "
                "ORDER BY LOWER(COALESCE(NULLIF(TRIM(name), ''), mac_address, id)) ASC, LOWER(id) ASC"
            ).fetchall()
            sensors = [self._row_to_sensor(row) for row in rows]
            sensors.sort(key=self._sensor_sort_key)
            if include_reading_counts and sensors:
                count_rows = conn.execute(
                    'SELECT sensor_mac, COUNT(*) AS cnt FROM readings GROUP BY sensor_mac'
                ).fetchall()
                counts = {str(r['sensor_mac']).upper(): int(r['cnt']) for r in count_rows}
                for sensor in sensors:
                    sensor['reading_count'] = counts.get(sensor['mac_address'].upper(), 0)
            return sensors

    def get_sensor(self, sensor_id: str) -> dict[str, Any] | None:
        normalized_id = str(sensor_id or '').strip().lower()
        if not normalized_id:
            return None

        with self._lock, self._connect() as conn:
            rows = conn.execute('SELECT * FROM sensors ORDER BY updated_at DESC').fetchall()
            for row in rows:
                if self._sensor_matches(row, normalized_id):
                    return self._row_to_sensor(row)
        return None

    def upsert_sensor(self, sensor_mac: str, **updates: Any) -> dict[str, Any]:
        mac_address = self._normalize_mac(sensor_mac)
        if not mac_address:
            raise ValueError('sensor_mac is required')

        now = _now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT * FROM sensors WHERE mac_address = ?', (mac_address,)).fetchone()
            sensor = self._row_to_sensor(row) if row else _default_sensor(mac_address)

            config_updates = updates.pop('config', None)
            if isinstance(config_updates, dict):
                if config_updates.pop('__replace__', False):
                    sensor['config'] = dict(config_updates)
                else:
                    sensor['config'] = self._merge_config(sensor.get('config', {}), config_updates)

            archived_update = updates.pop('archived', None)
            archived_at_update = updates.pop('archived_at', None)
            has_battery_filter_update = 'battery_filter_state' in updates
            battery_filter_update = updates.pop('battery_filter_state', None)

            for key, value in updates.items():
                if value is not None:
                    sensor[key] = value

            if has_battery_filter_update:
                sensor['battery_filter_state'] = battery_filter_update if isinstance(battery_filter_update, dict) else None

            if archived_update is not None:
                sensor['archived'] = bool(archived_update)
                if not sensor['archived']:
                    sensor['archived_at'] = None
            if archived_at_update is not None:
                sensor['archived_at'] = archived_at_update

            sensor['mac_address'] = mac_address
            sensor['id'] = str(sensor.get('id') or mac_address.replace(':', '').lower())
            sensor['name'] = str(sensor.get('name') or f'Temp Sensor {mac_address[-8:]}')
            sensor['state'] = str(sensor.get('state') or 'unknown')
            sensor['configured'] = bool(sensor.get('configured', False))
            sensor['config'] = sensor.get('config') if isinstance(sensor.get('config'), dict) else default_device_config()
            sensor['archived'] = bool(sensor.get('archived', False))
            sensor['created_at'] = sensor.get('created_at') or now
            sensor['updated_at'] = now

            conn.execute(
                """
                INSERT INTO sensors (
                    id, mac_address, name, state, configured, config_json, config_pending, device_type,
                    last_seen, last_seen_gateway, rssi, version, platform,
                    temperature_c, humidity_pct, battery_mv, battery_percent, battery_filter_state,
                    battery_last_updated, flags, sender_ip, archived, archived_at, created_at, updated_at
                ) VALUES (
                    :id, :mac_address, :name, :state, :configured, :config_json, :config_pending, :device_type,
                    :last_seen, :last_seen_gateway, :rssi, :version, :platform,
                    :temperature_c, :humidity_pct, :battery_mv, :battery_percent, :battery_filter_state,
                    :battery_last_updated, :flags, :sender_ip, :archived, :archived_at, :created_at, :updated_at
                )
                ON CONFLICT(mac_address) DO UPDATE SET
                    id = excluded.id,
                    name = excluded.name,
                    state = excluded.state,
                    configured = excluded.configured,
                    config_json = excluded.config_json,
                    config_pending = excluded.config_pending,
                    device_type = excluded.device_type,
                    last_seen = excluded.last_seen,
                    last_seen_gateway = excluded.last_seen_gateway,
                    rssi = excluded.rssi,
                    version = excluded.version,
                    platform = excluded.platform,
                    temperature_c = excluded.temperature_c,
                    humidity_pct = excluded.humidity_pct,
                    battery_mv = excluded.battery_mv,
                    battery_percent = excluded.battery_percent,
                    battery_filter_state = excluded.battery_filter_state,
                    battery_last_updated = excluded.battery_last_updated,
                    flags = excluded.flags,
                    sender_ip = excluded.sender_ip,
                    archived = excluded.archived,
                    archived_at = excluded.archived_at,
                    updated_at = excluded.updated_at
                """,
                {
                    **sensor,
                    'configured': 1 if sensor.get('configured') else 0,
                    'config_pending': int(sensor.get('config_pending', 0)),
                    'config_json': json.dumps(sensor.get('config', {})),
                    'battery_filter_state': (
                        json.dumps(sensor['battery_filter_state'])
                        if isinstance(sensor.get('battery_filter_state'), dict)
                        else None
                    ),
                    'archived': 1 if sensor.get('archived') else 0,
                },
            )
            conn.commit()

        return self.get_sensor(mac_address) or sensor

    def update_sensor(self, sensor_id: str, **updates: Any) -> dict[str, Any] | None:
        sensor = self.get_sensor(sensor_id)
        if sensor is None:
            return None
        return self.upsert_sensor(sensor['mac_address'], **updates)

    def archive_sensor(self, sensor_id: str) -> dict[str, Any] | None:
        sensor = self.get_sensor(sensor_id)
        if sensor is None:
            return None
        return self.upsert_sensor(
            sensor['mac_address'],
            state='archived',
            archived=True,
            archived_at=_now_iso(),
        )

    def delete_sensor(self, sensor_id: str) -> bool:
        sensor = self.get_sensor(sensor_id)
        if sensor is None:
            return False

        with self._lock, self._connect() as conn:
            conn.execute('DELETE FROM readings WHERE sensor_mac = ?', (sensor['mac_address'],))
            conn.execute('DELETE FROM sensors WHERE mac_address = ?', (sensor['mac_address'],))
            conn.commit()
        return True

    def transfer_sensor_data(
        self,
        source_id: str,
        target_id: str,
        *,
        copy_name: bool = True,
        copy_config: bool = True,
        delete_source: bool = True,
    ) -> dict[str, Any]:
        """Atomically move historical readings (and optionally name/config) from source to target sensor.

        Also remaps any other active sensors whose secondary display pointed to source_id.
        """
        source = self.get_sensor(source_id)
        if source is None:
            raise ValueError('Source sensor not found')

        target = self.get_sensor(target_id)
        if target is None:
            raise ValueError('Destination sensor not found')

        if source['mac_address'].upper() == target['mac_address'].upper():
            raise ValueError('Source and destination sensors must be different')

        if target.get('archived'):
            raise ValueError('Destination sensor must be an active sensor')

        now = _now_iso()
        updated_dependents: list[dict[str, Any]] = []

        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                'UPDATE readings SET sensor_mac = ? WHERE sensor_mac = ?',
                (target['mac_address'], source['mac_address']),
            )
            transferred_readings = cursor.rowcount if cursor.rowcount is not None and cursor.rowcount >= 0 else 0

            # Remap any other sensors mirroring `source` as their secondary display
            all_rows = conn.execute('SELECT * FROM sensors WHERE mac_address != ?', (source['mac_address'],)).fetchall()
            for row in all_rows:
                other = self._row_to_sensor(row)
                if other['mac_address'].upper() == target['mac_address'].upper():
                    continue
                cfg = other.get('config') if isinstance(other.get('config'), dict) else {}
                sec = cfg.get('secondary') if isinstance(cfg.get('secondary'), dict) else {}
                sec_id = str(sec.get('sensor_id') or '').strip().lower()
                if sec.get('enabled') and sec_id in {
                    source['id'].lower(),
                    source['mac_address'].lower(),
                    source['mac_address'].replace(':', '').lower(),
                }:
                    new_cfg = dict(cfg)
                    new_sec = dict(sec)
                    new_sec['sensor_id'] = target['id']
                    new_cfg['secondary'] = new_sec
                    conn.execute(
                        'UPDATE sensors SET config_json = ?, config_pending = 1, updated_at = ? WHERE mac_address = ?',
                        (json.dumps(new_cfg), now, other['mac_address']),
                    )
                    updated_dependents.append({
                        'id': other['id'],
                        'mac_address': other['mac_address'],
                        'config': new_cfg,
                    })

            # Optionally copy name and/or config to target sensor
            new_target_name = source['name'] if copy_name and source.get('name') else target['name']
            new_target_config = target.get('config') if isinstance(target.get('config'), dict) else default_device_config()
            new_target_configured = 1 if target.get('configured') else 0
            new_target_config_pending = int(target.get('config_pending') or 0)

            if copy_config and isinstance(source.get('config'), dict):
                copied_cfg = json.loads(json.dumps(source['config']))
                sec = copied_cfg.get('secondary')
                if isinstance(sec, dict):
                    sec_id = str(sec.get('sensor_id') or '').strip().lower()
                    if sec_id in {
                        target['id'].lower(),
                        target['mac_address'].lower(),
                        target['mac_address'].replace(':', '').lower(),
                    }:
                        # Avoid self-mirroring if source was mirroring target
                        sec['enabled'] = False
                        sec['sensor_id'] = None
                        sec['short_name'] = ''
                new_target_config = copied_cfg
                new_target_configured = 1
                new_target_config_pending = 1

            conn.execute(
                """
                UPDATE sensors
                SET name = ?, config_json = ?, configured = ?, config_pending = ?, updated_at = ?
                WHERE mac_address = ?
                """,
                (
                    new_target_name,
                    json.dumps(new_target_config),
                    new_target_configured,
                    new_target_config_pending,
                    now,
                    target['mac_address'],
                ),
            )

            if delete_source:
                conn.execute('DELETE FROM sensors WHERE mac_address = ?', (source['mac_address'],))

            conn.commit()

        updated_target = self.get_sensor(target['mac_address'])
        return {
            'transferred_readings': transferred_readings,
            'updated_dependents': updated_dependents,
            'target_sensor': updated_target,
            'source_mac': source['mac_address'],
            'source_was_archived': bool(source.get('archived')),
        }

    def add_reading(
        self,
        sensor_mac: str,
        *,
        temperature_c: float,
        humidity_pct: float | None = None,
        battery_mv: int | None = None,
        battery_percent: int | None = None,
        flags: int | None = None,
        sender_ip: str | None = None,
        gateway_radio_mac: str | None = None,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        mac_address = self._normalize_mac(sensor_mac)
        if not mac_address:
            raise ValueError('sensor_mac is required')

        reading_timestamp = timestamp or _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO readings (
                    sensor_mac, temperature_c, humidity_pct, battery_mv, battery_percent,
                    flags, timestamp, sender_ip, gateway_radio_mac
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mac_address,
                    temperature_c,
                    humidity_pct,
                    battery_mv,
                    battery_percent,
                    flags,
                    reading_timestamp,
                    sender_ip,
                    gateway_radio_mac,
                ),
            )
            conn.commit()

        return {
            'sensor_mac': mac_address,
            'temperature_c': temperature_c,
            'humidity_pct': humidity_pct,
            'battery_mv': battery_mv,
            'battery_percent': battery_percent,
            'flags': flags,
            'timestamp': reading_timestamp,
            'sender_ip': sender_ip,
            'gateway_radio_mac': gateway_radio_mac,
        }

    def list_readings(
        self,
        limit: int = 100,
        sensor_id: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit or 100), 5000))
        query = 'SELECT * FROM readings'
        params: list[Any] = []
        conditions: list[str] = []

        if sensor_id:
            sensor = self.get_sensor(sensor_id)
            if sensor is None:
                return []
            conditions.append('sensor_mac = ?')
            params.append(sensor['mac_address'])

        if start:
            conditions.append('datetime(timestamp) >= datetime(?)')
            params.append(start)
        if end:
            conditions.append('datetime(timestamp) <= datetime(?)')
            params.append(end)

        if conditions:
            query += ' WHERE ' + ' AND '.join(conditions)

        query += ' ORDER BY datetime(timestamp) DESC, id DESC LIMIT ?'
        params.append(safe_limit)

        with self._lock, self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [
                {
                    'id': row['id'],
                    'sensor_mac': row['sensor_mac'],
                    'temperature_c': row['temperature_c'],
                    'humidity_pct': row['humidity_pct'],
                    'battery_mv': row['battery_mv'],
                    'battery_percent': row['battery_percent'],
                    'flags': row['flags'],
                    'timestamp': row['timestamp'],
                    'sender_ip': row['sender_ip'],
                    'gateway_radio_mac': row['gateway_radio_mac'],
                }
                for row in rows
            ]

    def get_readings_aggregate(
        self,
        sensor_id: str,
        start: str | None = None,
        end: str | None = None,
        bucket: str = 'hour',
    ) -> list[dict[str, Any]]:
        sensor = self.get_sensor(sensor_id)
        if sensor is None:
            return []

        if bucket == 'day':
            fmt = '%Y-%m-%d'
        else:
            fmt = '%Y-%m-%dT%H:00:00'

        query = f"""
            SELECT
                strftime('{fmt}', datetime(timestamp, 'localtime')) AS bucket,
                AVG(temperature_c) AS avg_temp,
                MIN(temperature_c) AS min_temp,
                MAX(temperature_c) AS max_temp,
                AVG(humidity_pct) AS avg_humidity,
                MIN(humidity_pct) AS min_humidity,
                MAX(humidity_pct) AS max_humidity,
                AVG(battery_percent) AS avg_battery,
                COUNT(*) AS count
            FROM readings
            WHERE sensor_mac = ?
        """
        params: list[Any] = [sensor['mac_address']]

        if start:
            query += ' AND datetime(timestamp) >= datetime(?)'
            params.append(start)
        if end:
            query += ' AND datetime(timestamp) <= datetime(?)'
            params.append(end)

        query += ' GROUP BY bucket ORDER BY bucket ASC'

        with self._lock, self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [
                {
                    'bucket': row['bucket'],
                    'avg_temp': row['avg_temp'],
                    'min_temp': row['min_temp'],
                    'max_temp': row['max_temp'],
                    'avg_humidity': row['avg_humidity'],
                    'min_humidity': row['min_humidity'],
                    'max_humidity': row['max_humidity'],
                    'avg_battery': row['avg_battery'],
                    'count': row['count'],
                }
                for row in rows
            ]