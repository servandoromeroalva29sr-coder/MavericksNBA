with open('database.py', 'r') as f:
    content = f.read()

# Find the end of get_h2h method
idx = content.find('# --------------------------------------------------------------- injuries')
print(f'Injuries section at: {idx}')

# Find get_h2h end
h2h_idx = content.find('def get_h2h')
h2h_end = content.find('\n    def ', 27800)
print(f'get_h2h ends at: {h2h_end}')
print(f'Injuries at: {content.find("# --------------------------------------------------------------- injuries")}')

# Show context
print(content[28037:29026])