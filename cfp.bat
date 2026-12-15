@echo off
setlocal
cd /d "%~dp0"
title CFP Manager

:menu
cls
echo 1. Start (build and up)
echo 2. Stop (preserve volumes)
echo 3. Clean (remove volumes)
echo 4. Restart
echo 5. Logs (live)
echo 6. Status
echo 7. Rebuild (apply code changes)
echo 0. Exit
echo.
set /p c="Action: "
if "%c%"=="1" goto start
if "%c%"=="2" goto stop
if "%c%"=="3" goto clean
if "%c%"=="4" goto restart
if "%c%"=="5" goto logs
if "%c%"=="6" goto status
if "%c%"=="7" goto rebuild
if "%c%"=="0" exit
goto menu

:start
call :check_env
if errorlevel 1 goto menu
echo [INFO] Building and starting...
docker compose up -d --build
if errorlevel 1 (echo [ERROR] Startup failed. & pause & goto menu)
start "" "http://localhost:5173/public"
echo [OK] Started.
pause
goto menu

:stop
docker compose down
echo [OK] Stopped. Volumes preserved.
pause
goto menu

:clean
docker compose down -v
echo [OK] Cleaned. Volumes removed.
pause
goto menu

:restart
docker compose restart
echo [OK] Restarted.
pause
goto menu

:rebuild
echo [INFO] Rebuilding and applying changes...
docker compose up -d --build
if errorlevel 1 (echo [ERROR] Rebuild failed. & pause & goto menu)
echo [OK] Changes applied.
pause
goto menu

:logs
echo Showing live logs. Press Ctrl+C to stop viewing (containers keep running).
docker compose logs -f --tail=100
goto menu

:status
docker compose ps
echo.
echo App: http://localhost:5173/public
pause
goto menu

:check_env
where docker >nul 2>nul
if errorlevel 1 (echo [ERROR] Docker not found. & pause & exit /b 1)
docker info >nul 2>nul
if errorlevel 1 (echo [ERROR] Docker not running. & pause & exit /b 1)
if not exist ".env" (echo [ERROR] .env missing. & pause & exit /b 1)
findstr /C:"JWT_SECRET=replace_with_random_secret" .env >nul
if not errorlevel 1 (echo [ERROR] JWT_SECRET is default. & pause & exit /b 1)
findstr /C:"BOOTSTRAP_ADMIN_TOKEN=replace_with_another_random_secret" .env >nul
if not errorlevel 1 (echo [ERROR] TOKEN is default. & pause & exit /b 1)
exit /b 0
