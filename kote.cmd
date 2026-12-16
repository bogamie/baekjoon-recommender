@echo off
rem Kote Coach on Windows: kote [up|stop|restart|sync|status|log|dev] [port], kote setup <repo url>
setlocal
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0coach\run.py" %*
) else (
  python "%~dp0coach\run.py" %*
)
exit /b %errorlevel%
