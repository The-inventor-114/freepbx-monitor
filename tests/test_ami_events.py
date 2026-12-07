import pytest

from collector.events import EventMirror, RestartRequired, ResyncRequired
from tests.test_ami_snapshot import inventory, rows


def mirror(versions=None):
    values = rows()
    starts = {action: 0 for action in values}
    stamps = {action: [0] * len(items) for action, items in values.items()}
    if versions:
        stamps.update(versions)
    return EventMirror(inventory(), values, stamps, starts, sequence=0)


def test_busy_ringing_hold_and_idle_update_existing_snapshot():
    state = mirror()
    for sequence, status, flags in [(1, "1", ["busy"]), (2, "9", ["busy", "ringing"]),
                                    (3, "17", ["busy", "held"]), (4, "0", [])]:
        assert state.apply([(sequence, {"Event": "ExtensionStatus", "Exten": "101",
                                       "Context": "ext-local", "Status": status})])
        assert state.result().data.extensions[0].occupancy_flags == flags
    assert state.result().data.extensions[0].occupancy == "idle"


def test_contact_changes_keep_other_contacts_and_removed_is_idempotent():
    state = mirror()
    event = {"Event": "ContactStatus", "EndpointName": "phone-a",
             "URI": "sip:b@example.invalid", "ContactStatus": "Removed"}
    state.apply([(1, event), (2, event)])
    assert state.result().data.extensions[0].availability == "unavailable"
    state.apply([(3, {**event, "URI": "sip:a@example.invalid", "ContactStatus": "Reachable"})])
    assert state.result().data.extensions[0].availability == "available"
    state.apply([(4, {**event, "URI": "sip:a@example.invalid", "ContactStatus": "Unqualified"})])
    assert state.result().data.extensions[0].availability == "unknown"


@pytest.mark.parametrize("final_status, expected", [
    ("Reachable", "available"), ("Unreachable", "unavailable"),
])
def test_contact_reregistration_is_unknown_until_qualify_result(final_status, expected):
    state = mirror()
    event = {"Event": "ContactStatus", "EndpointName": "phone-a",
             "URI": "sip:b@example.invalid", "ContactStatus": "Removed"}
    state.apply([(1, event)])
    assert state.result().data.extensions[0].availability == "unavailable"
    state.apply([(2, {**event, "ContactStatus": "NonQualified"})])
    assert state.result().data.extensions[0].availability == "unknown"
    assert state.result().data.channels == 2
    state.apply([(3, {**event, "ContactStatus": final_status})])
    assert state.result().data.extensions[0].availability == expected


@pytest.mark.parametrize("uri, expected", [
    ("sip:a@example.invalid", "available"), ("sip:b@example.invalid", "unknown"),
])
def test_nonqualified_replaces_only_its_contact_reachability(uri, expected):
    state = mirror()
    state.apply([(1, {"Event": "ContactStatus", "EndpointName": "phone-a",
                      "URI": uri, "ContactStatus": "NonQualified"})])
    assert state.result().data.extensions[0].availability == expected
    state.apply([(2, {"Event": "ContactStatus", "EndpointName": "phone-a",
                      "URI": uri, "ContactStatus": "Updated"})])
    assert state.result().data.extensions[0].availability == expected


def test_nonqualified_before_newer_contact_row_does_not_undo_reachability():
    state = mirror({"PJSIPShowContacts": [0, 1]})
    assert not state.apply([(1, {"Event": "ContactStatus", "EndpointName": "phone-a",
                                "URI": "sip:b@example.invalid",
                                "ContactStatus": "NonQualified"})])
    assert state.result().data.extensions[0].availability == "available"


def test_duplicate_channel_events_do_not_drift_counts():
    state = mirror()
    state.apply([(1, {"Event": "Newchannel", "Uniqueid": "three"}),
                 (2, {"Event": "Newchannel", "Uniqueid": "three"})])
    assert state.result().data.channels == 3
    state.apply([(3, {"Event": "Hangup", "Uniqueid": "three"}),
                 (4, {"Event": "Hangup", "Uniqueid": "three"}),
                 (5, {"Event": "Newchannel", "Uniqueid": "three"})])
    assert state.result().data.channels == 2


def test_event_before_newer_row_does_not_overwrite_snapshot():
    state = mirror({"ExtensionStateList": [1, 0]})
    assert not state.apply([(1, {"Event": "ExtensionStatus", "Exten": "101",
                                "Context": "ext-local", "Status": "0"})])
    assert state.result().data.extensions[0].occupancy_flags == ["busy", "ringing"]
    state.apply([(2, {"Event": "ExtensionStatus", "Exten": "101",
                      "Context": "ext-local", "Status": "0"})])
    assert state.result().data.extensions[0].occupancy == "idle"


def test_unrelated_hint_and_device_events_do_not_reclassify_numbers():
    state = mirror()
    assert not state.apply([(1, {"Event": "ExtensionStatus", "Exten": "101",
                                "Context": "other-context", "Status": "1"}),
                            (2, {"Event": "DeviceStateChange", "Device": "Custom:DND101",
                                 "State": "BUSY"})])
    assert len(state.result().data.extensions) == 1


@pytest.mark.parametrize("event", [
    {"Event": "Registry"}, {"Event": "Reload"}, {"Event": "QueueCallerJoin"},
    {"Event": "Newchannel"},
    {"Event": "ExtensionStatus", "Exten": "101", "Status": "1"},
    {"Event": "PeerStatus", "Peer": "IAX2/peer-a", "PeerStatus": "Registered"},
    {"Event": "ContactStatus", "EndpointName": "phone-a", "ContactStatus": "Reachable"},
    {"Event": "ContactStatus", "EndpointName": "phone-a", "URI": "sip:a@example.invalid",
     "ContactStatus": "not-a-status"},
    {"Event": "ExtensionStatus", "Exten": "101", "Context": "ext-local", "Status": "999"},
])
def test_ambiguous_or_malformed_events_invalidate_state(event):
    state = mirror()
    with pytest.raises(ResyncRequired):
        state.apply([(1, event)])
    with pytest.raises(ResyncRequired):
        state.result()


def test_sequence_gap_or_out_of_order_never_publishes_partial_update():
    for sequence in [0, 2]:
        state = mirror()
        with pytest.raises(ResyncRequired):
            state.apply([(sequence, {"Event": "Hangup", "Uniqueid": "one"})])
        with pytest.raises(ResyncRequired):
            state.result()


def test_restart_requires_new_connection():
    with pytest.raises(RestartRequired):
        mirror().apply([(1, {"Event": "Shutdown"})])
    with pytest.raises(ResyncRequired):
        mirror().apply([(1, {"Event": "FullyBooted"})])


def test_iax_reachability_updates_without_claiming_registration():
    state = mirror()
    state.apply([(1, {"Event": "PeerStatus", "Peer": "IAX2/peer-a",
                      "PeerStatus": "Unreachable"})])
    assert state.result().data.trunks[0].availability == "unavailable"
    assert state.result().data.trunks[0].registration == "not_required"


def test_new_object_during_its_list_requires_resync_when_absence_is_ambiguous():
    state = mirror()
    state.ends["CoreShowChannels"] = 1
    with pytest.raises(ResyncRequired, match="snapshot_absence_race"):
        state.apply([(1, {"Event": "Newchannel", "Uniqueid": "not-in-snapshot"})])


def test_iax_username_snapshot_and_peer_events_use_the_same_identity():
    values = rows()
    values["IAXpeers"][0]["ObjectName"] = "peer-a/private-user"
    stamps = {action: [0] * len(items) for action, items in values.items()}
    state = EventMirror(inventory(), values, stamps, {action: 0 for action in values}, sequence=0)
    assert state.result().data.trunks[0].availability == "available"
    state.apply([(1, {"Event": "PeerStatus", "Peer": "IAX2/peer-a", "PeerStatus": "Unreachable"})])
    assert state.result().data.trunks[0].availability == "unavailable"
    state.apply([(2, {"Event": "PeerStatus", "Peer": "IAX2/peer-a", "PeerStatus": "Reachable"})])
    assert state.result().data.trunks[0].availability == "available"


@pytest.mark.parametrize("owner", ["", None])
def test_static_contact_events_update_existing_aor_row_without_stale_duplicate(owner):
    values = rows()
    values["PJSIPShowEndpoints"][0]["Aor"] = "different-aor"
    contact = {"ObjectName": "different-aor@@" + "a" * 32,
               "Uri": "sip:static@example.invalid", "Status": "Reachable"}
    if owner is not None:
        contact["Endpoint"] = owner
    values["PJSIPShowContacts"] = [contact]
    stamps = {action: [0] * len(items) for action, items in values.items()}
    state = EventMirror(inventory(), values, stamps, {action: 0 for action in values}, sequence=0)
    event = {"Event": "ContactStatus", "EndpointName": "phone-a", "URI": contact["Uri"]}
    for sequence, status, expected in [(1, "Unreachable", "unavailable"),
                                        (2, "NonQualified", "unknown"),
                                        (3, "Reachable", "available"),
                                        (4, "Removed", "unavailable"),
                                        (5, "NonQualified", "unknown"),
                                        (6, "Reachable", "available")]:
        state.apply([(sequence, {**event, "ContactStatus": status})])
        assert state.result().data.extensions[0].availability == expected


def test_ambiguous_direct_and_static_contact_requires_snapshot():
    values = rows()
    values["PJSIPShowEndpoints"][0]["Aor"] = "different-aor"
    values["PJSIPShowContacts"].append({"ObjectName": "different-aor@@" + "a" * 32,
                                       "Uri": "sip:b@example.invalid", "Status": "Reachable"})
    stamps = {action: [0] * len(items) for action, items in values.items()}
    state = EventMirror(inventory(), values, stamps, {action: 0 for action in values}, sequence=0)
    with pytest.raises(ResyncRequired, match="ambiguous_contact_identity"):
        state.apply([(1, {"Event": "ContactStatus", "EndpointName": "phone-a",
                          "URI": "sip:b@example.invalid", "ContactStatus": "Unreachable"})])
    with pytest.raises(ResyncRequired):
        state.result()
