with open('database.py', 'r') as f:
    content = f.read()

# Find the injuries section
injuries = content.find('# --------------------------------------------------------------- injuries')
print(f'Injuries at: {injuries}')

# Find get_team_recent_games end
trg_idx = content.find('def get_team_recent_games')
trg_end = content.find('\n    def ', trg_idx + 10)
print(f'get_team_recent_games ends at: {trg_end}')

# Show context between get_team_recent_games end and injuries
print(content[trg_end:injuries])