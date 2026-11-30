#!/usr/bin/env python3
"""
Recalcula predicciones de partidos programados con el motor actualizado
y muestra tabla comparativa antes/después.
"""
import sys
sys.path.insert(0, '.')

from database import Database
from analytics_service import analyze_game
from config import DB_PATH
from datetime import datetime, timezone

def main():
    db = Database(DB_PATH)
    
    # Obtener partidos programados para hoy
    today = datetime.now(timezone.utc).date().isoformat()
    games = db.get_games(today, days=1)
    
    scheduled = [g for g in games if g.get('status', '').lower() in ('scheduled', 'pre', 'pregame', '')]
    
    if not scheduled:
        print("No hay partidos programados para hoy.")
        return
    
    print(f"\n{'='*120}")
    print(f"RECALCULO DE PREDICCIONES - {today} ({len(scheduled)} partidos programados)")
    print(f"{'='*120}\n")
    
    # Tabla comparativa
    print(f"{'Partido':<25} {'Estado':<12} {'Proj Away':>10} {'Proj Home':>10} {'Proj Total':>11} {'Market Total':>13} {'Spread':>10} {'Pick Principal':<30}")
    print(f"{'-'*25} {'-'*12} {'-'*10} {'-'*10} {'-'*11} {'-'*13} {'-'*10} {'-'*30}")
    print(f"{'-'*120}")
    
    for game in scheduled:
        game_id = game['game_id']
        home = game['home_abbr']
        away = game['away_abbr']
        status = game.get('status', 'scheduled')
        
        # Analizar partido (esto recalcula y guarda la predicción)
        analysis = analyze_game(db, game)
        
        proj = analysis.get('projection', {})
        probs = analysis.get('probabilities', {})
        markets = analysis.get('markets', [])
        lines = probs.get('lines', {})
        
        proj_away = proj.get('away_pts', 0)
        proj_home = proj.get('home_pts', 0)
        proj_total = proj.get('exp_total', 0)
        market_total = lines.get('total', 0)
        spread_home = lines.get('spread_home', 0)
        
        # Obtener pick principal
        primary_picks = analysis.get('picks', [])
        if primary_picks:
            # El primer pick es el principal
            main_pick = primary_picks[0]
            pick_str = f"{main_pick.get('title', '')}: {main_pick.get('conclusion', '')}"
        else:
            pick_str = "Sin pick"
        
        # Truncar strings largos
        matchup = f"{away} @ {home}"
        if len(matchup) > 25:
            matchup = matchup[:22] + "..."
        if len(pick_str) > 30:
            pick_str = pick_str[:27] + "..."
            
        print(f"{matchup:<25} {status:<12} {proj_away:>10.1f} {proj_home:>10.1f} {proj_total:>11.1f} {market_total:>13.1f} {spread_home:>+10.1f} {pick_str:<30}")
    
    print(f"\n{'='*120}")
    print("RECALCULO COMPLETADO")
    print(f"{'='*120}\n")
    
    # Mostrar resumen de cambios en picks
    print("\nRESUMEN DE PICKS PRINCIPALES:")
    print(f"{'-'*80}")
    for game in scheduled:
        game_id = game['game_id']
        analysis = analyze_game(db, game)
        picks = analysis.get('picks', [])
        if picks:
            main = picks[0]
            title = main.get('title', '').encode('ascii', 'replace').decode('ascii')
            conclusion = main.get('conclusion', '').encode('ascii', 'replace').decode('ascii')
            conf = main.get('confidence', 'N/A')
            print(f"{game['away_abbr']} @ {game['home_abbr']}: {title} -> {conclusion} (conf: {conf})")
    print(f"{'-'*80}")
    
    db.close()

if __name__ == '__main__':
    main()