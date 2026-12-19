# Project Atlas

Project Atlas is an AI fitness coach that interprets training data rather than just logging it: "the intelligence layer, not the logging layer."
It is built on Kevin's personal Hevy workout export (4,590 working sets, 5,800+ total logged, Sep 2025 through Dec 18, 2026), loaded into a SQLite database (`atlas.db`).
Stack: Streamlit frontend (`frontend/dashboard.py`), Python backend (`backend/`), and a Claude API coaching layer (`ai/coach.py`).
Features: Epley e1RM plateau detection, PR cards and charts, goal tracking with ETAs, athlete notes, a weekly check-in, and a chat coach with conversation memory.
It is deployed publicly on Streamlit Community Cloud; dates are stored in ISO format because plain-text dates once silently broke every date query.

## Project rules

- The Oct 30, 2026 squat (435 x 1) is a real PR, not a data error.
- Run the app on localhost only (never on the local network).
- Never push without a local check first. After any change to `backend/` or `ai/`, remind Kevin to reboot the app on share.streamlit.io.
- e1RM uses Epley: weight x (1 + reps/30), except reps = 1 means e1RM = weight.
- Ask before committing, and show the diff first.
