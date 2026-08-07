pyinstaller --onefile --name kfpt_flask_server \
  --add-data "templates:templates" \
  --add-data "kfptss:kfptss" \
  --add-data "server:server" \
  --hidden-import asyncio \
  --hidden-import websockets \
  --hidden-import flask_socketio \
  --hidden-import wsgiref.handlers \
  --hidden-import ware \
  --hidden-import eventlet \
  server/app.py