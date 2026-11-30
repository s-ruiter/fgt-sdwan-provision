"""SD-WAN rules of spokes with two WANs: Corporate (overlay), O365-Teams on SLA 'Internet' (wan1, then wan2) with
three fixed internet services, Local-Breakout wan2 first. The internet-service names are checked against the
FortiManager's list at deployment (a name it does not have is left out, with a warning)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import fmgtemplates as ft, model  # noqa: E402

ORCH = os.environ.get("ORCH_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "ref"))


def topo(multi, one_wan=True):
    t = model.merged({"region": dict(model.DEFAULTS["region"], multi_vrf=multi), "sdwan_app_rules": True})
    if one_wan:                                  # site1-2 with one WAN: its own role without the wan2 rules
        t["edges"][1]["wan2_intf"] = ""
    t["dns_primary"] = "1.1.1.1"
    t["fmgr"].update(ip="10.0.0.5/24", gateway="10.0.0.1")
    t["hubs"][0]["wan1_gw"], t["hubs"][1]["wan1_gw"] = "100.127.200.1", "100.127.200.1"
    for i, d in enumerate(t["hubs"] + t["edges"]):
        d["serial"] = f"FGVMMLTM2600{i:04d}"
    return t


def two_wan(r):
    return len([m for m in r["sdwan"].get("members", []) if m.get("zone") == "underlay"]) == 2


# defaults: every spoke has two WANs -> one SPOKES role (no SPOKES-2)
assert all(e["wan2_intf"] for e in model.DEFAULTS["edges"]), [e["name"] for e in model.DEFAULTS["edges"] if not e["wan2_intf"]]
for multi in (True, False):
    plan = ft.build_plan(topo(multi, one_wan=False), ORCH)
    edge_roles = [r for r in plan["roles"] if r["kind"] == "edge"]
    assert [r["name"] for r in edge_roles] == ["SPOKES"] and two_wan(edge_roles[0]), [r["name"] for r in edge_roles]
    assert edge_roles[0]["devices"] == ["site1-1", "site1-2", "site1-3"], edge_roles[0]["devices"]
print("OK  defaults: alle spokes twee WANs, een SPOKES-template")

O365 = ["Microsoft-Skype_Teams", "Microsoft-Office365", "Microsoft-Outlook"]
for multi in (True, False):
    plan = ft.build_plan(topo(multi), ORCH)
    edges2 = [r for r in plan["roles"] if r["kind"] == "edge" and two_wan(r)]
    others = [r for r in plan["roles"] if r not in edges2]
    assert edges2 and any(r["kind"] == "edge" for r in others), [r["name"] for r in plan["roles"]]   # site1-2 has one WAN
    for r in edges2:
        under = [str(m["seq-num"]) for m in r["sdwan"]["members"] if m.get("zone") == "underlay"]
        assert r["sdwan_tpl"] == r["name"] + "-Apps"                    # switch on: the -Apps template in the group
        assert [s["id"] for s in r["sdwan"]["service"]] == [1, 10]       # the base template never has the app rules
        sv = {s["id"]: s for s in r["app_sdwan"]["service"]}
        assert [s["id"] for s in r["app_sdwan"]["service"]] == [1, 2, 3, 10], [s["id"] for s in r["app_sdwan"]["service"]]
        assert sv[3] == {"id": 3, "name": "Vimeo", "mode": "sla", "load-balance": "enable", "internet-service": "enable",
                         "internet-service-app-ctrl": [37537, 38473, 36418], "sla": [{"health-check": "Internet", "id": 1}],
                         "priority-members": under}, sv[3]
        assert sv[2]["name"] == "O365-Teams" and sv[2]["mode"] == "sla", sv[2]
        assert sv[2]["priority-members"] == under and sv[2]["sla"] == [{"health-check": "Internet", "id": 1}], sv[2]
        assert sv[2]["_isdb_names"] == O365 and "dst" not in sv[2], sv[2]
        assert sv[10]["name"] == "Local-Breakout" and sv[10]["priority-members"] == under[::-1], sv[10]   # wan2 first
        hc = {h["name"]: h for h in r["sdwan"]["health-check"]}["Internet"]
        assert hc["sla"] == [{"id": 1, "latency-threshold": 150, "jitter-threshold": 30, "packetloss-threshold": 2}], hc
    for r in others:
        assert "app_sdwan" not in r and r["sdwan_tpl"] == r["name"], r["name"]      # one WAN / hub: one template
        assert not any(2 <= s.get("id", 0) <= 6 for s in r["sdwan"].get("service", [])), r["name"]   # one WAN: none
        if r["kind"] == "edge":                                   # one WAN: Local-Breakout as rendered
            lb = [s for s in r["sdwan"]["service"] if s.get("name") == "Local-Breakout"]
            assert all(len(s["priority-members"]) == 1 for s in lb), lb
# member numbers come from the template's underlay members (wan1 first, wan2 second), not fixed values
sd = {"members": [{"interface": "port1", "zone": "underlay", "seq-num": 5}, {"interface": "port2", "zone": "underlay", "seq-num": 6},
                  {"interface": "H1-WAN1", "zone": "overlay", "seq-num": 1}],
      "health-check": [{"name": "Internet", "members": ["5", "6"]}],
      "service": [{"id": 1, "name": "Corporate"}, {"id": 10, "name": "Local-Breakout", "priority-members": ["5", "6"]}]}
ft.add_demo_rules(sd)
sv = {s["name"]: s for s in sd["service"]}
assert [s["name"] for s in sd["service"]] == ["Corporate", "O365-Teams", "Vimeo", "Local-Breakout"]
assert sv["O365-Teams"]["priority-members"] == ["5", "6"] and sv["Local-Breakout"]["priority-members"] == ["6", "5"]
print("OK  spokes met 2 WAN's: Corporate, O365-Teams (SLA, wan1 dan wan2), Local-Breakout wan2 eerst")

# ---- the fixed internet-service names are checked against the FortiManager's list at deployment
import copy  # noqa: E402

from app import fmgapply  # noqa: E402
from app.fmg import FmgError  # noqa: E402

NAMES = ["Microsoft-Office365", "Microsoft-Office365.Published", "Microsoft-Skype_Teams", "Microsoft-Outlook", "Zoom.us-Zoom.Meeting"]
base = ft.build_plan(topo(True), ORCH)


def o365(p):
    r = [x for x in p["roles"] if x["kind"] == "edge" and two_wan(x)][0]
    return {s["name"]: s for s in r["app_sdwan"]["service"]}.get("O365-Teams")


p = copy.deepcopy(base)
assert fmgapply.resolve_isdb(NAMES, p) == []
assert o365(p)["internet-service"] == "enable" and o365(p)["internet-service-name"] == O365, o365(p)   # exact, in order
assert "_isdb_names" not in str(p["roles"])
p = copy.deepcopy(base)                                             # a name the FortiManager lacks: left out, warning
w = fmgapply.resolve_isdb([n for n in NAMES if n != "Microsoft-Outlook"], p)
assert o365(p)["internet-service-name"] == ["Microsoft-Skype_Teams", "Microsoft-Office365"]
assert len(w) == 1 and "Microsoft-Outlook" in w[0] and "O365-Teams" in w[0], w
p = copy.deepcopy(base)                                             # none of them: rule left out
w = fmgapply.resolve_isdb(["Netflix-Netflix"], p)
assert o365(p) is None and any("O365-Teams" in x and "skipped" in x for x in w), w
p = copy.deepcopy(base)                                             # no list from the FortiManager
w = fmgapply.resolve_isdb([], p)
assert len(w) == 1 and "skipped" in w[0] and o365(p) is None
r = [x for x in p["roles"] if x["kind"] == "edge" and two_wan(x)][0]
assert [s["id"] for s in r["app_sdwan"]["service"]] == [1, 3, 10]      # Vimeo uses app ids, not the ISDB list


class Fmg:
    dry = False

    def __init__(self, names=None, fail=False):
        self.calls, self.names, self.fail = [], names or [], fail

    def call(self, method, url, data=None, **kw):
        self.calls.append((method, url, data))
        if url.endswith("/obj/firewall/internet-service-name"):
            if self.fail:
                raise FmgError("no permission")
            if "get reserved" not in (kw.get("option") or []):      # like FMG 8.0.2: built-in ISDB only with this option
                return {"data": []}
            return {"data": [{"name": n} for n in self.names]}
        return {"data": None}


t = topo(True)
ev = []
f = Fmg(fail=True)
fmgapply.apply_plan(f, t, copy.deepcopy(base), lambda st, s, m: ev.append((s, m)))
assert f.calls[0][1] == f"/pm/config/adom/{t['adom']}/obj/firewall/internet-service-name"
demo = [m for s, m in ev if s == "warn"]
assert len(demo) == 1 and "no permission" in demo[0], demo
f = Fmg(NAMES)
fmgapply.apply_plan(f, t, copy.deepcopy(base), lambda *a: None)
assert any("Microsoft-Skype_Teams" in str(d) for _, _, d in f.calls) and "_isdb_names" not in str(f.calls)


def wanprofs(calls):
    return [x["name"] for m, u, d in calls if u == f"/pm/wanprof/adom/{t['adom']}/" for x in d]


def groups(calls):
    return {d["name"]: d["template group setting"]["templates"] for m, u, d in calls
            if u == f"/pm/tmplgrp/adom/{t['adom']}" and isinstance(d, dict) and "template group setting" in d}


edge2 = [x["name"] for x in base["roles"] if x["kind"] == "edge" and two_wan(x)]
assert all(n in wanprofs(f.calls) and n + "-Apps" in wanprofs(f.calls) for n in edge2), wanprofs(f.calls)
assert not any(n.endswith("-Apps") for n in wanprofs(f.calls) if n not in [e + "-Apps" for e in edge2])
assert all(f"5__{n}-Apps" in groups(f.calls)[n] for n in edge2), groups(f.calls)
apps_url = [u for _, u, _ in f.calls if "/wanprof/" in u and u.split("/wanprof/")[1].split("/")[0].endswith("-Apps")]
assert apps_url and all(any("Microsoft-Skype_Teams" in str(d) for _, uu, d in f.calls if uu == u) or "zone" in u for u in apps_url)
toff = dict(t, sdwan_app_rules=False)                                # switch off: both templates, the base one in the group
f = Fmg(NAMES)
fmgapply.apply_plan(f, toff, ft.build_plan(toff, ORCH), lambda *a: None)
assert all(n in wanprofs(f.calls) and n + "-Apps" in wanprofs(f.calls) for n in edge2), wanprofs(f.calls)
assert all(f"5__{n}" in groups(f.calls)[n] and f"5__{n}-Apps" not in groups(f.calls)[n] for n in edge2), groups(f.calls)
assert any("Microsoft-Skype_Teams" in str(d) for _, _, d in f.calls)          # the -Apps template is complete anyway
_pv = ft.preview(ft.build_plan(toff, ORCH))
assert all(f"SD-WAN {n}" in _pv and "O365-Teams" in _pv[f"SD-WAN {n}-Apps"] for n in edge2), list(_pv)
print("OK  altijd twee SD-WAN-templates (<rol> en <rol>-Apps); de keuze bepaalt welke in de template-groep staat")
f = Fmg(NAMES); f.dry = True                                                        # dry run: no lookup
fmgapply.apply_plan(f, t, copy.deepcopy(base), lambda *a: None)
assert not any(u.endswith("internet-service-name") for _, u, _ in f.calls) and "_isdb_names" not in str(f.calls)
print("OK  ISDB: vaste namen gecontroleerd tegen de FortiManager; ontbrekende naam weggelaten met melding")

# Failures Before Inactive (failtime) 3 on every health-check a spoke runs itself (HUB, Internet; one or two WANs);
# the hubs' EDGE check is detect-mode remote (measured by the spokes): no failtime there
for multi in (True, False):
    for r in ft.build_plan(topo(multi), ORCH)["roles"]:
        for h in r["sdwan"].get("health-check", []):
            if h.get("detect-mode") == "remote":
                assert "failtime" not in h, (r["name"], h["name"])
            else:
                assert h.get("failtime") == 3, (r["name"], h["name"], h.get("failtime"))
print("OK  SLA: Failures Before Inactive 3 op de health-checks van de spokes")

# spokes: application detection for SD-WAN on by default (system settings, in a CLI template of every spoke role)
for multi in (True, False):
    for r in ft.build_plan(topo(multi), ORCH)["roles"]:
        text = "\n".join(t for _, t, _ in r["cli"])
        has = "config system settings" in text and "set gui-app-detection-sdwan enable" in text
        assert has == (r["kind"] == "edge"), (r["name"], has)
print("OK  spokes: gui-app-detection-sdwan enable (hubs niet)")

# application detection for SD-WAN on the spokes: FortiOS 8.0 has it under 'config system settings', FortiOS 7.6
# under 'config system global' (7.6 refused the settings variant: "Template copy failed: invalid value")
def cli_names(calls, adom):
    made = [u.rsplit("/", 1)[1] for _, u, _ in calls if "/obj/cli/template/" in u]
    grp = [m for _, u, d in calls if "/obj/cli/template-group/" in u for m in d["member"]]
    return made, grp


def cli_script(calls, name):
    return [d["script"] for _, u, d in calls if u.endswith("/obj/cli/template/" + name)][-1].rstrip("\n") + "\n"


SETTINGS = {"8.0": "config system settings\n  set gui-app-detection-sdwan enable\nend\n",
            "7.6": "config system global\n  set gui-app-detection-sdwan enable\nend\n"}
for ver in ("8.0", "7.6"):
    tv = dict(topo(True), os_ver=ver)
    pl = ft.build_plan(tv, ORCH)
    calls = [(c["method"], c["url"], c["data"]) for c in fmgapply.plan_calls(tv, pl)]
    made, grp = cli_names(calls, tv["adom"])
    edges = [r["name"] for r in pl["roles"] if r["kind"] == "edge"]
    assert edges
    for n in edges:
        assert f"{n}_99-Settings" in made and f"{n}_99-Settings" in grp, (ver, made, grp)
        assert cli_script(calls, f"{n}_99-Settings") == SETTINGS[ver], (ver, cli_script(calls, f"{n}_99-Settings"))
    for r in pl["roles"]:
        if r["kind"] == "hub":
            assert f"{r['name']}_99-Settings" not in made
print("OK  app detection SD-WAN op spokes: 8.0 via system settings, 7.6 via system global")

# FortiGuard: no anycast, UDP 8888, EU servers, no automatic firmware upgrade (faster application control database
# updates); every FortiGate, both versions
FG = ("config system fortiguard\n    set fortiguard-anycast disable\n    set protocol udp\n    set port 8888\n"
      "    set update-server-location eu\n    set auto-firmware-upgrade disable\nend\n")
for ver in ("8.0", "7.6"):
    tv = dict(topo(True), os_ver=ver)
    pl = ft.build_plan(tv, ORCH)
    calls = [(c["method"], c["url"], c["data"]) for c in fmgapply.plan_calls(tv, pl)]
    made, grp = cli_names(calls, tv["adom"])
    for r in pl["roles"]:
        name = f"{r['name']}_97-FortiGuard"
        assert name in made and name in grp and cli_script(calls, name) == FG, (ver, name, made)
print("OK  FortiGuard-instellingen (geen anycast, UDP 8888, EU, geen auto-firmware) op elke FortiGate, 7.6 en 8.0")

# switch "SD-WAN app rules" (default on): off = no O365-Teams / Vimeo rules (no ISDB / application references);
# Local-Breakout keeps wan2 first and the rest of the template is unchanged
assert model.DEFAULTS["sdwan_app_rules"] is False                    # default off (Sander's choice)
for multi in (True, False):
    t = topo(multi, one_wan=False)
    t["sdwan_app_rules"] = False
    r = [x for x in ft.build_plan(t, ORCH)["roles"] if x["kind"] == "edge"][0]
    sv = {s["id"]: s for s in r["sdwan"]["service"]}
    assert sorted(sv) == [1, 10] and "_isdb_names" not in str(r["sdwan"]), sorted(sv)
    assert r["sdwan_tpl"] == r["name"] and [s["id"] for s in r["app_sdwan"]["service"]] == [1, 2, 3, 10]
    under = [str(m["seq-num"]) for m in r["sdwan"]["members"] if m.get("zone") == "underlay"]
    assert sv[10]["priority-members"] == under[::-1]
print("OK  schakelaar SD-WAN app rules uit: geen O365-Teams/Vimeo, Local-Breakout ongewijzigd")

# a topology without the key (older saved settings) counts as off
_t = topo(False, one_wan=False); _t.pop("sdwan_app_rules")
_r = [x for x in ft.build_plan(_t, ORCH)["roles"] if x["kind"] == "edge"][0]
assert sorted(s["id"] for s in _r["sdwan"]["service"]) == [1, 10]
print("OK  SD-WAN app rules standaard uit (ook zonder sleutel in oude instellingen)")

# logs to FortiManager: the system template's "this FortiManager" never reached the FortiGates (empty
# 'config log fortianalyzer setting'); every role gets it as a CLI template, exactly as it works on the lab
for ver in ("8.0", "7.6"):
    tv = dict(topo(True), os_ver=ver)
    pl = ft.build_plan(tv, ORCH)
    calls = [(c["method"], c["url"], c["data"]) for c in fmgapply.plan_calls(tv, pl)]
    made, grp = cli_names(calls, tv["adom"])
    for r in pl["roles"]:
        name = f"{r['name']}_98-Logging"
        assert name in made and name in grp, (ver, r["name"], made)
        text = dict((n, t) for n, t, _ in r["cli"])[name]
        assert text == ("config log fortianalyzer setting\n    set status enable\n    set server \"10.0.0.5\"\n"
                        "    set certificate-verification disable\n    set upload-option realtime\n"
                        "    set reliable enable\nend\n"), text
tn = topo(True); tn["fmgr"]["ip"] = ""                               # no FortiManager address: no logging template
assert not any(n.endswith("_98-Logging") for r in ft.build_plan(tn, ORCH)["roles"] for n, _, _ in r["cli"])
print("OK  logs naar FortiManager via een CLI-template op elke FortiGate (hubs en spokes, 7.6 en 8.0)")
