import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("OPENWRT_CONTROL_DB", os.path.join(tempfile.mkdtemp(prefix="owc-test-"), "control.db"))
os.environ.setdefault("OPENWRT_CONTROL_PASSWORD", "test-password-123")
