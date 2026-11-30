' GO2 console - auto start at login (pure ASCII, silent, no black window)
' Starts the Flask console service on 8080 in background.
' Works even if dog is off: after connecting dog WiFi 15729 it auto-connects.
' User just opens http://127.0.0.1:8080 - no need to double click anything.
Option Explicit
Dim ws, proj, pyw, script, cmd, q
q = Chr(34)
proj = "C:\Users\99131\WorkBuddy\2026-11-18-10-26-34"
pyw = proj & "\.venv\Scripts\pythonw.exe"
script = proj & "\go2_console.py"

Set ws = CreateObject("WScript.Shell")
ws.CurrentDirectory = proj
' Window style 0 = hidden. --no-browser avoids popping a browser at login.
cmd = q & pyw & q & " " & q & script & q & " --no-browser --ip 192.168.12.1 --arm-host 192.168.12.101"
ws.Run cmd, 0, False
Set ws = Nothing
