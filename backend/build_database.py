import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pandas as pd

from backend.db import DEFAULT_DB, connect, to_iso

# Load raw CSV
df = pd.read_csv('data/workout_data.csv')

# Convert start_time to proper ISO format so SQLite can sort/filter correctly
df['start_time'] = to_iso(df['start_time'])

# Connect to (or create) the database
conn = connect(DEFAULT_DB)

# Write the data to a table called 'sets'
df.to_sql('sets', conn, if_exists='replace', index=False)

print("=== DATABASE BUILT ===")
print(f"Table 'sets' created with {len(df)} rows")

# Test a query — all unique workouts
cursor = conn.cursor()
cursor.execute("SELECT DISTINCT title FROM sets ORDER BY title")
workouts = cursor.fetchall()
print(f"\nWorkouts in database:")
for w in workouts:
    print(f" - {w[0]}")

conn.close()
print("\nAtlas database ready.")