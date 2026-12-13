with open('web/index.html', 'r', encoding='utf-8') as f:
    lines = f.readlines()

stack = []  # Pila de (número_de_línea, texto_de_la_línea)
for i, line in enumerate(lines, 1):
    if '{% for ' in line:
        stack.append((i, line.strip()))
    elif '{% endfor %}' in line:
        if stack:
            start_i, start_text = stack.pop()
            print(f'Línea {i+1}: {{% endfor %}} CIERRA el for de línea {start_i}: {start_text.strip()}')
        else:
            print(f'ERROR: {{% endfor %}} en línea {i+1} SIN for abierto')
    elif '{% endfor %}' in line:
        print(f'ERROR: {{% endfor %}} en línea {i+1} SIN for abierto')

if stack:
    print(f'\n=== {len(stack)} FOR LOOPS SIN CERRAR ===')
    for i, text in stack:
        print(f'  Línea {i+1}: {text.strip()}')
else:
    print('\n✓ Todos los for loops están cerrados correctamente.')