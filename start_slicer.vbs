Option Explicit

Dim fso, shell, root, pyw, args, i, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

root = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = root

pyw = ""
If fso.FileExists(root & "\tmp\pytest9\Scripts\pythonw.exe") Then
    pyw = "tmp\pytest9\Scripts\pythonw.exe"
ElseIf fso.FileExists(root & "\.venv\Scripts\pythonw.exe") Then
    pyw = ".venv\Scripts\pythonw.exe"
Else
    pyw = "pythonw.exe"
End If

args = ""
For i = 0 To WScript.Arguments.Count - 1
    args = args & " """ & WScript.Arguments(i) & """"
Next

cmd = """" & pyw & """ ""run_app.py""" & args
shell.Run cmd, 0, False
