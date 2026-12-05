import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from invoiceguard.seed import seed_users, seed_vendors  # noqa: E402
from invoiceguard.services import build_services  # noqa: E402
from invoiceguard.settings import Settings  # noqa: E402


def make_settings(tmp_path: Path) -> Settings:
    return Settings(db_path=str(tmp_path / "ig.db"), checkpoint_path=str(tmp_path / "cp.db"),
                    policy_path=str(ROOT / "config" / "policy.yaml"), anthropic_api_key=None,
                    account_pepper="test-pepper", audit_key="test-audit", token_key="test-token",
                    ingest_secret="test-ingest")


@pytest.fixture()
def svc(tmp_path):
    s = build_services(make_settings(tmp_path))
    seed_vendors(s, str(ROOT / "data" / "seed_vendors.json"))
    seed_users(s, "pw")
    return s


def load_scenario(name_prefix: str) -> dict:
    f = next((ROOT / "data" / "scenarios").glob(f"{name_prefix}*.json"))
    return json.loads(f.read_text(encoding="utf-8"))
