"""Exercise Single Day /expiries without any production cache access."""
import os
import sys
import tempfile
from pathlib import Path
from datetime import date
from fastapi.testclient import TestClient

day = date.fromisoformat(sys.argv[1])
with tempfile.TemporaryDirectory() as folder:
    for key in ("SUPABASE_URL", "SUPABASE_SECRET_KEY"):
        os.environ.pop(key, None)
    os.environ.update(TAIFEX_DATA_DIR=folder, LF_SNAPSHOT_TRIAL="1", LF_HISTORY_TRIAL="1")
    import server
    client = TestClient(server.app)
    payload = dict(mode="single", date1=day.isoformat(), expiry=day.strftime("%Y%m"), range_pct=6, force=False)
    response = client.post("/expiries", json=payload)
    print(day, response.status_code, response.text[:350], flush=True)
    files = list(Path(folder).glob("*.csv"))
    if response.status_code != 200:
        assert not files
        raise SystemExit("Download failed. No CSV written.")
    assert response.json()["expiries"] and response.json()["rows"] > 0
    assert len(files) == 1 and files[0].name.startswith(day.strftime("TXO_MTX_%Y%m%d_DAY_"))
    import requests
    def offline(*args, **kwargs):
        raise AssertionError("Cache hit attempted another request")
    requests.Session.request = offline
    again = client.post("/expiries", json=payload)
    assert again.status_code == 200 and again.json() == response.json()
    print("Cache hit without network", files[0].name)
