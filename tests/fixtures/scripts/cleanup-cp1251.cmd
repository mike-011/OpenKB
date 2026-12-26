@echo off
:: Очистка журналов старше тридцати дней
forfiles /p C:\marauder\logs /m *.log /d -30 /c "cmd /c del @path"
