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


def test_iax_peer_with_username_matches_configured_peer():
    values = rows()
    values["IAXpeers"][0]["ObjectName"] = "peer-a/private-user"
    assert normalize(inventory(), values).data.trunks[0].availability == "available"


def test_static_contact_without_endpoint_matches_explicit_aor():
    values = rows()
    values["PJSIPShowEndpoints"][0]["Aor"] = "different-aor"
    values["PJSIPShowContacts"] = [{"ObjectName": "different-aor@@" + "a" * 32,
                                   "Endpoint": "", "Uri": "sip:static@example.invalid",
                                   "Status": "Reachable"}]
    assert normalize(inventory(), values).data.extensions[0].availability == "available"


@pytest.mark.parametrize("aors, contact_id, owner, expected", [
    ("different-aor", "different-aor@@" + "a" * 32, "", "available"),
    ("one, different-aor", "different-aor@@" + "a" * 32, "", "available"),
    ("different-aor-suffix", "different-aor@@" + "a" * 32, "", "unknown"),
    ("different-aor", "different-aor@@invalid", "", "unknown"),
    ("different-aor", "different-aor@@" + "a" * 32, "other-endpoint", "unknown"),
    ("", "different-aor@@" + "a" * 32, "", "unknown"),
])
def test_static_contact_requires_exact_aor_and_no_other_explicit_owner(
        aors, contact_id, owner, expected):
    values = rows()
    values["PJSIPShowEndpoints"][0]["Aor"] = aors
    values["PJSIPShowContacts"] = [{"ObjectName": contact_id, "Endpoint": owner,
                                   "Uri": "sip:static@example.invalid", "Status": "Reachable"}]
    assert normalize(inventory(), values).data.extensions[0].availability == expected


@pytest.mark.parametrize("status, expected", [
    ("Unreachable", "unavailable"), ("NonQualified", "unknown"), ("Unknown", "unknown"),
])
def test_static_contact_mapping_preserves_unknown_and_unreachable(status, expected):
    values = rows()
    values["PJSIPShowEndpoints"][0]["Aor"] = "different-aor"
    values["PJSIPShowContacts"] = [{"ObjectName": "different-aor@@" + "a" * 32,
                                   "Uri": "sip:static@example.invalid", "Status": status}]
    assert normalize(inventory(), values).data.extensions[0].availability == expected


def test_iax_canonical_name_collision_rejects_snapshot():
    values = rows()
    values["IAXpeers"] += [{"ObjectName": "peer-a/other-user", "Status": "UNREACHABLE"}]
    with pytest.raises(SnapshotError, match="invalid_list_identity"):
        normalize(inventory(), values)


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
