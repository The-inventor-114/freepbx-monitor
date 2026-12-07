import json
import os

import pytest

from collector.diagnose import load_credentials, load_inventory, main
from collector.snapshot import SnapshotError
from tests.test_ami_monitor import FakeClient


def manager_config(tmp_path):
    path = tmp_path / "manager.conf"
    path.write_text("[pbx_monitor]\nsecret = synthetic-private-secret\n", encoding="utf-8")
    path.chmod(0o640)
    return path


def test_one_shot_diagnostic_outputs_only_counters(tmp_path, monkeypatch, capsys):
    path = manager_config(tmp_path)
    client = FakeClient()
    monkeypatch.setattr("collector.diagnose.AMIClient.connect", lambda user, secret: client)
    assert main(["--manager-config", str(path)]) == 0
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["status"] == "snapshot_ok"
    assert result["list_items"]["PJSIPShowEndpoints"] == 2
    assert "phone-a" not in output
    assert "synthetic-private-secret" not in output
    assert client.closed


def test_configuration_errors_do_not_echo_input(tmp_path, capsys):
    path = manager_config(tmp_path)
    path.write_text("private-content-that-must-not-be-echoed", encoding="utf-8")
    assert main(["--manager-config", str(path)]) == 1
    assert "private-content-that-must-not-be-echoed" not in capsys.readouterr().out


def test_invalid_inventory_is_rejected_before_connection(tmp_path, monkeypatch, capsys):
    path = tmp_path / "inventory.local.json"
    path.write_text('{"secret":"never-echo"}', encoding="utf-8")
    monkeypatch.setattr("collector.diagnose.AMIClient.connect",
                        lambda *args: pytest.fail("must not connect"))
    assert main(["--inventory", str(path)]) == 1
    assert "never-echo" not in capsys.readouterr().out
    with pytest.raises(SnapshotError, match="inventory_invalid"):
        load_inventory(path)


def test_example_is_synthetic_valid_inventory():
    assert len(load_inventory("examples/ami-inventory.example.json").extensions) == 1


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions only")
def test_world_readable_or_group_writable_manager_config_is_rejected(tmp_path):
    path = manager_config(tmp_path)
    for mode in (0o644, 0o660):
        path.chmod(mode)
        with pytest.raises(SnapshotError, match="manager_config_permissions"):
            load_credentials(path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX FIFO and no-follow semantics only")
def test_symlink_and_fifo_are_rejected_without_blocking(tmp_path):
    path = manager_config(tmp_path)
    link = tmp_path / "linked.conf"
    link.symlink_to(path)
    with pytest.raises(OSError):
        load_credentials(link)
    fifo = tmp_path / "pipe.conf"
    os.mkfifo(fifo)
    with pytest.raises(SnapshotError, match="manager_config_not_regular"):
        load_credentials(fifo)
