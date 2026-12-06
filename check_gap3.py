with open('database.py', 'r') as f:
    content = f.read()

# Find the end of get_team_recent_games
idx = content.find('def get_team_recent_games')
end_idx = content.find('\n    def ', content.find('def get_team_recent_games') + 10)
print(f'get_team_recent_games ends at: {end_idx}')

# Show context
print(content[end_idx:content.find('# --------------------------------------------------------------- injuries')])