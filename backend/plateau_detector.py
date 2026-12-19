import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pandas as pd

from backend.db import DEFAULT_DB, connect

RECENT_WEEKS = 12
MIN_RECENT_SESSIONS = 6
MAX_TRACKED_LIFTS = 9  # fills the dashboard's 3-column grid evenly

# Always tracked (ahead of everything else) when they meet the session minimum.
MAIN_LIFTS = [
    'Squat (Barbell)',
    'Bench Press (Barbell)',
    'Overhead Press (Barbell)',
    'Deadlift (Trap bar)',
    'Hang Clean',
]

# How each metric is measured. Bodyweight sets are logged with an empty or 0 weight.
METRICS = {
    'e1rm': {'label': 'e1RM', 'unit': 'lbs', 'weight_filter': 'weight_lbs > 0'},
    'reps': {'label': 'Best reps', 'unit': 'reps', 'weight_filter': 'COALESCE(weight_lbs, 0) = 0'},
}


def e1rm(weight, reps):
    """Epley estimated 1RM: weight * (1 + reps/30), except a single (reps == 1) is the weight itself.

    Works on scalars or pandas Series.
    """
    if isinstance(weight, pd.Series) or isinstance(reps, pd.Series):
        return pd.Series(weight).where(reps == 1, weight * (1 + reps / 30))
    return weight if reps == 1 else weight * (1 + reps / 30)


def select_tracked_lifts(conn, weeks=RECENT_WEEKS,
                         min_sessions=MIN_RECENT_SESSIONS,
                         max_lifts=MAX_TRACKED_LIFTS):
    """
    Pick which lifts to track, returned as a list of (exercise, metric).

    "Recent" is the `weeks` weeks ending at the latest workout in the data
    (not today's date), so an old export still yields sensible lifts.
    A session is a distinct training day with at least one working set of reps.

    An exercise is tracked by e1RM if it has `min_sessions` weighted sessions,
    otherwise by best reps if it has `min_sessions` bodyweight sessions.
    MAIN_LIFTS that qualify come first; remaining slots go to other qualifying
    exercises ranked by session count (ties broken by name), up to max_lifts.
    """
    counts = pd.read_sql_query(f"""
        SELECT exercise_title,
               COUNT(DISTINCT CASE WHEN {METRICS['e1rm']['weight_filter']}
                     THEN date(start_time) END) AS weighted_sessions,
               COUNT(DISTINCT CASE WHEN {METRICS['reps']['weight_filter']}
                     THEN date(start_time) END) AS bodyweight_sessions
        FROM sets
        WHERE set_type = 'normal'
          AND reps > 0
          AND date(start_time) > (SELECT date(MAX(start_time), ?) FROM sets)
        GROUP BY exercise_title
    """, conn, params=(f'-{weeks * 7} days',))

    candidates = {}  # exercise -> (metric, sessions)
    for row in counts.itertuples(index=False):
        if row.weighted_sessions >= min_sessions:
            candidates[row.exercise_title] = ('e1rm', row.weighted_sessions)
        elif row.bodyweight_sessions >= min_sessions:
            candidates[row.exercise_title] = ('reps', row.bodyweight_sessions)

    main = [lift for lift in MAIN_LIFTS if lift in candidates]
    others = sorted((lift for lift in candidates if lift not in main),
                    key=lambda lift: (-candidates[lift][1], lift))
    return [(lift, candidates[lift][0]) for lift in (main + others)[:max_lifts]]


def featured_lifts(conn, n=4):
    """The lifts to headline for an arbitrary export: its top tracked weighted lifts,
    or, if none qualify, the weighted exercises trained on the most days."""
    tracked = [lift for lift, metric in select_tracked_lifts(conn) if metric == 'e1rm'][:n]
    if tracked:
        return tracked
    top = pd.read_sql_query("""
        SELECT exercise_title FROM sets
        WHERE set_type = 'normal' AND weight_lbs > 0
        GROUP BY exercise_title
        ORDER BY COUNT(DISTINCT date(start_time)) DESC, exercise_title
        LIMIT ?
    """, conn, params=(n,))
    return top['exercise_title'].tolist()


def detect_plateaus(window=4, threshold_pct=3.0, min_rep_gain=1, db=DEFAULT_DB):
    """
    For each tracked lift, compare its best value over the last `window` sessions
    against its best over the `window` sessions before that. The value is estimated
    1RM for weighted lifts (Epley: weight * (1 + reps/30), or just the weight for
    singles) and reps for bodyweight
    lifts, taking the best set of each session.

    A weighted lift is flagged as a plateau if the recent best is less than
    threshold_pct above the previous best; a bodyweight lift if the recent best
    isn't at least min_rep_gain reps above the previous best.
    Also reports the all-time best value and when it was set.
    `db` is the database to read (Kevin's demo data by default).
    """
    conn = connect(db)

    results = {}

    for lift, metric in select_tracked_lifts(conn):
        spec = METRICS[metric]
        df = pd.read_sql_query(f"""
            SELECT start_time, weight_lbs, reps
            FROM sets
            WHERE exercise_title = ?
            AND set_type = 'normal'
            AND {spec['weight_filter']}
            AND reps > 0
            ORDER BY start_time
        """, conn, params=(lift,))

        if metric == 'e1rm':
            df['value'] = e1rm(df['weight_lbs'], df['reps'])
        else:
            df['value'] = df['reps']

        # Group by session date — take the best value per session
        df['date'] = pd.to_datetime(df['start_time'], errors='coerce')
        df = df.dropna(subset=['date'])
        df['date'] = df['date'].dt.date

        sessions = df.groupby('date')['value'].max().reset_index().sort_values('date')
        if len(sessions) < 2 * window:
            continue

        recent = sessions.tail(window)
        previous = sessions.iloc[-2 * window:-window]
        recent_best = recent['value'].max()
        previous_best = previous['value'].max()
        change = recent_best - previous_best
        pct_change = (change / previous_best) * 100
        best_row = sessions.loc[sessions['value'].idxmax()]

        if metric == 'e1rm':
            plateau = pct_change < threshold_pct
            fmt = lambda v: round(float(v), 1)
        else:
            plateau = change < min_rep_gain
            fmt = lambda v: int(v)

        results[lift] = {
            'metric': metric,
            'label': spec['label'],
            'unit': spec['unit'],
            'all_time_best': fmt(best_row['value']),
            'all_time_best_date': str(best_row['date']),
            'recent_best': fmt(recent_best),
            'previous_best': fmt(previous_best),
            'change': fmt(change),
            'pct_change': round(pct_change, 1),
            'window': window,
            'recent_start': str(recent.iloc[0]['date']),
            'recent_end': str(recent.iloc[-1]['date']),
            'previous_start': str(previous.iloc[0]['date']),
            'previous_end': str(previous.iloc[-1]['date']),
            'plateau': plateau,
        }

    conn.close()
    return results


def format_trend(data):
    """One-line trend: previous-window best → recent-window best, with the change."""
    change = (f"{data['change']:+d} reps" if data['metric'] == 'reps'
              else f"{data['pct_change']:+.1f}%")
    return (f"best of last {data['window']} sessions {data['recent_best']} vs "
            f"{data['previous_best']} {data['unit']} in the {data['window']} before ({change})")

if __name__ == "__main__":
    print("=== ATLAS PLATEAU DETECTION ===\n")
    results = detect_plateaus()

    for lift, data in results.items():
        status = "⚠️  PLATEAU DETECTED" if data['plateau'] else "✅ PROGRESSING"
        print(f"{lift}")
        print(f"  Status: {status}")
        print(f"  All-time best: {data['all_time_best']} {data['unit']} ({data['all_time_best_date']})")
        print(f"  Trend: {format_trend(data)}")
        print(f"  Periods: {data['previous_start']} → {data['previous_end']} vs {data['recent_start']} → {data['recent_end']}")
        print()
