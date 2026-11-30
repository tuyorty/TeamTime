"""Экспорт часов командировки без вымышленных интервалов."""

from datetime import date

import pytest

from teamtime.schemas import DayCellOut, WeekOut
from teamtime.services import export

DAY = date(2026, 11, 8)


@pytest.mark.parametrize("has_daily", [False, True])
def test_trip_export_keeps_daily_arrival_but_uses_fixed_credit(has_daily: bool) -> None:
    fact = (
        {
            "start": 36000,
            "end": 46800,
            "intervals": [[36000, 46800]],
            "worked_sec": 10800,
            "efficiency": 80,
            "result_sec": 8640,
            "tasks": [],
            "edited": False,
            "sent_at": None,
            "source": "telegram",
        }
        if has_daily
        else None
    )
    cell = DayCellOut.model_validate(
        {
            "date": DAY,
            "state": "absence",
            "status": "business_trip",
            "status_label": "Командировка",
            "status_note": None,
            "plan": None,
            "fact": fact,
            "worked_sec": 28800,
            "result_sec": 28800,
            "late_sec": None,
            "early_leave_sec": None,
            "undertime_sec": None,
            "no_plan": False,
            "flags": ["business_trip_credited"],
            "source": {},
        }
    )
    exported = export.day_rows("Тест", "", [cell])[0]
    assert exported[5:8] == ([36000, 46800, "10:00–13:00"] if has_daily else [None, None, ""])
    assert exported[8:13] == [28800, 100, 28800, None, "Командировка"]

    week = WeekOut.model_validate(
        {
            "iso_year": 2026,
            "iso_week": 45,
            "label": "45 неделя",
            "week_start": date(2026, 11, 2),
            "days": [DAY],
            "rows": [
                {
                    "employee": {
                        "id": 1,
                        "full_name": "Вымышленный",
                        "short_name": "Тест",
                        "position": "",
                        "color": "",
                        "is_active": True,
                    },
                    "cells": [cell],
                    "totals": {"worked_sec": 28800, "result_sec": 28800},
                    "plan": None,
                }
            ],
            "day_totals": [],
            "totals": {},
            "today": DAY,
        }
    )
    _, rows = export.week_grid_rows(week)
    assert rows[0][2:8] == [
        "Командировка",
        36000 if has_daily else None,
        46800 if has_daily else None,
        28800,
        100,
        28800,
    ]
