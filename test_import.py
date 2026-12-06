import sys
sys.path.insert(0, '.')
from database import Database, _ROAdapter
print('Import OK')
print('Database class:', 'Database' in dir())
print('_ROAdapter class:', '_ROAdapter' in dir())