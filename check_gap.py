with open('database.py', 'r') as f:
    content = f.read()

# Find the exact content between get_h2h and injuries
idx = content.find('# --------------------------------------------------------------- injuries')
h2h_idx = content.find('def get_h2h')

print('Injuries at:', content.find('# --------------------------------------------------------------- injuries'))
print('get_h2h at:', content.find('def get_h2h'))

# Find the end of get_h2h method
h2h_end = content.find('\n    def ', 27800)
print(f'get_h2h ends at: {h2h_end}')

# Show context
print(content[h2h_end:idx])