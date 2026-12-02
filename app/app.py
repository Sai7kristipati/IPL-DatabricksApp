import os
from decimal import Decimal

import altair as alt
import pandas as pd
import streamlit as st
from databricks import sql
from databricks.sdk import WorkspaceClient
from databricks.sdk.core import Config

# Databricks SDK & Config (uses the App service principal in production)
cfg = Config()
w = WorkspaceClient()

GENIE_SPACE_ID = os.getenv("GENIE_SPACE_ID", "01f1ee439fe11e36aa29ef500162a423")
SQL_WAREHOUSE_ID = os.getenv("SQL_WAREHOUSE_ID")
CS = "ipl2027.main"

st.set_page_config(page_title="IPL 2027 Auction Intelligence", page_icon="🏏", layout="wide")

# ------------------------------------------------------------------ styling
st.markdown(
    """
<style>
.block-container {padding-top: 1.4rem; padding-bottom: 2rem;}
.hero {background: linear-gradient(90deg, #0b1f4b 0%, #1f4fa8 65%, #f2a900 100%);
       color: #ffffff; padding: 1.1rem 1.5rem; border-radius: 14px; margin-bottom: 1rem;}
.hero h1 {color: #ffffff; font-size: 1.75rem; margin: 0; padding: 0;}
.hero p {color: #e8eefc; margin: 0.3rem 0 0 0; font-size: 0.95rem;}
div[data-testid="stMetric"] {background: #ffffff; border: 1px solid #e3e8f2; border-radius: 12px;
       padding: 0.7rem 0.9rem; box-shadow: 0 1px 3px rgba(11, 31, 75, 0.06);}
.team-card {border: 1px solid #e3e8f2; border-left: 6px solid #f2a900; border-radius: 12px;
       padding: 0.75rem 0.9rem; background: #ffffff; margin: 0.4rem 0 0.8rem 0;}
.team-card h4 {margin: 0 0 0.35rem 0; color: #0b1f4b; font-size: 1.05rem;}
.team-card .row {display: flex; justify-content: space-between; font-size: 0.9rem; color: #0b1f4b;}
.team-card .need {color: #5a6478; font-size: 0.85rem; margin-top: 0.4rem;}
.badge {display: inline-block; padding: 0.1rem 0.55rem; border-radius: 999px; font-size: 0.8rem;
       font-weight: 600; color: #ffffff;}
.badge-RETAINED {background: #1f4fa8;} .badge-TRADED {background: #8a4fff;}
.badge-RETIRED {background: #6b7280;} .badge-AVAILABLE {background: #16a34a;}
</style>
""",
    unsafe_allow_html=True,
)

st.markdown(
    '<div class="hero"><h1>🏏 IPL 2027 Auction Intelligence</h1>'
    "<p>Post-retention data (BCCI update, Nov 18 2026) · Auction Dec 16 2026, Goa · "
    "Recommendations include only auction-eligible players</p></div>",
    unsafe_allow_html=True,
)


# ------------------------------------------------------------------ data access
@st.cache_data(ttl=600, show_spinner=False)
def query_gold(sql_text: str, params: dict | None = None) -> pd.DataFrame:
    """Run SQL on the app's SQL warehouse. Values are passed as named parameters, never formatted into SQL."""
    if not SQL_WAREHOUSE_ID:
        return pd.DataFrame()
    host = cfg.host.replace("https://", "").replace("http://", "")
    with sql.connect(
        server_hostname=host,
        http_path=f"/sql/1.0/warehouses/{SQL_WAREHOUSE_ID}",
        credentials_provider=lambda: cfg.authenticate,
        _use_arrow_native_complex_types=False,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(sql_text, parameters=params or None)
            rows = cur.fetchall()
            cols = [d[0] for d in cur.description]
    df = pd.DataFrame([tuple(r) for r in rows], columns=cols)
    for c in df.columns:  # DECIMAL -> float so charts and number formats work
        if df[c].map(lambda v: isinstance(v, Decimal)).any():
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


FRANCHISE_SQL = f"""
SELECT team_code, team_name, retained_count, retained_overseas, total_spent_cr,
       remaining_purse_cr, open_slots, open_overseas_slots, primary_auction_need
FROM {CS}.dim_franchises_2027
ORDER BY remaining_purse_cr DESC"""

POOL_SQL = f"""
SELECT player_name, COALESCE(NULLIF(role, '--'), 'Unknown') AS role, country, is_overseas, is_new_face,
       ipl_2026_team, batting_style, bowling_style, last_ipl_season,
       career_balls_faced, career_runs, career_bat_strike_rate,
       career_balls_bowled, career_wickets, career_economy
FROM {CS}.gold_player_pool_2027
WHERE is_auction_eligible = TRUE
ORDER BY player_name"""

AVAILABILITY_SQL = f"""
SELECT full_name, cricsheet_name, current_2027_team, is_overseas, auction_status, is_auction_eligible, status_note
FROM {CS}.dim_player_availability_2027
ORDER BY full_name"""

NEW_FACES_SQL = f"""
SELECT player_name, age, role, country, ipl_2026_team, new_face_category, is_young_star,
       international_matches, t20i_matches, background_summary
FROM {CS}.gold_new_faces
ORDER BY international_matches DESC, player_name"""

BOWL_SQL = f"""
SELECT p.player_name, p.country, p.is_overseas, COALESCE(NULLIF(p.role, '--'), 'Unknown') AS role,
       SUM(b.legal_balls_bowled) AS balls, SUM(b.wickets) AS wickets,
       ROUND(SUM(b.runs_conceded) * 6.0 / NULLIF(SUM(b.legal_balls_bowled), 0), 2) AS economy,
       ROUND(SUM(b.legal_balls_bowled) * 1.0 / NULLIF(SUM(b.wickets), 0), 1) AS bowling_sr
FROM {CS}.gold_bowler_phase_metrics b
JOIN {CS}.gold_player_pool_2027 p ON b.bowler_name = p.cricsheet_name
WHERE p.is_auction_eligible = TRUE
  AND (:phase = 'All' OR b.match_phase = :phase)
  AND (:pitch = 'All' OR b.pitch_type = :pitch)
  AND b.season_id BETWEEN :season_from AND :season_to
GROUP BY p.player_name, p.country, p.is_overseas, COALESCE(NULLIF(p.role, '--'), 'Unknown')
HAVING SUM(b.legal_balls_bowled) >= :min_balls
ORDER BY economy ASC
LIMIT 25"""

BAT_SQL = f"""
SELECT p.player_name, p.country, p.is_overseas, COALESCE(NULLIF(p.role, '--'), 'Unknown') AS role,
       SUM(b.legal_balls_faced) AS balls, SUM(b.runs_scored) AS runs, SUM(b.boundaries) AS boundaries,
       ROUND(SUM(b.runs_scored) * 100.0 / NULLIF(SUM(b.legal_balls_faced), 0), 1) AS strike_rate,
       ROUND(SUM(b.boundaries) * 100.0 / NULLIF(SUM(b.legal_balls_faced), 0), 1) AS boundary_pct
FROM {CS}.gold_batter_phase_metrics b
JOIN {CS}.gold_player_pool_2027 p ON b.batter_name = p.cricsheet_name
WHERE p.is_auction_eligible = TRUE
  AND (:phase = 'All' OR b.match_phase = :phase)
  AND (:pitch = 'All' OR b.pitch_type = :pitch)
  AND b.season_id BETWEEN :season_from AND :season_to
GROUP BY p.player_name, p.country, p.is_overseas, COALESCE(NULLIF(p.role, '--'), 'Unknown')
HAVING SUM(b.legal_balls_faced) >= :min_balls
ORDER BY strike_rate DESC
LIMIT 25"""


def safe_query(sql_text: str, params: dict | None = None) -> pd.DataFrame:
    try:
        return query_gold(sql_text, params)
    except Exception as exc:  # show a friendly message instead of a stack trace
        st.error(f"Could not load data from `{CS}`: {exc}")
        return pd.DataFrame()


def download(df: pd.DataFrame, file_name: str, key: str) -> None:
    st.download_button("⬇ Download CSV", df.to_csv(index=False).encode("utf-8"), file_name=file_name,
                       mime="text/csv", key=key)

# --- Helper: Multi-Turn Conversation with Genie Space ---
def send_to_genie(prompt: str) -> dict:
    conv_id = st.session_state.get("genie_conversation_id")
    if not conv_id:
        msg = w.genie.start_conversation_and_wait(
            space_id=GENIE_SPACE_ID,
            content=prompt
        )
        st.session_state["genie_conversation_id"] = msg.conversation_id
    else:
        msg = w.genie.create_message_and_wait(
            space_id=GENIE_SPACE_ID,
            conversation_id=conv_id,
            content=prompt
        )

    texts, queries, tables, suggestions = [], [], [], []
    for att in (msg.attachments or []):
        if att.text and att.text.content:
            texts.append(att.text.content)
        if att.query and att.query.query:
            if att.query.description:
                texts.append(f"_{att.query.description}_")
            queries.append(att.query.query)
            if SQL_WAREHOUSE_ID:
                try:
                    df_out = query_gold(att.query.query)
                    if not df_out.empty:
                        tables.append(df_out)
                except Exception as exc:
                    texts.append(f"_SQL preview note: {exc}_")
        sq = getattr(att, "suggested_questions", None)
        if sq is not None and getattr(sq, "questions", None):
            suggestions.extend(sq.questions)
    return {"texts": texts, "queries": queries, "tables": tables, "suggestions": suggestions[:3]}


def render_answer(item: dict, idx: int) -> None:
    for t in item.get("texts", []):
        st.markdown(t)
    for j, df_t in enumerate(item.get("tables", [])):
        st.dataframe(df_t, width="stretch", hide_index=True)
        download(df_t, f"genie_answer_{idx}_{j}.csv", key=f"dl_genie_{idx}_{j}")
    for q in item.get("queries", []):
        with st.expander("🔍 SQL generated by Genie"):
            st.code(q, language="sql")
    sugg = item.get("suggestions", [])
    if sugg:
        st.caption("Suggested next questions")
        cols = st.columns(len(sugg))
        for k, s in enumerate(sugg):
            if cols[k].button(s, key=f"sugg_{idx}_{k}", width="stretch"):
                st.session_state["queued_prompt"] = s
                st.rerun()

# ------------------------------------------------------------------ load shared data
if not SQL_WAREHOUSE_ID:
    st.info("Attach your SQL warehouse (`sql-warehouse`) in the app's resources to show live data.")

df_fr = safe_query(FRANCHISE_SQL)
df_pool = safe_query(POOL_SQL)

# ------------------------------------------------------------------ KPI row
if not df_fr.empty:
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Total auction purse", f"₹{df_fr['remaining_purse_cr'].sum():.2f} Cr")
    k2.metric("Open squad slots", int(df_fr['open_slots'].sum()))
    k3.metric("Open overseas slots", int(df_fr['open_overseas_slots'].sum()))
    k4.metric("Auction-eligible players", len(df_pool) if not df_pool.empty else "–")
    lead = df_fr.iloc[0]
    k5.metric("Biggest purse", f"{lead['team_code']} · ₹{lead['remaining_purse_cr']:.2f} Cr")

# ------------------------------------------------------------------ sidebar: franchise + scouting filters
with st.sidebar:
    st.header("Scouting desk")
    teams = df_fr["team_code"].tolist() if not df_fr.empty else []
    sel_team = st.selectbox("Franchise lens", ["All"] + teams,
                           help="Filters the squad lock list on the Franchises tab")
    st.markdown("---")
    st.subheader("Scouting filters")
    st.caption("Apply to the Bowlers and Batters tabs (auction-eligible players only).")
    phase = st.selectbox("Match phase", ["All", "Powerplay", "Middle", "Death"])
    pitch = st.selectbox("Pitch type", ["All", "Batting Paradise", "Balanced / Seam", "Spin-Friendly"])
    seasons = st.select_slider("Seasons", options=list(range(2008, 2027)), value=(2024, 2026))
    min_balls = st.slider("Minimum legal balls", 0, 600, 120, step=10)

PARAMS = {
    "phase": phase,
    "pitch": pitch,
    "season_from": int(seasons[0]),
    "season_to": int(seasons[1]),
    "min_balls": int(min_balls),
}

# ------------------------------------------------------------------ main tabs
tab_fr, tab_bowl, tab_bat, tab_new, tab_genie = st.tabs(
    ["🏟 Franchises", "🎯 Bowlers", "🏏 Batters", "⭐ New faces", "🧞 Genie chat"])

# ---- Franchises ----
with tab_fr:
    st.subheader("Franchise purses after retention (BCCI update, Nov 18 2026)")
    if not df_fr.empty:
        cols = st.columns(2)
        for i, row in df_fr.iterrows():
            with cols[i % 2]:
                st.markdown(
                    f"""<div class="team-card"><h4>{row['team_name']} · {row['team_code']}</h4>
                    <div class="row"><span>Remaining purse</span><b>₹{row['remaining_purse_cr']:.2f} Cr</b></div>
                    <div class="row"><span>Retained (overseas)</span><b>{row['retained_count']} ({row['retained_overseas']})</b></div>
                    <div class="row"><span>Open squad slots</span><b>{int(row['open_slots'])}</b></div>
                    <div class="row"><span>Open overseas slots</span><b>{int(row['open_overseas_slots'])}</b></div>
                    <div class="need">Need: {row['primary_auction_need']}</div></div>""",
                    unsafe_allow_html=True,
                )
        download(df_fr, "franchises_2027.csv", "dl_fr")

        st.subheader("Squad lock status")
        df_av = safe_query(AVAILABILITY_SQL)
        if not df_av.empty:
            if sel_team != "All":
                df_av = df_av[df_av["current_2027_team"] == sel_team]
            counts = df_av["auction_status"].value_counts()
            st.markdown(" ".join(
                f"<span class='badge badge-{s}'>{s}: {counts.get(s, 0)}</span>"
                for s in ["RETAINED", "TRADED", "RETIRED", "AVAILABLE"]
            ), unsafe_allow_html=True)
            st.dataframe(df_av, width="stretch", hide_index=True)
            download(df_av, "squad_lock_status.csv", "dl_av")
    else:
        st.info("No franchise data available — check the attached SQL warehouse resource.")

# ---- Bowlers ----
with tab_bowl:
    st.subheader("Bowling targets (auction-eligible only)")
    st.caption(f"{phase if phase != 'All' else 'All phases'} · {pitch if pitch != 'All' else 'All pitches'} · "
                f"{seasons[0]}–{seasons[1]} · min {min_balls} legal balls")
    df_bowl = safe_query(BOWL_SQL, PARAMS)
    if not df_bowl.empty:
        c1, c2 = st.columns([3, 2])
        with c1:
            st.dataframe(df_bowl, width="stretch", hide_index=True)
            download(df_bowl, "bowler_targets.csv", "dl_bowl")
        with c2:
            chart = alt.Chart(df_bowl.head(15)).mark_bar().encode(
                x=alt.X("economy:Q", title="Economy (lower is better)"),
                y=alt.Y("player_name:N", sort="x", title=None),
                color=alt.Color("role:N", legend=None),
                tooltip=["player_name", "role", "wickets", "economy", "bowling_sr"],
            ).interactive()
            st.altair_chart(chart, use_container_width=True)
    else:
        st.info("No bowlers match these filters — try lowering the minimum balls or widening the seasons.")

# ---- Batters ----
with tab_bat:
    st.subheader("Batting targets (auction-eligible only)")
    st.caption(f"{phase if phase != 'All' else 'All phases'} · {pitch if pitch != 'All' else 'All pitches'} · "
                f"{seasons[0]}–{seasons[1]} · min {min_balls} legal balls")
    df_bat = safe_query(BAT_SQL, PARAMS)
    if not df_bat.empty:
        c1, c2 = st.columns([3, 2])
        with c1:
            st.dataframe(df_bat, width="stretch", hide_index=True)
            download(df_bat, "batter_targets.csv", "dl_bat")
        with c2:
            chart = alt.Chart(df_bat.head(15)).mark_bar().encode(
                x=alt.X("strike_rate:Q", title="Strike rate"),
                y=alt.Y("player_name:N", sort="-x", title=None),
                color=alt.Color("role:N", legend=None),
                tooltip=["player_name", "role", "runs", "strike_rate", "boundary_pct"],
            ).interactive()
            st.altair_chart(chart, use_container_width=True)
    else:
        st.info("No batters match these filters — try lowering the minimum balls or widening the seasons.")

# ---- New faces ----
with tab_new:
    st.subheader("Uncapped and debutant profiles (IPL 2026 squads, no IPL deliveries)")
    df_new = safe_query(NEW_FACES_SQL)
    if not df_new.empty:
        st.dataframe(df_new.drop(columns=["background_summary"]), width="stretch", hide_index=True)
        download(df_new, "new_faces.csv", "dl_new")
        with st.expander("Background summaries"):
            for _, r in df_new.iterrows():
                st.markdown(f"**{r['player_name']}** — {r['background_summary']}")
    else:
        st.info("No new-face data available.")

# ---- Genie chat ----
with tab_genie:
    st.subheader("Ask the IPL 2027 Auction Analyst")
    st.caption("Answers come from the certified gold tables; the SQL Genie generates is shown for transparency.")
    if "genie_messages" not in st.session_state:
        st.session_state["genie_messages"] = []
    if not st.session_state["genie_messages"]:
        starters = [
            "Which franchises have the biggest purse gaps?",
            "Best death-overs bowlers available in the auction",
            "Top powerplay batters in the pool since 2023",
        ]
        scols = st.columns(len(starters))
        for k, s in enumerate(starters):
            if scols[k].button(s, key=f"starter_{k}", width="stretch"):
                st.session_state["queued_prompt"] = s
                st.rerun()
    for i, item in enumerate(st.session_state["genie_messages"]):
        render_answer(item, i)
    queued = st.session_state.pop("queued_prompt", None)
    user_text = st.chat_input("Ask about players, phases, franchises…")
    prompt = queued or user_text
    if prompt:
        with st.spinner("Genie is thinking…"):
            try:
                item = send_to_genie(prompt)
            except Exception as exc:
                st.error(f"Genie request failed: {exc}")
                item = None
        if item:
            st.session_state["genie_messages"].append(item)
        st.rerun()
