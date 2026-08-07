pyinstaller --onefile --windowed \
  --add-data "templates;templates" \
  --add-data "kfptss;kfptss" \
  --hidden-import=gevent \
  --hidden-import=geventwebsocket \
  --hidden-import=gevent.ssl \
  --hidden-import=gevent.builtins \
  --hidden-import=engineio.async_drivers.threading \
  server/app.py