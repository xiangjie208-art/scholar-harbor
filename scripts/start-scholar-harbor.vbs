Option Explicit

Dim shell, fileSystem, projectRoot, command
Set shell = CreateObject("WScript.Shell")
Set fileSystem = CreateObject("Scripting.FileSystemObject")
projectRoot = fileSystem.GetParentFolderName(fileSystem.GetParentFolderName(WScript.ScriptFullName))
command = "powershell.exe -NoLogo -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File """ _
    & projectRoot & "\start.ps1"" -SkipBrowser"
shell.Run command, 0, False
Set fileSystem = Nothing
Set shell = Nothing
