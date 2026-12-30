"""ASGI entry point for Vercel and the local Streamlit CLI."""

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent

# st.App's ASGI startup does not set the main-script path like ``streamlit run``
# does. Streamlit therefore discovers project config from the process working
# directory. Anchor it to this project before Streamlit loads its config.
os.chdir(APP_DIR)

import streamlit as st
from streamlit import config as st_config

# Force config discovery after setting the path. Some ASGI imports initialize
# Streamlit's config cache before App's lifespan starts.
st_config._main_script_path = str(APP_DIR / "contract_ui.py")
st_config.get_config_options(force_reparse=True)
print(
    "THEME_DIAG",
    {
        "cwd": os.getcwd(),
        "config_paths": st_config.get_config_files("config.toml"),
        "base": st_config.get_option("theme.base"),
        "primary": st_config.get_option("theme.primaryColor"),
    },
    flush=True,
)

app = st.App(str(APP_DIR / "contract_ui.py"))

# Support script runners that execute this file directly, including AppTest.
if __name__ == "__main__":
    st.navigation([st.Page("contract_ui.py")], position="hidden").run()
