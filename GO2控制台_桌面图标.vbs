' GO2 console desktop launcher (ASCII only)
' Double click: ensure service is running -> open Edge app window (no address bar).
Option Explicit
Dim ws, proj, edge, url, pyw, script, cmd, q, up, i, xhr
q = Chr(34)
proj = "C:\Users\99131\WorkBuddy\2026-11-18-10-26-34"
edge = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
url  = "http://127.0.0.1:8080/"
pyw  = proj & "\.venv\Scripts\pythonw.exe"
script = proj & "\go2_console.py"

Set ws = CreateObject("WScript.Shell")

' 1) Check if service is up (HTTP HEAD, short wait).
up = False
On Error Resume Next
Set xhr = CreateObject("MSXML2.XMLHTTP")
xhr.open "HEAD", url, True
xhr.send
WScript.Sleep 1200
If xhr.readyState = 4 And xhr.status = 200 Then up = True
Set xhr = Nothing
On Error GoTo 0

' 2) If down, start the service silently, then POLL until 8080 is ready (max ~13s).
If Not up Then
    cmd = q & pyw & q & " " & q & script & q & " --no-browser --ip 192.168.12.1 --arm-host 192.168.12.101"
    ws.CurrentDirectory = proj
    ws.Run cmd, 0, False
    For i = 1 To 12
        WScript.Sleep 1000
        On Error Resume Next
        Set xhr = CreateObject("MSXML2.XMLHTTP")
        xhr.open "HEAD", url, True
        xhr.send
        WScript.Sleep 250
        If xhr.readyState = 4 And xhr.status = 200 Then up = True
        Set xhr = Nothing
        On Error GoTo 0
        If up Then Exit For
    Next
End If

' 3) Open console in Edge app window.
cmd = q & edge & q & " --app=" & q & url & q & " --window-size=1440,900 --window-position=80,60"
ws.Run cmd, 1, False
Set ws = Nothing
