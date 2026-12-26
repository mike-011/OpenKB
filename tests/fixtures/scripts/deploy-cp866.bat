@echo off
rem Обновление службы Карта Метрик.
rem Перед запуском остановите резервное копирование.
net stop karta-metrik
copy /y new\*.* C:\marauder\
if errorlevel 1 goto failed
net start karta-metrik
exit /b 0
:failed
echo Ошибка: файлы не скопированы
exit /b 1
