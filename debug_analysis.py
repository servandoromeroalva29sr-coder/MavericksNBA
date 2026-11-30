import sys
sys.path.insert(0, ".")
from database import get_db
from analytics_service import analyze_game

db = get_db()

# Buscar partidos no finalizados
games = db.query(
    "SELECT * FROM games WHERE status != 'Final' AND game_date >= date('now') "
    "ORDER BY game_date, start_time LIMIT 10"
)

if not games:
    print("No hay partidos programados futuros en la base de datos")
    sys.exit(0)

print(f"Encontrados {len(games)} partidos programados")
for game in games[:3]:
    print(f"  {game['away_abbr']} @ {game['home_abbr']} - {game['game_date']} ({game['status']})")

game = games[0]
print(f"\nAnalizando partido: {game['away_abbr']} @ {game['home_abbr']} ({game['game_id']})")
print(f"Estado: {game.get('status')}")
print(f"Fecha: {game.get('game_date')}")

try:
    result = analyze_game(db, game)
    print("\nAnalisis exitoso!")
    print(f"  Proyeccion margen: {result['projection'].get('exp_margin')}")
    print(f"  Proyeccion total: {result['projection'].get('exp_total')}")
    print(f"  Probabilidades ML: home={result['probabilities'].get('ml_home')}, away={result['probabilities'].get('ml_away')}")
    print(f"  Picks: {len(result.get('picks', []))}")
    for pick in result.get('picks', []):
        print(f"    - {pick.get('title')}: {pick.get('confidence')} ({pick.get('probability')})")
except Exception as e:
    import traceback
    print(f"\nERROR: {type(e).__name__}: {e}")
    traceback.print_exc()