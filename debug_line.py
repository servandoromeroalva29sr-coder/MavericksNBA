with open('analytics_service.py', 'rb') as f:
    content = f.read()
lines = content.split(b'\n')
line = lines[860]  # línea 861 (índice 860)
print('Línea 861:', repr(line))
print('Longitud:', len(line))
for i, b in enumerate(line):
    print(f'  Posición {i}: byte {b} = {chr(b) if 32 <= b < 127 else chr(b) if b in (9, 10, 13) else f"\\\\x{b:02x}"}')