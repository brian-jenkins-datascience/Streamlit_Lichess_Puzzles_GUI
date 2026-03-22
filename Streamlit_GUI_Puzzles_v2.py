
"""
Created on Wed Mar  4 14:00:59 2026

@author: Brian
"""

#%%
import os
import streamlit as st
import sqlite3
import pandas as pd
import chess
import chess.svg

from datetime import datetime

# --- Configuration & Database Connection ---
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lichess_puzzles.db")
TABLE_NAME = "puzzles"
RESULTS_TABLE = "puzzle_results"

def get_connection():
    return sqlite3.connect(DB_PATH)

def init_results_table():
    with get_connection() as conn:
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {RESULTS_TABLE} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                PuzzleId TEXT NOT NULL,
                solved INTEGER NOT NULL,
                timestamp TEXT NOT NULL
            )
        """)
        conn.commit()

init_results_table()

def record_result(puzzle_id, solved):
    with get_connection() as conn:
        conn.execute(
            f"INSERT INTO {RESULTS_TABLE} (PuzzleId, solved, timestamp) VALUES (?, ?, ?)",
            (puzzle_id, int(solved), datetime.now().isoformat())
        )
        conn.commit()

def get_results_for_puzzles(puzzle_ids):
    """Return a dict of {PuzzleId: list of (solved, timestamp)} for given ids."""
    if not puzzle_ids:
        return {}
    with get_connection() as conn:
        placeholders = ",".join("?" for _ in puzzle_ids)
        rows = conn.execute(
            f"SELECT PuzzleId, solved, timestamp FROM {RESULTS_TABLE} WHERE PuzzleId IN ({placeholders}) ORDER BY timestamp",
            list(puzzle_ids)
        ).fetchall()
    results = {}
    for pid, solved, ts in rows:
        results.setdefault(pid, []).append((bool(solved), ts))
    return results

st.set_page_config(page_title="Lichess Puzzle Solver", layout="wide")

# --- Sidebar: Puzzle Source ---
st.sidebar.header("Puzzle Source")
load_mode = st.sidebar.radio("Load puzzles from", ["Database Filters", "CSV File"], horizontal=True)

st.sidebar.markdown("---")
st.sidebar.header("Puzzle Mode")
puzzle_mode = st.sidebar.radio("Mode", ["Standard", "Blunder Check"], horizontal=True, key="puzzle_mode_radio")
blunder_mode = (puzzle_mode == "Blunder Check")
if blunder_mode:
    st.sidebar.caption("The first move is shown above the board. Visualize why it's a blunder, then step through the refutation.")

@st.cache_data
def load_puzzles_by_ids(puzzle_ids):
    """Fetch full puzzle rows from the DB for a list of PuzzleIds."""
    if not puzzle_ids:
        return pd.DataFrame()
    with get_connection() as conn:
        placeholders = ",".join("?" for _ in puzzle_ids)
        query = f"SELECT * FROM {TABLE_NAME} WHERE PuzzleId IN ({placeholders})"
        return pd.read_sql(query, conn, params=list(puzzle_ids))

if load_mode == "CSV File":
    uploaded_csv = st.sidebar.file_uploader("Upload a results CSV", type=["csv"])
    if uploaded_csv is not None:
        csv_df = pd.read_csv(uploaded_csv)
        if "PuzzleId" not in csv_df.columns:
            st.error("CSV must contain a 'PuzzleId' column.")
            st.stop()
        unique_ids = csv_df["PuzzleId"].unique().tolist()
        df = load_puzzles_by_ids(tuple(unique_ids))
        if df.empty:
            st.warning("None of the PuzzleIds from the CSV were found in the database.")
            st.stop()
        # Preserve the CSV ordering
        df = df.set_index("PuzzleId").loc[[pid for pid in unique_ids if pid in df.set_index("PuzzleId").index]].reset_index()
        st.sidebar.success(f"Loaded {len(df)} puzzles from CSV.")
    else:
        st.info("Upload a CSV file in the sidebar to load puzzles for review.")
        st.stop()
else:
    # --- Sidebar Filters ---
    st.sidebar.header("Filter Puzzles")
    min_r, max_r = st.sidebar.slider("Rating Range", 600, 3000, (1200, 1800))
    limit = st.sidebar.number_input("Limit", 1, 500, 20)

    # Fetch unique themes for multiselect
    @st.cache_data
    def get_all_themes():
        with get_connection() as conn:
            df_themes = pd.read_sql(f"SELECT Themes FROM {TABLE_NAME} LIMIT 10000", conn)
            return sorted(set([t for row in df_themes['Themes'].str.split() for t in row]))

    selected_themes = st.sidebar.multiselect("Themes (AND logic)", get_all_themes())

    # --- Data Loading (Even Distribution) ---
    @st.cache_data
    def load_puzzles(min_rating, max_rating, themes, num_puzzles):
        with get_connection() as conn:
            theme_clauses = " ".join([f"AND Themes LIKE '%{t}%'" for t in themes])
            query = f"""
            SELECT * FROM (
                SELECT *, ROW_NUMBER() OVER (ORDER BY Rating) as row_num
                FROM {TABLE_NAME}
                WHERE Rating BETWEEN {min_rating} AND {max_rating} {theme_clauses}
            ) t
            WHERE row_num % MAX(1, (SELECT COUNT(*) FROM {TABLE_NAME} WHERE Rating BETWEEN {min_rating} AND {max_rating} {theme_clauses}) / {num_puzzles}) = 0
            LIMIT {num_puzzles}
            """
            return pd.read_sql(query, conn)

    df = load_puzzles(min_r, max_r, selected_themes, limit)

    if df.empty:
        st.warning("No puzzles found with these criteria.")
        st.stop()

# --- Selection & Session State ---
if "selected_idx" not in st.session_state:
    st.session_state.selected_idx = 0

# Clamp index to valid range when dataset changes; guard against stale non-int widget state
try:
    st.session_state.selected_idx = min(int(st.session_state.selected_idx), len(df) - 1)
except (TypeError, ValueError):
    st.session_state.selected_idx = 0
st.session_state.selected_idx = max(0, st.session_state.selected_idx)

def on_selectbox_change():
    st.session_state.selected_idx = st.session_state._puzzle_selectbox

# Keep the selectbox widget in sync when navigation buttons change selected_idx
st.session_state["_puzzle_selectbox"] = st.session_state.selected_idx

selected_idx = st.selectbox(
    "Select Puzzle", range(len(df)),
    index=st.session_state.selected_idx,
    format_func=lambda x: f"ID: {df.iloc[x]['PuzzleId']} (Rating: {df.iloc[x]['Rating']})",
    key="_puzzle_selectbox",
    on_change=on_selectbox_change
)
st.session_state.selected_idx = selected_idx
p = df.iloc[selected_idx]

# --- Fix: Ensure show_san is initialized ---
if "show_san" not in st.session_state:
    st.session_state.show_san = False

default_step = 0 if blunder_mode else 1

# Reset state when puzzle changes or mode changes
if (
    "move_step" not in st.session_state
    or st.session_state.get("current_puzzle_id") != p['PuzzleId']
    or st.session_state.get("current_mode") != blunder_mode
):
    st.session_state.move_step = default_step
    st.session_state.current_puzzle_id = p['PuzzleId']
    st.session_state.current_mode = blunder_mode
    st.session_state.show_san = False

# ... (rest of your logic) ...


# --- Logic: Generate SAN and Board ---
board = chess.Board(p['FEN'])
uci_moves = p['Moves'].split()
san_moves = []
temp_board = chess.Board(p['FEN'])

for m in uci_moves:
    san_moves.append(temp_board.san(chess.Move.from_uci(m)))
    temp_board.push_uci(m)

# Advance board to current step
if blunder_mode:
    # move_step=0: show FEN (pre-blunder). move_step>0: play move 0 through move_step
    # so the refutation moves are legal on the board, but only the refutation move is highlighted
    if st.session_state.move_step > 0:
        for i in range(st.session_state.move_step + 1):
            if i < len(uci_moves):
                board.push_uci(uci_moves[i])
else:
    for i in range(st.session_state.move_step):
        if i < len(uci_moves):
            board.push_uci(uci_moves[i])

# --- Preload results for current puzzle set ---
all_results = get_results_for_puzzles(df['PuzzleId'].tolist())

# --- UI Layout ---
col1, col2 = st.columns([1, 1.5])

with col1:
    st.subheader("Puzzle Details")
    st.write(f"**Rating:** {p['Rating']} | **Themes:** {p['Themes']}")

    # --- Puzzle Navigation ---
    st.markdown("### Puzzle Navigation")
    pn1, pn2 = st.columns(2)
    if pn1.button("⬅️ Prev Puzzle", disabled=(selected_idx == 0)):
        st.session_state.selected_idx = selected_idx - 1
        st.rerun()
    if pn2.button("Next Puzzle ➡️", disabled=(selected_idx >= len(df) - 1)):
        st.session_state.selected_idx = selected_idx + 1
        st.rerun()

    # --- Move Controls ---
    st.markdown("### Move Controls")
    c1, c2, c3 = st.columns(3)
    min_step = 0 if blunder_mode else 1
    max_step = len(uci_moves) - 1 if blunder_mode else len(uci_moves)
    if c1.button("⬅️ Prev Move"):
        st.session_state.move_step = max(min_step, st.session_state.move_step - 1)
        st.rerun()
    if c2.button("Next Move ➡️"):
        st.session_state.move_step = min(max_step, st.session_state.move_step + 1)
        st.rerun()
    if c3.button("Reset"):
        st.session_state.move_step = min_step
        st.rerun()

    # --- Mark Solved / Unsolved ---
    st.markdown("### Mark Result")
    m1, m2 = st.columns(2)
    if m1.button("✅ Solved"):
        record_result(p['PuzzleId'], True)
        st.rerun()
    if m2.button("❌ Missed"):
        record_result(p['PuzzleId'], False)
        st.rerun()

    # Show result history for current puzzle
    cur_results = all_results.get(p['PuzzleId'], [])
    if cur_results:
        latest_solved, latest_ts = cur_results[-1]
        icon = "✅" if latest_solved else "❌"
        st.caption(f"Last result: {icon}  ({latest_ts[:19]})  |  Attempts: {len(cur_results)}")
    else:
        st.caption("No attempts recorded yet.")

    st.markdown("---")
    # Use the session state variable as the value
    reveal_label = "Reveal Refutation" if blunder_mode else "Reveal SAN Solution"
    show_solution = st.checkbox(reveal_label, value=st.session_state.show_san)

    # Update state based on checkbox
    st.session_state.show_san = show_solution

    if st.session_state.show_san:
        if blunder_mode:
            # Exclude the blunder move (index 0); show the refutation moves only
            solution_moves = san_moves[1:]
            formatted_moves = [
                f"**{m}**" if i == st.session_state.move_step - 1 else m
                for i, m in enumerate(solution_moves)
            ]
            st.markdown(f"**Refutation:** {' '.join(formatted_moves)}")
        else:
            formatted_moves = [f"**{m}**" if i == st.session_state.move_step - 1 else m for i, m in enumerate(san_moves)]
            st.markdown(f"**Moves:** {' '.join(formatted_moves)}")
    else:
        st.info("Solution hidden. Use the checkbox to reveal moves.")


with col2:
    # Orientation: player's turn (after the first computer move)
    initial_board = chess.Board(p['FEN'])
    initial_board.push_uci(uci_moves[0])
    player_color = initial_board.turn

    if blunder_mode:
        blunder_san = san_moves[0]
        st.markdown(f"### ⚠️ Blunder to visualize: **{blunder_san}**")
        orientation = not player_color  # flipped: perspective of the side playing the blunder
        if st.session_state.move_step == 0:
            board_svg = chess.svg.board(board=board, orientation=orientation, size=500)
        else:
            last_move = chess.Move.from_uci(uci_moves[st.session_state.move_step])
            board_svg = chess.svg.board(board=board, orientation=orientation, lastmove=last_move, size=500)
    else:
        last_move = chess.Move.from_uci(uci_moves[st.session_state.move_step - 1])
        board_svg = chess.svg.board(board=board, orientation=player_color, lastmove=last_move, size=500)

    st.image(board_svg)

# --- Sidebar: Woodpecker Review Summary ---
st.sidebar.markdown("---")
st.sidebar.header("Woodpecker Review")
total_attempted = sum(1 for pid in df['PuzzleId'] if pid in all_results)
total_correct_latest = sum(
    1 for pid in df['PuzzleId']
    if pid in all_results and all_results[pid][-1][0]
)
st.sidebar.metric("Attempted", f"{total_attempted}/{len(df)}")
st.sidebar.metric("Correct (latest attempt)", f"{total_correct_latest}/{total_attempted}" if total_attempted else "—")

export_filename = st.sidebar.text_input("Export filename", value="puzzle_results.csv")
export_dir = st.sidebar.text_input("Export directory", value=r"C:\Users\Brian\Documents")

if st.sidebar.button("Export Results to CSV"):
    all_puzzle_ids = df['PuzzleId'].tolist()
    with get_connection() as conn:
        placeholders = ",".join("?" for _ in all_puzzle_ids)
        results_df = pd.read_sql(
            f"SELECT * FROM {RESULTS_TABLE} WHERE PuzzleId IN ({placeholders})",
            conn, params=all_puzzle_ids
        )
    # Build a row for every puzzle; unattempted ones get NaN for result columns
    all_puzzles_df = pd.DataFrame({"PuzzleId": all_puzzle_ids})
    if not results_df.empty:
        export_df = all_puzzles_df.merge(results_df, on="PuzzleId", how="left")
    else:
        export_df = all_puzzles_df
        export_df["solved"] = None
        export_df["timestamp"] = None
    # Ensure filename ends with .csv
    fname = export_filename if export_filename.endswith(".csv") else export_filename + ".csv"
    export_path = os.path.join(export_dir, fname)
    export_df.to_csv(export_path, index=False)
    st.sidebar.success(f"Saved to {export_path}")