import os
os.environ['MAVERICKS_READ_ONLY'] = '0'
os.environ['MAVERICKS_NO_BROWSER'] = '1'
os.environ['MAVERICKS_DB'] = 'nba_analytics.db'
import main
main.main()