with open('analytics_service.py', 'r', encoding='utf-8') as f:
    content = f.read()

old = '''def analyze_game(db: Any, game: Dict[str, Any]) -> Dict[str, Any]:
    """Analiza un partido y devuelve predicciones, probabilidades, picks y explicación."""
    weights = db.get_active_weights() or DEFAULT_WEIGHTS'''

new = '''def analyze_game(db: Any, game: Dict[str, Any], ro_adapter: Optional[_ROAdapter] = None) -> Dict[str, Any]:
    """Analiza un partido y devuelve predicciones, probabilidades, picks y explicación."""
    if ro_adapter is not None:
        db = ro_adapter
    weights = db.get_active_weights() or DEFAULT_WEIGHTS'''

if old in content:
    content = content.replace(old, new, 1)
    with open('analytics_service.py', 'w', encoding='utf-8') as f:
        f.write(content)
    print('Reemplazo exitoso')
else:
    print('No se encontró el oldString')
    # Mostrar qué hay en las líneas 861-862 para depurar
    with open('analytics_service.py', 'r') as f:
        lines = f.readlines()
    for i in range(860, 864):
        print(f'{i+1}: {repr(lines[i])}')