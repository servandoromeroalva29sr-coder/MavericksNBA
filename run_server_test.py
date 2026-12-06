import subprocess
import time
import sys

proc = subprocess.Popen([sys.executable, 'web_app.py'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
try:
    # Read output for 10 seconds
    start = time.time()
    while time.time() - start < 10:
        line = proc.stdout.readline()
        if line:
            print(line.rstrip())
        else:
            time.sleep(0.1)
except KeyboardInterrupt:
    pass
finally:
    proc.terminate()
    proc.wait(timeout=2)