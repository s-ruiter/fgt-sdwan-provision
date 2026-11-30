"""Unit tests: image upload/extract, Day-0 cloud-init (MIME + ISO), Proxmox client against the fake API.
Run: python tests/test_day0_units.py"""
import email
import io
import os
import struct
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import cloudinit, images, model
import labuplink  # noqa: E402,F401  (fills in the lab uplink: it has no default)
from app.pve import Pve, PveError
from tests import fake_proxmox

TOKEN = "A1B2C3D4E5F6G7H8I9J0"


def fake_qcow2(gb=2):
    head = b"QFI\xfb" + struct.pack(">I", 3) + b"\0" * 16 + struct.pack(">Q", gb * 1024 ** 3)
    return head + b"\0" * 4096


def make_zip(name, inner):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(inner, fake_qcow2())
        z.writestr("README.txt", "x")
    return buf.getvalue()


def topo():
    t = model.merged({})
    t["dns_primary"] = "1.1.1.1"
    t["fmgr"].update(ip="10.0.0.5/24", gateway="10.0.0.1")
    for i, d in enumerate(t["hubs"] + t["edges"]):
        d["serial"] = f"FGVMMLTM2600{i:04d}"
    t["hubs"][0]["wan1_gw"], t["hubs"][1]["wan1_gw"] = "100.127.200.1", "100.127.200.1"
    return t


def test_images():
    with tempfile.TemporaryDirectory() as td:
        z = make_zip("x", "fortios.qcow2")
        meta = images.save_upload(td, io.BytesIO(z), "FGT_VM64_KVM-v8.0.0-build0123-FORTINET.out.kvm.zip", "fgt")
        import hashlib
        assert meta["sha256"] == hashlib.sha256(z).hexdigest() and meta["virtual_gb"] == 2
        assert meta["version"] == "8.0.0" and meta["build"] == "0123" and meta["qcow2"] == "fortios.qcow2"
        got = images.get_image(td, meta["id"])
        assert Path(got["path"]).exists() and images.qcow2_virtual_size(got["path"]) == 2 * 1024 ** 3
        assert not list(Path(got["path"]).parent.glob("*.zip")), "zip moet na uitpakken weg zijn"
        for args, msg in ((("fmg", "FGT_VM64_KVM-v8.0.0-build1.zip"), "FortiGate image"),
                          (("fgt", "notes.txt"), "only .zip"),):
            try:
                images.save_upload(td, io.BytesIO(z), args[1], args[0])
                raise AssertionError("moest falen")
            except images.ImageError as e:
                assert msg in str(e), e
        try:
            images.save_upload(td, io.BytesIO(b"not a qcow2" * 10), "fmg.qcow2", "fmg")
            raise AssertionError("moest falen")
        except images.ImageError as e:
            assert "not a valid qcow2" in str(e)
        assert len(images.list_images(td)) == 1, "mislukte uploads mogen niets achterlaten"
        m2 = images.save_upload(td, io.BytesIO(make_zip("x", "fmg.qcow2")), "FMG_VM64_KVM-v7.4.1-build1.out.kvm.zip", "fmg")
        assert m2["warnings"] and "7.6.x and 8.0.x" in m2["warnings"][0]
        images.delete_image(td, meta["id"])
        assert len(images.list_images(td)) == 1
    print("OK  images: zip uitpakken, sha256, versie, rol-controle, ongeldige qcow2/zip, versie-waarschuwing, delete")


def test_cloudinit():
    t = topo()
    hub, edge = t["hubs"][0], t["edges"][0]
    cli = cloudinit.fgt_cli(hub, t, 'p"w\\d')
    assert 'set password "p\\"w\\\\d"' in cli and f"set hostname {hub['name']}" in cli
    assert "set allowaccess ping https ssh fgfm" in cli and 'set fmg "10.0.0.5"' in cli and "set mode static" in cli
    assert cloudinit.fgt_cli(edge, t, "x")  # dhcp variant renders
    assert "set mode dhcp" in cloudinit.fgt_cli(edge, t, "x")
    for bad in ("short", "abc; config system admin", "AAAAAAAAAA\nexecute shutdown", "A" * 65, ""):
        try:
            cloudinit.build_user_data(cli, bad)
            raise AssertionError("token moest geweigerd worden: " + repr(bad))
        except ValueError:
            pass
    try:
        cloudinit.fgt_cli(hub, t, "a\nb")
        raise AssertionError("newline in wachtwoord")
    except ValueError:
        pass
    ud = cloudinit.build_user_data(cli, TOKEN, "mime")
    msg = email.message_from_string(ud)
    parts = {p.get_filename(): p.get_payload() for p in msg.get_payload()}
    assert msg.get_content_type() == "multipart/mixed" and set(parts) == {"config.txt", "license.txt"}
    assert parts["license.txt"].strip() == f"LICENSE-TOKEN: {TOKEN}" and parts["config.txt"] == cli
    assert f"execute vm-license {TOKEN}" in cloudinit.build_user_data(cli, TOKEN, "cli")
    assert cloudinit.build_user_data(cli, None, "mime") == cli
    with tempfile.TemporaryDirectory() as td:
        iso = Path(td) / "d.iso"
        cloudinit.build_config_drive(ud, iso)
        label, back = cloudinit.read_config_drive(iso)
        assert label == "config-2" and back == ud
    masked = cloudinit.mask(ud, TOKEN, 'p"w\\d')
    assert TOKEN not in masked and "********" in masked
    fm = cloudinit.fmg_cli(t, "Adm1n!")
    assert "set ip 10.0.0.5 255.255.255.0" in fm and "config system admin user" in fm and "set gateway 10.0.0.1" in fm
    assert cloudinit.build_user_data(cli, TOKEN).rstrip().endswith(f"execute vm-license {TOKEN}"), "default moet cli zijn"
    assert model.DEFAULTS["pve"]["license_mode"] == "cli"
    # FortiManager Day-0: port1 forced to static (a new FMG VM can sit on DHCP and then ignores `set ip` alone); interface
    # before the route so the gateway is inside the port's subnet. The SSH path keeps the address change last (session drops).
    t2 = model.merged({})
    t2["fmgr"].update(ip="10.10.106.11/24", gateway="10.10.106.1", name="fmg")
    d0_probe = cloudinit.fmg_cli(t2, "Pw-123456")
    d0 = d0_probe.splitlines()
    assert d0.count("set mode static") == 1 and d0.index("set mode static") < d0.index("set ip 10.10.106.11 255.255.255.0"), d0
    assert d0.index("config system interface") < d0.index("config system route") and "set gateway 10.10.106.1" in d0, d0
    # FortiManager Day-0: port1 forced to static (a new FMG VM can sit on DHCP and then ignores `set ip` alone); interface
    # before the route so the gateway is inside the port's subnet. The SSH path keeps the address change last (session drops).
    t2 = model.merged({})
    t2["fmgr"].update(ip="10.10.106.11/24", gateway="10.10.106.1", name="fmg")
    d0_probe = cloudinit.fmg_cli(t2, "Pw-123456")
    d0 = d0_probe.splitlines()
    assert d0.count("set mode static") == 1 and d0.index("set mode static") < d0.index("set ip 10.10.106.11 255.255.255.0"), d0
    assert d0.index("config system interface") < d0.index("config system route") and "set gateway 10.10.106.1" in d0, d0
    # FortiManager admin needs rpc-permit read-write (factory: none -> JSON-RPC login answers -11); FortiGates must not get it
    assert "set rpc-permit read-write" in d0_probe and "set rpc-permit" not in cloudinit.fgt_cli(t2["hubs"][0], t2, "Pw-123456")
    from app import bootstrap
    ssh = bootstrap.fmg_network_lines(t2)
    assert "set mode static" in ssh and ssh.index("config system route") < ssh.index("config system interface"), ssh
    assert ssh.index("set mode static") < ssh.index("set ip 10.10.106.11 255.255.255.0")
    assert bootstrap.fmg_api_lines("apiadmin") == ["config system admin user", 'edit "apiadmin"', "set rpc-permit read-write", "next", "end"]
    print("OK  cloud-init: cli-default (execute vm-license als laatste regel), MIME optioneel (config.txt + LICENSE-TOKEN), ISO label config-2 round-trip, quoting, token-validatie, masking, FMG-CLI")


def test_pve_client():
    fake_proxmox.reset()
    srv = fake_proxmox.start(8097)
    try:
        p = Pve("http://127.0.0.1:8097", "root@pam!t", "secret")
        c = p.check()
        assert c["version"] == "9.0.3" and c["import_storages"] == ["local"] and c["iso_storages"] == ["local"]
        assert c["image_storages"] == ["local-lvm"] and p.bridges("pve1") == ["vmbr0", "vmbr1"]
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "a.iso"
            data = os.urandom(3 * 1024 * 1024 + 17)
            f.write_bytes(data)
            seen = []
            p.wait_task("pve1", p.upload("pve1", "local", f, "a.iso", "iso", lambda fr, bps: seen.append(fr)))
            assert fake_proxmox.STATE["uploads"]["local:iso/a.iso"] == data, "upload moet byte-voor-byte aankomen"
            assert seen and seen[-1] == 1.0
        bad = Pve("http://127.0.0.1:8097", "root@pam!t", "secret")
        try:
            bad._req("GET", "/does/not/exist")
            raise AssertionError
        except PveError as e:
            assert e.status == 501
        p.delete_volume("pve1", "local", "local:iso/a.iso")
        assert "local:iso/a.iso" not in fake_proxmox.STATE["uploads"]
    finally:
        srv.shutdown()
    print("OK  Proxmox-client: check (PVE 9, import/iso/images storages), 3 MB streaming upload byte-voor-byte, delete, fouten")


def test_pve_perm_warning():
    fake_proxmox.reset()
    srv = fake_proxmox.start(8097)
    try:
        p = Pve("http://127.0.0.1:8097", "root@pam!t", "secret")
        assert "warning" not in p.check()
        fake_proxmox.STATE["storage_hidden"] = True                     # token without Datastore.Audit: sees nothing
        w = p.check()["warning"]
        assert "Datastore.Audit" in w and "Privilege Separation" in w and "PVEAdmin" in w, w
        fake_proxmox.STATE["storage_hidden"] = False
        fake_proxmox.STATE["no_import"] = True                          # storages visible, none with content import
        w = p.check()["warning"]
        assert "content type 'import'" in w and "sees no storage" not in w, w
    finally:
        srv.shutdown()
    print("OK  Proxmox-check: token zonder storage-rechten krijgt een eigen melding (Datastore.Audit / Privilege Separation)")


def test_pve_lxc():
    fake_proxmox.reset()
    srv = fake_proxmox.start(8097)
    try:
        p = Pve("http://127.0.0.1:8097", "root@pam!t", "secret")
        params = {"vmid": 130, "hostname": "wan-emu", "ostemplate": "local:vztmpl/debian-13.tar.zst", "tags": "fgt-sdwan",
                  "net0": "name=eth0,bridge=vmbr0,tag=106,ip=10.10.106.250/24,gw=10.10.106.1",
                  "ssh-public-keys": "ssh-ed25519 AAAA x"}
        try:                                           # like Proxmox: the template volume must exist on the storage
            p.wait_task("pve1", p.create_ct("pve1", params))
            raise AssertionError("CT created without a template")
        except PveError as e:
            assert "does not exist" in str(e), e
        fake_proxmox.STATE["uploads"]["local:vztmpl/debian-13.tar.zst"] = b"x"
        p.wait_task("pve1", p.create_ct("pve1", params))
        ct = fake_proxmox.STATE["cts"]["130"]
        assert ct["params"]["ostemplate"].startswith("local:vztmpl/") and ct["params"]["ssh-public-keys"] == "ssh-ed25519 AAAA x"
        found = p.find_cts("fgt-sdwan")
        assert [(c["vmid"], c["name"]) for c in found] == [(130, "wan-emu")] and p.find_vms("fgt-sdwan") == []
        p.set_ct_config("pve1", 130, {"net0": "name=eth0,bridge=vmbr0,tag=106,ip=10.10.106.251/24,gw=10.10.106.1"})
        assert ct["params"]["net0"].endswith("ip=10.10.106.251/24,gw=10.10.106.1")
        fake_proxmox.STATE["fail_ct_start"] = ["lxc-start: 130: network.c: instantiate_veth: 179 Operation not supported",
                                               "lxc-start: 130: The container failed to start.", "TASK ERROR: startup failed"]
        try:                                           # a failed task carries the end of its Proxmox task log
            p.wait_task("pve1", p.start_ct("pve1", 130))
            raise AssertionError("expected PveError")
        except PveError as e:
            assert "startup for container '130' failed" in str(e) and "instantiate_veth" in str(e), e
        fake_proxmox.STATE["fail_ct_start"] = None
        p.wait_task("pve1", p.start_ct("pve1", 130))
        assert p.ct_status("pve1", 130) == "running"
        p.wait_task("pve1", p.stop_ct("pve1", 130))
        assert p.ct_status("pve1", 130) == "stopped"
        p.wait_task("pve1", p.delete_ct("pve1", 130))
        assert "130" not in fake_proxmox.STATE["cts"] and ("DELETE", "/nodes/pve1/lxc/130") in fake_proxmox.STATE["calls"]
        assert fake_proxmox.STATE["ct_delete_params"] == {"purge": "1", "force": "1"}
    finally:
        srv.shutdown()
    print("OK  Proxmox-client LXC: aanmaken, vinden op tag (los van VM's), config, start/stop/status, verwijderen")


def test_ct_template():
    """The CT template (fixed: debian-13-standard) is fetched from the Proxmox appliance index when the storage lacks it,
    like `pveam download`; a newer/older local debian-13-standard is used as is; no rights = clear message."""
    from app.wanemu.setup import WanEmuError, ensure_template
    fake_proxmox.reset()
    srv = fake_proxmox.start(8097)
    try:
        p = Pve("http://127.0.0.1:8097", "root@pam!t", "secret")
        p.poll = 0.01
        t = model.merged({}); t["pve"]["node"] = "pve1"
        log = []
        emit = lambda step, st, msg: log.append(msg)
        vol = ensure_template(p, t, emit)
        assert vol == "local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst", vol     # newest debian-13 in the index
        assert vol in fake_proxmox.STATE["uploads"] and t["wanemu"]["template"] == vol
        assert any("downloading" in m for m in log), log
        n = sum(1 for c in fake_proxmox.STATE["calls"] if c == ("POST", "/nodes/pve1/aplinfo"))
        assert ensure_template(p, t, emit) == vol and n == 1 and \
            sum(1 for c in fake_proxmox.STATE["calls"] if c == ("POST", "/nodes/pve1/aplinfo")) == 1   # present: no download

        fake_proxmox.reset()                                           # only another debian-13-standard on the storage
        fake_proxmox.STATE["uploads"]["local:vztmpl/debian-13-standard_13.0-1_amd64.tar.zst"] = b"x"
        fake_proxmox.STATE["uploads"]["local:vztmpl/debian-13-standard_13.9-1_arm64.tar.zst"] = b"x"   # other arch: no
        t = model.merged({}); t["pve"]["node"] = "pve1"
        assert ensure_template(p, t, emit) == "local:vztmpl/debian-13-standard_13.0-1_amd64.tar.zst"
        assert ("POST", "/nodes/pve1/aplinfo") not in fake_proxmox.STATE["calls"]

        fake_proxmox.reset()
        fake_proxmox.STATE["aplinfo_denied"] = True                    # token without Datastore.AllocateTemplate
        t = model.merged({}); t["pve"]["node"] = "pve1"
        try:
            ensure_template(p, t, emit)
            raise AssertionError("expected WanEmuError")
        except WanEmuError as e:
            assert "pveam download local debian-13-standard_13.1-2_amd64.tar.zst" in str(e) and \
                "Datastore.AllocateTemplate" in str(e), e
    finally:
        srv.shutdown()
    print("OK  CT-template: ontbreekt -> download uit de Proxmox-index (nieuwste debian-13), lokaal aanwezig -> gebruikt, geen rechten -> duidelijke melding")


if __name__ == "__main__":
    test_images()
    test_cloudinit()
    test_pve_client()
    test_pve_lxc()
    test_pve_perm_warning()
    test_ct_template()
    print("alle day-0 unit-tests geslaagd")

# central-management pinned to wan1: an SD-WAN rule (Local-Breakout wan2 first) must not move the FortiManager
# tunnel to wan2 in the middle of an install (the source address changes, FortiManager waits ~15 min per task)
from app import model as _m  # noqa: E402
from app.bootstrap import fgt_network_lines as _fnl  # noqa: E402
_t = _m.merged({})
_t["fmgr"].update(ip="10.10.106.251/24", gateway="10.10.106.1")
for _d in _t["hubs"] + _t["edges"]:
    _l = _fnl(_d, _t)
    _cm = _l[_l.index("config system central-management"):]
    _cm = _cm[:_cm.index("end")]
    assert "set interface-select-method specify" in _cm and f'set interface "{_d["wan1_intf"]}"' in _cm, (_d["name"], _cm)
    assert _cm.index("set interface-select-method specify") < _cm.index(f'set interface "{_d["wan1_intf"]}"')
print("OK  Day-0: central-management via wan1 (interface-select-method specify)")

# the FortiManager kept 'auto' in its (model) device database and pushed it over the Day-0 pin at autolink; the pin
# is now also in FortiManager: the device database of each model device and every FortiGate's management CLI template
from app import fmgtemplates as _ft, fmg as _fm  # noqa: E402
for _pe in (None, 1):
    _cli = _ft.mgmt_cli({"wan1_intf": "port1", "name": "x"}, _pe)
    _cm = _cli[_cli.index("config system central-management"):]
    _cm = _cm[:_cm.index("end")]
    assert "set interface-select-method specify" in _cm and 'set interface "port1"' in _cm, _cli
    assert (f"set vrf-select {_pe}" in _cm) == bool(_pe), _cli


class _F:
    dry = False
    def __init__(self, fail=False): self.calls, self.fail = [], fail
    def call(self, m, url, data=None, **kw):
        if self.fail:
            raise _fm.FmgError("refused")
        self.calls.append((m, url, data))
        return {"data": None}


_f, _ev = _F(), []
_fm.pin_fmg_link(_f, "site1-1", "port1", lambda s, st, msg: _ev.append((st, msg)))
assert _f.calls == [("update", "/pm/config/device/site1-1/global/system/central-management",
                     {"interface-select-method": "specify", "interface": ["port1"]})], _f.calls
_ev.clear()
_fm.pin_fmg_link(_F(fail=True), "site1-1", "port1", lambda s, st, msg: _ev.append((st, msg)))   # refused: a warning only
assert _ev and _ev[0][0] == "warn", _ev
assert "pin_fmg_link(" in __import__("inspect").getsource(_fm)[__import__("inspect").getsource(_fm).index("ensure_vm_ports(fmg, d"):][:400]
print("OK  FortiManager-verbinding vast op wan1 ook in de FortiManager (device-DB + beheer-CLI-template)")
