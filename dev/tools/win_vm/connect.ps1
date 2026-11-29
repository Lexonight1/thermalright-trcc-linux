# NON-ADMIN: a shared App (spawned by the CLI) connects the panel, draws red, then Theme1 -- through the service.
# TRCC_TREE=1: run the CLI (and the App it spawns, which inherits PYTHONPATH) from payload/src.zip with the dev
# venv, as raise_check does -- the branch under test, not the venv's own trcc.  Stop the installed TRCC first
# (ADMIN shell: Stop-Process -Name trcc-gui -Force): it is a second writer on the panel.
$up = "http://10.0.2.2:8765"
$py = "$env:TEMP\trccipc\venv\Scripts\python.exe"
if ($env:TRCC_TREE) {
    $tree = "C:\trccdev\benchtree"
    Invoke-WebRequest -UseBasicParsing -Uri "$up/src.zip" -OutFile "C:\trccdev\benchtree.zip"
    if (Test-Path $tree) { Remove-Item -Recurse -Force $tree }
    Expand-Archive -Force "C:\trccdev\benchtree.zip" $tree
    $env:PYTHONPATH = "$tree\src"
    # The venv was built for an older trcc: bring the Windows pins up to this tree's (pyproject.toml).
    & $py -m pip install -q "libusb-package>=1.0.30.0" "pywin32>=306" 2>&1 | Select-Object -Last 2
}
$theme = "$env:APPDATA\trcc\data\theme320320\Theme1"
$out = "C:\trccdev\connect.txt"
$logmark = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ss")
& {
    "log from $logmark"
    "== integrity"; whoami /groups | Select-String "Mandatory Level"
    "== tree"; & $py -c "import trcc, sys; print(trcc.__version__, trcc.__file__)" 2>&1 | Out-String
    foreach ($a in @("daemon-status"), @("device", "connect", "0402:3922"), @("display", "color", "0402:3922", "ff0000"), @("display", "load-theme", "0402:3922", $theme), @("daemon-status")) {
        "== trcc $($a -join ' ')"
        $s = Get-Date; & $py -m trcc @a 2>&1 | Out-String
        "   ($([int]((Get-Date) - $s).TotalMilliseconds) ms, exit $LASTEXITCODE)"
    }
    "== python processes"
    Get-CimInstance Win32_Process -Filter "Name like 'python%' or Name like 'trcc%'" | Format-Table ProcessId, ParentProcessId, Name, CommandLine -AutoSize -Wrap | Out-String -Width 250
} *> $out
Invoke-WebRequest -UseBasicParsing -Method Put -InFile $out -Uri "$up/connect.txt" | Out-Null
Invoke-WebRequest -UseBasicParsing -Method Put -InFile "$env:APPDATA\trcc\trcc.log" -Uri "$up/trcc.log" | Out-Null
"UPLOADED"
