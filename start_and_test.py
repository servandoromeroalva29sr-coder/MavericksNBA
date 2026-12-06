import sys
sys.path.insert(0, 'C:\\Users\\Jose\\Documents\\NBA PREDICCION')

import threading
import time
import urllib.request
import json
import threading

# Start the server in a background thread
def start_server():
    try:
        from web_app import serve
        import threading
        server_thread = threading.Thread(target=serve, daemon=True)
        server_thread.daemon = True
        server_thread.start()
        print("Server started in background thread")
        return True
    except Exception as e:
        print(f"Failed to start server: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    if start_server():
        print("Server started successfully, waiting 3 seconds for it to be ready...")
        import time
        time.sleep(3)
        
        # Test the API
        try:
            response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02', timeout=5)
            data = json.loads(response.read().decode())
            print(f"API response: OK (status {response.status})")
            print(f"  Games count: {len(data.get('games', []))}")
            print(f'  Health: {data.get("read_only", "N/A")}')
            for g in data.get('games', [])[:5]:
                print(f'  {g.get("game_id")}: {g.get("away_abbr")} @ {g.get("home_abbr")} | Status: {g.get("status")} | Picks: {len(g.get("two_picks", []))}')
        except Exception as e:
            print(f'API error: {e}')
else:
    print("Failed to start server")