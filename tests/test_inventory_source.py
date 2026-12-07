import json
import shutil
import subprocess
import sys
import time

import pytest

from collector.inventory_source import InventoryDocument, InventorySource, decode_document
from collector.snapshot import SnapshotError


def source_rows():
    return {
        "users": [{"extension": "101", "name": "Reception"},
                  {"extension": "102", "name": ""}, {"extension": "103", "name": "Virtual"}],
        "devices": [{"id": "51", "tech": "pjsip", "user": "101", "devicetype": "fixed",
                     "dial": "PJSIP/phone-a"},
                    {"id": "52", "tech": "pjsip", "user": "101", "devicetype": "fixed",
                     "dial": "PJSIP/phone-b"},
                    {"id": "53", "tech": "sip", "user": "102", "devicetype": "fixed",
                     "dial": "SIP/old-device"}],
        "trunks": [{"trunkid": "7", "name": "Provider", "tech": "pjsip", "channelid": "",
                    "disabled": "off"},
                   {"trunkid": "8", "name": "Old peer", "tech": "iax", "channelid": "peer-a",
                    "disabled": "on"}],
        "pjsip": [{"id": "7", "keyword": "trunk_name", "data": "provider-a"},
                  {"id": "7", "keyword": "registration", "data": "none"}],
        "iax": [],
    }


def export_fixture(rows, mode="normal"):
    executable = shutil.which("php")
    assert executable, "PHP 8.2+ is required; CI must install it"
    return subprocess.run([executable, "-d", "display_errors=0", "-d", "log_errors=0",
                           "tests/php/inventory_fixture.php", mode],
                          input=json.dumps(rows), text=True, capture_output=True, timeout=5)


def document():
    return {"schema_version": "1", "source": "freepbx", "complete": True,
            "observed_at": time.time(), "unmapped_devices": 0,
            "inventory": {"extensions": [], "trunks": []}}


def test_export_maps_users_devices_trunks_without_guessing_ids():
    result = export_fixture(source_rows())
    assert result.returncode == 0, result.stderr
    doc = decode_document(result.stdout.encode())
    assert len(doc.inventory.extensions) == 3
    assert doc.inventory.extensions[0].devices[0].endpoint == "phone-a"
    assert len(doc.inventory.extensions[0].devices) == 2
    assert doc.inventory.extensions[1].name == "102"
    assert doc.inventory.extensions[2].devices == []
    assert doc.unmapped_devices == 1
    assert doc.inventory.trunks[0].endpoint == "provider-a"
    assert doc.inventory.trunks[0].registration_required is False
    assert doc.inventory.trunks[1].disabled
    assert doc.inventory.trunks[1].registration_required is False


def test_pjsip_registration_and_iax_existence_never_require_secret_strings():
    values = source_rows()
    values["pjsip"][1]["data"] = "send"
    values["iax"] = [{"id": "tr-reg-8"}]
    values["users"][0]["secret"] = "do-not-export"
    result = export_fixture(values)
    assert result.returncode == 0
    doc = decode_document(result.stdout.encode())
    assert doc.inventory.trunks[0].registration_id == "provider-a"
    assert doc.inventory.trunks[0].registration_required is True
    assert doc.inventory.trunks[1].registration_required is True
    assert "do-not-export" not in result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["query_fail", "nontransactional", "missing_table", "bad_flag"])
def test_export_failure_is_not_a_successful_empty_inventory(mode):
    result = export_fixture(source_rows(), mode)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "private-db-error" not in result.stderr


def test_successful_empty_inventory_is_distinct_from_failure():
    result = export_fixture({key: [] for key in source_rows()})
    assert result.returncode == 0
    assert decode_document(result.stdout.encode()).inventory.extensions == []


@pytest.mark.parametrize("changes", [
    {"complete": False}, {"observed_at": 1}, {"observed_at": float("nan")},
    {"observed_at": time.time() + 1000}, {"source": "other"}, {"extra": "private"},
])
def test_document_rejects_incomplete_stale_future_or_unknown_fields(changes):
    values = {**document(), **changes}
    with pytest.raises(SnapshotError):
        decode_document(json.dumps(values).encode())


def test_source_does_not_reuse_last_inventory_after_failed_refresh(monkeypatch):
    source = InventorySource()
    values = iter([json.dumps(document()).encode(), b"private malformed result"])
    monkeypatch.setattr(source, "_export", lambda: next(values))
    assert source().extensions == []
    assert source.observed_at is not None
    with pytest.raises(SnapshotError):
        source()
    assert source.observed_at is None


def test_document_limits_and_error_redaction():
    for value in [b"x" * (1024 * 1024 + 1), b'{"password":"never-echo"}']:
        with pytest.raises(SnapshotError) as error:
            decode_document(value)
        assert "never-echo" not in str(error.value)


def test_fixture_document_is_versioned():
    assert InventoryDocument.model_validate(document()).schema_version == "1"


@pytest.mark.parametrize("program", [
    "import sys; sys.stderr.write('never-echo-secret'); sys.exit(1)",
    "import time; time.sleep(5)",
    "import sys; sys.stdout.write('x' * (1024 * 1024 + 2))",
])
def test_export_subprocess_failure_timeout_and_size_are_bounded(program, monkeypatch):
    source = InventorySource()
    monkeypatch.setattr(source, "_command", lambda: [sys.executable, "-c", program])
    monkeypatch.setattr("collector.inventory_source.TIMEOUT", .2)
    start = time.monotonic()
    with pytest.raises(SnapshotError) as error:
        source()
    assert "never-echo-secret" not in str(error.value)
    assert time.monotonic() - start < 3


def test_new_export_is_loaded_on_every_read_not_a_static_list(monkeypatch):
    source = InventorySource()
    first = document()
    second = document()
    first["inventory"]["extensions"] = [{"id": "101", "name": "Demo", "devices": []}]
    values = iter([json.dumps(first).encode(), json.dumps(second).encode()])
    monkeypatch.setattr(source, "_export", lambda: next(values))
    assert len(source().extensions) == 1
    assert source().extensions == []
