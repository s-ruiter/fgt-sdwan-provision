"""Turns a plan (app/fmgtemplates.py) into the ordered FortiManager JSON-RPC calls and runs them.

All calls are idempotent upserts (`set`/`replace`/`update`) on objects that belong to the ADOM this tool created.
Paths follow the user's Postman collection (s-ruiter/sdwan-fmg-provision); they are NOT verified against a real
FortiManager 8.0 yet.
"""
import copy

from .fmg import FmgError
from .fmgtemplates import APPS_SUFFIX

PKG_SETTINGS = {"central-nat": 0, "consolidated-firewall-mode": 0, "fwpolicy-implicit-log": 0,
                "fwpolicy6-implicit-log": 0, "ngfw-mode": 0}
BLUEPRINT_PLATFORM = "FortiGate-VM64-KVM"
# FortiManager's predefined metadata variable for the number of FortiGate-VM interfaces (factory default 1);
# every FortiGate-VM in this design has 6 interfaces (user decision), see also provision_vms.MIN_FGT_NICS.
VM_INTERFACE_NUMBER = 6


def plan_calls(topo, plan, devices=True):
    """-> list of dicts(stage, method, url, data, ignore_exists)

    devices=False ('Alleen FortiManager'): there are no (model) devices yet, so nothing refers to a device: device
    groups stay empty, metadata variables and IP pools get no per-device mapping. A later run with devices fills them."""
    adom = topo["adom"]
    base = f"/pm/config/adom/{adom}"
    calls = []

    def add(stage, method, url, data, ignore=False, soft=False):
        calls.append({"stage": stage, "method": method, "url": url, "data": data, "ignore": ignore, "soft": soft})

    roles = plan["roles"]

    def ver(v):
        return tuple(int(x) for x in str(v).split(".")[:2])

    def clis(r):
        """The role's CLI templates the ADOM version supports (some exist only from a FortiOS version on)."""
        need = r.get("cli_min_ver", {})
        return [c for c in r["cli"] if c[0] not in need or ver(topo.get("os_ver", "8.0")) >= ver(need[c[0]])]
    group = lambda r: r["name"].lower()
    scope = lambda names: [{"name": n, "vdom": "root"} for n in names]
    # metadata variables are DEVICE-level: FortiManager shows/uses the per-device value only for vdom "global"
    # (a "root" mapping is stored and returned by the API, but the device's metadata view stays empty; FMG 8.0.2)
    dev_scope = lambda names: [{"name": n, "vdom": "global"} for n in names]

    # 1. device groups (+ members)
    for r in roles:
        add("Device groups", "set", f"/dvmdb/adom/{adom}/group", [{"name": group(r), "os_type": "fos"}])
        if devices:
            add("Device groups", "add", f"/dvmdb/adom/{adom}/group/{group(r)}/object member", scope(r["devices"]), ignore=True)

    # 2. metadata variables with the value per device
    for v, vals in sorted(plan["variables"].items()):
        body = {"name": v}
        if devices:
            body["dynamic_mapping"] = [{"_scope": dev_scope([d]), "value": str(val)} for d, val in sorted(vals.items())]
        add("Metadata variables", "set", f"{base}/obj/fmg/variable/{v}", body)
    # update (not set): keep FortiManager's own description of this predefined variable; soft: older FMGs lack it
    add("Metadata variables", "update", f"{base}/obj/fmg/variable/vm_interface_number",
        {"name": "vm_interface_number", "value": str(VM_INTERFACE_NUMBER)}, soft=True)

    # 3. system template (DNS, time zone + NTP, admin, logging to this FortiManager)
    dns1, dns2 = plan["dns"]
    add("System template", "set", f"/pm/devprof/adom/{adom}/", [{"name": "Basic-Settings", "type": "devprof"}])
    add("System template", "set", f"{base}/devprof/Basic-Settings/device/profile/setting", {"enabled-pages": ["dns", "ntp", "admin", "log"]})
    # time zone Europe/Amsterdam (a FortiManager datasource: the zone name in a list) and NTP via FortiGuard;
    # field names and values as FMG 8.0.2 stores them (tests/probe_fmg_devprof_time.py)
    add("System template", "set", f"{base}/devprof/Basic-Settings/system/global",
        {"admintimeout": 480, "admin-scp": 1, "timezone": ["Europe/Amsterdam"]})
    add("System template", "update", f"{base}/devprof/Basic-Settings/system/ntp", {"ntpsync": "enable", "type": "fortiguard"})
    dns = {"primary": dns1, "protocol": ["cleartext"]}     # FortiOS 8.0 default = DoT to globalsdns.fortinet.net
    if dns2:
        dns["secondary"] = dns2
    add("System template", "set", f"{base}/devprof/Basic-Settings/system/dns", dns)
    # logs to this FortiManager, real-time (GUI: Log Settings > Send logs to FortiAnalyzer/FortiManager > This
    # FortiManager). Field names as FMG 8.0.2 stores them; soft: a FortiManager without FortiAnalyzer features may
    # refuse it, which must not stop the deployment
    add("System template", "update", f"{base}/devprof/Basic-Settings/device/profile/fortianalyzer", {"target": "this-fmg"}, soft=True)
    add("System template", "update", f"{base}/devprof/Basic-Settings/log/fortianalyzer/setting", {"upload-option": "realtime"}, soft=True)

    # 4. SD-WAN templates (native) + static route templates
    # spokes with two WANs: <role> (without) and <role>-Apps (with the O365-Teams / Vimeo rules), both always, so the
    # other one can be chosen later in FortiManager; the template group holds the one picked (role["sdwan_tpl"])
    tpls = [(r["name"], r["sdwan"]) for r in roles]
    tpls += [(r["name"] + APPS_SUFFIX, r["app_sdwan"]) for r in roles if r.get("app_sdwan")]
    add("SD-WAN templates", "set", f"/pm/wanprof/adom/{adom}/", [{"name": n, "type": "wanprof"} for n, _ in tpls])
    for name, sd in tpls:
        for method, url, data in sdwan_calls(base, name, sd):
            add("SD-WAN templates", method, url, data)
    for r in roles:
        add("Static-route templates", "set", f"/pm/template/_router_static/adom/{adom}/",
            [{"name": f"Underlay-{r['name']}", "type": "template", "template setting": {"stype": "_router_static", "widgets": ["_router_static"]}}])
        add("Static-route templates", "set", f"{base}/template/_router_static/Underlay-{r['name']}/router/static/", r["static"])

    # 5. interfaces, addresses, pools
    ifs = sorted({i for r in roles for i in r["dyn_ifaces"]})
    for i in ifs:
        add("Interfaces and addresses", "set", f"{base}/obj/dynamic/interface/{i}",
            {"name": i, "description": i, "single-intf": 1, "default-mapping": 1, "defmap-intf": i, "color": 2})
    seen = set()
    for r in roles:
        for a in r["addresses"]:
            if a["name"] not in seen:
                seen.add(a["name"])
                add("Interfaces and addresses", "set", f"{base}/obj/firewall/address/{a['name']}", a)
    pools = {}
    for r in roles:
        for dn, rows in r["ippool_map"].items():
            for name, vals in rows:
                pools.setdefault(name, []).append((dn, vals))
    for name, lst in pools.items():
        body = {"name": name, "type": "overload", "startip": lst[0][1]["startip"], "endip": lst[0][1]["endip"]}
        if devices:
            body["dynamic_mapping"] = [{"_scope": scope([dn]), "startip": v["startip"], "endip": v["endip"]} for dn, v in lst]
        add("Interfaces and addresses", "set", f"{base}/obj/firewall/ippool/{name}", body)

    # 6. policy packages
    add("Policy packages", "set", f"/pm/pkg/adom/{adom}",
        [{"name": r["name"], "package settings": PKG_SETTINGS, "scope member": [{"name": group(r)}], "type": "pkg"} for r in roles])
    for r in roles:
        add("Policy packages", "set", f"{base}/pkg/{r['name']}/firewall/policy/", r["policies"])

    # 7. CLI templates + CLI template groups
    for r in roles:
        for name, text, vs in clis(r):
            add("CLI templates", "set", f"{base}/obj/cli/template/{name}",
                {"name": name, "description": f"SD-WAN multi-VRF {r['name']} (fgt-sdwan-provision)", "position": "post-vdom-copy",
                 "provision": "disable", "script": text + "\n", "type": "cli", "variables": vs})
        add("CLI templates", "set", f"{base}/obj/cli/template-group/{r['name']}",
            {"name": r["name"], "member": [n for n, _, _ in clis(r)]})

    # 8. provisioning template groups, scoped to the device group
    for r in roles:
        add("Template groups", "set", f"/pm/tmplgrp/adom/{adom}", dict(tmplgrp(r), **{"scope member": []}))
        add("Template groups", "update", f"/pm/tmplgrp/adom/{adom}",
            [{"name": r["name"], "type": "tmplgrp", "scope member": [{"name": group(r), "is group": 1}]}])

    # 9. blueprints
    for r in roles:
        add("Blueprints", "set", f"{base}/obj/fmg/device/blueprint/{r['name']}",
            {"name": r["name"], "dev-group": group(r), "prov-type": "template-group", "template-group": r["name"],
             "pkg": r["name"], "platform": BLUEPRINT_PLATFORM, "vm-log-disk": 1})
    order = ["Device groups", "Metadata variables", "System template", "Interfaces and addresses", "SD-WAN templates",
             "Static-route templates", "Policy packages", "CLI templates", "Template groups", "Blueprints"]
    return sorted(calls, key=lambda c: order.index(c["stage"]))      # stable: keeps order within a stage


def resolve_isdb(names, plan, why=""):
    """Keep the spoke rules' fixed internet-service names that the FortiManager has (exact, in the given order); a
    missing name is left out with a warning, a rule with none left is dropped. names=[] (list not available): those
    rules dropped. Returns warnings. Removes every '_isdb_names'."""
    have = set(names or [])
    warns, skipped_all = [], False
    for r, key in ((r, k) for r in plan["roles"] for k in ("sdwan", "app_sdwan") if k in r):
        sv = r[key].get("service", [])
        keep = []
        for row in sv:
            want = row.pop("_isdb_names", None)
            if want is None:
                keep.append(row)
                continue
            if not have:
                skipped_all = True
                continue
            hit = [n for n in want if n in have]
            miss = [n for n in want if n not in have]
            if not hit:
                w = f"{row['name']}: none of {', '.join(want)} known to the FortiManager (SD-WAN rule skipped)"
            elif miss:
                w = f"{row['name']}: {', '.join(miss)} not known to the FortiManager (left out of the SD-WAN rule)"
            else:
                w = None
            if w and w not in warns:
                warns.append(w)
            if hit:
                keep.append(dict(row, **{"internet-service": "enable", "internet-service-name": hit}))
        if sv:
            r[key]["service"] = keep
    if skipped_all:
        warns.insert(0, "SD-WAN rules with internet services skipped: the FortiManager's internet-service list is not "
                     "available" + (f" ({why})" if why else " (empty: FortiGuard ISDB not downloaded?)"))
    return warns


def sdwan_calls(base, role, sdwan):
    """[(method, url, data)] that write one SD-WAN template (the ADVPN zone settings separately, as FMG wants them)."""
    body = copy.deepcopy(sdwan)
    advpn = {}
    for z in body.get("zone", []):
        for k in ("advpn-select", "advpn-health-check"):
            if k in z:
                advpn.setdefault(z["name"], {})[k] = z.pop(k)
    if not any(z["name"] == "virtual-wan-link" for z in body.get("zone", [])):
        body.setdefault("zone", []).insert(0, {"name": "virtual-wan-link"})   # reserved zone: FMG refuses to delete it
    out = [("update", f"{base}/wanprof/{role}/system/sdwan", body)]
    out += [("update", f"{base}/wanprof/{role}/system/sdwan/zone/{z}", v) for z, v in advpn.items()]
    return out


def isdb_names(fmg, topo):
    """(names, why): the internet-service names the FortiManager has; ([], reason) when not readable."""
    try:
        # the ISDB entries are built-in (reserved) objects: FMG 8.0.2 returns them only with option "get reserved"
        # (without it: 0 of 1773 entries)
        rows = fmg.call("get", f"/pm/config/adom/{topo['adom']}/obj/firewall/internet-service-name",
                        fields=["name"], option=["get reserved"]).get("data") or []
        return [x["name"] for x in rows if isinstance(x, dict) and x.get("name")], ""
    except FmgError as e:
        return [], f"not readable: {e}"


def tmplgrp(r, sdwan_tpl=None):
    """The provisioning template group of a role (without its scope), with SD-WAN template sdwan_tpl."""
    return {"name": r["name"], "type": "tmplgrp",
            "template group setting": {"description": "", "cliprofs": [r["name"]], "wtpprofs": [], "fspprofs": [], "fxtprofs": [],
                                       "templates": ["1__Basic-Settings", f"4-2__Underlay-{r['name']}",
                                                     f"5__{sdwan_tpl or r.get('sdwan_tpl') or r['name']}"]}}


def apply_app_rules(fmg, topo, plan, emit, step="app_rules"):
    """Phase 2: switch the template groups of the roles held back in phase 1 to their SD-WAN template <role>-Apps
    (written with the other templates already). The group's scope is left as it is. Returns the role names."""
    roles = [r for r in plan["roles"] if r.get("deferred_apps")]
    for r in roles:
        fmg.call("update", f"/pm/tmplgrp/adom/{topo['adom']}", [tmplgrp(r, r["name"] + APPS_SUFFIX)])
        r["sdwan_tpl"] = r["name"] + APPS_SUFFIX
    return [r["name"] for r in roles]


def apply_plan(fmg, topo, plan, emit, step="templates", devices=True):
    why = ""
    if fmg.dry:
        names = None
    else:
        names, why = isdb_names(fmg, topo)
    if names is None:                                    # dry run: nothing is looked up, the demo rules are left out
        for r, key in ((r, k) for r in plan["roles"] for k in ("sdwan", "app_sdwan") if k in r):
            r[key]["service"] = [x for x in r[key].get("service", []) if "_isdb_names" not in x]
        emit(step, "running", "dry run: the SD-WAN rules with internet services are checked with the FortiManager at deployment")
    else:
        for w in resolve_isdb(names, plan, why):
            emit(step, "warn", w)
        used = sorted({n for r in plan["roles"] for k in ("sdwan", "app_sdwan") for x in r.get(k, {}).get("service", [])
                       for n in x.get("internet-service-name", [])})
        if used:
            emit(step, "running", f"SD-WAN rules: internet services {', '.join(used)}")
    calls = plan_calls(topo, plan, devices)
    stages = []
    for c in calls:
        if c["stage"] not in stages:
            stages.append(c["stage"])
    done = 0
    for st in stages:
        n = 0
        for c in (x for x in calls if x["stage"] == st):
            try:
                fmg.call(c["method"], c["url"], c["data"])
            except FmgError as e:
                low = str(e).lower()
                if c["ignore"] and ("exist" in low or "duplicate" in low):
                    pass
                elif c.get("soft"):
                    emit(step, "warn", f"{st}: {e}")
                else:
                    raise FmgError(f"{st}: {e}")
            n += 1
        done += n
        emit(step, "running", f"{st}: {n} call(s){' [dry-run]' if fmg.dry else ''}")
    for w in plan["warnings"]:
        emit(step, "warn", w)
    return done
