import urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/')
html = response.read().decode()
print('dash2:', 'class="dash2"' in html)
print('game-list:', 'id="game-list"' in html)
print('Cargando:', 'Cargando...' in html)