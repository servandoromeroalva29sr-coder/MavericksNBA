with open('analytics_service.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

new_lines = []
i = 0
while i < len(lines):
    line = lines[i]
    if line.startswith('def analyze_game(db: Any, game: Dict[str, Any]) -> Dict[str, Any]:'):
        # Reemplazar esta línea por la nueva firma
        new_lines.append('def analyze_game(db: Any, game: Dict[str, Any], ro_adapter: Optional[_ROAdapter] = None) -> Dict[str, Any]:\n')
        new_lines.append('    """Analiza un partido y devuelve predicciones, probabilidades, picks y explicación."""\n')
        new_lines.append('    if ro_adapter is not None:\n')
        new_lines.append('        db = ro_adapter\n')
        i += 1
    else:
        new_lines.append(line)
        i += 1

with open('analytics_service.py', 'w', encoding='utf-8') as f:
    f.writelines(new_lines)

print('Reemplazo completado')