Option Explicit
Dim sh, fs, folder, python, root, item, cmd, args, a
Set sh = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
folder = fs.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = folder
python = ""
root = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python"
If fs.FolderExists(root) Then
  For Each item In fs.GetFolder(root).SubFolders
    If fs.FileExists(item.Path & "\pythonw.exe") Then python = item.Path & "\pythonw.exe"
  Next
End If
args = ""
For Each a In WScript.Arguments
  If a = "--background" Or a = "--stop" Or a = "--shortcut" Then args = args & " " & a
Next
If python <> "" Then
  cmd = """" & python & """"
Else
  cmd = "pythonw.exe"
End If
On Error Resume Next
sh.Run cmd & " """ & folder & "\launcher.py""" & args, 0, False
If Err.Number <> 0 Then
  Err.Clear
  sh.Run "pyw.exe -3 """ & folder & "\launcher.py""" & args, 0, False
  If Err.Number <> 0 Then MsgBox "Python 3.10+ is required for this launcher edition. Use the standalone Windows artifact from GitHub Actions instead, or install Python.", 16, "GlassBridge"
End If
