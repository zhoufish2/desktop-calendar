from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any

import icalendar
import recurring_ical_events
import requests

APP_DIR = (
    os.path.dirname(os.path.abspath(sys.executable))
    if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
DEFAULT_STATE_PATH = os.path.join(APP_DIR, "state.json")
DEFAULT_CACHE_PATH = os.path.join(APP_DIR, "ics_cache.json")
CACHE_LOOKAHEAD_DAYS = 3
DEMO_ICS_PATH = os.path.join(APP_DIR, "demo_today.ics")
MAX_ICS_BYTES = 10 * 1024 * 1024  # 10 MB

DEFAULT_STATE: dict[str, Any] = {
    "sources": [],
    "custom_tasks": [],
    "checkins": {},
    "ui": {
        "x": None,
        "y": None,
        "w": None,
        "h": None,
        "opacity": 0.94,
        "topmost": True,
        "collapsed": False,
        "sync_interval_min": 10,
    },
}


def ensure_demo_ics(path: str = DEMO_ICS_PATH, target_date: date | None = None) -> str:
    """Create a realistic sample .ics file on first run so the widget shows items immediately."""
    if os.path.exists(path):
        return path
    d = target_date or date.today()
    d_str = d.strftime("%Y%m%d")
    d_next = (d + timedelta(days=1)).strftime("%Y%m%d")
    past_d = (d - timedelta(days=3)).strftime("%Y%m%d")
    now_stamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%SZ")
    content = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//ICS Checkin Widget//Demo//ZH\r\n"
        "CALSCALE:GREGORIAN\r\n"
        "X-WR-CALNAME:示例日历\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:demo-daily-habit@ics-checkin\r\n"
        f"DTSTAMP:{now_stamp}\r\n"
        f"DTSTART;VALUE=DATE:{past_d}\r\n"
        "RRULE:FREQ=DAILY\r\n"
        "SUMMARY:每日复盘与饮水打卡\r\n"
        "DESCRIPTION:可在右上角 ⚙ 设置中移除示例日历并添加你的 .ics 订阅链接。\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:demo-morning-plan@ics-checkin\r\n"
        f"DTSTAMP:{now_stamp}\r\n"
        f"DTSTART:{d_str}T093000\r\n"
        f"DTEND:{d_str}T100000\r\n"
        "SUMMARY:梳理今日重点任务\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:demo-allday-event@ics-checkin\r\n"
        f"DTSTAMP:{now_stamp}\r\n"
        f"DTSTART;VALUE=DATE:{d_str}\r\n"
        f"DTEND;VALUE=DATE:{d_next}\r\n"
        "SUMMARY:点击任意条目即可完成打卡\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(content)
    return path


def _merge_defaults(raw: Any) -> dict[str, Any]:
    state = copy.deepcopy(DEFAULT_STATE)
    if not isinstance(raw, dict):
        return state
    if isinstance(raw.get("sources"), list):
        state["sources"] = [
            s
            for s in raw["sources"]
            if isinstance(s, dict) and s.get("id") and s.get("location")
        ]
    if isinstance(raw.get("custom_tasks"), list):
        state["custom_tasks"] = [
            t
            for t in raw["custom_tasks"]
            if isinstance(t, dict) and t.get("id") and t.get("title")
        ]
    if isinstance(raw.get("checkins"), dict):
        state["checkins"] = {
            str(k): dict(v)
            for k, v in raw["checkins"].items()
            if isinstance(v, dict)
        }
    if isinstance(raw.get("ui"), dict):
        for k, default_v in DEFAULT_STATE["ui"].items():
            if k in raw["ui"]:
                state["ui"][k] = raw["ui"][k]
            else:
                state["ui"][k] = default_v
    return state


def load_state(path: str = DEFAULT_STATE_PATH) -> dict[str, Any]:
    """Load widget state from disk; fall back to defaults if missing or corrupt."""
    if not os.path.exists(path):
        return copy.deepcopy(DEFAULT_STATE)
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return _merge_defaults(raw)
    except Exception:
        return copy.deepcopy(DEFAULT_STATE)


def save_state(state: dict[str, Any], path: str = DEFAULT_STATE_PATH) -> None:
    """Atomically write widget state to disk via temp file + os.replace."""
    target = os.path.abspath(path)
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".state_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def normalize_ics_url(location: str) -> str:
    """Normalize webcal:// and webcals:// calendar feed links to https://."""
    loc = location.strip()
    lower = loc.lower()
    if lower.startswith("webcals://"):
        return "https://" + loc[len("webcals://") :]
    if lower.startswith("webcal://"):
        return "https://" + loc[len("webcal://") :]
    return loc


def fetch_ics_bytes(location: str, base_dir: str = APP_DIR, timeout: int = 10) -> bytes:
    """Fetch .ics content from an HTTP(S)/webcal URL or a local file path."""
    loc = normalize_ics_url(location)
    if not loc:
        raise ValueError("日历地址不能为空")

    if loc.lower().startswith(("http://", "https://")):
        try:
            resp = requests.get(
                loc,
                timeout=timeout,
                headers={"User-Agent": "ICS-Checkin-Widget/1.0"},
                stream=True,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"无法连接日历链接: {exc}") from exc
        with resp:
            if resp.status_code != 200:
                raise RuntimeError(f"日历链接返回状态码 HTTP {resp.status_code}")
            content_len = resp.headers.get("Content-Length")
            if content_len and content_len.isdigit() and int(content_len) > MAX_ICS_BYTES:
                raise RuntimeError("日历文件超过 10 MB 上限")
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_content(chunk_size=65536):
                total += len(chunk)
                if total > MAX_ICS_BYTES:
                    raise RuntimeError("日历文件超过 10 MB 上限")
                chunks.append(chunk)
            raw = b"".join(chunks)
    else:
        file_path = os.path.expanduser(loc)
        if not os.path.isabs(file_path):
            file_path = os.path.join(base_dir, file_path)
        if not os.path.isfile(file_path):
            raise FileNotFoundError(f"找不到本地日历文件: {file_path}")
        if os.path.getsize(file_path) > MAX_ICS_BYTES:
            raise RuntimeError("本地日历文件超过 10 MB 上限")
        with open(file_path, "rb") as f:
            raw = f.read()

    return raw.lstrip(b"\xef\xbb\xbf")


def load_cache(path: str = DEFAULT_CACHE_PATH) -> dict[str, Any]:
    """Load cached multi-day .ics events; fall back to empty cache if missing or corrupt."""
    if not os.path.exists(path):
        return {"sources": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict) and isinstance(raw.get("sources"), dict):
            return raw
    except Exception:
        pass
    return {"sources": {}}


def save_cache(cache: dict[str, Any], path: str = DEFAULT_CACHE_PATH) -> None:
    """Atomically persist the multi-day .ics cache via temp file + os.replace."""
    target = os.path.abspath(path)
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".cache_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def _normalize_cached_items(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deep-copy cached items and restore sort_key tuples after JSON deserialization."""
    out: list[dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, dict) or not raw.get("key"):
            continue
        item = copy.deepcopy(raw)
        sk = item.get("sort_key")
        item["sort_key"] = tuple(sk) if isinstance(sk, (list, tuple)) else (1, "00:00", "")
        out.append(item)
    return out


def parse_events_for_dates(
    ics_bytes: bytes,
    source_id: str,
    source_name: str,
    dates: list[date],
) -> dict[str, list[dict[str, Any]]]:
    """Parse RFC 5545 .ics bytes once and extract normalized events for each requested date."""
    if not dates:
        return {}
    raw = ics_bytes.lstrip(b"\xef\xbb\xbf")
    cal = icalendar.Calendar.from_ical(raw)
    recurring = recurring_ical_events.of(cal)
    local_tz = datetime.now().astimezone().tzinfo

    result: dict[str, list[dict[str, Any]]] = {}
    for target_date in dates:
        day_start_local = datetime.combine(target_date, time(0, 0, 0), tzinfo=local_tz)
        day_end_local = datetime.combine(target_date, time(23, 59, 59), tzinfo=local_tz)
        # Query slightly padded bounds so timezone shifts and exclusive midnight ends are caught cleanly
        events = recurring.between(
            day_start_local - timedelta(days=1),
            day_end_local + timedelta(days=1),
        )

        items: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        for component in events:
            if component.name != "VEVENT":
                continue
            status = str(component.get("STATUS", "")).strip().upper()
            if status == "CANCELLED":
                continue

            dtstart_prop = component.get("DTSTART")
            if dtstart_prop is None:
                continue
            dtstart_val = dtstart_prop.dt
            dtend_prop = component.get("DTEND")
            dtend_val = dtend_prop.dt if dtend_prop is not None else None
            duration_prop = component.get("DURATION")
            duration_val = duration_prop.dt if duration_prop is not None else None

            summary = str(component.get("SUMMARY", "未命名日程")).strip() or "未命名日程"
            uid = str(component.get("UID", summary)).strip()

            # Check datetime BEFORE date because datetime is a subclass of date in Python.
            if isinstance(dtstart_val, datetime):
                start_local = (
                    dtstart_val.replace(tzinfo=local_tz)
                    if dtstart_val.tzinfo is None
                    else dtstart_val.astimezone(local_tz)
                )
                if isinstance(dtend_val, datetime):
                    end_local = (
                        dtend_val.replace(tzinfo=local_tz)
                        if dtend_val.tzinfo is None
                        else dtend_val.astimezone(local_tz)
                    )
                elif duration_val is not None:
                    end_local = start_local + duration_val
                else:
                    end_local = None

                if end_local is not None:
                    # Exclude events ending exactly at or before today's midnight start
                    if end_local <= day_start_local or start_local > day_end_local:
                        continue
                    if end_local > start_local:
                        if start_local.date() == target_date and end_local.date() == target_date:
                            time_label = f"{start_local.strftime('%H:%M')}-{end_local.strftime('%H:%M')}"
                        elif start_local.date() < target_date < end_local.date():
                            time_label = "全天"
                        else:
                            time_label = f"{start_local.strftime('%H:%M')}-{end_local.strftime('%H:%M')}"
                    else:
                        time_label = start_local.strftime("%H:%M")
                else:
                    if start_local.date() != target_date:
                        continue
                    time_label = start_local.strftime("%H:%M")

                start_hm = start_local.strftime("%H:%M")
                start_token = start_local.strftime("%Y%m%dT%H%M")
                sort_key = (1, start_hm, summary.lower())
                is_all_day = time_label == "全天"
            elif isinstance(dtstart_val, date):
                if dtend_val is not None and isinstance(dtend_val, date) and not isinstance(dtend_val, datetime):
                    end_date = dtend_val
                elif duration_val is not None:
                    end_date = dtstart_val + duration_val
                else:
                    end_date = dtstart_val + timedelta(days=1)

                if not (dtstart_val <= target_date < end_date):
                    continue

                time_label = "全天"
                start_token = dtstart_val.strftime("%Y%m%d")
                sort_key = (0, "00:00", summary.lower())
                is_all_day = True
            else:
                continue

            item_key = f"ics:{source_id}:{uid}:{start_token}"
            if item_key in seen_keys:
                continue
            seen_keys.add(item_key)

            items.append(
                {
                    "key": item_key,
                    "kind": "ics",
                    "task_id": None,
                    "source_id": source_id,
                    "source_name": source_name,
                    "title": summary,
                    "time_label": time_label,
                    "is_all_day": is_all_day,
                    "is_daily": False,
                    "sort_key": sort_key,
                }
            )

        items.sort(key=lambda x: x["sort_key"])
        result[target_date.isoformat()] = items
    return result


def parse_events_for_date(
    ics_bytes: bytes,
    source_id: str,
    source_name: str,
    target_date: date,
) -> list[dict[str, Any]]:
    """Parse RFC 5545 .ics bytes and return normalized events occurring on target_date."""
    return parse_events_for_dates(ics_bytes, source_id, source_name, [target_date])[target_date.isoformat()]


def sync_items_with_meta(
    state: dict[str, Any],
    target_date: date | None = None,
    base_dir: str = APP_DIR,
    *,
    cache_path: str | None = None,
    force_refresh: bool = True,
    lookahead_days: int = CACHE_LOOKAHEAD_DAYS,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """Aggregate enabled .ics events (with optional 4-day offline cache) and custom tasks."""
    d = target_date or date.today()
    date_str = d.isoformat()
    today = date.today()
    window_dates = [today + timedelta(days=i) for i in range(max(0, lookahead_days) + 1)]
    window_strs = {wd.isoformat() for wd in window_dates}
    day_checkins: dict[str, str] = state.get("checkins", {}).get(date_str, {})

    cache: dict[str, Any] = load_cache(cache_path) if cache_path else {"sources": {}}
    cache_sources = cache.setdefault("sources", {})
    cache_dirty = False

    meta: dict[str, Any] = {
        "from_cache": False,
        "offline_fallback": False,
        "cached_at": None,
    }

    items: list[dict[str, Any]] = []
    errors: list[str] = []
    enabled_ids: set[str] = set()
    all_source_ids = {str(s.get("id", "")) for s in state.get("sources", []) if s.get("id")}

    for src in state.get("sources", []):
        if not src.get("enabled", True):
            continue
        source_id = str(src.get("id", ""))
        enabled_ids.add(source_id)
        source_name = str(src.get("name") or src.get("location") or "日历")
        location = str(src.get("location", ""))
        cached_entry = cache_sources.get(source_id) if isinstance(cache_sources.get(source_id), dict) else None
        cache_matches = (
            cache_path is not None
            and cached_entry is not None
            and cached_entry.get("location") == location
            and isinstance(cached_entry.get("days"), dict)
            and date_str in cached_entry["days"]
        )

        # Fast path: serve from local cache without network/disk .ics fetch
        if not force_refresh and cache_matches and cached_entry is not None:
            items.extend(_normalize_cached_items(cached_entry["days"][date_str]))
            meta["from_cache"] = True
            ts = cached_entry.get("updated_at")
            if ts and (meta["cached_at"] is None or str(ts) < str(meta["cached_at"])):
                meta["cached_at"] = str(ts)
            continue

        try:
            raw = fetch_ics_bytes(location, base_dir=base_dir)
            dates_to_parse = list(window_dates)
            if date_str not in window_strs:
                dates_to_parse.append(d)
            parsed_map = parse_events_for_dates(raw, source_id, source_name, dates_to_parse)
            items.extend(parsed_map.get(date_str, []))

            if cache_path is not None:
                now_str = datetime.now().strftime("%m-%d %H:%M")
                cache_sources[source_id] = {
                    "location": location,
                    "updated_at": now_str,
                    "days": {k: parsed_map[k] for k in window_strs if k in parsed_map},
                }
                cache_dirty = True
                meta["cached_at"] = now_str
        except Exception as exc:
            if cache_matches and cached_entry is not None:
                items.extend(_normalize_cached_items(cached_entry["days"][date_str]))
                meta["offline_fallback"] = True
                ts = cached_entry.get("updated_at")
                if ts and (meta["cached_at"] is None or str(ts) < str(meta["cached_at"])):
                    meta["cached_at"] = str(ts)
            else:
                errors.append(f"{source_name}: {exc}")

    if cache_path is not None:
        stale_ids = [sid for sid in list(cache_sources.keys()) if sid not in all_source_ids]
        for sid in stale_ids:
            del cache_sources[sid]
            cache_dirty = True
        if cache_dirty:
            save_cache(cache, cache_path)

    for task in state.get("custom_tasks", []):
        is_daily = bool(task.get("is_daily", False))
        created_date = str(task.get("created_date", ""))
        if not is_daily and created_date != date_str:
            continue
        task_id = str(task.get("id", ""))
        title = str(task.get("title", "")).strip()
        if not task_id or not title:
            continue
        items.append(
            {
                "key": f"custom:{task_id}",
                "kind": "custom",
                "task_id": task_id,
                "source_id": "custom",
                "source_name": "每日习惯" if is_daily else "单次待办",
                "title": title,
                "time_label": "日常" if is_daily else "当日",
                "is_all_day": False,
                "is_daily": is_daily,
                "sort_key": (2 if is_daily else 3, "00:00", title.lower()),
            }
        )

    for item in items:
        ts = day_checkins.get(item["key"])
        item["checked"] = ts is not None
        item["checked_at"] = ts
    items.sort(key=lambda x: (1 if x["checked"] else 0, tuple(x["sort_key"])))

    return items, errors, meta


def sync_today_items(
    state: dict[str, Any],
    target_date: date | None = None,
    base_dir: str = APP_DIR,
    *,
    cache_path: str | None = None,
    force_refresh: bool = True,
    lookahead_days: int = CACHE_LOOKAHEAD_DAYS,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Aggregate enabled .ics calendar events and custom tasks for target_date."""
    items, errors, _meta = sync_items_with_meta(
        state,
        target_date=target_date,
        base_dir=base_dir,
        cache_path=cache_path,
        force_refresh=force_refresh,
        lookahead_days=lookahead_days,
    )
    return items, errors


def toggle_checkin(
    state: dict[str, Any],
    date_str: str,
    item_key: str,
    state_path: str | None = DEFAULT_STATE_PATH,
) -> tuple[bool, str | None]:
    """Toggle an item's check-in state for date_str and optionally persist."""
    checkins = state.setdefault("checkins", {})
    day_map = checkins.setdefault(date_str, {})
    if item_key in day_map:
        del day_map[item_key]
        if not day_map:
            del checkins[date_str]
        checked, checked_at = False, None
    else:
        checked_at = datetime.now().strftime("%H:%M")
        day_map[item_key] = checked_at
        checked = True
    if state_path:
        save_state(state, state_path)
    return checked, checked_at


def add_custom_task(
    state: dict[str, Any],
    title: str,
    is_daily: bool = False,
    target_date: date | None = None,
    state_path: str | None = DEFAULT_STATE_PATH,
) -> dict[str, Any]:
    """Add a custom check-in task (today-only or recurring daily)."""
    cleaned = title.strip()
    if not cleaned:
        raise ValueError("任务名称不能为空")
    task = {
        "id": uuid.uuid4().hex[:10],
        "title": cleaned,
        "is_daily": bool(is_daily),
        "created_date": (target_date or date.today()).isoformat(),
    }
    state.setdefault("custom_tasks", []).append(task)
    if state_path:
        save_state(state, state_path)
    return task


def delete_custom_task(
    state: dict[str, Any],
    task_id: str,
    state_path: str | None = DEFAULT_STATE_PATH,
) -> bool:
    """Remove a custom check-in task by id."""
    tasks = state.get("custom_tasks", [])
    before = len(tasks)
    state["custom_tasks"] = [t for t in tasks if t.get("id") != task_id]
    removed = len(state["custom_tasks"]) < before
    if removed and state_path:
        save_state(state, state_path)
    return removed


AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "ICSCheckinWidget"
LEGACY_STARTUP_LNK = os.path.join(
    os.environ.get("APPDATA", ""),
    r"Microsoft\Windows\Start Menu\Programs\Startup\今日打卡悬浮窗.lnk",
)


def get_autostart_command(app_script: str | None = None) -> str:
    """Return the Windows Run command for the frozen exe or source script."""
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}"'
    py_dir = os.path.dirname(os.path.abspath(sys.executable))
    pyw = os.path.join(py_dir, "pythonw.exe")
    runner = pyw if os.path.isfile(pyw) else os.path.abspath(sys.executable)
    script = os.path.abspath(app_script or os.path.join(APP_DIR, "app.py"))
    return f'"{runner}" "{script}"'


def is_autostart_enabled(
    reg_name: str = AUTOSTART_VALUE_NAME,
    legacy_lnk: str = LEGACY_STARTUP_LNK,
) -> bool:
    """Check whether Windows auto-start is enabled via HKCU Run or legacy Startup shortcut."""
    if legacy_lnk and os.path.isfile(legacy_lnk):
        return True
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, reg_name)
            return bool(str(val).strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(
    enabled: bool,
    command: str | None = None,
    reg_name: str = AUTOSTART_VALUE_NAME,
    legacy_lnk: str = LEGACY_STARTUP_LNK,
) -> bool:
    """Enable or disable Windows auto-start via HKCU Run, removing any legacy Startup .lnk."""
    if legacy_lnk and os.path.isfile(legacy_lnk):
        try:
            os.remove(legacy_lnk)
        except OSError:
            pass
    if sys.platform != "win32":
        return False
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH) as key:
        if enabled:
            winreg.SetValueEx(key, reg_name, 0, winreg.REG_SZ, command or get_autostart_command())
        else:
            try:
                winreg.DeleteValue(key, reg_name)
            except FileNotFoundError:
                pass
    return is_autostart_enabled(reg_name=reg_name, legacy_lnk=legacy_lnk)
