# ADMIN: stand in for HWiNFO -- publish #344's reporter's sensor block (hwinfo_fake.py) for 15 minutes.
# Unpacks payload/src.zip (win_vm.py pack) as connect.ps1's TRCC_TREE does, so the block is encoded by THIS tree.
# Then run hwinfo_check (NON-ADMIN) to see what TRCC reads.  -> inbox/hwinfo_fake.txt
$up = "http://10.0.2.2:8765"
# C:\trccdev\venv, not %TEMP%: Windows emptied the %TEMP% venv between two drives on 2026-11-29.
$py = "C:\trccdev\venv\Scripts\python.exe"
$tree = "C:\trccdev\benchtree"
$out = "C:\trccdev\hwinfo_fake.txt"
& {
    "== integrity"; whoami /groups | Select-String "Mandatory Level" | Out-String
    Invoke-WebRequest -UseBasicParsing -Uri "$up/src.zip" -OutFile "C:\trccdev\benchtree.zip"
    if (Test-Path $tree) { Remove-Item -Recurse -Force $tree }
    Expand-Archive -Force "C:\trccdev\benchtree.zip" $tree
    Invoke-WebRequest -UseBasicParsing -Uri "$up/hwinfo_fake.py" -OutFile "C:\trccdev\hwinfo_fake.py"
    Get-Process python -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like '*hwinfo_fake*' } | Stop-Process -Force
    $env:PYTHONPATH = "$tree\src"
    Start-Process $py -ArgumentList "C:\trccdev\hwinfo_fake.py", "900" -WindowStyle Hidden `
        -RedirectStandardOutput "C:\trccdev\hwinfo_fake.log" -RedirectStandardError "C:\trccdev\hwinfo_fake.err"
    Start-Sleep 4
    "== publisher"; Get-Content "C:\trccdev\hwinfo_fake.log", "C:\trccdev\hwinfo_fake.err" -ErrorAction SilentlyContinue | Out-String
} *> $out
Invoke-WebRequest -UseBasicParsing -Method Put -InFile $out -Uri "$up/hwinfo_fake.txt" | Out-Null
Get-Content $out
