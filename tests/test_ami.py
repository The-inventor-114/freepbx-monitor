import time

import pytest

from collector.ami import AMIClient, AMIError


class Socket:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.sent = []

    def recv(self, size):
        return next(self.chunks, b"")

    def sendall(self, value):
        self.sent.append(value)

    def settimeout(self, seconds):
        assert seconds > 0

    def close(self):
        pass


def frame(**fields):
    return ("\r\n".join(f"{key}: {value}" for key, value in fields.items()) + "\r\n\r\n").encode()


def client(chunks):
    return AMIClient(Socket(chunks), prefix="test")


def test_fragmented_banner_response_and_contact_projection():
    wire = (b"Asterisk Call Manager/11.0\r\n" + frame(Response="Success", ActionID="test-1")
            + frame(Event="ContactList", ActionID="test-1", Endpoint="101", Status="Reachable",
                    Secret="never-retain", UserAgent="never-retain")
            + frame(Event="ContactListComplete", ActionID="test-1"))
    ami = client([wire[:19], wire[19:]])
    result = ami.request("PJSIPShowContacts")
    assert result == [{"Event": "ContactList", "Endpoint": "101", "Status": "Reachable"}]
    assert b"Secret" not in ami.connection.sent[0]


def test_auth_detail_is_discarded_and_async_events_are_preserved():
    ami = client([frame(Response="Success", ActionID="test-1")
                  + frame(Event="AuthDetail", ActionID="test-1", Password="never-retain")
                  + frame(Event="ExtensionStatus", Exten="101", Context="ext-local", Status="1")
                  + frame(Event="OutboundRegistrationDetailComplete", ActionID="test-1")])
    assert ami.request("PJSIPShowRegistrationsOutbound") == []
    assert ami.drain_events() == [{"Event": "ExtensionStatus", "Exten": "101",
                                   "Context": "ext-local", "Status": "1"}]


def test_static_contact_id_and_endpoint_aors_survive_allowlist_projection():
    ami = client([frame(Response="Success", ActionID="test-1")
                  + frame(Event="EndpointList", ActionID="test-1", ObjectName="trunk-a",
                          Aor="aor-one,aor-two", Auths="private-auth")
                  + frame(Event="EndpointListComplete", ActionID="test-1")])
    assert ami.request("PJSIPShowEndpoints") == [
        {"Event": "EndpointList", "ObjectName": "trunk-a", "Aor": "aor-one,aor-two"}]
    ami = client([frame(Response="Success", ActionID="test-1")
                  + frame(Event="ContactList", ActionID="test-1", Endpoint="",
                          ObjectName="aor-two@@" + "a" * 32,
                          Uri="sip:static@example.invalid", Status="Reachable", Secret="private")
                  + frame(Event="ContactListComplete", ActionID="test-1")])
    assert ami.request("PJSIPShowContacts") == [{
        "Event": "ContactList", "ObjectName": "aor-two@@" + "a" * 32, "Endpoint": "",
        "Uri": "sip:static@example.invalid", "Status": "Reachable"}]


def test_wrong_action_id_cannot_complete_request():
    ami = client([frame(Response="Success", ActionID="test-1")
                  + frame(Event="ContactListComplete", ActionID="older")])
    with pytest.raises(AMIError, match="connection_closed"):
        ami.request("PJSIPShowContacts")


def test_empty_legacy_iax_list_without_id():
    ami = client([frame(Response="Success", ActionID="test-1")
                  + frame(Event="RegistrationsComplete", ListItems="0")])
    assert ami.request("IAXregistry") == []


@pytest.mark.parametrize("action,fields", [
    ("Originate", {}), ("Hangup", {}), ("Command", {"Command": "core stop now"}),
    ("Ping", {"ActionID": "override"}), ("Login", {"Secret": "x\r\nAction: Originate"}),
])
def test_unapproved_actions_or_headers_never_reach_socket(action, fields):
    ami = client([])
    with pytest.raises(AMIError):
        ami.request(action, **fields)
    assert ami.connection.sent == []


def test_error_is_redacted():
    ami = client([frame(Response="Error", ActionID="test-1", Message="secret-never-print")])
    with pytest.raises(AMIError) as error:
        ami.request("Ping")
    assert str(error.value) == "action_rejected:Ping"


def test_duplicate_routing_header_and_oversize_frame_fail_closed():
    for wire in [b"Response: Success\r\nResponse: Error\r\n\r\n", b"x" * 65537]:
        with pytest.raises(AMIError):
            client([wire]).request("Ping")


def test_deadline_applies_to_buffered_frames():
    ami = client([])
    ami.buffer = frame(Response="Success", ActionID="test-1")
    with pytest.raises(TimeoutError):
        ami.read_frame(time.monotonic() - 1)


def test_uri_case_and_multiple_frames_near_buffer_boundary():
    wire = frame(Response="Success", ActionID="test-1")
    wire += frame(Event="ContactList", ActionID="test-1", Uri="sip:demo@example.invalid",
                  UserAgent="x" * 40000)
    wire += frame(Event="ContactListComplete", ActionID="test-1", Ignored="x" * 30000)
    result = client([wire[:50000], wire[50000:]]).request("PJSIPShowContacts")
    assert result[0]["Uri"] == "sip:demo@example.invalid"


def test_correlation_prefix_cannot_inject_an_action():
    with pytest.raises(AMIError):
        AMIClient(Socket([]), prefix="x\r\nAction: Hangup")


def test_ignored_fields_still_count_towards_wire_budget():
    noise = frame(Event="Ignored", PrivatePayload="x" * 60000)
    ami = client([frame(Response="Success", ActionID="test-1"), *([noise] * 141)])
    with pytest.raises(AMIError, match="response_limit"):
        ami.request("PJSIPShowContacts")


def test_event_queue_overflow_requires_resync_instead_of_dropping_events():
    ami = client([])
    for _ in range(10000):
        ami.queue_event({"Event": "ExtensionStatus", "Exten": "101", "Status": "1"})
    with pytest.raises(AMIError, match="event_queue_limit"):
        ami.queue_event({"Event": "ExtensionStatus"})


def test_expired_snapshot_deadline_does_not_send_an_extra_action():
    ami = client([])
    with pytest.raises(TimeoutError):
        ami.request("Ping", deadline=time.monotonic() - 1)
    assert ami.connection.sent == []


def test_login_subscribes_after_authentication_to_avoid_fullybooted_loop(monkeypatch):
    from types import SimpleNamespace

    socket = Socket([frame(Response="Success", ActionID="test-1")
                     + frame(Response="Success", ActionID="test-2")])
    monkeypatch.setattr("collector.ami.uuid4", lambda: SimpleNamespace(hex="test"))
    monkeypatch.setattr("collector.ami.socket.create_connection", lambda *args, **kw: socket)
    ami = AMIClient.connect("test-user", "synthetic-secret")
    assert b"Events: off\r\n" in socket.sent[0]
    assert b"Action: Events\r\n" in socket.sent[1]
    assert b"EventMask: on\r\n" in socket.sent[1]
    ami.close()


def test_async_event_versions_are_relative_to_each_snapshot_row():
    wire = (frame(Response="Success", ActionID="test-1")
            + frame(Event="ExtensionStatus", Context="ext-local", Exten="101", Status="1")
            + frame(Event="ExtensionStatus", ActionID="test-1", Context="ext-local",
                    Exten="101", Status="0")
            + frame(Event="ExtensionStatus", Context="ext-local", Exten="101", Status="8")
            + frame(Event="ExtensionStateListComplete", ActionID="test-1"))
    ami = client([wire])
    assert ami.request("ExtensionStateList")[0]["Status"] == "0"
    assert ami.request_starts["ExtensionStateList"] == 0
    assert ami.row_versions["ExtensionStateList"] == [1]
    events = ami.drain_ordered_events()
    assert [sequence for sequence, _ in events] == [1, 2]


def test_event_window_has_a_wire_budget_even_for_ignored_payloads():
    noise = frame(Event="Ignored", PrivatePayload="x" * 60000)
    ami = client([noise] * 141)
    with pytest.raises(AMIError, match="event_window_limit"):
        ami.listen_ordered()


def test_list_rows_before_acknowledgement_are_rejected():
    ami = client([frame(Event="ContactList", ActionID="test-1", Endpoint="101")])
    with pytest.raises(AMIError, match="list_before_ack"):
        ami.request("PJSIPShowContacts")
