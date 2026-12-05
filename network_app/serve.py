import os
from waitress import serve
from .app import app, initialize

if __name__ == "__main__":
    initialize()
    serve(app, host="127.0.0.1", port=int(os.environ.get("NETWORK_PORT",8081)))
