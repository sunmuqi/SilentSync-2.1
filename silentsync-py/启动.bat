@echo off
rem SilentSync 启动器：优先用带 tkinter 的 pythonw 无窗口启动
setlocal
cd /d "%~dp0"

set "PYW="
for %%P in (
  "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
  "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
  "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
) do if exist %%P if not defined PYW set "PYW=%%~P"

if not defined PYW (
  for /f "delims=" %%P in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%P"
)

if not defined PYW (
  echo [x] 未找到 pythonw.exe，请安装 Python 3.10+（需包含 tcl/tk）
  pause
  exit /b 1
)

start "" "%PYW%" "%~dp0main.pyw"
exit /b 0
