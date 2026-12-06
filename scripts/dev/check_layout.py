import urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/')
html = response.read().decode()
print('dash2:', 'class="dash2"' in html)
print('dash-left:', 'class="dash-left"' in html)
print('dash-right:', 'class="dash-right"' in html)
print('mc3:', 'class="mc3"' in html)