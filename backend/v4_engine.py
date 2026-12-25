import os
"""V4 calculation code extracted from the frozen Jupyter notebook (unmodified formulas)."""
import io, re, warnings, calendar
from pathlib import Path
from datetime import date, timedelta
import numpy as np, pandas as pd, requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from bs4 import BeautifulSoup
from scipy.optimize import brentq
from scipy.stats import norm
plt.rcParams.update({'font.family':'DejaVu Sans','axes.unicode_minus':False,'figure.dpi':110})
ROOT=Path(os.environ.get('TAIFEX_DATA_DIR',str(Path(__file__).resolve().parent/'taifex_data'))); ROOT.mkdir(parents=True,exist_ok=True)

# ============================================================
# Supabase persistent cache - V4
# ============================================================
import logging

try:
    from cloud_cache import download_cache, upload_cache
    CLOUD_CACHE_AVAILABLE = True
except ImportError as exc:
    CLOUD_CACHE_AVAILABLE = False
    logging.warning("Cloud cache module unavailable: %s", exc)


def restore_cloud_cache(path, force=False):
    """Restore a CSV from Supabase when local cache is absent."""
    path = Path(path)

    if force or path.exists() or not CLOUD_CACHE_AVAILABLE:
        return False

    try:
        return download_cache(path)
    except Exception:
        logging.exception("Supabase cache download failed: %s", path.name)
