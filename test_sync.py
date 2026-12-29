from __future__ import annotations

import os
import tempfile
from datetime import date, datetime, timedelta, timezone

import app as widget_app
import calendar_sync as cs


def test_normalize_url() -> None:
    assert cs.normalize_ics_url("webcal://example.com/cal.ics") == "https://example.com/cal.ics"
    assert cs.normalize_ics_url("webcals://example.com/cal.ics") == "https://example.com/cal.ics"
    assert cs.normalize_ics_url("https://example.com/cal.ics") == "https://example.com/cal.ics"
    assert cs.normalize_ics_url("  http://a.b/c.ics ") == "http://a.b/c.ics"


def test_parse_events_for_date() -> None:
    local_tz = datetime.now().astimezone().tzinfo
    target = date.today()
    yesterday = target - timedelta(days=1)
    tomorrow = target + timedelta(days=1)
    week_ago = target - timedelta(days=7)

    # Timed UTC event guaranteed to land at 10:00 local time on target date
    utc_start = datetime(target.year, target.month, target.day, 10, 0, tzinfo=local_tz).astimezone(timezone.utc)
    utc_end = utc_start + timedelta(minutes=45)

    # Timed event ending exactly at local midnight (must be excluded)
    midnight_end = datetime(target.year, target.month, target.day, 0, 0, tzinfo=local_tz).astimezone(timezone.utc)
    midnight_start = midnight_end - timedelta(hours=1)

    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        # 1. Timed UTC event today
        "BEGIN:VEVENT\r\n"
        "UID:timed-utc\r\n"
        f"DTSTART:{utc_start.strftime('%Y%m%dT%H%M%SZ')}\r\n"
        f"DTEND:{utc_end.strftime('%Y%m%dT%H%M%SZ')}\r\n"
        "SUMMARY:UTC会议打卡\r\n"
        "END:VEVENT\r\n"
        # 2. All-day event today (exclusive DTEND = tomorrow)
        "BEGIN:VEVENT\r\n"
        "UID:allday-today\r\n"
        f"DTSTART;VALUE=DATE:{target.strftime('%Y%m%d')}\r\n"
        f"DTEND;VALUE=DATE:{tomorrow.strftime('%Y%m%d')}\r\n"
        "SUMMARY:全天阅读打卡\r\n"
        "END:VEVENT\r\n"
        # 3. All-day event yesterday ending today (exclusive DTEND -> MUST be excluded)
        "BEGIN:VEVENT\r\n"
        "UID:allday-yesterday\r\n"
        f"DTSTART;VALUE=DATE:{yesterday.strftime('%Y%m%d')}\r\n"
        f"DTEND;VALUE=DATE:{target.strftime('%Y%m%d')}\r\n"
        "SUMMARY:昨日全天事件\r\n"
        "END:VEVENT\r\n"
        # 4. Recurring DAILY habit started 7 days ago
        "BEGIN:VEVENT\r\n"
        "UID:daily-habit\r\n"
        f"DTSTART;VALUE=DATE:{week_ago.strftime('%Y%m%d')}\r\n"
        "RRULE:FREQ=DAILY\r\n"
        "SUMMARY:每日背单词\r\n"
        "END:VEVENT\r\n"
        # 5. Off-day event tomorrow (MUST be excluded)
        "BEGIN:VEVENT\r\n"
        "UID:tomorrow-event\r\n"
        f"DTSTART;VALUE=DATE:{tomorrow.strftime('%Y%m%d')}\r\n"
        "SUMMARY:明日事件\r\n"
        "END:VEVENT\r\n"
        # 6. Cancelled event today (MUST be excluded)
        "BEGIN:VEVENT\r\n"
        "UID:cancelled-event\r\n"
        f"DTSTART;VALUE=DATE:{target.strftime('%Y%m%d')}\r\n"
        "STATUS:CANCELLED\r\n"
        "SUMMARY:已取消事件\r\n"
        "END:VEVENT\r\n"
        # 7. Timed event ending exactly at 00:00:00 today (MUST be excluded)
        "BEGIN:VEVENT\r\n"
        "UID:touch-midnight\r\n"
        f"DTSTART:{midnight_start.strftime('%Y%m%dT%H%M%SZ')}\r\n"
        f"DTEND:{midnight_end.strftime('%Y%m%dT%H%M%SZ')}\r\n"
        "SUMMARY:零点结束事件\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    ).encode("utf-8")

    # Add UTF-8 BOM to ensure BOM stripping works
    events = cs.parse_events_for_date(b"\xef\xbb\xbf" + ics, "src1", "测试日历", target)
    titles = [e["title"] for e in events]

    assert "UTC会议打卡" in titles, titles
    assert "全天阅读打卡" in titles, titles
    assert "每日背单词" in titles, titles
    assert "昨日全天事件" not in titles, titles
    assert "明日事件" not in titles, titles
    assert "已取消事件" not in titles, titles
    assert "零点结束事件" not in titles, titles

    timed = next(e for e in events if e["title"] == "UTC会议打卡")
    assert timed["time_label"] == "10:00-10:45", timed["time_label"]
    allday = next(e for e in events if e["title"] == "全天阅读打卡")
    assert allday["time_label"] == "全天", allday["time_label"]
    assert events.index(allday) < events.index(timed)


def test_state_and_gui_smoke() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        ics_path = os.path.join(tmp, "sample.ics")
        state_path = os.path.join(tmp, "state.json")
        cs.ensure_demo_ics(ics_path, target_date=date.today())

        state = cs.load_state(state_path)
        state["sources"] = [
            {"id": "s1", "name": "临时测试", "location": ics_path, "enabled": True}
        ]
        cs.add_custom_task(state, "晚上跑步", is_daily=True, state_path=state_path)
        cs.add_custom_task(state, "取快递", is_daily=False, state_path=state_path)
        # Ensure non-daily task from yesterday does NOT appear today
        state["custom_tasks"].append(
            {
                "id": "oldtask",
                "title": "昨天的临时任务",
                "is_daily": False,
                "created_date": (date.today() - timedelta(days=1)).isoformat(),
            }
        )
        cs.save_state(state, state_path)

        # Reload state and verify sync + toggle persistence
        reloaded = cs.load_state(state_path)
        items, errors = cs.sync_today_items(reloaded, base_dir=tmp)
        assert not errors, errors
        titles = [i["title"] for i in items]
        assert "每日复盘与饮水打卡" in titles
        assert "晚上跑步" in titles
        assert "取快递" in titles
        assert "昨天的临时任务" not in titles

        first_key = items[0]["key"]
        checked, ts = cs.toggle_checkin(reloaded, date.today().isoformat(), first_key, state_path)
        assert checked and ts

        reloaded2 = cs.load_state(state_path)
        items2, _ = cs.sync_today_items(reloaded2, base_dir=tmp)
        assert next(i for i in items2 if i["key"] == first_key)["checked"] is True
        assert items2[-1]["key"] == first_key

        # Headless GUI smoke test: sync -> toggle -> collapse -> expand -> destroy
        gui = widget_app.CheckinWidgetApp(
            state_path=state_path,
            base_dir=tmp,
            headless_test=True,
        )
        gui.sync_now(background=False)
        assert len(gui.items) == len(items2)
        gui.toggle_item(first_key)
        assert next(i for i in gui.items if i["key"] == first_key)["checked"] is False
        assert gui.items[0]["key"] == first_key
        gui.set_collapsed(True)
        assert gui.collapsed is True
        gui.set_collapsed(False)
        assert gui.collapsed is False

        # Test direct .ics import button handler (new file + duplicate dedupe)
        extra_ics_path = os.path.join(tmp, "extra_import.ics")
        today_s = date.today().strftime("%Y%m%d")
        with open(extra_ics_path, "w", encoding="utf-8", newline="") as f:
            f.write(
                "BEGIN:VCALENDAR\r\n"
                "VERSION:2.0\r\n"
                "PRODID:-//Test//Import//EN\r\n"
                "BEGIN:VEVENT\r\n"
                "UID:imported-event-1\r\n"
                f"DTSTART;VALUE=DATE:{today_s}\r\n"
                "SUMMARY:导入日历测试事项\r\n"
                "END:VEVENT\r\n"
                "END:VCALENDAR\r\n"
            )
        sources_before = len(gui.state["sources"])
        assert gui.import_ics_files([extra_ics_path]) == 1
        assert len(gui.state["sources"]) == sources_before + 1
        assert "导入日历测试事项" in [i["title"] for i in gui.items]
        # Re-importing the same file should not duplicate the source entry
        assert gui.import_ics_files([extra_ics_path]) == 1
        assert len(gui.state["sources"]) == sources_before + 1

        # Test date navigation (◀ / 今天 / ▶)
        gui.change_date(1)
        assert gui.current_date == date.today() + timedelta(days=1)
        tmr_titles = [i["title"] for i in gui.items]
        assert "晚上跑步" in tmr_titles  # daily habit persists tomorrow
        assert "取快递" not in tmr_titles  # single-day task from today excluded tomorrow
        gui.go_today()
        assert gui.current_date == date.today()
        assert "取快递" in [i["title"] for i in gui.items]

        # Test window resizing clamp and persistence
        clamped = gui.resize_expanded(100, 100)
        assert clamped == (gui.min_w, gui.min_h), clamped
        resized = gui.resize_expanded(520, 680)
        assert resized == (520, 680), resized
        assert gui.set_sync_interval(0) == 0
        gui.quit_app()

        gui_reloaded = widget_app.CheckinWidgetApp(
            state_path=state_path,
            base_dir=tmp,
            headless_test=True,
        )
        assert (gui_reloaded.exp_w, gui_reloaded.exp_h) == (520, 680)
        assert gui_reloaded.sync_interval_min == 0
        assert gui_reloaded.set_sync_interval(30) == 30
        assert cs.load_state(state_path)["ui"]["sync_interval_min"] == 30

        # Ensure SourcesDialog renders 刷新频率 buttons within dialog bounds (never clipped)
        gui_reloaded.open_sources_dialog()
        dlg = gui_reloaded._sources_dialog
        assert dlg is not None
        dlg.update_idletasks()
        manual_btn = dlg._interval_btns[0]
        btn_bottom = manual_btn.winfo_rooty() - dlg.winfo_rooty() + manual_btn.winfo_height()
        dlg_h = dlg.winfo_height()
        assert btn_bottom <= dlg_h, f"刷新频率 row clipped: {btn_bottom} > {dlg_h}"
        dlg._close()

        # Double-clicking "日程打卡" title hides to system tray
        assert gui_reloaded._visible is True
        gui_reloaded._on_title_double_click(None)
        assert gui_reloaded._visible is False
        gui_reloaded.show_from_tray()
        assert gui_reloaded._visible is True

        gui_reloaded.quit_app()


def test_autostart_helper() -> None:
    test_reg = "ICSCheckinWidget_TestTmp"
    with tempfile.TemporaryDirectory() as tmp:
        fake_lnk = os.path.join(tmp, "legacy.lnk")
        with open(fake_lnk, "w", encoding="utf-8") as f:
            f.write("lnk")
        assert cs.is_autostart_enabled(reg_name=test_reg, legacy_lnk=fake_lnk) is True
        try:
            assert (
                cs.set_autostart(
                    True,
                    command='"C:\\test\\app.exe"',
                    reg_name=test_reg,
                    legacy_lnk=fake_lnk,
                )
                is True
            )
            assert not os.path.exists(fake_lnk)
            assert cs.is_autostart_enabled(reg_name=test_reg, legacy_lnk=fake_lnk) is True
            assert cs.set_autostart(False, reg_name=test_reg, legacy_lnk=fake_lnk) is False
            assert cs.is_autostart_enabled(reg_name=test_reg, legacy_lnk=fake_lnk) is False
        finally:
            cs.set_autostart(False, reg_name=test_reg, legacy_lnk=fake_lnk)


def test_offline_3day_cache() -> None:
    today = date.today()
    with tempfile.TemporaryDirectory() as tmp:
        ics_path = os.path.join(tmp, "feed.ics")
        cache_path = os.path.join(tmp, "ics_cache.json")
        blocks = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//Cache//EN",
            "BEGIN:VEVENT",
            "UID:daily-cache-habit",
            f"DTSTART;VALUE=DATE:{(today - timedelta(days=1)).strftime('%Y%m%d')}",
            "RRULE:FREQ=DAILY",
            "SUMMARY:每日缓存打卡",
            "END:VEVENT",
        ]
        for offset in range(4):
            d = (today + timedelta(days=offset)).strftime("%Y%m%d")
            blocks += [
                "BEGIN:VEVENT",
                f"UID:evt-d{offset}",
                f"DTSTART;VALUE=DATE:{d}",
                f"SUMMARY:第{offset}天日程",
                "END:VEVENT",
            ]
        blocks.append("END:VCALENDAR")
        with open(ics_path, "w", encoding="utf-8", newline="") as f:
            f.write("\r\n".join(blocks) + "\r\n")

        state = {
            "sources": [{"id": "c1", "name": "在线日历", "location": ics_path, "enabled": True}],
            "custom_tasks": [{"id": "t1", "title": "本地习惯", "is_daily": True, "created_date": today.isoformat()}],
            "checkins": {},
            "ui": {},
        }

        # 1. Online sync caches today..today+3
        items0, errs0, meta0 = cs.sync_items_with_meta(
            state, target_date=today, base_dir=tmp, cache_path=cache_path, force_refresh=True
        )
        assert not errs0, errs0
        assert meta0["from_cache"] is False and meta0["offline_fallback"] is False
        assert "第0天日程" in [i["title"] for i in items0]
        assert os.path.isfile(cache_path)

        # 2. Simulate complete offline / unreachable source by deleting the .ics file
        os.remove(ics_path)

        # 3. Switching across today+1..today+3 reads directly from cache (no error, tuple sort safe)
        for offset in (1, 2, 3):
            target = today + timedelta(days=offset)
            items_d, errs_d, meta_d = cs.sync_items_with_meta(
                state, target_date=target, base_dir=tmp, cache_path=cache_path, force_refresh=False
            )
            assert not errs_d, errs_d
            assert meta_d["from_cache"] is True
            titles = [i["title"] for i in items_d]
            assert f"第{offset}天日程" in titles, titles
            assert "每日缓存打卡" in titles, titles
            assert "本地习惯" in titles, titles

        # 4. Forced refresh while offline gracefully falls back to cache
        items_fb, errs_fb, meta_fb = cs.sync_items_with_meta(
            state,
            target_date=today + timedelta(days=2),
            base_dir=tmp,
            cache_path=cache_path,
            force_refresh=True,
        )
        assert not errs_fb, errs_fb
        assert meta_fb["offline_fallback"] is True
        assert "第2天日程" in [i["title"] for i in items_fb]


if __name__ == "__main__":
    test_normalize_url()
    test_parse_events_for_date()
    test_state_and_gui_smoke()
    test_autostart_helper()
    test_offline_3day_cache()
    print("ALL TESTS PASSED")
