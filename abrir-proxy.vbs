' Abre a bandeja do proxy da Capri sem mostrar janela de console.
Dim d: d = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
CreateObject("WScript.Shell").Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & d & "\proxy-tray.ps1""", 0, False
