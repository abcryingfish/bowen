$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
..\.venv\Scripts\python.exe -m pip install pyinstaller
..\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --windowed --name word_turn_voice gui.py
Copy-Item config.json,README.md -Destination dist\word_turn_voice -Force
Copy-Item models -Destination dist\word_turn_voice -Recurse -Force
Write-Host "完成：$PSScriptRoot\dist\word_turn_voice\word_turn_voice.exe"
