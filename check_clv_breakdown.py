import sys
sys.path.insert(0, 'C:/Users/Jose/Documents/NBA PREDICCION')
from database import Database
from core.math_engine import aggregate_clv_metrics

db = Database()
rows = db.get_market_performance()

clv_rows = []
for r in rows:
    if any(r.get(k) is not None for k in ['clv_spread', 'clv_total', 'clv_ml',
                                           'clv_spread_pct', 'clv_total_pct', 'clv_ml_pct']):
        clv_data = []
        if r.get('clv_spread') is not None:
            clv_data.append({
                'clv': r.get('clv_spread'),
                'clv_pct': r.get('clv_spread_pct'),
                'beat_closing': r.get('clv_spread_beat'),
                'pick_ev': r.get('kelly_spread_ev'),
            })
        if r.get('clv_total') is not None:
            clv_data.append({
                'clv': r.get('clv_total'),
                'clv_pct': r.get('clv_total_pct'),
                'beat_closing': r.get('clv_total_beat'),
                'pick_ev': r.get('kelly_total_ev'),
            })
        if r.get('clv_ml') is not None:
            clv_data.append({
                'clv': r.get('clv_ml'),
                'clv_pct': r.get('clv_ml_pct'),
                'beat_closing': r.get('clv_ml_beat'),
                'pick_ev': r.get('kelly_ml_ev'),
            })
        clv_rows.extend(clv_data)

print('Total CLV entries:', len(clv_rows))

result = aggregate_clv_metrics(clv_rows)
print('Overall aggregate:', result)

# Breakdown by market
spread_rows = [r for r in clv_rows if 'spread' in str(r)]
total_rows = [r for r in clv_rows if 'total' in str(r)]
ml_rows = [r for r in clv_rows if 'ml' in str(r)]

for market_name, market_rows in [('Spread', spread_rows), ('Total', total_rows), ('ML', ml_rows)]:
    if market_rows:
        res = aggregate_clv_metrics(market_rows)
        print(market_name + ': mean_clv=' + str(res['mean_clv']) + ', beat_rate=' + str(res['beat_closing_rate']) + ', pos_rate=' + str(res['positive_clv_rate']) + ', count=' + str(res['sample_size']))