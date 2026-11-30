"""ADOM version: follows the FortiGate image (Day-0), otherwise the FortiManager's own version; the FortiManager must be
at least that version (FMG 8.0 manages a 7.6 ADOM, FMG 7.6 cannot manage FortiOS 8.0).
python tests/test_adom_version.py"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
from app import fmg as fm, images  # noqa: E402

V76, V80 = "v7.6.8-build3788 261005 (GA.M)", "v8.0.2-build0198 261006 (GA.F)"
assert fm.adom_version(V76, "7.6.4") == ("7.6", "")                 # the case that failed: FMG 7.6, FortiGates 7.6
assert fm.adom_version(V80, "7.6.4") == ("7.6", "")                 # FMG 8.0 manages a 7.6 ADOM
assert fm.adom_version(V80, "8.0.1") == ("8.0", "")
assert fm.adom_version(V76, None) == ("7.6", "") and fm.adom_version(V80, None) == ("8.0", "")   # no FortiGate image
v, err = fm.adom_version(V76, "8.0.1")                              # FMG older than the FortiGates
assert v == "" and "7.6" in err and "8.0" in err and "FortiManager" in err, err
v, err = fm.adom_version(V80, "7.4.5")
assert v == "" and "7.4" in err and "7.6" in err, err                # FortiOS the tool does not support
assert fm.adom_version("?", "7.6.4") == ("7.6", "") and fm.adom_version("?", None) == ("", "")   # FMG version unknown
print("OK  ADOM-versie volgt het FortiGate-image, anders de FortiManager; FortiManager minstens die versie")

# the FortiManager image check accepts 7.6 too (it warned 'the tool expects 8.0.x')
assert images.fmg_version_warning("7.6.8") == [] and images.fmg_version_warning("8.0.2") == []
assert images.fmg_version_warning("7.4.5") and images.fmg_version_warning(None) == []
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "main.py")).read()
assert '"fgt_image_version"' in src
print("OK  FortiManager-image 7.6 zonder waarschuwing; deploy geeft de FortiGate-imageversie door")
