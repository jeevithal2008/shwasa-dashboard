@echo off
echo ========================================================
echo Starting SHWASA Air-Quality Exposure Dashboard Prototype
echo ========================================================

IF EXIST ".venv\Scripts\streamlit.exe" (
    ".venv\Scripts\streamlit.exe" run app.py
) ELSE (
    streamlit run app.py
)
pause

