"""Apply ordered, projected AMI events over a complete snapshot."""

from copy import deepcopy

from collector.ami import project_event
from collector.relationships import endpoint_contacts, iax_peer_name
from collector.snapshot import SnapshotError, normalize

KEYS = {"PJSIPShowEndpoints": ("ObjectName",), "PJSIPShowContacts": ("Endpoint", "Uri"),
        "ExtensionStateList": ("Context", "Exten"), "IAXpeers": ("ObjectName",),
        "CoreShowChannels": ("Uniqueid",)}
IGNORED = {"DeviceStateChange", "Newstate", "Hold", "Unhold"}


class ResyncRequired(SnapshotError):
    """The mirror is invalid until a new complete snapshot."""


class RestartRequired(ResyncRequired):
    """A new AMI connection and snapshot are required."""


def identity(action, row):
    values = tuple(row.get(key, "") for key in KEYS[action])
    if action == "IAXpeers":
        values = (iax_peer_name(values[0]),)
    for index, value in enumerate(values):
        empty_endpoint = action == "PJSIPShowContacts" and index == 0
        if not isinstance(value, str) or len(value) > 2048 or (not value and not empty_endpoint):
            raise ResyncRequired("invalid_event_identity")
    return values


class EventMirror:
    def __init__(self, inventory, lists, versions, starts, *, sequence, ends=None):
        self.inventory = inventory
        self.lists = deepcopy(lists)
        self.starts = dict(starts)
        self.ends = dict(starts if ends is None else ends)
        self.sequence = sequence
        self.valid = True
        self.tables = {}
        self.versions = {}
        for action in KEYS:
            table = {}
            stamps = {}
            for row, stamp in zip(self.lists[action], versions[action], strict=True):
                key = identity(action, row)
                if key in table:
                    raise ResyncRequired("duplicate_event_identity")
                table[key], stamps[key] = row, stamp
            self.tables[action], self.versions[action] = table, stamps
        self.hints = {(item.hint_context, item.id) for item in inventory.extensions}
        self.endpoints = {device.endpoint for item in inventory.extensions
                          for device in item.devices if device.technology == "PJSIP"}
        self.endpoints.update(item.endpoint for item in inventory.trunks
                              if item.technology == "PJSIP")
        self.endpoints.update(key[0] for key in self.tables["PJSIPShowEndpoints"])

    def _put(self, action, row, *, remove=False):
        key = identity(action, row)
        previous = self.versions[action].get(key, self.starts[action])
        if self.sequence <= previous:
            return False
        if not remove and key not in self.versions[action] and self.sequence <= self.ends[action]:
            raise ResyncRequired("snapshot_absence_race")
        self.versions[action][key] = self.sequence
        old = self.tables[action].get(key)
        if remove:
            self.tables[action].pop(key, None)
            return old is not None
        self.tables[action][key] = row
        return row != old

    def _contact(self, event):
        endpoint = event.get("EndpointName")
        uri = event.get("URI")
        status = event.get("ContactStatus")
        if endpoint not in self.endpoints or not uri:
            raise ResyncRequired("unknown_contact_identity")
        action = "PJSIPShowContacts"
        candidates = [row for row in endpoint_contacts(
            endpoint, self.tables["PJSIPShowEndpoints"].get((endpoint,), {}),
            self.tables[action].values()) if row.get("Uri") == uri]
        if len(candidates) > 1:
            raise ResyncRequired("ambiguous_contact_identity")
        old = candidates[0] if candidates else {}
        row = {**old, "Event": "ContactList",
               "Endpoint": old.get("Endpoint", "") if old else endpoint, "Uri": uri}
        if status == "Removed":
            changed = self._put(action, row, remove=True)
            if changed and not endpoint_contacts(
                    endpoint, self.tables["PJSIPShowEndpoints"].get((endpoint,), {}),
                    self.tables[action].values()):
                endpoint_row = self.tables["PJSIPShowEndpoints"].get((endpoint,))
                if endpoint_row:
                    self._put("PJSIPShowEndpoints", {**endpoint_row, "DeviceState": "Unavailable"})
            return changed
        if status not in {"Reachable", "Unreachable", "Unqualified", "NonQualified",
                          "Unknown", "Updated"}:
            raise ResyncRequired("unknown_contact_status")
        row["Status"] = old.get("Status", "Unknown") if status == "Updated" else status
        return self._put(action, row)

    def _apply(self, event):
        name = event["Event"]
        if name == "Shutdown":
            raise RestartRequired("ami_restart")
        if name in IGNORED:
            return False  # Hints/contacts own these states; do not infer DND from channel events.
        if name == "ExtensionStatus":
            if not event.get("Context") or not event.get("Exten"):
                raise ResyncRequired("invalid_hint_identity")
            key = (event.get("Context"), event.get("Exten"))
            if key not in self.hints:
                return False
            if event.get("Status") not in {"-2", "-1", "0", "1", "2", "4", "8", "9", "16", "17"}:
                raise ResyncRequired("unknown_hint_status")
            return self._put("ExtensionStateList", event)
        if name == "ContactStatus":
            return self._contact(event)
        if name in {"Newchannel", "Hangup"}:
            key = (event.get("Uniqueid"),)
            if name == "Newchannel" and key in self.versions["CoreShowChannels"] \
                    and key not in self.tables["CoreShowChannels"]:
                return False  # A Uniqueid cannot reopen after its Hangup.
            return self._put("CoreShowChannels", {"Event": "CoreShowChannel",
                             "Uniqueid": event.get("Uniqueid")}, remove=name == "Hangup")
        if name == "PeerStatus":
            technology, separator, peer = event.get("Peer", "").partition("/")
            if not separator:
                raise ResyncRequired("unknown_peer_identity")
            if technology not in {"IAX", "IAX2"}:
                return False
            peer = iax_peer_name(peer)
            old = self.tables["IAXpeers"].get((peer,))
            statuses = {"Reachable": "Reachable", "Unreachable": "UNREACHABLE",
                        "Lagged": "LAGGED", "Unknown": "UNKNOWN"}
            if old is None or event.get("PeerStatus") not in statuses:
                raise ResyncRequired("unknown_peer_status")
            return self._put("IAXpeers", {**old, "Status": statuses[event["PeerStatus"]]})
        raise ResyncRequired("event_requires_snapshot")

    def apply(self, events):
        if not self.valid:
            raise ResyncRequired("mirror_invalid")
        changed = False
        try:
            for sequence, raw in events:
                if type(sequence) is not int or sequence != self.sequence + 1:
                    raise ResyncRequired("event_sequence_gap")
                self.sequence = sequence
                event = project_event(raw)
                if event is None:
                    raise ResyncRequired("unsupported_event")
                changed = self._apply(event) or changed
            tables = (*self.tables.values(), *self.versions.values())
            if any(len(table) > 10000 for table in tables):
                raise ResyncRequired("mirror_limit")
            return changed
        except ResyncRequired:
            self.valid = False
            raise
        except (KeyError, TypeError, ValueError):
            self.valid = False
            raise ResyncRequired("invalid_event") from None

    def result(self):
        if not self.valid:
            raise ResyncRequired("mirror_invalid")
        for action, table in self.tables.items():
            self.lists[action] = list(table.values())
        try:
            return normalize(self.inventory, self.lists)
        except (SnapshotError, ValueError):
            self.valid = False
            raise ResyncRequired("snapshot_invalid") from None
