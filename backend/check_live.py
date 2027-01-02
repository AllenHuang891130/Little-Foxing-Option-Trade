"""Run against the official daily reports in a new directory without cloud credentials."""
import os
import tempfile
from pathlib import Path
from fastapi.testclient import TestClient

with tempfile.TemporaryDirectory() as folder:
    for name in ("SUPABASE_URL", "SUPABASE_SECRET_KEY"):
        os.environ.pop(name, None)
    os.environ.update(TAIFEX_DATA_DIR=folder, LF_SNAPSHOT_TRIAL="1")
    import server
    import sync_snapshot as sync
    client = TestClient(server.app)
    import sys
    day = sys.argv[1]
    payload = dict(date1=day, date2=day, mode="daynight")
    def post(route, params):
        result = client.post(route, json=params)
        print(route, result.status_code, result.text[:100], flush=True)
        assert result.status_code == 200, result.text[:300]
        return result.json()
    result = post("/expiries", payload)
    expiry = next(x for x in result["expiries"] if len(x)==6)
    post("/analyze", dict(payload, expiry=expiry))
    gamma = dict(date1=day, date2=day, session="daynight", expiry=expiry)
    post("/gamma/expiries", gamma)
    groups = post("/gamma/analyze", gamma)["gamma_groups"]
    print("gamma", [list(g["sessions"]) for g in groups])
    assert all(len(g["sessions"]) == 2 for g in groups) and groups
    assert len(sync.engine.get_institutional_history(day)) == 6
    before = set(Path(folder).glob("*.csv"))
    wrong = client.post("/expiries", json=dict(mode="single",date1="2025-12-31",force=True))
    print(wrong.status_code, wrong.text[:160])
    assert wrong.status_code == 422 and "Missing 20251231" in wrong.text
    assert set(Path(folder).glob("*.csv")) == before
