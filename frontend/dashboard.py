import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import sys
import os
from datetime import datetime, timedelta
sys.path.append(os.path.join(os.path.dirname(__file__), '..'))
from ai.coach import ask_atlas, get_weekly_checkin
from backend.db import DEFAULT_DB, MAX_UPLOAD_MB, SessionDB, connect, validate_hevy_csv
from backend.plateau_detector import detect_plateaus, featured_lifts, format_trend

st.set_page_config(page_title="Project Atlas", page_icon="🏋️", layout="wide")

# Public demo is read-only. Set OWNER_MODE = "true" in Streamlit secrets
# (or as an env var) to unlock upload, goals, notes and deletes.
def _owner_mode():
    try:
        val = st.secrets.get("OWNER_MODE", "")
    except Exception:
        val = ""
    return str(val or os.environ.get("OWNER_MODE", "")).lower() == "true"

OWNER = _owner_mode()

# ── AI usage limits (public demo only) ─────────────────────────
# Every check-in or chat answer is a paid Claude API call. The public demo
# caps calls per visitor session and across all visitors per day, so one
# person (or a bot) can't drain the API budget. Owner mode is unlimited.
# Override in Streamlit secrets or env vars if needed.
def _limit(name, default):
    try:
        val = st.secrets.get(name, None)
    except Exception:
        val = None
    try:
        return int(val if val is not None else os.environ.get(name, default))
    except (TypeError, ValueError):
        return default

SESSION_AI_LIMIT = _limit("SESSION_AI_LIMIT", 6)   # calls per visitor session
DAILY_AI_LIMIT = _limit("DAILY_AI_LIMIT", 150)     # calls per day, all visitors
MAX_QUESTION_CHARS = 500

@st.cache_resource
def _daily_counter():
    # Shared by every session on this server; resets when the day changes
    # (and when the app restarts, which only makes it more generous).
    return {"date": None, "count": 0}

def _ai_call_allowed():
    """Return (allowed, message). Does not consume a call."""
    if OWNER:
        return True, ""
    counter = _daily_counter()
    today = datetime.now().date()
    if counter["date"] != today:
        counter["date"], counter["count"] = today, 0
    if counter["count"] >= DAILY_AI_LIMIT:
        return False, "Atlas has reached today's limit for the public demo. Please come back tomorrow."
    if st.session_state.get("ai_calls", 0) >= SESSION_AI_LIMIT:
        return False, (f"You've used all {SESSION_AI_LIMIT} AI responses for this demo session. "
                       "Thanks for trying Atlas!")
    return True, ""

def _record_ai_call():
    if OWNER:
        return
    st.session_state["ai_calls"] = st.session_state.get("ai_calls", 0) + 1
    _daily_counter()["count"] += 1

# ── Header ────────────────────────────────────────────────────
st.title("🏋️ Project Atlas")
st.subheader("An AI strength coach that interprets training data, not just tracks it")

# ── Welcome ───────────────────────────────────────────────────
st.header("Your lifts, explained.")
st.write("Track your strength, spot plateaus, and get coaching from your own data.")
st.radio(
    "How long have you been lifting?",
    ["Under 1 year", "1–3 years", "3+ years"],
    index=None,
    key="level",
)

intro = st.container()  # filled in below, once we know which dataset is active

# ── Try Atlas with your own data (any visitor) ─────────────────
# The upload becomes an in-memory SQLite database owned by this session
# (backend/db.py: SessionDB). It is never written to disk, the repo or
# data/atlas.db, and it is freed when the session ends or the visitor
# switches back. It is separate from the owner-only rebuild further down.
st.subheader("🧪 Try Atlas with your own data")
st.caption(
    f"Upload your Hevy workout export (CSV, up to {MAX_UPLOAD_MB} MB). In Hevy: Settings → Export & Import Data → "
    "Export Workouts. Your file is processed only for this visit: it isn't saved, and it's deleted when you "
    "close the tab or switch back. If you use the check-in or chat, a summary of your training is sent to "
    "Claude (Anthropic) to generate the coaching."
)
st.session_state.setdefault("upload_widget", 0)
visitor_file = st.file_uploader("Upload your Hevy CSV export", type="csv",
                                key=f"visitor_upload_{st.session_state.upload_widget}")

def _drop_upload():
    upload = st.session_state.pop("upload_db", None)
    if upload is not None:
        upload.close()

if visitor_file is None:
    _drop_upload()
    st.session_state.pop("upload_file_id", None)
    st.session_state.pop("upload_error", None)
elif visitor_file.file_id != st.session_state.get("upload_file_id"):
    _drop_upload()
    st.session_state.upload_file_id = visitor_file.file_id
    st.session_state.upload_error = None
    if visitor_file.size > MAX_UPLOAD_MB * 1024 * 1024:
        upload_df, err = None, f"This file is {visitor_file.size / 1024 / 1024:.1f} MB. The limit is {MAX_UPLOAD_MB} MB."
    else:
        upload_df, err = validate_hevy_csv(visitor_file.getvalue())
    if err:
        st.session_state.upload_error = err
    else:
        st.session_state.upload_db = SessionDB(upload_df, visitor_file.name)

if st.session_state.get("upload_error"):
    st.error(st.session_state.upload_error)

upload = st.session_state.get("upload_db")
viewing_upload = upload is not None
active_db = upload.uri if viewing_upload else DEFAULT_DB

if viewing_upload and st.button("← Back to Kevin's demo"):
    _drop_upload()
    st.session_state.upload_widget += 1  # a fresh key empties the uploader
    st.rerun()

# A new dataset starts a fresh conversation, so the coach never mixes two people's data.
if st.session_state.get("dataset") != active_db:
    st.session_state.dataset = active_db
    st.session_state.messages = []
    st.session_state.weekly_checkin = None

conn = connect(active_db)

_range = pd.read_sql_query("SELECT MIN(start_time) AS a, MAX(start_time) AS b FROM sets", conn).iloc[0]
_start = pd.to_datetime(_range['a']).strftime('%B %Y')
_end = pd.to_datetime(_range['b']).strftime('%B %d, %Y')
with intro:
    if viewing_upload:
        st.info(
            f"**You're viewing your own data** from `{upload.filename}`: {upload.rows:,} rows, {_start} – {_end}. "
            f"Everything below, including the check-in and chat, now uses your export. "
            f"Goals and notes aren't available for uploaded data."
        )
    else:
        st.info(
            f"**Project Atlas** is built by **Kevin Wu**. Everything below is Kevin's own lifting history, "
            f"exported from the Hevy app ({_start} – {_end}). Atlas tracks **e1RM** (estimated one-rep max) "
            f"trends to spot plateaus, forecasts goals, and uses **Claude** to turn the numbers plus Kevin's "
            f"own training notes into check-ins and answers. Try **Generate Check-in** or ask Atlas a question at the bottom."
        )
        if not OWNER:
            st.caption("🔒 Kevin's data is read-only: goals and notes are disabled. "
                       "You can try Atlas with your own Hevy export below.")

# ── CSV Re-upload (owner only) ─────────────────────────────────
# Rebuilds Kevin's permanent data. Always writes to DEFAULT_DB, and is hidden
# while a visitor upload is active so the two can't be confused.
uploaded_file = None
if OWNER and not viewing_upload:
    st.subheader("🔄 Update Training Data")
    st.caption("Export your latest workouts from Hevy and upload the CSV to refresh Atlas.")
    uploaded_file = st.file_uploader("Upload Hevy CSV export", type="csv", key="owner_rebuild_upload")
elif OWNER:
    st.caption("🔄 Switch back to Kevin's demo to rebuild Kevin's training data.")

if uploaded_file is not None:
    new_df = pd.read_csv(uploaded_file)

    required_columns = {'title', 'start_time', 'exercise_title', 'set_type', 'weight_lbs', 'reps'}
    missing = required_columns - set(new_df.columns)

    if missing:
        st.error(f"This CSV is missing required columns: {', '.join(missing)}. Upload a valid Hevy export.")
    else:
        if st.button("Confirm and Rebuild Database"):
            new_df['start_time'] = pd.to_datetime(new_df['start_time'], errors='coerce').dt.strftime('%Y-%m-%d %H:%M:%S')
            new_df.to_csv('data/workout_data.csv', index=False)
            rebuild_conn = connect(DEFAULT_DB)
            new_df.to_sql('sets', rebuild_conn, if_exists='replace', index=False)
            rebuild_conn.close()
            latest_date = pd.to_datetime(new_df['start_time'], errors='coerce').max()
            st.success(f"Database updated! {len(new_df):,} sets loaded. Latest workout: {latest_date.strftime('%B %d, %Y')}")
            st.rerun()

st.divider()

# ── Metric Cards ──────────────────────────────────────────────
# Kevin's demo shows his three headline lifts; an upload shows its most-trained ones.
def _pr(exercise):
    return pd.read_sql_query("""
        SELECT MAX(weight_lbs) as pr FROM sets
        WHERE exercise_title = ? AND set_type = 'normal'
    """, conn, params=(exercise,)).iloc[0]['pr']

if viewing_upload:
    pr_cards = [(f"{lift} PR", lift) for lift in featured_lifts(conn, 3)]
else:
    pr_cards = [("Squat PR", 'Squat (Barbell)'), ("Bench PR", 'Bench Press (Barbell)'),
                ("Trap Bar Deadlift PR", 'Deadlift (Trap bar)')]

metric_cols = st.columns(4)
with metric_cols[0]:
    total_sets = pd.read_sql_query("SELECT COUNT(*) as count FROM sets WHERE set_type='normal'", conn).iloc[0]['count']
    st.metric("Total Sets Logged", f"{total_sets:,}")
for col, (label, lift) in zip(metric_cols[1:], pr_cards):
    with col:
        pr = _pr(lift)
        st.metric(label, f"{pr:g} lbs" if viewing_upload and pd.notna(pr) else
                         f"{int(pr)} lbs" if pd.notna(pr) else "—")

st.divider()

# ── Weekly Check-in ───────────────────────────────────────────
st.subheader("📋 Weekly Check-in")
st.caption("Atlas proactively summarizes the last 7 days of training in your export (the week ending at your latest workout)."
           if viewing_upload else "Atlas proactively summarizes your last 7 days of training.")

if "weekly_checkin" not in st.session_state:
    st.session_state.weekly_checkin = None

col_btn1, col_btn2 = st.columns([1, 5])
with col_btn1:
    if st.button("Generate Check-in"):
        allowed, limit_msg = _ai_call_allowed()
        if not allowed:
            st.warning(limit_msg)
        else:
            with st.spinner("Atlas is reviewing your week..."):
                st.session_state.weekly_checkin = get_weekly_checkin(level=st.session_state.get("level"), db=active_db)
            _record_ai_call()

if st.session_state.weekly_checkin:
    st.markdown(st.session_state.weekly_checkin)
    with col_btn2:
        st.download_button(
            label="⬇ Export as .txt",
            data=st.session_state.weekly_checkin,
            file_name="atlas_weekly_checkin.txt",
            mime="text/plain"
        )

st.divider()

# ── Plateau Detection ─────────────────────────────────────────
st.subheader("🔍 Plateau & Progress Monitor")
plateau_data = detect_plateaus(db=active_db)
if not plateau_data:
    st.caption("Not enough recent sessions to judge any lift yet. Atlas needs a lift trained on at least "
               "8 separate days, 6 of them in the last 12 weeks of the export.")
cols = st.columns(3)
col_idx = 0
for lift, data in plateau_data.items():
    with cols[col_idx % 3]:
        best_label = "All-time best e1RM" if data['metric'] == 'e1rm' else "All-time best"
        detail = (f"{best_label}: {data['all_time_best']} {data['unit']}"
                  f"\n\nTrend: {format_trend(data)}")
        if data['plateau']:
            st.error(f"⚠️ {lift}\n\n{detail}")
        else:
            st.success(f"✅ {lift}\n\n{detail}")
    col_idx += 1

st.divider()

# ── Goal Tracking ─────────────────────────────────────────────
st.subheader("🎯 Goal Tracking")
st.caption("Set a target and Atlas will estimate when you'll get there based on your rate of progress.")

if viewing_upload:
    st.caption("Goals aren't available for uploaded data. They're part of Kevin's demo.")
else:
    goals_conn = connect(DEFAULT_DB)
    goals_conn.execute("""
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exercise TEXT NOT NULL,
            target_weight REAL NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    goals_conn.commit()

    all_exercises_for_goals = pd.read_sql_query("""
        SELECT DISTINCT exercise_title FROM sets
        WHERE set_type = 'normal' AND weight_lbs > 0
        ORDER BY exercise_title
    """, conn)
    exercise_options = all_exercises_for_goals['exercise_title'].tolist()

    if OWNER:
        col_g1, col_g2, col_g3 = st.columns([3, 2, 1])
        with col_g1:
            goal_exercise = st.selectbox("Exercise", exercise_options,
                index=exercise_options.index('Squat (Barbell)') if 'Squat (Barbell)' in exercise_options else 0,
                key="goal_exercise_select")
        with col_g2:
            goal_target = st.number_input("Target weight (lbs)", min_value=1, max_value=2000, value=450, step=5)
        with col_g3:
            st.write("")
            st.write("")
            if st.button("Set Goal"):
                goals_conn.execute("DELETE FROM goals WHERE exercise = ?", (goal_exercise,))
                goals_conn.execute("INSERT INTO goals (exercise, target_weight) VALUES (?, ?)",
                    (goal_exercise, goal_target))
                goals_conn.commit()
                st.success(f"Goal set: {goal_exercise} → {goal_target} lbs")
                st.rerun()

    goals = pd.read_sql_query("SELECT * FROM goals ORDER BY created_at DESC", goals_conn)
    goals_conn.close()

    if not goals.empty:
        for _, goal in goals.iterrows():
            exercise = goal['exercise']
            target = goal['target_weight']

            pr_result = pd.read_sql_query("""
                SELECT MAX(weight_lbs) as pr
                FROM sets
                WHERE exercise_title = ?
                AND set_type = 'normal' AND weight_lbs > 0
            """, conn, params=(exercise,))
            current_pr = pr_result['pr'].iloc[0] if not pr_result.empty else 0

            if current_pr is None:
                continue

            pct_complete = min((current_pr / target) * 100, 100)
            lbs_remaining = max(target - current_pr, 0)

            pr_history = pd.read_sql_query("""
                SELECT date(start_time) as date, MAX(weight_lbs) as max_weight
                FROM sets
                WHERE exercise_title = ?
                AND set_type = 'normal' AND weight_lbs > 0
                GROUP BY date(start_time)
                ORDER BY date
            """, conn, params=(exercise,))

            eta_str = "Unknown"
            weekly_rate = None
            if len(pr_history) >= 4:
                pr_history['date'] = pd.to_datetime(pr_history['date'])
                pr_history['running_max'] = pr_history['max_weight'].cummax()
                first_pr = pr_history['running_max'].iloc[0]
                last_pr = pr_history['running_max'].iloc[-1]
                first_date = pr_history['date'].iloc[0]
                last_date = pr_history['date'].iloc[-1]
                weeks_elapsed = max((last_date - first_date).days / 7, 1)
                weekly_rate = (last_pr - first_pr) / weeks_elapsed

                if weekly_rate > 0 and lbs_remaining > 0:
                    weeks_to_goal = lbs_remaining / weekly_rate
                    eta_date = datetime.now() + timedelta(weeks=weeks_to_goal)
                    eta_str = eta_date.strftime("%B %Y")
                elif lbs_remaining == 0:
                    eta_str = "Goal reached! 🎉"

            # Display goal card with delete button
            col_title, col_del = st.columns([11, 1])
            with col_title:
                st.markdown(f"**{exercise}** — Target: {target} lbs")
            with col_del:
                if OWNER and st.button("🗑", key=f"del_goal_{int(goal['id'])}"):
                    del_conn = connect(DEFAULT_DB)
                    del_conn.execute("DELETE FROM goals WHERE id = ?", (int(goal['id']),))
                    del_conn.commit()
                    del_conn.close()
                    st.rerun()
            col_prog, col_stats = st.columns([3, 2])
            with col_prog:
                st.progress(pct_complete / 100)
            with col_stats:
                rate_str = f"{weekly_rate:.1f} lbs/week" if weekly_rate and weekly_rate > 0 else "Calculating..."
                st.markdown(f"**{current_pr} / {target} lbs** ({pct_complete:.1f}%) — "
                           f"{lbs_remaining} lbs to go · {rate_str} · ETA: **{eta_str}**")
            st.write("")
    else:
        st.caption("No goals set yet. Add one above.")

st.divider()

# ── Exercise Selector Chart ───────────────────────────────────
st.subheader("📈 Exercise Progression")

all_exercises = pd.read_sql_query("""
    SELECT DISTINCT exercise_title
    FROM sets
    WHERE set_type = 'normal' AND weight_lbs > 0
    ORDER BY exercise_title
""", conn)

exercise_list = all_exercises['exercise_title'].tolist()
_featured = featured_lifts(conn, 1) if viewing_upload else []
default_lift = _featured[0] if _featured else 'Squat (Barbell)'
default_idx = exercise_list.index(default_lift) if default_lift in exercise_list else 0
selected_exercise = st.selectbox("Select an exercise:", exercise_list, index=default_idx)

exercise_data = pd.read_sql_query("""
    SELECT start_time as date, MAX(weight_lbs) as max_weight
    FROM sets
    WHERE exercise_title = ?
    AND set_type = 'normal' AND weight_lbs > 0
    GROUP BY date
    ORDER BY date
""", conn, params=(selected_exercise,))

exercise_data['date'] = pd.to_datetime(exercise_data['date'], errors='coerce')
exercise_data = exercise_data.dropna(subset=['date'])
exercise_data = exercise_data.sort_values('date').reset_index(drop=True)

exercise_data['prev_max'] = exercise_data['max_weight'].shift(1).fillna(0)
exercise_data['running_max'] = exercise_data['max_weight'].cummax()
exercise_data['is_pr'] = exercise_data['max_weight'] > exercise_data['prev_max'].cummax()
pr_points = exercise_data[exercise_data['is_pr']]

fig = go.Figure()
fig.add_trace(go.Scatter(
    x=exercise_data['date'],
    y=exercise_data['max_weight'],
    mode='lines',
    name='Max Weight',
    line=dict(color='#4C9BE8', width=2)
))
fig.add_trace(go.Scatter(
    x=pr_points['date'],
    y=pr_points['max_weight'],
    mode='markers',
    name='PR ⭐',
    marker=dict(color='gold', size=10, symbol='star'),
    text=[f"PR: {w} lbs" for w in pr_points['max_weight']],
    hovertemplate='%{text}<br>%{x}<extra></extra>'
))
fig.update_layout(
    plot_bgcolor='rgba(0,0,0,0)',
    paper_bgcolor='rgba(0,0,0,0)',
    xaxis=dict(showgrid=False),
    xaxis_title='Session date',
    yaxis=dict(showgrid=True, gridcolor='rgba(128,128,128,0.2)', title='Top set weight (lbs)',
               range=[max(exercise_data['max_weight'].min() * 0.9, 0),
                      exercise_data['max_weight'].max() * 1.1] if not exercise_data.empty else None),
    legend=dict(orientation='h', yanchor='bottom', y=1.02),
    margin=dict(l=0, r=0, t=30, b=0),
    height=400
)
st.plotly_chart(fig, width="stretch")

st.divider()

# ── Volume by Workout Type ────────────────────────────────────
st.subheader("📊 Total Sets by Workout Type")
volume = pd.read_sql_query("""
    SELECT title, COUNT(*) as total_sets
    FROM sets WHERE set_type = 'normal'
    GROUP BY title ORDER BY total_sets DESC
""", conn)
vol_fig = go.Figure(go.Bar(
    x=volume['title'].tolist(),
    y=volume['total_sets'].astype(int).tolist(),
    marker_color='#4C9BE8',
    text=volume['total_sets'].astype(int).tolist(),
    textposition='outside',
    hovertemplate='%{x}<br>%{y:,} sets<extra></extra>'
))
vol_fig.update_layout(
    plot_bgcolor='rgba(0,0,0,0)',
    paper_bgcolor='rgba(0,0,0,0)',
    yaxis=dict(range=[0, int(volume['total_sets'].max() * 1.15)] if not volume.empty else None,
               title='Working sets', showgrid=True, gridcolor='rgba(128,128,128,0.2)'),
    xaxis=dict(title=None, tickangle=0, automargin=True),
    margin=dict(l=0, r=0, t=20, b=0),
    height=380
)
st.plotly_chart(vol_fig, width="stretch", key="volume_chart")

st.divider()

# ── Athlete Notes ─────────────────────────────────────────────
st.subheader("📝 Athlete Notes")
st.caption("Log context Atlas can't see in the data — injuries, sleep, life stuff.")

if viewing_upload:
    st.caption("Notes aren't available for uploaded data. They're part of Kevin's demo.")
else:
    notes_conn = connect(DEFAULT_DB)
    notes_conn.execute("""
        CREATE TABLE IF NOT EXISTS athlete_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            note TEXT NOT NULL
        )
    """)
    notes_conn.commit()

    new_note = st.text_area("Add a note:", placeholder="e.g. Wrist strain starting today. Skipping hang cleans for 2 weeks.") if OWNER else ""
    if OWNER and st.button("Save Note"):
        if new_note.strip():
            notes_conn.execute("INSERT INTO athlete_notes (note) VALUES (?)", (new_note.strip(),))
            notes_conn.commit()
            st.success("Note saved!")
            st.rerun()
        else:
            st.warning("Note is empty.")

    notes = pd.read_sql_query("SELECT id, created_at, note FROM athlete_notes ORDER BY created_at DESC", notes_conn)

    if not notes.empty:
        for _, row in notes.iterrows():
            col_note, col_del = st.columns([10, 1])
            with col_note:
                st.markdown(f"**{row['created_at'][:10]}** — {row['note']}")
            with col_del:
                if OWNER and st.button("🗑", key=f"del_{row['id']}"):
                    notes_conn.execute("DELETE FROM athlete_notes WHERE id = ?", (row['id'],))
                    notes_conn.commit()
                    st.rerun()
    else:
        st.caption("No notes yet.")

    notes_conn.close()
conn.close()

# ── AI Coach Chat ─────────────────────────────────────────────
st.divider()
st.subheader("🤖 Ask Atlas")
st.caption("Ask Atlas about your training — it coaches from the export you uploaded."
           if viewing_upload else "Ask Atlas about Kevin's training — it coaches from Kevin's real data.")
if not OWNER:
    _used = st.session_state.get("ai_calls", 0)
    st.caption(f"Demo limit: {max(SESSION_AI_LIMIT - _used, 0)} of {SESSION_AI_LIMIT} AI responses left this session "
               "(check-ins and chat answers both count).")

if "messages" not in st.session_state:
    st.session_state.messages = []

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

if prompt := st.chat_input("Ask Atlas a question...", max_chars=MAX_QUESTION_CHARS):
    allowed, limit_msg = _ai_call_allowed()
    if not allowed:
        st.warning(limit_msg)
    else:
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"):
            with st.spinner("Atlas is thinking..."):
                history = [
                    {"role": m["role"], "content": m["content"]}
                    for m in st.session_state.messages[:-1]
                ]
                response = ask_atlas(prompt, chat_history=history, level=st.session_state.get("level"), db=active_db)
                st.markdown(response)
        st.session_state.messages.append({"role": "assistant", "content": response})
        _record_ai_call()