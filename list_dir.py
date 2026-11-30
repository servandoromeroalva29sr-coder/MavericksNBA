import os, sys
p = r"C:\Users\Jose\Documents\NBA PREDICCION"
try:
    items = os.listdir(p)
    py_files = [f for f in items if f.endswith('.py')]
    print("Python files:", py_files)
    print("All items:", items)
except Exception as e:
    print(f"Error: {e}")