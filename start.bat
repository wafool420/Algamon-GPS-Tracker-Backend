@echo off
cd /d "%~dp0"

call .venv\Scripts\activate.bat

set DJANGO_SECRET_KEY=algamon-local-development-only-secret-key
set GPS_DEVICE_API_KEY=local-test-device-key
set GOOGLE_CLIENT_ID=278399219015-8vv61769ahjj1rc5ck4r84plkj5baoin.apps.googleusercontent.com

echo.
echo =====================================
echo    ALGAMON DJANGO DEVELOPMENT
echo =====================================
echo.
echo Environment activated successfully!
echo.
echo Available commands:
echo   python manage.py runserver
echo   python manage.py makemigrations
echo   python manage.py migrate
echo   python manage.py check
echo.

cmd /k