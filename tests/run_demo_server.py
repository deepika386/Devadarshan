"""Run DevaDarshan with the clock set to 9:00 am IST today, so every slot is bookable and QR scans are 'today'.
Handy for demos and UI tests outside temple hours. The clock keeps ticking normally from 9:00.
Usage:  python tests/run_demo_server.py [port]      (uses a throw-away database, never instance/devadarshan.db)"""
import os
import sys
import tempfile

os.environ["DEVADARSHAN_SKIP_APP"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as appmod  # noqa: E402

real = appmod.now_ist
offset = real().replace(hour=9, minute=0, second=0, microsecond=0) - real()
app = appmod.create_app({"DATABASE": os.path.join(tempfile.mkdtemp(), "demo.db"), "SECRET_KEY": "demo-only",
                         "NOW_FUNC": lambda: real() + offset})
print("DevaDarshan demo server (clock = 9:00 am IST today). Staff: staff@devadarshan.local / Staff@12345", flush=True)
app.run(host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 5000)
