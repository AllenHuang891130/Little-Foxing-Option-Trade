"""Exercise concurrent Load Dates with live TAIFEX data and isolated caches."""
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from unittest.mock import patch
from fastapi.testclient import TestClient

with tempfile.TemporaryDirectory() as root:
    for key in ("SUPABASE_SECRET_KEY", "SUPABASE_URL"):
        os.environ.pop(key, None)
    os.environ.update(TAIFEX_DATA_DIR=root, LF_HISTORY_TRIAL="1", LF_SNAPSHOT_TRIAL="1")
    import server
    import sync_snapshot as sync
    day = date.fromisoformat(sys.argv[1]).isoformat()
    def load(mode):
        with TestClient(server.app) as c:
            result = c.post("/expiries", json=dict(mode=mode, date1=day, date2=day))
            print(mode, result.status_code, result.text[:180], flush=True)
            assert result.status_code == 200 and result.json()["expiries"]
            return result.json()
    with patch.object(sync, "download", wraps=sync.download) as spy:
        with ThreadPoolExecutor(3) as pool:
            a, b, both = pool.map(load, ["single", "single", "daynight"])
        assert a == b and set(both["expiries"]) <= set(a["expiries"])
        calls = [c.args[0] for c in spy.call_args_list]
        print("Live calls", calls)
        assert calls == ["opt", "fut"]
