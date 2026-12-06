"""
db.py — SQLite backend

Schema
------
profile         (user_id, token, name, active, email, filters_json, info_card, device_info_json)
current_account (user_id, token)
blocklists      (user_id, active)            -- per-user on/off flag
blocklist_entries (user_id, target_id, kind) -- one row per blocked ID, kind = permanent|temporary
settings        (user_id, explore_url, location)
country_filters (user_id, enabled, mode, codes_json)

The legacy permanent_json / temporary_json columns on `blocklists` are kept only so older
backups still load; their contents are migrated into blocklist_entries on every (re)connect.

DB file location is controlled by SQLITE_PATH env var (default: meeff.db).
"""

import os
import json
import re
import asyncio
import logging
import tempfile
import shutil
import sqlite3

import aiosqlite
from dotenv import load_dotenv

import meeff

load_dotenv()

logger = logging.getLogger(__name__)

DB_PATH = os.getenv("SQLITE_PATH", "meeff.db")

_lock = asyncio.Lock()
_conn: aiosqlite.Connection | None = None

# Write-through caches for values read on every processed user but changed only by
# explicit user action. This process is the only writer, so they cannot go stale;
# they are dropped on restore/close.
_blocklist_active_cache: dict[str, bool] = {}
_country_filter_cache: dict[str, dict] = {}
_explore_url_cache: dict[str, str | None] = {}
_location_cache: dict[str, str | None] = {}


def _clear_caches() -> None:
    _blocklist_active_cache.clear()
    _country_filter_cache.clear()
    _explore_url_cache.clear()
    _location_cache.clear()


async def _ensure_schema() -> None:
    """Create any missing tables and run column/trigger migrations on the live connection.

    Called on every (re)connect — both at startup and after restore_db — so that an
    older backup file (missing tables or columns added in later versions) is always
    brought up to the current schema before the app uses it.
    """
    await _conn.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        PRAGMA foreign_keys=ON;

        CREATE TABLE IF NOT EXISTS profile (
            user_id          TEXT NOT NULL,
            token            TEXT NOT NULL,
            name             TEXT,
            active           INTEGER NOT NULL DEFAULT 1,
            email            TEXT,
            filters_json     TEXT,
            info_card        TEXT,
            device_info_json TEXT,
            created_at       TEXT DEFAULT (datetime('now','subsec')),
            PRIMARY KEY (user_id, token)
        );

        CREATE TABLE IF NOT EXISTS current_account (
            user_id TEXT PRIMARY KEY,
            token   TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS blocklists (
            user_id        TEXT PRIMARY KEY,
            permanent_json TEXT NOT NULL DEFAULT '[]',
            temporary_json TEXT NOT NULL DEFAULT '[]',
            active         INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS blocklist_entries (
            user_id   TEXT NOT NULL,
            target_id TEXT NOT NULL,
            kind      TEXT NOT NULL DEFAULT 'temporary',
            PRIMARY KEY (user_id, target_id)
        );

        CREATE TABLE IF NOT EXISTS settings (
            user_id     TEXT PRIMARY KEY,
            explore_url TEXT,
            location    TEXT
        );

        CREATE TABLE IF NOT EXISTS country_filters (
            user_id   TEXT PRIMARY KEY,
            enabled   INTEGER NOT NULL DEFAULT 1,
            mode      TEXT NOT NULL DEFAULT 'exclude',
            codes_json TEXT NOT NULL DEFAULT '[]'
        );
    """)
    await _conn.commit()
    await _migrate_add_created_at()
    await _migrate_add_location()
    await _ensure_created_at_trigger()
    await _migrate_blocklist_blobs()


async def _migrate_add_location() -> None:
    """Add settings.location ("lat,lng" set with /location) to databases created before it existed."""
    cur = await _conn.execute("PRAGMA table_info(settings)")
    if "location" not in [r["name"] for r in await cur.fetchall()]:
        logger.info("Migrating settings table: adding location column")
        await _conn.execute("ALTER TABLE settings ADD COLUMN location TEXT")
        await _conn.commit()


async def _migrate_blocklist_blobs() -> None:
    """Move legacy JSON-blob blocklists into blocklist_entries (idempotent).

    Permanent entries are inserted first so an ID present in both lists stays permanent.
    """
    cur = await _conn.execute(
        "SELECT user_id, permanent_json, temporary_json FROM blocklists "
        "WHERE permanent_json != '[]' OR temporary_json != '[]'"
    )
    rows = await cur.fetchall()
    if not rows:
        return
    moved = 0
    for r in rows:
        uid = r["user_id"]
        entries = (
            [(uid, str(x), "permanent") for x in (_uj(r["permanent_json"]) or [])]
            + [(uid, str(x), "temporary") for x in (_uj(r["temporary_json"]) or [])]
        )
        if entries:
            await _conn.executemany(
                "INSERT OR IGNORE INTO blocklist_entries (user_id, target_id, kind) VALUES (?,?,?)",
                entries,
            )
            moved += len(entries)
        await _conn.execute(
            "UPDATE blocklists SET permanent_json='[]', temporary_json='[]' WHERE user_id=?",
            (uid,),
        )
    await _conn.commit()
    logger.info("Migrated %s blocklist entries into blocklist_entries", moved)


async def init_db() -> None:
    """Open the shared connection and create tables. Call once at startup."""
    global _conn
    _conn = await aiosqlite.connect(DB_PATH, check_same_thread=False)
    _conn.row_factory = aiosqlite.Row
    await _ensure_schema()
    logger.info("Database initialised at %s", DB_PATH)


async def _migrate_add_created_at() -> None:
    """One-time migration: add created_at to profile if missing, backfill by rowid order.

    SQLite forbids ALTER TABLE ... ADD COLUMN with a non-constant default (like
    datetime('now')) on a table that already has rows, so we add the column plain,
    then backfill in a separate UPDATE.

    Rows created before this migration have no created_at value. We backfill them using
    their rowid (SQLite's insertion-order proxy for a normal, non-WITHOUT-ROWID table) so
    existing accounts keep their relative oldest->newest order.

    A trigger handles all *future* inserts: the column default in CREATE TABLE only
    applies to brand-new databases, not to a column added via ALTER TABLE, so without
    this trigger every account added after migration would get created_at=NULL and
    sort order would break again.
    """
    cur = await _conn.execute("PRAGMA table_info(profile)")
    cols = [r["name"] for r in await cur.fetchall()]
    if "created_at" in cols:
        return
    logger.info("Migrating profile table: adding created_at column")
    await _conn.execute("ALTER TABLE profile ADD COLUMN created_at TEXT")

    await _conn.execute(
        """UPDATE profile
           SET created_at = (
               SELECT datetime('2000-01-01', '+' || sub.rn || ' seconds')
               FROM (
                   SELECT rowid AS rid, ROW_NUMBER() OVER (ORDER BY rowid) AS rn
                   FROM profile
               ) AS sub
               WHERE sub.rid = profile.rowid
           )
           WHERE created_at IS NULL"""
    )
    await _conn.commit()
    await _ensure_created_at_trigger()


async def _ensure_created_at_trigger() -> None:
    """Auto-populate created_at on insert for rows that didn't set it explicitly.

    Needed because a column added via ALTER TABLE doesn't carry the CREATE TABLE
    default, and several INSERT statements across this file don't list created_at.
    """
    await _conn.execute(
        """CREATE TRIGGER IF NOT EXISTS trg_profile_created_at
           AFTER INSERT ON profile
           WHEN NEW.created_at IS NULL
           BEGIN
               UPDATE profile SET created_at = datetime('now','subsec') WHERE rowid = NEW.rowid;
           END"""
    )
    await _conn.commit()


async def close_db() -> None:
    """Cleanly close the shared connection (call on shutdown)."""
    global _conn
    _clear_caches()
    if _conn is not None:
        await _conn.close()
        _conn = None


def _get_conn() -> aiosqlite.Connection:
    if _conn is None:
        raise RuntimeError("Database not initialised — call await init_db() at startup.")
    return _conn


def _j(v) -> str | None:
    return json.dumps(v) if v is not None else None


def _uj(s) -> object:
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        return None


def _row_to_account(r) -> dict:
    return {
        "token": r["token"],
        "name": r["name"],
        "filters": _uj(r["filters_json"]),
        "active": bool(r["active"]),
        "email": r["email"],
        "created_at": r["created_at"] if "created_at" in r.keys() else None,
    }


async def set_token(user_id, token: str, account_name: str, email: str | None = None, filters=None) -> None:
    async with _lock:
        conn = _get_conn()
        if email:

            await conn.execute(
                "DELETE FROM profile WHERE user_id=? AND email=? AND token!=?",
                (str(user_id), email, token),
            )
        await conn.execute(
            """INSERT INTO profile (user_id, token, name, active, email, filters_json)
               VALUES (?,?,?,1,?,?)
               ON CONFLICT(user_id, token) DO UPDATE SET
                   name=excluded.name,
                   active=1,
                   email=excluded.email,
                   filters_json=COALESCE(excluded.filters_json, profile.filters_json)""",
            (str(user_id), token, account_name, email, _j(filters)),
        )
        await conn.commit()


async def set_account_active(user_id, token: str, active: bool) -> None:
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "UPDATE profile SET active=? WHERE user_id=? AND token=?",
            (1 if active else 0, str(user_id), token),
        )
        await conn.commit()


async def get_tokens(user_id) -> list[dict]:
    """Return only active accounts, oldest first."""
    conn = _get_conn()
    cur = await conn.execute(
        "SELECT token, name, filters_json, active, email, created_at FROM profile "
        "WHERE user_id=? AND active=1 ORDER BY created_at ASC, rowid ASC",
        (str(user_id),),
    )
    return [_row_to_account(r) for r in await cur.fetchall()]


async def get_all_tokens(user_id) -> list[dict]:
    """Return all accounts regardless of active flag, oldest first."""
    conn = _get_conn()
    cur = await conn.execute(
        "SELECT token, name, filters_json, active, email, created_at FROM profile "
        "WHERE user_id=? ORDER BY created_at ASC, rowid ASC",
        (str(user_id),),
    )
    return [_row_to_account(r) for r in await cur.fetchall()]


async def set_current_account(user_id, token: str) -> None:
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "INSERT INTO current_account (user_id, token) VALUES (?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET token=excluded.token",
            (str(user_id), token),
        )
        await conn.commit()


async def get_current_account(user_id) -> str | None:
    """Return token only if it still exists and is active."""
    conn = _get_conn()
    cur = await conn.execute(
        "SELECT token FROM current_account WHERE user_id=?", (str(user_id),)
    )
    row = await cur.fetchone()
    if not row:
        return None
    token = row["token"]
    cur2 = await conn.execute(
        "SELECT 1 FROM profile WHERE user_id=? AND token=? AND active=1",
        (str(user_id), token),
    )
    return token if await cur2.fetchone() else None


async def delete_token(user_id, token: str) -> None:
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "DELETE FROM profile WHERE user_id=? AND token=?", (str(user_id), token)
        )
        await conn.commit()


async def set_user_filters(user_id, token: str, filters: dict) -> None:
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "INSERT INTO profile (user_id, token, name, active, filters_json) VALUES (?,?,?,1,?) "
            "ON CONFLICT(user_id, token) DO UPDATE SET filters_json=excluded.filters_json",
            (str(user_id), token, "", _j(filters)),
        )
        await conn.commit()


async def get_user_filters(user_id, token: str) -> dict | None:
    conn = _get_conn()
    cur = await conn.execute(
        "SELECT filters_json FROM profile WHERE user_id=? AND token=?",
        (str(user_id), token),
    )
    row = await cur.fetchone()
    return _uj(row["filters_json"]) if row else None


async def update_token_metadata(user_id, token: str, name: str | None = None,
                                email: str | None = None, active: bool | None = None) -> None:
    parts, vals = [], []
    if name is not None:
        parts.append("name=?"); vals.append(name)
    if email is not None:
        parts.append("email=?"); vals.append(email)
    if active is not None:
        parts.append("active=?"); vals.append(1 if active else 0)
    if not parts:
        return
    vals += [str(user_id), token]
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            f"UPDATE profile SET {', '.join(parts)} WHERE user_id=? AND token=?", vals
        )
        await conn.commit()


async def set_info_card(user_id, token: str, info_card: str, email: str | None = None) -> None:
    async with _lock:
        conn = _get_conn()
        if email:
            await conn.execute(
                "INSERT INTO profile (user_id, token, name, active, email, info_card) VALUES (?,?,?,1,?,?) "
                "ON CONFLICT(user_id, token) DO UPDATE SET info_card=excluded.info_card, email=excluded.email",
                (str(user_id), token, "", email, info_card),
            )
        else:
            await conn.execute(
                "INSERT INTO profile (user_id, token, name, active, info_card) VALUES (?,?,?,1,?) "
                "ON CONFLICT(user_id, token) DO UPDATE SET info_card=excluded.info_card",
                (str(user_id), token, "", info_card),
            )
        await conn.commit()


async def get_info_card(user_id, token: str) -> str | None:
    conn = _get_conn()
    cur = await conn.execute(
        "SELECT info_card FROM profile WHERE user_id=? AND token=?",
        (str(user_id), token),
    )
    row = await cur.fetchone()
    return row["info_card"] if row else None


async def set_device_info(user_id, token: str, device_info: dict) -> None:
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "INSERT INTO profile (user_id, token, name, active, device_info_json) VALUES (?,?,?,1,?) "
            "ON CONFLICT(user_id, token) DO UPDATE SET device_info_json=excluded.device_info_json",
            (str(user_id), token, "", _j(device_info)),
        )
        await conn.commit()


async def get_device_info(user_id, token: str) -> dict | None:
    conn = _get_conn()
    cur = await conn.execute(
        "SELECT device_info_json FROM profile WHERE user_id=? AND token=?",
        (str(user_id), token),
    )
    row = await cur.fetchone()
    return _uj(row["device_info_json"]) if row else None


async def set_explore_url(user_id, url: str) -> None:
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "INSERT INTO settings (user_id, explore_url) VALUES (?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET explore_url=excluded.explore_url",
            (str(user_id), url),
        )
        await conn.commit()
    _explore_url_cache[str(user_id)] = url


async def get_explore_url(user_id) -> str | None:
    uid = str(user_id)
    if uid in _explore_url_cache:
        return _explore_url_cache[uid]
    conn = _get_conn()
    cur = await conn.execute("SELECT explore_url FROM settings WHERE user_id=?", (uid,))
    row = await cur.fetchone()
    url = row["explore_url"] if row else None
    _explore_url_cache[uid] = url
    return url


async def set_explore_location(user_id, lat: float, lng: float) -> None:
    value = f"{lat},{lng}"
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "INSERT INTO settings (user_id, location) VALUES (?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET location=excluded.location",
            (str(user_id), value),
        )
        await conn.commit()
    _location_cache[str(user_id)] = value


async def _get_saved_location(uid: str) -> str | None:
    if uid in _location_cache:
        return _location_cache[uid]
    conn = _get_conn()
    cur = await conn.execute("SELECT location FROM settings WHERE user_id=?", (uid,))
    row = await cur.fetchone()
    value = row["location"] if row else None
    _location_cache[uid] = value
    return value


async def get_explore_location(user_id) -> "meeff.Location | None":
    """Where to explore from: (lat, lng, is_custom), or None if no location is known.

    A location set with /location wins (it is a custom location); otherwise the lat/lng
    found in the Explore URL the user pasted is used.
    """
    uid = str(user_id)
    saved = await _get_saved_location(uid)
    if saved:
        lat, lng = (float(x) for x in saved.split(","))
        return lat, lng, True
    url = await get_explore_url(uid)
    found = meeff.location_from_url(url) if url else None
    return (*found, False) if found else None


async def get_country_filter(user_id) -> dict:
    """Return the user's country filter. The returned dict is a private copy."""
    uid = str(user_id)
    doc = _country_filter_cache.get(uid)
    if doc is None:
        conn = _get_conn()
        cur = await conn.execute(
            "SELECT enabled, mode, codes_json FROM country_filters WHERE user_id=?", (uid,)
        )
        row = await cur.fetchone()
        if row:
            doc = {
                "user_id": uid,
                "enabled": bool(row["enabled"]),
                "mode": row["mode"],
                "codes": _uj(row["codes_json"]) or [],
            }
        else:
            doc = {"user_id": uid, "enabled": True, "mode": "exclude", "codes": []}
        _country_filter_cache[uid] = doc
    return {**doc, "codes": list(doc["codes"])}


async def save_country_filter(user_id, doc: dict) -> None:
    uid = str(user_id)
    enabled = bool(doc.get("enabled", True))
    mode = doc.get("mode", "exclude")
    codes = list(doc.get("codes", []))
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "INSERT INTO country_filters (user_id, enabled, mode, codes_json) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled, mode=excluded.mode, codes_json=excluded.codes_json",
            (uid, 1 if enabled else 0, mode, _j(codes)),
        )
        await conn.commit()
    _country_filter_cache[uid] = {"user_id": uid, "enabled": enabled, "mode": mode, "codes": codes}


# ── Blocklist ────────────────────────────────────────────────────────────────
# One row per blocked ID (blocklist_entries). Lookups and inserts are O(1) via the
# (user_id, target_id) primary key, independent of how large the blocklist grows.

async def get_blocklist_active(user_id) -> bool:
    uid = str(user_id)
    cached = _blocklist_active_cache.get(uid)
    if cached is not None:
        return cached
    conn = _get_conn()
    cur = await conn.execute("SELECT active FROM blocklists WHERE user_id=?", (uid,))
    row = await cur.fetchone()
    active = bool(row["active"]) if row else False
    _blocklist_active_cache[uid] = active
    return active


async def set_blocklist_active(user_id, active: bool) -> None:
    uid = str(user_id)
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "INSERT INTO blocklists (user_id, active) VALUES (?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET active=excluded.active",
            (uid, 1 if active else 0),
        )
        await conn.commit()
    _blocklist_active_cache[uid] = bool(active)


async def blocklist_counts(user_id) -> tuple[int, int]:
    """Return (permanent_count, temporary_count)."""
    conn = _get_conn()
    cur = await conn.execute(
        "SELECT kind, COUNT(*) AS n FROM blocklist_entries WHERE user_id=? GROUP BY kind",
        (str(user_id),),
    )
    counts = {r["kind"]: r["n"] for r in await cur.fetchall()}
    return counts.get("permanent", 0), counts.get("temporary", 0)


async def is_blocked(user_id, target_id: str) -> bool:
    conn = _get_conn()
    cur = await conn.execute(
        "SELECT 1 FROM blocklist_entries WHERE user_id=? AND target_id=?",
        (str(user_id), target_id),
    )
    return await cur.fetchone() is not None


async def check_blocklist(user_id, target_id: str) -> bool:
    """Return True if `target_id` must be skipped.

    Blocklist OFF: skip only if the ID is already on either list (read-only).
    Blocklist ON:  atomically record the ID as temporary; skip if it was already present.
    """
    uid = str(user_id)
    if not await get_blocklist_active(uid):
        return await is_blocked(uid, target_id)
    async with _lock:
        conn = _get_conn()
        cur = await conn.execute(
            "INSERT OR IGNORE INTO blocklist_entries (user_id, target_id, kind) VALUES (?,?,'temporary')",
            (uid, target_id),
        )
        already_present = cur.rowcount == 0
        await conn.commit()
    return already_present


async def add_to_blocklist(user_id, entry: str, list_name: str) -> None:
    """Add entry to 'permanent' or 'temporary' blocklist.

    Adding as permanent upgrades an existing temporary entry; adding as temporary never
    downgrades a permanent one.
    """
    assert list_name in ("permanent", "temporary")
    async with _lock:
        conn = _get_conn()
        if list_name == "permanent":
            await conn.execute(
                "INSERT INTO blocklist_entries (user_id, target_id, kind) VALUES (?,?,'permanent') "
                "ON CONFLICT(user_id, target_id) DO UPDATE SET kind='permanent'",
                (str(user_id), entry),
            )
        else:
            await conn.execute(
                "INSERT OR IGNORE INTO blocklist_entries (user_id, target_id, kind) VALUES (?,?,'temporary')",
                (str(user_id), entry),
            )
        await conn.commit()


async def clear_temporary_blocklist(user_id) -> None:
    async with _lock:
        conn = _get_conn()
        await conn.execute(
            "DELETE FROM blocklist_entries WHERE user_id=? AND kind='temporary'", (str(user_id),)
        )
        await conn.commit()


async def transfer_user_data(from_user_id, to_user_id) -> None:
    from_id, to_id = str(from_user_id), str(to_user_id)
    async with _lock:
        conn = _get_conn()
        cur = await conn.execute("SELECT * FROM profile WHERE user_id=?", (from_id,))
        for p in await cur.fetchall():
            await conn.execute(
                """INSERT INTO profile (user_id, token, name, active, email, filters_json, info_card, device_info_json)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(user_id, token) DO UPDATE SET
                       name=excluded.name, active=excluded.active,
                       email=excluded.email, filters_json=excluded.filters_json,
                       info_card=excluded.info_card, device_info_json=excluded.device_info_json""",
                (to_id, p["token"], p["name"], p["active"], p["email"],
                 p["filters_json"], p["info_card"], p["device_info_json"]),
            )

        cur2 = await conn.execute("SELECT token FROM current_account WHERE user_id=?", (from_id,))
        ca = await cur2.fetchone()
        if ca:
            await conn.execute(
                "INSERT INTO current_account (user_id, token) VALUES (?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET token=excluded.token",
                (to_id, ca["token"]),
            )

        cur3 = await conn.execute(
            "SELECT 1 FROM blocklist_entries WHERE user_id=? AND kind='permanent' LIMIT 1", (from_id,)
        )
        if await cur3.fetchone():
            # The destination's permanent blocklist is replaced by the source's.
            await conn.execute(
                "DELETE FROM blocklist_entries WHERE user_id=? AND kind='permanent'", (to_id,)
            )
            await conn.execute(
                "INSERT INTO blocklist_entries (user_id, target_id, kind) "
                "SELECT ?, target_id, 'permanent' FROM blocklist_entries "
                "WHERE user_id=? AND kind='permanent' "
                "ON CONFLICT(user_id, target_id) DO UPDATE SET kind='permanent'",
                (to_id, from_id),
            )

        await conn.commit()


async def replace_token(user_id, old_token: str, new_token: str) -> None:
    if not old_token or not new_token or old_token == new_token:
        return
    uid = str(user_id)
    preserve_fields = ["name", "filters_json", "active", "email", "info_card", "device_info_json"]
    try:
        async with _lock:
            conn = _get_conn()
            cur = await conn.execute(
                "SELECT * FROM profile WHERE user_id=? AND token=?", (uid, old_token)
            )
            old_doc = await cur.fetchone()
            cur2 = await conn.execute(
                "SELECT * FROM profile WHERE user_id=? AND token=?", (uid, new_token)
            )
            new_doc = await cur2.fetchone()

            if old_doc:
                if not new_doc:
                    await conn.execute(
                        "UPDATE profile SET token=? WHERE user_id=? AND token=?",
                        (new_token, uid, old_token),
                    )
                else:
                    for f in preserve_fields:
                        if old_doc[f] and not new_doc[f]:
                            await conn.execute(
                                f"UPDATE profile SET {f}=? WHERE user_id=? AND token=?",
                                (old_doc[f], uid, new_token),
                            )
                    await conn.execute(
                        "DELETE FROM profile WHERE user_id=? AND token=?", (uid, old_token)
                    )


            cur3 = await conn.execute(
                "SELECT info_card FROM profile WHERE user_id=? AND token=?", (uid, new_token)
            )
            doc = await cur3.fetchone()
            if doc and doc["info_card"] and old_token in doc["info_card"]:
                content = doc["info_card"]
                try:
                    new_content = re.sub(
                        r"(<b>\s*Token:\s*</b>\s*<code>)(.*?)(</code>)",
                        lambda m: m.group(1) + new_token + m.group(3),
                        content, count=1, flags=re.S | re.I,
                    )
                except Exception:
                    new_content = content.replace(old_token, new_token)
                if new_content != content:
                    await conn.execute(
                        "UPDATE profile SET info_card=? WHERE user_id=? AND token=?",
                        (new_content, uid, new_token),
                    )

            await conn.execute(
                "UPDATE current_account SET token=? WHERE user_id=? AND token=?",
                (new_token, uid, old_token),
            )
            await conn.commit()
    except Exception as e:
        logger.error("replace_token failed: %s", e)


def _snapshot_to_bytes(db_path: str) -> bytes:
    """Blocking: copy the live DB with SQLite's online backup API and return the bytes.

    Uses its own read connection (WAL allows concurrent readers), so it never touches the
    shared aiosqlite connection. Meant to run in a worker thread.
    """
    tmp_dir = tempfile.mkdtemp(prefix="meeff_backup_")
    tmp = os.path.join(tmp_dir, "snapshot.db")
    try:
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def backup_db() -> bytes:
    """Return a consistent binary snapshot without blocking the event loop."""
    _get_conn()  # raises if the DB isn't initialised
    return await asyncio.to_thread(_snapshot_to_bytes, DB_PATH)


def _stage_restore_file(data: bytes) -> str:
    tmp_dir = tempfile.mkdtemp(prefix="meeff_restore_")
    tmp = os.path.join(tmp_dir, "restore.db")
    with open(tmp, "wb") as f:
        f.write(data)
    return tmp


async def restore_db(data: bytes) -> None:
    """Replace live DB with uploaded bytes, then reconnect."""
    global _conn
    if data[:16] != b"SQLite format 3\x00":
        raise ValueError("Uploaded file is not a valid SQLite database.")
    tmp = await asyncio.to_thread(_stage_restore_file, data)
    async with _lock:
        if _conn is not None:
            await _conn.close()
            _conn = None
        _clear_caches()
        await asyncio.to_thread(shutil.move, tmp, DB_PATH)
        shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
        _conn = await aiosqlite.connect(DB_PATH, check_same_thread=False)
        _conn.row_factory = aiosqlite.Row
        await _conn.execute("PRAGMA journal_mode=WAL")
        await _conn.execute("PRAGMA synchronous=NORMAL")
        await _conn.commit()


        await _ensure_schema()
    logger.info("Database restored successfully.")
