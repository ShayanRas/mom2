# tests/test_submitter_live.py
import os
import random
import pytest
from leadsubmitter.config import load_config
from leadsubmitter.submitter import PatchrightSubmitter
from leadsubmitter.models import Outcome

pytestmark = pytest.mark.live

def test_live_submit_lands_a_canary(tmp_path):
    """Run explicitly:  pytest -m live tests/test_submitter_live.py
    Requires config.toml and a valid LS_LIVE_EMAIL you can watch land in the dashboard."""
    cfg = load_config("config.toml")
    email = os.environ["LS_LIVE_EMAIL"]            # a real, plain address you control
    sub = PatchrightSubmitter(cfg, random.Random())
    try:
        result = sub.submit_raw("Live Test", email)
    finally:
        sub.close()
    assert result.outcome == Outcome.FORM_ACCEPTED
    print("final_url:", result.final_url, "-> now verify it appears in the dashboard")
