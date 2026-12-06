import urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/')
html = response.read().decode()
print('Cargando:', 'Cargando...' in html)
print('game-list:', 'id="game-list"' in html)