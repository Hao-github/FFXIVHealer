"""Legacy Streamlit entry point: collect timeline tables, run Simulation and display reports."""
import streamlit as st
from streamlit.components.v1 import html

from src.Simulation import Simulation
from src.st_components.database_handler import DatabaseHandler
from src.st_components.players_expander import get_players_df
from src.st_components.raid_tab import get_raid_table
from src.st_components.healing_tab import get_healing_table


def main():
    """Render the legacy tabs and run the simulation only when requested."""
    db_handler = DatabaseHandler()
    player_df = get_players_df(db_handler)
    raid_tab, healing_tab, result_tab, other_tab = st.tabs(
        ["BOSS时间轴", "奶轴编辑", "结果折线图", "其他事项"]
    )

    with raid_tab:
        raid_df = get_raid_table(db_handler)
        if raid_df.empty:
            return

    with healing_tab:
        healing_df = get_healing_table(db_handler, player_df["name"].to_list())
        if healing_df.empty:
            return

    click_run = st.sidebar.button("RUN!", type="primary")
    if click_run:
        output, evaluation = (
            Simulation(player_df)
            .add_raid_timeline(raid_df)
            .add_healing_timeline(db_handler.resolve_healing_names(healing_df))
            .run(0.01)
        )
        with result_tab:
            html(output.show_line().render_embed(), width=800, height=600)
        with other_tab:
            st.write("暂时没写好，搁置")
            st.write(evaluation.gcd_cost)
            st.write(evaluation.cooperation)
            st.write(evaluation.tolerance)


if __name__ == "__main__":
    main()
