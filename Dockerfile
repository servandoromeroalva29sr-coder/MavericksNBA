FROM python:3.11-slim

# Instalar dependencias del sistema necesarias para compilar paquetes de Python
RUN apt-get update && apt-get install -y --no-install-recommends gcc build-essential && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copiar e instalar dependencias de Python primero (para aprovechar la caché de Docker)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copiar el resto del código de la aplicación
COPY . .

# Exponer el puerto en el que corre tu aplicación (ej. 8765)
EXPOSE 8765

# Comando para iniciar la aplicación. 
# ¡IMPORTANTE! Asegúrate de que el puerto (8765) coincida con el que usa tu main.py
CMD ["python", "main.py"]