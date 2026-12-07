Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
appDir = fso.GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = appDir
venvPyW = appDir & "\.venv\Scripts\pythonw.exe"
sharedPyW = "D:\Automactic\.venv\Scripts\pythonw.exe"
If fso.FileExists(venvPyW) Then
    WshShell.Run """" & venvPyW & """ gui.py", 0, False
ElseIf fso.FileExists(sharedPyW) Then
    WshShell.Run """" & sharedPyW & """ gui.py", 0, False
Else
    WshShell.Run "cmd /c py gui.py || python gui.py", 0, False
End If
