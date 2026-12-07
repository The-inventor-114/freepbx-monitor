"""Compare safe trunk source fields and collector results from one AMI snapshot."""

import json
import re
from collections import Counter

from collector.ami import AMIClient, AMIError
from collector.diagnose import load_credentials
from collector.inventory_source import InventorySource
from collector.monitor import _capture
from collector.relationships import endpoint_aors, endpoint_contacts, static_contact_aor
from collector.snapshot import SnapshotError

CONTACT_STATES = {"Reachable", "Unreachable", "Unqualified", "NonQualified", "NonQual",
                  "Unknown", "Avail", "Unavail", "Removed"}
REGISTRATION_STATES = {"registered", "rejected", "unregistered", "request sent",
                       "auth. sent", "timeout", "no authentication", "noauth", "unknown"}
DEVICE_STATES = {"not in use", "in use", "busy", "unavailable", "invalid", "ringing",
                 "ring+inuse", "on hold", "unknown"}


def safe_value(value, allowed):
    return value if value in allowed else "MISSING_OR_OTHER"


def peer_state(value):
    if value.startswith("OK (") or value == "Reachable":
        return "reachable"
    return safe_value(value.casefold(), {"unreachable", "lagged", "unknown", "unmonitored"})


def report(inventory, observation, mirror):
    normalized = {item.id: item for item in observation.snapshot.data.trunks}
    details = []
    for index, item in enumerate(inventory.trunks, 1):
        result = normalized[item.id]
        registration_required = {True: "yes", False: "no", None: "unknown"}[
            item.registration_required]
        action = "PJSIPShowEndpoints" if item.technology == "PJSIP" else "IAXpeers"
        runtime = mirror.tables[action].get((item.endpoint,))
        source = {"runtime_present": runtime is not None}
        if item.technology == "PJSIP":
            source["device_state"] = safe_value(
                (runtime or {}).get("DeviceState", "").casefold(), DEVICE_STATES)
            contacts = endpoint_contacts(item.endpoint, runtime or {},
                                         mirror.tables["PJSIPShowContacts"].values())
            source["aor_count"] = len(endpoint_aors(runtime or {}))
            source["direct_contacts"] = sum(row.get("Endpoint") == item.endpoint
                                             for row in contacts)
            source["static_aor_contacts"] = sum(not row.get("Endpoint")
                                                 and static_contact_aor(row) is not None
                                                 for row in contacts)
            source["contact_states"] = dict(Counter(safe_value(row.get("Status"), CONTACT_STATES)
                                                    for row in contacts))
            mapping = bool(item.registration_id)
            registrations = [row for row in mirror.lists["PJSIPShowRegistrationsOutbound"]
                             if mapping and row.get("ObjectName") == item.registration_id]
        else:
            source["peer_state"] = peer_state((runtime or {}).get("Status", ""))
            source["composite_peer_name"] = "/" in (runtime or {}).get("ObjectName", "")
            mapping = bool(item.registration_host and item.registration_username)
            registrations = [row for row in mirror.lists["IAXregistry"] if mapping
                             and row.get("Host") == item.registration_host
                             and row.get("Username") == item.registration_username]
        source["registration_mapping_complete"] = mapping
        source["matched_registration_rows"] = len(registrations)
        source["registration_states"] = dict(Counter(safe_value(
            row.get("Status", row.get("State", "")).casefold(), REGISTRATION_STATES)
            for row in registrations))
        details.append({"alias": f"T{index:02d}",
                        "freepbx_id": item.id if re.fullmatch(r"trunk-[0-9]+", item.id)
                        else "REDACTED", "technology": item.technology,
                        "configured_disabled": item.disabled,
                        "registration_required": registration_required,
                        "ami_source": source,
                        "collector": {"disabled": result.disabled,
                                      "availability": result.availability,
                                      "registration": result.registration}})
    return {"status": "fresh", "trunks": len(details),
            "disabled": sum(item.disabled for item in inventory.trunks),
            "pjsip_registration_rows_total": len(mirror.lists["PJSIPShowRegistrationsOutbound"]),
            "contacts_without_endpoint_total": sum(not row.get("Endpoint") for row in
                                                     mirror.tables["PJSIPShowContacts"].values()),
            "iax_registration_rows_total": len(mirror.lists["IAXregistry"]), "details": details}


def main():
    client = None
    try:
        inventory = InventorySource()()
        username, secret = load_credentials("/etc/asterisk/manager_pbx_monitor.conf")
        client = AMIClient.connect(username, secret)
        observation, mirror = _capture(client, inventory)
        if observation.status != "fresh":
            print('{"status":"incomplete","code":"retry_when_quiet"}', flush=True)
            return 2
        print(json.dumps(report(inventory, observation, mirror)), flush=True)
        return 0
    except (AMIError, SnapshotError) as error:
        print(json.dumps({"status": "error", "code": str(error)}), flush=True)
        return 1
    except Exception:
        print('{"status":"error","code":"local_trunk_check_failed"}', flush=True)
        return 1
    finally:
        if client is not None:
            client.close()


if __name__ == "__main__":
    raise SystemExit(main())
