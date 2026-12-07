"""Bounded AMI reader. Only explicit observation Actions and projected fields."""

import socket
import time
from collections import deque
from uuid import uuid4

# Values are deliberately allowlisted before they reach queues or snapshots.
EVENT_FIELDS = {
    "EndpointList": ("ObjectName", "Aor", "DeviceState"),
    "ContactList": ("ObjectName", "Endpoint", "Uri", "Status", "RoundtripUsec"),
    "OutboundRegistrationDetail": ("ObjectName", "Status"),
    "CoreShowChannel": ("Uniqueid",),
    "ExtensionStatus": ("Exten", "Context", "Status"),
    "DeviceStateChange": ("Device", "State"),
    "PeerEntry": ("ObjectName", "Status"),
    "RegistryEntry": ("Host", "Username", "State"),
    "QueueParams": ("Queue", "Calls"),
    "QueueMember": ("Queue", "Location", "Status", "Paused"),
    "QueueSummary": ("Queue", "LoggedIn", "Available", "Callers"),
    "ContactStatus": ("EndpointName", "URI", "ContactStatus"),
    "PeerStatus": ("Peer", "PeerStatus"),
    "Registry": ("ChannelType", "Username", "Status"),
    "Newchannel": ("Uniqueid",), "Hangup": ("Uniqueid",),
    "Newstate": (), "Hold": (), "Unhold": (),
    "QueueCallerJoin": (), "QueueCallerLeave": (),
    "QueueCallerAbandon": (), "AgentCalled": (), "AgentConnect": (), "AgentComplete": (),
    "AgentRingNoAnswer": (),
    "QueueMemberStatus": (), "QueueMemberPause": (),
    "QueueMemberAdded": (), "QueueMemberRemoved": (),
    "QueueMemberRinginuse": (), "QueueMemberPenalty": (),
    "FullyBooted": (), "Reload": (), "Shutdown": (),
}
# Action -> (completion event, accepted data events). No caller-supplied completion.
SNAPSHOTS = {
    "PJSIPShowEndpoints": ("EndpointListComplete", ("EndpointList",)),
    "PJSIPShowContacts": ("ContactListComplete", ("ContactList",)),
    "PJSIPShowRegistrationsOutbound": (
        "OutboundRegistrationDetailComplete", ("OutboundRegistrationDetail",)),
    "CoreShowChannels": ("CoreShowChannelsComplete", ("CoreShowChannel",)),
    "ExtensionStateList": ("ExtensionStateListComplete", ("ExtensionStatus",)),
    "DeviceStateList": ("DeviceStateListComplete", ("DeviceStateChange",)),
    "IAXpeers": ("PeerlistComplete", ("PeerEntry",)),
    "IAXregistry": ("RegistrationsComplete", ("RegistryEntry",)),
    "QueueStatus": ("QueueStatusComplete", ("QueueParams", "QueueMember")),
    "QueueSummary": ("QueueSummaryComplete", ("QueueSummary",)),
}
ACTION_FIELDS = {"Login": {"Username", "Secret", "Events"},
                 "Events": {"EventMask"}, "Ping": set(), "CoreStatus": set(), "Logoff": set()}
KEEP_FIELDS = {key.casefold(): key for fields in EVENT_FIELDS.values() for key in fields}
KEEP_FIELDS.update({key.casefold(): key for key in ("Event", "Response", "ActionID")})


class AMIError(Exception):
    """Safe error codes only; never server-provided messages or credentials."""


def project_event(frame):
    name = frame.get("Event")
    if name not in EVENT_FIELDS:
        return None
    values = {key.casefold(): value for key, value in frame.items()}
    return {key: values[key.casefold()] for key in ("Event", *EVENT_FIELDS[name])
            if key.casefold() in values}


class AMIClient:
    def __init__(self, connection, *, prefix=None):
        self.connection = connection
        self.buffer = b""
        self.prefix = prefix or uuid4().hex
        if not self.prefix.isalnum() or len(self.prefix) > 32:
            raise AMIError("invalid_correlation_prefix")
        self.serial = 0
        self.events = deque()
        self.bytes_received = 0
        self.event_counter = 0
        self.row_versions = {}
        self.request_starts = {}
        self.request_ends = {}

    @classmethod
    def connect(cls, username, secret):
        client = cls(socket.create_connection(("127.0.0.1", 5038), timeout=3))
        try:
            # Login can emit FullyBooted on every connection, not only after a restart.
            client.request("Login", Username=username, Secret=secret, Events="off")
            client.request("Events", EventMask="on")
        except BaseException:
            client.close()
            raise
        return client

    def close(self):
        self.connection.close()
        self.buffer = b""
        self.events.clear()

    def read_frame(self, deadline):
        if time.monotonic() >= deadline:
            raise TimeoutError("ami_deadline")
        while b"\r\n\r\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("ami_deadline")
            self.connection.settimeout(remaining)
            chunk = self.connection.recv(65536)
            if not chunk:
                raise AMIError("connection_closed")
            self.buffer += chunk
            boundary = self.buffer.find(b"\r\n\r\n")
            if boundary > 65536 or (boundary == -1 and len(self.buffer) > 65536):
                raise AMIError("frame_limit")
        raw, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
        self.bytes_received += len(raw)
        try:
            lines = raw.decode("utf-8").split("\r\n")
        except UnicodeError:
            raise AMIError("invalid_encoding") from None
        result = {}
        for line in lines:
            if line.startswith("Asterisk Call Manager/"):
                continue
            key, separator, value = line.partition(":")
            if not separator:
                raise AMIError("invalid_frame")
            canonical = KEEP_FIELDS.get(key.strip().casefold())
            if canonical:
                if canonical in result:
                    raise AMIError("duplicate_header")
                result[canonical] = value.strip()
        return result

    def queue_event(self, frame):
        event = project_event(frame)
        if event is not None:
            if len(self.events) >= 10000:
                raise AMIError("event_queue_limit")
            self.event_counter += 1
            self.events.append((self.event_counter, event))

    def drain_events(self):
        return [event for _, event in self.drain_ordered_events()]

    def drain_ordered_events(self):
        events = list(self.events)
        self.events.clear()
        return events

    def request(self, action, *, deadline=None, **fields):
        if action not in SNAPSHOTS and action not in ACTION_FIELDS:
            raise AMIError("action_not_allowed")
        allowed = ACTION_FIELDS.get(action, set())
        if fields.keys() - allowed or any(
            not isinstance(value, str) or len(value) > 256
            or any(char in value for char in "\r\n\x00") for value in fields.values()
        ):
            raise AMIError("invalid_action_fields")
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("ami_deadline")
        self.serial += 1
        identifier = f"{self.prefix}-{self.serial}"
        if action in SNAPSHOTS:
            self.request_starts[action] = self.event_counter
            self.row_versions[action] = []
        wire = {"Action": action, "ActionID": identifier, **fields}
        self.connection.sendall(("".join(f"{k}: {v}\r\n" for k, v in wire.items())
                                 + "\r\n").encode())
        complete, accepted = SNAPSHOTS.get(action, (None, ()))
        rows = []
        success = False
        deadline = min(time.monotonic() + 10, deadline or float("inf"))
        initial_bytes = self.bytes_received
        for _ in range(10000):
            frame = self.read_frame(deadline)
            if self.bytes_received - initial_bytes > 8 * 1024 * 1024:
                raise AMIError("response_limit")
            frame_id = frame.get("ActionID")
            legacy = action in ("IAXpeers", "IAXregistry") and frame_id is None
            matching = frame_id == identifier or legacy
            if frame.get("Response") and frame_id == identifier:
                if frame["Response"] == "Error":
                    raise AMIError(f"action_rejected:{action}")
                if frame["Response"] in ("Success", "Goodbye", "Pong"):
                    if action in SNAPSHOTS:
                        self.request_starts[action] = self.event_counter
                    success = True
                    if complete is None:
                        return []
            if matching and success and frame.get("Event") == complete:
                self.request_ends[action] = self.event_counter
                return rows
            if matching and frame.get("Event") in accepted:
                if not success:
                    raise AMIError("list_before_ack")
                rows.append(project_event(frame))
                self.row_versions[action].append(self.event_counter)
            elif frame_id is None:
                self.queue_event(frame)
        raise AMIError("response_frame_limit")

    def _listen(self, seconds):
        deadline = time.monotonic() + seconds
        initial_bytes = self.bytes_received
        for _ in range(10000):
            try:
                frame = self.read_frame(deadline)
                if self.bytes_received - initial_bytes > 8 * 1024 * 1024:
                    raise AMIError("event_window_limit")
                self.queue_event(frame)
            except TimeoutError:
                return
        raise AMIError("event_rate_limit")

    def listen(self, seconds=1):
        self._listen(seconds)
        return self.drain_events()

    def listen_ordered(self, seconds=1):
        self._listen(seconds)
        return self.drain_ordered_events()
