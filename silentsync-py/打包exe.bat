@echo off
rem 打包为单文件 EXE（需要 pip install pyinstaller）
setlocal
cd /d "%~dp0"

set "PY="
for %%P in (
  "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
  "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
) do if exist %%P if not defined PY set "PY=%%~P"

if not defined PY (
  for /f "delims=" %%P in ('where python 2^>nul') do if not defined PY set "PY=%%P"
)
if not defined PY (
  echo [x] 未找到 Python
  pause
  exit /b 1
)

"%PY%" -m PyInstaller --noconfirm --onefile --noconsole --name SilentSync ^
  --distpath dist --workpath build_tmp --specpath build_tmp --paths . main.pyw
if errorlevel 1 (
  echo [x] 打包失败
  pause
  exit /b 1
)

echo.
echo 完成：dist\SilentSync.exe
pause
