# tests/test_metasource_live.py
"""Opt-in: hits the real Meta Graph API. Run manually:
    META_ACCESS_TOKEN=... LS_META_PAGE_ID=... python.exe -m pytest -m live tests/test_metasource_live.py -v
"""
import os
import pytest
from leadsubmitter.metasource import GraphClient

pytestmark = pytest.mark.live


@pytest.mark.skipif(not os.environ.get("META_ACCESS_TOKEN")
                    or not os.environ.get("LS_META_PAGE_ID"),
                    reason="META_ACCESS_TOKEN / LS_META_PAGE_ID not set")
def test_can_list_leadgen_forms_for_real():
    client = GraphClient(os.environ["META_ACCESS_TOKEN"])
    forms = list(client.paginate(f"{os.environ['LS_META_PAGE_ID']}/leadgen_forms",
                                 {"fields": "id,name,status"}))
    assert isinstance(forms, list)        # token + permissions work; forms may be empty
    for f in forms:
        assert "id" in f
