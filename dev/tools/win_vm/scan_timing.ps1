# NON-ADMIN: how long the USB scan takes on Windows -> inbox/scan_timing.txt
#
# DaemonUI.compose scans USB (_boot._led_coolers_only) BEFORE the IPC socket is
# bound, so a slow scan delays the bind -- and a client gives up after 10 s
# (#314).  Measured 2026-11-29 on Linux: 9.2 ms first, 1.4 ms after.  This is
# the same measurement on Windows: scan_devices() ten times (the first pays
# for loading the libusb backend) and _led_coolers_only once.  Enumeration
# plus a serial-string read per panel; nothing is claimed or handshaken.
$up = "http://10.0.2.2:8765"
$py = "$env:TEMP\trccipc\venv\Scripts\python.exe"
$out = "C:\trccdev\scan_timing.txt"
$probe = @'
import time
import trcc
from trcc._boot import _led_coolers_only
from trcc.adapters.system import current_platform

platform = current_platform()
times = []
for _ in range(10):
    start = time.perf_counter()
    found = platform.scan_devices()
    times.append((time.perf_counter() - start) * 1e3)
print(f"trcc {trcc.__version__} on {type(platform).__name__}")
print("found:", [f"{d.vid:04x}:{d.pid:04x}" for d in found])
print(f"scan_devices ms: first={times[0]:.1f} rest min={min(times[1:]):.1f} max={max(times[1:]):.1f}")
start = time.perf_counter()
answer = _led_coolers_only(platform)
print(f"_led_coolers_only: {answer} in {(time.perf_counter() - start) * 1e3:.1f} ms")
'@
& {
    "== integrity"; whoami /groups | Select-String "Mandatory Level" | Out-String
    $probe | & $py - 2>&1 | Out-String
} *> $out
Invoke-WebRequest -UseBasicParsing -Method Put -InFile $out -Uri "$up/scan_timing.txt" | Out-Null
Get-Content $out
