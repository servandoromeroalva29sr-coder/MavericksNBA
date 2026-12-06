import socket
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    c.settimeout(2)
    c.connect(('127.0.0.1', 8765))
    print('Port 8765 is OPEN - server is running')
    c.close()
except Exception as e:
    print(f'PORT 8765 NOT LISTENING: {e}')