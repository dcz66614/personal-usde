@echo off
setlocal
pushd "%~dp0" || exit /b 2
for %%F in ("V2-*.html") do if exist "%%~fF" (
  start "" "%%~fF"
  popd
  exit /b 0
)
popd
exit /b 2
