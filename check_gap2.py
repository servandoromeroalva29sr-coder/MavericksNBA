with open('database.py', 'r') as f:
    content = f.read()

# Find the injuries section
injuries = content.find('# --------------------------------------------------------------- injuries')
print(f'Injuries at: {injuries}')

# Find get_h2h
h2h_idx = content.find('def get_h2h')
print(f'get_h2h at: {h2h_idx}')

# Find the end of get_h2h method
h2h_end = content.find('\n    def ', 27800)
print(f'get_h2h ends at: {h2h_end}')

# Show context
print(content[h2h_end:injuries])