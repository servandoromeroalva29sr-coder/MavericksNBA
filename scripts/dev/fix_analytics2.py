with open('analytics_service.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Buscar y reemplazar la línea de definición de analyze_game
for i, line in enumerate(lines):
    if line.startswith('def analyze_game(db: Any, game: Dict[str, Any]) -> Dict[str, Any]:'):
        # Reemplazar esta línea por la nueva firma con ro_adapter
        lines[i] = 'def analyze_game(db: Any, game: Dict[str, Any], ro_adapter: Optional[_ROAdapter] = None) -> Dict[str, Any]:\n'
        # Insertar después de esta línea la línea para asignar db = ro_adapter si no es None
        insert_pos = i + 1
        lines.insert(insert_pos, '    if ro_adapter is not None:\n        db = ro_adapter\n')
        break

with open('analytics_service.py', 'w', encoding='utf-8') as f:
    f.writelines(lines)

print('Modificación aplicada correctamente')