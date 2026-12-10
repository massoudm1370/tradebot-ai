"""Persistent browser identities and append-only application records."""

import hmac
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

SESSION_SECONDS = 30 * 24 * 60 * 60
SESSION_COOKIE = "tradebot_session"


@contextmanager
def connection(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


class State:
    def __init__(self, path: Path):
        self.path = path
        with connection(path) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS instance_keys (
                    name TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings_versions (
                    owner TEXT NOT NULL, version INTEGER NOT NULL, value TEXT NOT NULL,
                    PRIMARY KEY(owner, version)
                );
                CREATE TABLE IF NOT EXISTS signals (
                    owner TEXT NOT NULL, id TEXT NOT NULL, analysis_time INTEGER,
                    value TEXT NOT NULL, PRIMARY KEY(owner, id)
                );
                CREATE TABLE IF NOT EXISTS preset_receipts (
                    owner TEXT NOT NULL, signal_id TEXT NOT NULL, value TEXT NOT NULL,
                    PRIMARY KEY(owner, signal_id)
                );
                CREATE TABLE IF NOT EXISTS model_experiments (
                    owner TEXT NOT NULL, id TEXT NOT NULL, created INTEGER NOT NULL,
                    value TEXT NOT NULL, PRIMARY KEY(owner, id)
                );
            """)
            db.execute(
                "INSERT OR IGNORE INTO instance_keys VALUES (?, ?)",
                ("sessions", secrets.token_hex(32)),
            )
            self.secret = bytes.fromhex(db.execute(
                "SELECT value FROM instance_keys WHERE name = ?", ("sessions",),
            ).fetchone()["value"])

    def session(self, value: str | None) -> tuple[str, str | None]:
        if value and len(value) < 160 and value.isascii():
            fields = value.split(".")
            if len(fields) == 3:
                owner, expiry, signature = fields
                if len(owner) == 32 and expiry.isdecimal():
                    expected = hmac.digest(self.secret, f"{owner}.{expiry}".encode(), "sha256").hex()
                    if hmac.compare_digest(expected, signature) and int(expiry) > time.time():
                        return owner, None
        owner = uuid4().hex
        payload = f"{owner}.{int(time.time()) + SESSION_SECONDS}"
        signature = hmac.digest(self.secret, payload.encode(), "sha256").hex()
        return owner, f"{payload}.{signature}"

    @staticmethod
    def _last_settings(db, owner: str) -> dict:
        record = db.execute(
            "SELECT value FROM settings_versions WHERE owner = ? ORDER BY version DESC LIMIT 1",
            (owner,),
        ).fetchone()
        return {} if record is None else json.loads(record["value"])

    def settings(self, owner: str) -> dict:
        with connection(self.path) as db:
            return self._last_settings(db, owner)

    def update_settings(self, owner, changes, validate):
        with connection(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._last_settings(db, owner)
            version = current.get("version", 1) + 1
            value = validate(current | changes | {"version": version})
            db.execute("INSERT INTO settings_versions VALUES (?, ?, ?)", (owner, version, json.dumps(value)))
        return value

    def save_signal(self, owner, signal, as_of):
        with connection(self.path) as db:
            db.execute(
                "INSERT OR IGNORE INTO signals VALUES (?, ?, ?, ?)",
                (owner, signal["signal_id"], as_of, json.dumps(signal, allow_nan=False)),
            )

    def signal(self, owner, signal_id):
        with connection(self.path) as db:
            record = db.execute(
                "SELECT value, analysis_time FROM signals WHERE owner = ? AND id = ?", (owner, signal_id),
            ).fetchone()
        if record:
            return json.loads(record["value"]), record["analysis_time"]
        return None

    def preset_receipt(self, owner, signal):
        signal_id = signal["signal_id"]
        with connection(self.path) as db:
            value = {
                "signal_id": signal_id,
                "status": "validated",
                "validated_at": int(time.time()),
                "preset": signal["preset"],
            }
            db.execute(
                "INSERT OR IGNORE INTO preset_receipts VALUES (?, ?, ?)",
                (owner, signal_id, json.dumps(value)),
            )
            saved = db.execute(
                "SELECT value FROM preset_receipts WHERE owner = ? AND signal_id = ?", (owner, signal_id),
            ).fetchone()
        return json.loads(saved["value"])

    def save_experiment(self, owner, result, context):
        created = int(time.time())
        experiment = {
            "experiment_id": uuid4().hex,
            "created_at": created,
            "lifecycle": "EXPERIMENT",
            "context": context,
            "result": result,
        }
        with connection(self.path) as db:
            db.execute(
                "INSERT INTO model_experiments VALUES (?, ?, ?, ?)",
                (owner, experiment["experiment_id"], created, json.dumps(experiment, allow_nan=False)),
            )
        return experiment

    def experiments(self, owner):
        with connection(self.path) as db:
            records = db.execute(
                "SELECT value FROM model_experiments WHERE owner = ? ORDER BY created DESC, rowid DESC LIMIT 50",
                (owner,),
            ).fetchall()
        return [json.loads(record["value"]) for record in records]
