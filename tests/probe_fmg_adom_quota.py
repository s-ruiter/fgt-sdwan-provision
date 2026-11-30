"""Read-only probe of a real FortiManager: how an ADOM stores its log disk quota (GUI: System Settings > ADOMs >
Edit > Disk Utilization), with the allowed values and the total log disk. Asks the password itself; changes nothing.
  .venv/bin/python tests/probe_fmg_adom_quota.py <fmg-ip> [admin] [adom ...]   (adoms default: root SDWAN)"""
import getpass
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.fmg import Fmg, FmgError  # noqa: E402

host = sys.argv[1]
user = sys.argv[2] if len(sys.argv) > 2 else "admin"
adoms = sys.argv[3:] or ["root", "SDWAN"]
fmg = Fmg(host, user, getpass.getpass(f"wachtwoord voor {user}@{host}: "))
fmg.login()
KEYS = ("log", "quota", "retention", "disk")
try:
    for adom in adoms:
        print(f"\n== /dvmdb/adom/{adom}")
        try:
            data = fmg.call("get", f"/dvmdb/adom/{adom}").get("data") or {}
            print(json.dumps({k: v for k, v in data.items() if any(x in k.lower() for x in KEYS)}, indent=1))
        except FmgError as e:
            print("  niet leesbaar:", e)
    print("\n== syntax /dvmdb/adom")
    try:
        syn = fmg.call("get", "/dvmdb/adom", option="syntax").get("data", {})
        attrs = next(iter(syn.values()), {}).get("attr", {}) if isinstance(syn, dict) else {}
        for k, a in attrs.items():
            if any(x in k.lower() for x in KEYS):
                print(f"  {k}: type={a.get('type')} opts={a.get('opts')} min={a.get('min')} max={a.get('max')} unit={a.get('unit')}")
    except FmgError as e:
        print("  syntax niet leesbaar:", e)
    for url in ("/cli/global/system/log/settings", "/cli/global/system/locallog/disk/setting"):
        print(f"\n== {url}")
        try:
            data = fmg.call("get", url).get("data") or {}
            print(json.dumps({k: v for k, v in data.items() if any(x in k.lower() for x in KEYS + ("size", "max"))}, indent=1)[:1500])
        except FmgError as e:
            print("  niet leesbaar:", e)
    print("\n== /sys/status (schijf)")
    st = fmg.call("get", "/sys/status").get("data") or {}
    print(json.dumps({k: v for k, v in st.items() if any(x in k.lower() for x in ("disk", "storage", "log"))}, indent=1))
finally:
    fmg.logout()
