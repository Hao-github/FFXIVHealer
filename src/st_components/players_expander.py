"""Legacy Streamlit party configuration and persistence of role, HP and potency inputs."""
import pandas as pd
import streamlit as st

from src.st_components.database_handler import DatabaseHandler
from src.skills import CATALOG, JOBS


player_db_str = "test_player_info"


def get_players_df(db_handler: DatabaseHandler):
    """Edit team configuration in session state; persist the table only on Save."""
    default_df = db_handler.query(f"SELECT * FROM {player_db_str}")
    if "player_df" not in st.session_state:
        st.session_state["player_df"] = default_df

    job_df = db_handler.query("SELECT * FROM job_translate").set_index("en_name")
    job_names = [job.name for job in JOBS]
    with st.sidebar.expander("队伍配置"):
        for i, tab in enumerate(st.tabs(default_df["name"].to_list())):
            row = default_df.iloc[i]
            with tab:
                col1, col2 = st.columns([3, 1])
                selected_job = col1.selectbox(
                    f"{row['name']}_job",
                    options=job_names,
                    label_visibility="collapsed",
                    format_func=lambda x: job_df.loc[x, "cn_name"] if x in job_df.index else x,
                    key=f"{row['name']}_job",
                    index=job_names.index(CATALOG.job(row["job"]).name),  # type: ignore
                )
                if selected_job in job_df.index and job_df.loc[selected_job, "image_data"]:
                    col2.image(bytes(job_df.loc[selected_job, "image_data"]), width=40)
                st.number_input(
                    "生命值上限",
                    step=1,
                    min_value=0,
                    key=f"{row['name']}_max_hp",
                    value=row["hp"],
                )
                st.number_input(
                    "治疗威力",
                    step=0.01,
                    min_value=0.0,
                    key=f"{row['name']}_potency",
                    value=float(row["potency"]),
                )
                if CATALOG.job(selected_job).role == "healer":
                    st.number_input(
                        "咏速",
                        step=0.01,
                        max_value=2.5,
                        min_value=2.14,
                        key=f"{row['name']}_spellspeed",
                        value=row["spellspeed"],
                    )
        if st.button("Save"):
            st.session_state["player_df"] = pd.DataFrame(
                [
                    [
                        name,
                        st.session_state.get(f"{name}_job"),
                        st.session_state.get(f"{name}_max_hp"),
                        st.session_state.get(f"{name}_potency"),
                        st.session_state.get(f"{name}_spellspeed", 2.5),
                    ]
                    for name in default_df["name"]
                ],
                columns=default_df.columns,
            )
            db_handler.add_to_database(st.session_state["player_df"], player_db_str)

        return st.session_state["player_df"]
