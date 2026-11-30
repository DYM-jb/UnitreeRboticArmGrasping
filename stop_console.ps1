$procs = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*go2_console.py*' }
foreach ($p in $procs) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Seconds 2
