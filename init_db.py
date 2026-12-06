from database import Database
db = Database()
print('Database initialized successfully')
print('Tables:', [t[0] for t in db.query("SELECT name FROM sqlite_master WHERE type='table'").fetchall()])