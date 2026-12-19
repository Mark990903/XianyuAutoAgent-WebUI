@echo off
chcp 65001 >nul
echo === XianyuAutoAgent Windows .exe 打包脚本 ===
python -m pip install --upgrade pip
pip install -r requirements.txt -r web_ui\requirements-ui.txt pyinstaller
pyinstaller --clean --noconfirm web_ui\packaging\xianyu_webui.spec
echo.
echo 打包完成！输出目录位于 dist\XianyuAutoAgent\
echo 双击 dist\XianyuAutoAgent\XianyuAutoAgent.exe 即可自动打开浏览器管理面板。
pause
