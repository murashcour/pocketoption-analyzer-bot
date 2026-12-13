import os
import subprocess
import urllib.parse
import re
from http.server import BaseHTTPRequestHandler, HTTPServer

# HTML-шаблон панели
HTML = """
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>PocketOption Bot Panel</title>
    <style>
        body { font-family: sans-serif; background: #121212; color: #e0e0e0; margin: 0; padding: 20px; }
        h1 { color: #4CAF50; text-align: center; }
        .controls { display: flex; gap: 15px; justify-content: center; margin-bottom: 20px; flex-wrap: wrap; }
        button { padding: 15px 30px; font-size: 18px; border: none; border-radius: 8px; cursor: pointer; font-weight: bold; transition: 0.2s; }
        .btn-start { background: #4CAF50; color: #fff; }
        .btn-stop { background: #f44336; color: #fff; }
        .btn-pause { background: #FF9800; color: #fff; }
        .btn-start:hover { background: #45a049; }
        .btn-stop:hover { background: #da190b; }
        .btn-pause:hover { background: #e68a00; }
        .log-container { background: #000; padding: 15px; border-radius: 8px; height: 65vh; overflow-y: scroll; font-family: monospace; white-space: pre-wrap; border: 1px solid #333; font-size: 14px; }
    </style>
</head>
<body>
    <h1>🤖 Панель управления ботом</h1>
    <div class="controls">
        <button class="btn-start" onclick="fetch('/cmd/start')">▶ ЗАПУСТИТЬ</button>
        <button class="btn-pause" onclick="fetch('/cmd/pause')">⏸ ПАУЗА</button>
        <button class="btn-stop" onclick="fetch('/cmd/stop')">⏹ СТОП</button>
    </div>
    <div class="log-container" id="logs">Загрузка логов...</div>
    <script>
        function updateLogs() {
            fetch('/logs').then(r => r.text()).then(d => {
                var l = document.getElementById('logs');
                l.innerText = d;
                l.scrollTop = l.scrollHeight;
            });
        }
        setInterval(updateLogs, 2000);
        updateLogs();
    </script>
</body>
</html>
"""

class PanelHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        
        if p == '/':
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(HTML.encode('utf-8'))
            
        elif p == '/logs':
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.end_headers()
            try:
                r = subprocess.run(['tail', '-n', '100', 'analyzer_bot.log'], capture_output=True, text=True, encoding='utf-8')
                logs = re.sub(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])', '', r.stdout)
                self.wfile.write(logs.encode('utf-8'))
            except Exception as e:
                self.wfile.write(str(e).encode('utf-8'))
                
        elif p.startswith('/cmd/'):
            c = p.split('/')[-1]
            if c == 'start':
                subprocess.run(['rm', '-f', 'stop.flag', 'pause.flag'])
                subprocess.run(['screen', '-dmS', 'bot', 'bash', '-c', 'source venv/bin/activate && python analyzer_bot.py'])
            elif c == 'stop':
                subprocess.run(['touch', 'stop.flag'])
            elif c == 'pause':
                subprocess.run(['touch', 'pause.flag'])
                
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 8080))
    server = HTTPServer(('0.0.0.0', port), PanelHandler)
    print(f"Панель запущена на порту {port}")
    server.serve_forever()
