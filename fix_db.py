with open('database.py', 'r', encoding='utf-8') as f:
    content = f.read()

# Corregir las líneas mal formadas
content = content.replace(
    '"home_tt_line": "REAL,',
    '"home_tt_line": "REAL",'
)
content = content.replace(
    '"away_tt_line": "REAL,',
    '"away_tt_line": "REAL",'
)

with open('database.py', 'w', encoding='utf-8') as f:
    f.write(content)

print("Corrección aplicada")