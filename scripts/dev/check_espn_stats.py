import json, urllib.request
url = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/mem/statistics'
response = urllib.request.urlopen(url)
data = json.loads(response.read().decode())
categories = (data.get('results') or {}).get('stats') or {}.get('categories') or []
print('Categories type:', type(categories))
print('Categories:', categories)
if categories:
    for cat in categories:
        print('Cat:', cat)