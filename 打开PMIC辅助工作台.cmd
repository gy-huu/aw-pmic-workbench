@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "ERRORLEVEL="
set "_aw_diag="
set "_aw_quiet="
if /i "%~1"=="diagnose" set "_aw_diag=1"
if /i "%~1"=="--diagnose" set "_aw_diag=1"
if /i "%~1"=="--no-pause" set "_aw_quiet=1"
if defined _aw_diag set "_aw_quiet=1"
for %%D in (".") do set "_aw_from=%%~fsD"
pushd "%~dp0" || exit /b 1
for %%D in (".") do set "_aw_root=%%~fsD"

rem Use only explicit .exe paths. Read PATH one item at a time to avoid expanding
rem every separator into quotes and exceeding the command-line limit.
for %%V in (PYLAUNCHER_ALLOW_INSTALL PYLAUNCHER_ALWAYS_INSTALL PYLAUNCHER_DRYRUN PYTHONHOME PYTHONPATH PYTHONINSPECT PYTHONSTARTUP PYTHONSAFEPATH) do set "%%V="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
setlocal EnableDelayedExpansion
set "_aw_dirs="
if defined PATH set "_aw_dirs=!PATH:"=!"
setlocal DisableDelayedExpansion
set "_aw_python="
set "_aw_name=py.exe"
set "_aw_opt=-3"
set "_aw_dir=%SystemRoot%"
call :probe
if defined _aw_python goto run
call :search
if defined _aw_python goto run
set "_aw_name=python.exe"
set "_aw_opt="
call :search
if defined _aw_python goto run
echo Python 3.11+ required. Check py -3 or a trusted python.exe on PATH. 1>&2
set "_aw_rc=1"
goto finish

:search
if not defined _aw_dirs exit /b 0
setlocal EnableDelayedExpansion
set "_aw_tail=!_aw_dirs!;"
:next
if not defined _aw_tail exit /b 0
if not "!_aw_tail:~0,1!"==";" for /f "eol=| delims=;" %%D in ("!_aw_tail!") do (
    setlocal DisableDelayedExpansion
    set "_aw_dir=%%D"
    call :probe
    if defined _aw_python goto found
    endlocal
)
set "_aw_tail=!_aw_tail:*;=!"
goto next

:found
endlocal & endlocal & set "_aw_python=%_aw_python%"
exit /b 0

:probe
if not defined _aw_dir exit /b 0
if "%_aw_dir:~0,1%"==" " (
    set "_aw_dir=%_aw_dir:~1%"
    goto probe
)
if "%_aw_dir:~-1%"==" " (
    set "_aw_dir=%_aw_dir:~0,-1%"
    goto probe
)
set "_aw_dir=%_aw_dir:/=\%"
if not "%_aw_dir:~1,2%"==":\" exit /b 0
if not "%_aw_dir:\WindowsApps=%"=="%_aw_dir%" exit /b 0
if not exist "%_aw_dir%\%_aw_name%" exit /b 0
if exist "%_aw_dir%\%_aw_name%\" exit /b 0
for %%D in ("%_aw_dir%\.") do set "_aw_walk=%%~fsD"
if /i "%_aw_walk%"=="%_aw_from%" exit /b 0
:ancestor
if /i "%_aw_walk%"=="%_aw_root%" exit /b 0
for %%D in ("%_aw_walk%\..") do set "_aw_up=%%~fsD"
if /i "%_aw_up%"=="%_aw_walk%" goto version
set "_aw_walk=%_aw_up%"
goto ancestor

:version
rem A distinct positive probe code prevents an empty successful launcher from passing.
"%_aw_dir%\%_aw_name%" %_aw_opt% -I -S -B -X utf8 -c "import os,sys; norm=lambda p:os.path.normcase(os.path.realpath(p)); exe=norm(sys.executable); root=norm(os.environ['_aw_root']); origin=norm(os.environ['_aw_from']); sys.exit(73 if sys.version_info >= (3,11) and os.path.isfile(exe) and '\\windowsapps' not in exe and not exe.startswith(os.path.join(root,'')) and (origin==root or os.path.dirname(exe)!=origin) else 1)" <nul >nul 2>&1
if "%ERRORLEVEL%"=="73" set "_aw_python=%_aw_dir%\%_aw_name%"
exit /b 0

:run
if defined _aw_diag goto diagnose
"%_aw_python%" %_aw_opt% -B -X utf8 launch.py pmic
set "_aw_rc=%ERRORLEVEL%"
goto finish

:diagnose
"%_aw_python%" %_aw_opt% -B -X utf8 -I -S -c "import pathlib,sys; d=pathlib.Path('\u5458\u5de5\u5de5\u4f5c\u53f0'); files='server.py desk_access.py jobs.py runner.py model_router.py team.py snapshots.py packets.py knowledge.py calc_verify.py core_store.py core_context.py core_capture.py core_intake.py core_export.py core_service.py core_jobs.py core_agent.py core_skills.py core_sysread.py design_gate.py core_review.py core_retention.py core_wave.py core_delta.py core_basis.py core_peer.py core_collab.py core_demand.py core.html core.css core.js core_collab.js access.js entry.html teamdesk.css design_view.js design_view.css core_review.js core_review.css core_knowledge.js core_knowledge.css'.split(); missing=[f for f in files if not (d/f).is_file()]; ok=pathlib.Path('launch.py').is_file() and not missing; print('Python',sys.version.split()[0],'AW PMIC', 'ready V1.0' if ok else 'missing entry files',*missing); sys.exit(0 if ok else 2)"
set "_aw_rc=%ERRORLEVEL%"

:finish
if not defined _aw_quiet if not "%_aw_rc%"=="0" pause
popd
exit /b %_aw_rc%
