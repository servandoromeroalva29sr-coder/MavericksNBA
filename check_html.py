import urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/')
html = response.read().decode()
print('Agents tab:', 'data-view="agents"' in html)
print('Agents view:', 'id="view-agents"' in html)
print('Agents grid:', 'id="agents-grid"' in html)