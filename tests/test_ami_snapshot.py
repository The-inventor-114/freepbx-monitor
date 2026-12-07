import pytest

from collector.snapshot import Inventory, SnapshotError, normalize


def inventory():
    return Inventory.model_validate({"extensions": [
        {"id": "101", "name": "Demo", "devices": [
            {"technology": "PJSIP", "endpoint": "phone-a"}]},
    ], "trunks": [
        {"id": "trunk-a", "name": "Static", "technology": "IAX2", "endpoint": "peer-a",
         "disabled": False, "registration_required": False},
        {"id": "trunk-b", "name": "Disabled", "technology": "PJSIP", "endpoint": "off",
         "disabled": True},
    ]})


def rows():
    return {
        "PJSIPShowEndpoints": [{"ObjectName": "phone-a", "DeviceState": "Not in use"},
                               {"ObjectName": "unclassified"}],
        "PJSIPShowContacts": [{"Endpoint": "phone-a", "Uri": "sip:a@example.invalid",
                               "Status": "Unreachable"},
                              {"Endpoint": "phone-a", "Uri": "sip:b@example.invalid",
                               "Status": "Reachable"}],
        "ExtensionStateList": [{"Exten": "101", "Context": "ext-local", "Status": "9"},
                               {"Exten": "101", "Context": "other-context", "Status": "0"}],
        "IAXpeers": [{"ObjectName": "peer-a", "Status": "OK (1 ms)"}],
        "PJSIPShowRegistrationsOutbound": [], "IAXregistry": [],
        "CoreShowChannels": [{"Uniqueid": "one"}, {"Uniqueid": "two"}],
        "QueueStatus": [{"Event": "QueueParams", "Queue": "empty", "Calls": "0"}],
        "QueueSummary": [{"Queue": "empty", "Available": "0", "Callers": "0"}],
    }


def test_multiple_contacts_hint_context_ip_trunk_disabled_and_empty_queue():
    result = normalize(inventory(), rows())
    extension = result.data.extensions[0]
    assert extension.availability == "available"
    assert extension.occupancy == "ringing"
    assert extension.occupancy_flags == ["busy", "ringing"]
    assert result.data.trunks[0].registration == "not_required"
    assert result.data.trunks[0].availability == "available"
    assert result.data.trunks[1].disabled
    assert result.data.trunks[1].availability == "unknown"
    assert result.data.queues[0].members == 0
    assert result.data.channels == 2
    assert result.unclassified_endpoints == ["unclassified"]


def test_no_qualify_or_missing_runtime_endpoint_does_not_mean_available():
    values = rows()
    values["PJSIPShowContacts"] = [{"Endpoint": "phone-a", "Status": "NonQualified"}]
    assert normalize(inventory(), values).data.extensions[0].availability == "unknown"
    values["PJSIPShowEndpoints"] = []
    values["PJSIPShowContacts"] = []
    assert normalize(inventory(), values).data.extensions[0].availability == "unknown"


def test_not_registered_is_not_inferred_as_not_required():
    config = inventory()
    config.trunks[0].registration_required = True
    assert normalize(config, rows()).data.trunks[0].registration == "unknown"


def test_paused_and_unavailable_queue_members_count_towards_total():
    values = rows()
    values["QueueStatus"] += [
        {"Event": "QueueMember", "Queue": "empty", "Location": "PJSIP/a", "Paused": "1"},
        {"Event": "QueueMember", "Queue": "empty", "Location": "PJSIP/b", "Status": "5"},
    ]
    queue = normalize(inventory(), values).data.queues[0]
    assert queue.members == 2
    assert queue.available == 0


def test_missing_list_or_bad_queue_count_is_not_published_as_zero():
    values = rows()
    del values["IAXpeers"]
    with pytest.raises(SnapshotError):
        normalize(inventory(), values)
    values = rows()
    values["QueueSummary"][0]["Callers"] = "not-a-number"
    with pytest.raises(SnapshotError):
        normalize(inventory(), values)


def test_registry_refresh_removes_only_explicitly_removed_configured_number():
    config = inventory()
    assert len(normalize(config, rows()).data.extensions) == 1
    config.extensions = []
    assert normalize(config, rows()).data.extensions == []
