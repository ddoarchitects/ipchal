@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"
python -X utf8 bid_report.py %*
set "bid_exit=%errorlevel%"
popd
if not "%bid_exit%"=="0" pause
exit /b %bid_exit%
