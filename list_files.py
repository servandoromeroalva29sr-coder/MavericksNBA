import os
p = r"C:\Users\Jose\Documents\NBA PREDICCION"
print([f for f in os.listdir(p) if f.endswith(".py")])