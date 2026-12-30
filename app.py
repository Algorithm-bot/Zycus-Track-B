"""ASGI entry point for Vercel and the local Streamlit CLI."""

import streamlit as st

app = st.App("contract_ui.py")

# Support script runners that execute this file directly, including AppTest.
if __name__ == "__main__":
    st.navigation([st.Page("contract_ui.py")], position="hidden").run()
