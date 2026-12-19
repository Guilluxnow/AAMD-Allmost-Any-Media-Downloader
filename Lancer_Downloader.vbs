@'
Set shell = CreateObject("WScript.Shell")
shell.Run "C:\Windows\System32\wsl.exe --cd /mnt/c/Users/GUILA/Documents/youtube_downloader /home/guilluxnow/.venv-yt/bin/python video_downloader.py", 0, False
'@ | Set-Content -Path "C:\Users\GUILA\Documents\youtube_downloader\Lancer_Downloader.vbs" -Encoding Ascii