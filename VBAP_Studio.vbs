Option Explicit

' VBAP Studio — True Zero-Terminal Silent Launcher (0ms flash, no CMD / Windows Terminal tab!)
Dim fso, shell, baseDir, guiScript, pythonwPath
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
guiScript = fso.BuildPath(baseDir, "gui.py")
shell.CurrentDirectory = baseDir

Function FindInPathDirs(exeName)
    Dim envPath, dirs, d, candidate, fallback
    fallback = ""
    envPath = shell.ExpandEnvironmentStrings("%PATH%")
    dirs = Split(envPath, ";")
    For Each d In dirs
        d = Trim(d)
        If Len(d) > 0 Then
            If Right(d, 1) = "\" Then d = Left(d, Len(d) - 1)
            candidate = d & "\" & exeName
            If fso.FileExists(candidate) Then
                If InStr(1, LCase(candidate), "windowsapps", vbTextCompare) = 0 Then
                    FindInPathDirs = candidate
                    Exit Function
                ElseIf Len(fallback) = 0 Then
                    fallback = candidate
                End If
            End If
        End If
    Next
    FindInPathDirs = fallback
End Function

Function FindPythonW()
    Dim found, localApp, ver, candidate
    found = FindInPathDirs("pythonw.exe")
    If Len(found) > 0 Then
        FindPythonW = found
        Exit Function
    End If

    found = FindInPathDirs("pyw.exe")
    If Len(found) > 0 Then
        FindPythonW = found
        Exit Function
    End If

    localApp = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%")
    For Each ver In Array("Python313", "Python312", "Python311", "Python310")
        candidate = localApp & "\Programs\Python\" & ver & "\pythonw.exe"
        If fso.FileExists(candidate) Then
            FindPythonW = candidate
            Exit Function
        End If
    Next
    FindPythonW = ""
End Function

pythonwPath = FindPythonW()
If Len(pythonwPath) = 0 Then
    MsgBox "Không tìm thấy pythonw.exe hoặc pyw.exe." & vbCrLf & _
           "Hãy cài Python 3.10+ (chọn Add Python to PATH) rồi mở lại.", _
           vbCritical, "VBAP Studio"
    WScript.Quit 1
End If

' pythonw.exe is a GUI-subsystem binary (allocates NO console). WindowStyle=1 ensures the PyQt6 window opens visibly!
shell.Run """" & pythonwPath & """ """ & guiScript & """", 1, False
