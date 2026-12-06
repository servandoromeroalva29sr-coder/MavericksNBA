import sys
sys.path.insert(0, 'C:/Users/Jose/Documents/NBA PREDICCION')
from database import Database
from training_engine import settle_predictions

db = Database()
print('Running settle_predictions...')
result = settle_predictions(db)
print('Settlement result:', result)