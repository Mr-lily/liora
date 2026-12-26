"""Check that the source publishing gate fails on synthetic mistakes without printing values."""
from pathlib import Path
import runpy
import pytest

GATE = runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts" / "public_audit.py"))

@pytest.mark.parametrize("name,mode", [
    (".env", "100644"), ("server/data/room.sqlite","100644"),
    ("client/signing.p12","100644"), ("server/app/vendor/copied.py","100644"),
    ("server/app/linked.py","120000"), ("server/unrelated.zip","100644"),
    ("projects/other/source.py","100644"), ("../outside/code.py","100644"),
])
def test_non_source_and_external_paths_are_refused_before_reading(name, mode):
    assert GATE["path_error"](name, mode)

def test_public_env_has_no_baked_in_secret():
    assert GATE["inspect"]("server/.env.example", "JWT_SECRET=not-a-real-secret", []) == {(1,"filled-secret-in-env-example")}
    assert not GATE["inspect"]("server/.env.example", "JWT_SECRET= # generated at initialization", [])

def test_private_marker_returns_only_reason_and_location():
    assert GATE["inspect"]("README.md", "A private synthetic label", ["synthetic label"]) == {(1,"private-dictionary-match")}

def test_unreviewed_network_destination_is_not_audited_as_clean():
    unusual_host = ".".join(["unreviewed", "deployment", "xyz"])
    assert GATE["inspect"]("server/app/net.py", "https://" + unusual_host + "/", []) == {(1,"external-destination")}
    assert not GATE["inspect"]("docs/SELF_HOST.md", "http://127.0.0.1:8000/ and https://provider.example.invalid", [])
