import urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/')
html = response.read().decode()
print('dash2:', 'class="dash2"' in html)
print('view-learning:', 'id="view-learning"' in html)
print('daily-learning-content:', 'id="daily-learning-content"' in html)
print('learning-content:', 'id="learning-content"' in html)
print('Duplicate view-learning:', html.count('id="view-learning"'))
print('Duplicate view-parley:', html.count('id="view-parley"'))