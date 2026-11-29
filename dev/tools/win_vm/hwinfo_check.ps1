# NON-ADMIN: what TRCC reads from HWiNFO's block (real HWiNFO, or hwinfo_fake.ps1's stand-in), as a normal
# user's TRCC does -- the Windows platform's own sensor list, from the tree hwinfo_fake unpacked.
# -> inbox/hwinfo_check.txt
$up = "http://10.0.2.2:8765"
# C:\trccdev\venv, not %TEMP%: Windows emptied the %TEMP% venv between two drives on 2026-11-29.
$py = "C:\trccdev\venv\Scripts\python.exe"
$out = "C:\trccdev\hwinfo_check.txt"
$env:PYTHONPATH = "C:\trccdev\benchtree\src"
$probe = @'
import trcc
from trcc.adapters.system import current_platform

sensors = current_platform().sensors()
labels = {r.sensor_id: r.label for r in sensors.discover()}
readings = sensors.read_all()
print(f"trcc {trcc.__version__} from {trcc.__file__}")
wanted = sorted(k for k in labels if k.startswith("memory:") and k.endswith(":temp")
                or k.endswith(("hotspot:temp", "mem:temp")))
for key in wanted:
    print(f"{key:40s} {readings.get(key)!s:>8}  {labels[key]}")
print(f"{len(labels)} sensors listed")
'@
& {
    "== integrity"; whoami /groups | Select-String "Mandatory Level" | Out-String
    "== publisher alive"; Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object CommandLine -like '*hwinfo_fake*' | ForEach-Object ProcessId
    "== what TRCC reads"; $probe | & $py - 2>&1 | Out-String
} *> $out
Invoke-WebRequest -UseBasicParsing -Method Put -InFile $out -Uri "$up/hwinfo_check.txt" | Out-Null
Get-Content $out
