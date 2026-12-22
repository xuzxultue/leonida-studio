@echo off
rem Builds leonida-wardrobe.asi (needs Visual Studio C++ tools and the VISE SDK headers).
call "C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars64.bat" >nul
cd /d %~dp0
if "%VISE_SDK%"=="" (echo Set VISE_SDK to the sdk\include folder of the VISE source first. & exit /b 1)
if not exist build mkdir build
cl /nologo /std:c++20 /EHsc /O2 /MT /W4 /WX /permissive- /utf-8 /DUNICODE /D_UNICODE /I"%VISE_SDK%" src\plugin.cpp /LD /Fo:build\ /Fe:build\leonida-wardrobe.asi /link /NOLOGO
