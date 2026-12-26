"""The tests need the simulated history, so build it if this is a fresh download."""
from erp import db

db.build_history()
