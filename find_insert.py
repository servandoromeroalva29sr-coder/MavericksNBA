with open('database.py', 'r') as f:
    content = f.read()

# Find the end of get_h2h method
h2h_idx = content.find('def get_h2h')
next_method = content.find('\n    def ', 27800)
print(f'get_h2h ends at: {next_method}')
print('Context after get_h2h:', content[27800:28200])