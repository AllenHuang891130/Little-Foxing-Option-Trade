"""No live requests. Reproduce a denied form and check cooldown."""
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
import requests
from fastapi.testclient import TestClient

with tempfile.TemporaryDirectory() as root:
    for key in ("SUPABASE_URL", "SUPABASE_SECRET_KEY"):
        os.environ.pop(key, None)
    os.environ.update(TAIFEX_DATA_DIR=root, LF_SNAPSHOT_TRIAL="1", LF_HISTORY_TRIAL="1")
    import server
    with TestClient(server.app) as client:
        denied = requests.Response()
        denied.status_code = 403
        with patch.object(requests.Session, "request", return_value=denied) as http:
            for force in (False, True):
                result = client.post("/expiries", json=dict(mode="single", date1="2026-10-16", force=force))
                print(result.status_code, result.text[:200])
                assert result.status_code == 422 and "403" in result.text
            assert http.call_count == 1
            assert not list(Path(root).glob("*.csv"))
