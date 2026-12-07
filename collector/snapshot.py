"""Normalize complete AMI lists against an explicitly authoritative inventory."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field, model_validator

from backend.models import AmiData, Label, Model
from collector.relationships import endpoint_contacts, iax_peer_name


class Device(Model):
    technology: Literal["PJSIP", "IAX2"]
    endpoint: Label


class ExtensionRecord(Model):
    id: Label
    name: Label
    devices: list[Device] = Field(max_length=20)
    hint_context: Label = "ext-local"


class TrunkRecord(Device):
    id: Label
    name: Label
    disabled: bool = Field(strict=True)
    registration_required: bool | None = Field(default=None, strict=True)
    registration_id: Label | None = None
    registration_username: Label | None = None
    registration_host: Label | None = None


class Inventory(Model):
    extensions: list[ExtensionRecord] = Field(max_length=2000)
    trunks: list[TrunkRecord] = Field(max_length=200)

    @model_validator(mode="after")
    def unique_objects(self):
        for values in (self.extensions, self.trunks):
            if len({item.id for item in values}) != len(values):
                raise ValueError("duplicate_inventory_id")
        return self


class SnapshotError(Exception):
    """Fixed safe error code; never format configuration or server payload."""


@dataclass
class Normalized:
    data: AmiData
    unclassified_endpoints: list[str]


def count(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise SnapshotError("invalid_count")
    result = int(value)
    if result > 100000:
        raise SnapshotError("invalid_count")
    return result


def index_rows(rows, key):
    result = {}
    for row in rows:
        identity = row.get(key)
        if not identity or identity in result:
            raise SnapshotError("invalid_list_identity")
        result[identity] = row
    return result


def normalize(inventory: Inventory, lists: dict):
    required = {"PJSIPShowEndpoints", "PJSIPShowContacts", "ExtensionStateList",
                "PJSIPShowRegistrationsOutbound", "IAXpeers", "IAXregistry",
                "CoreShowChannels", "QueueStatus", "QueueSummary"}
    if required - lists.keys():
        raise SnapshotError("missing_list")
    endpoints = index_rows(lists["PJSIPShowEndpoints"], "ObjectName")
    peers = index_rows([{**row, "ObjectName": iax_peer_name(row.get("ObjectName"))}
                        for row in lists["IAXpeers"]], "ObjectName")
    registrations = index_rows(lists["PJSIPShowRegistrationsOutbound"], "ObjectName")
    hints = {(row.get("Context"), row.get("Exten")): row.get("Status")
             for row in lists["ExtensionStateList"]}

    def available(device):
        if device.technology == "IAX2":
            status = peers.get(device.endpoint, {}).get("Status", "")
            if status.startswith("OK (") or status == "Reachable":
                return "available"
            return "unavailable" if status == "UNREACHABLE" else "unknown"
        contacts = [row.get("Status") for row in endpoint_contacts(
            device.endpoint, endpoints.get(device.endpoint, {}), lists["PJSIPShowContacts"])]
        if "Reachable" in contacts or "Avail" in contacts:
            return "available"
        if contacts:
            return "unavailable" if all(s in ("Unreachable", "Unavail") for s in contacts) \
                else "unknown"
        status = endpoints.get(device.endpoint, {}).get("DeviceState", "").casefold()
        return "unavailable" if status == "unavailable" else "unknown"

    extensions = []
    used = set()
    for item in inventory.extensions:
        used.update(d.endpoint for d in item.devices if d.technology == "PJSIP")
        statuses = [available(device) for device in item.devices]
        availability = "unknown"
        if "available" in statuses:
            availability = "available"
        elif statuses and all(status == "unavailable" for status in statuses):
            availability = "unavailable"
        flags = {"1": ["busy"], "2": ["busy"], "8": ["ringing"],
                 "9": ["busy", "ringing"], "16": ["held"], "17": ["busy", "held"]}
        status = hints.get((item.hint_context, item.id))
        active = flags.get(status, [])
        occupancy = next((flag for flag in ("ringing", "held", "busy") if flag in active),
                         "idle" if status == "0" else "unknown")
        extensions.append({"id": item.id, "name": item.name, "availability": availability,
                           "occupancy": occupancy, "occupancy_flags": active})

    trunks = []
    for item in inventory.trunks:
        if item.technology == "PJSIP":
            used.add(item.endpoint)
        registration = "unknown"
        if item.registration_required is False:
            registration = "not_required"
        elif item.registration_required is True:
            if item.technology == "PJSIP":
                state = registrations.get(item.registration_id, {}).get("Status", "")
            else:
                matches = [row for row in lists["IAXregistry"]
                           if row.get("Username") == item.registration_username
                           and row.get("Host") == item.registration_host]
                state = matches[0].get("State", "") if len(matches) == 1 else ""
            registration = {"registered": "registered", "rejected": "rejected"}.get(
                state.casefold(), "unknown")
        trunks.append({"id": item.id, "name": item.name, "technology": item.technology,
                       "disabled": item.disabled, "registration": registration,
                       "availability": "unknown" if item.disabled else available(item)})

    params = index_rows([row for row in lists["QueueStatus"]
                         if row.get("Event") == "QueueParams"], "Queue")
    summaries = index_rows(lists["QueueSummary"], "Queue")
    if params.keys() != summaries.keys():
        raise SnapshotError("queue_lists_changed")
    queues = []
    for name, summary in summaries.items():
        members = [row for row in lists["QueueStatus"]
                   if row.get("Event") == "QueueMember" and row.get("Queue") == name]
        available_members = count(summary.get("Available"))
        if available_members > len(members):
            raise SnapshotError("queue_lists_changed")
        queues.append({"id": name, "name": name, "callers": count(summary.get("Callers")),
                       "members": len(members), "available": available_members})
    channels = index_rows(lists["CoreShowChannels"], "Uniqueid")
    data = AmiData(extensions=extensions, trunks=trunks, queues=queues, channels=len(channels))
    return Normalized(data, sorted(endpoints.keys() - used))
