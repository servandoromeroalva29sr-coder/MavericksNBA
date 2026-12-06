with open('web_app.py', 'r') as f:
    lines = f.readlines()

# Fix line 159 (index 158) - it has 31 spaces but should be 32 (8 levels * 4)
lines[158] = '                                if str(g.get("status") or "").lower() in ("scheduled", "pre", "pregame")]\n'

with open('web_app.py', 'w') as f:
    f.writelines(lines)
print('Fixed line 159')