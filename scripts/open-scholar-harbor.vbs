Option Explicit

Dim shell
Set shell = CreateObject("Shell.Application")
shell.ShellExecute "http://localhost:3000", "", "", "open", 1
Set shell = Nothing
