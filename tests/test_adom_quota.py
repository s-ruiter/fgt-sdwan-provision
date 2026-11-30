"""ADOM log disk quota (FMG 8.0.2: /dvmdb/adom/<name> log_disk_quota, in MB): on a FortiManager the tool sets up itself
root gets 2 GB (otherwise root holds all the log space) and the deployment ADOM 10 GB; on an existing FortiManager
only a newly created ADOM gets its quota, root is left alone. A refused quota is a warning, never fatal.
python tests/test_adom_quota.py"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
from app import fmg as fm  # noqa: E402
from app.fmg import FmgError  # noqa: E402

assert fm.ROOT_LOG_QUOTA_MB == 2048 and fm.ADOM_LOG_QUOTA_MB == 10240


class F:
    dry = False

    def __init__(self, have=(), refuse=()):
        self.calls, self.have, self.refuse = [], set(have), set(refuse)

    def exists(self, url):
        return url.rsplit("/", 1)[1] in self.have

    def call(self, method, url, data=None, **kw):
        self.calls.append((method, url, data))
        if url in self.refuse:
            raise FmgError("not enough disk space")
        return {"data": None}


def quotas(f):
    return [(u, d["log_disk_quota"]) for m, u, d in f.calls if m == "update" and isinstance(d, dict) and "log_disk_quota" in d]


topo = {"adom": "SDWAN", "os_ver": "8.0"}
# own FortiManager, new ADOM: root first to 2 GB (frees the space), then the ADOM to 10 GB after it is created
f, ev = F(), []
fm.ensure_adom(f, topo, lambda *a: ev.append(a), own=True)
assert [c[0] for c in f.calls] == ["update", "add", "update"], f.calls
assert quotas(f) == [("/dvmdb/adom/root", 2048), ("/dvmdb/adom/SDWAN", 10240)], quotas(f)
assert ev[-1][1] == "ok" and "10 GB" in ev[-1][2] and "root 2 GB" in " ".join(m for _, _, m in ev), ev
# own FortiManager, ADOM reused: quota set again
f, ev = F(have={"SDWAN"}), []
fm.ensure_adom(f, topo, lambda *a: ev.append(a), own=True)
assert quotas(f) == [("/dvmdb/adom/root", 2048), ("/dvmdb/adom/SDWAN", 10240)] and not any(c[0] == "add" for c in f.calls)
assert "reused" in ev[-1][2]
print("OK  eigen FortiManager: root 2 GB, ADOM 10 GB (nieuw en hergebruikt)")

# existing FortiManager: root untouched; a new ADOM gets 10 GB, a reused one is left as it is
f, ev = F(), []
fm.ensure_adom(f, topo, lambda *a: ev.append(a), own=False)
assert quotas(f) == [("/dvmdb/adom/SDWAN", 10240)], quotas(f)
f, ev = F(have={"SDWAN"}), []
fm.ensure_adom(f, topo, lambda *a: ev.append(a), own=False)
assert f.calls == [] and "reused" in ev[-1][2], f.calls
print("OK  bestaande FortiManager: root ongemoeid, alleen een nieuw ADOM krijgt 10 GB")

# refused quota: warning with what to do, the ADOM is still there and the deployment goes on
f, ev = F(refuse={"/dvmdb/adom/SDWAN"}), []
fm.ensure_adom(f, topo, lambda *a: ev.append(a), own=False)
w = [m for s, st, m in ev if st == "warn" and "not set" in m]
assert len(w) == 1 and "not enough disk space" in w[0] and "root" in w[0], ev
assert ev[-1][1] == "warn" and any(c[0] == "add" for c in f.calls)
f, ev = F(refuse={"/dvmdb/adom/root"}), []
fm.ensure_adom(f, topo, lambda *a: ev.append(a), own=True)
assert sum(st == "warn" and "not set" in m for _, st, m in ev) == 1 and ("/dvmdb/adom/SDWAN", 10240) in quotas(f), ev
# an ADOM called root: only its own 10 GB
f, ev = F(have={"root"}), []
fm.ensure_adom(f, dict(topo, adom="root"), lambda *a: ev.append(a), own=True)
assert quotas(f) == [("/dvmdb/adom/root", 10240)], quotas(f)
print("OK  quota geweigerd = melding (ADOM blijft, uitrol gaat door)")
