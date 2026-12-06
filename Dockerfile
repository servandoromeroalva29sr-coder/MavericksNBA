FROM python:3.11-slim

# Instalar dependencias del sistema necesarias para compilar paquetes de Python
RUN apt-get update && apt-get install -y --no-install-recommends gcc build-essential sqlite3 wget && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copiar e instalar dependencias de Python primero (para aprovechar la caché de Docker)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copiar entrypoint y código
COPY entrypoint.sh .
RUN chmod +x entrypoint.sh

COPY . .

# Exponer el puerto en el que corre tu aplicación
EXPOSE 8765

# Comando para iniciar la aplicación usando entrypoint
ENTRYPOINT ["./entrypoint.sh"]