"""ASGI entry point for Vercel and the local Streamlit CLI."""

from pathlib import Path

from streamlit import config

# st.App's external ASGI startup does not set this path like ``streamlit run``
# does. Without it, Streamlit only searches the process working directory for
# config.toml, which can miss this project's .streamlit/config.toml on Vercel.
APP_DIR = Path(__file__).resolve().parent
config._main_script_path = str(APP_DIR / "app.py")

import streamlit as st

app = st.App(str(APP_DIR / "contract_ui.py"))

# Support script runners that execute this file directly, including AppTest.
if __name__ == "__main__":
    st.navigation([st.Page("contract_ui.py")], position="hidden").run()
