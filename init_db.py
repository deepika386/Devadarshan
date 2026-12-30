"""Create the SQLite database and the demo staff accounts. Safe to run more than once.
Usage:  python init_db.py"""
from app import create_app

app = create_app()
print("Database ready at:", app.config["DATABASE"])
