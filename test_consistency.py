import sys
sys.path.insert(0, ".")
from model_engine import explain_market_consistency

# Test case 1: Narrow margin, coherent ML-Spread
print("Test 1: Narrow margin, coherent")
proj = {"exp_margin": 0.3, "exp_total": 215.0}
probs = {"ml_home": 0.52, "ml_away": 0.48, "spread_home": -1.5}
result = explain_market_consistency(proj, probs)
print(f"  Parejo: {result['is_parejo']}")
print(f"  Parejo label: {result['parejo_label']}")
print(f"  Consistency: {result['ml_spread_consistency']}")
print(f"  Consistency line: {result['consistency_line']}")
print()

# Test case 2: Narrow margin, divergent ML-Spread (ML favors home, spread favors away)
print("Test 2: Narrow margin, divergent")
proj = {"exp_margin": 0.8, "exp_total": 215.0}
probs = {"ml_home": 0.51, "ml_away": 0.49, "spread_home": 1.5}
result = explain_market_consistency(proj, probs)
print(f"  Parejo: {result['is_parejo']}")
print(f"  Parejo label: {result['parejo_label']}")
print(f"  Consistency: {result['ml_spread_consistency']}")
print(f"  Consistency line: {result['consistency_line']}")
print()

# Test case 3: Wide margin, coherent
print("Test 3: Wide margin, coherent")
proj = {"exp_margin": 12.5, "exp_total": 215.0}
probs = {"ml_home": 0.78, "ml_away": 0.22, "spread_home": -8.5}
result = explain_market_consistency(proj, probs)
print(f"  Parejo: {result['is_parejo']}")
print(f"  Parejo label: {result['parejo_label']}")
print(f"  Consistency: {result['ml_spread_consistency']}")
print(f"  Consistency line: {result['consistency_line']}")
print()

# Test case 4: Close to 0 margin, divergence explanation
print("Test 4: Very narrow margin (<0.5)")
proj = {"exp_margin": -0.2, "exp_total": 215.0}
probs = {"ml_home": 0.49, "ml_away": 0.51, "spread_home": -2.5}
result = explain_market_consistency(proj, probs)
print(f"  Parejo: {result['is_parejo']}")
print(f"  Parejo label: {result['parejo_label']}")
print(f"  Consistency: {result['ml_spread_consistency']}")
print(f"  Consistency line: {result['consistency_line']}")
print()

# Test case 5: Total analysis
print("Test 5: Total analysis")
proj = {"exp_margin": 5.0, "exp_total": 218.0}
probs = {"ml_home": 0.65, "ml_away": 0.35, "spread_home": -3.0, "total": 220.0}
result = explain_market_consistency(proj, probs)
print(f"  Total analysis: {result['total_analysis'].encode('utf-8', errors='replace')}")