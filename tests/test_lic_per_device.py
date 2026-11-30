"""Licence source per device: FortiFlex or a licence file, chosen on the Licenses page. A device without its own
choice follows the default (the old single mode, so nothing changes after the update); 'all FortiFlex' / 'all
licence file' set the default and clear the per-device choices. A deployment mixes both: files for the one, FortiFlex
for the other. python tests/test_lic_per_device.py"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DATA_DIR"] = tempfile.mkdtemp()
from app import db, licfiles as lf, model  # noqa: E402

conn = db.connect(os.environ["DATA_DIR"])
assert lf.source(conn, "site1-1") == "fortiflex"                       # default as before
lf.set_mode(conn, "files")
assert lf.source(conn, "site1-1") == "files"                           # old single mode = the default
lf.set_source(conn, "site1-1", "fortiflex")
assert lf.source(conn, "site1-1") == "fortiflex" and lf.source(conn, "site1-2") == "files"
assert lf.sources(conn) == {"site1-1": "fortiflex"}
try:
    lf.set_source(conn, "site1-1", "magic")
    raise AssertionError("must fail")
except ValueError:
    pass
try:
    lf.set_source(conn, "bad name!", "files")
    raise AssertionError("must fail")
except ValueError:
    pass
lf.set_all(conn, "fortiflex")                                          # 'all FortiFlex': default + per-device cleared
assert lf.get_mode(conn) == "fortiflex" and lf.sources(conn) == {} and lf.source(conn, "site1-1") == "fortiflex"
print("OK  bron per device: eigen keuze, anders de standaard; 'alles' zet de standaard en wist de keuzes")

# ---- API
from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402

c = TestClient(main.app)
assert c.put("/api/licenses/source/site1-2", json={"mode": "files"}).status_code == 200
j = c.get("/api/licenses").json()
assert j["mode"] == "fortiflex" and j["sources"] == {"site1-2": "files"}, j
assert c.put("/api/licenses/source/site1-2", json={"mode": "x"}).status_code == 422
assert c.put("/api/licenses/mode", json={"mode": "files"}).status_code == 200
assert c.get("/api/licenses").json()["sources"] == {}
c.put("/api/licenses/mode", json={"mode": "fortiflex"})
print("OK  API: bron per device zetten/lezen; 'alles' wist de keuzes per device")

# ---- a mixed deployment: site1-1 and the FortiManager from a file, the rest via FortiFlex
db.put_secret(conn, "fortiflex_user", "api")
db.put_secret(conn, "fortiflex_cfg", json.dumps({"enabled": True, "program": "P", "fmg_config": 1, "fgt_config": 2}))
for dev, fn in (("fmg", "FMG-VMTM24000001.lic"), ("site1-1", "FGVM08TM24000021.lic")):
    assert c.post(f"/api/licenses/{dev}", files={"file": (fn, b"-----BEGIN LICENSE-----\n")}).status_code == 200
    lf.set_source(conn, dev, "files")
t = model.merged({})
t["fmgr"].update(ip="10.10.106.11/24", gateway="10.10.106.1")
req = main.DeployReq(topology=t, fmg={"host": "10.10.106.11", "password": "Pw-12345!"}, scope="all",
                     bootstrap={"fmg": "day0", "fgt": "day0"}, secrets={"fgt_new_pw": "Pw-12345!"})
topo = model.merged(req.topology)
assert main._file_devices(topo, req) == {"fmg", "site1-1"}
flex = [d["name"] for d in main._flex_devices(topo, req, main._flex_cfg()[1])]
assert flex == ["site1-H1", "site1-H2", "site1-2", "site1-3"], flex                   # no FortiFlex for file devices
seen = {}


def fake_plan(topo_, r_):
    rows = [{"name": d["name"], "action": "use", "config_id": d["config_id"], "serial": ""}
            for d in main._flex_devices(topo_, r_, main._flex_cfg()[1])]
    seen["rows"] = [x["name"] for x in rows]
    return object(), rows


import app.fortiflex as ff  # noqa: E402
main._flex_plan = fake_plan
ff.resolve = lambda cl, rows, dry=True, folder="": {x["name"]: {"serial": f"FGVMSLTM2600{i:04d}", "token": f"TOK{i}ABCDEFGHIJKL"}
                                                     for i, x in enumerate(rows)}
log = main._licenses(topo, req, dry=False)
assert seen["rows"] == flex
assert topo["fmgr"]["serial"] == "FMG-VMTM24000001" and topo["edges"][0]["serial"] == "FGVM08TM24000021"
assert topo["hubs"][0]["serial"].startswith("FGVMSLTM2600") and req.secrets.fgt_tokens["site1-H1"].startswith("TOK")
assert "site1-1" not in req.secrets.fgt_tokens and not req.secrets.fmg_token
assert sum("licence file" in m for _, m in log) == 2 and len(log) == 6, log
assert set(main._licence_bytes(topo, req)) == {"fmg", "site1-1"}                     # only the file devices
assert main._licence_summary(4, 2) == ("ok", "6 licence(s): 4 via FortiFlex, 2 via licence files")
assert main._licence_summary(6, 0) == ("ok", "6 licence(s) via FortiFlex")
assert main._licence_summary(0, 6) == ("ok", "6 licence(s) via licence files")
assert main._licence_summary(0, 0)[0] == "skipped"
# validation per device: a file device needs its file (not a token), a FortiFlex device a token (not a file)
lf.delete(os.environ["DATA_DIR"], "site1-1")
assert main._licence_file_errors(topo, req) == ["site1-1: no licence file (Licenses page)"]
lf.set_source(conn, "site1-1", "fortiflex")
assert main._licence_file_errors(topo, req) == []
ssh = main.DeployReq(topology=t, fmg={"host": "10.10.106.11", "password": "Pw-12345!"}, scope="all",
                     bootstrap={"fmg": "ssh", "fgt": "day0"}, secrets={"fgt_new_pw": "Pw-12345!"})
assert any("Day-0" in e and "fmg" in e for e in main._licence_file_errors(topo, ssh))   # fmg on a file over SSH: no
print("OK  gemengde uitrol: bestanden waar gekozen, FortiFlex voor de rest; controle per device; samenvatting telt beide")

# ---- Lab: FortiFlex stays on as soon as it is set up (licences are matched by serial, file serials never match)
lf.set_all(conn, "files")
db.put_secret(conn, "fortiflex_password", "x")
assert main._lab_flex_mode() == "fortiflex"
print("OK  Lab: FortiFlex-licenties blijven beheerd, ook als de standaard licentiebestanden is")
