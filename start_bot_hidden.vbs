Set shell = CreateObject("WScript.Shell")
scriptPath = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName) & "\start_bot_forever.bat"
shell.Run "cmd.exe /c """ & scriptPath & """", 0, False
