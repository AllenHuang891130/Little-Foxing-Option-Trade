"""Pass directories containing real OpenAPI JSON captures as arguments."""
import os
for key in ("SUPABASE_URL", "SUPABASE_SECRET_KEY"):
    os.environ.pop(key, None)
import requests
def offline(*args, **kwargs):
    raise AssertionError("Unexpected network access")
requests.Session.request = offline
import sys
import tempfile
from pathlib import Path
import pandas as pd
from sync_snapshot import REPORTS, engine, run, market, report_date

captures = []
for folder in sys.argv[1:]:
    frames = {k: pd.read_json(Path(folder) / (v + ".json"), dtype=False) for k, v in REPORTS.items()}
    captures.append(frames)
    with tempfile.TemporaryDirectory() as output:
        engine.ROOT = Path(output)
        run(frames.get, engine.ROOT)
        day = report_date(frames["opt"])
        assert len(engine.get_institutional_history(day)) == 6
        for session in ("day", "night"):
            data = engine.load_market_session(day, session)
            assert data.date.dt.strftime("%Y%m%d").eq(day).all()
            if session == "night":
                traded = data["last"].gt(0)
                assert traded.any() and data.price[traded].eq(data["last"][traded]).all()
            print(session, data.IV.count())
if len(captures) < 2:
    raise ValueError("Supply two different capture days")
try:
    market(captures[0]["opt"], captures[1]["fut"], "day")
except ValueError as exc:
    assert "dates disagree" in str(exc)
else:
    raise AssertionError("Mixed dates accepted")
print("Mixed dates rejected")
if report_date(captures[0]["opt"]) == "20261224" and report_date(captures[1]["opt"]) == "20261231":
    from fastapi.testclient import TestClient
    import server
    with tempfile.TemporaryDirectory() as output:
        engine.ROOT = Path(output)
        for frames in captures:
            run(frames.get, engine.ROOT)
        client = TestClient(server.app)
        assert client.get("/health").status_code == 200
        for mode in ["single", "compare", "daynight"]:
            payload = dict(mode=mode, date1="2026-12-24", date2="2026-12-31", expiry="202701")
            for route in ["/expiries", "/analyze"]:
                response = client.post(route, json=payload)
                print(route, mode, response.status_code, list(response.json()))
                assert response.status_code == 200, response.text[:300]
                if route == "/analyze":
                    assert response.json()["image"].startswith("data:image/png;base64,iVBOR")
        import sync_snapshot
        os.environ["LF_SNAPSHOT_TRIAL"] = "1"
        calls = []
        def captured(kind):
            calls.append(kind)
            return captures[1][kind]
        sync_snapshot.download = captured
        for days in (20, 90):
            calls.clear()
            series, errors = engine.institution_series("20261231", calendar_days=days)
            assert calls == ["inst"] and errors and series.date.nunique() == 2
            assert series[["Delta_OI","Delta_OI_Value"]].isna().all().all()
            print("Partial lookback", days, "missing weekdays", len(errors))
