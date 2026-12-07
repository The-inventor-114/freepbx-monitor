import json

from collector.diagnose_trunks import report
from collector.events import EventMirror
from collector.monitor import Observation
from collector.snapshot import TrunkRecord
from tests.test_ami_snapshot import inventory, rows


def test_trunk_report_explains_composite_peer_and_static_aor_without_identifiers():
    config = inventory()
    config.trunks[0].id = "trunk-1"
    config.trunks.append(TrunkRecord(
        id="trunk-3", name="private-name", technology="PJSIP", endpoint="phone-a",
        disabled=False, registration_required=False))
    values = rows()
    values["IAXpeers"][0]["ObjectName"] = "peer-a/private-user"
    values["PJSIPShowEndpoints"][0]["Aor"] = "private-aor"
    values["PJSIPShowContacts"] = [{"ObjectName": "private-aor@@" + "a" * 32,
                                   "Uri": "sip:private@example.invalid", "Status": "Reachable"}]
    stamps = {action: [0] * len(items) for action, items in values.items()}
    state = EventMirror(config, values, stamps, {action: 0 for action in values}, sequence=0)
    result = report(config, Observation("fresh", state.result(), 1000), state)
    iax = result["details"][0]
    assert iax["ami_source"]["composite_peer_name"]
    assert iax["ami_source"]["peer_state"] == "reachable"
    assert iax["collector"]["availability"] == "available"
    static = result["details"][2]
    assert static["ami_source"]["aor_count"] == 1
    assert static["ami_source"]["direct_contacts"] == 0
    assert static["ami_source"]["static_aor_contacts"] == 1
    assert static["collector"]["availability"] == "available"
    assert static["collector"]["registration"] == "not_required"
    disabled = result["details"][1]
    assert disabled["collector"]["disabled"]
    assert disabled["collector"]["availability"] == "unknown"
    encoded = json.dumps(result)
    for private in ("private-name", "private-user", "private-aor", "example.invalid", "phone-a"):
        assert private not in encoded
