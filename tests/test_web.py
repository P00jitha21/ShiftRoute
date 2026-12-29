import pytest
from fastapi.testclient import TestClient

from backend.api.main import app
from backend.settings import ROOT


@pytest.mark.skipif(not (ROOT / "web_dist").exists(), reason="React app not built")
def test_react_app_is_served():
    assert TestClient(app).get("/app/").status_code == 200